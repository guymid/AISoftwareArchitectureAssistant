from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import analysis, chat, evals, repos, requirements, reviews, system
from app.core.config import get_settings
from app.core.tracing import configure_tracing
from app.jobs import Worker

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_tracing(settings)
    worker = Worker() if settings.run_worker_in_api else None
    if worker:
        worker.start()
    yield
    if worker:
        worker.stop()


app = FastAPI(title="AI Software Architecture Assistant", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(system.router, prefix="/api")
app.include_router(repos.router, prefix="/api")
app.include_router(chat.router, prefix="/api")
app.include_router(analysis.router, prefix="/api")
app.include_router(requirements.router, prefix="/api")
app.include_router(reviews.router, prefix="/api")
app.include_router(evals.router, prefix="/api")
