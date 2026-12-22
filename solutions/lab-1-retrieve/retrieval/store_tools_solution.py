"""Pellier's nine store tools: one bounded, parameterized query each.

Every tool's SQL and row shaping is written once, here, and two callers use it:

* the in-process ``@tool`` wrappers in ``services/agent_tools.py``, through
  the psycopg pool;
* the Gateway Lambda ``scripts/deploy/pellier_store_tools.py``, through the
  RDS Data API adapter in ``scripts/deploy/common/dataapi.py``.

Each function takes ``run(sql, params) -> list[dict]``. SQL uses positional
``%s`` placeholders and ``params`` is a sequence in matching order, so psycopg
binds it directly and the Data API adapter rewrites it to named parameters (a
list parameter binds as ``text[]``). Every statement returns rows: a write ends
in ``RETURNING`` so both drivers can fetch its result the same way.

Values come back typed differently to the two callers. psycopg returns
``Decimal``, ``datetime`` and parsed JSON; the Data API returns numbers and
timestamps as strings and JSON columns as text. The shaping helpers below
accept both, so a tool answers identically whichever caller ran it.

This module imports only the standard library and the two pure retrieval
modules it plans and proves searches with, so the Lambda can package it.

| Tool                | Agent            | One bounded query                         |
|---------------------|------------------|-------------------------------------------|
| search_products     | Catalog          | planned hybrid search, writes a receipt   |
| browse_department   | Catalog          | products in one department, by rating     |
| compare_products    | Catalog          | two products side by side, by id          |
| check_stock         | Stock            | warehouse counts and ship windows         |
| get_orders          | Support          | the signed-in customer's orders           |
| get_return_policy   | Support          | return window and care for a department   |
| get_tickets         | Support          | the signed-in customer's support tickets  |
| give_store_credit   | Operator only    | one store credit per idempotency key      |
| ask_a_person        | Catalog, Support | a handoff; a credit ask opens a request   |
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from services.retrieval_receipt import INSERT_SQL as RECEIPT_INSERT_SQL
from services.retrieval_receipt import build_receipt, receipt_params
from services.search_plan import (
    STRATEGY_HYBRID,
    STRATEGY_VECTOR,
    build_plan,
)

logger = logging.getLogger(__name__)

Run = Callable[[str, Sequence[Any]], List[Dict[str, Any]]]
EmbedFn = Callable[[str], Sequence[float]]
RerankFn = Callable[..., List[Dict[str, Any]]]

# The nine tools, in the order the Gateway publishes them.
TOOL_NAMES: Tuple[str, ...] = (
    "search_products",
    "browse_department",
    "compare_products",
    "check_stock",
    "get_orders",
    "get_return_policy",
    "get_tickets",
    "give_store_credit",
    "ask_a_person",
)

# Results a shopper-facing read may return. The bound is part of the contract:
# no tool hands a model an unbounded table.
MAX_ROWS = 20

# The most product ids a catalog tool reports for the storefront's results
# grid, beside the result the model reads: the size of the fused pool.
RESULT_IDS_MAX = 30

# The long-tail corpus stays indexed for scale exercises. Only merchandise
# with its own photograph is eligible for shopper-facing reads, on both rails.
VISIBLE_CATALOG_SQL = """NULLIF(btrim("imgUrl"), '') IS NOT NULL"""

# A sink for what the model must not read (see ``services.tool_evidence``).
EvidenceSink = Callable[[Dict[str, Any]], None]

# The goodwill ceiling. A CHECK constraint on pellier.store_credits enforces it
# again in the database; this only returns a readable envelope first.
MAX_CREDIT_CENTS = 50000

_LIKE_METACHARACTERS = re.compile(r"([\\%_])")


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def prepare_like_pattern(term: str) -> str:
    """Wrap literal shopper text in a contains-match LIKE pattern.

    Bound parameters prevent injection, but PostgreSQL still reads ``%``,
    ``_`` and ``\\`` inside a LIKE value. Escaping them keeps the shopper's
    text literal; the surrounding wildcards make it a contains-match.
    """
    escaped = _LIKE_METACHARACTERS.sub(r"\\\1", str(term).lower())
    return f"%{escaped}%"


def write_request_hash(operation: str, **arguments: Any) -> str:
    """Canonical fingerprint of a write request: sorted-key JSON, SHA-256 hex.

    An operator review stores it as ``approvals.action_hash`` and the credit
    write stores the same value, so a human confirmation binds to the exact
    parameters it was shown and the write it authorises compares by value.
    """
    payload = json.dumps(
        {"operation": operation, "arguments": arguments},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def execution_idempotency_key(review_id: Any, action_hash: str) -> str:
    """The one write key an approved review admits: derived, never minted.

    ``operator-review:{review id}:{first 32 hex of the fingerprint}``. Derived
    rather than generated so every retry of one approved review claims the
    same key and collapses through ``give_store_credit``'s claim and replay
    machinery, and so the approval guard can recompute it: a write is admitted
    only under the key of the review that fingerprints it, which makes one
    approval worth exactly one credit. The fingerprint is included so a review
    whose parameters changed could never reuse the previous key; its first 32
    hex characters tell two fingerprints apart and keep the key short enough
    to read in a SQL result.
    """
    return f"operator-review:{int(review_id)}:{str(action_hash)[:32]}"


def _clamp(limit: Any, default: int, ceiling: int = MAX_ROWS) -> int:
    try:
        value = int(limit)
    except (TypeError, ValueError, OverflowError):
        value = default
    return max(1, min(value, ceiling))


def as_number(value: Any) -> Optional[float]:
    """A row value as a float, or ``None`` when it is absent or not a number.

    A bare ``bool`` is absent too: ``float(True)`` is a coincidence of the
    type system, not a price.
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _integer(value: Any) -> int:
    number = as_number(value)
    return int(number) if number is not None else 0


def _as_list(value: Any) -> List[Any]:
    """A JSON array column as a list, whether the driver parsed it or not."""
    if value is None:
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return list(value) if isinstance(value, (list, tuple)) else []


def _as_object(value: Any) -> Any:
    """A JSON object column as a dict, whether the driver parsed it or not."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _timestamp(value: Any) -> Optional[str]:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _plain(value: Any) -> Any:
    """JSON-safe copy of a driver value."""
    if isinstance(value, Decimal):
        return float(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def _product(row: Dict[str, Any]) -> Dict[str, Any]:
    """The product card every catalog tool returns."""
    return {
        "productId": str(row.get("productId") or row.get("product_id") or ""),
        "name": row.get("name") or "",
        "brand": row.get("brand") or "",
        "color": row.get("color") or "",
        "price": as_number(row.get("price")) or 0.0,
        "rating": as_number(row.get("rating")) or 0.0,
        "reviews": _integer(row.get("reviews")),
        "category": row.get("category") or "",
        "imgUrl": row.get("imgUrl") or row.get("img_url") or "",
        "badge": row.get("badge"),
        "tags": [str(tag) for tag in _as_list(row.get("tags"))],
    }


# ---------------------------------------------------------------------------
# browse_department
# ---------------------------------------------------------------------------

# The department a browse reads. The filter counts reuse it, so "N of M
# fit" counts exactly the rows this predicate and the plan's limits keep.
# The escape character is the backslash prepare_like_pattern writes, spelled
# chr(92): the RDS Data API reads a backslash inside a quoted literal as an
# escape, so ESCAPE '\\' left every later :name placeholder unbound and the
# Gateway rail's browse and multi-word stock checks failed with a syntax error.
LIKE_ESCAPE = "ESCAPE chr(92)"
BROWSE_DEPARTMENT_CLAUSE = f"lower(category) LIKE %s {LIKE_ESCAPE}"


def _browse_sql(extra_clauses: Sequence[str] = ()) -> str:
    """The department read, with a plan's hard predicates applied.

    Parameters, in order: the department pattern, the predicate parameters,
    and the row limit.
    """
    return f"""
    SELECT "productId", name, brand, color, price, rating, reviews,
           category, "imgUrl", badge, tags
      FROM pellier.product_catalog
     WHERE {BROWSE_DEPARTMENT_CLAUSE}
       AND "imgUrl" IS NOT NULL{_indent_clauses(extra_clauses)}
     ORDER BY rating DESC, reviews DESC, "productId"
     LIMIT %s
"""


def browse_department(
    run: Run,
    *,
    department: str,
    limit: int = 5,
    extracted: Optional[Dict[str, Any]] = None,
    max_price: Optional[float] = None,
    department_named_by_shopper: bool = False,
    evidence: Optional[EvidenceSink] = None,
) -> Dict[str, Any]:
    """The highest-rated products in one store department.

    The shopper's limits are the same hard predicates a search applies: a
    department browse must not show a sold-out piece or a candle to a shopper
    who ruled them out. ``extracted`` is the structured reading of what the
    shopper said (``in_stock_only``, ``exclusions``, ``price_max_usd``,
    ``required_categories``); ``max_price`` is an explicit ceiling.

    A department the shopper required stays a hard predicate beside the
    browsed one. Browsing inside it changes nothing. Browsing outside it is
    the shopper's change only when they named that department in this
    message (``department_named_by_shopper``); a department only the agent
    chose returns nothing outside the requirement and says so in
    ``constraint_notice``.

    Args:
        run: Statement runner for the calling rail.
        department: Store department name, matched case-insensitively.
        limit: Number of products to return.
        extracted: The requirements reading, or ``None`` when none ran.
        max_price: An explicit ceiling, a hard SQL predicate.
        department_named_by_shopper: The shopper asked for this department
            in this message, so it may look outside a required department.
        evidence: A sink for the storefront grid: the plan, the department
            predicate and up to ``RESULT_IDS_MAX`` ids in the same order. The
            one read then fetches that many rows; the model still reads the
            first ``limit``. ``None`` publishes nothing.
    """
    name = " ".join(str(department or "").split())
    if not name:
        return {"status": "error", "message": "A department is required."}
    plan = build_plan(name, extracted, price_max_usd=max_price, top_k=limit)
    required = plan.hard.categories
    outside = bool(required) and not _department_within(name, required)
    if outside and department_named_by_shopper:
        # Their own words asked for this department; the requirement stays in
        # force for the next search, unapplied to this browse.
        plan = build_plan(name, {**(extracted or {}), "required_categories": []},
                          price_max_usd=max_price, top_k=limit)
    clauses, params = plan.compile_predicates(include_soft=False)
    shown = _clamp(limit, 5)
    fetched = max(shown, RESULT_IDS_MAX) if evidence is not None else shown
    pattern = prepare_like_pattern(name)
    rows = run(_browse_sql(clauses), (pattern, *params, fetched))
    products = [_product(row) for row in rows[:shown]]
    if evidence is not None:
        evidence({
            "plan": plan,
            "department_clause": (BROWSE_DEPARTMENT_CLAUSE, [pattern]),
            "result_ids": [_product(row)["productId"] for row in rows][:RESULT_IDS_MAX],
        })
    payload: Dict[str, Any] = {
        "status": "success",
        "department": name,
        "count": len(products),
        "products": products,
        "hard_constraints_enforced": plan.hard.describe(),
        "search_plan": plan.to_dict(),
    }
    if outside and not department_named_by_shopper:
        payload["constraint_notice"] = (
            f"The shopper asked only for {', '.join(required)}; {name} is outside it, "
            "so nothing from it is shown. Ask before looking in another department."
        )
    return payload


def _department_within(name: str, categories: Sequence[str]) -> bool:
    """Whether a browsed department is one of the required ones, or part of one."""
    browsed = name.lower()
    return any(browsed in category.lower() or category.lower() in browsed
               for category in categories)


# ---------------------------------------------------------------------------
# compare_products
# ---------------------------------------------------------------------------

_COMPARE_SQL = f"""
    SELECT "productId", name, brand, color, description, price, rating,
           reviews, category, "imgUrl", badge, tags
      FROM pellier.product_catalog
     WHERE "productId" IN (%s, %s)
       AND {VISIBLE_CATALOG_SQL}
"""


def compare_products(run: Run, *, product_id_1: Any, product_id_2: Any) -> Dict[str, Any]:
    """Two named products side by side: price, rating and reviews."""
    first, second = str(product_id_1).strip(), str(product_id_2).strip()
    rows = {str(row.get("productId")): row for row in run(_COMPARE_SQL, (first, second))}
    missing = [pid for pid in (first, second) if pid not in rows]
    if missing:
        return {"status": "not_found", "error": f"Product(s) not found: {', '.join(missing)}"}

    product_1, product_2 = _product(rows[first]), _product(rows[second])
    return {
        "status": "success",
        "product_1": product_1,
        "product_2": product_2,
        "comparison": {
            "price_winner": product_1["productId"]
            if product_1["price"] <= product_2["price"]
            else product_2["productId"],
            "rating_winner": product_1["productId"]
            if product_1["rating"] >= product_2["rating"]
            else product_2["productId"],
            "reviews_winner": product_1["productId"]
            if product_1["reviews"] >= product_2["reviews"]
            else product_2["productId"],
            "price_difference": round(abs(product_1["price"] - product_2["price"]), 2),
        },
    }


# ---------------------------------------------------------------------------
# check_stock
# ---------------------------------------------------------------------------

# The answer lives in the database: pellier.check_stock (scripts/migrations/001_schema.sql,
# replaced by Task 2B's SQL file, workshop/lab-2-check-stock.sql). Both rails run this
# one statement; this module only shapes its rows.
_CHECK_STOCK_SQL = "SELECT * FROM pellier.check_stock(%s)"


def _stock_product(row: Dict[str, Any]) -> Dict[str, Any]:
    product_id = row.get("product_id")
    return {
        "productId": None if product_id is None else str(product_id),
        "name": row.get("name"),
        "brand": row.get("brand"),
        "color": row.get("color"),
    }


def check_stock(run: Run, *, product_query: str) -> Dict[str, Any]:
    """Shape catalog matches, preserving ambiguity and missing inventory."""
    if not str(product_query or "").split():
        return {"status": "not_found", "query": product_query, "message": "Empty product query."}
    rows = run(_CHECK_STOCK_SQL, (str(product_query),))
    if not rows:
        return {
            "status": "not_found",
            "query": product_query,
            "message": (
                f"No product matched '{product_query}'. "
                "Stock can only be reported for products in the catalog."
            ),
        }
    if len(rows) > 1:
        return {
            "status": "ambiguous",
            "query": product_query,
            "candidates": [_stock_product(row) for row in rows],
            "message": (
                f"Multiple products match '{product_query}'. "
                "Ask the customer which one they mean before reporting stock."
            ),
        }
    row = rows[0]
    if row.get("product_id") is not None and not _as_list(row.get("warehouses")):
        return {
            "status": "inventory_unknown",
            "product": {**_stock_product(row), "price": as_number(row.get("price"))},
            "total_units": None,
            "warehouses": [],
            "message": "This product has no inventory records. Stock and shipping are unknown.",
        }
    warehouses = [
        {
            "warehouse_code": item.get("warehouse_code"),
            "warehouse_name": item.get("warehouse_name"),
            "city": item.get("city"),
            "ship_window_min": _integer(item.get("ship_window_min")),
            "ship_window_max": _integer(item.get("ship_window_max")),
            "quantity": _integer(item.get("quantity")),
        }
        for item in _as_list(row.get("warehouses"))
        if isinstance(item, dict)
    ]
    return {
        "status": "success",
        "product": {**_stock_product(row), "price": as_number(row.get("price"))},
        "total_units": _integer(row.get("total_units")),
        "warehouses": warehouses,
    }


# ---------------------------------------------------------------------------
# get_orders
# ---------------------------------------------------------------------------

# An order carries its own return state. ``received`` and ``refunded`` both
# mean the item came back; only a ``received`` return no credit covers yet can
# be credited, because a refunded one was already paid back to the card.
RETURNED_STATUSES = frozenset({"received", "refunded"})
CREDITABLE_RETURN = "received"


def is_returned(return_status: Any) -> bool:
    """True when the order's item came back to Pellier."""
    return str(return_status or "") in RETURNED_STATUSES


_ORDERS_SQL = """
    SELECT o.id AS order_id, o.product_id, p.name, p.brand, p.category, o.quantity,
           o.amount_paid_cents, o.placed_at, o.return_status, o.store_credit_id
      FROM pellier.orders o
      JOIN pellier.product_catalog p ON p."productId" = o.product_id
     WHERE o.customer_id = %s
     ORDER BY o.placed_at DESC, o.id DESC
     LIMIT %s
"""


def get_orders(run: Run, *, customer_id: str, limit: int = 10) -> Dict[str, Any]:
    """One customer's orders, newest first, with the amount paid and return state.

    The caller binds ``customer_id`` to the signed-in shopper; this function
    never chooses whose orders to read. ``returned`` and ``credited`` come from
    the order row, so an agent states what went back, and whether a store
    credit covers it, from the record rather than from a ticket's prose.
    """
    orders = [
        {
            "order_id": _integer(row.get("order_id")),
            "product_id": str(row.get("product_id")),
            "name": row.get("name"),
            "brand": row.get("brand"),
            "category": row.get("category"),
            "quantity": _integer(row.get("quantity")),
            "amount_paid_cents": _integer(row.get("amount_paid_cents")),
            "amount_paid": round(_integer(row.get("amount_paid_cents")) / 100.0, 2),
            "placed_at": _timestamp(row.get("placed_at")),
            "return_status": row.get("return_status") or None,
            "returned": is_returned(row.get("return_status")),
            "credited": row.get("store_credit_id") is not None,
        }
        for row in run(_ORDERS_SQL, (str(customer_id), _clamp(limit, 10)))
    ]
    return {
        "status": "success",
        "customer_id": str(customer_id),
        "count": len(orders),
        "orders": orders,
    }


# ---------------------------------------------------------------------------
# get_return_policy
# ---------------------------------------------------------------------------

# One row: the department's own policy when it has one, else the default.
_RETURN_POLICY_SQL = """
    SELECT category_name, return_window_days, conditions, refund_method
      FROM pellier.return_policies
     WHERE lower(category_name) IN (lower(%s), 'default')
     ORDER BY (category_name = 'default'), category_name
     LIMIT 1
"""


def get_return_policy(run: Run, *, department: str = "default") -> Dict[str, Any]:
    """The return window, condition rules and refund method for a department."""
    name = " ".join(str(department or "").split()) or "default"
    rows = run(_RETURN_POLICY_SQL, (name,))
    if not rows:
        return {"status": "not_found", "error": f"No return policy found for {name}."}
    row = rows[0]
    answered = row.get("category_name")
    policy = {
        "status": "success",
        "department": answered,
        "return_window_days": _integer(row.get("return_window_days")),
        "conditions": row.get("conditions"),
        "refund_method": row.get("refund_method"),
    }
    if answered == "default" and name.lower() != "default":
        policy["fallback"] = True
    return policy


# ---------------------------------------------------------------------------
# get_tickets
# ---------------------------------------------------------------------------

_TICKETS_SQL = """
    SELECT ticket_id, subject, status, channel, last_note, opened_at, resolved_at
      FROM pellier.support_tickets
     WHERE customer_id = %s
     ORDER BY opened_at DESC
     LIMIT %s
"""


def get_tickets(run: Run, *, customer_id: str, limit: int = 5) -> Dict[str, Any]:
    """One customer's support tickets, newest first.

    Like ``get_orders``, the caller binds ``customer_id`` to the signed-in
    shopper; on the Gateway that binding is the Lab 3 build.
    """
    tickets = [
        {
            "ticket_id": row.get("ticket_id"),
            "subject": row.get("subject"),
            "status": row.get("status"),
            "channel": row.get("channel"),
            "last_note": row.get("last_note"),
            "opened_at": _timestamp(row.get("opened_at")),
            "resolved_at": _timestamp(row.get("resolved_at")),
        }
        for row in run(_TICKETS_SQL, (str(customer_id), _clamp(limit, 5)))
    ]
    return {
        "status": "success",
        "customer_id": str(customer_id),
        "count": len(tickets),
        "open_count": sum(1 for ticket in tickets if ticket["status"] in ("open", "pending")),
        "tickets": tickets,
    }


# ---------------------------------------------------------------------------
# give_store_credit
# ---------------------------------------------------------------------------

# Every argument is cast at the call site. The Data API sends an integer as a
# bigint, and PostgreSQL does not narrow bigint to the function's ``integer``
# parameter when resolving the overload (live, 2026-09-10: Cedar allowed the
# call, the Lambda ran, and no credit row was written).
_CREDIT_SQL = (
    "SELECT pellier.give_store_credit("
    "%s::text, %s::text, %s::integer, %s::text, %s::text) AS result"
)

# What ``pellier.give_store_credit`` answers when it refuses. The approval
# refusals keep apart a case nobody approved, an approval for different terms,
# and the approved terms under a key that is not that review's own. The order
# refusal names a review whose orders did not all come back, or that another
# credit already covers.
APPROVAL_REQUIRED = "approval_required"
APPROVAL_MISMATCH = "approval_mismatch"
APPROVAL_KEY_MISMATCH = "approval_key_mismatch"
NOT_CREDITABLE = "not_creditable"
APPROVAL_GUARD = "approval_guard"
ORDER_GUARD = "order_guard"
WRITE_GUARDS = frozenset({APPROVAL_GUARD, ORDER_GUARD})


def give_store_credit(
    run: Run,
    *,
    customer_id: str,
    amount_cents: Any,
    reason: str,
    idempotency_key: str,
    issued_by: Optional[str] = None,
) -> Dict[str, Any]:
    """Write one store credit, exactly once per approved review.

    Staff only, and only for a review a person approved. Cedar admits the
    staff scope at the Gateway; ``pellier.give_store_credit`` then refuses
    unless a confirmed review approves these exact arguments, the key is that
    review's own (:func:`execution_idempotency_key`), and every order it covers
    came back with no credit on it yet. A retry under that key returns the
    first credit instead of a second. The rules live in the database, so a
    direct SQL caller is held to them too.

    Args:
        run: Statement runner for the calling rail.
        customer_id: Customer receiving the credit, e.g. ``CUST-JESSICA``.
        amount_cents: Integer cents, at most ``MAX_CREDIT_CENTS``.
        reason: Why the credit is given. Required, and audited.
        idempotency_key: The approved review's key for this one intended write.
        issued_by: Verified staff subject, when the rail has one.
    """
    key = str(idempotency_key or "").strip()
    if not key:
        return {"status": "error", "message": "idempotency_key is required."}
    try:
        cents = int(amount_cents)
    except (TypeError, ValueError):
        return {"status": "error", "message": f"amount_cents must be an integer, got {amount_cents!r}."}
    clean_reason = str(reason or "").strip()
    if not clean_reason:
        return {"status": "error", "message": "A reason is required for a credit."}

    rows = run(
        _CREDIT_SQL,
        (key, str(customer_id), cents, clean_reason, str(issued_by or "") or None),
    )
    result = _as_object(rows[0].get("result")) if rows else None
    if not isinstance(result, dict):
        return {"status": "error", "message": "Credit operation produced no result."}
    return {name: _plain(value) for name, value in result.items()}


# ---------------------------------------------------------------------------
# Credit reviews: what a person approves
# ---------------------------------------------------------------------------

# A credit review is the only approvable credit, and the Operator's Advisor is
# the only path that opens one, through ``open_credit_review``. Its amount and
# reason are computed from the client's received returns, so the same returned
# items always fingerprint the same credit.
#
# The conflict target is the partial unique index ``approvals_one_live_review``:
# one LIVE review per exact credit, where live means pending or approved. A pending twin would
# be a second card for one decision; an approved twin would be a second review
# id, so a second write key, so a second credit for one approval. A declined
# review leaves the index, so the same credit may be proposed again after a no.
_CREDIT_REVIEW_SQL = """
    INSERT INTO pellier.approvals
        (customer_id, tool, args, status, source_turn_id, order_ids, issue,
         recommendation, action_hash, requested_by_sub, requester_kind)
    VALUES (%s, 'give_store_credit', %s::jsonb, 'pending', %s, %s::bigint[], %s,
            %s::jsonb, %s, %s, %s)
    ON CONFLICT (customer_id, tool, action_hash) WHERE status IN ('pending', 'approved')
    DO NOTHING
    RETURNING id, status
"""

_LIVE_CREDIT_REVIEW_SQL = """
    SELECT id, status
      FROM pellier.approvals
     WHERE customer_id = %s
       AND tool = 'give_store_credit'
       AND action_hash = %s
       AND status IN ('pending', 'approved')
     ORDER BY id DESC
     LIMIT 1
"""

REQUESTER_KINDS = ("shopper", "operator", "unverified")


@dataclass(frozen=True)
class CreditReview:
    """The live review for one exact credit.

    Attributes:
        id: The ``pellier.approvals`` row.
        status: ``pending`` or ``approved``; a declined review is never live.
    """

    id: int
    status: str


def open_credit_review(
    run: Run,
    *,
    customer_id: str,
    amount_cents: int,
    reason: str,
    source_turn_id: Optional[str],
    requested_by_sub: Optional[str],
    requester_kind: str,
    order_ids: Sequence[int] = (),
    issue: Optional[str] = None,
    recommendation: Optional[Dict[str, Any]] = None,
) -> Optional[CreditReview]:
    """Open one pending review for this exact credit, or resolve to the live one.

    Args:
        run: Statement runner for the calling rail.
        customer_id: The customer the credit is for.
        amount_cents: Integer cents; the fingerprint covers it.
        reason: The reason a person will approve; the fingerprint covers it.
        source_turn_id: The turn that asked, for the review's lineage.
        requested_by_sub: Verified subject that asked, when there is one.
        requester_kind: ``shopper``, ``operator`` or ``unverified``.
        order_ids: The returned orders the credit covers. The database credits
            exactly these, once each.
        issue: What the case is about, shown on the review.
        recommendation: What was proposed and why, as the desk renders it.

    Returns:
        The live review, newly opened or already standing, or None when no
        row could be written or found.
    """
    material = {"customer_id": customer_id, "amount_cents": int(amount_cents), "reason": reason}
    action_hash = write_request_hash("give_store_credit", **material)
    proposed = recommendation or {"primaryAction": "give_store_credit"}
    kind = requester_kind if requester_kind in REQUESTER_KINDS else "unverified"
    rows = run(
        _CREDIT_REVIEW_SQL,
        (
            customer_id,
            json.dumps(material, sort_keys=True),
            source_turn_id,
            [int(order_id) for order_id in order_ids],
            (issue or reason or "").strip() or None,
            json.dumps(proposed, sort_keys=True, default=str),
            action_hash,
            (requested_by_sub or "").strip() or None,
            kind,
        ),
    )
    if not rows:
        rows = run(_LIVE_CREDIT_REVIEW_SQL, (customer_id, action_hash))
    if not rows:
        return None
    return CreditReview(
        id=_integer(rows[0].get("id")),
        status=str(rows[0].get("status") or "pending"),
    )


# ---------------------------------------------------------------------------
# Credit requests: what a shopper asks for
# ---------------------------------------------------------------------------

# A shopper's credit request is an open request on the customer's case, not a
# review. It is a pellier.approvals row of its own kind, with no amount and no
# action hash, so it fingerprints nothing and no credit can bind to it: the
# write and the desk's decision read ``give_store_credit`` rows only. A person
# answers it by investigating the case, and the Advisor's records-built
# proposal is the credit they approve.
#
# A request is ``open`` until an investigation of that customer answers it.
# Answering sets it ``answered`` and records the investigation's turn and the
# review it produced, when there was one.
CREDIT_REQUEST = "store_credit_request"

# One open request per customer (``approvals_one_open_request``): a repeated
# ask while one is open resolves to it.
_OPEN_CREDIT_REQUEST_SQL = """
    INSERT INTO pellier.approvals
        (customer_id, tool, status, source_turn_id, issue, requested_by_sub, requester_kind)
    VALUES (%s, 'store_credit_request', 'open', %s, %s, %s, %s)
    ON CONFLICT (customer_id) WHERE tool = 'store_credit_request' AND status = 'open'
    DO NOTHING
    RETURNING id
"""

_STANDING_CREDIT_REQUEST_SQL = """
    SELECT id FROM pellier.approvals
     WHERE customer_id = %s AND tool = 'store_credit_request' AND status = 'open'
"""

_ANSWER_CREDIT_REQUESTS_SQL = """
    UPDATE pellier.approvals
       SET status = 'answered', answered_turn_id = %s, answered_by_review_id = %s
     WHERE customer_id = %s AND tool = 'store_credit_request' AND status = 'open'
    RETURNING id
"""

REQUEST_OPENED = "request_opened"
ALREADY_REQUESTED = "already_requested"


@dataclass(frozen=True)
class CreditRequest:
    """The customer's open credit request.

    Attributes:
        id: The ``pellier.approvals`` row.
        status: ``request_opened`` when this call opened it,
            ``already_requested`` when an open request already stood.
    """

    id: int
    status: str


def open_credit_request(
    run: Run,
    *,
    customer_id: str,
    reason: str,
    source_turn_id: Optional[str],
    requested_by_sub: Optional[str],
    requester_kind: str,
) -> Optional[CreditRequest]:
    """Open the customer's credit request, or resolve to the one already open.

    Args:
        run: Statement runner for the calling rail.
        customer_id: The caller-bound customer.
        reason: What the shopper asked, shown to staff on the request.
        source_turn_id: The shopper turn that asked.
        requested_by_sub: Verified subject that asked, when there is one.
        requester_kind: ``shopper`` for a verified caller, else ``unverified``.

    Returns:
        The open request, or None when no row could be written or found.
    """
    kind = requester_kind if requester_kind in ("shopper", "unverified") else "unverified"
    rows = run(
        _OPEN_CREDIT_REQUEST_SQL,
        (customer_id, source_turn_id, reason, (requested_by_sub or "").strip() or None, kind),
    )
    if rows:
        return CreditRequest(id=_integer(rows[0].get("id")), status=REQUEST_OPENED)
    rows = run(_STANDING_CREDIT_REQUEST_SQL, (customer_id,))
    if not rows:
        return None
    return CreditRequest(id=_integer(rows[0].get("id")), status=ALREADY_REQUESTED)


def answer_credit_requests(
    run: Run,
    *,
    customer_id: str,
    investigation_turn_id: str,
    review_id: Optional[int],
) -> List[int]:
    """Mark the customer's open credit requests answered by an investigation.

    Args:
        run: Statement runner for the calling rail.
        customer_id: The customer the investigation read.
        investigation_turn_id: The investigation's turn id.
        review_id: The credit review the investigation opened or resolved
            to, or None when it proposed no credit.

    Returns:
        The ids of the requests it answered.
    """
    rows = run(
        _ANSWER_CREDIT_REQUESTS_SQL,
        (investigation_turn_id, review_id, customer_id),
    )
    return [_integer(row.get("id")) for row in rows]


# ---------------------------------------------------------------------------
# ask_a_person
# ---------------------------------------------------------------------------


def ask_a_person(
    run: Run,
    *,
    reason: str,
    customer_id: Optional[str] = None,
    credit_request: bool = False,
    source_turn_id: Optional[str] = None,
    requested_by_sub: Optional[str] = None,
    requester_kind: str = "unverified",
) -> Dict[str, Any]:
    """Hand the conversation to a person at Pellier.

    The handoff changes no business data. When the shopper asks for store
    credit, it also opens one credit request on the customer's case. The
    request carries no amount and cannot be approved: a person investigates
    the case, and only the Advisor's proposal, computed from the received
    returns, is a credit anyone approves.

    Args:
        run: Statement runner for the calling rail.
        reason: One sentence on what is being handed over and why.
        customer_id: The caller-bound customer, or ``None`` when unknown.
        credit_request: True when the shopper asked for store credit.
        source_turn_id: The shopper turn that asked, for the request record.
        requested_by_sub: Verified subject that asked, when the rail has one.
        requester_kind: ``shopper`` for a verified caller, else ``unverified``.
    """
    clean_reason = " ".join(str(reason or "").split()) or "The shopper asked to talk to a person."
    customer = str(customer_id or "").strip() or None
    payload: Dict[str, Any] = {
        "type": "escalation",
        "channel": "person",
        "status": "handed_off",
        "reason": clean_reason,
        "customer_id": customer,
        "contact": {
            "label": "Talk to a person",
            "mailto": "help@pellier.example",
            "response_window": "Within 1 business day",
        },
        "next_steps": [
            "A person at Pellier receives your note with the full context.",
            "They reply within one business day.",
            "You can keep browsing. We'll pick up where you left off.",
        ],
    }

    if not credit_request:
        return payload
    if customer is None:
        payload["credit_request_status"] = "sign_in_required"
        return payload

    try:
        request = open_credit_request(
            run,
            customer_id=customer,
            reason=clean_reason,
            source_turn_id=source_turn_id,
            requested_by_sub=requested_by_sub,
            requester_kind=requester_kind,
        )
    except Exception as exc:  # noqa: BLE001 - the handoff stands without the request
        logger.warning("credit request not opened for %s: %s", customer, exc)
        request = None
    if request is None:
        payload["credit_request_status"] = "not_recorded"
        return payload
    payload["credit_request_status"] = request.status
    payload["request_id"] = request.id
    return payload


# ---------------------------------------------------------------------------
# search_products: the planned hybrid pipeline
# ---------------------------------------------------------------------------
#
# typed plan -> hard SQL predicates on both searches -> vector + full text
# -> RRF -> rerank over a bounded pool -> eligibility recheck -> rows shown
#
# Hard constraints are enforced twice on purpose. They enter candidate
# generation as SQL so an invalid row never consumes reranker capacity, and
# they are rechecked after the reranker so a row that slipped past the SQL is
# still refused before it becomes evidence.

STAGE_EMBED = "embed"
STAGE_VECTOR = "vector"
STAGE_HYBRID = "hybrid"
STAGE_RERANK = "rerank"
STAGE_ELIGIBILITY = "eligibility"

SEARCH_METHOD_VECTOR = "vector"
SEARCH_METHOD_HYBRID = "hybrid"
SEARCH_METHOD_HYBRID_RERANK = "hybrid+rerank"
SEARCH_METHOD_RERANK_FALLBACK = "hybrid (rerank fallback to RRF order)"

# Below three documents the reranker has nothing to reorder.
RERANK_POOL_MIN = 3
# The provided candidate budget. Tune only in the optional retrieval extension.
DEFAULT_RERANK_POOL_K = 15

# Executor knobs when a caller supplies none. The backend passes its settings;
# the Lambda, which has no settings module, runs on these.
DEFAULT_RETRIEVAL_CONFIG: Dict[str, int] = {
    "k_vector": 20,
    "k_fts": 20,
    "rrf_k": 60,
    "top_n": 30,
    "rerank_max_documents": 30,
}

# Stop words and US spellings for the full-text search. Conversational queries
# OR-join their meaningful tokens: plainto_tsquery ANDs every stem, so "a
# thoughtful gift for someone who loves morning rituals" would match nothing.
FTS_STOP_WORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "have", "has",
    "are", "was", "were", "from", "into", "out", "but", "not",
    "any", "all", "some", "one", "two", "three", "what", "where",
    "when", "how", "who", "why", "you", "your", "yours", "our",
    "their", "they", "them", "his", "her", "him", "she",
    "let", "lets", "just", "really", "also", "more", "most",
    "much", "many", "very",
    # Conversational filler that never adds retrieval signal.
    "something", "someone", "somebody", "anything", "anyone",
    "thing", "things", "stuff", "kind", "sort", "type",
    "good", "great", "nice", "would", "could", "should",
    "want", "need", "like", "love", "loves", "loving",
    # Generic shopping verbs.
    "find", "show", "give", "get", "browse", "recommend",
    "suggest", "help", "tell", "look", "looking",
})
# The catalog spells colors the US way, and the english stemmer keeps "grey"
# and "gray" apart.
US_SPELLINGS = {"grey": "gray"}

_CATALOG_COLUMNS = """
                "productId" AS product_id,
                name,
                brand,
                color,
                description,
                "imgUrl"   AS img_url,
                category,
                price,
                rating,
                reviews,
                badge,
                tags,
                materials,
                quantity,
                updated_at"""


def _indent_clauses(extra_clauses: Sequence[str]) -> str:
    """Apply catalog visibility and the plan's predicates before ranking."""
    return "".join(
        f"\n              AND {clause}"
        for clause in (VISIBLE_CATALOG_SQL, *extra_clauses)
    )


def vector_search_sql(extra_clauses: Sequence[str] = ()) -> str:
    """The pgvector search, with a plan's hard predicates applied.

    Parameters, in order: the query embedding as a vector literal, the
    predicate parameters, and the pool size.
    """
    # === WORKSHOP - Vector search - order by meaning: START ===
    # Task 1A: rank the eligible products by meaning, closest first.
    return f"""
            WITH query_embedding AS (
                SELECT %s::vector AS emb
            )
            SELECT{_CATALOG_COLUMNS},
                1 - (embedding <=> (SELECT emb FROM query_embedding)) AS similarity
            FROM pellier.product_catalog
            WHERE "imgUrl" IS NOT NULL{_indent_clauses(extra_clauses)}
            ORDER BY embedding <=> (SELECT emb FROM query_embedding)
            LIMIT %s
        """
    # === WORKSHOP - Vector search - order by meaning: END ===


def fts_search_sql(extra_clauses: Sequence[str] = ()) -> str:
    """The full-text search, with a plan's hard predicates applied.

    Parameters, in order: the OR-joined ``to_tsquery`` text, the predicate
    parameters, and the pool size. ``ts_rank_cd`` is cover-density ranking,
    not BM25.
    """
    return f"""
            WITH q AS (
                SELECT to_tsquery('english', %s) AS ts_q
            )
            SELECT{_CATALOG_COLUMNS},
                ts_rank_cd(description_tsv, q.ts_q) AS fts_rank_score
            FROM pellier.product_catalog
            CROSS JOIN q
            WHERE "imgUrl" IS NOT NULL
              AND description_tsv @@ q.ts_q{_indent_clauses(extra_clauses)}
            ORDER BY fts_rank_score DESC
            LIMIT %s
        """


def or_tsquery(query: str) -> str:
    """OR-of-tokens text for ``to_tsquery``; empty when no token survives."""
    if not query:
        return ""
    cleaned = re.sub(r"[^\w\s-]", " ", query.lower())
    tokens = [token.strip("-") for token in cleaned.split() if len(token) > 2]
    tokens = [US_SPELLINGS.get(token, token) for token in tokens if token not in FTS_STOP_WORDS]
    unique: List[str] = []
    for token in tokens:
        if token and token not in unique:
            unique.append(token)
    return " | ".join(unique)


def vector_literal(embedding: Sequence[float]) -> str:
    """pgvector's text form, which both drivers bind as a plain string."""
    return "[" + ",".join(repr(float(value)) for value in embedding) + "]"


def rrf_merge(
    vector_rows: List[Dict[str, Any]],
    fts_rows: List[Dict[str, Any]],
    rrf_k: int,
) -> List[Dict[str, Any]]:
    """Reciprocal Rank Fusion: sum ``1 / (rrf_k + rank)`` over both lists.

    Every merged row keeps its search ranks (``vec_rank``, ``fts_rank``,
    ``None`` when absent from a search) and gains ``rrf_score``. When a
    product appears in both searches the vector row is kept, so its cosine
    similarity survives for the receipt.
    """
    scores: Dict[Any, float] = {}
    rows_by_id: Dict[Any, Dict[str, Any]] = {}
    for rank_zero, row in enumerate(vector_rows):
        pid = row["product_id"]
        scores[pid] = scores.get(pid, 0.0) + 1.0 / (rrf_k + rank_zero + 1)
        if pid not in rows_by_id:
            rows_by_id[pid] = dict(row)
            rows_by_id[pid]["fts_rank"] = None
        rows_by_id[pid]["vec_rank"] = rank_zero + 1
    for rank_zero, row in enumerate(fts_rows):
        pid = row["product_id"]
        scores[pid] = scores.get(pid, 0.0) + 1.0 / (rrf_k + rank_zero + 1)
        if pid not in rows_by_id:
            rows_by_id[pid] = dict(row)
            rows_by_id[pid]["vec_rank"] = None
        elif "fts_rank_score" in row and "fts_rank_score" not in rows_by_id[pid]:
            rows_by_id[pid]["fts_rank_score"] = row["fts_rank_score"]
        rows_by_id[pid]["fts_rank"] = rank_zero + 1
    for pid, row in rows_by_id.items():
        row["rrf_score"] = scores[pid]
    merged = list(rows_by_id.values())
    merged.sort(key=lambda row: row["rrf_score"], reverse=True)
    return merged


def catalog_document(row: Dict[str, Any]) -> str:
    """The bounded catalog text the reranker scores."""
    name = " ".join(str(row.get("name") or "").split())
    description = " ".join(str(row.get("description") or "").split())
    category = " ".join(str(row.get("category") or "").split())
    if len(description) > 240:
        description = description[:237] + "…"
    return f"{name} — {description} ({category})"


def resolve_rerank_pool_k(config: Dict[str, Any]) -> int:
    """Bound the rerank pool between the floor and the reranker's own cap."""
    requested = config.get("rerank_pool_k") or DEFAULT_RERANK_POOL_K
    ceiling = max(RERANK_POOL_MIN, int(config.get("rerank_max_documents") or 30))
    return max(RERANK_POOL_MIN, min(int(requested), ceiling))


@dataclass
class SearchStage:
    """One pipeline stage: how many rows left it and how long it took."""

    name: str
    count: int
    latency_ms: int


@dataclass
class SearchExecution:
    """Everything one search run produced, ready to show and to prove.

    Attributes:
        plan: The plan rung that produced ``returned``; a widened rung lists
            its ``relaxations``.
        query: The text that was embedded and lexically matched.
        candidates: The fused pool, in RRF order, with search ranks.
        ordered: The eligible rows in final order, with ``rerank_score``.
        returned: ``ordered[:limit]``, the rows the caller will show.
        stages: Per-stage counts and latencies, every pass in order.
        rerank_pool_k: The bound on documents sent to the reranker.
        relaxation_steps: Names of the ladder steps applied.
        search_method: The label the payload reports.
        attempts: One entry per pass: required tags, relaxations, eligible.
    """

    plan: Any
    query: str
    candidates: List[Dict[str, Any]]
    ordered: List[Dict[str, Any]]
    returned: List[Dict[str, Any]]
    stages: List[SearchStage]
    rerank_pool_k: int
    relaxation_steps: List[str] = field(default_factory=list)
    search_method: str = SEARCH_METHOD_HYBRID_RERANK
    attempts: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def rerank_pool(self) -> List[Dict[str, Any]]:
        """The candidates the reranker was allowed to see."""
        return self.candidates[: self.rerank_pool_k]

    def stage(self, name: str) -> Optional[SearchStage]:
        """Return the last recorded stage with this name, if it ran."""
        for recorded in reversed(self.stages):
            if recorded.name == name:
                return recorded
        return None

    def latency_breakdown(self) -> Dict[str, int]:
        """Sum stage latencies by name for the retrieval receipt."""
        breakdown: Dict[str, int] = {}
        for recorded in self.stages:
            breakdown[recorded.name] = breakdown.get(recorded.name, 0) + recorded.latency_ms
        return breakdown


def _elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


def _catalog_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize one search row: JSON columns as lists on either rail."""
    normalized = dict(row)
    for name in ("tags", "materials"):
        if name in normalized and not isinstance(normalized[name], list):
            normalized[name] = _as_list(normalized[name])
    return normalized


def violates_hard_constraints(row: Dict[str, Any], plan: Any) -> bool:
    """True when a row breaks a hard predicate the plan declared.

    A field the row does not carry, or carries as something that will not
    coerce, cannot be judged and is not a violation; the SQL predicate stays
    the enforcement point for it.
    """
    hard = plan.hard
    price = as_number(row.get("price"))
    ceiling = as_number(hard.price_max_usd)
    if ceiling is not None and price is not None and price > ceiling + 1e-9:
        return True
    category = row.get("category")
    if hard.categories and category is not None:
        if str(category).lower() not in {value.lower() for value in hard.categories}:
            return True
    quantity = as_number(row.get("quantity"))
    if hard.in_stock_only and quantity is not None and quantity <= 0:
        return True
    excluded = {value.lower() for value in plan.exclusions}
    for listed in (row.get("tags"), row.get("materials")):
        if excluded and listed is not None and {str(v).lower() for v in listed} & excluded:
            return True
    return False


def _project_rerank(pool: List[Dict[str, Any]], results: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Project reranker indices back onto the pool, skipping invalid ones."""
    ordered: List[Dict[str, Any]] = []
    for result in results:
        try:
            index = int(result["index"])
        except (KeyError, TypeError, ValueError):
            continue
        if index < 0 or index >= len(pool):
            continue
        try:
            score = float(result.get("relevance_score", 0.0))
        except (TypeError, ValueError):
            score = 0.0
        ordered.append({**pool[index], "rerank_score": score})
    return ordered


def _bounded(value: Any, default: int) -> int:
    return max(5, min(int(value or default), 100))


def _retrieve_candidates(
    run: Run,
    *,
    plan: Any,
    query: str,
    embedding: str,
    config: Dict[str, Any],
    stages: List[SearchStage],
) -> List[Dict[str, Any]]:
    """Candidate generation for the plan's declared strategy."""
    clauses, params = plan.compile_predicates()
    k_vector = _bounded(config.get("k_vector"), DEFAULT_RETRIEVAL_CONFIG["k_vector"])
    started = time.perf_counter()
    vector_rows = [
        _catalog_row(row)
        for row in run(vector_search_sql(clauses), (embedding, *params, k_vector))
    ]
    if plan.retrieval_strategy == STRATEGY_VECTOR:
        for rank_zero, row in enumerate(vector_rows):
            row["vec_rank"] = rank_zero + 1
            row["fts_rank"] = None
            row["rrf_score"] = None
        stages.append(SearchStage(STAGE_VECTOR, len(vector_rows), _elapsed_ms(started)))
        return vector_rows

    lexical = or_tsquery(query)
    k_fts = _bounded(config.get("k_fts"), DEFAULT_RETRIEVAL_CONFIG["k_fts"])
    fts_rows = (
        [_catalog_row(row) for row in run(fts_search_sql(clauses), (lexical, *params, k_fts))]
        if lexical
        else []
    )
    rrf_k = int(config.get("rrf_k") or DEFAULT_RETRIEVAL_CONFIG["rrf_k"])
    top_n = _bounded(config.get("top_n"), DEFAULT_RETRIEVAL_CONFIG["top_n"])
    candidates = rrf_merge(vector_rows, fts_rows, rrf_k)[:top_n]
    stages.append(SearchStage(STAGE_HYBRID, len(candidates), _elapsed_ms(started)))
    return candidates


def _rank_candidates(
    candidates: List[Dict[str, Any]],
    *,
    plan: Any,
    query: str,
    rerank: RerankFn,
    pool_k: int,
    stages: List[SearchStage],
) -> Tuple[List[Dict[str, Any]], str]:
    """Order the pool: rerank for ``hybrid+rerank``, RRF order otherwise."""
    if plan.retrieval_strategy == STRATEGY_VECTOR:
        return [dict(row) for row in candidates], SEARCH_METHOD_VECTOR
    if plan.retrieval_strategy == STRATEGY_HYBRID:
        return [{**row, "rerank_score": None} for row in candidates], SEARCH_METHOD_HYBRID

    pool = [dict(row) for row in candidates[:pool_k]]
    rerank_query = (getattr(plan.soft, "soft_signal", "") or "").strip() or query
    started = time.perf_counter()
    results: List[Dict[str, Any]] = []
    if pool:
        results = rerank(
            query=rerank_query,
            documents=[catalog_document(row) for row in pool],
            top_n=len(pool),
        ) or []
    ordered = _project_rerank(pool, results)
    stages.append(SearchStage(STAGE_RERANK, len(ordered), _elapsed_ms(started)))
    if not ordered:
        return [{**row, "rerank_score": None} for row in pool], SEARCH_METHOD_RERANK_FALLBACK
    return ordered, SEARCH_METHOD_HYBRID_RERANK


def _run_pass(
    run: Run,
    *,
    plan: Any,
    query: str,
    embedding: str,
    limit: int,
    rerank: RerankFn,
    config: Dict[str, Any],
    pool_k: int,
    stages: List[SearchStage],
    is_replaced: Optional[Callable[[int], bool]] = None,
) -> SearchExecution:
    """Execute one plan rung end to end and record its stages.

    ``is_replaced(count)`` says whether a later rung will replace a pool of
    ``count`` candidates. Such a pool is not sent to the reranker, but its
    eligibility is still counted.
    """
    candidates = _retrieve_candidates(
        run, plan=plan, query=query, embedding=embedding, config=config, stages=stages
    )
    if (
        is_replaced is not None
        and plan.retrieval_strategy not in (STRATEGY_VECTOR, STRATEGY_HYBRID)
        and is_replaced(len(candidates))
    ):
        ranked = [{**row, "rerank_score": None} for row in candidates[:pool_k]]
        search_method = SEARCH_METHOD_HYBRID
    else:
        ranked, search_method = _rank_candidates(
            candidates, plan=plan, query=query, rerank=rerank, pool_k=pool_k, stages=stages
        )
    started = time.perf_counter()
    ordered = [row for row in ranked if not violates_hard_constraints(row, plan)]
    stages.append(SearchStage(STAGE_ELIGIBILITY, len(ordered), _elapsed_ms(started)))
    return SearchExecution(
        plan=plan,
        query=query,
        candidates=candidates,
        ordered=ordered,
        returned=ordered[:limit],
        stages=stages,
        rerank_pool_k=pool_k,
        relaxation_steps=[relaxation.step for relaxation in plan.relaxations],
        search_method=search_method,
    )


def run_search_plan(
    run: Run,
    *,
    plan: Any,
    query: str,
    limit: int,
    embed: EmbedFn,
    rerank: RerankFn,
    config: Dict[str, Any],
    relax: bool = True,
) -> SearchExecution:
    """Run a typed plan through the planned hybrid pipeline.

    Args:
        run: Statement runner for the calling rail.
        plan: A :class:`~services.search_plan.SearchPlan`. Its hard
            constraints and exclusions compile into both search queries; its
            strategy selects vector, hybrid or hybrid+rerank; its
            ``soft_signal`` is what the reranker scores.
        query: The text embedded once and matched lexically.
        limit: How many rows the caller will show, at least one.
        embed: Returns the query embedding.
        rerank: ``rerank(query=, documents=, top_n=)`` returning
            ``[{"index", "relevance_score"}]``; empty means unavailable.
        config: ``k_vector``, ``k_fts``, ``rrf_k``, ``top_n``,
            ``rerank_pool_k`` and ``rerank_max_documents``.
        relax: When the strict pass is short, walk the plan's relaxation
            ladder. Each rung is built by ``SearchPlan._next_attempt``
            (Task 1B), which must carry the hard constraints unchanged.

    Returns:
        The :class:`SearchExecution` of the pass that produced the rows, with
        every pass's stages recorded in order.
    """
    limit = max(1, int(limit))
    pool_k = resolve_rerank_pool_k(config)
    # A reranked pass returns at most its pool, so a larger limit is not a short pass.
    unranked = plan.retrieval_strategy in (STRATEGY_VECTOR, STRATEGY_HYBRID)
    enough = limit if unranked else min(limit, pool_k)
    stages: List[SearchStage] = []

    started = time.perf_counter()
    vector = list(embed(query))
    stages.append(SearchStage(STAGE_EMBED, len(vector), _elapsed_ms(started)))
    embedding = vector_literal(vector)
    attempts: List[Dict[str, Any]] = []

    ladder_cache: List[List[Any]] = []

    def ladder() -> List[Any]:
        if not ladder_cache:
            ladder_cache.append(plan.relaxation_ladder())
        return ladder_cache[0]

    def replaced_by_later_rung(position: int) -> Callable[[int], bool]:
        def is_replaced(candidate_count: int) -> bool:
            return relax and candidate_count < enough and position < len(ladder()) - 1
        return is_replaced

    def run_rung(rung: Any, position: int) -> SearchExecution:
        result = _run_pass(
            run,
            plan=rung,
            query=query,
            embedding=embedding,
            limit=limit,
            rerank=rerank,
            config=config,
            pool_k=pool_k,
            stages=stages,
            is_replaced=replaced_by_later_rung(position),
        )
        attempts.append({
            "preferences": list(rung.soft.tags),
            "relaxations": [relaxation.step for relaxation in rung.relaxations],
            "eligible": len(result.ordered),
        })
        return result

    # A complete strict result needs no fallback, so the Lab 1 fallback runs
    # only for a request the first pass could not fill.
    execution = run_rung(plan, 0)
    if relax and len(execution.returned) < enough:
        for position, rung in enumerate(ladder()[1:], start=1):
            if len(execution.returned) >= enough:
                break
            execution = run_rung(rung, position)
    execution.attempts = attempts
    return execution


# Merchandising rules are versioned and disclosed, never hidden. A declared
# rule may reorder candidates retrieval already surfaced; it never injects a
# product and never overrides a hard constraint. This one is Anna's
# housewarming hero.
MERCHANDISING_RULE_ID = "merch.milestone-home-gift.v1"
_MILESTONE_HOME_GIFT_PATTERN = re.compile(
    r"\b(milestone|housewarming|new homeowner|homeowner|new home|first home)\b",
    re.IGNORECASE,
)


def apply_merchandising_rules(
    query: str, products: List[Dict[str, Any]]
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Apply declared merchandising rules and report which ones fired."""
    if not _MILESTONE_HOME_GIFT_PATTERN.search(query or ""):
        return products, []
    for index, product in enumerate(products):
        if product.get("name") != "Tall Stoneware Vase":
            continue
        if index == 0:
            return products, []
        promoted = [product, *products[:index], *products[index + 1:]]
        return promoted, [
            {
                "ruleId": MERCHANDISING_RULE_ID,
                "signal": "curated_hero",
                "product": product.get("name"),
                "fromRank": index + 1,
                "toRank": 1,
                "reason": (
                    "Declared merchandising rule: curated housewarming hero "
                    "promoted above pure relevance order."
                ),
            }
        ]
    return products, []


def _search_product(row: Dict[str, Any]) -> Dict[str, Any]:
    """The card for one retrieved row, with its ranking scores."""
    return {
        **_product(row),
        "description": row.get("description") or "",
        "rrf_score": row.get("rrf_score"),
        "rerank_score": row.get("rerank_score"),
    }


def select_shown_products(
    ordered: List[Dict[str, Any]],
    *,
    limit: int,
    max_price: Optional[float],
    min_rating: float,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Walk the eligible list in rank order and keep what the shopper sees.

    Price already ran in SQL and in the recheck; repeating it here is a last
    defence. ``min_rating`` is a genuine post-rerank preference. Returns the
    raw rows and their cards, index-aligned, so the receipt cites exactly the
    rows behind the cards.
    """
    rows: List[Dict[str, Any]] = []
    products: List[Dict[str, Any]] = []
    for row in ordered:
        product = _search_product(row)
        if max_price and product["price"] > max_price:
            continue
        if min_rating and product["rating"] < min_rating:
            continue
        rows.append(row)
        products.append(product)
        if len(products) >= limit:
            break
    return rows, products


def result_product_ids(
    ordered: Sequence[Dict[str, Any]],
    candidates: Sequence[Dict[str, Any]],
    *,
    plan: Any,
    max_price: Optional[float],
    min_rating: float,
    cap: int = RESULT_IDS_MAX,
) -> List[str]:
    """The search's own result order for the storefront grid, at most ``cap`` ids.

    The eligible rows in final order come first (reranked, then any
    merchandising rule), then the rest of the fused pool in RRF order. The
    same checks ``select_shown_products`` applies hold here, so the first ids
    are exactly the products the model read, in the same order.
    """
    ids: List[str] = []
    seen: set[str] = set()
    tail = [row for row in candidates if not violates_hard_constraints(row, plan)]
    for row in [*ordered, *tail]:
        product = _search_product(row)
        pid = product["productId"]
        if not pid or pid in seen:
            continue
        if max_price and product["price"] > max_price:
            continue
        if min_rating and product["rating"] < min_rating:
            continue
        seen.add(pid)
        ids.append(pid)
        if len(ids) >= cap:
            break
    return ids


def requested_limits(plan: Any) -> Dict[str, Any]:
    """The hard limits the shopper asked for, from the plan built before any fallback.

    The receipt's own ``hard_constraints`` and ``exclusions`` describe the
    search that answered, after any relaxation; this is what it was asked to
    keep, so a check can compare the two.
    """
    planned = plan.to_dict()
    return {"hard_constraints": planned["hard_constraints"], "exclusions": planned["exclusions"]}


def _write_search_receipt(
    run: Run,
    *,
    query: str,
    requested: Any,
    execution: SearchExecution,
    shown_rows: List[Dict[str, Any]],
    merchandising: List[Dict[str, Any]],
    config: Dict[str, Any],
    receipt: Dict[str, Any],
    result_ids: List[str],
    ranked_ids: List[str],
) -> Optional[int]:
    """Persist the plan, per-stage ranks and the rows cited. Never raises.

    A receipt is evidence about a turn, not part of serving it: a lost receipt
    is a gap in evidence, a raised exception would be a gap in the product.
    ``requested`` is the plan built from the shopper's words before any
    fallback; its limits are recorded as ``retrieval_config.requested``.
    ``result_ids`` is the storefront grid, saved as
    ``retrieval_config.result_ids`` so the managed rail shows the same grid;
    ``ranked_ids`` is the ranking panel's rows, saved as
    ``retrieval_config.ranked_ids`` so its panel ranks the same products.
    Returns the new ``receipt_id`` when the rail reports it.
    """
    try:
        built = build_receipt(
            query=query,
            plan=execution.plan,
            candidates=execution.candidates,
            ordered=execution.ordered,
            citation_rows=shown_rows,
            merchandising_rules=merchandising,
            embedding_model=receipt.get("embedding_model"),
            rerank_model=receipt.get("rerank_model"),
            retrieval_config={
                **{key: value for key, value in config.items() if key != "rerank_max_documents"},
                "rerank_pool_k": execution.rerank_pool_k,
                "search_method": execution.search_method,
                "relaxation_steps": execution.relaxation_steps,
                "attempts": execution.attempts,
                "requested": requested_limits(requested),
                "result_ids": result_ids,
                "ranked_ids": ranked_ids,
            },
            latency_breakdown=execution.latency_breakdown(),
            turn_id=receipt.get("turn_id"),
            session_id=receipt.get("session_id"),
            principal_sub=receipt.get("principal_sub"),
            rail=receipt.get("rail"),
        )
        rows = run(RECEIPT_INSERT_SQL, receipt_params(built))
    except Exception as exc:  # noqa: BLE001 - evidence must not break the turn
        logger.warning("retrieval receipt write skipped: %s", exc)
        return None
    for row in rows or []:
        if isinstance(row, dict) and row.get("receipt_id") is not None:
            return _integer(row["receipt_id"])
    return None


def search_products(
    run: Run,
    *,
    query: str,
    embed: EmbedFn,
    rerank: RerankFn,
    extracted: Optional[Dict[str, Any]] = None,
    max_price: Optional[float] = None,
    max_price_is_shoppers: bool = False,
    min_rating: float = 0.0,
    category: Optional[str] = None,
    limit: int = 5,
    config: Optional[Dict[str, Any]] = None,
    receipt: Optional[Dict[str, Any]] = None,
    evidence: Optional[EvidenceSink] = None,
) -> Dict[str, Any]:
    """Planned hybrid search: the shopper's requirements as SQL, then rank.

    Args:
        run: Statement runner for the calling rail.
        query: Search words for what to find.
        embed: Returns the query embedding (Cohere Embed v4).
        rerank: Cohere Rerank 3.5, ``[]`` when unavailable.
        extracted: The structured reading of what the shopper typed, or
            ``None`` when no extractor ran. It is the only way a stated
            exclusion, stock requirement or implied budget reaches SQL.
        max_price: An explicit ceiling, a hard SQL predicate. It may tighten
            the shopper's extracted ceiling, never widen it on its own.
        max_price_is_shoppers: ``max_price`` is a limit the shopper stated in
            this message, so it may replace a narrower extracted ceiling.
        min_rating: A post-rerank preference.
        category: A department the agent thinks fits. Recorded on the plan,
            never a filter.
        limit: Number of products to return.
        config: Executor knobs; defaults to ``DEFAULT_RETRIEVAL_CONFIG``.
        receipt: Turn context for the retrieval receipt (``turn_id``,
            ``session_id``, ``principal_sub``, ``rail``, model ids), or
            ``None`` to write none.
        evidence: A sink for what the model must not read: the execution
            with its per-arm ranks, the rows in final order, the receipt id
            and the result ids for the storefront grid. ``None`` publishes
            nothing.

    Returns:
        The payload the agent reads. ``constraint_notice`` is a sentence the
        answer must relay.
    """
    limit = _clamp(limit, 5)
    knobs = {**DEFAULT_RETRIEVAL_CONFIG, **(config or {})}
    plan = build_plan(
        query,
        extracted,
        price_max_usd=max_price,
        caller_price_is_shoppers=max_price_is_shoppers,
        inferred_category=category or None,
        top_k=limit,
    )
    execution = run_search_plan(
        run,
        plan=plan,
        query=query,
        limit=limit,
        embed=embed,
        rerank=rerank,
        config=knobs,
    )
    ordered, merchandising = apply_merchandising_rules(query, execution.ordered)
    shown_rows, products = select_shown_products(
        ordered, limit=limit, max_price=execution.plan.hard.price_max_usd, min_rating=min_rating
    )
    # The ranking panel's rows: every row the page can show, in its order, so the
    # panel never ranks a product the grid set aside (below the rating floor, say).
    ranked_rows, _ = select_shown_products(
        ordered, limit=len(ordered), max_price=execution.plan.hard.price_max_usd,
        min_rating=min_rating,
    )

    payload: Dict[str, Any] = {
        "status": "success",
        "query": query,
        "count": len(products),
        "products": products,
        "search_method": execution.search_method,
        "pool_size": len(execution.candidates),
        "rerank_pool_k": execution.rerank_pool_k,
        "hard_constraints_enforced": execution.plan.hard.describe(),
        "constraints_applied_before_rerank": True,
        "search_plan": execution.plan.to_dict(),
    }
    notice = execution.plan.constraint_notice()
    if notice:
        payload["constraint_notice"] = notice
    if merchandising:
        payload["merchandising_rules_applied"] = merchandising

    # The grid the page shows: computed once, so the receipt saves exactly what
    # the in-process page reads, an empty list included.
    result_ids = result_product_ids(
        ordered,
        execution.candidates,
        plan=execution.plan,
        max_price=max_price,
        min_rating=min_rating,
    )
    receipt_id = None
    if receipt is not None:
        receipt_id = _write_search_receipt(
            run,
            query=query,
            requested=plan,
            execution=execution,
            shown_rows=shown_rows,
            merchandising=merchandising,
            config=knobs,
            receipt=receipt,
            result_ids=result_ids,
            ranked_ids=[str(row.get("product_id")) for row in ranked_rows][:RESULT_IDS_MAX],
        )
    if evidence is not None:
        evidence({
            "execution": execution,
            "final_rows": ranked_rows,
            "merchandising": merchandising,
            "receipt_id": receipt_id,
            "rrf_k": int(knobs.get("rrf_k") or DEFAULT_RETRIEVAL_CONFIG["rrf_k"]),
            "result_ids": result_ids,
        })
    return payload
