"""Deterministic checks of a requirements plan against the indexed snapshot.

The reviewer node runs these; nothing here calls a model.

* **Files.** A `modify`/`delete` path must exist in the snapshot. A unique suffix match is
  accepted and rewritten to the canonical path (`config.py` → `backend/app/core/config.py` only
  when exactly one file ends that way). A `create` path must not exist yet.
* **Symbols.** `symbols` are claims about existing code; `new_symbols` are what a change adds and
  are never counted as missing (one that already exists is noted). A referenced symbol exists if
  the index has it in that file (by name, qualified name or `Class.member` suffix), or, for
  members the parser does not index such as fields and constants, if its identifier appears as a
  whole word in the file's text. A symbol found only in
  another file counts as missing: the reference points at the wrong place.
* **Coverage.** Every requirement is covered by at least one task.
* **Sequencing.** `depends_on` must name known tasks and must not form a cycle. The execution
  order is a stable topological sort.

`stats` feeds the evaluation: `symbol_existence_rate` is the hallucination measure.
"""

from __future__ import annotations

import posixpath
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import File, Symbol
from app.requirements.schema import AffectedFile, Plan, Requirement, Review, ReviewIssue, Task

_TEST = re.compile(r"(^|/)(tests?|__tests__|spec)(/|$)|(^|/)test_[^/]+$|[._-](test|spec)\.[^/]+$", re.I)


@dataclass
class SnapshotIndex:
    paths: set[str]
    content: dict[str, str]
    symbols: dict[str, set[str]]  # path -> names, qualified names
    dirs: set[str] = field(default_factory=set)

    @classmethod
    def load(cls, session: Session, snapshot_id: int) -> SnapshotIndex:
        files = session.execute(
            select(File.id, File.path, File.content).where(File.snapshot_id == snapshot_id)
        ).all()
        by_id = {fid: path for fid, path, _ in files}
        syms: dict[str, set[str]] = defaultdict(set)
        for fid, name, qn in session.execute(
            select(Symbol.file_id, Symbol.name, Symbol.qualified_name).where(
                Symbol.snapshot_id == snapshot_id
            )
        ):
            path = by_id.get(fid)
            if path:
                syms[path].update((name, qn))
        dirs = {posixpath.dirname(p) for p in by_id.values()}
        for d in list(dirs):
            while d:
                d = posixpath.dirname(d)
                dirs.add(d)
        return cls(set(by_id.values()), {p: c or "" for _, p, c in files}, dict(syms), dirs)

    def resolve(self, path: str) -> str | None:
        """Canonical path for an exact or unique-suffix match, else None."""
        p = normalise_path(path)
        if not p:
            return None
        if p in self.paths:
            return p
        cands = [x for x in self.paths if x.endswith("/" + p)]
        return cands[0] if len(cands) == 1 else None

    def has_symbol(self, path: str, symbol: str) -> bool:
        s = normalise_symbol(symbol)
        if not s:
            return True
        names = self.symbols.get(path, set())
        if s in names or any(n.endswith("." + s) for n in names):  # Class.method vs pkg.Class.method
            return True
        tail = re.split(r"\.|::|#", s)[-1]
        if tail in names:
            return True
        # fields, constants, routes … are not indexed as symbols: fall back to a whole-word match
        return bool(re.search(rf"(?<![\w$]){re.escape(tail)}(?![\w$])", self.content.get(path, "")))


def normalise_path(path: str) -> str:
    p = str(path).strip().strip("`'\"").replace("\\", "/")
    p = re.sub(r":\d+(-\d+)?$", "", p)  # path:12-30
    while p.startswith("./"):
        p = p[2:]
    return p.lstrip("/")


def normalise_symbol(symbol: str) -> str:
    s = str(symbol).strip().strip("`'\"")
    s = re.sub(r"\(.*\)$", "", s)  # foo(x, y) → foo
    s = s.split(":")[-1] if re.match(r"^[\w./-]+\.\w+:", s) else s  # path.py:Symbol → Symbol
    return s.strip()


def is_test_path(path: str) -> bool:
    return bool(_TEST.search(path))


# ------------------------------------------------------------------------------------ mapping


def verify_affected(items: list[AffectedFile], idx: SnapshotIndex, warnings: list[str]) -> list[AffectedFile]:
    """Keep the mapped files that exist (canonical paths, merged duplicates); flag missing symbols."""
    out: dict[str, AffectedFile] = {}
    for it in items:
        path = idx.resolve(it.path)
        if path is None:
            warnings.append(f"mapping: dropped '{it.path}' (not in the repository)")
            continue
        missing = [s for s in it.symbols if not idx.has_symbol(path, s)]
        if path in out:
            prev = out[path]
            prev.symbols = sorted(set(prev.symbols) | set(it.symbols))
            prev.missing_symbols = sorted(set(prev.missing_symbols) | set(missing))
            prev.requirement_ids = sorted(set(prev.requirement_ids) | set(it.requirement_ids))
            prev.evidence = sorted(set(prev.evidence) | set(it.evidence))
            if it.change == "modify":
                prev.change = "modify"
            continue
        out[path] = it.model_copy(update={"path": path, "verified": True, "missing_symbols": missing})
    return list(out.values())


# --------------------------------------------------------------------------------- sequencing


def topo_order(tasks: list[Task]) -> tuple[list[str], list[list[str]]]:
    """(stable topological order, cycles). Tasks in a cycle are appended in id order."""
    ids = [t.id for t in tasks]
    known = set(ids)
    deps = {t.id: [d for d in t.depends_on if d in known and d != t.id] for t in tasks}
    indeg = {i: len(deps[i]) for i in ids}
    users: dict[str, list[str]] = defaultdict(list)
    for i, ds in deps.items():
        for d in ds:
            users[d].append(i)
    ready = [i for i in ids if indeg[i] == 0]
    order: list[str] = []
    while ready:
        i = ready.pop(0)
        order.append(i)
        for u in users[i]:
            indeg[u] -= 1
            if indeg[u] == 0:
                ready.append(u)
                ready.sort(key=ids.index)
    rest = [i for i in ids if i not in order]
    cycles: list[list[str]] = []
    if rest:
        cycles.append(rest)
        order += rest
    return order, cycles


# ------------------------------------------------------------------------------------- review


def review_plan(
    requirements: list[Requirement],
    affected: list[AffectedFile],
    plan: Plan,
    idx: SnapshotIndex,
) -> Review:
    """Check the plan and annotate it in place: canonical paths, `verified`, `missing_symbols`,
    the computed sequence and total effort."""
    issues: list[ReviewIssue] = []
    req_ids = {r.id for r in requirements}
    task_ids = {t.id for t in plan.tasks}
    files_total = files_ok = syms_total = syms_ok = 0
    touched: set[str] = set()
    created: set[str] = set()

    for t in plan.tasks:
        for c in t.changes:
            if c.action == "create":
                c.path = normalise_path(c.path)
                if c.path in idx.paths:
                    c.action = "modify"  # the model meant an existing file
                    issues.append(
                        ReviewIssue(
                            kind="file_exists",
                            severity="info",
                            message=f"{t.id}: `{c.path}` already exists; treated as a modification",
                            ref=c.path,
                        )
                    )
                else:
                    c.verified = True
                    created.add(c.path)
                    continue
            files_total += 1
            path = idx.resolve(c.path)
            if path is None:
                c.verified = False
                issues.append(
                    ReviewIssue(
                        kind="unknown_file",
                        severity="error",
                        message=f"{t.id}: `{c.path}` is not in the repository",
                        ref=c.path,
                    )
                )
                syms_total += len(c.symbols)
                c.missing_symbols = list(c.symbols)
                continue
            files_ok += 1
            c.path, c.verified = path, True
            touched.add(path)
            c.missing_symbols = [s for s in c.symbols if not idx.has_symbol(path, s)]
            for s in c.new_symbols:
                if idx.has_symbol(path, s):
                    issues.append(
                        ReviewIssue(
                            kind="symbol_exists",
                            severity="info",
                            message=f"{t.id}: `{s}` is listed as new but already exists in `{path}`",
                            ref=f"{path}:{s}",
                        )
                    )
            syms_total += len(c.symbols)
            syms_ok += len(c.symbols) - len(c.missing_symbols)
            for s in c.missing_symbols:
                issues.append(
                    ReviewIssue(
                        kind="unknown_symbol",
                        severity="error",
                        message=f"{t.id}: `{s}` was not found in `{path}`",
                        ref=f"{path}:{s}",
                    )
                )
        if not t.changes and t.kind not in ("docs",):
            issues.append(
                ReviewIssue(
                    kind="no_changes", severity="warning", message=f"{t.id} lists no file changes", ref=t.id
                )
            )
        unknown_reqs = [r for r in t.requirement_ids if r not in req_ids]
        if unknown_reqs:
            issues.append(
                ReviewIssue(
                    kind="unknown_requirement",
                    severity="warning",
                    message=f"{t.id} refers to unknown requirements {', '.join(unknown_reqs)}",
                    ref=t.id,
                )
            )
            t.requirement_ids = [r for r in t.requirement_ids if r in req_ids]
        bad_deps = [d for d in t.depends_on if d not in task_ids or d == t.id]
        if bad_deps:
            issues.append(
                ReviewIssue(
                    kind="unknown_dependency",
                    severity="warning",
                    message=f"{t.id} depends on unknown tasks {', '.join(bad_deps)}",
                    ref=t.id,
                )
            )
            t.depends_on = [d for d in t.depends_on if d in task_ids and d != t.id]

    covered = {r for t in plan.tasks for r in t.requirement_ids}
    for r in requirements:
        if r.id not in covered:
            issues.append(
                ReviewIssue(
                    kind="uncovered_requirement",
                    severity="error" if r.priority == "must" else "warning",
                    message=f"no task implements {r.id}: {r.text[:120]}",
                    ref=r.id,
                )
            )

    order, cycles = topo_order(plan.tasks)
    for cyc in cycles:
        issues.append(
            ReviewIssue(
                kind="dependency_cycle",
                severity="error",
                message=f"tasks depend on each other in a cycle: {' → '.join(cyc)}",
                ref=",".join(cyc),
            )
        )
    plan.sequence = order
    plan.total_hours = round(sum(t.estimate_hours for t in plan.tasks), 1)

    has_tests = any(t.kind == "test" for t in plan.tasks) or any(
        is_test_path(c.path) for t in plan.tasks for c in t.changes
    )
    if plan.tasks and not has_tests:
        issues.append(
            ReviewIssue(kind="no_tests", severity="warning", message="the plan adds or changes no tests")
        )
    for a in affected:
        if a.change == "modify" and a.path not in touched:
            issues.append(
                ReviewIssue(
                    kind="unused_mapping",
                    severity="info",
                    message=f"`{a.path}` was mapped as affected but no task changes it",
                    ref=a.path,
                )
            )

    refs_total = files_total + syms_total
    refs_ok = files_ok + syms_ok
    stats = {
        "tasks": len(plan.tasks),
        "requirements": len(requirements),
        "requirements_covered": sum(1 for r in requirements if r.id in covered),
        "files_referenced": files_total,
        "files_verified": files_ok,
        "files_created": len(created),
        "symbols_referenced": syms_total,
        "symbols_verified": syms_ok,
        # existing files and symbols the plan names that really exist (1.0 = no hallucinated refs)
        "symbol_existence_rate": round(refs_ok / refs_total, 3) if refs_total else None,
        "errors": sum(1 for i in issues if i.severity == "error"),
        "warnings": sum(1 for i in issues if i.severity == "warning"),
    }
    return Review(passed=stats["errors"] == 0, issues=issues, stats=stats)


def feedback(review: Review, limit: int = 12) -> str:
    """The reviewer's errors and warnings, as a list the planner can act on."""
    lines = [f"- {i.message}" for i in review.issues if i.severity in ("error", "warning")][:limit]
    return "\n".join(lines)


def affected_outline(paths: list[str], session: Session, snapshot_id: int, max_symbols: int = 25) -> str:
    """Real symbols of the affected files, so the planner names things that exist."""
    if not paths:
        return "(none)"
    rows = session.execute(
        select(File.path, Symbol.kind, Symbol.qualified_name, Symbol.signature, Symbol.start_line)
        .join(File, File.id == Symbol.file_id)
        .where(Symbol.snapshot_id == snapshot_id, File.path.in_(paths))
        .order_by(File.path, Symbol.start_line)
    ).all()
    by_path: dict[str, list[str]] = defaultdict(list)
    for path, kind, qn, sig, _line in rows:
        by_path[path].append(f"  {kind} {qn}" + (f" — {sig.strip()[:100]}" if sig else ""))
    out = []
    for p in paths:
        syms = by_path.get(p, [])
        extra = f"\n  … {len(syms) - max_symbols} more" if len(syms) > max_symbols else ""
        out.append(f"{p}\n" + ("\n".join(syms[:max_symbols]) or "  (no indexed symbols)") + extra)
    return "\n".join(out)


def stats_line(stats: dict[str, Any]) -> str:
    rate = stats.get("symbol_existence_rate")
    return (
        f"{stats.get('requirements_covered')}/{stats.get('requirements')} requirements covered, "
        f"{stats.get('files_verified')}/{stats.get('files_referenced')} files and "
        f"{stats.get('symbols_verified')}/{stats.get('symbols_referenced')} symbols exist"
        + (f" (rate {rate})" if rate is not None else "")
    )
