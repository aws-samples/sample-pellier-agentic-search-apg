"""PROMPT 4 Phase A — governed execution of a confirmed review.

The whole point of this stage is that the controls stay independent:

    Human      did a person decide?
    Cedar      may this principal attempt this action?
    Approval   does pellier.give_store_credit admit exactly this write?
    CHECK      is this mutation valid regardless of who asked?

Most of the assertions below are therefore negative. A policy verdict must never
appear on a rail where no policy engine was consulted, and an ALLOW must never be
inferred from a call that merely returned under LOG_ONLY.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

REPO = BACKEND.parents[1]
DEPLOY = REPO / "scripts" / "deploy"

from services import governed_execution as ge  # noqa: E402
from services.store_tools import write_request_hash  # noqa: E402

CREDIT_ARGS = {"customer_id": "CUST-THEO", "amount_cents": 2500, "reason": "courtesy"}
CREDIT_HASH = write_request_hash("give_store_credit", **CREDIT_ARGS)
THEO_SUBJECT = "sub-theo-cognito"
OPERATOR_SUBJECT = "sub-operator-cognito"


# The gateway attachment every governed write now requires. Tests about denial
# classification and telemetry pass this so the mode precondition is satisfied.
ENFORCED = ge.PolicyEngineState(gateway_mode="ENFORCE")


def approved_review(**overrides: Any) -> Dict[str, Any]:
    row = {
        "review_id": 12,
        "customer_id": "CUST-THEO",
        "action": "give_store_credit",
        "args": dict(CREDIT_ARGS),
        "status": "approved",
        "action_hash": CREDIT_HASH,
        "source_turn_id": "turn-" + ("a" * 32),
        "order_ids": [],
        "execution_turn_id": None,
        "decided_by": "operator-1",
    }
    row.update(overrides)
    return row


class FakeCredit:
    """Captures what reached ``pellier.give_store_credit`` and what it answers."""

    calls: List[Dict[str, Any]] = []
    envelope: Dict[str, Any] = {"status": "success", "credit_id": 9}
    raises: Optional[BaseException] = None


class FakeDb:
    """Records statements so the tests can assert what did NOT run.

    It also holds the two evidence tables: a credit the function applied, the
    in-process audit insert, and rows a test puts there for the Lambda. Unread
    or unreadable tables are never a zero, so a fake that cannot answer the
    evidence reads would leave every outcome unknown.
    """

    def __init__(self, *, existing_execution_turn: Optional[str] = None, credits: int = 0,
                 audits: Optional[List[Dict[str, Any]]] = None, unreadable: bool = False,
                 last_attempt: Optional[Dict[str, Any]] = None) -> None:
        self.existing_execution_turn = existing_execution_turn
        self.statements: List[str] = []
        self.claimed_turns: List[str] = []
        self.last_attempts: List[Dict[str, Any]] = []
        self.history: List[Dict[str, Any]] = []
        self.writer_statements: List[str] = []
        self.credit_rows = [{"credit_id": 3 + n, "amount_cents": 2500} for n in range(credits)]
        self.audit_rows = list(audits or [])
        self.unreadable = unreadable
        self.initial_attempt = last_attempt

    @property
    def stored_attempt(self) -> Optional[Dict[str, Any]]:
        return self.last_attempts[-1] if self.last_attempts else self.initial_attempt

    def lambda_wrote(self, envelope: Dict[str, Any]) -> None:
        """The rows the Gateway Lambda leaves for one executed call."""
        if envelope.get("status") == "success" and not envelope.get("idempotent_replay"):
            self.credit_rows.append({"credit_id": 3 + len(self.credit_rows), "amount_cents": 2500})
        self.audit_rows.append(_audit(7 + len(self.audit_rows), envelope))

    async def fetch_one(self, query: str, *params: Any) -> Optional[Dict[str, Any]]:
        self.statements.append(query)
        if query.startswith("INSERT INTO pellier.tool_audit"):
            import json

            self.audit_rows.append(_audit(7 + len(self.audit_rows), json.loads(params[4])))
            return {"audit_id": self.audit_rows[-1]["audit_id"]}
        if query.strip().startswith("UPDATE pellier.approvals"):
            if self.existing_execution_turn:
                return None  # the WHERE ... IS NULL guard refuses a second claim
            self.existing_execution_turn = params[0]
            self.claimed_turns.append(params[0])
            return {"execution_turn_id": params[0]}
        if "SELECT execution_turn_id" in query:
            return {"execution_turn_id": self.existing_execution_turn}
        return None

    async def fetch_all_as_credit_writer(self, query: str, *params: Any) -> List[Dict[str, Any]]:
        """The credit path, which the real service runs as ``pellier_credit_writer``."""
        self.writer_statements.append(query)
        return await self.fetch_all(query, *params)

    async def fetch_all(self, query: str, *params: Any) -> List[Dict[str, Any]]:
        self.statements.append(query)
        if "= ANY(" in query and "FROM pellier.tool_audit" in query:
            if self.unreadable:
                raise RuntimeError("connection reset")
            return [evidence_row(key, self.credit_rows, self.audit_rows) for key in params[0]]
        if "SET last_attempt" in query:
            import json

            self.last_attempts.append(json.loads(params[0]))
            if "attempts = attempts ||" in query:
                self.history.append(json.loads(params[1]))
                return [{"id": params[2]}]
            return [{"id": params[1]}]
        if "give_store_credit" not in query:
            return []
        key, customer_id, amount_cents, reason, issued_by = params
        FakeCredit.calls.append(
            {
                "idempotency_key": key,
                "customer_id": customer_id,
                "amount_cents": amount_cents,
                "reason": reason,
                "issued_by": issued_by,
                "params": params,
            }
        )
        if FakeCredit.raises is not None:
            raise FakeCredit.raises
        envelope = dict(FakeCredit.envelope)
        if envelope.get("status") == "success" and not envelope.get("idempotent_replay"):
            self.credit_rows.append({"credit_id": 3 + len(self.credit_rows), "amount_cents": 2500})
        return [{"result": envelope}]


def _audit(audit_id: int, result: Dict[str, Any]) -> Dict[str, Any]:
    status = str(result.get("status") or "")
    replay = "true" if result.get("idempotent_replay") else "false"
    return {"audit_id": audit_id, "caller": "gateway", "status": status, "replay": replay,
            "result": dict(result)}


def evidence_row(key: str, credits: List[Dict[str, Any]],
                 audits: List[Dict[str, Any]]) -> Dict[str, Any]:
    """One row of the batched evidence statement, built from per-table fake rows."""
    applied = [a for a in audits if a.get("status") == "success" and a.get("replay") != "true"]
    return {
        "idempotency_key": key,
        "credit_ids": [c["credit_id"] for c in credits] or None,
        "amount_cents": credits[0]["amount_cents"] if credits else None,
        "audit_ids": [a["audit_id"] for a in audits] or None,
        "applied_ids": [a["audit_id"] for a in applied] or None,
        "applied_caller": applied[0]["caller"] if applied else None,
        "first_caller": audits[0]["caller"] if audits else None,
        "last_result": audits[-1].get("result") if audits else None,
    }


@pytest.fixture(autouse=True)
def _reset_logic(monkeypatch: pytest.MonkeyPatch):
    FakeCredit.calls = []
    FakeCredit.envelope = {"status": "success", "credit_id": 9}
    FakeCredit.raises = None
    # Default to the in-process rail unless a test opts into the Gateway. The
    # governed format refuses that rail, so the baseline here is the builders one.
    from config import settings

    monkeypatch.setattr(settings, "WORKSHOP_FORMAT", "builders", raising=False)
    monkeypatch.setattr(settings, "AGENTCORE_GATEWAY_URL", "", raising=False)
    monkeypatch.setattr(settings, "AGENTCORE_POLICY_ENGINE_ID", "", raising=False)
    monkeypatch.delenv("AGENTCORE_POLICY_ENGINE_ID", raising=False)
    yield
    FakeCredit.calls = []


def _governed(monkeypatch: pytest.MonkeyPatch, *, gateway_url: str = "https://gw.example",
              engine_id: str = "engine-1") -> None:
    from config import settings

    monkeypatch.setattr(settings, "WORKSHOP_FORMAT", "governed", raising=False)
    monkeypatch.setattr(settings, "AGENTCORE_GATEWAY_URL", gateway_url, raising=False)
    monkeypatch.setattr(settings, "AGENTCORE_POLICY_ENGINE_ID", engine_id, raising=False)


def _gateway_returns(monkeypatch: pytest.MonkeyPatch, policy: str,
                     envelope: Optional[Dict[str, Any]] = None,
                     lambda_db: Optional["FakeDb"] = None) -> List[Dict[str, Any]]:
    """Stub the Gateway. With ``lambda_db``, an allowed call leaves the Lambda's rows there."""
    calls: List[Dict[str, Any]] = []

    async def fake_gateway(**kwargs: Any):
        calls.append(kwargs)
        if policy == ge.POLICY_DENY:
            return (ge.POLICY_DENY, {"status": "policy_denied",
                                     "denied_by": "agentcore_policy"}, "Cedar denied it.")
        answer = dict(envelope or {"status": "success", "credit_id": 9})
        if lambda_db is not None:
            lambda_db.lambda_wrote(answer)
        return (ge.POLICY_ALLOW, answer, "AgentCore Policy permitted the action.")

    monkeypatch.setattr(ge, "_execute_through_gateway", fake_gateway)
    return calls


# ---------------------------------------------------------------------------
# Gateway vocabulary: source is authoritative
# ---------------------------------------------------------------------------

def test_the_runtime_target_map_matches_the_provisioning_schemas() -> None:
    """One vocabulary, asserted rather than duplicated on trust.

    Cedar action ids embed the target name, so a runtime map that drifts from the
    provisioning schemas would point policies at a target that no longer
    publishes the tool. The backend cannot import the deploy module at runtime,
    so the copy is pinned here instead.
    """
    if str(DEPLOY) not in sys.path:
        sys.path.insert(0, str(DEPLOY))
    from gateway_tool_schemas import TOOL_SCHEMAS

    from services.agentcore_gateway import GATEWAY_TARGET_FOR_TOOL

    expected = {
        tool["name"]: config["target_name"]
        for config in TOOL_SCHEMAS.values()
        for tool in config["tools"]
    }
    assert GATEWAY_TARGET_FOR_TOOL == expected


def test_every_published_tool_has_a_target() -> None:
    from services.agentcore_gateway import GATEWAY_TARGET_FOR_TOOL, GATEWAY_TOOL_TIERS

    missing = sorted(set(GATEWAY_TOOL_TIERS) - set(GATEWAY_TARGET_FOR_TOOL))
    assert not missing, f"published tools with no Gateway target: {missing}"
    assert set(GATEWAY_TARGET_FOR_TOOL.values()) == {"pellier-store-tools"}


def test_the_gateway_vocabulary_is_exactly_the_nine_published_tools() -> None:
    """One target, nine tools: the vocabulary participants and Cedar both see."""
    if str(DEPLOY) not in sys.path:
        sys.path.insert(0, str(DEPLOY))
    from gateway_tool_schemas import TOOL_SCHEMAS

    from services.agentcore_gateway import GATEWAY_TARGET_FOR_TOOL, mutation_tool_names

    published = {
        tool["name"]
        for config in TOOL_SCHEMAS.values()
        for tool in config["tools"]
    }
    assert published == {
        "search_products", "browse_department", "compare_products", "check_stock",
        "get_orders", "get_return_policy", "get_tickets", "give_store_credit",
        "ask_a_person",
    }
    assert set(GATEWAY_TARGET_FOR_TOOL.values()) == {"pellier-store-tools"}
    assert mutation_tool_names() == ["give_store_credit"]


def test_the_cedar_action_id_is_target_qualified() -> None:
    assert (
        ge.gateway_action_id("give_store_credit")
        == "pellier-store-tools___give_store_credit"
    )
    with pytest.raises(ge.ExecutionError):
        ge.gateway_action_id("not_a_tool")


# ---------------------------------------------------------------------------
# Confirmation integrity
# ---------------------------------------------------------------------------

def test_a_pending_review_cannot_be_executed() -> None:
    with pytest.raises(ge.ExecutionError) as exc:
        ge.verify_confirmation(approved_review(status="pending"))
    assert exc.value.code == "review_not_confirmed"


def test_a_declined_review_cannot_be_executed() -> None:
    with pytest.raises(ge.ExecutionError) as exc:
        ge.verify_confirmation(approved_review(status="rejected"))
    assert exc.value.code == "review_declined"


def test_parameters_edited_after_confirmation_are_refused() -> None:
    """The fingerprint is what makes "the operator approved this" checkable."""
    tampered = approved_review()
    tampered["args"] = {**CREDIT_ARGS, "reason": "changed_mind"}
    with pytest.raises(ge.ExecutionError) as exc:
        ge.verify_confirmation(tampered)
    assert exc.value.code == "confirmation_invalid"


def test_verification_returns_the_persisted_parameters() -> None:
    """Execution parameters come from the row, never from a caller."""
    assert ge.verify_confirmation(approved_review()) == CREDIT_ARGS


@pytest.mark.asyncio
async def test_a_tampered_review_never_reaches_the_database() -> None:
    tampered = approved_review()
    tampered["args"] = {**CREDIT_ARGS, "amount_cents": 999999}
    db = FakeDb()
    with pytest.raises(ge.ExecutionError):
        await ge.execute_confirmed_review(
            db, tampered, operator_sub=OPERATOR_SUBJECT
        )
    assert FakeCredit.calls == [], "a write ran despite an invalid confirmation"
    assert db.statements == [], "the database was touched before verification"


# ---------------------------------------------------------------------------
# The two principals
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_a_credit_attributes_the_operator_as_the_actor() -> None:
    """Attribution is the operator who executed the approved credit."""
    await ge.execute_confirmed_review(
        FakeDb(), approved_review(), operator_sub=OPERATOR_SUBJECT,
    )
    assert len(FakeCredit.calls) == 1
    call = FakeCredit.calls[0]
    assert call["issued_by"] == OPERATOR_SUBJECT
    assert call["customer_id"] == "CUST-THEO"
    assert call["amount_cents"] == 2500
    assert call["reason"] == "courtesy"


@pytest.mark.asyncio
async def test_the_write_carries_the_confirmed_reviews_own_key() -> None:
    """The database admits the write only under the approved review's key."""
    await ge.execute_confirmed_review(
        FakeDb(), approved_review(), operator_sub=OPERATOR_SUBJECT
    )
    assert FakeCredit.calls[0]["idempotency_key"] == f"operator-review:12:{CREDIT_HASH[:32]}"


@pytest.mark.asyncio
async def test_only_the_credit_action_is_executable() -> None:
    """A confirmed row naming any other action is refused before a write."""
    other = approved_review(action="check_stock")
    with pytest.raises(ge.ExecutionError) as exc:
        await ge.execute_confirmed_review(
            FakeDb(), other, operator_sub=OPERATOR_SUBJECT
        )
    assert exc.value.code == "action_not_executable"
    assert FakeCredit.calls == []


# ---------------------------------------------------------------------------
# execution_turn_id
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_the_execution_turn_is_a_second_turn_not_the_shopper_turn() -> None:
    """Two logical turns, one lineage. Reusing one id would collapse it."""
    review = approved_review()
    outcome = await ge.execute_confirmed_review(
        FakeDb(), review, operator_sub=OPERATOR_SUBJECT
    )
    assert outcome.execution_turn_id != review["source_turn_id"]
    assert outcome.execution_turn_id.startswith("turn-")
    assert len(outcome.execution_turn_id) == 37


@pytest.mark.asyncio
async def test_a_retry_reuses_the_same_execution_turn() -> None:
    """One confirmed action is one attempt, however many times HTTP repeats."""
    db = FakeDb()
    first = await ge.execute_confirmed_review(
        db, approved_review(), operator_sub=OPERATOR_SUBJECT
    )
    second = await ge.execute_confirmed_review(
        db, approved_review(), operator_sub=OPERATOR_SUBJECT
    )
    assert first.execution_turn_id == second.execution_turn_id
    assert len(db.claimed_turns) == 1, "a second execution turn was minted"


@pytest.mark.asyncio
async def test_concurrent_executions_share_one_turn_and_one_write_key() -> None:
    """Two submissions of one confirmed action reach the write with one key.

    The turn is assigned once by the database's own guard, and the write key is
    derived from the review and its fingerprint rather than minted per request,
    so the second submission collapses onto the first inside
    ``pellier.give_store_credit`` instead of becoming a second business effect.
    """
    db = FakeDb()
    first, second = await asyncio.gather(
        ge.execute_confirmed_review(db, approved_review(), operator_sub=OPERATOR_SUBJECT),
        ge.execute_confirmed_review(db, approved_review(), operator_sub=OPERATOR_SUBJECT),
    )
    assert first.execution_turn_id == second.execution_turn_id
    assert first.idempotency_key == second.idempotency_key
    assert len(db.claimed_turns) == 1, "a second execution turn was minted"
    keys = {call["idempotency_key"] for call in FakeCredit.calls}
    assert keys == {first.idempotency_key}, keys


def test_the_database_refuses_an_execution_turn_on_an_unconfirmed_review() -> None:
    """Confirmation-first is a storage guarantee, not a habit."""
    sql = (REPO / "scripts" / "migrations" / "001_schema.sql").read_text()
    assert "CONSTRAINT approvals_runs_only_when_approved CHECK (" in sql
    assert "execution_turn_id IS NULL OR status = 'approved'" in sql


def test_the_approval_status_was_not_widened_with_execution_outcomes() -> None:
    """The human axis stays the human axis.

    Adding `executed`, `policy_denied`, or `rls_denied` here would fold three
    independent controls into one column.
    """
    sql = (REPO / "scripts" / "migrations" / "001_schema.sql").read_text()
    assert "status IN ('pending', 'approved', 'rejected')" in sql
    for forbidden in ("'executed'", "'policy_denied'", "'rls_denied'", "'failed'"):
        assert forbidden not in sql, f"approvals.status was widened with {forbidden}"


# ---------------------------------------------------------------------------
# Idempotency
# ---------------------------------------------------------------------------

def test_the_write_key_is_derived_from_the_confirmed_action() -> None:
    key = ge.execution_idempotency_key(12, CREDIT_HASH)
    assert key == ge.execution_idempotency_key(12, CREDIT_HASH)
    assert key.startswith("operator-review:12:")
    assert len(key) <= 128


def test_a_different_confirmed_action_gets_a_different_key() -> None:
    other = write_request_hash(
        "give_store_credit", customer_id="CUST-THEO", amount_cents=500, reason="courtesy"
    )
    assert ge.execution_idempotency_key(12, CREDIT_HASH) != ge.execution_idempotency_key(
        12, other
    )
    assert ge.execution_idempotency_key(12, CREDIT_HASH) != ge.execution_idempotency_key(
        13, CREDIT_HASH
    )


@pytest.mark.asyncio
async def test_two_executions_of_one_review_claim_the_same_write_key() -> None:
    db = FakeDb()
    await ge.execute_confirmed_review(
        db, approved_review(), operator_sub=OPERATOR_SUBJECT
    )
    await ge.execute_confirmed_review(
        db, approved_review(), operator_sub=OPERATOR_SUBJECT
    )
    keys = {call["idempotency_key"] for call in FakeCredit.calls}
    assert len(keys) == 1, f"a retry used a different write key: {keys}"


# ---------------------------------------------------------------------------
# Policy axis honesty
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_the_in_process_rail_never_claims_a_policy_verdict() -> None:
    """No engine was asked, so no verdict may be reported."""
    outcome = await ge.execute_confirmed_review(
        FakeDb(), approved_review(), operator_sub=OPERATOR_SUBJECT
    )
    assert outcome.rail == ge.RAIL_IN_PROCESS
    assert outcome.policy == ge.POLICY_NOT_EVALUATED
    assert "not consulted" in outcome.notes["policy"]


def test_an_unreadable_engine_yields_no_verdict_rather_than_a_guess() -> None:
    policy, note = ge.resolve_permissive_policy_state(None)
    assert policy == ge.POLICY_EVALUATION_INCOMPLETE
    assert "no verdict is claimed" in note


def test_only_real_policy_denials_are_classified_as_denials() -> None:
    """A broken Gateway must never look like a governance proof."""
    assert ge.is_policy_denial("AuthorizeActionException: denied") is True
    assert ge.is_policy_denial("Tool call not allowed due to policy enforcement") is True
    assert ge.is_policy_denial("Policy evaluation denied due to forbid-1") is True
    for benign in (
        "AccessDeniedException: not authorized to invoke",
        "Unauthorized",
        "403 Forbidden",
        "ConnectTimeout",
        "Unknown tool",
    ):
        assert ge.is_policy_denial(benign) is False, benign


# ---------------------------------------------------------------------------
# Aurora and evidence axes
# ---------------------------------------------------------------------------

def test_only_an_rls_marker_counts_as_an_aurora_denial() -> None:
    denied, note = ge.classify_aurora(
        {"status": "policy_blocked", "denied_by": "database_row_level_security"}
    )
    assert denied == ge.AURORA_DENIED
    assert "Row-Level Security" in note

    # A business-rule refusal from the tool is not a database authorization fact.
    other, _ = ge.classify_aurora(
        {"status": "policy_blocked", "message": "reason not allowed"}
    )
    assert other == ge.AURORA_NOT_REACHED


def test_a_replay_is_permitted_but_says_so() -> None:
    state, note = ge.classify_aurora(
        {"status": "success", "idempotent_replay": True}
    )
    assert state == ge.AURORA_PERMITTED
    assert "replayed" in note


def test_an_idempotency_conflict_is_a_database_refusal_not_a_permitted_write() -> None:
    state, note = ge.classify_aurora(
        {
            "status": "idempotency_conflict",
            "message": "Idempotency key was already used with different arguments.",
        }
    )
    assert state == ge.AURORA_DENIED
    assert "different" in note
    assert _evidence_for_one_attempt_row(
        {"status": "idempotency_conflict"}) == ge.EVIDENCE_ATTEMPT_RECEIPT


def test_a_database_raised_integrity_violation_is_an_aurora_denial() -> None:
    """SQLSTATE class 23 executed INSIDE Aurora; "not reached" would be false.

    The Gateway Lambda stringifies the RDS Data API error, which carries the
    SQLSTATE in prose. The axis once reported NOT_REACHED / NO_EXECUTION for a
    statement the database had executed and refused.
    """
    state, note = ge.classify_aurora(
        {
            "status": "error",
            "message": (
                "An error occurred (DatabaseErrorException) when calling the "
                "ExecuteStatement operation: ERROR: credit of 999999 cents exceeds "
                "the per-credit limit for customer CUST-THEO; SQLState: 23514"
            ),
        }
    )
    assert state == ge.AURORA_DENIED
    assert "23514" in note
    assert "exceeds the per-credit limit" in note, "the guard's own words must survive"
    assert _evidence_for_one_attempt_row({"status": "error"}) == ge.EVIDENCE_ATTEMPT_RECEIPT


def test_an_explicit_sqlstate_field_needs_no_message_parsing() -> None:
    state, _ = ge.classify_aurora(
        {"status": "error", "sqlstate": "23514", "message": "guard refused"}
    )
    assert state == ge.AURORA_DENIED


def test_a_non_integrity_sqlstate_is_not_a_database_denial() -> None:
    """A syntax error or a cancelled query is a failure, not a governance proof."""
    for message in (
        "ERROR: syntax error at or near SELECT; SQLState: 42601",
        "ERROR: canceling statement due to user request; SQLState: 57014",
    ):
        state, _ = ge.classify_aurora({"status": "error", "message": message})
        assert state == ge.AURORA_NOT_REACHED, message


@pytest.mark.asyncio
async def test_an_in_process_integrity_violation_becomes_an_attempt_receipt() -> None:
    """The psycopg CheckViolation must not escape as a 500 that records nothing."""
    import psycopg

    FakeCredit.raises = psycopg.errors.CheckViolation(
        "credit of 999999 cents exceeds the per-credit limit for customer CUST-THEO"
    )
    outcome = await ge.execute_confirmed_review(
        FakeDb(), approved_review(), operator_sub=OPERATOR_SUBJECT
    )
    assert outcome.aurora == ge.AURORA_DENIED
    assert outcome.evidence == ge.EVIDENCE_ATTEMPT_RECEIPT
    assert outcome.result.get("sqlstate") == "23514"
    # And the policy axis is still honest about this rail.
    assert outcome.policy == ge.POLICY_NOT_EVALUATED


@pytest.mark.asyncio
async def test_a_non_integrity_database_error_still_raises_in_process() -> None:
    """A connection failure is an infrastructure problem, not an Aurora verdict."""
    import psycopg

    FakeCredit.raises = psycopg.OperationalError("server closed the connection")
    with pytest.raises(psycopg.OperationalError):
        await ge.execute_confirmed_review(
            FakeDb(), approved_review(), operator_sub=OPERATOR_SUBJECT
        )


@pytest.mark.asyncio
async def test_a_database_denial_envelope_reports_denied_and_an_attempt_receipt() -> None:
    FakeCredit.envelope = {
        "status": "policy_blocked",
        "message": "not authorized to act on CUST-THEO's credits",
        "denied_by": "database_row_level_security",
    }
    outcome = await ge.execute_confirmed_review(
        FakeDb(), approved_review(), operator_sub=OPERATOR_SUBJECT
    )
    assert outcome.aurora == ge.AURORA_DENIED
    assert outcome.evidence == ge.EVIDENCE_ATTEMPT_RECEIPT
    # And the human axis is untouched by a database outcome.
    assert outcome.as_payload()["assurance"]["human"] == "CONFIRMED"


# ---------------------------------------------------------------------------
# The customer's own reads on the Gateway rail run under row-level security
# ---------------------------------------------------------------------------

def test_the_data_api_helper_binds_the_application_role_and_the_customer() -> None:
    source = (DEPLOY / "common" / "dataapi.py").read_text()
    assert "def bind_runtime_principal(" in source
    assert 'CUSTOMER_ROLE = "pellier_agent"' in source
    assert "SET LOCAL ROLE {CUSTOMER_ROLE}" in source
    assert "set_config('pellier.principal_username'" in source
    assert "), true);" in source, "the name must be transaction-local"


# ---------------------------------------------------------------------------
# Bypass closure
# ---------------------------------------------------------------------------

def test_legacy_action_handlers_are_not_kept_as_importable_backdoors() -> None:
    source = (BACKEND / "routes" / "operator.py").read_text()
    assert "async def resolve_return(" not in source
    assert "async def give_store_credit(" not in source
    assert "async def _require_confirmed_review(" not in source


def test_the_execute_route_accepts_no_action_parameters() -> None:
    """The browser supplies review identity only.

    Asserted on the model's declared fields. An earlier version scanned the class
    source and tripped on its own docstring, which names the parameters precisely
    in order to say they are not accepted.
    """
    from routes.operator import ReviewExecuteRequest

    fields = set(ReviewExecuteRequest.model_fields)
    assert fields == {"expectedActionHash"}, (
        f"the execute request accepts {sorted(fields)}; anything beyond a "
        "stale-view fingerprint would let a browser execute a different mutation "
        "than the one confirmed"
    )


def test_policy_mode_is_never_client_input() -> None:
    """Enforcement is control-plane state, not a request parameter."""
    source = (BACKEND / "routes" / "operator.py").read_text()
    for forbidden in ("LOG_ONLY", "ENFORCE", "policy_mode", "policyMode"):
        assert forbidden not in source, (
            f"{forbidden} appears in the operator routes; policy mode must come "
            "from the engine, never from a caller"
        )


# ---------------------------------------------------------------------------
# Migration-only compatibility alias (Phase B1)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# The Gateway Lambda: one target, one audited mutation
# ---------------------------------------------------------------------------


def _load_store_tools_lambda():
    if str(DEPLOY) not in sys.path:
        sys.path.insert(0, str(DEPLOY))
    import pellier_store_tools

    return pellier_store_tools


def test_the_credit_call_writes_one_audit_row_under_the_canonical_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The mutation audit goes through the independent writer, by tool name."""
    lam = _load_store_tools_lambda()
    audits: List[Dict[str, Any]] = []
    monkeypatch.setattr(lam, "write_tool_audit_independently", lambda **kw: audits.append(kw))
    monkeypatch.setitem(
        lam.TOOLS, "give_store_credit", lambda _args, _turn: {"status": "success", "credit_id": 1}
    )

    response = lam.lambda_handler(
        {"name": "give_store_credit", "arguments": dict(CREDIT_ARGS, idempotency_key="k-1")},
        None,
    )

    assert response["text"], "the MCP envelope must carry the result text"
    assert [a["tool"] for a in audits] == ["give_store_credit"]
    assert audits[0]["session_id"] == "gateway-CUST-THEO"


def test_an_unpublished_name_is_unknown_and_writes_no_audit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lam = _load_store_tools_lambda()
    audits: List[Dict[str, Any]] = []
    monkeypatch.setattr(lam, "write_tool_audit_independently", lambda **kw: audits.append(kw))

    response = lam.lambda_handler({"name": "not_a_tool", "arguments": {}}, None)

    assert response == {"error": "Unknown tool: not_a_tool"}
    assert audits == []


# ---------------------------------------------------------------------------
# Migration 047: evidence immutability
# ---------------------------------------------------------------------------

MIGRATIONS = REPO / "scripts" / "migrations"


class _FakeControlPlane:
    def __init__(self, gateway_mode: str = "LOG_ONLY") -> None:
        self.gateway_mode = gateway_mode

    def get_gateway(self, **_kw: Any) -> Dict[str, Any]:
        return {"policyEngineConfiguration": {"mode": self.gateway_mode}}

    def list_policies(self, **_kw: Any) -> Dict[str, Any]:
        return {"policies": [{"policyId": "pol-1"}, {"policyId": "pol-2"}]}

    def get_policy(self, *, policyEngineId: str, policyId: str) -> Dict[str, Any]:  # noqa: N803
        if policyId == "pol-1":
            return {
                "name": "credit_limit_forbid",
                "enforcementMode": "ACTIVE",
                "definition": {"cedar": {"statement": (
                    'forbid(principal, action == AgentCore::Action::'
                    '"pellier-store-tools___give_store_credit", resource)'
                    ' unless { context.amount_cents <= 5000 };'
                )}},
            }
        return {
            "name": "baseline_permit",
            "enforcementMode": "ACTIVE",
            "definition": {"cedar": {"statement": "permit(principal, action, resource);"}},
        }


@pytest.mark.asyncio
async def test_engine_state_for_action_is_labeled_inferred(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from services import managed_policy as mp

    _governed(monkeypatch)
    from config import settings

    monkeypatch.setattr(settings, "AGENTCORE_GATEWAY_ARN", "arn:aws:x:y:z:gateway/gw-1",
                        raising=False)
    import boto3

    monkeypatch.setattr(boto3, "client", lambda *_a, **_k: _FakeControlPlane("LOG_ONLY"))

    state = await mp.engine_state_for_action(
        "pellier-store-tools___give_store_credit"
    )
    assert state["inferred"] is True
    assert state["matching"] == ["credit_limit_forbid"]
    assert state["gateway_mode"] == "LOG_ONLY"
    assert state["policies"]["credit_limit_forbid"] == ("forbid", "ACTIVE")
    assert state["policy_ids"]["credit_limit_forbid"] == "pol-1"
    assert state["policy_engine_id"] == "engine-1"
    assert state["policy_digest"].startswith("sha256:")
    assert "WOULD_DENY" not in str(state)


class _SlowControlPlane(_FakeControlPlane):
    """A control plane whose gateway read takes a moment, counting every engine read."""

    reads = 0
    fail = False

    def get_gateway(self, **kw: Any) -> Dict[str, Any]:
        import time

        type(self).reads += 1
        time.sleep(0.2)
        if type(self).fail:
            raise RuntimeError("ThrottlingException: Too Many Requests")
        return super().get_gateway(**kw)


def _slow_control_plane(monkeypatch: pytest.MonkeyPatch, *, fail: bool) -> None:
    _governed(monkeypatch)
    from config import settings

    monkeypatch.setattr(settings, "AGENTCORE_GATEWAY_ARN",
                        "arn:aws:bedrock-agentcore:us-east-1:123456789012:gateway/gw-1",
                        raising=False)
    import boto3

    monkeypatch.setattr(_SlowControlPlane, "reads", 0)
    monkeypatch.setattr(_SlowControlPlane, "fail", fail)
    monkeypatch.setattr(boto3, "client", lambda *_a, **_k: _SlowControlPlane("ENFORCE"))


@pytest.mark.asyncio
async def test_concurrent_executes_share_one_engine_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Six concurrent Executes on the 2026-11-09 test event each started their own engine
    read, about fifteen control-plane calls apiece. GetPolicy was throttled and five of
    the six were refused as an unreadable engine. Concurrent identical reads share one."""
    from services import managed_policy as mp

    _slow_control_plane(monkeypatch, fail=False)
    action = "pellier-store-tools___give_store_credit"
    states = await asyncio.gather(*(mp.engine_state_for_action(action) for _ in range(6)))
    assert _SlowControlPlane.reads == 1
    assert all(state == states[0] for state in states)
    states[0]["policies"].clear()
    assert states[1]["policies"], "each request must get its own copy of the reading"
    await mp.engine_state_for_action(action)
    assert _SlowControlPlane.reads == 2, "a finished read must not be served again"


@pytest.mark.asyncio
async def test_a_shared_read_failure_is_recorded_for_every_waiting_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from services import managed_policy as mp

    _slow_control_plane(monkeypatch, fail=True)

    async def one_request() -> Optional[str]:
        with pytest.raises(RuntimeError, match="ThrottlingException"):
            await mp.engine_state_for_action("pellier-store-tools___give_store_credit")
        return mp.control_plane_failure()

    failures = await asyncio.gather(*(one_request() for _ in range(3)))
    assert _SlowControlPlane.reads == 1
    assert all(failure and "ThrottlingException" in failure for failure in failures)


@pytest.mark.asyncio
async def test_a_read_that_outlives_its_deadline_is_still_shared(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A thread cannot be cancelled: when a caller's deadline passes, its read keeps running.
    A later request must join that read rather than start a second one against a control
    plane that is already throttling."""
    from services import managed_policy as mp

    _slow_control_plane(monkeypatch, fail=False)
    monkeypatch.setattr(mp, "_CONTROL_DEADLINE_S", 0.05)
    action = "pellier-store-tools___give_store_credit"
    for _ in range(2):
        with pytest.raises(TimeoutError):
            await mp.engine_state_for_action(action)
    assert _SlowControlPlane.reads == 1
    await asyncio.sleep(0.4)
    monkeypatch.setattr(mp, "_CONTROL_DEADLINE_S", 15.0)
    assert (await mp.engine_state_for_action(action))["gateway_mode"] == "ENFORCE"
    assert _SlowControlPlane.reads == 2, "a finished read must not be served again"


@pytest.mark.asyncio
async def test_a_throttled_engine_read_is_retried_within_its_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Lab 4 check reads the engine in its own process, so the app cannot share that read.
    Real botocore against a local endpoint that throttles the first three requests, more than the
    two retries the client once allowed: the read must still finish, inside the deadline."""
    import json as _json
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from services import managed_policy as mp

    calls: List[str] = []
    statement = ('forbid(principal, action == AgentCore::Action::'
                 '"pellier-store-tools___give_store_credit", resource) unless { true };')

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def do_GET(self) -> None:
            calls.append(self.path)
            if len(calls) <= 3:
                status, body = 429, {"message": "Too Many Requests"}
                self.send_response(status)
                self.send_header("x-amzn-ErrorType", "ThrottlingException")
            else:
                if self.path.startswith("/gateways/"):
                    body = {"policyEngineConfiguration": {"mode": "ENFORCE"}}
                elif self.path.endswith("/policies"):
                    body = {"policies": [{"policyId": "credit_limit-0123456789"}]}
                else:
                    body = {"name": "credit_limit", "enforcementMode": "ACTIVE",
                            "definition": {"cedar": {"statement": statement}}}
                self.send_response(200)
            payload = _json.dumps(body).encode()
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        _governed(monkeypatch, engine_id="pellier_engine-0123456789")
        from config import settings

        monkeypatch.setattr(
            settings, "AGENTCORE_GATEWAY_ARN",
            "arn:aws:bedrock-agentcore:us-east-1:123456789012:gateway/pellier-gateway-0123456789",
            raising=False)
        import boto3

        real_client = boto3.client
        monkeypatch.setattr(boto3, "client", lambda *a, **k: real_client(
            *a, endpoint_url=f"http://127.0.0.1:{server.server_port}",
            aws_access_key_id="test", aws_secret_access_key="test", **k))
        started = time.monotonic()
        state = await mp.engine_state_for_action("pellier-store-tools___give_store_credit")
        assert state["gateway_mode"] == "ENFORCE"
        assert state["matching"] == ["credit_limit"]
        assert len(calls) == 6, calls
        assert time.monotonic() - started < mp._CONTROL_DEADLINE_S
    finally:
        server.shutdown()


def test_the_mode_precondition_applies_only_to_the_governed_managed_rail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from config import settings

    gateway = ge.RailSelection(rail=ge.RAIL_GATEWAY)
    monkeypatch.setattr(settings, "WORKSHOP_FORMAT", "governed", raising=False)
    assert ge.require_enforced_engine(gateway, ENFORCED) is gateway
    assert ge.require_enforced_engine(gateway, None).rail == ge.RAIL_REFUSED
    refused = ge.RailSelection(rail=ge.RAIL_REFUSED, missing=("access_token",))
    assert ge.require_enforced_engine(refused, None) is refused
    assert ge.require_enforced_engine(ge.RailSelection(rail=ge.RAIL_IN_PROCESS), None).rail == ge.RAIL_IN_PROCESS
    monkeypatch.setattr(settings, "WORKSHOP_FORMAT", "builders", raising=False)
    assert ge.require_enforced_engine(gateway, None) is gateway


@pytest.mark.parametrize("value", ["", "  ", "Governed", "governed "])
def test_an_empty_workshop_format_is_the_governed_format(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    """`WORKSHOP_FORMAT=` in an .env must not select the Cedar-less in-process rail."""
    from config import settings

    monkeypatch.setattr(settings, "WORKSHOP_FORMAT", value, raising=False)
    monkeypatch.setattr(settings, "AGENTCORE_GATEWAY_URL", "", raising=False)

    assert ge.select_rail("jwt").rail == ge.RAIL_REFUSED
    gateway = ge.RailSelection(rail=ge.RAIL_GATEWAY)
    assert ge.require_enforced_engine(gateway, None).rail == ge.RAIL_REFUSED


@pytest.mark.parametrize("value", ["builders", "BUILDERS"])
def test_only_builders_keeps_the_in_process_rail(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    from config import settings

    monkeypatch.setattr(settings, "WORKSHOP_FORMAT", value, raising=False)
    monkeypatch.setattr(settings, "AGENTCORE_GATEWAY_URL", "", raising=False)

    assert ge.select_rail("jwt").rail == ge.RAIL_IN_PROCESS


# ---------------------------------------------------------------------------
# Task 2.5: fail closed for governed writes
# ---------------------------------------------------------------------------


def test_select_rail_refuses_in_governed_format_without_a_gateway_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _governed(monkeypatch, gateway_url="")
    selection = ge.select_rail("jwt")
    assert selection.rail == ge.RAIL_REFUSED
    assert selection.missing == ("AGENTCORE_GATEWAY_URL",)
    assert "AGENTCORE_GATEWAY_URL" in selection.refusal_reason


def test_select_rail_names_every_missing_item(monkeypatch: pytest.MonkeyPatch) -> None:
    _governed(monkeypatch, gateway_url="", engine_id="")
    selection = ge.select_rail(None)
    assert selection.rail == ge.RAIL_REFUSED
    assert selection.missing == (
        "AGENTCORE_GATEWAY_URL", "access_token", "AGENTCORE_POLICY_ENGINE_ID",
    )


def test_select_rail_refuses_when_only_the_access_token_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Gateway with no caller JWT authorizes nobody. Refuse, do not execute."""
    _governed(monkeypatch)
    selection = ge.select_rail(None)
    assert selection.rail == ge.RAIL_REFUSED
    assert selection.missing == ("access_token",)
    assert "access_token" in selection.refusal_reason


def test_select_rail_refuses_when_only_the_policy_engine_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The failure this whole task exists to close.

    A Gateway URL and a token with no policy engine is the most dangerous of the
    three gaps: the write runs against Aurora and returns, and the only trace is
    one EVALUATION_INCOMPLETE row that reads as "we could not see the verdict"
    rather than "there was no verdict to see".
    """
    _governed(monkeypatch, engine_id="")
    selection = ge.select_rail("jwt")
    assert selection.rail == ge.RAIL_REFUSED
    assert selection.missing == ("AGENTCORE_POLICY_ENGINE_ID",)
    assert "AGENTCORE_POLICY_ENGINE_ID" in selection.refusal_reason


def test_select_rail_takes_the_gateway_when_everything_is_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _governed(monkeypatch)
    selection = ge.select_rail("jwt")
    assert selection == ge.RailSelection(rail=ge.RAIL_GATEWAY)
    assert selection.refusal_reason == ""


def test_select_rail_keeps_the_in_process_rail_for_the_builders_format() -> None:
    assert ge.select_rail(None).rail == ge.RAIL_IN_PROCESS
    assert ge.select_rail("jwt").rail == ge.RAIL_IN_PROCESS


@pytest.mark.asyncio
async def test_a_refusal_without_a_token_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    _governed(monkeypatch)
    with pytest.raises(ge.GovernedRailUnavailable) as caught:
        await ge.execute_confirmed_review(
            FakeDb(), approved_review(), operator_sub=OPERATOR_SUBJECT, access_token=None,
        )
    assert caught.value.missing == ("access_token",)


@pytest.mark.asyncio
async def test_the_builders_format_keeps_the_in_process_rail_and_the_receipt_says_so() -> None:
    outcome = await ge.execute_confirmed_review(
        FakeDb(), approved_review(), operator_sub=OPERATOR_SUBJECT
    )
    assert outcome.rail == ge.RAIL_IN_PROCESS
    assert outcome.policy == ge.POLICY_NOT_EVALUATED
    assert "builders" in outcome.notes["rail"]
    assert "in-process" in outcome.notes["rail"]
    assert len(FakeCredit.calls) == 1


def test_the_execute_route_maps_a_refusal_to_409(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from routes import operator as operator_module
    from services import operator_review as rv

    _governed(monkeypatch, gateway_url="")

    async def review_loaded(_db: Any, _review_id: int) -> Dict[str, Any]:
        return approved_review()

    monkeypatch.setattr(rv, "get_review", review_loaded)

    app = FastAPI()
    app.include_router(operator_module.router)
    app.dependency_overrides[operator_module.get_db_service] = lambda: FakeDb()
    app.dependency_overrides[operator_module.require_operator] = lambda: {
        "sub": OPERATOR_SUBJECT, "username": "operator", "groups": ("pellier-operators",),
        "access_token": "jwt",
    }
    response = TestClient(app).post("/api/operator/reviews/12/execute", json={})

    assert response.status_code == 409, response.text
    assert response.json()["detail"] == {
        "error": "governed_rail_unavailable", "missing": ["AGENTCORE_GATEWAY_URL"],
    }
    assert FakeCredit.calls == []


# ---------------------------------------------------------------------------
# A metric reading is minute-granular, and the receipt says so
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Retry of the unchanged request on the in-process rail
# ---------------------------------------------------------------------------

class _IdempotentDb(FakeDb):
    """``give_store_credit`` as Aurora behaves: one credit per approved key, then replay.

    It refuses as the function does when no review is approved or the key is
    not the approved review's own, and records the ``tool_audit`` rows the
    in-process writer inserts, so both counts can be asserted.
    """

    def __init__(self) -> None:
        super().__init__()
        self.credits: Dict[str, Dict[str, Any]] = {}
        self.audit_rows: List[Dict[str, Any]] = []
        self.approved: List[str] = [CREDIT_HASH]

    def _evidence(self, key: str) -> Dict[str, Any]:
        credits = [{"credit_id": self.credits[key]["credit_id"], "amount_cents": 2500}] \
            if key in self.credits else []
        audits = [_audit(i + 1, {**a["result"]}) | {"caller": a["caller"]}
                  for i, a in enumerate(self.audit_rows)
                  if a["args"].get("idempotency_key") == key]
        return evidence_row(key, credits, audits)

    async def fetch_one(self, query: str, *params: Any) -> Optional[Dict[str, Any]]:
        if "INSERT INTO pellier.tool_audit" in query:
            self.statements.append(query)
            import json as _json
            self.audit_rows.append({"session_id": params[0], "tool": params[1], "caller": params[2],
                                    "args": _json.loads(params[3]), "result": _json.loads(params[4])})
            return {"audit_id": len(self.audit_rows)}
        return await super().fetch_one(query, *params)

    async def fetch_all(self, query: str, *params: Any) -> List[Dict[str, Any]]:
        if "= ANY(" in query and "FROM pellier.tool_audit" in query:
            self.statements.append(query)
            return [self._evidence(key) for key in params[0]]
        if "give_store_credit" not in query:
            return await super().fetch_all(query, *params)
        self.statements.append(query)
        key = params[0]
        if not self.approved:
            return [{"result": {"status": "approval_required", "denied_by": "approval_guard",
                                "message": "No confirmed review approves a store credit."}}]
        if key not in {f"operator-review:12:{value[:32]}" for value in self.approved}:
            return [{"result": {"status": "approval_key_mismatch", "denied_by": "approval_guard",
                                "message": "This key is not that review's key."}}]
        if key in self.credits:
            return [{"result": {**self.credits[key], "idempotent_replay": True}}]
        self.credits[key] = {
            "status": "success", "credit_id": len(self.credits) + 1, "idempotent_replay": False,
        }
        return [{"result": dict(self.credits[key])}]


@pytest.mark.asyncio
async def test_a_retry_on_the_in_process_rail_applies_the_credit_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The in-process rail keeps one credit per key and one audit row.

    The Lab 4 retry contract, on this rail as on the Gateway's: the first
    execution writes one ``store_credits`` row and one ``tool_audit`` row; the
    unchanged retry replays the credit and writes no second audit row, because
    Aurora applied nothing.
    """
    db = _IdempotentDb()
    first = await ge.execute_confirmed_review(db, approved_review(), operator_sub=OPERATOR_SUBJECT)
    audits_after_first = [s for s in db.statements if "INSERT INTO pellier.tool_audit" in s]
    second = await ge.execute_confirmed_review(db, approved_review(), operator_sub=OPERATOR_SUBJECT)

    assert first.idempotency_key == second.idempotency_key
    assert len(db.credits) == 1, "the retry issued a second credit"
    assert first.result["idempotent_replay"] is False
    assert second.result["idempotent_replay"] is True
    assert second.aurora == ge.AURORA_PERMITTED and "replayed" in second.notes["aurora"]
    audits = [s for s in db.statements if "INSERT INTO pellier.tool_audit" in s]
    assert len(audits_after_first) == 1, "the executed credit must leave exactly one audit row"
    assert len(audits) == 1, "the idempotent replay must not write a second audit row"
    assert db.audit_rows[0]["args"]["idempotency_key"] == first.idempotency_key

    assert db.audit_rows[0]["caller"] == OPERATOR_SUBJECT
    assert "tool_audit row" in first.notes["audit"] and "replay" in second.notes["audit"]


@pytest.mark.asyncio
async def test_the_in_process_credit_runs_as_the_credit_writer() -> None:
    """Both rails hold the same boundary: the credit statement goes through the writer session.

    ``DatabaseService.fetch_all_as_credit_writer`` sets ``pellier_credit_writer``
    for its transaction; ``test_operator_credit_postgres`` proves on a real
    cluster that the role can write only through ``give_store_credit``.
    """
    db = _IdempotentDb()
    await ge.execute_confirmed_review(db, approved_review(), operator_sub=OPERATOR_SUBJECT)

    assert [s for s in db.writer_statements if "give_store_credit" in s], db.writer_statements
    assert all("give_store_credit" in s for s in db.writer_statements)


@pytest.mark.asyncio
async def test_a_credit_nobody_approved_is_refused_in_process_and_still_audited() -> None:
    """The database's approval check binds this rail too: no write, one attempt row."""
    db = _IdempotentDb()
    db.approved = []
    outcome = await ge.execute_confirmed_review(db, approved_review(), operator_sub=OPERATOR_SUBJECT)
    assert outcome.result["status"] == "approval_required"
    assert outcome.aurora == ge.AURORA_DENIED
    # The tool was entered and refused, and this rail left the attempt row, as
    # the Lambda does on the Gateway rail: the same artifact on both axes.
    assert outcome.evidence == ge.EVIDENCE_ATTEMPT_RECEIPT
    assert "give_store_credit refused" in outcome.notes["aurora"]
    assert len(db.credits) == 0
    assert len([s for s in db.statements if "INSERT INTO pellier.tool_audit" in s]) == 1


def test_the_functions_refusal_is_a_database_verdict() -> None:
    """The approval and order checks run inside pellier.give_store_credit."""
    refusal = {"status": "approval_mismatch", "denied_by": "approval_guard",
               "message": "The confirmed review approves different arguments."}
    aurora, note = ge.classify_aurora(refusal)
    assert aurora == ge.AURORA_DENIED
    assert "different arguments" in note and "Nothing changed" in note
    assert _evidence_for_one_attempt_row(refusal) == ge.EVIDENCE_ATTEMPT_RECEIPT


def test_a_guard_refusal_is_an_attempt_receipt_on_either_rail() -> None:
    """In process and at the Gateway the refusal is one axis.

    Both rails enter the tool and leave one attempt row for the refusal, so the
    evidence axis names that row whichever rail refused.
    """
    refusals = [(status, "approval_guard") for status in
                ("approval_required", "approval_mismatch", "approval_key_mismatch")]
    for status, guard in refusals + [("not_creditable", "order_guard")]:
        refusal = {"status": status, "denied_by": guard}
        assert ge.reconcile_outcome(ge.ATTEMPT_ALLOWED, _one_attempt_row(refusal)) == (
            ge.AURORA_DENIED, ge.EVIDENCE_ATTEMPT_RECEIPT)


@pytest.mark.asyncio
async def test_the_in_process_rail_refuses_the_approved_credit_under_a_fresh_key() -> None:
    """The in-process rail's entry point binds the key too, not only execute's derivation.

    ``execute_confirmed_review`` always derives the review's own key, so the
    fresh key is passed to the rail directly: ``give_store_credit`` refuses it
    and writes nothing.
    """
    db = _IdempotentDb()
    first = await ge.execute_confirmed_review(db, approved_review(), operator_sub=OPERATOR_SUBJECT)
    fresh = await ge._execute_in_process(
        db, tool="give_store_credit", args=CREDIT_ARGS,
        idempotency_key="operator-review:99:minted", operator_sub=OPERATOR_SUBJECT,
    )
    retry = await ge.execute_confirmed_review(db, approved_review(), operator_sub=OPERATOR_SUBJECT)

    assert first.result["idempotent_replay"] is False
    assert fresh["status"] == "approval_key_mismatch" and fresh["denied_by"] == "approval_guard"
    assert retry.result["idempotent_replay"] is True
    assert list(db.credits) == [first.idempotency_key], "one approval, one credit"


# ---------------------------------------------------------------------------
# The Gateway rail: the engine's declared mode decides what a returned call means
# ---------------------------------------------------------------------------


def test_a_returned_call_is_an_allow_only_under_enforce() -> None:
    policy, _note = ge.resolve_permissive_policy_state(ENFORCED)
    assert policy == ge.POLICY_ALLOW
    policy, note = ge.resolve_permissive_policy_state(ge.PolicyEngineState(gateway_mode="LOG_ONLY"))
    assert policy == ge.POLICY_EVALUATION_INCOMPLETE and "not a decision" in note
    policy, _note = ge.resolve_permissive_policy_state(None)
    assert policy == ge.POLICY_EVALUATION_INCOMPLETE


def test_the_engine_state_round_trips_the_control_plane_read() -> None:
    state = ge.PolicyEngineState.from_engine_read({
        "gateway_mode": "ENFORCE", "policies": {"p": ("forbid", "ACTIVE")},
        "matching": ["p"], "policy_ids": {"p": "id-1"}, "policy_engine_id": "engine-1",
    })
    assert state is not None and state.enforcement_is_on
    assert state.matching_forbids == ("p",) and state.policy_ids == {"p": "id-1"}
    assert ge.PolicyEngineState.from_engine_read(None) is None


@pytest.mark.asyncio
async def test_a_gateway_denial_is_a_deny_with_policy_proof_and_nothing_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _governed(monkeypatch)
    _gateway_returns(monkeypatch, ge.POLICY_DENY)
    outcome = await ge.execute_confirmed_review(
        FakeDb(), approved_review(), operator_sub=OPERATOR_SUBJECT, access_token="jwt",
        engine_state=ENFORCED,
    )
    assert outcome.rail == ge.RAIL_GATEWAY
    assert outcome.policy == ge.POLICY_DENY
    assert outcome.aurora == ge.AURORA_NOT_REACHED
    assert outcome.evidence == ge.EVIDENCE_POLICY_PROOF
    assert FakeCredit.calls == [], "a denied action never enters the tool"
    assert outcome.record["creditRows"] == 0 and outcome.record["auditRows"] == 0


@pytest.mark.asyncio
async def test_a_returned_gateway_call_under_enforce_is_an_allow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _governed(monkeypatch)
    db = FakeDb()
    calls = _gateway_returns(monkeypatch, ge.POLICY_ALLOW, lambda_db=db)
    outcome = await ge.execute_confirmed_review(
        db, approved_review(), operator_sub=OPERATOR_SUBJECT, access_token="jwt",
        engine_state=ENFORCED,
    )
    assert outcome.policy == ge.POLICY_ALLOW
    assert outcome.aurora == ge.AURORA_PERMITTED
    assert outcome.evidence == ge.EVIDENCE_RECEIPTED
    assert calls[0]["idempotency_key"] == outcome.idempotency_key
    assert calls[0]["args"] == CREDIT_ARGS, "the Gateway is called with the confirmed arguments and nothing else"


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", [ge.PolicyEngineState(gateway_mode="LOG_ONLY"), None])
async def test_a_non_enforcing_or_unreadable_engine_refuses_before_the_call(
    monkeypatch: pytest.MonkeyPatch, engine,
) -> None:
    _governed(monkeypatch)
    calls = _gateway_returns(monkeypatch, ge.POLICY_ALLOW)
    with pytest.raises(ge.GovernedRailUnavailable) as caught:
        await ge.execute_confirmed_review(
            FakeDb(), approved_review(), operator_sub=OPERATOR_SUBJECT, access_token="jwt",
            engine_state=engine,
        )
    assert "policy_engine_mode=ENFORCE" in caught.value.missing[0]
    assert calls == [] and FakeCredit.calls == []


@pytest.mark.asyncio
async def test_a_refused_execution_runs_nothing_and_names_what_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _governed(monkeypatch, gateway_url="")
    db = FakeDb()
    with pytest.raises(ge.GovernedRailUnavailable) as caught:
        await ge.execute_confirmed_review(db, approved_review(), operator_sub=OPERATOR_SUBJECT, access_token="jwt")
    assert caught.value.missing == ("AGENTCORE_GATEWAY_URL",)
    assert caught.value.as_detail()["error"] == "governed_rail_unavailable"
    assert FakeCredit.calls == []
    assert not any("give_store_credit" in s or "tool_audit" in s for s in db.statements)


def test_the_evidence_axis_names_the_artifact_that_exists() -> None:
    empty = {"readable": True, "creditRows": 0, "auditRows": 0, "appliedAuditRows": 0}
    paid = {"readable": True, "creditRows": 1, "auditRows": 1, "appliedAuditRows": 1}
    assert ge.reconcile_outcome(ge.ATTEMPT_DENIED, empty)[1] == ge.EVIDENCE_POLICY_PROOF
    assert _evidence_for_one_attempt_row({"status": "error", "sqlstate": "23514"}) == (
        ge.EVIDENCE_ATTEMPT_RECEIPT)
    assert ge.reconcile_outcome(ge.ATTEMPT_ALLOWED, paid)[1] == ge.EVIDENCE_RECEIPTED
    assert ge.reconcile_outcome(ge.ATTEMPT_REFUSED, empty)[1] == ge.EVIDENCE_NO_EXECUTION
    # A row whose envelope says nothing: the row exists, and why is unknown.
    assert ge.reconcile_outcome(ge.ATTEMPT_ALLOWED, _one_attempt_row({})) == (
        ge.AURORA_OUTCOME_UNKNOWN, ge.EVIDENCE_ATTEMPT_RECEIPT)


def _one_attempt_row(envelope: Dict[str, Any]) -> Dict[str, Any]:
    return {"readable": True, "creditRows": 0, "auditRows": 1, "appliedAuditRows": 0,
            "lastResult": dict(envelope)}


def _evidence_for_one_attempt_row(envelope: Dict[str, Any]) -> str:
    """The evidence axis for a key whose one row is this answered call's attempt."""
    return ge.reconcile_outcome(ge.ATTEMPT_ALLOWED, _one_attempt_row(envelope))[1]


class _EvidenceDb:
    """Answers the batched evidence statement with per-key rows and counts statements."""

    def __init__(self, credits: Optional[Dict[str, List[Dict[str, Any]]]] = None,
                 audits: Optional[Dict[str, List[Dict[str, Any]]]] = None,
                 fail: bool = False) -> None:
        self.credits = credits or {}
        self.audits = audits or {}
        self.fail = fail
        self.statements: List[tuple] = []

    async def fetch_all(self, query: str, *params: Any) -> List[Dict[str, Any]]:
        self.statements.append((query, params))
        if self.fail:
            raise RuntimeError("down")
        assert "give_store_credit" in query and "idempotency_key" in query
        assert "= ANY(" in query and "FROM pellier.store_credits" in query
        return [evidence_row(k, self.credits.get(k, []), self.audits.get(k, []))
                for k in params[0]]


_KEY = "operator-review:41:abc"
_APPLIED = {"audit_id": 4051, "caller": "nadia", "status": "success", "replay": "false",
            "result": {"status": "success", "credit_id": 12}}


@pytest.mark.asyncio
async def test_the_record_is_read_from_the_two_tables_that_hold_the_evidence() -> None:
    db = _EvidenceDb({_KEY: [{"credit_id": 12, "amount_cents": 10000}]}, {_KEY: [_APPLIED]})
    record = await ge.evidence_for_key(db, _KEY)
    assert record == {
        "idempotencyKey": _KEY, "creditRows": 1, "creditIds": [12],
        "amountCents": 10000, "auditRows": 1, "auditIds": [4051], "appliedAuditRows": 1,
        "appliedAuditIds": [4051], "auditCaller": "nadia",
        "lastResult": {"status": "success", "credit_id": 12}, "readable": True,
    }
    assert len(db.statements) == 1 and db.statements[0][1][0] == [_KEY]


@pytest.mark.asyncio
async def test_a_failed_attempt_is_counted_apart_from_the_row_that_applied_the_credit() -> None:
    failed = {"audit_id": 4050, "caller": "lambda-a", "status": None, "replay": None,
              "result": {"error": "x"}}
    applied = {**_APPLIED, "audit_id": 4051, "caller": "gateway"}
    db = _EvidenceDb({_KEY: [{"credit_id": 12, "amount_cents": 10000}]}, {_KEY: [failed, applied]})
    record = await ge.evidence_for_key(db, _KEY)
    assert (record["auditRows"], record["appliedAuditRows"], record["appliedAuditIds"]) == (2, 1, [4051])
    assert record["auditCaller"] == "gateway"


@pytest.mark.asyncio
async def test_a_replay_is_an_attempt_and_the_newest_row_supplies_the_last_result() -> None:
    replay = {"audit_id": 4052, "caller": "gateway", "status": "success", "replay": "true",
              "result": {"status": "success", "idempotent_replay": True}}
    db = _EvidenceDb({_KEY: [{"credit_id": 12, "amount_cents": 10000}]}, {_KEY: [_APPLIED, replay]})
    record = await ge.evidence_for_key(db, _KEY)
    assert (record["auditRows"], record["appliedAuditRows"], record["creditRows"]) == (2, 1, 1)
    assert record["lastResult"] == {"status": "success", "idempotent_replay": True}


@pytest.mark.asyncio
async def test_a_refused_attempt_has_no_applied_row_and_reports_the_first_caller() -> None:
    refused = {"audit_id": 4060, "caller": "gateway", "status": "error", "replay": None,
               "result": {"status": "error", "message": "no"}}
    record = await ge.evidence_for_key(_EvidenceDb(audits={_KEY: [refused]}), _KEY)
    assert (record["creditRows"], record["amountCents"], record["appliedAuditRows"]) == (0, None, 0)
    assert (record["auditRows"], record["auditCaller"]) == (1, "gateway")
    assert record["lastResult"] == {"status": "error", "message": "no"}


@pytest.mark.asyncio
async def test_a_credit_with_no_receipt_is_one_credit_and_no_audit_row() -> None:
    db = _EvidenceDb({_KEY: [{"credit_id": 12, "amount_cents": 10000}]})
    record = await ge.evidence_for_key(db, _KEY)
    assert (record["creditRows"], record["auditRows"], record["auditCaller"]) == (1, 0, None)
    assert record["lastResult"] == {} and record["readable"] is True


@pytest.mark.asyncio
async def test_a_key_with_no_rows_is_a_readable_zero() -> None:
    record = await ge.evidence_for_key(_EvidenceDb(), _KEY)
    assert record["readable"] is True
    assert (record["creditRows"], record["auditRows"], record["amountCents"]) == (0, 0, None)


@pytest.mark.asyncio
async def test_an_unreadable_evidence_table_never_reads_as_absence() -> None:
    record = await ge.evidence_for_key(_EvidenceDb(fail=True), _KEY)
    assert record["readable"] is False and record["creditRows"] == 0


@pytest.mark.asyncio
async def test_an_unreadable_batch_marks_every_key_unreadable() -> None:
    records = await ge.evidence_for_keys(_EvidenceDb(fail=True), ["k1", "k2"])
    assert {k: r["readable"] for k, r in records.items()} == {"k1": False, "k2": False}


@pytest.mark.asyncio
async def test_many_keys_cost_one_statement_and_each_gets_its_own_record() -> None:
    db = _EvidenceDb({"k1": [{"credit_id": 1, "amount_cents": 500}]},
                     {"k1": [{**_APPLIED, "audit_id": 9}], "k2": []})
    records = await ge.evidence_for_keys(db, ["k1", "k2", "k1", ""])
    assert len(db.statements) == 1
    assert set(records) == {"k1", "k2", ""}
    assert records["k1"]["creditIds"] == [1] and records["k1"]["appliedAuditIds"] == [9]
    assert records["k2"]["readable"] is True and records["k2"]["creditRows"] == 0
    assert records[""]["readable"] is False


@pytest.mark.asyncio
async def test_an_empty_key_is_unreadable_and_issues_no_statement() -> None:
    db = _EvidenceDb()
    assert (await ge.evidence_for_key(db, ""))["readable"] is False
    assert db.statements == []


# ---------------------------------------------------------------------------
# approvals.last_attempt: what the Gateway answered the desk, stored per attempt
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_each_attempt_stores_what_the_gateway_answered(monkeypatch: pytest.MonkeyPatch) -> None:
    """Allowed and denied are each stored with the key and the engine's attribution."""
    _governed(monkeypatch)
    engine = ge.PolicyEngineState(
        gateway_mode="ENFORCE", matching_forbids=("credit_limit_forbid",),
        policy_engine_id="engine-1", policy_digest="sha256:" + "d" * 64,
    )
    _gateway_returns(monkeypatch, ge.POLICY_ALLOW)
    db = FakeDb()
    await ge.execute_confirmed_review(db, approved_review(), operator_sub=OPERATOR_SUBJECT,
                                      access_token="jwt", engine_state=engine)
    _gateway_returns(monkeypatch, ge.POLICY_DENY)
    await ge.execute_confirmed_review(db, approved_review(), operator_sub=OPERATOR_SUBJECT,
                                      access_token="jwt", engine_state=engine)

    # Each call is stored as sent before it goes out, then as answered.
    sent, allowed, sent_again, denied = db.last_attempts
    key = ge.execution_idempotency_key(12, CREDIT_HASH)
    assert [a["outcome"] for a in (sent, sent_again)] == ["started", "started"]
    assert sent["policy"] == "PENDING"
    assert (allowed["outcome"], allowed["policy"], allowed["rail"]) == ("allowed", "ALLOW", "gateway-mcp")
    assert (denied["outcome"], denied["policy"]) == ("denied", "DENY")
    for attempt in (sent, allowed, sent_again, denied):
        assert attempt["idempotency_key"] == key and attempt["at"]
        assert attempt["engine_mode"] == "ENFORCE"
        assert attempt["matching_forbids"] == ["credit_limit_forbid"]
        assert attempt["policy_digest"] == "sha256:" + "d" * 64


@pytest.mark.asyncio
async def test_the_history_keeps_each_terminal_attempt_and_never_a_started_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A denial survives the allowed attempt after it, and a replay says it applied nothing."""
    _governed(monkeypatch)
    db = FakeDb()
    for policy in (ge.POLICY_DENY, ge.POLICY_ALLOW):
        _gateway_returns(monkeypatch, policy)
        await ge.execute_confirmed_review(db, approved_review(), operator_sub=OPERATOR_SUBJECT,
                                          access_token="jwt", engine_state=ENFORCED)
    assert [e["outcome"] for e in db.history] == ["denied", "allowed"]
    assert "started" not in [e["outcome"] for e in db.history]
    denied, allowed = db.history
    assert denied["replay"] is False and denied["credit_id"] is None
    assert allowed["replay"] is False
    # last_attempt keeps its own shape: the history's extra fields are not in it.
    assert "replay" not in db.last_attempts[-1] and "credit_id" not in db.last_attempts[-1]


def test_a_history_entry_takes_replay_and_credit_from_the_result_the_desk_holds() -> None:
    base = ge.last_attempt("allowed", idempotency_key="k", rail="gateway-mcp", policy="ALLOW",
                           engine_state=None)
    replayed = ge.attempt_history_entry(
        base, {"status": "success", "credit_id": 12, "idempotent_replay": True})
    assert (replayed["replay"], replayed["credit_id"]) == (True, 12)
    assert "replay" not in ge.attempt_history_entry(base)


@pytest.mark.parametrize("named, kept", [
    (12, 12), ("12", 12), (None, None), (True, None), (0, None), ("0", None),
    ("²", None), ("12a", None), (-3, None), (12.0, None), ("9" * 5000, None),
    (2**53 - 1, 2**53 - 1), (2**53, None), (str(2**60), None),
])
def test_a_history_entry_keeps_only_a_real_credit_number(named: Any, kept: Any) -> None:
    """A malformed credit id is dropped, never raised: a raise would lose the whole record."""
    base = ge.last_attempt("allowed", idempotency_key="k", rail="gateway-mcp", policy="ALLOW",
                           engine_state=None)
    assert ge.attempt_history_entry(base, {"credit_id": named})["credit_id"] == kept
    stored = {"outcome": "allowed", "at": "t1", "credit_id": named}
    assert ge.attempts_payload([stored])[0]["creditId"] == kept


def test_the_attempts_payload_is_oldest_first_and_ignores_what_is_not_an_attempt() -> None:
    gateway = {"rail": "gateway-mcp"}
    stored = [
        {**gateway, "outcome": "denied", "policy": "DENY", "at": "t1", "replay": False,
         "credit_id": None},
        {**gateway, "outcome": "allowed", "policy": "ALLOW", "at": "t2", "replay": True,
         "credit_id": 12},
        {"nonsense": True},
    ]
    payload = ge.attempts_payload(stored)
    assert [(a["outcome"], a["replay"], a["creditId"]) for a in payload] == [
        ("denied", False, None), ("allowed", True, 12)]
    assert payload[0]["label"] == "The Gateway answered: denied"
    assert ge.attempts_payload(None) == [] and ge.attempts_payload("[]") == []


@pytest.mark.asyncio
async def test_a_refused_or_failed_attempt_is_stored_too(monkeypatch: pytest.MonkeyPatch) -> None:
    """A reload must tell a refusal and a lost call apart from a denial."""
    _governed(monkeypatch, gateway_url="")
    db = FakeDb()
    with pytest.raises(ge.GovernedRailUnavailable):
        await ge.execute_confirmed_review(db, approved_review(), operator_sub=OPERATOR_SUBJECT,
                                          access_token="jwt", engine_state=ENFORCED)
    assert db.last_attempts[-1]["outcome"] == "refused"
    assert db.last_attempts[-1]["detail"].startswith("missing AGENTCORE_GATEWAY_URL")
    assert [e["outcome"] for e in db.history] == ["refused"]

    _governed(monkeypatch)

    async def lost(**_kwargs: Any):
        raise ge.ExecutionError("gateway_unavailable:ConnectError", 502)

    monkeypatch.setattr(ge, "_execute_through_gateway", lost)
    with pytest.raises(ge.ExecutionError):
        await ge.execute_confirmed_review(db, approved_review(), operator_sub=OPERATOR_SUBJECT,
                                          access_token="jwt", engine_state=ENFORCED)
    failed = db.last_attempts[-1]
    assert (failed["outcome"], failed["policy"]) == ("failed", "EVALUATION_INCOMPLETE")
    assert failed["detail"] == "gateway_unavailable:ConnectError"


@pytest.mark.asyncio
async def test_an_in_process_attempt_is_stored_with_no_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    db = FakeDb()
    await ge.execute_confirmed_review(db, approved_review(), operator_sub=OPERATOR_SUBJECT,
                                      engine_state=ENFORCED)
    sent, attempt = db.last_attempts
    assert (sent["outcome"], sent["rail"]) == ("started", "in-process")
    assert (attempt["outcome"], attempt["rail"], attempt["policy"]) == (
        "allowed", "in-process", "NOT_EVALUATED")
    assert attempt["engine_mode"] is None and attempt["policy_digest"] is None


@pytest.mark.asyncio
async def test_a_store_failure_never_hides_the_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """The stored answer is a record, not a gate: the attempt still returns."""
    class _NoStore(FakeDb):
        async def fetch_all(self, query: str, *params: Any) -> List[Dict[str, Any]]:
            if "SET last_attempt" in query:
                raise RuntimeError("down")
            return await super().fetch_all(query, *params)

    outcome = await ge.execute_confirmed_review(_NoStore(), approved_review(),
                                                operator_sub=OPERATOR_SUBJECT)
    assert outcome.result["status"] == "success"


def _executed_row(last_attempt: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    return {**approved_review(), "execution_turn_id": "turn-" + "e" * 32,
            "last_attempt": last_attempt}


def test_a_reload_reads_policy_from_the_stored_answer_never_from_the_audit_caller() -> None:
    """A gateway audit row is execution evidence, not an ALLOW."""
    from routes import operator as OP

    gateway_row = {"readable": True, "auditRows": 1, "auditIds": [7], "auditCaller": "gateway",
                   "appliedAuditRows": 1, "appliedAuditIds": [7],
                   "creditRows": 1, "creditIds": [3], "amountCents": 2500}
    unstored = OP._review_payload(_executed_row(None), gateway_row)
    assert unstored["assurance"]["policy"] == "NOT_RECORDED"
    assert unstored["assurance"]["evidence"] == "RECEIPTED"
    assert "No answer from the Gateway is stored" in unstored["execution"]["notes"]["policy"]
    assert unstored["execution"]["lastAttempt"] is None

    attempt = ge.last_attempt("allowed", idempotency_key="k", rail="gateway-mcp",
                              policy="EVALUATION_INCOMPLETE",
                              engine_state=ge.PolicyEngineState(gateway_mode="LOG_ONLY"))
    observed = OP._review_payload(_executed_row(attempt), gateway_row)
    assert observed["assurance"]["policy"] == "EVALUATION_INCOMPLETE"
    assert "LOG_ONLY, so that is not a decision" in observed["execution"]["notes"]["policy"]
    assert observed["execution"]["lastAttempt"]["engineMode"] == "LOG_ONLY"


def test_a_reload_returns_the_attempt_history_in_order_beside_the_last_attempt() -> None:
    from routes import operator as OP

    denied = ge.last_attempt("denied", idempotency_key="k", rail="gateway-mcp", policy="DENY",
                             engine_state=ENFORCED, detail="not allowed")
    allowed = ge.last_attempt("allowed", idempotency_key="k", rail="gateway-mcp", policy="ALLOW",
                              engine_state=ENFORCED)
    row = {**_executed_row(allowed),
           "attempts": json.dumps([
               ge.attempt_history_entry(denied, {"status": "denied"}),
               ge.attempt_history_entry(allowed, {"status": "success", "credit_id": 12}),
           ])}
    record = {"readable": True, "auditRows": 1, "auditIds": [7], "auditCaller": "gateway",
              "appliedAuditRows": 1, "appliedAuditIds": [7],
              "creditRows": 1, "creditIds": [12], "amountCents": 2500}
    execution = OP._review_payload(row, record)["execution"]
    assert [a["outcome"] for a in execution["attempts"]] == ["denied", "allowed"]
    assert execution["attempts"][1]["creditId"] == 12
    assert execution["lastAttempt"]["outcome"] == "allowed"
    assert OP._review_payload(_executed_row(allowed), record)["execution"]["attempts"] == []


def test_a_reloaded_denial_reads_deny_and_the_tables_say_nothing_ran() -> None:
    """The stored DENY is the artifact, as on Execute: POLICY_PROOF on both."""
    from routes import operator as OP

    empty = {"readable": True, "auditRows": 0, "auditIds": [], "auditCaller": None,
             "creditRows": 0, "creditIds": [], "amountCents": None}
    attempt = ge.last_attempt("denied", idempotency_key="k", rail="gateway-mcp", policy="DENY",
                              engine_state=ENFORCED, detail="not allowed due to policy")
    payload = OP._review_payload(_executed_row(attempt), empty)
    assert payload["assurance"] == {"human": "CONFIRMED", "policy": "DENY",
                                    "aurora": "NOT_REACHED", "evidence": "POLICY_PROOF"}
    assert payload["execution"]["notes"]["policy"].startswith("The Gateway answered: denied")
    assert payload["execution"]["lastAttempt"]["label"] == "The Gateway answered: denied"


# The label names who answered. Only an allowed or denied call on the Gateway
# rail is an answer from the Gateway; the desk's own refusal, a call that never
# completed and an in-process run each say so.


def _attempt(outcome: str, rail: str, **extra: Any) -> Dict[str, Any]:
    policy = {"allowed": "ALLOW", "denied": "DENY"}.get(outcome, "NOT_EVALUATED")
    if rail == "in-process":
        policy = "NOT_EVALUATED"
    return ge.last_attempt(outcome, idempotency_key="k", rail=rail, policy=policy,
                           engine_state=ENFORCED if rail == "gateway-mcp" else None, **extra)


def test_a_gateway_allow_or_deny_is_labelled_as_the_gateway_answer() -> None:
    allowed = _attempt("allowed", "gateway-mcp")
    denied = _attempt("denied", "gateway-mcp", detail="not allowed due to policy")
    assert ge.attempt_label(allowed) == "The Gateway answered: allowed"
    assert ge.attempt_label(denied) == "The Gateway answered: denied"
    assert ge.attempt_note(allowed).startswith("The Gateway answered: allowed, ")
    assert "just before the call" in ge.attempt_note(allowed)


def test_a_desk_refusal_is_labelled_as_the_desk_never_as_the_gateway() -> None:
    refused = _attempt("refused", "refused", detail="missing AGENTCORE_GATEWAY_URL")
    assert ge.attempt_label(refused) == "Refused by the desk: missing AGENTCORE_GATEWAY_URL"
    note = ge.attempt_note(refused)
    assert note.startswith("Refused by the desk: missing AGENTCORE_GATEWAY_URL, ")
    assert "Gateway answered" not in note


def test_a_failed_call_is_labelled_as_a_failure_with_its_reason() -> None:
    failed = _attempt("failed", "gateway-mcp", detail="gateway_unavailable:ConnectError")
    assert ge.attempt_label(failed) == "The call failed: gateway_unavailable:ConnectError"
    assert "Gateway answered" not in ge.attempt_note(failed)
    lost_locally = _attempt("failed", "in-process", detail="RuntimeError")
    assert ge.attempt_label(lost_locally) == "The call failed: RuntimeError"


def test_an_in_process_run_is_labelled_as_in_process() -> None:
    ran = _attempt("allowed", "in-process")
    assert ge.attempt_label(ran) == "Ran in process"
    note = ge.attempt_note(ran)
    assert note.startswith("Ran in process, ") and "No policy engine was asked" in note
    assert "ENFORCE" not in note and "attachment" not in note
    assert ge.attempt_payload(ran)["label"] == "Ran in process"


def test_the_policy_digest_names_the_authored_policy_set() -> None:
    from services.managed_policy import policy_digest

    one = policy_digest({"b": "forbid(principal, action, resource);", "a": "permit(...);"})
    assert one == policy_digest({"a": "permit(...);", "b": "forbid(principal, action, resource);"})
    assert one != policy_digest({"a": "permit(...);"})
    assert one.startswith("sha256:") and len(one) == len("sha256:") + 64
    state = ge.PolicyEngineState.from_engine_read({"gateway_mode": "ENFORCE", "policy_digest": one})
    assert state is not None and state.policy_digest == one


# ---------------------------------------------------------------------------
# A Cedar denial returned as an isError result, the shape AgentCore documents
# ---------------------------------------------------------------------------


class _Text:
    def __init__(self, text: str) -> None:
        self.text = text


class _Result:
    def __init__(self, text: str, *, is_error: bool) -> None:
        self.content = [_Text(text)]
        self.isError = is_error


_GATEWAY_DENIAL = ("Tool call not allowed due to policy enforcement [Policy evaluation "
                   "denied due to credit_limit-abc]")


def test_a_denial_returned_as_an_error_result_is_a_deny_not_an_allow() -> None:
    state, envelope, note = ge.classify_gateway_result(_Result(_GATEWAY_DENIAL, is_error=True))
    assert state == ge.POLICY_DENY
    assert envelope["status"] == "policy_denied"
    assert "credit_limit" in envelope["gateway_message"]
    assert "never entered" in note


def test_a_tool_error_result_stays_an_allow_with_its_envelope() -> None:
    body = json.dumps({"status": "error", "message": "amount over the safety ceiling"})
    state, envelope, _note = ge.classify_gateway_result(_Result(body, is_error=True))
    assert state == ge.POLICY_ALLOW
    assert envelope["message"] == "amount over the safety ceiling"


def test_the_denial_text_in_a_successful_result_is_not_a_deny() -> None:
    body = json.dumps({"status": "success", "note": _GATEWAY_DENIAL})
    state, envelope, _note = ge.classify_gateway_result(_Result(body, is_error=False))
    assert state == ge.POLICY_ALLOW
    assert envelope["status"] == "success"


class _FakeControlPlaneWithoutMode(_FakeControlPlane):
    """A control plane read through a botocore that drops ``enforcementMode``."""

    def get_policy(self, *, policyEngineId: str, policyId: str) -> Dict[str, Any]:  # noqa: N803
        detail = super().get_policy(policyEngineId=policyEngineId, policyId=policyId)
        detail.pop("enforcementMode")
        return detail


@pytest.mark.asyncio
async def test_a_policy_read_without_a_mode_is_an_unreadable_control_plane(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """botocore older than 1.43.51 drops ``enforcementMode`` (scripts/deploy/sdk_preflight.py).

    That must read as a control plane the process cannot see, not as every policy
    switched off: the desk then says the state could not be read, instead of
    naming the first policy as not ACTIVE and refusing every credit.
    """
    from services import managed_policy as mp

    _governed(monkeypatch)
    from config import settings

    monkeypatch.setattr(settings, "AGENTCORE_GATEWAY_ARN", "arn:aws:x:y:z:gateway/gw-1",
                        raising=False)
    import boto3

    monkeypatch.setattr(
        boto3, "client", lambda *_a, **_k: _FakeControlPlaneWithoutMode("ENFORCE")
    )

    with pytest.raises(mp.ControlPlaneUnavailable, match="enforcementMode"):
        await mp.engine_state_for_action("pellier-store-tools___give_store_credit")
    verdict, reason = ge.resolve_permissive_policy_state(None)
    assert verdict == ge.POLICY_EVALUATION_INCOMPLETE
    assert "could not be read" in reason


# ---------------------------------------------------------------------------
# One reconciliation for Execute and every reload
# ---------------------------------------------------------------------------


def _reloaded(db: FakeDb, record: Dict[str, Any]) -> Dict[str, str]:
    from routes import operator as OP

    return OP._review_payload(_executed_row(db.stored_attempt), record)["assurance"]


_SUCCESS = {"status": "success", "credit_id": 3, "idempotent_replay": False}


@pytest.mark.asyncio
@pytest.mark.parametrize(("policy", "envelope", "tables", "axes"), [
    # A delayed commit: the Gateway answered, and no row for the key has landed yet.
    (ge.POLICY_ALLOW, _SUCCESS, {}, (ge.AURORA_OUTCOME_UNKNOWN, ge.EVIDENCE_PENDING)),
    # Unreadable rows are never a zero.
    (ge.POLICY_ALLOW, _SUCCESS, {"unreadable": True},
     (ge.AURORA_OUTCOME_UNKNOWN, ge.EVIDENCE_PENDING)),
    (ge.POLICY_DENY, None, {"unreadable": True}, (ge.AURORA_OUTCOME_UNKNOWN, ge.EVIDENCE_PENDING)),
    # A true denial: the tool was never entered and the key left nothing.
    (ge.POLICY_DENY, None, {}, (ge.AURORA_NOT_REACHED, ge.EVIDENCE_POLICY_PROOF)),
    # A successful replay: the first call's credit and applied row, plus the replay's row.
    (ge.POLICY_ALLOW, {**_SUCCESS, "idempotent_replay": True},
     {"credits": 1, "audits": [_audit(7, _SUCCESS),
                               _audit(8, {**_SUCCESS, "idempotent_replay": True})]},
     (ge.AURORA_PERMITTED, ge.EVIDENCE_RECEIPTED)),
    # The credit committed and its receipt did not.
    (ge.POLICY_ALLOW, _SUCCESS, {"credits": 1}, (ge.AURORA_PERMITTED, ge.EVIDENCE_RECEIPT_MISSING)),
    # Refused inside the tool: the attempt row says why.
    (ge.POLICY_ALLOW, {"status": "approval_key_mismatch", "denied_by": "approval_guard"},
     {"audits": [_audit(9, {"status": "approval_key_mismatch",
                            "denied_by": "approval_guard"})]},
     (ge.AURORA_DENIED, ge.EVIDENCE_ATTEMPT_RECEIPT)),
])
async def test_execute_and_a_reload_label_the_same_tables_the_same_way(
    monkeypatch: pytest.MonkeyPatch, policy: str, envelope: Optional[Dict[str, Any]],
    tables: Dict[str, Any], axes: tuple,
) -> None:
    _governed(monkeypatch)
    _gateway_returns(monkeypatch, policy, envelope)
    db = FakeDb(**tables)
    outcome = await ge.execute_confirmed_review(
        db, approved_review(), operator_sub=OPERATOR_SUBJECT, access_token="jwt",
        engine_state=ENFORCED,
    )
    reloaded = _reloaded(db, outcome.record)
    assert (outcome.aurora, outcome.evidence) == axes
    assert (reloaded["policy"], reloaded["aurora"], reloaded["evidence"]) == (
        outcome.policy, outcome.aurora, outcome.evidence)


@pytest.mark.asyncio
async def test_a_reload_while_execute_again_is_in_flight_reads_unknown_not_the_old_denial(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lab 4's second Execute: until it answers, the earlier DENY no longer describes the key."""
    _governed(monkeypatch)
    denied = ge.last_attempt(ge.ATTEMPT_DENIED, idempotency_key="k", rail=ge.RAIL_GATEWAY,
                             policy=ge.POLICY_DENY, engine_state=ENFORCED)
    db = FakeDb(last_attempt=denied)
    during: Dict[str, Any] = {}

    async def slow_gateway(**kwargs: Any):
        record = await ge.evidence_for_key(db, kwargs["idempotency_key"])
        during.update(_reloaded(db, record), label=ge.attempt_label(db.stored_attempt))
        return (ge.POLICY_ALLOW, dict(_SUCCESS), "AgentCore Policy permitted the action.")

    monkeypatch.setattr(ge, "_execute_through_gateway", slow_gateway)
    await ge.execute_confirmed_review(
        db, approved_review(), operator_sub=OPERATOR_SUBJECT, access_token="jwt",
        engine_state=ENFORCED,
    )
    assert (during["policy"], during["aurora"], during["evidence"]) == (
        "PENDING", ge.AURORA_OUTCOME_UNKNOWN, ge.EVIDENCE_PENDING)
    assert during["label"] == "Sent, no answer stored yet"
    assert db.stored_attempt["outcome"] == ge.ATTEMPT_ALLOWED


@pytest.mark.parametrize("attempt", [None, "started", "failed", "allowed", "unrecognized"])
def test_an_empty_key_is_proof_of_nothing_only_after_an_authoritative_refusal(
    attempt: Optional[str],
) -> None:
    empty = {"readable": True, "creditRows": 0, "auditRows": 0, "appliedAuditRows": 0}
    assert ge.reconcile_outcome(attempt, empty) == (
        ge.AURORA_OUTCOME_UNKNOWN, ge.EVIDENCE_PENDING)
    assert ge.reconcile_outcome(ge.ATTEMPT_DENIED, empty) == (
        ge.AURORA_NOT_REACHED, ge.EVIDENCE_POLICY_PROOF)
    assert ge.reconcile_outcome(ge.ATTEMPT_REFUSED, empty) == (
        ge.AURORA_NOT_REACHED, ge.EVIDENCE_NO_EXECUTION)
