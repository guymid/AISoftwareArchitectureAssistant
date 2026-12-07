"""Stage 4 static analysis: graph algorithms, metrics, layers, rules, dependencies, Mermaid, and the
validation around the LLM's interpretation (no LLM, no DB)."""

from __future__ import annotations

import json

import pytest

from app.analysis import deps, graphs, layers, mermaid, metrics, rules
from app.analysis.metrics import FileRow, SymRow

# --------------------------------------------------------------------------------- graphs


def test_tarjan_finds_sccs_and_self_loops():
    adj = {"a": ["b"], "b": ["c"], "c": ["a", "d"], "d": ["e"], "e": ["d"], "f": ["f"], "g": []}
    comps = {frozenset(c) for c in graphs.tarjan_scc(adj, adj)}
    assert frozenset("abc") in comps and frozenset("de") in comps and frozenset("g") in comps
    cyc = graphs.cycles(adj, adj)
    assert cyc == [["a", "b", "c"], ["d", "e"], ["f"]]  # largest first; self-loop counts, g does not


def test_tarjan_is_iterative():
    n = 20_000  # far beyond Python's recursion limit
    adj = {i: [i + 1] for i in range(n)}
    adj[n] = [0]
    assert len(graphs.cycles(adj, adj)[0]) == n + 1


def test_example_cycle_is_a_real_path():
    adj = {"a": ["b", "x"], "b": ["c"], "c": ["a"], "x": []}
    path = graphs.example_cycle(["a", "b", "c"], adj)
    assert path[0] == path[-1] == "a"
    assert all(path[i + 1] in adj[path[i]] for i in range(len(path) - 1))
    assert graphs.example_cycle(["f"], {"f": ["f"]}) == ["f", "f"]


# -------------------------------------------------------------------------------- metrics


def _sym(id, file_id, kind, name, parent=None, sig=None, bases=(), start=1, end=10):
    return SymRow(id, file_id, parent, kind, name, name, sig or f"{kind} {name}", start, end, list(bases))


def test_martin_metrics():
    files = [
        FileRow(1, "core/a.py", "python", 10),
        FileRow(2, "core/b.py", "python", 10),
        FileRow(3, "web/v.py", "python", 10),
        FileRow(4, "web/w.py", "python", 10),
        FileRow(5, "ui/x.ts", "typescript", 10),
    ]
    symbols = [
        _sym(1, 1, "class", "Port", bases=["ABC"]),  # abstract (python ABC)
        _sym(2, 2, "class", "Impl", bases=["Port"]),
        _sym(3, 3, "class", "View"),
        _sym(4, 5, "interface", "Props"),  # TS data shape: not abstract unless implemented
    ]
    imports = [(3, 1), (4, 2), (3, 2), (5, 3)]  # web -> core (3 file deps), ui -> web
    mods, edges = metrics.module_metrics(files, symbols, imports, inherits=[(2, 1)])
    m = {r["module"]: r for r in mods}
    assert (m["core"]["ca"], m["core"]["ce"], m["core"]["instability"]) == (2, 0, 0.0)
    assert m["core"]["abstractness"] == 0.5 and m["core"]["distance"] == 0.5
    assert (m["web"]["ca"], m["web"]["ce"]) == (1, 2) and m["web"]["instability"] == 0.667
    assert m["ui"]["abstractness"] == 0.0  # the interface is not implemented
    assert {(e["src"], e["dst"], e["imports"]) for e in edges} == {("web", "core", 3), ("ui", "web", 1)}
    impl = SymRow(9, 5, None, "interface", "Repo", "Repo", "interface Repo", 1, 2)
    assert metrics.is_abstract(impl, "typescript", {9}) and not metrics.is_abstract(impl, "typescript", set())
    assert metrics.is_abstract(_sym(10, 1, "class", "Base", sig="public abstract class Base"), "java")


def test_zone_of_pain_needs_dependents():
    files = [FileRow(i, f"m{i}/f.py", "python", 5) for i in range(1, 6)]
    imports = [(i, 1) for i in range(2, 6)]  # four modules depend on m1, which has no types
    mods, _ = metrics.module_metrics(files, [], imports)
    assert {r["module"]: r["zone"] for r in mods}["m1"] == "pain"


def test_god_classes_and_long_functions():
    files = [FileRow(1, "x.py", "python", 2000)]
    cls = _sym(1, 1, "class", "Manager", start=1, end=900)
    methods = [_sym(100 + i, 1, "method", f"m{i}", parent=1, start=10 + i, end=11 + i) for i in range(25)]
    small = _sym(2, 1, "class", "Small", start=901, end=950)
    long_fn = _sym(3, 1, "function", "huge", start=1000, end=1100)
    found = metrics.god_classes(files, [cls, small, long_fn, *methods], [], [])
    assert [g["name"] for g in found] == ["Manager"]
    assert found[0]["methods"] == 25 and set(found[0]["exceeds"]) == {"methods", "lines"}
    assert [f["name"] for f in metrics.long_functions(files, [cls, long_fn, *methods])] == ["huge"]


def test_complexity_counts_decisions_not_comments():
    code = (
        "def f(x):\n    # if this or that\n    if x and y:\n        return 1\n    for i in x:\n        pass\n"
    )
    assert metrics.complexity(code) == 4  # 1 + if + and + for


# --------------------------------------------------------------------------------- layers


@pytest.mark.parametrize(
    ("path", "layer"),
    [
        ("src/shop/api/app.py", "presentation"),
        ("src/shop/services/orders.py", "application"),
        ("src/shop/repositories/orders.py", "infrastructure"),
        ("src/shop/domain/order.py", "domain"),
        ("app/models.py", "domain"),
        ("src/main/java/x/OwnerController.java", "presentation"),
        ("src/main/java/x/OwnerRepository.java", "infrastructure"),
        ("lib/api/client.ts", "infrastructure"),  # the deepest match wins
        ("app/repos/RepoList.tsx", None),
        ("backend/app/core/config.py", None),
    ],
)
def test_layer_of(path, layer):
    assert layers.layer_of(path) == layer


def test_layer_violations():
    paths = ["a/api/r.py", "a/services/s.py", "a/repositories/o.py", "a/domain/d.py"]
    imports = [
        ("a/api/r.py", "a/services/s.py"),
        ("a/services/s.py", "a/repositories/o.py"),
        ("a/repositories/o.py", "a/domain/d.py"),
        ("a/repositories/o.py", "a/api/r.py"),
        ("a/domain/d.py", "a/repositories/o.py"),
    ]
    out = layers.analyse(paths, imports)
    assert out["coverage"] == 1.0 and out["violation_count"] == 2
    assert {(v["src"], v["dst"]) for v in out["violations"]} == {
        ("a/repositories/o.py", "a/api/r.py"),
        ("a/domain/d.py", "a/repositories/o.py"),
    }


# ---------------------------------------------------------------------------------- rules

IMPORTS = [
    ("src/ui/a.ts", "src/db/b.ts"),
    ("src/ui/a.ts", "src/ui/c.ts"),
    ("src/core/x.py", "src/ui/a.ts"),
    ("src/domain/d.py", "src/domain/e.py"),
    ("src/domain/d.py", "src/db/b.ts"),
]
PKGS = [("src/domain/d.py", "requests"), ("src/ui/a.ts", "react")]


def test_rules_forbid_allow_package():
    r = rules.parse_rule("src/ui/** must not import src/db/**").check(IMPORTS, PKGS)
    assert r["violation_count"] == 1 and r["violations"] == [{"src": "src/ui/a.ts", "dst": "src/db/b.ts"}]
    r = rules.parse_rule("src/domain/** may only import src/core/**").check(IMPORTS, PKGS)
    assert r["violation_count"] == 1  # d -> e is inside the source set; d -> db is not allowed
    r = rules.parse_rule("src/domain/** must not depend on Requests, httpx").check(IMPORTS, PKGS)
    assert r["violations"] == [{"src": "src/domain/d.py", "dst": "package:requests"}]
    assert rules.parse_rule("src/** MUST  NOT import  tests/**").kind == "forbid_import"
    assert rules.parse_rule("src/ui/** must not import src/core/**").check(IMPORTS, PKGS)["passed"]


@pytest.mark.parametrize("bad", ["", "ui must import db", "ui/** must not import", "x must not depend on ,"])
def test_rule_syntax_errors(bad):
    with pytest.raises(rules.RuleError):
        rules.parse_rule(bad)


def test_check_all_reports_invalid_rules():
    out = rules.check_all(["nonsense", "src/ui/** must not import src/db/**"], IMPORTS, PKGS)
    assert out[0]["kind"] == "invalid" and "error" in out[0] and out[1]["violation_count"] == 1


# ------------------------------------------------------------------------------ dependencies


def test_dependency_hygiene():
    P = deps.PackageRow
    pkgs = [
        P("pypi", "FastAPI", "==0.100", "prod", "pyproject.toml"),
        P("pypi", "fastapi", "==0.110", "prod", "requirements.txt"),
        P("npm", "react", "^19", "prod", "package.json"),
        P("npm", "react", "^19", "dev", "package.json"),
        P("npm", "lodash", None, "prod", "package.json"),
        P("npm", "@types/node", "^20", "prod", "package.json"),
        P("go", "github.com/x/y", "v1", "prod", "go.mod"),
    ]
    out = deps.analyse(pkgs, imported={"react"})
    assert [c["name"] for c in out["conflicts"]] == ["FastAPI"]
    assert out["duplicates"] == [
        {"ecosystem": "npm", "name": "react", "manifest": "package.json", "scopes": ["dev", "prod"]}
    ]
    assert [u["name"] for u in out["unpinned"]] == ["lodash"]
    # only npm has a linked package, so only npm is judged; @types/* is never "unused"
    assert [u["name"] for u in out["possibly_unused"]] == ["lodash"]
    assert out["outdated"] is None  # registry lookup is opt-in
    # Maven/Gradle property placeholders are unresolved, not different versions
    same = [
        P("maven", "bootstrap", "${bs.version}", "prod", "pom.xml"),
        P("maven", "bootstrap", "${bootstrapVersion}", "prod", "build.gradle"),
    ]
    assert deps.analyse(same, imported=set())["conflicts"] == []


# -------------------------------------------------------------------------------- mermaid

C4 = {
    "system": {"id": "sys", "name": 'Shop "API"', "description": "Sells {things}"},
    "people": [{"id": "user", "name": "Customer", "description": "buys"}],
    "external_systems": [{"id": "pay", "name": "Payments", "description": "card provider"}],
    "containers": [
        {"id": "api", "name": "API", "technology": "FastAPI", "description": "", "database": False},
        {"id": "db", "name": "DB", "technology": "SQLite", "description": "", "database": True},
    ],
    "relations": [
        {"from": "user", "to": "api", "label": "uses", "technology": "HTTPS"},
        {"from": "api", "to": "db", "label": "reads", "technology": "SQL"},
        {"from": "api", "to": "pay", "label": "charges", "technology": ""},
    ],
}


def test_c4_rendering_is_valid_and_escaped():
    ctx, cont = mermaid.c4_context(C4), mermaid.c4_container(C4)
    assert mermaid.validate(ctx) == [] and mermaid.validate(cont) == []
    assert '"' not in mermaid.text('Shop "API"') and "{" not in mermaid.text("Sells {things}")
    # containers collapse into the system at context level
    assert "Rel(user, sys" in ctx and "Rel(sys, pay" in ctx
    assert "ContainerDb(db" in cont and 'Rel(api, db, "reads", "SQL")' in cont


def test_mermaid_validator_catches_problems():
    assert mermaid.validate("") == ["empty diagram"]
    bad = 'C4Context\nPerson(u, "U", "x")\nRel(u, ghost, "uses")\nSystem(s, "S", "x)'
    problems = mermaid.validate(bad)
    assert any("undeclared 'ghost'" in p for p in problems) and any("quotes" in p for p in problems)
    assert any("braces" in p for p in mermaid.validate('C4Container\nSystem_Boundary(b, "B") {'))
    assert mermaid.validate('flowchart LR\n  a["A"]\n  a --> b') == ["line 3: edge to undeclared 'b'"]


def test_ident_is_unique_and_safe():
    used: set[str] = set()
    assert mermaid.ident("9 lives!", used) == "n_9_lives"
    assert mermaid.ident("9 lives!", used) == "n_9_lives_2"


def test_module_flowchart_marks_cycles():
    mods = [{"module": "a/b"}, {"module": "c"}]
    edges = [
        {"src": "a/b", "dst": "c", "imports": 2, "in_cycle": True},
        {"src": "c", "dst": "a/b", "imports": 1, "in_cycle": True},
    ]
    code = mermaid.module_flowchart(mods, edges)
    assert mermaid.validate(code) == [] and "linkStyle 0,1" in code


# ----------------------------------------------------------- interpretation (validation only)


def _facts():
    return {
        "summary": {
            "code_files": 3,
            "lines": 100,
            "test_files": 0,
            "files": 4,
            "modules": 3,
            "types": 2,
            "import_edges": 3,
            "languages": {"python": 3},
        },
        "tree": [
            {"dir": "app", "files": 3, "lines": 100},
            {"dir": "app/api", "files": 1, "lines": 30},
            {"dir": "app/core", "files": 2, "lines": 70},
        ],
        "modules": [
            {"module": "app/api", "files": 1, "lines": 30, "layer": "presentation"},
            {"module": "app/core", "files": 1, "lines": 40, "layer": None},
            {"module": "app/core/db", "files": 1, "lines": 30, "layer": "infrastructure"},
        ],
        "module_edges": [
            {"src": "app/api", "dst": "app/core", "imports": 2},
            {"src": "app/core", "dst": "app/core/db", "imports": 1},
        ],
        "cycles": {
            "modules": [{"members": ["a", "b"], "example": ["a", "b", "a"]}],
            "files": [],
            "file_cycle_count": 0,
        },
        "layers": {"violation_count": 0, "violations": []},
        "god_classes": [],
        "rules": [],
        "dependencies": {"conflicts": []},
    }


def test_validate_c4_remaps_ids_and_drops_bad_relations():
    from app.analysis.interpret import _validate_c4

    warnings: list[str] = []
    data = {
        "system": {"id": "my system", "name": "Shop"},
        "containers": [
            {"id": "api-1", "name": "API", "path": "app/api", "evidence": [1, 99]},
            {"id": "web", "name": "Web", "path": "frontend/"},
        ],
        "external_systems": [{"id": "llm", "name": "LLM"}],
        "relations": [{"from": "api-1", "to": "llm", "label": "calls"}, {"from": "api-1", "to": "nowhere"}],
    }
    model = _validate_c4(data, _facts(), n=5, warnings=warnings)
    api = model["containers"][0]
    assert api["id"] == "api_1" and api["path"] == "app/api" and api["evidence"] == [1]
    assert model["containers"][1]["path"] is None
    assert model["relations"] == [{"from": "api_1", "to": "llm", "label": "calls", "technology": ""}]
    assert model["people"]  # a default user is added
    assert any("frontend/" in w for w in warnings) and any("dropped 1" in w for w in warnings)
    assert mermaid.validate(mermaid.c4_container(model)) == []


def test_components_group_modules_under_a_container():
    from app.analysis.interpret import components_for

    container = {"id": "app", "name": "App", "path": "app", "technology": "Python"}
    deep, _ = components_for(container, _facts())
    assert [c["name"] for c in deep] == ["api", "core", "core/db"]  # deepest level that fits
    comps, rels = components_for(container, _facts(), max_components=2)
    assert [c["name"] for c in comps] == ["api", "core"]  # app/core/db folds into core
    assert rels == [{"from": comps[0]["id"], "to": comps[1]["id"], "label": "imports (2)"}]


class _FakeLLM:
    def __init__(self, replies: dict[str, str]):
        self.replies = replies

    def __call__(self, role, thinking, model, max_tokens=None):
        reply = self.replies[role]

        class M:
            def invoke(self, msgs):
                from langchain_core.messages import AIMessage

                return AIMessage(content=reply)

        return M()


def test_analyze_normalises_patterns_and_backfills_static_problems(monkeypatch):
    from app.agents.evidence import EvidenceStore
    from app.analysis import interpret

    reply = {
        "summary": "A layered service [1] with a cycle [5] and a bad cite [42].",
        "patterns": [
            {"name": "Layered architecture", "present": True, "confidence": "HIGH", "evidence": [1, 2]},
            {"name": "clean architecture", "present": True, "confidence": "high", "evidence": []},
            {"name": "blockchain", "present": True, "confidence": "high", "evidence": [1]},
        ],
        "problems": [
            {"title": "Unsupported claim", "severity": "high", "category": "coupling", "evidence": [77]},
            {"title": "Fat API module", "severity": "low", "category": "coupling", "evidence": [3]},
        ],
    }
    monkeypatch.setattr(
        interpret, "_llm", _FakeLLM({"arch_analyze": "<think>hmm</think>" + json.dumps(reply)})
    )
    ev = EvidenceStore()
    for i in range(6):
        ev.add(f"fact:{i}", f"t{i}", f"c{i}")
    f = _facts()
    f["_evidence_ids"] = {"cycles": 5, "layers": 4, "classes": 6, "rules": 6, "dependencies": 6}
    out = interpret._analyze({"facts": f, "evidence": ev, "warnings": [], "timings": {}})["analysis"]
    pats = {p["name"]: p for p in out["patterns"]}
    assert set(pats) == set(interpret.CATALOGUE)  # every catalogue entry, nothing invented
    assert pats["layered"]["present"] and pats["layered"]["confidence"] == "high"
    assert pats["hexagonal"]["confidence"] == "low" and "no valid evidence" in pats["hexagonal"]["note"]
    assert pats["cqrs"]["note"] == "not assessed by the model"
    titles = [p["title"] for p in out["problems"]]
    assert "Unsupported claim" not in titles and "Fat API module" in titles
    cycle = next(p for p in out["problems"] if p["category"] == "cycle")
    assert cycle["origin"] == "static" and cycle["evidence"] == [5]
    assert out["summary_invalid_citations"] == [42]


def test_analyze_survives_invalid_json(monkeypatch):
    from app.agents.evidence import EvidenceStore
    from app.analysis import interpret

    monkeypatch.setattr(interpret, "_llm", _FakeLLM({"arch_analyze": "sorry, no json"}))
    ev = EvidenceStore()
    ev.add("fact:x", "t", "c")
    f = _facts()
    f["_evidence_ids"] = {"cycles": 1, "layers": 1, "classes": 1, "rules": 1, "dependencies": 1}
    out = interpret._analyze({"facts": f, "evidence": ev, "warnings": [], "timings": {}})
    assert any("valid JSON" in w for w in out["warnings"])
    assert [p["category"] for p in out["analysis"]["problems"]] == ["cycle"]
