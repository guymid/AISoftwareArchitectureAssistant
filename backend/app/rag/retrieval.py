"""Retrieval strategies: vector, keyword, hybrid (RRF) and hybrid + cross-encoder rerank.

All four share one entry point, `retrieve()`, so the evaluation harness can compare them on
identical inputs. Each returned chunk keeps every signal that produced it (ranks and scores per
retriever, the RRF score, the rerank score) for the UI's "why was this retrieved" view and for
abstention.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import Chunk, File, Symbol
from app.rag import store
from app.rag.embeddings import embedding_text, get_embedder
from app.rag.rerank import get_reranker
from app.rag.store import NO_FILTERS, Filters

Mode = Literal["vector", "keyword", "hybrid", "hybrid_rerank"]
MODES: tuple[Mode, ...] = ("vector", "keyword", "hybrid", "hybrid_rerank")


@dataclass
class RetrievedChunk:
    chunk_id: int
    path: str
    language: str | None
    chunk_type: str
    start_line: int
    end_line: int
    header: str
    content: str
    symbol: str | None
    score: float  # the score the final ranking used (cosine, bm25, rrf or rerank logit)
    signals: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RetrievalResult:
    mode: Mode
    chunks: list[RetrievedChunk]
    timings_ms: dict[str, float]
    # strongest evidence seen, used for abstention (None when the mode cannot measure it)
    max_vector_score: float | None = None
    max_rerank_score: float | None = None


def rrf(rankings: Sequence[Sequence[int]], k: int = 60) -> list[tuple[int, float]]:
    """Reciprocal Rank Fusion: score(d) = sum over rankings of 1 / (k + rank(d)), rank from 1.

    Rank-based, so it needs no score normalisation between cosine and bm25.
    """
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, doc in enumerate(ranking, start=1):
            scores[doc] = scores.get(doc, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))


def _load_chunks(session: Session, ids: list[int]) -> dict[int, RetrievedChunk]:
    if not ids:
        return {}
    rows = session.execute(
        select(
            Chunk.id,
            File.path,
            File.language,
            Chunk.chunk_type,
            Chunk.start_line,
            Chunk.end_line,
            Chunk.header,
            Chunk.content,
            Symbol.qualified_name,
        )
        .join(File, File.id == Chunk.file_id)
        .outerjoin(Symbol, Symbol.id == Chunk.symbol_id)
        .where(Chunk.id.in_(ids))
    ).all()
    return {r[0]: RetrievedChunk(*r, score=0.0) for r in rows}


def retrieve(
    session: Session,
    snapshot_id: int,
    query: str,
    *,
    mode: Mode | None = None,
    top_k: int | None = None,
    candidates: int | None = None,
    filters: Filters = NO_FILTERS,
) -> RetrievalResult:
    s = get_settings()
    mode = mode or s.retrieval_mode
    if mode not in MODES:
        raise ValueError(f"unknown retrieval mode {mode!r}")
    top_k = top_k or s.retrieval_top_k
    n_cand = max(candidates or s.retrieval_candidates, top_k)
    timings: dict[str, float] = {}
    signals: dict[int, dict[str, float]] = {}

    def note(hits: list[store.Hit], name: str) -> list[int]:
        for rank, h in enumerate(hits, start=1):
            sig = signals.setdefault(h.chunk_id, {})
            sig[f"{name}_rank"] = rank
            sig[f"{name}_score"] = round(h.score, 5)
        return [h.chunk_id for h in hits]

    vec_ids: list[int] = []
    kw_ids: list[int] = []
    max_vec: float | None = None
    if mode != "keyword":
        t = time.perf_counter()
        qvec = get_embedder().embed_query(query)
        timings["embed_query"] = (time.perf_counter() - t) * 1000
        t = time.perf_counter()
        vec_hits = store.vector_search(session, snapshot_id, qvec, k=n_cand, filters=filters)
        timings["vector"] = (time.perf_counter() - t) * 1000
        vec_ids = note(vec_hits, "vector")
        max_vec = vec_hits[0].score if vec_hits else None
    if mode != "vector":
        t = time.perf_counter()
        kw_hits = store.keyword_search(session, snapshot_id, query, k=n_cand, filters=filters)
        timings["keyword"] = (time.perf_counter() - t) * 1000
        kw_ids = note(kw_hits, "keyword")

    if mode == "vector":
        ranked = [(i, signals[i]["vector_score"]) for i in vec_ids]
    elif mode == "keyword":
        ranked = [(i, signals[i]["keyword_score"]) for i in kw_ids]
    else:
        ranked = rrf([vec_ids, kw_ids], k=s.rrf_k)
        for i, sc in ranked:
            signals[i]["rrf"] = round(sc, 6)

    max_rerank: float | None = None
    if mode == "hybrid_rerank":
        pool = [i for i, _ in ranked[: max(top_k, s.rerank_candidates)]]
        chunks = _load_chunks(session, pool)
        t = time.perf_counter()
        scores = get_reranker().score(
            query, [embedding_text(chunks[i].header, chunks[i].content) for i in pool]
        )
        timings["rerank"] = (time.perf_counter() - t) * 1000
        for i, sc in zip(pool, scores, strict=True):
            signals[i]["rerank"] = round(sc, 4)
        ranked = sorted(zip(pool, scores, strict=True), key=lambda kv: -kv[1])
        max_rerank = ranked[0][1] if ranked else None
    else:
        chunks = _load_chunks(session, [i for i, _ in ranked[:top_k]])

    out: list[RetrievedChunk] = []
    for i, sc in ranked[:top_k]:
        c = chunks[i]
        c.score = round(float(sc), 5)
        c.signals = signals.get(i, {})
        out.append(c)
    return RetrievalResult(mode, out, {k: round(v, 1) for k, v in timings.items()}, max_vec, max_rerank)
