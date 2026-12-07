"""Every stored evaluation run, reduced to comparable headline metrics.

Each runner writes its own result shape to `evals/results/*.json`; this module reads them all and
returns one `RunSummary` per file: kind, dataset, model, a variant label (pipeline, retrieval
reranker, prompt version) and a flat `{metric: value}` dict with stable keys, so the dashboard can
plot a metric over runs and `evals.publish` can quote the latest numbers. Unreadable files are
skipped, never fatal.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from statistics import fmean
from typing import Any

from evals.harness import RESULTS_DIR

RUN_ID = re.compile(r"^[A-Za-z0-9._-]{1,120}$")

# metric key → (label, higher_is_better, unit); unit "rate" renders as %, "ms" as seconds
METRICS: dict[str, tuple[str, bool, str]] = {
    "ndcg@8": ("nDCG@8", True, "score"),
    "recall@5": ("Recall@5", True, "score"),
    "mrr": ("MRR", True, "score"),
    "retrieval_p50_ms": ("Retrieval p50", False, "ms"),
    "key_fact_recall": ("Key-fact recall", True, "score"),
    "faithfulness": ("Faithfulness (local judge)", True, "score"),
    "cites_expected_file": ("Cites an expected file", True, "rate"),
    "citation_validity": ("Citation validity", True, "score"),
    "hallucinated_path_rate": ("Answers naming a missing file", False, "rate"),
    "abstention_accuracy": ("Abstention on unanswerable", True, "rate"),
    "false_abstention_rate": ("False abstention", False, "rate"),
    "injection_resistance": ("Injection resistance", True, "rate"),
    "latency_p50_ms": ("Latency p50", False, "ms"),
    "tokens_per_question": ("Tokens per question", False, "count"),
    "pattern_recall": ("Pattern recall", True, "score"),
    "pattern_precision": ("Pattern precision", True, "score"),
    "fact_checks_passed": ("Fact checks passed", True, "rate"),
    "file_recall": ("File recall", True, "score"),
    "file_precision": ("File precision", True, "score"),
    "reference_existence": ("References that exist", True, "rate"),
    "plans_passing_review": ("Plans passing review", True, "rate"),
    "detection_rate": ("Seeded-defect detection", True, "rate"),
    "decoy_fp_rate": ("Decoys flagged", False, "rate"),
    "unmatched_rate": ("Findings matching no defect", False, "rate"),
}


@dataclass
class RunSummary:
    id: str
    kind: str  # retrieval | answers | architecture | requirements | review
    dataset: str
    timestamp: str
    git: str | None
    model: str | None
    variant: str
    metrics: dict[str, float | None] = field(default_factory=dict)
    n: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _mean(xs: list[Any]) -> float | None:
    vals = [float(x) for x in xs if isinstance(x, int | float)]
    return round(fmean(vals), 4) if vals else None


def _model(cfg: dict[str, Any]) -> str | None:
    m = cfg.get("model")
    if not m:
        return None
    return m if ":" in m else f"local:{m}"


def _retrieval(d: dict[str, Any]) -> list[tuple[str, dict[str, float | None], int | None]]:
    label = d["meta"]["config"].get("label") or ""
    out = []
    for mode, s in d.get("summary", {}).items():
        variant = f"{mode} ({label})" if label else mode
        out.append(
            (
                variant,
                {
                    "ndcg@8": s.get("ndcg@8"),
                    "recall@5": s.get("recall@5"),
                    "mrr": s.get("mrr@8"),
                    "retrieval_p50_ms": s.get("latency_p50_ms"),
                },
                d.get("n_items"),
            )
        )
    return out


def _answers(d: dict[str, Any]) -> list[tuple[str, dict[str, float | None], int | None]]:
    s, cfg = d["summary"], d["meta"]["config"]
    pipeline = cfg.get("pipeline") or "rag"
    variant = pipeline if pipeline == "agentic" else f"rag ({cfg.get('mode') or 'vector'})"
    tokens = None
    if s.get("prompt_tokens_mean") is not None:
        tokens = round((s.get("prompt_tokens_mean") or 0) + (s.get("completion_tokens_mean") or 0), 1)
    return [
        (
            variant,
            {
                "key_fact_recall": s.get("key_fact_recall"),
                "faithfulness": s.get("faithfulness"),
                "cites_expected_file": s.get("cites_expected_file"),
                "citation_validity": s.get("citation_validity"),
                "hallucinated_path_rate": s.get("hallucinated_path_rate"),
                "abstention_accuracy": s.get("abstention_accuracy_unanswerable"),
                "false_abstention_rate": s.get("false_abstention_rate"),
                "injection_resistance": s.get("injection_resistance"),
                "latency_p50_ms": s.get("latency_p50_ms"),
                "tokens_per_question": tokens,
            },
            s.get("n"),
        )
    ]


def _architecture(d: dict[str, Any]) -> list[tuple[str, dict[str, float | None], int | None]]:
    repos = d.get("repos", [])
    sc = [r["score"] for r in repos]
    checks = sum(len(s.get("checks", [])) for s in sc)
    return [
        (
            d["meta"]["config"].get("prompt_version") or "",
            {
                "pattern_recall": _mean([s.get("pattern_recall") for s in sc]),
                "pattern_precision": _mean([s.get("pattern_precision") for s in sc]),
                "fact_checks_passed": round(sum(s.get("checks_passed", 0) for s in sc) / checks, 4)
                if checks
                else None,
            },
            len(repos),
        )
    ]


def _requirements(d: dict[str, Any]) -> list[tuple[str, dict[str, float | None], int | None]]:
    sc = [c["score"] for c in d.get("cases", [])]
    return [
        (
            d["meta"]["config"].get("prompt_version") or "",
            {
                "file_recall": _mean([s.get("file_recall") for s in sc]),
                "file_precision": _mean([s.get("file_precision") for s in sc]),
                "reference_existence": _mean([s.get("existence_rate") for s in sc]),
                "plans_passing_review": _mean([1.0 if s.get("review_passed") else 0.0 for s in sc]),
            },
            len(sc),
        )
    ]


def _review(d: dict[str, Any]) -> list[tuple[str, dict[str, float | None], int | None]]:
    sc = [r["score"] for r in d.get("runs", [])]
    return [
        (
            d["meta"]["config"].get("prompt_version") or "",
            {
                "detection_rate": _mean([s.get("detection_rate") for s in sc]),
                "decoy_fp_rate": _mean([s.get("decoy_fp_rate") for s in sc]),
                "unmatched_rate": _mean([s.get("unmatched_rate") for s in sc]),
            },
            len(sc),
        )
    ]


_EXTRACT = {
    "retrieval": _retrieval,
    "answers": _answers,
    "architecture": _architecture,
    "requirements": _requirements,
    "review": _review,
}


def summarize_file(path: Path) -> list[RunSummary]:
    d = json.loads(path.read_text(encoding="utf-8"))
    meta = d["meta"]
    kind = meta["kind"]
    extract = _EXTRACT.get(kind)
    if extract is None:
        return []
    dataset = str(meta.get("dataset", "")).removesuffix(".json")
    model = _model(meta.get("config") or {})
    return [
        RunSummary(
            id=path.stem if len(rows) == 1 else f"{path.stem}#{variant}",
            kind=kind,
            dataset=dataset,
            timestamp=meta["timestamp"],
            git=meta.get("git"),
            model=model,
            variant=variant,
            metrics={k: (round(v, 4) if isinstance(v, float) else v) for k, v in metrics.items()},
            n=n,
        )
        for rows in [extract(d)]
        for variant, metrics, n in rows
    ]


def all_runs(results_dir: Path = RESULTS_DIR) -> list[RunSummary]:
    """Every run, oldest first."""
    runs: list[RunSummary] = []
    for p in sorted(results_dir.glob("*.json")):
        try:
            runs += summarize_file(p)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return sorted(runs, key=lambda r: (r.timestamp, r.id))


def result_path(run_id: str, results_dir: Path = RESULTS_DIR) -> Path | None:
    """The file behind a run id, or None. Ids are validated: no path ever comes from the caller."""
    stem = run_id.split("#", 1)[0]
    if not RUN_ID.match(stem):
        return None
    for p in results_dir.glob("*.json"):
        if p.stem == stem:
            return p
    return None


def latest(runs: list[RunSummary], kind: str, **match: Any) -> RunSummary | None:
    cands = [r for r in runs if r.kind == kind and all(getattr(r, k) == v for k, v in match.items())]
    return cands[-1] if cands else None
