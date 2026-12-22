"""``lab_run.py reset --lab N`` puts one lab back as shipped and leaves the others alone.

The unit tests use a temporary copy of the files a reset touches and fakes for the database,
AgentCore and systemd. The Postgres-backed tests run the real statements on a throwaway
cluster built from the migrations and prove the contract that matters: after a participant's
finished answer is applied, a lab reset leaves the catalog exactly as a fresh database has it.
"""

from __future__ import annotations

import importlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import pytest

from tests import psql_tables
from tests.fresh_cluster import Cluster, fresh_db, fresh_db_copy  # noqa: F401  (fixture import)

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "scripts"))
lab_reset = importlib.import_module("lab_reset")
exercises = importlib.import_module("reset_participant_exercises")
check = importlib.import_module("workshop_check")
lab_run = importlib.import_module("lab_run")
lab1_retry = importlib.import_module("lab1_retry")
lab2_check = importlib.import_module("lab2_check")
lab3_check = importlib.import_module("lab3_check")
lab4_policy = importlib.import_module("lab4_policy")

WORKSPACE = REPO / "Pellier.code-workspace"
SCHEMA = REPO / "scripts" / "migrations" / "001_schema.sql"
SOLUTIONS = {entry["source"]: REPO / entry["solution"] for entry in json.loads(
    (REPO / "workshop" / "participant-files.json").read_text("utf-8"))}


@pytest.fixture(autouse=True)
def reset_points(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "points" / "lab-reset-points.json"
    monkeypatch.setenv(check.RESET_POINTS_ENV, str(path))
    return path


def all_exercises() -> List[Any]:
    return [*exercises.MARKER_EXERCISES, *exercises.FILE_EXERCISES]


def make_repo(tmp_path: Path) -> Path:
    """The files a reset reads and writes, copied from this checkout (all as shipped)."""
    repo = tmp_path / "repo"
    for exercise in all_exercises():
        for relative in (exercise.starter, exercise.destination):
            target = repo / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO / relative, target)
    schema = repo / lab_reset.SCHEMA
    schema.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(SCHEMA, schema)
    return repo


def edit(repo: Path, exercise: Any) -> None:
    """Change a participant region or worksheet the way a participant would."""
    path = repo / exercise.destination
    if isinstance(exercise, exercises.MarkerExercise):
        text = path.read_text(encoding="utf-8")
        _start, body_start, _end, _line_end = exercises._marker_bounds(text, exercise.marker)
        path.write_text(text[:body_start] + "# participant edit\n" + text[body_start:],
                        encoding="utf-8")
    else:
        path.write_text(path.read_text(encoding="utf-8") + "-- participant edit\n",
                        encoding="utf-8")


# ---------------------------------------------------------------------------
# The lab filter
# ---------------------------------------------------------------------------


def test_every_exercise_belongs_to_a_lab_named_in_its_id() -> None:
    for exercise in all_exercises():
        assert exercise.exercise_id.startswith(f"lab-{exercise.lab}-"), exercise.exercise_id


def test_every_lab_has_something_to_restore() -> None:
    for lab in (1, 2, 3, 4):
        markers, files = exercises.exercises_for(lab)
        assert markers or files, lab


@pytest.mark.parametrize("lab", [1, 2, 3, 4])
def test_restoring_one_lab_leaves_the_other_labs_edits(tmp_path: Path, lab: int) -> None:
    repo = make_repo(tmp_path)
    for exercise in all_exercises():
        edit(repo, exercise)

    restored = exercises.restore_lab(repo, lab)

    assert sorted(restored) == sorted(e.exercise_id for e in all_exercises() if e.lab == lab)
    assert exercises._check(repo, lab) == []
    for other in {1, 2, 3, 4} - {lab}:
        assert sorted(exercises._check(repo, other)) == sorted(
            e.exercise_id for e in all_exercises() if e.lab == other), other


def test_restoring_every_lab_still_works(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    for exercise in all_exercises():
        edit(repo, exercise)

    assert len(exercises.restore_lab(repo)) == len(all_exercises())
    assert exercises._check(repo) == []


def test_an_unknown_lab_is_refused() -> None:
    with pytest.raises(ValueError, match="Lab 9"):
        exercises.exercises_for(9)


def test_the_command_line_takes_a_lab(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    edit(repo, next(e for e in all_exercises() if e.lab == 2))
    edit(repo, next(e for e in all_exercises() if e.lab == 3))
    edited = {e.destination: (repo / e.destination).read_bytes()
              for e in all_exercises() if e.lab == 2}
    backups = tmp_path / "backups"
    done = subprocess.run([sys.executable, str(REPO / "scripts" / "reset_participant_exercises.py"),
                           "--repo", str(repo), "--lab", "2"], capture_output=True, text=True,
                          env={**os.environ, "PELLIER_RESET_BACKUP_DIR": str(backups)})
    assert done.returncode == 0, done.stderr
    # The whole-workshop reset runs this line, and file repair, which also parks edits, can be
    # unavailable: the edit must survive here.
    kept = [path.read_bytes() for path in backups.rglob("*") if path.is_file()]
    assert any(content in kept for content in edited.values())
    assert exercises._check(repo, 2) == []
    assert exercises._check(repo, 3) != []


# ---------------------------------------------------------------------------
# The database pieces come from the migration
# ---------------------------------------------------------------------------


def test_the_database_pieces_are_read_from_the_schema_markers() -> None:
    text = SCHEMA.read_text(encoding="utf-8")
    for lab in (2, 3, 4):
        piece = lab_reset.shipped_sql(lab)
        assert piece in text
        assert text.count(piece) == 1
    assert "CREATE OR REPLACE FUNCTION pellier.check_stock(" in lab_reset.shipped_sql(2)
    assert lab_reset.shipped_sql(3).count("CREATE POLICY") == 2
    assert "SECURITY DEFINER" in lab_reset.shipped_sql(4)
    assert "GRANT EXECUTE ON FUNCTION" in lab_reset.shipped_sql(4)


def test_lab_one_has_no_database_piece() -> None:
    assert lab_reset.database_sql(1) is None


def test_the_command_holds_no_copy_of_what_the_schema_ships() -> None:
    source = (REPO / "scripts" / "lab_reset.py").read_text(encoding="utf-8")
    for statement in ("CREATE POLICY", "CREATE OR REPLACE FUNCTION", "GRANT EXECUTE",
                      "SECURITY DEFINER", "GRANT USAGE", "search_path"):
        assert statement not in source, statement


def test_damaged_markers_are_refused_with_the_repair_command(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    schema = repo / lab_reset.SCHEMA
    schema.write_text(schema.read_text().replace("SHIPPED STATE - Lab 3 row ownership: END", "x"))
    with pytest.raises(lab_reset.LabResetError, match="repair_workshop_files"):
        lab_reset.shipped_sql(3, repo)


def test_the_stamps_each_worksheet_leaves_are_cleared() -> None:
    assert "COMMENT ON FUNCTION pellier.check_stock(text) IS NULL" in lab_reset.CLEAN_BEFORE[2]
    assert "COMMENT ON FUNCTION pellier.give_store_credit" in lab_reset.CLEAN_BEFORE[4]
    assert "DROP POLICY IF EXISTS orders_own_rows" in lab_reset.CLEAN_BEFORE[3]
    assert "DROP POLICY IF EXISTS support_tickets_own_rows" in lab_reset.CLEAN_BEFORE[3]


# ---------------------------------------------------------------------------
# Lab 4 clears Jessica's records in the transaction that restores her credit writer
# ---------------------------------------------------------------------------


class FakeCursor:
    def __init__(self, conn: "FakeConnection") -> None:
        self.conn = conn
        self.row: Dict[str, Any] = {}
        self.rowcount = -1

    def __enter__(self) -> "FakeCursor":
        return self

    def __exit__(self, *exc: Any) -> bool:
        return False

    def execute(self, sql: str, params: Any = None) -> None:
        self.conn.statements.append(sql)
        self.conn.params.append(params)
        if self.conn.fail_on and self.conn.fail_on in sql:
            raise RuntimeError("simulated database failure")
        self.rowcount = next((n for table, n in self.conn.rows.items() if table in sql), 0)
        self.row = {"now": self.conn.clock}

    def fetchone(self) -> Dict[str, Any]:
        return self.row


class FakeConnection:
    def __init__(self, rows: Dict[str, int] = None) -> None:
        self.rows = rows or {}
        self.clock = datetime(2026, 10, 15, 12, 0, 5, tzinfo=timezone.utc)
        self.statements: List[str] = []
        self.params: List[Any] = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False
        self.fail_on = ""

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def close(self) -> None:
        self.closed = True


def run_reset(lab: int, repo: Path, conn: FakeConnection, events: List[str]) -> List[str]:
    lines: List[str] = []
    lab_reset.reset_lab(
        lab, repo=repo, connect=lambda: conn, report=lines.append,
        wait_healthy=lambda: events.append("healthy"),
        managed=lambda number: events.append(f"managed {number}"),
        restart=lambda: events.append("restart") or "restarted",
    )
    return lines


PAID = {"UPDATE pellier.orders": 2, "DELETE FROM pellier.store_credits": 1,
        "tool = 'store_credit_request'": 1, "DELETE FROM pellier.approvals": 2}


def test_lab_four_clears_jessicas_records_with_her_writer_in_one_transaction(
    tmp_path: Path,
) -> None:
    """Owner, 28 Nov event walk: after a credit, Reset Lab 4 just works. Jessica's credit, the
    reviews and request behind it, and the orders it covered go back with the privileges."""
    repo = make_repo(tmp_path)
    for exercise in all_exercises():
        edit(repo, exercise)
    conn = FakeConnection(rows=PAID)
    events: List[str] = []

    lines = run_reset(4, repo, conn, events)

    where = {table: next(i for i, sql in enumerate(conn.statements) if table in sql)
             for table in PAID}
    privileges = next(i for i, sql in enumerate(conn.statements) if "pellier_credit_writer" in sql)
    reviews = max(i for i, sql in enumerate(conn.statements)
                  if "DELETE FROM pellier.approvals" in sql)
    assert where["UPDATE pellier.orders"] < where["DELETE FROM pellier.store_credits"] \
        < where["tool = 'store_credit_request'"] < reviews < privileges
    assert conn.commits == 1, "the clear and the privileges commit together"
    for index in where.values():
        assert conn.params[index] == {"customer": "CUST-JESSICA"}
    assert not any(word in sql.upper() for sql in conn.statements
                   for word in ("TRUNCATE", "RESTART", "SETVAL")), "review ids are never reused"
    shown = " ".join(" ".join(lines).split())
    assert ("cleared Jessica's Lab 4 rows: 1 store credit, 2 reviews, 1 request; 2 returned "
            "orders hold no credit again") in shown
    assert "tool_audit" in shown and "refuses" not in shown
    assert exercises._check(repo, 4) == []
    assert events == ["managed 4"]
    assert check.reset_point(4) == conn.clock
    assert conn.closed


def test_lab_four_says_when_there_was_nothing_to_clear(tmp_path: Path) -> None:
    lines = run_reset(4, make_repo(tmp_path), FakeConnection(), [])
    assert "no Lab 4 rows to clear" in " ".join(" ".join(lines).split())


def test_a_failed_clear_rolls_back_and_leaves_agentcore_alone(tmp_path: Path) -> None:
    conn = FakeConnection(rows=PAID)
    conn.fail_on = "DELETE FROM pellier.approvals"
    events: List[str] = []
    with pytest.raises(lab_reset.LabResetError) as failed:
        run_reset(4, make_repo(tmp_path), conn, events)
    assert "the database was left as it was" in " ".join(str(failed.value).split())
    assert (conn.commits, conn.rollbacks, events) == (0, 1, [])
    assert check.reset_point(4) is None


def test_a_reset_refuses_while_a_deploy_runs_and_changes_nothing(tmp_path: Path) -> None:
    # Event 12 (2026-10-23): a Lab 3 reset during a deploy restored the files, then its starter
    # deploy was refused by the deploy lock and it said to reset the whole workshop.
    import deploy_lock

    repo = make_repo(tmp_path)
    for exercise in all_exercises():
        edit(repo, exercise)
    conn = FakeConnection()
    events: List[str] = []
    held = deploy_lock.hold(deploy_lock.lock_path(repo / ".agentcore-project" / "pellier"),
                            "participant")
    try:
        with pytest.raises(lab_reset.LabResetError) as refused:
            run_reset(3, repo, conn, events)
    finally:
        held.release(0)

    message = " ".join(str(refused.value).split())
    assert message.startswith("A deploy is already running: a deploy of your changes")
    assert message.endswith("Wait for it to finish, then run the reset again. Nothing was changed.")
    assert exercises._check(repo, 3) != []
    assert events == []
    assert conn.statements == []
    assert check.reset_point(3) is None


def test_lab_four_resets_while_no_credit_exists(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    for exercise in all_exercises():
        edit(repo, exercise)

    run_reset(4, repo, FakeConnection(), [])

    assert exercises._check(repo, 4) == []
    assert exercises._check(repo, 3) != []


@pytest.mark.parametrize("damage", ["duplicate", "missing"])
def test_a_damaged_marker_pair_is_a_reset_error_naming_the_file(tmp_path: Path, damage: str) -> None:
    repo = make_repo(tmp_path)
    exercise = next(e for e in exercises.MARKER_EXERCISES if e.lab == 1)
    path = repo / exercise.destination
    text = path.read_text(encoding="utf-8")
    start = f"# === {exercise.marker}: START ==="
    path.write_text(text + "\n" + start + "\n" if damage == "duplicate"
                    else text.replace(start, "# gone"), encoding="utf-8")

    with pytest.raises(lab_reset.LabResetError) as refused:
        run_reset(1, repo, FakeConnection(), [])

    message = str(refused.value)
    assert exercise.destination in message
    assert "repair_workshop_files" in message and "reset-governed-workshop.sh" in message


def test_a_database_failure_says_the_files_are_already_restored(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    for exercise in all_exercises():
        edit(repo, exercise)
    conn = FakeConnection()
    conn.fail_on = "pellier.check_stock"

    with pytest.raises(lab_reset.LabResetError) as refused:
        run_reset(2, repo, conn, [])

    message = " ".join(str(refused.value).split())
    assert "files" in message and "already" in message
    assert "Nothing else" not in message and "Nothing in the database changed" not in message


def _with_alias_list(repo: Path) -> None:
    """The shipped list of Explorer links, which names where a parked file goes."""
    target = repo / "workshop" / "participant-files.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes((REPO / "workshop" / "participant-files.json").read_bytes())


def test_a_lab_reset_parks_the_go_deeper_worksheet_the_participant_edited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    parked = tmp_path / "parked"
    monkeypatch.setenv("PELLIER_RESET_BACKUP_DIR", str(parked))
    repo = make_repo(tmp_path)
    _with_alias_list(repo)
    fusion = repo / "workshop" / "lab-1-fusion.sql"
    fusion.write_text("-- my fusion attempt\n", encoding="utf-8")

    exercises.restore_lab(repo, 1, keep_edits=True)

    assert fusion.read_bytes() == (REPO / "workshop/starters/lab-1-fusion.sql").read_bytes()
    assert (parked / "labs/01-retrieve/go-deeper-fusion.sql").read_text() == "-- my fusion attempt\n"
    assert list(repo.rglob("*.bak*")) == []


def test_a_lab_reset_moves_the_apply_steps_backups_out_of_the_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """After any reset the Explorer shows what a fresh box shows: the links alone."""
    parked = tmp_path / "parked"
    monkeypatch.setenv("PELLIER_RESET_BACKUP_DIR", str(parked))
    repo = make_repo(tmp_path)
    _with_alias_list(repo)
    link = repo / "labs/01-retrieve/1A-vector-search.py"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.with_name(link.name + ".bak").write_text("first attempt\n", encoding="utf-8")
    link.with_name(link.name + ".bak.2").write_text("second attempt\n", encoding="utf-8")
    other = repo / "labs/02-ground/2A-stock-agent.py.bak"
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_text("lab 2 attempt\n", encoding="utf-8")

    exercises.restore_lab(repo, 1, keep_edits=True)

    assert sorted(p.relative_to(repo).as_posix() for p in repo.rglob("*.bak*")) == [
        "labs/02-ground/2A-stock-agent.py.bak"]
    assert (parked / "labs/01-retrieve/1A-vector-search.py.bak").read_text() == "first attempt\n"
    assert (parked / "labs/01-retrieve/1A-vector-search.py.bak.2").read_text() == "second attempt\n"
    assert f"2 earlier copies moved to {parked}" in capsys.readouterr().out


def test_a_reset_on_an_untouched_box_creates_no_parking_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    parked = tmp_path / "parked"
    monkeypatch.setenv("PELLIER_RESET_BACKUP_DIR", str(parked))
    repo = make_repo(tmp_path)

    exercises.restore_lab(repo, 1, keep_edits=True)

    assert not parked.exists()


def test_a_reset_reports_each_restored_file_at_its_editor_link(tmp_path: Path) -> None:
    """An open tab on a labs/ link shows the restored starter without a manual reload."""
    old = 1_000_000_000
    repo = make_repo(tmp_path)
    _with_alias_list(repo)
    links = []
    for entry in json.loads((repo / "workshop" / "participant-files.json").read_text()):
        if not entry["alias"].startswith("labs/02-") or not (repo / entry["source"]).exists():
            continue
        link = repo / entry["alias"]
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(os.path.relpath(repo / entry["source"], link.parent))
        os.utime(link, (old, old), follow_symlinks=False)
        links.append(link)
    for exercise in all_exercises():
        if exercise.lab == 2:
            edit(repo, exercise)

    exercises.restore_lab(repo, 2)

    assert links and all(link.lstat().st_mtime > old for link in links)


def test_marking_a_path_that_is_not_a_link_changes_nothing(tmp_path: Path) -> None:
    plain = tmp_path / "plain.py"
    plain.write_text("x = 1\n")
    os.utime(plain, (1_000_000_000, 1_000_000_000))

    lab_reference = importlib.import_module("lab_reference")
    lab_reference.mark_link_changed(tmp_path, "plain.py")
    lab_reference.mark_link_changed(tmp_path, "missing.py")

    assert plain.stat().st_mtime == 1_000_000_000


def test_the_whole_workshop_restore_writes_no_backup(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    (repo / "workshop" / "lab-1-fusion.sql").write_text("-- mine\n", encoding="utf-8")

    exercises.restore_lab(repo, None)

    assert list(repo.rglob("*.bak*")) == []


@pytest.mark.parametrize("lab", [1, 3])
def test_a_damaged_second_marker_pair_aborts_before_any_file_is_written(
    tmp_path: Path, lab: int,
) -> None:
    repo = make_repo(tmp_path)
    first, second = [e for e in exercises.MARKER_EXERCISES if e.lab == lab]
    for exercise in all_exercises():
        edit(repo, exercise)
    second_path = repo / second.destination
    second_path.write_text(second_path.read_text().replace(
        f"# === {second.marker}: END ===", "# gone"), encoding="utf-8")
    first_before = (repo / first.destination).read_bytes()

    with pytest.raises(lab_reset.LabResetError) as refused:
        run_reset(lab, repo, FakeConnection(), [])

    assert (repo / first.destination).read_bytes() == first_before
    assert second.destination in str(refused.value)


# ---------------------------------------------------------------------------
# The order of a reset, and what each lab restarts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("lab", "restarts"), [(1, True), (2, True), (3, True), (4, False)])
def test_a_reset_restores_files_then_database_then_managed_state_then_the_backend(
    tmp_path: Path, lab: int, restarts: bool,
) -> None:
    repo = make_repo(tmp_path)
    for exercise in all_exercises():
        edit(repo, exercise)
    conn = FakeConnection()
    events: List[str] = []

    lines = run_reset(lab, repo, conn, events)

    assert events == [f"managed {lab}", *(["restart", "healthy"] if restarts else [])]
    assert conn.commits == 1 and conn.closed
    sql = "\n".join(conn.statements)
    assert ("pellier.check_stock" in sql) is (lab == 2)
    assert ("CREATE POLICY orders_own_rows" in sql) is (lab == 3)
    assert ("give_store_credit" in sql) is (lab == 4)
    joined = "\n".join(lines)
    assert "reset point 12:00:05 UTC" in joined
    assert "Took" in joined and "Next:" in joined and "Not reset:" in joined
    assert check.reset_point(lab) == conn.clock
    for other in {1, 2, 3, 4} - {lab}:
        assert check.reset_point(other) is None


def test_a_backend_that_cannot_be_restarted_is_reported_not_waited_for(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    lines: List[str] = []
    waited: List[str] = []
    lab_reset.reset_lab(1, repo=repo, connect=lambda: FakeConnection(), report=lines.append,
                        wait_healthy=lambda: waited.append("healthy"),
                        managed=lambda number: None, restart=lambda: "no systemd here")
    assert waited == []
    assert any("restart it yourself" in line for line in lines)


def test_lab_three_starts_again_at_task_3a_because_its_deploy_moves_the_rail() -> None:
    assert lab_reset.next_step(3) == "In the guide, open Task 3A and start it again."
    assert "lab3-start" not in lab_reset.next_step(3)
    assert "Task 1A" in lab_reset.next_step(1)


def managed_box(tmp_path: Path) -> Dict[str, Path]:
    """A box after Lab 3's deploy: the rail on in .env and run.env, and a participant receipt.

    The fake interpreter answers the identity helper and records, for each starters'
    redeploy, the rail .env selected while it ran.
    """
    repo = tmp_path / "box"
    for relative in ("scripts/reset-agentcore-lab.sh", "scripts/lib/agentcore-reset.sh",
                     "scripts/lib/dotenv.sh"):
        (repo / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / relative, repo / relative)
    project = tmp_path / "agentcore-project"
    (project / "agentcore").mkdir(parents=True)
    (project / "agentcore" / "agentcore.json").write_text("{}\n")
    box = {"repo": repo, "env": repo / ".env", "run_env": tmp_path / "run.env",
           "receipt": tmp_path / "participant.json", "calls": tmp_path / "calls.log"}
    for name in ("env", "run_env"):
        box[name].write_text("USE_AGENTCORE_RUNTIME=true\n")
    box["receipt"].write_text("{}\n")
    python = repo / "pellier" / "backend" / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text(f"""#!/bin/bash
case "$1" in
  *resolve_agentcore_identity.py)
    case "$*" in *project-root*) echo '{project}' ;; *) echo pellier ;; esac ;;
  *provision_agentcore_end_to_end.py)
    printf 'redeploy %s\\n' "$(grep USE_AGENTCORE_RUNTIME '{box["env"]}')" >> '{box["calls"]}' ;;
esac
exit 0
""")
    python.chmod(0o755)
    return box


def test_lab_three_reset_puts_the_rail_back_in_process_after_the_starters(
        tmp_path: Path) -> None:
    """A fresh Lab 3 runs in process until its deploy moves Pellier onto AgentCore, and the
    deploy says so. A reset box must match: after the starters' redeploy, the rail goes back,
    so `send --lab 3` refuses again and the next deploy prints the move."""
    box = managed_box(tmp_path)
    env = {**os.environ, "PELLIER_REPO": str(box["repo"]),
           "PELLIER_RUN_ENV": str(box["run_env"]),
           "AGENTCORE_PARTICIPANT_OUTPUT_JSON": str(box["receipt"])}
    result = subprocess.run(["bash", str(box["repo"] / "scripts" / "reset-agentcore-lab.sh"),
                             "3"], env=env, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert box["calls"].read_text() == "redeploy USE_AGENTCORE_RUNTIME=true\n"
    for name in ("env", "run_env"):
        assert box[name].read_text() == "USE_AGENTCORE_RUNTIME=false\n"
        assert lab_run._configured_rail(box[name]) == lab_run.IN_PROCESS
    assert "Execution rail restored to in-process" in result.stdout


@pytest.mark.parametrize("starts_on_agentcore", [True, False])
def test_the_local_command_runs_the_real_rail_helper_from_either_mode(
        starts_on_agentcore: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    """`lab_run.py local` with the script every reset runs, on a box's two setting files: both
    read false afterwards, the backend restarts once, and only then does it say local."""
    box = managed_box(tmp_path)
    if not starts_on_agentcore:
        for name in ("env", "run_env"):
            box[name].write_text("USE_AGENTCORE_RUNTIME=false\n")
    env = {**os.environ, "PELLIER_REPO": str(box["repo"]), "PELLIER_RUN_ENV": str(box["run_env"])}
    restarts: List[List[str]] = []

    def run(argv: List[str], **kwargs: Any) -> Any:
        if argv[0] == "bash":
            return subprocess.run(argv, env=env, **kwargs)
        restarts.append(argv)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(lab_run, "ENV_FILE", box["env"])
    monkeypatch.setattr(lab_run.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(lab_run.os, "geteuid", lambda: 1000)
    backend = lab_run.Backend("http://127.0.0.1:9")
    monkeypatch.setattr(backend, "get_json", lambda path: {
        "status": "healthy", "use_agentcore_runtime": False,
    })
    monkeypatch.setattr(lab_run.deploy_lock, "running_message", lambda repo: "")
    lab_run.switch_to_local(backend, run=run, repo=box["repo"])
    for name in ("env", "run_env"):
        assert box[name].read_text() == "USE_AGENTCORE_RUNTIME=false\n"
    assert restarts == [["sudo", "-n", "systemctl", "restart", "pellier"]]
    out = capsys.readouterr().out
    assert "Pellier is running on the local agents" in out
    assert ("It was already set to them" in out) == (not starts_on_agentcore)
    assert "rail" not in out and "USE_AGENTCORE_RUNTIME" not in out


def test_lab_four_reset_leaves_the_rail_on_agentcore() -> None:
    """Lab 4 starts on AgentCore, where Lab 3's deploy left it."""
    script = (REPO / "scripts" / "reset-agentcore-lab.sh").read_text()
    lab_four = next(line for line in script.splitlines() if line.strip().startswith("4)"))
    assert "pellier_restore_execution_rail" not in lab_four
    assert lab_run.LAB_RAIL[4] == lab_run.MANAGED


def test_the_command_is_wired_into_lab_run(monkeypatch: pytest.MonkeyPatch,
                                           capsys: pytest.CaptureFixture[str]) -> None:
    seen: List[int] = []
    monkeypatch.setattr(lab_reset, "reset_lab", lambda lab, **_kw: seen.append(lab))
    assert lab_run.main(["reset", "--lab", "2"]) == 0
    assert seen == [2]
    assert "start over" in capsys.readouterr().out


def test_a_refused_reset_exits_one_with_the_reason(monkeypatch: pytest.MonkeyPatch,
                                                   capsys: pytest.CaptureFixture[str]) -> None:
    def refuse(lab: int, **_kw: Any) -> None:
        raise lab_reset.LabResetError("a deploy is running")

    monkeypatch.setattr(lab_reset, "reset_lab", refuse)
    assert lab_run.main(["reset", "--lab", "4"]) == 1
    assert "a deploy is running" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Reset points
# ---------------------------------------------------------------------------


def test_reset_points_round_trip_per_lab(reset_points: Path) -> None:
    moment = datetime(2026, 10, 15, 9, 30, tzinfo=timezone.utc)
    assert check.reset_point(2) is None
    check.record_reset_point(2, moment)
    check.record_reset_point(3, moment + timedelta(minutes=1))
    assert check.reset_point(2) == moment
    assert check.reset_point(3) == moment + timedelta(minutes=1)
    assert check.reset_point(1) is None
    check.clear_reset_points()
    assert check.reset_point(2) is None


def test_a_damaged_points_file_means_no_reset_point(reset_points: Path) -> None:
    reset_points.parent.mkdir(parents=True)
    reset_points.write_text("not json")
    assert check.reset_point(2) is None


def test_the_note_names_the_reset_and_says_to_send_again(reset_points: Path) -> None:
    assert check.since_note(2, "uv run scripts/lab_run.py send --lab 2") == ""
    check.record_reset_point(2, datetime(2026, 10, 15, 9, 30, tzinfo=timezone.utc))
    note = check.since_note(2, "uv run scripts/lab_run.py send --lab 2")
    assert "send the requests again since your reset" in note
    assert "09:30:00 UTC" in note


def test_the_full_reset_clears_the_points_after_it_empties_the_tables() -> None:
    body = (REPO / "scripts" / "reset-governed-workshop.sh").read_text()
    for saved in ("lab-reset-points.json", "lab-2a-turn.json", "lab-1b-turn.json"):
        assert body.index("database-reset.sh") < body.index(saved)


# ---------------------------------------------------------------------------
# Code Editor tasks
# ---------------------------------------------------------------------------

TASK_COMMANDS = {
    "Reset Lab 1": "uv run scripts/lab_run.py reset --lab 1",
    "Reset Lab 2": "uv run scripts/lab_run.py reset --lab 2",
    "Reset Lab 3": "uv run scripts/lab_run.py reset --lab 3",
    "Reset Lab 4": "uv run scripts/lab_run.py reset --lab 4",
    "Reset the whole workshop": "bash scripts/reset-governed-workshop.sh",
    "Repair workshop files": "uv run scripts/repair_workshop_files.py",
    "Fast track: finish Labs 1 and 2": "uv run scripts/lab_run.py fast-track",
    "Finish Lab 1": "uv run scripts/lab_run.py finish --lab 1",
    "Finish Lab 2": "uv run scripts/lab_run.py finish --lab 2",
    "Finish Lab 3": "uv run scripts/lab_run.py finish --lab 3",
    "Finish Lab 4": "uv run scripts/lab_run.py finish --lab 4",
}


def workspace_tasks() -> Dict[str, Any]:
    return json.loads(WORKSPACE.read_text(encoding="utf-8"))["tasks"]


def test_the_workspace_has_a_task_for_each_reset_and_catch_up() -> None:
    """Owner, 28 Nov event walk: every catch-up is a Run Task too, as easy to find as a reset."""
    labels = {task["label"]: task for task in workspace_tasks()["tasks"]}
    assert set(labels) == set(TASK_COMMANDS)
    for label, command in TASK_COMMANDS.items():
        assert command in labels[label]["command"], label


def test_each_task_is_guarded_by_a_confirmation_that_defaults_to_cancel() -> None:
    tasks = workspace_tasks()
    inputs = {item["id"]: item for item in tasks["inputs"]}
    for task in tasks["tasks"]:
        referenced = [name for name in inputs if "${input:" + name + "}" in task["command"]]
        assert len(referenced) == 1, task["label"]
        picker = inputs[referenced[0]]
        assert picker["type"] == "pickString"
        assert picker["default"] == "Cancel"
        assert picker["options"][0] == "Cancel" and len(picker["options"]) == 2
        yes = picker["options"][1]
        assert f"= '{yes}'" in task["command"], task["label"]
        assert "Nothing was changed" in task["command"]
        reset_at = task["command"].index(TASK_COMMANDS[task["label"]])
        assert task["command"].index("then") < reset_at < task["command"].index("else")


def test_every_confirmation_is_used_by_exactly_one_task() -> None:
    tasks = workspace_tasks()
    used = [name["id"] for name in tasks["inputs"]
            if sum("${input:" + name["id"] + "}" in t["command"] for t in tasks["tasks"]) == 1]
    assert len(used) == len(tasks["inputs"]) == len(tasks["tasks"])


def test_the_tasks_run_in_a_dedicated_visible_panel_from_the_repository_root() -> None:
    for task in workspace_tasks()["tasks"]:
        presentation = task["presentation"]
        assert presentation["panel"] == "dedicated"
        assert presentation["reveal"] == "always"
        assert task["options"]["cwd"] == "${workspaceFolder:05 - Explore Pellier source}"


def test_no_reset_task_runs_on_its_own() -> None:
    for task in workspace_tasks()["tasks"]:
        assert "runOptions" not in task, task["label"]
        assert task.get("isBackground") is not True
        assert "dependsOn" not in task


def test_every_workspace_folder_the_tasks_name_exists() -> None:
    names = {folder["name"] for folder in
             json.loads(WORKSPACE.read_text(encoding="utf-8"))["folders"]}
    for task in workspace_tasks()["tasks"]:
        assert task["options"]["cwd"][len("${workspaceFolder:"):-1] in names


# ---------------------------------------------------------------------------
# Postgres: the contract the reset exists to keep
# ---------------------------------------------------------------------------

# An ACL equal to the owner's default means the same as no ACL, and a REVOKE leaves the
# explicit form behind, so both are normalised to none before comparing.
SNAPSHOT_SQL = """
SELECT string_agg(x, E'\\n' ORDER BY x) FROM (
  SELECT 'fn ' || p.oid::regprocedure || ' ' || md5(p.prosrc) || ' ' || p.prosecdef || ' '
         || coalesce(p.proconfig::text, '') || ' '
         || coalesce((SELECT string_agg(a::text, ',' ORDER BY a::text) FROM unnest(CASE WHEN p.proacl = acldefault('f'::"char", p.proowner) THEN NULL ELSE p.proacl END) a), '')
         || ' ' || coalesce(obj_description(p.oid, 'pg_proc'), '') AS x
    FROM pg_proc p WHERE p.pronamespace = 'pellier'::regnamespace
  UNION ALL
  SELECT 'policy ' || polrelid::regclass || ' ' || polname || ' ' || polcmd::text || ' '
         || polroles::regrole[]::text || ' ' || coalesce(pg_get_expr(polqual, polrelid), '')
         || ' ' || coalesce(pg_get_expr(polwithcheck, polrelid), '') || ' '
         || coalesce(obj_description(oid, 'pg_policy'), '')
    FROM pg_policy
  UNION ALL
  SELECT 'rel ' || c.oid::regclass || ' ' || c.relrowsecurity || ' '
         || coalesce((SELECT string_agg(a::text, ',' ORDER BY a::text) FROM unnest(CASE WHEN c.relacl = acldefault((CASE c.relkind WHEN 'S' THEN 's' ELSE 'r' END)::"char", c.relowner) THEN NULL ELSE c.relacl END) a), '')
    FROM pg_class c WHERE c.relnamespace = 'pellier'::regnamespace AND c.relkind IN ('r', 'S')
  UNION ALL
  SELECT 'column ' || a.attrelid::regclass || '.' || a.attname || ' '
         || (SELECT string_agg(i::text, ',' ORDER BY i::text) FROM unnest(a.attacl) i)
    FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
   WHERE c.relnamespace = 'pellier'::regnamespace AND a.attacl IS NOT NULL
  UNION ALL
  SELECT 'schema ' || (SELECT string_agg(i::text, ',' ORDER BY i::text) FROM unnest(nspacl) i)
    FROM pg_namespace WHERE nspname = 'pellier'
) s
"""


def connect(cluster: Cluster) -> Any:
    return check.connect({"DB_HOST": str(cluster.socket), "DB_PORT": "5432", "DB_NAME": "postgres",
                          "DB_USER": "postgres", "DB_PASSWORD": ""})


def snapshot(cluster: Cluster) -> str:
    return cluster.psql(SNAPSHOT_SQL)


def apply_solution(cluster: Cluster, source: str) -> None:
    done = subprocess.run(
        [str(cluster.bin / "psql"), "-X", "-h", str(cluster.socket), "-U", "postgres",
         "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-q", "-f", str(SOLUTIONS[source])],
        capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize(("lab", "source"), [
    (2, "workshop/lab-2-check-stock.sql"),
    (3, "workshop/lab-3-row-ownership.sql"),
    (4, "workshop/lab-4-credit-writer.sql"),
])
def test_a_reset_after_the_finished_answer_leaves_the_catalog_as_a_fresh_database_has_it(
    fresh_db: Cluster, lab: int, source: str,
) -> None:
    fresh = snapshot(fresh_db)
    apply_solution(fresh_db, source)
    assert snapshot(fresh_db) != fresh, "the answer changed nothing, so this proves nothing"

    conn = connect(fresh_db)
    try:
        lab_reset.apply_database(conn, lab)
    finally:
        conn.close()

    assert snapshot(fresh_db) == fresh


def test_a_reset_removes_the_wide_grants_and_policy_the_starter_region_holds(
    fresh_db: Cluster,
) -> None:
    """The starter's region is the widest thing a participant can leave on the credit-writer role."""
    starter = (REPO / "workshop" / "starters" / "lab-4-credit-writer.sql").read_text("utf-8")
    grants = starter.split("$privileges$")[1]
    fresh = snapshot(fresh_db)
    fresh_db.psql(grants)
    assert snapshot(fresh_db) != fresh
    assert "orders_credit_writer" in fresh_db.psql("SELECT policyname FROM pg_policies")

    conn = connect(fresh_db)
    try:
        lab_reset.apply_database(conn, 4)
    finally:
        conn.close()

    assert snapshot(fresh_db) == fresh


def test_resetting_one_lab_leaves_another_labs_finished_answer(fresh_db: Cluster) -> None:
    fresh = snapshot(fresh_db)
    apply_solution(fresh_db, "workshop/lab-3-row-ownership.sql")
    solved = snapshot(fresh_db)
    conn = connect(fresh_db)
    try:
        lab_reset.apply_database(conn, 2)
        lab_reset.apply_database(conn, 4)
    finally:
        conn.close()
    assert snapshot(fresh_db) == solved
    conn = connect(fresh_db)
    try:
        lab_reset.apply_database(conn, 3)
    finally:
        conn.close()
    assert snapshot(fresh_db) == fresh


def test_a_reset_is_idempotent(fresh_db: Cluster) -> None:
    fresh = snapshot(fresh_db)
    conn = connect(fresh_db)
    try:
        for lab in (2, 3, 4, 2, 3, 4):
            lab_reset.apply_database(conn, lab)
    finally:
        conn.close()
    assert snapshot(fresh_db) == fresh


def _private(cluster: Cluster) -> Any:
    import psycopg
    from psycopg.rows import dict_row
    return psycopg.connect(host=str(cluster.socket), port=5432, user="postgres",
                           dbname="postgres", autocommit=True, row_factory=dict_row)


def _pay_jessica(cluster: Cluster) -> Dict[str, Any]:
    """Lab 4 as the app writes it: her request, the review that answers it, Nadia's approval,
    the credit and the Gateway's audit row under the review's write key."""
    from services import store_tools
    from services.turn_identity import new_turn_id

    reason = "Two returned items, received"
    with _private(cluster) as conn:
        run = lab4_policy._runner(conn)
        asked, investigated = new_turn_id(), new_turn_id()
        store_tools.open_credit_request(
            run, customer_id="CUST-JESSICA", reason="Please ask a person about a store credit",
            source_turn_id=asked, requested_by_sub="sub-jessica", requester_kind="shopper")
        review = store_tools.open_credit_review(
            run, customer_id="CUST-JESSICA", amount_cents=10000, reason=reason,
            source_turn_id=investigated, requested_by_sub="sub-nadia",
            requester_kind="operator", order_ids=[20, 21])
        store_tools.answer_credit_requests(run, customer_id="CUST-JESSICA",
                                           investigation_turn_id=investigated,
                                           review_id=review.id)
        run("UPDATE pellier.approvals SET status = 'approved', decided_by = 'sub-nadia', "
            "decided_at = now() WHERE id = %s", (review.id,))
        hash_ = run("SELECT action_hash FROM pellier.approvals WHERE id = %s",
                    (review.id,))[0]["action_hash"]
        key = store_tools.execution_idempotency_key(review.id, hash_)
        paid = store_tools.give_store_credit(run, customer_id="CUST-JESSICA", amount_cents=10000,
                                             reason=reason, idempotency_key=key,
                                             issued_by="sub-nadia")
        assert paid["status"] == "success", paid
        run("INSERT INTO pellier.tool_audit (session_id, tool, caller, args, result, latency_ms) "
            "VALUES ('turn-desk', 'give_store_credit', 'gateway', %s::jsonb, %s::jsonb, 7)",
            (json.dumps({"idempotency_key": key}), json.dumps(paid)))
        probe = lab4_policy.ensure_probe_review(conn, staff_sub="sub-nadia")
        lab4_policy.record_probe_attempt(conn, probe["id"], lab4_policy.attempt_for(
            {"outcome": "deny", "cedar_denial": True}, probe["idempotency_key"], {}))
    return {"review": review.id, "key": key, "probe": probe["id"]}


def _absence(cluster: Cluster) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(cluster.bin / "psql"), "-X", "-h", str(cluster.socket), "-U", "postgres",
         "-d", "postgres", "-P", "pager=off", "-f", str(REPO / "workshop" / "lab-4-absence.sql")],
        capture_output=True, text=True, timeout=60)


def test_after_a_lab_four_reset_jessica_is_paid_once_more_under_a_new_key(
    request: pytest.FixtureRequest,
) -> None:
    """Pay, reset, pay again, on a cluster of its own: tool_audit rows never leave a cluster.
    The first round's audit row stays, and the new review's id is new, so its write key never
    meets that row and the absence check reads 0 and 0, then 1 and 1, as on a first run."""
    with fresh_db_copy(request.session) as cluster:
        first = _pay_jessica(cluster)
        conn = connect(cluster)
        try:
            lab_reset.apply_database(conn, 4)
        finally:
            conn.close()
        left = cluster.psql(
            "SELECT (SELECT count(*) FROM pellier.store_credits) || ' ' "
            "|| (SELECT count(*) FROM pellier.approvals WHERE customer_id = 'CUST-JESSICA') || ' ' "
            "|| (SELECT count(*) FROM pellier.orders WHERE store_credit_id IS NOT NULL) || ' ' "
            "|| (SELECT count(*) FROM pellier.tool_audit)")
        assert left == "0 0 0 1", "her rows are gone; the audit row stays"

        second = _pay_jessica(cluster)
        assert second["review"] > first["probe"] > first["review"]
        assert second["key"] != first["key"]
        done = _absence(cluster)
        assert done.returncode == 0, done.stdout + done.stderr
        assert list(psql_tables.table_with(done.stdout, "Request")) == [
            {"Request": "Denied $100.01 request", "Credit rows": "0",
             "Audit rows that applied it": "0"},
            {"Request": "Jessica's $100.00 credit", "Credit rows": "1",
             "Audit rows that applied it": "1"}]
        assert "Lab 4 absence check passed" in done.stdout


# Evidence a reset must not let a check read ------------------------------------------------

MARCO_ROW = """
INSERT INTO pellier.tool_audit (session_id, tool, caller, args, result, latency_ms)
VALUES ('persona-marco-reset-test', 'check_stock', 'stock',
        '{"agent": "stock", "turn_id": "turn-reset-%(tag)s", "grant": ["check_stock"],
          "product_query": "Hadley"}', '{"status": "success"}', 5)
"""
THEO_ROW = """
INSERT INTO pellier.tool_audit (session_id, tool, caller, args, result, latency_ms,
                                build_fingerprint)
VALUES ('turn-reset-%(tag)s', 'get_tickets', 'gateway', '{"customer_id": "CUST-THEO"}',
        '{"status": "success"}', 5, 'abc123')
"""
ANNA_ROW = """
INSERT INTO pellier.retrieval_receipts (session_id, turn_id, query_hash, search_plan)
VALUES ('persona-anna-reset-test', 'turn-reset-%(tag)s', 'h', '{}')
"""


def database_now(cluster: Cluster) -> datetime:
    return datetime.fromisoformat(cluster.psql("SELECT clock_timestamp()").replace(" ", "T"))


def reset_here(cluster: Cluster, lab: int) -> None:
    check.record_reset_point(lab, database_now(cluster))


def test_lab_two_ignores_a_stock_turn_from_before_its_reset(fresh_db: Cluster) -> None:
    fresh_db.psql(MARCO_ROW % {"tag": "before"})
    conn = connect(fresh_db)
    try:
        assert lab2_check.latest_stock_turn(conn), "the old turn is evidence until a reset"
        reset_here(fresh_db, 2)
        assert lab2_check.latest_stock_turn(conn) == []
        finding = lab2_check.judge_2a(conn)
        assert finding.state == check.NOT_YET
        assert "send the requests again since your reset" in finding.next_step
        assert check.render(finding).count("since your reset") == 1
        recorded = lab2_check.judge_recorded_2b(conn)
        assert recorded.state == check.NOT_YET
        assert "send the requests again since your reset" in recorded.next_step
        fresh_db.psql(MARCO_ROW % {"tag": "after"})
        rows = lab2_check.latest_stock_turn(conn)
        assert rows and "turn-reset-after" in json.dumps(rows[0]["args"])
    finally:
        conn.close()


def test_lab_three_ignores_gateway_reads_from_before_its_reset(fresh_db: Cluster) -> None:
    fresh_db.psql(THEO_ROW % {"tag": "lab3-before"})
    cfg = {"DB_HOST": str(fresh_db.socket), "DB_PORT": "5432", "DB_NAME": "postgres",
           "DB_USER": "postgres", "DB_PASSWORD": ""}
    before = lab3_check.read_rows(cfg)
    assert before["build"] and before["tickets"]
    reset_here(fresh_db, 3)
    after = lab3_check.read_rows(cfg)
    assert after["build"] is None and after["tickets"] == []
    assert lab3_check.judge_build(after["build"], "abc123").state == check.NOT_YET
    assert "since your reset" in lab3_check.judge_build(after["build"], "abc123").next_step
    fresh_db.psql(THEO_ROW % {"tag": "lab3-after"})
    again = lab3_check.read_rows(cfg)
    assert again["build"]["turn_id"] == "turn-reset-lab3-after"
    assert [row["turn_id"] for row in again["tickets"]] == ["turn-reset-lab3-after"]


def test_lab_one_ignores_a_receipt_from_before_its_reset(fresh_db: Cluster) -> None:
    fresh_db.psql(ANNA_ROW % {"tag": "before"})
    conn = connect(fresh_db)
    try:
        with conn.cursor() as cur:
            cur.execute(lab1_retry._LATEST_RECEIPT,
                        {"session": "persona-anna-%", "since": check.reset_point(1)})
            earlier = cur.fetchone()["receipt_id"]
        reset_here(fresh_db, 1)
        finding, rows = lab1_retry.evaluate(conn)
        assert finding.state == check.NOT_YET and rows == []
        assert "no search receipt" in finding.observed
        assert "send the requests again since your reset" in finding.next_step
        fresh_db.psql(ANNA_ROW % {"tag": "after"})
        with conn.cursor() as cur:
            cur.execute(lab1_retry._LATEST_RECEIPT,
                        {"session": "persona-anna-%", "since": check.reset_point(1)})
            assert cur.fetchone()["receipt_id"] > earlier
    finally:
        conn.close()


def test_one_labs_reset_does_not_hide_another_labs_evidence(fresh_db: Cluster) -> None:
    fresh_db.psql(MARCO_ROW % {"tag": "other-lab"})
    reset_here(fresh_db, 3)
    reset_here(fresh_db, 1)
    conn = connect(fresh_db)
    try:
        assert lab2_check.latest_stock_turn(conn)
    finally:
        conn.close()


def test_the_managed_step_relays_its_lines_through_this_process(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """The reset draws a bar while the managed step runs, so the step's own [PASS] and [FAIL]
    lines must come through sys.stdout and sys.stderr, never straight to the terminal."""
    code = lab_reset.relay(
        ["bash", "-c", "echo '  [PASS] rail restored'; echo '  [FAIL] nope' >&2; exit 4"],
        cwd=tmp_path, timeout=30)
    captured = capsys.readouterr()
    assert code == 4
    assert captured.out == "  [PASS] rail restored\n"
    assert captured.err == "  [FAIL] nope\n"


def test_a_managed_step_past_its_limit_is_killed(tmp_path: Path) -> None:
    with pytest.raises(subprocess.TimeoutExpired):
        lab_reset.relay(["bash", "-c", "sleep 30"], cwd=tmp_path, timeout=0.5)
