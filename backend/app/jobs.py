"""SQLite-backed job queue. A job is claimed with one atomic `UPDATE ... RETURNING`."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import session_scope
from app.models import Job

log = logging.getLogger(__name__)

Handler = Callable[[Job, Callable[[str, dict[str, Any]], None]], dict[str, Any]]
HANDLERS: dict[str, Handler] = {}


def handler(kind: str) -> Callable[[Handler], Handler]:
    def deco(fn: Handler) -> Handler:
        HANDLERS[kind] = fn
        return fn

    return deco


def enqueue(session: Session, kind: str, payload: dict[str, Any]) -> Job:
    job = Job(kind=kind, payload=payload, status="queued", progress={})
    session.add(job)
    session.flush()
    return job


def _claim(session: Session) -> Job | None:
    # a single statement is atomic under SQLite's write lock, so two workers never claim the same job
    next_id = select(Job.id).where(Job.status == "queued").order_by(Job.id).limit(1).scalar_subquery()
    job_id = session.execute(
        update(Job)
        .where(Job.id == next_id, Job.status == "queued")
        .values(status="running", started_at=datetime.now(UTC), attempts=Job.attempts + 1)
        .returning(Job.id)
    ).scalar()
    return session.get(Job, job_id) if job_id is not None else None


def _set_progress(job_id: int, stage: str, info: dict[str, Any]) -> None:
    with session_scope() as session:
        session.execute(update(Job).where(Job.id == job_id).values(progress={"stage": stage, **info}))


def run_one() -> bool:
    """Claim and execute one job. Returns False if the queue was empty."""
    with session_scope() as session:
        job = _claim(session)
        if job is None:
            return False
        job_id, kind = job.id, job.kind
        session.expunge(job)

    fn = HANDLERS.get(kind)
    try:
        if fn is None:
            raise RuntimeError(f"no handler for job kind {kind!r}")
        result = fn(job, lambda stage, info: _set_progress(job_id, stage, info))
        with session_scope() as session:
            session.execute(
                update(Job)
                .where(Job.id == job_id)
                .values(status="done", result=result, finished_at=datetime.now(UTC))
            )
    except Exception as e:  # noqa: BLE001
        log.exception("job %s failed", job_id)
        with session_scope() as session:
            session.execute(
                update(Job)
                .where(Job.id == job_id)
                .values(status="failed", error=str(e)[:4000], finished_at=datetime.now(UTC))
            )
    return True


def recover_stale() -> None:
    """Jobs left 'running' by a crashed process go back to the queue."""
    with session_scope() as session:
        session.execute(update(Job).where(Job.status == "running").values(status="queued"))


class Worker:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        recover_stale()
        self._thread = threading.Thread(target=self.loop, name="job-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def loop(self) -> None:
        interval = get_settings().worker_poll_interval_s
        while not self._stop.is_set():
            try:
                if not run_one():
                    self._stop.wait(interval)
            except Exception:  # noqa: BLE001
                log.exception("worker loop error")
                time.sleep(interval)


# -- handlers -----------------------------------------------------------------------------------


@handler("ingest")
def _ingest(job: Job, progress: Callable[[str, dict[str, Any]], None]) -> dict[str, Any]:
    from app.ingestion.pipeline import run_ingestion

    return run_ingestion(int(job.payload["repo_id"]), progress, force=bool(job.payload.get("force")))


@handler("analyze")
def _analyze(job: Job, progress: Callable[[str, dict[str, Any]], None]) -> dict[str, Any]:
    """LLM architecture analysis of the repository's current snapshot (Stage 4)."""
    from app.analysis import interpret
    from app.models import Analysis

    analysis_id = int(job.payload["analysis_id"])
    with session_scope() as s:
        row = s.get(Analysis, analysis_id)
        if row is None:
            raise ValueError(f"analysis {analysis_id} not found")
        snapshot_id = row.snapshot_id
    try:
        report, metrics = interpret.run(snapshot_id, job.payload.get("model"), progress)
    except Exception as e:
        with session_scope() as s:
            row = s.get(Analysis, analysis_id)
            if row is not None:
                row.status, row.error = "failed", str(e)[:2000]
        raise
    with session_scope() as s:
        row = s.get(Analysis, analysis_id)
        assert row is not None
        row.status, row.output, row.metrics = "done", report, metrics
        row.model = row.model or get_settings().local_llm_model
        row.metrics["finished_at"] = datetime.now(UTC).isoformat()
    return {"analysis_id": analysis_id, **metrics}


@handler("requirements")
def _requirements(job: Job, progress: Callable[[str, dict[str, Any]], None]) -> dict[str, Any]:
    """Requirement → implementation plan for the repository's indexed snapshot (Stage 5)."""
    from app.models import RequirementPlan
    from app.requirements import graph

    plan_id = int(job.payload["plan_id"])
    with session_scope() as s:
        row = s.get(RequirementPlan, plan_id)
        if row is None:
            return {"plan_id": plan_id, "skipped": "deleted"}
        if row.snapshot_id is None:
            raise ValueError("the snapshot this plan was requested for no longer exists; re-run it")
        snapshot_id, text, source = row.snapshot_id, str(row.input.get("text", "")), dict(row.input)
    source.pop("text", None)
    try:
        output, metrics = graph.run(snapshot_id, text, job.payload.get("model"), progress, source)
    except Exception as e:
        with session_scope() as s:
            row = s.get(RequirementPlan, plan_id)
            if row is not None:
                row.status, row.error = "failed", str(e)[:2000]
        raise
    with session_scope() as s:
        row = s.get(RequirementPlan, plan_id)
        if row is None:
            return {"plan_id": plan_id, "skipped": "deleted"}
        metrics["finished_at"] = datetime.now(UTC).isoformat()
        row.status, row.output, row.metrics = "done", output, metrics
        row.model = row.model or get_settings().local_llm_model
    return {"plan_id": plan_id, **{k: v for k, v in metrics.items() if k != "finished_at"}}


@handler("review")
def _review(job: Job, progress: Callable[[str, dict[str, Any]], None]) -> dict[str, Any]:
    """Multi-agent review of a snapshot, a plan or a diff (Stage 6)."""
    from app.models import Review
    from app.review import graph

    review_id = int(job.payload["review_id"])
    with session_scope() as s:
        row = s.get(Review, review_id)
        if row is None:
            return {"review_id": review_id, "skipped": "deleted"}
        if row.snapshot_id is None:
            raise ValueError("the snapshot this review was requested for no longer exists; re-run it")
        repo_id, snapshot_id, spec = row.repo_id, row.snapshot_id, dict(row.target)
    try:
        output, metrics = graph.run(
            repo_id, snapshot_id, spec, job.payload.get("roles"), job.payload.get("model"), progress
        )
    except Exception as e:
        with session_scope() as s:
            row = s.get(Review, review_id)
            if row is not None:
                row.status, row.error = "failed", str(e)[:2000]
        raise
    with session_scope() as s:
        row = s.get(Review, review_id)
        if row is None:
            return {"review_id": review_id, "skipped": "deleted"}
        metrics["finished_at"] = datetime.now(UTC).isoformat()
        row.status, row.output, row.metrics = "done", output, metrics
        row.target = {**row.target, **{k: v for k, v in output["target"].items() if k.endswith("_sha")}}
        row.model = row.model or get_settings().local_llm_model
    return {"review_id": review_id, **{k: v for k, v in metrics.items() if k != "finished_at"}}
