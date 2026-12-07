"""Deterministic architecture facts for a snapshot ("static analysis").

Everything here is computed from the index (files, symbols, graph edges, manifests) plus `git log`
for churn. No LLM. The result is stored as an `analyses` row (kind=static) on every re-index, and
compared with the previous snapshot's facts to report drift (new cycles, new violations).
"""

from __future__ import annotations

import logging
import re
import time
from collections import Counter, defaultdict
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.analysis import deps, graphs, history, layers, metrics, rules
from app.core.config import get_settings
from app.ingestion.source import checkout_path
from app.models import Analysis, ArchRule, Edge, File, Package, Snapshot, Symbol

log = logging.getLogger(__name__)
FACTS_VERSION = 2  # bump when the facts change shape or meaning: stored facts are recomputed

ROLES = [
    "Controller",
    "Router",
    "Handler",
    "Resolver",
    "View",
    "Component",
    "Page",
    "Service",
    "UseCase",
    "Command",
    "Query",
    "Event",
    "Listener",
    "Subscriber",
    "Saga",
    "Port",
    "Adapter",
    "Repository",
    "Dao",
    "Gateway",
    "Client",
    "Entity",
    "Model",
    "Dto",
    "Mapper",
    "Factory",
    "Middleware",
    "Store",
    "Reducer",
    "Plugin",
    "Worker",
    "Job",
    "Schema",
    "Config",
]
_ROLE_TOKEN = {r.lower(): r for r in ROLES}
_ROLE_PLURAL = {r.lower() + "s": r for r in ROLES} | {"queries": "Query", "factories": "Factory"}


def _role_tokens(name: str) -> list[str]:
    parts = re.split(r"[._\-/]", name)
    toks: list[str] = []
    for p in parts:
        toks += [t.lower() for t in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", p)]
    return toks


class GraphData:
    """Code files (tests excluded), their symbols and the import/call/inheritance edges."""

    def __init__(self, session: Session, snapshot_id: int) -> None:
        rows = session.execute(
            select(
                File.id, File.path, File.language, File.line_count, File.content, File.is_test, File.kind
            ).where(File.snapshot_id == snapshot_id)
        ).all()
        self.test_files = sum(1 for r in rows if r.is_test)
        self.all_files = len(rows)
        self.files = [
            metrics.FileRow(r.id, r.path, r.language, r.line_count, r.content)
            for r in rows
            if r.kind == "code" and not r.is_test
        ]
        ids = {f.id for f in self.files}
        self.path = {f.id: f.path for f in self.files}
        self.symbols = [
            metrics.SymRow(
                s.id,
                s.file_id,
                s.parent_id,
                s.kind,
                s.name,
                s.qualified_name,
                s.signature,
                s.start_line,
                s.end_line,
                list(s.bases or []),
            )
            for s in session.scalars(select(Symbol).where(Symbol.snapshot_id == snapshot_id))
            if s.file_id in ids
        ]
        sym_ids = {s.id for s in self.symbols}
        self.imports: list[tuple[int, int]] = []
        self.calls: list[tuple[int, int]] = []
        self.inherits: list[tuple[int, int]] = []
        pkg_deps: list[tuple[int, int]] = []
        for e in session.execute(
            select(Edge.edge_type, Edge.src_id, Edge.dst_id, Edge.dst_type).where(
                Edge.snapshot_id == snapshot_id
            )
        ):
            if e.edge_type == "imports" and e.src_id in ids and e.dst_id in ids:
                self.imports.append((e.src_id, e.dst_id))
            elif e.edge_type == "calls" and e.src_id in sym_ids and e.dst_id in sym_ids:
                self.calls.append((e.src_id, e.dst_id))
            elif e.edge_type == "inherits" and e.src_id in sym_ids and e.dst_id in sym_ids:
                self.inherits.append((e.src_id, e.dst_id))
            elif e.edge_type == "depends_on" and e.dst_type == "package" and e.src_id in ids:
                pkg_deps.append((e.src_id, e.dst_id))
        self.packages = list(session.scalars(select(Package).where(Package.snapshot_id == snapshot_id)))
        pkg_name = {p.id: p.name for p in self.packages}
        self.import_paths = sorted({(self.path[a], self.path[b]) for a, b in self.imports})
        self.package_deps = sorted({(self.path[a], pkg_name[b]) for a, b in pkg_deps if b in pkg_name})


def graph_inputs(session: Session, snapshot_id: int) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    g = GraphData(session, snapshot_id)
    return g.import_paths, g.package_deps


def repo_rules(session: Session, repo_id: int) -> list[str]:
    return list(
        session.scalars(select(ArchRule.text).where(ArchRule.repo_id == repo_id).order_by(ArchRule.id))
    )


def _naming(g: GraphData) -> list[dict[str, Any]]:
    files: dict[str, list[str]] = defaultdict(list)
    classes: Counter[str] = Counter()
    for f in g.files:
        toks = _role_tokens(f.path.rsplit("/", 1)[-1].rsplit(".", 1)[0])
        dirs = [d.lower() for d in f.path.split("/")[:-1]]
        role = next((_ROLE_TOKEN[t] for t in reversed(toks) if t in _ROLE_TOKEN), None)
        role = role or next((_ROLE_PLURAL[d] for d in reversed(dirs) if d in _ROLE_PLURAL), None)
        if role:
            files[role].append(f.path)
    for s in g.symbols:
        if s.kind in metrics.TYPE_KINDS:
            toks = _role_tokens(s.name)
            if toks and toks[-1] in _ROLE_TOKEN:
                classes[_ROLE_TOKEN[toks[-1]]] += 1
    out = [
        {"role": r, "files": len(files[r]), "classes": classes[r], "examples": sorted(files[r])[:5]}
        for r in ROLES
        if files[r] or classes[r]
    ]
    return sorted(out, key=lambda x: -(x["files"] + x["classes"]))


def _tree(g: GraphData, depth: int = 3) -> list[dict[str, Any]]:
    agg: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for f in g.files:
        parts = f.path.split("/")[:-1]
        for d in range(1, min(depth, len(parts)) + 1):
            key = "/".join(parts[:d])
            agg[key][0] += 1
            agg[key][1] += f.line_count
    return [{"dir": k, "files": v[0], "lines": v[1]} for k, v in sorted(agg.items())]


def compute(session: Session, snapshot_id: int, rule_texts: list[str] | None = None) -> dict[str, Any]:
    t0 = time.perf_counter()
    s = get_settings()
    snap = session.get(Snapshot, snapshot_id)
    if snap is None:
        raise ValueError(f"snapshot {snapshot_id} not found")
    g = GraphData(session, snapshot_id)
    if rule_texts is None:
        rule_texts = repo_rules(session, snap.repo_id)

    modules, module_edges = metrics.module_metrics(g.files, g.symbols, g.imports, g.inherits)
    mod_adj: dict[str, list[str]] = defaultdict(list)
    for e in module_edges:
        mod_adj[e["src"]].append(e["dst"])
    mod_cycles = graphs.cycles([m["module"] for m in modules], mod_adj)
    file_adj: dict[str, list[str]] = defaultdict(list)
    for a, b in g.import_paths:
        file_adj[a].append(b)
    file_cycles = graphs.cycles(sorted(g.path.values()), file_adj)

    layer = layers.analyse(sorted(g.path.values()), g.import_paths)
    assignment = layer.pop("assignment")
    by_mod: dict[str, Counter[str]] = defaultdict(Counter)
    for p, lay in assignment.items():
        by_mod[metrics.module_of(p)][lay] += 1
    in_cycle = {m for c in mod_cycles for m in c}
    for m in modules:
        c = by_mod.get(m["module"])
        m["layer"] = c.most_common(1)[0][0] if c else None
        m["in_cycle"] = m["module"] in in_cycle
    cyc_edges = {(a, b) for c in mod_cycles for a in c for b in mod_adj[a] if b in set(c)}
    for e in module_edges:
        e["in_cycle"] = (e["src"], e["dst"]) in cyc_edges

    cx = {f.path: metrics.complexity(f.content) for f in g.files}
    checkout, sha = checkout_path(session, snapshot_id)
    hot = history.hotspots(checkout, sha, cx, s.analysis_history_commits)

    pkgs = [deps.PackageRow(p.ecosystem, p.name, p.version, p.scope, p.manifest_path) for p in g.packages]
    dep = deps.analyse(pkgs, {name for _, name in g.package_deps}, s.analysis_check_registry)

    langs = Counter(f.language for f in g.files if f.language)
    facts: dict[str, Any] = {
        "version": FACTS_VERSION,
        "snapshot_id": snapshot_id,
        "commit_sha": snap.commit_sha,
        "summary": {
            "files": g.all_files,
            "code_files": len(g.files),
            "test_files": g.test_files,
            "lines": sum(f.line_count for f in g.files),
            "modules": len(modules),
            "types": sum(1 for x in g.symbols if x.kind in metrics.TYPE_KINDS),
            "import_edges": len(g.import_paths),
            "languages": dict(langs.most_common()),
        },
        "tree": _tree(g),
        "modules": modules,
        "module_edges": module_edges,
        "cycles": {
            "modules": [{"members": c, "example": graphs.example_cycle(c, mod_adj)} for c in mod_cycles],
            "files": [{"members": c, "example": graphs.example_cycle(c, file_adj)} for c in file_cycles[:25]],
            "file_cycle_count": len(file_cycles),
        },
        "fan": metrics.file_fan(g.files, g.imports),
        "layers": layer,
        "god_classes": metrics.god_classes(g.files, g.symbols, g.calls, g.inherits),
        "long_functions": metrics.long_functions(g.files, g.symbols),
        "hotspots": hot,
        "dependencies": dep,
        "naming": _naming(g),
        "rules": rules.check_all(rule_texts, g.import_paths, g.package_deps),
        "thresholds": {
            "god_class": metrics.GOD_CLASS,
            "long_function_lines": metrics.LONG_FUNCTION_LINES,
            "zones": metrics.ZONE,
        },
    }
    facts["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    return facts


def _cycle_keys(f: dict[str, Any], level: str) -> set[str]:
    return {" ↔ ".join(c["members"]) for c in (f.get("cycles") or {}).get(level, [])}


def drift(prev: dict[str, Any] | None, cur: dict[str, Any]) -> dict[str, Any] | None:
    """What changed since the previous snapshot's facts: new or resolved cycles and violations."""
    if not prev:
        return None
    pv = {(v["src"], v["dst"]) for v in prev.get("layers", {}).get("violations", [])}
    cv = {(v["src"], v["dst"]) for v in cur.get("layers", {}).get("violations", [])}
    prev_rules = {r["rule"]: r["violation_count"] for r in prev.get("rules", [])}
    return {
        "previous_snapshot_id": prev.get("snapshot_id"),
        "previous_commit": prev.get("commit_sha"),
        "new_module_cycles": sorted(_cycle_keys(cur, "modules") - _cycle_keys(prev, "modules")),
        "resolved_module_cycles": sorted(_cycle_keys(prev, "modules") - _cycle_keys(cur, "modules")),
        "new_layer_violations": [{"src": a, "dst": b} for a, b in sorted(cv - pv)],
        "layer_violations_delta": cur["layers"]["violation_count"]
        - prev.get("layers", {}).get("violation_count", 0),
        "rules": [
            {"rule": r["rule"], "before": prev_rules[r["rule"]], "after": r["violation_count"]}
            for r in cur.get("rules", [])
            if r["rule"] in prev_rules and prev_rules[r["rule"]] != r["violation_count"]
        ],
        "modules_delta": cur["summary"]["modules"] - prev.get("summary", {}).get("modules", 0),
    }


def latest(session: Session, snapshot_id: int, kind: str = "static") -> Analysis | None:
    return session.scalars(
        select(Analysis)
        .where(Analysis.snapshot_id == snapshot_id, Analysis.kind == kind)
        .order_by(Analysis.id.desc())
    ).first()


def _previous_static(session: Session, snapshot_id: int, repo_id: int) -> dict[str, Any] | None:
    row = session.scalars(
        select(Analysis)
        .join(Snapshot, Snapshot.id == Analysis.snapshot_id)
        .where(
            Snapshot.repo_id == repo_id,
            Analysis.kind == "static",
            Analysis.snapshot_id < snapshot_id,
            Analysis.status == "done",
        )
        .order_by(Analysis.snapshot_id.desc(), Analysis.id.desc())
    ).first()
    return row.output if row else None


def store_static(session: Session, snapshot_id: int) -> Analysis:
    """Compute and persist the facts for a snapshot (called after every ingestion)."""
    snap = session.get(Snapshot, snapshot_id)
    assert snap is not None
    facts = compute(session, snapshot_id)
    facts["drift"] = drift(_previous_static(session, snapshot_id, snap.repo_id), facts)
    row = Analysis(
        snapshot_id=snapshot_id,
        kind="static",
        status="done",
        output=facts,
        metrics={"elapsed_ms": facts["elapsed_ms"]},
    )
    session.add(row)
    session.flush()
    return row


def get_or_compute(session: Session, snapshot_id: int) -> dict[str, Any]:
    """Stored facts (computed now if the snapshot predates Stage 4), with rules re-checked live so
    rule edits show immediately."""
    row = latest(session, snapshot_id)
    if row is None or row.output.get("version") != FACTS_VERSION:
        row = store_static(session, snapshot_id)
    facts = dict(row.output)
    snap = session.get(Snapshot, snapshot_id)
    assert snap is not None
    texts = repo_rules(session, snap.repo_id)
    if [r["rule"] for r in facts.get("rules", [])] != texts:
        imports, pkg = graph_inputs(session, snapshot_id)
        facts["rules"] = rules.check_all(texts, imports, pkg)
    return facts
