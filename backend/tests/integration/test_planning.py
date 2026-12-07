"""Stage 5 end to end on the `arch_repo` fixture: a requirement goes through the job queue and
the `requirements` graph (scripted model), the reviewer rejects a plan with invented files and
symbols and the planner fixes it, and the API serves the checklist and both exports.
One live test runs the local LLM."""

from __future__ import annotations

import json

import pytest

REQUIREMENT = (
    "Cancel orders\n\nAs a customer I want to cancel an order through the API, so that I am not "
    "charged for something I no longer want. Only open orders can be cancelled."
)

CLARIFY = {
    "summary": "Add an API operation that cancels an open order.",
    "assumptions": ["Cancellation is a status change, not a deletion"],
    "open_questions": [
        {"question": "Can a cancelled order be re-opened?", "why": "state model", "default_assumption": "No"}
    ],
    "out_of_scope": ["refunds"],
}
DECOMPOSE = {
    "requirements": [
        {
            "id": "FR1",
            "kind": "functional",
            "text": "PUT /orders/{id}/cancel cancels an order",
            "acceptance_criteria": ["returns the order with status cancelled"],
            "priority": "must",
        },
        {"id": "FR2", "kind": "functional", "text": "Only open orders can be cancelled", "priority": "must"},
        {
            "id": "NFR1",
            "kind": "non_functional",
            "text": "Existing GET stays compatible",
            "priority": "should",
        },
    ]
}
MAP_OUTPUT = {
    "affected": [
        {
            "path": "app/api/routes.py",
            "symbols": ["get_order", "router"],
            "change": "modify",
            "reason": "new route next to get_order",
            "requirement_ids": ["FR1"],
            "evidence": [1, 999],
        },
        {
            "path": "services/orders.py",
            "symbols": ["OrderService.get"],
            "change": "modify",
            "reason": "service method",
            "requirement_ids": ["FR1", "FR2"],
        },
        {
            "path": "app/domain/order.py",
            "symbols": ["Order", "Order.status"],
            "change": "modify",
            "reason": "status field",
            "requirement_ids": ["FR2"],
        },
        {"path": "app/billing/invoices.py", "reason": "invented"},
        {"path": "orders.py", "reason": "ambiguous"},
    ],
    "new_files": [{"path": "tests/test_cancel.py", "purpose": "tests"}],
}
BAD_PLAN = {
    "approach": "Add a cancel route.",
    "tasks": [
        {
            "id": "T1",
            "title": "Cancel route",
            "kind": "api",
            "requirement_ids": ["FR1"],
            "changes": [
                {"path": "app/api/handlers.py", "action": "modify", "symbols": ["cancel"]},
                {"path": "app/api/routes.py", "action": "modify", "symbols": ["cancel_order_handler"]},
            ],
            "estimate_hours": 2,
        },
    ],
}
GOOD_PLAN = {
    "approach": "Add a status to Order, a cancel method on OrderService and a PUT route.",
    "tasks": [
        {
            "id": "T1",
            "title": "Order status",
            "kind": "code",
            "requirement_ids": ["FR2"],
            "changes": [
                {"path": "app/domain/order.py", "action": "modify", "symbols": ["Order", "Order.to_dict"]}
            ],
            "estimate_hours": 1.5,
            "risk": "low",
        },
        {
            "id": "T2",
            "title": "Service cancel",
            "kind": "code",
            "requirement_ids": ["FR1", "FR2"],
            "depends_on": ["T1"],
            "changes": [{"path": "app/services/orders.py", "action": "modify", "symbols": ["OrderService"]}],
            "estimate_hours": 2,
        },
        {
            "id": "T3",
            "title": "Cancel route",
            "kind": "api",
            "requirement_ids": ["FR1", "NFR1"],
            "depends_on": ["T2"],
            "changes": [
                {"path": "app/api/routes.py", "action": "modify", "symbols": ["router", "get_order"]}
            ],
            "estimate_hours": 1,
        },
        {
            "id": "T4",
            "title": "Tests",
            "kind": "test",
            "requirement_ids": ["FR1", "FR2"],
            "depends_on": ["T3"],
            "changes": [
                {"path": "tests/test_cancel.py", "action": "create", "symbols": ["test_cancel_open_order"]}
            ],
            "estimate_hours": 2,
        },
    ],
    "api_changes": ["PUT /orders/{order_id}/cancel"],
    "test_strategy": ["unit test the state change", "API test for 409 on a closed order"],
    "risks": [{"risk": "clients expect no status field", "likelihood": "low", "impact": "medium"}],
}


@pytest.fixture
def scripted(monkeypatch):
    from langchain_core.messages import AIMessage

    from app.requirements import graph

    calls: list[str] = []
    plans = [BAD_PLAN, GOOD_PLAN]
    map_turns = iter(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {"name": "grep", "args": {"pattern": "OrderService"}, "id": "c1"},
                    {"name": "sql_query", "args": {"sql": "select 1"}, "id": "c2"},  # not offered here
                ],
            ),
            AIMessage(content="`app/api/routes.py` — add the route [1]"),
        ]
    )

    def fake(role, thinking, model, max_tokens=None, tools=None):
        calls.append(role)

        class M:
            def invoke(self, msgs):
                if role == "req_map":
                    assert tools and {t["function"]["name"] for t in tools} == set(graph.MAP_TOOLS)
                    assert "Initial search results" in msgs[1].content
                    return next(map_turns)
                if role == "req_map_output":
                    assert "Evidence:" in msgs[-1].content
                    return AIMessage(content=json.dumps(MAP_OUTPUT))
                if role == "req_plan":
                    plan = plans.pop(0)
                    if plan is GOOD_PLAN:  # the revision sees the reviewer's findings
                        assert (
                            "app/api/handlers.py" in msgs[-1].content and "Previous plan" in msgs[-1].content
                        )
                    assert "Symbol outline" in msgs[-1].content and "OrderService" in msgs[-1].content
                    return AIMessage(content=f"<think>planning</think>```json\n{json.dumps(plan)}\n```")
                reply = {"req_clarify": CLARIFY, "req_decompose": DECOMPOSE}[role]
                assert "<requirement>" in msgs[-1].content
                return AIMessage(content=json.dumps(reply))

        return M()

    monkeypatch.setattr(graph, "_llm", fake)
    return calls


def test_requirements_job_with_scripted_model(client, arch_repo, scripted):
    from app import jobs

    repo_id, _ = arch_repo
    base = f"/api/repos/{repo_id}/requirements"
    assert client.post(base, json={}).status_code == 422
    assert client.post(base, json={"issue_url": "https://example.com/a/b/issues/1"}).status_code == 422

    started = client.post(base, json={"text": REQUIREMENT}).json()
    running = client.get(f"{base}/{started['plan_id']}").json()
    assert running["status"] == "running" and running["job_id"] == started["job_id"]
    assert running["title"] == "Cancel orders"
    assert client.get(f"{base}/{started['plan_id']}/plan.md").status_code == 409
    assert jobs.run_one()
    job = client.get(f"/api/jobs/{started['job_id']}").json()
    assert job["status"] == "done", job
    assert scripted == ["req_clarify", "req_decompose", "req_map", "req_map_output", "req_plan", "req_plan"]

    plan = client.get(f"{base}/{started['plan_id']}").json()
    assert plan["status"] == "done" and plan["snapshot_id"] is not None
    out = plan["output"]
    assert out["clarification"]["open_questions"][0]["default_assumption"] == "No"
    assert [r["id"] for r in out["requirements"]] == ["FR1", "FR2", "NFR1"]

    # mapping: invented and ambiguous paths dropped, suffix resolved, evidence ids range-checked
    aff = {a["path"]: a for a in out["affected"]}
    assert set(aff) == {"app/api/routes.py", "app/services/orders.py", "app/domain/order.py"}
    assert aff["app/api/routes.py"]["evidence"] == [1]
    # Order exists; Order.status does not yet (the fixture's Order has id and source only)
    assert aff["app/domain/order.py"]["missing_symbols"] == ["Order.status"]
    assert any("app/billing/invoices.py" in w for w in out["warnings"])

    # tools: seeded searches, then the agent's grep; sql_query is refused in this graph
    tools = [t for t in out["trace"] if t["kind"] == "tool"]
    assert tools[0]["phase"] == "seed" and tools[0]["name"] == "search_code"
    by_name = {t["name"]: t for t in tools if t["phase"] == "map"}
    assert by_name["grep"]["ok"] and not by_name["unavailable:sql_query"]["ok"]
    assert out["evidence"] and out["evidence"][0]["chunk_type"] == "tool:list_directory"

    # review: draft 1 invented a file and a symbol and left FR2 uncovered; draft 2 is clean
    review = out["review"]
    assert review["passed"] and review["rounds"] == 2
    first, second = review["history"]
    assert first["errors"] >= 3 and first["symbol_existence_rate"] < 1
    assert second["errors"] == 0 and second["symbol_existence_rate"] == 1.0
    p = out["plan"]
    assert p["sequence"] == ["T1", "T2", "T3", "T4"] and p["total_hours"] == 6.5
    assert all(c["verified"] for t in p["tasks"] for c in t["changes"])
    assert plan["stats"]["passed"] and plan["stats"]["tasks"] == 4

    # checklist
    assert client.put(f"{base}/{started['plan_id']}/tasks/T2", json={"done": True}).json() == ["T2"]
    assert client.put(f"{base}/{started['plan_id']}/tasks/T1", json={"done": True}).json() == ["T1", "T2"]
    assert client.put(f"{base}/{started['plan_id']}/tasks/T2", json={"done": False}).json() == ["T1"]
    assert client.put(f"{base}/{started['plan_id']}/tasks/T9", json={"done": True}).status_code == 404

    listed = client.get(base).json()
    assert listed[0]["id"] == started["plan_id"] and listed[0]["stats"]["done_tasks"] == 1

    md = client.get(f"{base}/{started['plan_id']}/plan.md")
    assert md.status_code == 200 and md.headers["content-type"].startswith("text/markdown")
    assert "- [x] **T1 · Order status**" in md.text and "PUT /orders/{order_id}/cancel" in md.text
    assert 'filename="plan-cancel-orders.md"' in md.headers["content-disposition"]
    iss = client.get(f"{base}/{started['plan_id']}/issues.json").json()
    assert [i["title"] for i in iss] == [
        "[T1] Order status",
        "[T2] Service cancel",
        "[T3] Cancel route",
        "[T4] Tests",
    ]

    assert client.delete(f"{base}/{started['plan_id']}").status_code == 204
    assert client.get(f"{base}/{started['plan_id']}").status_code == 404


@pytest.mark.llm
def test_live_requirements_on_fixture(arch_repo, require_local_llm):
    """The local model, end to end: the output is structurally valid and every reference the plan
    keeps is checked against the index."""
    from app.core.db import session_scope
    from app.models import Repository
    from app.requirements import graph

    repo_id, _ = arch_repo
    with session_scope() as s:
        repo = s.get(Repository, repo_id)
        assert repo is not None and repo.current_snapshot_id is not None
        sid = repo.current_snapshot_id
    out, metrics = graph.run(sid, REQUIREMENT)
    assert out["requirements"] and out["plan"]["tasks"]
    assert metrics["llm_calls"] >= 5
    stats = out["review"]["stats"]
    assert stats["requirements"] == len(out["requirements"])
    for a in out["affected"]:
        assert a["verified"]
    print(json.dumps({"stats": stats, "elapsed_ms": metrics["elapsed_ms"]}, indent=1))
