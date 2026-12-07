from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.api.schemas import (
    FileContent,
    FileDeps,
    FileEntry,
    FileRef,
    PackageOut,
    RepoCreate,
    RepoCreated,
    RepoDetail,
    RepoOut,
    SnapshotOut,
    SymbolOut,
)
from app.core.db import get_session
from app.ingestion import source
from app.jobs import enqueue
from app.models import Edge, File, Job, Package, Repository, Snapshot, Symbol
from app.rag import store

router = APIRouter(prefix="/repos", tags=["repositories"])


def _repo(session: Session, repo_id: int) -> Repository:
    repo = session.get(Repository, repo_id)
    if repo is None:
        raise HTTPException(404, "repository not found")
    return repo


def _snapshot_id(repo: Repository) -> int:
    if repo.current_snapshot_id is None:
        raise HTTPException(409, "repository has not been indexed yet")
    return repo.current_snapshot_id


def _active_job(session: Session, repo_id: int) -> Job | None:
    return session.scalars(
        select(Job)
        .where(
            Job.kind == "ingest",
            Job.status.in_(("queued", "running")),
            Job.payload["repo_id"].as_integer() == repo_id,
        )
        .order_by(Job.id.desc())
    ).first()


@router.get("", response_model=list[RepoOut])
def list_repos(session: Session = Depends(get_session)) -> list[Repository]:
    return list(session.scalars(select(Repository).order_by(Repository.id.desc())))


@router.post("", response_model=RepoCreated, status_code=201)
def create_repo(body: RepoCreate, session: Session = Depends(get_session)) -> RepoCreated:
    try:
        source_type = source.classify_source(body.source)
    except source.SourceError as e:
        raise HTTPException(422, str(e)) from e
    repo = Repository(
        name=body.name or source.default_name(body.source),
        source=body.source.strip(),
        source_type=source_type,
        branch=body.branch,
        status="pending",
    )
    session.add(repo)
    session.flush()
    job = enqueue(session, "ingest", {"repo_id": repo.id})
    return RepoCreated(repo=RepoOut.model_validate(repo), job_id=job.id)


@router.get("/{repo_id}", response_model=RepoDetail)
def get_repo(repo_id: int, session: Session = Depends(get_session)) -> RepoDetail:
    repo = _repo(session, repo_id)
    snap = session.get(Snapshot, repo.current_snapshot_id) if repo.current_snapshot_id else None
    job = _active_job(session, repo_id)
    return RepoDetail(
        **RepoOut.model_validate(repo).model_dump(),
        snapshot=SnapshotOut.model_validate(snap) if snap else None,
        active_job_id=job.id if job else None,
    )


@router.post("/{repo_id}/reindex", response_model=RepoCreated)
def reindex(repo_id: int, force: bool = False, session: Session = Depends(get_session)) -> RepoCreated:
    repo = _repo(session, repo_id)
    existing = _active_job(session, repo_id)
    if existing:
        return RepoCreated(repo=RepoOut.model_validate(repo), job_id=existing.id)
    job = enqueue(session, "ingest", {"repo_id": repo.id, "force": force})
    return RepoCreated(repo=RepoOut.model_validate(repo), job_id=job.id)


@router.delete("/{repo_id}", status_code=204)
def delete_repo(repo_id: int, session: Session = Depends(get_session)) -> None:
    repo = _repo(session, repo_id)
    if repo.source_type == "git_url":
        source.remove_checkout(repo.id)
    snapshot_ids = session.scalars(select(Snapshot.id).where(Snapshot.repo_id == repo.id)).all()
    repo.current_snapshot_id = None
    session.flush()
    session.delete(repo)  # snapshots, files, chunks, ... go via ON DELETE CASCADE
    for sid in snapshot_ids:
        store.invalidate(sid)


@router.get("/{repo_id}/files", response_model=list[FileEntry])
def list_files(repo_id: int, session: Session = Depends(get_session)) -> list[FileEntry]:
    snap_id = _snapshot_id(_repo(session, repo_id))
    rows = session.execute(
        select(File.path, File.language, File.kind, File.size, File.line_count, File.is_test)
        .where(File.snapshot_id == snap_id)
        .order_by(File.path)
    ).all()
    return [FileEntry(**r._mapping) for r in rows]


def _file(session: Session, snap_id: int, path: str) -> File:
    f = session.scalars(select(File).where(File.snapshot_id == snap_id, File.path == path)).first()
    if f is None:
        raise HTTPException(404, "file not found in the indexed snapshot")
    return f


@router.get("/{repo_id}/file", response_model=FileContent)
def get_file(repo_id: int, path: str = Query(...), session: Session = Depends(get_session)) -> FileContent:
    snap_id = _snapshot_id(_repo(session, repo_id))
    f = _file(session, snap_id, path)
    syms = session.scalars(select(Symbol).where(Symbol.file_id == f.id).order_by(Symbol.start_line)).all()
    return FileContent(
        path=f.path,
        language=f.language,
        kind=f.kind,
        line_count=f.line_count,
        content=f.content,
        symbols=[SymbolOut.model_validate(s) for s in syms],
    )


@router.get("/{repo_id}/file/deps", response_model=FileDeps)
def file_deps(repo_id: int, path: str = Query(...), session: Session = Depends(get_session)) -> FileDeps:
    snap_id = _snapshot_id(_repo(session, repo_id))
    f = _file(session, snap_id, path)
    out_rows = session.execute(
        select(File.path, Edge.meta)
        .join(File, and_(File.id == Edge.dst_id, Edge.dst_type == "file"))
        .where(
            Edge.snapshot_id == snap_id,
            Edge.edge_type == "imports",
            Edge.src_type == "file",
            Edge.src_id == f.id,
        )
    ).all()
    in_rows = session.execute(
        select(File.path, Edge.meta)
        .join(File, and_(File.id == Edge.src_id, Edge.src_type == "file"))
        .where(
            Edge.snapshot_id == snap_id,
            Edge.edge_type == "imports",
            Edge.dst_type == "file",
            Edge.dst_id == f.id,
        )
    ).all()
    pkg_rows = session.execute(
        select(Package.name, Edge.meta)
        .join(Package, Package.id == Edge.dst_id)
        .where(Edge.snapshot_id == snap_id, Edge.edge_type == "depends_on", Edge.src_id == f.id)
    ).all()
    resolved_specs = {(m or {}).get("spec") for _, m in [*out_rows, *pkg_rows]}
    return FileDeps(
        path=f.path,
        imports=[FileRef(path=p, spec=(m or {}).get("spec")) for p, m in out_rows],
        imported_by=[FileRef(path=p, spec=(m or {}).get("spec")) for p, m in in_rows],
        packages=sorted({p for p, _ in pkg_rows}),
        unresolved=[i for i in (f.imports or []) if i not in resolved_specs],
    )


@router.get("/{repo_id}/symbols", response_model=list[SymbolOut])
def search_symbols(
    repo_id: int, q: str = Query(..., min_length=1), limit: int = 50, session: Session = Depends(get_session)
) -> list[Symbol]:
    snap_id = _snapshot_id(_repo(session, repo_id))
    return list(
        session.scalars(
            select(Symbol)
            .where(Symbol.snapshot_id == snap_id, Symbol.name.ilike(f"%{q}%"))
            .order_by(Symbol.name)
            .limit(min(limit, 200))
        )
    )


@router.get("/{repo_id}/packages", response_model=list[PackageOut])
def list_packages(repo_id: int, session: Session = Depends(get_session)) -> list[Package]:
    snap_id = _snapshot_id(_repo(session, repo_id))
    return list(
        session.scalars(
            select(Package).where(Package.snapshot_id == snap_id).order_by(Package.ecosystem, Package.name)
        )
    )
