#!/usr/bin/env python3
"""Finish a lab with provided answers and checks, or fast-track Labs 1 and 2.

``finish --lab N`` finishes just the chosen lab, including its backups,
restart or deployment, requests and checks. It numbers its steps and says how
long each usually takes, and the fast track counts both labs' steps as one run:

    uv run scripts/lab_run.py finish --lab 1

``fast-track`` finishes Labs 1 and 2 in order using that same flow, stopping
at the first failure. It takes no lab or task arguments:

    uv run scripts/lab_run.py fast-track

``local`` puts Pellier back on the local agents after Lab 3's deploy, when a participant
chooses to return to Lab 1 or 2. It writes the setting, restarts the backend and says where
Pellier runs. A catch-up never does this on its own:

    uv run scripts/lab_run.py local

A task that opens with its own request sends just that one with ``--task``:

    uv run scripts/lab_run.py send --lab 1 --task 1A

``solution --task`` installs one task's answer and nothing else. It prints the change
from your file to the answer, keeps your file beside its editor link as ``.bak`` (a later,
different attempt as ``.bak.2`` and on, so none is overwritten), restarts the backend when a
backend file changed, and names the next command. A SQL or Cedar answer is only installed;
running the SQL file or deploying is that next command:

    uv run scripts/lab_run.py solution --lab 1 --task 1A

``finish`` is a lab's "Running behind?" sequence as one command. It keeps your files as
``.bak`` (as ``solution --task`` does), puts the lab's answers in place, runs the lab's
SQL file, restart or deploy, sends its requests and runs every check, stopping at the
first failure. Lab 4's finish also does Nadia's approval and execution in the Operator,
then proves the same-key replay. Run again, it never opens a second credit: an approved
review is finished rather than reopened, and a credited one is only replayed:

    uv run scripts/lab_run.py finish --lab 3

``reset`` puts one lab back to its as-shipped start, leaving the other labs alone: its
files, its database piece, its AgentCore state and the backend. It records a reset point so
the lab's checks ignore turns from before it (scripts/lab_reset.py has the detail):

    uv run scripts/lab_run.py reset --lab 2

``restart`` restarts the backend so it serves an edited file, as ``sudo systemctl restart
pellier`` does, with a bar while it runs and until the backend answers:

    uv run scripts/lab_run.py restart

A third action is for whoever is helping a stuck participant, and the guide
does not show it. ``diff`` prints what ``solution`` would change, without
changing it: a unified diff per task file, the finished version as '-' lines
and the participant's file as '+' lines.

    uv run scripts/lab_run.py diff --lab 2

``solution`` copies the lab's supplied answers over the files its tasks edit,
using the map in ``workshop/participant-files.json`` (the files the
``labs/0N-*/solution/`` folders link to). An entry marked ``optional`` is a Go
deeper Build, not a task, so ``solution`` and ``diff`` leave it alone. It
neither restarts the backend nor deploys; the block's next command does that.

``send`` makes the lab's requests through the local backend, the way Ask
Pellier does: each shopper signs in as their Cognito test user and starts a
new conversation, and the requests are that lab's required ones in
``data/scenarios.json``. Every turn must run on the lab's path, in process for
Labs 1 and 2 and through AgentCore Runtime and Gateway for Labs 3 and 4. Lab 4
then does Nadia's part in the Operator: investigate Jessica's case, approve
the credit the Advisor proposes, and execute it. A Cedar deployment takes a
few minutes to apply, so an execution that Cedar still denies, or that the
Gateway cannot yet answer, is retried. ``--shopper-only`` stops before
Nadia's part, so the participant makes that decision in the Operator; its last line is
Nadia's sign-in, read from the workshop's test-credentials file:

    uv run scripts/lab_run.py send --lab 4 --shopper-only

Each step prints ``+ OK`` or ``x FAIL``. The first failure stops the command
with exit status 1.
"""

from __future__ import annotations

import argparse
import contextlib
import difflib
import http.client
import json
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import urllib.error
import urllib.request
from datetime import datetime
from typing import (Any, Callable, Dict, Iterable, Iterator, List, NamedTuple, Optional,
                    Sequence, TextIO, Tuple)

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import deploy_lock  # noqa: E402  (sibling module)
try:
    import live_view  # noqa: E402  (sibling module)
except Exception as exc:  # noqa: BLE001  (display only: every command must still run)
    # A box patched without the file, or a fault in it, costs the live view, never a command:
    # sends print the plain trace. The suite fails on this (test_lab_run_live.py).
    live_view = None
    LIVE_VIEW_UNAVAILABLE = f"{type(exc).__name__}: {exc}"
else:
    LIVE_VIEW_UNAVAILABLE = ""
import lab_reference  # noqa: E402  (sibling module)
import lab_reset  # noqa: E402  (sibling module)
import reset_participant_exercises as exercises  # noqa: E402  (sibling module)
import workshop_check as check  # noqa: E402  (sibling module)
from wait_progress import Progress, clock, waiting  # noqa: E402  (sibling module)

REPO = pathlib.Path(__file__).resolve().parents[1]
# The .env the backend loads; send reads its USE_AGENTCORE_RUNTIME before any request.
ENV_FILE = REPO / ".env"
BASE_URL = os.environ.get("BASE_URL", "http://localhost:8000")

IN_PROCESS, MANAGED = "in-process", "gateway-mcp"
RAIL_NAMES = {IN_PROCESS: "in process", MANAGED: "on AgentCore Runtime and Gateway"}
LAB_RAIL = {1: IN_PROCESS, 2: IN_PROCESS, 3: MANAGED, 4: MANAGED}
# Going back to the local agents is the participant's own choice, one command; a local lab's
# catch-up on AgentCore only names it. The helper is the one every reset runs.
SWITCH_TO_LOCAL = "uv run scripts/lab_run.py local"
BACK_TO_AGENTCORE = "bash scripts/lab3-start.sh theo"
RAIL_HELPER = "scripts/reset-agentcore-lab.sh"

# Each lab's conversations, in order: the shopper and the journey stages of the
# required requests they send. Theo's ticket and household requests share one
# conversation because the second refers to the first.
CONVERSATIONS = {
    1: [("anna", ("establish",)), ("anna", ("exercise",))],
    2: [("marco", ("exercise", "prove"))],
    3: [("theo", ("establish",)), ("theo", ("exercise", "prove"))],
    4: [("jessica", ("establish",))],
}
# A task can open with its own request, sent alone with ``--task``; each builds on the one
# before. 1A is Anna's first sentence, whose ranking shows the vector search, and 1B the same
# sentence with her requirements, which needs the fallback. 2A is Marco's Brooklyn count, which
# only check_stock can answer, and 2B the cape Pellier never carried, which check_stock
# misreads once 2A connects it. 3A is Theo's ticket question on the managed starter, which
# cannot read tickets until get_tickets is published. Without ``--task`` a lab sends all of
# its requests, so the newest turn is still the one each check judges.
TASK_CONVERSATIONS = {
    "1A": [("anna", ("establish",))],
    "1B": [("anna", ("exercise",))],
    "2A": [("marco", ("prove",))],
    "2B": [("marco", ("exercise",))],
    "3A": [("theo", ("exercise",))],
}
DEPLOY = 'uv run scripts/provision_agentcore_end_to_end.py --repo-path "$PWD" --mode participant'
TASKS = ("1A", "1B", "2A", "2B", "3A", "3B", "4A", "4B")
PSQL = "psql -f"
# What proves each task once its answer is in place, naming files by their editor link.
NEXT_AFTER_TASK = {
    "1A": ['In the guide, open Task 1A and read "Prove the search ranks by meaning".',
           "uv run scripts/lab1_check.py --task 1A"],
    "1B": ['In the guide, open Task 1B and go to the step just below the two tabs.',
           "uv run scripts/lab_run.py send --lab 1 --task 1B",
           "uv run scripts/lab1_check.py --task 1B"],
    "2A": ['In the guide, open Task 2A and read "Ask again and check the warehouse record".',
           "uv run scripts/lab_run.py send --lab 2 --task 2A",
           "uv run scripts/lab2_check.py --task 2A"],
    "2B": ['In the guide, open Task 2B and go to the step just below the two tabs.',
           f"{PSQL} labs/02-ground/2B-check-stock.sql", "uv run scripts/lab2_check.py --task 2B"],
    "3A": ['In the guide, open Task 3A and read "Prove the fix".',
           "uv run scripts/lab3_check.py --task 3A", DEPLOY],
    "3B": ['In the guide, open Task 3B and go to the step just below the two tabs.',
           f"{PSQL} labs/03-deploy/3B-row-ownership.sql"],
    "4A": ['In the guide, open Task 4A and read "Check your rule, then deploy it".',
           "uv run scripts/lab4_check.py --task 4A", DEPLOY],
    "4B": ['In the guide, open Task 4B and go to the step just below the two tabs.',
           f"{PSQL} labs/04-govern/4B-credit-writer.sql",
           "uv run scripts/lab4_check.py --task 4B"],
}
BACKEND_DIR = "pellier/backend/"
NEXT_AFTER_SOLUTION = {
    1: ['In the guide, open Task 1A and read "Prove the search ranks by meaning".',
        "uv run scripts/lab_run.py send --lab 1"],
    2: ['In the guide, open Task 2B and read "Prove the fix".',
        "psql -f labs/02-ground/2B-check-stock.sql", "uv run scripts/lab_run.py send --lab 2"],
    3: ['In the guide, open Task 3B and read "Start the deploy".', DEPLOY],
    4: ['In the guide, open Task 4A and read "Check your rule, then deploy it".', DEPLOY],
}

OPERATOR = "nadia"
CREDIT_CLIENT = "CUST-JESSICA"
POLICY_ALLOW, POLICY_DENY, POLICY_INCOMPLETE = "ALLOW", "DENY", "EVALUATION_INCOMPLETE"
HEALTH_WAIT_SECONDS = 120
POLICY_WAIT_SECONDS = 420
RETRY_SECONDS = 30
# Usual durations for the progress bars: the backend answering after a restart (about 2 s on
# event 14, 2026-10-24), and Cedar's first ALLOW after a Lab 4 deploy (35 s to about a minute on
# the October 2026 test events).
HEALTH_TYPICAL_SECONDS = 3
POLICY_TYPICAL_SECONDS = 60
# systemctl restart returns once the unit's ExecStartPre steps are done: 0.4 s on event 14 with
# the frontend bundle current, about 14 s on the start that has to build it.
RESTART_TYPICAL_SECONDS = 2
# A managed turn's steps arrive in one batch at the end: 20 s, 14 s and 5 s for Lab 3's three
# requests on event 12 (2026-10-23).
TURN_TYPICAL_SECONDS = 20
TURN_TIMEOUT_SECONDS = 300
# A turn with no complete event by its deadline has failed: about four times the slowest turn on
# the October 2026 test events (14 s in process, 20 s on AgentCore), and well inside the backend's
# own 120 s silence limit, so a stalled model is noticed at the deadline rather than at 2 minutes.
TURN_DEADLINE_SECONDS = {IN_PROCESS: 60, MANAGED: 90}
# A turn the model or the server fails (a throttled model, a missed deadline, a 5xx) is sent
# again, up to TURN_ATTEMPTS in all. A shopper turn writes nothing a second send could double:
# its tools read, and a credit request resolves to the one already open.
# The resends spread out (5 s, then 20 s): a model that is briefly unavailable, as Bedrock was
# for minutes at a time on the 2026-10-26 test event, is more likely back by the third send.
TURN_ATTEMPTS = 3
TURN_RETRY_SECONDS = 5
TURN_RETRY_GROWTH = 4
# A check that judges the newest turn reads what the model chose to do, so with the answers in
# place a failure is that turn's, not the code's: the request is sent again, up to CHECK_ATTEMPTS
# looks in all. The value is what to send: a task's own request, or the lab's (None).
CHECK_ATTEMPTS = 3
TURN_JUDGED_CHECKS: Dict[str, Optional[str]] = {"1B": "1B", "2A": "2A", "3B": None}
# Every resend in one command, of a turn or of a check's request, starts within this many seconds
# of the command's first failure. A slow model then costs a bounded wait and a clear message, not
# nested retries: the fast track stays inside the 5-minute catch-up slot even when every turn
# stalls.
RETRY_BUDGET_SECONDS = 90
SLOW_MODEL = ("Pellier's model is slow or busy right now; your files are fine. Run the same "
              "command again in a minute.")
_retry_deadline: Optional[float] = None


def may_retry() -> bool:
    """Whether a resend may start: the command's first failure opens the budget."""
    global _retry_deadline
    if _retry_deadline is None:
        _retry_deadline = time.monotonic() + RETRY_BUDGET_SECONDS
    return time.monotonic() < _retry_deadline


class LabRunError(Exception):
    """A step failed. The message says what happened and what to do next."""


class TurnFailed(LabRunError):
    """The model or the stream failed partway through a turn; the same request may succeed."""


class BackendError(LabRunError):
    """The backend answered with an HTTP error."""

    def __init__(self, status: int, detail: str, path: str) -> None:
        super().__init__(f"{path} answered HTTP {status}: {detail}")
        self.status = status
        self.detail = detail


class BackendTimeout(LabRunError):
    """The backend took the request but did not answer within the timeout."""


# Shown after a task's file changes. The link is touched so an open tab reloads by itself;
# this line covers a tab that still shows the old lines.
RELOAD_HINT = ("If the file is open and still shows your old lines, "
               "close its tab and open it again.")


def ok(message: str) -> None:
    print(lab_reset.status("+ OK", message), flush=True)


def wait(message: str) -> None:
    print(lab_reset.status("- WAIT", message), flush=True)


def fail(message: str) -> None:
    print(lab_reset.status("x FAIL", message, stream=sys.stderr), file=sys.stderr, flush=True)


def say(text: str) -> None:
    """A sentence indented two columns, broken at words to the terminal."""
    print(check.wrapped("  ", text), flush=True)


def print_reload_hint() -> None:
    say(RELOAD_HINT)


def print_next(*steps: str) -> None:
    """The next step: the guide page to read first, then each command whole on its own line
    so it copies and pastes as one command."""
    print_next_steps(steps)


def print_nadia_next() -> None:
    """Lab 4's closing after Jessica's request: Nadia's part, then where her password is."""
    print_next('In the guide, open Task 4A and read "Sign in as Nadia". Then, as Nadia in the '
               "Operator, investigate Jessica's case, approve the proposed credit and select "
               "Execute.")
    print("", flush=True)
    say(nadias_sign_in())


def print_next_steps(steps: Sequence[str]) -> None:
    """What to do next in a few words, then each command whole on its own line."""
    if not steps:
        return
    print("", flush=True)
    for line in check.next_lines(steps, check.terminal_width() - 2).splitlines():
        print(f"  {line}", flush=True)


# The region each task's request depends on and its starter, so a send can say what comes next:
# before the fix the next step looks at the fault, after it the next step is the check.
_STARTERS = "workshop/starters"
SEND_REGIONS = {
    "1A": ("pellier/backend/services/store_tools.py", "Vector search - order by meaning",
           f"{_STARTERS}/lab-1/vector-search.pyfrag"),
    "1B": ("pellier/backend/services/search_plan.py", "Search plan - preserve requirements",
           f"{_STARTERS}/lab-1/preserve-requirements.pyfrag"),
    "2A": ("pellier/backend/agents/stock_agent.py", "Stock agent - definition",
           f"{_STARTERS}/lab-2/stock-agent-definition.pyfrag"),
    "2B": ("workshop/lab-2-check-stock.sql", "Stock check - not carried",
           f"{_STARTERS}/lab-2-check-stock.sql"),
}
NEXT_AFTER_SEND = {
    ("1A", True): ['In the guide, open Task 1A and read "Apply the provided fix".',
                   "uv run scripts/lab_run.py solution --lab 1 --task 1A"],
    ("1A", False): ['In the guide, open Task 1A and read "Prove the search ranks by meaning".',
                    "uv run scripts/lab1_check.py --task 1A"],
    ("2A", True): ['In the guide, open Task 2A, paste the psql block under "Send Marco\'s '
                   'question", then read "Apply the provided fix".',
                   "uv run scripts/lab_run.py solution --lab 2 --task 2A"],
    ("2A", False): ['In the guide, open Task 2A and read "Ask again and check the warehouse '
                    'record".', "uv run scripts/lab2_check.py --task 2A"],
}
NEXT_AFTER_LAB_SEND = {
    3: ['In the guide, open Task 3B and read "Prove the deployed build".',
        "uv run scripts/lab3_check.py --task 3B"],
}


def next_after_send(lab: int, task: Optional[str], repo: pathlib.Path = REPO) -> List[str]:
    """The step that follows a send: by task and whether its region still holds the starter.

    Task 1B's send decides from its turn's evidence instead (``after_1b_send``)."""
    if (task, True) in NEXT_AFTER_SEND:
        path, label, starter = SEND_REGIONS[task]
        untouched = check.region_state(repo / path, label, repo / starter) == check.STARTER
        return NEXT_AFTER_SEND[(task, untouched)]
    return [] if task else NEXT_AFTER_LAB_SEND.get(lab, [])


# ---------------------------------------------------------------------------
# solution
# ---------------------------------------------------------------------------


def solution_files(lab: int, repo: pathlib.Path = REPO) -> List[Dict[str, str]]:
    """The task files whose editor alias sits in this lab's folder; Go deeper files are left out."""
    entries = json.loads((repo / "workshop" / "participant-files.json").read_text("utf-8"))
    mine = [entry for entry in entries
            if entry["alias"].startswith(f"labs/0{lab}-") and not entry.get("optional")]
    if not mine:
        raise LabRunError(f"workshop/participant-files.json lists no files for Lab {lab}")
    return mine


def python_edit_problem(repo: Optional[pathlib.Path] = None) -> Optional[str]:
    """The first lab Python file that does not parse, in words a participant can act on.

    The backend cannot start on a file Python cannot read, so every restart and send would wait
    out the health limit and report only that the backend is down. The usual cause is a pasted
    line that does not start under the lines around it.
    """
    repo = repo or REPO
    entries = json.loads((repo / "workshop" / "participant-files.json").read_text("utf-8"))
    for entry in entries:
        source = repo / entry["source"]
        if source.suffix != ".py" or not source.exists():
            continue
        alias = entry["alias"]
        try:
            compile(source.read_text("utf-8"), alias, "exec")
        except SyntaxError as exc:
            task = pathlib.PurePosixPath(alias).name[:2]
            return (f"{alias}, line {exc.lineno}: {type(exc).__name__}: {exc.msg}. Pellier cannot "
                    "start until this file is valid Python. A pasted line must start under the "
                    "lines around it, with the same spaces in front. Fix that line and save the "
                    "file, or install the answer:\n"
                    f"uv run scripts/lab_run.py solution --lab {task[0]} --task {task}")
    return None


def install_solution(lab: int, repo: pathlib.Path = REPO) -> None:
    """Copy each of the lab's solution files over the file its task edits."""
    for entry in solution_files(lab, repo):
        target, answer = repo / entry["source"], repo / entry["solution"]
        if target.read_bytes() == answer.read_bytes():
            ok(f"{entry['alias']} already holds the solution")
            continue
        ok(_keep(repo, entry["alias"], target.read_bytes()))
        shutil.copyfile(answer, target)
        lab_reference.mark_link_changed(repo, entry["alias"])
        ok(f"{entry['alias']} now holds the solution ({entry['source']})")
    print_next(*NEXT_AFTER_SOLUTION[lab])


def task_files(task: str, repo: pathlib.Path = REPO) -> List[Dict[str, str]]:
    """The files one task edits: its lab's entries whose editor link starts with the task."""
    mine = [entry for entry in solution_files(int(task[0]), repo)
            if pathlib.PurePosixPath(entry["alias"]).name.startswith(task)]
    if not mine:
        raise LabRunError(f"workshop/participant-files.json lists no file for Task {task}")
    return mine


_MARKER = re.compile(r"WORKSHOP - (.+?): (START|END) ===")
_COMMENT = ("#", "--", "//")


def _region_code(text: str, label_hint: Optional[str] = None) -> Tuple[str, List[str]]:
    """The code lines between the START and END markers, and the region's label.

    Comment-only and blank lines are left out, so a stub's long explanation does not bury the
    one line that changes. A file with no marker is read whole.
    """
    lines, label = text.splitlines(), label_hint or ""
    inside = not any(_MARKER.search(line) for line in lines)
    code: List[str] = []
    for line in lines:
        mark = _MARKER.search(line)
        if mark:
            inside, label = mark.group(2) == "START", label or mark.group(1)
        elif inside and line.strip() and not line.strip().startswith(_COMMENT):
            code.append(line.rstrip())
    return label, code


def changed_code(yours: bytes, answer: bytes) -> Tuple[str, List[str]]:
    """The region label and the changed code lines, ``-`` for yours and ``+`` for the answer.

    Each run of changes reads as a diff does, the removed lines before the added ones
    (``ndiff`` prints the shorter side of a replaced block first). Lines keep their
    indentation relative to each other, so a list's items still read as inside it.
    """
    label, mine = _region_code(yours.decode("utf-8", "replace"))
    _, theirs = _region_code(answer.decode("utf-8", "replace"), label)
    changed = [line for line in difflib.ndiff(mine, theirs) if line[:2] in ("- ", "+ ", "  ")]
    shared = min((len(line[2:]) - len(line[2:].lstrip()) for line in changed
                  if line[:2] != "  " and line[2:].strip()), default=0)
    lines: List[str] = []
    run: Dict[str, List[str]] = {"-": [], "+": []}
    for line in [*changed, "  "]:
        if line[:2] == "  ":
            lines += [f"    {sign} {text}" for sign in "-+" for text in run[sign]]
            run = {"-": [], "+": []}
        else:
            run[line[0]].append(line[2 + shared:].rstrip())
    return label, lines


def _print_change(alias: str, yours: bytes, answer: bytes) -> None:
    """The change the answer makes to the participant's file: only the changed code lines
    inside the task's marked region, yours with ``-`` and the answer's with ``+``. The full
    unified diff stays one command away: ``lab_run.py diff``."""
    label, lines = changed_code(yours, answer)
    found = re.search(r"labs/0(\d)-", alias)
    alias_lab = found.group(1) if found else "N"
    print(f"  {pathlib.PurePosixPath(alias).name}   ({label})" if label
          else f"  {pathlib.PurePosixPath(alias).name}", flush=True)
    for line in lines or ["    (the answer changes lines outside the marked region)",
                          f"    Every change: uv run scripts/lab_run.py diff --lab {alias_lab}"]:
        print(line, flush=True)


def install_task(task: str, repo: pathlib.Path = REPO,
                 restart: Optional[Callable[[], None]] = None, next_line: bool = True) -> None:
    """Put one task's answer in place and keep every version it replaces beside it.

    Only the task's own files change, so a later task's work and evidence stay as they
    are. The first version is kept next to the editor link as ``<link>.bak``; a later,
    different attempt goes to ``<link>.bak.2`` and on, so no attempt is ever overwritten.
    ``restart`` runs when a backend file changed, because the app serves what it loaded.
    """
    backend_changed = changed = False
    for entry in task_files(task, repo):
        alias = entry["alias"]
        target, answer = repo / entry["source"], repo / entry["solution"]
        yours, finished = target.read_bytes(), answer.read_bytes()
        if yours == finished:
            ok(f"{alias} already holds the answer")
            continue
        _print_change(alias, yours, finished)
        ok(_keep(repo, alias, yours))
        shutil.copyfile(answer, target)
        lab_reference.mark_link_changed(repo, alias)
        ok(f"{alias} now holds the answer")
        changed = True
        backend_changed = backend_changed or entry["source"].startswith(BACKEND_DIR)
    if changed:
        print_reload_hint()
    if backend_changed and restart is not None:
        restart()
    if next_line:
        print_next(*NEXT_AFTER_TASK[task])


def _keep(repo: pathlib.Path, alias: str, yours: bytes) -> str:
    """Save the participant's version beside the link unless a backup already holds it."""
    return lab_reference.keep_version(repo, alias, yours)


def restart_backend(backend: "Backend", run: Callable[..., Any] = subprocess.run,
                    reason: str = "restarting the backend so it serves the new code", *,
                    confirm_local: bool = False) -> None:
    """Restart the Pellier service the way the guide does, then wait until it is healthy."""
    problem = python_edit_problem()
    if problem:
        raise LabRunError(problem)
    if shutil.which("systemctl") is None:
        raise LabRunError("systemctl is not on this machine, so the backend was not restarted. "
                          "Restart it yourself, then run the next command.")
    command = (["systemctl", "restart", "pellier"] if os.geteuid() == 0
               else ["sudo", "-n", "systemctl", "restart", "pellier"])
    wait(reason)
    with waiting("Restarting the backend", typical=RESTART_TYPICAL_SECONDS):
        restarted = run(command, check=False).returncode == 0
    if not restarted:
        raise LabRunError(f"{shlex.join(command)} failed. Restart the backend yourself "
                          "(sudo systemctl restart pellier), then run the next command.")
    wait_until_healthy(backend, confirm_local=confirm_local)


def switch_to_local(backend: "Backend", run: Callable[..., Any] = subprocess.run,
                    repo: pathlib.Path = REPO, tell_the_way_back: bool = True) -> None:
    """Put Pellier back on the local agents: write the setting, restart, say where it runs.

    Labs 1 and 2 run in process. After Lab 3's deploy the backend answers from AgentCore, so a
    participant who goes back to them chooses this first. A running deploy ends by moving
    Pellier onto AgentCore, so this waits for it instead of racing it. Everything that can stop
    the restart is checked before the setting is written, so a refusal changes nothing.
    ``tell_the_way_back`` is False for a catch-up, which moves Pellier back by itself.
    """
    busy = deploy_lock.running_message(repo)
    if busy:
        raise LabRunError(deploy_lock.wrapped(
            f"{busy} Wait for it to finish, then run this again. Nothing was changed."))
    problem = python_edit_problem()
    if problem:
        raise LabRunError(f"{problem}\nNothing was changed.")
    before = _configured_rail()
    wait("setting Pellier to the local agents")
    # The helper is the one every reset runs. Its own lines are written for a reset, so they
    # are kept for a failure and replaced by plain ones here.
    wrote = run(["bash", str(repo / RAIL_HELPER), "1"], check=False, capture_output=True,
                text=True)
    said = "\n".join(part.strip() for part in (getattr(wrote, "stdout", None),
                                               getattr(wrote, "stderr", None)) if part)
    if wrote.returncode != 0:
        detail = f"\nWhat the step printed, for a facilitator:\n{said}" if said else ""
        raise LabRunError("The setting could not be written, so it was not changed. Nothing was "
                          f"restarted, and Pellier runs as it did before this command.{detail}")
    if "No env file found" in said:
        raise LabRunError("No settings file was found for Pellier, so nothing was written and "
                          "nothing was restarted. Keep this output and ask a facilitator.")
    if _configured_rail() == MANAGED:
        raise LabRunError("Pellier is still set to run on AgentCore after the setting was "
                          "written. Nothing was restarted. Keep this output and ask a "
                          "facilitator.")
    restart_backend(backend, run, reason="restarting the backend on the local agents",
                    confirm_local=True)
    was = "It was already set to them. " if before == IN_PROCESS else ""
    ok(f"Pellier is running on the local agents. {was}Labs 1 and 2 answer in process again; "
       "each send ends Answered by the local agents.")
    if tell_the_way_back:
        say("To move back to AgentCore afterwards, run:")
        print(f"    {BACK_TO_AGENTCORE}", flush=True)


# ---------------------------------------------------------------------------
# diff: what `solution` would change, without changing it
# ---------------------------------------------------------------------------

DIFF_COLORS = {"---": "1", "+++": "1", "@@": "36", "-": "31", "+": "32"}


def _paint(line: str, color: bool) -> str:
    if not color:
        return line
    code = next((c for prefix, c in DIFF_COLORS.items() if line.startswith(prefix)), "")
    return f"\x1b[{code}m{line}\x1b[0m" if code else line


def show_diff(lab: int, repo: pathlib.Path = REPO, color: bool = False) -> int:
    """Print each task file's unified diff against its solution; return 1 if any differ.

    '-' lines are the finished version, the lines ``solution`` would write.
    '+' lines are the participant's file as it is now. Nothing is written.
    """
    differs = 0
    for entry in solution_files(lab, repo):
        expected = (repo / entry["solution"]).read_text("utf-8").splitlines(keepends=True)
        yours = (repo / entry["source"]).read_text("utf-8").splitlines(keepends=True)
        if expected == yours:
            ok(f"{entry['alias']} matches the solution")
            continue
        differs = 1
        lines = difflib.unified_diff(
            expected, yours,
            fromfile=f"expected (Lab {lab} solution: {entry['source']})",
            tofile=f"yours ({entry['source']})")
        for line in lines:
            print(_paint(line.rstrip("\n"), color), flush=True)
    if differs:
        print(check.wrapped("", "'-' lines are the finished version: what this command would "
                                "write."), flush=True)
        print(f"  uv run scripts/lab_run.py solution --lab {lab}", flush=True)
        print("'+' lines are your file as it is now.", flush=True)
    return differs


# ---------------------------------------------------------------------------
# send: the backend, as the Storefront and the Operator call it
# ---------------------------------------------------------------------------


def _error_detail(exc: urllib.error.HTTPError) -> str:
    body = exc.read().decode("utf-8", "replace")
    try:
        detail = json.loads(body).get("detail", body)
    except (ValueError, AttributeError):
        return body.strip()[:300] or exc.reason
    return detail if isinstance(detail, str) else json.dumps(detail)


def sse_events(lines: Iterable[bytes]) -> Iterator[Tuple[str, Dict[str, Any]]]:
    """Each server-sent event as (event name, data). Unnamed events are ``message``."""
    name, data = "message", []
    for raw in lines:
        line = raw.decode("utf-8").rstrip("\r\n")
        if line.startswith("event:"):
            name = line[len("event:"):].strip()
        elif line.startswith("data:"):
            data.append(line[len("data:"):].strip())
        elif not line:
            if data:
                yield name, _event_data(data)
            name, data = "message", []
    if data:
        yield name, _event_data(data)


def _event_data(data: List[str]) -> Dict[str, Any]:
    text = "\n".join(data)
    try:
        return json.loads(text)
    except ValueError as exc:
        raise LabRunError(f"the backend sent an event that is not JSON: {text[:200]}") from exc


class Backend:
    """The local Pellier backend."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")

    def _open(self, path: str, body: Optional[Dict[str, Any]], token: Optional[str],
              timeout: float) -> Any:
        headers = {"Accept": "application/json, text/event-stream"}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(self.base_url + path, data=data, headers=headers)
        try:
            return urllib.request.urlopen(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            raise BackendError(exc.code, _error_detail(exc), path) from exc
        except OSError as exc:
            # A backend that took the request but has not answered is busy, not unreachable.
            if isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None),
                                                           TimeoutError):
                raise BackendTimeout(
                    f"{self.base_url}{path} gave no answer in {timeout:g} s") from exc
            raise LabRunError(
                f"cannot reach {self.base_url}{path} ({exc}). Is the backend running? "
                "Check with: sudo systemctl status pellier") from exc

    def get_json(self, path: str, token: Optional[str] = None) -> Dict[str, Any]:
        with self._open(path, None, token, 10) as response:
            return json.loads(response.read())

    def post_json(self, path: str, body: Dict[str, Any], token: Optional[str] = None,
                  ) -> Dict[str, Any]:
        with self._open(path, body, token, TURN_TIMEOUT_SECONDS) as response:
            return json.loads(response.read())

    def stream(self, path: str, body: Dict[str, Any], token: str,
               timeout: float = TURN_TIMEOUT_SECONDS) -> Iterator[Tuple[str, Dict[str, Any]]]:
        with self._open(path, body, token, timeout) as response:
            yield from sse_events(response)


def wait_until_healthy(backend: Backend, *, confirm_local: bool = False,
                       announce: bool = True) -> None:
    """Wait for readiness. A switch to local must also see the setting the process loaded."""
    deadline = time.monotonic() + HEALTH_WAIT_SECONDS
    last = ""
    with waiting("Waiting for the backend to answer", typical=HEALTH_TYPICAL_SECONDS,
                 limit=HEALTH_WAIT_SECONDS):
        while True:
            try:
                health = backend.get_json("/api/health")
                status = str(health.get("status") or "")
            except LabRunError as exc:
                status, last = "", str(exc)
            if status == "healthy":
                if confirm_local and health.get("use_agentcore_runtime") is not False:
                    raise LabRunError("The backend is healthy but did not confirm it is using "
                                      "the local agents. Keep this output and ask a facilitator.")
                break
            last = f"status {status!r}" if status else last
            if time.monotonic() >= deadline:
                raise LabRunError(python_edit_problem() or (
                    f"the backend is not healthy after {HEALTH_WAIT_SECONDS} s "
                    f"({last}). Check with: journalctl -u pellier -n 50"))
            time.sleep(2)
    if announce:
        ok("the backend is healthy")


def required_requests(persona: str, stages: Sequence[str],
                      repo: pathlib.Path = REPO) -> List[str]:
    """The shopper's required requests for these journey stages, in this order."""
    scenarios = json.loads((repo / SCENARIOS).read_text("utf-8"))
    by_stage = {s["journey_stage"]: s["prompt"] for s in scenarios
                if s["persona"] == persona and s["journey_role"] == "required"}
    missing = [stage for stage in stages if stage not in by_stage]
    if missing:
        raise LabRunError(f"data/scenarios.json has no required {persona} request for "
                          f"{', '.join(missing)}")
    return [by_stage[stage] for stage in stages]


# The live trace: each step as Builder view shows it, printed as the turn streams, wrapped to
# the terminal it prints in.
CHAT_PATH = "/api/chat/stream"
SCENARIOS = "data/scenarios.json"
TRACE_INDENT = " " * 10
TRACE_LABEL = 10
RANKING_ROWS = 5


_TIMING = re.compile(r"\(\d+ ms\)")
_STEP_WORD = re.compile(r"^(\d+ )(done|failed)(\s*)$")


def rail_colour(rail: str) -> str:
    """Lavender for what ran on the local agents, sky blue for what ran on AgentCore."""
    return check.AGENTCORE_COLOUR if rail == MANAGED else check.LOCAL_COLOUR


def rail_tint(rail: str) -> Callable[[str], str]:
    return lambda text: check.tint(text, rail_colour(rail))


_RAIL_WORDS = {IN_PROCESS: "local agents", MANAGED: "AgentCore (Runtime \u2192 Gateway)"}


def _rail_words(text: str, rail: str) -> str:
    """The words that say where a turn ran, in that rail's colour, the first time they appear."""
    words = _RAIL_WORDS.get(rail, "")
    return text.replace(words, rail_tint(rail)(words), 1) if words else text


def _tinted(label: str, text: str, names: Sequence[str] = (), rail: str = "") -> Tuple[str, str]:
    """A padded label and its wrapped text in the palette: a step's done green or failed red,
    timings and Path's arrows dim, the tools ``names`` in their rail's colour. Applied after
    padding and wrapping, so columns stay true."""
    for name in names:
        # The tool call itself, once: never the same word inside a path or a finding.
        text = re.sub(rf"(?<![\w./-]){re.escape(name)}(?![\w./-])",
                      lambda hit: rail_tint(rail)(hit.group(0)), text, count=1)
    found = _STEP_WORD.match(label)
    if found:
        number, word, gap = found.groups()
        colour = check.PASSED if word == "done" else check.FAILED
        label = number + check.paint(word, colour) + gap
    text = _TIMING.sub(lambda hit: check.tint(hit.group(0), check.DETAIL_COLOUR), text)
    text = text.replace(" \u2192 ", f" {check.tint(chr(0x2192), check.DETAIL_COLOUR)} ")
    return label, text


def _trace_line(label: str, text: str, names: Sequence[str] = (), rail: str = "") -> None:
    room = check.terminal_width() - len(TRACE_INDENT) - TRACE_LABEL
    lines = textwrap.wrap(text, width=room, break_on_hyphens=False) or [""]
    head, first = _tinted(f"{label:<{TRACE_LABEL}}", lines[0], names, rail)
    print(f"{TRACE_INDENT}{head}{first}", flush=True)
    for line in lines[1:]:
        print(f"{TRACE_INDENT}{'':<{TRACE_LABEL}}{_tinted('', line, names, rail)[1]}", flush=True)


# The ranking in the Builder view's words (pellier/frontend/src/components/turn/RankingPanel.tsx),
# so a terminal turn reads like the same turn in the store.
EMPTY, UP, DOWN = "\u2013", "\u2191", "\u2193"
RANKING_KEY = ("Reading the table: # is the final order (an arrow shows how far Rerank moved it, "
               "a * a declared rule). Full text and Vector show where each search ranked the "
               "product, and the vector similarity. Rerank is the last, deciding score.")
RANKING_SHORT_KEY = "# final order. Full text and Vector: rank in each search. Rerank: last score."
RANKING_COLUMNS = (("#", "<"), ("Product", "<"), ("Full text", ">"), ("Vector", ">"),
                   ("Fused score", ">"), ("Rerank", ">"))
RANKING_NAME = 37
REMOVED = {"budget": "over budget", "stock": "sold out", "department": "in other departments"}
RERANKED, RERANK_FALLBACK = "hybrid+rerank", "hybrid (rerank fallback to RRF order)"
MERCHANDISING_NOTE = ("* {product}: moved from {start} to {end} after rerank by the declared "
                      "merchandising rule {rule_id}")
_ranking_key = ""


def _number(value: Any, digits: int) -> str:
    return EMPTY if value is None else f"{float(value):.{digits}f}"


def _rank(value: Any) -> str:
    return EMPTY if value in (None, "") else f"#{value}"


def _position(row: Dict[str, Any], index: int) -> str:
    moved = row.get("moved")
    arrow = f" {UP if moved > 0 else DOWN}{abs(moved)}" if moved else ""
    return f"{row.get('after') or index}{arrow}{'*' if row.get('rule') else ''}"


def _vector(row: Dict[str, Any]) -> str:
    if row.get("vec_rank") in (None, ""):
        return EMPTY
    similarity = row.get("similarity")
    return _rank(row["vec_rank"]) + (f"  {float(similarity):.2f}" if similarity is not None else "")


def _method(ranking: Dict[str, Any], k: int) -> str:
    """How the list was ordered, as the Builder view's legend says it."""
    method, fused = ranking.get("method"), f"fused with RRF (k={k})"
    if method == "vector":
        return "ordered by vector similarity"
    if method == "hybrid":
        return fused
    if method == RERANK_FALLBACK:
        return f"{fused}; rerank was unavailable, so this is RRF order"
    if method == RERANKED:
        pool = ranking.get("rerank_pool")
        return f"{fused}, then Cohere Rerank 3.5" + (f" on the top {pool}" if pool else "")
    return "ranking method was not recorded"


def _kept(filters: Dict[str, Any]) -> str:
    """The Builder view's chips in a sentence: what the requirements kept and what each left out."""
    removed = []
    for reason, count in (filters.get("removed") or {}).items():
        if reason == "exclusions":
            removed += [f"{value['count']:,} {value['noun']}" for value in
                        filters.get("excluded") or [] if value.get("count")]
        elif count:
            removed.append(f"{count:,} {REMOVED.get(reason, 'excluded')}")
    kept = f"kept {filters['kept']:,} of {filters['of']:,} products"
    if removed:
        return f"{kept}; left out {', '.join(removed)}"
    return f"{kept}; no requirement left any out" if filters["kept"] == filters["of"] else kept


def _trace_ranking(ranking: Dict[str, Any]) -> None:
    """How it ranked: the Builder view's counts and table, with a one-time key to the columns."""
    global _ranking_key
    rows = ranking.get("rows") if ranking.get("available") else None
    if not rows:
        return
    k = int(ranking.get("rrf_k") or 60)
    filters, arms = ranking.get("filters") or {}, ranking.get("arms") or {}
    _trace_line("", "How it ranked")
    if filters.get("kept") is not None and filters.get("of") is not None:
        _trace_line("", f"Requirements: {_kept(filters)}")
    counts = (f"Full text {arms.get('full_text', 0):,}, Vector {arms.get('vector', 0):,}; "
              if arms else "")
    _trace_line("", counts + _method(ranking, k))
    cells = [[_position(row, index),
              _one_line(str(row.get("name") or row.get("product_id") or "?"), RANKING_NAME),
              _rank(row.get("fts_rank")), _vector(row), _number(row.get("rrf_score"), 4),
              _number(row.get("rerank_score"), 2)]
             for index, row in enumerate(rows[:RANKING_ROWS], 1)]
    header = [name for name, _ in RANKING_COLUMNS]
    align = [side for _, side in RANKING_COLUMNS]
    # Under the step's text when the whole table fits there, else from the left margin.
    pad, width = f"{TRACE_INDENT}{'':<{TRACE_LABEL}}", check.terminal_width()
    natural = max(len(line) for line in check.table(header, cells, align, 10**6).splitlines())
    if natural > width - len(pad):
        pad = "  "
    for line in check.table(header, cells, align, width - len(pad)).splitlines():
        print(f"{pad}{line}", flush=True)
    for move in ranking.get("merchandising") or []:
        _trace_line("", MERCHANDISING_NOTE.format(product=move["product"], start=move["from"],
                                                  end=move["to"], rule_id=move["rule_id"]))
    if _ranking_key:
        _trace_line("", _ranking_key)
        _ranking_key = ""


def _trace_retry(relaxation: Any) -> None:
    """Name a retry in Builder view's pill words, with why it ran: the first search was sparse."""
    if not isinstance(relaxation, dict):
        return
    dropped = [str(tag) for tag in relaxation.get("dropped") or []]
    label = "Too few matches, so Pellier tried again"
    label += f" without the words {', '.join(dropped)}" if dropped else ""
    _trace_line("", label)


class TurnEvidence:
    """What a Lab 1 send shows by default, read only from the attempt that answered.

    A turn that fails is sent again (``send_turn_again_on_failure``), and each attempt calls
    :meth:`begin`, so a failed attempt's search never supplies a count or a retry.

    The counts are the top candidates the turn's first catalog search took from each half of
    the hybrid search: by words (full text) and by meaning (pgvector). Each half hands over at
    most its top few, so a count is a shortlist, not every product that matched. A count the
    turn did not report prints as unknown, never as zero.
    """

    HALVES = (("Full text (words)", "full_text"), ("Vector (meaning)", "vector"))

    def __init__(self) -> None:
        self.begin()

    def begin(self) -> None:
        """Forget an earlier attempt: this one starts with no counts, searches or stock steps."""
        self.arms: Optional[Dict[str, Any]] = None
        self.searches: List[Dict[str, Any]] = []
        self.stock: List[str] = []

    def observe(self, event: Dict[str, Any]) -> None:
        """Take in one event of this attempt; only finished catalog searches count."""
        if event.get("type") != "step" or event.get("status") in ("running", "failed"):
            return
        builder = event.get("builder") or {}
        ranking = builder.get("ranking") or {}
        if self.arms is None and ranking.get("available") and isinstance(ranking.get("arms"), dict):
            self.arms = ranking["arms"]
        if builder.get("tool") == "search_products":
            self.searches.append(builder)
        if builder.get("tool") == "check_stock":
            self.stock.append(str(event.get("finding") or ""))

    def counts(self) -> List[Tuple[Optional[int], str]]:
        """Each half's count with its words: ``20 top candidates`` or ``unknown``."""
        told: List[Tuple[Optional[int], str]] = []
        for _, key in self.HALVES:
            value = (self.arms or {}).get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                told.append((value, f"{value} top candidate{'' if value == 1 else 's'}"))
            else:
                told.append((None, "unknown"))
        return told

    def count_lines(self) -> List[str]:
        """Each half of the search with its count: red for none, orange for unknown."""
        told = self.counts()
        number = max([len(str(value)) for value, _ in told if value is not None] or [1])
        label = max(len(name) for name, _ in self.HALVES) + 4
        rows = []
        for (name, _), (value, text) in zip(self.HALVES, told):
            if value is None:
                rows.append(f"{name:<{label}}  {check.paint(text, check.NOT_YET)}")
            else:
                count, words = text.split(" ", 1)
                shown = f"{count:>{number + 2}} {words}"
                state = check.FAILED if value == 0 else check.PASSED
                rows.append(f"{name:<{label}}{check.paint(shown, state)}")
        return rows

    def retried(self) -> Optional[bool]:
        """True when any search broadened, False when every search shows it did not retry,
        None when the turn has too little evidence.

        A local search reports the retry in ``relaxation``, or None if no retry ran. Its
        ``requirements`` identify a plan with known limits. Steps rebuilt from a managed
        turn have neither fact.
        """
        if any(isinstance(search.get("relaxation"), dict) for search in self.searches):
            return True
        if self.searches and all("relaxation" in search and search["relaxation"] is None
                                 and search.get("requirements") for search in self.searches):
            return False
        return None


LOOKUP_FAILED = ('Open Task 1A and use "Troubleshoot with Claude Code or go deeper". '
                 "Paste this command and its Lookup failed line.")


def print_first_search(evidence: Optional[TurnEvidence], compact: bool) -> None:
    """Task 1A's send, after Anna's turn: her two counts, then the separate reference lookup.

    The counts are what her turn's search found. The lookup asks Pellier's own vector search,
    with no model call, for the Storefront products closest to the product the participant
    found by its words, so the same lookup reads the same way after the fix.

    Raises:
        LabRunError: no stored embedding was found, or the database or search raised an error.
    """
    import lab1_vector  # imported here: only Task 1A's send reads the catalog itself

    if compact and evidence is not None:
        print("\n".join(evidence.count_lines()), flush=True)
    found = lab1_vector.lookup()
    print(("\n" if compact else "\n\n") + "\n".join(lab1_vector.lookup_lines(found)),
          flush=True)
    if found.error:
        raise LabRunError(LOOKUP_FAILED)


def question_line(persona: str, message: str) -> str:
    """The shopper's request as they asked it."""
    return f"{persona.title()}: \u201c{message}\u201d"


# The task sends whose default view is a few lines read from the turn's evidence.
LAB_1_SENDS = ("1A", "1B")
RECEIPT = f"{PSQL} workshop/lab-1-receipt.sql"
SEND_1B = "uv run scripts/lab_run.py send --lab 1 --task 1B"
# Task 1B's send, before and after the edit: what the completed turn shows about the retry,
# and the one next action.
RETRY_BEFORE_EDIT = ("Pellier broadened Anna\u2019s search. Check which rules the retry kept.",
                     RECEIPT)
RETRY_AFTER_EDIT = ("Pellier broadened Anna\u2019s search. Check whether every gift still meets "
                    "her rules.", "uv run scripts/lab1_check.py --task 1B")
NO_RETRY = ("No retry ran for this request. Send Anna\u2019s full request once more.",
            SEND_1B)
RETRY_UNKNOWN = ("Read Anna\u2019s search receipt to see whether Pellier retried.", RECEIPT)


# Task 2B's send, read from its own stock step: the words services/turn_steps.py gives a piece
# the catalog does not have, and what follows each outcome.
NOT_CARRIED = "Not a piece Pellier carries"
SEND_2B = "uv run scripts/lab_run.py send --lab 2 --task 2B"
AFTER_2B_SEND = {
    "corrected": ("The stock step now reads Not a piece Pellier carries.",
                  ['In the guide, open "From local agents to Amazon Bedrock AgentCore".']),
    "starter": ("The stock step calls the cape sold out: the function still returns a row.",
                ["In the guide, open Task 2B, paste the psql block that compares the vest and "
                 "the cape, then build the fix.", f"{PSQL} labs/02-ground/2B-check-stock.sql"]),
    "not live": ("The stock step still calls the cape sold out: your saved file is not live "
                 "yet.", ["In the guide, open Task 2B and run your saved file.",
                          f"{PSQL} labs/02-ground/2B-check-stock.sql"]),
    "no stock step": ("Pellier answered without a stock step, so there is no answer to read.",
                      ["In the guide, open Task 2B and send Marco's cape question once more.",
                       SEND_2B]),
}
SEE_MARCO_IN_PELLIER = (
    "See it in Pellier (optional)",
    "Open the Pellier tab \u2192 Ask Pellier \u2192 Marco.",
    "Find his latest \u201cSent from the terminal\u201d cape question.",
    "Under \u201cHow Pellier answered\u201d, find \u201cNot a piece Pellier carries\u201d.",
)


def after_2b_send(evidence: Optional["TurnEvidence"],
                  repo: pathlib.Path = REPO) -> Tuple[str, List[str], List[str]]:
    """What Task 2B's send says its stock step showed, where to look, and what comes next."""
    found = evidence.stock if evidence else []
    if NOT_CARRIED in found:
        told, steps = AFTER_2B_SEND["corrected"]
        return told, list(SEE_MARCO_IN_PELLIER) if check.says_next() else [], steps
    if not found:
        told, steps = AFTER_2B_SEND["no stock step"]
        return told, [], steps
    path, label, starter = SEND_REGIONS["2B"]
    edited = check.region_state(repo / path, label, repo / starter) != check.STARTER
    told, steps = AFTER_2B_SEND["not live" if edited else "starter"]
    return told, [], steps


def after_1b_send(evidence: Optional["TurnEvidence"], repo: pathlib.Path = REPO) -> List[str]:
    """What Task 1B's send says it did, and the one command that comes next."""
    retried = evidence.retried() if evidence else None
    if retried is None:
        told, command = RETRY_UNKNOWN
    elif not retried:
        told, command = NO_RETRY
    else:
        path, label, starter = SEND_REGIONS["1B"]
        edited = check.region_state(repo / path, label, repo / starter) != check.STARTER
        told, command = RETRY_AFTER_EDIT if edited else RETRY_BEFORE_EDIT
    return [check.paint(told, check.NOT_YET), f"Next: {command}"]


_POSSESSIVE = {"anna": "her", "jessica": "her", "marco": "his", "theo": "his"}
_SEARCH_TOOLS = ("search_products", "browse_department", "compare_products")
_OWN_ROW_TOOLS = ("get_orders", "get_tickets")


class TurnPath:
    """The layers one turn went through, read from the steps the stream reported.

    Nothing here is assumed: the agent is the one the Router named, the tools are the ones that
    ran, and AgentCore is named only when the response says the turn ran there.
    """

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        """Forget the last turn."""
        self.agent = ""
        self.tools: List[str] = []
        self.tags: set = set()

    def observe(self, event: Dict[str, Any]) -> None:
        """Record the steps that succeeded on this attempt."""
        if event.get("status") == "failed":
            return
        builder = event.get("builder") or {}
        self.tags.update(str(tag) for tag in event.get("tags") or [])
        if event.get("id") == "route":
            named = re.match(r"Sent to the (.+?)(?::| \(|$)", str(event.get("finding") or ""))
            self.agent = named.group(1) if named else self.agent
        elif builder.get("tool") and builder["tool"] != SKILLS_TOOL:
            if builder["tool"] not in self.tools:
                self.tools.append(str(builder["tool"]))

    def _sink(self, persona: str) -> str:
        own = _POSSESSIVE.get(persona, "their")
        if any(tool in _SEARCH_TOOLS for tool in self.tools):
            return "Aurora (words + meaning)"
        if "check_stock" in self.tools:
            return "Aurora warehouse rows"
        if any(tool in _OWN_ROW_TOOLS for tool in self.tools):
            return f"Aurora ({own} rows only)"
        if "ask_a_person" in self.tools:
            return "Nadia reviews"
        return ""

    def line(self, persona: str, rail: str) -> str:
        """``Anna -> Router -> Catalog agent -> ...`` for the turn this object watched."""
        name = persona.title()
        agent = [self.agent] if self.agent else []
        tools = [", ".join(self.tools)] if self.tools else []
        sink = [self._sink(persona)] if self._sink(persona) else []
        if rail == MANAGED:
            runtime = "AgentCore Runtime" + (" with Memory" if "Memory" in self.tags else "")
            gateway = ["Gateway (Cedar checks each call)", "Lambda"] if self.tools else []
            return " \u2192 ".join([f"{name}, signed in", runtime, *agent, *gateway, *sink])
        return " \u2192 ".join([name, "Router", *agent, *tools, *sink])


_current_path = TurnPath()
SKILLS_TOOL = "skills"


def trace_event(event: Dict[str, Any], shown: set) -> None:
    """Print a finished step once, in Builder view's words; running steps print nothing."""
    if event.get("type") != "step" or event.get("status") == "running":
        return
    step_id, status = str(event.get("id") or ""), str(event.get("status") or "done")
    if (step_id, status) in shown:
        return
    shown.add((step_id, status))
    _current_path.observe(event)
    number = len(shown)
    label = str(event.get("label") or "")
    finding = str(event.get("finding") or "")
    builder = event.get("builder") or {}
    if step_id == "route":
        _trace_line(f"{number} Router", finding or label)
        return
    ms = builder.get("duration_ms")
    timing = f" ({ms} ms)" if isinstance(ms, (int, float)) else ""
    tool = str(builder.get("tool") or "")
    _trace_line(f"{number} {'failed' if status == 'failed' else 'done'}",
                (f"{tool}  " if tool else "") + f"{label}{timing}"
                + (f": {finding}" if finding else ""),
                names=[tool] if tool else (), rail=str(builder.get("rail") or ""))
    _trace_retry(builder.get("relaxation"))
    _trace_ranking(builder.get("ranking") or {})


def send_turn(backend: Backend, token: str, body: Dict[str, Any], trace: bool = False,
              deadline: float = TURN_DEADLINE_SECONDS[MANAGED],
              evidence: Optional[TurnEvidence] = None,
              live: Optional[live_view.LiveTurn] = None) -> Dict[str, Any]:
    """One Ask Pellier turn; returns the complete event's response, printing its trace.

    A turn without its complete event by ``deadline`` seconds has failed: a silent stream is
    cut by the socket's read timeout, a trickling one by the clock.
    """
    shown: set = set()
    started = time.monotonic()
    if trace:
        _current_path.reset()
    if evidence is not None:
        evidence.begin()
    if live is not None:
        live.begin()
    late = TurnFailed(f"the turn failed: no answer after {deadline:g} s")
    # On a terminal the live view's status line shows the wait, as Ask Pellier's does.
    with (contextlib.nullcontext() if live is not None else
          waiting("Waiting for Pellier's answer", typical=TURN_TYPICAL_SECONDS, limit=deadline)):
        try:
            for name, event in backend.stream(CHAT_PATH, body, token, timeout=deadline):
                if name == "error" or event.get("type") == "error":
                    reason = event.get("error") or event.get("message") or json.dumps(event)
                    raise TurnFailed(f"the turn failed: {reason}")
                if live is not None:
                    live.observe(event)
                if trace:
                    trace_event(event, shown)
                if evidence is not None:
                    evidence.observe(event)
                if event.get("type") == "complete":
                    return event.get("response") or {}
                if time.monotonic() - started > deadline:
                    raise late
        except (OSError, http.client.HTTPException, BackendTimeout) as exc:
            raise late from exc
    raise TurnFailed("the turn ended without a complete event")


def send_turn_again_on_failure(backend: Backend, token: str, body: Dict[str, Any],
                               trace: bool, deadline: float,
                               evidence: Optional[TurnEvidence] = None,
                               live: Optional[live_view.LiveTurn] = None) -> Dict[str, Any]:
    """One turn, sent again when the model or the server failed it; a refusal is not."""
    for attempt in range(1, TURN_ATTEMPTS + 1):
        try:
            return send_turn(backend, token, body, trace=trace, deadline=deadline,
                             evidence=evidence, live=live)
        except (TurnFailed, BackendError) as exc:
            if isinstance(exc, BackendError) and exc.status < 500:
                raise
            if attempt == TURN_ATTEMPTS or not may_retry():
                raise TurnFailed(f"{exc} (sent {attempt} time{'s' * (attempt > 1)}). "
                                 f"{SLOW_MODEL}") from exc
            pause = TURN_RETRY_SECONDS * TURN_RETRY_GROWTH ** (attempt - 1)
            wait(f"{exc}; sending the same request again in {pause:g} s "
                 f"({attempt + 1} of {TURN_ATTEMPTS})")
            time.sleep(pause)
    raise AssertionError("unreachable: the last attempt returns or raises")


def _configured_rail(path: Optional[pathlib.Path] = None) -> Optional[str]:
    """The rail the backend's .env selects, or None when that file or setting cannot be read."""
    try:
        lines = (path or ENV_FILE).read_text("utf-8").splitlines()
    except OSError:
        return None
    values = [line.split("=", 1)[1].strip().strip("'\"").lower() for line in lines
              if line.strip().startswith("USE_AGENTCORE_RUNTIME=")]
    if not values:
        return None
    return MANAGED if values[-1] in ("true", "1", "yes") else IN_PROCESS


def _rail_problem(lab: int, served: str, response: Dict[str, Any], *, before: bool = False) -> str:
    wanted = LAB_RAIL[lab]
    decision = response.get("railDecision") or {}
    reason = decision.get("reason") or (response.get("degradation") or {}).get("reason")
    if before:
        observed = f"Pellier is set to run {RAIL_NAMES[served]}, so nothing was sent"
    else:
        observed = f"this turn ran on {served or 'no reported path'}"
        observed += f" ({reason})" if reason else ""
    if wanted == IN_PROCESS:
        return (f"Lab {lab} runs in process, but {observed}.\n"
                "Lab 3's deploy has moved Pellier onto AgentCore, so a turn would not run the\n"
                "code you edited. To go back to the local agents, run:\n"
                f"  {SWITCH_TO_LOCAL}\n"
                "then rerun this command. To move back to AgentCore afterwards, run:\n"
                f"  {BACK_TO_AGENTCORE}")
    return (f"Lab {lab} runs on AgentCore Runtime and Gateway, but {observed}.\n"
            "Lab 3's deploy moves Pellier onto AgentCore. Run:\n"
            f"  {DEPLOY}\n"
            "If that deploy already reported ready, run this, then rerun this command:\n"
            "  bash scripts/lab3-start.sh theo")


def _one_line(text: str, width: int = 140) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= width else flat[: width - 3].rstrip() + "..."


ANSWER_LABEL = "Pellier: "
# CommonMark's flanking rule: ** opens before a non-space and closes after one, on one line.
_BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")


def _as_read(answer: str) -> str:
    """The answer's words as Ask Pellier shows them: **bold** renders without its asterisks."""
    return _BOLD.sub(r"\1", answer)


def _answer_lines(text: str, width: int) -> List[str]:
    """Pellier's whole answer, wrapped to ``width``, with its own line breaks kept."""
    lines: List[str] = []
    for line in text.splitlines():
        flat = " ".join(line.split())
        if flat:
            lines += textwrap.wrap(flat, max(width, 20), break_on_hyphens=False)
    return lines or [""]


def answer_block(answer: str) -> List[str]:
    """Every word of the answer under its label, as the terminal prints it."""
    hang = TRACE_INDENT + " " * len(ANSWER_LABEL)
    lines = _answer_lines(_as_read(answer), check.terminal_width() - len(hang))
    label = check.tint(ANSWER_LABEL.rstrip(), check.BRAND_COLOUR) + " "
    white = [check.tint(line, check.ANSWER_COLOUR) if line else line for line in lines]
    return [f"{TRACE_INDENT}{label}{white[0]}", *(hang + line for line in white[1:])]


def _print_answer(answer: str) -> None:
    """Every word of the answer under its label: the terminal shows what the shopper reads."""
    for line in answer_block(answer):
        print(line, flush=True)


# The Router's finding (services/chat.py route_finding): the agent, then the words that chose it.
_ROUTED = re.compile(r"Sent to the (.+?)(?:: (.+)| \((default)\))?$")


def live_turn(fold: bool, rail: str) -> Optional[live_view.LiveTurn]:
    """Ask Pellier's live turn on a terminal: folded for Lab 1's compact sends; None in a log,
    in the catch-up and with the live view switched off, which print what the send always
    printed."""
    if live_view is None or not live_view.wanted():
        return None
    return live_view.LiveTurn(answer_lines=answer_block, width=check.terminal_width,
                              step_line=live_view.ring_line(TRACE_INDENT, TRACE_LABEL,
                                                            rail_tint(rail)),
                              done_line=live_view.check_line(TRACE_INDENT, TRACE_LABEL,
                                                             rail_tint(rail)),
                              fold=fold, status=live_view.UNDERSTANDING)


def _fold_line(live: live_view.LiveTurn, rail: str) -> str:
    """Lab 1's lasting line: the Router, the agent it chose and why, the agent's own steps."""
    named = _ROUTED.match(live.route)
    if named:
        steps = live.steps_done - 1
        return live_view.fold_line(named.group(1), steps, rail_local=rail == IN_PROCESS,
                                   tint=rail_tint(rail),
                                   reason=named.group(2) or named.group(3) or "")
    # The Router answered alone, or no Router step reached the terminal.
    said = live.route or _rail_words(_answered(rail, False), rail)
    return f"{check.paint(live_view.CHECK, check.PASSED)} {said}"


class TurnRecord(NamedTuple):
    """The request whose turn a send records for its check, so the check judges that turn.

    Attributes:
        index: Which request of the conversation, by position.
        path: The file the turn's session and ID go to.
        asked: The request in a few words, for errors.
        again: How to send it again.
    """

    index: int
    path: pathlib.Path
    asked: str
    again: str


def turn_record(lab: int, stages: Sequence[str]) -> Optional[TurnRecord]:
    """Marco's Brooklyn question (2A) and Anna's full request (1B) record their turns."""
    if lab == 2 and "prove" in stages:
        return TurnRecord(stages.index("prove"), check.lab2_shirt_turn_path(),
                          "Marco's Brooklyn question", "Send the Task 2A question again.")
    if lab == 1 and "exercise" in stages:
        return TurnRecord(stages.index("exercise"), check.lab1_retry_turn_path(),
                          "Anna's full request", f"Send it again: {SEND_1B}")
    return None


def _begin_turn_record(path: pathlib.Path) -> TextIO:
    """Publish a pending record: an empty file until the turn answers. An older send can only
    finish writing its own file, never the one a newer send published."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        receipt = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                              prefix=path.stem + "-", delete=False)
        try:
            os.replace(receipt.name, path)
        except OSError:
            receipt.close()
            pathlib.Path(receipt.name).unlink(missing_ok=True)
            raise
        return receipt
    except OSError as exc:
        raise LabRunError(f"Could not record the turn in {path}: {exc}") from exc


ANSWERED_LOCAL = "Answered by the local agents"
ANSWERED_LOCAL_FIRST = (f"{ANSWERED_LOCAL}. They run inside the Pellier app on this machine; "
                        "Lab 3 moves them to AgentCore.")
ANSWERED_MANAGED = "Answered on AgentCore (Runtime \u2192 Gateway)"


def _answered(rail: str, first_contact: bool) -> str:
    if rail == MANAGED:
        return ANSWERED_MANAGED
    return ANSWERED_LOCAL_FIRST if first_contact else ANSWERED_LOCAL


def converse(backend: Backend, lab: int, token: str, persona: str,
             requests: Sequence[str], trace: bool = True, record: Optional[TurnRecord] = None,
             first_contact: bool = False, compact: bool = False,
             pending: Optional[TextIO] = None) -> Optional[TurnEvidence]:
    """Start a new conversation as this shopper and send the requests in order.

    Each request is marked as sent from the terminal, so the shopper's own Ask
    Pellier panel shows it live; with ``trace`` the steps print as they stream.
    ``compact`` prints only the question, for Lab 1's task sends to finish from the
    evidence. Returns what the last request's answering attempt showed.
    """
    session = backend.post_json("/api/persona/switch", {"persona_id": persona})["session_id"]
    history: List[Dict[str, str]] = []
    evidence: Optional[TurnEvidence] = None
    for index, message in enumerate(requests):
        evidence = TurnEvidence()
        if compact:
            print(flush=True)
            print(question_line(persona, message), flush=True)
        live = live_turn(fold=compact, rail=LAB_RAIL[lab]) if (trace or compact) else None
        if trace and not compact:
            print(flush=True)
            _trace_line("Message", f'"{message}"')
            _trace_line("As", f"{persona.title()}, signed in")
            _trace_line("To", f"The same request Ask Pellier sends when {persona.title()} types "
                              "it. Their Ask Pellier panel shows it as \"Sent from the "
                              "terminal\".")
            print(flush=True)
        recording = record if record is not None and index == record.index else None
        if live is not None:
            live.start()
        try:
            response, served = _send_one(backend, lab, token, persona, message, session,
                                         history, trace and not compact, evidence, live,
                                         recording, pending)
            answer = str(response.get("response") or "")
            if live is not None and compact:
                live.finish(answer, fold_line=_fold_line(live, served))
            shown = live.finish(answer) if live is not None and not compact else False
        finally:
            if live is not None:
                live.stop()
        if compact:
            pass
        elif trace:
            # The answer stays where it was revealed, under the steps; a log gets the same order.
            if not shown:
                _print_answer(_as_read(answer))
            _trace_line("Path", _current_path.line(persona, served), names=_current_path.tools,
                        rail=served)
            print(_rail_words(lab_reset.status("+ OK", _answered(served, first_contact)),
                              served), flush=True)
        else:
            ok(f'{persona.title()}: "{message}". {_answered(served, False)}')
            width = check.terminal_width() - len(TRACE_INDENT + ANSWER_LABEL)
            print(f"{TRACE_INDENT}{ANSWER_LABEL}{_one_line(_as_read(answer), width)}", flush=True)
        if lab == 4 and not jessicas_handoff(str(response.get("turn_id") or "")):
            raise LabRunError("Aurora could not confirm an open credit request from Jessica's "
                              "turn. Before opening the Operator, run "
                              "uv run scripts/lab_run.py send --lab 4 --shopper-only again. "
                              "If it stops here again, show this turn ID to your coding coach: "
                              f"{response.get('turn_id') or 'none returned'}")
        history += [{"role": "user", "content": message}, {"role": "assistant", "content": answer}]
    return evidence


def _send_one(backend: Backend, lab: int, token: str, persona: str, message: str, session: str,
              history: List[Dict[str, str]], trace: bool, evidence: TurnEvidence,
              live: Optional[live_view.LiveTurn], recording: Optional[TurnRecord],
              pending: Optional[TextIO]) -> Tuple[Dict[str, Any], str]:
    """One request of the conversation, its turn recorded when the task needs it."""
    with (_begin_turn_record(recording.path) if recording and pending is None
          else contextlib.nullcontext(pending)) as receipt:
        response = send_turn_again_on_failure(backend, token, {
            "message": message,
            "session_id": session,
            "customer_id": f"CUST-{persona.upper()}",
            "conversation_history": history,
            "source": "terminal",
        }, trace=trace, deadline=TURN_DEADLINE_SECONDS[LAB_RAIL[lab]], evidence=evidence,
            live=live)
        served = str(response.get("rail") or "")
        if served != LAB_RAIL[lab]:
            raise LabRunError(_rail_problem(lab, served, response))
        if receipt is not None and recording is not None:
            if not response.get("turn_id"):
                raise LabRunError(f"Pellier returned no turn ID for {recording.asked}. "
                                  f"{recording.again}")
            try:
                json.dump({"session": session, "turn": response["turn_id"]}, receipt)
                receipt.flush()
            except OSError as exc:
                raise LabRunError(f"Could not save the turn for {recording.asked}: "
                                  f"{exc}") from exc
    return response, served


# ---------------------------------------------------------------------------
# send, Lab 4: Nadia's part in the Operator
# ---------------------------------------------------------------------------


def jessicas_handoff(turn: Optional[str] = None, *, review_id: Optional[int] = None) -> bool:
    """Check the open request, or the request the selected review answered, against its receipt."""
    cfg = check.db_config()
    if cfg is None:
        raise LabRunError(check.missing_settings_reason())
    try:
        with check.connect(cfg) as conn:
            row = conn.execute("""
                SELECT q.id, opening.gateway_id,
                       (%(turn)s::text IS NULL OR EXISTS (
                        SELECT 1 FROM pellier.tool_audit t
                         WHERE t.tool = 'ask_a_person' AND t.session_id = %(turn)s
                           AND t.result->>'request_id' = q.id::text
                           AND t.result->>'credit_request_status' IN
                               ('request_opened', 'already_requested'))) AS requested
                  FROM pellier.approvals q
                  LEFT JOIN LATERAL (
                    SELECT nullif(trim(t.args->>'gateway_request_id'), '') AS gateway_id
                      FROM pellier.tool_audit t
                     WHERE t.tool = 'ask_a_person' AND t.session_id = q.source_turn_id
                       AND t.result->>'request_id' = q.id::text
                     ORDER BY t.audit_id LIMIT 1
                  ) opening ON true
                 WHERE q.customer_id = %(customer)s AND q.tool = 'store_credit_request'
                   AND ((%(review)s::bigint IS NULL AND q.status = 'open') OR
                        (q.status = 'answered' AND q.answered_by_review_id = %(review)s))
                 ORDER BY q.id LIMIT 1
            """, {"customer": CREDIT_CLIENT, "turn": turn, "review": review_id}).fetchone()
    except Exception as exc:
        raise LabRunError(f"could not check Jessica's request in Aurora ({type(exc).__name__}). "
                          "Keep the output and ask your coding coach for the next step.") from exc
    if row and not row["gateway_id"]:
        raise LabRunError(f"Jessica's request {row['id']} has no opening Gateway receipt that the "
                          "Wrap-up can trace. Keep the existing case and show this output to a "
                          "facilitator. Sending the request again cannot restore that receipt.")
    return bool(row and row["requested"])


def nadias_sign_in() -> str:
    """Nadia's username and where her password is: the password itself is never printed, so it
    does not reach a screenshot, a recording or the coach's context."""
    return (f"Nadia's sign-in for the Operator: username {OPERATOR}. Copy her password from the "
            "Event Dashboard: Event outputs, OperatorPassword.")


def investigate(backend: Backend, token: str, client: str) -> Dict[str, Any]:
    """Run the Operator's investigation; returns the Advisor's proposal."""
    for name, event in backend.stream(f"/api/operator/clients/{client}/investigate", {}, token):
        if name == "error":
            raise LabRunError(f"the investigation failed: {event.get('detail') or event}")
        if name == "answer":
            proposal = event.get("proposal")
            if not proposal:
                why = str(event.get("advisor") or event.get("status")).rstrip(". ")
                raise LabRunError(f"the Advisor proposed no credit for Jessica: {why}. Rerun this "
                                  "command, or investigate in the Operator to read the brief.")
            return proposal
    raise LabRunError("the investigation ended without an answer")


def approve(backend: Backend, token: str, proposal: Dict[str, Any]) -> None:
    """Approve the proposed credit, unless a person already has."""
    review, status = proposal["reviewId"], proposal.get("status")
    if status == "approved":
        ok(f"review {review} was already approved")
        return
    if status != "pending":
        raise LabRunError(f"review {review} is {status}; only a pending review can be approved")
    backend.post_json(f"/api/operator/reviews/{review}/confirm",
                      {"actionHash": proposal["actionHash"]}, token)
    ok(f"Nadia approved review {review}")


def _execute_once(backend: Backend, token: str, review: int,
                  ) -> Tuple[Optional[Dict[str, Any]], str]:
    """One execution: the payload when Policy allowed it, else why to try again."""
    try:
        payload = backend.post_json(f"/api/operator/reviews/{review}/execute", {}, token)
    except BackendError as exc:
        if exc.status == 502 and exc.detail.startswith("gateway_unavailable"):
            return None, f"the Gateway did not answer ({exc.detail})"
        # Another process reading the policy engine at the same moment (a Lab 4 check) can get
        # the control plane throttled; the refusal wrote nothing, so the same key may try again.
        # A mode that was read and is not ENFORCE is a real refusal and still stops here.
        if (exc.status == 409 and "governed_rail_unavailable" in exc.detail
                and "observed: unreadable" in exc.detail):
            return None, "the policy engine's mode could not be read just now"
        raise
    policy = (payload.get("assurance") or {}).get("policy")
    if policy == POLICY_ALLOW:
        return payload, ""
    if policy == POLICY_DENY:
        return None, "Policy DENY; the deployed Cedar rule may still be applying"
    if policy == POLICY_INCOMPLETE:
        notes = json.dumps(payload.get("notes") or {})[:200]
        return None, f"Policy could not confirm enforcement yet ({notes})"
    raise LabRunError(f"Policy reported {policy} for review {review}: "
                      f"{json.dumps(payload.get('notes') or {})}")


def execute_until_allowed(backend: Backend, token: str, review: int) -> Dict[str, Any]:
    """Execute the approved credit, retrying while a new deployment settles.

    Each retry carries the review's idempotency key, so it cannot write a
    second credit.
    """
    deadline = time.monotonic() + POLICY_WAIT_SECONDS
    with waiting("Waiting for Cedar to allow the credit", typical=POLICY_TYPICAL_SECONDS,
                 limit=POLICY_WAIT_SECONDS):
        while True:
            payload, why = _execute_once(backend, token, review)
            if payload is not None:
                return payload
            if time.monotonic() >= deadline:
                raise LabRunError(
                    f"review {review} has no Policy ALLOW after {POLICY_WAIT_SECONDS // 60} "
                    f"minutes; last: {why}. Check Task 4A with python3 "
                    "scripts/lab4_check.py --task 4A, deploy it, and rerun.")
            wait(f"{why}. Retrying in {RETRY_SECONDS} s.")
            time.sleep(RETRY_SECONDS)


def jessicas_reviews(backend: Backend, token: str) -> List[Dict[str, Any]]:
    """Jessica's credit reviews, newest first. The Lab 4 check's probe reviews are not hers."""
    reviews = backend.get_json("/api/operator/reviews", token).get("reviews") or []
    mine = [r for r in reviews
            if r.get("customerId") == CREDIT_CLIENT and not r.get("policyCheckProbe")]
    return sorted(mine, key=lambda r: int(r.get("reviewId") or 0), reverse=True)


def credited(review: Dict[str, Any]) -> bool:
    """An approved review whose key already holds a credit in Aurora."""
    return (review.get("status") == "approved"
            and (review.get("assurance") or {}).get("aurora") == "PERMITTED")


def settle_credit(backend: Backend, token: str, token_for: Callable[[str], str],
                  *, trace: bool = True) -> int:
    """Nadia's part, at most once: return the review that holds Jessica's credit.

    A credited review is left as it is: nothing is investigated, approved or written. A
    live review is finished rather than reopened, an approved one before a pending one, so a
    person's own approval stands. A review a person rejected is not overruled. Only when
    Jessica has no review at all does Nadia investigate.
    """
    reviews = jessicas_reviews(backend, token)
    done = next((r for r in reviews if credited(r)), None)
    if done is not None:
        ok(f"review {done['reviewId']} already credited Jessica; nothing is investigated, "
           "approved or written again")
        return int(done["reviewId"])
    live = (next((r for r in reviews if r.get("status") == "approved"), None)
            or next((r for r in reviews if r.get("status") == "pending"), None))
    if live is None and reviews:
        raise LabRunError(f"review {reviews[0]['reviewId']} was rejected, and this command does "
                          "not overrule a person's decision. To credit Jessica, investigate "
                          "Jessica's case in the Operator to open a new review, then run this "
                          "again.")
    if live is None and not jessicas_handoff():
        for persona, stages in CONVERSATIONS[4]:
            converse(backend, 4, token_for(persona), persona, required_requests(persona, stages),
                     trace=trace)
    proposal = live or investigate(backend, token, CREDIT_CLIENT)
    review = int(proposal["reviewId"])
    # An investigation can return a proposal even when recording its link to Jessica's request
    # failed, so the selected review is checked by its ID before anything approves or pays it.
    if not jessicas_handoff(review_id=review):
        raise LabRunError(f"no shopper request links to review {review}. Keep review {review} open "
                          "in the Operator, with any decision on it, and show it to a facilitator "
                          "before approving or executing it.")
    if live is not None:
        ok(f"review {review} is Jessica's open review; it is finished, not reopened")
    else:
        ok(f"Nadia investigated Jessica's case: review {review} proposes "
           f"${proposal.get('amount')} for orders {proposal.get('orderIds')}")
    approve(backend, token, proposal)
    payload = execute_until_allowed(backend, token, review)
    credits = (payload.get("record") or {}).get("creditRows")
    if credits != 1:
        raise LabRunError(f"review {review} executed with Policy ALLOW but Aurora holds "
                          f"{credits} credit rows for its key, not 1")
    ok(f"Policy ALLOW; Aurora holds one credit for key {payload.get('idempotencyKey')}")
    return review


def prove_replay(backend: Backend, token: str, review: int) -> None:
    """Execute the credited review again: the same key must find the first credit."""
    payload = execute_until_allowed(backend, token, review)
    replayed = bool((payload.get("result") or {}).get("idempotent_replay"))
    credits = (payload.get("record") or {}).get("creditRows")
    key = payload.get("idempotencyKey")
    if not replayed or credits != 1:
        raise LabRunError(f"executing review {review} again was not a replay: Aurora holds "
                          f"{credits} credit rows for key {key}. A same-key retry must find "
                          "the first credit and write nothing; check Task 4B.")
    ok(f"replayed with the same key {key}: no new row; Aurora still holds one credit")


def mint_token(username: str) -> str:
    """A Cognito access token for one workshop test user."""
    sys.path.insert(0, str(REPO / "scripts" / "deploy"))
    from gateway_client import _load_env, _token_from_cognito

    _load_env()
    try:
        return _token_from_cognito(username)
    except Exception as exc:  # noqa: BLE001 - boto3 and Cognito errors, reported with the user
        raise LabRunError(f"could not sign in as {username}: {exc}") from exc


def edited_after_start(started: Optional[datetime],
                       repo: Optional[pathlib.Path] = None) -> Optional[str]:
    """The lab file the backend imports that was saved after it started, newest first, by the
    name the Explorer shows; None when nothing is newer or the start time is unknown.

    Labs 1 and 2 run their agents inside the backend, which reads Python once, when it starts,
    so a saved edit runs only after a restart. SQL takes effect when it commits and Cedar when
    it deploys, so neither asks for one.
    """
    if started is None:
        return None
    repo = repo or REPO
    newest: Optional[Tuple[float, str]] = None
    for entry in json.loads((repo / "workshop" / "participant-files.json").read_text("utf-8")):
        source = repo / entry["source"]
        if not entry["source"].startswith(BACKEND_DIR) or source.suffix != ".py":
            continue
        try:
            saved = source.stat().st_mtime
        except OSError:
            continue
        if saved > started.timestamp() and (newest is None or saved > newest[0]):
            newest = (saved, pathlib.PurePosixPath(entry["alias"]).name)
    return newest[1] if newest else None


def send(lab: int, backend: Backend, token_for: Callable[[str], str] = mint_token,
         shopper_only: bool = False, trace: bool = True, task: Optional[str] = None,
         say_next: bool = False, details: bool = False) -> None:
    """Make the lab's requests on the lab's path, or one task's with ``task``, and for Lab 4
    do Nadia's part unless ``shopper_only``. ``say_next`` ends with the step that follows.

    Lab 1's task sends print only Anna's question, then for 1A each half's top candidates
    and the reference lookup, and for 1B whether the search broadened; ``details`` prints the
    whole trace first, the ranking table and its key included. 1A's lookup and 1B's outcome
    and next action print either way."""
    global _ranking_key
    _ranking_key = RANKING_KEY if task == "1A" else RANKING_SHORT_KEY
    compact = task in LAB_1_SENDS and trace and not details
    configured = _configured_rail()
    if configured is not None and configured != LAB_RAIL[lab]:
        raise LabRunError(_rail_problem(lab, configured, {}, before=True))
    # Reserve Anna's record before the first fallible setup step. Even a failed sign-in
    # supersedes the previous 1B send, and an overlapping send keeps its own file handle.
    sends_1b = lab == 1 and task in (None, "1B")
    with (_begin_turn_record(check.lab1_retry_turn_path()) if sends_1b
          else contextlib.nullcontext()) as pending:
        # A saved edit needs to be running before the participant sends the request.
        edited = (edited_after_start(check.service_start_time())
                  if LAB_RAIL[lab] == IN_PROCESS else None)
        if edited:
            restart_backend(backend, reason=f"{edited} was saved after the backend started; "
                                            "restarting the backend so it runs your edit")
        else:
            wait_until_healthy(backend, announce=not compact)
        evidence: Optional[TurnEvidence] = None
        if lab == 4 and not shopper_only:
            settle_credit(backend, token_for(OPERATOR), token_for, trace=trace)
        else:
            tokens: Dict[str, str] = {}
            for persona, stages in (TASK_CONVERSATIONS[task] if task else CONVERSATIONS[lab]):
                if persona not in tokens:
                    tokens[persona] = token_for(persona)
                evidence = converse(backend, lab, tokens[persona], persona,
                                    required_requests(persona, stages), trace=trace,
                                    record=turn_record(lab, stages), first_contact=task == "1A",
                                    compact=compact, pending=pending)
    if lab == 4 and shopper_only:
        print_nadia_next()
    if task == "2B":
        told, look, steps = after_2b_send(evidence)
        print(flush=True)
        for line in (told, *look):
            say(line)
        if say_next:
            print_next_steps(steps)
        return
    if task == "1B":
        told, following = after_1b_send(evidence)
        print(("" if compact else "\n") + told, flush=True)
        if say_next:
            print(following, flush=True)
        return
    if task == "1A":
        print_first_search(evidence, compact)
        if say_next:
            print(f"\n{check.next_lines(next_after_send(lab, task))}", flush=True)
        return
    if say_next:
        print_next_steps(next_after_send(lab, task))


# ---------------------------------------------------------------------------
# finish: the lab's "Running behind?" sequence as one command
# ---------------------------------------------------------------------------

EXERCISES = {2: "labs/02-ground/2B-check-stock.sql", 3: "labs/03-deploy/3B-row-ownership.sql",
             4: "labs/04-govern/4B-credit-writer.sql"}
ABSENCE_QUERY = "workshop/lab-4-absence.sql"


def _psql(path: str) -> List[str]:
    return ["psql", "-f", path]


def _check(task: str) -> List[str]:
    return ["uv", "run", f"scripts/lab{task[0]}_check.py", "--task", task]


def shown_command(argv: List[str], repo: pathlib.Path) -> str:
    """A catch-up's command as it prints it: run from the repository folder, so that folder
    reads "$PWD", as the guide writes the same command, and the line stays short."""
    return shlex.join(argv).replace(shlex.quote(str(repo)), '"$PWD"')


def _deploy(repo: pathlib.Path) -> List[str]:
    return ["uv", "run", "scripts/provision_agentcore_end_to_end.py", "--repo-path", str(repo),
            "--mode", "participant"]


def _executable(argv: List[str]) -> List[str]:
    """What a printed command runs as. ``uv run`` runs with this interpreter, which is already
    the participant environment's, and psql spells out the flags ~/.psqlrc sets, so a catch-up
    never depends on uv or the rc file being in place."""
    if argv[:2] == ["uv", "run"]:
        return [sys.executable, *argv[2:]]
    if argv[0] == "psql":
        return ["psql", "-X", "-v", "ON_ERROR_STOP=1", "-v", "quiet_next=1", "-P", "pager=off",
                *argv[1:]]
    return argv


@contextlib.contextmanager
def _no_next_lines() -> Iterator[None]:
    """Run a catch-up's command without its Next block: the catch-up runs the next step itself."""
    before = os.environ.get(check.NO_NEXT_ENV)
    os.environ[check.NO_NEXT_ENV] = "1"
    try:
        yield
    finally:
        if before is None:
            os.environ.pop(check.NO_NEXT_ENV, None)
        else:
            os.environ[check.NO_NEXT_ENV] = before


class Finish:
    """One lab's catch-up: every command is printed as typed, and the first failure stops it."""

    def __init__(self, lab: int, backend: Backend, token_for: Callable[[str], str],
                 run: Callable[..., Any], repo: pathlib.Path) -> None:
        self.lab, self.backend, self.token_for = lab, backend, token_for
        self.run, self.repo = run, repo

    def command(self, argv: List[str]) -> None:
        shown = shown_command(argv, self.repo)
        print(f"  $ {shown}", flush=True)
        with _no_next_lines():
            code = self.run(_executable(argv), cwd=str(self.repo), check=False).returncode
        if code:
            raise LabRunError(f"{shown} exited {code}; the lines above say why. Fix it, then run "
                              f"uv run scripts/lab_run.py finish --lab {self.lab} again.")

    def check(self, task: str) -> None:
        """Run a task's check; one that judges the newest turn gets a new turn and another look."""
        for attempt in range(1, CHECK_ATTEMPTS + 1):
            try:
                self.command(_check(task))
                return
            except LabRunError:
                if task not in TURN_JUDGED_CHECKS or attempt == CHECK_ATTEMPTS or not may_retry():
                    raise
            say(f"The answers are in place, so this verdict came from the model's turn: "
                f"sending the request Task {task}'s check judges again "
                f"({attempt + 1} of {CHECK_ATTEMPTS})")
            send(self.lab, self.backend, self.token_for, task=TURN_JUDGED_CHECKS[task])

    def restart(self) -> None:
        restart_backend(self.backend, run=self.run)

    def credit(self) -> None:
        """Jessica's request and Nadia's part, once, then the same-key replay proof."""
        say("Nadia's approval and execution are done for you here; in the lab you make "
            "that decision yourself in the Operator.")
        wait_until_healthy(self.backend)
        nadia = self.token_for(OPERATOR)
        review = settle_credit(self.backend, nadia, self.token_for)
        prove_replay(self.backend, nadia, review)


class Step(NamedTuple):
    """One numbered step of a catch-up: what it does, the line it leaves, its usual seconds."""

    label: str
    done: str
    typical: float
    run: Callable[[], None]


# Usual seconds for the catch-up steps, on event 14 at fe7f321e (2026-10-24): Lab 3's deploy took
# 3:31 and 3:50, Lab 4's 1:27, Nadia's part 28 s, Theo's three turns 38 s, Anna's two 20 to 28 s
# and Marco's two 7 s; a restart about 3 s, and each check and SQL file about a second.
# The deploys and Nadia's part ran longer on the 2026-11-09 and 2026-11-10 events (Lab 3's deploy
# 4:14, 4:30 and 4:37; Lab 4's 1:52, 1:56 and 1:58; Nadia's part 44 s), so each is the median of
# every measurement, rounded to 5 s: a bar that promises less than the run takes reads as a hang.
DEPLOY_TYPICAL = {3: 240, 4: 115}
SEND_TYPICAL = {1: 25, 2: 7, 3: 40}
CHECK_TYPICAL = {"3B": 5, "4A": 4, "4B": 2}
RESTART_STEP_TYPICAL = 3
CREDIT_TYPICAL = 35
SHOPPERS = {1: "Anna", 2: "Marco", 3: "Theo"}
WHERE = {IN_PROCESS: "in process", MANAGED: "on AgentCore"}


def _answers_step(job: Finish) -> Step:
    def install() -> None:
        for task in (t for t in TASKS if t.startswith(str(job.lab))):
            install_task(task, job.repo, next_line=False)
    return Step("Putting the lab's answers in place", "Put the lab's answers in place", 1, install)


def _check_step(job: Finish, task: str) -> Step:
    return Step(f"Running Task {task}'s check", f"Task {task}'s check passed",
                CHECK_TYPICAL.get(task, 1), lambda: job.check(task))


def _sql_step(job: Finish, path: str, what: str) -> Step:
    return Step(f"Running the {what}", f"Ran the {what}", 1, lambda: job.command(_psql(path)))


def _deploy_step(job: Finish, what: str) -> Step:
    return Step(f"Deploying {what} to AgentCore", f"Deployed {what} to AgentCore",
                DEPLOY_TYPICAL[job.lab], lambda: job.command(_deploy(job.repo)))


def _send_step(job: Finish) -> Step:
    who, where = SHOPPERS[job.lab], WHERE[LAB_RAIL[job.lab]]
    return Step(f"Sending {who}'s requests {where}", f"{who}'s requests ran {where}",
                SEND_TYPICAL[job.lab], lambda: send(job.lab, job.backend, job.token_for))


def finish_steps(job: Finish) -> List[Step]:
    """A lab's catch-up, step by step, in the order of the guide's "Running behind?"."""
    answers, lab = _answers_step(job), job.lab
    if lab in (1, 2):
        restart = Step("Restarting the backend", "Restarted the backend", RESTART_STEP_TYPICAL,
                       job.restart)
        sql = [_sql_step(job, EXERCISES[2], "Task 2B SQL file")] if lab == 2 else []
        return [answers, *sql, restart, _send_step(job), _check_step(job, f"{lab}A"),
                _check_step(job, f"{lab}B")]
    if lab == 3:
        return [answers, _check_step(job, "3A"), _deploy_step(job, "the Task 3A files"),
                _sql_step(job, EXERCISES[3], "Task 3B SQL file"), _send_step(job),
                _check_step(job, "3B")]
    credit = Step("Sending Jessica's request and settling the credit",
                  "Nadia's credit is recorded once, and its replay wrote nothing", CREDIT_TYPICAL,
                  job.credit)
    absence = Step("Running the Lab 4 absence check", "Lab 4 absence check passed", 1,
                   lambda: job.command(_psql(ABSENCE_QUERY)))
    return [answers, _sql_step(job, EXERCISES[4], "Task 4B SQL file"),
            _deploy_step(job, "the Cedar rule"), credit, _check_step(job, "4A"),
            _check_step(job, "4B"), absence]


def relayed(argv: List[str], *, cwd: Optional[str] = None, check: bool = False) -> Any:
    """``subprocess.run`` for a catch-up's commands, with the child's output relayed.

    The checks, SQL files and deploys print lines of their own. Passed through this process's
    output, those lines land above the run's progress bar instead of through it; on a terminal
    the child still gets one, so it keeps its colors and its own bars.
    """
    return deploy_lock.run_logged(argv, cwd=cwd or str(REPO))


def _numbered(name: str, steps: Sequence[Step]) -> Progress:
    """A numbered run of steps, after a line with how many there are and how long they take."""
    print(f"  {len(steps)} steps, usually about {clock(sum(step.typical for step in steps))}",
          flush=True)
    progress = Progress(name=name, announce=True)
    progress.expect(len(steps))
    return progress


def _run_steps(progress: Progress, steps: Sequence[Step]) -> None:
    for step in steps:
        # Each step prints its start line, then a bar runs below the lines its commands print,
        # until its end line replaces the bar. A wait inside the step leaves the line to it.
        progress.begin(step.label, typical=step.typical, done=step.done)
        try:
            step.run()
        except Exception:
            progress.fail()
            raise
    progress.end()


# A Lab 1 or 2 catch-up that ran after Lab 3's deploy put Pellier back on AgentCore: the
# participant returns to where they were, not to the page before the deploy.
NEXT_AFTER_MOVING_BACK = ["Pellier is on AgentCore again. In the guide, go back to the task "
                          "you were on."]
# Fast track is offered in "Finish Labs 1 and 2 before deploying", so its Next moves past it.
NEXT_AFTER_FAST_TRACK = ['In the guide, open "From local agents to Amazon Bedrock AgentCore" '
                         'and read "Why move Pellier to AgentCore?".']
NEXT_AFTER_FINISH = {
    1: ['In the guide, open Task 2A and read "Send Marco\'s question".',
        "uv run scripts/lab_run.py send --lab 2 --task 2A"],
    2: ['In the guide, open "From local agents to Amazon Bedrock AgentCore" and read "Finish '
        'Labs 1 and 2 before deploying".'],
    3: ['In the guide, open Task 4A and read "Send Jessica\'s request".',
        "uv run scripts/lab_run.py send --lab 4 --shopper-only"],
    4: ['In the guide, open the Wrap-up and read "Follow one credit end to end".',
        "uv run scripts/follow_credit.py"],
}


def _refuse_while_deploying(lab: int, repo: pathlib.Path) -> None:
    """A running deploy ends by moving Pellier onto AgentCore, under a local lab's turns. Labs 3
    and 4 deploy themselves, so their deploy follows the running one instead."""
    busy = deploy_lock.running_message(repo) if LAB_RAIL[lab] == IN_PROCESS else ""
    if busy:
        raise LabRunError(deploy_lock.wrapped(
            f"{busy} Wait for it to finish, then run this again. Nothing was changed."))


@contextlib.contextmanager
def _on_the_local_agents(lab: int, backend: "Backend", run: Callable[..., Any],
                         repo: pathlib.Path) -> Any:
    """After Lab 3's deploy, a Lab 1 or 2 catch-up runs on the local agents, then moves back.

    The participant asked for the lab to be finished, not to manage where Pellier runs, so the
    catch-up switches to the local agents, finishes, and returns Pellier to AgentCore even when
    a step fails. On the local agents already, it changes nothing. Whether to move back is read
    from the setting, so a switch that wrote it and then failed to restart is moved back too,
    and one refused before writing is not.
    """
    if LAB_RAIL[lab] != IN_PROCESS or _configured_rail() != MANAGED:
        yield False
        return
    print("Pellier runs on AgentCore. This catch-up runs on the local agents, then moves\n"
          "Pellier back to AgentCore.", flush=True)
    failed = True
    try:
        switch_to_local(backend, repo=repo, tell_the_way_back=False)
        yield True
        failed = False
    finally:
        if _configured_rail() != MANAGED:
            _move_back(run, repo, failed=failed)


def _move_back(run: Callable[..., Any], repo: pathlib.Path, *, failed: bool) -> None:
    """Return Pellier to AgentCore after a catch-up; if that fails, say how.

    After a failed step the step's own error is the one to act on, so a failed move back is
    printed beside it rather than raised over it.
    """
    print("Moving Pellier back to AgentCore", flush=True)
    try:
        moved = run(shlex.split(BACK_TO_AGENTCORE), cwd=str(repo)).returncode == 0
    except OSError as exc:
        print(f"The move back could not start ({exc}).", flush=True)
        moved = False
    if moved:
        return
    stranded = ("Pellier stayed on the local agents. To move it back to AgentCore, run:\n"
                f"  {BACK_TO_AGENTCORE}")
    if failed:
        print(stranded, flush=True)
        return
    raise LabRunError(f"The lab is finished, but {stranded[0].lower()}{stranded[1:]}")

def finish(lab: int, backend: Backend, token_for: Callable[[str], str] = mint_token,
           run: Callable[..., Any] = relayed, repo: pathlib.Path = REPO,
           progress: Optional[Progress] = None) -> None:
    """Back up the lab's files, put its answers in place, then run what proves them.

    Each step prints a numbered line as it starts and another as it ends; ``progress`` counts
    them as part of a longer run, such as the fast track.
    """
    _refuse_while_deploying(lab, repo)
    with _on_the_local_agents(lab, backend, run, repo) as moving_back:
        steps = finish_steps(Finish(lab, backend, token_for, run, repo))
        own = progress is None
        progress = progress or _numbered(f"Lab {lab} step", steps)
        _run_steps(progress, steps)
        if own:
            progress.finish()
        ok(f"Lab {lab} is finished: every check above passed")
    if own and check.says_next():
        print_next_steps(NEXT_AFTER_MOVING_BACK if moving_back else NEXT_AFTER_FINISH[lab])


def fast_track(backend: Backend, token_for: Callable[[str], str] = mint_token,
               run: Callable[..., Any] = relayed, repo: pathlib.Path = REPO) -> None:
    """Finish the two local labs in order; a failure prevents any later lab from starting."""
    _refuse_while_deploying(1, repo)
    with _on_the_local_agents(1, backend, run, repo) as moving_back:
        plans = [finish_steps(Finish(lab, backend, token_for, run, repo)) for lab in (1, 2)]
        progress = _numbered("Fast track step", [step for plan in plans for step in plan])
        for lab in (1, 2):
            print(f"Lab {lab}: finish with provided answers and checks", flush=True)
            finish(lab, backend, token_for, run=run, repo=repo, progress=progress)
        progress.finish()
        ok("Fast track complete: all four checks passed." if moving_back else
           "Fast track complete: all four checks passed. Continue to From local agents to "
           "Amazon Bedrock AgentCore.")
    if check.says_next():
        print_next_steps(NEXT_AFTER_MOVING_BACK if moving_back else NEXT_AFTER_FAST_TRACK)


def _a_lab_file_is_missing(action: str, lab: Optional[int]) -> bool:
    """Name the first missing lab file instead of crashing on it; reset is what fixes it."""
    if action in ("reset", "restart", "local"):
        return False
    labs = (1, 2) if action == "fast-track" else (lab,)
    needs_answers = action in ("solution", "diff", "finish", "fast-track")
    return any(exercises.refuse_if_gap(number, REPO, solutions=needs_answers) for number in labs)


def main(argv: Optional[Sequence[str]] = None, base_url: str = BASE_URL,
         token_for: Callable[[str], str] = mint_token) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("action", choices=("solution", "send", "diff", "reset", "finish",
                                           "fast-track", "restart", "local"))
    parser.add_argument("--lab", type=int, choices=(1, 2, 3, 4),
                        help="required except for fast-track, which finishes Labs 1 and 2")
    parser.add_argument("--shopper-only", action="store_true",
                        help="send: stop before Nadia's part in the Operator (Lab 4)")
    parser.add_argument("--quiet", action="store_true",
                        help="send: one line per request, without each turn's trace")
    parser.add_argument("--task", choices=TASKS,
                        help="solution: only that task's answer; send: only that task's request")
    parser.add_argument("--details", action="store_true",
                        help="send: show the full trace and ranking table for Task 1A or 1B")
    args = parser.parse_args(argv)
    global _retry_deadline
    _retry_deadline = None
    if args.action in ("fast-track", "restart", "local"):
        if args.lab is not None or args.task or args.shopper_only or args.quiet:
            parser.error(f"{args.action} takes no options")
    elif args.lab is None:
        parser.error(f"--lab is required for {args.action}")
    # Only send honors these. A finish --lab 4 that ignored --shopper-only would approve and
    # execute Jessica's credit, Nadia's decision.
    if args.shopper_only and (args.action != "send" or args.lab != 4):
        parser.error("--shopper-only goes with send --lab 4 only")
    if args.quiet and args.action != "send":
        parser.error(f"--quiet goes with send, not {args.action}")
    if args.details and args.action != "send":
        parser.error(f"--details goes with send, not {args.action}")
    if args.task:
        if args.action not in ("solution", "send"):
            parser.error(f"--task goes with solution or send, not {args.action}")
        if not args.task.startswith(str(args.lab)):
            parser.error(f"--task {args.task} goes with {args.action} --lab {args.task[0]}")
        if args.action == "send" and args.task not in TASK_CONVERSATIONS:
            parser.error(f"send --task takes one of {', '.join(sorted(TASK_CONVERSATIONS))}; "
                         f"Task {args.task} has no request of its own")
    titles = {"solution": "install the solution", "send": "send the requests",
              "diff": "compare your files with the solution",
              "reset": "start over from the original lab",
              "finish": "finish the lab with its answers and prove it"}
    if args.action == "fast-track":
        print("Fast track: finish Labs 1 and 2", flush=True)
    elif args.action == "restart":
        print("Restart the backend so it serves your edits", flush=True)
    elif args.action == "local":
        print("Switch Pellier back to the local agents", flush=True)
    else:
        print(f"Lab {args.lab}: {titles[args.action]}", flush=True)
    if _a_lab_file_is_missing(args.action, args.lab):
        return 1
    try:
        if args.action == "fast-track":
            fast_track(Backend(base_url), token_for)
        elif args.action == "restart":
            restart_backend(Backend(base_url))
        elif args.action == "local":
            switch_to_local(Backend(base_url))
        elif args.action == "diff":
            show_diff(args.lab, color=sys.stdout.isatty() and "NO_COLOR" not in os.environ)
        elif args.action == "solution" and args.task:
            backend = Backend(base_url)
            install_task(args.task, restart=lambda: restart_backend(backend))
        elif args.action == "solution":
            install_solution(args.lab)
        elif args.action == "finish":
            finish(args.lab, Backend(base_url), token_for)
        elif args.action == "reset":
            lab_reset.reset_lab(args.lab, wait_healthy=lambda: wait_until_healthy(
                Backend(base_url)))
        else:
            send(args.lab, Backend(base_url), token_for, shopper_only=args.shopper_only,
                 trace=not args.quiet, task=args.task, say_next=True, details=args.details)
    except (LabRunError, lab_reset.LabResetError, SystemExit) as exc:
        fail(str(exc))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
