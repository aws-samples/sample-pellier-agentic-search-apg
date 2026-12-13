"""Governed execution of a confirmed operator review.

A person said yes. This module answers the next question, *is the system
allowed to do it?*, and keeps the answers separate.

The actor is the authenticated staff member (Nadia). Cedar decides whether
that person may attempt the credit; the customer, amount and reason come from
the approved review, never from the caller.

Three independent controls
--------------------------

    Cedar        may this principal attempt this action?
    Approval     does a confirmed review approve these exact arguments, is
                 this write under that review's own key, and does every order
                 it covers still lack a credit? (``pellier.give_store_credit``)
    CHECK        is this mutation valid regardless of who asked?

Each can fail while the others pass. The assurance axes this module returns are
derived from separate artifacts, never from one another.

What this module will not do
----------------------------

It will not report a policy verdict that no policy engine produced. On the
in-process rail the policy axis says ``NOT_EVALUATED`` and carries the reason.
A convenient ``ALLOW`` there would be the single most damaging lie this surface
could tell.

"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Optional

# The write key is derived in ``store_tools``; ``pellier.give_store_credit``
# recomputes it and admits a write only under the key of the approved review.
# This module derives the same key for the Operator's execute path.
from services.store_tools import WRITE_GUARDS, execution_idempotency_key
from services.turn_steps import POLICY_DENIAL_MARKERS

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------

RAIL_GATEWAY = "gateway-mcp"
RAIL_IN_PROCESS = "in-process"
# Not a rail that ran. The governed format requires the managed rail, so an
# execution that cannot reach it is refused before anything runs, rather than
# quietly downgraded to the in-process rail.
RAIL_REFUSED = "refused"

# Policy axis, four values and each from a different kind of source:
#
#   ALLOW / DENY            an enforced decision the engine produced
#   EVALUATION_INCOMPLETE   an engine was involved and its answer is unreadable
#   NOT_EVALUATED           no engine was asked at all (the in-process rail)
#
# The last two are deliberately distinct. "Nobody asked" and "the answer could
# not be read" are different facts, and collapsing them hides a broken managed
# rail behind an expected in-process one.
POLICY_ALLOW = "ALLOW"
POLICY_DENY = "DENY"
POLICY_EVALUATION_INCOMPLETE = "EVALUATION_INCOMPLETE"
POLICY_NOT_EVALUATED = "NOT_EVALUATED"
# Sent and not yet answered: the call is out, and no verdict is stored.
POLICY_PENDING = "PENDING"

# Aurora axis.
AURORA_PERMITTED = "PERMITTED"
AURORA_DENIED = "DENIED"
AURORA_NOT_REACHED = "NOT_REACHED"
AURORA_OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"

# Evidence axis. Each value names what actually exists.
EVIDENCE_RECEIPTED = "RECEIPTED"
EVIDENCE_POLICY_PROOF = "POLICY_PROOF"
EVIDENCE_ATTEMPT_RECEIPT = "ATTEMPT_RECEIPT"
EVIDENCE_NO_EXECUTION = "NO_EXECUTION"
EVIDENCE_PENDING = "PENDING"
# The credit committed and no audit row records the call that wrote it: the
# receipt commits on its own, and its failure is logged rather than raised.
EVIDENCE_RECEIPT_MISSING = "RECEIPT_MISSING"


class ExecutionError(Exception):
    """An execution refused before any governed call was attempted."""

    def __init__(self, code: str, status_code: int = 409) -> None:
        super().__init__(code)
        self.code = code
        self.status_code = status_code


class GovernedRailUnavailable(ExecutionError):
    """The governed format requires the managed rail and it is not usable.

    Nothing ran, so nothing is written; the 409 names what is missing.
    """

    def __init__(self, missing: tuple[str, ...], *, reason: str) -> None:
        super().__init__("governed_rail_unavailable", 409)
        self.missing = tuple(missing)
        self.reason = reason

    def as_detail(self) -> Dict[str, Any]:
        """The HTTP 409 body: the machine code plus what is missing."""
        return {"error": self.code, "missing": list(self.missing)}


@dataclass
class ExecutionOutcome:
    """One governed execution attempt, with each axis resolved separately."""

    rail: str
    execution_turn_id: str
    idempotency_key: str
    operator_sub: str
    policy: str
    aurora: str
    evidence: str
    tool: str
    result: Dict[str, Any] = field(default_factory=dict)
    # Human-readable reason per axis, so a surface never has to infer why.
    notes: Dict[str, str] = field(default_factory=dict)
    # What the two durable tables hold for this write key, read after the call.
    record: Dict[str, Any] = field(default_factory=dict)

    def as_payload(self) -> Dict[str, Any]:
        return {
            "rail": self.rail,
            "executionTurnId": self.execution_turn_id,
            "idempotencyKey": self.idempotency_key,
            "actorPrincipal": self.operator_sub,
            "assurance": {
                "human": "CONFIRMED",
                "policy": self.policy,
                "aurora": self.aurora,
                "evidence": self.evidence,
            },
            "notes": dict(self.notes),
            "tool": self.tool,
            "result": self.result,
            "record": dict(self.record),
        }


# ---------------------------------------------------------------------------
# Confirmation integrity
# ---------------------------------------------------------------------------


def verify_confirmation(review: Mapping[str, Any]) -> Dict[str, Any]:
    """Recompute the fingerprint from the persisted args and require a match.

    The stored hash is what a human was shown and agreed to. Re-deriving it from
    the row's own arguments proves the two still agree, so the action about to
    execute is materially the action that was confirmed. A mismatch means the row
    was edited after confirmation, and no policy or database call may follow.

    Returns the material parameters to execute with. Those come from the review,
    never from the caller.
    """
    import hmac

    from services import operator_review as rv

    status = str(review.get("status") or "")
    if status == rv.STATUS_PENDING:
        raise ExecutionError("review_not_confirmed", 409)
    if status != rv.STATUS_CONFIRMED:
        raise ExecutionError("review_declined", 409)

    action = str(review.get("action") or "")
    if action not in rv.REVIEWABLE_ACTIONS:
        raise ExecutionError("action_not_executable", 422)

    args = review.get("args")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            raise ExecutionError("stored_parameters_invalid", 409) from None
    if not isinstance(args, Mapping):
        raise ExecutionError("stored_parameters_invalid", 409)

    stored = str(review.get("action_hash") or "").strip()
    if not stored:
        raise ExecutionError("confirmation_missing_fingerprint", 409)

    try:
        recomputed = rv.action_fingerprint(action, args)
    except rv.ReviewError:
        raise ExecutionError("stored_parameters_invalid", 409) from None

    if not hmac.compare_digest(stored, recomputed):
        raise ExecutionError("confirmation_invalid", 409)

    return dict(args)


# ---------------------------------------------------------------------------
# execution_turn_id: assigned once, reused on retry
# ---------------------------------------------------------------------------

_CLAIM_EXECUTION_TURN = """
    UPDATE pellier.approvals
       SET execution_turn_id = %s
     WHERE id = %s
       AND status = 'approved'
       AND execution_turn_id IS NULL
    RETURNING execution_turn_id
"""

_READ_EXECUTION_TURN = """
    SELECT execution_turn_id
      FROM pellier.approvals
     WHERE id = %s
"""


async def claim_execution_turn(db: Any, review_id: int) -> str:
    """Return this review's execution turn, assigning one on first execution.

    Assign-once semantics live in the UPDATE's ``WHERE execution_turn_id IS
    NULL``, so two concurrent executes cannot mint two turns for one confirmed
    action: the loser reads the winner's value.
    """
    from services.turn_identity import new_turn_id

    candidate = new_turn_id()
    row = await db.fetch_one(_CLAIM_EXECUTION_TURN, candidate, int(review_id))
    if row:
        value = row["execution_turn_id"] if isinstance(row, Mapping) else row[0]
        if value:
            return str(value)

    existing = await db.fetch_one(_READ_EXECUTION_TURN, int(review_id))
    if existing:
        value = (
            existing["execution_turn_id"]
            if isinstance(existing, Mapping)
            else existing[0]
        )
        if value:
            return str(value)
    # The review is not approved, or vanished. Both are refusals, not turns.
    raise ExecutionError("execution_turn_unavailable", 409)


# ---------------------------------------------------------------------------
# The durable record: what store_credits and tool_audit hold for a key
# ---------------------------------------------------------------------------

# The Lambda records the ``idempotency_key`` it was called with inside the audit
# row's arguments, and the in-process writer does the same, so one key joins
# both tables with no timestamp heuristic.
# One statement reads both tables for every key. Credits and audits are
# aggregated separately, each to one row per key, before they are joined, so a
# key with two audit rows and one credit still reports one credit. The applied
# test is ``applied_receipt``'s rule in SQL: status success, not a replay.
_EVIDENCE_FOR_KEYS = """
WITH wanted AS (
    SELECT DISTINCT k AS idempotency_key FROM unnest(%s::text[]) AS k
),
credits AS (
    SELECT c.idempotency_key,
           array_agg(c.credit_id ORDER BY c.credit_id) AS credit_ids,
           (array_agg(c.amount_cents ORDER BY c.credit_id))[1] AS amount_cents
      FROM pellier.store_credits c
     WHERE c.idempotency_key = ANY(%s::text[])
     GROUP BY c.idempotency_key
),
audits AS (
    SELECT a.args->>'idempotency_key' AS idempotency_key,
           array_agg(a.audit_id ORDER BY a.audit_id) AS audit_ids,
           array_agg(a.audit_id ORDER BY a.audit_id) FILTER (
               WHERE a.result->>'status' = 'success'
                 AND lower(coalesce(a.result->>'idempotent_replay', '')) <> 'true'
           ) AS applied_ids,
           (array_agg(a.caller ORDER BY a.audit_id) FILTER (
               WHERE a.result->>'status' = 'success'
                 AND lower(coalesce(a.result->>'idempotent_replay', '')) <> 'true'
           ))[1] AS applied_caller,
           (array_agg(a.caller ORDER BY a.audit_id))[1] AS first_caller,
           (array_agg(a.result ORDER BY a.audit_id DESC))[1] AS last_result
      FROM pellier.tool_audit a
     WHERE a.tool = 'give_store_credit'
       AND a.args->>'idempotency_key' = ANY(%s::text[])
     GROUP BY a.args->>'idempotency_key'
)
SELECT w.idempotency_key, c.credit_ids, c.amount_cents,
       a.audit_ids, a.applied_ids, a.applied_caller, a.first_caller, a.last_result
  FROM wanted w
  LEFT JOIN credits c ON c.idempotency_key = w.idempotency_key
  LEFT JOIN audits a ON a.idempotency_key = w.idempotency_key
"""


def _empty_record(key: str, readable: bool) -> Dict[str, Any]:
    return {
        "idempotencyKey": key,
        "creditRows": 0,
        "creditIds": [],
        "amountCents": None,
        "auditRows": 0,
        "auditIds": [],
        "appliedAuditRows": 0,
        "appliedAuditIds": [],
        # Who wrote the row that applied the credit, else the first row:
        # 'gateway' for the Lambda, the staff member's subject in process.
        "auditCaller": None,
        # The newest audit row's stored tool envelope, so a reload classifies the
        # Aurora axis with the same classifier the live execution used.
        "lastResult": {},
        "readable": readable,
    }


def _record_from_row(key: str, row: Dict[str, Any]) -> Dict[str, Any]:
    record = _empty_record(key, True)
    credit_ids = [int(i) for i in (row.get("credit_ids") or []) if i is not None]
    audit_ids = [int(i) for i in (row.get("audit_ids") or []) if i is not None]
    applied_ids = [int(i) for i in (row.get("applied_ids") or []) if i is not None]
    record["creditRows"] = len(credit_ids)
    record["creditIds"] = credit_ids
    amount = row.get("amount_cents")
    record["amountCents"] = int(amount) if credit_ids and amount is not None else None
    record["auditRows"] = len(audit_ids)
    record["auditIds"] = audit_ids
    record["appliedAuditRows"] = len(applied_ids)
    record["appliedAuditIds"] = applied_ids
    caller = row.get("applied_caller") if applied_ids else row.get("first_caller")
    record["auditCaller"] = (str(caller or "") or None) if audit_ids else None
    stored = row.get("last_result")
    record["lastResult"] = stored if isinstance(stored, dict) else {}
    return record


async def evidence_for_keys(db: Any, idempotency_keys: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    """The ``store_credits`` and ``tool_audit`` rows for many write keys, in one statement.

    This is Lab 4's count: one credit and one audit row that applied it
    after an executed credit, both still one after a retry, and zero of each
    for a key Cedar refused. Both rails also leave a row for an attempt that
    failed or was refused before a later one applied, so ``auditRows`` counts
    every row and ``appliedAuditRows`` the one that wrote the credit. Read
    from the tables, never inferred from the response.

    Returns one record per distinct key. A key with no rows gets a readable
    zero record. An empty key is never read and reports ``readable`` False.
    Never raises: an unreadable read marks every key unreadable rather than
    reporting zeros that would read as a keyed-absence proof.
    """
    keys = list(dict.fromkeys(str(k or "") for k in idempotency_keys))
    records = {k: _empty_record(k, bool(k)) for k in keys}
    real = [k for k in keys if k]
    if not real:
        return records
    try:
        rows = await db.fetch_all(_EVIDENCE_FOR_KEYS, real, real, real) or []
        found = {str(r["idempotency_key"]): dict(r) for r in rows}
    except Exception as exc:  # noqa: BLE001 - absence must never be invented
        logger.warning("evidence read failed for %d key(s): %s", len(real), exc)
        for k in real:
            records[k] = _empty_record(k, False)
        return records
    for k in real:
        if k in found:
            records[k] = _record_from_row(k, found[k])
    return records


async def evidence_for_key(db: Any, idempotency_key: str) -> Dict[str, Any]:
    """The durable record for one write key; see :func:`evidence_for_keys`."""
    key = str(idempotency_key or "")
    return (await evidence_for_keys(db, [key]))[key]


def applied_receipt(status: Any, replay: Any) -> bool:
    """Whether an audit row records the call that wrote the credit.

    The same rule as the Lab 4 and wrap-up SQL: ``status`` ``success`` on a
    call that was not an idempotent replay. A refusal, an error envelope and
    a replay are attempts, not the write.
    """
    return str(status or "") == "success" and str(replay or "").lower() != "true"


# ---------------------------------------------------------------------------
# approvals.last_attempt: the desk's record of its last execute attempt
# ---------------------------------------------------------------------------

ATTEMPT_ALLOWED = "allowed"  # the call got past authorization and the tool ran
ATTEMPT_DENIED = "denied"    # AgentCore Policy denied it before the tool ran
ATTEMPT_REFUSED = "refused"  # the desk sent nothing: the governed rail was not ready
ATTEMPT_FAILED = "failed"    # the call did not complete, so no answer came back
ATTEMPT_STARTED = "started"  # the desk sent the call; no answer is stored yet

_ATTEMPT_DETAIL_LIMIT = 500

_RECORD_LAST_ATTEMPT = """
    UPDATE pellier.approvals
       SET last_attempt = %s::jsonb
     WHERE id = %s
    RETURNING id
"""

# The same overwrite, and in the same statement the attempt joins the review's
# history. Only an attempt with an outcome of its own is appended, so "started"
# (which the answer replaces) never is.
_RECORD_LAST_ATTEMPT_AND_APPEND = """
    UPDATE pellier.approvals
       SET last_attempt = %s::jsonb,
           attempts = attempts || jsonb_build_array(%s::jsonb)
     WHERE id = %s
    RETURNING id
"""

_TERMINAL_ATTEMPTS = frozenset({ATTEMPT_ALLOWED, ATTEMPT_DENIED, ATTEMPT_REFUSED, ATTEMPT_FAILED})


def last_attempt(
    outcome: str,
    *,
    idempotency_key: str,
    rail: str,
    policy: str,
    engine_state: Optional["PolicyEngineState"],
    detail: Optional[str] = None,
) -> Dict[str, Any]:
    """One execute attempt's answer, in the shape ``approvals.last_attempt`` stores.

    The engine fields are what the control plane reported for this action
    just before the call: its mode, the forbid policies naming the action, and
    a digest of the policy set. ``detail`` is the Gateway's words for a
    denial, the error for a failure, or what was missing for a refusal.
    """
    from datetime import datetime, timezone

    engine = engine_state
    return {
        "outcome": outcome,
        "at": datetime.now(timezone.utc).isoformat(),
        "idempotency_key": idempotency_key,
        "rail": rail,
        "policy": policy,
        "engine_mode": (engine.gateway_mode or None) if engine else None,
        "matching_forbids": list(engine.matching_forbids) if engine else [],
        "policy_engine_id": (engine.policy_engine_id or None) if engine else None,
        "policy_digest": (engine.policy_digest or None) if engine else None,
        "detail": str(detail)[:_ATTEMPT_DETAIL_LIMIT] if detail else None,
    }


_MAX_CREDIT_ID = 2**53 - 1  # the largest id a browser's number holds exactly


def _credit_id(value: Any) -> Optional[int]:
    """A credit number as a positive int the browser can hold, or None (a bool is not one)."""
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 16:
        value = int(value)
    if type(value) is int and 0 < value <= _MAX_CREDIT_ID:
        return value
    return None


def attempt_history_entry(
    attempt: Mapping[str, Any], result: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """An attempt as ``approvals.attempts`` keeps it: ``last_attempt`` plus the result's facts.

    ``replay`` is the tool result's own ``idempotent_replay`` (the write already
    applied under this key, so this call applied nothing) and ``credit_id`` the
    credit the result named. Both come from the answer the desk holds, and are
    left out when no result came back (a refusal or a failed call).
    """
    entry = dict(attempt)
    if result is not None:
        entry["replay"] = bool(result.get("idempotent_replay"))
        entry["credit_id"] = _credit_id(result.get("credit_id"))
    return entry


async def record_last_attempt(
    db: Any,
    review_id: int,
    attempt: Mapping[str, Any],
    *,
    result: Optional[Mapping[str, Any]] = None,
) -> None:
    """Overwrite the review's ``last_attempt``; append a terminal one to ``attempts`` too.

    Both happen in one UPDATE, so the history and the last answer never
    disagree. ``last_attempt`` keeps its exact shape; only the appended entry
    carries ``replay`` and ``credit_id`` (see ``attempt_history_entry``).

    Logged, never raised, when the write fails: the attempt's own answer still
    reaches the desk, and ``tool_audit`` and ``store_credits`` stay the
    evidence of what ran and what was paid.
    """
    try:
        if str(attempt.get("outcome") or "") in _TERMINAL_ATTEMPTS:
            await db.fetch_all(
                _RECORD_LAST_ATTEMPT_AND_APPEND, json.dumps(dict(attempt)),
                json.dumps(attempt_history_entry(attempt, result)), int(review_id),
            )
        else:
            await db.fetch_all(_RECORD_LAST_ATTEMPT, json.dumps(dict(attempt)), int(review_id))
    except Exception as exc:  # noqa: BLE001 - the answer is a record, not a gate
        logger.warning("last attempt not stored for review %s: %s", review_id, exc)


# A stored answer, read back after a reload, in the desk's words. The label
# names who answered: only an allowed or denied call on the Gateway rail is an
# answer from the Gateway. The desk's own refusal, a call that never completed
# and an in-process run each say so, and none is proof that anything ran.
_ATTEMPT_SENTENCES = {
    ATTEMPT_ALLOWED: "The call went through and the tool ran",
    ATTEMPT_DENIED: "AgentCore Policy denied it before the tool ran",
    ATTEMPT_REFUSED: "The desk sent nothing to the Gateway",
    ATTEMPT_FAILED: "No verdict came back",
    ATTEMPT_STARTED: "No answer had come back when this was read",
}


def attempt_label(attempt: Mapping[str, Any]) -> str:
    """Who answered a stored attempt, chosen by its rail and outcome."""
    outcome = str(attempt.get("outcome") or "")
    detail = str(attempt.get("detail") or "").strip()
    if outcome == ATTEMPT_REFUSED:
        return f"Refused by the desk: {detail or 'the governed rail was not ready'}"
    if outcome == ATTEMPT_FAILED:
        return f"The call failed: {detail or 'no answer came back'}"
    if outcome == ATTEMPT_STARTED:
        return "Sent, no answer stored yet"
    if attempt.get("rail") == RAIL_IN_PROCESS:
        return "Ran in process"
    if attempt.get("rail") == RAIL_GATEWAY and outcome in (ATTEMPT_ALLOWED, ATTEMPT_DENIED):
        return f"The Gateway answered: {outcome}"
    return f"Unrecognized attempt: {outcome or 'no outcome'}"


def attempt_note(attempt: Mapping[str, Any]) -> str:
    """One sentence for the desk about a stored ``last_attempt``."""
    at = str(attempt.get("at") or "")
    when = f"{at[:10]} {at[11:16]} UTC" if at else "an earlier attempt"
    evidence = "tool_audit and store_credits show what ran and what was paid."
    outcome = str(attempt.get("outcome"))
    if attempt.get("rail") == RAIL_IN_PROCESS and outcome == ATTEMPT_ALLOWED:
        said = "No policy engine was asked"
    else:
        said = _ATTEMPT_SENTENCES.get(outcome, "The desk does not recognize this answer")
    return f"{attempt_label(attempt)}, {when}. {said}{_attribution(attempt)}. {evidence}"


def _attribution(attempt: Mapping[str, Any]) -> str:
    """The engine's part of a Gateway answer, as the control plane reported it just before the call.

    The mode, the forbids and the digest come from one control-plane read the
    route makes before it calls the Gateway, not from the Gateway's evaluation,
    so a policy edited after that read is not reflected here.
    """
    outcome = attempt.get("outcome")
    if attempt.get("rail") != RAIL_GATEWAY:
        return ""
    if outcome == ATTEMPT_ALLOWED:
        if attempt.get("policy") == POLICY_ALLOW:
            return (", and the engine read just before the call was under ENFORCE, so "
                    "AgentCore Policy permitted it")
        mode = attempt.get("engine_mode") or "unreadable"
        return f", but the attachment read just before the call was {mode}, so that is not a decision"
    forbids = ", ".join(attempt.get("matching_forbids") or [])
    if outcome == ATTEMPT_DENIED and forbids:
        return f" (forbid policies naming this action just before the call: {forbids})"
    return ""


def attempt_payload(attempt: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    """A stored ``last_attempt`` in the API's field names."""
    if attempt is None:
        return None
    return {
        "outcome": attempt.get("outcome"),
        "at": attempt.get("at"),
        "idempotencyKey": attempt.get("idempotency_key"),
        "rail": attempt.get("rail"),
        "policy": attempt.get("policy"),
        "engineMode": attempt.get("engine_mode"),
        "matchingForbids": list(attempt.get("matching_forbids") or []),
        "policyEngineId": attempt.get("policy_engine_id"),
        "policyDigest": attempt.get("policy_digest"),
        "detail": attempt.get("detail"),
        "label": attempt_label(attempt),
    }


def attempts_payload(attempts: Any) -> List[Dict[str, Any]]:
    """The stored ``attempts`` history in the API's field names, oldest first."""
    if not isinstance(attempts, list):
        return []
    out: List[Dict[str, Any]] = []
    for stored in attempts:
        if not isinstance(stored, Mapping) or not stored.get("outcome"):
            continue
        payload = attempt_payload(stored) or {}
        replay = stored.get("replay")
        payload["replay"] = replay if isinstance(replay, bool) else None
        payload["creditId"] = _credit_id(stored.get("credit_id"))
        out.append(payload)
    return out


# ---------------------------------------------------------------------------
# Rail selection
# ---------------------------------------------------------------------------


def gateway_action_id(tool: str) -> str:
    """The Gateway-qualified Cedar action id for a published tool."""
    from services.agentcore_gateway import GATEWAY_TARGET_FOR_TOOL

    target = GATEWAY_TARGET_FOR_TOOL.get(tool)
    if not target:
        raise ExecutionError(f"tool_not_published:{tool}", 422)
    return f"{target}___{tool}"


def _missing_managed_rail_parts(
    gateway_url: str, access_token: Optional[str]
) -> List[str]:
    """Which elements of the managed rail this request cannot supply.

    Named individually rather than reported as one boolean: "the managed rail is
    unavailable" sends an operator looking at the Gateway when the actual gap may
    be an unconfigured policy engine or a token the browser never sent.
    """
    from services.managed_policy import policy_engine_id

    missing: List[str] = []
    if not gateway_url:
        missing.append("AGENTCORE_GATEWAY_URL")
    if not access_token:
        missing.append("access_token")
    if not policy_engine_id():
        missing.append("AGENTCORE_POLICY_ENGINE_ID")
    return missing


@dataclass(frozen=True)
class RailSelection:
    """Which rail will run this execution, and why it cannot be the managed one."""

    rail: str
    refusal_reason: str = ""
    missing: tuple[str, ...] = ()


def is_governed_format() -> bool:
    """True unless ``WORKSHOP_FORMAT`` is ``builders``.

    An empty value (an ``.env`` line ``WORKSHOP_FORMAT=``) fails closed to
    governed: only an explicit ``builders`` selects the in-process credit rail.
    """
    from config import settings

    value = str(getattr(settings, "WORKSHOP_FORMAT", "") or "").strip().lower()
    return value != "builders"


def select_rail(access_token: Optional[str]) -> RailSelection:
    """Gateway when it is usable; refused in the governed format when it is not.

    Identity passthrough is the point of the managed rail: the Gateway must see
    the staff member's own JWT so Cedar authorizes a person rather than a
    service. Without a token there is nothing to authorize.

    On this lineage ``WORKSHOP_FORMAT`` is ``governed``, which means a governed
    write is managed-rail-only, and the managed rail is all three of a Gateway
    URL, the caller's token, and a policy engine to evaluate the call. Any one of
    them missing is a refusal, checked before the Gateway is considered. The
    builders lineage keeps the in-process rail, because there it is the intended
    path rather than a silent downgrade.
    """
    from config import settings

    gateway_url = str(getattr(settings, "AGENTCORE_GATEWAY_URL", "") or "").strip()

    if not is_governed_format():
        if gateway_url and access_token:
            return RailSelection(rail=RAIL_GATEWAY)
        return RailSelection(rail=RAIL_IN_PROCESS)

    missing = _missing_managed_rail_parts(gateway_url, access_token)
    if not missing:
        return RailSelection(rail=RAIL_GATEWAY)
    return RailSelection(
        rail=RAIL_REFUSED,
        refusal_reason=(
            "This deployment runs the governed format, where a write executes only "
            "through the managed Gateway rail under AgentCore Policy. Missing: "
            + ", ".join(missing)
            + ". Nothing was executed."
        ),
        missing=tuple(missing),
    )


def require_enforced_engine(
    selection: RailSelection, engine_state: Optional["PolicyEngineState"]
) -> RailSelection:
    """Refuse the managed rail unless the Gateway attachment is verified ENFORCE.

    A configured engine id proves an engine exists, not that the Gateway is
    enforcing it. ``LOG_ONLY`` at the gateway scope means every verdict is an
    observation and the write commits regardless; an unreadable engine means
    the mode is unknown. Both fail closed for a governed write.
    """
    if selection.rail != RAIL_GATEWAY:
        return selection
    if not is_governed_format():
        return selection
    if engine_state is not None and engine_state.enforcement_is_on:
        return selection
    observed = (engine_state.gateway_mode if engine_state else "") or "unreadable"
    non_active = engine_state.first_non_active_policy if engine_state else None
    missing = f"policy_engine_mode=ENFORCE (observed: {observed})"
    cause = f"The Gateway attachment is {observed}"
    if non_active is not None and observed.upper() == "ENFORCE":
        missing = f"policy {non_active[0]} ACTIVE (observed: {non_active[1] or 'no mode'})"
        cause = f"Policy {non_active[0]} is {non_active[1] or 'without an enforcement mode'}"
    return RailSelection(
        rail=RAIL_REFUSED,
        refusal_reason=(
            "This deployment runs the governed format, where a write executes only "
            f"under an enforcing policy engine. {cause}, so no enforced verdict was "
            f"possible. Missing: {missing}. Nothing was executed."
        ),
        missing=(missing,),
    )


# ---------------------------------------------------------------------------
# Policy-denial classification
# ---------------------------------------------------------------------------

# The verbatim Gateway deny markers live beside the step contract, which the
# Runtime bundle carries too, so the Operator's write path and every tool step
# read a denial the same way. Deliberately NOT matched: bare AccessDenied /
# Unauthorized / Forbidden. Those describe IAM, JWT, or target failures, and
# treating them as Cedar denials would make a broken Gateway look like a
# successful governance proof.
_DENIAL_MARKERS = POLICY_DENIAL_MARKERS


def is_output_suppression(error: BaseException | str) -> bool:
    """Recognize explicit response suppression, never infer it from an HTTP code."""
    if isinstance(error, BaseException) and getattr(error, "exceptions", None):
        return any(is_output_suppression(child) for child in error.exceptions)
    from services.gateway_errors import gateway_error_text

    text = gateway_error_text(error).lower()
    return ("suppress" in text and ("output" in text or "response" in text) and "policy" in text) or text.startswith("output blocked by policy:")


def is_policy_denial(error: BaseException | str) -> bool:
    """True only for a Gateway/Cedar authorization denial."""
    if is_output_suppression(error):
        return False
    if isinstance(error, BaseException):
        children = getattr(error, "exceptions", None)
        if children:
            return any(is_policy_denial(child) for child in children)
        from services.gateway_errors import gateway_error_text

        haystack = f"{error.__class__.__name__}: {gateway_error_text(error)}".lower()
    else:
        haystack = str(error).lower()
    return any(marker in haystack for marker in _DENIAL_MARKERS)


# ---------------------------------------------------------------------------
# Aurora outcome classification
# ---------------------------------------------------------------------------

# The RDS Data API stringifies a database error as one sentence ending in
# "; SQLState: 23514", and the Gateway Lambda forwards that string verbatim in a
# status:error envelope. The in-process rail attaches the code as an explicit
# ``sqlstate`` field instead. Both spellings resolve here.
_SQLSTATE_IN_MESSAGE = re.compile(r"SQLState:\s*([0-9A-Z]{5})", re.IGNORECASE)


def extract_sqlstate(result: Mapping[str, Any]) -> str:
    """The five-character SQLSTATE a database error carried, or ``''``."""
    explicit = str(result.get("sqlstate") or "").strip().upper()
    if len(explicit) == 5:
        return explicit
    match = _SQLSTATE_IN_MESSAGE.search(str(result.get("message") or ""))
    return match.group(1).upper() if match else ""


def classify_aurora(result: Mapping[str, Any]) -> tuple[str, str]:
    """Map a tool envelope onto the Aurora axis, with a reason.

    Only ``denied_by: database_row_level_security`` counts as an RLS denial. A
    database error in SQLSTATE class 23 is also a denial: an integrity-constraint
    violation means the statement executed INSIDE Aurora and a database guard
    (CHECK, trigger, foreign key, unique) refused the mutation. Every other
    SQLSTATE class stays on the fallthrough: a syntax error or a cancelled query
    is a failure, not a governance verdict.

    ``pellier.give_store_credit``'s own refusals (no matching approval, not
    this review's key, an order already credited) are DENIED: the call reached
    the database and its function refused before touching ``store_credits``.
    """
    status = str(result.get("status") or "")
    denied_by = str(result.get("denied_by") or "")

    if status == "output_suppressed":
        return AURORA_OUTCOME_UNKNOWN, (
            "The Gateway withheld the tool response. This does not roll back a write. "
            "Reconcile the existing operation key in Aurora before retrying."
        )
    if denied_by in WRITE_GUARDS:
        return AURORA_DENIED, (
            "pellier.give_store_credit refused the write: "
            + (str(result.get("message") or "").strip() or "the approval does not admit it.")
            + " Nothing changed."
        )
    if denied_by == "database_row_level_security":
        return AURORA_DENIED, (
            "Row-Level Security refused the read the write depends on, so "
            "nothing changed."
        )
    if status == "success":
        replay = bool(result.get("idempotent_replay"))
        return AURORA_PERMITTED, (
            "The write already applied under this key; this call replayed it."
            if replay
            else "The runtime role was in scope and the transaction committed."
        )
    if status == "idempotency_conflict":
        detail = str(result.get("message") or "").strip()
        return AURORA_DENIED, (
            "The call reached Aurora, but the idempotency guard refused this "
            "different write because the key already belongs to another request. "
            "Nothing changed." + (f" Database: {detail}" if detail else "")
        )
    if status == "policy_blocked":
        # A business-rule refusal from the tool itself, for example the $500
        # safety ceiling. Not a database authorization outcome.
        return AURORA_NOT_REACHED, (
            "The tool refused on a business rule before reaching the "
            "protected statement."
        )
    sqlstate = extract_sqlstate(result)
    if sqlstate.startswith("23"):
        detail = str(result.get("message") or "").strip()
        return AURORA_DENIED, (
            "The statement reached Aurora and a database integrity guard "
            f"refused it (SQLSTATE {sqlstate}); the transaction rolled back, "
            "so nothing changed." + (f" Database: {detail}" if detail else "")
        )
    return AURORA_NOT_REACHED, str(result.get("message") or "The write did not run.")


# Answers that settle a key with no rows: the tool was never entered, or the
# desk sent nothing. Any other answer, or none, leaves an empty key unknown.
_SETTLED_WITHOUT_ROWS = {
    ATTEMPT_DENIED: (AURORA_NOT_REACHED, EVIDENCE_POLICY_PROOF),
    ATTEMPT_REFUSED: (AURORA_NOT_REACHED, EVIDENCE_NO_EXECUTION),
}
# A call still out, or one whose answer was lost, may yet commit.
_UNSETTLED = frozenset({ATTEMPT_STARTED, ATTEMPT_FAILED})

_RECORD_NOTES = {
    EVIDENCE_RECEIPTED: "A store_credits row for this key is in Aurora, with the "
                        "tool_audit row that applied it.",
    EVIDENCE_RECEIPT_MISSING: "A store_credits row for this key is in Aurora, and no "
                              "tool_audit row records the call that wrote it.",
    EVIDENCE_PENDING: "No row for this key settles it yet. The call may still commit, and a "
                      "retry under the same key applies nothing twice.",
}
_UNREADABLE_NOTE = "The tables could not be read, so no outcome is claimed."
_CREDIT_MISSING_NOTE = (
    "The tool's answer reports this credit as applied, and no store_credits row for "
    "this key is in Aurora, so no outcome is claimed."
)


def _attempts_only(
    record: Mapping[str, Any], live_result: Optional[Mapping[str, Any]],
) -> tuple[str, Optional[str]]:
    """The Aurora axis, and why, from attempt rows when no credit row exists.

    The newest row's stored envelope says why, else the live one. A success
    envelope contradicts the missing credit row, and the tables win: unknown.
    """
    envelope = record.get("lastResult") or live_result or {}
    if not envelope:
        return AURORA_OUTCOME_UNKNOWN, None
    aurora, note = classify_aurora(envelope)
    if aurora == AURORA_PERMITTED:
        return AURORA_OUTCOME_UNKNOWN, _CREDIT_MISSING_NOTE
    return aurora, note


def reconcile_outcome(
    attempt_outcome: Optional[str],
    record: Mapping[str, Any],
    live_result: Optional[Mapping[str, Any]] = None,
) -> tuple[str, str]:
    """The Aurora and evidence axes for one write key, on Execute and on every reload.

    The tables decide, and an answer decides only what the tables cannot:

      1. unreadable tables are unknown, never a zero;
      2. a credit row means Aurora applied the write: RECEIPTED with the audit
         row that applied it, else RECEIPT_MISSING;
      3. with no credit, a call still out, a lost answer or no stored answer may
         still commit, so the key is unknown;
      4. attempt rows alone: the newest row's stored envelope says why, else the
         live one, and a success envelope with no credit row is unknown;
      5. no rows prove nothing was written only after an authoritative refusal:
         a policy DENY, or the desk sending nothing. An answer that ran yet left
         no row has not committed yet, or lost its row: unknown.

    ``attempt_outcome`` is the last attempt's outcome (``ATTEMPT_*``), the one
    just stored on Execute or the stored one on a reload.
    """
    if not record.get("readable"):
        return AURORA_OUTCOME_UNKNOWN, EVIDENCE_PENDING
    if record.get("creditRows"):
        receipted = bool(record.get("appliedAuditRows"))
        return AURORA_PERMITTED, EVIDENCE_RECEIPTED if receipted else EVIDENCE_RECEIPT_MISSING
    if attempt_outcome is None or attempt_outcome in _UNSETTLED:
        return AURORA_OUTCOME_UNKNOWN, EVIDENCE_PENDING
    if record.get("auditRows"):
        return _attempts_only(record, live_result)[0], EVIDENCE_ATTEMPT_RECEIPT
    return _SETTLED_WITHOUT_ROWS.get(
        str(attempt_outcome), (AURORA_OUTCOME_UNKNOWN, EVIDENCE_PENDING))


def record_note(record: Mapping[str, Any], evidence: str) -> Optional[str]:
    """Why the tables read as they do, when they, not the live answer, set the Aurora axis."""
    if not record.get("readable"):
        return _UNREADABLE_NOTE
    if evidence == EVIDENCE_ATTEMPT_RECEIPT and record.get("lastResult"):
        return _attempts_only(record, None)[1]
    return _RECORD_NOTES.get(evidence)


# ---------------------------------------------------------------------------
# The two executors
# ---------------------------------------------------------------------------


async def _run_store_tool(fetch: Any, fn: Any, **arguments: Any) -> Dict[str, Any]:
    """Run one synchronous ``store_tools`` function against the async pool.

    ``store_tools`` functions take a plain ``run(sql, params) -> rows`` so the
    Gateway Lambda can call them too. Here that runner hands each statement to
    ``fetch`` on the event loop that owns the pool, from the worker thread the
    tool runs on, exactly as ``services.agent_tools._run_sql`` does for the
    agents.
    """
    loop = asyncio.get_running_loop()

    def run(sql: str, params: Any = ()) -> List[Dict[str, Any]]:
        future = asyncio.run_coroutine_threadsafe(fetch(sql, *params), loop)
        return [dict(row) for row in future.result(timeout=30) or []]

    return await asyncio.to_thread(fn, run, **arguments)


async def _execute_in_process(
    db: Any,
    *,
    tool: str,
    args: Mapping[str, Any],
    idempotency_key: str,
    operator_sub: str,
) -> Dict[str, Any]:
    """Run the governed write locally.

    ``issued_by`` on a credit is the **actor**. That is attribution, and it is
    the staff member, because a credit must record which person authorised the
    money movement.

    Cedar is not consulted on this rail. The caller reports the policy axis as
    NOT_EVALUATED; this function never claims a verdict.

    An integrity-constraint violation raises out of psycopg here rather than
    returning an envelope: the database is the enforcer. It is converted into
    the same status:error envelope the Gateway Lambda produces, with the
    SQLSTATE attached explicitly, so ``classify_aurora`` reads one vocabulary on
    both rails. Every other database error still raises: a connection failure
    is an infrastructure problem, not an Aurora verdict.
    """
    import psycopg

    from services import store_tools

    if tool != "give_store_credit":
        raise ExecutionError(f"action_not_executable:{tool}", 422)
    try:
        return await _run_store_tool(
            db.fetch_all_as_credit_writer,
            store_tools.give_store_credit,
            customer_id=str(args["customer_id"]),
            amount_cents=int(args["amount_cents"]),
            reason=str(args["reason"]),
            idempotency_key=idempotency_key,
            issued_by=operator_sub or None,
        )
    except psycopg.IntegrityError as exc:
        return {
            "status": "error",
            "message": str(exc),
            "sqlstate": getattr(exc, "sqlstate", None) or "23000",
        }


def _result_text(raw: Any) -> str:
    """The text items of an MCP tool result, joined."""
    return " ".join(
        str(getattr(item, "text", "") or "") for item in getattr(raw, "content", None) or []
    )


def _policy_denied(gateway_message: str) -> tuple[str, Dict[str, Any], str]:
    """The DENY outcome of a Gateway call that Cedar refused before the tool ran."""
    return (
        POLICY_DENY,
        {
            "status": "policy_denied",
            "message": "AgentCore Policy denied the action before the tool ran.",
            "denied_by": "agentcore_policy",
            # The Gateway's own words, which name the policy that denied.
            "gateway_message": gateway_message[:_ATTEMPT_DETAIL_LIMIT],
        },
        "Cedar denied the action; the tool was never entered.",
    )


async def _execute_through_gateway(
    *,
    tool: str,
    args: Mapping[str, Any],
    idempotency_key: str,
    access_token: str,
) -> tuple[str, Dict[str, Any], str]:
    """Invoke the published tool through AgentCore Gateway, deterministically.

    No model in the loop. The arguments come from the confirmed review, and the
    call names the tool directly, so Cedar authorizes exactly the action a human
    approved rather than whatever a model decided to attempt.

    Returns ``(policy_state, result_envelope, note)``. A Cedar denial raises
    inside the MCP session before the Lambda target runs, which is why a denial
    leaves no ``tool_audit`` execution row: the tool was never entered.
    """
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    from config import settings

    gateway_url = str(settings.AGENTCORE_GATEWAY_URL).strip()
    from services.gateway_errors import read_gateway_error_response
    action = gateway_action_id(tool)
    payload = {**{k: v for k, v in args.items()}, "idempotency_key": idempotency_key}

    timeout = httpx.Timeout(30.0, read=300.0)
    try:
        async with httpx.AsyncClient(
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=timeout,
            follow_redirects=False,
            event_hooks={"response": [read_gateway_error_response]},
        ) as http_client:
            async with streamable_http_client(
                gateway_url, http_client=http_client
            ) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    raw = await session.call_tool(action, payload)
    except Exception as exc:  # noqa: BLE001 - classified, not swallowed
        if is_output_suppression(exc):
            return POLICY_ALLOW, {"status": "output_suppressed"}, (
                "The Gateway reported output suppression after authorization. "
                "Execution and commit require separate Aurora evidence."
            )
        if is_policy_denial(exc):
            from services.gateway_errors import gateway_error_text

            return _policy_denied(gateway_error_text(exc))
        # A transport, token, or target failure is NOT a governance proof.
        raise ExecutionError(f"gateway_unavailable:{type(exc).__name__}", 502) from exc

    return classify_gateway_result(raw)


def classify_gateway_result(raw: Any) -> tuple[str, Dict[str, Any], str]:
    """``(policy_state, result_envelope, note)`` for a Gateway call that returned.

    AgentCore documents a Cedar denial as an ``isError`` tool result as well as
    a raised error; either shape means the Lambda never ran. Any other result
    means Cedar permitted the action (the caller confirms the engine was
    enforcing from the engine's own mode, never from this response).
    """
    if getattr(raw, "isError", False) and is_policy_denial(_result_text(raw)):
        return _policy_denied(_result_text(raw))
    envelope: Dict[str, Any] = {}
    if getattr(raw, "isError", False) and is_output_suppression(str(raw)):
        return POLICY_ALLOW, {"status": "output_suppressed"}, (
            "The Gateway reported output suppression; reconcile the existing operation key."
        )
    for item in getattr(raw, "content", None) or []:
        text = getattr(item, "text", None)
        if not text:
            continue
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            continue
        if isinstance(parsed, dict):
            envelope = parsed
            break
    if not envelope:
        envelope = {"status": "error", "message": "Gateway returned no tool envelope."}
    return POLICY_ALLOW, envelope, "AgentCore Policy permitted the action."


# ---------------------------------------------------------------------------
# The engine's declared state: a call that returned is an ALLOW only under ENFORCE
# ---------------------------------------------------------------------------


@dataclass
class PolicyEngineState:
    """The engine's own declared state, as the control plane reports it.

    Enforcement is the conjunction of two scopes with different vocabularies: a
    *policy* is ``ACTIVE`` or ``LOG_ONLY``, a *gateway attachment* is ``ENFORCE``
    or ``LOG_ONLY``. Either one in LOG_ONLY means no denial is enforced.
    """

    gateway_mode: str = ""
    # policy name -> (effect, enforcement_mode)
    policies: Dict[str, tuple[str, str]] = field(default_factory=dict)
    # Forbid policies whose Cedar statement names this action.
    matching_forbids: tuple[str, ...] = ()
    # policy name -> control-plane policy id, for attribution.
    policy_ids: Dict[str, str] = field(default_factory=dict)
    policy_engine_id: str = ""
    # SHA-256 over every attached policy's name and Cedar (managed_policy.policy_digest).
    policy_digest: str = ""
    # Always true for a control-plane read: this is configuration, not a decision.
    inferred: bool = True

    @classmethod
    def from_engine_read(
        cls, state: Optional[Mapping[str, Any]]
    ) -> Optional["PolicyEngineState"]:
        """Build one from what ``managed_policy.engine_state_for_action`` returns."""
        if state is None:
            return None
        if isinstance(state, cls):
            return state
        return cls(
            gateway_mode=str(state.get("gateway_mode") or ""),
            policies=dict(state.get("policies") or {}),
            matching_forbids=tuple(state.get("matching") or ()),
            policy_ids=dict(state.get("policy_ids") or {}),
            policy_engine_id=str(state.get("policy_engine_id") or ""),
            policy_digest=str(state.get("policy_digest") or ""),
            inferred=bool(state.get("inferred", True)),
        )

    @property
    def first_non_active_policy(self) -> Optional[tuple[str, str]]:
        """The first reported policy not ACTIVE, as ``(name, mode)``; empty mode counts."""
        for name, (_effect, mode) in self.policies.items():
            if str(mode).upper() != "ACTIVE":
                return name, str(mode)
        return None

    @property
    def enforcement_is_on(self) -> bool:
        """True only when the gateway is ENFORCE and every reported policy is ACTIVE.

        Every policy on the engine counts, not only those naming the action: a
        LOG_ONLY policy anywhere means the engine is not wholly enforcing. The
        reset restores both scopes, so a healthy event never trips this.
        """
        return (
            str(self.gateway_mode).upper() == "ENFORCE"
            and self.first_non_active_policy is None
        )


def resolve_permissive_policy_state(
    engine: Optional[PolicyEngineState],
) -> tuple[str, str]:
    """Classify a Gateway call that RETURNED, from the engine's declared state.

    Only enforcement makes the return itself informative: under ENFORCE a call
    that came back was genuinely permitted. Anything else is not a decision,
    and matching policy text is not one either.
    """
    if engine is None:
        return POLICY_EVALUATION_INCOMPLETE, (
            "The policy engine state could not be read, so no verdict is claimed."
        )
    if engine.enforcement_is_on:
        return POLICY_ALLOW, "AgentCore Policy evaluated the action and permitted it."
    non_active = engine.first_non_active_policy
    if str(engine.gateway_mode).upper() == "ENFORCE" and non_active is not None:
        name, mode = non_active
        return POLICY_EVALUATION_INCOMPLETE, (
            f"Policy {name} is {mode or 'without an enforcement mode'}, not ACTIVE, "
            "so the call returning is not a decision."
        )
    return POLICY_EVALUATION_INCOMPLETE, (
        f"The gateway is {engine.gateway_mode or 'not in ENFORCE'}, so the call "
        "returning is not a decision."
    )


# ---------------------------------------------------------------------------
# The execution boundary
# ---------------------------------------------------------------------------


async def execute_confirmed_review(
    db: Any,
    review: Mapping[str, Any],
    *,
    operator_sub: str,
    access_token: Optional[str] = None,
    engine_state: Optional[PolicyEngineState] = None,
) -> ExecutionOutcome:
    """Execute the action a human confirmed, and report each axis separately.

    The ordering is the contract:

      1. verify the confirmation against the persisted parameters;
      2. claim or reuse the execution turn;
      3. derive the deterministic write key;
      4. select the rail, and REFUSE when the governed format requires the
         managed rail and cannot have it;
      5. store the attempt as sent, invoke the governed rail, and store its
         answer on the review (``approvals.last_attempt``), refusals and
         failures included;
      6. classify policy from the answer;
      7. read the durable record for the key, and reconcile Aurora and
         evidence from it (``reconcile_outcome``, the reload's function too).

    Nothing in that sequence reads an action parameter from a caller. A retry
    is a replay: the same key returns the first credit.

    Raises:
        GovernedRailUnavailable: The governed format requires the managed rail and
            an element of it is missing. Nothing was executed.
    """
    args = verify_confirmation(review)
    tool = str(review["action"])
    review_id = int(review["review_id"])
    action_hash = str(review["action_hash"])
    customer_id = str(args["customer_id"])

    execution_turn_id = await claim_execution_turn(db, review_id)
    idempotency_key = execution_idempotency_key(review_id, action_hash)

    selection = require_enforced_engine(select_rail(access_token), engine_state)
    rail = selection.rail

    attempt = functools.partial(
        last_attempt, idempotency_key=idempotency_key, rail=rail,
        engine_state=None if rail == RAIL_IN_PROCESS else engine_state,
    )

    if rail == RAIL_REFUSED:
        logger.warning(
            "governed execution refused for review %s: missing %s",
            review_id, ", ".join(selection.missing),
        )
        await record_last_attempt(db, review_id, attempt(
            ATTEMPT_REFUSED, policy=POLICY_NOT_EVALUATED,
            detail="missing " + ", ".join(selection.missing),
        ))
        raise GovernedRailUnavailable(selection.missing, reason=selection.refusal_reason)

    # Stored before the call, so a reload while it is out reads it as unanswered
    # rather than as the previous attempt's answer.
    await record_last_attempt(db, review_id, attempt(ATTEMPT_STARTED, policy=POLICY_PENDING))
    try:
        policy, result, notes = await _invoke_rail(
            db, rail, tool=tool, args=args, idempotency_key=idempotency_key,
            access_token=access_token, engine_state=engine_state,
            operator_sub=operator_sub, customer_id=customer_id,
        )
    except Exception as exc:
        await record_last_attempt(db, review_id, attempt(
            ATTEMPT_FAILED,
            policy=POLICY_EVALUATION_INCOMPLETE if rail == RAIL_GATEWAY else POLICY_NOT_EVALUATED,
            detail=getattr(exc, "code", None) or exc.__class__.__name__,
        ))
        raise

    answered = ATTEMPT_DENIED if policy == POLICY_DENY else ATTEMPT_ALLOWED
    await record_last_attempt(db, review_id, attempt(
        answered, policy=policy, detail=result.get("gateway_message"),
    ), result=result)

    # The live answer, then the tables: one reconciliation, the one a reload uses.
    live_aurora, aurora_note = _classify_aurora_axis(policy, result)
    record = await evidence_for_key(db, idempotency_key)
    aurora, evidence = reconcile_outcome(answered, record, result)
    notes["aurora"] = aurora_note if aurora == live_aurora and record.get("readable") else (
        record_note(record, evidence) or aurora_note)

    return ExecutionOutcome(
        rail=rail,
        execution_turn_id=execution_turn_id,
        idempotency_key=idempotency_key,
        operator_sub=operator_sub,
        policy=policy,
        aurora=aurora,
        evidence=evidence,
        tool=tool,
        result=dict(result),
        notes=notes,
        record=record,
    )


async def _invoke_rail(
    db: Any,
    rail: str,
    *,
    tool: str,
    args: Mapping[str, Any],
    idempotency_key: str,
    access_token: Optional[str],
    engine_state: Optional["PolicyEngineState"],
    operator_sub: str,
    customer_id: str,
) -> tuple[str, Dict[str, Any], Dict[str, str]]:
    """Run the selected rail: the Gateway, or the builders' in-process rail."""
    if rail == RAIL_GATEWAY:
        return await _run_gateway_rail(
            tool=tool, args=args, idempotency_key=idempotency_key,
            access_token=str(access_token), engine_state=engine_state,
        )
    return await _run_in_process_rail(
        db, tool=tool, args=args, idempotency_key=idempotency_key,
        operator_sub=operator_sub, customer_id=customer_id,
    )


async def _run_gateway_rail(
    *,
    tool: str,
    args: Mapping[str, Any],
    idempotency_key: str,
    access_token: str,
    engine_state: Optional["PolicyEngineState"],
) -> tuple[str, Dict[str, Any], Dict[str, str]]:
    """Invoke the managed rail and resolve its policy axis from real evidence.

    The Gateway's response is the first reading; the engine's declared mode is
    the second. A DENY stands on its own. A call that returned is an ALLOW only
    when the engine was enforcing at the time.

    Returns:
        ``(policy_state, tool_envelope, notes)``.
    """
    policy, result, policy_note = await _execute_through_gateway(
        tool=tool,
        args=args,
        idempotency_key=idempotency_key,
        access_token=access_token,
    )
    if policy == POLICY_ALLOW:
        policy, policy_note = resolve_permissive_policy_state(engine_state)
    notes: Dict[str, str] = {"policy": policy_note}
    if result.get("status") == "output_suppressed":
        notes["output"] = "The Gateway reported output suppression. Reconcile the operation in Aurora."
    return policy, dict(result), notes


async def _run_in_process_rail(
    db: Any,
    *,
    tool: str,
    args: Mapping[str, Any],
    idempotency_key: str,
    operator_sub: str,
    customer_id: str,
) -> tuple[str, Dict[str, Any], Dict[str, str]]:
    """Run the write locally, claim no policy verdict, and leave one audit row.

    Reached only in the builders format: ``select_rail`` refuses this path in
    the governed one rather than downgrading to it.

    The audit row matches the Gateway Lambda's: one per executed credit,
    including a refused attempt, and none on an idempotent replay, because
    Aurora applied nothing then and the first row stays the receipt for the key.

    Returns:
        ``(POLICY_NOT_EVALUATED, tool_envelope, notes)``.
    """
    from services import tool_audit_writer

    notes = {
        "rail": (
            "This deployment runs the builders format, where the in-process rail "
            "is the intended path for a governed write."
        ),
        "policy": (
            "This execution ran in process, so AgentCore Policy was not "
            "consulted. Only the managed Gateway rail produces a Cedar verdict."
        ),
    }
    started = time.monotonic()
    result = await _execute_in_process(
        db,
        tool=tool,
        args=args,
        idempotency_key=idempotency_key,
        operator_sub=operator_sub,
    )
    if not bool(result.get("idempotent_replay")):
        audit_id = await tool_audit_writer.record_executed_credit(
            db,
            args={**dict(args), "idempotency_key": idempotency_key},
            result=dict(result),
            latency_ms=int((time.monotonic() - started) * 1000),
            operator_sub=operator_sub,
            customer_id=customer_id,
        )
        if audit_id is not None:
            notes["audit"] = f"tool_audit row {audit_id} records this attempt."
    else:
        notes["audit"] = (
            "Idempotent replay: Aurora applied nothing, so the first attempt's "
            "tool_audit row stays the one receipt for this key."
        )
    return POLICY_NOT_EVALUATED, dict(result), notes


def _classify_aurora_axis(policy: str, result: Mapping[str, Any]) -> tuple[str, str]:
    """The Aurora axis for one execution."""
    if policy == POLICY_DENY:
        return AURORA_NOT_REACHED, (
            "The tool was never entered, so no statement reached the database."
        )
    return classify_aurora(result)
