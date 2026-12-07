"""Stage 4 end to end on the seeded `arch_repo` fixture: ingestion stores static facts, the seeded
defects are found, fitness rules work through the API, and the analysis job produces a validated
report (scripted model) and a Markdown export. One live test runs the local LLM."""

from __future__ import annotations

import json

import pytest


def test_ingestion_stores_static_analysis(arch_repo):
    _, result = arch_repo
    assert "analysis_error" not in result and result["analysis_ms"] > 0
    assert result["rules_failing"] == 0


def test_seeded_defects_are_found(client, arch_repo):
    repo_id, _ = arch_repo
    f = client.get(f"/api/repos/{repo_id}/analysis/facts").json()
    cycles = [set(c["members"]) for c in f["cycles"]["modules"]]
    assert {"app/api", "app/services", "app/repositories"} in cycles
    assert f["cycles"]["file_cycle_count"] == 1
    viol = {(v["src"], v["dst"]) for v in f["layers"]["violations"]}
    assert ("app/repositories/orders.py", "app/api/routes.py") in viol
    assert [g["name"] for g in f["god_classes"]] == ["OrderManager"]
    assert f["god_classes"][0]["methods"] == 42
    assert [c["name"].lower() for c in f["dependencies"]["conflicts"]] == ["fastapi"]
    mods = {m["module"]: m for m in f["modules"]}
    assert mods["app/domain"]["abstract_types"] == 1  # the ABC port
    assert mods["app/domain"]["layer"] == "domain" and mods["app/api"]["layer"] == "presentation"
    edges = {(e["src"], e["dst"]): e for e in f["module_edges"]}
    assert edges[("app/repositories", "app/api")]["in_cycle"]
    assert f["hotspots"]["available"] is False  # a fixture folder has no git history of its own
    assert f["drift"] is None  # first snapshot


def test_rules_api(client, arch_repo):
    repo_id, _ = arch_repo
    r = client.post(f"/api/repos/{repo_id}/rules", json={"text": "repositories should not import api"})
    assert r.status_code == 422
    rule = "app/repositories/** must not import app/api/**"
    dry = client.post(f"/api/repos/{repo_id}/rules/check", json={"text": rule}).json()
    assert dry["violation_count"] == 1 and not dry["passed"]
    assert client.get(f"/api/repos/{repo_id}/rules").json() == []  # dry run saved nothing
    created = client.post(f"/api/repos/{repo_id}/rules", json={"text": rule})
    assert created.status_code == 201
    pkg_rule = client.post(
        f"/api/repos/{repo_id}/rules", json={"text": "app/domain/** must not depend on fastapi"}
    )
    assert pkg_rule.status_code == 201
    facts = client.get(f"/api/repos/{repo_id}/analysis/facts").json()
    by_rule = {r["rule"]: r for r in facts["rules"]}
    assert not by_rule[rule]["passed"] and by_rule["app/domain/** must not depend on fastapi"]["passed"]
    for rid in (created.json()["id"], pkg_rule.json()["id"]):
        assert client.delete(f"/api/repos/{repo_id}/rules/{rid}").status_code == 204
    assert client.delete(f"/api/repos/{repo_id}/rules/999999").status_code == 404


def test_reindex_records_drift_and_rules(client, arch_repo):
    from app import jobs

    repo_id, _ = arch_repo
    rule = client.post(
        f"/api/repos/{repo_id}/rules", json={"text": "app/repositories/** must not import app/api/**"}
    ).json()
    r = client.post(f"/api/repos/{repo_id}/reindex?force=true")
    assert jobs.run_one()
    job = client.get(f"/api/jobs/{r.json()['job_id']}").json()
    assert job["status"] == "done" and job["result"]["rules_failing"] == 1
    f = client.get(f"/api/repos/{repo_id}/analysis/facts").json()
    assert f["drift"] is not None and f["drift"]["new_module_cycles"] == []
    client.delete(f"/api/repos/{repo_id}/rules/{rule['id']}")


ANALYSIS_REPLY = {
    "summary": "A small layered orders service [1]: routes call services that use repositories [3].",
    "patterns": [
        {
            "name": "layered",
            "present": True,
            "confidence": "high",
            "evidence": [3, 4],
            "rationale": "api/services",
        },
        {
            "name": "repository",
            "present": True,
            "confidence": "medium",
            "evidence": [11],
            "rationale": "repo",
        },
        {"name": "microservices", "present": False, "evidence": []},
    ],
    "problems": [
        {
            "title": "Repository depends on the API layer",
            "severity": "high",
            "category": "layering",
            "evidence": [4],
            "metrics": "1 violation",
            "impact": "x",
            "refactoring": "move API_VERSION",
        }
    ],
}
C4_REPLY = {
    "system": {"id": "orders", "name": "Orders service", "description": "Sells things"},
    "people": [{"id": "client", "name": "API client", "description": "calls HTTP"}],
    "external_systems": [],
    "containers": [
        {"id": "api", "name": "Orders API", "technology": "FastAPI", "path": "app", "evidence": [1]},
        {"id": "db", "name": "Database", "technology": "SQL", "database": True},
    ],
    "relations": [
        {"from": "client", "to": "api", "label": "HTTPS"},
        {"from": "api", "to": "db", "label": "SQL"},
    ],
}


def test_analysis_job_with_scripted_model(client, arch_repo, monkeypatch):
    from langchain_core.messages import AIMessage

    from app import jobs
    from app.analysis import interpret

    calls: list[str] = []

    def fake(role, thinking, model, max_tokens=None):
        calls.append(role)
        reply = {"arch_analyze": ANALYSIS_REPLY, "arch_c4": C4_REPLY}[role]

        class M:
            def invoke(self, msgs):
                assert "EVIDENCE" in msgs[-1].content
                return AIMessage(content=json.dumps(reply))

        return M()

    monkeypatch.setattr(interpret, "_llm", fake)
    repo_id, _ = arch_repo
    assert client.get(f"/api/repos/{repo_id}/analysis").status_code == 404
    started = client.post(f"/api/repos/{repo_id}/analysis", json={}).json()
    running = client.get(f"/api/repos/{repo_id}/analysis").json()
    assert running["status"] == "running" and running["job_id"] == started["job_id"]
    # starting again while it runs returns the same job
    assert client.post(f"/api/repos/{repo_id}/analysis", json={}).json() == started
    assert jobs.run_one()
    job = client.get(f"/api/jobs/{started['job_id']}").json()
    assert job["status"] == "done", job
    assert calls == ["arch_analyze", "arch_c4"]

    rep = client.get(f"/api/repos/{repo_id}/analysis").json()
    assert rep["status"] == "done" and rep["metrics"]["llm_calls"] == 0  # fakes record no usage
    out = rep["output"]
    assert len(out["patterns"]) == len(interpret.CATALOGUE)
    assert out["patterns"][0]["name"] == "layered"
    cats = {p["category"]: p for p in out["problems"]}
    assert cats["layering"]["origin"] == "llm"
    assert cats["cycle"]["origin"] == "static" and cats["god_class"]["origin"] == "static"
    d = out["diagrams"]
    assert d["validation"] == {} and d["context"].startswith("C4Context")
    assert "ContainerDb(db" in d["container"]
    assert [c["container"] for c in d["components"]] == ["Orders API"]
    assert "Component(" in d["components"][0]["code"]
    assert out["evidence"][0]["chunk_type"] == "tool:fact:overview"
    assert any(e["path"] == "README.md" for e in out["evidence"])

    md = client.get(f"/api/repos/{repo_id}/analysis/report.md")
    assert md.status_code == 200 and md.headers["content-type"].startswith("text/markdown")
    text = md.text
    assert "# Architecture report: arch" in text and "```mermaid" in text
    assert "Repository depends on the API layer" in text and "found by static analysis" in text
    assert "OrderManager" in text


@pytest.mark.llm
def test_live_analysis_on_fixture(arch_repo, require_local_llm):
    """The local model, end to end: the report is structurally valid whatever it concludes."""
    from app.analysis import interpret
    from app.core.db import session_scope
    from app.models import Repository

    repo_id, _ = arch_repo
    with session_scope() as s:
        repo = s.get(Repository, repo_id)
        assert repo is not None
        sid = repo.current_snapshot_id
    assert sid is not None
    report, metrics = interpret.run(sid)
    assert metrics["llm_calls"] >= 2
    assert len(report["patterns"]) == len(interpret.CATALOGUE)
    assert report["summary"]
    assert report["diagrams"]["validation"] == {}
    present = {p["name"] for p in report["patterns"] if p["present"]}
    assert "layered" in present or "repository" in present, report["patterns"]
    assert any(p["category"] == "cycle" for p in report["problems"])
