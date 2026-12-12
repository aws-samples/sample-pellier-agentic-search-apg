"""The evidence export: eight task lines, each never blurring "did not happen" with "did not look".

A line that reports an unreachable database as NOT YET PASSED tells a participant they
failed a task they may have passed. These tests pin that separation, the
starter rule for the lines whose proof runs the participant's source (a region
still holding its starter is never proved), and the Lab 1 and Lab 2 lines on
the real schema with the solutions in place. The source each test reads is the
starter or the solution twin, never the live checkout, so a box with the
solutions applied runs the same tests.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional

import psycopg
import pytest
from psycopg.rows import dict_row

from tests import lab_variants
from tests.fresh_cluster import fresh_db  # noqa: F401  (fixture import)

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "scripts"))
evidence = importlib.import_module("workshop_evidence")
check = importlib.import_module("workshop_check")

PASSED, NOT_YET, COULD_NOT_CHECK, FAILED = (
    check.PASSED, check.NOT_YET, check.COULD_NOT_CHECK, check.FAILED)
SOLVED_VECTOR = REPO / "solutions" / "lab-1-retrieve" / "retrieval" / "store_tools_solution.py"
SOLVED_RULE = REPO / "solutions" / "lab-4-govern" / "policies" / "credit_limit.cedar"
SOLVED_WRITER = REPO / "solutions" / "lab-4-govern" / "sql" / "lab-4-credit-writer-solution.sql"
TASKS = ["1A", "1B", "2A", "2B", "3A", "3B", "4A", "4B"]
BUILD = "b" * 64
TOOLS_BUILD = "d" * 64
CREDIT = {
    "credit_id": 1, "approval_id": 3, "customer_id": "CUST-JESSICA",
    "amount_cents": 10000, "approved_cents": 10000,
    "idempotency_key": "operator-review:3:" + "a" * 32,
    "approval_status": "approved", "review_key": "operator-review:3:" + "a" * 32,
    "credit_rows": 1, "audit_rows": 1,
}


def _no_database(_cfg: Dict[str, str]) -> Any:
    raise AssertionError("no connection should be opened without settings")


@pytest.fixture(autouse=True)
def _no_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """The hermetic DB_* placeholders would read as settings; these tests name their own."""
    for key in ("DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD"):
        monkeypatch.delenv(key, raising=False)


# The lines a durable row proves read no source: with no database they cannot look.
ROW_TASKS = {"1B", "2A", "2B", "3B"}


@pytest.fixture()
def starters(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every source the export reads holds its starter, whatever the live checkout holds."""
    regions = {}
    for key, (_live, label, starter) in evidence.REGIONS.items():
        text = starter.read_text(encoding="utf-8")
        if check.region_body(text, label) is None:
            marker = f"# === WORKSHOP - {label}: {{}} ==="
            text = f"{marker.format('START')}\n{text}{marker.format('END')}\n"
        copy = tmp_path / f"starter-{key}{starter.suffix}"
        copy.write_text(text, encoding="utf-8")
        regions[key] = (copy, label, starter)
    monkeypatch.setattr(evidence, "REGIONS", regions)
    monkeypatch.setattr(evidence, "CEDAR_POLICY", evidence.CEDAR_STARTER)


class TestTheEightLines:
    def test_starters_are_not_yet_and_row_lines_without_a_database_are_unchecked(
        self, tmp_path: Path, starters: None,
    ) -> None:
        findings = evidence.collect(tmp_path / "absent.env", connect=_no_database)
        assert [finding.task for finding in findings] == TASKS
        for finding in findings:
            expected = COULD_NOT_CHECK if finding.task in ROW_TASKS else NOT_YET
            assert finding.state == expected, finding

    def test_no_settings_is_unchecked_once_the_regions_are_edited(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(evidence, "source_state", lambda key: check.EDITED)
        findings = {f.task: f for f in evidence.collect(tmp_path / "absent.env",
                                                        connect=_no_database)}
        for task in ("1A", "1B", "2A", "2B"):
            assert findings[task].state == COULD_NOT_CHECK, findings[task]
            assert "no database settings" in findings[task].evidence[0]
        assert findings["4B"].state == COULD_NOT_CHECK, findings["4B"]

    def test_the_report_prints_three_things_per_line(self, tmp_path: Path, starters: None) -> None:
        report = evidence.render_report(evidence.collect(tmp_path / "absent.env",
                                                         connect=_no_database))
        assert report.count("\u2502 Task ") == 8
        assert report.count("\u2502 Expected \u2502") == 8
        assert report.count("\u2502 Observed \u2502") == 8
        assert report.count("\u2502 Evidence \u2502") == 8
        assert "0 of 8 tasks passed" in report

    def test_save_writes_the_report(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                    capsys: pytest.CaptureFixture[str]) -> None:
        monkeypatch.setattr(evidence, "collect", lambda: [])
        target = tmp_path / "nested" / "evidence.txt"
        assert evidence.main(["--save", str(target)]) == 0
        assert target.read_text(encoding="utf-8").startswith("Pellier workshop evidence")
        assert "Pellier workshop evidence" in capsys.readouterr().out

    @pytest.mark.parametrize("states, colour", [
        ((PASSED, PASSED), "32"), ((PASSED, check.FAILED), "31"),
        ((PASSED, check.NOT_YET), "38;5;208"), ((PASSED, COULD_NOT_CHECK), "38;5;208"),
    ])
    def test_the_closing_count_is_coloured_by_the_overall_state(
            self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
            capsys: pytest.CaptureFixture[str], states: tuple, colour: Optional[str]) -> None:
        """At a terminal the last line is green when every task passed and red when one
        failed and orange when tasks are only unfinished, which is not a failure.
        The file a participant downloads is plain text: no colour code from any line."""
        monkeypatch.delenv("NO_COLOR", raising=False)
        monkeypatch.setenv("TERM", "xterm-256color")
        monkeypatch.setattr(check, "_is_terminal", lambda stream: True)
        findings = [check.Finding(task, "title", state, "expected", "observed", ["row"])
                    for task, state in zip(("1A", "1B"), states)]
        monkeypatch.setattr(evidence, "collect", lambda: findings)
        target = tmp_path / "evidence.txt"
        assert evidence.main(["--save", str(target)]) == 0
        passed = states.count(PASSED)
        shown = capsys.readouterr().out.rstrip()
        assert "\033[32mPASSED\033[0m" in shown
        count = f"{passed} of 2 tasks passed"
        assert shown.splitlines()[-1] == (f"\033[{colour}m{count}\033[0m" if colour else count)
        saved = target.read_text(encoding="utf-8")
        assert "\033" not in saved
        assert saved.rstrip().endswith(f"{passed} of 2 tasks passed")

    def test_the_closing_count_is_plain_away_from_a_terminal(
            self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
        monkeypatch.setattr(evidence, "collect", lambda: [])
        assert evidence.main([]) == 0
        assert capsys.readouterr().out.rstrip().endswith("0 of 0 tasks passed")

    @pytest.mark.parametrize("states, expected", [
        ([], PASSED),
        ([PASSED, PASSED], PASSED),
        ([PASSED, check.NOT_YET], check.NOT_YET),
        ([PASSED, COULD_NOT_CHECK], check.NOT_YET),
        ([check.NOT_YET, check.FAILED, PASSED], check.FAILED),
    ])
    def test_unfinished_work_is_not_a_failure(self, states: list, expected: str) -> None:
        """Several findings read as failed only when one failed, as passed only when all did."""
        assert check.overall(states) == expected


class TestRegionState:
    def test_starter_edited_and_missing(self, tmp_path: Path) -> None:
        starter = tmp_path / "starter.pyfrag"
        starter.write_text("    return 0\n", encoding="utf-8")
        live = tmp_path / "live.py"
        marker = "# === WORKSHOP - Thing - body: {} ==="
        live.write_text(f"{marker.format('START')}\n    return 0\n{marker.format('END')}\n")
        assert check.region_state(live, "Thing - body", starter) == check.STARTER
        live.write_text(f"{marker.format('START')}\n    return 1\n{marker.format('END')}\n")
        assert check.region_state(live, "Thing - body", starter) == check.EDITED
        live.write_text("no markers\n")
        assert check.region_state(live, "Thing - body", starter) == check.MISSING

    def test_a_whole_file_starter_compares_its_own_region(self) -> None:
        live, label, starter = evidence.REGIONS["4B"]
        assert check.region_state(SOLVED_WRITER, label, starter) == check.EDITED
        assert check.region_state(starter, label, starter) == check.STARTER


def _remembered(state: str = PASSED):
    """Stands in for ``lab3_check.memory_finding``, which reads AgentCore Memory."""
    return lambda: check.Finding("3B", "the managed agent is given Theo's remembered taste",
                                 state, "expected", "observed",
                                 ["record mem-theo-1: Prefers hand-thrown ceramics"])


def _finding(task: str, state: str) -> Any:
    return check.Finding(task, "a part", state, "expected", f"observed {state}", ["evidence"],
                         "" if state == PASSED else "the next step")


class TestLabsThreeAndFour:
    BUILD_ROW = {"audit_id": 4, "turn_id": "turn-abc", "tool": "get_tickets",
                 "deployed_fingerprint": BUILD, "deployed_tools_fingerprint": TOOLS_BUILD}
    THEO_READ = {"audit_id": 4, "turn_id": "turn-abc", "customer_id": "CUST-THEO",
                 "result_status": "success", "result_customer_id": "CUST-THEO",
                 "deployed_fingerprint": BUILD, "deployed_tools_fingerprint": TOOLS_BUILD}

    @pytest.fixture(autouse=True)
    def _row_policies_hold(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Every region edited and the live row policies proved, unless a test says otherwise."""
        monkeypatch.setattr(evidence, "source_state", lambda key: check.EDITED)
        rls = importlib.import_module("lab3_row_ownership_check")
        monkeypatch.setattr(rls, "collect", lambda *args: [_finding("3B", PASSED)])
        lab3 = importlib.import_module("lab3_check")
        monkeypatch.setattr(lab3, "local_tools_fingerprint", lambda: TOOLS_BUILD)
        monkeypatch.setattr(lab3, "deploy_search_plan", lambda: None)

    def test_the_executed_build_and_reads_decide_3b(self) -> None:
        rows = {"build": self.BUILD_ROW, "tickets": [self.THEO_READ]}
        assert evidence.task_3b(rows, BUILD, _remembered()).state == PASSED
        assert evidence.task_3b(rows, "c" * 64, _remembered()).state == FAILED
        wrong_tools = {**rows, "build": {**self.BUILD_ROW, "deployed_tools_fingerprint": "stale"}}
        assert evidence.task_3b(wrong_tools, BUILD, _remembered()).state == FAILED
        no_tools = {**rows, "build": {**self.BUILD_ROW, "deployed_tools_fingerprint": None}}
        assert evidence.task_3b(no_tools, BUILD, _remembered()).state == COULD_NOT_CHECK
        unstamped = {**rows, "build": {**self.BUILD_ROW, "deployed_fingerprint": None}}
        assert evidence.task_3b(unstamped, BUILD, _remembered()).state == COULD_NOT_CHECK
        assert evidence.task_3b({"build": None, "tickets": []}, BUILD,
                                _remembered()).state == NOT_YET
        assert evidence.task_3b(None, BUILD, _remembered()).state == COULD_NOT_CHECK

    def test_3b_needs_the_remembered_record_too(self) -> None:
        """The build and the reads are not enough: Theo's taste must reach the managed agent."""
        rows = {"build": self.BUILD_ROW, "tickets": [self.THEO_READ]}
        proved = evidence.task_3b(rows, BUILD, _remembered())
        assert "record mem-theo-1: Prefers hand-thrown ceramics" in proved.evidence
        assert evidence.task_3b(rows, BUILD, _remembered(NOT_YET)).state == NOT_YET
        assert evidence.task_3b(rows, BUILD, _remembered(COULD_NOT_CHECK)).state == COULD_NOT_CHECK
        assert evidence.task_3b(rows, BUILD, _remembered(FAILED)).state == FAILED

    def test_a_read_for_another_customer_contradicts_3b(self) -> None:
        rows = {"build": self.BUILD_ROW,
                "tickets": [self.THEO_READ, {**self.THEO_READ, "customer_id": "CUST-JESSICA"}]}
        finding = evidence.task_3b(rows, BUILD, _remembered())
        assert finding.state == FAILED
        assert "1 for anyone else" in finding.observed

    @pytest.mark.parametrize("change", [
        {"result_status": None, "result_customer_id": None},
        {"deployed_fingerprint": "a" * 64},
        {"deployed_tools_fingerprint": "stale"},
    ], ids=["failed-call", "old-build", "wrong-tools-digest"])
    def test_a_ticket_read_that_failed_or_ran_another_build_does_not_prove_3b(
            self, change: dict) -> None:
        rows = {"build": self.BUILD_ROW, "tickets": [{**self.THEO_READ, **change}]}
        assert evidence.task_3b(rows, BUILD, _remembered()).state == NOT_YET

    def test_3a_and_3b_read_their_regions(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """3B's rows are not enough: a starter predicate leaves the row policies unwritten."""
        monkeypatch.setattr(evidence, "source_state", lambda key: check.STARTER)
        assert evidence.task_3a().state == NOT_YET
        assert evidence.task_3b(None, BUILD).state == COULD_NOT_CHECK
        rows = {"build": self.BUILD_ROW, "tickets": [self.THEO_READ]}
        finding = evidence.task_3b(rows, BUILD, _remembered())
        assert finding.state == NOT_YET and "3B-row-ownership.sql" in finding.observed

    def test_3b_needs_the_live_row_policies(self) -> None:
        rows = {"build": self.BUILD_ROW, "tickets": [self.THEO_READ]}
        lagging = evidence.task_3b(rows, BUILD, _remembered(),
                                   lambda: [_finding("3B", PASSED), _finding("3B", NOT_YET)])
        assert lagging.state == NOT_YET, lagging
        broken = evidence.task_3b(rows, BUILD, _remembered(),
                                  lambda: [_finding("3B", FAILED)])
        assert broken.state == FAILED, broken

    @pytest.mark.parametrize(("states", "verdict"), [
        ((PASSED, PASSED, PASSED), PASSED),
        ((PASSED, NOT_YET, PASSED), NOT_YET),
        ((PASSED, COULD_NOT_CHECK, PASSED), COULD_NOT_CHECK),
        ((FAILED, PASSED, PASSED), FAILED),
    ])
    def test_4b_combines_the_credit_checks_findings(self, states: tuple, verdict: str) -> None:
        finding = evidence.task_4b(lambda: [_finding("4B", state) for state in states])
        assert finding.task == "4B" and finding.state == verdict, finding

    def test_4b_names_the_path_behind_each_probe_count(self) -> None:
        parts = [check.Finding("4B", f"{path} path: the role writes only through the function",
                               PASSED, "expected", "4 of 4 tests passed", ["evidence"], "")
                 for path in ("in-process", "Gateway")]
        finding = evidence.task_4b(lambda: [_finding("4B", PASSED), *parts])
        assert finding.observed == (f"observed {PASSED}; in-process: 4 of 4 tests passed; "
                                    "Gateway: 4 of 4 tests passed"), finding

    def test_4b_with_the_starters_grants_is_not_yet_without_probing(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(evidence, "source_state", lambda key: check.STARTER)

        def must_not_probe() -> list:
            raise AssertionError("a starter region must not be probed")

        finding = evidence.task_4b(must_not_probe)
        assert finding.state == NOT_YET and "4B-credit-writer.sql" in finding.observed

    def test_3a_reads_the_catalog_once_the_regions_are_edited(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        lab3 = importlib.import_module("lab3_check")
        monkeypatch.setattr(evidence, "source_state", lambda key: check.EDITED)
        monkeypatch.setattr(lab3, "source_catalog", lambda: (
            frozenset({"get_orders", "get_tickets"}), ("get_orders", "get_tickets"),
            frozenset({"get_orders", "get_tickets"})))
        assert evidence.task_3a().state == PASSED
        monkeypatch.setattr(lab3, "source_catalog", lambda: (
            frozenset({"get_orders", "get_tickets"}), ("get_orders", "get_tickets"), frozenset()))
        assert evidence.task_3a().state == NOT_YET

    @pytest.mark.parametrize("change", [{"credit_rows": 2}, {"audit_rows": 0}, {"audit_rows": 2}])
    def test_anything_but_one_of_each_contradicts(self, change: dict) -> None:
        assert evidence.credit_findings({**CREDIT, **change})["once"] == FAILED

    def test_a_credit_for_another_amount_contradicts(self) -> None:
        assert evidence.credit_findings({**CREDIT, "amount_cents": 10001})["amount"] == FAILED

    def test_one_credit_for_the_approved_amount_is_proved(self) -> None:
        assert evidence.credit_findings(dict(CREDIT)) == {
            "once": PASSED, "amount": PASSED, "review": PASSED}

    def test_a_credit_of_any_other_amount_is_not_jessicas_100_dollars(self) -> None:
        other = {**CREDIT, "amount_cents": 5000, "approved_cents": 5000}
        assert evidence.credit_findings(other)["amount"] == FAILED

    @pytest.mark.parametrize("change", [{"idempotency_key": "unrelated"},
                                        {"approval_status": "pending"}, {"review_key": None}])
    def test_the_credit_must_carry_the_approved_reviews_own_key(self, change: dict) -> None:
        assert evidence.credit_findings({**CREDIT, **change})["review"] == FAILED
        assert evidence.credit_finding({**CREDIT, **change}).state == FAILED

    def test_no_credit_yet_is_not_yet(self) -> None:
        assert evidence.credit_finding(None).state == NOT_YET

    def test_a_failed_attempt_beside_the_applied_row_is_still_once(self) -> None:
        row = {**CREDIT, "attempt_rows": 1}
        assert evidence.credit_findings(row) == {
            "once": PASSED, "amount": PASSED, "review": PASSED}
        assert "1 other attempt that did not apply" in " ".join(evidence.credit_finding(row).evidence)


# ---------------------------------------------------------------------------
# Labs 1 and 2 on the real schema, solutions in place
# ---------------------------------------------------------------------------


@pytest.fixture()
def solved(monkeypatch: pytest.MonkeyPatch) -> None:
    """The export reads the solution's vector region and runs the solution's branch."""
    from services import store_tools

    regions = dict(evidence.REGIONS)
    _path, label, starter = regions["1A"]
    regions["1A"] = (SOLVED_VECTOR, label, starter)
    monkeypatch.setattr(evidence, "REGIONS", regions)
    monkeypatch.setattr(store_tools, "vector_search_sql",
                        lab_variants.vector_search(lab_variants.SOLUTION))


def _cfg(cluster: Any) -> Dict[str, str]:
    return {"DB_HOST": str(cluster.socket), "DB_PORT": "5432", "DB_NAME": "postgres",
            "DB_USER": "postgres", "DB_PASSWORD": ""}


def test_lab_one_and_two_lines_read_the_real_schema(
    fresh_db: Any, solved: None, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    """Labs 1 and 2 from the rows a solved run leaves; only 1A runs what you wrote."""
    monkeypatch.setenv("PATH", f"{fresh_db.bin}:{os.environ['PATH']}")
    cfg = _cfg(fresh_db)
    for key, value in cfg.items():  # the check sets missing DB_* defaults; undo them after
        monkeypatch.setenv(key, value)
    with psycopg.connect(host=str(fresh_db.socket), port=5432, user="postgres",
                         dbname="postgres", autocommit=True, row_factory=dict_row) as conn:
        conn.execute("""
            INSERT INTO pellier.retrieval_receipts
                   (session_id, query_hash, query_preview, search_plan, hard_constraints,
                    exclusions, relaxations, vector_ranks, lexical_ranks, rrf_scores,
                    citation_ids, retrieval_config)
            VALUES ('persona-anna-export', 'h', 'gift', '{}',
                    '{"price_max_usd": 100, "in_stock_only": true, "categories": []}',
                    '["candle"]', '[{"step": "drop_tags", "dropped": ["gift"]}]',
                    '{"22": 1, "28": 2}', '{"28": 1}',
                    jsonb_build_object('22', 1.0/61, '28', 1.0/62 + 1.0/61), '["22", "28"]',
                    '{"requested": {"hard_constraints": {"price_max_usd": 100,
                      "in_stock_only": true, "categories": []}, "exclusions": ["candle"]}}')""")
        # The participant's order: Task 2A's turn about Marco's shirt, shaped by the real
        # check_stock path, then Task 2B's cape turn. 2A must still grade the shirt turn.
        import lab2_check
        hadley = lab2_check.live_tool(conn, {})(product_query="Hadley Linen Shirt")
        conn.execute(
            "INSERT INTO pellier.tool_audit (session_id, tool, caller, args, result, latency_ms) "
            "VALUES ('persona-marco-export', 'check_stock', 'agent', %s::jsonb, %s::jsonb, 9)",
            ('{"product_query": "Hadley Linen Shirt", "turn_id": "turn-export-2a", '
             '"agent": "stock", "grant": ["check_stock"]}', hadley))
        conn.execute("""
            INSERT INTO pellier.tool_audit (session_id, tool, caller, args, result, latency_ms)
            VALUES ('persona-marco-export', 'check_stock', 'agent',
                    '{"product_query": "Velvet Opera Cape", "turn_id": "turn-export",
                      "agent": "stock", "grant": ["check_stock"]}',
                    '{"status": "not_found"}', 9)""")

    findings = {
        "1A": evidence.task_1a(cfg, check.connect),
        "1B": evidence.task_1b(cfg, check.connect),
        "2A": evidence.task_2a(cfg, check.connect),
        "2B": evidence.task_2b(cfg, check.connect),
    }
    for task, finding in findings.items():
        assert finding.state == PASSED, (task, finding)
    assert "Anna's requirements held" in findings["1A"].observed


# ---------------------------------------------------------------------------
# Lab 4 on the real schema: the rule, the stored denial, the credit, RLS, absence
# ---------------------------------------------------------------------------



def test_lab_4a_needs_the_rule_the_stored_denial_and_one_credit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json as _json

    monkeypatch.setattr(evidence, "CEDAR_POLICY", SOLVED_RULE)
    key = "operator-review:9:" + "b" * 32
    probe = {"id": 9, "idempotency_key": key, "audit_rows": 0, "credit_rows": 0,
             "last_attempt": _json.dumps({"outcome": "denied", "policy": "DENY",
                                          "rail": "gateway-mcp", "idempotency_key": key})}
    assert evidence.task_4a({"probe": probe, "credit": dict(CREDIT)}).state == PASSED
    assert evidence.task_4a({"probe": None, "credit": dict(CREDIT)}).state == NOT_YET
    assert evidence.task_4a({"probe": probe, "credit": {**CREDIT, "credit_rows": 2}}).state == (
        FAILED)
    assert evidence.task_4a(None).state == COULD_NOT_CHECK


def test_lab_4a_reads_the_real_schema(
    fresh_db: Any, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    from tests.test_lab4_starter_failure import _jessicas_credit

    lab4 = importlib.import_module("lab4_policy")
    cfg = _cfg(fresh_db)
    with psycopg.connect(host=str(fresh_db.socket), port=5432, user="postgres",
                         dbname="postgres", autocommit=True, row_factory=dict_row) as conn:
        review = lab4.ensure_probe_review(conn, staff_sub="sub-nadia")
        lab4.record_probe_attempt(conn, review["id"], lab4.attempt_for(
            {"outcome": "deny", "cedar_denial": True, "error": "not allowed due to policy"},
            review["idempotency_key"], {}))
        _jessicas_credit(conn)
    monkeypatch.setattr(evidence, "CEDAR_POLICY", SOLVED_RULE)
    rows = evidence._rows(cfg, check.connect)
    assert evidence.task_4a(rows["lab4"]).state == PASSED


def test_lab_4a_payment_rows_are_the_gateways_applied_row_under_the_reviews_key(
    fresh_db: Any,  # noqa: F811
) -> None:
    """The credit counts only with the approved review's key and one applied Gateway audit row.

    ``tool_audit`` is append-only, so later rows are added, never rewritten: Nadia's replay and
    a row from another caller are attempts and leave the check passing; a second applied
    Gateway row under the same key is a second write and fails it.
    """
    from tests.test_lab4_starter_failure import _jessicas_credit

    cfg = _cfg(fresh_db)

    def audit(conn: Any, key: str, caller: str, result: str) -> None:
        conn.execute("INSERT INTO pellier.tool_audit "
                     "(session_id, tool, caller, args, result, latency_ms) "
                     "VALUES ('turn-desk', 'give_store_credit', %s, %s::jsonb, %s::jsonb, 5)",
                     (caller, json.dumps({"idempotency_key": key}), result))

    with psycopg.connect(host=str(fresh_db.socket), port=5432, user="postgres",
                         dbname="postgres", autocommit=True, row_factory=dict_row) as conn:
        key = _jessicas_credit(conn)
        row = evidence._rows(cfg, check.connect)["lab4"]["credit"]
        assert (row["credit_rows"], row["audit_rows"], row["review_key"]) == (1, 1, key)
        assert evidence.credit_finding(row).state == PASSED

        audit(conn, key, "gateway", '{"status": "success", "idempotent_replay": true}')
        audit(conn, key, "sub-nadia", '{"status": "success"}')
        row = evidence._rows(cfg, check.connect)["lab4"]["credit"]
        assert (row["audit_rows"], row["attempt_rows"]) == (1, 2)
        assert evidence.credit_finding(row).state == PASSED

        audit(conn, key, "gateway", '{"status": "success"}')
        row = evidence._rows(cfg, check.connect)["lab4"]["credit"]
        assert row["audit_rows"] == 2
        assert evidence.credit_finding(row).state == FAILED
