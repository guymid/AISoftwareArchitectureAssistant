"""Structured output of the `requirements` graph.

The model's JSON is coerced into these models item by item (`coerce_list`), so one malformed
entry is dropped with a warning instead of failing the run. Every file and symbol reference
carries `verified`, set by the deterministic reviewer, never by the model.
"""

from __future__ import annotations

from typing import Any, Literal, TypeVar

from pydantic import BaseModel, Field, ValidationError, field_validator

Priority = Literal["must", "should", "could"]
Level = Literal["high", "medium", "low"]
M = TypeVar("M", bound=BaseModel)
TaskKind = Literal["code", "schema", "migration", "api", "ui", "test", "config", "docs"]


def _str_list(v: Any) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        return [v] if v.strip() else []
    return [str(x).strip() for x in v if str(x).strip()]


def _word(v: Any) -> str:
    return str(v).strip().lower().replace("-", "_").replace(" ", "_")


def _req_kind(v: Any) -> str:
    w = _word(v)
    return (
        "non_functional"
        if w.startswith("non") or w in ("nfr", "quality", "quality_attribute")
        else "functional"
    )


_PRIORITY = {"high": "must", "must_have": "must", "medium": "should", "should_have": "should", "low": "could"}
_LEVEL = {"critical": "high", "severe": "high", "moderate": "medium", "med": "medium", "minor": "low"}
_TASK_KIND = {
    "backend": "code",
    "frontend": "ui",
    "database": "schema",
    "db": "schema",
    "testing": "test",
    "tests": "test",
    "documentation": "docs",
    "configuration": "config",
    "infra": "config",
}


def _priority(v: Any) -> str:
    w = _word(v)
    return _PRIORITY.get(w, w)


def _level(v: Any) -> str:
    w = _word(v)
    return _LEVEL.get(w, w)


def _task_kind(v: Any) -> str:
    w = _word(v)
    return _TASK_KIND.get(
        w, w if w in ("code", "schema", "migration", "api", "ui", "test", "config", "docs") else "code"
    )


class OpenQuestion(BaseModel):
    question: str
    why: str = ""
    default_assumption: str = Field("", description="what the plan assumes if nobody answers")


class Clarification(BaseModel):
    summary: str = ""
    assumptions: list[str] = Field(default_factory=list)
    open_questions: list[OpenQuestion] = Field(default_factory=list)
    out_of_scope: list[str] = Field(default_factory=list)

    _lists = field_validator("assumptions", "out_of_scope", mode="before")(_str_list)


class Requirement(BaseModel):
    id: str
    kind: Literal["functional", "non_functional"] = "functional"
    text: str
    acceptance_criteria: list[str] = Field(default_factory=list)
    priority: Priority = "must"

    _lists = field_validator("acceptance_criteria", mode="before")(_str_list)
    _kind = field_validator("kind", mode="before")(_req_kind)
    _priority = field_validator("priority", mode="before")(_priority)


class AffectedFile(BaseModel):
    """An existing file the requirements touch, found by the mapping agent."""

    path: str
    symbols: list[str] = Field(default_factory=list)
    change: Literal["modify", "reference"] = "modify"
    reason: str = ""
    requirement_ids: list[str] = Field(default_factory=list)
    evidence: list[int] = Field(default_factory=list)
    verified: bool = False
    missing_symbols: list[str] = Field(default_factory=list)

    _lists = field_validator("symbols", "requirement_ids", mode="before")(_str_list)


class FileChange(BaseModel):
    path: str
    action: Literal["create", "modify", "delete"] = "modify"
    symbols: list[str] = Field(default_factory=list, description="existing symbols this change touches")
    new_symbols: list[str] = Field(default_factory=list, description="symbols this change adds")
    summary: str = ""
    verified: bool = False
    missing_symbols: list[str] = Field(default_factory=list)

    _lists = field_validator("symbols", "new_symbols", mode="before")(_str_list)
    _action = field_validator("action", mode="before")(
        lambda v: {
            "add": "create",
            "new": "create",
            "update": "modify",
            "edit": "modify",
            "remove": "delete",
        }.get(_word(v), _word(v))
    )


class Task(BaseModel):
    id: str
    title: str
    description: str = ""
    kind: TaskKind = "code"
    requirement_ids: list[str] = Field(default_factory=list)
    changes: list[FileChange] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    estimate_hours: float = Field(4.0, ge=0, le=400)
    risk: Level = "low"

    _lists = field_validator("requirement_ids", "depends_on", mode="before")(_str_list)
    _kind = field_validator("kind", mode="before")(_task_kind)
    _risk = field_validator("risk", mode="before")(_level)


class NewComponent(BaseModel):
    name: str
    path: str = ""
    purpose: str = ""


class Risk(BaseModel):
    risk: str
    likelihood: Level = "medium"
    impact: Level = "medium"
    mitigation: str = ""

    _levels = field_validator("likelihood", "impact", mode="before")(_level)


class Plan(BaseModel):
    approach: str = ""
    tasks: list[Task] = Field(default_factory=list)
    new_components: list[NewComponent] = Field(default_factory=list)
    data_changes: list[str] = Field(default_factory=list)
    api_changes: list[str] = Field(default_factory=list)
    test_strategy: list[str] = Field(default_factory=list)
    risks: list[Risk] = Field(default_factory=list)
    sequence: list[str] = Field(default_factory=list, description="task ids in execution order (computed)")
    total_hours: float = 0.0
    effort_confidence: Level = "medium"

    _lists = field_validator("data_changes", "api_changes", "test_strategy", mode="before")(_str_list)


class ReviewIssue(BaseModel):
    kind: Literal[
        "unknown_file",
        "unknown_symbol",
        "file_exists",
        "uncovered_requirement",
        "unknown_requirement",
        "unknown_dependency",
        "dependency_cycle",
        "no_changes",
        "no_tests",
        "unused_mapping",
        "symbol_exists",
    ]
    severity: Literal["error", "warning", "info"]
    message: str
    ref: str = ""


class Review(BaseModel):
    passed: bool
    rounds: int = 0
    issues: list[ReviewIssue] = Field(default_factory=list)
    stats: dict[str, Any] = Field(default_factory=dict)
    history: list[dict[str, Any]] = Field(default_factory=list, description="stats of each reviewed draft")


class RequirementsOutput(BaseModel):
    prompt_version: str
    snapshot_id: int
    commit_sha: str | None = None
    input: dict[str, Any] = Field(default_factory=dict)
    clarification: Clarification
    requirements: list[Requirement]
    affected: list[AffectedFile]
    plan: Plan
    review: Review
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    trace: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def coerce_list(model: type[M], raw: Any, what: str, warnings: list[str]) -> list[M]:
    """Validate each item; drop (and report) the ones that do not fit the schema."""
    out: list[M] = []
    if not isinstance(raw, list):
        if raw is not None:
            warnings.append(f"{what}: expected a list, got {type(raw).__name__}")
        return out
    for i, item in enumerate(raw):
        try:
            out.append(model.model_validate(item))
        except ValidationError as e:
            err = e.errors()[0]
            warnings.append(f"{what}[{i}] dropped: {'.'.join(map(str, err['loc']))}: {err['msg']}")
    return out
