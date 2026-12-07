"""Multi-agent review benchmark (Stage 6 exit): seeded defects in a fixture repository.

    uv run python -m evals.run_review                    # one review of the fixture
    uv run python -m evals.run_review --runs 3           # repeat (the model is not deterministic)
    uv run python -m evals.run_review --rescore PATH     # re-score a saved run

`evals/datasets/review_v1.json` lists the seven defects planted in
`backend/tests/fixtures/review_repo` (secret, SQL injection, layer violation, cycle, command
injection, missing authorization, unsafe deserialization) and four decoys that look like defects
but are safe (a parameterised query, a list-argument subprocess call, a secret read from the
environment, a password in a unit test).

* **Detection rate** = defects matched by at least one finding / defects. Reported for all
  findings and split by origin: confirmed by a reviewer (`llm`, `llm+static`) and static
  back-fill only (`static`: a high-precision candidate no reviewer confirmed or dismissed).
* **Static baseline** = the same matching applied to the candidates alone, with no model: what
  the deterministic checks find before any reviewer runs.
* **Decoy false-positive rate** = decoys flagged by any finding / decoys.
* **Unmatched findings** = findings that match no seeded defect / findings. Not all of them are
  wrong (the fixture has real minor issues nobody seeded), so this is an upper bound on noise.

Each run is stored as a review in the eval DB so it can be opened in the UI.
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

DATASET = Path(__file__).parent / "datasets" / "review_v1.json"


def _path_ok(path: str | None, expected: list[str]) -> bool:
    from app.review.graph import path_matches

    return any(path_matches(path, e) for e in expected)


def matches(f: dict[str, Any], d: dict[str, Any]) -> bool:
    if f.get("category") not in d["categories"] or not _path_ok(f.get("path"), d["paths"]):
        return False
    if d.get("line") is None or f.get("line") is None:
        return True
    return abs(int(f["line"]) - int(d["line"])) <= int(d.get("line_tolerance", 3))


def flags_decoy(f: dict[str, Any], x: dict[str, Any]) -> bool:
    if f.get("path") != x["path"]:
        return False
    if x.get("any_line"):
        return f.get("category") in x.get("categories", [f.get("category")])
    return f.get("line") is not None and abs(int(f["line"]) - int(x["line"])) <= 1


def score(dataset: dict[str, Any], findings: list[dict[str, Any]]) -> dict[str, Any]:
    defects, decoys = dataset["defects"], dataset["decoys"]
    detected: dict[str, list[str]] = {}
    matched_findings: set[str] = set()
    for d in defects:
        hits = [f for f in findings if matches(f, d)]
        if hits:
            detected[d["id"]] = [f"{f['id']}:{f.get('origin', 'static')}" for f in hits]
            matched_findings |= {f["id"] for f in hits}

    def rate(origins: set[str]) -> float:
        ok = sum(
            1
            for d in defects
            if any(matches(f, d) and f.get("origin", "static") in origins for f in findings)
        )
        return round(ok / len(defects), 3)

    flagged = {x["id"]: [f["id"] for f in findings if flags_decoy(f, x)] for x in decoys}
    flagged = {k: v for k, v in flagged.items() if v}
    unmatched = [f for f in findings if f["id"] not in matched_findings]
    llm_only = [d["id"] for d in defects if not d.get("static")]
    return {
        "detection_rate": round(len(detected) / len(defects), 3),
        "detection_rate_reviewers": rate({"llm", "llm+static"}),
        "detection_rate_static_backfill": rate({"static"}),
        "detected": detected,
        "missed": [d["id"] for d in defects if d["id"] not in detected],
        "llm_only_detected": [d for d in llm_only if d in detected],
        "decoy_fp_rate": round(len(flagged) / len(decoys), 3),
        "decoys_flagged": flagged,
        "findings": len(findings),
        "unmatched": len(unmatched),
        "unmatched_rate": round(len(unmatched) / len(findings), 3) if findings else None,
        "unmatched_titles": [f"{f['id']} [{f['severity']}, {f['category']}] {f['title']}" for f in unmatched],
    }


def static_baseline(dataset: dict[str, Any], snapshot_id: int, repo_id: int) -> dict[str, Any]:
    """Candidates only, no model: every candidate as a finding, and back-fill candidates only."""
    from app.core.db import session_scope
    from app.review import target

    with session_scope() as s:
        t = target.build(s, repo_id, snapshot_id, {"kind": "snapshot"})
    cands = [{**c.to_dict(), "id": f"C{i}"} for i, c in enumerate(t.candidates, start=1)]
    return {
        "all_candidates": score(dataset, cands),
        "backfill_only": score(dataset, [c for c in cands if c["backfill"]]),
    }


def _mean(xs: list[float | None]) -> float | None:
    vals = [x for x in xs if x is not None]
    return round(mean(vals), 3) if vals else None


def render_md(run: dict[str, Any], dataset: dict[str, Any]) -> str:
    meta, rows, base = run["meta"], run["runs"], run["static_baseline"]
    cfg = meta["config"]
    defects = dataset["defects"]
    lines = [
        "## Multi-agent review (seeded-defect benchmark)",
        "",
        f"Dataset `{meta['dataset']}`: {len(defects)} defects planted in "
        f"`backend/tests/fixtures/review_repo` and {len(dataset['decoys'])} safe decoys (written by Claude, "
        f"`human_verified: false`). Local model `{cfg['model']}`, prompt `{cfg['prompt_version']}`, "
        f"{len(rows)} run(s). Run {meta['timestamp'][:16]}, git `{meta.get('git') or 'uncommitted'}`. "
        "Full outputs: `backend/evals/results/review-*.json`.",
        "",
        "| Run | Detection | by reviewers | static back-fill only | Decoy FP | Findings | Unmatched "
        "| Missed | Time | Tokens |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for i, r in enumerate(rows, start=1):
        s, m = r["score"], r["metrics"]
        tokens = m.get("prompt_tokens", 0) + m.get("completion_tokens", 0)
        lines.append(
            f"| {i} | {harness.fmt(s['detection_rate'], 2)} "
            f"| {harness.fmt(s['detection_rate_reviewers'], 2)} "
            f"| {harness.fmt(s['detection_rate_static_backfill'], 2)} | {harness.fmt(s['decoy_fp_rate'], 2)} "
            f"| {s['findings']} | {s['unmatched']} | {', '.join(s['missed']) or '–'} "
            f"| {m['elapsed_ms'] / 1000:.0f} s | {tokens:,} |"
        )
    sc = [r["score"] for r in rows]
    lines.append(
        f"| **mean** | **{harness.fmt(_mean([s['detection_rate'] for s in sc]), 2)}** "
        f"| {harness.fmt(_mean([s['detection_rate_reviewers'] for s in sc]), 2)} "
        f"| {harness.fmt(_mean([s['detection_rate_static_backfill'] for s in sc]), 2)} "
        f"| **{harness.fmt(_mean([s['decoy_fp_rate'] for s in sc]), 2)}** "
        f"| {_mean([s['findings'] for s in sc])} | {_mean([s['unmatched'] for s in sc])} | | | |"
    )
    a, b = base["all_candidates"], base["backfill_only"]
    lines += [
        "",
        "Static baseline (no model, the same matching): all candidates detect "
        f"{harness.fmt(a['detection_rate'], 2)} (missed {', '.join(a['missed']) or 'none'}; decoy FP "
        f"{harness.fmt(a['decoy_fp_rate'], 2)}, {a['findings']} candidates); back-fill candidates alone "
        f"{harness.fmt(b['detection_rate'], 2)} (decoy FP {harness.fmt(b['decoy_fp_rate'], 2)}).",
        "",
        "| Defect | " + " | ".join(f"Run {i}" for i in range(1, len(rows) + 1)) + " |",
        "|---|" + "---|" * len(rows),
    ]
    for d in defects:
        cells = []
        for r in rows:
            hits = r["score"]["detected"].get(d["id"])
            cells.append(", ".join(sorted({h.split(":", 1)[1] for h in hits})) if hits else "**missed**")
        kind = "" if d.get("static") else " *(no static check)*"
        lines.append(f"| {d['id']} {d['title']}{kind} | " + " | ".join(cells) + " |")
    per_role: dict[str, list[int]] = {}
    for r in rows:
        for role, st in r["output"].get("reviewers", {}).items():
            per_role.setdefault(role, []).append(st["findings"])
    if per_role:
        lines += [
            "",
            "Findings per reviewer before merging (per run): "
            + "; ".join(f"{role} {', '.join(map(str, n))}" for role, n in per_role.items())
            + ".",
        ]
    return "\n".join(lines)


def store_review(
    repo_id: int, snapshot_id: int, out: dict[str, Any], metrics: dict[str, Any], model: str
) -> None:
    from app.core.db import session_scope
    from app.models import Review

    with session_scope() as s:
        s.add(
            Review(
                repo_id=repo_id,
                snapshot_id=snapshot_id,
                target={"kind": "snapshot"},
                title=f"Benchmark: {out['target']['title']}",
                status="done",
                model=model,
                output=out,
                metrics=metrics,
                triage={},
            )
        )


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", type=Path, default=harness.DEFAULT_DB)
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--model")
    ap.add_argument("--rescore", type=Path, help="re-score a saved run against the current dataset")
    ap.add_argument("--no-write-md", action="store_true")
    a = ap.parse_args()
    dataset = json.loads(DATASET.read_text(encoding="utf-8"))

    if a.rescore:
        run = json.loads(a.rescore.read_text(encoding="utf-8"))
        for r in run["runs"]:
            r["score"] = score(dataset, r["output"]["findings"])
        a.rescore.write_text(json.dumps(run, indent=1), encoding="utf-8")
        md = render_md(run, dataset)
        print(md)
        if not a.no_write_md:
            harness.update_results_md("review", md)
        return

    _setup(a.db)
    from app.core.config import get_settings
    from app.core.db import session_scope
    from app.models import Snapshot
    from app.review import graph

    sid = ensure_indexed(dataset["repo"], reindex=True)  # small, and the fixture may have changed
    with session_scope() as s:
        snap = s.get(Snapshot, sid)
        assert snap is not None
        repo_id = snap.repo_id
    base = static_baseline(dataset, sid, repo_id)
    print(
        f"static baseline: detection {base['all_candidates']['detection_rate']} "
        f"(missed {base['all_candidates']['missed']}), decoy FP {base['all_candidates']['decoy_fp_rate']}",
        flush=True,
    )
    model = a.model or get_settings().local_llm_model
    runs = []
    for i in range(1, a.runs + 1):
        print(f"[run {i}] reviewing snapshot {sid} …", flush=True)
        out, metrics = graph.run(repo_id, sid, {"kind": "snapshot"}, None, a.model)
        store_review(repo_id, sid, out, metrics, model)
        sc = score(dataset, out["findings"])
        print(
            f"[run {i}] detection {sc['detection_rate']} (reviewers {sc['detection_rate_reviewers']}), "
            f"missed {sc['missed']}, decoy FP {sc['decoy_fp_rate']}, {sc['findings']} findings "
            f"({sc['unmatched']} unmatched) in {metrics['elapsed_ms'] / 1000:.0f}s",
            flush=True,
        )
        runs.append({"score": sc, "metrics": metrics, "output": out})
    cfg = get_settings()
    meta = harness.run_metadata(
        "review",
        DATASET.name,
        {
            "model": model,
            "prompt_version": graph.PROMPT_VERSION,
            "think": cfg.review_think,
            "max_steps": cfg.review_max_steps,
            "token_budget": cfg.review_token_budget,
        },
    )
    run = {"meta": meta, "static_baseline": base, "runs": runs}
    stamp = meta["timestamp"].replace(":", "").replace("-", "")[:15]
    path = harness.RESULTS_DIR / f"review-{stamp}.json"
    path.write_text(json.dumps(run, indent=1), encoding="utf-8")
    md = render_md(run, dataset)
    print(md)
    print(f"\nsaved {path}")
    if not a.no_write_md:
        harness.update_results_md("review", md)


if __name__ == "__main__":
    main()
