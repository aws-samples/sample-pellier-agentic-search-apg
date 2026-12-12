"""The doctor names the prerequisite a stuck participant has not met, per lab.

Every check is a pure function over injected inputs (a fake evidence surface,
a scratch repository, a scratch env file), so the whole contract runs offline.
The last class pins the two shell entry points that sit beside the doctor:
they must parse under bash 3.2 and read configuration through the shared
dotenv parser rather than sourcing a secret as shell.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Optional

import pytest

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "workshop_doctor.py"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("pellier_workshop_doctor", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["pellier_workshop_doctor"] = module
    spec.loader.exec_module(module)
    return module


doctor = _load()


class FakeEvidence:
    """Answers each query by the first registered SQL fragment it contains."""

    def __init__(
        self, rows: Optional[Dict[str, Optional[Dict[str, Any]]]] = None, reason: str = ""
    ) -> None:
        self.rows = rows or {}
        self.reason = reason
        self.queries: list = []
        self.closed = False

    @property
    def available(self) -> bool:
        return not self.reason

    def one(self, sql: str, params: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        self.queries.append((sql, params))
        for fragment, row in self.rows.items():
            if fragment in sql:
                return row
        return None

    def close(self) -> None:
        self.closed = True

    def __enter__(self) -> "FakeEvidence":
        return self

    def __exit__(self, *exc: Any) -> bool:
        self.close()
        return False


def _by_name(checks: list) -> Dict[str, Any]:
    return {check.name: check for check in checks}


STARTERS = REPO / "workshop" / "starters" / "lab-2"
WORKSHEET_STARTER = REPO / "workshop" / "starters" / "lab-2-check-stock.sql"
WORKSHEET_SOLUTION = (REPO / "solutions" / "lab-2-ground" / "sql"
                      / "lab-2-check-stock-solution.sql")
GRANT = "Stock agent granted check_stock alone"
FUNCTION = "check_stock committed"
AGENT_MARKER = "# === WORKSHOP - Stock agent - definition: {} ===\n"


def _scratch(tmp_path: Path, *, agent_body: str, worksheet: Path) -> Dict[str, Path]:
    backend, workshop = tmp_path / "backend", tmp_path / "workshop"
    (backend / "agents").mkdir(parents=True)
    workshop.mkdir()
    (backend / "agents" / "stock_agent.py").write_text(
        AGENT_MARKER.format("START") + agent_body + AGENT_MARKER.format("END"), encoding="utf-8")
    (workshop / "lab-2-check-stock.sql").write_text(worksheet.read_text(encoding="utf-8"),
                                                    encoding="utf-8")
    return {"backend": backend, "workshop": workshop}


def _starter(name: str) -> str:
    return (STARTERS / name).read_text(encoding="utf-8")


def _live(worksheet: Path) -> Dict[str, Any]:
    """The pg_proc row a database holding ``worksheet``'s function returns."""
    body = doctor.lab2_check.function_body(worksheet.read_text(encoding="utf-8"))
    return {"to_regprocedure": {"source_sha": doctor.lab2_check._sha(body), "stamp": ""}}


class TestLab2:
    def test_unreachable_database_fails_with_the_reason(self) -> None:
        checks = doctor.lab2_checks(FakeEvidence(reason="connection refused"))
        db = _by_name(checks)["database reachable"]
        assert db.passed is False
        assert "connection refused" in db.detail

    def test_the_starters_are_named_as_unfinished(self, tmp_path: Path) -> None:
        paths = _scratch(tmp_path, agent_body=_starter("stock-agent-definition.pyfrag"),
                         worksheet=WORKSHEET_STARTER)
        evidence = FakeEvidence({"SELECT 1": {"ok": 1}, **_live(WORKSHEET_STARTER)})
        checks = _by_name(doctor.lab2_checks(evidence, **paths))
        assert checks["database reachable"].passed is True
        assert checks[FUNCTION].passed is False
        assert "is unchanged: your edit is not saved there yet" in checks[FUNCTION].detail
        grant = checks[GRANT]
        assert grant.passed is False
        assert grant.detail == ("stock_agent.py grants search_products, browse_department, "
                                "compare_products; Task 2A connects check_stock alone, the one "
                                "tool that reads warehouse_inventory")

    @pytest.mark.parametrize("body", [
        "_STOCK_TOOLS = [agent_tools.check_stock]\n",
        "_STOCK_TOOLS = [check_stock]\n",
    ])
    def test_edited_and_committed_pass(self, tmp_path: Path, body: str) -> None:
        paths = _scratch(tmp_path, agent_body=body, worksheet=WORKSHEET_SOLUTION)
        evidence = FakeEvidence({"SELECT 1": {"ok": 1}, **_live(WORKSHEET_SOLUTION)})
        checks = _by_name(doctor.lab2_checks(evidence, **paths))
        assert checks[FUNCTION].passed is True
        assert checks[FUNCTION].detail == (
            "the live pellier.check_stock is the one lab-2-check-stock.sql holds")
        assert checks[GRANT].passed is True
        assert checks[GRANT].detail == "stock_agent.py grants check_stock alone"

    def test_an_edited_worksheet_that_has_not_committed_names_the_command(
        self, tmp_path: Path,
    ) -> None:
        paths = _scratch(tmp_path, agent_body="_STOCK_TOOLS = [agent_tools.check_stock]\n",
                         worksheet=WORKSHEET_SOLUTION)
        evidence = FakeEvidence({"SELECT 1": {"ok": 1}, **_live(WORKSHEET_STARTER)})
        check = _by_name(doctor.lab2_checks(evidence, **paths))[FUNCTION]
        assert check.passed is False
        assert check.detail.endswith(
            "run psql -f labs/02-ground/2B-check-stock.sql")

    @pytest.mark.parametrize("body", [
        "_STOCK_TOOLS = [agent_tools.check_stock, agent_tools.search_products]\n",
        "_STOCK_TOOLS = []\n",
        "pass\n",
    ])
    def test_an_edit_that_is_not_check_stock_alone_fails_and_names_the_grant(
        self, tmp_path: Path, body: str,
    ) -> None:
        paths = _scratch(tmp_path, agent_body=body, worksheet=WORKSHEET_STARTER)
        check = _by_name(doctor.lab2_checks(FakeEvidence(), **paths))[GRANT]
        assert check.passed is False
        assert check.detail.startswith("stock_agent.py grants ")
        assert check.detail.endswith(
            "Task 2A connects check_stock alone, the one tool that reads warehouse_inventory")

    def test_an_edit_the_running_agent_has_not_loaded_says_restart(self, tmp_path: Path) -> None:
        paths = _scratch(tmp_path, agent_body="_STOCK_TOOLS = [agent_tools.check_stock]\n",
                         worksheet=WORKSHEET_STARTER)
        evidence = FakeEvidence({"args->>'agent' = 'stock'": {
            "audit_id": 41, "grant": ["search_products", "browse_department",
                                      "compare_products", "check_stock"]}})
        check = _by_name(doctor.lab2_checks(evidence, **paths))[GRANT]
        assert check.passed is False
        assert "(audit 41) held search_products" in check.detail
        # send restarts the backend itself when the agent file changed, so no hand restart.
        assert check.detail.endswith(
            "send his request again: uv run scripts/lab_run.py send --lab 2 --task 2A")
        assert "restart" not in check.detail
        loaded = FakeEvidence({"args->>'agent' = 'stock'": {"audit_id": 42,
                                                            "grant": ["check_stock"]}})
        assert _by_name(doctor.lab2_checks(loaded, **paths))[GRANT].passed is True

    def test_missing_markers_fail_rather_than_pass(self, tmp_path: Path) -> None:
        paths = _scratch(tmp_path, agent_body="", worksheet=WORKSHEET_STARTER)
        (paths["workshop"] / "lab-2-check-stock.sql").write_text("SELECT 1;\n", encoding="utf-8")
        checks = _by_name(doctor.lab2_checks(FakeEvidence(), **paths))
        assert checks[FUNCTION].passed is False
        assert "markers are missing" in checks[FUNCTION].detail
        (paths["backend"] / "agents" / "stock_agent.py").write_text("x = 1\n", encoding="utf-8")
        checks = _by_name(doctor.lab2_checks(FakeEvidence(), **paths))
        assert "markers are missing" in checks[GRANT].detail


class TestLab1:
    def test_prerequisites_need_no_completed_turn(self) -> None:
        evidence = FakeEvidence({"information_schema": {"n": 2}})
        checks = doctor.run_lab(1, evidence, phase="prerequisites")
        assert len(checks) == 1
        assert checks[0].name == "retrieval receipts record citation snapshots"
        assert checks[0].passed is True

    def test_the_columns_and_a_hybrid_receipt_pass(self) -> None:
        evidence = FakeEvidence(
            {"information_schema": {"n": 2}, "FROM pellier.retrieval_receipts": {"receipt_id": 12}}
        )
        checks = _by_name(doctor.lab1_checks(evidence))
        assert checks["retrieval receipts record citation snapshots"].passed is True
        assert checks["Anna's search receipt"].passed is True
        assert "12" in checks["Anna's search receipt"].detail

    def test_a_missing_receipt_names_anna(self) -> None:
        evidence = FakeEvidence({"information_schema": {"n": 2}})
        check = _by_name(doctor.lab1_checks(evidence))["Anna's search receipt"]
        assert check.passed is False
        assert "uv run scripts/lab_run.py send --lab 1" in check.detail
        assert "persona-anna-" in evidence.queries[-1][0]

    def test_missing_citation_columns_fail(self) -> None:
        evidence = FakeEvidence({"information_schema": {"n": 1}})
        checks = _by_name(doctor.lab1_checks(evidence))
        assert checks["retrieval receipts record citation snapshots"].passed is False


RUNTIME_ARN = "arn:aws:bedrock-agentcore:us-east-1:111122223333:runtime/pellier-abc"


class TestLab3:
    """The rail check asserts the settings ``resolve_rail`` actually reads."""

    def test_the_two_settings_the_backend_reads_pass(self, tmp_path: Path) -> None:
        run_env = tmp_path / "run.env"
        run_env.write_text("USE_AGENTCORE_RUNTIME=true\n", encoding="utf-8")
        env_file = tmp_path / ".env"
        env_file.write_text(f"AGENTCORE_RUNTIME_ENDPOINT={RUNTIME_ARN}\n", encoding="utf-8")
        evidence = FakeEvidence(
            {"caller = 'gateway'": {"turn_id": "turn-theo-ceramics",
                                    "deployed_fingerprint": "a" * 64}}
        )
        checks = _by_name(
            doctor.lab3_checks(
                evidence, run_env=run_env, env_path=env_file, environ={}
            )
        )
        assert checks["service env selects the managed rail"].passed is True
        assert checks["managed tool call recorded with its build"].passed is True

    def test_the_switch_alone_without_an_endpoint_fails(self, tmp_path: Path) -> None:
        """USE_AGENTCORE_RUNTIME=true with no ARN is the degrade-to-in-process case."""
        run_env = tmp_path / "run.env"
        run_env.write_text("USE_AGENTCORE_RUNTIME=true\n", encoding="utf-8")
        checks = _by_name(
            doctor.lab3_checks(
                FakeEvidence(),
                run_env=run_env,
                env_path=tmp_path / "absent.env",
                environ={},
            )
        )
        rail = checks["service env selects the managed rail"]
        assert rail.passed is False
        assert "AGENTCORE_RUNTIME_ENDPOINT" in rail.detail

    def test_an_endpoint_without_the_switch_fails(self, tmp_path: Path) -> None:
        env_file = tmp_path / ".env"
        env_file.write_text(f"AGENTCORE_RUNTIME_ENDPOINT={RUNTIME_ARN}\n", encoding="utf-8")
        checks = _by_name(
            doctor.lab3_checks(
                FakeEvidence(),
                run_env=tmp_path / "absent",
                env_path=env_file,
                environ={},
            )
        )
        rail = checks["service env selects the managed rail"]
        assert rail.passed is False
        assert "USE_AGENTCORE_RUNTIME" in rail.detail

    def test_no_rail_name_variable_can_stand_in_for_the_real_settings(
        self, tmp_path: Path
    ) -> None:
        """Nothing under pellier/backend reads a rail-name key, so it proves nothing."""
        run_env = tmp_path / "run.env"
        run_env.write_text("PELLIER_EXECUTION_RAIL=gateway-mcp\n", encoding="utf-8")
        checks = _by_name(
            doctor.lab3_checks(
                FakeEvidence(),
                run_env=run_env,
                env_path=tmp_path / "absent.env",
                environ={"PELLIER_EXECUTION_RAIL": "gateway-mcp"},
            )
        )
        assert checks["service env selects the managed rail"].passed is False

    def test_process_environment_is_the_fallback(self, tmp_path: Path) -> None:
        environ = {
            "USE_AGENTCORE_RUNTIME": "true",
            "AGENTCORE_RUNTIME_ENDPOINT": RUNTIME_ARN,
        }
        checks = _by_name(
            doctor.lab3_checks(
                FakeEvidence(),
                run_env=tmp_path / "absent",
                env_path=tmp_path / "absent.env",
                environ=environ,
            )
        )
        assert checks["service env selects the managed rail"].passed is True

    def test_run_env_overrides_a_stale_backend_dotenv(self, tmp_path: Path) -> None:
        env_file = tmp_path / ".env"
        env_file.write_text(
            f"USE_AGENTCORE_RUNTIME=false\nAGENTCORE_RUNTIME_ENDPOINT={RUNTIME_ARN}\n",
            encoding="utf-8",
        )
        run_env = tmp_path / "run.env"
        run_env.write_text("USE_AGENTCORE_RUNTIME=true\n", encoding="utf-8")
        checks = _by_name(
            doctor.lab3_checks(
                FakeEvidence(), run_env=run_env, env_path=env_file, environ={}
            )
        )
        assert checks["service env selects the managed rail"].passed is True

    def test_the_pass_names_the_file_that_set_the_switch(self, tmp_path: Path) -> None:
        """Workshop hosts have no run.env; the PASS must not credit a missing file."""
        env_file = tmp_path / ".env"
        env_file.write_text(
            f"USE_AGENTCORE_RUNTIME=true\nAGENTCORE_RUNTIME_ENDPOINT={RUNTIME_ARN}\n",
            encoding="utf-8",
        )
        absent = tmp_path / "etc" / "run.env"
        checks = _by_name(
            doctor.lab3_checks(FakeEvidence(), run_env=absent, env_path=env_file, environ={})
        )
        rail = checks["service env selects the managed rail"]
        assert rail.passed is True
        assert rail.detail == str(env_file)

    def test_the_pass_names_run_env_when_run_env_set_the_switch(self, tmp_path: Path) -> None:
        env_file = tmp_path / ".env"
        env_file.write_text(f"AGENTCORE_RUNTIME_ENDPOINT={RUNTIME_ARN}\n", encoding="utf-8")
        run_env = tmp_path / "run.env"
        run_env.write_text("USE_AGENTCORE_RUNTIME=true\n", encoding="utf-8")
        checks = _by_name(
            doctor.lab3_checks(FakeEvidence(), run_env=run_env, env_path=env_file, environ={})
        )
        assert checks["service env selects the managed rail"].detail == str(run_env)

    def test_the_pass_names_the_process_environment_when_no_file_did(
        self, tmp_path: Path
    ) -> None:
        environ = {"USE_AGENTCORE_RUNTIME": "true", "AGENTCORE_RUNTIME_ENDPOINT": RUNTIME_ARN}
        checks = _by_name(
            doctor.lab3_checks(
                FakeEvidence(),
                run_env=tmp_path / "absent",
                env_path=tmp_path / "absent.env",
                environ=environ,
            )
        )
        assert checks["service env selects the managed rail"].detail == "process environment"

    def test_missing_managed_turn_names_lab3_start(self, tmp_path: Path) -> None:
        checks = _by_name(
            doctor.lab3_checks(
                FakeEvidence(),
                run_env=tmp_path / "absent",
                env_path=tmp_path / "absent.env",
                environ={},
            )
        )
        assert checks["managed tool call recorded with its build"].passed is False
        assert "lab3-start" in checks["managed tool call recorded with its build"].detail


class TestLab3ManagedBuild:
    """Lab 3's proof is the Gateway's own tool_audit row, stamped with the build.

    The Lambda writes a shopper turn's read with the turn id as its session and
    the build the Runtime reported. That row says the managed rail ran and which
    deployed build ran it.
    """

    CHECK = "managed tool call recorded with its build"

    def test_a_stamped_gateway_row_passes(self) -> None:
        evidence = FakeEvidence({"caller = 'gateway'": {
            "turn_id": "turn-theo-ticket", "deployed_fingerprint": "f" * 64}})
        check = doctor._managed_build(evidence)
        assert check.passed is True
        assert check.detail == f"turn turn-theo-ticket ran build {'f' * 12}"

    def test_a_row_without_a_build_names_the_deploy(self) -> None:
        evidence = FakeEvidence({"caller = 'gateway'": {
            "turn_id": "turn-theo-ticket", "deployed_fingerprint": None}})
        check = doctor._managed_build(evidence)
        assert check.passed is False
        assert "deploy your Task 3A change" in check.detail

    def test_no_gateway_row_names_lab3_start(self) -> None:
        check = doctor._managed_build(FakeEvidence())
        assert check.passed is False
        assert "lab3-start.sh" in check.detail

    def test_the_query_reads_only_shopper_turns(self) -> None:
        evidence = FakeEvidence()
        doctor._managed_build(evidence)
        sql = evidence.queries[0][0]
        assert "FROM pellier.tool_audit" in sql
        assert "session_id LIKE 'turn-%%'" in sql


class TestLab4:
    NAME = "credit limit passes the Cedar check"

    def test_this_checkout_has_the_policy_but_the_rule_is_unauthored(self) -> None:
        checks = _by_name(doctor.lab4_checks(FakeEvidence()))
        assert checks["Cedar policy present in policies/"].passed is True
        assert checks[self.NAME].passed is False
        assert "is unchanged" in checks[self.NAME].detail

    def _repo_with_rule(self, tmp_path: Path, body: str) -> Path:
        repo = tmp_path / "repo"
        for relative in doctor.POLICY_FILES + (doctor.CEDAR_STARTER,):
            target = repo / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO / relative, target)
        policy = repo / doctor.CEDAR_POLICY
        policy.write_text(policy.read_text(encoding="utf-8").replace(
            "unless {\n  false\n};", f"unless {{\n  {body}\n}};"), encoding="utf-8")
        return repo

    def test_a_rule_that_passes_the_matrix_passes(self, tmp_path: Path) -> None:
        repo = self._repo_with_rule(
            tmp_path, "context.input has amount_cents &&\n  context.input.amount_cents <= 10000")
        checks = _by_name(doctor.lab4_checks(FakeEvidence(), repo=repo))
        assert checks[self.NAME].passed is True
        assert "12 of 12 decisions match" in checks[self.NAME].detail

    def test_an_exclusive_limit_fails_and_says_why(self, tmp_path: Path) -> None:
        repo = self._repo_with_rule(
            tmp_path, "context.input has amount_cents && context.input.amount_cents < 10000")
        check = _by_name(doctor.lab4_checks(FakeEvidence(), repo=repo))[self.NAME]
        assert check.passed is False
        assert "excludes the limit" in check.detail

    def test_row_level_security_on_orders_and_tickets(self) -> None:
        name = "row-level security on orders and support tickets"
        both = FakeEvidence({"relrowsecurity": {"enabled": 2, "n": 2, "policies": 2}})
        assert _by_name(doctor.lab4_checks(both))[name].passed
        partial = FakeEvidence({"relrowsecurity": {"enabled": 1, "n": 2, "policies": 2}})
        assert not _by_name(doctor.lab4_checks(partial))[name].passed
        no_policy = FakeEvidence({"relrowsecurity": {"enabled": 2, "n": 2, "policies": 1}})
        assert not _by_name(doctor.lab4_checks(no_policy))[name].passed

    CREDIT = {
        "credit_id": 1, "approval_id": 3, "customer_id": "CUST-JESSICA",
        "amount_cents": 10000, "approved_cents": 10000,
        "idempotency_key": "operator-review:3:" + "a" * 32,
        "approval_status": "approved", "review_key": "operator-review:3:" + "a" * 32,
        "credit_rows": 1, "audit_rows": 1,
    }

    def test_one_credit_and_one_audit_row_for_the_key_pass(self) -> None:
        evidence = FakeEvidence({"FROM pellier.store_credits sc": dict(self.CREDIT)})
        check = doctor._credit_recorded_once(evidence)
        assert check.passed is True
        assert "operator-review:3:" in check.detail

    @pytest.mark.parametrize("change", [
        {"credit_rows": 2}, {"audit_rows": 0}, {"audit_rows": 2}, {"amount_cents": 10001},
        {"idempotency_key": "unrelated"}, {"approval_status": "pending"},
    ])
    def test_anything_but_once_for_the_approved_amount_fails(self, change) -> None:
        evidence = FakeEvidence({"FROM pellier.store_credits sc": {**self.CREDIT, **change}})
        check = doctor._credit_recorded_once(evidence)
        assert check.passed is False
        assert "credit row" in check.detail

    def test_no_credit_yet_names_the_operator_step(self) -> None:
        check = doctor._credit_recorded_once(FakeEvidence())
        assert check.passed is False
        assert "Operator" in check.detail


class TestEvidenceLifecycle:
    """The doctor borrows one connection from a shared cluster and gives it back."""

    class _Conn:
        def __init__(self) -> None:
            self.closed = False

        def close(self) -> None:
            self.closed = True

    def test_leaving_the_context_closes_the_connection(self) -> None:
        conn = self._Conn()
        with doctor.Evidence(conn=conn) as evidence:
            assert evidence.available is True
        assert conn.closed is True

    def test_closing_twice_is_harmless(self) -> None:
        conn = self._Conn()
        evidence = doctor.Evidence(conn=conn)
        evidence.close()
        evidence.close()
        assert conn.closed is True
        assert evidence.available is False

    def test_open_evidence_uses_the_public_connector(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        env_file = tmp_path / ".env"
        env_file.write_text(
            "DB_HOST=h\nDB_NAME=n\nDB_USER=u\nDB_PASSWORD=p\n", encoding="utf-8"
        )
        conn = self._Conn()
        monkeypatch.setattr(doctor.workshop_check, "connect", lambda cfg, timeout: conn)
        with doctor.open_evidence(env_file) as evidence:
            assert evidence.available is True
        assert conn.closed is True

    def test_main_returns_the_connection_before_printing(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        evidence = FakeEvidence({"information_schema": {"n": 2}})
        monkeypatch.setattr(doctor, "open_evidence", lambda env_path: evidence)
        doctor.main(["--lab", "1", "--run-env", str(tmp_path / "x")])
        assert evidence.closed is True


class TestMain:
    def test_exit_one_on_any_fail_and_every_line_is_pass_or_fail(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr(
            doctor, "open_evidence", lambda env_path: FakeEvidence({"information_schema": {"n": 2}})
        )
        code = doctor.main(["--lab", "1", "--run-env", str(tmp_path / "x")])
        out = capsys.readouterr().out
        assert code == 1
        lines = [line for line in out.splitlines() if line.startswith(("PASS", "FAIL"))]
        assert len(lines) == 2
        assert any(line.startswith("FAIL") for line in lines)
        assert "Pellier doctor: Lab 1" in out

    def test_exit_zero_when_everything_passes(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        rows = {
            "information_schema": {"n": 2},
            "FROM pellier.retrieval_receipts": {"receipt_id": 1},
        }
        monkeypatch.setattr(doctor, "open_evidence", lambda env_path: FakeEvidence(rows))
        code = doctor.main(["--lab", "1", "--run-env", str(tmp_path / "x")])
        assert code == 0
        assert "FAIL" not in capsys.readouterr().out



def _psql_says(line: str):
    def run(argv: list, **_kwargs: Any) -> Any:
        assert argv == ["psql", "--version"]
        return subprocess.CompletedProcess(argv, 0, stdout=line + "\n", stderr="")
    return run


class TestPsqlVersions:
    def test_matching_majors_print_both_versions(self) -> None:
        evidence = FakeEvidence({"SHOW server_version": {"server_version": "18.3"}})
        found = doctor.psql_versions(evidence, run=_psql_says("psql (PostgreSQL) 18.6"))
        assert found.passed is True
        assert found.detail == "psql (PostgreSQL) 18.6, server_version 18.3"

    def test_an_older_client_fails_and_names_the_package(self) -> None:
        evidence = FakeEvidence({"SHOW server_version": {"server_version": "18.3"}})
        found = doctor.psql_versions(evidence, run=_psql_says("psql (PostgreSQL) 17.6"))
        assert found.passed is False
        assert found.detail.startswith("psql (PostgreSQL) 17.6, server_version 18.3")
        assert "install postgresql18" in found.detail

    def test_a_server_version_with_a_suffix_reads_its_number(self) -> None:
        evidence = FakeEvidence({"SHOW server_version": {"server_version": "18.0 (Homebrew)"}})
        found = doctor.psql_versions(evidence, run=_psql_says("psql (PostgreSQL) 18.0 (Homebrew)"))
        assert found.passed is True and found.detail.endswith("server_version 18.0")

    def test_no_psql_fails_rather_than_passes(self) -> None:
        def missing(argv: list, **_kwargs: Any) -> Any:
            raise FileNotFoundError(2, "No such file or directory", "psql")
        found = doctor.psql_versions(FakeEvidence(), run=missing)
        assert found.passed is False and "install postgresql18" in found.detail

    def test_an_unreachable_server_fails_with_the_reason(self) -> None:
        found = doctor.psql_versions(FakeEvidence(reason="OperationalError: timeout"),
                                     run=_psql_says("psql (PostgreSQL) 18.6"))
        assert found.passed is False and "OperationalError: timeout" in found.detail

    def test_environment_mode_prints_one_line_and_exits_on_the_verdict(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        evidence = FakeEvidence({"SHOW server_version": {"server_version": "18.3"}})
        monkeypatch.setattr(doctor, "open_evidence", lambda env_path: evidence)
        monkeypatch.setattr(doctor.subprocess, "run", _psql_says("psql (PostgreSQL) 17.6"))
        assert doctor.main(["--environment"]) == 1
        out = capsys.readouterr().out.splitlines()
        assert len(out) == 1 and out[0].startswith("psql (PostgreSQL) 17.6, server_version 18.3")
        assert evidence.closed is True

    def test_a_run_without_a_lab_or_the_environment_is_refused(self) -> None:
        with pytest.raises(SystemExit):
            doctor.main([])


BASH = shutil.which("bash")
CURL = shutil.which("curl")

# A value that executes if the file is sourced instead of parsed. The canary
# path is substituted per test.
CANARY_LINE = "DB_PASSWORD=p$(touch {canary})a(b)`true`"


def _extract_shell_functions(script: Path, *names: str) -> str:
    """Return the named shell functions verbatim, so tests run the real code."""
    source = script.read_text(encoding="utf-8")
    out = []
    for name in names:
        start = source.index(f"{name}() {{")
        end = source.index("\n}\n", start) + len("\n}\n")
        out.append(source[start:end])
    return "\n".join(out)


def _run_upsert(tmp_path: Path, script: Path, target: Path, key: str, value: str) -> int:
    """Run the script's own ``_upsert_env`` against ``target``."""
    body = _extract_shell_functions(script, "_env_target_mode", "_upsert_env")
    program = f'set -uo pipefail\n{body}\n_upsert_env "$1" "$2" "$3"\n'
    result = subprocess.run(
        [BASH, "-c", program, "--", str(target), key, value],
        capture_output=True,
        text=True,
        cwd=str(tmp_path),
    )
    return result.returncode


# A run of these scripts must depend only on the scratch repo it is pointed at.
# Another test in the same session can leave an AGENTCORE_* or PELLIER_* value
# in os.environ, and the scripts read the process environment.
_SCRUBBED_PREFIXES = ("AGENTCORE_", "PELLIER_", "USE_AGENTCORE", "DB_", "COGNITO_")


def _clean_env(**overrides: str) -> Dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(_SCRUBBED_PREFIXES)
    }
    env.update(overrides)
    return env


def _stub_path(tmp_path: Path) -> str:
    """A PATH prefix with inert systemctl, sudo, and psql stubs."""
    stubs = tmp_path / "stubs"
    stubs.mkdir(exist_ok=True)
    (stubs / "systemctl").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (stubs / "sudo").write_text(
        '#!/bin/sh\nwhile [ "${1#-}" != "$1" ]; do shift; done\nexec "$@"\n', encoding="utf-8"
    )
    # POSIX sh only: the log line must not depend on a bash-only expansion.
    (stubs / "psql").write_text(
        '#!/bin/sh\nprintf "%s\\n" "$*" >> "$PSQL_LOG"\nexit 0\n',
        encoding="utf-8",
    )
    for stub in stubs.iterdir():
        stub.chmod(0o755)
    return f"{stubs}:{os.environ.get('PATH', '')}"


@pytest.mark.skipif(BASH is None, reason="bash not available")
class TestLabEntryPoints:
    """The scripts WP1 aliases as workshop-start, lab3-start, and doctor."""

    SCRIPTS = ("scripts/workshop-start.sh", "scripts/lab3-start.sh")
    BASH4_ONLY = re.compile(r"\$\{[A-Za-z_]+(,,|\^\^|@Q)\}|declare -A|mapfile|readarray")

    @pytest.mark.parametrize("relative", SCRIPTS)
    def test_parses_under_the_room_bash(self, relative: str) -> None:
        result = subprocess.run([BASH, "-n", str(REPO / relative)], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr

    @pytest.mark.parametrize("relative", SCRIPTS)
    def test_uses_no_bash_four_only_expansions(self, relative: str) -> None:
        source = (REPO / relative).read_text(encoding="utf-8")
        assert not self.BASH4_ONLY.search(source)

    @pytest.mark.parametrize("relative", SCRIPTS)
    def test_a_dotenv_value_is_data_and_never_executed(
        self, relative: str, tmp_path: Path
    ) -> None:
        """A password with `$(...)` in it must not run when the script loads it."""
        repo = tmp_path / "repo"
        (repo / "pellier" / "backend" / "services").mkdir(parents=True)
        canary = tmp_path / "canary"
        (repo / ".env").write_text(
            "DB_HOST=h\nDB_NAME=n\nDB_USER=u\n"
            + CANARY_LINE.format(canary=canary)
            + "\n",
            encoding="utf-8",
        )
        # No healthy backend and no managed resources, so both scripts stop
        # early. The dotenv load happens first either way.
        result = subprocess.run(
            [BASH, str(REPO / relative)],
            capture_output=True,
            text=True,
            env=_clean_env(
                PELLIER_REPO=str(repo),
                PELLIER_RUN_ENV=str(tmp_path / "run.env"),
                HEALTH_URL=(tmp_path / "absent.json").as_uri(),
                PATH=_stub_path(tmp_path),
            ),
        )
        assert not canary.exists(), f"{relative} executed a dotenv value"
        assert result.returncode == 1, result.stdout + result.stderr


def _rail_target(script: Path, run_env: Path, env_file: Path, explicit: str) -> str:
    """Run lab3-start.sh's own ``_rail_target``."""
    body = _extract_shell_functions(script, "_rail_target")
    program = f'set -uo pipefail\n{body}\n_rail_target "$1" "$2" "$3"\n'
    result = subprocess.run(
        [BASH, "-c", program, "--", str(run_env), str(env_file), explicit],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@pytest.mark.skipif(BASH is None, reason="bash not available")
class TestRailTarget:
    """Where lab3-start.sh writes USE_AGENTCORE_RUNTIME=true."""

    SCRIPT = REPO / "scripts" / "lab3-start.sh"

    def test_a_host_without_etc_pellier_writes_the_repo_env(self, tmp_path: Path) -> None:
        """Workshop Studio hosts: no /etc/pellier, so no warning and no fallback."""
        env_file = tmp_path / ".env"
        run_env = tmp_path / "etc" / "pellier" / "run.env"
        assert _rail_target(self.SCRIPT, run_env, env_file, "") == str(env_file)

    def test_a_host_with_etc_pellier_keeps_run_env(self, tmp_path: Path) -> None:
        (tmp_path / "etc" / "pellier").mkdir(parents=True)
        run_env = tmp_path / "etc" / "pellier" / "run.env"
        assert _rail_target(self.SCRIPT, run_env, tmp_path / ".env", "") == str(run_env)

    def test_an_explicit_run_env_is_honoured(self, tmp_path: Path) -> None:
        run_env = tmp_path / "missing" / "run.env"
        assert _rail_target(self.SCRIPT, run_env, tmp_path / ".env", str(run_env)) == str(
            run_env
        )


@pytest.mark.skipif(BASH is None, reason="bash not available")
class TestEnvUpsert:
    """Rewriting an env file must not widen its mode or lose its other keys."""

    SCRIPTS = ("scripts/lab3-start.sh",)

    @pytest.mark.parametrize("relative", SCRIPTS)
    def test_a_six_hundred_target_stays_six_hundred(
        self, relative: str, tmp_path: Path
    ) -> None:
        """bootstrap-labs.sh creates the repo .env 0600; it holds DB_PASSWORD."""
        target = tmp_path / ".env"
        target.write_text("DB_PASSWORD=s3cret\nCOGNITO_CLIENT_SECRET=shh\n", encoding="utf-8")
        target.chmod(0o600)
        assert _run_upsert(tmp_path, REPO / relative, target, "PELLIER_EXAMPLE", "run-a") == 0
        assert oct(target.stat().st_mode & 0o777) == "0o600"
        body = target.read_text(encoding="utf-8")
        assert "DB_PASSWORD=s3cret" in body
        assert "COGNITO_CLIENT_SECRET=shh" in body
        assert "PELLIER_EXAMPLE=run-a" in body

    @pytest.mark.parametrize("relative", SCRIPTS)
    def test_a_new_file_is_owner_only(self, relative: str, tmp_path: Path) -> None:
        target = tmp_path / "sub" / "run.env"
        assert _run_upsert(tmp_path, REPO / relative, target, "PELLIER_EXAMPLE", "run-a") == 0
        assert oct(target.stat().st_mode & 0o777) == "0o600"

    @pytest.mark.parametrize("relative", SCRIPTS)
    def test_an_existing_mode_is_preserved(self, relative: str, tmp_path: Path) -> None:
        target = tmp_path / "run.env"
        target.write_text("KEEP=1\n", encoding="utf-8")
        target.chmod(0o640)
        assert _run_upsert(tmp_path, REPO / relative, target, "PELLIER_EXAMPLE", "run-a") == 0
        assert oct(target.stat().st_mode & 0o777) == "0o640"

    @pytest.mark.parametrize("relative", SCRIPTS)
    def test_the_export_form_of_the_key_is_replaced_too(
        self, relative: str, tmp_path: Path
    ) -> None:
        """The shared dotenv parser accepts `export KEY=`, so a stale one wins."""
        target = tmp_path / "run.env"
        target.write_text(
            "export USE_AGENTCORE_RUNTIME=false\nOTHER=keep\n", encoding="utf-8"
        )
        assert (
            _run_upsert(tmp_path, REPO / relative, target, "USE_AGENTCORE_RUNTIME", "true") == 0
        )
        body = target.read_text(encoding="utf-8")
        assert "false" not in body
        assert body.count("USE_AGENTCORE_RUNTIME") == 1
        assert "OTHER=keep" in body

    @pytest.mark.parametrize("relative", SCRIPTS)
    def test_an_unreadable_target_fails_instead_of_truncating(
        self, relative: str, tmp_path: Path
    ) -> None:
        if os.geteuid() == 0:
            pytest.skip("root reads every file")
        target = tmp_path / ".env"
        target.write_text("DB_PASSWORD=s3cret\n", encoding="utf-8")
        target.chmod(0o000)
        try:
            assert _run_upsert(tmp_path, REPO / relative, target, "K", "v") != 0
            target.chmod(0o600)
            assert target.read_text(encoding="utf-8") == "DB_PASSWORD=s3cret\n"
        finally:
            target.chmod(0o600)


@pytest.mark.skipif(BASH is None, reason="bash not available")
class TestLab3Start:
    def test_it_refuses_without_both_managed_resources(self, tmp_path: Path) -> None:
        """No Gateway and no Runtime ARN: the switch must not be written at all."""
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / ".env").write_text("DB_HOST=h\n", encoding="utf-8")
        run_env = tmp_path / "run.env"
        result = subprocess.run(
            [BASH, str(REPO / "scripts/lab3-start.sh")],
            capture_output=True,
            text=True,
            env=_clean_env(
                PELLIER_REPO=str(repo),
                PELLIER_RUN_ENV=str(run_env),
                PATH=_stub_path(tmp_path),
            ),
        )
        assert result.returncode == 1
        assert "AGENTCORE_GATEWAY_URL" in result.stderr
        assert "AGENTCORE_RUNTIME_ENDPOINT" in result.stderr
        assert "Refusing to switch rails" in result.stderr
        assert not run_env.exists(), "the rail switch was written despite the refusal"

    def test_an_unvalidated_receipt_stops_before_the_switch(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / ".env").write_text(
            "AGENTCORE_GATEWAY_URL=https://gw.example/mcp\n"
            "AGENTCORE_RUNTIME_ENDPOINT=arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/x\n"
            "AGENTCORE_OPERATOR_RUNTIME_ENDPOINT=arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/staff\n",
            encoding="utf-8",
        )
        run_env = tmp_path / "run.env"
        result = subprocess.run(
            [BASH, str(REPO / "scripts/lab3-start.sh")],
            capture_output=True,
            text=True,
            env=_clean_env(
                PELLIER_REPO=str(repo),
                PELLIER_RUN_ENV=str(run_env),
                AGENTCORE_MANAGED_OUTPUT_JSON=str(tmp_path / "absent.json"),
                PATH=_stub_path(tmp_path),
            ),
        )
        assert result.returncode == 1
        assert "receipt" in result.stderr.lower()
        assert not run_env.exists()

    def test_it_names_no_variable_the_backend_does_not_read(self) -> None:
        """resolve_rail reads USE_AGENTCORE_RUNTIME; no key names a rail."""
        source = (REPO / "scripts/lab3-start.sh").read_text(encoding="utf-8")
        assert "PELLIER_EXECUTION_RAIL" not in source
        assert "USE_AGENTCORE_RUNTIME" in source

    def test_a_failed_proof_names_what_was_written_and_how_to_revert(self) -> None:
        """Minor 4 is accepted, so the message must carry the participant out."""
        source = (REPO / "scripts/lab3-start.sh").read_text(encoding="utf-8")
        marker = source.index("_revert_hint()")
        body = source[marker : source.index("\n}\n", marker)]
        # What was written is named, and the way back is the one command, never a hand edit.
        assert "USE_AGENTCORE_RUNTIME=true" in body
        assert "uv run scripts/lab_run.py local" in body
        assert "USE_AGENTCORE_RUNTIME=false" not in body
        assert "systemctl restart pellier" not in body


@pytest.mark.skipif(BASH is None or CURL is None, reason="bash and curl required")
class TestWorkshopStart:
    """One command checks the box before Lab 1 and touches no table."""

    MEMORY_OK = "Theo's AgentCore Memory holds 2 preference records for Lab 3"
    MEMORY_MISSING = ("Facilitator: Theo's AgentCore Memory has no preference records, so Lab "
                      "3's Memory finding will fail.")

    RUNTIMES_OK = ("ok\tAgentCore Runtime pellier_orchestrator: READY on platform V1\n"
                   "ok\tAgentCore Runtime pellier_operator: READY on platform V1")
    RUNTIME_V2 = ("Facilitator: AgentCore Runtime pellier_operator: platform V2, not the pinned "
                  "V1. Fix: redeploy")

    MODELS_OK = ("ok\tBedrock Claude Opus 5.5 answers (global.anthropic.claude-opus-5-5)\n"
                 "ok\tBedrock Claude Sonnet 5.5 answers (global.anthropic.claude-sonnet-5-5)")
    OPUS_SILENT = ("Facilitator: Bedrock Claude Opus 5.5 does not answer "
                   "(global.anthropic.claude-opus-5-5): AccessDeniedException. Fix: ")

    def _run(self, tmp_path: Path, health_body: Optional[str], memory_line: str = MEMORY_OK,
             memory_exit: int = 0, runtimes: str = RUNTIMES_OK, runtimes_exit: int = 0,
             runtimes_stderr: str = "", readiness_record: bool = True,
             models: str = MODELS_OK, models_exit: int = 0) -> Any:
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / ".env").write_text("DB_HOST=h\nDB_NAME=n\nDB_USER=u\n", encoding="utf-8")
        health = tmp_path / "health.json"
        if health_body is not None:
            health.write_text(health_body, encoding="utf-8")
        psql_log = tmp_path / "psql.log"
        # The Memory and Runtime reads are AWS; everything else runs the real doctor.
        python = tmp_path / "python-memory-stub"
        python.write_text(
            '#!/bin/sh\nfor arg in "$@"; do\n  if [ "$arg" = "--memory" ]; then\n'
            '    printf "%s\\n" "$MEMORY_LINE"; exit "$MEMORY_EXIT"\n  fi\n'
            '  if [ "$arg" = "--runtimes" ]; then\n    printf "%s\\n" "$RUNTIMES_LINES"\n'
            '    if [ -n "$RUNTIMES_STDERR" ]; then printf "%s\\n" "$RUNTIMES_STDERR" >&2; fi\n'
            '    exit "$RUNTIMES_EXIT"\n  fi\n'
            '  if [ "$arg" = "--models" ]; then\n    printf "%s\\n" "$MODELS_LINES"\n'
            '    exit "$MODELS_EXIT"\n  fi\ndone\n'
            f'exec "{sys.executable}" "$@"\n', encoding="utf-8")
        python.chmod(0o755)
        result = subprocess.run(
            [BASH, str(REPO / "scripts/workshop-start.sh"), "anna"],
            capture_output=True,
            text=True,
            timeout=120,
            env=_clean_env(
                PELLIER_REPO=str(repo),
                HEALTH_URL=health.as_uri(),
                PSQL_LOG=str(psql_log),
                PATH=_stub_path(tmp_path),
                PELLIER_PYTHON=str(python),
                MEMORY_LINE=memory_line,
                MEMORY_EXIT=str(memory_exit),
                RUNTIMES_LINES=runtimes,
                RUNTIMES_EXIT=str(runtimes_exit),
                RUNTIMES_STDERR=runtimes_stderr,
                MODELS_LINES=models,
                MODELS_EXIT=str(models_exit),
                PELLIER_READINESS_RECORD="1" if readiness_record else "",
            ),
        )
        return result, psql_log

    @staticmethod
    def _plain(text: str) -> str:
        return re.sub(r"\x1b\[[0-9;]*m", "", text)

    def test_each_runtime_on_v1_is_reported(self, tmp_path: Path) -> None:
        result, _ = self._run(tmp_path, '{"status": "healthy"}')
        out = self._plain(result.stdout)
        assert "+ OK    AgentCore Runtime pellier_orchestrator: READY on platform V1" in out
        assert "+ OK    AgentCore Runtime pellier_operator: READY on platform V1" in out

    def test_a_runtime_off_v1_is_a_facilitator_warning_and_lab_one_can_still_start(
        self, tmp_path: Path,
    ) -> None:
        lines = ("ok\tAgentCore Runtime pellier_orchestrator: READY on platform V1\n"
                 f"warn\t{self.RUNTIME_V2}")
        result, _ = self._run(tmp_path, '{"status": "healthy"}', runtimes=lines, runtimes_exit=1)
        out = self._plain(result.stdout)
        assert result.returncode == 0, result.stdout + result.stderr
        assert f"- WARN  {self.RUNTIME_V2}" in out
        assert "Ready for Lab 1" in out

    def test_a_crashed_runtime_read_cannot_confirm_v1_and_says_why(self, tmp_path: Path) -> None:
        result, _ = self._run(tmp_path, '{"status": "healthy"}', runtimes="", runtimes_exit=1,
                              runtimes_stderr=("Traceback (most recent call last):\n"
                                               "ModuleNotFoundError: No module named 'boto3'"))
        out = self._plain(result.stdout)
        assert result.returncode == 0, result.stdout + result.stderr
        assert ("- WARN  Facilitator: AgentCore Runtime platform check did not finish: "
                "ModuleNotFoundError: No module named 'boto3'") in out

    def test_a_warning_on_stderr_does_not_unconfirm_two_good_runtimes(
        self, tmp_path: Path,
    ) -> None:
        result, _ = self._run(tmp_path, '{"status": "healthy"}',
                              runtimes_stderr="DeprecationWarning: datetime.utcnow() is deprecated")
        out = self._plain(result.stdout)
        assert "+ OK    AgentCore Runtime pellier_operator: READY on platform V1" in out
        assert "platform check did not finish" not in out

    def test_a_participant_run_skips_the_runtime_check(self, tmp_path: Path) -> None:
        result, _ = self._run(tmp_path, '{"status": "healthy"}', readiness_record=False)
        out = self._plain(result.stdout)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "AgentCore Runtime pellier_" not in out, "only the readiness record reads it"
        assert "Ready for Lab 1" in out

    def test_each_bedrock_model_that_answers_is_reported(self, tmp_path: Path) -> None:
        result, _ = self._run(tmp_path, '{"status": "healthy"}')
        out = self._plain(result.stdout)
        assert "+ OK    Bedrock Claude Opus 5.5 answers (global.anthropic.claude-opus-5-5)" in out
        assert "+ OK    Bedrock Claude Sonnet 5.5 answers" in out

    def test_a_silent_model_is_a_facilitator_warning_and_lab_one_can_still_start(
        self, tmp_path: Path,
    ) -> None:
        lines = f"warn\t{self.OPUS_SILENT}ask\nok\tBedrock Cohere Rerank v3.5 answers (r)"
        result, _ = self._run(tmp_path, '{"status": "healthy"}', models=lines, models_exit=1)
        out = self._plain(result.stdout)
        assert result.returncode == 0, result.stdout + result.stderr
        assert f"- WARN  {self.OPUS_SILENT}ask" in out
        assert "+ OK    Bedrock Cohere Rerank v3.5 answers (r)" in out
        assert "Ready for Lab 1" in out

    def test_a_model_check_that_prints_nothing_cannot_confirm_the_models(
        self, tmp_path: Path,
    ) -> None:
        result, _ = self._run(tmp_path, '{"status": "healthy"}', models="", models_exit=1)
        out = self._plain(result.stdout)
        assert ("- WARN  Facilitator: Bedrock model check did not finish: it printed nothing"
                in out)

    def test_a_participant_run_skips_the_model_check(self, tmp_path: Path) -> None:
        result, _ = self._run(tmp_path, '{"status": "healthy"}', readiness_record=False)
        out = self._plain(result.stdout)
        assert "Bedrock Claude" not in out, "only the readiness record calls the models"
        assert "Ready for Lab 1" in out

    def test_a_runtime_read_that_prints_nothing_cannot_confirm_v1(self, tmp_path: Path) -> None:
        result, _ = self._run(tmp_path, '{"status": "healthy"}', runtimes="", runtimes_exit=1)
        out = self._plain(result.stdout)
        assert ("- WARN  Facilitator: AgentCore Runtime platform check did not finish: "
                "it printed nothing") in out

    def test_theos_memory_is_checked_and_reported(self, tmp_path: Path) -> None:
        result, _ = self._run(tmp_path, '{"status": "healthy"}')
        assert f"+ OK    {self.MEMORY_OK}" in result.stdout.replace("\x1b[32m", "").replace(
            "\x1b[0m", "")

    def test_missing_memory_is_a_facilitator_warning_and_lab_one_can_still_start(
        self, tmp_path: Path,
    ) -> None:
        result, _ = self._run(tmp_path, '{"status": "healthy"}', self.MEMORY_MISSING, 1)
        assert result.returncode == 0, result.stdout + result.stderr
        assert self.MEMORY_MISSING in result.stdout
        assert "Ready for Lab 1" in result.stdout

    def test_a_healthy_backend_is_ready_for_lab_one(self, tmp_path: Path) -> None:
        result, psql_log = self._run(tmp_path, '{"status": "healthy"}')
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Ready for Lab 1" in result.stdout
        logged = psql_log.read_text(encoding="utf-8").splitlines() if psql_log.exists() else []
        assert logged == ["--version"], "workshop-start ran psql for more than its version"

    def test_an_unhealthy_backend_fails_loudly(self, tmp_path: Path) -> None:
        result, _ = self._run(tmp_path, None)
        assert result.returncode == 1
        assert "start-backend" in result.stderr


class TestManagedCatalogsAgree:
    """Lab 3A, checked from source before anything is deployed.

    The mismatch this catches does not look like a failure in the room. An
    unpublished read is left out of the Support agent, which tells Theo it
    can't look up his tickets here: a turn that works and answers nothing.
    Naming the outstanding step beats letting them read a trace.
    """

    def _check(self, monkeypatch, *, published, managed, bound):
        monkeypatch.setattr(doctor.lab3_check, "source_catalog",
                            lambda: (frozenset(published), tuple(managed), frozenset(bound)))
        return doctor._managed_catalogs_agree()

    def test_an_unpublished_read_names_the_publication_step(self, monkeypatch):
        check = self._check(
            monkeypatch,
            published={"get_return_policy"},
            managed=("get_return_policy", "get_tickets"),
            bound=set(),
        )
        assert not check.passed
        assert "get_tickets is not published" in check.detail
        assert "Gateway - published tools" in check.detail

    def test_a_staff_only_tool_on_the_support_agent_fails(self, monkeypatch):
        check = self._check(
            monkeypatch,
            published={"get_orders", "get_return_policy", "get_tickets", "give_store_credit"},
            managed=("get_orders", "get_return_policy", "get_tickets", "give_store_credit"),
            bound={"get_orders", "get_tickets"},
        )
        assert not check.passed
        assert "names give_store_credit: publishing does not permit every agent" in check.detail

    def test_an_unbound_read_is_its_own_failure(self, monkeypatch):
        """Published and reachable is not enough: the caller must be bound."""
        check = self._check(
            monkeypatch,
            published={"get_orders", "get_return_policy", "get_tickets"},
            managed=("get_orders", "get_return_policy", "get_tickets"),
            bound=set(),
        )
        assert not check.passed
        assert "take a customer_id and are not bound to the caller" in check.detail
        assert "SUPPORT_CALLER_BOUND_TOOLS" in check.detail

    def test_a_missing_read_is_its_own_failure(self, monkeypatch):
        """Published and bound is not enough: the agent must ask for the reads."""
        check = self._check(
            monkeypatch,
            published={"get_orders", "get_return_policy", "get_tickets", "ask_a_person"},
            managed=("get_return_policy", "ask_a_person"),
            bound={"get_orders", "get_tickets"},
        )
        assert not check.passed
        assert "Theo's household request needs get_orders and get_tickets" in check.detail
        assert "which of the nine tools take a customer_id?" in check.detail

    def test_both_builds_done_passes_with_the_published_count(self, monkeypatch):
        published = {"search_products", "browse_department", "compare_products", "check_stock",
                     "get_orders", "get_return_policy", "get_tickets", "give_store_credit",
                     "ask_a_person"}
        check = self._check(
            monkeypatch,
            published=published,
            managed=("get_orders", "get_return_policy", "get_tickets", "ask_a_person"),
            bound={"get_orders", "get_tickets"},
        )
        assert check.passed
        assert check.detail == (
            "9 of 9 tools published, get_tickets among them; the Support agent asks for "
            "get_orders, get_return_policy, get_tickets and ask_a_person; get_orders and "
            "get_tickets bound to the signed-in caller")

    def test_an_unreadable_catalog_fails_rather_than_crashes(self, monkeypatch):
        """The doctor runs when things are broken. It must not be one of them."""
        def boom():
            raise ModuleNotFoundError("gateway_tool_schemas")

        monkeypatch.setattr(doctor.lab3_check, "source_catalog", boom)
        check = doctor._managed_catalogs_agree()
        assert not check.passed
        assert "could not read the catalogs" in check.detail


# ---------------------------------------------------------------------------
# --memory: Theo's remembered preferences, read once and never seeded
# ---------------------------------------------------------------------------


class TestTheosMemory:
    """Lab 3's Memory finding reads Theo's preference records; the box should hold them first."""

    def test_records_present_pass_with_the_count(self):
        check = doctor.memory_ready(lambda: [{"record_id": "mem-1", "preference": "stoneware"},
                                             {"record_id": "mem-2", "preference": "linen"}])
        assert check.passed
        assert check.detail == "Theo's AgentCore Memory holds 2 preference records for Lab 3"

    def test_no_records_is_a_facilitator_issue_and_nothing_is_seeded(self):
        calls = []

        def read():
            calls.append("read")
            return []

        check = doctor.memory_ready(read)
        assert not check.passed
        assert check.detail.startswith("Facilitator: Theo's AgentCore Memory has no preference "
                                       "records")
        assert "scripts/deploy/seed_agentcore_memory.py" in check.detail
        assert calls == ["read"], "one read, no retry and no seeding"

    def test_an_unreadable_memory_names_the_error(self):
        def read():
            raise RuntimeError("AGENTCORE_MEMORY_ID is not configured")

        check = doctor.memory_ready(read)
        assert not check.passed
        assert "could not be read (RuntimeError: AGENTCORE_MEMORY_ID is not configured)" in (
            check.detail)

    def test_a_slow_read_is_cut_off_rather_than_waited_for(self):
        import time

        started = time.monotonic()
        check = doctor.memory_ready(lambda: time.sleep(5) or [], timeout=0.2)
        assert time.monotonic() - started < 2
        assert not check.passed
        assert "did not answer within 0.2 s" in check.detail

    def test_the_flag_prints_one_line_and_sets_the_exit_status(self, monkeypatch, capsys):
        monkeypatch.setattr(doctor, "read_theo_preferences", lambda: [])
        assert doctor.main(["--memory"]) == 1
        assert capsys.readouterr().out.startswith("Facilitator: Theo's AgentCore Memory")


# ---------------------------------------------------------------------------
# --runtimes: every AgentCore Runtime on the pinned platform, V1
# ---------------------------------------------------------------------------


def _runtime_arn(runtime_id: str) -> str:
    # Joined so no tracked line carries an ARN prefix or an account ID.
    return ":".join(("arn", "aws", "bedrock-agentcore", "us-east-1", "<account>",
                      f"runtime/{runtime_id}"))


class TestRuntimePlatform:
    """The owner pins every Runtime to V1 until AWS retires it (2026-11-11).

    Readiness must confirm V1: a runtime off V1 makes the box not ready, with the fix, and
    so does a version that cannot be read.
    """

    SHOPPER = _runtime_arn("pellier_orchestrator-a1")
    STAFF = _runtime_arn("pellier_operator-b2")
    ENV = {"AGENTCORE_RUNTIME_ENDPOINT": SHOPPER, "AGENTCORE_OPERATOR_RUNTIME_ENDPOINT": STAFF}

    @staticmethod
    def _body(name: str, status: str = "READY", platform: Optional[str] = "V1") -> Dict[str, Any]:
        body: Dict[str, Any] = {"agentRuntimeName": name, "status": status}
        if platform is not None:
            body["platformVersion"] = platform
        return body

    def _checks(self, bodies: Dict[str, Any], env: Optional[Dict[str, str]] = None):
        reads = []

        def read(arn: str) -> Dict[str, Any]:
            reads.append(arn)
            body = bodies[arn]
            if isinstance(body, Exception):
                raise body
            return body

        return doctor.runtime_platform_checks(self.ENV if env is None else env, read), reads

    def test_both_runtimes_ready_on_v1_pass(self):
        checks, reads = self._checks({self.SHOPPER: self._body("pellier_orchestrator"),
                                      self.STAFF: self._body("pellier_operator")})
        assert [c.detail for c in checks] == [
            "AgentCore Runtime pellier_orchestrator: READY on platform V1",
            "AgentCore Runtime pellier_operator: READY on platform V1",
        ]
        assert all(c.passed for c in checks)
        assert reads == [self.SHOPPER, self.STAFF], "the shopper and the staff Runtime, once each"

    def test_a_v2_runtime_is_not_ready_and_names_the_fix(self):
        checks, _ = self._checks({self.SHOPPER: self._body("pellier_orchestrator"),
                                  self.STAFF: self._body("pellier_operator", platform="V2")})
        staff = checks[1]
        assert not staff.passed
        assert staff.detail == ("Facilitator: AgentCore Runtime pellier_operator: platform V2, "
                                f"not the pinned V1. Fix: {doctor.REDEPLOY_ON_V1}")
        assert "PELLIER_RUNTIME_PLATFORM_VERSION" in doctor.REDEPLOY_ON_V1
        assert "scripts/deploy/deploy_all.sh" in doctor.REDEPLOY_ON_V1

    def test_a_runtime_that_is_not_ready_is_not_ready(self):
        checks, _ = self._checks({self.SHOPPER: self._body("pellier_orchestrator", "UPDATING"),
                                  self.STAFF: self._body("pellier_operator")})
        assert not checks[0].passed
        assert checks[0].detail == ("Facilitator: AgentCore Runtime pellier_orchestrator: "
                                    "status UPDATING, not READY")

    def test_a_missing_platform_version_is_never_taken_for_v1(self):
        checks, _ = self._checks({self.SHOPPER: self._body("pellier_orchestrator", platform=None),
                                  self.STAFF: self._body("pellier_operator")})
        assert not checks[0].passed
        assert checks[0].detail == ("Facilitator: AgentCore Runtime pellier_orchestrator: could "
                                    "not read the platform version (the response has no "
                                    "platformVersion)")

    def test_a_failed_read_is_not_ready_and_named_by_the_runtime(self):
        checks, _ = self._checks({self.SHOPPER: self._body("pellier_orchestrator"),
                                  self.STAFF: RuntimeError("AccessDeniedException")})
        assert not checks[1].passed
        assert checks[1].detail == ("Facilitator: AgentCore Runtime pellier_operator: could not "
                                    "read the platform version (RuntimeError: "
                                    "AccessDeniedException)")

    def test_a_box_without_a_runtime_arn_is_not_ready_and_reads_nothing_for_it(self):
        checks, reads = self._checks({self.SHOPPER: self._body("pellier_orchestrator")},
                                     env={"AGENTCORE_RUNTIME_ENDPOINT": self.SHOPPER})
        assert reads == [self.SHOPPER]
        assert not checks[1].passed
        assert checks[1].detail == ("Facilitator: AgentCore Runtime pellier_operator: could not "
                                    "read the platform version "
                                    "(AGENTCORE_OPERATOR_RUNTIME_ENDPOINT is not set)")

    def test_the_pin_is_the_renderers(self):
        source = (REPO / "scripts" / "deploy" / "render_agentcore_project.py").read_text()
        pinned = re.search(r'^PINNED_RUNTIME_PLATFORM = "(V\d)"$', source, re.MULTILINE)
        assert pinned, "render_agentcore_project.py names PINNED_RUNTIME_PLATFORM"
        assert doctor.PINNED_RUNTIME_PLATFORM == pinned.group(1) == "V1"

    def test_the_raw_read_keeps_the_field_an_older_botocore_drops(self):
        boto3 = pytest.importorskip("boto3")
        from botocore.awsrequest import AWSResponse

        class Raw:
            def __init__(self, data: bytes) -> None:
                self._data = data

            def stream(self, **_: Any):
                yield self._data

        body = (b'{"agentRuntimeName": "pellier_operator", "agentRuntimeId": "pellier_operator-b2",'
                b' "status": "READY", "platformVersion": "V1"}')
        client = boto3.client("bedrock-agentcore-control", region_name="us-east-1",
                              aws_access_key_id="testing", aws_secret_access_key="testing")
        sent = []

        def answer(request: Any, **_: Any) -> AWSResponse:
            sent.append(request.url)
            return AWSResponse(request.url, 200, {"Content-Type": "application/json"}, Raw(body))

        client.meta.events.register("before-send.bedrock-agentcore-control.GetAgentRuntime",
                                    answer)
        raw = doctor.read_runtime_raw(self.STAFF, client=client)
        assert raw["platformVersion"] == "V1" and raw["status"] == "READY"
        assert sent and sent[0].endswith("/runtimes/pellier_operator-b2/")

    def test_the_flag_prints_one_tab_separated_line_per_runtime(self, monkeypatch, capsys):
        monkeypatch.setattr(doctor, "read_runtime_raw", lambda arn: (
            self._body("pellier_orchestrator") if arn == self.SHOPPER
            else self._body("pellier_operator", platform="V2")))
        for key, value in self.ENV.items():
            monkeypatch.setenv(key, value)
        assert doctor.main(["--runtimes", "--env", "/nonexistent/.env"]) == 1
        lines = capsys.readouterr().out.splitlines()
        assert lines[0] == "ok\tAgentCore Runtime pellier_orchestrator: READY on platform V1"
        assert lines[1].startswith("warn\tFacilitator: AgentCore Runtime pellier_operator: "
                                   "platform V2, not the pinned V1. Fix: ")

    def test_only_the_facilitator_readiness_check_runs_it(self):
        call = re.compile(r"workshop_doctor\.py[\"' ,]+--runtimes")

        def calls_it(path: Path) -> bool:
            return any(call.search(line) for line in path.read_text(errors="ignore").splitlines()
                       if not line.lstrip().startswith("#"))

        callers = sorted(
            str(path.relative_to(REPO)) for path in (REPO / "scripts").rglob("*")
            if path.is_file() and path.suffix in {".sh", ".py"}
            and path.name != "workshop_doctor.py" and calls_it(path)
        )
        assert callers == ["scripts/workshop-start.sh"], (
            "the V1 check belongs to the facilitator's readiness record only: never a gate that "
            "fails the stack, a deploy or a lab command")


# ---------------------------------------------------------------------------
# --models: the four Bedrock models the workshop runs on answer, and the editorial
# agents use Opus 5.5 rather than bootstrap's silent Sonnet fallback (owner, 2026-11-25)
# ---------------------------------------------------------------------------


class TestBedrockModels:
    """Readiness proves Opus 5.5, Sonnet 5.5, Rerank 3.5 and Embed v4 answer.

    Bootstrap's health gate already fails the stack without Sonnet, Rerank or Embed, but it
    lets Sonnet stand in for a denied Opus. Readiness must see that, so a box whose Catalog
    and Support agents would not run on Opus 5.5 is not ready, with the reason and the fix.
    The settings are not enough: recheck_model_access.sh saves Opus 5.5 before it restarts
    Pellier, so readiness also reads the model the running backend loaded.
    """

    OPUS = "global.anthropic.claude-opus-5-5"
    SONNET = "global.anthropic.claude-sonnet-5-5"

    def _checks(self, failing: Optional[Dict[str, Any]] = None,
                env: Optional[Dict[str, str]] = None, loaded: Optional[bool] = True):
        failing = failing or {}
        probed = []

        def probe(model: Dict[str, Any]):
            name = model["name"]
            probed.append(name)
            outcome = failing.get(name)
            if isinstance(outcome, Exception):
                raise outcome
            first = model.get("model_id") or model["model_id_variants"][0]
            return (outcome is None, first, outcome or "")

        env = {"BEDROCK_OPUS_MODEL": self.OPUS} if env is None else env
        return doctor.bedrock_model_checks(env, probe, loaded=lambda: loaded), probed

    def test_the_four_workshop_models_are_the_ones_checked(self):
        ids = []
        for model in doctor.readiness_models():
            ids.append(model.get("model_id") or model["model_id_variants"][0])
        assert ids == [self.OPUS, self.SONNET, "cohere.rerank-v3-5:0", "us.cohere.embed-v4:0"]

    def test_all_four_answering_with_opus_configured_is_ready(self):
        checks, probed = self._checks()
        assert all(check.passed for check in checks), [c.detail for c in checks]
        assert probed == ["Claude Opus 5.5", "Claude Sonnet", "Cohere Rerank v3.5",
                          "Cohere Embed v4"]
        assert checks[0].detail == f"Bedrock Claude Opus 5.5 answers ({self.OPUS})"
        assert checks[1].detail == f"Bedrock Claude Sonnet 5.5 answers ({self.SONNET})"
        assert checks[-1].detail == "The Catalog and Support agents use Claude Opus 5.5"

    def test_a_silent_opus_is_not_ready_and_names_the_fix(self):
        checks, _ = self._checks({"Claude Opus 5.5": "AccessDeniedException"})
        opus = checks[0]
        assert not opus.passed
        assert opus.detail.startswith(
            f"Facilitator: Bedrock Claude Opus 5.5 does not answer ({self.OPUS}): "
            "AccessDeniedException. Fix: ")
        assert all(check.passed for check in checks[1:4])

    def test_a_sonnet_fallback_left_by_bootstrap_is_not_ready(self):
        checks, _ = self._checks(env={"BEDROCK_OPUS_MODEL": self.SONNET})
        editorial = checks[-1]
        assert not editorial.passed
        assert editorial.detail.startswith(
            f"Facilitator: the Catalog and Support agents use {self.SONNET}, not Claude Opus 5.5 "
            f"({self.OPUS}). Fix: ")
        assert "recheck_model_access.sh" in editorial.detail

    def test_no_editorial_setting_means_the_app_default_opus(self):
        checks, _ = self._checks(env={})
        assert checks[-1].passed, checks[-1].detail

    def test_a_backend_still_on_sonnet_after_opus_was_saved_is_not_ready(self):
        checks, _ = self._checks(loaded=False)
        editorial = checks[-1]
        assert not editorial.passed
        assert editorial.detail.startswith(
            "Facilitator: the saved settings put the Catalog and Support agents on Claude Opus "
            f"5.5 ({self.OPUS}), but the running Pellier still uses the model it started with. "
            "Fix: run bash scripts/recheck_model_access.sh")
        assert "uv run scripts/event_readiness.py --live" in editorial.detail
        assert all(check.passed for check in checks[:4]), "every model still answers"

    def test_a_backend_that_does_not_say_which_model_it_loaded_is_not_ready(self):
        checks, _ = self._checks(loaded=None)
        editorial = checks[-1]
        assert not editorial.passed
        assert "did not say which model the running Pellier loaded" in editorial.detail
        assert "recheck_model_access.sh" in editorial.detail

    def test_a_sonnet_stand_in_is_reported_from_the_settings_alone(self):
        read = []
        checks = doctor.bedrock_model_checks(
            {"BEDROCK_OPUS_MODEL": self.SONNET},
            lambda model: (True, model.get("model_id") or model["model_id_variants"][0], ""),
            loaded=lambda: read.append("health") or False)
        assert read == [], "the saved stand-in already names the fix"
        assert checks[-1].detail.startswith(
            f"Facilitator: the Catalog and Support agents use {self.SONNET}, not Claude Opus 5.5")

    @pytest.mark.parametrize("body, expected", [
        ('{"status": "healthy", "editorial_model_is_default": true}', True),
        ('{"status": "healthy", "editorial_model_is_default": false}', False),
        ('{"status": "healthy"}', None),
        ('{"status": "healthy", "editorial_model_is_default": "true"}', None),
        ('["healthy"]', None),
        ("not json", None),
    ])
    def test_the_running_model_is_read_from_the_health_endpoint(self, tmp_path, body, expected):
        health = tmp_path / "health.json"
        health.write_text(body)
        assert doctor.running_editorial_default(health.as_uri()) is expected

    def test_a_health_endpoint_that_does_not_answer_reads_as_unknown(self, tmp_path):
        assert doctor.running_editorial_default((tmp_path / "missing.json").as_uri()) is None

    def test_the_flag_reads_the_running_model_from_the_health_url(
        self, tmp_path, monkeypatch, capsys,
    ):
        dotenv = tmp_path / ".env"
        dotenv.write_text(f"BEDROCK_OPUS_MODEL={self.OPUS}\n")
        health = tmp_path / "health.json"
        health.write_text('{"status": "healthy", "editorial_model_is_default": false}')
        monkeypatch.delenv("BEDROCK_OPUS_MODEL", raising=False)
        monkeypatch.setenv("HEALTH_URL", health.as_uri())
        monkeypatch.setattr(doctor, "bedrock_clients", lambda env: (object(), object()))
        monkeypatch.setattr(doctor, "probe_bedrock_model", lambda model, clients: (
            True, model.get("model_id") or model["model_id_variants"][0], ""))
        args = ["--models", "--env", str(dotenv), "--run-env", str(tmp_path / "run.env")]
        assert doctor.main(args) == 1
        assert capsys.readouterr().out.splitlines()[-1].startswith(
            "warn\tFacilitator: the saved settings put the Catalog and Support agents on Claude")
        health.write_text('{"status": "healthy", "editorial_model_is_default": true}')
        assert doctor.main(args) == 0
        assert capsys.readouterr().out.splitlines()[-1] == (
            "ok\tThe Catalog and Support agents use Claude Opus 5.5")

    def test_no_check_that_can_fail_the_stack_reads_the_running_model(self):
        readers = sorted(
            str(path.relative_to(REPO)) for path in (REPO / "scripts").rglob("*")
            if path.is_file() and path.suffix in {".sh", ".py"}
            and "editorial_model_is_default" in path.read_text(errors="ignore")
        )
        assert readers == ["scripts/recheck_model_access.sh", "scripts/workshop_doctor.py"], (
            "a box whose restart onto Opus 5.5 did not land is fixed by one command; the health "
            "gate fails the whole stack, so the running model belongs to readiness only")

    def test_a_silent_rerank_or_embed_is_not_ready(self):
        checks, _ = self._checks({"Cohere Rerank v3.5": "ResourceNotFoundException",
                                  "Cohere Embed v4": "ThrottlingException"})
        assert [check.passed for check in checks[2:4]] == [False, False]
        assert checks[2].detail.startswith("Facilitator: Bedrock Cohere Rerank v3.5 does not "
                                           "answer (cohere.rerank-v3-5:0): ")

    def test_a_probe_that_raises_is_not_ready_and_never_raises(self):
        checks, _ = self._checks({"Claude Sonnet": RuntimeError("endpoint timed out")})
        sonnet = checks[1]
        assert not sonnet.passed
        assert "RuntimeError: endpoint timed out" in sonnet.detail

    def test_models_left_when_the_budget_runs_out_are_not_called_and_not_ready(self):
        ticks = iter([0.0, 0.0, 61.0, 61.0, 61.0])
        probed = []

        def probe(model: Dict[str, Any]):
            probed.append(model["name"])
            return (True, model.get("model_id") or model["model_id_variants"][0], "")

        checks = doctor.bedrock_model_checks({}, probe, loaded=lambda: True,
                                             clock=lambda: next(ticks), budget=60)
        assert probed == ["Claude Opus 5.5"], "nothing is called once the budget is spent"
        assert checks[1].detail.startswith(
            f"Facilitator: Bedrock Claude Sonnet 5.5 was not checked ({self.SONNET}): the model "
            "check ran past 60 s. Fix: ")
        assert [check.passed for check in checks[:4]] == [True, False, False, False]

    def test_the_check_fits_well_inside_the_records_cap(self):
        per_call = 2 * (doctor.MODEL_CONNECT_TIMEOUT_SECONDS + doctor.MODEL_READ_TIMEOUT_SECONDS)
        worst = doctor.MODEL_CHECK_BUDGET_SECONDS + 2 * per_call  # Embed's two IDs at the end
        assert worst <= 90, "event_readiness.py gives the whole record 180 s"

    def test_run_env_overrides_dotenv_as_the_unit_reads_them(self, tmp_path, monkeypatch, capsys):
        dotenv = tmp_path / ".env"
        dotenv.write_text(f"BEDROCK_OPUS_MODEL={self.OPUS}\n")
        run_env = tmp_path / "run.env"
        run_env.write_text(f"BEDROCK_OPUS_MODEL={self.SONNET}\n")
        monkeypatch.delenv("BEDROCK_OPUS_MODEL", raising=False)
        monkeypatch.setattr(doctor, "bedrock_clients", lambda env: (object(), object()))
        monkeypatch.setattr(doctor, "probe_bedrock_model", lambda model, clients: (
            True, model.get("model_id") or model["model_id_variants"][0], ""))
        assert doctor.main(["--models", "--env", str(dotenv), "--run-env", str(run_env)]) == 1
        last = capsys.readouterr().out.splitlines()[-1]
        assert last.startswith(f"warn\tFacilitator: the Catalog and Support agents use "
                               f"{self.SONNET}")

    def test_the_real_probe_reports_the_check_scripts_reason(self, monkeypatch):
        import check_model_access

        def fake_check(client, rerank_client, model):
            print("    Access denied / error. Last: AccessDeniedException: not authorized")
            return False

        monkeypatch.setattr(check_model_access, "check_model", fake_check)
        model = dict(doctor.readiness_models()[0])
        passed, model_id, reason = doctor.probe_bedrock_model(model, (object(), object()))
        assert (passed, model_id) == (False, self.OPUS)
        assert reason == "Access denied / error. Last: AccessDeniedException: not authorized"

    def test_the_flag_prints_one_tab_separated_line_per_check(self, monkeypatch, capsys):
        def fake_probe(model, clients):
            first = model.get("model_id") or model["model_id_variants"][0]
            return (model["name"] != "Claude Opus 5.5", first, "AccessDeniedException")

        monkeypatch.setattr(doctor, "probe_bedrock_model", fake_probe)
        monkeypatch.setattr(doctor, "bedrock_clients", lambda env: (object(), object()))
        monkeypatch.setattr(doctor, "running_editorial_default", lambda url: True)
        assert doctor.main(["--models", "--env", "/nonexistent/.env"]) == 1
        lines = capsys.readouterr().out.splitlines()
        assert len(lines) == 5
        assert lines[0].startswith("warn\tFacilitator: Bedrock Claude Opus 5.5 does not answer")
        assert lines[1] == f"ok\tBedrock Claude Sonnet 5.5 answers ({self.SONNET})"

    def test_only_the_facilitator_readiness_check_runs_it(self):
        call = re.compile(r"workshop_doctor\.py[\"' ,]+--models")

        def calls_it(path: Path) -> bool:
            return any(call.search(line) for line in path.read_text(errors="ignore").splitlines()
                       if not line.lstrip().startswith("#"))

        callers = sorted(
            str(path.relative_to(REPO)) for path in (REPO / "scripts").rglob("*")
            if path.is_file() and path.suffix in {".sh", ".py"}
            and path.name != "workshop_doctor.py" and calls_it(path)
        )
        assert callers == ["scripts/workshop-start.sh"], (
            "the model check belongs to the facilitator's readiness record only: never a gate "
            "that fails the stack, a deploy or a lab command")
