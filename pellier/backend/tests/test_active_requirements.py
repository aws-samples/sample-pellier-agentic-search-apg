"""The shopper's limits carry across follow-up turns on the in-process rail.

Anna asks for "in stock, under $100, no candles"; her follow-up states none of
that and must still get it. A follow-up overrides only what it states, an
explicit release clears a limit, a new conversation starts clean, the set is
keyed by the verified principal and the session together, only the shopper's
own words are remembered, and ``browse_department`` applies the active limits
as ``search_products`` does. No model and no database: the extractor is a
stand-in and the SQL runner records what it was asked.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

import services.agent_tools as agent_tools
from services import active_requirements, tool_evidence
from services.active_requirements import ActiveRequirements, merge, remember
from services.turn_identity import shopper_words_var

FIRST = {
    "price_max_usd": 100.0, "in_stock_only": True, "exclusions": ["candle"],
    "required_categories": [], "tags": [], "soft_signal": "housewarming gift",
    "extraction_status": "parsed", "lifted": [],
}
NOTHING_STATED = {
    "price_max_usd": None, "in_stock_only": False, "exclusions": [],
    "required_categories": [], "tags": [], "soft_signal": "small kitchen",
    "extraction_status": "parsed", "lifted": [],
}
SHOPPER = active_requirements.SOURCE_SHOPPER
ANNA = ActiveRequirements(
    price_max_usd=100.0, in_stock_only=True, exclusions=("candle",),
    sources={"budget": SHOPPER, "stock": SHOPPER, "exclusions": SHOPPER},
)

# Ordinary follow-ups that resemble a release and must keep every limit.
ORDINARY_FOLLOW_UPS = (
    "Show me anything else for the kitchen",
    "any price range you would suggest?",
    "no limits on color please",
    "show me anything similar",
    "which of those for a small kitchen?",
)

# A release phrase inside a negation keeps the limit it names.
NEGATED_RELEASES = (
    "don't ignore my budget",
    "please do not drop the price limit",
    "I would rather not include sold out items",
)


@pytest.fixture(autouse=True)
def _clean_sessions():
    active_requirements.forget_session("sess-anna")
    yield
    active_requirements.forget_session("sess-anna")


# ---------------------------------------------------------------------------
# The merge rule
# ---------------------------------------------------------------------------


def test_a_follow_up_keeps_the_limits() -> None:
    merged, carried = merge(NOTHING_STATED, before=ANNA, message="Which of those for a small kitchen?")
    assert merged["price_max_usd"] == 100.0
    assert merged["in_stock_only"] is True
    assert merged["exclusions"] == ["candle"]
    assert carried == ["budget", "stock", "exclusions"]


def test_an_override_changes_only_the_stated_limit() -> None:
    stated = {**NOTHING_STATED, "price_max_usd": 80.0}
    merged, carried = merge(stated, before=ANNA, message="Something under $80 instead")
    assert merged["price_max_usd"] == 80.0
    assert merged["in_stock_only"] is True and merged["exclusions"] == ["candle"]
    assert carried == ["stock", "exclusions"]

    added = {**NOTHING_STATED, "exclusions": ["wool"]}
    merged, carried = merge(added, before=ANNA, message="And nothing in wool")
    assert merged["exclusions"] == ["wool", "candle"]
    assert carried == ["budget", "stock", "exclusions"]


def test_an_explicit_reset_clears_the_stated_limit() -> None:
    merged, carried = merge(NOTHING_STATED, before=ANNA, message="Ignore my budget, what else?")
    assert merged["price_max_usd"] is None
    assert merged["in_stock_only"] is True and merged["exclusions"] == ["candle"]
    assert carried == ["stock", "exclusions"]

    # "Show me anything" is the extractor's call, reported as ``all``.
    everything = {**NOTHING_STATED, "lifted": ["all"]}
    merged, carried = merge(everything, before=ANNA, message="Show me anything")
    assert merged["price_max_usd"] is None and merged["in_stock_only"] is False
    assert merged["exclusions"] == [] and carried == []

    # The extractor can release one excluded value too.
    lifted = {**NOTHING_STATED, "lifted": ["candle"]}
    merged, carried = merge(lifted, before=ANNA, message="Candles are fine now")
    assert merged["exclusions"] == [] and carried == ["budget", "stock"]
    assert "lifted" not in merged


def test_the_reset_floor_reads_only_explicit_named_releases() -> None:
    resets = active_requirements.explicit_resets
    assert resets("ignore my budget") == {"budget"}
    assert resets("forget the budget, what would you pick?") == {"budget"}
    assert resets("drop the price limit") == {"budget"}
    assert resets("no price limit this time") == {"budget"}
    assert resets("in stock or not, I just want the mugs") == {"stock"}
    assert resets("include sold out ones too") == {"stock"}
    assert resets("it doesn't have to be in stock") == {"stock"}
    assert resets("candles are fine now") == {"candle"}
    for message in ("show me anything", "anything goes", "no limits", "any price"):
        assert resets(message) == set(), message


@pytest.mark.parametrize("message", ORDINARY_FOLLOW_UPS + NEGATED_RELEASES)
def test_an_ordinary_follow_up_keeps_every_limit(message: str) -> None:
    assert active_requirements.explicit_resets(message) == set()
    merged, carried = merge(NOTHING_STATED, before=ANNA, message=message)
    assert merged["price_max_usd"] == 100.0
    assert merged["in_stock_only"] is True
    assert merged["exclusions"] == ["candle"]
    assert carried == ["budget", "stock", "exclusions"]


def test_a_negation_blocks_only_the_release_it_sits_on() -> None:
    resets = active_requirements.explicit_resets
    assert resets("I would not say candles are fine now") == set()
    assert resets("no, don't ignore my budget") == set()
    # The negation belongs to the clause before the comma, not to the release.
    assert resets("I'm not sure, ignore my budget") == {"budget"}
    # The stock floor's own negation is the release, not a guard against it.
    assert resets("it does not have to be in stock") == {"stock"}


def test_a_follow_up_read_from_the_latest_message_alone_carries_the_rest() -> None:
    """The extractor reads only the latest message, so a follow-up that states no
    limit reads as nothing stated and every earlier limit is reported as carried;
    "make it under $50" overrides the budget alone."""
    remember("sess-anna", FIRST)
    history = [{"role": "user", "content": "in stock, under $100, no candles"}]

    token = active_requirements.bind_turn(
        session_id="sess-anna", message="which of those for a small kitchen?", conversation_history=history,
    )
    try:
        merged, carried = active_requirements.turn_requirements(lambda: dict(NOTHING_STATED))
    finally:
        active_requirements.reset_turn(token)
    assert merged["price_max_usd"] == 100.0 and merged["in_stock_only"] is True
    assert merged["exclusions"] == ["candle"]
    assert carried == ["budget", "stock", "exclusions"]

    token = active_requirements.bind_turn(
        session_id="sess-anna", message="make it under $50", conversation_history=history,
    )
    try:
        merged, carried = active_requirements.turn_requirements(
            lambda: {**NOTHING_STATED, "price_max_usd": 50.0, "soft_signal": "gift"}
        )
    finally:
        active_requirements.reset_turn(token)
    assert merged["price_max_usd"] == 50.0 and merged["in_stock_only"] is True
    assert merged["exclusions"] == ["candle"]
    assert carried == ["stock", "exclusions"]


def test_a_restated_value_reads_as_stated_not_carried() -> None:
    restated = {**NOTHING_STATED, "price_max_usd": 100.0}
    merged, carried = merge(restated, before=ANNA, message="still under $100 please")
    assert merged["price_max_usd"] == 100.0
    assert carried == ["stock", "exclusions"]

    no_candles = {**NOTHING_STATED, "exclusions": ["candle"]}
    merged, carried = merge(no_candles, before=ANNA, message="and still no candles")
    assert merged["exclusions"] == ["candle"]
    assert carried == ["budget", "stock"]


def test_a_new_conversation_starts_clean() -> None:
    remember("sess-anna", FIRST)
    assert active_requirements.active("sess-anna") == ANNA
    token = active_requirements.bind_turn(session_id="sess-anna", message="hi", conversation_history=[])
    try:
        assert active_requirements.active("sess-anna").is_empty()
        merged, carried = active_requirements.turn_requirements(lambda: dict(NOTHING_STATED))
        assert carried == []
        assert merged == {key: value for key, value in NOTHING_STATED.items() if key != "lifted"}
    finally:
        active_requirements.reset_turn(token)


def test_the_active_set_is_keyed_by_principal_and_session() -> None:
    remember("sess-anna", FIRST, principal="sub-anna")
    assert active_requirements.active("sess-anna", "sub-anna") == ANNA
    assert active_requirements.active("sess-anna").is_empty()
    assert active_requirements.active("sess-anna", "sub-theo").is_empty()

    # The same session id under another verified principal starts clean, and
    # the earlier principal's limits are gone with it.
    history = [{"role": "user", "content": "in stock, under $100, no candles"}]
    token = active_requirements.bind_turn(
        session_id="sess-anna", principal="sub-theo", message="and for me?", conversation_history=history,
    )
    try:
        merged, carried = active_requirements.turn_requirements(lambda: dict(NOTHING_STATED))
        assert carried == [] and merged["price_max_usd"] is None
        assert active_requirements.active("sess-anna", "sub-anna").is_empty()
    finally:
        active_requirements.reset_turn(token)


def test_the_turns_reading_becomes_the_active_set_with_its_source() -> None:
    reading = {**FIRST, "required_categories": ["Home"]}
    kept = remember("sess-anna", reading)
    assert kept == ActiveRequirements(
        100.0, True, ("candle",), ("Home",),
        sources={"budget": SHOPPER, "stock": SHOPPER, "exclusions": SHOPPER, "department": SHOPPER},
    )
    assert kept.kinds() == ("budget", "stock", "exclusions", "department")
    assert remember("sess-anna", NOTHING_STATED) == ActiveRequirements()


# ---------------------------------------------------------------------------
# Whether the shopper ever wrote a value: every message, normalized
# ---------------------------------------------------------------------------


def _never_said(kind: str, value: Any, *, message: str, history: tuple = ()) -> bool:
    token = active_requirements.bind_turn(
        session_id="sess-words", message=message,
        conversation_history=[{"role": "user", "content": text} for text in history]
        + [{"role": "assistant", "content": "Under $40 is a good place to start."}],
    )
    try:
        return active_requirements.shopper_never_said(kind, value)
    finally:
        active_requirements.reset_turn(token)
        active_requirements.forget_session("sess-words")


def test_a_budget_compares_as_a_normalized_number_in_every_shopper_message() -> None:
    message = "Something under $1,200, or 2k at most; the scarf about 99.50"
    assert not _never_said("budget", 1200.0, message=message)
    assert not _never_said("budget", 2000, message=message)
    assert not _never_said("budget", 99.5, message=message)
    assert _never_said("budget", 150.0, message=message)
    # An earlier message counts; the assistant's words never do.
    assert not _never_said("budget", 300.0, message="and for her?", history=("Under $300 for him",))
    assert _never_said("budget", 40.0, message="and for her?", history=("Under $300 for him",))


def test_a_ceiling_a_cent_under_a_written_budget_was_said() -> None:
    # "under $100" applied as at most $99.99 is the same limit, not a new one.
    assert not _never_said("budget", 99.99, message="In stock, $100 or less, and no candles.")
    assert _never_said("budget", 99.0, message="In stock, $100 or less, and no candles.")


def test_an_excluded_value_compares_as_a_word_singular_or_plural() -> None:
    assert not _never_said("exclusions", "wool", message="a shirt, no wool please")
    assert not _never_said("exclusions", "candle", message="and for her?", history=("no candles",))
    assert _never_said("exclusions", "watch", message="no candles")


def test_what_cannot_be_decided_is_never_called_unsaid() -> None:
    # An amount written in words, a kind with no value to compare, and no turn.
    assert not _never_said("budget", 50.0, message="something under fifty dollars")
    assert not _never_said("stock", True, message="anything")
    assert not _never_said("budget", "a lot", message="anything")
    assert not active_requirements.shopper_never_said("budget", 150.0)


# ---------------------------------------------------------------------------
# Through the tools: one reading per turn, both tools apply it, only the
# shopper's words are remembered
# ---------------------------------------------------------------------------


class _Run:
    """Records every statement and returns one row the browse query shapes."""

    def __init__(self) -> None:
        self.calls: List[tuple[str, tuple[Any, ...]]] = []

    def __call__(self, sql: str, params: Any = ()) -> List[Dict[str, Any]]:
        self.calls.append((sql, tuple(params)))
        if "FROM pellier.product_catalog" in sql and "LIKE" in sql:
            return [{"productId": "31", "name": "Stoneware Pour-Over Set", "brand": "Pellier",
                     "color": "Ash gray", "price": 58, "rating": 4.9, "reviews": 134,
                     "category": "Kitchen and table", "imgUrl": "/p.webp", "badge": None,
                     "tags": '["ceramic","slow","home"]'}]
        return []


def _bind(monkeypatch: pytest.MonkeyPatch, *, reading: Dict[str, Any], history: list, message: str):
    """Bind one turn whose extractor returns ``reading``; returns the runner and the readings made."""
    readings: List[str] = []

    def _read(_query: str) -> Dict[str, Any]:
        readings.append(_query)
        return dict(reading)

    monkeypatch.setattr(agent_tools, "_extract_query_structure", _read)
    monkeypatch.setattr(agent_tools, "_db_service", object())
    run = _Run()
    monkeypatch.setattr(agent_tools, "_run_sql", run)
    token = active_requirements.bind_turn(
        session_id="sess-anna", message=message, conversation_history=history,
    )
    words = shopper_words_var.set(message)
    return run, readings, (token, words)


def _unbind(bound) -> None:
    token, words = bound
    shopper_words_var.reset(words)
    active_requirements.reset_turn(token)


@pytest.fixture
def follow_up_turn(monkeypatch: pytest.MonkeyPatch):
    """Anna's second turn: the first reading is active, the extractor reads nothing new."""
    remember("sess-anna", FIRST)
    run, readings, bound = _bind(
        monkeypatch,
        reading=NOTHING_STATED,
        history=[{"role": "user", "content": "in stock, under $100, no candles"}],
        message="Which of those would you pick for a small kitchen?",
    )
    yield run, readings
    _unbind(bound)


def _spy_search(monkeypatch: pytest.MonkeyPatch, plan: Dict[str, Any]) -> Dict[str, Any]:
    """Stand in for the pipeline: record the kwargs, return a result with ``plan``."""
    from services import store_tools

    seen: Dict[str, Any] = {}

    def spy(_run: Any, **kwargs: Any) -> Dict[str, Any]:
        seen.update(kwargs)
        return {"status": "success", "count": 0, "products": [], "search_plan": plan}

    monkeypatch.setattr(store_tools, "search_products", spy)
    import services.embeddings as embeddings_module
    import services.rerank as rerank_module

    monkeypatch.setattr(
        embeddings_module, "EmbeddingService",
        lambda *a, **k: SimpleNamespace(embed_query=lambda _q: [0.0]),
    )
    monkeypatch.setattr(
        rerank_module, "get_rerank_service", lambda: SimpleNamespace(rerank=lambda **_k: []),
    )
    return seen


def test_browse_department_applies_the_active_limits(follow_up_turn) -> None:
    run, readings = follow_up_turn
    channel = tool_evidence.open_channel()
    try:
        parsed = json.loads(agent_tools.browse_department.__wrapped__(department="Kitchen and table"))
        evidence = tool_evidence.take("browse_department")
    finally:
        tool_evidence.close_channel(channel)

    sql, params = run.calls[0]
    assert "price <= %s" in sql and "quantity > 0" in sql and "NOT (tags ?| %s OR materials ?| %s)" in sql
    # In a turn the one read fetches the page grid's rows too; the model still reads five.
    assert params == ("%kitchen and table%", 100.0, ["candle"], ["candle"], 30)
    assert parsed["count"] == 1
    assert parsed["search_plan"]["hard_constraints"]["in_stock_only"] is True
    assert parsed["search_plan"]["exclusions"] == ["candle"]
    assert evidence["requirements"] == {"carried": ["budget", "stock", "exclusions"]}
    assert evidence["results"]["product_ids"] == ["31"]
    assert [(tag["label"], tag["origin"]) for tag in evidence["results"]["limits"]] == [
        ("$100 or less", "carried"), ("In stock", "carried"), ("No candles", "carried"),
    ]
    assert len(readings) == 1


def test_outside_a_turn_browse_reads_no_requirements(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_tools, "_db_service", object())
    run = _Run()
    monkeypatch.setattr(agent_tools, "_run_sql", run)
    monkeypatch.setattr(agent_tools, "_extract_query_structure", lambda _q: pytest.fail("read outside a turn"))
    parsed = json.loads(agent_tools.browse_department.__wrapped__(department="Home", limit=3))
    sql, params = run.calls[0]
    assert "price <=" not in sql and "quantity > 0" not in sql
    assert params == ("%home%", 3)
    assert parsed["hard_constraints_enforced"] == []


def test_search_and_browse_share_one_reading_in_a_turn(follow_up_turn, monkeypatch) -> None:
    run, readings = follow_up_turn
    seen = _spy_search(monkeypatch, {
        "hard_constraints": {"price_max_usd": 100.0, "in_stock_only": True, "categories": []},
        "exclusions": ["candle"],
    })

    agent_tools.search_products.__wrapped__(query="small kitchen")
    agent_tools.browse_department.__wrapped__(department="Kitchen and table")

    assert seen["extracted"]["price_max_usd"] == 100.0
    assert seen["extracted"]["in_stock_only"] is True
    assert seen["extracted"]["exclusions"] == ["candle"]
    assert len(readings) == 1, "the shopper's words are read once per turn"
    assert "quantity > 0" in run.calls[-1][0]


def test_a_model_chosen_max_price_is_never_carried_as_the_shoppers_limit(monkeypatch) -> None:
    """The agent's ``max_price`` argument shapes one search; the shopper's words are what carry."""
    # Turn 1: the shopper named no budget; the model passed max_price=50.
    _, _, bound = _bind(monkeypatch, reading=NOTHING_STATED, history=[], message="a housewarming gift")
    try:
        seen = _spy_search(monkeypatch, {
            "hard_constraints": {"price_max_usd": 50.0, "in_stock_only": False, "categories": []},
            "exclusions": [],
        })
        agent_tools.search_products.__wrapped__(query="housewarming gift", max_price=50)
        assert seen["max_price"] == 50
    finally:
        _unbind(bound)
    assert active_requirements.active("sess-anna").is_empty()

    # Turn 1 again: the shopper said "under $100"; the model still passed 50.
    _, _, bound = _bind(monkeypatch, reading=FIRST, history=[], message="a gift under $100, in stock, no candles")
    try:
        _spy_search(monkeypatch, {
            "hard_constraints": {"price_max_usd": 50.0, "in_stock_only": True, "categories": []},
            "exclusions": ["candle"],
        })
        agent_tools.search_products.__wrapped__(query="housewarming gift", max_price=50)
    finally:
        _unbind(bound)
    kept = active_requirements.active("sess-anna")
    assert kept.price_max_usd == 100.0
    assert kept.sources == {"budget": SHOPPER, "stock": SHOPPER, "exclusions": SHOPPER}


def test_an_agent_chosen_browse_keeps_the_shoppers_required_department(monkeypatch) -> None:
    """Kitchen only, then the agent browses Home on its own: the requirement holds (review, 2026-10-22)."""
    remember("sess-anna", {**FIRST, "required_categories": ["Kitchen and table"]})
    run, _, bound = _bind(
        monkeypatch,
        reading=NOTHING_STATED,
        history=[{"role": "user", "content": "Kitchen and table only, under $100, in stock, no candles"}],
        message="anything else you would suggest?",
    )
    try:
        parsed = json.loads(agent_tools.browse_department.__wrapped__(department="Home"))
    finally:
        _unbind(bound)
    assert parsed["search_plan"]["hard_constraints"]["categories"] == ["Kitchen and table"]
    assert "category in Kitchen and table" in parsed["hard_constraints_enforced"]
    sql, params = run.calls[0]
    assert params[0] == "%home%" and ["Kitchen and table"] in params
    assert "Kitchen and table" in parsed["constraint_notice"]
    assert "Home" in parsed["constraint_notice"]


def test_a_browse_inside_the_required_department_keeps_it_and_says_nothing(monkeypatch) -> None:
    remember("sess-anna", {**FIRST, "required_categories": ["Kitchen and table"]})
    run, _, bound = _bind(
        monkeypatch,
        reading=NOTHING_STATED,
        history=[{"role": "user", "content": "Kitchen and table only"}],
        message="show me the best ones",
    )
    try:
        parsed = json.loads(agent_tools.browse_department.__wrapped__(department="Kitchen"))
    finally:
        _unbind(bound)
    assert parsed["search_plan"]["hard_constraints"]["categories"] == ["Kitchen and table"]
    assert "constraint_notice" not in parsed


def test_browse_keeps_a_shopper_stated_department(monkeypatch) -> None:
    """"Home only" survives a later browse of another department."""
    remember("sess-anna", {**FIRST, "required_categories": ["Home"]})
    run, _, bound = _bind(
        monkeypatch,
        reading=NOTHING_STATED,
        history=[{"role": "user", "content": "Home only, under $100, in stock, no candles"}],
        message="what is good in Kitchen and table?",
    )
    try:
        parsed = json.loads(agent_tools.browse_department.__wrapped__(department="Kitchen and table"))
    finally:
        _unbind(bound)
    # The browsed department is the LIKE predicate; the stated one is not
    # applied on top of it, and it stays in force for the next search.
    assert parsed["search_plan"]["hard_constraints"]["categories"] == []
    assert run.calls[0][1] == ("%kitchen and table%", 100.0, ["candle"], ["candle"], 5)
    assert active_requirements.active("sess-anna").categories == ("Home",)


@pytest.mark.parametrize(
    ("message", "department", "named"),
    [
        ("Kitchen and table only, for a housewarming gift for a new homeowner", "Home", False),
        ("Kitchen and table only. No Home products, please.", "Home", False),
        ("Kitchen and table only, nothing from Home", "Home", False),
        ("Kitchen and table only, without anything from Home", "Home", False),
        ("Now show me what is good in Home", "Home", True),
        ("Any Home pieces under $80?", "Home", True),
        ("Something for the tables, please", "Kitchen and table", True),
    ],
)
def test_only_a_department_the_shopper_asks_for_counts_as_named(
    message: str, department: str, named: bool,
) -> None:
    """A word that only starts with the department's name, or a refused department, is no ask."""
    token = active_requirements.bind_turn(
        session_id="sess-anna", message=message, conversation_history=[],
    )
    try:
        assert active_requirements.shopper_named_department(department) is named
    finally:
        active_requirements.reset_turn(token)


def _ceiling(message: str, history: list, *, reading: dict | None = None) -> float | None:
    token = active_requirements.bind_turn(
        session_id="sess-ceiling", message=message, conversation_history=history,
    )
    try:
        if reading is not None:
            active_requirements.current_turn().reading = reading
        return active_requirements.turn_ceiling()
    finally:
        active_requirements.reset_turn(token)


@pytest.mark.parametrize(("message", "history", "expected"), [
    ("a lamp under $1,000", [], 1000.0),
    ("anything below $2,500.50", [], 2500.5),
    ("Ignore my budget, show me gifts", [{"role": "user", "content": "gifts under $30"}], None),
    ("show me more", [{"role": "user", "content": "gifts under $30"},
                      {"role": "user", "content": "forget the budget"}], None),
    ("show me more", [{"role": "user", "content": "gifts under $30"}], 30.0),
    ("Which one should I choose? Compare the two options.",
     [{"role": "user", "content": "Keep it under $100 and in stock."},
      {"role": "assistant", "content": "The candle and incense holder."}], 100.0),
])
def test_the_card_ceiling_without_a_search_reads_the_shoppers_words(
    message: str, history: list, expected: float | None,
) -> None:
    """No catalog tool read this turn: the ceiling in force, as the module's own merge keeps it."""
    active_requirements.forget_session("sess-ceiling")
    assert _ceiling(message, history) == expected


def test_the_card_ceiling_is_the_plans_once_a_catalog_tool_read_the_turn() -> None:
    """The plan's merged reading wins over any reading of the words: one budget per turn."""
    history = [{"role": "user", "content": "gifts under $30"}]
    assert _ceiling("show me more", history, reading={"price_max_usd": None}) is None
    assert _ceiling("show me more", history, reading={"price_max_usd": 45}) == 45.0


def test_a_turn_without_a_search_keeps_a_released_budget_released() -> None:
    """A release said in a turn no catalog tool read still holds for the next planned search."""
    active_requirements.forget_session("sess-ceiling")
    active_requirements.remember("sess-ceiling", {"price_max_usd": 30.0})
    token = active_requirements.bind_turn(
        session_id="sess-ceiling", message="forget the budget",
        conversation_history=[{"role": "user", "content": "gifts under $30"}],
    )
    try:
        active_requirements.remember_turn()
    finally:
        active_requirements.reset_turn(token)
    assert active_requirements.active("sess-ceiling").price_max_usd is None


@pytest.mark.parametrize(("message", "price"), [
    ("thanks", 50.0), ("is the mug in stock?", 50.0), ("under $40 please", 40.0),
])
def test_a_turn_without_a_search_keeps_every_other_requirement(message: str, price: float) -> None:
    """Only the budget is read from the words; stock, exclusions and department stay as stated."""
    active_requirements.forget_session("sess-ceiling")
    active_requirements.remember("sess-ceiling", {
        "price_max_usd": 50, "in_stock_only": True, "exclusions": ["candle"],
        "required_categories": ["kitchen"],
    })
    token = active_requirements.bind_turn(
        session_id="sess-ceiling", message=message,
        conversation_history=[{"role": "user", "content": "kitchen gifts under $50, in stock"}],
    )
    try:
        active_requirements.remember_turn()
    finally:
        active_requirements.reset_turn(token)
    kept = active_requirements.active("sess-ceiling")
    assert (kept.price_max_usd, kept.in_stock_only, kept.exclusions, kept.categories) == (
        price, True, ("candle",), ("kitchen",))


@pytest.mark.parametrize(("message", "limits"), [
    ("Can the Hadley shirt arrive within 3 days?", []),
    ("can I return it within 30 days", []),
    ("does it ship within 3-5 business days", []),
    ("a table for up to 8 people", []),
    ("a vase under 12 inches", []),
    ("a shelf under 12-inch", []),
    ("nothing under $100 please", []),
    ("no less than $150", []),
    ("it shouldn\u2019t be under $80", []),
    ("under 100 in stock", [100.0]),
    ("why not under $50?", [50.0]),
    ("Why not keep it under $80?", [80.0]),
    ("Is there nothing under $100?", [100.0]),
    ("under 100 am I right", [100.0]),
    ('a "gift under 100"', [100.0]),
    ('a vase under 12" tall', []),
    ("no more than $100", [100.0]),
    ("keep it under $40. How many are in Brooklyn?", [40.0]),
    ("arrives within 3 days, under $50", [50.0]),
    ("up to $1,200", [1200.0]),
    ("under 2k", [2000.0]),
    ("$300 or less", [300.0]),
])
def test_only_a_price_written_as_a_ceiling_is_a_budget(message: str, limits: list) -> None:
    assert active_requirements._stated_limits(message) == limits


@pytest.mark.parametrize("message", [
    "please don\u2019t ignore my budget",
    "I don't want you to ignore my budget",
    "I don\u2019t want you to ignore my budget",
])
def test_a_negated_release_keeps_the_budget_however_it_is_typed(message: str) -> None:
    assert active_requirements.explicit_resets(message) == set()


@pytest.mark.parametrize(("message", "lifted"), [
    ("Actually candles are fine now", {"candle"}),
    ("ok candles are fine", {"candle"}),
    ("no candles are fine", set()),
    ("I don't mind if you forget the budget", {"budget"}),
    ("it's not a must so drop the budget", {"budget"}),
    ("it doesn\u2019t have to be in stock", {"stock"}),
])
def test_a_value_is_allowed_again_after_a_leading_filler_word(message: str, lifted: set) -> None:
    assert active_requirements.explicit_resets(message) == lifted


def test_a_budget_survives_a_turn_the_extractor_could_not_read() -> None:
    """The words state the ceiling outright, so it filters this search and the next one."""
    failed = {"extraction_status": "extraction_failed", "soft_signal": "gifts"}
    active_requirements.forget_session("sess-anna")
    token = active_requirements.bind_turn(
        session_id="sess-anna", message="gifts under $50", conversation_history=[])
    try:
        reading, _ = active_requirements.turn_requirements(lambda: dict(failed))
        active_requirements.remember_turn()
    finally:
        active_requirements.reset_turn(token)
    assert reading["price_max_usd"] == 50.0 and reading["extraction_status"] == "extraction_failed"
    assert active_requirements.active("sess-anna").price_max_usd == 50.0


def test_an_exclusion_the_catalog_cannot_check_is_admitted_on_follow_ups_too() -> None:
    """"Nothing scented" was admitted once, then dropped as if a later search had checked it."""
    kept = remember("sess-anna", {**FIRST, "unsupported_exclusions": ["Nothing  scented"]})
    assert kept.unsupported == ("nothing scented",)

    follow_up, _ = merge(NOTHING_STATED, before=kept, message="something smaller?")
    assert follow_up["unsupported_exclusions"] == ["nothing scented"]
    again = remember("sess-anna", follow_up)
    assert again.unsupported == ("nothing scented",)

    for release in ("scented is fine now", "you can show scented ones", "forget the exclusions"):
        released, _ = merge(NOTHING_STATED, before=again, message=release)
        assert "unsupported_exclusions" not in released, release
    restated, _ = merge({**NOTHING_STATED, "unsupported_exclusions": ["nothing scented"]},
                        before=again, message="still nothing scented, please")
    assert restated["unsupported_exclusions"] == ["nothing scented"]
    kept_still, _ = merge(NOTHING_STATED, before=again, message="don't forget the exclusions")
    assert kept_still["unsupported_exclusions"] == ["nothing scented"]
    cleared, _ = merge({**NOTHING_STATED, "lifted": ["all"]}, before=again, message="start over")
    assert "unsupported_exclusions" not in cleared
