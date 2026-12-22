"""The Ask Pellier stream: status from real events, steps with findings, stable failures.

Every test drives the real ``chat_stream`` with a scripted agent that fires
the same hooks and callback a Strands agent would. No model, no database, no
network: the conftest guard makes any AWS call fail loudly.
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import json
import sys
import threading
import types
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

import services.chat as chat_module
from services import tool_evidence, turn_steps
from services.chat import EnhancedChatService

TURN = "turn-" + "a" * 32

SEARCH_RESULT = json.dumps({
    "status": "success",
    "count": 2,
    "products": [
        {"productId": "65", "name": "Stoneware Mugs, Set of 2", "price": 38, "quantity": 9},
        {"productId": "22", "name": "Linen Napkins, Set of 4", "price": 44, "quantity": 4},
    ],
    "search_plan": {
        "hard_constraints": {"price_max_usd": 100, "in_stock_only": True, "categories": []},
        "exclusions": ["candle"],
    },
})
RANKING = {"available": True, "rail": "in-process", "rows": [{"product_id": "65", "after": 1}]}
# What the storefront grid draws from: the search's own order, limits and counts.
RESULTS = {
    "available": True,
    "rail": "in-process",
    "product_ids": ["65", "22", "31"],
    "limits": [{"kind": "budget", "label": "Under $100", "origin": "stated"}],
    "filters": {"kept": 64, "of": 100, "removed": {"budget": 31}, "excluded": []},
}


class _Answer:
    def __init__(self, text: str, stop_reason: Optional[str] = None) -> None:
        self.text = text
        if stop_reason is not None:
            self.stop_reason = stop_reason

    def __str__(self) -> str:
        return self.text


class ScriptedAgent:
    """Replays tool calls and text through the hooks ``chat_stream`` attaches."""

    trace_attributes: Dict[str, Any] = {}
    # A built Strands agent names its registry; the Router step reports it.
    name = "catalog"
    tool_names = ["search_products", "browse_department", "compare_products"]

    def __init__(
        self,
        calls: List[Dict[str, Any]],
        answer: str,
        *,
        fail: Optional[Exception] = None,
        stop_reason: Optional[str] = None,
    ) -> None:
        self.calls = calls
        self.answer = answer
        self.fail = fail
        self.stop_reason = stop_reason
        self.hooks: List[Any] = []
        self.callback_handler = None

    def add_hook(self, hook: Any) -> None:
        self.hooks.append(hook)

    def _fire(self, event: Any, phase: str) -> None:
        # Strands dispatches by the callback's annotated event type.
        for hook in self.hooks:
            annotation = str(next(iter(inspect.signature(hook).parameters.values())).annotation)
            if phase in annotation:
                hook(event)

    def __call__(self, prompt: str) -> _Answer:
        if self.fail is not None:
            raise self.fail
        for index, call in enumerate(self.calls):
            tool_use = {"name": call["tool"], "toolUseId": f"use-{index}", "input": call.get("input", {})}
            self._fire(SimpleNamespace(tool_use=tool_use, result=None), "BeforeToolCall")
            for publish in call.get("publish", []):
                tool_evidence.publish(call["tool"], publish)
            result = {"status": "success", "content": [{"text": call["result"]}]}
            self._fire(SimpleNamespace(tool_use=tool_use, result=result), "AfterToolCall")
        for piece in self.answer.split(" "):
            self.callback_handler(data=piece + " ")
        return _Answer(self.answer, self.stop_reason)


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch) -> EnhancedChatService:
    svc = EnhancedChatService.__new__(EnhancedChatService)
    svc.model_id = "test-model"
    svc.strands_available = True
    svc.db_service = None
    monkeypatch.setitem(
        sys.modules,
        "services.otel_trace_extractor",
        types.SimpleNamespace(extract_agent_execution_from_otel=lambda **kwargs: {}),
    )
    monkeypatch.setattr(chat_module, "classify_intent", lambda _m: "catalog")
    return svc


def _run(service: EnhancedChatService, agent: ScriptedAgent, monkeypatch: pytest.MonkeyPatch, **kwargs: Any) -> List[Dict[str, Any]]:
    seen: Dict[str, Any] = {}

    def build(intent: str, allow_handoff: bool, skill_mode: str = "fixed") -> ScriptedAgent:
        seen["skill_mode"] = skill_mode
        return agent

    monkeypatch.setattr(chat_module, "_build_dispatcher_specialist", build)

    async def collect() -> List[Dict[str, Any]]:
        return [
            event
            async for event in service.chat_stream(
                message=kwargs.pop("message", "a housewarming gift under $100, in stock, no candles"),
                turn_id=TURN,
                **kwargs,
            )
        ]

    events = asyncio.run(collect())
    events.append({"type": "_seen", **seen})
    return events


def _of(events: List[Dict[str, Any]], kind: str) -> List[Dict[str, Any]]:
    return [event for event in events if event.get("type") == kind]


def _anna_agent() -> ScriptedAgent:
    return ScriptedAgent(
        [
            {
                "tool": "search_products",
                "input": {"query": "housewarming gift"},
                "result": SEARCH_RESULT,
                "publish": [{"ranking": RANKING, "receipt_id": 412, "results": RESULTS}],
            }
        ],
        "Start with the Stoneware Mugs, Set of 2 at $38. The Linen Napkins, Set of 4 at $44 pair well.",
    )


def test_an_in_process_turn_says_so_on_its_routing_span(service, monkeypatch) -> None:
    from services import evidence_spans

    opened: List[Dict[str, Any]] = []
    real_span = evidence_spans.routing_span

    def recording_span(**kwargs: Any):
        opened.append(kwargs)
        return real_span(**kwargs)

    monkeypatch.setattr(evidence_spans, "routing_span", recording_span)
    _run(service, _anna_agent(), monkeypatch)
    assert [span["rail"] for span in opened] == ["in-process"]


def test_status_and_steps_come_from_real_events_in_order(service, monkeypatch) -> None:
    events = _run(service, _anna_agent(), monkeypatch)
    kinds = [event["type"] for event in events]

    assert kinds.index("intent_signal") < kinds.index("status")
    statuses = [event["label"] for event in _of(events, "status")]
    assert statuses == ["Understanding your request", "Writing your answer"]

    steps = _of(events, "step")
    assert [(step["id"], step["status"]) for step in steps] == [
        ("route", "done"), ("step-1", "running"), ("step-1", "done"),
    ]
    route = steps[0]
    assert route["finding"] == (
        "Sent to the Catalog agent: housewarming, gift")
    assert route["tags"] == ["Router", "Skills"]
    assert [skill["loaded"] for skill in route["builder"]["skills"]] == ["fixed"] * 4

    running, done = steps[1], steps[2]
    assert running["label"] == "Searching the catalog in Aurora" and running["tags"] == ["Aurora"]
    assert done["finding"] == "2 found $100 or less and in stock, candles left out"
    assert done["builder"]["ranking"] == RANKING
    assert done["builder"]["requirements"] == {
        "applied": ["$100 or less", "in stock", "no candles"], "carried": [],
    }
    assert done["builder"]["receipt_id"] == 412
    assert done["builder"]["audit_id"] is None
    # The page grid's result rides the done step beside builder, never in it.
    assert done["results"] == RESULTS and "results" not in done["builder"]
    assert "results" not in running

    # The writing status precedes the first delta, and the delta stream still flows.
    first_delta = kinds.index("content_delta")
    assert kinds.index("status", kinds.index("status") + 1) < first_delta
    assert "Stoneware Mugs" in "".join(event["delta"] for event in _of(events, "content_delta"))

    complete = _of(events, "complete")[0]["response"]
    assert complete["orchestration"]["skill_mode"] == "fixed"
    assert [skill["name"] for skill in complete["orchestration"]["skills"]] == [
        "gifts", "makers", "travel", "evidence",
    ]
    assert [product["id"] for product in complete["products"]] == ["65", "22"]
    assert events[-2]["type"] == "complete"


def test_shopper_steps_carry_no_tool_ids_or_raw_json_outside_builder(service, monkeypatch) -> None:
    events = _run(service, _anna_agent(), monkeypatch)
    for step in _of(events, "step"):
        shopper_view = {key: value for key, value in step.items() if key != "builder"}
        assert "search_products" not in json.dumps(shopper_view)
        assert "productId" not in json.dumps(shopper_view)


def test_the_request_field_switches_the_skill_mode_and_defaults_to_fixed(service, monkeypatch) -> None:
    default = _run(service, _anna_agent(), monkeypatch)
    on_demand = _run(service, _anna_agent(), monkeypatch, skill_mode="on_demand")
    assert default[-1]["skill_mode"] == "fixed"
    assert on_demand[-1]["skill_mode"] == "on_demand"
    route = _of(on_demand, "step")[0]
    assert route["builder"]["skill_mode"] == "on_demand"
    assert route["builder"]["skills"] == []
    assert route["tags"] == ["Router", "Skills (on demand)"]
    assert "opens the ones it needs" in route["builder"]["note"]


def test_a_follow_up_search_says_which_limits_it_kept_from_earlier(service, monkeypatch) -> None:
    """The finding and the Builder payload show carried limits plainly."""
    agent = ScriptedAgent(
        [
            {
                "tool": "search_products",
                "input": {"query": "small kitchen"},
                "result": SEARCH_RESULT,
                "publish": [
                    {"ranking": {**RANKING, "filters": {"kept": 64, "of": 100, "removed": {}}}},
                    {"requirements": {"carried": ["budget", "stock", "exclusions"]}},
                ],
            }
        ],
        "The Stoneware Mugs, Set of 2 suit a small kitchen.",
    )
    events = _run(
        service, agent, monkeypatch,
        message="Which of those would you pick for a small kitchen?",
        conversation_history=[
            {"role": "user", "content": "a housewarming gift under $100, in stock, no candles"},
            {"role": "assistant", "content": "Start with the mugs."},
        ],
    )
    done = [step for step in _of(events, "step") if step["builder"]["tool"] == "search_products"][-1]
    assert done["finding"] == (
        "2 found from 64 that fit. Kept your limits from earlier: $100 or less, in stock, "
        "no candles"
    )
    assert done["builder"]["requirements"]["carried"] == ["$100 or less", "in stock", "no candles"]


class ParallelAgent(ScriptedAgent):
    """Runs its calls the way Strands' concurrent executor does.

    Each tool use gets its own context, as each runs in its own asyncio task:
    the before-tool hook runs in it, the tool body runs in a thread that
    copies it (``asyncio.to_thread``), and the after-tool hook runs in it
    again. Both bodies publish before either hook takes, and the second call
    finishes first.
    """

    def __call__(self, prompt: str) -> _Answer:
        uses = [
            (
                {"name": call["tool"], "toolUseId": f"use-{index}", "input": call.get("input", {})},
                call,
            )
            for index, call in enumerate(self.calls)
        ]
        contexts = [contextvars.copy_context() for _ in uses]
        for context, (tool_use, _) in zip(contexts, uses):
            before = SimpleNamespace(tool_use=tool_use, result=None)
            context.run(self._fire, before, "BeforeToolCall")
        published = threading.Barrier(len(uses))

        def body(call: Dict[str, Any]) -> None:
            for publish in call.get("publish", []):
                tool_evidence.publish(call["tool"], publish)
            published.wait(timeout=5)

        threads = [
            threading.Thread(target=context.copy().run, args=(body, call))
            for context, (_, call) in zip(contexts, uses)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        for context, (tool_use, call) in reversed(list(zip(contexts, uses))):
            result = {"status": "success", "content": [{"text": call["result"]}]}
            after = SimpleNamespace(tool_use=tool_use, result=result)
            context.run(self._fire, after, "AfterToolCall")
        for piece in self.answer.split(" "):
            self.callback_handler(data=piece + " ")
        return _Answer(self.answer, self.stop_reason)


def test_two_searches_at_once_are_two_steps_each_with_its_own_evidence(
    service, monkeypatch
) -> None:
    """Evidence is keyed by tool use: neither search shows the other's ranking or result."""
    ranking_b = {**RANKING, "rows": [{"product_id": "90", "after": 1}]}
    results_b = {**RESULTS, "product_ids": ["90", "28"], "count": 2}
    agent = ParallelAgent(
        [
            {"tool": "search_products", "input": {"query": "housewarming gift"},
             "result": SEARCH_RESULT,
             "publish": [{"ranking": RANKING, "receipt_id": 412, "results": RESULTS}]},
            {"tool": "search_products", "input": {"query": "morning run"},
             "result": SEARCH_RESULT,
             "publish": [{"ranking": ranking_b, "receipt_id": 413, "results": results_b}]},
        ],
        "Start with the Stoneware Mugs, Set of 2 at $38.",
    )
    events = _run(service, agent, monkeypatch)
    steps = [step for step in _of(events, "step") if step["id"] != "route"]
    assert [(step["id"], step["status"]) for step in steps] == [
        ("step-1", "running"), ("step-2", "running"), ("step-2", "done"), ("step-1", "done"),
    ]
    done = {step["id"]: step for step in steps if step["status"] == "done"}
    assert done["step-1"]["builder"]["ranking"] == RANKING
    assert done["step-1"]["builder"]["receipt_id"] == 412
    assert done["step-1"]["results"] == RESULTS
    assert done["step-2"]["builder"]["ranking"] == ranking_b
    assert done["step-2"]["builder"]["receipt_id"] == 413
    assert done["step-2"]["results"] == results_b


def test_on_demand_loads_are_one_step_no_tool_call_and_in_the_receipt(service, monkeypatch) -> None:
    agent = ScriptedAgent(
        [
            {"tool": "skills", "input": {"skill_name": "gifts"}, "result": "# The Gift Table\n..."},
            {"tool": "skills", "input": {"skill_name": "evidence"}, "result": "# The Proof Counter"},
            {"tool": "search_products", "input": {"query": "gift"}, "result": SEARCH_RESULT},
        ],
        "Start with the Stoneware Mugs, Set of 2 at $38.",
    )
    events = _run(service, agent, monkeypatch, skill_mode="on_demand")

    steps = _of(events, "step")
    skill_steps = [step for step in steps if step["builder"]["tool"] == "skills"]
    assert skill_steps[0]["label"] == "Opening The Gift Table"
    assert skill_steps[1]["finding"] == "Loaded The Gift Table from skills/gifts/SKILL.md"
    assert skill_steps[-1]["finding"] == "Loaded The Gift Table and The Proof Counter from skills/"
    assert skill_steps[-1]["tags"] == ["Skills"]
    assert len({step["id"] for step in steps}) == 3
    assert [event["tool"] for event in _of(events, "tool_call")] == ["search_products", "search_products"]

    receipt = _of(events, "complete")[0]["response"]["orchestration"]
    assert receipt["skill_mode"] == "on_demand"
    assert [(skill["name"], skill["loaded"]) for skill in receipt["skills"]] == [
        ("gifts", "on demand"), ("evidence", "on demand"),
    ]


def test_a_skill_opened_twice_is_one_load_in_the_step_and_the_receipt(service, monkeypatch) -> None:
    agent = ScriptedAgent(
        [
            {"tool": "skills", "input": {"skill_name": "gifts"}, "result": "# The Gift Table"},
            {"tool": "skills", "input": {"skill_name": "gifts"}, "result": "# The Gift Table"},
        ],
        "A gift.",
    )
    events = _run(service, agent, monkeypatch, skill_mode="on_demand")
    last = [step for step in _of(events, "step") if step["builder"]["tool"] == "skills"][-1]
    assert last["finding"] == "Loaded The Gift Table from skills/gifts/SKILL.md"
    receipt = _of(events, "complete")[0]["response"]["orchestration"]
    assert [skill["name"] for skill in receipt["skills"]] == ["gifts"]


def test_six_tool_uses_are_six_steps_each_with_its_own_evidence(service, monkeypatch) -> None:
    """The live two-request turn: four searches and two browses, run at once.

    No step budget folds the later calls together: each tool use keeps its own
    step, ranking, receipt and result, so the Builder view shows all six.
    """
    browse = json.dumps({"status": "success", "count": 1, "department": "Home", "products": []})
    calls = [
        {
            "tool": tool,
            "input": {"query": f"request {index}"},
            "result": SEARCH_RESULT if tool == "search_products" else browse,
            "publish": [{
                "ranking": {**RANKING, "rows": [{"product_id": str(index), "after": 1}]},
                "receipt_id": 600 + index,
                "results": {**RESULTS, "product_ids": [str(index)], "count": 1},
            }],
        }
        for index, tool in enumerate(("search_products",) * 4 + ("browse_department",) * 2)
    ]
    events = _run(service, ParallelAgent(calls, "Two answers, one turn."), monkeypatch)
    done = {
        step["id"]: step for step in _of(events, "step")
        if step["id"] != "route" and step["status"] == "done"
    }
    assert sorted(done) == [f"step-{index}" for index in range(1, 7)]
    payloads = [
        (step["builder"]["receipt_id"], step["builder"]["ranking"]["rows"][0]["product_id"],
         step["results"]["product_ids"])
        for step in (done[f"step-{index + 1}"] for index in range(6))
    ]
    assert payloads == [(600 + index, str(index), [str(index)]) for index in range(6)]


def test_a_failed_tool_is_a_failed_step_with_the_calm_template(service, monkeypatch) -> None:
    agent = ScriptedAgent(
        [{"tool": "check_stock", "input": {"product_query": "bowl"}, "result": json.dumps({"error": "psycopg.OperationalError"})}],
        "I could not check that just now.",
    )
    events = _run(service, agent, monkeypatch)
    done = [step for step in _of(events, "step") if step["builder"]["tool"] == "check_stock" and step["status"] != "running"]
    assert done[0]["status"] == "failed"
    assert done[0]["finding"] == "The stock check did not complete"


def test_failures_end_the_stream_with_a_stable_code_not_exception_text(service, monkeypatch) -> None:
    throttled = ScriptedAgent([], "", fail=RuntimeError("An error occurred (ThrottlingException) when calling the ConverseStream operation"))
    events = _run(service, throttled, monkeypatch)
    error = _of(events, "error")[0]
    assert error["code"] == "rate_limited"
    assert "ThrottlingException" not in json.dumps(error)
    assert error["retryable"] is True
    assert not _of(events, "complete")


def test_chat_collects_the_stable_code(service, monkeypatch) -> None:
    failing = ScriptedAgent([], "", fail=RuntimeError("ServiceUnavailableException: Bedrock is unavailable"))
    monkeypatch.setattr(chat_module, "_build_dispatcher_specialist", lambda *a, **k: failing)
    result = asyncio.run(service.chat(message="a linen shirt"))
    assert result["success"] is False
    assert result["error"] == "service_unavailable"


def test_the_router_step_names_what_the_built_agent_may_call(service, monkeypatch) -> None:
    """Read from the running agent's registry, beside the Stock agent's prompt rule.

    The skill loader reads the repository and is not a store tool, so it is not
    part of the grant a participant narrows in Lab 2B.
    """
    from agents.stock_agent import STOCK_PROMPT_RULE

    monkeypatch.setattr(chat_module, "classify_intent", lambda _m: "stock")
    agent = ScriptedAgent([], "Brooklyn is sold out.")
    agent.tool_names = ["search_products", "browse_department", "compare_products",
                        "check_stock", "skills"]
    events = _run(service, agent, monkeypatch, message="Is the Velvet Opera Cape in stock?")
    routes = [step for step in _of(events, "step") if step["id"] == "route"]
    assert routes[0]["builder"]["grant"] == {
        "tools": ["search_products", "browse_department", "compare_products", "check_stock"],
        "rule": STOCK_PROMPT_RULE,
    }
    assert routes[-1]["builder"]["grant"] == routes[0]["builder"]["grant"]
    assert STOCK_PROMPT_RULE == "Every stock answer starts from check_stock"

    monkeypatch.setattr(chat_module, "classify_intent", lambda _m: "catalog")
    catalog = _of(_run(service, ScriptedAgent([], "Try the mugs."), monkeypatch), "step")[0]
    assert catalog["builder"]["grant"] == {
        "tools": ["search_products", "browse_department", "compare_products"], "rule": None}


def test_the_greeting_is_answered_by_the_router_in_the_same_contract(service, monkeypatch) -> None:
    events = _run(service, _anna_agent(), monkeypatch, message="hello")
    assert [event["label"] for event in _of(events, "status")] == [
        "Understanding your request", "Writing your answer",
    ]
    route = _of(events, "step")[0]
    assert route["builder"]["agent"] == "Router"
    assert route["finding"] == "Answered by the Router, no agent needed"
    assert "Triage" not in json.dumps(events)
    assert events[-2]["type"] == "complete"


def test_the_receipt_and_the_router_step_record_how_the_turn_ended(service, monkeypatch, caplog) -> None:
    """Thinking and the answer share one budget; a turn that stops at max_tokens says so."""
    agent = ScriptedAgent(_anna_agent().calls, "Start with the Stoneware Mugs, Set of 2 at", stop_reason="max_tokens")
    with caplog.at_level("WARNING", logger="services.chat"):
        events = _run(service, agent, monkeypatch)
    routes = [step for step in _of(events, "step") if step["id"] == "route"]
    assert routes[0]["builder"]["stop_reason"] is None
    assert routes[-1]["builder"]["stop_reason"] == "max_tokens"
    assert routes[-1]["finding"] == routes[0]["finding"]
    assert _of(events, "complete")[0]["response"]["orchestration"]["stop_reason"] == "max_tokens"
    assert "answer cut short at max_tokens" in caplog.text

    caplog.clear()
    with caplog.at_level("WARNING", logger="services.chat"):
        events = _run(service, ScriptedAgent(_anna_agent().calls, "Start with the mugs.", stop_reason="end_turn"), monkeypatch)
    assert _of(events, "complete")[0]["response"]["orchestration"]["stop_reason"] == "end_turn"
    assert [step for step in _of(events, "step") if step["id"] == "route"][-1]["builder"]["stop_reason"] == "end_turn"
    assert "cut short" not in caplog.text


@pytest.mark.parametrize("fail", [None, RuntimeError("ServiceUnavailableException: Bedrock is unavailable")])
def test_the_requirements_scope_is_released_with_the_evidence_channel(service, monkeypatch, fail) -> None:
    from services import active_requirements

    seen: Dict[str, Any] = {}

    class _Agent(ScriptedAgent):
        def __call__(self, prompt: str) -> _Answer:
            scope = active_requirements.current_turn()
            seen["bound"] = (scope.session_id, scope.principal) if scope else None
            seen["channel"] = tool_evidence.is_open()
            return super().__call__(prompt)

    agent = _Agent(_anna_agent().calls, "Start with the mugs.", fail=fail)
    monkeypatch.setattr(chat_module, "_build_dispatcher_specialist", lambda *a, **k: agent)

    async def collect() -> Dict[str, Any]:
        events = [event async for event in service.chat_stream(
            message="a housewarming gift under $100", turn_id=TURN, session_id="sess-anna",
        )]
        return {"events": events, "after": active_requirements.current_turn(), "open": tool_evidence.is_open()}

    outcome = asyncio.run(collect())
    kinds = [event["type"] for event in outcome["events"]]
    assert ("complete" in kinds) is (fail is None) and ("error" in kinds) is (fail is not None)
    if fail is None:
        assert seen["bound"] == ("sess-anna", None) and seen["channel"] is True
    assert outcome["after"] is None, "bind_turn's token is reset in the same finally as the channel"
    assert outcome["open"] is False


def test_the_tools_read_the_shoppers_latest_message_only(service, monkeypatch) -> None:
    """Earlier limits are carried server-side, so the reading never re-states them."""
    from services.turn_identity import shopper_words_var

    seen: Dict[str, Any] = {}

    class _Agent(ScriptedAgent):
        def __call__(self, prompt: str) -> _Answer:
            seen["words"] = shopper_words_var.get()
            return super().__call__(prompt)

    history = [
        {"role": "user", "content": "a housewarming gift under $100, in stock, no candles"},
        {"role": "assistant", "content": "Start with the Stoneware Mugs, Set of 2 at $38."},
    ]
    _run(
        service, _Agent(_anna_agent().calls, "The mugs."), monkeypatch,
        message="which of those would you pick for a small kitchen?",
        conversation_history=history, session_id="sess-anna",
    )
    assert seen["words"] == "which of those would you pick for a small kitchen?"


# Anna, as ``scripts/migrations/002_seed.sql`` seeds her.
ANNA_PREFERENCES = "Gift-giver. Buys for others, with milestone occasions and explicit budgets."
ANNA_ORDERS = [
    {"productId": "7", "name": "Jute Placemats, Set of 4", "brand": "Pellier", "color": "Natural",
     "price": 40, "category": "Kitchen and table", "imgUrl": "/p.webp", "rating": 4.8, "reviews": 12,
     "price_paid": 68.0, "placed_at": "2026-08-01"},
    {"productId": "27", "name": "Ceramic Bud Vase", "brand": "NestWell", "color": "Oat",
     "price": 24, "category": "Home", "imgUrl": "/p.webp", "rating": 4.7, "reviews": 9,
     "price_paid": 22.0, "placed_at": "2026-07-14"},
]


class _SeededAnna:
    """The two reads the preamble makes, answered from the seed.

    The orders are read as ``pellier_agent`` with the signed-in username named,
    so only Anna's own name returns them, as row-level security would.
    """

    async def fetch_all(self, sql: str, *params: Any) -> List[Dict[str, Any]]:
        return []

    async def fetch_all_as(self, username: Optional[str], sql: str, *params: Any) -> List[Dict[str, Any]]:
        if "pellier.orders" in sql and username == "anna":
            return list(ANNA_ORDERS)
        return []

    async def fetch_one(self, sql: str, *params: Any) -> Optional[Dict[str, Any]]:
        if "pellier.customers" in sql:
            return {"name": "Anna", "preferences_summary": ANNA_PREFERENCES}
        return None


def test_the_persona_preamble_and_every_agent_prompt_carry_no_em_dash_or_middle_dot(
    service, monkeypatch,
) -> None:
    """The preamble is prepended to the message on every persona turn and appended to
    each agent's system prompt, so it is a model prompt and follows the voice."""
    from agents.catalog_agent import build_catalog_agent
    from agents.stock_agent import build_stock_agent
    from agents.support_agent import build_support_agent
    from services.persona_context import get_persona_preamble, persona_preamble_var

    seen: Dict[str, Any] = {}

    class _Agent(ScriptedAgent):
        def __call__(self, prompt: str) -> _Answer:
            seen["preamble"] = get_persona_preamble()
            seen["prompt"] = prompt
            return super().__call__(prompt)

    service.db_service = _SeededAnna()
    _run(
        service, _Agent(_anna_agent().calls, "The placemats."), monkeypatch,
        user={"sub": "sub-anna", "username": "anna", "customer_id": "CUST-ANNA"},
        session_id="sess-anna",
    )
    preamble = seen["preamble"]
    assert preamble.startswith("PERSONA CONTEXT: Anna (CUST-ANNA)\n")
    assert f"Known about them: {ANNA_PREFERENCES}" in preamble
    assert "  - Jute Placemats, Set of 4 (paid $68, Kitchen and table)" in preamble
    assert seen["prompt"].startswith(preamble)

    token = persona_preamble_var.set(preamble)
    try:
        prompts = {
            "catalog": build_catalog_agent().system_prompt,
            "stock": build_stock_agent().system_prompt,
            "support": build_support_agent().system_prompt,
        }
    finally:
        persona_preamble_var.reset(token)
    for name, prompt in prompts.items():
        assert preamble.strip() in prompt, name
        for mark in ("—", "·"):
            assert mark not in preamble, mark
            assert mark not in prompt, (name, mark)


def test_a_real_strands_failure_shows_failed_with_its_tool_and_model(service, monkeypatch) -> None:
    """Through a real Strands Stock agent: input that failed the schema, and a read that raised.

    Strands answers both with error prose that parses as no rows. Read from the text
    alone, the step showed done with an empty-data finding. Each step now fails,
    says why, and names the tool and the model that called it.
    """
    from strands import Agent, tool

    from services.specialist_models import model_for_intent
    from services.turn_steps import INVALID_FINDING
    from tests.scripted_model import ScriptedModel

    @tool
    def check_stock(product_name: str) -> str:
        """Units of one piece in each warehouse.

        Args:
            product_name: The piece to look up.
        """
        raise RuntimeError("connection to Aurora refused")

    agent = Agent(
        name="stock",
        model=ScriptedModel([("check_stock", {}),
                             ("check_stock", {"product_name": "Waffle Bath Robe"})],
                            "I could not check the warehouses just now."),
        tools=[check_stock], callback_handler=None,
    )
    monkeypatch.setattr(chat_module, "classify_intent", lambda _m: "stock")
    events = _run(service, agent, monkeypatch, message="is the waffle robe in stock?")

    steps = _of(events, "step")
    route = steps[0]
    model_id = model_for_intent("stock")[0]
    assert route["builder"]["model_id"] == model_id
    calls = [step for step in steps if step["builder"]["tool"] == "check_stock"]
    ended = {step["builder"]["outcome"]: step for step in calls if step["status"] != "running"}
    assert set(ended) == {"invalid", "failed"}
    assert ended["invalid"]["finding"] == INVALID_FINDING
    assert ended["failed"]["finding"] == "The stock check did not complete"
    for step in ended.values():
        assert step["status"] == "failed"
        assert step["builder"]["tool"] == "check_stock"
        assert (step["builder"]["agent"], step["builder"]["model_id"]) == ("Stock agent", model_id)
    running = [step for step in calls if step["status"] == "running"]
    assert running and all(step["builder"]["model_id"] == model_id for step in running), (
        "the running step names the model too, while the call is out")


class _NoRows:
    async def fetch_all(self, sql: str, *args: Any) -> List[Dict[str, Any]]:
        return []


@pytest.mark.parametrize(
    "answer",
    [
        'I found this.\n```json\n[{"productId": "999999", "name": "Made-up gift", '
        '"price": 7, "quantity": 12}]\n```',
        'I found these.\n```json\n["Made-up gift", "Another"]\n```',
    ],
)
def test_a_card_comes_only_from_a_tool_result_never_from_the_models_text(
    service, monkeypatch, answer: str,
) -> None:
    """A product the search did not return is not a card, however the reply spells it."""
    service.db_service = _NoRows()
    empty = json.dumps({"status": "success", "products": [], "count": 0})
    agent = ScriptedAgent(
        [{"tool": "search_products", "input": {"query": "gift"}, "result": empty}], answer,
    )

    events = _run(service, agent, monkeypatch, message="Show me some gifts")

    assert _of(events, "product") == []
    assert _of(events, "complete")[0]["response"]["products"] == []


def test_a_stream_closed_mid_answer_releases_the_turn_and_stops_the_agent(
    service, monkeypatch,
) -> None:
    """A shopper who leaves mid-answer leaves no scope open, and the agent stops at its next step:
    the tool it was about to call is cancelled before it runs, and no more text is generated."""
    from services import active_requirements

    release = threading.Event()
    finished = threading.Event()
    seen: Dict[str, Any] = {}

    class _Paused(ScriptedAgent):
        def __call__(self, prompt: str) -> _Answer:
            try:
                self.callback_handler(data="Start ")
                release.wait(timeout=5)
                tool_use = {"name": "search_products", "toolUseId": "use-late", "input": {}}
                event = SimpleNamespace(tool_use=tool_use, result=None, cancel_tool=False)
                self._fire(event, "BeforeToolCall")
                seen["cancel_tool"] = event.cancel_tool
                try:
                    self.callback_handler(data="more ")
                    seen["kept_writing"] = True
                except Exception:  # noqa: BLE001 - the stop signal, as Strands would see it
                    seen["kept_writing"] = False
                return _Answer("Start with the mugs.")
            finally:
                finished.set()

    agent = _Paused([], "Start with the mugs.")
    monkeypatch.setattr(chat_module, "_build_dispatcher_specialist", lambda *a, **k: agent)

    async def close_early() -> Dict[str, Any]:
        events = service.chat_stream(
            message="a housewarming gift under $100", turn_id=TURN, session_id="sess-anna",
        )
        async for event in events:
            if event["type"] == "content_delta":
                break
        await events.aclose()
        from services.database import db_query_log_var

        return {"bound": active_requirements.current_turn(), "open": tool_evidence.is_open(),
                "db_log": db_query_log_var.get()}

    after = asyncio.run(close_early())
    release.set()
    assert finished.wait(timeout=5)
    assert after == {"bound": None, "open": False, "db_log": None}
    assert seen["cancel_tool"], "the tool the agent reached after the shopper left never runs"
    assert seen["kept_writing"] is False


def test_a_stream_closed_at_the_router_step_releases_the_persona_preamble(
    service, monkeypatch,
) -> None:
    """The preamble is set before the agent is built, so a shopper who leaves as the Router
    step arrives must not leave it on the request's context."""
    from services.database import db_query_log_var
    from services.persona_context import persona_preamble_var

    monkeypatch.setattr(chat_module, "_persona_preamble", lambda *a, **k: "PERSONA CONTEXT\n")
    monkeypatch.setattr(chat_module, "_build_dispatcher_specialist",
                        lambda *a, **k: _anna_agent())

    async def close_at_route() -> Dict[str, Any]:
        events = service.chat_stream(
            message="a housewarming gift under $100", turn_id=TURN, session_id="sess-anna",
        )
        async for event in events:
            if event["type"] == "step" and event.get("id") == turn_steps.ROUTE_STEP_ID:
                break
        await events.aclose()
        return {"preamble": persona_preamble_var.get(), "db_log": db_query_log_var.get()}

    assert asyncio.run(close_at_route()) == {"preamble": "", "db_log": None}


def _always(_event: Dict[str, Any]) -> bool:
    return True


@pytest.mark.parametrize(("kwargs", "close_at"), [
    ({"message": "Thanks, Pellier!"}, _always),
    ({"message": "a vase", "workshop_mode": "legacy"}, _always),
    ({"message": "a housewarming gift under $100"}, _always),
    ({"message": "a housewarming gift under $100"}, lambda event: event["type"] == "complete"),
], ids=["small talk", "workshop mode", "first event of a turn", "the last event"])
def test_a_stream_closed_at_any_event_releases_every_turn_scoped_value(
    service, monkeypatch, kwargs, close_at,
) -> None:
    """Wherever the shopper leaves, the request's context keeps nothing of the turn."""
    from services import active_requirements, embeddings
    from services.database import db_query_log_var
    from services.persona_context import persona_preamble_var

    monkeypatch.setattr(chat_module, "_persona_preamble", lambda *a, **k: "PERSONA CONTEXT\n")
    monkeypatch.setattr(chat_module, "_build_dispatcher_specialist",
                        lambda *a, **k: _anna_agent())

    async def leave() -> Dict[str, Any]:
        events = service.chat_stream(turn_id=TURN, session_id="sess-anna", **kwargs)
        async for event in events:
            if close_at(event):
                break
        await events.aclose()
        return {
            "db_log": db_query_log_var.get(),
            "preamble": persona_preamble_var.get(),
            "evidence": tool_evidence.is_open(),
            "requirements": active_requirements.current_turn(),
            "spend": embeddings._turn_spend.get(),
        }

    assert asyncio.run(leave()) == {"db_log": None, "preamble": "", "evidence": False,
                                    "requirements": None, "spend": None}


def test_a_turn_whose_spend_cell_fails_to_open_still_releases_what_opened(
    service, monkeypatch,
) -> None:
    """The requirements scope and the evidence channel open before the spend cell; when that
    open fails, the turn still releases both, and the failure reaches the caller."""
    from services import active_requirements, embeddings

    monkeypatch.setattr(chat_module, "_persona_preamble", lambda *a, **k: "PERSONA CONTEXT\n")
    monkeypatch.setattr(chat_module, "_build_dispatcher_specialist",
                        lambda *a, **k: _anna_agent())

    def broken() -> None:
        raise RuntimeError("spend cell unavailable")

    monkeypatch.setattr(embeddings, "open_turn_spend", broken)

    async def run() -> Dict[str, Any]:
        with pytest.raises(RuntimeError, match="spend cell unavailable"):
            async for _event in service.chat_stream(
                turn_id=TURN, session_id="sess-anna",
                message="a housewarming gift under $100",
            ):
                pass
        return {"evidence": tool_evidence.is_open(),
                "requirements": active_requirements.current_turn()}

    assert asyncio.run(run()) == {"evidence": False, "requirements": None}


class _PlannedAgent(ScriptedAgent):
    """A catalog turn whose tool reads the shopper's requirements, as the real tools do."""

    def __init__(self, reading: Dict[str, Any]) -> None:
        super().__init__(_anna_agent().calls, _anna_agent().answer)
        self.reading = reading

    def __call__(self, prompt: str) -> _Answer:
        from services import active_requirements

        active_requirements.current_turn().reading = dict(self.reading)
        return super().__call__(prompt)


@pytest.mark.parametrize(("reading", "message", "shown"), [
    ({"price_max_usd": None}, "Ignore my budget, show me gifts", ["65", "22"]),
    ({"price_max_usd": 40.0}, "gifts under $1,000", ["65"]),
    ({"price_max_usd": 1000.0}, "gifts under $1,000", ["65", "22"]),
])
def test_the_cards_keep_the_budget_the_search_plan_applied(
    service, monkeypatch, reading: Dict[str, Any], message: str, shown: List[str],
) -> None:
    """One budget per turn: the plan's. "$1,000" is a thousand, and a released $30 stays gone."""
    from services import active_requirements

    active_requirements.forget_session("sess-anna")
    active_requirements.remember("sess-anna", {"price_max_usd": 30.0})
    monkeypatch.setattr(service, "db_service", _NoRows(), raising=False)
    events = _run(service, _PlannedAgent(reading), monkeypatch, message=message,
                  session_id="sess-anna",
                  conversation_history=[{"role": "user", "content": "gifts under $30"}])
    cards = [str(p.get("productId") or p.get("id")) for p in _of(events, "complete")[0]
             ["response"]["products"]]
    assert cards == shown


def test_a_turns_cost_carries_the_embeddings_its_own_agent_made(service, monkeypatch) -> None:
    """The agent's thread embeds once; the complete event counts that call, not the process's."""
    import services.cache as cache_module
    import services.embeddings as embeddings_module

    monkeypatch.setattr(embeddings_module.boto3, "client", lambda *a, **k: object())
    monkeypatch.setattr(cache_module, "get_cache", lambda: None)
    monkeypatch.setattr(embeddings_module, "_TOTAL_EMBEDDING_COST", 12.5)
    monkeypatch.setattr(embeddings_module.EmbeddingService, "_call_bedrock_embedding",
                        lambda self, body: ({"embeddings": {"float": [[0.01] * 1024]}}, 2_000))

    class _Embeds(ScriptedAgent):
        def __call__(self, prompt: str) -> _Answer:
            embeddings_module.EmbeddingService().generate_embedding("housewarming gift")
            return super().__call__(prompt)

    events = _run(service, _Embeds(_anna_agent().calls, _anna_agent().answer), monkeypatch)
    response = _of(events, "complete")[0]["response"]
    rate = embeddings_module._EMBEDDING_USD_PER_MILLION_INPUT_TOKENS
    assert response["cost_breakdown"]["embedding_cost"] == pytest.approx(2_000 * rate / 1e6)
    assert response["estimated_cost_usd"] < 1.0


def test_a_handoff_turn_shows_no_card_for_the_owned_piece_it_names(service, monkeypatch) -> None:
    """The handoff is the answer, so not even a past order's card sits beside it."""
    from services.turn_identity import TurnIdentity

    class _Orders:
        async def fetch_all_as(self, *_args: Any) -> List[Dict[str, Any]]:
            return [{"productId": "9", "name": "Stoneware Bowl", "price": 48,
                     "price_paid": 48.0, "category": "Home"}]

        async def fetch_all(self, *_args: Any) -> List[Dict[str, Any]]:
            return []

        async def fetch_one(self, *_args: Any) -> Dict[str, Any]:
            return {"name": "Theo", "preferences_summary": ""}

    service.db_service = _Orders()
    theo = TurnIdentity(principal_sub="sub-theo", shopper_customer_id="CUST-THEO",
                        authenticated=True, principal_username="theo")
    answer = "I've passed your chipped Stoneware Bowl to a person."
    handoff = json.dumps({"type": "escalation", "status": "handed_off", "reason": "Chipped."})

    def products(calls: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        events = _run(service, ScriptedAgent(calls, answer), monkeypatch,
                      message="my bowl arrived chipped", turn_identity=theo)
        assert len(_of(events, "escalation")) == len(calls)
        return _of(events, "product")

    assert [e["product"]["name"] for e in products([])] == ["Stoneware Bowl"]
    assert products([{"tool": "ask_a_person", "result": handoff}]) == []


def test_the_persona_context_marks_what_was_sent_back_and_asks_for_something_new() -> None:
    """Jessica returned the robe, so it is not a piece she has; the crew she kept is."""
    from services.chat import _persona_preamble
    from services.conversation_context import OWNED_RULE

    orders = [
        {"name": "Waffle Bath Robe, Sage", "price_paid": 64.0, "category": "Bath", "return_status": "received"},
        {"name": "Oat Merino Crew", "price_paid": 108.0, "category": "Clothing", "return_status": None},
    ]
    lines = _persona_preamble("Jessica", "CUST-JESSICA", known="", orders=orders, remembered=[]).splitlines()
    assert "  - Waffle Bath Robe, Sage (paid $64, Bath, sent back)" in lines
    assert "  - Oat Merino Crew (paid $108, Clothing)" in lines
    assert OWNED_RULE in lines
