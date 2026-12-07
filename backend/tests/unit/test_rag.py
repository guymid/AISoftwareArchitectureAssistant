"""Deterministic RAG components: RRF, citation validation, stream filtering, query sanitising."""

from app.rag import citations
from app.rag.baseline import TokenFilter, abstain_reason, build_context
from app.rag.citations import ABSTAIN_MESSAGE, validate
from app.rag.retrieval import RetrievedChunk, rrf
from app.rag.store import Filters, fts_query


def _chunk(i: int, path: str = "a.py", content: str = "x = 1") -> RetrievedChunk:
    return RetrievedChunk(i, path, "python", "code", 1, 3, f"{path} :: f", content, "f", 0.0)


# --- RRF --------------------------------------------------------------------------------------


def test_rrf_rewards_agreement_and_handles_disjoint_lists():
    fused = rrf([[1, 2, 3], [3, 4, 1]], k=60)
    ids = [i for i, _ in fused]
    assert set(ids) == {1, 2, 3, 4}
    # 1 and 3 appear in both lists, so they outrank 2 and 4
    assert set(ids[:2]) == {1, 3}
    assert fused[0][1] == 1 / 61 + 1 / 63


def test_rrf_empty_and_single():
    assert rrf([[], []]) == []
    assert [i for i, _ in rrf([[5, 6]])] == [5, 6]


# --- citations --------------------------------------------------------------------------------


def test_valid_and_invalid_citations():
    rep = validate("Orders are totalled in `calculate_total` [1]. Discounts apply [2, 7]. Also [9].", 3)
    assert rep.total == 4 and rep.valid == 2
    assert rep.invalid == [7, 9]
    assert rep.cited_sources == [1, 2]
    assert rep.validity == 0.5
    assert "[2]" in rep.answer and "[9]" not in rep.answer and "[2, 7]" not in rep.answer
    assert "Also." in rep.answer  # no dangling space before the full stop


def test_code_is_never_treated_as_citation():
    text = "Use `items[0]` like this [1]:\n```python\nx = rows[5]\n```\nand arr[2] in prose."
    rep = validate(text, 1)
    assert "`items[0]`" in rep.answer and "rows[5]" in rep.answer and "arr[2]" in rep.answer
    assert rep.total == 1 and rep.valid == 1


def test_abstention_marker_and_reasoning_stripped():
    assert validate("NOT_FOUND", 3).abstained
    assert validate("**NOT_FOUND**", 3).answer == ABSTAIN_MESSAGE
    rep = validate("<think>hmm [8]</think>The service layer calls the repository [1].", 2)
    assert not rep.abstained and rep.total == 1 and "think" not in rep.answer


def test_unknown_paths_flagged():
    known = ["src/shop/services/orders.py", "README.md"]
    rep = validate("See `src/shop/services/orders.py` and `src/shop/billing/invoice.py` [1].", 1, known)
    assert rep.unknown_paths == ["src/shop/billing/invoice.py"]
    # a suffix of a known path is fine
    assert validate("In `services/orders.py` [1].", 1, known).unknown_paths == []


def test_no_citations_gives_none_validity():
    assert validate("Just prose.", 2).validity is None


# --- streaming filter -------------------------------------------------------------------------


def _feed(tokens: list[str]) -> str:
    f = TokenFilter()
    return "".join(f.push(t) for t in tokens)


def test_token_filter_passes_normal_text():
    assert _feed(["The ", "service ", "calls [1]."]) == "The service calls [1]."


def test_token_filter_suppresses_abstention_and_reasoning():
    assert _feed(["NOT", "_FO", "UND"]) == ""
    assert _feed(["<think>", "plan", "</think>", "Answer", " here"]) == "Answer here"
    # "NO" prefix that turns out not to be the marker is released, not lost
    assert _feed(["NO", "TE: the", " API"]) == "NOTE: the API"


# --- FTS query sanitising ---------------------------------------------------------------------


def test_fts_query_quotes_terms_and_splits_identifiers():
    q = fts_query("Where is calculateTotal used?")
    assert q is not None
    assert '"calculatetotal"' in q and '"calculate"' in q and '"total"' in q
    assert all(part.startswith('"') and part.endswith('"') for part in q.split(" OR "))


def test_fts_query_neutralises_syntax():
    q = fts_query('NEAR("a" "b") OR title:* -x')
    assert q is not None and ":" not in q and "*" not in q and "(" not in q
    assert fts_query("?? !!") is None


def test_filters_conditions():
    assert not Filters().active
    f = Filters(languages=("python",), path_prefix="src/", include_tests=False)
    assert f.active and len(f.conditions()) == 3


# --- context and gating -----------------------------------------------------------------------


def test_build_context_numbers_sources_and_respects_budget():
    ctx = build_context([_chunk(1, "a.py"), _chunk(2, "b.py", "y" * 10_000)], max_chars=2_000)
    assert ctx.startswith("[1] a.py:1-3 · f")
    assert '<source id="2">' in ctx and "(truncated)" in ctx
    assert len(ctx) < 2_200


def test_abstain_reason(settings):
    assert abstain_reason([], {}) == "no_results"
    c = [_chunk(1)]
    assert abstain_reason(c, {"max_rerank_score": -11.0, "max_vector_score": 0.9}) == "low_rerank_score"
    assert abstain_reason(c, {"max_rerank_score": 2.0, "max_vector_score": 0.1}) is None
    assert abstain_reason(c, {"max_rerank_score": None, "max_vector_score": 0.1}) == "low_vector_score"
    assert abstain_reason(c, {"max_rerank_score": None, "max_vector_score": None}) is None


def test_citation_report_dict_has_validity():
    d = citations.validate("A [1].", 1).to_dict()
    assert d["validity"] == 1.0 and d["cited_sources"] == [1]


def test_unknown_paths_ignores_model_ids_and_quoted_source_paths():
    known = ["backend/app/core/config.py"]
    # a model id is not a path; a path that appears inside a retrieved source is quoted, not invented
    answer = "Uses `BAAI/bge-small-en-v1.5` [1]; the fixture skips `node_modules/junk/index.js` [1]."
    src = 'assert "node_modules/junk/index.js" not in paths'
    assert validate(answer, 1, known, source_text=src).unknown_paths == []
    assert validate(answer, 1, known).unknown_paths == ["node_modules/junk/index.js"]
