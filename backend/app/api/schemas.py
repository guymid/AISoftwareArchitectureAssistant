from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class RepoCreate(BaseModel):
    source: str = Field(description="https:// git URL or a local directory path")
    name: str | None = None
    branch: str | None = None


class SnapshotOut(ORM):
    id: int
    commit_sha: str | None
    status: str
    stats: dict[str, Any]
    created_at: datetime
    finished_at: datetime | None


class RepoOut(ORM):
    id: int
    name: str
    source: str
    source_type: str
    branch: str | None
    status: str
    error: str | None
    current_snapshot_id: int | None
    created_at: datetime


class RepoDetail(RepoOut):
    snapshot: SnapshotOut | None = None
    active_job_id: int | None = None


class RepoCreated(BaseModel):
    repo: RepoOut
    job_id: int


class JobOut(ORM):
    id: int
    kind: str
    status: str
    payload: dict[str, Any]
    progress: dict[str, Any]
    result: dict[str, Any] | None
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class FileEntry(BaseModel):
    path: str
    language: str | None
    kind: str
    size: int
    line_count: int
    is_test: bool


class SymbolOut(ORM):
    id: int
    parent_id: int | None
    kind: str
    name: str
    qualified_name: str
    signature: str | None
    docstring: str | None
    start_line: int
    end_line: int
    bases: list[str]


class FileContent(BaseModel):
    path: str
    language: str | None
    kind: str
    line_count: int
    content: str
    symbols: list[SymbolOut]


class FileRef(BaseModel):
    path: str
    spec: str | None = None


class FileDeps(BaseModel):
    path: str
    imports: list[FileRef]
    imported_by: list[FileRef]
    packages: list[str]
    unresolved: list[str]


class PackageOut(ORM):
    ecosystem: str
    name: str
    version: str | None
    scope: str
    manifest_path: str


class Health(BaseModel):
    ok: bool
    components: dict[str, dict[str, Any]]


# --- retrieval / RAG ---------------------------------------------------------------------------

RetrievalMode = Literal["vector", "keyword", "hybrid", "hybrid_rerank"]


class FiltersIn(BaseModel):
    languages: list[str] = Field(default_factory=list)
    path_prefix: str | None = None
    chunk_types: list[str] = Field(default_factory=list)
    include_tests: bool = True


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    mode: RetrievalMode | None = None
    top_k: int | None = Field(default=None, ge=1, le=50)
    filters: FiltersIn = Field(default_factory=FiltersIn)


class SourceOut(BaseModel):
    chunk_id: int
    path: str
    language: str | None
    chunk_type: str
    start_line: int
    end_line: int
    header: str
    content: str
    symbol: str | None
    score: float
    signals: dict[str, float]


class RetrievalInfo(BaseModel):
    mode: RetrievalMode
    timings_ms: dict[str, float]
    max_vector_score: float | None = None
    max_rerank_score: float | None = None


class SearchResponse(BaseModel):
    retrieval: RetrievalInfo
    sources: list[SourceOut]


class AskRequestIn(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    mode: RetrievalMode | None = None
    top_k: int | None = Field(default=None, ge=1, le=20)
    filters: FiltersIn = Field(default_factory=FiltersIn)
    model: str | None = Field(
        default=None, description="model ref; default local. openrouter:* needs OPENROUTER_ENABLED"
    )
    stream: bool = True
    pipeline: Literal["rag", "agentic"] = Field(
        default="rag", description="rag: retrieve once then answer; agentic: plan + tool-using agent + review"
    )


class CitationReportOut(BaseModel):
    answer: str
    total: int
    valid: int
    invalid: list[int]
    cited_sources: list[int]
    unknown_paths: list[str]
    abstained: bool
    validity: float | None


class AgentStep(BaseModel):
    """One entry of the agent trace: kind is plan | tool | limit | review."""

    model_config = {"extra": "allow"}
    kind: str


class AgentInfo(BaseModel):
    plan: list[str]
    steps: int
    tool_calls: int
    tools_used: list[str]
    stop_reason: str | None
    review: dict[str, Any] | None
    review_rounds: int
    evidence: int
    trace: list[AgentStep]


class AskResponse(BaseModel):
    """Also the payload of the final `final` SSE event (without `sources`, sent earlier)."""

    pipeline: Literal["rag", "agentic"] = "rag"
    answer: str
    abstained: bool
    abstain_reason: str | None
    citations: CitationReportOut
    retrieval: RetrievalInfo | None = None
    agent: AgentInfo | None = None
    usage: dict[str, Any]
    latency_ms: float
    ttft_ms: float | None = None
    sources: list[SourceOut] = Field(default_factory=list)


# --- architecture analysis (Stage 4) ----------------------------------------------------------


class RuleIn(BaseModel):
    text: str = Field(
        max_length=1000,
        description="e.g. 'src/ui/** must not import src/db/**', 'domain/** may only import domain/**', "
        "'backend/** must not depend on requests'",
    )


class RuleOut(ORM):
    id: int
    text: str
    created_at: datetime


class RuleCheckOut(BaseModel):
    rule: str
    kind: str
    passed: bool
    violation_count: int
    violations: list[dict[str, str]]
    error: str | None = None


class AnalysisStartIn(BaseModel):
    model: str | None = Field(default=None, description="model ref; default = the local model")


class AnalysisStarted(BaseModel):
    job_id: int
    analysis_id: int


class AnalysisReportOut(ORM):
    id: int
    snapshot_id: int
    status: str
    model: str | None
    output: dict[str, Any]
    metrics: dict[str, Any]
    error: str | None
    created_at: datetime
    job_id: int | None = None


# ----------------------------------------------------------------------- requirements (Stage 5)


class RequirementStartIn(BaseModel):
    text: str | None = Field(default=None, max_length=20_000, description="the requirement or user story")
    issue_url: str | None = Field(
        default=None, max_length=300, description="https://github.com/OWNER/REPO/issues/N (fetched once)"
    )
    title: str | None = Field(default=None, max_length=200)
    model: str | None = Field(default=None, description="model ref; default = the local model")

    @model_validator(mode="after")
    def _one_source(self) -> RequirementStartIn:
        if not (self.text and self.text.strip()) and not self.issue_url:
            raise ValueError("give the requirement text or a GitHub issue URL")
        return self


class RequirementStarted(BaseModel):
    job_id: int
    plan_id: int


class RequirementPlanSummary(ORM):
    id: int
    title: str
    status: str
    snapshot_id: int | None
    model: str | None
    error: str | None
    created_at: datetime
    stats: dict[str, Any] = {}


class RequirementPlanOut(RequirementPlanSummary):
    repo_id: int
    input: dict[str, Any]
    output: dict[str, Any]
    metrics: dict[str, Any]
    done_tasks: list[str]
    job_id: int | None = None


class TaskDoneIn(BaseModel):
    done: bool


# ---------------------------------------------------------------------------------- reviews


class ReviewStartIn(BaseModel):
    target: Literal["snapshot", "plan", "diff"] = "snapshot"
    plan_id: int | None = Field(default=None, description="for target=plan: a finished requirements plan")
    base: str | None = Field(
        default=None, max_length=200, description="for target=diff: base ref (branch, tag, sha)"
    )
    head: str | None = Field(
        default=None,
        max_length=200,
        description="for target=diff: head ref; default HEAD; WORKTREE = uncommitted",
    )
    reviewers: list[Literal["architecture", "security", "feasibility"]] | None = Field(
        default=None, description="default: all three"
    )
    title: str | None = Field(default=None, max_length=200)
    model: str | None = Field(default=None, description="model ref; default = the local model")

    @model_validator(mode="after")
    def _target_args(self) -> ReviewStartIn:
        if self.target == "plan" and not self.plan_id:
            raise ValueError("a plan review needs plan_id")
        if self.target == "diff" and not (self.base and self.base.strip()):
            raise ValueError("a diff review needs a base ref")
        if self.reviewers is not None and not self.reviewers:
            raise ValueError("choose at least one reviewer")
        return self


class ReviewStarted(BaseModel):
    job_id: int
    review_id: int


class ReviewSummary(ORM):
    id: int
    title: str
    status: str
    snapshot_id: int | None
    target: dict[str, Any]
    model: str | None
    error: str | None
    created_at: datetime
    stats: dict[str, Any] = {}


class ReviewOut(ReviewSummary):
    repo_id: int
    output: dict[str, Any]
    metrics: dict[str, Any]
    triage: dict[str, Any]
    job_id: int | None = None


class FindingTriageIn(BaseModel):
    status: Literal["accepted", "rejected", "open"]
    note: str | None = Field(default=None, max_length=2_000)


# --- evaluation dashboard (Stage 7) -------------------------------------------------------------


class EvalMetric(BaseModel):
    key: str
    label: str
    higher_is_better: bool
    unit: Literal["score", "rate", "ms", "count"]


class EvalRun(BaseModel):
    id: str
    kind: str
    dataset: str
    timestamp: str
    git: str | None
    model: str | None
    variant: str
    metrics: dict[str, float | None]
    n: int | None


class GateMetric(BaseModel):
    key: str
    label: str
    op: Literal["min", "max"]
    floor: float
    values: dict[str, float | None]  # pipeline → baseline value


class GateOut(BaseModel):
    dataset: str
    model: str
    recorded_at: str
    tolerance: float
    pipelines: list[str]
    metrics: list[GateMetric]
    recordings: int


class JudgeAgreement(BaseModel):
    judge: str
    scored: int
    n_vs_human: int
    agreement: float | None
    kappa: float | None
    agreement_binary: float | None
    kappa_binary: float | None
    perturbed_caught: int
    perturbed_scored: int
    real_flagged: int
    real_scored: int
    confusion: dict[str, dict[str, int]]


class JudgePair(BaseModel):
    a: str
    b: str
    n: int
    agreement: float | None
    kappa: float | None


class JudgeCalibration(BaseModel):
    set: str
    items: int
    perturbed: int
    labelled: int
    human_distribution: dict[str, int]
    judges: list[JudgeAgreement]
    judge_pairs: list[JudgePair]


class EvalOverview(BaseModel):
    metrics: list[EvalMetric]
    runs: list[EvalRun]
    gate: GateOut | None
    judge: JudgeCalibration | None


class LabelSource(BaseModel):
    n: str
    label: str
    text: str


class HumanLabel(BaseModel):
    label: Literal["faithful", "partial", "unfaithful"]
    note: str = ""
    at: str


class LabelItem(BaseModel):
    """One answer to label, blind: no judge score, no pipeline, no perturbation flag."""

    id: str
    question: str
    answer: str
    sources: list[LabelSource]
    human: HumanLabel | None


class LabelIn(BaseModel):
    label: Literal["faithful", "partial", "unfaithful"] | None = Field(description="null clears the label")
    note: str = Field(default="", max_length=2_000)
