"""Multi-agent review (Stage 6) of a snapshot, a requirements plan or a git diff.

POST   /repos/{id}/reviews                          start → {job_id, review_id}
GET    /repos/{id}/reviews                          reviews of the repository, newest first
GET    /repos/{id}/reviews/{review_id}              one review (includes job_id while running)
DELETE /repos/{id}/reviews/{review_id}
PUT    /repos/{id}/reviews/{review_id}/findings/{fid}   triage: accepted | rejected | open (+ note)
GET    /repos/{id}/reviews/{review_id}/report.md    Markdown export without rejected findings
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.repos import _repo, _snapshot_id
from app.api.schemas import FindingTriageIn, ReviewOut, ReviewStarted, ReviewStartIn, ReviewSummary
from app.core.db import get_session
from app.jobs import enqueue
from app.models import Job, RequirementPlan, Review
from app.review import render
from app.review import target as target_mod

router = APIRouter(prefix="/repos", tags=["reviews"])


def _review(session: Session, repo_id: int, review_id: int) -> Review:
    row = session.get(Review, review_id)
    if row is None or row.repo_id != repo_id:
        raise HTTPException(404, "review not found")
    return row


def _active_job(session: Session, review_id: int) -> int | None:
    return session.scalars(
        select(Job.id).where(
            Job.kind == "review",
            Job.status.in_(("queued", "running")),
            Job.payload["review_id"].as_integer() == review_id,
        )
    ).first()


def _stats(row: Review) -> dict[str, Any]:
    out = row.output or {}
    triage = row.triage or {}
    return {
        **out.get("stats", {}),
        "verdict": out.get("verdict"),
        "accepted": sum(1 for v in triage.values() if v.get("status") == "accepted"),
        "rejected": sum(1 for v in triage.values() if v.get("status") == "rejected"),
    }


@router.post("/{repo_id}/reviews", response_model=ReviewStarted, status_code=202)
def start(repo_id: int, body: ReviewStartIn, session: Session = Depends(get_session)) -> ReviewStarted:
    sid = _snapshot_id(_repo(session, repo_id))
    spec: dict[str, Any] = {"kind": body.target}
    if body.target == "plan":
        plan = session.get(RequirementPlan, body.plan_id or 0)
        if plan is None or plan.repo_id != repo_id:
            raise HTTPException(404, "plan not found")
        if plan.status != "done":
            raise HTTPException(409, f"the plan is {plan.status}")
        spec["plan_id"] = plan.id
        title = f"Plan: {plan.title}"
    elif body.target == "diff":
        try:
            base = target_mod.validate_ref(body.base or "")
            head = target_mod.validate_ref(body.head or "HEAD")
        except target_mod.TargetError as e:
            raise HTTPException(422, str(e)) from e
        spec |= {"base": base, "head": head}
        title = f"Diff: {base}…{head}"
    else:
        title = "Repository"
    roles = [r for r in target_mod.ROLES if r in (body.reviewers or target_mod.ROLES)]
    row = Review(
        repo_id=repo_id,
        snapshot_id=sid,
        target=spec,
        title=(body.title or title).strip()[:200],
        status="running",
        model=body.model,
        output={},
        metrics={},
        triage={},
    )
    session.add(row)
    session.flush()
    payload = {"repo_id": repo_id, "review_id": row.id, "model": body.model, "roles": roles}
    job = enqueue(session, "review", payload)
    return ReviewStarted(job_id=job.id, review_id=row.id)


@router.get("/{repo_id}/reviews", response_model=list[ReviewSummary])
def list_reviews(repo_id: int, session: Session = Depends(get_session)) -> list[ReviewSummary]:
    _repo(session, repo_id)
    rows = session.scalars(select(Review).where(Review.repo_id == repo_id).order_by(Review.id.desc())).all()
    out = []
    for r in rows:
        item = ReviewSummary.model_validate(r)
        item.stats = _stats(r)
        out.append(item)
    return out


@router.get("/{repo_id}/reviews/{review_id}", response_model=ReviewOut)
def get_review(repo_id: int, review_id: int, session: Session = Depends(get_session)) -> ReviewOut:
    row = _review(session, repo_id, review_id)
    out = ReviewOut.model_validate(row)
    out.stats = _stats(row)
    if row.status == "running":
        out.job_id = _active_job(session, row.id)
    return out


@router.delete("/{repo_id}/reviews/{review_id}", status_code=204)
def delete_review(repo_id: int, review_id: int, session: Session = Depends(get_session)) -> None:
    session.delete(_review(session, repo_id, review_id))


@router.put("/{repo_id}/reviews/{review_id}/findings/{fid}", response_model=dict[str, Any])
def triage_finding(
    repo_id: int, review_id: int, fid: str, body: FindingTriageIn, session: Session = Depends(get_session)
) -> dict[str, Any]:
    row = _review(session, repo_id, review_id)
    if fid not in {f["id"] for f in (row.output or {}).get("findings", [])}:
        raise HTTPException(404, "finding not found")
    triage = dict(row.triage or {})
    if body.status == "open" and not body.note:
        triage.pop(fid, None)
    else:
        triage[fid] = {"status": body.status, **({"note": body.note.strip()} if body.note else {})}
    row.triage = triage  # reassign: JSON columns do not track in-place changes
    return triage


@router.get("/{repo_id}/reviews/{review_id}/report.md", response_class=PlainTextResponse)
def export_markdown(
    repo_id: int, review_id: int, session: Session = Depends(get_session)
) -> PlainTextResponse:
    repo = _repo(session, repo_id)
    row = _review(session, repo_id, review_id)
    if row.status != "done":
        raise HTTPException(409, f"the review is {row.status}")
    md = render.markdown(row.title, repo.name, row.output, row.metrics, row.triage or {})
    slug = re.sub(r"[^A-Za-z0-9]+", "-", row.title).strip("-").lower()[:60] or "review"
    return PlainTextResponse(
        md,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="review-{slug}.md"'},
    )
