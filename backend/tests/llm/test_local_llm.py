"""Live tests against the local Unsloth model. Skipped (never redirected) if it is down."""

import pytest
from langchain_core.tools import tool

from app.core.llm import get_chat_model, usage_scope

pytestmark = pytest.mark.llm


def test_local_completion_and_usage_accounting(require_local_llm):
    llm = get_chat_model(role="test", max_tokens=256)
    with usage_scope() as scope:
        reply = llm.invoke("Reply with exactly the single word: pong")
    assert "pong" in str(reply.content).lower()
    assert len(scope.calls) == 1
    call = scope.calls[0]
    assert call.provider == "local"
    assert call.prompt_tokens > 0 and call.completion_tokens > 0
    assert call.latency_ms > 0


def test_local_tool_calling(require_local_llm):
    @tool
    def search_code(query: str) -> str:
        """Search the codebase for a query."""
        return ""

    llm = get_chat_model(role="test", max_tokens=512).bind_tools([search_code])
    msg = llm.invoke("Find where the class UserRepository is defined. Use the search tool.")
    assert msg.tool_calls, f"expected a tool call, got: {msg.content!r}"
    assert msg.tool_calls[0]["name"] == "search_code"
    assert "UserRepository" in msg.tool_calls[0]["args"]["query"]


def test_local_streaming_records_ttft(require_local_llm):
    llm = get_chat_model(role="test", max_tokens=128)
    with usage_scope() as scope:
        chunks = list(llm.stream("Count from 1 to 5 separated by spaces."))
    assert chunks
    assert scope.calls and scope.calls[0].ttft_ms is not None
