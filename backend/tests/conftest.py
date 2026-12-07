"""Test configuration.

Every test runs local-only: the provider is forced to the local Unsloth server, OpenRouter is
disabled, and LangSmith tracing is off (set TEST_TRACING=true to trace test runs).
"""

from __future__ import annotations

import os

os.environ["LLM_PROVIDER"] = "local"
os.environ["OPENROUTER_ENABLED"] = "false"
if os.environ.get("TEST_TRACING", "").lower() != "true":
    os.environ["LANGSMITH_TRACING"] = "false"
os.environ.setdefault("RUN_WORKER_IN_API", "false")

import pytest  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.llm import check_local_llm  # noqa: E402

get_settings.cache_clear()


@pytest.fixture(scope="session")
def settings():
    return get_settings()


@pytest.fixture(scope="session")
def local_llm_available(settings) -> bool:
    return bool(check_local_llm(settings)["ok"])


@pytest.fixture
def require_local_llm(local_llm_available):
    if not local_llm_available:
        pytest.skip("local LLM (Unsloth) is not reachable; LLM tests never fall back to a remote provider")
