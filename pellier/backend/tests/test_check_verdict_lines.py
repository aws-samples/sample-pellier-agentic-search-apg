"""A check's last lines: the verdict in colour on a terminal, then what to do next.

Green, red and orange are for a person at a terminal. A pipe, a file and ``NO_COLOR`` get the same
words with no escape codes, so nothing that reads the output has to strip them. After a pass
the check names the next step, and every command it names exists in the repository.
"""

from __future__ import annotations

import io
import re
import shutil
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "scripts"))

import lab_run  # noqa: E402
import provision_agentcore_end_to_end as deploy  # noqa: E402
import workshop_check as check  # noqa: E402

GREEN, RED, OFF = "\033[32m", "\033[31m", "\033[0m"
SQL_FILES = sorted([*REPO.glob("workshop/*.sql"), *REPO.glob("workshop/starters/*.sql"),
                    *REPO.glob("solutions/*/sql/*.sql")])
VERDICT = re.compile(r"(?:check|reconstruction) (passed|failed)'")
COMMAND = re.compile(r"(?:uv run (scripts/\S+\.py)|psql -f (\S+\.sql))")


@pytest.fixture
def at_a_terminal(monkeypatch) -> None:
    """pytest replaces sys.stdout for each test phase, so the terminal test itself is patched."""
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setattr(check, "_is_terminal", lambda stream: True)


def test_colour_follows_the_stream_it_is_asked_about(monkeypatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    terminal = io.StringIO()
    terminal.isatty = lambda: True  # type: ignore[method-assign]
    assert check.colour_enabled(terminal) is True
    assert check.colour_enabled(io.StringIO()) is False


def test_a_verdict_is_plain_when_the_output_is_not_a_terminal(monkeypatch) -> None:
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    assert check.closing("Lab 1A check", True) == "Lab 1A check passed"
    assert check.closing("Lab 1A check", False) == "Lab 1A check failed"


def test_a_pass_is_green_and_a_failure_red_at_a_terminal(at_a_terminal) -> None:
    assert check.closing("Lab 1A check", True) == f"{GREEN}Lab 1A check passed{OFF}"
    assert check.closing("Lab 1A check", False) == f"{RED}Lab 1A check failed{OFF}"


@pytest.mark.parametrize(("name", "value"), [("NO_COLOR", "1"), ("TERM", "dumb")])
def test_a_terminal_that_asks_for_no_colour_gets_none(at_a_terminal, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    assert check.closing("Lab 1A check", False) == "Lab 1A check failed"


def test_an_unfinished_state_is_orange_not_green_or_red(at_a_terminal) -> None:
    orange = "\033[38;5;208m"
    assert check.paint("NOT YET PASSED", check.NOT_YET) == f"{orange}NOT YET PASSED{OFF}"
    assert check.paint("COULD NOT CHECK", check.COULD_NOT_CHECK) == \
        f"{orange}COULD NOT CHECK{OFF}"


@pytest.mark.parametrize("state", check.STATES)
def test_the_colour_never_changes_the_box(at_a_terminal, monkeypatch, state) -> None:
    finding = check.Finding("1A", "the vector search ranks by meaning", state, "expected",
                            "observed", ["evidence"])
    coloured = check.render(finding)
    monkeypatch.setenv("NO_COLOR", "1")
    plain = check.render(finding)
    assert coloured != plain
    assert check.plain(coloured) == plain
    assert coloured.count("\033[") == 2


def test_a_pass_says_what_to_do_next_and_a_failure_does_not() -> None:
    passed = check.closing("Lab 2A check", True, "2A").splitlines()
    assert passed[:2] == ["Lab 2A check passed", ""]
    assert passed[2] == ('Next  In the guide, open Task 2B and read "Ask about a product '
                         'Pellier does not carry".')
    assert passed[3] == "      Then run: uv run scripts/lab_run.py send --lab 2 --task 2B"
    assert check.closing("Lab 2A check", False, "2A") == "Lab 2A check failed"
    assert check.closing("Lab 1A check", True, "1A") == "Lab 1A check passed"


def test_every_task_has_a_next_step() -> None:
    """Every pass names its next step, except 1A's: its pass line is its last line and the
    guide's Next button leads on to Task 1B."""
    assert sorted(check.NEXT_AFTER_PASS) == sorted(set(lab_run.TASKS) - {"1A"})


def test_every_next_names_the_guide_step_before_the_command() -> None:
    for steps in [*check.NEXT_AFTER_PASS.values(), *lab_run.NEXT_AFTER_SEND.values(),
                  *(steps for _told, steps in lab_run.AFTER_2B_SEND.values()),
                  *lab_run.NEXT_AFTER_LAB_SEND.values(), *lab_run.NEXT_AFTER_TASK.values(),
                  *lab_run.NEXT_AFTER_SOLUTION.values(), *lab_run.NEXT_AFTER_FINISH.values(),
                  lab_run.NEXT_AFTER_FAST_TRACK]:
        assert steps[0].startswith("In the guide, open "), steps
        assert all(not step.startswith("In the guide") for step in steps[1:])


def _commands(lines) -> list:
    return [found for line in lines for found in COMMAND.findall(line)]


def test_every_command_a_next_line_names_exists() -> None:
    lines = [line for steps in check.NEXT_AFTER_PASS.values() for line in steps]
    lines += [line for steps in lab_run.NEXT_AFTER_SEND.values() for line in steps]
    lines += [line for steps in lab_run.NEXT_AFTER_LAB_SEND.values() for line in steps]
    lines += [line for steps in lab_run.NEXT_AFTER_TASK.values() for line in steps]
    lines += [line for steps in lab_run.NEXT_AFTER_SOLUTION.values() for line in steps]
    lines += [line for steps in lab_run.NEXT_AFTER_FINISH.values() for line in steps]
    lines += lab_run.NEXT_AFTER_FAST_TRACK
    lines += [line for path in SQL_FILES for line in path.read_text().splitlines()
              if line.lstrip().startswith(r"\echo '") and ("uv run" in line or "Next:" in line)]
    named = _commands(lines)
    assert len(named) > 20
    for script, sql in named:
        assert (REPO / (script or sql)).exists(), script or sql


@pytest.mark.parametrize("task", sorted({task for task, _ in lab_run.NEXT_AFTER_SEND}))
def test_a_send_names_the_fault_before_the_fix_and_the_check_after(task, tmp_path) -> None:
    source, label, starter = lab_run.SEND_REGIONS[task]
    assert check.region_state(REPO / source, label, REPO / starter) == check.STARTER
    before = lab_run.next_after_send(int(task[0]), task)
    assert before == lab_run.NEXT_AFTER_SEND[(task, True)]
    for name in (source, starter):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / name, tmp_path / name)
    edited = (tmp_path / source).read_text().replace(
        f"WORKSHOP - {label}: START ===", f"WORKSHOP - {label}: START ===\n-- my fix\n# my fix")
    (tmp_path / source).write_text(edited)
    after = lab_run.next_after_send(int(task[0]), task, repo=tmp_path)
    assert after == lab_run.NEXT_AFTER_SEND[(task, False)] != before


def test_a_whole_lab_send_names_its_check_only_where_one_follows() -> None:
    assert lab_run.next_after_send(3, None)[-1] == "uv run scripts/lab3_check.py --task 3B"
    assert lab_run.next_after_send(1, None) == []


def test_every_sql_verdict_is_coloured_only_at_a_terminal() -> None:
    """The verdict line itself stays as it was; the lines around it switch the colour on and
    off, and print nothing unless stderr is a terminal and NO_COLOR is unset."""
    seen = 0
    for path in SQL_FILES:
        lines = path.read_text().splitlines()
        for number, line in enumerate(lines):
            found = VERDICT.search(line)
            if not found or "RAISE EXCEPTION" in line:
                continue
            seen += 1
            code = "32" if found.group(1) == "passed" else "31"
            guard = r'\echo -n `[ -t 2 ] && [ -z "${NO_COLOR+x}" ] && printf '
            assert lines[number - 1].strip() == guard + rf"'\033[{code}m' || true`", path.name
            assert lines[number + 1].strip() == guard + r"'\033[0m' || true`", path.name
    assert seen >= 30

def test_a_catch_up_asks_its_commands_for_no_next_block(monkeypatch) -> None:
    """finish and fast-track run the next step themselves, so a Next block would mislead."""
    monkeypatch.delenv(check.NO_NEXT_ENV, raising=False)
    with lab_run._no_next_lines():
        assert check.closing("Lab 1B check", True, "1B") == "Lab 1B check passed"
    assert "open Lab 2" in check.closing("Lab 1B check", True, "1B")
    assert "quiet_next=1" in lab_run._executable(["psql", "-f", "x.sql"])


def test_every_sql_next_block_stays_quiet_inside_a_catch_up() -> None:
    """A pass asks for a Next only outside a catch-up: ``\\if :{?quiet_next}`` is empty and its
    ``\\else`` holds the block. A failure's Next always prints, so it sits outside it."""
    blocks = 0
    for path in SQL_FILES:
        lines = [line.strip() for line in path.read_text().splitlines()]
        for number, line in enumerate(lines):
            if line == r"\if :{?quiet_next}":
                blocks += 1
                assert lines[number + 1] == r"\else", path.name
                assert lines[number + 2] == "\\echo ''", path.name
                assert lines[number + 3].startswith(("\\echo 'Next  ", "\\echo 'Next: ")), path.name
    assert blocks == 10


def _managed(state: str, observed: str) -> check.Finding:
    return check.Finding("4A", "the Gateway enforces your rule", state, "expected", observed)


def test_a_right_rule_that_is_not_deployed_yet_is_not_called_a_failure(at_a_terminal) -> None:
    """Task 4A runs its check between the fix and the deploy. Nothing is wrong at that point,
    so the closing line is orange, says what is still to do and gives the deploy command."""
    import lab4_policy

    waiting = _managed(check.NOT_YET, lab4_policy.NOT_DEPLOYED)
    lines = lab4_policy.closing(True, waiting).splitlines()
    assert check.plain(lines[0]) == lab4_policy.NOT_DEPLOYED_CLOSING
    assert "failed" not in lines[0] and lines[0].startswith("\033[38;5;208m")
    assert lines[1] == "" and lines[2].startswith("Next  In the guide, open Task 4A")
    assert check.plain(lines[-1]).strip() == "Then run: " + lab_run.DEPLOY
    assert lines[-1].endswith(check.COMMAND_COLOUR + lab_run.DEPLOY + "\033[0m"), (
        "at a terminal the command to run is bold")


def test_every_other_4a_outcome_keeps_its_pass_or_fail_line(at_a_terminal) -> None:
    import lab4_policy

    waiting = _managed(check.NOT_YET, lab4_policy.NOT_DEPLOYED)
    wrong_rule = lab4_policy.closing(False, waiting)
    deployed_wrong = lab4_policy.closing(
        True, _managed(check.NOT_YET, "your rule is deployed but did not pass Part 1"))
    passed = lab4_policy.closing(True, _managed(check.PASSED, "Cedar denied it"))
    assert wrong_rule == deployed_wrong == f"{RED}Lab 4A check failed{OFF}"
    assert passed.splitlines()[0] == f"{GREEN}Lab 4A check passed{OFF}"


def test_a_long_next_sentence_wraps_at_a_word_and_a_command_stays_whole() -> None:
    """Event 2026-11-10: a 131-column Next sentence broke mid-word at the terminal's edge."""
    for steps in [*check.NEXT_AFTER_PASS.values(), *lab_run.NEXT_AFTER_SEND.values()]:
        lines = check.next_lines(steps, width=100).splitlines()
        commands: list = []
        for step in steps[1:]:
            commands += (["Then run: " + step] if len("      Then run: " + step) <= 100
                         else ["Then run:", step])
        told = lines[:len(lines) - len(commands)]
        assert all(len(line) <= 100 for line in lines), lines
        assert " ".join(line.removeprefix("Next  ").strip() for line in told) == steps[0]
        assert [line.strip() for line in lines[len(told):]] == commands
    assert len(check.next_lines(check.NEXT_AFTER_PASS["4B"], width=100).splitlines()) == 5


def test_the_4b_next_waits_for_every_line_a_lab_4_deploy_can_end_with() -> None:
    """Event 2026-12-14: 4B passed mid-deploy, so Execute again met the old Cedar rule.

    After Lab 3 a Lab 4 deploy usually ends with ALREADY_ON_AGENTCORE. It prints the moved line
    only when Pellier was back on the local agents, and the printed retry ends with the
    lab3-start.sh --lab-4 closing line.
    """
    words = check.NEXT_AFTER_PASS["4B"][0]
    moved = "Pellier is now using AgentCore."
    retry = "The check request ran on AgentCore Runtime and Gateway."
    assert deploy.MOVED_ONTO_AGENTCORE.startswith(moved)
    assert f'closing="{retry}"' in (REPO / "scripts" / "lab3-start.sh").read_text()
    assert "Pellier workshop terminal" in words
    for line in (deploy.ALREADY_ON_AGENTCORE, moved, retry):
        assert f'"{line}"' in words, line


@pytest.mark.parametrize("count, expected", [
    (0, "0 tool_audit rows"), (1, "1 tool_audit row"), (2, "2 tool_audit rows"),
])
def test_a_count_takes_the_singular_only_for_one(count: int, expected: str) -> None:
    assert check.counted(count, "tool_audit row") == expected


STOP = re.compile(r"DO \$fail\$ BEGIN RAISE EXCEPTION '([^']*)'; END \$fail\$;")
BRANCH = re.compile(r"\\(?:if|elif|else)\b")
# A 1280-pixel laptop window gives Code Editor's terminal about 85 columns.
LAPTOP_COLUMNS = 84


def _run_as(path: Path) -> list[str]:
    """The paths a participant gives psql for one file: its own, and its ``labs/`` link."""
    links = [link for link in REPO.glob("labs/*/*.sql") if link.resolve() == path.resolve()]
    return [str(found.relative_to(REPO)) for found in [path, *links]]


def test_a_sql_file_that_stops_says_so_and_names_the_line_to_read() -> None:
    """A lab's SQL file ends a failed run by raising an error: that undoes its change and
    gives psql a failing exit status. psql prints it as ``psql:<file>:<line>: ERROR:  <words>``,
    which reads like a crash on that line. So the words say the stop is deliberate and name
    the line that tells the participant what to do, and the whole line fits a laptop terminal."""
    seen = 0
    for path in SQL_FILES:
        lines = path.read_text().splitlines()
        for index, line in enumerate(lines):
            found = STOP.search(line)
            if not found:
                continue
            seen += 1
            indent = len(line) - len(line.lstrip())
            start = max(i for i in range(index) if BRANCH.match(lines[i].strip())
                        and len(lines[i]) - len(lines[i].lstrip()) < indent)
            named = "Next" if any(r"\echo 'Next" in said for said in lines[start:index]) \
                else "Observed"
            where = f"{path.relative_to(REPO)}:{index + 1}"
            assert found.group(1) == f"stopped on purpose; see {named}", where
            if path.parent.name != "workshop":
                continue
            for run_as in _run_as(path):
                shown = f"psql:{run_as}:{index + 1}: ERROR:  {found.group(1)}"
                assert len(shown) <= LAPTOP_COLUMNS, shown
    assert seen == 30
