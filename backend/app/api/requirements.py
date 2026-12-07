"""Requirements analysis: a business requirement → a reviewed implementation plan (Stage 5).

POST   /repos/{id}/requirements                       start → {job_id, plan_id} (text or issue URL)
GET    /repos/{id}/requirements                       plans of the repository, newest first
GET    /repos/{id}/requirements/{plan_id}             one plan (includes job_id while running)
DELETE /repos/{id}/requirements/{plan_id}
PUT    /repos/{id}/requirements/{plan_id}/tasks/{task_id}   tick a task on the checklist
GET    /repos/{id}/requirements/{plan_id}/plan.md     Markdown export
GET    /repos/{id}/requirements/{plan_id}/issues.json one GitHub issue per task (not posted)
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.repos import _repo, _snapshot_id
from app.api.schemas import (
    RequirementPlanOut,
    RequirementPlanSummary,
    RequirementStarted,
    RequirementStartIn,
    TaskDoneIn,
)
from app.core.db import get_session
from app.jobs import enqueue
from app.models import Job, RequirementPlan
from app.requirements import issues as issues_mod
from app.requirements import render

router = APIRouter(prefix="/repos", tags=["requirements"])


def _plan(session: Session, repo_id: int, plan_id: int) -> RequirementPlan:
    row = session.get(RequirementPlan, plan_id)
    if row is None or row.repo_id != repo_id:
        raise HTTPException(404, "plan not found")
    return row


def _active_job(session: Session, plan_id: int) -> int | None:
    return session.scalars(
        select(Job.id).where(
            Job.kind == "requirements",
            Job.status.in_(("queued", "running")),
            Job.payload["plan_id"].as_integer() == plan_id,
        )
    ).first()


def _stats(row: RequirementPlan) -> dict[str, Any]:
    review = (row.output or {}).get("review") or {}
    plan = (row.output or {}).get("plan") or {}
    return {
        **review.get("stats", {}),
        "passed": review.get("passed"),
        "total_hours": plan.get("total_hours"),
        "done_tasks": len(row.done_tasks or []),
    }


def _title(body: RequirementStartIn, text: str) -> str:
    if body.title and body.title.strip():
        return body.title.strip()[:200]
    first = next((ln.strip(" #*-") for ln in text.splitlines() if ln.strip(" #*-")), "Requirement")
    return (first[:117] + "…") if len(first) > 120 else first


@router.post("/{repo_id}/requirements", response_model=RequirementStarted, status_code=202)
def start(
    repo_id: int, body: RequirementStartIn, session: Session = Depends(get_session)
) -> RequirementStarted:
    sid = _snapshot_id(_repo(session, repo_id))
    source: dict[str, Any] = {}
    text = (body.text or "").strip()
    if body.issue_url:
        try:
            issue = issues_mod.fetch_issue(body.issue_url)
        except issues_mod.IssueError as e:
            raise HTTPException(422, str(e)) from e
        source = {"source_url": issue.url}
        text = f"{issue.text}\n\n{text}".strip() if text else issue.text
        if not body.title:
            body.title = issue.title
    if not text:
        raise HTTPException(422, "the requirement is empty")
    row = RequirementPlan(
        repo_id=repo_id,
        snapshot_id=sid,
        title=_title(body, text),
        input={"text": text, **source},
        status="running",
        model=body.model,
        output={},
        metrics={},
        done_tasks=[],
    )
    session.add(row)
    session.flush()
    job = enqueue(session, "requirements", {"repo_id": repo_id, "plan_id": row.id, "model": body.model})
    return RequirementStarted(job_id=job.id, plan_id=row.id)


@router.get("/{repo_id}/requirements", response_model=list[RequirementPlanSummary])
def list_plans(repo_id: int, session: Session = Depends(get_session)) -> list[RequirementPlanSummary]:
    _repo(session, repo_id)
    rows = session.scalars(
        select(RequirementPlan).where(RequirementPlan.repo_id == repo_id).order_by(RequirementPlan.id.desc())
    ).all()
    out = []
    for r in rows:
        item = RequirementPlanSummary.model_validate(r)
        item.stats = _stats(r)
        out.append(item)
    return out


@router.get("/{repo_id}/requirements/{plan_id}", response_model=RequirementPlanOut)
def get_plan(repo_id: int, plan_id: int, session: Session = Depends(get_session)) -> RequirementPlanOut:
    row = _plan(session, repo_id, plan_id)
    out = RequirementPlanOut.model_validate(row)
    out.stats = _stats(row)
    if row.status == "running":
        out.job_id = _active_job(session, row.id)
    return out


@router.delete("/{repo_id}/requirements/{plan_id}", status_code=204)
def delete_plan(repo_id: int, plan_id: int, session: Session = Depends(get_session)) -> None:
    session.delete(_plan(session, repo_id, plan_id))


@router.put("/{repo_id}/requirements/{plan_id}/tasks/{task_id}", response_model=list[str])
def set_task_done(
    repo_id: int, plan_id: int, task_id: str, body: TaskDoneIn, session: Session = Depends(get_session)
) -> list[str]:
    row = _plan(session, repo_id, plan_id)
    known = {t["id"] for t in (row.output or {}).get("plan", {}).get("tasks", [])}
    if task_id not in known:
        raise HTTPException(404, "task not found")
    done = [t for t in row.done_tasks or [] if t != task_id]
    if body.done:
        done.append(task_id)
    row.done_tasks = sorted(done, key=lambda t: (len(t), t))
    return row.done_tasks


def _filename(title: str, ext: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", title).strip("-").lower()[:60] or "plan"
    return f"plan-{slug}.{ext}"


def _done(row: RequirementPlan) -> RequirementPlan:
    if row.status != "done":
        raise HTTPException(409, f"the plan is {row.status}")
    return row


@router.get("/{repo_id}/requirements/{plan_id}/plan.md", response_class=PlainTextResponse)
def export_markdown(repo_id: int, plan_id: int, session: Session = Depends(get_session)) -> PlainTextResponse:
    repo = _repo(session, repo_id)
    row = _done(_plan(session, repo_id, plan_id))
    md = render.markdown(row.title, repo.name, row.output, row.metrics, list(row.done_tasks or []))
    return PlainTextResponse(
        md,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{_filename(row.title, "md")}"'},
    )


@router.get("/{repo_id}/requirements/{plan_id}/issues.json")
def export_issues(repo_id: int, plan_id: int, session: Session = Depends(get_session)) -> JSONResponse:
    row = _done(_plan(session, repo_id, plan_id))
    return JSONResponse(
        render.github_issues(row.title, row.output),
        headers={"Content-Disposition": f'attachment; filename="{_filename(row.title, "issues.json")}"'},
    )
