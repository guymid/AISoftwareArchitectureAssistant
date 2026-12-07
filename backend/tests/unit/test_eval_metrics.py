"""Evaluation metrics, and a guard that the golden dataset still matches the source tree."""

import pytest

from evals.dataset import load, validate_dataset
from evals.metrics import ExpectedSpan, RChunk, key_fact_recall, percentile, retrieval_metrics

A = ExpectedSpan("a.py", ((10, 20),))
B = ExpectedSpan("b.py")  # whole file


def test_perfect_ranking():
    got = [RChunk("a.py", 12, 18), RChunk("b.py", 1, 5), RChunk("c.py", 1, 5)]
    m = retrieval_metrics(got, [A, B], k=3)
    assert m["recall"] == 1.0 and m["hit"] == 1.0 and m["mrr"] == 1.0
    assert m["precision"] == pytest.approx(2 / 3)
    assert m["ndcg"] == pytest.approx(1.0)
    assert m["file_recall"] == 1.0 and m["file_mrr"] == 1.0


def test_line_span_must_overlap():
    assert retrieval_metrics([RChunk("a.py", 21, 40)], [A], k=1)["recall"] == 0.0
    assert retrieval_metrics([RChunk("a.py", 20, 40)], [A], k=1)["recall"] == 1.0


def test_duplicates_do_not_inflate_ndcg_and_late_hits_rank_lower():
    dup = retrieval_metrics([RChunk("a.py", 10, 12), RChunk("a.py", 13, 15)], [A, B], k=2)
    assert dup["recall"] == 0.5 and dup["precision"] == 1.0
    assert dup["ndcg"] < 1.0
    late = retrieval_metrics([RChunk("x.py", 1, 2), RChunk("a.py", 10, 12)], [A], k=2)
    assert late["mrr"] == 0.5 and 0 < late["ndcg"] < 1


def test_k_cuts_and_empty():
    got = [RChunk("x.py", 1, 2), RChunk("a.py", 10, 12)]
    assert retrieval_metrics(got, [A], k=1)["recall"] == 0.0
    m = retrieval_metrics([], [A], k=5)
    assert m["recall"] == 0.0 and m["precision"] == 0.0 and m["mrr"] == 0.0


def test_snippet_constraint():
    exp = ExpectedSpan("m.py", None, "CREATE TRIGGER")
    assert retrieval_metrics([RChunk("m.py", 1, 9, "x CREATE TRIGGER y")], [exp], k=1)["hit"] == 1.0
    assert retrieval_metrics([RChunk("m.py", 1, 9, "nothing")], [exp], k=1)["hit"] == 0.0


def test_key_fact_recall_alternatives():
    assert key_fact_recall("Uses WAL and a busy timeout.", ["wal", "busy_timeout|busy timeout"]) == 1.0
    assert key_fact_recall("Uses WAL.", ["wal", "foreign_keys"]) == 0.5
    assert key_fact_recall("anything", []) is None


def test_percentile():
    assert percentile([1, 2, 3, 4], 50) == 2
    assert percentile([5], 95) == 5
    assert percentile([], 50) is None


def test_golden_dataset_matches_source_tree():
    items = load("self_v1")
    assert len(items) >= 40
    problems = validate_dataset(items)
    assert problems == [], "golden dataset is stale:\n" + "\n".join(problems)
