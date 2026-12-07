"""Citation validation and answer post-processing (deterministic, no LLM).

The model is given numbered sources `[1]..[n]` and must cite them inline as `[2]` or `[1, 3]`.
The validator:

* finds citations in prose only (never inside inline code or fenced blocks, so `items[0]` in a
  snippet is not mistaken for a citation, and is never rewritten),
* removes citations that point at no source and reports them,
* computes `citation_validity` = valid / total citations,
* flags file paths the answer mentions that do not exist in the indexed snapshot (a cheap and
  strong hallucination signal),
* strips reasoning blocks (`<think>…</think>`) some local models emit, and detects the
  abstention marker.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from typing import Any

ABSTAIN_MARKER = "NOT_FOUND"
ABSTAIN_MESSAGE = (
    "I couldn't find this in the indexed codebase. The retrieved code doesn't cover it, so I'd "
    "rather not guess. Try rephrasing, naming a file or symbol, or widening the filters."
)

_THINK = re.compile(r"<think>.*?(?:</think>|$)", re.S | re.I)
# fenced blocks and inline code spans are left untouched
_CODE = re.compile(r"(```.*?(?:```|$)|`[^`\n]*`)", re.S)
_CITATION = re.compile(r"(?<!\w)\[(\s*\d+(?:\s*,\s*\d+)*\s*)\]")
# extension must start with a letter, so model ids like `BAAI/bge-small-en-v1.5` are not paths
_PATH = re.compile(r"`([\w.\-/]+/[\w.\-]+\.[A-Za-z][A-Za-z0-9]{0,5})(?::\d+(?:-\d+)?)?`")


@dataclass
class CitationReport:
    answer: str
    total: int = 0
    valid: int = 0
    invalid: list[int] = field(default_factory=list)
    cited_sources: list[int] = field(default_factory=list)
    unknown_paths: list[str] = field(default_factory=list)
    abstained: bool = False

    @property
    def validity(self) -> float | None:
        return round(self.valid / self.total, 4) if self.total else None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["validity"] = self.validity
        return d


def strip_reasoning(text: str) -> str:
    return _THINK.sub("", text).strip()


def is_abstention(text: str) -> bool:
    t = strip_reasoning(text).strip().strip("*_`\"' ").upper()
    return t.startswith(ABSTAIN_MARKER)


def _split_prose_code(text: str) -> list[tuple[bool, str]]:
    """[(is_code, segment), ...] covering the whole text in order."""
    out: list[tuple[bool, str]] = []
    pos = 0
    for m in _CODE.finditer(text):
        if m.start() > pos:
            out.append((False, text[pos : m.start()]))
        out.append((True, m.group(0)))
        pos = m.end()
    if pos < len(text):
        out.append((False, text[pos:]))
    return out


def validate(
    answer: str,
    n_sources: int,
    known_paths: Iterable[str] | None = None,
    source_text: str = "",
) -> CitationReport:
    text = strip_reasoning(answer)
    if is_abstention(text):
        return CitationReport(answer=ABSTAIN_MESSAGE, abstained=True)

    report = CitationReport(answer="")
    cited: set[int] = set()

    def fix(m: re.Match[str]) -> str:
        nums = [int(x) for x in m.group(1).split(",")]
        keep = []
        for n in nums:
            report.total += 1
            if 1 <= n <= n_sources:
                report.valid += 1
                keep.append(n)
                cited.add(n)
            else:
                report.invalid.append(n)
        return f"[{', '.join(map(str, keep))}]" if keep else ""

    parts = [seg if is_code else _CITATION.sub(fix, seg) for is_code, seg in _split_prose_code(text)]
    # removing a citation can leave "word ." behind
    report.answer = re.sub(r"[ \t]+([.,;:])", r"\1", "".join(parts)).strip()
    report.cited_sources = sorted(cited)

    if known_paths is not None:
        known = set(known_paths)
        seen: list[str] = []
        for m in _PATH.finditer(text):
            p = m.group(1).lstrip("./")
            if p in known or p in seen or p in source_text or any(k.endswith("/" + p) for k in known):
                continue  # a path quoted from a retrieved source (e.g. a test fixture) is not invented
            seen.append(p)
        report.unknown_paths = seen
    return report
