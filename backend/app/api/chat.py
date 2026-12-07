"""Retrieval and question answering over an indexed repository.

`POST /repos/{id}/ask` streams Server-Sent Events by default:

    event: sources  data: {"sources": [...], "retrieval": {...}}
    event: token    data: {"text": "..."}            (repeated)
    event: final    data: AskResponse (validated answer, citation report, usage, latency)

With `"pipeline": "agentic"` the stream also carries `step` events (plan, each tool call and
result, limits, review verdicts), `sources` is re-sent with all evidence after every tool round,
and `reset` tells the client to clear the answer when a reviewed retry rewrites it.
    event: error    data: {"detail": "..."}

POST + a streamed body (not EventSource) so the question can carry filters; the client reads it
with fetch(). With `"stream": false` it returns one AskResponse.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.agents import agentic
from app.api.schemas import AskRequestIn, AskResponse, FiltersIn, SearchRequest, SearchResponse
from app.core.db import get_session
from app.core.llm import RemoteLLMDisabledError, ensure_remote_allowed, resolve_model
from app.models import Repository
from app.rag.baseline import AskRequest, answer, stream_answer
from app.rag.retrieval import retrieve
from app.rag.store import Filters

log = logging.getLogger(__name__)
router = APIRouter(prefix="/repos", tags=["chat"])


def _snapshot(session: Session, repo_id: int) -> int:
    repo = session.get(Repository, repo_id)
    if repo is None:
        raise HTTPException(404, "repository not found")
    if repo.current_snapshot_id is None:
        raise HTTPException(409, "repository is not indexed yet")
    return repo.current_snapshot_id


def _filters(f: FiltersIn) -> Filters:
    return Filters(tuple(f.languages), f.path_prefix or None, tuple(f.chunk_types), f.include_tests)


@router.post("/{repo_id}/search", response_model=SearchResponse)
def search(repo_id: int, body: SearchRequest, session: Session = Depends(get_session)) -> SearchResponse:
    snap = _snapshot(session, repo_id)
    res = retrieve(
        session, snap, body.query, mode=body.mode, top_k=body.top_k, filters=_filters(body.filters)
    )
    return SearchResponse.model_validate(
        {
            "retrieval": {
                "mode": res.mode,
                "timings_ms": res.timings_ms,
                "max_vector_score": res.max_vector_score,
                "max_rerank_score": res.max_rerank_score,
            },
            "sources": [c.to_dict() for c in res.chunks],
        }
    )


def _sse(event: str, data: object) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


@router.post(
    "/{repo_id}/ask",
    response_model=AskResponse,
    responses={200: {"content": {"text/event-stream": {}}, "description": "SSE stream when stream=true"}},
)
def ask(repo_id: int, body: AskRequestIn, session: Session = Depends(get_session)):  # noqa: ANN201
    snap = _snapshot(session, repo_id)
    try:
        spec = resolve_model(body.model)
        if spec.provider != "local":
            ensure_remote_allowed()
    except RemoteLLMDisabledError as e:
        raise HTTPException(403, str(e)) from e
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    session.close()  # don't hold a connection (or a write lock) while the LLM generates
    if body.pipeline == "agentic":
        areq = agentic.AgentRequest(body.question, snap, body.model)
        run, stream = (lambda: agentic.answer(areq)), (lambda: agentic.stream_answer(areq))
    else:
        req = AskRequest(body.question, snap, body.mode, _filters(body.filters), body.top_k, body.model)
        run, stream = (lambda: answer(req)), (lambda: stream_answer(req))

    if not body.stream:
        return AskResponse.model_validate(run())

    def events() -> Iterator[str]:
        try:
            for event, data in stream():
                yield _sse(event, data)
        except Exception as e:  # noqa: BLE001 - report to the client instead of cutting the stream
            log.exception("ask stream failed")
            yield _sse("error", {"detail": str(e)[:500]})

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
