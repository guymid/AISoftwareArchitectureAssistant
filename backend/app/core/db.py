"""SQLite engine and sessions.

WAL mode lets the API read while the in-process worker writes. Writes are kept short (ingestion
commits per batch), and `busy_timeout` makes a second writer wait instead of failing.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings


def _ensure_parent_dir(url: str) -> None:
    u = make_url(url)
    if u.get_backend_name() == "sqlite" and u.database and u.database != ":memory:":
        Path(u.database).parent.mkdir(parents=True, exist_ok=True)


def _on_connect(dbapi_conn: sqlite3.Connection, _record: Any) -> None:
    # take over transaction control from pysqlite (see _on_begin)
    dbapi_conn.isolation_level = None
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA synchronous=NORMAL")
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute("PRAGMA busy_timeout=30000")
    cur.execute("PRAGMA cache_size=-65536")  # 64 MiB
    cur.close()


def _on_begin(conn: Any) -> None:
    # BEGIN IMMEDIATE takes the write lock up front, so concurrent writers wait (busy_timeout)
    # instead of failing with SQLITE_BUSY when a read transaction later tries to write.
    # Transactions are short, and WAL readers outside a transaction are never blocked.
    conn.exec_driver_sql("BEGIN IMMEDIATE")


def make_engine(url: str) -> Engine:
    _ensure_parent_dir(url)
    engine = create_engine(
        url,
        pool_pre_ping=True,
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    event.listen(engine, "connect", _on_connect)
    event.listen(engine, "begin", _on_begin)
    return engine


@lru_cache
def get_engine() -> Engine:
    return make_engine(get_settings().database_url)


@lru_cache
def _session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


@contextmanager
def session_scope() -> Iterator[Session]:
    session = _session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_session() -> Iterator[Session]:
    """FastAPI dependency."""
    with session_scope() as s:
        yield s


def check_db() -> dict[str, object]:
    try:
        with get_engine().connect() as conn:
            version = conn.execute(text("select sqlite_version()")).scalar()
            journal = conn.execute(text("pragma journal_mode")).scalar()
            fts = conn.execute(text("select count(*) from sqlite_master where name='chunks_fts'")).scalar()
        return {
            "ok": bool(fts),
            "sqlite": version,
            "journal_mode": journal,
            "path": make_url(get_settings().database_url).database,
            **({} if fts else {"error": "schema missing: run `npm run db:migrate`"}),
        }
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)[:300]}
