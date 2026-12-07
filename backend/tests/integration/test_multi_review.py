"""Stage 6 end to end on the seeded `review_repo` fixture: the static baseline finds the planted
defects it can see, a review job runs the `multi_review` graph (scripted model: three reviewers
in parallel, then the synthesizer), triage hides rejected findings from the export, and a diff
target reviews only what a commit adds. One live test runs the local LLM."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

REVIEW_FIXTURE = Path(__file__).parents[1] / "fixtures" / "review_repo"


def _snapshot(repo_id: int) -> int:
    from app.core.db import session_scope
    from app.models import Repository

    with session_scope() as s:
        repo = s.get(Repository, repo_id)
        assert repo is not None and repo.current_snapshot_id is not None
        return repo.current_snapshot_id


def _ev(text: str, loc: str) -> int:
    """Evidence id whose label starts with `loc` (e.g. app/config.py:11)."""
    m = re.search(rf"^\[(\d+)\] {re.escape(loc)}\b", text, re.M)
    labels = [x for x in text.splitlines() if x.startswith("[")]
    assert m, f"no evidence for {loc} in: {labels}"
    return int(m.group(1))


def test_static_baseline_finds_the_planted_defects(review_repo):
    """No model: the candidates alone. D6 (missing authorization) has no static check."""
    from evals.run_review import DATASET, static_baseline

    repo_id, _ = review_repo
    dataset = json.loads(DATASET.read_text(encoding="utf-8"))
    base = static_baseline(dataset, _snapshot(repo_id), repo_id)
    allc, backfill = base["all_candidates"], base["backfill_only"]
    assert allc["missed"] == ["D6"], allc
    assert backfill["missed"] == ["D6"], backfill
    # the test password is a candidate (low, in a test file) but never back-filled as a finding
    assert set(allc["decoys_flagged"]) == {"X4"}
    assert backfill["decoy_fp_rate"] == 0.0


@pytest.fixture
def scripted(monkeypatch):
    from langchain_core.messages import AIMessage

    from app.review import graph

    calls: list[str] = []
    lock = threading.Lock()
    sec_turns = iter(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "read_file",
                        "args": {"path": "app/api/routes.py", "start_line": 40, "end_line": 60},
                        "id": "c1",
                    },  # fmt: skip
                    {"name": "sql_query", "args": {"sql": "select 1"}, "id": "c2"},  # not offered
                ],
            ),
            AIMessage(content="The admin delete route has no auth dependency [n]."),
        ]
    )

    def fake(role, thinking, model, max_tokens=None, tools=None):
        with lock:
            calls.append(role)

        class M:
            def invoke(self, msgs):
                text = msgs[-1].content if isinstance(msgs[-1].content, str) else ""
                if role in ("review_architecture", "review_feasibility"):
                    assert tools and {t["function"]["name"] for t in tools} == set(graph.TOOLS)
                    assert "Review target (snapshot)" in msgs[1].content
                    return AIMessage(content="Checked the candidates.")
                if role == "review_security":
                    assert "CANDIDATE" in msgs[1].content
                    with lock:
                        return next(sec_turns)
                if role == "review_security_findings":
                    sql = _ev(text, "app/repositories/users.py:17")
                    route = _ev(text, "app/api/routes.py:40")
                    test_pw = _ev(text, "tests/test_users.py:3")
                    return AIMessage(
                        content=json.dumps(
                            {
                                "findings": [
                                    {
                                        "title": "SQL injection in find_by_name",
                                        "category": "injection",
                                        "severity": "critical",
                                        "confidence": "high",
                                        "path": "users.py",
                                        "line": 17,
                                        "description": "name is interpolated",
                                        "recommendation": "use a parameter",
                                        "evidence": [sql],
                                        "candidate": sql,
                                    },
                                    {
                                        "title": "Admin delete route has no authorization",
                                        "category": "Access Control",
                                        "severity": "high",
                                        "confidence": "high",
                                        "path": "app/api/routes.py",
                                        "line": 45,
                                        "description": "no Depends",
                                        "recommendation": "add require_admin",
                                        "evidence": [route, 999],
                                    },
                                    {
                                        "title": "Uncited claim",
                                        "category": "crypto",
                                        "severity": "high",
                                        "evidence": [],
                                    },
                                ],
                                "dismissed": [{"candidate": test_pw, "reason": "test fixture"}],
                            }
                        )  # fmt: skip
                    )
                if role == "review_architecture_findings":
                    layer = _ev(text, "app/domain/user.py:3")
                    return AIMessage(
                        content=json.dumps(
                            {
                                "findings": [
                                    {
                                        "title": "Domain model imports the database layer",
                                        "category": "layering",
                                        "severity": "medium",
                                        "confidence": "high",
                                        "path": "app/domain/user.py",
                                        "line": 3,
                                        "evidence": [layer],
                                        "candidate": layer,
                                    },
                                    {
                                        "title": "SQL injection risk in name search",
                                        "category": "other",
                                        "severity": "low",
                                        "confidence": "medium",
                                        "path": "app/repositories/users.py",
                                        "line": 18,
                                        "evidence": [layer],
                                    },
                                ]
                            }
                        )  # fmt: skip
                    )
                if role == "review_feasibility_findings":
                    return AIMessage(content="no json here")
                if role == "review_summary":
                    assert "F1" in text
                    return AIMessage(content="<think>x</think>Fix the injection first.")
                raise AssertionError(role)

        return M()

    monkeypatch.setattr(graph, "_llm", fake)
    return calls


def test_review_job_with_scripted_model(client, review_repo, scripted):
    from app import jobs

    repo_id, _ = review_repo
    base = f"/api/repos/{repo_id}/reviews"
    assert client.post(base, json={"target": "plan"}).status_code == 422
    assert client.post(base, json={"target": "plan", "plan_id": 99999}).status_code == 404
    assert client.post(base, json={"target": "diff"}).status_code == 422
    assert client.post(base, json={"target": "diff", "base": "--output=x"}).status_code == 422
    assert client.post(base, json={"reviewers": []}).status_code == 422

    started = client.post(base, json={}).json()
    running = client.get(f"{base}/{started['review_id']}").json()
    assert running["status"] == "running" and running["job_id"] == started["job_id"]
    assert client.get(f"{base}/{started['review_id']}/report.md").status_code == 409
    assert jobs.run_one()
    job = client.get(f"/api/jobs/{started['job_id']}").json()
    assert job["status"] == "done", job

    # three reviewers (any order: they run in parallel), each with a findings call, then the summary
    roles = ("architecture", "security", "feasibility")
    assert sorted(scripted[:-1]) == sorted(
        [f"review_{r}" for r in roles] + [f"review_{r}_findings" for r in roles]
    )
    assert scripted[-1] == "review_summary"

    review = client.get(f"{base}/{started['review_id']}").json()
    out = review["output"]
    assert review["status"] == "done" and out["summary"] == "Fix the injection first."
    assert out["verdict"] == "request_changes"
    by = {(f["path"], f["category"]): f for f in out["findings"]}

    # D2: confirmed by security, merged with the architecture reviewer's low "other" finding
    sql = by[("app/repositories/users.py", "injection")]
    assert sql["origin"] == "llm" and sql["reviewers"] == ["architecture", "security"]
    assert sql["severity"] == "critical" and sql["conflict"] and out["findings"][0]["id"] == "F1"
    assert sql is out["findings"][0] or out["findings"][0]["severity"] == "critical"
    # D6: only the model can see it; the category was normalised, the invalid evidence id dropped
    auth = by[("app/api/routes.py", "access_control")]
    assert auth["line"] == 45 and len(auth["evidence"]) == 1
    # D3 confirmed by architecture; D1, D5, D7 and the cycle back-filled from static checks
    assert by[("app/domain/user.py", "layering")]["origin"] == "llm"
    static = {(f["path"], f["category"]) for f in out["findings"] if f["origin"] == "static"}
    assert {("app/config.py", "secret"), ("app/api/routes.py", "injection"),
            ("app/api/routes.py", "deserialization")} <= static  # fmt: skip
    assert any(f["category"] == "cycle" for f in out["findings"])
    # the dismissed test password is not a finding
    assert not any(f["path"] == "tests/test_users.py" for f in out["findings"])
    assert [d["path"] for d in out["dismissed"]] == ["tests/test_users.py"]
    # evidence renumbered into one store; every finding cites at least one item that exists
    ids = {e["chunk_id"] for e in out["evidence"]}
    assert all(f["evidence"] and set(f["evidence"]) <= ids for f in out["findings"])
    assert any("without valid evidence" in w for w in out["warnings"])
    assert any("feasibility: the model returned no valid JSON" in w for w in out["warnings"])
    tools = [t for t in out["trace"] if t["kind"] == "tool"]
    assert {t["name"] for t in tools} == {"read_file", "unavailable:sql_query"}
    assert out["reviewers"]["security"]["tool_calls"] == 2
    assert out["reviewers"]["feasibility"]["findings"] == 0

    # triage: accept one, reject another, re-open
    fid_auth, fid_sql = auth["id"], sql["id"]
    url = f"{base}/{started['review_id']}/findings"
    assert client.put(f"{url}/{fid_auth}", json={"status": "accepted", "note": "real"}).json() == {
        fid_auth: {"status": "accepted", "note": "real"}
    }
    t = client.put(f"{url}/{fid_sql}", json={"status": "rejected"}).json()
    assert t[fid_sql] == {"status": "rejected"}
    assert client.put(f"{url}/F999", json={"status": "accepted"}).status_code == 404
    assert client.put(f"{url}/{fid_auth}", json={"status": "maybe"}).status_code == 422
    listed = client.get(base).json()
    assert listed[0]["stats"]["accepted"] == 1 and listed[0]["stats"]["rejected"] == 1

    md = client.get(f"{base}/{started['review_id']}/report.md")
    assert md.status_code == 200 and md.headers["content-type"].startswith("text/markdown")
    assert "Admin delete route has no authorization" in md.text and "**Triage note:** real" in md.text
    assert "SQL injection in find_by_name" not in md.text and "1 rejected in triage" in md.text
    assert "Qm7vT2xLp9KzR4wE" not in md.text  # secrets stay masked everywhere
    assert "Qm7vT2xLp9KzR4wE" not in json.dumps(review)

    client.put(f"{url}/{fid_sql}", json={"status": "open"})
    assert fid_sql not in client.get(f"{base}/{started['review_id']}").json()["triage"]

    assert client.delete(f"{base}/{started['review_id']}").status_code == 204
    assert client.get(f"{base}/{started['review_id']}").status_code == 404


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", "-c", "commit.gpgsign=false", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def test_diff_review_scans_only_added_lines(client, tmp_path, monkeypatch):
    from langchain_core.messages import AIMessage

    from app import jobs
    from app.review import graph

    repo = tmp_path / "diffrepo"
    shutil.copytree(REVIEW_FIXTURE, repo)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    routes = repo / "app" / "api" / "routes.py"
    routes.write_text(
        routes.read_text(encoding="utf-8")
        + '\n\n@app.post("/admin/cleanup", dependencies=[Depends(require_admin)])\n'
        + "def cleanup(path: str) -> dict:\n"
        + "    import os\n\n"
        + '    os.system("rm -rf " + path)\n'
        + '    return {"ok": True}\n',
        encoding="utf-8",
    )
    _git(repo, "commit", "-q", "-am", "add cleanup")
    added_line = routes.read_text(encoding="utf-8").splitlines().index('    os.system("rm -rf " + path)') + 1

    r = client.post("/api/repos", json={"source": str(repo), "name": "diffrepo"})
    assert r.status_code == 201, r.text
    repo_id = r.json()["repo"]["id"]
    assert jobs.run_one()

    seen: list[str] = []

    def fake(role, thinking, model, max_tokens=None, tools=None):
        class M:
            def invoke(self, msgs):
                if role.endswith("_findings"):
                    return AIMessage(content='{"findings": [], "dismissed": []}')
                if role == "review_summary":
                    return AIMessage(content="One risky shell call.")
                seen.append(msgs[1].content)
                return AIMessage(content="done")

        return M()

    monkeypatch.setattr(graph, "_llm", fake)
    base = f"/api/repos/{repo_id}/reviews"
    started = client.post(base, json={"target": "diff", "base": "HEAD~1", "head": "HEAD"}).json()
    assert jobs.run_one()
    review = client.get(f"{base}/{started['review_id']}").json()
    assert review["status"] == "done", review
    out = review["output"]
    assert out["target"]["kind"] == "diff" and len(out["target"]["base_sha"]) == 40
    assert review["target"]["head_sha"] == out["target"]["head_sha"]
    assert len(seen) == 3 and all("diff --git a/app/api/routes.py" in s and "(diff)" in s for s in seen)
    # only the added line is scanned: the pre-existing shell=True / pickle sinks are not findings
    (f,) = out["findings"]
    assert (f["path"], f["line"], f["origin"]) == ("app/api/routes.py", added_line, "static")
    assert f["candidate"].startswith("os-system:")

    bad = client.post(base, json={"target": "diff", "base": "no-such-branch"}).json()
    assert jobs.run_one()
    failed = client.get(f"{base}/{bad['review_id']}").json()
    assert failed["status"] == "failed" and "unknown git ref" in failed["error"]


@pytest.mark.llm
def test_live_review_on_fixture(review_repo, require_local_llm):
    """The local model, end to end: findings are typed, cite evidence and sit at real paths."""
    from app.review import graph

    repo_id, _ = review_repo
    out, metrics = graph.run(repo_id, _snapshot(repo_id))
    assert out["findings"] and out["verdict"] in ("request_changes", "approve_with_changes", "approve")
    assert metrics["llm_calls"] >= 7
    for f in out["findings"]:
        assert f["severity"] in graph.SEVERITIES and f["evidence"]
    print(json.dumps({"stats": out["stats"], "reviewers": out["reviewers"]}, indent=1))
