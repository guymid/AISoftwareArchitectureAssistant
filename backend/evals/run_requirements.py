"""Requirements analysis evaluation (Stage 5 exit): 10 requirement cases with expected affected
files, over the three reference repositories.

    uv run python -m evals.run_requirements                     # all cases
    uv run python -m evals.run_requirements --case pc-pet-weight --no-write-md
    uv run python -m evals.run_requirements --rescore PATH      # re-score a saved run

Per case (`evals/datasets/req_v1.json`): `must` lists the existing files that must change, `may`
the files that may reasonably change, `new_under` where new files belong.

* **Predicted files** = existing files the output says will change: affected files marked
  `modify` plus every `modify`/`delete` change in the plan. Unverified paths are included, so an
  invented path lowers precision.
* **File recall** = predicted ∩ must / must. **File precision** = predicted ∩ (must ∪ may) /
  predicted. A file outside both lists counts against precision even if a reviewer might accept
  it, so precision is a lower bound.
* **Reference existence rate** (the hallucination measure) = existing files and symbols the final
  plan names that are in the index (`review.stats.symbol_existence_rate`). The first draft's rate
  is reported too: the difference is what the reviewer loop fixed.
* **Requirement coverage** = requirements implemented by at least one task.
* **New-file placement** = created files under an expected directory (cases with `new_under`).

`self` is re-indexed first (its working tree changes as the project grows). Results are stored as
plans in the eval DB so they can be opened in the UI, and saved in full under `results/`.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from statistics import mean
from typing import Any

from evals import harness
from evals.run_arch import _setup, ensure_indexed

DATASET = Path(__file__).parent / "datasets" / "req_v1.json"


def predicted_files(out: dict[str, Any]) -> list[str]:
    files = {a["path"] for a in out.get("affected", []) if a.get("change") == "modify"}
    for t in out.get("plan", {}).get("tasks", []):
        for c in t.get("changes", []):
            if c.get("action") in ("modify", "delete"):
                files.add(c["path"])
    return sorted(files)


def score(case: dict[str, Any], out: dict[str, Any]) -> dict[str, Any]:
    pred = set(predicted_files(out))
    must, may = set(case["must"]), set(case.get("may", []))
    hit_must = pred & must
    ok = pred & (must | may)
    stats = out.get("review", {}).get("stats", {})
    history = out.get("review", {}).get("history", [])
    created = [
        c["path"]
        for t in out.get("plan", {}).get("tasks", [])
        for c in t.get("changes", [])
        if c.get("action") == "create"
    ]
    placement = None
    if case.get("new_under"):
        placement = (
            sum(1 for p in created if any(p.startswith(d) for d in case["new_under"])) / len(created)
            if created
            else 0.0
        )
    recall = len(hit_must) / len(must) if must else None
    precision = len(ok) / len(pred) if pred else None
    f1 = 2 * recall * precision / (recall + precision) if recall and precision else 0.0
    return {
        "file_recall": round(recall, 3) if recall is not None else None,
        "file_precision": round(precision, 3) if precision is not None else None,
        "file_f1": round(f1, 3),
        "missed": sorted(must - pred),
        "unexpected": sorted(pred - must - may),
        "predicted": sorted(pred),
        "existence_rate": stats.get("symbol_existence_rate"),
        "existence_rate_first_draft": history[0].get("symbol_existence_rate") if history else None,
        "refs": f"{stats.get('files_verified', 0) + stats.get('symbols_verified', 0)}/"
        f"{stats.get('files_referenced', 0) + stats.get('symbols_referenced', 0)}",
        "coverage": round(stats["requirements_covered"] / stats["requirements"], 3)
        if stats.get("requirements")
        else None,
        "review_passed": bool(out.get("review", {}).get("passed")),
        "review_rounds": out.get("review", {}).get("rounds"),
        "tasks": stats.get("tasks"),
        "created": created,
        "placement": round(placement, 3) if placement is not None else None,
    }


def _mean(xs: list[float | None]) -> float | None:
    vals = [x for x in xs if x is not None]
    return mean(vals) if vals else None


def render_md(run: dict[str, Any]) -> str:
    meta, rows = run["meta"], run["cases"]
    cfg = meta["config"]
    lines = [
        "## Requirements → plan (reference repositories)",
        "",
        f"Dataset `{meta['dataset']}` ({len(rows)} cases written by Claude from reading the code, "
        f"`human_verified: false`), local model `{cfg['model']}`, prompt `{cfg['prompt_version']}`. "
        f"Run {meta['timestamp'][:16]}, git `{meta.get('git_sha') or 'uncommitted'}`. "
        "Full outputs: `backend/evals/results/req-*.json`.",
        "",
        "| Case | Repository | File recall | File precision | Refs exist (final) | Refs exist (1st draft) | "
        "Reqs covered | Review | New-file placement | Tasks | Time | Tokens |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        s, m = r["score"], r["metrics"]
        tokens = m.get("prompt_tokens", 0) + m.get("completion_tokens", 0)
        cells = [
            r["id"],
            r["repo"],
            harness.fmt(s["file_recall"], 2),
            harness.fmt(s["file_precision"], 2),
            f"{harness.fmt(s['existence_rate'], 2)} ({s['refs']})",
            harness.fmt(s["existence_rate_first_draft"], 2),
            harness.fmt(s["coverage"], 2),
            f"{'pass' if s['review_passed'] else 'fail'} ({s['review_rounds']})",
            harness.fmt(s["placement"], 2) if s["placement"] is not None else "–",
            str(s["tasks"]),
            f"{m.get('elapsed_ms', 0) / 1000:.0f} s",
            f"{tokens:,}",
        ]
        lines.append("| " + " | ".join(cells) + " |")
    sc = [r["score"] for r in rows]
    lines.append(
        f"| **mean** | | {harness.fmt(_mean([s['file_recall'] for s in sc]), 2)} | "
        f"{harness.fmt(_mean([s['file_precision'] for s in sc]), 2)} | "
        f"{harness.fmt(_mean([s['existence_rate'] for s in sc]), 3)} | "
        f"{harness.fmt(_mean([s['existence_rate_first_draft'] for s in sc]), 3)} | "
        f"{harness.fmt(_mean([s['coverage'] for s in sc]), 2)} | "
        f"{sum(s['review_passed'] for s in sc)}/{len(sc)} pass | "
        f"{harness.fmt(_mean([s['placement'] for s in sc]), 2)} | | "
        f"{_mean([r['metrics'].get('elapsed_ms', 0) / 1000 for r in rows]) or 0:.0f} s | |"
    )
    lines += ["", "Missed and unexpected files per case:", ""]
    for r in rows:
        s = r["score"]
        missed = ", ".join(f"`{p}`" for p in s["missed"]) or "none"
        extra = ", ".join(f"`{p}`" for p in s["unexpected"]) or "none"
        lines.append(f"- **{r['id']}**: missed {missed}; outside the lists {extra}.")
    return "\n".join(lines)


def _title(case: dict[str, Any]) -> str:
    return f"[eval {case['id']}] {case['requirement'][:80]}"


def store_plan(
    snapshot_id: int, case: dict[str, Any], out: dict[str, Any], metrics: dict, model: str
) -> None:
    """Save like the app's job does, so the plan can be opened in the UI (API on the eval DB)."""
    from app.core.db import session_scope
    from app.models import RequirementPlan, Snapshot

    with session_scope() as s:
        snap = s.get(Snapshot, snapshot_id)
        assert snap is not None
        s.add(
            RequirementPlan(
                repo_id=snap.repo_id,
                snapshot_id=snapshot_id,
                title=_title(case),
                input={"text": case["requirement"]},
                status="done",
                model=model,
                output=out,
                metrics=metrics,
                done_tasks=[],
            )
        )


def stored_plan(snapshot_id: int, case: dict[str, Any], prompt_version: str) -> tuple[dict, dict] | None:
    """(output, metrics) of a plan already stored for this case, snapshot and prompt (--resume)."""
    from sqlalchemy import select

    from app.core.db import session_scope
    from app.models import RequirementPlan

    with session_scope() as s:
        rows = s.scalars(
            select(RequirementPlan)
            .where(RequirementPlan.snapshot_id == snapshot_id, RequirementPlan.title == _title(case))
            .order_by(RequirementPlan.id.desc())
        ).all()
        for r in rows:
            if r.status == "done" and r.output.get("prompt_version") == prompt_version:
                return r.output, r.metrics
    return None


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", type=Path, default=harness.DEFAULT_DB)
    ap.add_argument("--case", action="append", help="only these case ids")
    ap.add_argument("--rescore", type=Path, help="re-score a saved run against the current dataset")
    ap.add_argument("--model")
    ap.add_argument("--no-reindex-self", action="store_true")
    ap.add_argument("--no-write-md", action="store_true")
    ap.add_argument(
        "--resume",
        action="store_true",
        help="reuse plans already stored for a case (same snapshot and prompt)",
    )
    a = ap.parse_args()
    dataset = json.loads(DATASET.read_text(encoding="utf-8"))
    cases = [c for c in dataset["cases"] if not a.case or c["id"] in a.case]

    if a.rescore:
        run = json.loads(a.rescore.read_text(encoding="utf-8"))
        by_id = {c["id"]: c for c in dataset["cases"]}
        for r in run["cases"]:
            r["score"] = score(by_id[r["id"]], r["output"])
        a.rescore.write_text(json.dumps(run, indent=1), encoding="utf-8")
        md = render_md(run)
        print(md)
        if not a.no_write_md:
            harness.update_results_md("requirements", md)
        return

    _setup(a.db)
    from app.core.config import get_settings
    from app.requirements import graph

    needed = {c["repo"] for c in cases}
    specs = {r["name"]: r for r in dataset["repos"] if r["name"] in needed}
    snaps = {
        name: ensure_indexed(spec, bool(spec.get("reindex")) and not a.no_reindex_self)
        for name, spec in specs.items()
    }
    model = a.model or get_settings().local_llm_model
    results = []
    for case in cases:
        sid = snaps[case["repo"]]
        prior = stored_plan(sid, case, graph.PROMPT_VERSION) if a.resume else None
        if prior is not None:
            out, metrics = prior
            print(f"[{case['id']}] reusing the stored plan for snapshot {sid}", flush=True)
        else:
            print(f"[{case['id']}] planning on snapshot {sid} …", flush=True)
            out, metrics = graph.run(sid, case["requirement"], a.model)
            store_plan(sid, case, out, metrics, model)
        sc = score(case, out)
        print(
            f"[{case['id']}] recall {sc['file_recall']} precision {sc['file_precision']} "
            f"refs {sc['refs']} coverage {sc['coverage']} review {'pass' if sc['review_passed'] else 'fail'} "
            f"in {metrics['elapsed_ms'] / 1000:.0f}s",
            flush=True,
        )
        results.append(
            {"id": case["id"], "repo": case["repo"], "score": sc, "metrics": metrics, "output": out}
        )
    meta = harness.run_metadata(
        "requirements",
        DATASET.name,
        {
            "model": model,
            "prompt_version": graph.PROMPT_VERSION,
            "think": get_settings().requirements_think,
            "map_max_steps": get_settings().requirements_map_max_steps,
            "review_retries": get_settings().requirements_review_retries,
        },
    )
    run = {"meta": meta, "cases": results}
    stamp = meta["timestamp"].replace(":", "").replace("-", "")[:15]
    path = harness.RESULTS_DIR / f"req-{stamp}.json"
    path.write_text(json.dumps(run, indent=1), encoding="utf-8")
    md = render_md(run)
    print(md)
    print(f"\nsaved {path}")
    if not a.no_write_md and len(cases) == len(dataset["cases"]):
        harness.update_results_md("requirements", md)


if __name__ == "__main__":
    main()
