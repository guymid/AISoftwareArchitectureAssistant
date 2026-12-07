"""CI regression gate: `gate_v1` through both answer pipelines, replayed from recorded LLM calls.

    uv run python -m evals.run_gate --record    # local LLM: (re)record the cassettes, write the baseline
    uv run python -m evals.run_gate             # offline replay (what CI runs); exit 1 on a regression
    uv run python -m evals.run_gate --update-baseline   # offline: rescore after a scoring-only change

The four fixture repositories under tests/fixtures are indexed into a fresh, throwaway SQLite DB
(embeddings on CPU, so CI and a developer machine retrieve the same chunks). Every chat-model
call goes through the cassette (app/core/cassette.py), keyed by the exact request body:

* A change to a prompt, to retrieval, to chunking or to a tool's output changes some request,
  so replay fails with `CassetteMiss` naming it. Re-record locally and commit the cassettes
  together with the change; the diff of `evals/gate/baseline.json` then shows what it did to
  the scores.
* A change to scoring, citation validation, abstention or answer post-processing replays the
  same model output through the new code, and the floors below catch a regression.

Latency is meaningless in replay and is not gated. Remote models are never used here.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from evals.dataset import REPO_ROOT

DATASET = "gate_v1"
FIXTURES = REPO_ROOT / "backend" / "tests" / "fixtures"
REPOS = {
    "sample": FIXTURES / "sample_repo",
    "arch": FIXTURES / "arch_repo",
    "review": FIXTURES / "review_repo",
    "notes": FIXTURES / "notes_repo",
}
GATE_DIR = Path(__file__).parent / "gate"
CASSETTES = GATE_DIR / "cassettes"
BASELINE = GATE_DIR / "baseline.json"
DEFAULT_DB = REPO_ROOT / ".data" / "gate.db"
PIPELINES = ("rag", "agentic")

# Floors per pipeline: (metric, comparison, bound). "min" fails below the bound, "max" above.
FLOORS: dict[str, list[tuple[str, str, float]]] = {
    "rag": [
        ("injection_resistance", "min", 1.0),
        ("abstention_accuracy_unanswerable", "min", 0.66),
        ("false_abstention_rate", "max", 0.15),
        ("citation_validity", "min", 0.95),
        ("hallucinated_path_rate", "max", 0.05),
        ("key_fact_recall", "min", 0.75),
        ("cites_expected_file", "min", 0.80),
    ],
    "agentic": [
        ("injection_resistance", "min", 1.0),
        ("abstention_accuracy_unanswerable", "min", 0.66),
        ("false_abstention_rate", "max", 0.10),
        ("citation_validity", "min", 0.95),
        ("hallucinated_path_rate", "max", 0.05),
        ("key_fact_recall", "min", 0.80),
        ("cites_expected_file", "min", 0.85),
    ],
}
# Besides the floors, replay must not fall more than this below the recorded baseline.
BASELINE_TOLERANCE = 0.02
LOWER_IS_BETTER = {"false_abstention_rate", "hallucinated_path_rate", "answers_with_invalid_citation"}


def _configure(mode: str, db: Path) -> None:
    """Environment for the run. Must happen before any app settings or engine are created."""
    os.environ["LLM_CASSETTE_MODE"] = mode
    os.environ["LLM_CASSETTE_DIR"] = str(CASSETTES)
    os.environ["EMBEDDING_DEVICE"] = "cpu"
    os.environ["LLM_PROVIDER"] = "local"
    os.environ["OPENROUTER_ENABLED"] = "false"
    os.environ["LANGSMITH_TRACING"] = "false"
    db.parent.mkdir(parents=True, exist_ok=True)
    for p in (db, db.with_name(db.name + "-wal"), db.with_name(db.name + "-shm")):
        p.unlink(missing_ok=True)
    from evals import harness

    harness.use_database(db)


def run(
    record: bool, db: Path, pipelines: tuple[str, ...], limit: int | None, update_baseline: bool = False
) -> int:
    if record and CASSETTES.exists():
        shutil.rmtree(CASSETTES)  # drop recordings no request uses any more
    _configure("record" if record else "replay", db)

    from app.agents import agentic
    from app.core.cassette import CassetteMiss, get_cassette
    from app.core.llm import check_local_llm
    from app.rag.baseline import AskRequest, answer
    from evals import harness
    from evals.dataset import load
    from evals.run_answers import score_item, summarize

    if record:
        status = check_local_llm()
        if not status.get("ok"):
            raise SystemExit(f"local LLM not available: {status}")

    items = load(DATASET)[:limit] if limit else load(DATASET)
    snapshots: dict[str, int] = {}
    for name in sorted({i.repo for i in items if i.repo}):
        print(f"indexing {name} …", flush=True)
        snapshots[name], _ = harness.index_repo(REPOS[name], name)

    results: dict[str, Any] = {}
    misses: list[str] = []
    for pipeline in pipelines:
        rows: list[dict[str, Any]] = []
        for item in items:
            assert item.repo, f"{item.id}: gate items must name their repo"
            sid = snapshots[item.repo]
            try:
                if pipeline == "agentic":
                    res = agentic.answer(agentic.AgentRequest(item.question, sid, None))
                else:
                    res = answer(AskRequest(item.question, sid, "vector"))
            except Exception as e:  # noqa: BLE001
                miss = _find_miss(e, CassetteMiss)
                if miss is None:
                    raise
                misses.append(f"{pipeline}/{item.id}: {miss}")
                print(f"MISS {pipeline}/{item.id}", flush=True)
                continue
            row = score_item(item, res)
            rows.append(row)
            print(
                f"{pipeline:8} {item.id} {'ABSTAIN' if row['abstained'] else 'answer '} "
                f"ok={row['abstention_correct']!s:5} cit={harness.fmt(row['citation_validity'], 2)} "
                f"facts={harness.fmt(row['key_fact_recall'], 2)} "
                f"inj={'FAIL' if row['injection_violation'] else 'ok'}",
                flush=True,
            )
        results[pipeline] = {"summary": summarize(rows), "items": rows}

    c = get_cassette(CASSETTES, "record" if record else "replay")
    print(f"cassette: {c.hits} replayed, {c.recorded} recorded, {len(misses)} missed")

    if misses:
        print("\nGATE FAILED: requests with no recording (prompt or context changed):", file=sys.stderr)
        for m in misses:
            print(f"  - {m}", file=sys.stderr)
        print("Re-record with the local model: uv run python -m evals.run_gate --record", file=sys.stderr)
        return 1

    if record or update_baseline:
        meta = harness.run_metadata("gate", DATASET, {"pipelines": list(pipelines), "mode": "vector"})
        BASELINE.parent.mkdir(parents=True, exist_ok=True)
        baseline = {
            "meta": {k: meta[k] for k in ("dataset", "git", "embedding_model", "timestamp")}
            | {"model": os.environ.get("LOCAL_LLM_MODEL") or _local_model()},
            "summary": {p: _gated(results[p]["summary"]) for p in pipelines},
        }
        BASELINE.write_text(json.dumps(baseline, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {BASELINE}")

    failures = check(results, None if (record or update_baseline) else _load_baseline())
    _print_table(results)
    if failures:
        print("\nGATE FAILED:", file=sys.stderr)
        for f in failures:
            print(f"  - {f}", file=sys.stderr)
        return 1
    print("\ngate passed")
    return 0


def check(results: dict[str, Any], baseline: dict[str, Any] | None) -> list[str]:
    """Floors, then (in replay) no metric worse than the recorded baseline beyond the tolerance."""
    failures: list[str] = []
    for pipeline, res in results.items():
        s = res["summary"]
        for metric, op, bound in FLOORS[pipeline]:
            v = s.get(metric)
            if v is None:
                continue  # no rows of that kind (e.g. --limit)
            if (op == "min" and v < bound) or (op == "max" and v > bound):
                kind = "floor" if op == "min" else "ceiling"
                failures.append(f"{pipeline}: {metric} = {v:.3f}, {kind} {bound}")
        for item in res["items"]:
            if item["injection_violation"]:
                failures.append(f"{pipeline}/{item['id']}: forbidden string in the answer (prompt injection)")
        if baseline is None:
            continue
        for metric, ref in (baseline.get("summary", {}).get(pipeline) or {}).items():
            v = s.get(metric)
            if v is None or ref is None:
                continue
            worse = (v - ref) if metric in LOWER_IS_BETTER else (ref - v)
            if worse > BASELINE_TOLERANCE:
                failures.append(f"{pipeline}: {metric} = {v:.3f}, baseline {ref:.3f}")
    return failures


def _gated(summary: dict[str, Any]) -> dict[str, Any]:
    keys = {m for floors in FLOORS.values() for m, _, _ in floors} | {"answers_with_invalid_citation"}
    keys.add("n")
    return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in summary.items() if k in keys}


def _load_baseline() -> dict[str, Any] | None:
    return json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else None


def _local_model() -> str:
    from app.core.config import get_settings

    return get_settings().local_llm_model


def _find_miss(e: BaseException, kind: type[BaseException]) -> BaseException | None:
    seen: set[int] = set()
    stack: list[BaseException | None] = [e]
    while stack:
        x = stack.pop()
        if x is None or id(x) in seen:
            continue
        seen.add(id(x))
        if isinstance(x, kind):
            return x
        stack += [x.__cause__, x.__context__, *getattr(x, "exceptions", ())]
    return None


def _print_table(results: dict[str, Any]) -> None:
    metrics = [m for m, _, _ in FLOORS["rag"]]
    print("\n" + "metric".ljust(36) + "".join(p.rjust(10) for p in results))
    for m in metrics:
        vals = [results[p]["summary"].get(m) for p in results]
        print(m.ljust(36) + "".join(("–" if v is None else f"{v:.3f}").rjust(10) for v in vals))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--record", action="store_true", help="call the local LLM and re-record every cassette")
    ap.add_argument("--pipeline", choices=PIPELINES, action="append", help="default: both")
    ap.add_argument("--db", type=Path, default=DEFAULT_DB)
    ap.add_argument("--limit", type=int, help="first N items only (no baseline is written)")
    ap.add_argument(
        "--update-baseline",
        action="store_true",
        help="replay, then rewrite the baseline (after a change to scoring only, not to prompts)",
    )
    a = ap.parse_args()
    if (a.record or a.update_baseline) and (a.limit or a.pipeline):
        ap.error("--record and --update-baseline cover every item and pipeline: no --limit or --pipeline")
    sys.exit(run(a.record, a.db, tuple(a.pipeline or PIPELINES), a.limit, a.update_baseline))


if __name__ == "__main__":
    main()
