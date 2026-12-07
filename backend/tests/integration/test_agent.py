"""Agent tools and the agentic_rag graph on the fixture repo.

Tool tests and graph-control tests need no LLM: the graph's single model seam (`agentic._llm`) is
replaced by a scripted model. Only the tests marked `llm` call the local model.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage

pytestmark = [pytest.mark.db, pytest.mark.slow]


@pytest.fixture
def ctx(indexed_repo, client):
    from app.agents.tools import ToolContext
    from app.core.db import session_scope
    from app.models import Repository

    repo_id, _ = indexed_repo
    with session_scope() as s:
        sid = s.get(Repository, repo_id).current_snapshot_id
    return ToolContext(sid, max_output_chars=6_000)


def run(ctx, tool, /, **args):
    from app.agents.tools import run_tool

    return run_tool(ctx, tool, args)


# ----------------------------------------------------------------------------------- tools


def test_search_code_registers_numbered_evidence_once(ctx):
    a = run(ctx, "search_code", query="how is the order total calculated", k=3)
    assert a.ok and a.new_evidence == [1, 2, 3]
    assert "src/shop/services/orders.py" in a.output and '<source id="1">' in a.output
    b = run(ctx, "search_code", query="how is the order total calculated", k=3)
    assert b.new_evidence == [] and "already shown above" in b.output


def test_grep_literal_glob_and_bad_regex(ctx):
    out = run(ctx, "grep", pattern="DISCOUNT_RATE", path_glob="src/")
    assert out.ok and "src/shop/services/orders.py" in out.output and "2 matching line(s)" in out.output
    assert run(ctx, "grep", pattern="DISCOUNT_RATE", path_glob="web/**").output == "no matches"
    bad = run(ctx, "grep", pattern="(unclosed", is_regex=True)
    assert not bad.ok and "invalid regex" in bad.output


def test_read_file_resolves_suffix_and_refuses_unknown_paths(ctx):
    ok = run(ctx, "read_file", path="services/orders.py", start_line=21, end_line=24)
    assert ok.ok and "def calculate_total" in ok.output and ok.output.startswith("[")
    ev = ctx.evidence.items[ok.new_evidence[0] - 1]
    assert (ev.path, ev.start_line, ev.end_line) == ("src/shop/services/orders.py", 21, 24)
    for p in ("../../../etc/passwd", "C:/Windows/win.ini", "node_modules/junk/index.js"):
        r = run(ctx, "read_file", path=p)
        assert not r.ok and "no indexed file" in r.output
    amb = run(ctx, "read_file", path="orders.py")  # two files share the name
    assert not amb.ok and "src/shop/repositories/orders.py" in amb.output


def test_list_directory_shows_only_indexed_files(ctx):
    out = run(ctx, "list_directory", path="", depth=1).output
    assert "src/" in out and "web/" in out
    assert "node_modules" not in out and "secret_build" not in out


def test_inspect_symbol_and_references(ctx):
    sym = run(ctx, "inspect_symbol", name="OrderRepository").output
    assert "class" in sym and "bases: BaseRepository" in sym and "find_by_customer" in sym
    refs = run(ctx, "find_references", symbol="calculate_total").output
    assert "defined: calculate_total at src/shop/services/orders.py" in refs
    assert "total = calculate_total(items)" in refs


def test_follow_dependencies_both_directions(ctx):
    out = run(ctx, "follow_dependencies", node="src/shop/repositories/orders.py", direction="out").output
    assert "src/shop/repositories/base.py" in out
    back = run(ctx, "follow_dependencies", node="src/shop/repositories/base.py", direction="in").output
    assert "src/shop/repositories/orders.py" in back
    assert not run(ctx, "follow_dependencies", node="no/such/thing.py").ok


def test_get_docs_and_git_history(ctx):
    docs = run(ctx, "get_docs", topic="layering decision", k=3).output
    assert "docs/adr-001-layering.md" in docs
    assert "no git history" in run(ctx, "git_history").output  # the fixture is not a git repo


def test_sql_query_aggregates_but_cannot_escape(ctx):
    ok = run(ctx, "sql_query", sql="SELECT kind, count(*) AS n FROM symbols GROUP BY kind ORDER BY n DESC")
    assert ok.ok and "| kind | n |" in ok.output and "class" in ok.output
    for sql, why in [
        ("SELECT content FROM src.files", "prohibited"),
        ("SELECT * FROM src.chunks", "prohibited"),
        ("DELETE FROM files", "view"),
        ("ATTACH DATABASE 'x.db' AS y", "not"),
        ("PRAGMA table_info(files)", "not"),
        ("SELECT load_extension('x')", "not"),
    ]:
        r = run(ctx, "sql_query", sql=sql)
        assert not r.ok and why in r.output, (sql, r.output)


def test_sql_timeout(test_db):
    from sqlalchemy.engine import make_url

    from app.agents import sqlro

    db = Path(make_url(test_db).database)
    endless = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT count(*) FROM c"
    with pytest.raises(sqlro.SQLError, match="exceeded"):
        sqlro.run_readonly(db, 1, endless, timeout_ms=200, max_rows=5)


def test_model_mistakes_are_returned_not_raised(ctx):
    assert "unknown tool" in run(ctx, "rm_rf").output
    bad = run(ctx, "read_file", path=5)
    assert not bad.ok and "invalid arguments" in bad.output
    assert "invalid arguments" in run(ctx, "search_code", query="x", k=99).output


def test_tool_schemas_are_openai_functions():
    from app.agents.tools import openai_tools

    tools = openai_tools()
    assert len(tools) == 10
    for t in tools:
        fn = t["function"]
        assert fn["description"] and fn["parameters"]["type"] == "object"
    sql = next(t for t in tools if t["function"]["name"] == "sql_query")
    assert "symbols(" in sql["function"]["description"]  # the model sees the schema


# ---------------------------------------------------------------------------- scripted graph


class Scripted:
    """Stands in for every model role; returns scripted messages per role, in order."""

    def __init__(self, script: dict[str, list]):
        self.script = {k: list(v) for k, v in script.items()}
        self.calls: list[str] = []

    def factory(self, role, thinking, model, tools=None):
        outer = self

        class _M:
            def invoke(self, messages):
                outer.calls.append(role)
                queue = outer.script[role]
                item = queue.pop(0) if len(queue) > 1 else queue[0]
                # a fresh message each time, like a real model (add_messages merges by id)
                return item.model_copy(update={"id": None}, deep=True)

        return _M()


def call(name, **args):
    return {"name": name, "args": args, "id": f"call_{name}_{len(args)}", "type": "tool_call"}


def _run_agent(monkeypatch, indexed_repo, script, question="How is the order total calculated?"):
    from app.agents import agentic
    from app.core.db import session_scope
    from app.models import Repository

    fake = Scripted(script)
    monkeypatch.setattr(agentic, "_llm", fake.factory)
    with session_scope() as s:
        sid = s.get(Repository, indexed_repo[0]).current_snapshot_id
    return agentic.answer(agentic.AgentRequest(question, sid)), fake


PASS = AIMessage('{"verdict": "pass", "problems": []}')


def test_agent_plans_calls_tools_answers_and_reviews(monkeypatch, indexed_repo):
    out, fake = _run_agent(
        monkeypatch,
        indexed_repo,
        {
            "agent_plan": [AIMessage('["Where is the total computed?", "What discount applies?"]')],
            "agent_step": [
                AIMessage(
                    "",
                    tool_calls=[
                        call("search_code", query="order total"),
                        call("grep", pattern="DISCOUNT_RATE"),
                    ],
                ),
                AIMessage("calculate_total applies DISCOUNT_RATE [1]"),
            ],
            "agent_answer": [AIMessage("`calculate_total` subtracts a 10% discount [1].")],
            "agent_review": [PASS],
        },
    )
    a = out["agent"]
    assert [t["kind"] for t in a["trace"]] == ["plan", "tool", "tool", "review"]
    assert a["plan"] == ["Where is the total computed?", "What discount applies?"]
    assert a["tool_calls"] == 2 and a["steps"] == 1 and a["stop_reason"] == "done"
    assert set(a["tools_used"]) == {"search_code", "grep"}
    assert out["citations"]["validity"] == 1.0 and not out["abstained"]
    assert out["sources"] and out["sources"][0]["chunk_type"].startswith("tool:")
    assert fake.calls == ["agent_plan", "agent_step", "agent_step", "agent_answer", "agent_review"]


def test_reviewer_failure_loops_back_once(monkeypatch, indexed_repo):
    out, fake = _run_agent(
        monkeypatch,
        indexed_repo,
        {
            "agent_plan": [AIMessage("not json at all")],  # falls back to the question itself
            "agent_step": [
                AIMessage("", tool_calls=[call("search_code", query="order total")]),
                AIMessage("done [1]"),
                AIMessage("", tool_calls=[call("read_file", path="src/shop/services/orders.py")]),
                AIMessage("confirmed [2]"),
            ],
            "agent_answer": [
                AIMessage("The total includes VAT [1]."),
                AIMessage("A 10% discount applies [2]."),
            ],
            "agent_review": [AIMessage('{"verdict": "fail", "problems": ["VAT is not mentioned"]}'), PASS],
        },
    )
    a = out["agent"]
    assert a["plan"] == ["How is the order total calculated?"]
    assert a["review_rounds"] == 1 and a["review"]["verdict"] == "pass"
    assert [t["verdict"] for t in a["trace"] if t["kind"] == "review"] == ["fail", "pass"]
    assert out["answer"] == "A 10% discount applies [2]."
    assert fake.calls.count("agent_answer") == 2


def test_step_limit_forces_an_answer(monkeypatch, indexed_repo):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "agent_max_steps", 2)
    monkeypatch.setattr(get_settings(), "agent_review_retries", 1)
    out, fake = _run_agent(
        monkeypatch,
        indexed_repo,
        {
            "agent_plan": [AIMessage('["q"]')],
            "agent_step": [AIMessage("", tool_calls=[call("list_directory", path="src")])],  # never stops
            "agent_answer": [AIMessage("The repository has a src folder [1].")],
            "agent_review": [AIMessage('{"verdict": "fail", "problems": ["vague"]}')],
        },
    )
    a = out["agent"]
    assert a["stop_reason"] == "step_limit"
    assert any(t["kind"] == "limit" for t in a["trace"])
    assert a["review_rounds"] == 1 and a["review"]["verdict"] == "fail"  # retried once, then gave up
    assert not out["abstained"] and out["answer"]


def test_invalid_citations_fail_review_deterministically(monkeypatch, indexed_repo):
    out, fake = _run_agent(
        monkeypatch,
        indexed_repo,
        {
            "agent_plan": [AIMessage('["q"]')],
            "agent_step": [
                AIMessage("", tool_calls=[call("search_code", query="order total", k=2)]),
                AIMessage("ok"),
            ],
            "agent_answer": [AIMessage("Totals are computed in `src/shop/billing.py` [7].")],
            "agent_review": [PASS],
        },
    )
    reviews = [t for t in out["agent"]["trace"] if t["kind"] == "review"]
    assert reviews[0]["verdict"] == "fail"
    assert any("[7]" in p for p in reviews[0]["problems"])
    assert any("src/shop/billing.py" in p for p in reviews[0]["problems"])
    assert "agent_review" not in fake.calls  # no LLM review needed for a deterministic failure
    assert "[7]" not in out["answer"]  # invalid citation stripped from what the user sees


def test_agent_abstains(monkeypatch, indexed_repo):
    out, _ = _run_agent(
        monkeypatch,
        indexed_repo,
        {
            "agent_plan": [AIMessage('["q"]')],
            "agent_step": [
                AIMessage("", tool_calls=[call("grep", pattern="kubernetes")]),
                AIMessage("NOT_FOUND"),
            ],
            "agent_answer": [AIMessage("NOT_FOUND")],
            "agent_review": [PASS],
        },
        question="How is the service deployed to Kubernetes?",
    )
    assert out["abstained"] and out["abstain_reason"] == "model_declined"


def test_agentic_pipeline_over_the_api(monkeypatch, client, indexed_repo):
    from app.agents import agentic

    script = {
        "agent_plan": [AIMessage('["q"]')],
        "agent_step": [
            AIMessage("", tool_calls=[call("search_code", query="order total")]),
            AIMessage("ok [1]"),
        ],
        "agent_answer": [AIMessage("A discount is applied [1].")],
        "agent_review": [PASS],
    }
    monkeypatch.setattr(agentic, "_llm", Scripted(script).factory)
    repo_id, _ = indexed_repo
    body = {"question": "How is the order total calculated?", "pipeline": "agentic"}

    r = client.post(f"/api/repos/{repo_id}/ask", json={**body, "stream": False})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["pipeline"] == "agentic" and res["retrieval"] is None
    assert res["agent"]["tool_calls"] == 1 and res["sources"]

    monkeypatch.setattr(agentic, "_llm", Scripted(script).factory)
    events: list[tuple[str, dict]] = []
    with client.stream("POST", f"/api/repos/{repo_id}/ask", json=body) as resp:
        event = None
        for line in resp.iter_lines():
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                events.append((event, json.loads(line[6:])))
    kinds = [e for e, _ in events]
    assert "error" not in kinds, events
    assert kinds[-1] == "final" and "sources" in kinds
    steps = [d["kind"] for e, d in events if e == "step"]
    assert steps[0] == "plan" and "tool" in steps and steps[-1] == "review"


# --------------------------------------------------------------------------------- live LLM


@pytest.mark.llm
def test_agentic_answer_with_local_llm(client, indexed_repo, require_local_llm):
    repo_id, _ = indexed_repo
    r = client.post(
        f"/api/repos/{repo_id}/ask",
        json={
            "question": "Which class does OrderRepository inherit from, and what does that base provide?",
            "pipeline": "agentic",
            "stream": False,
        },
    )
    assert r.status_code == 200, r.text
    res = r.json()
    assert not res["abstained"], res["answer"]
    assert "BaseRepository" in res["answer"]
    assert res["agent"]["tool_calls"] >= 1
    assert res["citations"]["total"] >= 1 and not res["citations"]["invalid"]
    assert res["usage"]["llm_calls"] >= 3  # plan, at least one agent step, answer
