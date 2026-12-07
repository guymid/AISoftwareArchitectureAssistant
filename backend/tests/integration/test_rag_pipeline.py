"""Retrieval strategies and the rag_baseline graph on the fixture repo.

Retrieval tests use only local models (embeddings, cross-encoder). `/ask` tests call the local
LLM and skip when it is not running; they never use a remote provider.
"""

import json

import pytest

pytestmark = [pytest.mark.db, pytest.mark.slow]

MODES = ["vector", "keyword", "hybrid", "hybrid_rerank"]


def _search(client, repo_id, query, **kw):
    r = client.post(f"/api/repos/{repo_id}/search", json={"query": query, **kw})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize("mode", MODES)
def test_every_mode_finds_the_order_total(client, indexed_repo, mode):
    repo_id, _ = indexed_repo
    res = _search(client, repo_id, "How is the order total calculated with a discount?", mode=mode, top_k=5)
    assert res["retrieval"]["mode"] == mode
    paths = [s["path"] for s in res["sources"]]
    assert "src/shop/services/orders.py" in paths[:3], paths
    scores = [s["score"] for s in res["sources"]]
    assert scores == sorted(scores, reverse=True)


def test_hybrid_rerank_signals(client, indexed_repo):
    repo_id, _ = indexed_repo
    res = _search(client, repo_id, "calculate_total discount", mode="hybrid_rerank", top_k=3)
    top = res["sources"][0]
    assert {"rrf", "rerank"} <= set(top["signals"])
    assert res["retrieval"]["max_rerank_score"] == pytest.approx(top["score"], abs=1e-3)
    assert {"embed_query", "vector", "keyword", "rerank"} <= set(res["retrieval"]["timings_ms"])


def test_filters_apply_inside_retrieval(client, indexed_repo):
    repo_id, _ = indexed_repo
    q = "orders"
    ts = _search(client, repo_id, q, mode="hybrid", filters={"languages": ["typescript", "tsx"]})
    assert ts["sources"] and all(s["language"] in ("typescript", "tsx") for s in ts["sources"])
    docs = _search(client, repo_id, "layering decision", mode="hybrid", filters={"path_prefix": "docs/"})
    assert docs["sources"] and all(s["path"].startswith("docs/") for s in docs["sources"])
    # LIKE wildcards in the prefix are literal
    assert _search(client, repo_id, q, mode="hybrid", filters={"path_prefix": "%"})["sources"] == []


def test_search_errors(client, indexed_repo):
    repo_id, _ = indexed_repo
    bogus = client.post(f"/api/repos/{repo_id}/search", json={"query": "x", "mode": "bogus"})
    assert bogus.status_code == 422
    assert client.post("/api/repos/9999/search", json={"query": "x"}).status_code == 404


def test_ask_rejects_remote_model_when_disabled(client, indexed_repo):
    repo_id, _ = indexed_repo
    r = client.post(
        f"/api/repos/{repo_id}/ask", json={"question": "hi", "model": "openrouter", "stream": False}
    )
    assert r.status_code == 403


@pytest.mark.llm
def test_ask_answers_with_valid_citations(client, indexed_repo, require_local_llm):
    repo_id, _ = indexed_repo
    r = client.post(
        f"/api/repos/{repo_id}/ask",
        json={"question": "How does OrderService calculate the order total?", "stream": False},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert not body["abstained"], body["answer"]
    c = body["citations"]
    assert c["total"] >= 1 and c["invalid"] == [] and c["unknown_paths"] == []
    cited_paths = {body["sources"][n - 1]["path"] for n in c["cited_sources"]}
    assert "src/shop/services/orders.py" in cited_paths
    assert body["usage"]["llm_calls"] == 1 and body["usage"]["prompt_tokens"] > 0


@pytest.mark.llm
def test_ask_abstains_on_unanswerable(client, indexed_repo, require_local_llm):
    repo_id, _ = indexed_repo
    r = client.post(
        f"/api/repos/{repo_id}/ask",
        json={"question": "Which Kafka topic does the payment service publish refunds to?", "stream": False},
    )
    body = r.json()
    assert body["abstained"], body["answer"]


@pytest.mark.llm
def test_ask_streams_sse(client, indexed_repo, require_local_llm):
    repo_id, _ = indexed_repo
    events: list[tuple[str, dict]] = []
    with client.stream(
        "POST", f"/api/repos/{repo_id}/ask", json={"question": "What does the README say this project is?"}
    ) as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        event = None
        for line in r.iter_lines():
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                events.append((event, json.loads(line[6:])))
    kinds = [e for e, _ in events]
    assert kinds[0] == "sources" and kinds[-1] == "final" and "error" not in kinds
    final = events[-1][1]
    if not final["abstained"]:
        assert "token" in kinds and final["ttft_ms"] is not None
