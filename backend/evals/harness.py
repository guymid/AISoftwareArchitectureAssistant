"""Shared setup for evaluation runs: a dedicated SQLite DB, (re)indexing, expected-span lookup,
run metadata and the docs/RESULTS.md writer.

Evaluation never touches the app database: it uses `.data/eval.db` (or `--db`).
"""

from __future__ import annotations

import os
import platform
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from evals.dataset import REPO_ROOT, GoldenItem
from evals.metrics import Evidence, ExpectedSpan

RESULTS_DIR = Path(__file__).parent / "results"
RESULTS_MD = REPO_ROOT / "docs" / "RESULTS.md"
DEFAULT_DB = REPO_ROOT / ".data" / "eval.db"


def use_database(db_path: Path) -> None:
    """Point the app at the eval DB. Must run before any engine is created."""
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path.resolve().as_posix()}"
    os.environ.setdefault("RUN_WORKER_IN_API", "false")
    from app.core import db
    from app.core.config import get_settings

    get_settings.cache_clear()
    db.get_engine.cache_clear()
    db._session_factory.cache_clear()


def index_repo(repo_path: Path, name: str) -> tuple[int, dict[str, Any]]:
    """Create the schema if needed, then (re)index `repo_path`. Returns (snapshot_id, stats).

    Always forces a rebuild: a working tree can change without a new commit. Unchanged chunks
    reuse their embeddings by content hash, so this costs a re-parse, not a re-embed.
    """
    from sqlalchemy import select

    from app.core.db import get_engine, session_scope
    from app.ingestion.pipeline import run_ingestion
    from app.models import Base, Repository

    Base.metadata.create_all(get_engine())
    src = str(repo_path.resolve())
    with session_scope() as s:
        repo = s.scalars(select(Repository).where(Repository.source == src)).first()
        if repo is None:
            repo = Repository(name=name, source=src, source_type="local_path", status="pending")
            s.add(repo)
            s.flush()
        repo_id = repo.id
    stats = run_ingestion(repo_id, force=True)
    with session_scope() as s:
        repo = s.get(Repository, repo_id)
        assert repo is not None and repo.current_snapshot_id is not None
        return repo.current_snapshot_id, stats


def expected_spans(session: Any, snapshot_id: int, item: GoldenItem) -> list[Evidence]:
    return [
        Evidence(tuple(_location_span(session, snapshot_id, loc) for loc in src.locations))
        for src in item.expected_sources
    ]


def _location_span(session: Any, snapshot_id: int, src: Any) -> ExpectedSpan:
    from sqlalchemy import or_, select

    from app.models import File, Symbol

    spans: tuple[tuple[int, int], ...] | None = None
    if src.symbol:
        rows = session.execute(
            select(Symbol.start_line, Symbol.end_line)
            .join(File, File.id == Symbol.file_id)
            .where(
                File.snapshot_id == snapshot_id,
                File.path == src.path,
                or_(Symbol.name == src.symbol, Symbol.qualified_name == src.symbol),
            )
        ).all()
        spans = tuple((r[0], r[1]) for r in rows) or ((-1, -1),)  # unknown symbol: never matches
    return ExpectedSpan(src.path, spans, src.contains)


def git_sha() -> str | None:
    try:
        r = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=REPO_ROOT, capture_output=True, text=True, timeout=10
        )
        sha = r.stdout.strip() if r.returncode == 0 else None
        dirty = subprocess.run(
            ["git", "status", "--porcelain"], cwd=REPO_ROOT, capture_output=True, text=True, timeout=10
        ).stdout.strip()
        return f"{sha}{'-dirty' if dirty else ''}" if sha else ("uncommitted" if dirty else None)
    except (OSError, subprocess.SubprocessError):
        return None


def run_metadata(kind: str, dataset: str, config: dict[str, Any]) -> dict[str, Any]:
    from app.core.config import get_settings

    s = get_settings()
    return {
        "kind": kind,
        "timestamp": datetime.now(UTC).isoformat(timespec="seconds"),
        "dataset": dataset,
        "git": git_sha(),
        "embedding_model": s.embedding_model,
        "rerank_model": s.rerank_model,
        "machine": platform.platform(),
        "config": config,
    }


def update_results_md(section: str, body: str) -> None:
    """Replace the `<!-- section:start -->…<!-- section:end -->` block in docs/RESULTS.md."""
    start, end = f"<!-- {section}:start -->", f"<!-- {section}:end -->"
    text = RESULTS_MD.read_text(encoding="utf-8") if RESULTS_MD.exists() else "# Results\n"
    block = f"{start}\n{body.strip()}\n{end}"
    if start in text and end in text:
        before, rest = text.split(start, 1)
        _, after = rest.split(end, 1)
        text = before + block + after
    else:
        text = text.rstrip() + "\n\n" + block + "\n"
    RESULTS_MD.write_text(text, encoding="utf-8")


def fmt(x: float | None, digits: int = 3) -> str:
    return "–" if x is None else f"{x:.{digits}f}"
