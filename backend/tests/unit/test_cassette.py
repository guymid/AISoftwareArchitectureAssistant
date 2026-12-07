"""Record/replay of LLM HTTP calls (app/core/cassette.py), against a mock OpenAI-style server."""

from __future__ import annotations

import json

import httpx
import pytest
from langchain_core.messages import HumanMessage
from langchain_openai import ChatOpenAI

from app.core import cassette


def _completion(text: str) -> dict:
    return {
        "id": "x",
        "object": "chat.completion",
        "created": 0,
        "model": "m",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
    }


@pytest.fixture
def server():
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        assert "authorization" in request.headers  # the key reaches the server, never the cassette
        return httpx.Response(200, json=_completion(f"echo: {body['messages'][-1]['content']}"))

    return calls, httpx.MockTransport(handler)


def _model(transport: httpx.BaseTransport) -> ChatOpenAI:
    return ChatOpenAI(
        model="m",
        base_url="http://llm.test/v1",
        api_key="sk-secret-value",  # type: ignore[arg-type]
        temperature=0,
        max_retries=0,
        http_client=httpx.Client(transport=transport),
    )


def test_record_then_replay_without_the_server(tmp_path, server):
    calls, mock = server
    rec = cassette.Cassette(tmp_path, "record")
    out = _model(cassette.CassetteTransport(rec, mock)).invoke([HumanMessage("hello")])
    assert out.content == "echo: hello" and len(calls) == 1 and rec.recorded == 1
    files = list(tmp_path.rglob("*.json"))
    assert len(files) == 1
    stored = files[0].read_text(encoding="utf-8")
    assert "sk-secret-value" not in stored and '"last_message": "hello"' in stored

    def offline(request: httpx.Request) -> httpx.Response:
        raise AssertionError("replay must not call the server")

    rep = cassette.Cassette(tmp_path, "replay")
    again = _model(cassette.CassetteTransport(rep, httpx.MockTransport(offline))).invoke(
        [HumanMessage("hello")]
    )
    assert again.content == "echo: hello" and rep.hits == 1
    assert again.usage_metadata and again.usage_metadata["input_tokens"] == 3


def test_replay_miss_names_the_request(tmp_path, server):
    _, mock = server
    rep = cassette.Cassette(tmp_path, "replay")
    with pytest.raises(Exception) as e:
        _model(cassette.CassetteTransport(rep, mock)).invoke([HumanMessage("a changed prompt")])
    chain = [e.value, e.value.__cause__, e.value.__context__]
    assert any(isinstance(x, cassette.CassetteMiss) and "a changed prompt" in str(x) for x in chain)


def test_auto_mode_records_once(tmp_path, server):
    calls, mock = server
    auto = cassette.Cassette(tmp_path, "auto")
    m = _model(cassette.CassetteTransport(auto, mock))
    m.invoke([HumanMessage("q")])
    m.invoke([HumanMessage("q")])
    m.invoke([HumanMessage("other")])
    assert len(calls) == 2 and auto.hits == 1 and auto.recorded == 2


def test_key_is_canonical_and_sensitive():
    a = cassette.request_key("POST", "/v1/chat/completions", b'{"model": "m", "messages": [1], "seed": 7}')
    b = cassette.request_key("POST", "/v1/chat/completions", b'{"seed":7,"messages":[1],"model":"m"}')
    c = cassette.request_key("POST", "/v1/chat/completions", b'{"seed":8,"messages":[1],"model":"m"}')
    assert a == b != c


def test_errors_are_not_recorded(tmp_path):
    rec = cassette.Cassette(tmp_path, "record")
    t = cassette.CassetteTransport(
        rec, httpx.MockTransport(lambda r: httpx.Response(500, json={"error": "x"}))
    )
    with httpx.Client(transport=t) as client:
        assert client.post("http://llm.test/v1/chat/completions", json={"messages": []}).status_code == 500
    assert rec.recorded == 0 and not list(tmp_path.rglob("*.json"))


def test_gateway_uses_the_cassette(tmp_path, monkeypatch):
    from app.core.config import get_settings
    from app.core.llm import get_chat_model

    monkeypatch.setenv("LLM_CASSETTE_MODE", "replay")
    monkeypatch.setenv("LLM_CASSETTE_DIR", str(tmp_path))
    get_settings.cache_clear()
    try:
        m = get_chat_model()
        assert isinstance(m.http_client._transport, cassette.CassetteTransport)  # type: ignore[union-attr]
    finally:
        get_settings.cache_clear()
