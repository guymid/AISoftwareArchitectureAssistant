"""Low-level retrieval over the SQLite knowledge store.

* `vector_search`: exact cosine similarity in numpy. Embeddings are L2-normalised at write time,
  so cosine = dot product. A snapshot's matrix is loaded once and cached; snapshots are
  immutable after ingestion, so the cache only needs invalidating when the chunk count changes
  (an in-progress snapshot) or the snapshot is deleted.
  Cost: a 50k x 384 float32 matrix is ~77 MB and a query is a single ~10 ms matmul.
* `keyword_search`: FTS5 with bm25 over the code-aware `search_text`.
"""

from __future__ import annotations

import re
import threading
from collections import OrderedDict
from dataclasses import dataclass

import numpy as np
from sqlalchemy import ColumnElement, Float, column, func, literal_column, select, table, text
from sqlalchemy.orm import Session

from app.ingestion.chunker import split_identifier
from app.models import Chunk, File


@dataclass(frozen=True)
class Hit:
    chunk_id: int
    score: float


@dataclass(frozen=True)
class Filters:
    """Metadata filters applied inside every retriever (not after), so top-k stays full."""

    languages: tuple[str, ...] = ()
    path_prefix: str | None = None
    chunk_types: tuple[str, ...] = ()
    include_tests: bool = True

    @property
    def active(self) -> bool:
        return bool(self.languages or self.path_prefix or self.chunk_types or not self.include_tests)

    def conditions(self) -> list[ColumnElement[bool]]:
        conds: list[ColumnElement[bool]] = []
        if self.languages:
            conds.append(File.language.in_(self.languages))
        if self.path_prefix:
            prefix = self.path_prefix.strip("/").replace("\\", "/")
            # escape LIKE wildcards in the user-supplied prefix
            esc = prefix.replace("!", "!!").replace("%", "!%").replace("_", "!_")
            conds.append(File.path.like(f"{esc}%", escape="!"))
        if self.chunk_types:
            conds.append(Chunk.chunk_type.in_(self.chunk_types))
        if not self.include_tests:
            conds.append(File.is_test.is_(False))
        return conds


NO_FILTERS = Filters()


# ----------------------------------------------------------------------------- vector search


@dataclass
class _Matrix:
    count: int
    ids: np.ndarray  # int64 [n]
    vecs: np.ndarray  # float32 [n, dim]


_CACHE: OrderedDict[int, _Matrix] = OrderedDict()
_CACHE_LOCK = threading.Lock()
_CACHE_MAX_SNAPSHOTS = 4


def _load_matrix(session: Session, snapshot_id: int) -> _Matrix:
    count = (
        session.scalar(
            select(func.count())
            .select_from(Chunk)
            .where(Chunk.snapshot_id == snapshot_id, Chunk.embedding.is_not(None))
        )
        or 0
    )
    with _CACHE_LOCK:
        cached = _CACHE.get(snapshot_id)
        if cached is not None and cached.count == count:
            _CACHE.move_to_end(snapshot_id)
            return cached
    rows = session.execute(
        select(Chunk.id, Chunk.embedding)
        .where(Chunk.snapshot_id == snapshot_id, Chunk.embedding.is_not(None))
        .order_by(Chunk.id)
    ).all()
    if rows:
        ids = np.fromiter((r[0] for r in rows), dtype=np.int64, count=len(rows))
        vecs = np.vstack([r[1] for r in rows]).astype(np.float32, copy=False)
    else:
        ids, vecs = np.empty(0, dtype=np.int64), np.empty((0, 0), dtype=np.float32)
    m = _Matrix(len(rows), ids, vecs)
    with _CACHE_LOCK:
        _CACHE[snapshot_id] = m
        _CACHE.move_to_end(snapshot_id)
        while len(_CACHE) > _CACHE_MAX_SNAPSHOTS:
            _CACHE.popitem(last=False)
    return m


def invalidate(snapshot_id: int | None = None) -> None:
    with _CACHE_LOCK:
        if snapshot_id is None:
            _CACHE.clear()
        else:
            _CACHE.pop(snapshot_id, None)


def vector_search(
    session: Session,
    snapshot_id: int,
    query_vec: np.ndarray | list[float],
    k: int = 20,
    filters: Filters = NO_FILTERS,
) -> list[Hit]:
    m = _load_matrix(session, snapshot_id)
    if m.count == 0:
        return []
    q = np.asarray(query_vec, dtype=np.float32).reshape(-1)
    scores = m.vecs @ q
    if filters.active:
        allowed = np.fromiter(
            session.scalars(
                select(Chunk.id)
                .join(File, File.id == Chunk.file_id)
                .where(Chunk.snapshot_id == snapshot_id, *filters.conditions())
            ),
            dtype=np.int64,
        )
        scores = np.where(np.isin(m.ids, allowed), scores, -np.inf)
    n_valid = int(np.isfinite(scores).sum())
    k = min(k, n_valid)
    if k <= 0:
        return []
    top = np.argpartition(-scores, k - 1)[:k]
    top = top[np.argsort(-scores[top])]
    return [Hit(int(m.ids[i]), float(scores[i])) for i in top]


# ---------------------------------------------------------------------------- keyword search

_FTS = table("chunks_fts", column("rowid"))
_TERM = re.compile(r"[A-Za-z0-9_]+")


def fts_query(user_query: str) -> str | None:
    """Turn free text into a safe FTS5 expression: quoted terms OR-ed together.

    Quoting every term means user input can never inject FTS5 syntax (NEAR, column filters,
    `*`, `-`). bm25 still rewards chunks that match more of the terms.
    """
    terms: list[str] = []
    for t in _TERM.findall(user_query):
        if len(t) < 2:
            continue
        terms.append(t.lower())
        # also split identifiers the way search_text was built (getUserById -> get user by id)
        parts = split_identifier(t)
        if len(parts) > 1:
            terms.extend(parts)
    unique = list(dict.fromkeys(terms))
    if not unique:
        return None
    return " OR ".join(f'"{t}"' for t in unique)


def keyword_search(
    session: Session, snapshot_id: int, query: str, k: int = 20, filters: Filters = NO_FILTERS
) -> list[Hit]:
    expr = fts_query(query)
    if expr is None:
        return []
    rank = literal_column("bm25(chunks_fts)", Float)
    stmt = (
        select(Chunk.id, rank)
        .select_from(_FTS)
        .join(Chunk, Chunk.id == _FTS.c.rowid)
        .where(text("chunks_fts MATCH :q"), Chunk.snapshot_id == snapshot_id)
        .order_by(rank)
        .limit(k)
    )
    if filters.active:
        stmt = stmt.join(File, File.id == Chunk.file_id).where(*filters.conditions())
    rows = session.execute(stmt, {"q": expr}).all()
    # bm25() is lower-is-better (negative); expose higher-is-better scores
    return [Hit(int(r[0]), float(-r[1])) for r in rows]
