"""Architecture analysis: static facts, fitness rules, LLM reports and the Markdown export.

GET    /repos/{id}/analysis/facts         deterministic facts (computed on demand if missing)
POST   /repos/{id}/analysis               start an LLM analysis job → {job_id, analysis_id}
GET    /repos/{id}/analysis               latest report for the current snapshot (404 if none)
GET    /repos/{id}/analysis/report.md     Markdown export (facts + latest report)
GET    /repos/{id}/rules                  fitness rules
POST   /repos/{id}/rules                  add a rule (validated)
POST   /repos/{id}/rules/check            dry-run a rule without saving it
DELETE /repos/{id}/rules/{rule_id}
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.analysis import facts as facts_mod
from app.analysis import report as report_mod
from app.analysis import rules as rules_mod
from app.api.repos import _repo, _snapshot_id
from app.api.schemas import (
    AnalysisReportOut,
    AnalysisStarted,
    AnalysisStartIn,
    RuleCheckOut,
    RuleIn,
    RuleOut,
)
from app.core.db import get_session
from app.jobs import enqueue
from app.models import Analysis, ArchRule, Job

router = APIRouter(prefix="/repos", tags=["analysis"])


@router.get("/{repo_id}/analysis/facts")
def get_facts(repo_id: int, session: Session = Depends(get_session)) -> dict[str, Any]:
    sid = _snapshot_id(_repo(session, repo_id))
    return facts_mod.get_or_compute(session, sid)


def _active_analysis_job(session: Session, analysis_id: int) -> int | None:
    return session.scalars(
        select(Job.id).where(
            Job.kind == "analyze",
            Job.status.in_(("queued", "running")),
            Job.payload["analysis_id"].as_integer() == analysis_id,
        )
    ).first()


@router.post("/{repo_id}/analysis", response_model=AnalysisStarted, status_code=202)
def start_analysis(
    repo_id: int, body: AnalysisStartIn | None = None, session: Session = Depends(get_session)
) -> AnalysisStarted:
    sid = _snapshot_id(_repo(session, repo_id))
    running = facts_mod.latest(session, sid, "report")
    if running is not None and running.status == "running":
        job_id = _active_analysis_job(session, running.id)
        if job_id is not None:
            return AnalysisStarted(job_id=job_id, analysis_id=running.id)
    row = Analysis(
        snapshot_id=sid,
        kind="report",
        status="running",
        model=body.model if body else None,
        output={},
        metrics={},
    )
    session.add(row)
    session.flush()
    job = enqueue(
        session, "analyze", {"repo_id": repo_id, "analysis_id": row.id, "model": body.model if body else None}
    )
    return AnalysisStarted(job_id=job.id, analysis_id=row.id)


@router.get("/{repo_id}/analysis", response_model=AnalysisReportOut)
def get_analysis(repo_id: int, session: Session = Depends(get_session)) -> AnalysisReportOut:
    sid = _snapshot_id(_repo(session, repo_id))
    row = facts_mod.latest(session, sid, "report")
    if row is None:
        raise HTTPException(404, "no analysis for the current snapshot yet")
    out = AnalysisReportOut.model_validate(row)
    if row.status == "running":
        out.job_id = _active_analysis_job(session, row.id)
    return out


@router.get("/{repo_id}/analysis/report.md", response_class=PlainTextResponse)
def export_markdown(repo_id: int, session: Session = Depends(get_session)) -> PlainTextResponse:
    repo = _repo(session, repo_id)
    sid = _snapshot_id(repo)
    f = facts_mod.get_or_compute(session, sid)
    row = session.scalars(
        select(Analysis)
        .where(Analysis.snapshot_id == sid, Analysis.kind == "report", Analysis.status == "done")
        .order_by(Analysis.id.desc())
    ).first()
    md = report_mod.render(repo.name, f, row.output if row else None, row.metrics if row else None)
    filename = f"architecture-{repo.name}.md".replace('"', "")
    return PlainTextResponse(
        md,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ------------------------------------------------------------------------------------- rules


@router.get("/{repo_id}/rules", response_model=list[RuleOut])
def list_rules(repo_id: int, session: Session = Depends(get_session)) -> list[ArchRule]:
    _repo(session, repo_id)
    return list(session.scalars(select(ArchRule).where(ArchRule.repo_id == repo_id).order_by(ArchRule.id)))


def _check(session: Session, repo_id: int, text: str) -> RuleCheckOut:
    try:
        rule = rules_mod.parse_rule(text)
    except rules_mod.RuleError as e:
        raise HTTPException(422, str(e)) from e
    repo = _repo(session, repo_id)
    if repo.current_snapshot_id is None:
        return RuleCheckOut(rule=rule.text, kind=rule.kind, passed=True, violation_count=0, violations=[])
    imports, pkgs = facts_mod.graph_inputs(session, repo.current_snapshot_id)
    return RuleCheckOut(**rule.check(imports, pkgs))


@router.post("/{repo_id}/rules/check", response_model=RuleCheckOut)
def check_rule(repo_id: int, body: RuleIn, session: Session = Depends(get_session)) -> RuleCheckOut:
    return _check(session, repo_id, body.text)


@router.post("/{repo_id}/rules", response_model=RuleOut, status_code=201)
def add_rule(repo_id: int, body: RuleIn, session: Session = Depends(get_session)) -> ArchRule:
    _check(session, repo_id, body.text)  # validates (422 on a bad rule)
    row = ArchRule(repo_id=repo_id, text=rules_mod.parse_rule(body.text).text)
    session.add(row)
    session.flush()
    return row


@router.delete("/{repo_id}/rules/{rule_id}", status_code=204)
def delete_rule(repo_id: int, rule_id: int, session: Session = Depends(get_session)) -> None:
    row = session.get(ArchRule, rule_id)
    if row is None or row.repo_id != repo_id:
        raise HTTPException(404, "rule not found")
    session.delete(row)
