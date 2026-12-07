"""LangSmith tracing setup.

LangChain/LangSmith read their configuration from `os.environ`, but our settings may come from
`.env.local`. This module copies the relevant values into the process environment once at
startup, so tracing behaves the same however the settings were supplied.
"""

from __future__ import annotations

import os

from app.core.config import Settings, get_settings


def configure_tracing(settings: Settings | None = None, *, force_disable: bool = False) -> bool:
    s = settings or get_settings()
    enabled = bool(s.langsmith_tracing and s.langsmith_api_key) and not force_disable
    os.environ["LANGSMITH_TRACING"] = "true" if enabled else "false"
    os.environ["LANGCHAIN_TRACING_V2"] = os.environ["LANGSMITH_TRACING"]
    if enabled:
        assert s.langsmith_api_key is not None
        os.environ["LANGSMITH_API_KEY"] = s.langsmith_api_key.get_secret_value()
        os.environ["LANGSMITH_PROJECT"] = s.langsmith_project
        if s.langsmith_endpoint:
            os.environ["LANGSMITH_ENDPOINT"] = s.langsmith_endpoint
    return enabled
