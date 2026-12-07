"""Compare retrieval strategies on a golden dataset (no LLM involved).

    uv run python -m evals.run_retrieval                       # all modes, this repo, self_v1
    uv run python -m evals.run_retrieval --modes hybrid,hybrid_rerank --k 8 --no-write-md

Writes evals/results/retrieval-<timestamp>.json (config, git SHA, per-item results) and, unless
--no-write-md, the retrieval table in docs/RESULTS.md.
"""

from __future__ import annotations

import argparse
import json
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from evals import harness
from evals.dataset import REPO_ROOT, load
from evals.metrics import RChunk, mean, percentile, retrieval_metrics

KS = (1, 3, 5, 8)


def run(
    dataset: str, repo: Path, modes: list[str], db: Path, write_md: bool, label: str = ""
) -> dict[str, Any]:
    harness.use_database(db)
    from app.core.db import session_scope
    from app.rag.retrieval import retrieve

    items = [i for i in load(dataset) if i.answerable]
    print(f"indexing {repo} …", flush=True)
    snapshot_id, stats = harness.index_repo(repo, repo.name)
    print(f"  {stats.get('files')} files, {stats.get('chunks')} chunks, snapshot {snapshot_id}", flush=True)

    k_max = max(KS)
    per_item: list[dict[str, Any]] = []
    summary: dict[str, dict[str, Any]] = {}
    with session_scope() as s:
        # warm-up: load models and the vector matrix outside the timed loop
        retrieve(s, snapshot_id, "warm up", mode="hybrid_rerank", top_k=k_max)
        for mode in modes:
            latencies: list[float] = []
            rows: list[dict[str, Any]] = []
            for item in items:
                expected = harness.expected_spans(s, snapshot_id, item)
                t = time.perf_counter()
                res = retrieve(s, snapshot_id, item.question, mode=mode, top_k=k_max)  # type: ignore[arg-type]
                latencies.append((time.perf_counter() - t) * 1000)
                got = [RChunk(c.path, c.start_line, c.end_line, c.content) for c in res.chunks]
                m = {f"{name}@{k}": v for k in KS for name, v in retrieval_metrics(got, expected, k).items()}
                row = {
                    "id": item.id,
                    "category": item.category,
                    "mode": mode,
                    "metrics": m,
                    "latency_ms": round(latencies[-1], 1),
                    "top": [f"{c.path}:{c.start_line}-{c.end_line}" for c in res.chunks[:5]],
                }
                rows.append(row)
            per_item.extend(rows)
            agg = {key: mean(r["metrics"][key] for r in rows) for key in rows[0]["metrics"]}
            by_cat: dict[str, list[float]] = defaultdict(list)
            for r in rows:
                by_cat[r["category"]].append(r["metrics"]["recall@5"])
            summary[mode] = {
                **agg,
                "latency_p50_ms": percentile(latencies, 50),
                "latency_p95_ms": percentile(latencies, 95),
                "recall@5_by_category": {c: mean(v) for c, v in sorted(by_cat.items())},
            }
            print(
                f"  {mode:14s} R@5={harness.fmt(agg['recall@5'])} R@8={harness.fmt(agg['recall@8'])} "
                f"MRR={harness.fmt(agg['mrr@8'])} nDCG@8={harness.fmt(agg['ndcg@8'])} "
                f"p50={summary[mode]['latency_p50_ms']}ms",
                flush=True,
            )

    from app.core.config import get_settings

    cfg = get_settings()
    meta = harness.run_metadata(
        "retrieval",
        dataset,
        {
            "modes": modes,
            "ks": KS,
            "repo": str(repo),
            "index_stats": stats,
            "candidates": cfg.retrieval_candidates,
            "rerank_candidates": cfg.rerank_candidates,
            "rerank_max_chars": cfg.rerank_max_chars,
            "label": label,
        },
    )
    out = {"meta": meta, "n_items": len(items), "summary": summary, "items": per_item}
    harness.RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = meta["timestamp"].replace(":", "").replace("-", "")[:15]
    path = harness.RESULTS_DIR / f"retrieval-{stamp}{'-' + label if label else ''}.json"
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"wrote {path}")
    if write_md:
        harness.update_results_md("retrieval", render_md(out))
        print(f"updated {harness.RESULTS_MD}")
    return out


def render_md(out: dict[str, Any]) -> str:
    meta, summary = out["meta"], out["summary"]
    f = harness.fmt
    lines = [
        "## Retrieval strategies",
        "",
        f"Dataset `{meta['dataset']}` ({out['n_items']} answerable questions) on this repository "
        f"({meta['config']['index_stats'].get('chunks')} chunks). Embeddings `{meta['embedding_model']}` "
        f"(CPU), reranker `{meta['rerank_model']}` (CPU). Run {meta['timestamp']}, git `{meta['git']}`.",
        "",
        "| Mode | Recall@1 | Recall@5 | Recall@8 | Precision@5 | MRR | nDCG@8 | File recall@5 "
        "| p50 ms | p95 ms |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    best = max(summary, key=lambda m: summary[m]["ndcg@8"] or 0)
    for mode, s in summary.items():
        name = f"**{mode}**" if mode == best else mode
        lines.append(
            f"| {name} | {f(s['recall@1'])} | {f(s['recall@5'])} | {f(s['recall@8'])} | "
            f"{f(s['precision@5'])} | {f(s['mrr@8'])} | {f(s['ndcg@8'])} | {f(s['file_recall@5'])} | "
            f"{s['latency_p50_ms']} | {s['latency_p95_ms']} |"
        )
    cats = sorted({c for s in summary.values() for c in s["recall@5_by_category"]})
    lines += ["", "Recall@5 by question category:", "", "| Mode | " + " | ".join(cats) + " |"]
    lines.append("|---|" + "---|" * len(cats))
    for mode, s in summary.items():
        lines.append(f"| {mode} | " + " | ".join(f(s["recall@5_by_category"].get(c)) for c in cats) + " |")
    lines += [
        "",
        "Chunk-level metrics: a chunk is relevant if it overlaps the line span of an expected "
        "symbol (or contains the expected snippet). Latency is retrieval only (query embedding, "
        "search, fusion, rerank), measured after warm-up.",
    ]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dataset", default="self_v1")
    ap.add_argument("--repo", type=Path, default=REPO_ROOT)
    ap.add_argument("--modes", default="vector,keyword,hybrid,hybrid_rerank")
    ap.add_argument("--db", type=Path, default=harness.DEFAULT_DB)
    ap.add_argument("--no-write-md", action="store_true")
    ap.add_argument("--label", default="", help="tag for the result file, e.g. a reranker name")
    a = ap.parse_args()
    modes = [m.strip() for m in a.modes.split(",") if m.strip()]
    run(a.dataset, a.repo, modes, a.db, not a.no_write_md, a.label)


if __name__ == "__main__":
    main()
