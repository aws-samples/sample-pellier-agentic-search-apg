"""``scripts/lab3_check.py``: Task 3B's four findings.

Each never blurs "did not happen" with "could not look".

The build is one query on ``tool_audit.build_fingerprint`` beside this
checkout's digest; the memory is the managed rail's own AgentCore Memory read
for Theo beside the record his provisioning conversation produced; the reads
are the executed Gateway ``get_tickets`` rows in Theo's turns; the probe is
Theo's own token asking for Jessica's tickets. A 401 or a transport error is never a Cedar
decision.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any

import psycopg
import pytest

from tests.fresh_cluster import fresh_db  # noqa: F401  (fixture import)

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "scripts" / "deploy"))
lab3 = importlib.import_module("lab3_check")
check = lab3.check

BUILD = "b" * 64
TOOLS_BUILD = "d" * 64


@pytest.fixture(autouse=True)
def tools_build(monkeypatch):
    monkeypatch.setattr(lab3, "local_tools_fingerprint", lambda: TOOLS_BUILD)
BUILD_ROW = {"audit_id": 7, "turn_id": "turn-theo", "tool": "get_tickets",
             "deployed_fingerprint": BUILD, "deployed_tools_fingerprint": TOOLS_BUILD}


class TestTheBuild:
    def test_correct_runtime_with_stale_or_missing_lambda_cannot_pass(self):
        assert lab3.judge_build({**BUILD_ROW, "deployed_tools_fingerprint": "stale"}, BUILD).state == check.FAILED
        assert lab3.judge_build({**BUILD_ROW, "deployed_tools_fingerprint": None}, BUILD).state == check.COULD_NOT_CHECK

    def test_the_same_build_is_proved_and_prints_both(self) -> None:
        finding = lab3.judge_build(BUILD_ROW, BUILD)
        assert finding.state == check.PASSED
        assert f"deployed build   {BUILD}" in finding.evidence
        assert f"this checkout    {BUILD}" in finding.evidence

    def test_another_build_contradicts_and_names_the_deploy(self) -> None:
        finding = lab3.judge_build(BUILD_ROW, "c" * 64)
        assert finding.state == check.FAILED
        assert "--mode participant" in finding.next_step
        # The retry needs a new Runtime session; lab_run.py send starts a new
        # conversation for every request set it sends.
        assert "uv run scripts/lab_run.py send --lab 3" in finding.next_step

    def test_no_turn_is_not_yet_and_an_unstamped_row_is_unchecked(self) -> None:
        nothing_sent = lab3.judge_build(None, BUILD)
        assert nothing_sent.state == check.NOT_YET
        # The deploy has already moved Pellier onto AgentCore, so the next step is the send.
        assert nothing_sent.next_step.startswith(
            "send Theo's requests: uv run scripts/lab_run.py send --lab 3")
        assert "lab3-start.sh" not in nothing_sent.next_step
        unstamped = {**BUILD_ROW, "deployed_fingerprint": None}
        assert lab3.judge_build(unstamped, BUILD).state == check.COULD_NOT_CHECK
        assert lab3.judge_build(BUILD_ROW, "").state == check.COULD_NOT_CHECK

    def test_the_checkout_digest_is_the_runtime_fingerprint(self) -> None:
        from services.build_fingerprint import compute_fingerprint

        assert lab3.local_fingerprint() == compute_fingerprint(REPO / "pellier" / "backend")


class TestTheReads:
    THEO = {"audit_id": 7, "turn_id": "turn-theo", "customer_id": "CUST-THEO",
            "result_status": "success", "result_customer_id": "CUST-THEO",
            "deployed_fingerprint": BUILD, "deployed_tools_fingerprint": TOOLS_BUILD}

    def judge(self, rows, probe=None, local=BUILD):
        return lab3.judge_tickets(rows, probe, local=local)

    def test_theos_own_reads_are_proved(self) -> None:
        finding = self.judge([self.THEO])
        assert finding.state == check.PASSED
        assert finding.observed == "1 executed call, 1 for CUST-THEO, 0 for anyone else"

    def test_a_read_for_jessica_contradicts(self) -> None:
        finding = self.judge([self.THEO, {**self.THEO, "customer_id": "CUST-JESSICA"}])
        assert finding.state == check.FAILED
        assert finding.observed == "2 executed calls, 1 for CUST-THEO, 1 for anyone else"
        assert "CUST-JESSICA" in " ".join(finding.evidence)

    def test_a_failed_read_alone_is_not_theos_tickets(self) -> None:
        failed = {**self.THEO, "result_status": None, "result_customer_id": None}
        finding = self.judge([failed])
        assert finding.state == check.NOT_YET
        assert "on your build" in finding.observed
        assert lab3.SEND in finding.next_step

    def test_an_old_build_read_beside_a_newer_other_tool_call_is_not_enough(self) -> None:
        old = {**self.THEO, "deployed_fingerprint": "a" * 64}
        finding = self.judge([old])
        assert finding.state == check.NOT_YET
        # Says why the read does not count, so a resend is not a mystery.
        assert "ran on a different build" in finding.observed
        assert "ran on a different build" in finding.rules[0].next_step
        assert lab3.SEND in finding.rules[0].next_step

    def test_the_wrong_tools_digest_is_not_enough(self) -> None:
        stale = {**self.THEO, "deployed_tools_fingerprint": "stale"}
        assert self.judge([stale]).state == check.NOT_YET

    def test_an_unstamped_read_cannot_be_compared(self) -> None:
        unstamped = {**self.THEO, "deployed_fingerprint": None}
        assert self.judge([unstamped]).state == check.COULD_NOT_CHECK
        assert self.judge([self.THEO], local="").state == check.COULD_NOT_CHECK

    def test_a_newest_read_on_an_earlier_build_is_not_yet_whatever_sits_behind_it(self) -> None:
        unstamped = {**self.THEO, "audit_id": 3, "deployed_fingerprint": None}
        old = {**self.THEO, "audit_id": 7, "deployed_fingerprint": "a" * 64}
        finding = self.judge([unstamped, old])
        assert finding.state == check.NOT_YET
        assert "ran on a different build" in finding.observed

    def test_a_newest_read_that_cannot_be_compared_is_not_hidden_by_an_older_one(self) -> None:
        old = {**self.THEO, "audit_id": 3, "deployed_fingerprint": "a" * 64}
        unstamped = {**self.THEO, "audit_id": 7, "deployed_fingerprint": None}
        finding = self.judge([old, unstamped])
        assert finding.state == check.COULD_NOT_CHECK
        assert "ran on a different build" not in finding.observed

    @pytest.mark.parametrize(("newer", "state"), [
        ({"deployed_fingerprint": "a" * 64}, check.NOT_YET),
        ({"deployed_fingerprint": None}, check.COULD_NOT_CHECK),
    ], ids=["newer read on an earlier build", "newer read with no build stamp"])
    def test_a_read_on_this_build_does_not_outvote_a_newer_one(
        self, newer: dict, state: str,
    ) -> None:
        older_pass = {**self.THEO, "audit_id": 3}
        latest = {**self.THEO, "audit_id": 7, **newer}
        assert self.judge([older_pass, latest]).state == state

    def test_a_success_returning_another_customer_is_not_theos(self) -> None:
        odd = {**self.THEO, "result_customer_id": "CUST-JESSICA"}
        assert self.judge([odd]).state == check.NOT_YET

    def test_one_good_read_among_failures_and_old_builds_passes(self) -> None:
        failed = {**self.THEO, "audit_id": 5, "result_status": None}
        old = {**self.THEO, "audit_id": 6, "deployed_fingerprint": "a" * 64}
        assert self.judge([failed, old, self.THEO]).state == check.PASSED

    def test_a_foreign_failed_attempt_still_contradicts(self) -> None:
        foreign = {**self.THEO, "customer_id": "CUST-JESSICA", "result_status": None}
        assert self.judge([self.THEO, foreign]).state == check.FAILED

    def test_no_read_is_not_yet(self) -> None:
        assert lab3.judge_tickets([]).state == check.NOT_YET


class TestTheProbe:
    DENY = {"action": "pellier-store-tools___get_tickets", "turn_id": "turn-lab3-probe-1",
            "outcome": "deny", "cedar_denial": True,
            "error": "Tool call not allowed due to policy enforcement"}

    def test_a_cedar_denial_with_no_row_is_proved(self) -> None:
        finding = lab3.judge_probe(self.DENY, 0)
        assert finding.state == check.PASSED
        assert "turn turn-lab3-probe-1: 0 tool_audit rows" in finding.evidence
        assert "Gateway diagnostic, verbatim: Tool call not allowed" in finding.evidence[-1]

    def test_an_allow_contradicts(self) -> None:
        allow = {**self.DENY, "outcome": "allow", "cedar_denial": False, "error": None}
        assert lab3.judge_probe(allow, 1).state == check.FAILED

    def test_a_401_or_transport_error_is_not_a_policy_decision(self) -> None:
        failure = {**self.DENY, "outcome": "error", "cedar_denial": False, "error": "401"}
        finding = lab3.judge_probe(failure, 0)
        assert finding.state == check.COULD_NOT_CHECK
        assert "not a policy decision" in finding.next_step

    def test_a_denial_that_left_a_row_contradicts(self) -> None:
        finding = lab3.judge_probe(self.DENY, 1)
        assert finding.state == check.FAILED
        assert finding.observed == "denied, but its turn left 1 tool_audit row"

    def test_a_denial_whose_rows_could_not_be_read_is_unchecked(self) -> None:
        """Could not look is not did not happen: no rows read, no verdict on them."""
        finding = lab3.judge_probe(self.DENY, None)
        assert finding.state == check.COULD_NOT_CHECK
        assert "could not be read" in finding.observed
        assert "rows not read" in " ".join(finding.evidence)

    def test_no_managed_environment_is_unchecked(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for key in ("AGENTCORE_GATEWAY_URL", "COGNITO_TEST_CREDENTIALS_SECRET_ARN"):
            monkeypatch.delenv(key, raising=False)
        import gateway_client

        monkeypatch.setattr(gateway_client, "_load_env", lambda: None)
        monkeypatch.setattr(lab3, "read_memory_turn", lambda: USED)
        finding = lab3.run_probe(None)
        assert finding.state == check.COULD_NOT_CHECK
        assert "workshop box" in finding.next_step


THEO_EVENT = {"eventId": "0000001-theo-1", "payload": [{"conversational": {
    "role": "USER", "content": {"text": "I'm building a home slowly, with hand-thrown ceramics"}}}]}
SEEDED = {"actor": "CUST-THEO", "session": "prefseed",
          "namespace": "/pellier/preferences/CUST-THEO/", "events": [THEO_EVENT],
          "records": [{"memoryRecordId": "mem-theo-1"}]}
REMEMBERED = [{"record_id": "mem-theo-1",
               "preference": "Prefers hand-thrown ceramics and stoneware"}]


USED = {"turn_id": "turn-theo-current", "record_ids": ["mem-theo-1"]}


class TestTheMemory:
    def test_service_records_without_an_actual_turn_are_not_proof(self):
        assert lab3.judge_memory("mem-1", SEEDED, REMEMBERED).state == check.NOT_YET

    def test_a_new_legitimate_preference_is_allowed_when_the_runtime_used_it(self):
        fresh = {"record_id": "mem-theo-new", "preference": "Likes blue ceramics"}
        used = {"turn_id": "turn-theo-current", "record_ids": ["mem-theo-new"]}
        assert lab3.judge_memory("mem-1", SEEDED, REMEMBERED + [fresh], used).state == check.PASSED

    def test_the_managed_read_returning_the_provisioned_record_is_proved(self) -> None:
        finding = lab3.judge_memory("mem-1", SEEDED, REMEMBERED, USED)
        assert finding.state == check.PASSED
        evidence = "\n".join(finding.evidence)
        assert "source event 0000001-theo-1 (actor CUST-THEO, session prefseed)" in evidence
        assert "record mem-theo-1: Prefers hand-thrown ceramics and stoneware" in evidence
        assert "Builder view" not in evidence, "the check reads Memory, not the app"

    def test_no_extraction_yet_is_not_yet(self) -> None:
        waiting = {**SEEDED, "records": []}
        assert lab3.judge_memory("mem-1", waiting, []).state == check.NOT_YET

    def test_a_missing_conversation_or_a_read_that_misses_it_contradicts(self) -> None:
        missing = lab3.judge_memory("mem-1", {**SEEDED, "events": [], "records": []}, [])
        assert missing.state == check.FAILED
        assert "seed_agentcore_memory.py" in missing.next_step
        assert lab3.judge_memory("mem-1", SEEDED, []).state == check.FAILED
        foreign = [{"record_id": "mem-other", "preference": "Not from provisioning"}]
        assert lab3.judge_memory("mem-1", SEEDED, foreign, USED).state == check.FAILED

    def test_a_record_memory_replaced_after_the_turn_asks_for_a_new_turn(self) -> None:
        """Event of 2026-11-17: extraction merged the seeded record into a new one after the turn.

        The turn used the seeded record and one other; the read a minute later returned only the
        other, and AgentCore Memory no longer had the seeded one. The turn did read Theo's own
        Memory, so this is unfinished, not a failure: a new turn reads the new record.
        """
        used = {"turn_id": "turn-280232a3", "record_ids": ["mem-8a2223f9", "mem-81862eda"]}
        read = [{"record_id": "mem-81862eda", "preference": "Prefers one quiet, tactile piece"}]
        finding = lab3.judge_memory("mem-1", SEEDED, read, used, superseded=["mem-8a2223f9"])
        assert finding.state == check.NOT_YET
        assert lab3.SEND in finding.next_step
        evidence = "\n".join(finding.evidence)
        assert "turn-280232a3 used records mem-8a2223f9, mem-81862eda" in evidence
        assert "mem-8a2223f9 is no longer in AgentCore Memory" in evidence

    def test_a_used_record_that_still_exists_outside_the_read_contradicts(self) -> None:
        """A record Memory still holds but Theo's read does not return is not his."""
        used = {"turn_id": "turn-theo-current", "record_ids": ["mem-theo-1", "mem-other"]}
        finding = lab3.judge_memory("mem-1", SEEDED, REMEMBERED, used, superseded=[])
        assert finding.state == check.FAILED
        assert "turn-theo-current used records mem-theo-1, mem-other" in "\n".join(finding.evidence)

    def test_only_a_record_memory_no_longer_holds_counts_as_replaced(self) -> None:
        class _NotFound(Exception):
            pass

        class _Data:
            exceptions = type("E", (), {"ResourceNotFoundException": _NotFound})
            asked: list = []

            def get_memory_record(self, *, memoryId: str, memoryRecordId: str) -> dict:
                self.asked.append(memoryRecordId)
                if memoryRecordId == "mem-gone":
                    raise _NotFound()
                return {"memoryRecord": {"memoryRecordId": memoryRecordId}}

        data = _Data()
        used = {"turn_id": "turn-1", "record_ids": ["mem-theo-1", "mem-gone", "mem-held"]}
        assert lab3.superseded_records(data, "mem-1", used, REMEMBERED) == ["mem-gone"]
        assert data.asked == ["mem-gone", "mem-held"], "a record in Theo's read is not looked up"
        assert lab3.superseded_records(data, "mem-1", None, REMEMBERED) == []

    def test_memory_that_cannot_be_read_is_unchecked(self) -> None:
        def _no_memory() -> dict:
            raise RuntimeError("AGENTCORE_MEMORY_ID is not configured")

        finding = lab3.memory_finding(_no_memory)
        assert finding.state == check.COULD_NOT_CHECK
        assert "AGENTCORE_MEMORY_ID" in finding.evidence[0]

    def test_the_check_reads_with_the_managed_rails_own_strict_client(self, monkeypatch) -> None:
        """The same read the storefront's managed rail makes, keyed on CUST-THEO."""
        import seed_agentcore_memory
        import services.agentcore_memory as memory_module
        from config import settings

        reads: list = []

        class _Strict:
            def __init__(self, *, memory_id: str, region: str, strict: bool) -> None:
                reads.append(("init", memory_id, strict))

            async def get_semantic_memories(self, customer_id: str) -> list:
                reads.append(("read", customer_id))
                return list(REMEMBERED)

        import gateway_client

        monkeypatch.setattr(gateway_client, "_load_env", lambda: None)
        monkeypatch.setattr(lab3, "read_memory_turn", lambda: USED)
        monkeypatch.setattr(settings, "AGENTCORE_MEMORY_ID", "mem-1", raising=False)
        monkeypatch.setattr(memory_module, "AgentCoreMemory", _Strict)
        monkeypatch.setattr(seed_agentcore_memory, "seeded_memory",
                            lambda control, data, memory_id, actor: dict(SEEDED))
        monkeypatch.setattr("boto3.client", lambda *a, **k: object())
        found = lab3.read_memory()
        assert reads == [("init", "mem-1", True), ("read", "CUST-THEO")]
        assert lab3.judge_memory(found["memory_id"], found["seeded"],
                                 found["remembered"], found["used"]).state == check.PASSED


def test_the_build_and_reads_are_read_from_the_real_schema(fresh_db: Any) -> None:  # noqa: F811
    """One query on tool_audit.build_fingerprint, and every executed ticket read."""
    cfg = {"DB_HOST": str(fresh_db.socket), "DB_PORT": "5432", "DB_NAME": "postgres",
           "DB_USER": "postgres", "DB_PASSWORD": ""}
    with psycopg.connect(host=str(fresh_db.socket), port=5432, user="postgres",
                         dbname="postgres", autocommit=True) as conn:
        conn.execute("""
            INSERT INTO pellier.tool_audit
                   (session_id, tool, caller, args, result, latency_ms, build_fingerprint)
            VALUES ('turn-theo-1', 'get_tickets', 'gateway', jsonb_build_object('customer_id', 'CUST-THEO', 'tools_fingerprint', %s::text),
                    '{"status": "success", "customer_id": "CUST-THEO", "tickets": []}', 12, %s),
                   ('persona-theo-x', 'get_tickets', 'agent', '{"customer_id": "CUST-THEO"}',
                    '{"status": "success"}', 9, NULL)""", (TOOLS_BUILD, BUILD))
    rows = lab3.read_rows(cfg)
    assert rows["build"]["deployed_fingerprint"] == BUILD
    assert [r["customer_id"] for r in rows["tickets"]] == ["CUST-THEO"], "Gateway reads only"
    assert lab3.judge_build(rows["build"], BUILD).state == check.PASSED
    assert lab3.judge_tickets(rows["tickets"], local=BUILD).state == check.PASSED


def test_memory_evidence_uses_the_current_build_customer_and_reset(fresh_db, monkeypatch):
    from datetime import datetime, timedelta, timezone
    import json

    now = datetime.now(timezone.utc)
    cfg = {"DB_HOST": str(fresh_db.socket), "DB_PORT": "5432", "DB_NAME": "postgres",
           "DB_USER": "postgres", "DB_PASSWORD": ""}
    monkeypatch.setattr(check, "db_config", lambda: cfg)
    monkeypatch.setattr(check, "reset_point", lambda lab: now - timedelta(minutes=1))
    monkeypatch.setattr(lab3, "local_fingerprint", lambda: BUILD)
    with psycopg.connect(host=str(fresh_db.socket), port=5432, user="postgres",
                         dbname="postgres", autocommit=True) as conn:
        for turn, customer, build, when in [
            ("turn-memory-current", "CUST-THEO", BUILD, now),
            ("turn-memory-old", "CUST-THEO", BUILD, now - timedelta(days=1)),
            ("turn-memory-foreign", "CUST-JESSICA", BUILD, now),
            ("turn-memory-stale-build", "CUST-THEO", "a" * 64, now),
        ]:
            args = json.dumps({"customer_id": customer, "memory_record_ids_json": '["mem-current"]'})
            conn.execute("INSERT INTO pellier.tool_audit "
                         "(session_id, tool, caller, args, result, latency_ms, build_fingerprint, created_at) "
                         "VALUES (%s, 'get_tickets', 'gateway', %s::jsonb, '{}', 1, %s, %s)",
                         (turn, args, build, when))
    assert lab3.read_memory_turn() == {"turn_id": "turn-memory-current", "record_ids": ["mem-current"]}
    monkeypatch.setattr(check, "reset_point", lambda lab: now + timedelta(minutes=1))
    assert lab3.read_memory_turn() is None


def test_the_reads_are_theos_turns_only(fresh_db: Any) -> None:  # noqa: F811
    """Jessica's own Lab 4 turn reads her tickets on the Gateway; that is not Theo's read.

    A read for another customer inside a turn bound to Theo still contradicts.
    """
    cfg = {"DB_HOST": str(fresh_db.socket), "DB_PORT": "5432", "DB_NAME": "postgres",
           "DB_USER": "postgres", "DB_PASSWORD": ""}
    with psycopg.connect(host=str(fresh_db.socket), port=5432, user="postgres",
                         dbname="postgres", autocommit=True) as conn:
        conn.execute("""
            INSERT INTO pellier.tool_audit
                   (session_id, tool, caller, args, result, latency_ms, build_fingerprint)
            VALUES ('turn-theo-scope', 'get_tickets', 'gateway', jsonb_build_object('customer_id', 'CUST-THEO', 'tools_fingerprint', %s::text),
                    '{"status": "success", "customer_id": "CUST-THEO", "tickets": []}', 12, %s),
                   ('turn-jessica-scope', 'get_tickets', 'gateway',
                    '{"customer_id": "CUST-JESSICA"}',
                    '{"status": "success", "customer_id": "CUST-JESSICA", "tickets": []}', 11, %s),
                   ('turn-jessica-scope', 'ask_a_person', 'gateway',
                    '{"customer_id": "CUST-JESSICA"}', '{"status": "handed_off"}', 10, %s)""",
                     (TOOLS_BUILD, BUILD, BUILD, BUILD))
    mine = [r for r in lab3.read_rows(cfg)["tickets"] if r["turn_id"].endswith("-scope")]
    assert [r["turn_id"] for r in mine] == ["turn-theo-scope"]
    assert lab3.judge_tickets(mine, local=BUILD).state == check.PASSED

    with psycopg.connect(host=str(fresh_db.socket), port=5432, user="postgres",
                         dbname="postgres", autocommit=True) as conn:
        conn.execute("""
            INSERT INTO pellier.tool_audit
                   (session_id, tool, caller, args, result, latency_ms, build_fingerprint)
            VALUES ('turn-theo-scope', 'get_tickets', 'gateway', '{"customer_id": "CUST-JESSICA"}',
                    '{"status": "success", "customer_id": "CUST-JESSICA", "tickets": []}',
                    9, %s)""", (BUILD,))
    mine = [r for r in lab3.read_rows(cfg)["tickets"] if r["turn_id"].endswith("-scope")]
    assert [r["customer_id"] for r in mine] == ["CUST-THEO", "CUST-JESSICA"]
    assert lab3.judge_tickets(mine, local=BUILD).state == check.FAILED


def test_ticket_reads_are_judged_by_result_and_build_in_the_real_schema(
        fresh_db: Any) -> None:  # noqa: F811
    """The SQL carries each read's result, returned customer and build, so the judge can tell
    a failed call, an old build and a wrong tools digest from Theo's successful current read."""
    cfg = {"DB_HOST": str(fresh_db.socket), "DB_PORT": "5432", "DB_NAME": "postgres",
           "DB_USER": "postgres", "DB_PASSWORD": ""}
    theo = '{"customer_id": "CUST-THEO", "tools_fingerprint": "%s"}'
    good = '{"status": "success", "customer_id": "CUST-THEO", "tickets": []}'

    def insert(conn: Any, turn: str, tool: str, args: str, result: str, build: str) -> None:
        conn.execute(
            "INSERT INTO pellier.tool_audit (session_id, tool, caller, args, result, "
            "latency_ms, build_fingerprint) "
            "VALUES (%s, %s, 'gateway', %s::jsonb, %s::jsonb, 1, %s)",
            (turn, tool, args, result, build))

    with psycopg.connect(host=str(fresh_db.socket), port=5432, user="postgres",
                         dbname="postgres", autocommit=True) as conn:
        insert(conn, "turn-t-failed", "get_tickets", theo % TOOLS_BUILD,
               '{"error": "The requested action could not be completed."}', BUILD)
        insert(conn, "turn-t-old", "get_tickets", theo % TOOLS_BUILD, good, "a" * 64)
        insert(conn, "turn-t-old", "get_orders", theo % TOOLS_BUILD, good, BUILD)
        insert(conn, "turn-t-stale", "get_tickets", theo % "stale", good, BUILD)

    def mine() -> list:
        """This test's turns only: the module's tests share one database."""
        return [r for r in lab3.read_rows(cfg)["tickets"] if r["turn_id"].startswith("turn-t-")]

    rows = mine()
    assert [r["result_status"] for r in rows] == [None, "success", "success"]
    assert all(r["tool"] == "get_tickets" for r in rows)
    assert lab3.judge_tickets(rows, local=BUILD).state == check.NOT_YET
    with psycopg.connect(host=str(fresh_db.socket), port=5432, user="postgres",
                         dbname="postgres", autocommit=True) as conn:
        insert(conn, "turn-t-good", "get_tickets", theo % TOOLS_BUILD, good, BUILD)
    assert lab3.judge_tickets(mine(), local=BUILD).state == check.PASSED


def test_the_lab_3b_check_carries_the_row_ownership_findings(tmp_path: Path) -> None:
    """The household request's third layer: the database, read by the same check.

    With no settings every finding is COULD NOT CHECK, which is enough to see what the
    check reports: the four managed-turn findings, then the row-ownership
    check's deployed predicate and its two database paths.
    """
    rls = importlib.import_module("lab3_row_ownership_check")
    findings = lab3.collect(tmp_path / "missing.env")
    assert len(findings) == 7
    assert [finding.task for finding in findings] == ["3B"] * 7
    assert findings[4].title == rls.DEPLOYED_TITLE
    assert [finding.title for finding in findings[5:]] == [
        "in-process path: the live policy stops a wrong query",
        "Gateway path: the live policy stops a wrong query",
    ]


class TestTask3AToken:
    """``--task 3A`` is Task 3A's check: four rule findings from source and its own token."""

    def test_the_starter_prints_only_the_failing_rules_and_the_failure_token(self, capsys) -> None:
        assert lab3.main(["--task", "3A"]) == 1
        out = capsys.readouterr().out
        assert out.count("\u2717  ") >= 3 and "\u2713" not in out and "Task 3A  " not in out
        assert "get_tickets published on the Gateway" in out
        assert "Observed get_tickets is not published" in out
        assert "the server sends CUST-JESSICA" in out
        assert "Expected" in out and "Next" in out and "Evidence" not in out
        assert out.rstrip().endswith("Lab 3A check failed")
        assert "Lab 3B" not in out

    def test_details_prints_the_four_boxes_the_check_used_to(self, capsys) -> None:
        assert lab3.main(["--task", "3A", "--details"]) == 1
        out = capsys.readouterr().out
        assert out.count("Task 3A  ") == 4 and "Evidence" in out
        assert "get_tickets is not published" in out

    def test_the_reads_asked_for_and_bound_print_the_pass_token(self, capsys, monkeypatch) -> None:
        monkeypatch.setattr(lab3, "source_catalog", lambda: (
            frozenset({"get_orders", "get_tickets", "get_return_policy"}),
            ("get_orders", "get_return_policy", "get_tickets"),
            frozenset({"get_orders", "get_tickets"})))
        assert lab3.main(["--task", "3A"]) == 0
        lines = capsys.readouterr().out.rstrip().splitlines()
        at = lines.index("Lab 3A check passed")
        assert lines[at + 1] == ""
        assert lines[at + 2] == 'Next  In the guide, open Task 3B and read "Start the deploy".'
        assert lines[at + 3].startswith("      Then run: uv run scripts/provision_agentcore_")
        assert lines[-1] == "Retrieve \u2713  Ground \u2713  Deploy \u25cf  Govern \u00b7"
        assert "\u2713  get_tickets published on the Gateway" in "\n".join(lines)


def _3b(state: str) -> check.Finding:
    return check.Finding("3B", "title", state, "expected", "observed", ["row"], "next")


def test_an_unfinished_3b_ends_in_orange_not_a_red_failure() -> None:
    """Owner, 2026-11-17: a run whose only open boxes are NOT YET PASSED (Memory replaced a record
    after the turn, or no turn sent yet) ends like Lab 4A's, not finished, never failed."""
    unfinished = lab3.closing_3b([_3b(check.PASSED), _3b(check.NOT_YET)])
    assert "Lab 3B check not finished" in unfinished and "failed" not in unfinished
    assert check.paint("x", check.NOT_YET).replace("x", "") in unfinished, "painted orange"
    failed = lab3.closing_3b([_3b(check.NOT_YET), _3b(check.FAILED)])
    assert "Lab 3B check failed" in failed
    unchecked = lab3.closing_3b([_3b(check.PASSED), _3b(check.COULD_NOT_CHECK)])
    assert "Lab 3B check failed" in unchecked, "a part it could not read is not merely unfinished"
    assert "Lab 3B check passed" in lab3.closing_3b([_3b(check.PASSED), _3b(check.PASSED)])
