"""Application settings.

Values come from environment variables first, then `<repo root>/.env.local`, then `backend/.env`.
Defaults are local-first: the Unsloth Studio OpenAI-compatible server is the default LLM, and
OpenRouter is disabled unless `OPENROUTER_ENABLED=true`.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        # later files take precedence; real environment variables override both
        env_file=(BACKEND_DIR / ".env", REPO_ROOT / ".env.local"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- LLM: local (default) -------------------------------------------------------------
    llm_provider: Literal["local", "openrouter"] = "local"
    local_llm_base_url: str = "http://127.0.0.1:8888/v1"
    local_llm_api_key: SecretStr = SecretStr("")
    local_llm_model: str = "unsloth/Qwen4-35B-A3B-GGUF"
    local_llm_model_alt: str | None = None
    llm_timeout_s: float = 300.0
    llm_max_tokens: int = 4096
    # Record/replay of LLM HTTP calls (app/core/cassette.py), for evals and the CI regression gate:
    # off | record (call the model, save every response) | replay (never call the model; a
    # missing recording is an error) | auto (replay when recorded, otherwise call and record).
    llm_cassette_mode: Literal["off", "record", "replay", "auto"] = "off"
    llm_cassette_dir: Path | None = None

    # --- LLM: OpenRouter (opt-in only) -----------------------------------------------------
    openrouter_enabled: bool = False
    openrouter_api_key: SecretStr | None = None
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_default_model: str = "openai/gpt-4.1-mini"
    # comma separated list used by comparison runs
    openrouter_models: str = ""

    # --- Embeddings / reranking --------------------------------------------------------------
    # bge-small: fast on CPU (the GPU is fully used by the local LLM). Changing the model's
    # dimension requires a new migration / re-index. Compared in the eval matrix.
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_dim: int = 384
    embedding_device: str = "auto"  # auto | cpu | cuda
    embedding_batch_size: int = 32
    embedding_max_seq_length: int = 512
    rerank_model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"
    rerank_device: str = "cpu"
    rerank_max_chars: int = 1_500  # passage head given to the cross-encoder (it sees <=512 tokens)
    rerank_candidates: int = 20  # pool handed to the reranker (CPU cost is linear in this)

    # --- Retrieval / RAG ----------------------------------------------------------------------
    # vector won the self_v1 eval (nDCG@8 0.739 vs hybrid 0.701, rerankers <= 0.705 at 2-87 s/query
    # on CPU); see docs/RESULTS.md. The other modes stay selectable per request.
    retrieval_mode: Literal["vector", "keyword", "hybrid", "hybrid_rerank"] = "vector"
    retrieval_candidates: int = 50  # per retriever, and the pool handed to the reranker
    retrieval_top_k: int = 8  # chunks given to the LLM
    rrf_k: int = 60
    rag_max_context_chars: int = 24_000
    # abstain without calling the LLM when the best evidence is this weak (calibrated by eval)
    abstain_min_rerank_score: float = -6.0  # cross-encoder logit
    abstain_min_vector_score: float = 0.55  # cosine; self_v1: answerable min 0.595, unanswerable 0.58-0.75

    # --- Agentic RAG (Stage 3) -----------------------------------------------------------------
    agent_max_steps: int = 8  # ReAct iterations (each may call several tools in parallel)
    agent_token_budget: int = 60_000  # prompt + completion tokens over the whole run
    agent_tool_output_chars: int = 6_000  # per tool call, before it enters the context
    agent_use_planner: bool = True
    agent_review_retries: int = 1  # reviewer feedback loops
    # Qwen-style thinking. Tool steps without it are ~10x faster (0.7 s vs 9.8 s measured);
    # the final answer keeps it, like rag_baseline, so the two pipelines compare fairly.
    agent_think_on_tools: bool = False
    agent_think_on_answer: bool = True
    sql_timeout_ms: int = 2_000
    sql_max_rows: int = 50

    # --- Storage ------------------------------------------------------------------------------
    # single-file SQLite database (WAL mode); no server needed
    database_url: str = f"sqlite:///{(REPO_ROOT / '.data' / 'arch.db').as_posix()}"
    workspace_dir: Path = REPO_ROOT / ".data" / "repos"

    # --- Ingestion ----------------------------------------------------------------------------
    max_file_bytes: int = 512_000
    max_chunk_chars: int = 2_400
    allow_local_repo_paths: bool = True
    # commits fetched when cloning: hotspots need churn, and git_history needs more than one commit
    clone_depth: int = 300

    # --- Architecture analysis (Stage 4) ---------------------------------------------------------
    analysis_history_commits: int = 300  # commits scanned for churn (hotspots)
    # look up latest versions on PyPI / npm for "outdated" checks. Off by default: it sends the
    # repository's package names to the public registries.
    analysis_check_registry: bool = False
    analysis_think: bool = True  # Qwen thinking for the interpretation call

    # --- Requirements analysis (Stage 5) ---------------------------------------------------------
    requirements_map_max_steps: int = 10  # ReAct rounds while mapping requirements to code
    # the mapping loop stops calling tools once the run has used this many tokens; the review's
    # single re-plan is always allowed
    requirements_token_budget: int = 150_000
    requirements_review_retries: int = 1  # re-plan rounds after a failed review
    requirements_think: bool = True  # Qwen thinking for decompose and plan
    # --- Multi-agent review (Stage 6) ------------------------------------------------------------
    review_max_steps: int = 6  # ReAct rounds per reviewer
    review_token_budget: int = 400_000  # whole review; reviewers stop calling tools beyond it
    review_think: bool = True  # Qwen thinking for each reviewer's findings call
    # look up known vulnerabilities of pinned dependencies on osv.dev. Off by default: it sends the
    # repository's package names and versions to a public service.
    review_osv_lookup: bool = False

    # optional: raises the GitHub API rate limit for issue import (never logged or sent elsewhere)
    github_token: SecretStr | None = None

    # --- Worker -------------------------------------------------------------------------------
    run_worker_in_api: bool = True
    worker_poll_interval_s: float = 1.0

    # --- Observability (LangSmith) ------------------------------------------------------------
    langsmith_tracing: bool = False
    langsmith_api_key: SecretStr | None = None
    langsmith_endpoint: str | None = None
    langsmith_project: str = "ai-arch-assistant"

    # --- API ----------------------------------------------------------------------------------
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])

    @property
    def openrouter_model_list(self) -> list[str]:
        return [m.strip() for m in self.openrouter_models.split(",") if m.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
