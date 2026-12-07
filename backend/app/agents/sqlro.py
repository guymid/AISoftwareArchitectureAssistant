"""Read-only SQL over one snapshot, for the agent's `sql_query` tool.

Layers of defence, each sufficient on its own for the common cases:

1. A fresh in-memory connection ATTACHes the knowledge DB with `mode=ro`, so the file cannot be
   written through this connection at all.
2. The model only sees TEMP views pinned to one snapshot (`files`, `symbols`, `edges`,
   `packages`), without file contents, embeddings or other repositories' rows.
3. An authorizer allows SELECT, reads *through those views*, functions (except
   `load_extension`) and recursive CTEs; everything else (ATTACH, PRAGMA, writes, direct reads of
   `src.*`) is denied. `PRAGMA query_only` is set after the views exist.
4. A progress handler aborts queries that run longer than `sql_timeout_ms`; results are capped.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

VIEWS: dict[str, str] = {
    "files": "SELECT id, path, language, kind, is_test, line_count, size "
    "FROM src.files WHERE snapshot_id = {sid}",
    "symbols": "SELECT s.id, s.file_id, f.path, s.parent_id, s.kind, s.name, s.qualified_name, "
    "s.signature, s.start_line, s.end_line FROM src.symbols s JOIN src.files f ON f.id = s.file_id "
    "WHERE s.snapshot_id = {sid}",
    "edges": "SELECT edge_type, src_type, src_id, dst_type, dst_id FROM src.edges WHERE snapshot_id = {sid}",
    "packages": "SELECT id, ecosystem, name, version, scope, manifest_path FROM src.packages "
    "WHERE snapshot_id = {sid}",
}

SCHEMA_DOC = """Views (one repository snapshot, read-only):
- files(id, path, language, kind ['code'|'doc'|'config'|'other'], is_test, line_count, size)
- symbols(id, file_id, path, parent_id, kind ['class'|'function'|'method'|'interface'|...], name,
  qualified_name, signature, start_line, end_line)
- edges(edge_type ['imports'|'calls'|'inherits'|'depends_on'], src_type ['file'|'symbol'], src_id,
  dst_type ['file'|'symbol'|'package'], dst_id)
- packages(id, ecosystem, name, version, scope, manifest_path)"""

_DENIED_FUNCTIONS = {"load_extension"}
_BASE_TABLES = {"files", "symbols", "edges", "packages"}


class SQLError(ValueError):
    pass


@dataclass
class SQLResult:
    columns: list[str]
    rows: list[tuple]
    truncated: bool
    elapsed_ms: float

    def render(self, max_cell: int = 120) -> str:
        if not self.columns:
            return "(no columns)"

        def cell(v: object) -> str:
            s = "NULL" if v is None else str(v).replace("\n", " ").replace("|", "\\|")
            return s if len(s) <= max_cell else s[: max_cell - 1] + "…"

        out = ["| " + " | ".join(self.columns) + " |", "|" + "---|" * len(self.columns)]
        out += ["| " + " | ".join(cell(v) for v in r) + " |" for r in self.rows]
        tail = f"{len(self.rows)} row(s)" + (" (truncated)" if self.truncated else "")
        return "\n".join(out) + f"\n{tail}"


def _uri(db_path: Path) -> str:
    p = db_path.resolve().as_posix()
    if not p.startswith("/"):
        p = "/" + p  # Windows drive path: file:///C:/...
    return "file://" + quote(p, safe="/:") + "?mode=ro"


def run_readonly(db_path: Path, snapshot_id: int, sql: str, *, timeout_ms: int, max_rows: int) -> SQLResult:
    sql = sql.strip().rstrip(";").strip()
    if not sql:
        raise SQLError("empty query")
    if len(sql) > 4000:
        raise SQLError("query too long")
    con = sqlite3.connect("file::memory:", uri=True, check_same_thread=False)
    try:
        con.execute("ATTACH DATABASE ? AS src", (_uri(db_path),))
        for name, body in VIEWS.items():
            con.execute(f"CREATE TEMP VIEW {name} AS {body.format(sid=int(snapshot_id))}")
        con.execute("PRAGMA query_only = 1")

        def authorizer(action: int, a1: str | None, a2: str | None, db: str | None, src: str | None) -> int:
            if action == sqlite3.SQLITE_SELECT or action == sqlite3.SQLITE_RECURSIVE:
                return sqlite3.SQLITE_OK
            if action == sqlite3.SQLITE_READ:
                if db == "temp" and a1 in VIEWS:
                    return sqlite3.SQLITE_OK
                if db == "src" and src in VIEWS:  # underlying table read on behalf of a view
                    return sqlite3.SQLITE_OK
                if db == "src" and a2 == "" and a1 in _BASE_TABLES:
                    return sqlite3.SQLITE_OK  # join bookkeeping: table touched, no column read
                if db is None:
                    return sqlite3.SQLITE_OK  # a CTE or subquery name, not a stored table
                return sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_FUNCTION:
                return sqlite3.SQLITE_DENY if (a2 or "").lower() in _DENIED_FUNCTIONS else sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY

        con.set_authorizer(authorizer)
        deadline = time.perf_counter() + timeout_ms / 1000
        con.set_progress_handler(lambda: 1 if time.perf_counter() > deadline else 0, 2_000)
        t = time.perf_counter()
        try:
            cur = con.execute(sql)
            rows = cur.fetchmany(max_rows + 1)
        except sqlite3.OperationalError as e:
            msg = str(e)
            if "interrupted" in msg:
                raise SQLError(f"query exceeded {timeout_ms} ms") from e
            if "not authorized" in msg or "prohibited" in msg:
                raise SQLError(
                    "not allowed: only SELECT over the views files, symbols, edges, packages"
                ) from e
            raise SQLError(msg) from e
        except (sqlite3.DatabaseError, sqlite3.ProgrammingError, sqlite3.Warning) as e:
            raise SQLError(str(e)) from e
        cols = [d[0] for d in cur.description or []]
        return SQLResult(cols, rows[:max_rows], len(rows) > max_rows, (time.perf_counter() - t) * 1000)
    finally:
        con.close()
