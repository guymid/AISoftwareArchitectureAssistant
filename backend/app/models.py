"""ORM models for the knowledge store (SQLite).

* Embeddings are float32 BLOBs (`VectorBlob`); vector search is exact cosine in numpy
  (see `app.rag.store`), which is fast enough for repositories up to a few hundred
  thousand chunks and needs no native extension.
* Keyword search uses an FTS5 external-content table (`chunks_fts`) over `chunks.search_text`,
  kept in sync by triggers (`FTS_DDL`, created with the table and by the migration).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import numpy as np
from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    event,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.core.config import get_settings  # noqa: E402

EMBEDDING_DIM = get_settings().embedding_dim


class VectorBlob(TypeDecorator[np.ndarray]):
    """Fixed-dimension float32 vector stored as raw little-endian bytes."""

    impl = LargeBinary
    cache_ok = True

    def __init__(self, dim: int) -> None:
        super().__init__()
        self.dim = dim

    def process_bind_param(self, value: Any, dialect: Any) -> bytes | None:
        if value is None:
            return None
        if isinstance(value, bytes):
            return value
        arr = np.asarray(value, dtype="<f4").reshape(-1)
        if arr.shape[0] != self.dim:
            raise ValueError(f"expected a {self.dim}-dim vector, got {arr.shape[0]}")
        return arr.tobytes()

    def process_result_value(self, value: bytes | None, dialect: Any) -> np.ndarray | None:
        if value is None:
            return None
        return np.frombuffer(value, dtype="<f4")


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSON, list[Any]: JSON}


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Repository(TimestampMixin, Base):
    __tablename__ = "repositories"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    source: Mapped[str] = mapped_column(Text)  # https URL or local path
    source_type: Mapped[str] = mapped_column(String(20))  # git_url | local_path
    branch: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|indexing|ready|failed
    error: Mapped[str | None] = mapped_column(Text)
    current_snapshot_id: Mapped[int | None] = mapped_column(
        ForeignKey("snapshots.id", ondelete="SET NULL", use_alter=True)
    )

    snapshots: Mapped[list[Snapshot]] = relationship(
        back_populates="repository",
        cascade="all, delete-orphan",
        foreign_keys="Snapshot.repo_id",
        passive_deletes=True,
    )


class Snapshot(TimestampMixin, Base):
    __tablename__ = "snapshots"

    id: Mapped[int] = mapped_column(primary_key=True)
    repo_id: Mapped[int] = mapped_column(ForeignKey("repositories.id", ondelete="CASCADE"), index=True)
    commit_sha: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), default="indexing")
    stats: Mapped[dict[str, Any]] = mapped_column(default=dict)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    repository: Mapped[Repository] = relationship(back_populates="snapshots", foreign_keys=[repo_id])


class File(Base):
    __tablename__ = "files"
    __table_args__ = (UniqueConstraint("snapshot_id", "path"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    snapshot_id: Mapped[int] = mapped_column(ForeignKey("snapshots.id", ondelete="CASCADE"), index=True)
    path: Mapped[str] = mapped_column(Text)
    language: Mapped[str | None] = mapped_column(String(40))
    sha: Mapped[str] = mapped_column(String(64))
    size: Mapped[int] = mapped_column(Integer)
    line_count: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(20))  # code | doc | config | other
    is_test: Mapped[bool] = mapped_column(Boolean, default=False)
    content: Mapped[str] = mapped_column(Text)
    imports: Mapped[list[Any]] = mapped_column(default=list)  # raw import specifiers
    namespace: Mapped[str | None] = mapped_column(Text)  # package / namespace declaration
    parse_error: Mapped[bool] = mapped_column(Boolean, default=False)


class Symbol(Base):
    __tablename__ = "symbols"

    id: Mapped[int] = mapped_column(primary_key=True)
    snapshot_id: Mapped[int] = mapped_column(ForeignKey("snapshots.id", ondelete="CASCADE"), index=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("files.id", ondelete="CASCADE"), index=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("symbols.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(30))  # class|interface|function|method|enum|type|struct
    name: Mapped[str] = mapped_column(Text, index=True)
    qualified_name: Mapped[str] = mapped_column(Text)
    signature: Mapped[str | None] = mapped_column(Text)
    docstring: Mapped[str | None] = mapped_column(Text)
    start_line: Mapped[int] = mapped_column(Integer)
    end_line: Mapped[int] = mapped_column(Integer)
    bases: Mapped[list[Any]] = mapped_column(default=list)  # superclasses / implemented interfaces
    calls: Mapped[list[Any]] = mapped_column(default=list)  # called names (best effort)


class Chunk(Base):
    __tablename__ = "chunks"
    id: Mapped[int] = mapped_column(primary_key=True)
    snapshot_id: Mapped[int] = mapped_column(ForeignKey("snapshots.id", ondelete="CASCADE"), index=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("files.id", ondelete="CASCADE"), index=True)
    symbol_id: Mapped[int | None] = mapped_column(ForeignKey("symbols.id", ondelete="SET NULL"))
    chunk_type: Mapped[str] = mapped_column(String(20))  # code | doc | config | other
    start_line: Mapped[int] = mapped_column(Integer)
    end_line: Mapped[int] = mapped_column(Integer)
    header: Mapped[str] = mapped_column(Text)  # "path :: symbol" context line
    content: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    token_estimate: Mapped[int] = mapped_column(Integer)
    search_text: Mapped[str] = mapped_column(Text)  # code-aware tokens for keyword search
    embedding: Mapped[Any] = mapped_column(VectorBlob(EMBEDDING_DIM), nullable=True)


# FTS5 index over chunks.search_text. External content: the text lives once, in `chunks`.
# Triggers also fire for rows removed by ON DELETE CASCADE (snapshot pruning, repo delete).
FTS_DDL: tuple[str, ...] = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5("
    "search_text, content='chunks', content_rowid='id', tokenize='porter unicode61')",
    "CREATE TRIGGER IF NOT EXISTS chunks_fts_ai AFTER INSERT ON chunks BEGIN "
    "INSERT INTO chunks_fts(rowid, search_text) VALUES (new.id, new.search_text); END",
    "CREATE TRIGGER IF NOT EXISTS chunks_fts_ad AFTER DELETE ON chunks BEGIN "
    "INSERT INTO chunks_fts(chunks_fts, rowid, search_text) VALUES ('delete', old.id, old.search_text); END",
    "CREATE TRIGGER IF NOT EXISTS chunks_fts_au AFTER UPDATE OF search_text ON chunks BEGIN "
    "INSERT INTO chunks_fts(chunks_fts, rowid, search_text) VALUES ('delete', old.id, old.search_text); "
    "INSERT INTO chunks_fts(rowid, search_text) VALUES (new.id, new.search_text); END",
)
FTS_DROP: tuple[str, ...] = (
    "DROP TRIGGER IF EXISTS chunks_fts_au",
    "DROP TRIGGER IF EXISTS chunks_fts_ad",
    "DROP TRIGGER IF EXISTS chunks_fts_ai",
    "DROP TABLE IF EXISTS chunks_fts",
)


@event.listens_for(Chunk.__table__, "after_create")
def _create_fts(target: Any, connection: Any, **kw: Any) -> None:
    for stmt in FTS_DDL:
        connection.execute(text(stmt))


class Edge(Base):
    __tablename__ = "edges"
    __table_args__ = (
        Index("ix_edges_src", "snapshot_id", "src_type", "src_id"),
        Index("ix_edges_dst", "snapshot_id", "dst_type", "dst_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    snapshot_id: Mapped[int] = mapped_column(ForeignKey("snapshots.id", ondelete="CASCADE"))
    edge_type: Mapped[str] = mapped_column(String(30))  # imports|calls|inherits|depends_on
    src_type: Mapped[str] = mapped_column(String(20))  # file|symbol
    src_id: Mapped[int] = mapped_column(Integer)
    dst_type: Mapped[str] = mapped_column(String(20))  # file|symbol|package
    dst_id: Mapped[int] = mapped_column(Integer)
    meta: Mapped[dict[str, Any]] = mapped_column(default=dict)


class Package(Base):
    __tablename__ = "packages"

    id: Mapped[int] = mapped_column(primary_key=True)
    snapshot_id: Mapped[int] = mapped_column(ForeignKey("snapshots.id", ondelete="CASCADE"), index=True)
    ecosystem: Mapped[str] = mapped_column(String(20))  # npm|pypi|maven|go|nuget
    name: Mapped[str] = mapped_column(Text)
    version: Mapped[str | None] = mapped_column(Text)
    scope: Mapped[str] = mapped_column(String(20), default="prod")  # prod|dev|optional|test
    manifest_path: Mapped[str] = mapped_column(Text)


class Job(TimestampMixin, Base):
    __tablename__ = "jobs"
    __table_args__ = (Index("ix_jobs_status_created", "status", "created_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict)
    status: Mapped[str] = mapped_column(String(20), default="queued")  # queued|running|done|failed
    progress: Mapped[dict[str, Any]] = mapped_column(default=dict)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LLMCall(TimestampMixin, Base):
    __tablename__ = "llm_calls"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[str | None] = mapped_column(String(64), index=True)
    role: Mapped[str] = mapped_column(String(40))
    provider: Mapped[str] = mapped_column(String(20))
    model: Mapped[str] = mapped_column(Text)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[float] = mapped_column(default=0.0)
    ttft_ms: Mapped[float | None] = mapped_column()
    error: Mapped[str | None] = mapped_column(Text)


class Analysis(TimestampMixin, Base):
    """Architecture analysis results for a snapshot.

    kind=static: deterministic facts (graph, metrics, layers, rules), computed on every re-index.
    kind=report: the LLM interpretation (patterns, problems, diagrams) built on those facts.
    """

    __tablename__ = "analyses"
    __table_args__ = (Index("ix_analyses_snapshot_kind", "snapshot_id", "kind"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    snapshot_id: Mapped[int] = mapped_column(ForeignKey("snapshots.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(20))  # static | report
    status: Mapped[str] = mapped_column(String(20), default="done")  # running | done | failed
    model: Mapped[str | None] = mapped_column(Text)
    output: Mapped[dict[str, Any]] = mapped_column(default=dict)
    metrics: Mapped[dict[str, Any]] = mapped_column(default=dict)  # timings, tokens, LLM calls
    error: Mapped[str | None] = mapped_column(Text)


class ArchRule(TimestampMixin, Base):
    """A user-defined architecture fitness rule (see app.analysis.rules for the grammar)."""

    __tablename__ = "arch_rules"

    id: Mapped[int] = mapped_column(primary_key=True)
    repo_id: Mapped[int] = mapped_column(ForeignKey("repositories.id", ondelete="CASCADE"), index=True)
    text: Mapped[str] = mapped_column(Text)


class RequirementPlan(TimestampMixin, Base):
    """A business requirement turned into an implementation plan (Stage 5).

    Belongs to the repository, not the snapshot: a plan outlives re-indexing (old snapshots are
    pruned), and `snapshot_id` records which index it was made against (NULL once pruned).
    """

    __tablename__ = "requirement_plans"

    id: Mapped[int] = mapped_column(primary_key=True)
    repo_id: Mapped[int] = mapped_column(ForeignKey("repositories.id", ondelete="CASCADE"), index=True)
    snapshot_id: Mapped[int | None] = mapped_column(ForeignKey("snapshots.id", ondelete="SET NULL"))
    title: Mapped[str] = mapped_column(Text)
    input: Mapped[dict[str, Any]] = mapped_column(default=dict)  # text, source_url
    status: Mapped[str] = mapped_column(String(20), default="running")  # running | done | failed
    model: Mapped[str | None] = mapped_column(Text)
    output: Mapped[dict[str, Any]] = mapped_column(default=dict)
    metrics: Mapped[dict[str, Any]] = mapped_column(default=dict)
    done_tasks: Mapped[list[Any]] = mapped_column(default=list)  # checklist state (task ids)
    error: Mapped[str | None] = mapped_column(Text)


class Review(TimestampMixin, Base):
    """A multi-agent review (Stage 6) of a snapshot, a requirements plan or a git diff.

    Keyed by repository like requirement plans, so it survives snapshot pruning. `triage` holds the
    human decisions per finding id: {"F3": {"status": "rejected", "note": "..."}}.
    """

    __tablename__ = "reviews"

    id: Mapped[int] = mapped_column(primary_key=True)
    repo_id: Mapped[int] = mapped_column(ForeignKey("repositories.id", ondelete="CASCADE"), index=True)
    snapshot_id: Mapped[int | None] = mapped_column(ForeignKey("snapshots.id", ondelete="SET NULL"))
    target: Mapped[dict[str, Any]] = mapped_column(default=dict)  # kind + plan_id / base / head
    title: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="running")
    model: Mapped[str | None] = mapped_column(Text)
    output: Mapped[dict[str, Any]] = mapped_column(default=dict)
    metrics: Mapped[dict[str, Any]] = mapped_column(default=dict)
    triage: Mapped[dict[str, Any]] = mapped_column(default=dict)
    error: Mapped[str | None] = mapped_column(Text)
