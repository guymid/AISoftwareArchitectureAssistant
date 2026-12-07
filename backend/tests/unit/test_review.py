"""Stage 6 building blocks that need no model: scanners, diff parsing, synthesis, export, scoring."""

from __future__ import annotations

from typing import Any

import pytest

from app.review import graph, render, scanners, target

# ------------------------------------------------------------------------------------ scanners


def _rules(path: str, text: str, lang: str | None = "python") -> list[str]:
    return [h.rule for h in scanners.scan_files([(path, text, lang)])]


def test_secret_is_detected_and_masked():
    hits = scanners.scan_secrets("app/config.py", 'DB_PASSWORD = "Qm7vT2xLp9KzR4wE"\n')
    assert [h.rule for h in hits] == ["hardcoded-secret"]
    assert hits[0].severity == "high" and not hits[0].in_test
    assert "Qm7vT2xLp9KzR4wE" not in hits[0].snippet
    assert "(16 chars)" in hits[0].snippet


@pytest.mark.parametrize(
    "line",
    [
        'SECRET_KEY = os.environ.get("SECRET_KEY", "")',
        'password = "changeme123"',
        'api_key = "<your-api-key-here>"',
        'token = "aaaaaaaaaaaa"',
        'PASSWORD_FIELD = "password"',
    ],
)
def test_secret_placeholders_are_ignored(line):
    assert scanners.scan_secrets("app/config.py", line) == []


def test_secret_in_tests_is_low_severity():
    (hit,) = scanners.scan_secrets("tests/test_users.py", 'TEST_PASSWORD = "Tr0ub4dor-x9Kq2Lm"')
    assert hit.in_test and hit.severity == "low"


def test_provider_tokens_and_url_credentials():
    assert "aws-access-key" in _rules("a.py", 'KEY = "AKIAABCDEFGHIJKLMNOP"')
    assert "url-credentials" in _rules("a.py", 'URL = "postgres://app:s3cr3tPass@db:5432/x"')
    assert "private-key" in _rules("k.pem", "-----BEGIN RSA PRIVATE KEY-----", None)


@pytest.mark.parametrize(
    ("line", "rule"),
    [
        ("cur.execute(f\"SELECT * FROM users WHERE name = '{name}'\")", "sql-fstring"),
        ('cur.execute("SELECT id FROM t WHERE a = %s" % a)', "sql-format"),
        ('cur.execute("DELETE FROM t WHERE id = " + uid)', "sql-concat"),
        ('q = "SELECT count(*) FROM t WHERE x = {}".format(x)', "sql-format"),
        ("subprocess.run(f'tar {name}', shell=True)", "shell-true"),
        ("os.system('rm ' + path)", "os-system"),
        ("data = pickle.loads(body)", "pickle"),
        ("cfg = yaml.load(text)", "yaml-load"),
        ("requests.get(url, verify=False)", "tls-verify-off"),
    ],
)
def test_injection_sinks(line, rule):
    assert rule in _rules("app/x.py", line)


@pytest.mark.parametrize(
    "line",
    [
        'cur.execute("SELECT id FROM users WHERE id = ?", (uid,))',
        'print("Please select an option from the list")',
        'log.info(f"selected {n} rows from {table}")',
        'subprocess.run(["git", "status"], check=True)',
        "cfg = yaml.load(text, Loader=yaml.SafeLoader)",
        "# data = pickle.loads(body)",
    ],
)
def test_safe_code_is_not_flagged(line):
    assert _rules("app/x.py", line) == []


def test_template_literal_sql_in_javascript_only():
    js = "db.query(`SELECT * FROM users WHERE id = ${req.params.id}`)"
    assert "sql-template" in _rules("app/x.js", js, "javascript")
    assert "sql-template" not in _rules("app/x.py", js, "python")


# ---------------------------------------------------------------------------------- diffs, refs

DIFF = """diff --git a/app/users.py b/app/users.py
index 111..222 100644
--- a/app/users.py
+++ b/app/users.py
@@ -10,3 +10,4 @@ def get(uid):
     conn = connect()
-    row = conn.execute("SELECT * FROM u WHERE id = ?", (uid,))
+    row = conn.execute(f"SELECT * FROM u WHERE id = {uid}")
+    log(row)
     return row
diff --git a/app/new.py b/app/new.py
new file mode 100644
--- /dev/null
+++ b/app/new.py
@@ -0,0 +1,2 @@
+import os
+X = 1
"""


def test_parse_diff_keeps_new_file_line_numbers():
    files = target.parse_diff(DIFF)
    assert [(f.path, f.status) for f in files] == [("app/users.py", "modified"), ("app/new.py", "added")]
    users = files[0]
    assert users.added == {
        11: '    row = conn.execute(f"SELECT * FROM u WHERE id = {uid}")',
        12: "    log(row)",
    }
    assert users.removed == 1 and users.first_line == 11
    assert files[1].added == {1: "import os", 2: "X = 1"}


@pytest.mark.parametrize("ref", ["main", "origin/feature-x", "v1.2.0", "HEAD~2", "a1b2c3d", "WORKTREE"])
def test_valid_refs(ref):
    assert target.validate_ref(ref) == ref


@pytest.mark.parametrize("ref", ["--output=/tmp/x", "main..dev", "a b", "", "x;rm -rf /", "$(id)"])
def test_invalid_refs(ref):
    with pytest.raises(target.TargetError):
        target.validate_ref(ref)


def test_import_line():
    src = "import os\nfrom app.api.routes import API\n\nx = 1\n"
    assert target._import_line(src, "app/api/routes.py") == 2
    assert target._import_line(src, "app/api/__init__.py") == 2
    assert target._import_line(src, "app/other.py") is None


def test_security_candidates_backfill_excludes_tests():
    hits = scanners.scan_files(
        [
            ("app/c.py", 'DB_PASSWORD = "Qm7vT2xLp9KzR4wE"', "python"),
            ("tests/t.py", 'DB_PASSWORD = "Qm7vT2xLp9KzR4wE"', "python"),
            ("app/h.py", "h = hashlib.md5(x)", "python"),
        ]
    )
    by_path = {c.path: c for c in target.security_candidates(hits, [])}
    assert by_path["app/c.py"].backfill
    assert not by_path["tests/t.py"].backfill
    assert not by_path["app/h.py"].backfill  # weak-hash: the reviewer decides


# ---------------------------------------------------------------------------------- synthesis


def _ev(path: str, line: int, text: str = "x") -> dict[str, Any]:
    return {
        "chunk_id": 1,
        "path": path,
        "language": "python",
        "chunk_type": "tool:read_file",
        "start_line": line,
        "end_line": line,
        "header": f"{path}:{line}",
        "content": text,
        "symbol": None,
        "score": 0.0,
        "signals": {},
    }


def _f(role: str, title: str, cat: str, sev: str, path: str | None, line: int | None, **kw: Any) -> dict:
    return {
        "title": title,
        "category": cat,
        "severity": sev,
        "confidence": kw.pop("confidence", "high"),
        "path": path,
        "line": line,
        "description": kw.pop("description", ""),
        "recommendation": "",
        "evidence": [_ev(path or "(x)", line or 1)],
        "reviewer": role,
        "origin": "llm",
        "candidate": kw.pop("candidate", None),
        "rule": None,
    }


def _cand(key: str, role: str, cat: str, path: str, line: int | None, backfill: bool = True) -> dict:
    return {
        "key": key,
        "role": role,
        "rule": key.split(":")[0],
        "category": cat,
        "severity": "high",
        "title": f"candidate {key}",
        "path": path,
        "line": line,
        "content": "static evidence",
        "backfill": backfill,
        "evidence": _ev(path, line or 1, "static evidence"),
    }


def _review(role: str, findings=(), candidates=(), dismissed=()) -> dict:
    return {
        "role": role,
        "findings": list(findings),
        "candidates": list(candidates),
        "dismissed": list(dismissed),
        "trace": [],
        "warnings": [],
        "steps": 1,
        "tool_calls": 0,
        "elapsed_ms": 1.0,
    }


def test_synthesis_merges_across_reviewers_and_flags_conflicts():
    reviews = [
        _review(
            "architecture", [_f("architecture", "Raw SQL built from input", "other", "low", "app/r.py", 12)]
        ),
        _review(
            "security",
            [_f("security", "SQL injection in find_by_name", "injection", "critical", "app/r.py", 15)],
        ),
    ]
    findings, _ = graph.synthesize_findings(reviews)
    # three lines apart, a generic category and little title overlap ("sql"): kept apart
    assert len(findings) == 2
    reviews[0]["findings"][0]["title"] = "SQL injection via name"
    findings, _ = graph.synthesize_findings(reviews)
    (f,) = findings
    assert f["reviewers"] == ["architecture", "security"]
    assert f["severity"] == "critical" and f["conflict"]
    assert f["severity_votes"] == {"architecture": "low", "security": "critical"}
    assert f["id"] == "F1" and len(f["evidence"]) == 2


def test_synthesis_same_category_nearby_lines_merge():
    reviews = [
        _review("security", [_f("security", "Command injection", "injection", "high", "app/a.py", 52)]),
        _review(
            "feasibility", [_f("feasibility", "Shell call is risky", "injection", "medium", "app/a.py", 50)]
        ),
    ]
    (f,), _ = graph.synthesize_findings(reviews)
    assert f["severity"] == "high" and not f["conflict"]


def test_backfill_unconfirmed_but_not_dismissed_candidates():
    c_conf = _cand("sql-fstring:app/r.py:14", "security", "injection", "app/r.py", 14)
    c_dism = _cand("hardcoded-secret:app/t.py:3", "security", "secret", "app/t.py", 3)
    c_left = _cand("pickle:app/a.py:58", "security", "deserialization", "app/a.py", 58)
    c_nobf = _cand("weak-hash:app/h.py:1", "security", "crypto", "app/h.py", 1, backfill=False)
    found = _f("security", "SQL injection", "injection", "high", "app/r.py", 14, candidate=c_conf["key"])
    dismissed = [{"reviewer": "security", "key": c_dism["key"], "title": "t", "path": "app/t.py", "line": 3,
                  "reason": "test fixture"}]  # fmt: skip
    reviews = [_review("security", [found], [c_conf, c_dism, c_left, c_nobf], dismissed)]
    findings, dis = graph.synthesize_findings(reviews)
    origins = {f["path"]: f["origin"] for f in findings}
    assert origins == {"app/r.py": "llm", "app/a.py": "static"}
    assert [d["key"] for d in dis] == [c_dism["key"]]


def test_static_and_llm_on_same_candidate_merge():
    c = _cand("module-cycle:app/services", "architecture", "cycle", "app/services", None)
    llm = _f("security", "Cycle", "cycle", "medium", "app/services", None, candidate=c["key"])
    # the security reviewer confirmed it, so the architecture back-fill must not duplicate it
    reviews = [_review("architecture", [], [c]), _review("security", [llm])]
    findings, _ = graph.synthesize_findings(reviews)
    assert len(findings) == 1 and findings[0]["origin"] == "llm"


def test_ranking_and_verdict():
    reviews = [
        _review("security", [_f("security", "Low thing", "other", "low", "a.py", 1),
                             _f("security", "Bad thing", "injection", "high", "b.py", 9)]),
    ]  # fmt: skip
    findings, _ = graph.synthesize_findings(reviews)
    assert [f["title"] for f in findings] == ["Bad thing", "Low thing"]
    assert graph.verdict(findings) == "request_changes"
    assert graph.verdict([f for f in findings if f["severity"] == "low"]) == "approve"
    assert graph.verdict([]) == "approve"


def test_resolve_path():
    t = target.Target("snapshot", "t", "", None, {}, [])
    known = {"app/api/routes.py", "app/services/users.py"}
    assert graph._resolve_path("routes.py", t, known) == "app/api/routes.py"
    assert graph._resolve_path("./app/api/routes.py:12", t, known) == "app/api/routes.py"
    assert graph._resolve_path("app/services/", t, known) == "app/services"
    assert graph._resolve_path("nope.py", t, known) is None


def test_path_matches():
    assert graph.path_matches("app/api/routes.py", "app/api/routes.py")
    assert graph.path_matches("app/api", "app/api/routes.py")
    assert not graph.path_matches("app/ap", "app/api/routes.py")
    assert not graph.path_matches(None, "app/api/routes.py")


# ------------------------------------------------------------------------------------- export


def test_markdown_leaves_out_rejected_findings():
    reviews = [
        _review("security", [_f("security", "Kept finding", "injection", "high", "a.py", 1),
                             _f("security", "Rejected finding", "secret", "high", "b.py", 2)]),
    ]  # fmt: skip
    findings, _ = graph.synthesize_findings(reviews)
    for i, f in enumerate(findings, start=1):
        f["evidence"] = [i]
    out = {
        "findings": findings,
        "evidence": [{**_ev("a.py", 1), "chunk_id": 1}, {**_ev("b.py", 2), "chunk_id": 2}],
        "verdict": "request_changes",
        "summary": "Two problems.",
        "target": {"kind": "snapshot"},
        "reviewers": {"security": {}},
        "dismissed": [],
    }
    rejected = next(f["id"] for f in findings if f["title"] == "Rejected finding")
    md = render.markdown("Review", "repo", out, {}, {rejected: {"status": "rejected"}})
    assert "Kept finding" in md and "Rejected finding" not in md
    assert "1 rejected in triage" in md and "Request changes" in md


# ------------------------------------------------------------------------------ benchmark scoring


def test_benchmark_matching():
    from evals.run_review import flags_decoy, matches, score

    d = {"id": "D2", "categories": ["injection"], "paths": ["app/r.py"], "line": 14, "line_tolerance": 3}
    assert matches({"category": "injection", "path": "app/r.py", "line": 16}, d)
    assert matches({"category": "injection", "path": "app/r.py", "line": None}, d)
    assert not matches({"category": "injection", "path": "app/r.py", "line": 30}, d)
    assert not matches({"category": "secret", "path": "app/r.py", "line": 14}, d)
    x = {"id": "X2", "path": "app/r.py", "line": 9}
    assert flags_decoy({"path": "app/r.py", "line": 10, "category": "injection"}, x)
    assert not flags_decoy({"path": "app/r.py", "line": None, "category": "injection"}, x)
    xt = {"id": "X4", "path": "tests/t.py", "line": 3, "any_line": True, "categories": ["secret"]}
    assert flags_decoy({"path": "tests/t.py", "line": None, "category": "secret"}, xt)
    ds = {"defects": [d], "decoys": [x]}
    s = score(ds, [{"id": "F1", "category": "injection", "path": "app/r.py", "line": 14, "origin": "static",
                    "severity": "high", "title": "t"}])  # fmt: skip
    assert s["detection_rate"] == 1.0 and s["detection_rate_reviewers"] == 0.0
    assert s["detection_rate_static_backfill"] == 1.0 and s["decoy_fp_rate"] == 0.0


def test_merged_identity_comes_from_the_specialist():
    """Regression (review-v1 benchmark): three reviewers reported pickle.loads with equal severity
    and the architecture reviewer's generic "rule" category named the merged finding."""
    c = "pickle:app/a.py:58"
    arch = [
        _f("architecture", "RCE via pickle", "rule", "critical", "app/a.py", 58),
        _f("architecture", "Admin route without auth", "rule", "high", "app/a.py", 44),
    ]
    sec = [
        _f("security", "Unsafe pickle.loads", "deserialization", "critical", "app/a.py", 58, candidate=c),
        _f("security", "Admin route lacks authorization", "access_control", "high", "app/a.py", 45),
    ]
    reviews = [_review("architecture", arch), _review("security", sec)]
    findings, _ = graph.synthesize_findings(reviews)
    by_line = {f["line"]: f for f in findings}
    assert len(findings) == 2
    assert by_line[58]["category"] == "deserialization" and by_line[58]["title"] == "Unsafe pickle.loads"
    assert by_line[45]["category"] == "access_control" and by_line[45]["reviewers"] == [
        "architecture",
        "security",
    ]
    assert all("_rank" not in f for f in findings)


def test_generic_category_on_the_same_line_merges():
    """Regression (review-v2 benchmark): "Hardcoded database credentials in config" (rule) and the
    security reviewer's secret finding on the same line stayed apart on title wording."""
    arch = [_f("architecture", "Hardcoded database credentials in config", "rule", "high", "app/c.py", 11)]
    sec = [_f("security", "Hard-coded DB_PASSWORD", "secret", "high", "app/c.py", 11, candidate="s:1")]
    far = [_f("feasibility", "Unrelated config risk", "risk", "low", "app/c.py", 14)]
    findings, _ = graph.synthesize_findings(
        [_review("architecture", arch), _review("security", sec), _review("feasibility", far)]
    )
    assert [(f["category"], f["line"]) for f in findings] == [("secret", 11), ("risk", 14)]
