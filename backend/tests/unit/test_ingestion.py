from pathlib import Path

import pytest

from app.ingestion import chunker, files, manifests, parser
from app.ingestion.graph import FileInfo, SymbolInfo, build_edges, ts_path_aliases
from app.ingestion.source import SourceError, classify_source

FIXTURE = Path(__file__).parents[1] / "fixtures" / "sample_repo"


def _discover():
    return {f.path: f for f in files.iter_source_files(FIXTURE, 500_000)}


def test_discovery_respects_ignores():
    found = _discover()
    assert "src/shop/services/orders.py" in found
    assert "web/src/components/OrderList.tsx" in found
    assert not any(p.startswith("node_modules") for p in found)
    assert "secret_build/x.py" not in found  # .gitignore directory
    assert "debug.log" not in found  # .gitignore glob
    assert "src/shop/__init__.py" not in found  # empty file


def test_classification():
    assert files.classify("a/b.tsx") == ("tsx", "code")
    assert files.classify("README.md") == ("markdown", "doc")
    assert files.classify("Dockerfile.prod") == ("dockerfile", "config")
    assert files.is_test_path("tests/test_x.py")
    assert files.is_test_path("src/foo.spec.ts")
    assert not files.is_test_path("src/contest.py")


def test_python_symbols_and_calls():
    text = (FIXTURE / "src/shop/services/orders.py").read_text()
    r = parser.parse_source(text, "python")
    names = {s.qualified_name: s for s, _ in r.walk()}
    assert {"OrderService", "OrderService.place_order", "calculate_total"} <= set(names)
    assert names["OrderService.place_order"].kind == "method"
    assert "calculate_total" in names["OrderService.place_order"].calls
    assert names["calculate_total"].docstring == "Sum item prices and apply the discount."
    assert r.imports[0] == "shop.repositories.orders"


def test_python_relative_import_and_bases():
    r = parser.parse_source((FIXTURE / "src/shop/repositories/orders.py").read_text(), "python")
    assert ".base" in r.imports
    assert r.symbols[0].bases == ["BaseRepository"]


def test_tsx_symbols():
    r = parser.parse_source((FIXTURE / "web/src/components/OrderList.tsx").read_text(), "tsx")
    kinds = {s.name: s.kind for s, _ in r.walk()}
    assert kinds == {"OrderListBase": "class", "OrderList": "function"}
    assert "useOrders" in next(s for s in r.symbols if s.name == "OrderList").calls
    assert r.imports == ["react", "../api"]


def test_ts_arrow_function_and_jsdoc():
    r = parser.parse_source((FIXTURE / "web/src/api.ts").read_text(), "typescript")
    by = {s.name: s for s, _ in r.walk()}
    assert by["fetchOrders"].docstring == "Fetch orders for a customer."
    assert by["useOrders"].kind == "function"


def test_code_chunks_per_symbol_and_module_level():
    text = (FIXTURE / "src/shop/services/orders.py").read_text()
    drafts = chunker.chunk_file("svc.py", text, "python", "code", parser.parse_source(text, "python"), 6000)
    headers = [d.header for d in drafts]
    assert "svc.py :: OrderService (class)" in headers
    assert "svc.py :: calculate_total (function)" in headers
    assert "svc.py :: <module>" in headers  # imports + constants
    for d in drafts:
        assert d.content == "\n".join(text.splitlines()[d.start_line - 1 : d.end_line])


def test_large_class_gets_outline_and_member_chunks():
    methods = "\n".join(f"    def m{i}(self):\n" + "        x = 1\n" * 30 for i in range(10))
    text = f"class Big:\n    '''Big class.'''\n{methods}\n"
    drafts = chunker.chunk_file("big.py", text, "python", "code", parser.parse_source(text, "python"), 1500)
    assert drafts[0].header.endswith("[outline]")
    assert "def m9(self)" in drafts[0].content
    assert sum(1 for d in drafts if "Big.m" in d.header) == 10
    assert all(len(d.content) <= 1500 for d in drafts)


def test_markdown_sections():
    text = (FIXTURE / "README.md").read_text()
    drafts = chunker.chunk_markdown("README.md", text, 6000)
    assert drafts and all(d.chunk_type == "doc" for d in drafts)
    assert "Architecture" in " ".join(d.header + d.content for d in drafts)


def test_code_search_text_splits_identifiers():
    out = chunker.code_search_text("a.py :: getUserById", "def find_by_customer(): pass")
    assert "get user by id" in out
    assert "find by customer" in out


def test_manifests():
    py = manifests.parse_manifest("pyproject.toml", (FIXTURE / "pyproject.toml").read_text())
    assert {(p.name, p.scope) for p in py} == {
        ("fastapi", "prod"),
        ("sqlalchemy", "prod"),
        ("pydantic", "prod"),
        ("pytest", "dev"),
    }
    npm = manifests.parse_manifest("web/package.json", (FIXTURE / "web/package.json").read_text())
    assert {p.name for p in npm} == {"react", "@tanstack/react-query", "typescript"}
    go = manifests.parse_go_mod(
        "go.mod", "module x\n\nrequire (\n  github.com/a/b v1.2.3\n  github.com/c/d v0.1.0 // indirect\n)\n"
    )
    assert [(p.name, p.scope) for p in go] == [("github.com/a/b", "prod"), ("github.com/c/d", "indirect")]
    assert manifests.parse_manifest("package.json", "{broken") == []


def test_graph_edges_on_fixture():
    found = _discover()
    infos, syms = [], []
    key = 0
    for i, (path, sf) in enumerate(sorted(found.items())):
        text = sf.abs_path.read_text()
        r = parser.parse_source(text, sf.language) if parser.supported(sf.language) else None
        infos.append(FileInfo(i, path, sf.language, r.imports if r else [], r.namespace if r else None))
        for s, _ in r.walk() if r else []:
            key += 1
            syms.append(SymbolInfo(key, i, s.name, s.qualified_name, s.kind, s.bases, s.calls))
    by_key = {f.key: f.path for f in infos}
    sym_by_key = {s.key: s.qualified_name for s in syms}
    edges = build_edges(infos, syms, {"fastapi", "sqlalchemy", "react", "@tanstack/react-query"})

    imports = {(by_key[e.src_key], by_key[e.dst_key]) for e in edges if e.edge_type == "imports"}
    assert ("src/shop/api/app.py", "src/shop/services/orders.py") in imports
    assert ("src/shop/api/app.py", "src/shop/repositories/orders.py") in imports  # layer violation!
    assert ("src/shop/repositories/orders.py", "src/shop/repositories/base.py") in imports
    assert ("web/src/components/OrderList.tsx", "web/src/api.ts") in imports

    deps = {(by_key[e.src_key], e.dst_key) for e in edges if e.edge_type == "depends_on"}
    assert ("src/shop/api/app.py", "fastapi") in deps
    assert ("web/src/api.ts", "@tanstack/react-query") in deps

    inherits = {(sym_by_key[e.src_key], sym_by_key[e.dst_key]) for e in edges if e.edge_type == "inherits"}
    assert ("OrderRepository", "BaseRepository") in inherits
    calls = {(sym_by_key[e.src_key], sym_by_key[e.dst_key]) for e in edges if e.edge_type == "calls"}
    assert ("OrderService.place_order", "calculate_total") in calls
    assert ("create_order", "OrderService.place_order") in calls
    assert ("OrderList", "useOrders") in calls


@pytest.mark.parametrize(
    "src",
    [
        "ext::sh -c touch% /tmp/pwned",
        "file:///etc",
        "git://host/x.git",
        "ssh://git@host/x.git",
        "http://github.com/a/b",
        "https://user:pw@github.com/a/b.git",
        "C:/definitely/not/here",
    ],
)
def test_unsafe_sources_rejected(src):
    with pytest.raises(SourceError):
        classify_source(src)


def test_safe_sources():
    assert classify_source("https://github.com/org/repo.git") == "git_url"
    assert classify_source(str(FIXTURE)) == "local_path"


def test_field_heavy_class_body_is_fully_indexed():
    """A large class made mostly of fields (settings, schemas, ORM models) must not lose its
    fields: the outline truncates its preamble, so body chunks cover the rest."""
    from app.ingestion.chunker import chunk_file
    from app.ingestion.parser import parse_source

    fields = "\n".join(f"    setting_{i}: str = 'value-{i}-{'x' * 30}'" for i in range(80))
    text = f"class Settings:\n    '''Config.'''\n{fields}\n\n    def helper(self):\n        return 1\n"
    chunks = chunk_file("cfg.py", text, "python", "code", parse_source(text, "python"), 1_200)
    covered = set()
    for c in chunks:
        covered.update(range(c.start_line, c.end_line + 1))
    field_lines = range(3, 3 + 80)
    assert all(n in covered for n in field_lines)
    assert any("[outline]" in c.header for c in chunks) and any("[body]" in c.header for c in chunks)
    assert any("setting_79" in c.content for c in chunks)


def test_tsconfig_path_aliases():
    tsconfig = """{
      // comments and trailing commas are allowed in tsconfig
      "compilerOptions": {
        "baseUrl": "./",
        "paths": {"@libs/*": ["src/libs/*"], "@modules/*": ["src/modules/*"], "@cfg": ["src/config.ts"],},
      },
    }"""
    aliases = ts_path_aliases({"web/tsconfig.json": tsconfig, "bad/tsconfig.json": "{oops"})
    assert ("@libs/*", ["web/src/libs/*"]) in aliases
    files = [
        FileInfo(
            1,
            "web/src/modules/user/user.service.ts",
            "typescript",
            ["@libs/ddd", "@modules/user/user.entity", "@cfg", "@nestjs/cqrs", "@libs/missing"],
        ),
        FileInfo(2, "web/src/libs/ddd/index.ts", "typescript", []),
        FileInfo(3, "web/src/modules/user/user.entity.ts", "typescript", []),
        FileInfo(4, "web/src/config.ts", "typescript", []),
    ]
    edges = build_edges(files, [], {"@nestjs/cqrs"}, ts_paths=aliases)
    imports = {(e.src_key, e.dst_key) for e in edges if e.edge_type == "imports"}
    assert imports == {(1, 2), (1, 3), (1, 4)}
    pkgs = [e.dst_key for e in edges if e.edge_type == "depends_on"]
    assert pkgs == ["@nestjs/cqrs"]  # an unresolved alias is never mistaken for an npm scope


def test_windows_terminate_on_adjacent_lines_longer_than_the_budget():
    """Regression: halving stopped at two lines, so two long lines in a row looped forever
    (a 120 KB HTML file with 10k-character lines hung ingestion while holding the write lock)."""
    import time

    from app.ingestion import chunker

    long = "x" * 5_000
    text = "\n".join(["<html>", long, long, long, "<p>end</p>"])
    t = time.perf_counter()
    drafts = chunker.chunk_plain("page.html", text, "doc", 1_000)
    assert time.perf_counter() - t < 1.0
    covered = set()
    for d in drafts:
        covered.update(range(d.start_line, d.end_line + 1))
    assert covered == set(range(1, 6))  # every line is still indexed
    assert any(d.start_line == d.end_line == 2 for d in drafts)  # an over-long line is its own chunk
