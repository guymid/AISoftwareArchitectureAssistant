"""Integration tests run against a fresh SQLite database file in a temp directory."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

FIXTURE = Path(__file__).parents[1] / "fixtures" / "sample_repo"
ARCH_FIXTURE = Path(__file__).parents[1] / "fixtures" / "arch_repo"
REVIEW_FIXTURE = Path(__file__).parents[1] / "fixtures" / "review_repo"


@pytest.fixture(scope="session")
def test_db(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("integration")
    url = f"sqlite:///{(tmp / 'test.db').as_posix()}"
    os.environ["DATABASE_URL"] = url
    os.environ["WORKSPACE_DIR"] = str(tmp / "workspace")
    from app.core import db
    from app.core.config import get_settings
    from app.rag import store

    get_settings.cache_clear()
    db.get_engine.cache_clear()
    db._session_factory.cache_clear()
    store.invalidate()

    from alembic import command
    from alembic.config import Config

    cfg = Config(str(Path(__file__).parents[2] / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")
    yield url
    db.get_engine().dispose()


@pytest.fixture(scope="session")
def client(test_db):
    from app.main import app

    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="session")
def indexed_repo(client):
    """The fixture repo, ingested once per session through the API + job queue."""
    from app import jobs

    r = client.post("/api/repos", json={"source": str(FIXTURE), "name": "sample"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert jobs.run_one()  # execute the queued ingest job synchronously
    job = client.get(f"/api/jobs/{body['job_id']}").json()
    assert job["status"] == "done", job
    return body["repo"]["id"], job["result"]


@pytest.fixture(scope="session")
def arch_repo(client):
    """The seeded architecture fixture (Stages 4 and 5), ingested once per session."""
    from app import jobs

    r = client.post("/api/repos", json={"source": str(ARCH_FIXTURE), "name": "arch"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert jobs.run_one()
    job = client.get(f"/api/jobs/{body['job_id']}").json()
    assert job["status"] == "done", job
    return body["repo"]["id"], job["result"]


@pytest.fixture(scope="session")
def review_repo(client):
    """The seeded-defect review fixture (Stage 6), ingested once per session."""
    from app import jobs

    r = client.post("/api/repos", json={"source": str(REVIEW_FIXTURE), "name": "review"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert jobs.run_one()
    job = client.get(f"/api/jobs/{body['job_id']}").json()
    assert job["status"] == "done", job
    return body["repo"]["id"], job["result"]
