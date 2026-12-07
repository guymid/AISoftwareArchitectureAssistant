"""Judge calibration: how far can the local faithfulness judge be trusted?

    uv run python -m evals.calibrate_judge build              # answers to label (local LLM, ~20 min)
    uv run python -m evals.calibrate_judge judge              # run the configured local judge on them
    uv run python -m evals.calibrate_judge judge --model local:unsloth/Inkling-2-Mini-GGUF
    uv run python -m evals.calibrate_judge report             # agreement + κ → docs/RESULTS.md

**build** answers 16 answerable `self_v1` questions with both pipelines (32 real answers) and
asks the local model to plant exactly one unsupported change in 8 of them ("perturbed"), so the
set holds answers that are known to be wrong, not only the near-perfect ones the pipelines
produce. The 40 items are shuffled and stored with the sources each answer cites, in
`evals/labels/judge_v1.jsonl`.

**Labelling is done by a person**, in the app (Evaluation → Label answers), which shows only the
question, the answer and its cited sources: never the judge's score or whether the item was
perturbed. Labels (faithful / partial / unfaithful, with a note) go to
`evals/labels/judge_v1.human.json`. Nothing in this module writes a human label.

**report** maps each judge score to the same scale (1.0 faithful, ≥ 0.5 partial, else
unfaithful) and publishes, per judge: agreement and Cohen's κ against the human labels (3-way
and faithful-vs-not), the confusion matrix, how many perturbed answers the judge caught, and the
κ between two judges, which needs no human labels.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from evals import harness
from evals.dataset import REPO_ROOT, load
from evals.metrics import FAITH_LABELS, cohens_kappa, faith_label

LABELS_DIR = Path(__file__).parent / "labels"
SET = "judge_v1"
ITEMS = LABELS_DIR / f"{SET}.jsonl"
HUMAN = LABELS_DIR / f"{SET}.human.json"
N_QUESTIONS = 16
N_PERTURBED = 8
SEED = 7

PERTURB_PROMPT = """You create test data for checking an answer-faithfulness judge.
Pick exactly ONE factual detail about the code in the answer below (a number, a name, a file path, \
a default value, or what a function does) and give a replacement that makes that claim no longer \
supported by the sources. "old" must be copied character for character from the answer and be \
short (a few words); "new" replaces it; nothing else in the answer changes.
Reply with JSON only: {"old": "<exact text from the answer>", "new": "<replacement>", \
"change": "<what is now wrong>"}"""


# --------------------------------------------------------------------------------- persistence


def load_items(path: Path | None = None) -> list[dict[str, Any]]:
    path = path or ITEMS
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def save_items(items: list[dict[str, Any]], path: Path | None = None) -> None:
    path = path or ITEMS
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items), encoding="utf-8")
    tmp.replace(path)


def load_human(path: Path | None = None) -> dict[str, dict[str, Any]]:
    path = path or HUMAN
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save_human_label(
    item_id: str, label: str | None, note: str = "", path: Path | None = None
) -> dict[str, Any]:
    """Store (or with label=None, clear) one human label. Called by the labelling API."""
    path = path or HUMAN
    if label is not None and label not in FAITH_LABELS:
        raise ValueError(f"label must be one of {FAITH_LABELS}")
    labels = load_human(path)
    if label is None:
        labels.pop(item_id, None)
        entry: dict[str, Any] = {}
    else:
        entry = {
            "label": label,
            "note": note.strip()[:2_000],
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
        labels[item_id] = entry
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(dict(sorted(labels.items())), indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    tmp.replace(path)
    return entry


def blind_items() -> list[dict[str, Any]]:
    """What the labeller sees: no judge scores, no perturbation flag, no pipeline."""
    human = load_human()
    return [
        {
            "id": i["id"],
            "question": i["question"],
            "answer": i["answer"],
            "sources": i["sources"],
            "human": human.get(i["id"]),
        }
        for i in load_items()
    ]


# --------------------------------------------------------------------------------------- build


def _setup(db: Path) -> int:
    os.environ.setdefault("LLM_CASSETTE_MODE", "auto")  # re-runs reuse responses (a cache, not CI)
    os.environ.setdefault("LLM_CASSETTE_DIR", str(REPO_ROOT / ".data" / "cassettes" / SET))
    harness.use_database(db)
    from sqlalchemy import select

    from app.core.db import session_scope
    from app.core.llm import check_local_llm
    from app.models import Repository

    status = check_local_llm()
    if not status.get("ok"):
        raise SystemExit(f"local LLM not available: {status}")
    with session_scope() as s:
        sid = s.scalar(
            select(Repository.current_snapshot_id).where(Repository.source == str(REPO_ROOT.resolve()))
        )
    if sid is None:
        print("indexing this repository …", flush=True)
        sid, _ = harness.index_repo(REPO_ROOT, REPO_ROOT.name)
    return sid


def _cited_blocks(res: dict[str, Any]) -> list[dict[str, str]]:
    from evals.run_answers import _labelled, cited

    out = []
    for n in res["citations"].get("cited_sources", []):
        if 0 < n <= len(res["sources"]):
            src = res["sources"][n - 1]
            label, _, text = _labelled(src).partition("\n")
            out.append({"n": str(n), "label": label, "text": text[:4_000]})
    if not out:  # keep the shape stable for answers without valid citations
        out = [
            {"n": str(i), "label": _labelled(s).partition("\n")[0], "text": ""}
            for i, s in enumerate(cited(res), 1)
        ]
    return out


def apply_perturbation(answer: str, data: Any) -> tuple[str, str] | None:
    """Apply the model's {"old", "new"} substitution. None unless `old` occurs exactly once in the
    answer and `new` differs: the code makes the change, so a model that only claims to have
    changed something cannot produce an unchanged "perturbed" answer."""
    if not isinstance(data, dict):
        return None
    old, new = str(data.get("old", "")), str(data.get("new", ""))
    if not old.strip() or not new.strip() or old == new or answer.count(old) != 1:
        return None
    return answer.replace(old, new, 1), str(data.get("change", "")) or f"{old!r} -> {new!r}"


def _perturb(answer: str, sources: list[dict[str, str]]) -> tuple[str, str] | None:
    from langchain_core.messages import HumanMessage, SystemMessage

    from app.core.llm import get_chat_model
    from app.rag.citations import strip_reasoning

    blocks = "\n\n".join(
        f'<source id="{s["n"]}">\n{s["label"]}\n{s["text"][:2_000]}\n</source>' for s in sources
    )
    msg = get_chat_model(role="judge_perturb", thinking=False).invoke(
        [SystemMessage(PERTURB_PROMPT), HumanMessage(f"SOURCES:\n\n{blocks}\n\nANSWER:\n{answer}")]
    )
    text = strip_reasoning(msg.content if isinstance(msg.content, str) else str(msg.content))
    m = re.search(r"\{.*\}", text, re.S)
    try:
        data = json.loads(m.group(0)) if m else None
    except json.JSONDecodeError:
        data = None
    return apply_perturbation(answer, data)


def build(db: Path, force: bool) -> None:
    if ITEMS.exists() and not force:
        raise SystemExit(f"{ITEMS} exists (labels may refer to it); pass --force to rebuild")
    if force and load_human():
        raise SystemExit(f"{HUMAN} holds human labels for the current set; move it away before rebuilding")
    sid = _setup(db)
    from app.agents import agentic
    from app.rag.baseline import AskRequest, answer

    rng = random.Random(SEED)
    pool = [i for i in load("self_v1") if i.answerable and i.category != "adversarial"]
    questions = sorted(rng.sample(pool, N_QUESTIONS), key=lambda i: i.id)
    items: list[dict[str, Any]] = []
    for q in questions:
        for pipeline in ("rag", "agentic"):
            print(f"{pipeline:8} {q.id}", flush=True)
            if pipeline == "agentic":
                res = agentic.answer(agentic.AgentRequest(q.question, sid, None))
            else:
                res = answer(AskRequest(q.question, sid, "vector"))
            if res["abstained"]:
                continue  # nothing to judge
            items.append(
                {
                    "source_question": q.id,
                    "pipeline": pipeline,
                    "variant": "real",
                    "question": q.question,
                    "answer": res["answer"],
                    "sources": _cited_blocks(res),
                }
            )
    # try answers in a seeded order until N_PERTURBED substitutions apply cleanly
    perturbed: list[dict[str, Any]] = []
    for item in rng.sample(items, len(items)):
        if len(perturbed) >= N_PERTURBED:
            break
        out = _perturb(item["answer"], item["sources"])
        if out is None:
            print(f"perturbation not applicable to {item['source_question']}/{item['pipeline']}", flush=True)
            continue
        perturbed.append(item | {"variant": "perturbed", "answer": out[0], "change": out[1]})
    items += perturbed
    rng.shuffle(items)
    for n, item in enumerate(items, start=1):
        item["id"] = f"L{n:02d}"
        item["judges"] = {}
    save_items(items)
    print(f"wrote {len(items)} items to {ITEMS}")


# --------------------------------------------------------------------------------------- judge


def judge(db: Path, model: str | None) -> None:
    from app.core.llm import resolve_model
    from evals.judge import faithfulness

    items = load_items()
    if not items:
        raise SystemExit("no items; run `build` first")
    _setup(db)
    ref = resolve_model(model).ref
    for n, item in enumerate(items, start=1):
        texts = [f"{s['label']}\n{s['text']}" for s in item["sources"]]
        f = faithfulness(item["answer"], texts, model)
        item["judges"][ref] = {"score": f.score, "claims": f.claims, "error": f.error}
        print(f"[{n:>2}/{len(items)}] {item['id']} {ref} score={f.score}", flush=True)
    save_items(items)
    print(f"stored {ref} scores in {ITEMS}")


# -------------------------------------------------------------------------------------- report


def calibration(items: list[dict[str, Any]], human: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Agreement figures for every judge present in `items` (pure: no I/O)."""
    judges = sorted({j for i in items for j in i.get("judges", {})})
    perturbed = [i for i in items if i.get("variant") == "perturbed"]
    out: dict[str, Any] = {
        "set": SET,
        "items": len(items),
        "perturbed": len(perturbed),
        "labelled": sum(1 for i in items if i["id"] in human),
        "human_distribution": dict(Counter(human[i["id"]]["label"] for i in items if i["id"] in human)),
        "judges": {},
        "judge_pairs": [],
    }
    labels_by_judge: dict[str, dict[str, str]] = {}
    for j in judges:
        raw = {i["id"]: faith_label(i["judges"][j]["score"]) for i in items if j in i.get("judges", {})}
        lab: dict[str, str] = {k: v for k, v in raw.items() if v is not None}
        labels_by_judge[j] = lab
        pairs = [(human[k]["label"], v) for k, v in lab.items() if k in human]
        h, jl = [p[0] for p in pairs], [p[1] for p in pairs]
        binary = (
            ["faithful" if x == "faithful" else "not" for x in h],
            ["faithful" if x == "faithful" else "not" for x in jl],
        )
        caught = [i for i in perturbed if i["id"] in lab and lab[i["id"]] != "faithful"]
        real = [i for i in items if i.get("variant") != "perturbed" and i["id"] in lab]
        scores = [i["judges"][j]["score"] for i in items if j in i.get("judges", {})]
        out["judges"][j] = {
            "scored": len(lab),
            "unscored": len(scores) - len(lab),
            "distribution": dict(Counter(lab.values())),
            "n_vs_human": len(pairs),
            "agreement": round(sum(1 for a, b in pairs if a == b) / len(pairs), 4) if pairs else None,
            "kappa": _r(cohens_kappa(h, jl)),
            "agreement_binary": round(sum(1 for a, b in zip(*binary, strict=True) if a == b) / len(pairs), 4)
            if pairs
            else None,
            "kappa_binary": _r(cohens_kappa(*binary)),
            "confusion": {
                hl: {jlab: sum(1 for a, b in pairs if a == hl and b == jlab) for jlab in FAITH_LABELS}
                for hl in FAITH_LABELS
            },
            "perturbed_caught": len(caught),
            "perturbed_scored": sum(1 for i in perturbed if i["id"] in lab),
            # the base rate: a judge that flags every answer "catches" every perturbation too
            "real_flagged": sum(1 for i in real if lab[i["id"]] != "faithful"),
            "real_scored": len(real),
        }
    for a_i, a in enumerate(judges):
        for b in judges[a_i + 1 :]:
            common = sorted(set(labels_by_judge[a]) & set(labels_by_judge[b]))
            la = [labels_by_judge[a][k] for k in common]
            lb = [labels_by_judge[b][k] for k in common]
            out["judge_pairs"].append(
                {
                    "a": a,
                    "b": b,
                    "n": len(common),
                    "agreement": round(sum(1 for x, y in zip(la, lb, strict=True) if x == y) / len(common), 4)
                    if common
                    else None,
                    "kappa": _r(cohens_kappa(la, lb)),
                }
            )
    return out


def _r(x: float | None) -> float | None:
    return None if x is None else round(x, 3)


def render_md(cal: dict[str, Any]) -> str:
    f = harness.fmt
    lines = [
        "## Judge calibration",
        "",
        f"Set `{cal['set']}`: {cal['items']} answers to `self_v1` questions from both pipelines, "
        f"{cal['perturbed']} of them perturbed (one unsupported detail planted by the local model). "
        f"Human labels: **{cal['labelled']} of {cal['items']}**"
        + (
            f" ({', '.join(f'{k} {v}' for k, v in sorted(cal['human_distribution'].items()))})."
            if cal["labelled"]
            else "."
        ),
        "Judge scores map to the label scale as 1.0 → faithful, ≥ 0.5 → partial, below → unfaithful. "
        "*Flagged* means scored below 1.0; compare the perturbed rate with the real-answer base rate.",
        "",
    ]
    if not cal["judges"]:
        lines.append("No judge has scored the set yet (`python -m evals.calibrate_judge judge`).")
        return "\n".join(lines)
    lines += [
        "| Judge | Scored | Perturbed flagged | Real flagged (base rate) | vs human: n | Agreement "
        "| κ (3-way) | Agreement (faithful vs not) | κ (binary) |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for j, s in cal["judges"].items():
        cells = [
            f"`{j}`",
            str(s["scored"]),
            f"{s['perturbed_caught']}/{s['perturbed_scored']}",
            f"{s['real_flagged']}/{s['real_scored']}",
            str(s["n_vs_human"]),
            f(s["agreement"], 2),
            f(s["kappa"], 2),
            f(s["agreement_binary"], 2),
            f(s["kappa_binary"], 2),
        ]
        lines.append("| " + " | ".join(cells) + " |")
    for p in cal["judge_pairs"]:
        lines += [
            "",
            f"Judge vs judge (`{p['a']}` / `{p['b']}`, {p['n']} items): "
            f"agreement {f(p['agreement'], 2)}, κ {f(p['kappa'], 2)}.",
        ]
    if cal["labelled"] == 0:
        lines += [
            "",
            "**κ against humans is not available yet:** no answer has a human label. Until it is, treat the "
            "faithfulness numbers elsewhere in this file as a relative signal between pipelines, not an "
            "absolute score. Label the set in the app under Evaluation → Label answers, then rerun `report`.",
        ]
    elif cal["labelled"] < cal["items"]:
        lines += ["", f"Partial: {cal['items'] - cal['labelled']} answers are still unlabelled; κ will move."]
    for j, s in cal["judges"].items():
        if s["n_vs_human"]:
            lines += [
                "",
                f"Confusion for `{j}` (rows: human, columns: judge):",
                "",
                "| human \\ judge | " + " | ".join(FAITH_LABELS) + " |",
                "|---" * 4 + "|",
            ]
            for hl in FAITH_LABELS:
                lines.append(
                    f"| {hl} | " + " | ".join(str(s["confusion"][hl][jl]) for jl in FAITH_LABELS) + " |"
                )
    return "\n".join(lines)


def report(write_md: bool) -> dict[str, Any]:
    items = load_items()
    if not items:
        raise SystemExit("no items; run `build` first")
    cal = calibration(items, load_human())
    print(
        json.dumps(
            {k: v for k, v in cal.items() if k != "judges"}
            | {
                "judges": {
                    j: {k: v for k, v in s.items() if k != "confusion"} for j, s in cal["judges"].items()
                }
            },
            indent=2,
        )
    )
    if write_md:
        harness.update_results_md("judge", render_md(cal))
        print(f"updated {harness.RESULTS_MD}")
    return cal


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--force", action="store_true")
    j = sub.add_parser("judge")
    j.add_argument("--model", default=None, help="judge model ref; default: the configured local model")
    r = sub.add_parser("report")
    r.add_argument("--no-write-md", action="store_true")
    for p in (b, j):
        p.add_argument("--db", type=Path, default=harness.DEFAULT_DB)
    a = ap.parse_args()
    if a.cmd == "build":
        build(a.db, a.force)
    elif a.cmd == "judge":
        if a.model and not a.model.startswith(("local:", "local_alt")):
            raise SystemExit("calibration judges are local models only")
        judge(a.db, a.model)
    else:
        report(not a.no_write_md)


if __name__ == "__main__":
    main()
