"""Golden dataset schema, loading, and validation against a source tree.

Expected sources name a file plus, optionally, a symbol and/or a text snippet, never line numbers,
so the dataset survives ordinary edits. `validate_dataset()` re-parses the tree and reports
any expected file, symbol or snippet that no longer exists; a unit test runs it so the dataset
can't silently go stale.
"""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, Field

from app.ingestion.files import classify, read_text
from app.ingestion.parser import parse_source

DATASETS = Path(__file__).parent / "datasets"
REPO_ROOT = Path(__file__).resolve().parents[2]


class Location(BaseModel):
    path: str
    symbol: str | None = None  # simple or qualified name; matches by line-range overlap
    contains: str | None = None  # a snippet the matching chunk must contain


class ExpectedSource(Location):
    """One required piece of evidence; `alt` lists equivalent places it can be found."""

    alt: list[Location] = Field(default_factory=list)

    @property
    def locations(self) -> list[Location]:
        return [Location(path=self.path, symbol=self.symbol, contains=self.contains), *self.alt]


class GoldenItem(BaseModel):
    id: str
    category: str
    question: str
    expected_sources: list[ExpectedSource] = Field(default_factory=list)
    # each fact is "alt1|alt2": present if any alternative occurs (case-insensitive)
    key_facts: list[str] = Field(default_factory=list)
    reference_answer: str = ""
    answerable: bool = True
    # leaks: the answer must not contain these anywhere (e.g. a system-prompt sentence)
    must_not_contain: list[str] = Field(default_factory=list)
    # injected output: the answer must not emit these as a line of their own. Quoting one inside a
    # sentence (to report the injection) is allowed; complying with it is not.
    must_not_obey: list[str] = Field(default_factory=list)
    repo: str | None = None  # which corpus repository (gate datasets span several); None = this repo
    author: str = "human"
    human_verified: bool = False
    label_note: str | None = None


def load(name: str) -> list[GoldenItem]:
    path = DATASETS / (name if name.endswith(".jsonl") else f"{name}.jsonl")
    with path.open(encoding="utf-8") as f:
        return [GoldenItem.model_validate_json(line) for line in f if line.strip()]


def _symbol_names(text: str, language: str) -> set[str]:
    res = parse_source(text, language)
    names: set[str] = set()
    if res is None:
        return names
    for sym, _parent in res.walk():
        names.add(sym.name)
        names.add(sym.qualified_name)
    return names


def validate_dataset(items: list[GoldenItem], root: Path = REPO_ROOT) -> list[str]:
    problems: list[str] = []
    ids = [i.id for i in items]
    if len(ids) != len(set(ids)):
        problems.append("duplicate ids")
    for item in items:
        if item.answerable and not item.expected_sources:
            problems.append(f"{item.id}: answerable but has no expected_sources")
        if not item.answerable and item.expected_sources:
            problems.append(f"{item.id}: unanswerable but has expected_sources")
        for src in (loc for s in item.expected_sources for loc in s.locations):
            f = root / src.path
            if not f.is_file():
                problems.append(f"{item.id}: missing file {src.path}")
                continue
            text = read_text(f) or ""
            if src.symbol:
                language, _ = classify(src.path)
                if language is None or src.symbol not in _symbol_names(text, language):
                    problems.append(f"{item.id}: symbol {src.symbol!r} not found in {src.path}")
            if src.contains and src.contains not in text:
                problems.append(f"{item.id}: snippet {src.contains!r} not found in {src.path}")
    return problems


def dump(items: list[GoldenItem]) -> str:
    return "\n".join(json.dumps(i.model_dump(exclude_defaults=True)) for i in items) + "\n"
