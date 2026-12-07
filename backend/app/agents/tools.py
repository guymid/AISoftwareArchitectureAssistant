"""Agent tools over one indexed snapshot.

Design rules, enforced here rather than trusted to the model:

* **Typed arguments.** Every tool has a Pydantic schema; it is the JSON schema the model sees and
  the validator its arguments go through. Invalid arguments come back as an error message the
  model can correct, not an exception.
* **No filesystem access to the checkout.** File contents, symbols and the dependency graph are
  read from the knowledge store, so there is no path to traverse: a path is only ever a lookup key
  into `files.path` of this snapshot. The one exception is `git_history`, which runs `git log`
  with hooks, external diff, textconv and fsmonitor disabled.
* **Bounded work and output.** Regexes run with a timeout (the `regex` module), SQL with a
  progress-handler deadline, and every result is capped before it enters the context.
* **Evidence.** Everything a claim could rest on is registered as numbered evidence `[n]`.
* **Tracing.** Each call is a LangSmith `tool` run (a no-op when tracing is off).
"""

from __future__ import annotations

import difflib
import fnmatch
import posixpath
import time
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import regex
from langsmith import traceable
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import or_, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.agents import sqlro
from app.agents.evidence import EvidenceStore
from app.core.config import get_settings
from app.core.db import session_scope
from app.core.gitsafe import GitError, run_git
from app.ingestion.source import checkout_path
from app.models import Edge, File, Package, Symbol
from app.rag.retrieval import retrieve
from app.rag.store import Filters

# ------------------------------------------------------------------------------------ schemas


class SearchCodeArgs(BaseModel):
    """Semantic search over the indexed code, docs and config. Returns the best-matching chunks
    with their file and line range. Start here for "how / where / why" questions."""

    query: str = Field(min_length=2, max_length=500, description="natural-language or identifier query")
    path_prefix: str | None = Field(
        None, description="only files under this directory, e.g. 'backend/app/rag/'"
    )
    language: str | None = Field(None, description="e.g. python, typescript")
    include_tests: bool = True
    k: int = Field(6, ge=1, le=10, description="number of chunks")


class GrepArgs(BaseModel):
    """Exact text (or regex) search across all indexed files. Use it to find every occurrence of an
    identifier, string, setting name or route. Returns matching lines with line numbers."""

    pattern: str = Field(min_length=1, max_length=200)
    path_glob: str | None = Field(None, description="e.g. 'backend/**/*.py' or a directory 'app/'")
    is_regex: bool = Field(False, description="treat pattern as a regular expression")
    case_sensitive: bool = False
    max_matches: int = Field(40, ge=1, le=100)


class ReadFileArgs(BaseModel):
    """Read a line range of one file (max 250 lines per call). Use after search/grep to see the
    full code around a hit."""

    path: str = Field(min_length=1, max_length=500, description="repository-relative path")
    start_line: int = Field(1, ge=1)
    end_line: int | None = Field(None, ge=1, description="inclusive; default start_line + 199")


class ListDirectoryArgs(BaseModel):
    """List the files and folders under a directory of the repository, as a tree."""

    path: str = Field("", max_length=500, description="directory; '' for the repository root")
    depth: int = Field(2, ge=1, le=4)


class InspectSymbolArgs(BaseModel):
    """Look up a class, function or method by name: kind, signature, docstring, location, parent,
    members, base classes, calls, and its source code."""

    name: str = Field(
        min_length=1, max_length=300, description="'retrieve', 'Settings' or 'Settings.database_url'"
    )


class FindReferencesArgs(BaseModel):
    """Find where a symbol is used: callers and subclasses from the code graph, modules importing
    its file, plus textual occurrences elsewhere."""

    symbol: str = Field(min_length=1, max_length=300)
    max_results: int = Field(20, ge=1, le=50)


class FollowDependenciesArgs(BaseModel):
    """Traverse the dependency graph from a file, symbol or package: what it imports/calls/
    inherits/depends on (direction 'out') or what depends on it (direction 'in')."""

    node: str = Field(min_length=1, max_length=500, description="file path, symbol name or package name")
    direction: Literal["out", "in"] = "out"
    depth: int = Field(1, ge=1, le=3)
    edge_types: list[Literal["imports", "calls", "inherits", "depends_on"]] = Field(default_factory=list)


class GetDocsArgs(BaseModel):
    """Search documentation only (README, docs/, ADRs, markdown). Use for design intent, setup and
    decisions rather than code."""

    topic: str = Field(min_length=2, max_length=500)
    k: int = Field(5, ge=1, le=10)


class GitHistoryArgs(BaseModel):
    """Recent commits (whole repository or one path): hash, date, author, subject, files changed."""

    path: str | None = Field(None, max_length=500)
    limit: int = Field(10, ge=1, le=30)


class SqlQueryArgs(BaseModel):
    """Read-only SQL (SQLite dialect) over the code index, for counts and aggregations, e.g. which
    modules have the most classes. Only SELECT over these views is allowed.
    """

    sql: str = Field(min_length=1, max_length=4000)


SqlQueryArgs.__doc__ = (SqlQueryArgs.__doc__ or "") + "\n" + sqlro.SCHEMA_DOC


# ------------------------------------------------------------------------------------ context


@dataclass
class ToolContext:
    snapshot_id: int
    evidence: EvidenceStore = field(default_factory=EvidenceStore)
    max_output_chars: int = 6_000

    def blocks(self, items: list[tuple[Any, bool]], max_each: int = 2_500) -> str:
        out = []
        for ev, new in items:
            out.append(ev.block(max_each) if new else f"{ev.label} (already shown above)")
        return "\n\n".join(out)


@dataclass
class ToolSpec:
    name: str
    args: type[BaseModel]
    fn: Callable[[Session, ToolContext, Any], str]

    def openai_schema(self) -> dict[str, Any]:
        schema = self.args.model_json_schema()
        schema.pop("title", None)
        schema.pop("description", None)
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": " ".join((self.args.__doc__ or "").split()),
                "parameters": schema,
            },
        }


# ---------------------------------------------------------------------------------- helpers


def _resolve_file(session: Session, sid: int, path: str) -> tuple[File | None, list[str]]:
    """Exact path, else a unique suffix match; otherwise (None, suggestions)."""
    p = path.strip().replace("\\", "/").lstrip("./")
    f = session.scalar(select(File).where(File.snapshot_id == sid, File.path == p))
    if f is not None:
        return f, []
    cands = session.scalars(select(File).where(File.snapshot_id == sid, File.path.like(f"%{p}"))).all()
    cands = [c for c in cands if c.path == p or c.path.endswith("/" + p)]
    if len(cands) == 1:
        return cands[0], []
    all_paths = session.scalars(select(File.path).where(File.snapshot_id == sid)).all()
    if cands:
        return None, sorted(c.path for c in cands)[:8]
    base = posixpath.basename(p)
    sugg = [x for x in all_paths if posixpath.basename(x) == base][:5]
    sugg += [x for x in difflib.get_close_matches(p, all_paths, n=5, cutoff=0.5) if x not in sugg]
    return None, sugg[:8]


def _find_symbols(session: Session, sid: int, name: str, limit: int = 5) -> list[tuple[Symbol, str]]:
    n = name.strip().removesuffix("()")
    rows = session.execute(
        select(Symbol, File.path)
        .join(File, File.id == Symbol.file_id)
        .where(
            Symbol.snapshot_id == sid,
            or_(Symbol.name == n, Symbol.qualified_name == n, Symbol.qualified_name.like(f"%.{n}")),
        )
        .order_by(Symbol.qualified_name)
        .limit(limit * 4)
    ).all()
    # exact qualified matches first, then classes/functions before methods
    rank = {"class": 0, "interface": 0, "struct": 0, "function": 1, "method": 2}
    rows = sorted(rows, key=lambda r: (r[0].qualified_name != n, rank.get(r[0].kind, 3), r[1]))
    return [(r[0], r[1]) for r in rows[:limit]]


def _lines(content: str, start: int, end: int, numbered: bool = True) -> str:
    lines = content.splitlines()
    sel = lines[start - 1 : end]
    if not numbered:
        return "\n".join(sel)
    width = len(str(end))
    return "\n".join(f"{i:>{width}} | {line}" for i, line in enumerate(sel, start=start))


def _glob_ok(path: str, glob: str | None) -> bool:
    if not glob:
        return True
    g = glob.strip().replace("\\", "/").lstrip("./")
    if not any(ch in g for ch in "*?["):
        return path == g or path.startswith(g.rstrip("/") + "/")
    return fnmatch.fnmatch(path, g) or fnmatch.fnmatch(path, g.replace("**/", ""))


# -------------------------------------------------------------------------------------- tools


def search_code(session: Session, ctx: ToolContext, a: SearchCodeArgs) -> str:
    filters = Filters(
        languages=(a.language,) if a.language else (),
        path_prefix=a.path_prefix or None,
        include_tests=a.include_tests,
    )
    res = retrieve(session, ctx.snapshot_id, a.query, top_k=a.k, filters=filters)
    if not res.chunks:
        return "no results"
    items = [
        ctx.evidence.add(
            "search_code",
            c.header,
            c.content,
            path=c.path,
            start_line=c.start_line,
            end_line=c.end_line,
            symbol=c.symbol,
            language=c.language,
        )
        for c in res.chunks
    ]
    return ctx.blocks(items, max_each=max(600, ctx.max_output_chars // a.k))


def get_docs(session: Session, ctx: ToolContext, a: GetDocsArgs) -> str:
    res = retrieve(session, ctx.snapshot_id, a.topic, top_k=a.k, filters=Filters(chunk_types=("doc",)))
    if not res.chunks:
        return "no documentation found"
    items = [
        ctx.evidence.add(
            "get_docs", c.header, c.content, path=c.path, start_line=c.start_line, end_line=c.end_line
        )
        for c in res.chunks
    ]
    return ctx.blocks(items, max_each=max(600, ctx.max_output_chars // a.k))


def grep(session: Session, ctx: ToolContext, a: GrepArgs) -> str:
    flags = 0 if a.case_sensitive else regex.IGNORECASE
    try:
        pat = regex.compile(a.pattern if a.is_regex else regex.escape(a.pattern), flags)
    except regex.error as e:
        return f"error: invalid regex: {e}"
    deadline = time.perf_counter() + 3.0
    files = session.execute(
        select(File.path, File.content, File.language)
        .where(File.snapshot_id == ctx.snapshot_id)
        .order_by(File.path)
    ).all()
    hits: dict[str, list[tuple[int, str]]] = defaultdict(list)
    langs: dict[str, str | None] = {}
    total = 0
    timed_out = False
    for path, content, lang in files:
        if not _glob_ok(path, a.path_glob):
            continue
        for i, line in enumerate(content.splitlines(), start=1):
            try:
                found = pat.search(line[:2_000], timeout=0.2)
            except TimeoutError:
                return "error: regex too slow (catastrophic backtracking?); simplify the pattern"
            if found:
                total += 1
                if total <= a.max_matches:
                    hits[path].append((i, line.strip()[:200]))
                    langs[path] = lang
        if time.perf_counter() > deadline:
            timed_out = True
            break
    if not hits:
        return "no matches" + (" (search stopped early: time limit)" if timed_out else "")
    items = []
    for path, matches in hits.items():
        body = "\n".join(f"{n}: {text}" for n, text in matches)
        items.append(
            ctx.evidence.add(
                "grep",
                f"grep '{a.pattern}' in {path}",
                body,
                path=path,
                start_line=matches[0][0],
                end_line=matches[-1][0],
                language=langs.get(path),
            )
        )
    head = f"{total} matching line(s) in {len(hits)} file(s)"
    if total > a.max_matches:
        head += f"; showing the first {a.max_matches}"
    if timed_out:
        head += "; search stopped early (time limit)"
    return head + "\n\n" + ctx.blocks(items, max_each=1_500)


def read_file(session: Session, ctx: ToolContext, a: ReadFileArgs) -> str:
    f, sugg = _resolve_file(session, ctx.snapshot_id, a.path)
    if f is None:
        hint = ("; did you mean: " + ", ".join(sugg)) if sugg else ""
        return f"error: no indexed file '{a.path}'{hint}"
    total = f.line_count or len(f.content.splitlines())
    start = min(a.start_line, max(total, 1))
    end = min(a.end_line or start + 199, start + 249, total)
    body = _lines(f.content, start, end)
    if len(body) > ctx.max_output_chars:
        body = body[: ctx.max_output_chars] + "\n… (truncated; read a smaller range)"
    ev, new = ctx.evidence.add(
        "read_file",
        f"{f.path}:{start}-{end}",
        body,
        path=f.path,
        start_line=start,
        end_line=end,
        language=f.language,
    )
    more = f"\n(file has {total} lines)" if end < total or start > 1 else ""
    return ctx.blocks([(ev, new)], max_each=ctx.max_output_chars) + more


def list_directory(session: Session, ctx: ToolContext, a: ListDirectoryArgs) -> str:
    prefix = a.path.strip().replace("\\", "/").strip("./").strip("/")
    paths = session.scalars(select(File.path).where(File.snapshot_id == ctx.snapshot_id)).all()
    under = [p for p in paths if not prefix or p.startswith(prefix + "/")]
    if not under:
        return f"error: no indexed files under '{a.path}'"
    tree: dict[str, int] = defaultdict(int)  # entry -> files below it
    for p in under:
        rel = p[len(prefix) + 1 :] if prefix else p
        parts = rel.split("/")
        for d in range(1, min(len(parts), a.depth) + 1):
            entry = "/".join(parts[:d]) + ("/" if d < len(parts) else "")
            tree[entry] += 1
    lines = []
    for entry in sorted(tree)[:250]:
        depth = entry.rstrip("/").count("/")
        name = entry.rstrip("/").split("/")[-1] + ("/" if entry.endswith("/") else "")
        suffix = f"  ({tree[entry]} files)" if entry.endswith("/") else ""
        lines.append("  " * depth + name + suffix)
    if len(tree) > 250:
        lines.append(f"… {len(tree) - 250} more entries")
    body = "\n".join(lines)
    ev, new = ctx.evidence.add("list_directory", f"tree of {prefix or '.'}", body, path=prefix or ".")
    return ctx.blocks([(ev, new)], max_each=ctx.max_output_chars)


def inspect_symbol(session: Session, ctx: ToolContext, a: InspectSymbolArgs) -> str:
    found = _find_symbols(session, ctx.snapshot_id, a.name)
    if not found:
        return f"error: no symbol named '{a.name}'; try search_code or grep"
    items = []
    for sym, path in found:
        parent = session.get(Symbol, sym.parent_id) if sym.parent_id else None
        children = session.execute(
            select(Symbol.kind, Symbol.name).where(Symbol.parent_id == sym.id).order_by(Symbol.start_line)
        ).all()
        content = session.scalar(select(File.content).where(File.id == sym.file_id)) or ""
        info = [
            f"{sym.kind} {sym.qualified_name}  ({path}:{sym.start_line}-{sym.end_line})",
            f"signature: {sym.signature}" if sym.signature else "",
            f"parent: {parent.kind} {parent.qualified_name}" if parent else "",
            f"bases: {', '.join(sym.bases)}" if sym.bases else "",
            f"members: {', '.join(f'{n} ({k})' for k, n in children[:40])}" if children else "",
            f"calls: {', '.join(sym.calls[:25])}" if sym.calls else "",
            f"docstring: {sym.docstring[:600]}" if sym.docstring else "",
            "source:",
            _lines(content, sym.start_line, min(sym.end_line, sym.start_line + 79)),
        ]
        if sym.end_line > sym.start_line + 79:
            info.append(f"… ({sym.end_line - sym.start_line - 79} more lines; use read_file)")
        items.append(
            ctx.evidence.add(
                "inspect_symbol",
                f"{sym.kind} {sym.qualified_name}",
                "\n".join(x for x in info if x),
                path=path,
                start_line=sym.start_line,
                end_line=sym.end_line,
                symbol=sym.qualified_name,
            )
        )
    return ctx.blocks(items, max_each=max(1_200, ctx.max_output_chars // len(items)))


def find_references(session: Session, ctx: ToolContext, a: FindReferencesArgs) -> str:
    targets = _find_symbols(session, ctx.snapshot_id, a.symbol, limit=3)
    if not targets:
        return f"error: no symbol named '{a.symbol}'; try grep for textual uses"
    sid = ctx.snapshot_id
    ids = [t.id for t, _ in targets]
    file_ids = {t.file_id for t, _ in targets}
    name = targets[0][0].name
    word = regex.compile(rf"\b{regex.escape(name)}\b")
    files = {f.id: f for f in session.scalars(select(File).where(File.snapshot_id == sid))}
    items: list[tuple[Any, bool]] = []
    seen: set[tuple[str, int]] = set()

    def snippet(f: File, lo: int, hi: int, kind: str, label: str) -> None:
        lines = f.content.splitlines()
        hit = next((i for i in range(lo, min(hi, len(lines)) + 1) if word.search(lines[i - 1])), lo)
        if (f.path, hit) in seen or len(items) >= a.max_results:
            return
        seen.add((f.path, hit))
        s, e = max(1, hit - 2), min(len(lines), hit + 2)
        items.append(
            ctx.evidence.add(
                "find_references",
                f"{kind}: {label}",
                _lines(f.content, s, e),
                path=f.path,
                start_line=s,
                end_line=e,
                language=f.language,
            )
        )

    # 1. graph: callers / subclasses
    edges = session.execute(
        select(Edge.edge_type, Edge.src_id).where(
            Edge.snapshot_id == sid,
            Edge.dst_type == "symbol",
            Edge.dst_id.in_(ids),
            Edge.src_type == "symbol",
        )
    ).all()
    for etype, src_id in edges:
        src = session.get(Symbol, src_id)
        if src is not None and src.file_id in files:
            snippet(files[src.file_id], src.start_line, src.end_line, etype, src.qualified_name)
    # 2. graph: modules importing the defining file
    importers = session.scalars(
        select(Edge.src_id).where(
            Edge.snapshot_id == sid,
            Edge.edge_type == "imports",
            Edge.dst_type == "file",
            Edge.dst_id.in_(file_ids),
            Edge.src_type == "file",
        )
    ).all()
    for fid in importers:
        f = files.get(fid)
        if f is not None and word.search(f.content):
            snippet(f, 1, f.line_count, "imports", f.path)
    # 3. text: other occurrences (graph resolution is conservative)
    defs = {(p, t.start_line) for t, p in targets}
    for f in files.values():
        if len(items) >= a.max_results:
            break
        for i, line in enumerate(f.content.splitlines(), start=1):
            if word.search(line) and (f.path, i) not in defs:
                snippet(f, i, i, "text", f"{f.path}:{i}")
                if len(items) >= a.max_results:
                    break
    if not items:
        return f"no references to '{a.symbol}' found"
    defined = "; ".join(f"{t.qualified_name} at {p}:{t.start_line}" for t, p in targets)
    return f"defined: {defined}\n{len(items)} reference(s)\n\n" + ctx.blocks(items, max_each=600)


def follow_dependencies(session: Session, ctx: ToolContext, a: FollowDependenciesArgs) -> str:
    sid = ctx.snapshot_id
    f, _ = _resolve_file(session, sid, a.node)
    start: tuple[str, int] | None = ("file", f.id) if f else None
    if start is None:
        syms = _find_symbols(session, sid, a.node, limit=1)
        if syms:
            start = ("symbol", syms[0][0].id)
    if start is None:
        pkg = session.scalar(select(Package.id).where(Package.snapshot_id == sid, Package.name == a.node))
        if pkg is not None:
            start = ("package", pkg)
    if start is None:
        return f"error: '{a.node}' is not a known file, symbol or package"

    paths = dict(session.execute(select(File.id, File.path).where(File.snapshot_id == sid)).all())
    sym_names: dict[int, str] = {}
    pkg_names: dict[int, str] = {}

    def label(kind: str, i: int) -> str:
        if kind == "file":
            return paths.get(i, f"file#{i}")
        if kind == "symbol":
            if i not in sym_names:
                srow = session.execute(
                    select(Symbol.qualified_name, Symbol.file_id).where(Symbol.id == i)
                ).first()
                sym_names[i] = f"{srow[0]} ({paths.get(srow[1], '?')})" if srow else f"symbol#{i}"
            return sym_names[i]
        if i not in pkg_names:
            prow = session.execute(select(Package.name, Package.ecosystem).where(Package.id == i)).first()
            pkg_names[i] = f"{prow[0]} [{prow[1]}]" if prow else f"package#{i}"
        return pkg_names[i]

    lines = [f"{label(*start)} — {'depends on' if a.direction == 'out' else 'depended on by'}:"]
    queue: deque[tuple[tuple[str, int], int]] = deque([(start, 0)])
    visited = {start}
    n_edges = 0
    while queue and n_edges < 150:
        (kind, node_id), d = queue.popleft()
        if d >= a.depth:
            continue
        if a.direction == "out":
            q = select(Edge.edge_type, Edge.dst_type, Edge.dst_id).where(
                Edge.snapshot_id == sid, Edge.src_type == kind, Edge.src_id == node_id
            )
        else:
            q = select(Edge.edge_type, Edge.src_type, Edge.src_id).where(
                Edge.snapshot_id == sid, Edge.dst_type == kind, Edge.dst_id == node_id
            )
        if a.edge_types:
            q = q.where(Edge.edge_type.in_(a.edge_types))
        for etype, nkind, nid in session.execute(q.order_by(Edge.edge_type).distinct()).all():
            n_edges += 1
            arrow = "→" if a.direction == "out" else "←"
            lines.append("  " * (d + 1) + f"{etype} {arrow} {label(nkind, nid)}")
            if (nkind, nid) not in visited and nkind != "package":
                visited.add((nkind, nid))
                queue.append(((nkind, nid), d + 1))
            if n_edges >= 150:
                lines.append("… (truncated at 150 edges)")
                break
    if len(lines) == 1:
        lines.append("  (no edges)")
    ev, new = ctx.evidence.add(
        "follow_dependencies",
        f"{a.direction} dependencies of {a.node} (depth {a.depth})",
        "\n".join(lines),
        path=f.path if f else None,
    )
    return ctx.blocks([(ev, new)], max_each=ctx.max_output_chars)


def git_history(session: Session, ctx: ToolContext, a: GitHistoryArgs) -> str:
    path, sha = checkout_path(session, ctx.snapshot_id)
    if path is None:
        return "no git history available for this repository"
    args = [
        "log",
        "--no-ext-diff",
        "--no-textconv",
        "--no-color",
        f"-n{a.limit}",
        "--date=short",
        "--format=%h %ad %an: %s",
        "--name-only",
    ]
    if sha:
        args.append(sha)
    rel = None
    if a.path:
        rel = a.path.strip().replace("\\", "/").lstrip("./")
        if ".." in rel.split("/"):
            return "error: invalid path"
        args += ["--", rel]
    try:
        body = run_git(path, args).strip() or "(no commits)"
    except GitError as e:
        return f"error: git log failed: {e}"
    if len(body) > ctx.max_output_chars:
        body = body[: ctx.max_output_chars] + "\n…"
    if body.count("\n") < 2 and not rel:
        body += "\n(note: shallow clones keep only the latest commit)"
    ev, new = ctx.evidence.add("git_history", f"git log {rel or ''}".strip(), body, path=rel)
    return ctx.blocks([(ev, new)], max_each=ctx.max_output_chars)


def sql_query(session: Session, ctx: ToolContext, a: SqlQueryArgs) -> str:
    s = get_settings()
    db_path = make_url(s.database_url).database
    if not db_path:
        return "error: sql_query needs a file-backed database"
    try:
        res = sqlro.run_readonly(
            Path(db_path), ctx.snapshot_id, a.sql, timeout_ms=s.sql_timeout_ms, max_rows=s.sql_max_rows
        )
    except sqlro.SQLError as e:
        return f"error: {e}"
    ev, new = ctx.evidence.add("sql_query", a.sql, f"SQL: {a.sql}\n\n{res.render()}")
    return ctx.blocks([(ev, new)], max_each=ctx.max_output_chars)


TOOLS: dict[str, ToolSpec] = {
    t.name: t
    for t in [
        ToolSpec("search_code", SearchCodeArgs, search_code),
        ToolSpec("grep", GrepArgs, grep),
        ToolSpec("read_file", ReadFileArgs, read_file),
        ToolSpec("list_directory", ListDirectoryArgs, list_directory),
        ToolSpec("inspect_symbol", InspectSymbolArgs, inspect_symbol),
        ToolSpec("find_references", FindReferencesArgs, find_references),
        ToolSpec("follow_dependencies", FollowDependenciesArgs, follow_dependencies),
        ToolSpec("get_docs", GetDocsArgs, get_docs),
        ToolSpec("git_history", GitHistoryArgs, git_history),
        ToolSpec("sql_query", SqlQueryArgs, sql_query),
    ]
}


def openai_tools(names: list[str] | None = None) -> list[dict[str, Any]]:
    return [TOOLS[n].openai_schema() for n in (names or list(TOOLS))]


@dataclass
class ToolOutcome:
    name: str
    args: dict[str, Any]
    output: str
    ok: bool
    new_evidence: list[int]
    elapsed_ms: float


def run_tool(ctx: ToolContext, name: str, args: dict[str, Any]) -> ToolOutcome:
    """Validate, execute and cap one tool call. Never raises for model mistakes."""
    t = time.perf_counter()
    before = len(ctx.evidence)
    spec = TOOLS.get(name)
    if spec is None:
        out, ok = f"error: unknown tool '{name}'. Available: {', '.join(TOOLS)}", False
    else:
        try:
            parsed = spec.args.model_validate(args or {})
        except ValidationError as e:
            errs = "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()[:5])
            out, ok = f"error: invalid arguments for {name}: {errs}", False
        else:
            out = _traced(name, spec, ctx, parsed)
            ok = not out.startswith("error:")
    if len(out) > ctx.max_output_chars + 500:
        out = out[: ctx.max_output_chars] + "\n… (output truncated)"
    new = [e.id for e in ctx.evidence.items[before:]]
    return ToolOutcome(name, args or {}, out, ok, new, (time.perf_counter() - t) * 1000)


def _traced(name: str, spec: ToolSpec, ctx: ToolContext, parsed: BaseModel) -> str:
    @traceable(run_type="tool", name=name)
    def call(args: dict[str, Any]) -> str:
        with session_scope() as session:
            try:
                return spec.fn(session, ctx, parsed)
            except Exception as e:  # noqa: BLE001 - a tool bug must not kill the agent run
                return f"error: {name} failed: {type(e).__name__}: {str(e)[:300]}"

    return call(parsed.model_dump())
