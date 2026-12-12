"""The storefront grid shows the agent's own search result, never a second search.

A catalog tool publishes its result order, the limits it applied and the
filter counts on the evidence channel, beside the result the model reads.
These tests pin that the ids follow the tool's actual order (the rows the
model read first, in the same order, then the rest of the fused pool in RRF
order), that the model-facing result does not change, that each limit says
where it came from, and that the managed rail carries what its receipt allows
and says plainly what it cannot.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List, Sequence
from unittest.mock import MagicMock

import pytest

import services.agent_tools as agent_tools
import services.embeddings as embeddings_module
import services.rerank as rerank_module
from services import active_requirements, store_tools, tool_evidence
from services.ranking_evidence import (
    OLDER_RECEIPT_RANKING_NOTE,
    OLDER_RECEIPT_RESULTS_NOTE,
    RECEIPT_RESULTS_NOTE,
    RESULT_IDS_MAX,
    ranking_from_receipt,
    result_limits,
    results_from_receipt,
)
from services.retrieval_receipt import INSERT_SQL as RECEIPT_INSERT_SQL
from services.search_plan import build_plan
from services.turn_steps import TurnSteps


def _row(pid: int, *, price: float = 40.0, rating: float = 4.5) -> Dict[str, Any]:
    return {
        "product_id": pid, "name": f"Product {pid}", "brand": "Pellier", "color": "Sand",
        "description": f"Product {pid}", "img_url": f"/p/{pid}.webp", "category": "Home",
        "price": price, "rating": rating, "reviews": "10", "badge": None, "tags": ["home"],
        "materials": ["ceramic"], "quantity": 5, "updated_at": None,
    }


class _FakeDB:
    """Twenty vector rows and ten full-text rows; the counts row for the evidence."""

    def __init__(self) -> None:
        self.vector = [_row(pid) for pid in range(1, 21)]
        self.fts = [_row(pid) for pid in range(15, 25)]
        self.kinds: List[str] = []

    async def fetch_all(self, sql: str, *params: Any) -> List[Dict[str, Any]]:
        if sql == RECEIPT_INSERT_SQL:
            self.kinds.append("receipt")
            return [{"receipt_id": 9}]
        if sql.startswith("SELECT count(*)"):
            self.kinds.append("counts")
            return [{"total": 100, "removed_0": 31, "removed_1": 1, "removed_2": 4, "kept": 64}]
        if "to_tsquery" in sql:
            self.kinds.append("fts")
            return [dict(row) for row in self.fts]
        self.kinds.append("vector")
        return [dict(row) for row in self.vector]


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> _FakeDB:
    fake = _FakeDB()
    monkeypatch.setattr(agent_tools, "_db_service", fake)
    monkeypatch.setattr(agent_tools, "_run_async", asyncio.run)
    embed = MagicMock()
    embed.embed_query.side_effect = lambda _q: [0.01] * 8
    monkeypatch.setattr(embeddings_module, "EmbeddingService", lambda *_, **__: embed)
    reranker = MagicMock()
    # Reverse the rerank pool, so the reranked order differs from RRF order.
    reranker.rerank.side_effect = lambda **kw: [
        {"index": index, "relevance_score": 0.9 - 0.01 * position}
        for position, index in enumerate(reversed(range(len(kw["documents"]))))
    ]
    monkeypatch.setattr(rerank_module, "get_rerank_service", lambda: reranker)
    monkeypatch.setattr(
        agent_tools, "_extract_query_structure",
        lambda _q: {"price_max_usd": 100.0, "in_stock_only": True, "exclusions": ["candle"]},
    )
    return fake


def _search_in_turn(**kwargs: Any) -> tuple[Dict[str, Any], Dict[str, Any]]:
    channel = tool_evidence.open_channel()
    try:
        parsed = json.loads(agent_tools.search_products.__wrapped__(**kwargs))
        evidence = tool_evidence.take("search_products")
    finally:
        tool_evidence.close_channel(channel)
    return parsed, evidence


# ---------------------------------------------------------------------------
# The ids follow the tool's actual order
# ---------------------------------------------------------------------------


def test_the_ids_are_the_models_products_first_then_the_pool_in_rrf_order(db: _FakeDB) -> None:
    parsed, evidence = _search_in_turn(query="a vase", limit=5)
    results = evidence["results"]
    ids = results["product_ids"]

    shown = [product["productId"] for product in parsed["products"]]
    assert ids[: len(shown)] == shown, "the grid starts with exactly what the model read"

    # The whole fused pool fits in one result: the reranked pool, then the rest in RRF order.
    pool_k = store_tools.DEFAULT_RERANK_POOL_K
    vector = [str(row["product_id"]) for row in db.vector]
    fts = [str(row["product_id"]) for row in db.fts]
    rrf = [str(row["product_id"]) for row in store_tools.rrf_merge(
        [{"product_id": pid} for pid in vector], [{"product_id": pid} for pid in fts], 60,
    )]
    assert ids[:pool_k] == list(reversed(rrf[:pool_k]))
    assert ids[pool_k:] == rrf[pool_k:]
    assert len(ids) == len(set(ids)) == len(rrf) <= RESULT_IDS_MAX
    # The page's count describes the grid: the size of this result, from the backend.
    assert results["count"] == len(ids)


def test_the_results_carry_limits_and_the_filter_counts(db: _FakeDB) -> None:
    _, evidence = _search_in_turn(query="a vase", limit=5)
    results = evidence["results"]
    assert results["available"] is True and results["rail"] == "in-process"
    assert results["filters"] == evidence["ranking"]["filters"]
    assert results["filters"]["kept"] == 64 and results["filters"]["of"] == 100
    assert results["filters"]["excluded"] == [{"value": "candle", "count": 4, "noun": "candles"}]
    assert [(tag["label"], tag["origin"]) for tag in results["limits"]] == [
        ("$100 or less", "stated"), ("In stock", "stated"), ("No candles", "stated"),
    ]
    assert "tool" not in results, "the shopper's view of a step names no tool"


def test_the_model_facing_result_is_unchanged_by_the_evidence(db: _FakeDB) -> None:
    outside = agent_tools.search_products.__wrapped__(query="a vase", limit=5)
    inside = json.dumps(_search_in_turn(query="a vase", limit=5)[0], indent=2)
    assert inside == outside
    assert "product_ids" not in outside and "limits" not in outside


def test_ids_respect_the_same_checks_as_the_products_shown() -> None:
    plan = build_plan("a vase", {"price_max_usd": 100.0}, top_k=3)
    ordered = [_row(1, rating=4.9), _row(2, rating=3.0), _row(3, rating=4.8)]
    candidates = [*ordered, _row(4, price=120.0), _row(5, rating=4.6)] + [_row(pid) for pid in range(6, 60)]
    ids = store_tools.result_product_ids(
        ordered, candidates, plan=plan, max_price=None, min_rating=4.5,
    )
    # Rating below the floor and a row over the plan's ceiling never reach the grid.
    assert ids[:3] == ["1", "3", "5"]
    assert "2" not in ids and "4" not in ids
    assert len(ids) == RESULT_IDS_MAX


# ---------------------------------------------------------------------------
# A browse: its rows in order, the model still reads its limit
# ---------------------------------------------------------------------------


class _BrowseRun:
    def __init__(self) -> None:
        self.calls: List[tuple[str, tuple[Any, ...]]] = []

    def __call__(self, sql: str, params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        self.calls.append((sql, tuple(params)))
        if sql.startswith("SELECT count(*)"):
            return [{"total": 100, "removed_0": 86, "kept": 14}]
        limit = params[-1]
        return [
            {"productId": str(pid), "name": f"Piece {pid}", "brand": "Pellier", "price": 30,
             "rating": 4.5, "reviews": 3, "category": "Home", "imgUrl": "/p.webp", "tags": []}
            for pid in range(40, 40 + min(limit, 14))
        ]


def test_a_browse_in_a_turn_fills_the_grid_and_the_model_reads_five(monkeypatch) -> None:
    run = _BrowseRun()
    monkeypatch.setattr(agent_tools, "_db_service", object())
    monkeypatch.setattr(agent_tools, "_run_sql", run)
    channel = tool_evidence.open_channel()
    try:
        parsed = json.loads(agent_tools.browse_department.__wrapped__(department="Home"))
        evidence = tool_evidence.take("browse_department")
    finally:
        tool_evidence.close_channel(channel)

    assert run.calls[0][1][-1] == RESULT_IDS_MAX
    assert [p["productId"] for p in parsed["products"]] == ["40", "41", "42", "43", "44"]
    results = evidence["results"]
    assert results["product_ids"] == [str(pid) for pid in range(40, 54)]
    assert results["count"] == 14
    assert results["filters"]["kept"] == 14 and results["filters"]["removed"] == {"department": 86}
    assert "LIKE %s" in run.calls[1][0], "the counts reuse the browse's own department predicate"


def test_a_browse_outside_a_turn_reads_only_its_limit(monkeypatch) -> None:
    run = _BrowseRun()
    monkeypatch.setattr(agent_tools, "_db_service", object())
    monkeypatch.setattr(agent_tools, "_run_sql", run)
    parsed = json.loads(agent_tools.browse_department.__wrapped__(department="Home", limit=3))
    assert len(run.calls) == 1 and run.calls[0][1][-1] == 3
    assert parsed["count"] == 3


# ---------------------------------------------------------------------------
# Where each limit came from
# ---------------------------------------------------------------------------

PLAN = {
    "hard_constraints": {"price_max_usd": 100.0, "in_stock_only": True, "categories": ["Home"]},
    "exclusions": ["candle", "watch"],
}


def test_carried_limits_say_so_one_excluded_value_at_a_time() -> None:
    tags = result_limits(
        PLAN, carried=["budget", "stock", "exclusions"], carried_exclusions=["candle"], shopper_price=100.0,
    )
    assert [(tag["label"], tag["origin"]) for tag in tags] == [
        ("$100 or less", "carried"),
        ("In stock", "carried"),
        ("No candles", "carried"),
        ("No watches", "stated"),
        ("Home", "stated"),
    ]


def test_a_ceiling_the_shopper_never_stated_is_the_agents() -> None:
    tags = result_limits(
        {"hard_constraints": {"price_max_usd": 50.0}}, carried=[], shopper_price=None,
    )
    assert tags == [{"kind": "budget", "label": "$50 or less", "origin": "agent"}]
    tags = result_limits(
        {"hard_constraints": {"price_max_usd": 50.0}}, carried=["budget"], shopper_price=100.0,
    )
    assert tags[0]["origin"] == "agent"


def test_a_ceiling_a_cent_under_the_shoppers_is_her_own_limit() -> None:
    """"Under $100" applied as at most $99.99 is her limit: shown in her figure, never Pellier's."""
    tags = result_limits(
        {"hard_constraints": {"price_max_usd": 99.99}}, carried=[], shopper_price=100.0,
    )
    assert tags == [{"kind": "budget", "label": "Under $100", "origin": "stated"}]
    tags = result_limits(
        {"hard_constraints": {"price_max_usd": 99.0}}, carried=[], shopper_price=100.0,
    )
    assert tags[0] == {"kind": "budget", "label": "$99 or less", "origin": "agent"}


def test_a_rail_with_no_record_places_no_limit() -> None:
    assert {tag["origin"] for tag in result_limits(PLAN)} == {None}


def _budget_tag(
    monkeypatch: pytest.MonkeyPatch,
    *,
    message: str,
    reading: Dict[str, Any],
    max_price: float | None = None,
    history: Sequence[str] = (),
    remembered: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """One in-process search in a bound turn; the page's budget tag."""
    session = "sess-budgets"
    if remembered is not None:
        active_requirements.remember(session, remembered)
    monkeypatch.setattr(agent_tools, "_extract_query_structure", lambda _q: dict(reading))
    token = active_requirements.bind_turn(
        session_id=session, message=message,
        conversation_history=[{"role": "user", "content": text} for text in history],
    )
    try:
        _, evidence = _search_in_turn(query="a gift", limit=5, max_price=max_price)
    finally:
        active_requirements.reset_turn(token)
        active_requirements.forget_session(session)
    return next(tag for tag in evidence["results"]["limits"] if tag["kind"] == "budget")


@pytest.mark.parametrize(
    ("kept", "ceiling"), [(300.0, 150.0), (150.0, 300.0), (None, 150.0), (None, 300.0)],
)
def test_a_budget_the_shopper_wrote_is_never_added_by_pellier(
    db: _FakeDB, monkeypatch: pytest.MonkeyPatch, kept: float | None, ceiling: float,
) -> None:
    """One message, two budgets: the reading keeps one or neither, the agent applies the other."""
    tag = _budget_tag(
        monkeypatch,
        message="Under $300 for him and under $150 for her",
        reading={"price_max_usd": kept},
        max_price=ceiling,
    )
    assert tag["label"] == f"${ceiling:g} or less"
    assert tag["origin"] is None


def test_a_model_ceiling_wider_than_the_shoppers_does_not_reach_sql(
    db: _FakeDB, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The shopper said under $100; the model's max_price=250 must not widen the SQL ceiling."""
    tag = _budget_tag(
        monkeypatch,
        message="A housewarming gift under $100",
        reading={"price_max_usd": 100.0},
        max_price=250.0,
    )
    assert (tag["label"], tag["origin"]) == ("$100 or less", "stated")


@pytest.mark.parametrize(("message", "history"), [
    # A price mentioned in passing is not a limit (side review, 2026-10-22).
    ("I bought a $250 lamp last time; find me something under $100", ()),
    # A limit the shopper has since lowered does not come back.
    ("Actually, keep it under $100 now", ("Something for my brother under $250",)),
])
def test_only_a_limit_stated_in_this_message_can_widen_the_shoppers_ceiling(
    db: _FakeDB, monkeypatch: pytest.MonkeyPatch, message: str, history: tuple,
) -> None:
    tag = _budget_tag(
        monkeypatch, message=message, history=history,
        reading={"price_max_usd": 100.0}, max_price=250.0,
    )
    assert tag["label"] == "$100 or less"


def test_a_budget_from_an_earlier_message_does_not_widen_this_ones(
    db: _FakeDB, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Her $150 holds for her search; the $300 she wrote for him earlier is not this limit."""
    tag = _budget_tag(
        monkeypatch,
        message="And something for her under $150",
        history=["Under $300 for him"],
        reading={"price_max_usd": 150.0},
        max_price=300.0,
    )
    assert (tag["label"], tag["origin"]) == ("$150 or less", "stated")


def test_anna_under_100_applied_as_99_99_is_not_added_by_pellier(
    db: _FakeDB, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """2026-10-14: the agent passed max_price 99.99 for her "under $100"."""
    tag = _budget_tag(
        monkeypatch,
        message="A housewarming gift for a friend who loves slow mornings. In stock, under $100, "
                "and no candles.",
        reading={"price_max_usd": 100.0},
        max_price=99.99,
    )
    assert tag["label"] == "Under $100"
    assert tag["origin"] != "agent"


def test_a_ceiling_the_shopper_never_wrote_is_added_by_pellier(
    db: _FakeDB, monkeypatch: pytest.MonkeyPatch,
) -> None:
    tag = _budget_tag(
        monkeypatch,
        message="A linen shirt for a hot trip",
        history=["Something for my 3 nieces"],
        reading={"price_max_usd": None},
        max_price=100.0,
    )
    assert (tag["label"], tag["origin"]) == ("$100 or less", "agent")


def test_a_budget_in_words_cannot_be_placed_so_it_carries_no_mark(
    db: _FakeDB, monkeypatch: pytest.MonkeyPatch,
) -> None:
    tag = _budget_tag(
        monkeypatch,
        message="A scarf under fifty dollars",
        reading={"price_max_usd": None},
        max_price=50.0,
    )
    assert tag["origin"] is None


@pytest.mark.parametrize("ceiling", [None, 100.0])
def test_a_carried_budget_keeps_from_earlier(
    db: _FakeDB, monkeypatch: pytest.MonkeyPatch, ceiling: float | None,
) -> None:
    tag = _budget_tag(
        monkeypatch,
        message="What else would go with it for the trip?",
        history=["The Hadley Linen Shirt, in stock, under $100"],
        reading={"price_max_usd": None},
        max_price=ceiling,
        remembered={"price_max_usd": 100.0, "in_stock_only": True},
    )
    assert (tag["label"], tag["origin"]) == ("$100 or less", "carried")


def test_carried_exclusions_name_only_the_values_kept_from_earlier(monkeypatch) -> None:
    active_requirements.remember("sess-c3", {"exclusions": ["candle"], "price_max_usd": 100.0})
    token = active_requirements.bind_turn(
        session_id="sess-c3", message="no watches either",
        conversation_history=[{"role": "user", "content": "no candles, under $100"}],
    )
    try:
        reading, carried = active_requirements.turn_requirements(
            lambda: {"exclusions": ["watch"], "price_max_usd": None}
        )
        assert reading["exclusions"] == ["watch", "candle"]
        assert carried == ["budget", "exclusions"]
        assert active_requirements.carried_exclusions() == ["candle"]
    finally:
        active_requirements.reset_turn(token)
        active_requirements.forget_session("sess-c3")
    assert active_requirements.carried_exclusions() == []


# ---------------------------------------------------------------------------
# The step event and the managed rail
# ---------------------------------------------------------------------------

RESULTS = {"available": True, "rail": "in-process", "product_ids": ["31", "36"], "limits": [], "filters": None}


def test_the_done_step_carries_the_results_beside_builder() -> None:
    steps = TurnSteps()
    steps.running("search_products", {"query": "gift"})
    done = steps.finished(
        "search_products",
        json.dumps({"status": "success", "count": 2, "products": [], "search_plan": {}}),
        evidence={"results": RESULTS},
    )
    assert done["results"] == RESULTS
    assert "results" not in done["builder"]

    failed = steps.finished("search_products", json.dumps({"error": "boom"}), evidence={"results": RESULTS})
    assert failed["status"] == "failed" and "results" not in failed


def test_a_step_without_results_has_no_results_key() -> None:
    steps = TurnSteps()
    done = steps.finished("check_stock", json.dumps({"status": "not_found"}))
    assert "results" not in done


def test_the_managed_step_carries_the_receipts_results() -> None:
    steps = TurnSteps()
    done = steps.managed({"tool": "search_products", "status": "success", "results": RESULTS})
    assert done["results"] == RESULTS


def test_results_from_a_receipt_keep_its_order_and_say_what_it_lacks() -> None:
    receipt = {
        "candidate_product_ids": json.dumps(["1", "3", "2", "4"]),
        "rerank_scores": json.dumps({"1": 0.4, "2": 0.9, "3": 0.8}),
        "citation_ids": json.dumps(["2", "3"]),
        "retrieval_config": json.dumps({"result_ids": ["2", "3", "4"]}),
        "search_plan": json.dumps(
            {"hard_constraints": {"price_max_usd": 100.0, "in_stock_only": True}, "exclusions": ["candle"]}
        ),
    }
    results = results_from_receipt(receipt)
    assert results["product_ids"] == ["2", "3", "4"] and results["count"] == 3
    assert [tag["label"] for tag in results["limits"]] == ["$100 or less", "In stock", "No candles"]
    assert {tag["origin"] for tag in results["limits"]} == {None}
    assert results["filters"] is None and results["note"] == RECEIPT_RESULTS_NOTE
    assert results["rail"] == "gateway-mcp"


def test_a_budget_tag_names_whether_the_ceiling_admits_it() -> None:
    """A $100 ceiling shows a $100.00 item, so its tag cannot say "Under $100"."""
    tags = result_limits(
        {"hard_constraints": {"price_max_usd": 100.0}}, carried=[], shopper_price=100.0,
    )
    assert tags == [{"kind": "budget", "label": "$100 or less", "origin": "stated"}]
    tags = result_limits(
        {"hard_constraints": {"price_max_usd": 99.99}}, carried=[], shopper_price=100.0,
    )
    assert tags == [{"kind": "budget", "label": "Under $100", "origin": "stated"}]


# ---------------------------------------------------------------------------
# The managed grid is the grid the search saved, never the pool re-derived
# ---------------------------------------------------------------------------


def _ratings(db: _FakeDB, rating_of: Dict[int, float], default: float) -> None:
    for row in [*db.vector, *db.fts]:
        row["rating"] = rating_of.get(int(row["product_id"]), default)


def _search_and_its_receipt(
    monkeypatch: pytest.MonkeyPatch, **kwargs: Any
) -> tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    """One in-process search: the model's payload, the turn's evidence (the page's grid and
    its ranking panel), and the receipt row as the managed rail reads it back (every JSON
    column round-tripped)."""
    written: List[Any] = []
    real_params = store_tools.receipt_params

    def spy(receipt: Any) -> List[Any]:
        written.append(receipt)
        return real_params(receipt)

    monkeypatch.setattr(store_tools, "receipt_params", spy)
    parsed, evidence = _search_in_turn(**kwargs)
    assert len(written) == 1, "the search wrote one receipt"
    row = json.loads(json.dumps(written[0].to_row(), default=str))
    return parsed, evidence, row


@pytest.mark.parametrize(
    ("rating_of", "default", "shown"),
    [
        ({}, 4.5, 5),                        # full: nothing below the floor
        ({1: 5.0, 7: 5.0, 16: 5.0}, 3.0, 3),  # partial: three products clear five stars
        ({1: 3.0, 2: 4.9, 3: 4.8}, 4.0, 0),   # empty: the review's five-star case
    ],
)
def test_the_managed_grid_is_exactly_the_local_grid(
    db: _FakeDB, monkeypatch: pytest.MonkeyPatch,
    rating_of: Dict[int, float], default: float, shown: int,
) -> None:
    _ratings(db, rating_of, default)
    min_rating = 5.0 if rating_of else 0.0
    parsed, evidence, receipt = _search_and_its_receipt(
        monkeypatch, query="a vase", limit=5, min_rating=min_rating)
    local = evidence["results"]

    assert parsed["count"] == shown
    managed = results_from_receipt(receipt)
    assert managed["product_ids"] == local["product_ids"]
    assert managed["count"] == local["count"]
    assert managed["note"] == RECEIPT_RESULTS_NOTE
    if min_rating:
        rated = {str(row["product_id"]): row["rating"] for row in [*db.vector, *db.fts]}
        assert all(rated[pid] >= min_rating for pid in managed["product_ids"])
    if not shown:
        assert managed["product_ids"] == [] and managed["count"] == 0


@pytest.mark.parametrize(
    ("rating_of", "default", "shown"),
    [
        ({}, 4.5, 5),                        # full: nothing below the floor
        ({1: 5.0, 7: 5.0, 16: 5.0}, 3.0, 3),  # partial: three products clear five stars
        ({1: 3.0, 2: 4.9, 3: 4.8}, 4.0, 0),   # empty: the review's five-star case
    ],
)
def test_both_ranking_panels_rank_exactly_the_products_on_the_page(
    db: _FakeDB, monkeypatch: pytest.MonkeyPatch,
    rating_of: Dict[int, float], default: float, shown: int,
) -> None:
    _ratings(db, rating_of, default)
    min_rating = 5.0 if rating_of else 0.0
    # Two pool products above the shopper's $100 ceiling: the search sets them aside.
    for row in [*db.vector, *db.fts]:
        if int(row["product_id"]) in (2, 4):
            row["price"] = 150.0
    parsed, evidence, receipt = _search_and_its_receipt(
        monkeypatch, query="a vase", limit=5, min_rating=min_rating)

    local = [row["product_id"] for row in evidence["ranking"]["rows"]]
    managed_payload = ranking_from_receipt(receipt)
    managed = [row["product_id"] for row in managed_payload["rows"]]
    assert managed == local
    assert OLDER_RECEIPT_RANKING_NOTE not in managed_payload["note"]
    grid = evidence["results"]["product_ids"]
    assert local == grid[: len(local)], "the panel ranks the page's products, in its order"
    cards = [product["productId"] for product in parsed["products"]]
    assert local[: len(cards)] == cards
    assert not {"2", "4"} & set(local)
    if not shown:
        assert local == []


def test_an_older_receipt_without_a_saved_ranking_says_its_order_is_rebuilt() -> None:
    receipt = {
        "candidate_product_ids": json.dumps(["1", "3", "2", "4"]),
        "rerank_scores": json.dumps({"1": 0.4, "2": 0.9, "3": 0.8}),
        "citation_ids": json.dumps(["2", "3"]),
        "retrieval_config": json.dumps({"search_method": "hybrid+rerank"}),
    }
    ranking = ranking_from_receipt(receipt)
    assert [row["product_id"] for row in ranking["rows"]] == ["2", "3", "1", "4"]
    assert OLDER_RECEIPT_RANKING_NOTE in ranking["note"]


def test_an_older_receipt_without_a_saved_grid_says_its_order_is_rebuilt() -> None:
    receipt = {
        "candidate_product_ids": json.dumps(["1", "3", "2", "4"]),
        "rerank_scores": json.dumps({"1": 0.4, "2": 0.9, "3": 0.8}),
        "citation_ids": json.dumps(["2", "3"]),
        "retrieval_config": json.dumps({"search_method": "hybrid+rerank"}),
        "search_plan": json.dumps({}),
    }
    results = results_from_receipt(receipt)
    assert results["product_ids"] == ["2", "3", "1", "4"]
    assert results["note"] == f"{RECEIPT_RESULTS_NOTE}. {OLDER_RECEIPT_RESULTS_NOTE}"


def test_a_saved_empty_grid_stays_empty() -> None:
    receipt = {
        "candidate_product_ids": json.dumps(["1", "3"]),
        "citation_ids": json.dumps([]),
        "retrieval_config": json.dumps({"result_ids": []}),
        "search_plan": json.dumps({}),
    }
    results = results_from_receipt(receipt)
    assert results["product_ids"] == [] and results["count"] == 0
    assert results["note"] == RECEIPT_RESULTS_NOTE
