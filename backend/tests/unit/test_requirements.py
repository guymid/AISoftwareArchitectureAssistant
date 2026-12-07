"""Stage 5 deterministic parts: path/symbol verification, the plan reviewer, sequencing, schema
coercion, issue URL handling and the exports. No model, no database."""

from __future__ import annotations

import pytest

from app.requirements import issues, render, validate
from app.requirements.schema import (
    AffectedFile,
    FileChange,
    Plan,
    Requirement,
    Task,
    coerce_list,
)

ROUTES = """from fastapi import APIRouter
router = APIRouter()
API_VERSION = "v1"

@router.get("/orders/{order_id}")
def get_order(order_id: int) -> dict: ...
"""


@pytest.fixture
def idx() -> validate.SnapshotIndex:
    paths = {
        "app/api/routes.py": ROUTES,
        "app/services/orders.py": "class OrderService:\n    def get(self, order_id): ...\n",
        "app/repositories/orders.py": "class SqlOrderRepository: ...\n",
        "app/domain/order.py": "class Order:\n    status: str = 'open'\n",
        "tests/test_orders.py": "def test_get(): ...\n",
    }
    symbols = {
        "app/api/routes.py": {"get_order"},
        "app/services/orders.py": {"OrderService", "OrderService.get", "get"},
        "app/repositories/orders.py": {"SqlOrderRepository"},
        "app/domain/order.py": {"Order"},
        "tests/test_orders.py": {"test_get"},
    }
    return validate.SnapshotIndex(set(paths), paths, symbols)


def test_resolve_paths(idx):
    assert idx.resolve("app/api/routes.py") == "app/api/routes.py"
    assert idx.resolve("./api/routes.py") == "app/api/routes.py"  # unique suffix
    assert idx.resolve("`app\\domain\\order.py:3-9`") == "app/domain/order.py"
    assert idx.resolve("orders.py") is None  # ambiguous: services/ and repositories/
    assert idx.resolve("app/api/handlers.py") is None
    assert idx.resolve("") is None


def test_symbol_existence(idx):
    assert idx.has_symbol("app/api/routes.py", "get_order()")
    assert idx.has_symbol("app/services/orders.py", "OrderService.get")
    assert idx.has_symbol("app/api/routes.py", "API_VERSION")  # not indexed, found as a whole word
    assert idx.has_symbol("app/domain/order.py", "Order.status")  # field via the text fallback
    assert idx.has_symbol("app/api/routes.py", "app/api/routes.py:get_order")
    assert not idx.has_symbol("app/api/routes.py", "OrderService")  # exists, but in another file
    assert not idx.has_symbol("app/api/routes.py", "VERSION")  # only part of a word
    assert not idx.has_symbol("app/domain/order.py", "Order.cancel")


def test_verify_affected_drops_unknown_and_merges(idx):
    warnings: list[str] = []
    items = [
        AffectedFile(path="api/routes.py", symbols=["get_order"], change="reference"),
        AffectedFile(
            path="app/api/routes.py", symbols=["cancel_order"], change="modify", requirement_ids=["FR1"]
        ),
        AffectedFile(path="app/nope.py"),
        AffectedFile(path="orders.py"),
    ]
    out = validate.verify_affected(items, idx, warnings)
    assert [a.path for a in out] == ["app/api/routes.py"]
    a = out[0]
    assert a.verified and a.change == "modify" and a.requirement_ids == ["FR1"]
    assert a.symbols == ["cancel_order", "get_order"] and a.missing_symbols == ["cancel_order"]
    assert len(warnings) == 2 and "app/nope.py" in warnings[0]


def test_topo_order_is_stable_and_reports_cycles():
    t = [
        Task(id="T1", title="a", depends_on=["T3"]),
        Task(id="T2", title="b"),
        Task(id="T3", title="c"),
    ]
    order, cycles = validate.topo_order(t)
    assert order == ["T2", "T3", "T1"] and cycles == []
    t[1].depends_on = ["T1"]
    t[2].depends_on = ["T2"]
    order, cycles = validate.topo_order(t)
    assert cycles == [["T1", "T2", "T3"]] and order == ["T1", "T2", "T3"]


def _reqs() -> list[Requirement]:
    return [
        Requirement(id="FR1", text="cancel an order"),
        Requirement(id="FR2", text="only open orders", priority="must"),
        Requirement(id="NFR1", kind="non_functional", text="audit log", priority="could"),
    ]


def test_review_flags_hallucinations_and_gaps(idx):
    plan = Plan(
        tasks=[
            Task(
                id="T1",
                title="endpoint",
                requirement_ids=["FR1", "FR9"],
                depends_on=["T2", "T7"],
                estimate_hours=3,
                changes=[
                    FileChange(path="api/routes.py", symbols=["get_order", "cancel_order"]),
                    FileChange(path="app/api/handlers.py", symbols=["cancel"]),
                    FileChange(path="app/services/orders.py", action="create"),
                ],
            ),
            Task(id="T2", title="domain", requirement_ids=["FR1"], depends_on=["T1"], estimate_hours=2.5),
        ]
    )
    affected = [AffectedFile(path="app/domain/order.py", change="modify", verified=True)]
    r = validate.review_plan(_reqs(), affected, plan, idx)
    kinds = [i.kind for i in r.issues]
    assert not r.passed
    assert kinds.count("unknown_file") == 1 and kinds.count("unknown_symbol") == 1
    assert "file_exists" in kinds  # create of an existing file becomes a modification
    assert {i.ref for i in r.issues if i.kind == "uncovered_requirement"} == {"FR2", "NFR1"}
    sev = {i.ref: i.severity for i in r.issues if i.kind == "uncovered_requirement"}
    assert sev == {"FR2": "error", "NFR1": "warning"}  # a "could" gap is not an error
    assert "unknown_requirement" in kinds and "unknown_dependency" in kinds
    assert "dependency_cycle" in kinds and "no_tests" in kinds and "no_changes" in kinds
    assert "unused_mapping" in kinds  # domain/order.py mapped but never changed
    t1 = plan.tasks[0]
    assert t1.requirement_ids == ["FR1"] and t1.depends_on == ["T2"]  # cleaned in place
    assert t1.changes[0].path == "app/api/routes.py" and t1.changes[0].missing_symbols == ["cancel_order"]
    assert t1.changes[1].verified is False and t1.changes[2].action == "modify"
    s = r.stats
    # files: routes, handlers (missing), services → 2/3; symbols: get_order, cancel_order, cancel → 1/3
    assert (s["files_verified"], s["files_referenced"]) == (2, 3)
    assert (s["symbols_verified"], s["symbols_referenced"]) == (1, 3)
    assert s["symbol_existence_rate"] == 0.5
    assert plan.total_hours == 5.5 and plan.sequence == ["T1", "T2"]


def test_review_passes_a_clean_plan(idx):
    plan = Plan(
        tasks=[
            Task(
                id="T1",
                title="domain",
                kind="code",
                requirement_ids=["FR1", "FR2"],
                changes=[
                    # new symbols are not claims about existing code: never "missing"
                    FileChange(
                        path="app/domain/order.py", symbols=["Order"], new_symbols=["cancel", "status"]
                    )
                ],
            ),
            Task(
                id="T2",
                title="tests",
                kind="test",
                requirement_ids=["NFR1"],
                depends_on=["T1"],
                changes=[FileChange(path="tests/test_cancel.py", action="create", symbols=["test_cancel"])],
            ),
        ]
    )
    r = validate.review_plan(_reqs(), [], plan, idx)
    assert r.passed and r.stats["symbol_existence_rate"] == 1.0
    assert r.stats["symbols_referenced"] == 1  # only `Order`
    # `status` already exists on Order: noted, not an error
    assert [(i.kind, i.severity) for i in r.issues] == [("symbol_exists", "info")]
    assert r.stats["files_created"] == 1 and r.stats["requirements_covered"] == 3
    assert plan.tasks[1].changes[0].verified  # a new file is valid by construction
    assert "FR" not in validate.feedback(r)


def test_coerce_list_drops_bad_items():
    warnings: list[str] = []
    out = coerce_list(
        Requirement,
        [
            {"id": "FR1", "text": "x", "acceptance_criteria": "one criterion"},
            {"id": "FR2"},
            {"id": "FR3", "text": "y", "priority": "urgent"},
        ],
        "requirements",
        warnings,
    )
    assert [r.id for r in out] == ["FR1"] and out[0].acceptance_criteria == ["one criterion"]
    assert len(warnings) == 2
    assert coerce_list(Requirement, "nope", "requirements", warnings) == []


def test_fix_ids():
    from app.requirements.graph import _fix_ids

    reqs = [
        Requirement(id="FR1", text="a"),
        Requirement(id="FR1", text="b"),
        Requirement(id="requirement one", text="c"),
        Requirement(id="", kind="non_functional", text="d"),
    ]
    _fix_ids(reqs, lambda r: "NFR" if r.kind == "non_functional" else "FR")
    assert [r.id for r in reqs] == ["FR1", "FR2", "FR3", "NFR1"]


@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/a/b/issues/1",
        "https://github.com/a/b/pull/1",
        "https://gitlab.com/a/b/issues/1",
        "https://github.com/a/b/issues/1/../../x",
        "https://github.com.evil.io/a/b/issues/1",
        "https://github.com/a/b/issues/1?x=1",
    ],
)
def test_issue_url_rejected(url):
    with pytest.raises(issues.IssueError):
        issues.parse_issue_url(url)


def test_fetch_issue_maps_to_the_api(monkeypatch):
    seen = {}

    class Resp:
        def __init__(self, status, data):
            self.status_code, self._data = status, data

        def json(self):
            return self._data

    def fake_get(url, headers, timeout, follow_redirects):
        seen.update(url=url, redirects=follow_redirects, auth="Authorization" in headers)
        return Resp(200, {"title": "Cancel orders", "body": "As a user…"})

    monkeypatch.setattr(issues.httpx, "get", fake_get)
    issue = issues.fetch_issue("https://github.com/acme/shop/issues/42/")
    assert seen == {
        "url": "https://api.github.com/repos/acme/shop/issues/42",
        "redirects": False,
        "auth": False,
    }
    assert issue.text.startswith("Cancel orders\n\nAs a user")
    assert issue.url == "https://github.com/acme/shop/issues/42"

    monkeypatch.setattr(issues.httpx, "get", lambda *a, **k: Resp(200, {"title": "x", "pull_request": {}}))
    with pytest.raises(issues.IssueError, match="pull request"):
        issues.fetch_issue("https://github.com/acme/shop/issues/43")
    monkeypatch.setattr(issues.httpx, "get", lambda *a, **k: Resp(404, {}))
    with pytest.raises(issues.IssueError, match="not found"):
        issues.fetch_issue("https://github.com/acme/shop/issues/44")


OUTPUT = {
    "prompt_version": "req-v1",
    "commit_sha": "abc1234567890",
    "input": {"text": "Cancel orders", "source_url": "https://github.com/a/b/issues/1"},
    "clarification": {
        "summary": "Let users cancel",
        "assumptions": ["REST"],
        "open_questions": [],
        "out_of_scope": [],
    },
    "requirements": [
        {
            "id": "FR1",
            "kind": "functional",
            "text": "cancel | stop",
            "acceptance_criteria": ["204"],
            "priority": "must",
        }
    ],
    "affected": [
        {"path": "app/api/routes.py", "symbols": ["get_order"], "change": "modify", "reason": "routes"}
    ],
    "plan": {
        "approach": "Add a route.",
        "tasks": [
            {
                "id": "T1",
                "title": "Route",
                "kind": "api",
                "requirement_ids": ["FR1"],
                "depends_on": ["T2"],
                "changes": [
                    {
                        "path": "app/api/routes.py",
                        "action": "modify",
                        "symbols": ["get_order", "nope"],
                        "new_symbols": ["cancel_order"],
                        "missing_symbols": ["nope"],
                        "verified": True,
                        "summary": "add cancel",
                    }
                ],
                "estimate_hours": 2,
                "risk": "low",
            },
            {
                "id": "T2",
                "title": "Domain",
                "kind": "code",
                "requirement_ids": ["FR1"],
                "depends_on": [],
                "changes": [{"path": "app/x.py", "action": "modify", "symbols": [], "verified": False}],
                "estimate_hours": 1.5,
                "risk": "medium",
            },
        ],
        "sequence": ["T2", "T1"],
        "total_hours": 3.5,
        "risks": [
            {"risk": "breaking clients", "likelihood": "low", "impact": "high", "mitigation": "version"}
        ],
    },
    "review": {
        "passed": False,
        "rounds": 2,
        "issues": [{"severity": "error", "message": "x missing"}],
        "stats": {
            "requirements": 1,
            "requirements_covered": 1,
            "files_referenced": 2,
            "files_verified": 1,
            "symbols_referenced": 2,
            "symbols_verified": 1,
        },
    },
}


def test_markdown_export():
    md = render.markdown("Cancel orders", "shop", OUTPUT, {"elapsed_ms": 61000, "llm_calls": 5}, ["T2"])
    assert md.startswith("# Cancel orders\n")
    assert "commit `abc1234567`" in md and "Source: https://github.com/a/b/issues/1" in md
    assert md.index("**T2 · Domain**") < md.index("**T1 · Route**")  # execution order
    assert "- [x] **T2 · Domain**" in md and "- [ ] **T1 · Route**" in md
    assert "`nope` ⚠, +`cancel_order`" in md and "`app/x.py` ⚠ not found in the repository" in md
    assert "cancel \\| stop" in md  # table cell escaped
    assert "Not passed after 2 round(s)" in md and "Total estimate: **3.5 h**" in md


def test_github_issue_export():
    out = render.github_issues("Cancel orders", OUTPUT)
    assert [i["title"] for i in out] == ["[T2] Domain", "[T1] Route"]
    assert out[1]["labels"] == ["arch-assistant", "kind:api", "risk:low"]
    assert "- [ ] 204" in out[1]["body"] and "Depends on: T2" in out[1]["body"]
