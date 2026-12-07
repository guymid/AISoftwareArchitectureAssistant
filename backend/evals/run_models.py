"""Local model comparison: the same `self_v1` questions through both pipelines, per local model.

    uv run python -m evals.run_models                                   # configured + LOCAL_LLM_MODEL_ALT
    uv run python -m evals.run_models --models local:unsloth/Inkling-2-Mini-GGUF,local:ollama/gemma3:4b
    uv run python -m evals.run_models --report-only                     # re-render from stored runs

Each (model, pipeline) run is an ordinary `evals.run_answers` run (stored in evals/results/), so
the dashboard picks it up too. Models run one after another, all questions per model, so a
server that loads models on request switches once per model, not once per question.

Before a model runs, one tiny request checks the server will serve it. Unsloth Studio serves
only the loaded model unless "Switch model by request" is on (Settings > API); a model it
refuses is skipped and reported, never replaced by another.

Only deterministic metrics are compared. Faithfulness is left out: with the answering model as
judge each model would grade itself, and a fixed judge would mean switching models per answer.
Remote (OpenRouter) models are not part of this comparison.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from evals import harness
from evals.dataset import REPO_ROOT
from evals.registry import METRICS, RunSummary, all_runs

DATASET = "self_v1"
COLUMNS = [
    "key_fact_recall",
    "cites_expected_file",
    "citation_validity",
    "hallucinated_path_rate",
    "abstention_accuracy",
    "false_abstention_rate",
    "injection_resistance",
    "latency_p50_ms",
    "tokens_per_question",
]


def default_models() -> list[str]:
    from app.core.config import get_settings

    s = get_settings()
    refs = [f"local:{s.local_llm_model}"]
    if s.local_llm_model_alt:
        refs.append(f"local:{s.local_llm_model_alt}")
    return refs


def probe(ref: str) -> str | None:
    """None if the local server answers a one-word request with this model, else the reason."""
    import httpx

    from app.core.config import get_settings
    from app.core.llm import resolve_model

    spec = resolve_model(ref)
    if spec.provider != "local":
        return "not a local model"
    s = get_settings()
    key = s.local_llm_api_key.get_secret_value()
    try:
        r = httpx.post(
            f"{s.local_llm_base_url.rstrip('/')}/chat/completions",
            headers={"Authorization": f"Bearer {key}"} if key else {},
            json={
                "model": spec.model,
                "messages": [{"role": "user", "content": "Reply OK."}],
                "max_tokens": 8,
            },
            timeout=s.llm_timeout_s,  # loading a model on request can take minutes
        )
    except httpx.HTTPError as e:
        return f"server unreachable: {e}"
    if r.status_code != 200:
        try:
            return str(r.json().get("error", {}).get("message", r.text))[:300]
        except ValueError:
            return r.text[:300]
    return None


def run(models: list[str], pipelines: list[str], db: Path, limit: int | None) -> list[str]:
    from evals.run_answers import run as run_answers

    harness.use_database(db)
    skipped: list[str] = []
    for ref in models:
        reason = probe(ref)
        if reason:
            print(f"SKIP {ref}: {reason}", flush=True)
            skipped.append(f"`{ref}`: {reason}")
            continue
        for pipeline in pipelines:
            print(f"=== {ref} · {pipeline}", flush=True)
            run_answers(DATASET, REPO_ROOT, "vector", ref, db, limit, False, False, pipeline, False)
    return skipped


def comparison_rows(runs: list[RunSummary]) -> list[RunSummary]:
    """Latest full answers run on the dataset per (model, pipeline variant)."""
    latest: dict[tuple[str | None, str], RunSummary] = {}
    for r in runs:
        if r.kind == "answers" and r.dataset == DATASET and r.n and r.n >= 40:
            latest[(r.model, r.variant)] = r
    return sorted(latest.values(), key=lambda r: (r.variant, r.model or ""))


def _cell(key: str, v: float | None) -> str:
    if v is None:
        return "–"
    unit = METRICS[key][2]
    if unit == "rate":
        return f"{v * 100:.0f}%"
    if unit == "ms":
        return f"{v / 1000:.1f} s"
    if unit == "count":
        return f"{v:,.0f}"
    return f"{v:.3f}"


def render_md(rows: list[RunSummary], skipped: list[str]) -> str:
    models = sorted({r.model for r in rows if r.model})
    lines = [
        "## Local model comparison",
        "",
        f"Dataset `{DATASET}`, retrieval `vector` for the baseline, same agent settings for every model. "
        "Faithfulness is not compared here (see the module docstring of `evals/run_models.py`).",
        "",
    ]
    if len(models) < 2:
        lines += [
            f"Only one model has a full run so far ({', '.join(f'`{m}`' for m in models) or 'none'}). "
            "The local server serves only its loaded model unless *Switch model by request* is on in "
            "Unsloth Studio (Settings > API); turn it on, or load each model in turn, and run "
            "`python -m evals.run_models --models local:A,local:B`.",
            "",
        ]
    lines += [
        "| Pipeline | Model | " + " | ".join(METRICS[c][0] for c in COLUMNS) + " | Run |",
        "|---|---|" + "---|" * len(COLUMNS) + "---|",
    ]
    for r in rows:
        cells = [_cell(c, r.metrics.get(c)) for c in COLUMNS]
        lines.append(f"| {r.variant} | `{r.model}` | " + " | ".join(cells) + f" | {r.timestamp[:16]} |")
    if skipped:
        lines += ["", "Skipped in the last run:", *[f"- {s}" for s in skipped]]
    return "\n".join(lines)


def report(skipped: list[str] | None = None, write_md: bool = True) -> str:
    md = render_md(comparison_rows(all_runs()), skipped or [])
    print(md)
    if write_md:
        harness.update_results_md("models", md)
        print(f"updated {harness.RESULTS_MD}")
    return md


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", help="comma-separated local model refs (local:ID)")
    ap.add_argument("--pipelines", default="rag,agentic")
    ap.add_argument("--db", type=Path, default=harness.DEFAULT_DB)
    ap.add_argument("--limit", type=int, help="first N questions (such runs are left out of the table)")
    ap.add_argument("--report-only", action="store_true")
    ap.add_argument("--no-write-md", action="store_true")
    a = ap.parse_args()
    skipped: list[str] = []
    if not a.report_only:
        harness.use_database(a.db)
        models = [m.strip() for m in a.models.split(",")] if a.models else default_models()
        bad = [m for m in models if not m.startswith("local:")]
        if bad:
            ap.error(f"local models only (local:ID): {bad}")
        pipelines = [p.strip() for p in a.pipelines.split(",") if p.strip()]
        skipped = run(models, pipelines, a.db, a.limit)
    report(skipped, not a.no_write_md)


if __name__ == "__main__":
    main()
