"""Stage 7: Cohen's κ, judge-score labels, the run registry, judge calibration and the eval API."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from evals import calibrate_judge, registry
from evals.metrics import cohens_kappa, faith_label

# --------------------------------------------------------------------------------------- kappa


def test_kappa_perfect_chance_and_known_value():
    assert cohens_kappa(["a", "b", "a"], ["a", "b", "a"]) == pytest.approx(1.0)
    # textbook 2x2: 20 yes/yes, 5 yes/no, 10 no/yes, 15 no/no → p_o 0.7, p_e 0.5 → κ 0.4
    a = ["y"] * 25 + ["n"] * 25
    b = ["y"] * 20 + ["n"] * 5 + ["y"] * 10 + ["n"] * 15
    assert cohens_kappa(a, b) == pytest.approx(0.4)
    # systematic disagreement is below zero
    assert cohens_kappa(["a", "b"], ["b", "a"]) == pytest.approx(-1.0)


def test_kappa_undefined_cases():
    assert cohens_kappa([], []) is None
    assert cohens_kappa(["a", "a"], ["a", "a"]) is None  # one label throughout: chance agreement is 1
    with pytest.raises(ValueError):
        cohens_kappa(["a"], ["a", "b"])


def test_faith_label_thresholds():
    assert faith_label(1.0) == "faithful"
    assert faith_label(0.75) == "partial"
    assert faith_label(0.5) == "partial"
    assert faith_label(0.4) == "unfaithful"
    assert faith_label(None) is None


# ------------------------------------------------------------------------------------ registry


def _write(dirpath, name, data):
    (dirpath / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")


def _answers(ts, model, pipeline, kfr):
    return {
        "meta": {
            "kind": "answers",
            "dataset": "self_v1",
            "timestamp": ts,
            "git": None,
            "config": {"model": model, "pipeline": pipeline, "mode": "vector" if pipeline == "rag" else None},
        },
        "summary": {
            "n": 43,
            "key_fact_recall": kfr,
            "prompt_tokens_mean": 100.0,
            "completion_tokens_mean": 20.0,
        },
        "items": [],
    }


def test_registry_reads_every_kind_and_skips_junk(tmp_path):
    _write(tmp_path, "answers-rag-1", _answers("2026-01-02T00:00:00+00:00", "local:m", "rag", 0.9))
    _write(tmp_path, "answers-agentic-1", _answers("2026-01-01T00:00:00+00:00", "local:m", "agentic", 0.95))
    _write(
        tmp_path,
        "retrieval-1",
        {
            "meta": {
                "kind": "retrieval",
                "dataset": "self_v1",
                "timestamp": "2026-01-03T00:00:00+00:00",
                "config": {},
            },
            "n_items": 38,
            "summary": {"vector": {"ndcg@8": 0.7, "recall@5": 0.8, "mrr@8": 0.6, "latency_p50_ms": 30.0}},
        },
    )
    _write(
        tmp_path,
        "review-1",
        {
            "meta": {
                "kind": "review",
                "dataset": "review_v1.json",
                "timestamp": "2026-01-04T00:00:00+00:00",
                "config": {"model": "m", "prompt_version": "review-v2"},
            },
            "runs": [
                {"score": {"detection_rate": 1.0, "decoy_fp_rate": 0.0}},
                {"score": {"detection_rate": 0.5}},
            ],
        },
    )
    (tmp_path / "broken.json").write_text("{not json", encoding="utf-8")

    runs = registry.all_runs(tmp_path)
    assert [r.kind for r in runs] == ["answers", "answers", "retrieval", "review"]  # oldest first
    agentic, rag, ret, rev = runs
    assert agentic.variant == "agentic" and rag.variant == "rag (vector)"
    assert rag.metrics["tokens_per_question"] == 120.0
    assert ret.metrics["ndcg@8"] == 0.7 and ret.variant == "vector"
    assert rev.model == "local:m" and rev.dataset == "review_v1" and rev.metrics["detection_rate"] == 0.75
    assert registry.latest(runs, "answers", variant="agentic") is agentic


def test_result_path_never_follows_a_caller_path(tmp_path):
    _write(tmp_path, "answers-rag-1", _answers("2026-01-01T00:00:00+00:00", "local:m", "rag", 0.9))
    assert registry.result_path("answers-rag-1", tmp_path) == tmp_path / "answers-rag-1.json"
    assert registry.result_path("answers-rag-1#vector", tmp_path) == tmp_path / "answers-rag-1.json"
    for bad in ["../secrets", "..\\x", "a/b", "", "nope"]:
        assert registry.result_path(bad, tmp_path) is None


# --------------------------------------------------------------------------------- calibration


def _items():
    def it(i, score, variant="real", judge2=None):
        judges = {"local:a": {"score": score}}
        if judge2 is not None:
            judges["local:b"] = {"score": judge2}
        return {"id": f"L{i:02d}", "variant": variant, "judges": judges}

    return [
        it(1, 1.0, judge2=1.0),
        it(2, 1.0, judge2=0.5),
        it(3, 0.6, judge2=0.6),
        it(4, 0.2, "perturbed", judge2=0.2),
        it(5, 1.0, "perturbed", judge2=1.0),
        it(6, None),  # unparseable judge output: not scored
    ]


def test_calibration_against_humans_and_between_judges():
    human = {
        "L01": {"label": "faithful"},
        "L02": {"label": "faithful"},
        "L03": {"label": "unfaithful"},
        "L04": {"label": "unfaithful"},
    }
    cal = calibrate_judge.calibration(_items(), human)
    a = cal["judges"]["local:a"]
    assert cal["labelled"] == 4 and cal["perturbed"] == 2
    assert a["scored"] == 5 and a["unscored"] == 1
    assert a["n_vs_human"] == 4 and a["agreement"] == 0.75  # L03: human unfaithful, judge partial
    assert a["agreement_binary"] == 1.0 and a["kappa_binary"] == 1.0
    assert a["confusion"]["unfaithful"]["partial"] == 1
    assert (a["perturbed_caught"], a["perturbed_scored"]) == (1, 2)
    (pair,) = cal["judge_pairs"]
    assert pair["n"] == 5 and pair["agreement"] == 0.8


def test_calibration_without_human_labels_reports_none():
    cal = calibrate_judge.calibration(_items(), {})
    assert cal["labelled"] == 0
    assert cal["judges"]["local:a"]["kappa"] is None and cal["judges"]["local:a"]["agreement"] is None
    md = calibrate_judge.render_md(cal)
    assert "not available yet" in md and "0 of 6" in md


# ----------------------------------------------------------------------------------------- API


@pytest.fixture
def label_files(tmp_path, monkeypatch):
    items = [
        {
            "id": "L01",
            "question": "q?",
            "answer": "a [1]",
            "sources": [{"n": "1", "label": "x.py:1-2", "text": "x = 1"}],
            "variant": "perturbed",
            "pipeline": "rag",
            "judges": {"local:a": {"score": 1.0}},
        }
    ]
    items_path, human_path = tmp_path / "set.jsonl", tmp_path / "set.human.json"
    calibrate_judge.save_items(items, items_path)
    monkeypatch.setattr(calibrate_judge, "ITEMS", items_path)
    monkeypatch.setattr(calibrate_judge, "HUMAN", human_path)
    return human_path


@pytest.fixture
def client():
    from app.main import app

    return TestClient(app)


def test_labels_are_blind_and_round_trip(client, label_files):
    (item,) = client.get("/api/evals/labels").json()
    assert set(item) == {"id", "question", "answer", "sources", "human"}  # no judges, variant, pipeline
    assert item["human"] is None

    r = client.put("/api/evals/labels/L01", json={"label": "partial", "note": "one claim unsupported"})
    assert r.status_code == 200 and r.json()["human"]["label"] == "partial"
    assert json.loads(label_files.read_text(encoding="utf-8"))["L01"]["note"] == "one claim unsupported"

    assert client.put("/api/evals/labels/L01", json={"label": None}).json()["human"] is None
    assert client.put("/api/evals/labels/L99", json={"label": "faithful"}).status_code == 404
    assert client.put("/api/evals/labels/L01", json={"label": "maybe"}).status_code == 422


def test_overview_and_run_detail(client, label_files):
    body = client.get("/api/evals").json()
    assert {m["key"] for m in body["metrics"]} >= {"key_fact_recall", "ndcg@8"}
    assert body["judge"]["items"] == 1 and body["judge"]["judges"][0]["judge"] == "local:a"
    if body["runs"]:
        rid = body["runs"][0]["id"]
        assert client.get(f"/api/evals/runs/{rid}").status_code == 200
    assert client.get("/api/evals/runs/..%2F..%2Fpyproject").status_code == 404


def test_perturbation_is_applied_by_code_not_trusted_from_the_model():
    from evals.calibrate_judge import apply_perturbation

    ans = "Retries wait 30 s [1] and stop after 5 attempts [1]."
    new, change = apply_perturbation(ans, {"old": "5 attempts", "new": "3 attempts", "change": "count"})
    assert new == "Retries wait 30 s [1] and stop after 3 attempts [1]." and change == "count"
    assert apply_perturbation(ans, {"old": "7 attempts", "new": "3 attempts"}) is None  # not in the answer
    assert apply_perturbation(ans, {"old": "[1]", "new": "[2]"}) is None  # ambiguous: occurs twice
    assert apply_perturbation(ans, {"old": "30 s", "new": "30 s"}) is None  # no change
    assert apply_perturbation(ans, None) is None
