"""The step contract of one Ask Pellier turn: labels, findings and layer tags.

This is the one table that maps real stream events to the plain words a
shopper sees. Every finding is computed from the actual tool result by a
fixed template; nothing here is model-written. The Runtime bundle carries
this module too, so the managed rail's tool events describe themselves in
the same words. It imports no settings and no registry: a skill's display
name and path are passed in. Its one import from the backend, the catalog
vocabulary, ships in the bundle beside it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from services.catalog_vocabulary import KNOWN_MATERIALS

STATUS_UNDERSTANDING = "Understanding your request"
STATUS_WRITING = "Writing your answer"
ROUTE_STEP_ID = "route"

# The agent-local skill loader from ``strands.vended_plugins.skills``. It is
# not a store tool: it reads the repository, writes no audit row and is not
# published to the Gateway.
SKILL_LOAD_TOOL = "skills"
SKILL_STEP_ID = "skills"

# How an agent gets its skills: carried in the prompt, or opened on demand.
SKILL_MODE_FIXED = "fixed"
SKILL_MODE_ON_DEMAND = "on_demand"

# The kinds of limit a plan applies, in the order the findings name them.
_LIMIT_KINDS = ("budget", "stock", "exclusions", "department")

STEP_LABELS: Dict[str, str] = {
    "search_products": "Searching the catalog in Aurora",
    "browse_department": "Browsing a department in Aurora",
    "compare_products": "Comparing two pieces",
    "check_stock": "Checking stock in three warehouses",
    "get_orders": "Reading your orders",
    "get_return_policy": "Reading the return policy",
    "get_tickets": "Reading your tickets",
    "ask_a_person": "Asking a person at Pellier",
}

LAYER_TAGS: Dict[str, tuple[str, ...]] = {
    ROUTE_STEP_ID: ("Router",),
    "search_products": ("Aurora",),
    "browse_department": ("Aurora",),
    "compare_products": ("Aurora",),
    "check_stock": ("Aurora",),
    "get_orders": ("Aurora", "Identity"),
    "get_return_policy": ("Aurora",),
    "get_tickets": ("Aurora", "Identity"),
    "ask_a_person": ("Identity",),
    SKILL_LOAD_TOOL: ("Skills",),
}

ERROR_FINDINGS: Dict[str, str] = {
    "search_products": "The catalog search did not complete",
    "browse_department": "The department could not be read",
    "compare_products": "The comparison did not complete",
    "check_stock": "The stock check did not complete",
    "get_orders": "Your orders could not be read",
    "get_return_policy": "The return policy could not be read",
    "get_tickets": "Your tickets could not be read",
    "ask_a_person": "The handoff did not go through",
    SKILL_LOAD_TOOL: "The skill could not be opened",
}
_GENERIC_ERROR_FINDING = "This check did not complete"

# Warehouse reading order when all three cities report.
_CITY_ORDER = ("Brooklyn", "Austin", "Portland")

_SCOPE_FINDINGS = {
    "customer_scope_required": "Sign in before account records can be read",
    "customer_scope_mismatch": "Only the signed-in account can be read",
}


# The longest search text the Builder view prints. The model writes it, so it is cut.
_SEARCH_TEXT_LIMIT = 160


def search_text(tool_input: Optional[Dict[str, Any]]) -> Optional[str]:
    """The words a catalog search sent to Aurora, as the agent wrote them.

    A remembered preference reaches the agent as prompt context, never as a
    tool argument, so the words the agent chose are where it shows up in a
    search. ``None`` for a call that takes no ``query``.
    """
    query = (tool_input or {}).get("query")
    if not isinstance(query, str) or not query.strip():
        return None
    return " ".join(query.split())[:_SEARCH_TEXT_LIMIT]


def step_label(tool: str, tool_input: Optional[Dict[str, Any]] = None) -> str:
    """The plain-words label for a tool start."""
    if tool == SKILL_LOAD_TOOL:
        name = str((tool_input or {}).get("skill_name") or "").strip()
        return f"Opening {name}" if name else "Opening a skill"
    return STEP_LABELS.get(tool, "Checking something")


def parse_result(result_text: Any) -> Dict[str, Any]:
    """The JSON a tool returned, or ``{"_text": ...}`` when it returned prose."""
    if isinstance(result_text, dict):
        return result_text
    text = str(result_text or "")
    stripped = text.strip()
    if stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, dict):
                return parsed
        except (TypeError, ValueError):
            pass
    return {"_text": text}


# Strands answers a call to a tool outside the agent's registry with this text and
# status "error"; the tool body never ran.
_NOT_HELD_PREFIX = "Unknown tool:"


def tool_not_held(parsed: Dict[str, Any]) -> bool:
    """True when the agent called a tool it does not hold, so nothing ran."""
    return str(parsed.get("_text") or "").strip().startswith(_NOT_HELD_PREFIX)


def result_failed(tool: str, parsed: Dict[str, Any]) -> bool:
    """True when the tool reported an error rather than an answer."""
    if tool_not_held(parsed):
        return True
    if "error" in parsed and tool != "compare_products":
        return True
    if tool == "compare_products" and parsed.get("status") not in ("success", "not_found"):
        return True
    if parsed.get("status") == "error":
        return True
    if tool == SKILL_LOAD_TOOL and "_text" not in parsed:
        return True
    return False


# How one tool call ended. Strands hands every call that did not answer to the
# after-tool hook with status "error": a tool that raised, input that failed the
# tool's schema, a tool the agent does not hold, a call a hook cancelled and, over
# MCP, a Gateway refusal. Their text is not the tool's JSON, so a reading of the
# text alone takes each for an empty answer. The kinds stay apart here instead.
OUTCOME_OK = "ok"
OUTCOME_FAILED = "failed"
OUTCOME_INVALID = "invalid"
OUTCOME_DENIED = "denied"
OUTCOME_NOT_HELD = "not_held"
OUTCOME_CANCELLED = "cancelled"

# The Gateway's words for a Cedar denial, box-verified 2026-06-12: "Tool call not
# allowed due to policy enforcement [Policy evaluation denied due to <policy>-...]".
# A bare AccessDenied, 401 or 403 is not one: those describe IAM, the token or the
# target, and must never read as a policy decision.
POLICY_DENIAL_MARKERS = (
    "authorizeactionexception",
    "not allowed due to policy",
    "policy enforcement",
    "policy evaluation denied",
)

# Strands' words when a call's input fails the tool's schema; the tool body never ran.
_INVALID_INPUT_PREFIX = "Error: Validation failed for input parameters"

DENIED_FINDING = "Denied by policy, so the tool did not run"
INVALID_FINDING = "The agent's input was invalid, so the tool did not run"
CANCELLED_FINDING = "Stopped before the tool ran"


@dataclass(frozen=True)
class ToolOutcome:
    """How one tool call ended: ``kind`` is an ``OUTCOME_*`` value, ``text`` what it said."""

    kind: str
    text: str = ""

    @property
    def failed(self) -> bool:
        return self.kind != OUTCOME_OK


def _result_text(result: Any) -> str:
    if isinstance(result, dict) and "content" in result:
        for block in result.get("content") or []:
            if isinstance(block, dict) and "text" in block:
                return str(block["text"])
        return ""
    return "" if result is None else str(result)


def _policy_denied(said: str) -> bool:
    said = said.lower()
    if "suppress" in said and ("output" in said or "response" in said):
        return False
    return any(marker in said for marker in POLICY_DENIAL_MARKERS)


def tool_outcome(
    tool: str,
    result: Any,
    *,
    exception: Optional[BaseException] = None,
    cancel_message: Optional[str] = None,
) -> ToolOutcome:
    """How one tool call ended, from the fields of Strands' ``AfterToolCallEvent``.

    Args:
        tool: The tool's name.
        result: The event's ``result``, a ToolResult, or the tool's text.
        exception: The event's ``exception``: the tool raised, or was not found.
        cancel_message: The event's ``cancel_message``: a hook cancelled the call.
    """
    text = _result_text(result)
    if cancel_message:
        return ToolOutcome(OUTCOME_CANCELLED, str(cancel_message))
    status = result.get("status") if isinstance(result, dict) else None
    if status == "error" or exception is not None:
        if _policy_denied(f"{text} {exception or ''}"):
            return ToolOutcome(OUTCOME_DENIED, text)
        if text.strip().startswith(_NOT_HELD_PREFIX):
            return ToolOutcome(OUTCOME_NOT_HELD, text)
        if text.strip().startswith(_INVALID_INPUT_PREFIX):
            return ToolOutcome(OUTCOME_INVALID, text)
        return ToolOutcome(OUTCOME_FAILED, text or str(exception or ""))
    parsed = parse_result(text)
    if tool_not_held(parsed):
        return ToolOutcome(OUTCOME_NOT_HELD, text)
    # The skill loader answers in prose, and its refusals have their own finding.
    if tool != SKILL_LOAD_TOOL and result_failed(tool, parsed):
        return ToolOutcome(OUTCOME_FAILED, text)
    return ToolOutcome(OUTCOME_OK, text)


def outcome_finding(tool: str, outcome: ToolOutcome) -> Optional[str]:
    """The finding for a call that did not answer; ``None`` for one that did."""
    if outcome.kind == OUTCOME_NOT_HELD:
        return f"{tool} is not one of this agent's tools; it did not run"
    if outcome.kind == OUTCOME_DENIED:
        return DENIED_FINDING
    if outcome.kind == OUTCOME_INVALID:
        return INVALID_FINDING
    if outcome.kind == OUTCOME_CANCELLED:
        # The Gateway rail cancels a customer-scoped call that has no signed-in customer.
        if "customer context" in outcome.text:
            return _SCOPE_FINDINGS["customer_scope_required"]
        return CANCELLED_FINDING
    if outcome.kind == OUTCOME_FAILED:
        return ERROR_FINDINGS.get(tool, _GENERIC_ERROR_FINDING)
    return None


# A material is a mass noun: "no wool", never "no wools".
_MASS_NOUNS = frozenset(material.lower() for material in KNOWN_MATERIALS)


def plural(word: str) -> str:
    """A shopper's word for more than one: "candles", "watches"; a material stays "wool".

    The one pluralizer for every limit Pellier names: the step findings, the
    page's tags and the ranking panel's chips.
    """
    word = str(word or "").strip()
    if not word or word.lower() in _MASS_NOUNS or word.endswith("s"):
        return word
    if re.search(r"(ch|sh|x|z)$", word):
        return word + "es"
    return word + "s"


def _count(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _money(dollars: Any) -> str:
    try:
        amount = float(dollars or 0)
    except (TypeError, ValueError):
        amount = 0.0
    return f"${amount:g}" if amount == int(amount) else f"${amount:.2f}"


def budget_phrase(price: Any) -> str:
    """A price ceiling in words that say exactly which prices it admits.

    Prices are whole cents, so a ceiling of $99.99 admits the same items as
    "under $100", and a ceiling of $100 also admits an item at exactly $100.
    """
    cents = round(float(price) * 100)
    if cents % 100 == 99:
        return f"under {_money((cents + 1) / 100)}"
    return f"{_money(cents / 100)} or less"


def limit_phrases(plan: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """Each hard limit a plan applied, by kind, as the shopper would say it."""
    plan = plan or {}
    hard = plan.get("hard_constraints") or {}
    phrases: Dict[str, str] = {}
    price = hard.get("price_max_usd")
    if price is not None:
        phrases["budget"] = budget_phrase(price)
    if hard.get("in_stock_only"):
        phrases["stock"] = "in stock"
    exclusions = [plural(value) for value in (plan.get("exclusions") or []) if value]
    if exclusions:
        phrases["exclusions"] = "no " + " or ".join(exclusions)
    categories = [str(value) for value in (hard.get("categories") or []) if value]
    if categories:
        phrases["department"] = " or ".join(categories) + " only"
    return phrases


def requirement_phrases(
    plan: Optional[Dict[str, Any]], carried: Sequence[str] = ()
) -> Optional[Dict[str, List[str]]]:
    """The Builder view's requirement facts: every limit applied, and those kept from earlier."""
    phrases = limit_phrases(plan)
    if not phrases:
        return None
    return {
        "applied": [phrases[kind] for kind in _LIMIT_KINDS if kind in phrases],
        "carried": [phrases[kind] for kind in _LIMIT_KINDS if kind in phrases and kind in carried],
    }


def relaxation_facts(plan: Optional[Dict[str, Any]]) -> Optional[Dict[str, List[str]]]:
    """The Builder view's retry facts: the widening steps a search took and the tags dropped.

    None when the search answered on its first pass, so a step with no retry
    carries no claim of one.
    """
    relaxations = [r for r in (plan or {}).get("relaxations") or [] if isinstance(r, dict)]
    if not relaxations:
        return None
    dropped: List[str] = []
    for relaxation in relaxations:
        for value in relaxation.get("dropped") or []:
            if str(value) not in dropped:
                dropped.append(str(value))
    return {"steps": [str(r.get("step")) for r in relaxations], "dropped": dropped}


def _limits_said_now(plan: Dict[str, Any], carried: Sequence[str]) -> tuple[List[str], str]:
    """The limits this message stated, and the exclusions clause, for a finding's head."""
    phrases = limit_phrases(plan)
    stated = [phrases[kind] for kind in ("budget", "stock") if kind in phrases and kind not in carried]
    left_out = ""
    if "exclusions" in phrases and "exclusions" not in carried:
        exclusions = [plural(value) for value in (plan.get("exclusions") or []) if value]
        left_out = ", " + " and ".join(exclusions) + " left out"
    return stated, left_out


def _carried_suffix(plan: Dict[str, Any], carried: Sequence[str]) -> str:
    phrases = limit_phrases(plan)
    kept = [phrases[kind] for kind in _LIMIT_KINDS if kind in phrases and kind in carried]
    return ". Kept your limits from earlier: " + ", ".join(kept) if kept else ""


def _search_finding(
    parsed: Dict[str, Any], *, kept: Optional[int] = None, carried: Sequence[str] = ()
) -> str:
    """What a search found: how many it returned, how many fit, which limits applied."""
    count = _count(parsed.get("count"))
    plan = parsed.get("search_plan") or {}
    stated, left_out = _limits_said_now(plan, carried)
    if count == 0:
        head = "Nothing matched"
    else:
        head = f"{count} found"
        if kept is not None:
            head += f" from {kept} that fit"
    if stated:
        head += " " + " and ".join(stated)
    return head + left_out + _carried_suffix(plan, carried)


def _browse_finding(parsed: Dict[str, Any], *, carried: Sequence[str] = ()) -> str:
    department = str(parsed.get("department") or "that department")
    count = _count(parsed.get("count"))
    plan = parsed.get("search_plan") or {}
    stated, left_out = _limits_said_now(plan, carried)
    if count == 0:
        head = f"Nothing in {department}" + (" " + " and ".join(stated) if stated else "")
    else:
        head = f"{count} in {department}, by rating" + (", " + " and ".join(stated) if stated else "")
    return head + left_out + _carried_suffix(plan, carried)


def _compare_finding(parsed: Dict[str, Any]) -> str:
    if parsed.get("status") == "not_found":
        return "One of the pieces was not found"
    first = parsed.get("product_1") or {}
    second = parsed.get("product_2") or {}
    return (
        f"{first.get('name', 'First piece')} {_money(first.get('price'))} vs "
        f"{second.get('name', 'second piece')} {_money(second.get('price'))}"
    )


def _stock_finding(parsed: Dict[str, Any]) -> str:
    status = parsed.get("status")
    if status == "not_found":
        return "Not a piece Pellier carries"
    if status == "ambiguous":
        return f"{len(parsed.get('candidates') or [])} pieces match that name"
    if status == "inventory_unknown":
        return "Stock and shipping are unknown"
    warehouses = [row for row in parsed.get("warehouses") or [] if isinstance(row, dict)]
    if _count(parsed.get("total_units")) == 0 or not warehouses:
        return "Sold out in all three warehouses"
    # warehouse_name is the plain city ("Brooklyn"); city carries the state too.
    named = [(str(row.get("warehouse_name") or row.get("city")), _count(row.get("quantity")))
             for row in warehouses]
    by_city = dict(named)
    if all(city in by_city for city in _CITY_ORDER):
        ordered = [(city, by_city[city]) for city in _CITY_ORDER]
    else:
        ordered = named
    return ", ".join(f"{city} {quantity}" for city, quantity in ordered)


def _orders_finding(parsed: Dict[str, Any]) -> str:
    scoped = _SCOPE_FINDINGS.get(str(parsed.get("status")))
    if scoped:
        return scoped
    count = _count(parsed.get("count"))
    if count == 0:
        return "No orders on your account"
    return f"{count} order{'' if count == 1 else 's'} on your account"


def _policy_finding(parsed: Dict[str, Any]) -> str:
    if parsed.get("status") == "not_found":
        return "No return policy found"
    days = _count(parsed.get("return_window_days"))
    department = str(parsed.get("department") or "default")
    if department == "default":
        return f"{days}-day returns, store-wide"
    return f"{days}-day returns for {department}"


def _tickets_finding(parsed: Dict[str, Any]) -> str:
    scoped = _SCOPE_FINDINGS.get(str(parsed.get("status")))
    if scoped:
        return scoped
    count = _count(parsed.get("count"))
    if count == 0:
        return "No tickets on your account"
    open_count = _count(parsed.get("open_count"))
    closed = count - open_count
    finding = f"{open_count} open ticket{'' if open_count == 1 else 's'}"
    if closed > 0:
        finding += f", {closed} closed"
    return finding


def _handoff_finding(parsed: Dict[str, Any]) -> str:
    credit = parsed.get("credit_request_status")
    if credit == "request_opened":
        return "A store credit request is waiting for a person"
    if credit == "already_requested":
        return "A store credit request was already waiting for a person"
    if credit == "sign_in_required":
        return "Sign in before a credit can be requested"
    if credit == "not_recorded":
        return "Handed to a person; the credit request was not recorded"
    return "Handed to a person at Pellier"


def skill_finding(loaded: Sequence[Dict[str, str]], refused: Optional[str] = None) -> str:
    """The finding for the folded skills step.

    Args:
        loaded: Every skill opened so far this turn, each as
            ``{"display_name", "path"}`` in load order.
        refused: A name the loader refused, when the latest call was refused.
    """
    if refused:
        return f"No skill named {refused} for this agent"
    if not loaded:
        return "No skill was opened"
    if len(loaded) == 1:
        return f"Loaded {loaded[0]['display_name']} from {loaded[0]['path']}"
    names = [skill["display_name"] for skill in loaded]
    return f"Loaded {', '.join(names[:-1])} and {names[-1]} from skills/"


def finding_for(
    tool: str,
    parsed: Dict[str, Any],
    *,
    kept: Optional[int] = None,
    carried: Sequence[str] = (),
) -> str:
    """One plain line computed from the actual result of ``tool``.

    Args:
        tool: The store tool that ran.
        parsed: Its result, as ``parse_result`` read it.
        kept: For a search, how many catalog rows fit the hard limits, when
            the filter counts were taken.
        carried: The limit kinds kept from earlier in the conversation.
    """
    if tool_not_held(parsed):
        return f"{tool} is not one of this agent's tools; it did not run"
    if result_failed(tool, parsed):
        return ERROR_FINDINGS.get(tool, _GENERIC_ERROR_FINDING)
    if tool == "search_products":
        return _search_finding(parsed, kept=kept, carried=carried)
    if tool == "browse_department":
        return _browse_finding(parsed, carried=carried)
    if tool == "compare_products":
        return _compare_finding(parsed)
    if tool == "check_stock":
        return _stock_finding(parsed)
    if tool == "get_orders":
        return _orders_finding(parsed)
    if tool == "get_return_policy":
        return _policy_finding(parsed)
    if tool == "get_tickets":
        return _tickets_finding(parsed)
    if tool == "ask_a_person":
        return _handoff_finding(parsed)
    return "Done"


def skill_load_refused(result_text: Any) -> Optional[str]:
    """The refused name when the loader answered a load with a refusal."""
    text = str(result_text or "").strip()
    if text.startswith("Skill '") and "' not found" in text:
        return text[len("Skill '"):text.index("' not found")]
    if text.startswith("Error:"):
        return "that"
    return None


def layer_tags(tool: str, parsed: Dict[str, Any]) -> List[str]:
    """The layers that applied to this step, for the Builder view.

    A shopper's credit ask is a request, never an approval: it names no
    amount, and nobody approves it. A person answers it by investigating.
    """
    tags = list(LAYER_TAGS.get(tool, ()))
    credit = parsed.get("credit_request_status")
    if tool == "ask_a_person" and credit in ("request_opened", "already_requested"):
        tags.append("Request")
    return tags


def remembered_receipt(
    record_ids: Sequence[str], error: Optional[str] = None, *, read: bool,
) -> Optional[Dict[str, Any]]:
    """The Router step's evidence for preferences remembered in AgentCore Memory.

    Names each user-preference record whose preference went ahead of the
    prompt, so the Builder view can print the id. ``read`` says whether Memory
    was asked about this turn's customer: a read that found nothing gives an
    empty ``records`` list, so the step says no record was given instead of
    leaving the line out. ``error`` is the stable code of a Memory read that
    failed: the turn went on with no remembered preference, and the step says
    so. ``None`` only when nothing was read: signed out, or no Memory.
    """
    receipt = {"source": "agentcore-memory", "strategy": "USER_PREFERENCE"}
    if error:
        return {**receipt, "records": [], "error": error}
    if not read:
        return None
    records = [str(record_id) for record_id in record_ids if str(record_id).strip()]
    return {**receipt, "records": records}


def owned_receipt(names: Sequence[str]) -> Optional[Dict[str, Any]]:
    """The Router step's evidence for purchases the app named ahead of the prompt.

    The app reads them under the shopper's row-level security and sends them with
    the request. That is no tool call, so no Gateway decision or ``tool_audit`` row
    records it; this is where it shows. ``None`` when none were sent.
    """
    return {"items": len(names), "source": "Aurora PostgreSQL"} if names else None


def granted_tools(tool_names: Sequence[str]) -> List[str]:
    """The store tools in a built agent's registry (``agent.tool_names``), in order.

    The skill loader is left out: it reads the repository, writes no audit row
    and is not a store tool.
    """
    return [str(name) for name in tool_names if name and name != SKILL_LOAD_TOOL]


def grant_receipt(tool_names: Sequence[str], rule: Optional[str] = None) -> Dict[str, Any]:
    """The Router step's evidence for what the built agent may call.

    ``tool_names`` is the running agent's own registry, never a reading of its
    source. ``rule`` is the agent prompt's rule for where an answer comes from,
    when it has one.
    """
    return {"tools": granted_tools(tool_names), "rule": rule}


@dataclass
class TurnSteps:
    """Allocate one step id per tool use.

    Each tool use gets its own step, keyed by its tool-use id, so a Catalog
    turn that searches twice, even two at once, shows two search steps, each
    with its own finding, ranking and result. A call with no id keys by its
    tool. Skill loads share one step. There is no cap on the number of steps,
    so no call's evidence is ever merged into another's: keeping the list
    short is the browser's job, which shows the latest few and collapses the
    earlier ones. Each step travels as its own small event, so nothing about
    the stream needs a cap either.

    Every tool step names the agent and model that called it, as the Router
    step reported them, so the Builder view pairs each tool with its model.

    Args:
        skill_names: Skill name to display name, for the loader's labels.
        skill_paths: Skill name to repository path, for the loader's findings.
    """

    skill_names: Dict[str, str] = field(default_factory=dict)
    skill_paths: Dict[str, str] = field(default_factory=dict)
    order: List[str] = field(default_factory=lambda: [ROUTE_STEP_ID])
    ids: Dict[str, str] = field(default_factory=dict)
    loaded_skills: List[Dict[str, str]] = field(default_factory=list)
    labels: Dict[str, str] = field(default_factory=dict)
    agent: str = ""
    model_id: str = ""

    def _caller(self) -> Dict[str, str]:
        """The agent and model the Router step named, once it has."""
        caller = {"agent": self.agent, "model_id": self.model_id}
        return {key: value for key, value in caller.items() if value}

    def step_id(self, tool: str, call_id: Optional[str] = None) -> str:
        """An opaque id per tool use. The tool name lives only under ``builder``."""
        key = SKILL_STEP_ID if tool == SKILL_LOAD_TOOL else (call_id or tool)
        if key in self.ids:
            return self.ids[key]
        step_id = f"step-{len(self.order)}"
        self.ids[key] = step_id
        self.order.append(step_id)
        return step_id

    def running(
        self,
        tool: str,
        tool_input: Optional[Dict[str, Any]] = None,
        *,
        call_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """The ``step`` event for a tool start; ``call_id`` is its tool-use id."""
        tool_input = dict(tool_input or {})
        if tool == SKILL_LOAD_TOOL:
            name = str(tool_input.get("skill_name") or "")
            tool_input["skill_name"] = self.skill_names.get(name, name)
        step_id = self.step_id(tool, call_id)
        label = step_label(tool, tool_input)
        self.labels[step_id] = label
        return {
            "type": "step",
            "id": step_id,
            "label": label,
            "status": "running",
            "tags": list(LAYER_TAGS.get(tool, ())),
            "builder": {"tool": tool, **self._caller()},
        }

    def finished(
        self,
        tool: str,
        result_text: Any,
        *,
        call_id: Optional[str] = None,
        tool_input: Optional[Dict[str, Any]] = None,
        duration_ms: Optional[int] = None,
        audit_id: Optional[int] = None,
        evidence: Optional[Dict[str, Any]] = None,
        rail: str = "in-process",
        outcome: Optional[ToolOutcome] = None,
    ) -> Dict[str, Any]:
        """The ``step`` event for a tool end, with its finding and Builder data.

        ``evidence`` is what this one tool use published, taken by its id.
        ``outcome`` is how the call ended (:func:`tool_outcome`); without it the
        outcome is read from ``result_text`` alone.
        """
        tool_input = tool_input or {}
        evidence = evidence or {}
        step_id = self.step_id(tool, call_id)
        parsed = parse_result(result_text)
        outcome = outcome or tool_outcome(tool, result_text)
        carried = [str(kind) for kind in (evidence.get("requirements") or {}).get("carried") or []]
        if tool == SKILL_LOAD_TOOL:
            refused = skill_load_refused(result_text)
            name = str(tool_input.get("skill_name") or "")
            # A skill opened twice was loaded once.
            if refused is None and all(skill["name"] != name for skill in self.loaded_skills):
                self.loaded_skills.append({
                    "name": name,
                    "display_name": self.skill_names.get(name, name),
                    "path": self.skill_paths.get(name, f"skills/{name}/SKILL.md"),
                })
            finding = skill_finding(self.loaded_skills, refused)
            if refused is None and outcome.failed:
                finding = outcome_finding(tool, outcome) or finding
            failed = refused is not None or outcome.failed
        else:
            kept = ((evidence.get("ranking") or {}).get("filters") or {}).get("kept")
            finding = outcome_finding(tool, outcome) or finding_for(
                tool, parsed, kept=kept, carried=carried)
            failed = outcome.failed
        builder: Dict[str, Any] = {
            "tool": tool,
            **self._caller(),
            "outcome": outcome.kind,
            "rail": rail,
            "duration_ms": duration_ms,
            "audit_id": audit_id,
            "receipt_id": evidence.get("receipt_id"),
            "identity": evidence.get("identity"),
            "ranking": evidence.get("ranking"),
            "requirements": requirement_phrases(parsed.get("search_plan"), carried),
            "relaxation": relaxation_facts(parsed.get("search_plan")),
        }
        query = search_text(tool_input)
        if query:
            builder["query"] = query
        if tool == SKILL_LOAD_TOOL:
            builder["skills"] = list(self.loaded_skills)
        event: Dict[str, Any] = {
            "type": "step",
            "id": step_id,
            "label": self.labels.get(step_id) or step_label(tool, tool_input),
            "status": "failed" if failed else "done",
            "finding": finding,
            "tags": _outcome_tags(layer_tags(tool, parsed), outcome.kind),
            "builder": builder,
        }
        return _with_results(event, evidence.get("results"))

    def route(
        self,
        *,
        agent: str,
        intent: str,
        finding: str,
        model_id: str,
        skills: Sequence[Dict[str, Any]],
        skill_mode: str,
        memory: Optional[Dict[str, Any]] = None,
        remembered: Optional[Dict[str, Any]] = None,
        owned: Optional[Dict[str, Any]] = None,
        grant: Optional[Dict[str, Any]] = None,
        rail: str = "in-process",
        note: Optional[str] = None,
        stop_reason: Optional[str] = None,
    ) -> Dict[str, Any]:
        """The Router's step, done the moment the intent is known.

        The Skills tag names what the agent starts with. On demand it starts
        with the names only, and the tag says so before any load.

        ``stop_reason`` is how the agent's turn ended, once it has: the same
        step is sent again with it, so the Builder view can say when an
        answer was cut short at ``max_tokens``.

        ``memory`` is the Aurora customer record the prompt carried (facts and
        orders), present only when the agent was given it. ``remembered``
        names the AgentCore Memory records whose preferences it carried
        (:func:`remembered_receipt`), present whenever Memory was read for
        this customer, with no records when the read found none. Either one
        tags the step Memory. ``owned`` counts the purchases sent to the managed
        agent (:func:`owned_receipt`). ``grant`` is what the built
        agent may call (:func:`grant_receipt`), on the in-process rail.
        """
        self.agent, self.model_id = agent, model_id
        tags = list(LAYER_TAGS[ROUTE_STEP_ID])
        if memory or remembered:
            tags.append("Memory")
        if skills:
            tags.append("Skills")
        elif skill_mode == SKILL_MODE_ON_DEMAND:
            tags.append("Skills (on demand)")
        self.labels[ROUTE_STEP_ID] = STATUS_UNDERSTANDING
        return {
            "type": "step",
            "id": ROUTE_STEP_ID,
            "label": STATUS_UNDERSTANDING,
            "status": "done",
            "finding": finding,
            "tags": tags,
            "builder": {
                "tool": None,
                "rail": rail,
                "intent": intent,
                "agent": agent,
                "model_id": model_id,
                "skills": list(skills),
                "skill_mode": skill_mode,
                "memory": memory,
                "remembered": remembered,
                "owned": owned,
                "grant": grant,
                "note": note,
                "stop_reason": stop_reason,
            },
        }


    def managed(self, tool_call: Dict[str, Any], *, rail: str = "gateway-mcp") -> Dict[str, Any]:
        """A done ``step`` for one tool call the managed Runtime reported.

        The Runtime computes ``finding`` and ``outcome`` beside the Gateway with
        the same templates, so they arrive on the call. Identity fields arrive
        the same way; the ranking is attached by the route when the receipt is
        readable.
        """
        tool = str(tool_call.get("tool") or "")
        status = str(tool_call.get("status") or "success")
        kind = str(tool_call.get("outcome") or "")
        failed = status not in ("success", "completed") or kind not in ("", OUTCOME_OK)
        kind = kind or (OUTCOME_FAILED if failed else OUTCOME_OK)
        identity = None
        if tool_call.get("binding"):
            identity = {
                "binding": tool_call.get("binding"),
                "requested_customer": tool_call.get("requested_customer"),
                "bound_customer": tool_call.get("bound_customer"),
                "authorized_customer": tool_call.get("bound_customer"),
            }
        finding = tool_call.get("finding")
        if not finding:
            finding = ERROR_FINDINGS.get(tool, _GENERIC_ERROR_FINDING) if failed else "Done"
        step_id = self.step_id(tool, str(tool_call.get("id") or "") or None)
        label = step_label(tool, tool_call.get("input") or {})
        self.labels[step_id] = label
        builder: Dict[str, Any] = {
            "tool": tool,
            **self._caller(),
            "outcome": kind,
            "rail": rail,
            "duration_ms": tool_call.get("duration_ms"),
            "audit_id": None,
            "receipt_id": None,
            "identity": identity,
            "ranking": tool_call.get("ranking"),
            "requirements": None,
            "relaxation": None,
        }
        query = search_text(tool_call.get("input"))
        if query:
            builder["query"] = query
        return _with_results({
            "type": "step",
            "id": step_id,
            "label": label,
            "status": "failed" if failed else "done",
            "finding": finding,
            "tags": _outcome_tags(list(LAYER_TAGS.get(tool, ())), kind),
            "builder": builder,
        }, tool_call.get("results"))


def _outcome_tags(tags: List[str], kind: str) -> List[str]:
    """A call that policy denied carries the Policy layer: that is where it stopped."""
    return [*tags, "Policy"] if kind == OUTCOME_DENIED and "Policy" not in tags else tags


def _with_results(event: Dict[str, Any], results: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Attach the page grid's result to a catalog step, when the tool reported one.

    It travels beside ``builder`` because the shopper's page shows it with the
    Builder view off too. Like ``builder``, it never reaches the model.
    """
    if results is not None and event["status"] != "failed":
        event["results"] = results
    return event


def status_event(label: str) -> Dict[str, Any]:
    """The status line event; the pulse follows the stream, not a timer."""
    return {"type": "status", "label": label}
