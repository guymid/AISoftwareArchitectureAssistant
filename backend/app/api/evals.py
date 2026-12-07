"""Evaluation dashboard (Stage 7): stored runs, the CI gate baseline, judge calibration labels.

GET /evals                  every run's headline metrics, the gate baseline, judge agreement
GET /evals/runs/{run_id}    one stored result file, as written by its runner
GET /evals/labels           the judge calibration set, blind (what a human labeller may see)
PUT /evals/labels/{item_id} store or clear one human label

Results are read from backend/evals/results (files the eval runners write); nothing here runs a
model. Run ids are looked up among the stored files, never used as a path.
"""

from __future__ import annotations

import json
import threading
from typing import Any

from fastapi import APIRouter, HTTPException

from app.api.schemas import (
    EvalMetric,
    EvalOverview,
    EvalRun,
    GateMetric,
    GateOut,
    JudgeAgreement,
    JudgeCalibration,
    JudgePair,
    LabelIn,
    LabelItem,
)

router = APIRouter(prefix="/evals", tags=["evals"])
_label_lock = threading.Lock()


def _gate() -> GateOut | None:
    from evals.registry import METRICS
    from evals.run_gate import BASELINE, BASELINE_TOLERANCE, CASSETTES, FLOORS

    if not BASELINE.exists():
        return None
    b = json.loads(BASELINE.read_text(encoding="utf-8"))
    pipelines = list(b["summary"])
    metrics = []
    for key, op, floor in FLOORS[pipelines[0]]:
        mk = "abstention_accuracy" if key == "abstention_accuracy_unanswerable" else key
        metrics.append(
            GateMetric(
                key=mk,
                label=METRICS.get(mk, (mk,))[0],
                op=op,  # type: ignore[arg-type]
                floor=floor,
                values={p: b["summary"][p].get(key) for p in pipelines},
            )
        )
    return GateOut(
        dataset=b["meta"]["dataset"],
        model=b["meta"]["model"],
        recorded_at=b["meta"]["timestamp"],
        tolerance=BASELINE_TOLERANCE,
        pipelines=pipelines,
        metrics=metrics,
        recordings=sum(1 for _ in CASSETTES.rglob("*.json")) if CASSETTES.exists() else 0,
    )


def _judge() -> JudgeCalibration | None:
    from evals import calibrate_judge

    items = calibrate_judge.load_items()
    if not items:
        return None
    cal = calibrate_judge.calibration(items, calibrate_judge.load_human())
    return JudgeCalibration(
        set=cal["set"],
        items=cal["items"],
        perturbed=cal["perturbed"],
        labelled=cal["labelled"],
        human_distribution=cal["human_distribution"],
        judges=[
            JudgeAgreement(judge=j, **{k: v for k, v in s.items() if k in JudgeAgreement.model_fields})
            for j, s in cal["judges"].items()
        ],
        judge_pairs=[JudgePair(**p) for p in cal["judge_pairs"]],
    )


@router.get("", response_model=EvalOverview)
def overview() -> EvalOverview:
    from evals.registry import METRICS, all_runs

    return EvalOverview(
        metrics=[
            EvalMetric(key=k, label=label, higher_is_better=hib, unit=unit)  # type: ignore[arg-type]
            for k, (label, hib, unit) in METRICS.items()
        ],
        runs=[EvalRun(**r.to_dict()) for r in all_runs()],
        gate=_gate(),
        judge=_judge(),
    )


@router.get("/runs/{run_id}")
def run_detail(run_id: str) -> dict[str, Any]:
    from evals.registry import result_path

    path = result_path(run_id)
    if path is None:
        raise HTTPException(404, "run not found")
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


@router.get("/labels", response_model=list[LabelItem])
def labels() -> list[dict[str, Any]]:
    from evals import calibrate_judge

    return calibrate_judge.blind_items()


@router.put("/labels/{item_id}", response_model=LabelItem)
def put_label(item_id: str, body: LabelIn) -> dict[str, Any]:
    from evals import calibrate_judge

    with _label_lock:
        known = {i["id"] for i in calibrate_judge.load_items()}
        if item_id not in known:
            raise HTTPException(404, "label item not found")
        calibrate_judge.save_human_label(item_id, body.label, body.note)
        return next(i for i in calibrate_judge.blind_items() if i["id"] == item_id)
