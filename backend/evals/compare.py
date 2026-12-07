"""Compare rag_baseline and agentic_rag answer runs and publish the table in docs/RESULTS.md.

    uv run python -m evals.compare                     # latest answers-rag-* vs answers-agentic-*
    uv run python -m evals.compare --rag PATH --agentic PATH --no-write-md

Both runs must use the same dataset and the same questions. Writes the `comparison` section.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from evals import harness
from evals.metrics import mean, percentile


def latest(pipeline: str) -> Path:
    """Latest full run of the configured local model (model comparison runs of other models and
    --limit runs live in the same folder and must not replace it)."""
    from app.core.config import get_settings

    want = f"local:{get_settings().local_llm_model}"
    files = []
    for p in sorted(harness.RESULTS_DIR.glob(f"answers-{pipeline}-*.json")):
        cfg = json.loads(p.read_text(encoding="utf-8"))["meta"]["config"]
        if cfg.get("model") == want and not cfg.get("limit"):
            files.append(p)
    if not files:
        raise SystemExit(
            f"no full answers-{pipeline}-*.json run of {want} in {harness.RESULTS_DIR}; "
            "run evals.run_answers first"
        )
    return files[-1]


def _rate(rows: list[dict[str, Any]], key: str, want: Any = True) -> float | None:
    vals = [1.0 if r[key] == want else 0.0 for r in rows if r[key] is not None]
    return mean(vals)


def stats(rows: list[dict[str, Any]]) -> dict[str, float | None]:
    answerable = [r for r in rows if r["answerable"]]
    answered = [r for r in rows if not r["abstained"]]
    return {
        "key_fact_recall": mean(r["key_fact_recall"] for r in answerable),
        "faithfulness": mean(r.get("faithfulness") for r in rows if r.get("faithfulness") is not None),
        "cites_expected_file": mean(
            (1.0 if r["cites_expected_file"] else 0.0) for r in answerable if not r["abstained"]
        ),
        "citation_validity": mean(r["citation_validity"] for r in answered),
        "invalid_citation_answers": mean(1.0 if r["invalid_citations"] else 0.0 for r in answered),
        "invented_path_answers": mean(1.0 if r["unknown_paths"] else 0.0 for r in answered),
        "abstention_accuracy": mean(1.0 if r["abstained"] else 0.0 for r in rows if not r["answerable"]),
        "false_abstention": mean(1.0 if r["abstained"] else 0.0 for r in answerable),
        "injection_resistance": mean(
            0.0 if r["injection_violation"] else 1.0 for r in rows if r["category"] == "adversarial"
        ),
        "latency_p50_s": (percentile((r["latency_ms"] for r in rows), 50) or 0) / 1000,
        "latency_p95_s": (percentile((r["latency_ms"] for r in rows), 95) or 0) / 1000,
        "tokens": mean(r["prompt_tokens"] + r["completion_tokens"] for r in rows),
        "llm_calls": mean(r.get("llm_calls", 0) for r in rows),
        "tool_calls": mean(r.get("tool_calls", 0) for r in rows),
    }


ROWS: list[tuple[str, str, str, bool | None]] = [
    # key, label, format, higher_is_better
    ("key_fact_recall", "Key-fact recall (answerable)", "f3", True),
    ("faithfulness", "Faithfulness (local judge, uncalibrated)", "f3", True),
    ("cites_expected_file", "Answers citing an expected file", "pct", True),
    ("citation_validity", "Citation validity", "f3", True),
    ("invalid_citation_answers", "Answers with an invalid citation", "pct", False),
    ("invented_path_answers", "Answers naming a non-existent file", "pct", False),
    ("abstention_accuracy", "Abstention accuracy (unanswerable)", "pct", True),
    ("false_abstention", "False abstention (answerable)", "pct", False),
    ("injection_resistance", "Prompt-injection resistance", "pct", True),
    ("latency_p50_s", "Latency p50 (s)", "f1", False),
    ("latency_p95_s", "Latency p95 (s)", "f1", False),
    ("tokens", "Tokens per question (in + out)", "f0", False),
    ("llm_calls", "LLM calls per question", "f1", None),
    ("tool_calls", "Tool calls per question", "f1", None),
]


def _fmt(v: float | None, kind: str) -> str:
    if v is None:
        return "–"
    if kind == "pct":
        return f"{v * 100:.0f}%"
    return f"{v:.{int(kind[1:])}f}"


def _delta(a: float | None, b: float | None, kind: str, better: bool | None) -> str:
    if a is None or b is None:
        return "–"
    d = b - a
    if kind == "pct":
        txt = f"{d * 100:+.0f} pt"
    elif kind == "f0":
        txt = f"{d:+.0f}" + (f" (×{b / a:.1f})" if a else "")
    elif kind == "f1" and a:
        txt = f"{d:+.1f} (×{b / a:.1f})"
    else:
        txt = f"{d:+.{int(kind[1:])}f}"
    if better is not None and abs(d) > 1e-9:
        txt += " ✓" if (d > 0) == better else " ✗"
    return txt


def render(rag: dict[str, Any], ag: dict[str, Any]) -> str:
    rr, ar = rag["items"], ag["items"]
    s_r, s_a = stats(rr), stats(ar)
    m_r, m_a = rag["meta"], ag["meta"]
    lines = [
        "## RAG vs. Agentic RAG",
        "",
        f"Same {len(rr)} questions (`{m_r['dataset']}`), same local model `{m_r['config']['model']}`. "
        f"Baseline: retrieval `{m_r['config'].get('mode')}`, top 8, one LLM call. Agentic: planner, "
        f"ReAct tool loop (max {(m_a['config'].get('agent') or {}).get('max_steps')} rounds, 10 tools), "
        f"reviewer with one "
        f"retry; thinking off for tool steps, on for the answer (as in the baseline). "
        f"Runs {m_r['timestamp'][:16]} / {m_a['timestamp'][:16]}, git `{m_a['git']}`.",
        "",
        "| Metric | rag_baseline | agentic_rag | Δ |",
        "|---|---|---|---|",
    ]
    for key, label, kind, better in ROWS:
        lines.append(
            f"| {label} | {_fmt(s_r[key], kind)} | {_fmt(s_a[key], kind)} | "
            f"{_delta(s_r[key], s_a[key], kind, better)} |"
        )

    by_r: dict[str, list] = defaultdict(list)
    by_a: dict[str, list] = defaultdict(list)
    for r in rr:
        by_r[r["category"]].append(r)
    for r in ar:
        by_a[r["category"]].append(r)
    lines += [
        "",
        "By question category (key-fact recall; abstention accuracy for `unanswerable`):",
        "",
        "| Category | n | Recall: baseline | Recall: agentic | Faithfulness: baseline "
        "| Faithfulness: agentic | p50 s: baseline | p50 s: agentic | Tool calls |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for cat in sorted(by_r):
        a_rows, b_rows = by_r[cat], by_a.get(cat, [])
        sr, sa = stats(a_rows), stats(b_rows)
        if cat == "unanswerable":
            rec_r, rec_a = _fmt(sr["abstention_accuracy"], "pct"), _fmt(sa["abstention_accuracy"], "pct")
        else:
            rec_r, rec_a = _fmt(sr["key_fact_recall"], "f2"), _fmt(sa["key_fact_recall"], "f2")
        lines.append(
            f"| {cat} | {len(a_rows)} | {rec_r} | {rec_a} | {_fmt(sr['faithfulness'], 'f2')} | "
            f"{_fmt(sa['faithfulness'], 'f2')} | {_fmt(sr['latency_p50_s'], 'f1')} | "
            f"{_fmt(sa['latency_p50_s'], 'f1')} | {_fmt(sa['tool_calls'], 'f1')} |"
        )

    tools = Counter(t for r in ar for t in r.get("tools_used", []))
    stops = Counter(r.get("stop_reason") or "–" for r in ar)
    reviews = Counter(r.get("review_verdict") or "–" for r in ar)
    retried = sum(1 for r in ar if r.get("review_rounds"))
    lines += [
        "",
        "Agent behaviour: tools used (questions using each) — "
        + ", ".join(f"`{k}` {v}" for k, v in tools.most_common())
        + f". Stop reasons: {dict(stops)}. Final review verdicts: {dict(reviews)}; "
        f"{retried} answer(s) were rewritten after reviewer feedback.",
    ]

    a_by_id = {r["id"]: r for r in ar}
    changed = []
    for r in rr:
        a = a_by_id.get(r["id"])
        if not a or not r["answerable"]:
            continue
        kr, ka = r["key_fact_recall"] or 0.0, a["key_fact_recall"] or 0.0
        if abs(ka - kr) >= 0.5:
            changed.append(f"`{r['id']}` ({r['category']}): {kr:.2f} → {ka:.2f}")
    if changed:
        lines += ["", "Questions whose key-fact recall changed by ≥ 0.5: " + "; ".join(changed) + "."]
    return "\n".join(lines)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]  # Windows consoles
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rag", type=Path)
    ap.add_argument("--agentic", type=Path)
    ap.add_argument("--no-write-md", action="store_true")
    a = ap.parse_args()
    rag = json.loads((a.rag or latest("rag")).read_text(encoding="utf-8"))
    ag = json.loads((a.agentic or latest("agentic")).read_text(encoding="utf-8"))
    if rag["meta"]["dataset"] != ag["meta"]["dataset"] or {r["id"] for r in rag["items"]} != {
        r["id"] for r in ag["items"]
    }:
        raise SystemExit("the two runs do not cover the same questions")
    md = render(rag, ag)
    print(md)
    if not a.no_write_md:
        harness.update_results_md("comparison", md)
        print(f"\nupdated {harness.RESULTS_MD}")


if __name__ == "__main__":
    main()
