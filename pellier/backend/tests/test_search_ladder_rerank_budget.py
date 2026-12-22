"""The search ladder never pays the reranker for a pool the next rung will replace."""

from __future__ import annotations

from typing import Any, Dict, List, Sequence

import pytest

from services import store_tools
from services.search_plan import build_plan

LIMIT = 5
RELAXED_POOL = 8


def _row(pid: int) -> Dict[str, Any]:
    return {
        "product_id": pid, "name": f"Vase {pid}", "brand": "Pellier", "color": "Ivory",
        "description": "A vase", "img_url": f"/p/{pid}.webp", "category": "Home",
        "price": 40, "rating": 4.5, "reviews": 10, "badge": None, "tags": ["home"],
        "materials": ["ceramic"], "quantity": 5, "updated_at": None, "similarity": 0.9,
    }


class _Ladder:
    """Serves the strict pool first and the relaxed pool second, and counts rerank batches."""

    def __init__(self, strict: int) -> None:
        self.pools = [[_row(i) for i in range(1, strict + 1)],
                      [_row(i) for i in range(101, 101 + RELAXED_POOL)]]
        self.rung = -1
        self.batches: List[int] = []

    def run(self, sql: str, params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        if "query_embedding" not in sql:
            return []
        self.rung += 1
        return [dict(row) for row in self.pools[self.rung]]

    def rerank(self, *, query: str, documents: List[str], top_n: int) -> List[Dict[str, Any]]:
        self.batches.append(len(documents))
        return [{"index": i, "relevance_score": 1.0 - 0.01 * i} for i in range(len(documents))]


def _search(
    ladder: _Ladder, *, relax: bool = True, limit: int = LIMIT,
) -> store_tools.SearchExecution:
    plan = build_plan("a vase", {"tags": ["home"], "soft_signal": "a vase"}, top_k=LIMIT)
    assert plan.soft.tags and len(plan.relaxation_ladder()) == 2
    return store_tools.run_search_plan(
        ladder.run, plan=plan, query="a vase", limit=limit, embed=lambda text: [0.1, 0.2],
        rerank=ladder.rerank, config=dict(store_tools.DEFAULT_RETRIEVAL_CONFIG), relax=relax,
    )


@pytest.mark.parametrize(
    ("strict", "batches", "eligible", "ids"),
    [
        (0, [8], [0, 8], list(range(101, 106))),
        (4, [8], [4, 8], list(range(101, 106))),
        (5, [5], [5], list(range(1, 6))),
    ],
)
def test_a_pool_the_next_rung_replaces_is_never_scored(
    strict: int, batches: List[int], eligible: List[int], ids: List[int]
) -> None:
    ladder = _Ladder(strict)
    execution = _search(ladder)

    assert ladder.batches == batches
    assert [row["product_id"] for row in execution.returned] == ids
    assert [attempt["eligible"] for attempt in execution.attempts] == eligible
    # What the retrieval receipt records: the shown rung was scored, and every stage name
    # still appears. Only the rerank latency of a pool nobody scored is gone.
    assert execution.search_method == store_tools.SEARCH_METHOD_HYBRID_RERANK
    assert all(row["rerank_score"] is not None for row in execution.returned)
    assert set(execution.latency_breakdown()) == {
        store_tools.STAGE_EMBED, store_tools.STAGE_HYBRID,
        store_tools.STAGE_RERANK, store_tools.STAGE_ELIGIBILITY,
    }


def test_without_relaxation_a_short_pool_is_still_scored() -> None:
    ladder = _Ladder(4)
    execution = _search(ladder, relax=False)

    assert ladder.batches == [4]
    assert [row["product_id"] for row in execution.returned] == [1, 2, 3, 4]


def test_a_limit_above_the_rerank_pool_keeps_the_preferences_a_full_pool_met() -> None:
    """The pool holds 15, so 20 can never come back: that is not a short strict pass."""
    ladder = _Ladder(20)
    execution = _search(ladder, limit=20)

    assert ladder.batches == [store_tools.DEFAULT_RERANK_POOL_K]
    assert len(execution.returned) == store_tools.DEFAULT_RERANK_POOL_K
    assert execution.relaxation_steps == [] and execution.plan.soft.tags
