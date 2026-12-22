"""The managed rail speaks the same step contract, ignores the skill mode field,
and shows only the skills the Runtime reported."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

import pytest
from fastapi.testclient import TestClient

import app as app_module
import services.agentcore_memory as memory_module
import services.agentcore_runtime as runtime_module
import services.evidence_spans as evidence_spans
from services.agentcore_runtime import ManagedRuntimeResult


def _events(body: str) -> List[Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    for line in body.splitlines():
        if line.startswith("data: "):
            events.append(json.loads(line[len("data: "):]))
    return events


# What the Runtime reports it loaded. The app renders this; it asserts nothing.
RUNTIME_SKILLS = [
    {"name": "care-and-returns", "display_name": "The Care Card",
     "path": "skills/care-and-returns/SKILL.md", "loaded": "fixed"},
    {"name": "evidence", "display_name": "The Proof Counter",
     "path": "skills/evidence/SKILL.md", "loaded": "fixed"},
]


def _support_result(skills: List[Dict[str, Any]]) -> ManagedRuntimeResult:
    return ManagedRuntimeResult(
        response="Your ticket about the chipped bowl is open.",
        products=[],
        rail="gateway-mcp",
        intent="support",
        specialist="support",
        model="global.anthropic.claude-opus-5-5",
        tool_calls=[
            {
                "id": "tool-1",
                "tool": "get_tickets",
                "status": "success",
                "duration_ms": 90,
                "input": {"limit": 5},
                "result": {"product_count": 0, "status": "success", "count": 2},
                "finding": "1 open ticket, 1 closed",
                "customer_scope": "server",
                "requested_other_customer": True,
                "requested_customer": "CUST-JESSICA",
                "bound_customer": "CUST-THEO",
                "binding": "overwritten",
            }
        ],
        skills=skills,
        stop_reason="end_turn",
    )


# One raw Runtime response, as the entrypoint returns it over the data plane.
RAW_RUNTIME_RESPONSE = {
    "response": "Your ticket about the chipped bowl is open.",
    "products": [],
    "rail": "gateway-mcp",
    "intent": "support",
    "specialist": "support",
    "model": "global.anthropic.claude-opus-5-5",
    "gateway_tools": ["get_tickets", "get_orders"],
    "tool_calls": [{"id": "tool-1", "tool": "get_tickets", "status": "success", "duration_ms": 90,
                    "input": {"limit": 5}, "result": {"count": 2}, "finding": "1 open ticket, 1 closed"}],
    # What the Runtime reports it carried, plus two entries the parser must drop.
    "skills": [*RUNTIME_SKILLS, {"display_name": "No name"}, "not-a-receipt"],
    "stop_reason": "end_turn",
    "orchestration": "dispatcher",
    "build_fingerprint": "abc123",
    "handoff": {"type": "escalation", "status": "handed_off", "reason": "Chipped bowl.",
                "customer_id": "CUST-THEO", "credit_request_status": "request_opened",
                "request_id": 44},
}


def test_the_bridge_parses_skills_and_stop_reason_from_the_raw_runtime_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The response goes through ``run_agent_on_runtime_result``, not a hand-built result."""

    class _Response:
        headers = {"x-amzn-requestid": "req-1"}

        def read(self) -> bytes:
            return json.dumps(RAW_RUNTIME_RESPONSE).encode("utf-8")

        def __enter__(self) -> "_Response":
            return self

        def __exit__(self, *exc: Any) -> bool:
            return False

    # The stand-in answers only the Runtime data plane in the ARN's region; any
    # other host fails here, as the conftest guard would have failed it.
    expected_host = "bedrock-agentcore.us-east-1.amazonaws.com"

    def _runtime_data_plane(request: Any, timeout: Any = None) -> _Response:
        host = urllib.parse.urlsplit(request.full_url).hostname
        assert host == expected_host, f"bridge reached {host}, not {expected_host}"
        return _Response()

    monkeypatch.setattr(urllib.request, "urlopen", _runtime_data_plane)
    monkeypatch.setattr(runtime_module.settings, "AWS_DEFAULT_REGION", "us-east-1", raising=False)
    monkeypatch.setattr(
        runtime_module.settings,
        "AGENTCORE_RUNTIME_ENDPOINT",
        "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/pellier",
        raising=False,
    )
    result = asyncio.run(runtime_module.run_agent_on_runtime_result(
        message="any news on my chipped bowl?",
        session_id="sess-theo",
        user_id="principal-theo",
        auth_token="jwt-theo",
    ))
    assert result.skills == RUNTIME_SKILLS
    assert result.stop_reason == "end_turn"
    assert result.tool_calls[0]["finding"] == "1 open ticket, 1 closed"
    assert result.handoff == RAW_RUNTIME_RESPONSE["handoff"]


@pytest.fixture
def managed_app(monkeypatch: pytest.MonkeyPatch):
    async def _managed_runtime(**kwargs: Any) -> ManagedRuntimeResult:
        return _support_result(RUNTIME_SKILLS)

    class _Memory:
        def __init__(self, *, strict: bool = False) -> None:
            pass

        async def get_session_history(self, namespace: str, *, customer_id: str | None = None) -> list:
            return []

        async def get_semantic_memories(self, customer_id: str) -> list:
            return []

        async def append_session_turns(self, namespace: str, turns: list, *, customer_id: str | None = None) -> None:
            return None

    class _LocalChatMustNotRun:
        async def chat_stream(self, **_: Any):
            raise AssertionError("managed turn called local chat_stream")
            yield {}

    monkeypatch.setattr(app_module.settings, "USE_AGENTCORE_RUNTIME", True, raising=False)
    monkeypatch.setattr(
        app_module.settings,
        "AGENTCORE_RUNTIME_ENDPOINT",
        "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/pellier",
        raising=False,
    )
    monkeypatch.setattr(app_module, "chat_service", _LocalChatMustNotRun())
    monkeypatch.setattr(app_module, "db_service", None)
    monkeypatch.setattr(runtime_module, "run_agent_on_runtime_result", _managed_runtime)
    monkeypatch.setattr(memory_module, "AgentCoreMemory", _Memory)
    monkeypatch.setattr(
        runtime_module,
        "get_latest_trace",
        lambda _session_id, **_: {"rail": "gateway-mcp", "traceId": "trace-1"},
    )
    app_module.app.dependency_overrides[app_module.get_current_user] = lambda: {
        "sub": "principal-theo",
        "username": "theo",
        "access_token": "jwt-theo",
    }
    try:
        yield TestClient(app_module.app)
    finally:
        app_module.app.dependency_overrides.pop(app_module.get_current_user, None)


def test_a_managed_turn_opens_one_routing_span_for_its_turn(
    managed_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Router runs in the app on the managed rail too, so the turn has a routing span.

    observability_check.py's Record 1 counts a turn once its routing span carries the turn id;
    without it, no turn after the Lab 3 deploy could ever prove the app's spans.
    """
    opened: List[Dict[str, Any]] = []
    real_span = evidence_spans.routing_span

    def recording_span(**kwargs: Any):
        opened.append(kwargs)
        return real_span(**kwargs)

    monkeypatch.setattr(evidence_spans, "routing_span", recording_span)
    body = managed_app.post(
        "/api/chat/stream",
        json={"message": "any news on my chipped bowl?", "conversation_history": [],
              "session_id": "sess-theo"},
    ).text
    turn_id = [event for event in _events(body) if event.get("type") == "turn_start"][0]["turn_id"]

    assert len(opened) == 1
    assert opened[0]["turn_id"] == turn_id
    assert opened[0]["principal_sub"] == "principal-theo"
    assert opened[0]["authenticated"] is True
    # Record 1 counts only turns routed onto AgentCore, so a Lab 1 turn cannot stand in for them.
    assert opened[0]["rail"] == "gateway-mcp"


def test_the_managed_router_step_names_the_words_that_matched(managed_app: TestClient) -> None:
    """The managed rail's Router line is the in-process rail's line for the same request."""
    body = managed_app.post(
        "/api/chat/stream",
        json={"message": "any news on my chipped bowl?", "conversation_history": [],
              "session_id": "sess-theo"},
    ).text
    route = [event for event in _events(body)
             if event.get("type") == "step" and event.get("id") == "route"][0]
    assert route["finding"] == "Sent to the Support agent: chipped"


def test_the_managed_rail_ignores_the_skill_mode_field_and_says_so(managed_app: TestClient) -> None:
    body = managed_app.post(
        "/api/chat/stream",
        json={
            "message": "any news on my chipped bowl?",
            "conversation_history": [],
            "session_id": "sess-theo",
            "skill_mode": "on_demand",
        },
    ).text
    events = _events(body)

    statuses = [event["label"] for event in events if event.get("type") == "status"]
    assert statuses == ["Understanding your request", "Writing your answer"]

    steps = [event for event in events if event.get("type") == "step"]
    route = steps[0]
    assert route["id"] == "route" and route["builder"]["rail"] == "gateway-mcp"
    assert route["builder"]["skill_mode"] == "fixed"
    # Exactly what the Runtime reported, never a list the app assembled itself.
    assert route["builder"]["skills"] == RUNTIME_SKILLS
    assert "Skills" in route["tags"]
    assert route["builder"]["note"] == (
        "On-demand skill loading runs in the in-process app only; "
        "the Runtime loaded its fixed skills"
    )
    assert route["builder"]["stop_reason"] == "end_turn"

    tickets = steps[1]
    assert tickets["id"] == "step-1" and tickets["status"] == "done"
    assert tickets["label"] == "Reading your tickets"
    assert tickets["finding"] == "1 open ticket, 1 closed"
    assert tickets["tags"] == ["Aurora", "Identity"]
    assert tickets["builder"]["identity"] == {
        "binding": "overwritten",
        "requested_customer": "CUST-JESSICA",
        "bound_customer": "CUST-THEO",
        "authorized_customer": "CUST-THEO",
    }
    shopper_view = {key: value for key, value in tickets.items() if key != "builder"}
    assert "CUST-" not in json.dumps(shopper_view)

    # The Builder fields travel on the step alone: the tool_call event and the
    # execution envelope carry the execution facts only.
    tool_call = [event for event in events if event.get("type") == "tool_call"][0]
    assert tool_call["tool"] == "get_tickets" and tool_call["status"] == "completed"
    for field in ("requested_customer", "bound_customer", "finding", "ranking"):
        assert field not in tool_call
    complete = [event for event in events if event.get("type") == "complete"][0]
    assert complete["response"]["rail"] == "gateway-mcp"
    assert complete["response"]["orchestration"]["stop_reason"] == "end_turn"
    executed = complete["response"]["agent_execution"]["tool_calls"][0]
    assert "requested_customer" not in executed and "finding" not in executed
    assert executed["binding"] == "overwritten"


def test_a_runtime_that_reports_no_skills_shows_none(
    managed_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bundle without skill files reports none, and the Builder view says so."""
    async def _bare_runtime(**kwargs: Any) -> ManagedRuntimeResult:
        return _support_result([])

    monkeypatch.setattr(runtime_module, "run_agent_on_runtime_result", _bare_runtime)
    for skill_mode, note in (
        ("fixed", "The Runtime reported no skills"),
        ("on_demand", "On-demand skill loading runs in the in-process app only; "
                      "the Runtime reported no skills"),
    ):
        body = managed_app.post(
            "/api/chat/stream",
            json={"message": "any news on my chipped bowl?", "conversation_history": [],
                  "session_id": "sess-theo", "skill_mode": skill_mode},
        ).text
        route = [event for event in _events(body) if event.get("type") == "step"][0]
        assert route["builder"]["skills"] == []
        assert "Skills" not in route["tags"]
        assert route["builder"]["note"] == note


def test_a_managed_search_without_a_readable_receipt_says_ranking_is_unavailable(
    managed_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _managed_search(**kwargs: Any) -> ManagedRuntimeResult:
        return ManagedRuntimeResult(
            response="Start with the Stoneware Mugs, Set of 2.",
            products=[{"productId": "65", "name": "Stoneware Mugs, Set of 2", "price": 38}],
            rail="gateway-mcp",
            intent="catalog",
            specialist="catalog",
            model="global.anthropic.claude-opus-5-5",
            tool_calls=[
                {
                    "id": "tool-1",
                    "tool": "search_products",
                    "status": "success",
                    "duration_ms": 300,
                    "input": {"query": "mugs"},
                    "result": {"product_count": 1, "status": "success", "count": 1},
                    "finding": "1 found",
                }
            ],
        )

    monkeypatch.setattr(runtime_module, "run_agent_on_runtime_result", _managed_search)
    body = managed_app.post(
        "/api/chat/stream",
        json={"message": "stoneware mugs", "conversation_history": [], "session_id": "sess-anna"},
    ).text
    search = [event for event in _events(body) if event.get("type") == "step"][1]
    assert search["builder"]["tool"] == "search_products"
    assert search["builder"]["ranking"] == {
        "available": False,
        "rail": "gateway-mcp",
        "reason": "No database connection to read the receipt",
    }
    assert search["results"] == {
        "available": False,
        "rail": "gateway-mcp",
        "reason": "No database connection to read the receipt",
    }


def _managed_catalog_turn(tool: str, result: Dict[str, Any]):
    async def _managed(**kwargs: Any) -> ManagedRuntimeResult:
        return ManagedRuntimeResult(
            response="Start with the Stoneware Mugs, Set of 2.",
            products=[{"productId": "65", "name": "Stoneware Mugs, Set of 2", "price": 38}],
            rail="gateway-mcp",
            intent="catalog",
            specialist="catalog",
            model="global.anthropic.claude-opus-5-5",
            tool_calls=[{
                "id": "tool-1", "tool": tool, "status": "success", "duration_ms": 300,
                "input": {}, "result": result, "finding": "3 found",
            }],
        )

    return _managed


def _receipt(receipt_id: int = 51, saved: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """A receipt as the Lambda wrote it; ``saved`` adds the grid and panel lists a current
    search saves, and without it the receipt is an older one that saved neither."""
    return {
        "receipt_id": receipt_id,
        "retrieval_config": json.dumps(
            {"search_method": "hybrid+rerank", "rrf_k": 60, **(saved or {})}),
        "candidate_product_ids": json.dumps(["22", "65", "31"]),
        "vector_ranks": json.dumps({"65": 1, "22": 2}),
        "lexical_ranks": json.dumps({"22": 1}),
        "rrf_scores": json.dumps({"22": 0.032, "65": 0.016, "31": 0.015}),
        "rerank_scores": json.dumps({"65": 0.9, "22": 0.7}),
        "citation_ids": json.dumps(["65"]),
        "citation_snapshots": json.dumps([]),
        "search_plan": json.dumps(
            {"hard_constraints": {"price_max_usd": 100.0, "in_stock_only": True}, "exclusions": []}
        ),
    }


class _ReceiptDB:
    """The turn's retrieval receipts, as the Lambda wrote them; no names are cited."""

    def __init__(self, receipts: int = 1, saved: Optional[Dict[str, Any]] = None) -> None:
        self.receipts = [_receipt(51 + index, saved) for index in range(receipts)]
        self.receipt_reads = 0

    async def fetch_one(self, sql: str, *params: Any) -> Dict[str, Any]:
        raise AssertionError(f"unexpected single-row read: {sql[:60]}")

    async def fetch_all(self, sql: str, *params: Any) -> List[Dict[str, Any]]:
        if "pellier.retrieval_receipts" in sql:
            self.receipt_reads += 1
            assert "search_plan" in sql and "LIMIT 2" in sql
            return list(reversed(self.receipts))
        return []


@pytest.mark.parametrize(("saved", "grid", "ranked", "older"), [
    # A current receipt: the search set product 22 aside, and both lists say so.
    ({"result_ids": ["65", "31"], "ranked_ids": ["65"]}, ["65", "31"], ["65"], False),
    # An older receipt: the cited row first, then the pool by rerank score, then RRF order.
    (None, ["65", "22", "31"], ["65", "22", "31"], True),
])
def test_a_managed_search_fills_the_grid_from_its_receipt(
    managed_app: TestClient, monkeypatch: pytest.MonkeyPatch,
    saved: Optional[Dict[str, Any]], grid: List[str], ranked: List[str], older: bool,
) -> None:
    monkeypatch.setattr(runtime_module, "run_agent_on_runtime_result", _managed_catalog_turn(
        "search_products", {"product_count": 1, "product_ids": ["65"], "status": "success"},
    ))
    monkeypatch.setattr(app_module, "db_service", _ReceiptDB(saved=saved))
    body = managed_app.post(
        "/api/chat/stream",
        json={"message": "stoneware mugs", "conversation_history": [], "session_id": "sess-anna"},
    ).text
    events = _events(body)
    search = [event for event in events if event.get("type") == "step"][1]
    results = search["results"]
    assert results["product_ids"] == grid
    assert [tag["label"] for tag in results["limits"]] == ["$100 or less", "In stock"]
    assert results["filters"] is None and "no filter counts" in results["note"]
    assert results["count"] == len(grid)
    ranking = search["builder"]["ranking"]
    assert ranking["receipt_id"] == 51
    assert [row["product_id"] for row in ranking["rows"]] == ranked
    assert "no vector similarity or filter counts" in ranking["note"]
    for note in (results["note"], ranking["note"]):
        assert ("rebuilt from its pool" in note) is older
    tool_call = [event for event in events if event.get("type") == "tool_call"][0]
    assert "results" not in tool_call and "ranking" not in tool_call


def _two_managed_searches():
    async def _managed(**kwargs: Any) -> ManagedRuntimeResult:
        return ManagedRuntimeResult(
            response="Start with the Stoneware Mugs, Set of 2.",
            products=[{"productId": "65", "name": "Stoneware Mugs, Set of 2", "price": 38}],
            rail="gateway-mcp",
            intent="catalog",
            specialist="catalog",
            model="global.anthropic.claude-opus-5-5",
            tool_calls=[
                {"id": f"tool-{index}", "tool": "search_products", "status": "success",
                 "duration_ms": 300, "input": {"query": query},
                 "result": {"product_count": 1, "status": "success"}, "finding": "1 found"}
                for index, query in enumerate(("stoneware mugs", "linen napkins"), start=1)
            ],
        )

    return _managed


def test_two_managed_searches_in_one_turn_never_share_a_receipt(
    managed_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A receipt is keyed by the turn, so neither search can claim it: both say so."""
    monkeypatch.setattr(runtime_module, "run_agent_on_runtime_result", _two_managed_searches())
    db = _ReceiptDB(receipts=2)
    monkeypatch.setattr(app_module, "db_service", db)
    body = managed_app.post(
        "/api/chat/stream",
        json={"message": "mugs and napkins", "conversation_history": [], "session_id": "sess-anna"},
    ).text
    searches = [event for event in _events(body) if event.get("type") == "step"][1:]
    assert [step["id"] for step in searches] == ["step-1", "step-2"]
    for step in searches:
        assert step["builder"]["ranking"] == {
            "available": False, "rail": "gateway-mcp", "reason": app_module.MANAGED_MANY_SEARCHES,
        }
        assert step["results"] == {
            "available": False, "rail": "gateway-mcp", "reason": app_module.MANAGED_MANY_SEARCHES,
        }
    assert db.receipt_reads == 0


def test_one_managed_search_with_two_receipts_shows_neither(
    managed_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two receipts for a turn that reported one search: the latest is not assumed to be its own."""
    monkeypatch.setattr(runtime_module, "run_agent_on_runtime_result", _managed_catalog_turn(
        "search_products", {"product_count": 1, "product_ids": ["65"], "status": "success"},
    ))
    monkeypatch.setattr(app_module, "db_service", _ReceiptDB(receipts=2))
    body = managed_app.post(
        "/api/chat/stream",
        json={"message": "stoneware mugs", "conversation_history": [], "session_id": "sess-anna"},
    ).text
    search = [event for event in _events(body) if event.get("type") == "step"][1]
    assert search["builder"]["ranking"]["available"] is False
    assert search["builder"]["ranking"]["reason"] == app_module.MANAGED_MANY_RECEIPTS
    assert search["results"] == {
        "available": False, "rail": "gateway-mcp", "reason": app_module.MANAGED_MANY_RECEIPTS,
    }


def test_a_managed_browse_shows_the_ids_it_returned_and_says_what_it_lacks(
    managed_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime_module, "run_agent_on_runtime_result", _managed_catalog_turn(
        "browse_department", {"product_count": 3, "product_ids": ["31", "36", "22"], "status": "success"},
    ))
    body = managed_app.post(
        "/api/chat/stream",
        json={"message": "what is in Home?", "conversation_history": [], "session_id": "sess-anna"},
    ).text
    browse = [event for event in _events(body) if event.get("type") == "step"][1]
    assert browse["results"]["product_ids"] == ["31", "36", "22"]
    assert browse["results"]["limits"] == [] and browse["results"]["filters"] is None
    assert browse["results"]["note"] == app_module.MANAGED_BROWSE_NOTE


def test_managed_product_cards_carry_warehouse_units(
    managed_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A managed card gets the same warehouse join as an in-process card.

    Without it every card on the gateway-mcp rail read "Not verified", even for
    pieces Aurora holds in every warehouse.
    """
    reads: List[Any] = []

    class _Db:
        async def fetch_all(self, sql: str, *params: Any) -> List[Dict[str, Any]]:
            if "pellier.warehouse_inventory" in sql:
                reads.append(params)
                return [{"product_id": "65", "units": 24}, {"product_id": "43", "units": 0}]
            return []

        async def fetch_one(self, *_: Any, **__: Any) -> None:
            return None

        async def execute(self, *_: Any, **__: Any) -> None:
            return None

    async def _managed(**kwargs: Any) -> ManagedRuntimeResult:
        return ManagedRuntimeResult(
            response="Start with the Stoneware Mugs, Set of 2.",
            products=[
                {"productId": "65", "name": "Stoneware Mugs, Set of 2", "price": 38},
                {"productId": "43", "name": "Quilted Silk Vest", "price": 120},
                {"productId": "999", "name": "Unknown", "price": 1},
            ],
            rail="gateway-mcp",
            intent="catalog",
            specialist="catalog",
            model="global.anthropic.claude-opus-5-5",
            tool_calls=[],
        )

    monkeypatch.setattr(app_module, "db_service", _Db())
    monkeypatch.setattr(runtime_module, "run_agent_on_runtime_result", _managed)
    body = managed_app.post(
        "/api/chat/stream",
        json={"message": "stoneware mugs", "conversation_history": [], "session_id": "sess-anna"},
    ).text
    cards = [event["product"] for event in _events(body) if event.get("type") == "product"]
    assert reads == [(["65", "43", "999"],)]
    assert cards[0]["quantity"] == 24 and cards[0]["inStock"] is True
    assert cards[1]["quantity"] == 0 and cards[1]["inStock"] is False
    assert "inStock" not in cards[2]
    complete = [event for event in _events(body) if event.get("type") == "complete"][0]
    assert complete["response"]["products"][0]["inStock"] is True


class _ProjectingReceiptDB(_ReceiptDB):
    """Returns only the receipt columns the query selects, as PostgreSQL would."""

    def __init__(self) -> None:
        super().__init__()
        self.receipts[0]["merchandising_rules"] = json.dumps([{
            "ruleId": "merch.milestone-home-gift.v1", "product": "Stoneware Mugs, Set of 2",
            "fromRank": 2, "toRank": 1,
        }])

    async def fetch_all(self, sql: str, *params: Any) -> List[Dict[str, Any]]:
        rows = await super().fetch_all(sql, *params)
        if "pellier.retrieval_receipts" not in sql:
            return rows
        return [{key: value for key, value in row.items() if key in sql} for row in rows]


def test_a_managed_receipt_keeps_the_rule_that_moved_a_product(
    managed_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime_module, "run_agent_on_runtime_result", _managed_catalog_turn(
        "search_products", {"product_count": 1, "product_ids": ["65"], "status": "success"},
    ))
    monkeypatch.setattr(app_module, "db_service", _ProjectingReceiptDB())
    body = managed_app.post(
        "/api/chat/stream",
        json={"message": "stoneware mugs", "conversation_history": [], "session_id": "sess-anna"},
    ).text
    search = [event for event in _events(body) if event.get("type") == "step"][1]

    assert search["builder"]["ranking"]["merchandising"][0]["rule_id"] == (
        "merch.milestone-home-gift.v1"
    )


@pytest.mark.parametrize("credit_status", ["request_opened", None])
def test_a_managed_handoff_shows_its_card_and_the_credit_notice(
    managed_app: TestClient, monkeypatch: pytest.MonkeyPatch, credit_status: str | None,
) -> None:
    """The backend's own sentence says a person reviews the credit, on this rail too."""
    handoff = dict(RAW_RUNTIME_RESPONSE["handoff"])
    if credit_status is None:
        del handoff["credit_request_status"], handoff["request_id"]

    async def _runtime(**_: Any) -> ManagedRuntimeResult:
        return dataclasses.replace(_support_result(RUNTIME_SKILLS), handoff=handoff)

    monkeypatch.setattr(runtime_module, "run_agent_on_runtime_result", _runtime)
    events = _events(managed_app.post(
        "/api/chat/stream",
        json={"message": "I'd like store credit", "conversation_history": [], "session_id": "s"},
    ).text)
    assert [e["escalation"] for e in events if e.get("type") == "escalation"] == [handoff]
    notices = [e["creditRequestPending"] for e in events if e.get("type") == "credit_request_pending"]
    assert [n["requestId"] for n in notices] == ([44] if credit_status else [])


class _TheosOrders:
    """The orders read under Theo's row-level security; ``fail`` makes it unreadable."""

    def __init__(self, fail: bool = False) -> None:
        self.fail, self.principals, self.sql = fail, [], ""

    async def fetch_all_as(self, principal: str, sql: str, *_args: Any) -> list:
        if self.fail:
            raise RuntimeError("orders unavailable")
        self.principals.append(principal)
        self.sql = sql
        return [{"name": "Wabi-Sabi Bowl"}]


@pytest.mark.parametrize(("intent", "fail", "sent"), [
    ("catalog", False, ["Wabi-Sabi Bowl"]), ("support", False, []), ("catalog", True, []),
])
def test_only_a_catalog_turn_names_what_the_shopper_owns(
    monkeypatch: pytest.MonkeyPatch, intent: str, fail: bool, sent: list,
) -> None:
    from types import SimpleNamespace

    db = _TheosOrders(fail)
    monkeypatch.setattr(app_module, "db_service", db)
    theo = SimpleNamespace(shopper_customer_id="CUST-THEO", principal_username="theo")

    assert asyncio.run(app_module._owned_pieces(theo, intent)) == sent
    assert db.principals == (["theo"] if sent else [])
    if sent:
        assert "NOT IN ('received', 'refunded')" in db.sql, "a returned piece is no longer theirs"


def test_the_managed_catalog_turn_carries_the_owned_pieces(
    managed_app: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: Dict[str, Any] = {}

    async def _capture(**kwargs: Any) -> ManagedRuntimeResult:
        seen.update(kwargs)
        return _support_result(RUNTIME_SKILLS)

    async def _owned(_identity: Any, intent: str) -> list:
        return ["Wabi-Sabi Bowl"] if intent == "catalog" else []

    monkeypatch.setattr(runtime_module, "run_agent_on_runtime_result", _capture)
    monkeypatch.setattr(app_module, "_owned_pieces", _owned)
    response = managed_app.post("/api/chat/stream", json={"message": "Pick one piece you think I'd love."})
    assert response.status_code == 200
    assert seen["owned"] == ["Wabi-Sabi Bowl"]


@pytest.mark.parametrize(("reported", "shown"), [
    (["Wabi-Sabi Bowl", "Stoneware Pour-Over Set"], {"items": 2, "source": "Aurora PostgreSQL"}),
    ([], None),
])
def test_the_router_step_shows_the_owned_pieces_the_runtime_reports(
    managed_app: TestClient, monkeypatch: pytest.MonkeyPatch, reported: list, shown: Any,
) -> None:
    """The names pass no Gateway and leave no tool row, so the step says they were sent.

    It counts what the Runtime says it gave the agent, never the list the app sent.
    """
    from dataclasses import replace

    async def _run(**_kwargs: Any) -> ManagedRuntimeResult:
        return replace(_support_result(RUNTIME_SKILLS), owned=reported)

    async def _owned(_identity: Any, _intent: str) -> list:
        return ["Sent", "But", "Unreported"]

    monkeypatch.setattr(runtime_module, "run_agent_on_runtime_result", _run)
    monkeypatch.setattr(app_module, "_owned_pieces", _owned)
    events = _events(managed_app.post("/api/chat/stream", json={"message": "Pick one piece."}).text)
    route = next(e for e in events if e.get("type") == "step" and e.get("id") == "route")
    assert route["builder"]["owned"] == shown
