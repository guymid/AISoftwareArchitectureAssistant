"""End-to-end ingestion of the fixture repo into a temporary SQLite database, then the HTTP API on top of it.

Uses the real local embedding model (Sentence Transformers); no remote calls.
"""

from pathlib import Path

import pytest
from sqlalchemy import func, select

pytestmark = [pytest.mark.db, pytest.mark.slow]

FIXTURE = Path(__file__).parents[1] / "fixtures" / "sample_repo"


def test_stats(indexed_repo):
    _, stats = indexed_repo
    assert stats["files"] >= 10
    assert stats["symbols"] >= 10
    assert stats["chunks"] >= stats["files"]
    assert stats["edges"] > 0
    assert stats["packages"] == 7
    assert stats["chunks_embedded"] == stats["chunks"]


def test_all_chunks_embedded_and_searchable(indexed_repo):
    from app.core.db import session_scope
    from app.models import Chunk
    from app.rag import store

    with session_scope() as s:
        missing = s.scalar(select(func.count()).select_from(Chunk).where(Chunk.embedding.is_(None)))
        assert missing == 0
        snap_id = s.scalar(select(Chunk.snapshot_id).limit(1))
        hits = store.keyword_search(s, snap_id, "calculate total", k=5)
        headers = [s.get(Chunk, h.chunk_id).header for h in hits]
        assert any("calculate_total" in h for h in headers), headers
        # identifier splitting: camelCase in the query matches snake_case in code
        assert store.keyword_search(s, snap_id, "calculateTotal", k=5)
        # FTS5 syntax in user input is neutralised, not executed
        assert store.keyword_search(s, snap_id, 'NEAR("x" "y") OR * -order:', k=5) is not None


def test_vector_search_sanity(indexed_repo):
    from app.core.db import session_scope
    from app.models import Chunk
    from app.rag import store
    from app.rag.embeddings import get_embedder

    q = get_embedder().embed_query("How is the order discount applied to the total price?")
    with session_scope() as s:
        snap_id = s.scalar(select(Chunk.snapshot_id).limit(1))
        hits = store.vector_search(s, snap_id, q, k=3)
        assert hits == sorted(hits, key=lambda h: -h.score) and -1.0 <= hits[-1].score <= 1.0
        top = [s.get(Chunk, h.chunk_id).header for h in hits]
    assert any("calculate_total" in h or "OrderService" in h or "services/orders.py" in h for h in top), top


def test_file_api_and_dependencies(client, indexed_repo):
    repo_id, _ = indexed_repo
    files = client.get(f"/api/repos/{repo_id}/files").json()
    paths = {f["path"] for f in files}
    assert "src/shop/api/app.py" in paths and "node_modules/junk/index.js" not in paths

    f = client.get(f"/api/repos/{repo_id}/file", params={"path": "src/shop/services/orders.py"}).json()
    assert {s["name"] for s in f["symbols"]} >= {"OrderService", "place_order", "calculate_total"}

    deps = client.get(f"/api/repos/{repo_id}/file/deps", params={"path": "src/shop/api/app.py"}).json()
    assert {d["path"] for d in deps["imports"]} == {
        "src/shop/services/orders.py",
        "src/shop/repositories/orders.py",
    }
    assert deps["packages"] == ["fastapi"]
    base = client.get(
        f"/api/repos/{repo_id}/file/deps", params={"path": "src/shop/repositories/base.py"}
    ).json()
    assert {d["path"] for d in base["imported_by"]} == {"src/shop/repositories/orders.py"}


def test_reindex_reuses_embeddings(client, indexed_repo):
    from app import jobs

    repo_id, stats = indexed_repo
    r = client.post(f"/api/repos/{repo_id}/reindex", params={"force": True}).json()
    assert jobs.run_one()
    job = client.get(f"/api/jobs/{r['job_id']}").json()
    assert job["status"] == "done", job
    assert job["result"]["chunks_embedded"] == 0
    assert job["result"]["chunks_reused"] == stats["chunks"]


def test_rejects_unsafe_source(client, test_db):
    r = client.post("/api/repos", json={"source": "ext::sh -c id"})
    assert r.status_code == 422


def test_health(client, test_db):
    h = client.get("/api/health").json()
    assert h["components"]["database"]["ok"] is True
    assert h["components"]["openrouter"]["enabled"] is False
