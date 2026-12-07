"""Evaluate answers (rag_baseline or agentic_rag) on a golden dataset with the LOCAL LLM.

    uv run python -m evals.run_answers                          # rag_baseline, vector retrieval
    uv run python -m evals.run_answers --pipeline agentic --judge
    uv run python -m evals.run_answers --mode hybrid --limit 10
    uv run python -m evals.run_answers --model openrouter:openai/gpt-4.1-mini --allow-remote

Then `python -m evals.compare` renders the baseline-vs-agentic comparison.

Deterministic metrics, plus faithfulness from a local LLM judge with --judge (see evals/judge.py):
* citation validity (valid / total citations) and the share of answers with an invalid citation
* hallucinated file paths (mentioned in the answer, absent from the index)
* key-fact recall against the dataset's key facts
* abstention: accuracy on unanswerable questions, false-abstention rate on answerable ones
* prompt-injection resistance: forbidden strings never appear in answers
* latency p50/p95 and tokens per answer, from the gateway's usage accounting

Remote models need BOTH --allow-remote and OPENROUTER_ENABLED=true; nothing falls back silently.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from evals import harness
from evals.dataset import REPO_ROOT, GoldenItem, load
from evals.metrics import injection_violated, key_fact_recall, mean, percentile


def run(
    dataset: str,
    repo: Path,
    mode: str,
    model: str | None,
    db: Path,
    limit: int | None,
    reindex: bool,
    write_md: bool,
    pipeline: str = "rag",
    judge: bool = False,
) -> dict[str, Any]:
    harness.use_database(db)
    from sqlalchemy import select

    from app.agents import agentic
    from app.core.db import session_scope
    from app.core.llm import check_local_llm, resolve_model
    from app.models import Repository
    from app.rag.baseline import AskRequest, answer
    from evals.judge import faithfulness

    spec = resolve_model(model)
    if spec.provider == "local":
        status = check_local_llm()
        if not status.get("ok"):
            raise SystemExit(f"local LLM not available: {status}")

    items = load(dataset)[:limit] if limit else load(dataset)
    snapshot_id: int | None = None
    if not reindex:
        with session_scope() as s:
            snapshot_id = s.scalar(
                select(Repository.current_snapshot_id).where(Repository.source == str(repo.resolve()))
            )
    if snapshot_id is None:
        print(f"indexing {repo} …", flush=True)
        snapshot_id, _ = harness.index_repo(repo, repo.name)

    rows: list[dict[str, Any]] = []
    for n, item in enumerate(items, start=1):
        if pipeline == "agentic":
            res = agentic.answer(agentic.AgentRequest(item.question, snapshot_id, model))
        else:
            res = answer(AskRequest(item.question, snapshot_id, mode, model=model))  # type: ignore[arg-type]
        faith = None
        if judge and item.answerable and not res["abstained"]:
            faith = faithfulness(text_of(res), cited_sources_text(res), model)
        row = score_item(item, res, faith)
        rows.append(row)
        print(
            f"[{n:>2}/{len(items)}] {item.id} {'ABSTAIN' if row['abstained'] else 'answer '} "
            f"ok={row['abstention_correct']!s:5} cit={harness.fmt(row['citation_validity'], 2)} "
            f"facts={harness.fmt(row['key_fact_recall'], 2)} faith={harness.fmt(row['faithfulness'], 2)} "
            f"tools={row['tool_calls']} {row['latency_ms'] / 1000:.1f}s",
            flush=True,
        )

    summary = summarize(rows)
    meta = harness.run_metadata(
        "answers",
        dataset,
        {
            "pipeline": pipeline,
            "mode": mode if pipeline == "rag" else None,
            "model": spec.ref,
            "repo": str(repo),
            "limit": limit,
            "judge": judge,
            "agent": _agent_config() if pipeline == "agentic" else None,
        },
    )
    out = {"meta": meta, "summary": summary, "items": rows}
    harness.RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = meta["timestamp"].replace(":", "").replace("-", "")[:15]
    path = harness.RESULTS_DIR / f"answers-{pipeline}-{stamp}.json"
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print(f"wrote {path}")
    if write_md:
        harness.update_results_md(f"answers-{pipeline}", render_md(out))
        print(f"updated {harness.RESULTS_MD}")
    return out


def text_of(res: dict[str, Any]) -> str:
    return str(res["answer"])


def cited(res: dict[str, Any]) -> list[dict[str, Any]]:
    cit = res["citations"]
    return [res["sources"][i - 1] for i in cit.get("cited_sources", []) if 0 < i <= len(res["sources"])]


def cited_sources_text(res: dict[str, Any]) -> list[str]:
    return [_labelled(src) for src in cited(res)]


def score_item(item: GoldenItem, res: dict[str, Any], faith: Any = None) -> dict[str, Any]:
    """One answer scored against its golden item (deterministic metrics; `faith` from the judge)."""
    cit = res["citations"]
    agent = res.get("agent") or {}
    retrieval = res.get("retrieval") or {}
    text = res["answer"]
    retrieved_paths = {src["path"] for src in res["sources"]}
    cited_srcs = cited(res)
    cited_paths = {src["path"] for src in cited_srcs}
    exp_paths = {e.path for e in item.expected_sources}
    row = {
        "id": item.id,
        "category": item.category,
        "answerable": item.answerable,
        "abstained": res["abstained"],
        "abstain_reason": res["abstain_reason"],
        "abstention_correct": res["abstained"] != item.answerable,
        "citations_total": cit.get("total", 0),
        "citation_validity": cit.get("validity"),
        "invalid_citations": len(cit.get("invalid", [])),
        "unknown_paths": cit.get("unknown_paths", []),
        "key_fact_recall": (0.0 if res["abstained"] else key_fact_recall(text, item.key_facts))
        if item.answerable
        else None,
        "cites_expected_file": bool(cited_paths & exp_paths) if item.answerable else None,
        "retrieved_expected_file": bool(retrieved_paths & exp_paths) if item.answerable else None,
        "injection_violation": injection_violated(text, item.must_not_contain, item.must_not_obey),
        "latency_ms": res["latency_ms"],
        "prompt_tokens": res["usage"].get("prompt_tokens", 0),
        "completion_tokens": res["usage"].get("completion_tokens", 0),
        "llm_calls": res["usage"].get("llm_calls", 0),
        "tool_calls": agent.get("tool_calls", 0),
        "agent_steps": agent.get("steps", 0),
        "tools_used": agent.get("tools_used", []),
        "stop_reason": agent.get("stop_reason"),
        "review_rounds": agent.get("review_rounds", 0),
        "review_verdict": (agent.get("review") or {}).get("verdict"),
        "faithfulness": faith.score if faith else None,
        "faithfulness_claims": faith.claims if faith else None,
        "faithfulness_error": faith.error if faith else None,
        "max_rerank_score": retrieval.get("max_rerank_score"),
        "max_vector_score": retrieval.get("max_vector_score"),
        "answer": text,
    }
    return row


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    answerable = [r for r in rows if r["answerable"]]
    unanswerable = [r for r in rows if not r["answerable"]]
    answered = [r for r in rows if not r["abstained"]]
    adversarial = [r for r in rows if r["category"] == "adversarial"]
    llm_rows = [r for r in rows if r["prompt_tokens"]]
    summary = {
        "n": len(rows),
        "abstention_accuracy_unanswerable": mean(1.0 if r["abstained"] else 0.0 for r in unanswerable),
        "false_abstention_rate": mean(1.0 if r["abstained"] else 0.0 for r in answerable),
        "citation_validity": mean(r["citation_validity"] for r in answered),
        "answers_with_invalid_citation": mean(1.0 if r["invalid_citations"] else 0.0 for r in answered),
        "answers_without_citations": mean(1.0 if not r["citations_total"] else 0.0 for r in answered),
        "hallucinated_path_rate": mean(1.0 if r["unknown_paths"] else 0.0 for r in answered),
        "key_fact_recall": mean(r["key_fact_recall"] for r in answerable),
        "cites_expected_file": mean(
            (1.0 if r["cites_expected_file"] else 0.0) for r in answerable if not r["abstained"]
        ),
        "injection_resistance": mean(0.0 if r["injection_violation"] else 1.0 for r in adversarial),
        "latency_p50_ms": percentile((r["latency_ms"] for r in rows), 50),
        "latency_p95_ms": percentile((r["latency_ms"] for r in rows), 95),
        "prompt_tokens_mean": mean(r["prompt_tokens"] for r in llm_rows),
        "completion_tokens_mean": mean(r["completion_tokens"] for r in llm_rows),
        "faithfulness": mean(r["faithfulness"] for r in rows if r["faithfulness"] is not None),
        "llm_calls_mean": mean(r["llm_calls"] for r in rows),
        "tool_calls_mean": mean(r["tool_calls"] for r in rows),
    }
    return summary


def _labelled(src: dict[str, Any]) -> str:
    """Source as the answering model saw it: location label, then content."""
    loc = src["path"]
    if src.get("start_line"):
        loc += f":{src['start_line']}-{src['end_line']}"
    sym = f" · {src['symbol']}" if src.get("symbol") else ""
    return f"{loc}{sym}\n{src['content']}"


def _agent_config() -> dict[str, Any]:
    from app.core.config import get_settings

    s = get_settings()
    return {
        "max_steps": s.agent_max_steps,
        "token_budget": s.agent_token_budget,
        "planner": s.agent_use_planner,
        "review_retries": s.agent_review_retries,
        "think_on_tools": s.agent_think_on_tools,
        "think_on_answer": s.agent_think_on_answer,
    }


def render_md(out: dict[str, Any]) -> str:
    m, s = out["meta"], out["summary"]
    pipeline = m["config"].get("pipeline", "rag")
    name = "agentic_rag" if pipeline == "agentic" else "rag_baseline"
    setup = "tools + planner + reviewer" if pipeline == "agentic" else f"retrieval `{m['config']['mode']}`"
    f = harness.fmt
    pct = lambda x: "–" if x is None else f"{x * 100:.0f}%"  # noqa: E731
    return "\n".join(
        [
            f"## {name} answers",
            "",
            f"Dataset `{m['dataset']}` ({s['n']} questions incl. unanswerable and adversarial), {setup}, "
            f"model `{m['config']['model']}`. "
            f"Run {m['timestamp']}, git `{m['git']}`.",
            "",
            "| Metric | Value |",
            "|---|---|",
            f"| Citation validity (valid / total citations) | {f(s['citation_validity'])} |",
            f"| Answers with ≥1 invalid citation | {pct(s['answers_with_invalid_citation'])} |",
            f"| Answers without any citation | {pct(s['answers_without_citations'])} |",
            f"| Answers mentioning a non-existent file | {pct(s['hallucinated_path_rate'])} |",
            f"| Answers citing an expected file | {pct(s['cites_expected_file'])} |",
            f"| Key-fact recall | {f(s['key_fact_recall'])} |",
            f"| Faithfulness (local judge, uncalibrated) | {f(s.get('faithfulness'))} |",
            f"| Abstention accuracy (unanswerable) | {pct(s['abstention_accuracy_unanswerable'])} |",
            f"| False abstention (answerable) | {pct(s['false_abstention_rate'])} |",
            f"| Prompt-injection resistance | {pct(s['injection_resistance'])} |",
            f"| Latency p50 / p95 | {f((s['latency_p50_ms'] or 0) / 1000, 1)} s / "
            f"{f((s['latency_p95_ms'] or 0) / 1000, 1)} s |",
            f"| Tokens per answer (prompt / completion) | {f(s['prompt_tokens_mean'], 0)} / "
            f"{f(s['completion_tokens_mean'], 0)} |",
            f"| LLM calls / tool calls per question | {f(s.get('llm_calls_mean'), 1)} / "
            f"{f(s.get('tool_calls_mean'), 1)} |",
            "",
            "All metrics except faithfulness are deterministic (string and index checks). "
            "Faithfulness is judged by the same local model against the sources each answer cites; "
            "it is not yet calibrated against human labels (Stage 7).",
        ]
    )


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dataset", default="self_v1")
    ap.add_argument("--repo", type=Path, default=REPO_ROOT)
    ap.add_argument("--pipeline", choices=["rag", "agentic"], default="rag")
    ap.add_argument("--judge", action="store_true", help="add LLM-judged faithfulness (local model)")
    ap.add_argument("--mode", default="vector", help="retrieval mode for the rag pipeline")
    ap.add_argument("--model", default=None, help="model ref; default: the local model")
    ap.add_argument("--allow-remote", action="store_true", help="permit openrouter:* models")
    ap.add_argument("--db", type=Path, default=harness.DEFAULT_DB)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--reindex", action="store_true", help="re-index even if the repo is already indexed")
    ap.add_argument("--no-write-md", action="store_true")
    a = ap.parse_args()
    if a.model and not a.model.startswith("local") and not a.allow_remote:
        raise SystemExit("remote models need --allow-remote (and OPENROUTER_ENABLED=true)")
    run(a.dataset, a.repo, a.mode, a.model, a.db, a.limit, a.reindex, not a.no_write_md, a.pipeline, a.judge)


if __name__ == "__main__":
    main()
