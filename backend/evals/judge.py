"""LLM-as-judge faithfulness with the LOCAL model (RAGAS-style, in one call).

The judge lists the answer's factual claims and marks each as supported or not by the sources
the answer cites. faithfulness = supported / claims. "Cited sources" rather than "everything
retrieved", so both pipelines are judged on the same terms: what the answer points the reader at.

Caveats, stated wherever the number is published: the judge is the same local model that wrote
the answers (self-preference bias is possible) and has not yet been calibrated against human
labels; Stage 7 adds that calibration. Use it to compare pipelines, not as an absolute score.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

JUDGE_PROMPT = """You check whether an answer about a codebase is faithful to its sources.

1. Split the answer into its atomic factual claims about the code (ignore filler, headings and \
hedges; at most 12 claims).
2. For each claim, decide whether the SOURCES state or directly imply it. Outside knowledge does \
not count. A claim about a file, symbol, value or behaviour that the sources do not show is \
unsupported.

Reply with JSON only:
{"claims": [{"claim": "...", "supported": true}, ...]}"""


@dataclass
class Faithfulness:
    score: float | None
    claims: list[dict[str, Any]]
    error: str | None = None


def _parse(text: str) -> list[dict[str, Any]] | None:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    claims = data.get("claims") if isinstance(data, dict) else None
    if not isinstance(claims, list):
        return None
    return [c for c in claims if isinstance(c, dict) and "supported" in c]


def faithfulness(answer: str, sources: list[str], model: str | None = None) -> Faithfulness:
    from langchain_core.messages import HumanMessage, SystemMessage

    from app.core.llm import get_chat_model
    from app.rag.citations import strip_reasoning

    if not sources:
        return Faithfulness(0.0, [], "no cited sources")
    blocks = "\n\n".join(f'<source id="{i}">\n{s[:2_500]}\n</source>' for i, s in enumerate(sources, 1))
    llm = get_chat_model(model, role="judge_faithfulness")
    for _attempt in range(2):
        msg = llm.invoke(
            [SystemMessage(JUDGE_PROMPT), HumanMessage(f"SOURCES:\n\n{blocks}\n\nANSWER:\n{answer}")]
        )
        claims = _parse(strip_reasoning(msg.content if isinstance(msg.content, str) else str(msg.content)))
        if claims is not None:
            if not claims:
                return Faithfulness(None, [], "no claims")
            ok = sum(1 for c in claims if c.get("supported") is True)
            return Faithfulness(round(ok / len(claims), 4), claims)
    return Faithfulness(None, [], "unparseable judge output")
