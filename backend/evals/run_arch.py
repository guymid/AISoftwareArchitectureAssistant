"""Architecture analysis evaluation (Stage 4 exit): reports on reference repositories, scored
against a checklist of expected patterns and problems.

    uv run python -m evals.run_arch                   # index (if needed) + analyse + score all repos
    uv run python -m evals.run_arch --index-only      # clone and index the reference repos
    uv run python -m evals.run_arch --repo petclinic --no-write-md
    uv run python -m evals.run_arch --rescore PATH    # re-score a saved run (checklist edited)

Checklist (`evals/datasets/arch_v1.json`), per repository:

* patterns: every catalogue pattern is `present`, `absent` or `either` (judgement call; not scored).
  Pattern recall = expected-present reported present; precision = reported-present that are not
  expected-absent (an `either` pattern is never a false positive).
* checks: deterministic expectations on the static facts (a cycle exists, a god class is found…).
* problems: categories the report must raise (static back-fill counts: the report is what users see).

Reports are saved in full (`results/arch-*.json` plus one Markdown report per repository) so a
reader can verify every claim. Clones go to `.data/eval-repos` (never the app's workspace).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from evals import harness

DATASET = Path(__file__).parent / "datasets" / "arch_v1.json"


def _setup(db: Path) -> None:
    os.environ["WORKSPACE_DIR"] = str((harness.REPO_ROOT / ".data" / "eval-repos").resolve())
    harness.use_database(db)
    from app.core.db import get_engine
    from app.models import Base

    Base.metadata.create_all(get_engine())


def ensure_indexed(spec: dict[str, Any], reindex: bool) -> int:
    """Snapshot id for the repository (clone + index when missing or when asked)."""
    from sqlalchemy import select

    from app.core.db import session_scope
    from app.ingestion import source
    from app.ingestion.pipeline import run_ingestion
    from app.models import Repository

    src = spec["source"]
    if spec.get("local"):
        src = str((harness.REPO_ROOT / src).resolve())
    with session_scope() as s:
        repo = s.scalars(select(Repository).where(Repository.source == src)).first()
        if repo is None:
            repo = Repository(
                name=spec["name"],
                source=src,
                source_type=source.classify_source(src),
                branch=spec.get("branch"),
                status="pending",
            )
            s.add(repo)
            s.flush()
        repo_id, snap = repo.id, repo.current_snapshot_id
    if snap is None or reindex:
        t0 = time.perf_counter()
        print(f"[{spec['name']}] indexing {src} …", flush=True)
        stats = run_ingestion(repo_id, lambda stage, info: None, force=True)
        print(
            f"[{spec['name']}] indexed in {time.perf_counter() - t0:.0f}s: "
            f"{stats.get('files')} files, {stats.get('chunks')} chunks",
            flush=True,
        )
    with session_scope() as s:
        repo = s.get(Repository, repo_id)
        assert repo is not None and repo.current_snapshot_id is not None
        return repo.current_snapshot_id


def store_report(snapshot_id: int, report: dict[str, Any], metrics: dict[str, Any], model: str) -> None:
    """Save the report like the app's analysis job does, so it can be opened in the UI (with the
    API pointed at the eval DB)."""
    from app.core.db import session_scope
    from app.models import Analysis

    with session_scope() as s:
        s.add(
            Analysis(
                snapshot_id=snapshot_id,
                kind="report",
                status="done",
                model=model,
                output=report,
                metrics=metrics,
            )
        )


def _check(facts: dict[str, Any], check: dict[str, Any]) -> tuple[bool, str]:
    kind = check["kind"]
    if kind == "module_cycle":
        found = [set(c["members"]) for c in facts["cycles"]["modules"]]
        want = set(check.get("members", []))
        ok = any(want <= c for c in found) if want else bool(found)
        return ok, f"{len(found)} module cycle(s)"
    if kind == "no_module_cycle":
        n = len(facts["cycles"]["modules"])
        return n == 0, f"{n} module cycle(s)"
    if kind == "god_class":
        names = [g["name"] for g in facts["god_classes"]]
        return any(check["name"] in n for n in names), f"god classes: {names[:5]}"
    if kind == "no_god_class":
        return not facts["god_classes"], f"{len(facts['god_classes'])} god class(es)"
    if kind == "layer_violations_at_most":
        n = facts["layers"]["violation_count"]
        return n <= check["max"], f"{n} layer violation(s)"
    if kind == "layer_coverage_at_least":
        c = facts["layers"]["coverage"]
        return c >= check["min"], f"coverage {c:.0%}"
    if kind == "role_files_at_least":
        n = next((r["files"] + r["classes"] for r in facts["naming"] if r["role"] == check["role"]), 0)
        return n >= check["min"], f"{check['role']}: {n}"
    if kind == "hotspots_available":
        return bool(facts["hotspots"].get("available")), str(facts["hotspots"].get("reason", "available"))
    if kind == "abstract_types_at_least":
        n = sum(m["abstract_types"] for m in facts["modules"])
        return n >= check["min"], f"{n} abstract types"
    raise ValueError(f"unknown check kind {kind}")


def score(spec: dict[str, Any], facts: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
    exp = spec["patterns"]
    reported = {p["name"]: p for p in report["patterns"]}
    present = {n for n, p in reported.items() if p["present"]}
    want = {n for n, v in exp.items() if v == "present"}
    forbid = {n for n, v in exp.items() if v == "absent"}
    tp = present & want
    fp = present & forbid
    checks = []
    for c in spec.get("checks", []):
        ok, detail = _check(facts, c)
        checks.append({**c, "passed": ok, "detail": detail})
    cats = {p["category"] for p in report["problems"]}
    problems = [{"category": c, "raised": c in cats} for c in spec.get("problems", [])]
    n_ev = len(report["evidence"])
    cited = [i for p in report["patterns"] + report["problems"] for i in p["evidence"]]
    return {
        "pattern_recall": len(tp) / len(want) if want else None,
        "pattern_precision": (len(present) - len(fp)) / len(present) if present else None,
        "false_positives": sorted(fp),
        "missed": sorted(want - present),
        "either_reported": sorted(present - want - forbid),
        "confidence": {n: reported[n]["confidence"] for n in sorted(present)},
        "checks": checks,
        "checks_passed": sum(c["passed"] for c in checks),
        "problems": problems,
        "problems_raised": sum(p["raised"] for p in problems),
        "diagrams_valid": not report["diagrams"]["validation"],
        "citations_valid": all(1 <= i <= n_ev for i in cited) and not report.get("summary_invalid_citations"),
        "llm_problems": sum(1 for p in report["problems"] if p.get("origin") == "llm"),
        "static_backfilled": sum(1 for p in report["problems"] if p.get("origin") == "static"),
        "warnings": report.get("warnings", []),
    }


def render_md(run: dict[str, Any]) -> str:
    from evals.metrics import mean

    rows = run["repos"]
    lines = [
        "## Architecture analysis (reference repositories)",
        "",
        f"Checklist `{run['meta']['dataset']}` (written by Claude from reading the code, "
        "`human_verified: false`), local model `" + run["meta"]["config"]["model"] + "`, prompt "
        f"`{run['meta']['config']['prompt_version']}`. Run {run['meta']['timestamp'][:16]}, git "
        f"`{run['meta']['git']}`. Full reports: `backend/evals/results/arch-reports/`.",
        "",
        "| Repository | Language | Files | Pattern recall | Pattern precision | Fact checks "
        "| Problems raised "
        "| Diagrams valid | Citations valid | LLM time | Tokens |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        s = r["score"]
        lines.append(
            f"| {r['name']} | {r['language']} | {r['facts_summary']['code_files']} | "
            f"{harness.fmt(s['pattern_recall'], 2)} | {harness.fmt(s['pattern_precision'], 2)} | "
            f"{s['checks_passed']}/{len(s['checks'])} | {s['problems_raised']}/{len(s['problems'])} | "
            f"{'yes' if s['diagrams_valid'] else 'no'} | {'yes' if s['citations_valid'] else 'no'} | "
            f"{r['metrics']['elapsed_ms'] / 1000:.0f} s | "
            f"{r['metrics'].get('prompt_tokens', 0) + r['metrics'].get('completion_tokens', 0):,} |"
        )
    lines.append(
        f"| **mean** | | | {harness.fmt(mean(r['score']['pattern_recall'] for r in rows), 2)} | "
        f"{harness.fmt(mean(r['score']['pattern_precision'] for r in rows), 2)} | | | | | | |"
    )
    lines += ["", "Pattern checklist (✓ reported present, · reported absent; expected in brackets):", ""]
    names = list(rows[0]["expected_patterns"]) if rows else []
    lines.append("| Pattern | " + " | ".join(r["name"] for r in rows) + " |")
    lines.append("|---|" + "---|" * len(rows))
    for n in names:
        cells = []
        for r in rows:
            got = n in r["score"]["confidence"]
            exp = r["expected_patterns"].get(n, "either")
            mark = ("✓ " + (r["score"]["confidence"][n] or "")) if got else "·"
            bad = (got and exp == "absent") or (not got and exp == "present")
            cells.append(f"{'**' if bad else ''}{mark} [{exp}]{'**' if bad else ''}")
        lines.append(f"| {n} | " + " | ".join(cells) + " |")
    lines += ["", "Bold = disagrees with the checklist.", ""]
    for r in rows:
        s = r["score"]
        failed = [c for c in s["checks"] if not c["passed"]]
        missing = [p["category"] for p in s["problems"] if not p["raised"]]
        lines.append(
            f"- **{r['name']}** (`{(r['commit'] or 'no commit')[:10]}`): "
            f"{s['llm_problems']} problems from the model, "
            f"{s['static_backfilled']} back-filled from static findings"
            + (
                f"; failed checks: {', '.join(c['kind'] + ' (' + c['detail'] + ')' for c in failed)}"
                if failed
                else ""
            )
            + (f"; problem categories not raised: {', '.join(missing)}" if missing else "")
            + (f"; missed patterns: {', '.join(s['missed'])}" if s["missed"] else "")
            + (f"; false positives: {', '.join(s['false_positives'])}" if s["false_positives"] else "")
            + "."
        )
    return "\n".join(lines)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", type=Path, default=harness.DEFAULT_DB)
    ap.add_argument("--repo", action="append", help="only these repositories (by name)")
    ap.add_argument("--index-only", action="store_true")
    ap.add_argument("--reindex", action="store_true")
    ap.add_argument("--rescore", type=Path, help="re-score a saved run against the current checklist")
    ap.add_argument("--model")
    ap.add_argument("--no-write-md", action="store_true")
    a = ap.parse_args()
    dataset = json.loads(DATASET.read_text(encoding="utf-8"))
    specs = [r for r in dataset["repos"] if not a.repo or r["name"] in a.repo]

    if a.rescore:
        run = json.loads(a.rescore.read_text(encoding="utf-8"))
        by_name = {r["name"]: r for r in dataset["repos"]}
        for r in run["repos"]:
            spec = by_name[r["name"]]
            r["expected_patterns"] = spec["patterns"]
            r["score"] = score(spec, r["facts"], r["report"])
        a.rescore.write_text(json.dumps(run, indent=1), encoding="utf-8")
        md = render_md(run)
        print(md)
        if not a.no_write_md:
            harness.update_results_md("architecture", md)
        return

    _setup(a.db)
    from app.analysis import facts as facts_mod
    from app.analysis import interpret
    from app.analysis import report as report_mod
    from app.core.config import get_settings
    from app.core.db import session_scope

    snaps = {s["name"]: ensure_indexed(s, a.reindex) for s in specs}
    if a.index_only:
        return
    out_dir = harness.RESULTS_DIR / "arch-reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for spec in specs:
        sid = snaps[spec["name"]]
        print(f"[{spec['name']}] analysing snapshot {sid} …", flush=True)
        report, metrics = interpret.run(sid, a.model)
        store_report(sid, report, metrics, a.model or get_settings().local_llm_model)
        with session_scope() as s:
            facts = facts_mod.get_or_compute(s, sid)
        sc = score(spec, facts, report)
        print(
            f"[{spec['name']}] recall {sc['pattern_recall']} precision {sc['pattern_precision']} "
            f"checks {sc['checks_passed']}/{len(sc['checks'])} in {metrics['elapsed_ms'] / 1000:.0f}s",
            flush=True,
        )
        (out_dir / f"{spec['name']}.md").write_text(
            report_mod.render(spec["name"], facts, report, metrics), encoding="utf-8"
        )
        results.append(
            {
                "name": spec["name"],
                "language": spec.get("language", ""),
                "commit": facts.get("commit_sha"),
                "expected_patterns": spec["patterns"],
                "facts_summary": facts["summary"],
                "score": sc,
                "metrics": metrics,
                "report": report,
                "facts": facts,
            }
        )
    meta = harness.run_metadata(
        "architecture",
        DATASET.name,
        {
            "model": a.model or get_settings().local_llm_model,
            "prompt_version": interpret.PROMPT_VERSION,
            "think": get_settings().analysis_think,
        },
    )
    run = {"meta": meta, "repos": results}
    stamp = meta["timestamp"].replace(":", "").replace("-", "")[:15]
    path = harness.RESULTS_DIR / f"arch-{stamp}.json"
    path.write_text(json.dumps(run, indent=1), encoding="utf-8")
    md = render_md(run)
    print(md)
    print(f"\nsaved {path}")
    if not a.no_write_md and len(specs) == len(dataset["repos"]):
        harness.update_results_md("architecture", md)


if __name__ == "__main__":
    main()
