"""Lab 2's checks: 2A judges the grant from the turn record; 2B grades the participant's
test inputs, then the live function's answers, against the catalog.

The judging is pure over a catalog answer and a tool envelope, so the edge cases
run offline here. ``tests/test_lab2_starter_failure.py`` runs both checks on the
real schema against the starters and the solutions.
"""
from __future__ import annotations

import argparse
import importlib
import sys
from pathlib import Path

import pytest

from tests import psql_tables

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
sys.path.insert(0, str(SCRIPTS))
check = importlib.import_module("lab2_check")
workshop_check = importlib.import_module("workshop_check")

VEST = {"product_id": "43", "name": "Quilted Silk Vest"}
SHIRTS = [{"product_id": "2", "name": "Hadley Linen Shirt"},
          {"product_id": "11", "name": "Italian Linen Camp Shirt"}]
ZERO_STOCK = [{"warehouse_code": "BK-01", "quantity": 0},
              {"warehouse_code": "ATX-02", "quantity": 0}]
SHIRT = {"product_id": "2", "name": "Hadley Linen Shirt"}
SHIRT_STOCK = [{"warehouse_code": "BK-01", "quantity": 0},
               {"warehouse_code": "ATX-02", "quantity": 6},
               {"warehouse_code": "PDX-01", "quantity": 14}]

CATALOG = {
    "unknown": {"matches": [], "stock": []},
    "several": {"matches": SHIRTS, "stock": []},
    "sold_out": {"matches": [VEST], "stock": ZERO_STOCK},
    "in_stock": {"matches": [SHIRT], "stock": SHIRT_STOCK},
}
ENVELOPES = {
    "unknown": {"status": "not_found", "query": "Velvet Opera Cape"},
    "several": {"status": "ambiguous", "candidates": [{"productId": "2"}, {"productId": "11"}]},
    "sold_out": {"status": "success", "product": {"productId": "43"}, "total_units": 0,
                 "warehouses": ZERO_STOCK},
    "in_stock": {"status": "success", "product": {"productId": "2"}, "total_units": 20,
                 "warehouses": SHIRT_STOCK},
}


@pytest.mark.parametrize("case", check.CASES)
def test_the_catalogs_own_answer_keeps_the_contract(case) -> None:
    assert check.classify(CATALOG[case]) == case
    assert check.keeps_contract(case, ENVELOPES[case], CATALOG[case]) is True


@pytest.mark.parametrize("case, envelope", [
    # The starter's fold: a piece Pellier does not carry reported as sold out.
    ("unknown", {"status": "success", "total_units": 0, "warehouses": []}),
    ("unknown", {"status": "not_found", "total_units": 0}),
    ("several", {"status": "success", "product": {"productId": "2"}, "total_units": 8,
                 "warehouses": [{"warehouse_code": "BK-01", "quantity": 8}]}),
    ("several", {"status": "ambiguous", "candidates": [{"productId": "99"}, {"productId": "2"}]}),
    ("sold_out", {"status": "not_found"}),
    ("sold_out", {"status": "success", "product": {"productId": "2"}, "total_units": 0,
                  "warehouses": ZERO_STOCK}),
    ("in_stock", {"status": "success", "product": {"productId": "2"}, "total_units": 21,
                  "warehouses": [{"warehouse_code": "BK-01", "quantity": 8}]}),
])
def test_a_tool_that_changes_the_business_answer_fails(case, envelope) -> None:
    assert check.keeps_contract(case, envelope, CATALOG[case]) is False


@pytest.mark.parametrize("warehouses", [
    [], [{}], [{"warehouse_code": "BK-01", "quantity": 1}], [{"quantity": None}],
])
def test_zero_total_does_not_pass_without_the_warehouse_rows(warehouses) -> None:
    envelope = {"status": "success", "product": {"productId": "43"}, "total_units": 0,
                "warehouses": warehouses}
    assert check.keeps_contract("sold_out", envelope, CATALOG["sold_out"]) is False


@pytest.mark.parametrize("catalog, expected", [
    ({"matches": [VEST], "stock": [{"warehouse_code": "BK-01", "quantity": 3}]}, "in_stock"),
    ({"matches": [VEST], "stock": []}, "no_warehouse_rows"),
])
def test_a_query_is_classified_from_the_catalog_alone(catalog, expected) -> None:
    assert check.classify(catalog) == expected


def test_blank_choices_use_the_defaults_and_say_so() -> None:
    inputs = check._inputs(argparse.Namespace(unknown="Opera cloak", ambiguous=None, sold_out="  "))
    assert inputs["unknown"] == ("Opera cloak", "your flag")
    assert inputs["several"] == (check.DEFAULT_INPUTS["several"], "the check")
    assert inputs["sold_out"] == (check.DEFAULT_INPUTS["sold_out"], "the check")
    assert inputs["in_stock"] == ("Hadley Linen Shirt", "the check")


@pytest.mark.parametrize("grant, state", [
    (["check_stock"], None),
    (["search_products", "browse_department", "compare_products"], "NOT YET PASSED"),
    (["compare_products", "browse_department", "search_products"], "NOT YET PASSED"),
    (None, "NOT YET PASSED"),
    # check_stock connected but the catalog tools left in: a wrong grant, not an unfinished one.
    (["search_products", "browse_department", "compare_products", "check_stock"], "FAILED"),
    (["search_products", "check_stock"], "FAILED"),
    ([], "FAILED"),
])
def test_the_recorded_grant_decides_before_the_calls(grant, state) -> None:
    """The starter's grant is a lab not done yet (or not reloaded); any other is wrong."""
    verdict, observed = check._grant_verdict(grant)
    assert verdict == state
    assert bool(observed) is (state is not None)


def test_the_recorded_grant_is_read_from_the_turns_first_row() -> None:
    rows = [{"args": {"grant": ["check_stock"], "turn_id": "t"}}, {"args": {"grant": ["x"]}}]
    assert check.recorded_grant(rows) == ["check_stock"]
    assert check.recorded_grant([{"args": '{"turn_id": "t"}'}]) is None
    assert check.recorded_grant([]) is None


def test_the_grant_check_reads_no_source() -> None:
    """2A is judged from the turn record, so a definition no turn ran with cannot pass."""
    source = (SCRIPTS / "lab2_check.py").read_text()
    assert "import ast" not in source and "stock_agent.py\")" not in source
    assert "args->>'agent' = %(agent)s" in source


def test_the_function_check_runs_the_live_function_through_the_shared_shaping() -> None:
    """2B runs store_tools.check_stock, so it judges the rows both rails are given."""
    source = (SCRIPTS / "lab2_check.py").read_text()
    assert "store_tools.check_stock(run_sql, product_query=product_query)" in source
    assert "agent_tools" not in source


def test_the_worksheet_body_is_the_text_between_its_dollar_quotes() -> None:
    assert check.function_body("CREATE ... AS $check_stock$\nBEGIN\nEND\n$check_stock$;") == (
        "\nBEGIN\nEND\n")
    assert check.function_body("no function here") is None


def test_marcos_cape_sentence_comes_from_the_scenarios() -> None:
    assert check.marco_cape_request() == "Is the Velvet Opera Cape in stock?"
    line = check.marco_line([("not carried", "Velvet Opera Cape", "the check",
                              "not_found: no product matches", "success, 0 units (no rows)",
                              "does not match")], check.marco_cape_request())
    assert line.splitlines() == [
        'Marco asks "Is the Velvet Opera Cape in stock?"',
        '  check_stock("Velvet Opera Cape") answers success, 0 units (no rows); the catalog: '
        "not_found: no product matches"]


def _finding(state: str) -> object:
    return check.check.Finding("2B", "title", state, "expected", "observed", ["row"])


SEND_BOTH = "uv run scripts/lab_run.py send --lab 2"
SEND_CAPE = "uv run scripts/lab_run.py send --lab 2 --task 2B"


def test_a_pass_over_an_older_cape_turn_asks_for_the_cape_question_again() -> None:
    """The check runs the live function; Marco's chat and the export read his turns.

    A committed function is live at once, so the hint never asks for a restart. A recorded
    case that differs is the cape, answered before the commit, so the hint names the same
    command as the check's Next line and the guide: the cape question alone.
    """
    finding = check.with_resend_hint(_finding("PASSED"), _finding("FAILED"))
    assert finding.state == "PASSED"
    assert finding.evidence[0] == "row"
    assert finding.evidence[-1].endswith(SEND_CAPE)
    assert "cape" in finding.evidence[-1]
    assert "restart" not in finding.evidence[-1].lower()


def test_a_pass_with_no_recorded_turn_asks_for_both_of_marcos_requests() -> None:
    finding = check.with_resend_hint(_finding("PASSED"), _finding("NOT YET PASSED"))
    assert finding.state == "PASSED"
    assert finding.evidence[-1].endswith(SEND_BOTH)
    assert "restart" not in finding.evidence[-1].lower()


@pytest.mark.parametrize("recorded, command", [("FAILED", SEND_CAPE),
                                               ("NOT YET PASSED", SEND_BOTH)])
def test_the_resend_line_wraps_without_stranding_words(monkeypatch, recorded, command) -> None:
    """Event of 2026-11-17: at 100 columns the box kept the command whole by moving it to its
    own line, which left "requests again" alone on the line above. Every wrapped line of the
    hint now carries a phrase, and the command sits whole on one line."""
    monkeypatch.setenv("COLUMNS", "100")
    finding = check.with_resend_hint(_finding("PASSED"), _finding(recorded))
    box = workshop_check.render(finding)
    evidence = [line.split("│")[2].strip() for line in box.splitlines()
                if line.startswith("│") and line.count("│") >= 3]
    hint = evidence[evidence.index("row") + 1:]
    assert command in hint
    assert all(len(line.split()) >= 5 for line in hint), hint


def test_the_2b_table_fits_a_laptop_terminal_and_keeps_its_columns() -> None:
    """The event's rows ran to about 150 columns and wrapped at 133; each now fits the
    renderer's width, and a case that differs repeats with what the catalog expects."""
    rows = [
        ("not carried", "Velvet Opera Cape", "the check", "not_found: no product matches",
         "success, 0 units (no rows)", "does not match"),
        ("sold out", "Quilted Silk Vest", "the check", "success, 0 units (ATX-02 0, BK-01 0, PDX-01 0)",
         "success, 0 units (ATX-02 0, BK-01 0, PDX-01 0)", "matches"),
        ("in stock", "Hadley Linen Shirt", "the check", "success, 20 units (ATX-02 6, BK-01 0, PDX-01 14)",
         "success, 20 units (ATX-02 6, BK-01 0, PDX-01 14)", "matches"),
    ]
    text = check.cases_table(rows)
    assert max(len(line) for line in text.splitlines()) <= workshop_check.WIDTH
    cases, differs = psql_tables.tables(text)
    assert list(cases[0]) == ["case", "query", "name from", "verdict", "observed"]
    assert [row["verdict"] for row in cases] == ["does not match", "matches", "matches"]
    assert differs == [{"does not match": "not carried", "expected": "not_found: no product matches",
                        "observed": "success, 0 units (no rows)"}]


@pytest.mark.parametrize("guide, recorded", [("PASSED", "PASSED"), ("FAILED", "NOT YET PASSED")])
def test_no_resend_line_when_the_turns_agree_or_the_check_fails(guide, recorded) -> None:
    finding = check.with_resend_hint(_finding(guide), _finding(recorded))
    assert finding.evidence == ["row"]


def test_the_grid_says_when_it_cannot_be_drawn(monkeypatch, capsys) -> None:
    def refuse(cfg):
        raise OSError("connection refused")

    monkeypatch.setattr(workshop_check, "db_config", lambda env_path: {"host": "unreachable"})
    monkeypatch.setattr(workshop_check, "connect", refuse)
    assert check.lab_2_grid("Velvet Opera Cape") == []
    assert "could not be drawn" in capsys.readouterr().err
