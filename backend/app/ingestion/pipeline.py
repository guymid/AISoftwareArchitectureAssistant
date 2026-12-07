"""Ingestion pipeline: checkout → discover → parse → chunk → graph → embed.

Incremental re-indexing: every chunk stores `content_hash = sha256(embedding model + text)`.
Before embedding, vectors are reused from any existing chunk with the same hash, so a
re-index only embeds chunks whose text actually changed.
"""

from __future__ import annotations

import hashlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import Table, delete, or_, select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import session_scope
from app.ingestion import chunker, files, manifests, parser, source
from app.ingestion.graph import FileInfo, SymbolInfo, build_edges, ts_path_aliases
from app.models import Chunk, Edge, File, Package, Repository, Snapshot, Symbol
from app.rag import store
from app.rag.embeddings import embedding_text, get_embedder

log = logging.getLogger(__name__)

ProgressFn = Callable[[str, dict[str, Any]], None]
KEEP_SNAPSHOTS = 3
FILE_BATCH = 100


def _noop(stage: str, info: dict[str, Any]) -> None:  # pragma: no cover
    pass


def content_hash(model: str, header: str, content: str) -> str:
    return hashlib.sha256(f"{model}\n{embedding_text(header, content)}".encode()).hexdigest()


@dataclass
class FileAnalysis:
    """Everything derived from one file's text, computed before any database write."""

    parsed: parser.ParseResult | None
    drafts: list[chunker.ChunkDraft]
    deps: list[manifests.PackageDep]
    go_module: str | None


def _analyze_file(sf: files.SourceFile, text: str, max_chars: int) -> FileAnalysis:
    """CPU work (parse, chunk, manifests): runs outside any transaction so a slow file never holds
    the SQLite write lock that every other request needs."""
    parsed = parser.parse_source(text, sf.language) if parser.supported(sf.language) else None
    return FileAnalysis(
        parsed=parsed,
        drafts=chunker.chunk_file(sf.path, text, sf.language, sf.kind, parsed, max_chars),
        deps=manifests.parse_manifest(sf.path, text) if manifests.is_manifest(sf.path) else [],
        go_module=manifests.go_module_name(text) if sf.path == "go.mod" else None,
    )


def _persist_file(
    session: Session, snapshot_id: int, sf: files.SourceFile, text: str, model_name: str, a: FileAnalysis
) -> tuple[File, int, int]:
    parsed = a.parsed
    f = File(
        snapshot_id=snapshot_id,
        path=sf.path,
        language=sf.language,
        sha=files.sha256_text(text),
        size=sf.size,
        line_count=text.count("\n") + 1,
        kind=sf.kind,
        is_test=sf.is_test,
        content=text,
        imports=parsed.imports if parsed else [],
        namespace=parsed.namespace if parsed else None,
        parse_error=bool(parsed and parsed.error),
    )
    session.add(f)
    session.flush()

    sym_ids: dict[int, int] = {}
    n_symbols = 0
    if parsed:
        for psym, parent in parsed.walk():
            row = Symbol(
                snapshot_id=snapshot_id,
                file_id=f.id,
                parent_id=sym_ids.get(id(parent)) if parent is not None else None,
                kind=psym.kind,
                name=psym.name,
                qualified_name=psym.qualified_name,
                signature=psym.signature,
                docstring=psym.docstring,
                start_line=psym.start_line,
                end_line=psym.end_line,
                bases=psym.bases,
                calls=psym.calls,
            )
            session.add(row)
            session.flush()
            sym_ids[id(psym)] = row.id
            n_symbols += 1

    for d in a.drafts:
        session.add(
            Chunk(
                snapshot_id=snapshot_id,
                file_id=f.id,
                symbol_id=sym_ids.get(id(d.symbol)) if d.symbol is not None else None,
                chunk_type=d.chunk_type,
                start_line=d.start_line,
                end_line=d.end_line,
                header=d.header,
                content=d.content,
                content_hash=content_hash(model_name, d.header, d.content),
                token_estimate=d.token_estimate,
                search_text=chunker.code_search_text(d.header, d.content),
            )
        )
    return f, n_symbols, len(a.drafts)


def _build_graph(session: Session, snapshot_id: int, go_module: str | None) -> int:
    file_rows = session.execute(
        select(File.id, File.path, File.language, File.imports, File.namespace).where(
            File.snapshot_id == snapshot_id
        )
    ).all()
    sym_rows = session.execute(
        select(
            Symbol.id,
            Symbol.file_id,
            Symbol.name,
            Symbol.qualified_name,
            Symbol.kind,
            Symbol.bases,
            Symbol.calls,
        ).where(Symbol.snapshot_id == snapshot_id)
    ).all()
    pkg_rows = session.execute(
        select(Package.id, Package.name).where(Package.snapshot_id == snapshot_id)
    ).all()
    infos = [FileInfo(r.id, r.path, r.language, list(r.imports or []), r.namespace) for r in file_rows]
    syms = [
        SymbolInfo(
            r.id, r.file_id, r.name, r.qualified_name, r.kind, list(r.bases or []), list(r.calls or [])
        )
        for r in sym_rows
    ]
    pkg_ids: dict[str, int] = {}
    for r in pkg_rows:
        pkg_ids.setdefault(r.name, r.id)

    ts_configs = {
        r.path: r.content
        for r in session.execute(
            select(File.path, File.content).where(
                File.snapshot_id == snapshot_id,
                or_(File.path.like("%tsconfig%.json"), File.path.like("%jsconfig%.json")),
            )
        )
    }
    drafts = build_edges(infos, syms, set(pkg_ids), go_module, ts_path_aliases(ts_configs))
    rows = []
    for e in drafts:
        dst = pkg_ids[e.dst_key] if e.dst_type == "package" else e.dst_key  # type: ignore[index]
        rows.append(
            {
                "snapshot_id": snapshot_id,
                "edge_type": e.edge_type,
                "src_type": e.src_type,
                "src_id": e.src_key,
                "dst_type": e.dst_type,
                "dst_id": dst,
                "meta": dict(e.meta),
            }
        )
    if rows:
        session.execute(cast(Table, Edge.__table__).insert(), rows)
    return len(rows)


def _embed_snapshot(snapshot_id: int, progress: ProgressFn) -> dict[str, int | float]:
    embedder = get_embedder()
    with session_scope() as session:
        pending = session.execute(
            select(Chunk.id, Chunk.header, Chunk.content, Chunk.content_hash).where(
                Chunk.snapshot_id == snapshot_id, Chunk.embedding.is_(None)
            )
        ).all()
        hashes = list({r.content_hash for r in pending})
        reused: dict[str, Any] = {}
        for i in range(0, len(hashes), 1000):
            batch = hashes[i : i + 1000]
            for h, emb in session.execute(
                select(Chunk.content_hash, Chunk.embedding).where(
                    Chunk.content_hash.in_(batch), Chunk.embedding.is_not(None)
                )
            ).all():
                reused.setdefault(h, emb)
        for r in pending:
            if r.content_hash in reused:
                session.execute(
                    update(Chunk).where(Chunk.id == r.id).values(embedding=reused[r.content_hash])
                )

    todo = [r for r in pending if r.content_hash not in reused]
    total = len(todo)
    done = 0
    batch_size = 64
    t0 = time.perf_counter()
    for i in range(0, total, batch_size):
        batch = todo[i : i + batch_size]
        vecs = embedder.embed_documents([embedding_text(r.header, r.content) for r in batch])
        with session_scope() as session:
            for r, v in zip(batch, vecs, strict=True):
                session.execute(update(Chunk).where(Chunk.id == r.id).values(embedding=v))
        done += len(batch)
        progress("embedding", {"done": done, "total": total, "reused": len(pending) - total})
    return {
        "chunks_embedded": total,
        "chunks_reused": len(pending) - total,
        "embed_seconds": round(time.perf_counter() - t0, 2),
    }


def _prune_snapshots(session: Session, repo_id: int) -> None:
    ids = session.scalars(
        select(Snapshot.id).where(Snapshot.repo_id == repo_id).order_by(Snapshot.id.desc())
    ).all()
    old = ids[KEEP_SNAPSHOTS:]
    if old:
        session.execute(delete(Snapshot).where(Snapshot.id.in_(old)))
        for sid in old:
            store.invalidate(sid)


def _static_analysis(snapshot_id: int, progress: ProgressFn, stats: dict[str, Any]) -> None:
    """Deterministic architecture facts + fitness rules on every re-index. A failure here is logged
    and reported in the stats, but does not fail the ingestion (the index itself is fine)."""
    from app.analysis.facts import store_static

    progress("analysis", {})
    try:
        with session_scope() as session:
            row = store_static(session, snapshot_id)
            stats["analysis_ms"] = row.metrics.get("elapsed_ms")
            failing = [r for r in row.output.get("rules", []) if not r["passed"]]
            stats["rules_failing"] = len(failing)
    except Exception as e:  # noqa: BLE001
        log.exception("static analysis failed for snapshot %s", snapshot_id)
        stats["analysis_error"] = str(e)[:300]


def run_ingestion(repo_id: int, progress: ProgressFn = _noop, force: bool = False) -> dict[str, Any]:
    s = get_settings()
    t_start = time.perf_counter()
    model_name = s.embedding_model

    with session_scope() as session:
        repo = session.get(Repository, repo_id)
        if repo is None:
            raise ValueError(f"repository {repo_id} not found")
        repo.status, repo.error = "indexing", None
        src, src_type, branch = repo.source, repo.source_type, repo.branch
        current = session.get(Snapshot, repo.current_snapshot_id) if repo.current_snapshot_id else None
        current_sha = current.commit_sha if current and current.status == "ready" else None

    try:
        progress("checkout", {"source": src})
        checkout = source.obtain_checkout(repo_id, src, src_type, branch)
        if not force and checkout.commit_sha and checkout.commit_sha == current_sha:
            with session_scope() as session:
                repo = session.get(Repository, repo_id)
                assert repo is not None
                repo.status = "ready"
            return {"skipped": True, "reason": "commit already indexed", "commit_sha": current_sha}

        with session_scope() as session:
            snap = Snapshot(repo_id=repo_id, commit_sha=checkout.commit_sha, status="indexing")
            session.add(snap)
            session.flush()
            snapshot_id = snap.id
            if checkout.branch:
                repo = session.get(Repository, repo_id)
                assert repo is not None
                repo.branch = repo.branch or checkout.branch

        progress("discover", {})
        discovered = list(files.iter_source_files(checkout.path, s.max_file_bytes))
        total = len(discovered)
        n_files = n_symbols = n_chunks = 0
        langs: dict[str, int] = {}
        go_module: str | None = None
        t_parse = time.perf_counter()
        for i in range(0, total, FILE_BATCH):
            batch: list[tuple[files.SourceFile, str, FileAnalysis]] = []
            for sf in discovered[i : i + FILE_BATCH]:
                text = files.read_text(sf.abs_path)
                if text is not None:
                    batch.append((sf, text, _analyze_file(sf, text, s.max_chunk_chars)))
            with session_scope() as session:  # the write lock is held only while rows are written
                for sf, text, a in batch:
                    _, ns, nc = _persist_file(session, snapshot_id, sf, text, model_name, a)
                    go_module = go_module or a.go_module
                    for d in a.deps:
                        session.add(
                            Package(
                                snapshot_id=snapshot_id,
                                ecosystem=d.ecosystem,
                                name=d.name,
                                version=d.version,
                                scope=d.scope,
                                manifest_path=d.manifest_path,
                            )
                        )
                    n_files += 1
                    n_symbols += ns
                    n_chunks += nc
                    if sf.language:
                        langs[sf.language] = langs.get(sf.language, 0) + 1
            progress("parse", {"done": min(i + FILE_BATCH, total), "total": total})
        parse_seconds = round(time.perf_counter() - t_parse, 2)

        progress("graph", {})
        with session_scope() as session:
            n_edges = _build_graph(session, snapshot_id, go_module)
            n_packages = session.query(Package).filter(Package.snapshot_id == snapshot_id).count()

        embed_stats = _embed_snapshot(snapshot_id, progress)

        stats = {
            "files": n_files,
            "symbols": n_symbols,
            "chunks": n_chunks,
            "edges": n_edges,
            "packages": n_packages,
            "languages": dict(sorted(langs.items(), key=lambda kv: -kv[1])),
            "parse_seconds": parse_seconds,
            **embed_stats,
            "total_seconds": round(time.perf_counter() - t_start, 2),
            "embedding_model": model_name,
            "commit_sha": checkout.commit_sha,
        }
        with session_scope() as session:
            done = session.get(Snapshot, snapshot_id)
            repo = session.get(Repository, repo_id)
            assert done is not None and repo is not None
            done.status, done.stats, done.finished_at = "ready", stats, datetime.now(UTC)
            repo.status, repo.current_snapshot_id = "ready", snapshot_id
            session.flush()
            _prune_snapshots(session, repo_id)
        _static_analysis(snapshot_id, progress, stats)
        progress("done", stats)
        return stats
    except Exception as e:
        log.exception("ingestion failed for repo %s", repo_id)
        with session_scope() as session:
            repo = session.get(Repository, repo_id)
            if repo is not None:
                repo.status, repo.error = "failed", str(e)[:2000]
            session.execute(
                update(Snapshot)
                .where(Snapshot.repo_id == repo_id, Snapshot.status == "indexing")
                .values(status="failed")
            )
        raise
