"""Lab 2B on real PostgreSQL: pellier.check_stock, as shipped and solved.

Both rails call one function. As shipped it totals the stock of whatever matched
without testing that anything did, so the aggregate over no rows returns one row
with a NULL sum, COALESCE makes it 0, and a piece Pellier does not carry reads as 0
in stock. Only the not-carried probe fails on the starter; the several, sold-out and
in-stock answers are supplied and right. The solution tests for the product first.
A failing run rolls back and leaves the live function as shipped; a passing run
commits the participant's function and its stamp.
"""

from __future__ import annotations

import hashlib
import importlib.util
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List

import psycopg
from psycopg.rows import dict_row

from tests.fresh_cluster import fresh_db, run_reset  # noqa: F401  (fixture import)

from tests import psql_tables  # noqa: E402  (the tests' own helper)

REPO = Path(__file__).resolve().parents[3]
LIVE = REPO / "workshop" / "lab-2-check-stock.sql"
STARTER = REPO / "workshop" / "starters" / "lab-2-check-stock.sql"
SOLUTION = REPO / "solutions" / "lab-2-ground" / "sql" / "lab-2-check-stock-solution.sql"
SCHEMA = REPO / "scripts" / "migrations" / "001_schema.sql"
LABEL = "Stock check - not carried"
DOLLAR = "$check_stock$"


def _run(cluster: Any, path: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(cluster.bin / "psql"), "-X", "-h", str(cluster.socket), "-U", "postgres",
         "-d", "postgres", "-P", "pager=off", "-f", str(path)],
        capture_output=True, text=True, timeout=60,
    )


def _probes(stdout: str) -> Dict[str, List[str]]:
    """Each probe as name -> [expected, observed, source, verdict], from the bordered tables."""
    return psql_tables.probes(stdout)


def _body(path: Path) -> str:
    return path.read_text(encoding="utf-8").split(DOLLAR)[1]


def _statement(text: str) -> str:
    start = text.index("CREATE OR REPLACE FUNCTION pellier.check_stock(")
    return text[start:text.index(f"{DOLLAR};", start) + len(DOLLAR) + 1]


def _live(cluster: Any) -> str:
    return cluster.psql(
        "SELECT encode(sha256(convert_to(prosrc, 'UTF8')), 'hex') || ' ' "
        "|| coalesce(obj_description(oid, 'pg_proc'), 'no stamp') "
        "FROM pg_proc WHERE oid = 'pellier.check_stock(text)'::regprocedure")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_the_live_worksheet_ships_the_starter() -> None:
    assert LIVE.read_text(encoding="utf-8") == STARTER.read_text(encoding="utf-8")


def test_the_schema_installs_the_starter_function_byte_for_byte() -> None:
    assert _statement(SCHEMA.read_text(encoding="utf-8")) == _statement(
        STARTER.read_text(encoding="utf-8"))


def test_the_solution_differs_from_the_starter_only_inside_the_region() -> None:
    def split(path: Path) -> List[str]:
        text = path.read_text(encoding="utf-8")
        assert text.count(f"WORKSHOP - {LABEL}: START ===") == 1
        head, rest = text.split(f"WORKSHOP - {LABEL}: START ===")
        return [head, rest.split(f"WORKSHOP - {LABEL}: END ===")[1]]
    assert split(SOLUTION) == split(STARTER)
    assert SOLUTION.read_text() != STARTER.read_text()


def test_the_starter_returns_a_row_for_a_piece_not_carried(fresh_db) -> None:  # noqa: F811
    assert fresh_db.psql("SELECT count(*), max(total_units), bool_and(product_id IS NULL) "
                         "FROM pellier.check_stock('Velvet Opera Cape')") == "1|0|t"
    assert _live(fresh_db) == f"{_sha(_body(STARTER))} no stamp"


def test_the_lab_check_uses_the_same_photographed_assortment_as_stock(fresh_db) -> None:
    spec = importlib.util.spec_from_file_location("lab2_scope_check", REPO / "scripts/lab2_check.py")
    check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check)
    with psycopg.connect(host=str(fresh_db.socket), user="postgres", dbname="postgres",
                          row_factory=dict_row) as conn:
        hidden = conn.execute('SELECT name FROM pellier.product_catalog WHERE "productId" = %s',
                              ('37168',)).fetchone()['name']
        assert check.catalog_answer(conn, hidden) == {"matches": [], "stock": []}
        matches = check.catalog_answer(conn, "linen")["matches"]
        assert len(matches) > 1
        assert all(1 <= int(row["product_id"]) <= 1000 for row in matches)
        offered = conn.execute("SELECT product_id FROM pellier.check_stock('linen')").fetchall()
        # The tool offers at most five matches; the check independently finds all.
        assert len(offered) == 5
        assert {row["product_id"] for row in offered} <= {row["product_id"] for row in matches}


def test_the_starter_fails_only_not_carried_in_one_plain_table(fresh_db) -> None:  # noqa: F811
    before = _live(fresh_db)
    done = _run(fresh_db, STARTER)
    assert done.returncode != 0
    probes = _probes(done.stdout)
    assert len(probes) == 4, done.stdout
    assert probes["not carried: Velvet Opera Cape"] == [
        "no row", "1 row, 0 units, no product", "", "does not match"]
    for name in ("several: Linen shirt", "sold out: Quilted Silk Vest",
                 "in stock: Hadley Linen Shirt"):
        assert probes[name][-1] == "matches", (name, probes[name])
    assert probes["several: Linen shirt"][0] == "3 rows"
    assert probes["sold out: Quilted Silk Vest"][0] == "0 units"
    assert probes["in stock: Hadley Linen Shirt"][0] == "20 units"
    words = " ".join(done.stdout.split())
    assert "3 of 4 tests passed. Your change was undone. The live function is unchanged." in words
    # The diagnosis names the task's build step first, then the cause, then the command.
    assert ("Next In Task 2B, build the fix for a product Pellier does not carry. "
            "A piece Pellier does not carry must return no row, not 0 units. "
            "Then run: psql -f labs/02-ground/2B-check-stock.sql") in words
    assert "Lab 2B function check failed" in done.stdout
    for leaked in ("COALESCE", "sha256", "RECORD", "ATX-02", "BK-01"):
        assert leaked not in done.stdout, leaked
    assert _live(fresh_db) == before


def test_the_solution_passes_every_probe_and_commits_the_function(fresh_db) -> None:  # noqa: F811
    done = _run(fresh_db, SOLUTION)
    assert done.returncode == 0, done.stdout + done.stderr
    probes = _probes(done.stdout)
    assert len(probes) == 4 and all(row[-1] == "matches" for row in probes.values()), probes
    assert probes["in stock: Hadley Linen Shirt"][0] == "20 units"
    assert "4 of 4 tests passed. Saved, your function is live." in done.stdout
    assert "sha256" not in done.stdout
    assert 'Next In the guide, read "Prove the fix". Then run: uv run scripts/lab2_check.py --task 2B' \
        in " ".join(done.stdout.split())
    assert "Lab 2B function check passed" in done.stdout
    sha = _sha(_body(SOLUTION))
    assert _live(fresh_db) == f"{sha} Lab 2B function sha256 {sha}"
    assert fresh_db.psql("SELECT count(*) FROM pellier.check_stock('Velvet Opera Cape')") == "0"
    several = fresh_db.psql("SELECT count(*), count(DISTINCT product_id), "
                            "bool_and(total_units IS NULL) FROM pellier.check_stock('Linen shirt')")
    count, distinct, no_counts = several.split("|")
    assert int(count) >= 2 and count == distinct and no_counts == "t"


def test_the_expected_answers_search_only_photographed_products(  # noqa: F811
        fresh_db, tmp_path) -> None:
    """check_stock searches only products with a photo; the test's expected answers must too.

    They used to search all 50,000 products, so a name that matches only a photo-less product
    (a tester's "Absorbent Microfiber Head Turban", 2026-11-09) expected a row the correct
    function rightly does not return.
    """
    hidden = fresh_db.psql('SELECT name FROM pellier.product_catalog WHERE "productId" = \'37168\'')
    assert fresh_db.psql("SELECT count(*) FROM pellier.product_catalog WHERE name = $q$"
                         + hidden + "$q$ AND NULLIF(btrim(\"imgUrl\"), '') IS NULL") == "1"
    text = SOLUTION.read_text(encoding="utf-8")
    case = "(4, 'in stock', 'Hadley Linen Shirt')"
    assert text.count(case) == 1
    variant = tmp_path / "lab-2-check-stock.sql"
    variant.write_text(text.replace(case, "(4, 'in stock', $q$" + hidden + "$q$)"),
                       encoding="utf-8")
    done = _run(fresh_db, variant)
    assert done.returncode == 0, done.stdout + done.stderr
    probes = _probes(done.stdout)
    hidden_probe = next(row for name, row in probes.items() if name.startswith("in stock: "))
    assert hidden_probe == ["no row", "no row", "", "matches"], probes


def test_like_metacharacters_in_the_query_match_only_themselves(fresh_db) -> None:  # noqa: F811
    """%, _ and \\ are the shopper's characters, never wildcards.

    The catalog's "100% Linen Apron" is the one name that holds a metacharacter.
    """
    def names(query: str) -> str:
        return fresh_db.psql("SELECT coalesce(string_agg(name, ', '), '') "
                             "FROM pellier.check_stock($q$" + query + "$q$)")
    assert names("100%") == "100% Linen Apron"
    for query in ("Line%Apron", "Linen_shirt", "_", "\\"):
        assert names(query) == "", query


def test_a_reset_reinstalls_the_function_as_shipped(fresh_db) -> None:  # noqa: F811
    """scripts/setup/database-reset.sh rebuilds the schema, so a committed answer goes."""
    done = _run(fresh_db, SOLUTION)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _live(fresh_db).endswith(f"Lab 2B function sha256 {_sha(_body(SOLUTION))}")
    run_reset(fresh_db)
    assert _live(fresh_db) == f"{_sha(_body(STARTER))} no stamp"



def test_a_passing_case_shows_what_the_function_returns_not_a_blank(fresh_db) -> None:  # noqa: F811
    """A blank Is now read as "nothing came back", the very confusion Task 2B is about."""
    done = _run(fresh_db, SOLUTION)
    [rows] = [rows for rows in psql_tables.tables(done.stdout) if rows and "OK" in rows[0]]
    shown = {row["Test"]: (row["Should return"], row["Is now"]) for row in rows}
    assert shown == {"not carried: Velvet Opera Cape": ("no row", "no row"),
                     "several: Linen shirt": ("3 rows", "3 rows"),
                     "sold out: Quilted Silk Vest": ("0 units", "0 units"),
                     "in stock: Hadley Linen Shirt": ("20 units", "20 units")}


def test_a_piece_named_in_full_is_that_piece(fresh_db) -> None:  # noqa: F811
    """A size variant's name holds every word of its siblings' names ("S" is in "Sage"),
    so without this rule its stock could never be asked for."""
    spec = importlib.util.spec_from_file_location("lab2_check_named", REPO / "scripts" / "lab2_check.py")
    check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check)
    with psycopg.connect(
        host=str(fresh_db.socket), user="postgres", dbname="postgres", row_factory=dict_row,
    ) as conn:
        names = [row["name"] for row in conn.execute(
            "SELECT name FROM pellier.product_catalog WHERE NULLIF(btrim(\"imgUrl\"), '') IS NOT NULL "
            "GROUP BY name HAVING count(*) = 1 AND name ~ ', [SML]$' ORDER BY name").fetchall()]
        assert len(names) > 50
        for name in (*names, f"  {names[0].upper()} "):
            rows = conn.execute("SELECT * FROM pellier.check_stock(%s)", (name,)).fetchall()
            assert [row["name"].lower() for row in rows] == [name.strip().lower()]
            assert rows[0]["total_units"] is not None
            assert [m["name"] for m in check.catalog_answer(conn, name)["matches"]] == [rows[0]["name"]]
        assert len(conn.execute("SELECT * FROM pellier.check_stock('Linen shirt')").fetchall()) > 1
