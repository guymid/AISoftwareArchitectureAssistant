"""LLM gateway: the only place chat models are constructed.

* Local-first: with no explicit reference, models come from the local Unsloth Studio server.
* OpenRouter is opt-in. Requesting it while `OPENROUTER_ENABLED` is false raises
  `RemoteLLMDisabledError`. Nothing ever falls back silently from local to remote.
* Every call is measured (latency, time to first token, tokens) by `UsageRecorder`, and tagged
  with provider/model/role metadata for LangSmith.

Model references look like `local`, `local:<model>`, `local_alt`, `openrouter` or
`openrouter:<model>`.
"""

from __future__ import annotations

import contextlib
import contextvars
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import UUID

import httpx
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.outputs import LLMResult
from langchain_openai import ChatOpenAI

from app.core.config import Settings, get_settings

Provider = Literal["local", "openrouter"]


class RemoteLLMDisabledError(RuntimeError):
    """Raised when OpenRouter is requested while OPENROUTER_ENABLED is false."""


@dataclass(frozen=True)
class ModelSpec:
    provider: Provider
    model: str

    @property
    def ref(self) -> str:
        return f"{self.provider}:{self.model}"


def resolve_model(ref: str | None = None, settings: Settings | None = None) -> ModelSpec:
    s = settings or get_settings()
    if ref is None or ref == "":
        ref = s.llm_provider
    provider, _, model = ref.partition(":")
    if provider == "local":
        return ModelSpec("local", model or s.local_llm_model)
    if provider == "local_alt":
        if not s.local_llm_model_alt:
            raise ValueError("LOCAL_LLM_MODEL_ALT is not configured")
        return ModelSpec("local", s.local_llm_model_alt)
    if provider == "openrouter":
        return ModelSpec("openrouter", model or s.openrouter_default_model)
    raise ValueError(f"Unknown model reference: {ref!r}")


def ensure_remote_allowed(settings: Settings | None = None) -> None:
    s = settings or get_settings()
    if not s.openrouter_enabled:
        raise RemoteLLMDisabledError(
            "OpenRouter is disabled. Set OPENROUTER_ENABLED=true to allow remote LLM runs."
        )
    if not s.openrouter_api_key or not s.openrouter_api_key.get_secret_value():
        raise RemoteLLMDisabledError("OPENROUTER_API_KEY is not set.")


# ---------------------------------------------------------------------------------------------
# Usage accounting
# ---------------------------------------------------------------------------------------------


@dataclass
class LLMCallRecord:
    provider: str
    model: str
    role: str
    latency_ms: float
    ttft_ms: float | None
    prompt_tokens: int
    completion_tokens: int
    reasoning_tokens: int = 0
    error: str | None = None


@dataclass
class UsageScope:
    calls: list[LLMCallRecord] = field(default_factory=list)

    @property
    def prompt_tokens(self) -> int:
        return sum(c.prompt_tokens for c in self.calls)

    @property
    def completion_tokens(self) -> int:
        return sum(c.completion_tokens for c in self.calls)

    @property
    def total_latency_ms(self) -> float:
        return sum(c.latency_ms for c in self.calls)

    def summary(self) -> dict[str, Any]:
        return {
            "llm_calls": len(self.calls),
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "llm_latency_ms": round(self.total_latency_ms, 1),
        }


_current_scope: contextvars.ContextVar[UsageScope | None] = contextvars.ContextVar(
    "llm_usage_scope", default=None
)


@contextlib.contextmanager
def usage_scope() -> Iterator[UsageScope]:
    """Collect every LLM call made inside the block (works across nested graph nodes)."""
    scope = UsageScope()
    token = _current_scope.set(scope)
    try:
        yield scope
    finally:
        _current_scope.reset(token)


def current_usage() -> UsageScope | None:
    """The innermost active usage scope (e.g. to enforce an agent's token budget)."""
    return _current_scope.get()


class UsageRecorder(BaseCallbackHandler):
    """Measures latency, time to first token and token usage per LLM call."""

    def __init__(self, spec: ModelSpec, role: str) -> None:
        self.spec = spec
        self.role = role
        self._start: dict[UUID, float] = {}
        self._first_token: dict[UUID, float] = {}

    def on_chat_model_start(self, serialized: Any, messages: Any, *, run_id: UUID, **kw: Any) -> None:
        self._start[run_id] = time.perf_counter()

    def on_llm_new_token(self, token: Any, *, chunk: Any = None, run_id: UUID, **kw: Any) -> None:
        self._first_token.setdefault(run_id, time.perf_counter())

    def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kw: Any) -> None:
        self._record(run_id, response=response)

    def on_llm_error(self, error: BaseException, *, run_id: UUID, **kw: Any) -> None:
        self._record(run_id, error=repr(error))

    def _record(self, run_id: UUID, response: LLMResult | None = None, error: str | None = None) -> None:
        start = self._start.pop(run_id, None)
        first = self._first_token.pop(run_id, None)
        now = time.perf_counter()
        prompt = completion = reasoning = 0
        if response is not None:
            usage = _extract_usage(response)
            prompt, completion, reasoning = usage
        rec = LLMCallRecord(
            provider=self.spec.provider,
            model=self.spec.model,
            role=self.role,
            latency_ms=(now - start) * 1000 if start else 0.0,
            ttft_ms=(first - start) * 1000 if (first and start) else None,
            prompt_tokens=prompt,
            completion_tokens=completion,
            reasoning_tokens=reasoning,
            error=error,
        )
        scope = _current_scope.get()
        if scope is not None:
            scope.calls.append(rec)


def _extract_usage(response: LLMResult) -> tuple[int, int, int]:
    # Prefer usage_metadata on the message (works for streaming and non-streaming).
    for gens in response.generations:
        for g in gens:
            msg = getattr(g, "message", None)
            um = getattr(msg, "usage_metadata", None) if msg is not None else None
            if um:
                details = um.get("output_token_details") or {}
                return (
                    int(um.get("input_tokens", 0)),
                    int(um.get("output_tokens", 0)),
                    int(details.get("reasoning", 0)),
                )
    tu = (response.llm_output or {}).get("token_usage") or {}
    return int(tu.get("prompt_tokens", 0)), int(tu.get("completion_tokens", 0)), 0


# ---------------------------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------------------------


def get_chat_model(
    ref: str | None = None,
    *,
    role: str = "agent",
    temperature: float = 0.0,
    max_tokens: int | None = None,
    thinking: bool | None = None,
    settings: Settings | None = None,
    **kwargs: Any,
) -> ChatOpenAI:
    """`thinking=False` turns off Qwen-style reasoning on the local server (chat template
    `enable_thinking`); None keeps the server default. Ignored for OpenRouter."""
    s = settings or get_settings()
    spec = resolve_model(ref, s)
    if spec.provider == "local":
        base_url = s.local_llm_base_url
        api_key = s.local_llm_api_key.get_secret_value() or "not-needed"
        if thinking is not None:
            extra = dict(kwargs.pop("extra_body", None) or {})
            extra["chat_template_kwargs"] = {
                **extra.get("chat_template_kwargs", {}),
                "enable_thinking": thinking,
            }
            kwargs["extra_body"] = extra
    else:
        ensure_remote_allowed(s)
        assert s.openrouter_api_key is not None
        base_url = s.openrouter_base_url
        api_key = s.openrouter_api_key.get_secret_value()

    if s.llm_cassette_mode != "off":
        from app.core.cassette import http_clients

        if s.llm_cassette_dir is None:
            raise ValueError("LLM_CASSETTE_MODE is set but LLM_CASSETTE_DIR is not")
        kwargs["http_client"], kwargs["http_async_client"] = http_clients(
            s.llm_cassette_dir, s.llm_cassette_mode, s.llm_timeout_s
        )

    return ChatOpenAI(
        model=spec.model,
        base_url=base_url,
        api_key=api_key,  # type: ignore[arg-type]
        temperature=temperature,
        max_tokens=max_tokens or s.llm_max_tokens,  # type: ignore[call-arg]
        timeout=s.llm_timeout_s,
        max_retries=1,
        seed=7,
        stream_usage=True,
        callbacks=[UsageRecorder(spec, role)],
        metadata={"provider": spec.provider, "model": spec.model, "role": role},
        tags=[f"provider:{spec.provider}", f"role:{role}"],
        **kwargs,
    )


# ---------------------------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------------------------


def check_local_llm(settings: Settings | None = None, timeout: float = 5.0) -> dict[str, Any]:
    s = settings or get_settings()
    headers = {}
    key = s.local_llm_api_key.get_secret_value()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    try:
        r = httpx.get(f"{s.local_llm_base_url.rstrip('/')}/models", headers=headers, timeout=timeout)
        r.raise_for_status()
        models = r.json().get("data", [])
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "base_url": s.local_llm_base_url, "error": str(e)[:300]}
    configured = next((m for m in models if m.get("id") == s.local_llm_model), None)
    loaded = configured is not None and configured.get("loaded", True)
    return {
        "ok": bool(loaded),
        "base_url": s.local_llm_base_url,
        "model": s.local_llm_model,
        "model_loaded": bool(loaded),
        "context_length": (configured or {}).get("context_length"),
        "available_models": [m.get("id") for m in models],
    }
