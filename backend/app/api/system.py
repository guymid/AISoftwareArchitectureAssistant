from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from sse_starlette.sse import EventSourceResponse

from app.api.schemas import Health, JobOut
from app.core.config import get_settings
from app.core.db import check_db, get_session, session_scope
from app.core.llm import check_local_llm
from app.models import Job
from app.rag.embeddings import get_embedder

router = APIRouter(tags=["system"])


@router.get("/health", response_model=Health)
def health() -> Health:
    s = get_settings()
    emb = get_embedder()
    components = {
        "database": check_db(),
        "local_llm": check_local_llm(s),
        "embeddings": {"ok": True, "model": s.embedding_model, "loaded": emb.loaded, "dim": emb.dim},
        "langsmith": {
            "ok": True,
            "tracing": s.langsmith_tracing and bool(s.langsmith_api_key),
            "project": s.langsmith_project,
            "endpoint": s.langsmith_endpoint,
        },
        "openrouter": {
            "ok": True,
            "enabled": s.openrouter_enabled,
            "key_present": bool(s.openrouter_api_key and s.openrouter_api_key.get_secret_value()),
            "models": s.openrouter_model_list,
        },
    }
    ok = components["database"]["ok"] and components["local_llm"]["ok"]
    return Health(ok=bool(ok), components=components)


@router.get("/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: int, session: Session = Depends(get_session)) -> Job:
    job = session.get(Job, job_id)
    if job is None:
        raise HTTPException(404, "job not found")
    return job


@router.get("/jobs/{job_id}/events")
async def job_events(job_id: int) -> EventSourceResponse:
    """Server-sent events with job progress until the job finishes."""

    def snapshot() -> dict | None:
        with session_scope() as session:
            job = session.get(Job, job_id)
            return JobOut.model_validate(job).model_dump(mode="json") if job else None

    async def gen() -> AsyncIterator[dict]:
        last = None
        while True:
            data = await asyncio.to_thread(snapshot)
            if data is None:
                yield {"event": "error", "data": json.dumps({"detail": "job not found"})}
                return
            payload = json.dumps(data)
            if payload != last:
                yield {"event": "progress", "data": payload}
                last = payload
            if data["status"] in ("done", "failed"):
                yield {"event": "end", "data": payload}
                return
            await asyncio.sleep(0.75)

    return EventSourceResponse(gen())
