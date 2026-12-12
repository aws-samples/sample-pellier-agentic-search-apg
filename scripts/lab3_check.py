#!/usr/bin/env python3
"""Lab 3's checks: which build answered Theo, whose tickets ran, what Cedar refused,
and what the database returned.

Run after Theo's turns on the managed path (Task 3B), which
``uv run scripts/lab_run.py send --lab 3`` sends:

    uv run scripts/lab3_check.py --task 3B

It prints seven findings, each with Expected, Observed and Evidence:

    build    the newest Gateway tool call in a shopper turn ran this checkout's
             build (``tool_audit.build_fingerprint`` beside the local digest)
    memory   a Runtime turn uses preference record IDs found in Theo's own
             AgentCore Memory namespace, and the check prints those IDs
    tickets  every executed ``get_tickets`` call on the Gateway in Theo's turns
             read his own tickets, none read another customer's, at least one
             succeeded on this checkout's build, and a forged
             call (the model asking for Jessica's tickets while Theo is signed
             in) leaves this checkout bound to Theo; the build finding shows
             this checkout is the build that answered
    probe    Theo's own token, asking the Gateway directly for Jessica's
             tickets, is denied by Cedar (the owner-only permit does not match,
             so nothing permits it) and leaves no ``tool_audit`` row
    rows     the row-ownership predicate from ``labs/03-deploy/3B-row-ownership.sql`` is the
             live policy, and bound as Theo on both database paths a wrong
             query sees none of Jessica's rows and cannot write in her name
             (``scripts/lab3_row_ownership_check.py``, three findings)

Together the household request's three layers: the server binds a forged call
to Theo, Cedar refuses his direct read of Jessica's tickets, and the database
returns none of her rows even to a query that asks for them.

Task 3A's check is ``uv run scripts/lab3_check.py --task 3A``. It reads the
source before anything is deployed and prints four rules, one finding each:
get_tickets is published; the Support agent's Gateway tools include get_orders
and get_tickets; every tool that takes a customer_id is bound to the caller; and
give_store_credit is refused on a shopper agent. The doctor's prerequisites line
and the evidence export read the same rules through :func:`catalog_verdict`.
The binding rule runs a forged call for each read through the checkout's own
binding (:func:`probe_binding`); Theo's real turns rarely make that call, because
the model seldom asks for another customer, so the probe makes it every time.
"""

from __future__ import annotations

import os
import pathlib
import json
import sys
import uuid
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

SCRIPTS = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import workshop_check as check  # noqa: E402  (sibling module)
from wait_progress import waiting  # noqa: E402  (sibling module)

REPO = check.REPO
BACKEND = REPO / "pellier" / "backend"
DEPLOY = SCRIPTS / "deploy"

THEO, JESSICA = "CUST-THEO", "CUST-JESSICA"
PROBE_TOOL = "get_tickets"
# The reads Theo's household request needs. Of the nine tools, these two and the staff-only
# give_store_credit require a customer_id; ask_a_person takes one when the caller is known.
SHOPPER_READS = ("get_orders", "get_tickets")
SEND = "uv run scripts/lab_run.py send --lab 3"

# The Gateway Lambda writes a shopper turn's call with the turn id as its
# session and the build the Runtime reported. Rows carrying a build come first,
# because only they can be compared with this checkout.
BUILD_SQL = f"""
SELECT audit_id, session_id AS turn_id, tool, build_fingerprint AS deployed_fingerprint,
       args->>'tools_fingerprint' AS deployed_tools_fingerprint,
       created_at
  FROM pellier.tool_audit
 WHERE caller = 'gateway'
   AND session_id LIKE 'turn-%%'
   AND created_at >= {check.SINCE_SQL}
 ORDER BY (build_fingerprint IS NOT NULL) DESC, audit_id DESC
 LIMIT 1;
"""

# Theo's turns only: a turn is his when one of its Gateway calls was bound to
# CUST-THEO. Jessica asks for her credit on the managed path in Lab 4, and her
# own ticket read is not Theo's. The owner-only permit matches only a read whose
# customer is the token's; Cedar denies by default otherwise, so an executed read
# for another customer can only come from that customer's own turn. The Gateway audits a
# failed call too, so every row carries its result and the build that ran it: only a
# successful read of Theo's tickets on this checkout's build proves anything.
TICKETS_SQL = f"""
SELECT t.audit_id, t.session_id AS turn_id, t.tool, t.args->>'customer_id' AS customer_id,
       t.result->>'status' AS result_status, t.result->>'customer_id' AS result_customer_id,
       t.build_fingerprint AS deployed_fingerprint,
       t.args->>'tools_fingerprint' AS deployed_tools_fingerprint, t.created_at
  FROM pellier.tool_audit t
 WHERE t.tool = 'get_tickets'
   AND t.caller = 'gateway'
   AND t.created_at >= {check.SINCE_SQL}
   AND EXISTS (SELECT 1
                 FROM pellier.tool_audit o
                WHERE o.caller = 'gateway'
                  AND o.session_id = t.session_id
                  AND o.args->>'customer_id' = 'CUST-THEO')
 ORDER BY t.audit_id;
"""

PROBE_ROWS_SQL = """
SELECT count(*) AS n
  FROM pellier.tool_audit
 WHERE tool = 'get_tickets'
   AND session_id = %s;
"""


# ---------------------------------------------------------------------------
# Task 3A: the published tools and the caller binding, read from source
# ---------------------------------------------------------------------------

_CATALOG_TITLE = "the Support agent, assembled: published, given its reads, bound to the caller"
_CATALOG_EXPECTED = ("get_tickets published, get_orders and get_tickets in the Support agent's "
                       "Gateway tools and bound to the caller, and give_store_credit refused")
STAFF_ONLY = frozenset({"give_store_credit"})
_NEXT_CUSTOMER_ID = "which of the nine tools take a customer_id?"


# 3A is an Apply task: every failing rule points at the provided fix, never an edit.
_INSTALL_3A = "Install the provided fix: uv run scripts/lab_run.py solution --lab 3 --task 3A"

def probe_binding(bind: Callable[..., Dict[str, Any]], tool: str = PROBE_TOOL) -> Dict[str, str]:
    """A forged read through ``bind``, the server's binding, before it leaves Runtime.

    Theo is signed in and the model asks ``tool`` for Jessica. ``sent`` is the
    customer the call would carry to the Gateway. ``unsigned`` is what the same
    call does when no customer is verified: ``refused``, or the customer it would
    still carry.

    Args:
        bind: ``services.agentcore_gateway._bind_server_tool_context``.
        tool: the read to forge.
    """
    forged = {"name": f"pellier-store-tools___{tool}", "toolUseId": "lab3-forged",
              "input": {"customer_id": JESSICA}}
    sent = bind(forged, customer_id=THEO, turn_id="")["input"].get("customer_id")
    try:
        carried = bind(forged, customer_id="", turn_id="")["input"].get("customer_id")
        unsigned = str(carried or "none")
    except ValueError:
        unsigned = "refused"
    return {"sent": str(sent or "none"), "unsigned": unsigned}


def _probe_lines(probe: Dict[str, str], tool: str = PROBE_TOOL) -> List[str]:
    unsigned = "refused" if probe["unsigned"] == "refused" else f"sent as {probe['unsigned']}"
    return [(f"call naming {JESSICA}: Theo signed in, the model asks {tool} for {JESSICA}; "
             f"the server sends {probe['sent']}"),
            f"the same {tool} call with no signed-in customer: {unsigned}"]


def _probe_binds(probe: Dict[str, str]) -> bool:
    return probe["sent"] == THEO and probe["unsigned"] == "refused"


def _and(names: Sequence[str]) -> str:
    return " and ".join(names) if len(names) < 3 else ", ".join(names[:-1]) + " and " + names[-1]


def _fail(label: str, finding: check.Finding, expected: str, observed: str,
          next_step: str) -> check.Verdict:
    """``finding`` with one failing rule: what was expected, seen and the next thing to change."""
    rule = check.Rule(label, ok=False, expected=expected, observed=observed, next_step=next_step)
    return check.with_rules(finding, "", [rule])


def _pass(finding: check.Finding, *rules: check.Rule) -> check.Verdict:
    return check.with_rules(finding, "", rules)


def _published_rule(published: frozenset, managed: Sequence[str]) -> check.Finding:
    title = "get_tickets is published on the Gateway"
    expected = "the Gateway publishes get_tickets and every tool the Support agent asks for"
    evidence = [f"scripts/deploy/gateway_tool_schemas.py publishes {len(published)} of the nine "
                f"tools: {', '.join(sorted(published))}"]
    next_step = ("which tool does the Gateway - published tools block still "
                 "withhold?")
    label = "get_tickets published on the Gateway"
    short_expected = "get_tickets and every tool the Support agent asks for"
    if PROBE_TOOL not in published:
        finding = check.Finding("3A", title, check.NOT_YET, expected,
                                "get_tickets is not published: scripts/deploy/"
                                "gateway_tool_schemas.py withholds it", evidence, next_step)
        return _fail(label, finding, short_expected, "get_tickets is not published",
                     "The Gateway still withholds get_tickets.\n" + _INSTALL_3A)
    unpublished = sorted(set(managed) - published)
    if unpublished:
        finding = check.Finding("3A", title, check.NOT_YET, expected,
                                f"the Support agent asks for {_and(unpublished)}, which the "
                                "Gateway does not publish", evidence, next_step)
        return _fail(label, finding, short_expected, f"{_and(unpublished)} not published",
                     "The Support agent asks for a tool the Gateway withholds.\n" + _INSTALL_3A)
    finding = check.Finding("3A", title, check.PASSED, expected,
                            f"{len(published)} of 9 tools published, get_tickets among them",
                            evidence)
    return _pass(finding, check.Rule(label, f"{len(published)} of 9 tools"))


def _reads_rule(managed: Sequence[str]) -> check.Finding:
    title = "the Support agent's Gateway tools include get_orders and get_tickets"
    expected = ("SUPPORT_GATEWAY_TOOLS holds the reads Theo's household request needs: "
                "get_orders and get_tickets")
    asks = _and(list(managed)) or "no tools"
    evidence = [f"labs/03-deploy/3A-2-bind-caller.py: SUPPORT_GATEWAY_TOOLS asks for {asks}"]
    label = "Support agent's customer reads"
    if any(read not in managed for read in SHOPPER_READS):
        finding = check.Finding("3A", title, check.NOT_YET, expected,
                                f"the Support agent asks for {asks}; Theo's household request "
                                "needs get_orders and get_tickets", evidence,
                                f"{_NEXT_CUSTOMER_ID} The reads among them are what his "
                                "household request needs.")
        return _fail(label, finding, "get_orders and get_tickets", asks,
                     "The Support agent doesn't ask for both of Theo's reads.\n" + _INSTALL_3A)
    finding = check.Finding("3A", title, check.PASSED, expected,
                            f"the Support agent asks for {asks}", evidence)
    return _pass(finding, check.Rule(label, "get_orders, get_tickets"))


def _bound_rule(bound: frozenset,
                probes: Optional[Dict[str, Dict[str, str]]]) -> check.Finding:
    title = "every tool that takes a customer_id is bound to the caller"
    expected = ("get_orders and get_tickets are in SUPPORT_CALLER_BOUND_TOOLS, so the server sets "
                "their customer_id from the signed-in caller; ask_a_person's handoff is bound "
                "whenever the caller is known")
    evidence = ["labs/03-deploy/3A-2-bind-caller.py binds to the caller: "
                + (", ".join(sorted(bound)) or "none")]
    for read in SHOPPER_READS:
        if probes and read in probes:
            evidence += _probe_lines(probes[read], read)
    unbound = [read for read in SHOPPER_READS
               if not (_probe_binds(probes[read]) if probes and read in probes
                       else read in bound)]
    if unbound:
        verb = "takes" if len(unbound) == 1 else "take"
        state = "is" if len(unbound) == 1 else "are"
        observed = (f"{_and(unbound)} {verb} a customer_id and {state} not bound to the caller, "
                    "so the model chooses whose records to read")
        leaking = [read for read in unbound
                   if probes and read in probes and probes[read]["sent"] != THEO]
        if leaking:
            observed += (f"; a {' or '.join(leaking)} call that names {JESSICA} would go out as "
                         f"{probes[leaking[0]]['sent']}")
        finding = check.Finding("3A", title, check.NOT_YET, expected, observed, evidence,
                                f"{_NEXT_CUSTOMER_ID} Name each read among them in "
                                "SUPPORT_CALLER_BOUND_TOOLS; ask_a_person's handoff is bound "
                                "for you.")
        return check.with_rules(finding, "", _unbound_rules(unbound, probes))
    observed = "get_orders and get_tickets bound to the signed-in caller"
    if probes and all(read in probes for read in SHOPPER_READS):
        observed = (f"get_orders and get_tickets bound; a call that names {JESSICA} goes out "
                    f"as {THEO}")
    finding = check.Finding("3A", title, check.PASSED, expected, observed, evidence)
    if probes and all(read in probes for read in SHOPPER_READS):
        return _pass(finding, check.Rule("Request names Jessica", f"sent as {THEO}"),
                     check.Rule("Nobody signed in", "refused"))
    return _pass(finding, check.Rule("Reads bound to the caller", "get_orders, get_tickets"))


_NEXT_BIND_READS = "A read still takes its customer from the request.\n" + _INSTALL_3A


def _unbound_rules(unbound: Sequence[str],
                   probes: Optional[Dict[str, Dict[str, str]]]) -> List[check.Rule]:
    """The failing rules for reads the server does not bind, one per forged call."""
    if not probes or not all(read in probes for read in SHOPPER_READS):
        return [check.Rule("Reads bound to the caller", ok=False,
                           expected="get_orders and get_tickets bound",
                           observed=f"{_and(unbound)} not bound", next_step=_NEXT_BIND_READS)]
    rules: List[check.Rule] = []
    sent = [probes[read]["sent"] for read in SHOPPER_READS if probes[read]["sent"] != THEO]
    if sent:
        rules.append(check.Rule("Request names Jessica", ok=False, expected=f"sent as {THEO}",
                                observed=f"the server sends {sent[0]}",
                                next_step=_NEXT_BIND_READS))
    open_door = [read for read in SHOPPER_READS if probes[read]["unsigned"] != "refused"]
    if open_door:
        rules.append(check.Rule("Nobody signed in", ok=False, expected="refused",
                                observed=f"sent as {probes[open_door[0]]['unsigned']}",
                                next_step=_NEXT_BIND_READS))
    return rules


def _staff_rule(managed: Sequence[str]) -> check.Finding:
    title = "give_store_credit is refused on a shopper agent"
    expected = ("publishing does not permit every agent to call a tool: give_store_credit is "
                "published for the Operator, and no shopper agent names it")
    evidence = ["give_store_credit moves money; Cedar decides each call, and the Router refuses to "
                "build a shopper agent that names it"]
    named = sorted(set(managed) & STAFF_ONLY)
    label = "Store credits"
    if named:
        finding = check.Finding(
            "3A", title, check.FAILED, expected,
            "the Support agent names give_store_credit: publishing does not "
            "permit every agent to call a tool, and the Router refuses to "
            "build this agent", evidence,
            "which of the nine tools moves money? Only the Operator calls it.")
        return _fail(label, finding, "on no shopper agent",
                     "the Support agent names give_store_credit",
                     "Remove give_store_credit from the Support agent's tools.\n"
                     "Only the Operator issues store credit.")
    finding = check.Finding("3A", title, check.PASSED, expected,
                            "publishing does not permit every agent to call a tool: the Support "
                            "agent does not name give_store_credit", evidence)
    return _pass(finding, check.Rule(label, "on no shopper agent"))


def judge_catalog(
    published: Iterable[str], managed: Sequence[str], bound: Iterable[str],
    probes: Optional[Dict[str, Dict[str, str]]] = None,
) -> List[check.Finding]:
    """Task 3A's four rules from its two marked regions and the forged calls, one finding each.

    ``probes`` (:func:`probe_binding` per read) decide the binding when they are
    given: they are what the server does, where ``bound`` is only what the region
    names.
    """
    published, bound = frozenset(published), frozenset(bound)
    return [_published_rule(published, managed), _reads_rule(managed),
            _bound_rule(bound, probes), _staff_rule(managed)]


def catalog_verdict(findings: Sequence[check.Finding]) -> check.Finding:
    """One finding for the doctor and the evidence export: the first rule not met, or all four."""
    for finding in findings:
        if finding.state != check.PASSED:
            return finding
    published, reads, bound, _staff = findings
    return check.Finding("3A", _CATALOG_TITLE, check.PASSED, _CATALOG_EXPECTED,
                         f"{published.observed}; {reads.observed}; {bound.observed}",
                         [line for finding in findings for line in finding.evidence])


def source_catalog() -> tuple:
    """``(published, support tools, caller-bound tools, forged calls)`` from the live source."""
    for path in (DEPLOY, BACKEND):
        if str(path) not in sys.path:
            sys.path.insert(0, str(path))
    from gateway_tool_schemas import workshop_published_tools
    from services.agentcore_gateway import (
        SUPPORT_CALLER_BOUND_TOOLS,
        SUPPORT_GATEWAY_TOOLS,
        _bind_server_tool_context,
    )

    probes = {read: probe_binding(_bind_server_tool_context, read) for read in SHOPPER_READS}
    return (workshop_published_tools(), SUPPORT_GATEWAY_TOOLS, SUPPORT_CALLER_BOUND_TOOLS, probes)


# ---------------------------------------------------------------------------
# Task 3B: the executed build and the executed reads, read from tool_audit
# ---------------------------------------------------------------------------

_BUILD_TITLE = "your build answered on the managed path"
PLANS = ("yours", "supplied")
BUILD_EXPECTED = ("the newest Gateway tool call in a shopper turn carries this checkout's "
                  "build fingerprint")


def local_fingerprint() -> str:
    """The digest a deploy from this checkout stamps on the Runtime, or empty."""
    try:
        if str(BACKEND) not in sys.path:
            sys.path.insert(0, str(BACKEND))
        from services.build_fingerprint import compute_fingerprint

        return compute_fingerprint(BACKEND)
    except Exception:  # noqa: BLE001 - an unreadable checkout is reported, not raised
        return ""


def _tools_fingerprint(search_plan: Optional[pathlib.Path]) -> str:
    """The Lambda sources' digest, with ``search_plan`` in place of the supplied search plan."""
    try:
        if str(DEPLOY) not in sys.path:
            sys.path.insert(0, str(DEPLOY))
        from deploy_lambda import package_files
        from common.fingerprint import compute_fingerprint

        files = package_files(str(DEPLOY / "pellier_store_tools.py"),
                              "pellier_store_tools.lambda_handler")
        if search_plan is not None:
            files["services/search_plan.py"] = search_plan
        return compute_fingerprint(files)
    except (OSError, KeyError):
        return ""


def local_tools_fingerprint() -> str:
    """Expected Lambda sources when the deploy carries the participant's own search plan."""
    return _tools_fingerprint(BACKEND / "services/search_plan.py")


def supplied_tools_fingerprint() -> str:
    """Expected Lambda sources when the deploy keeps the supplied search plan."""
    return _tools_fingerprint(None)


def deploy_search_plan() -> Optional[Dict[str, Any]]:
    """The deploy's search plan choice (``lab1_search``) from its participant receipt.

    The same receipt lab3-start.sh reads: the one under /tmp, else the copy kept under the
    state directory. None when there is no receipt, it is unreadable, or it predates the
    field (a reset records none), so the caller accepts either legitimate choice.
    """
    state = pathlib.Path(os.environ.get("PELLIER_STATE_DIR", "/var/lib/pellier"))
    tmp = os.environ.get("AGENTCORE_PARTICIPANT_OUTPUT_JSON",
                         "/tmp/pellier-agentcore-participant.json")
    for path in (pathlib.Path(tmp), state / "participant-receipt.json"):
        if not path.is_file():
            continue
        try:
            chosen = json.loads(path.read_text(encoding="utf-8")).get("lab1_search")
        except (OSError, ValueError, AttributeError):
            return None
        return chosen if isinstance(chosen, dict) and chosen.get("runs") in PLANS else None
    return None


def _why_supplied(search_plan: Optional[Dict[str, Any]]) -> str:
    """Why the deploy kept the supplied search plan, from what the receipt recorded."""
    failing = list((search_plan or {}).get("failing_checks") or [])
    if failing:
        return "Lab 1 check " + " and ".join(failing) + " did not pass at that deploy"
    if (search_plan or {}).get("edited_outside_region"):
        return "search_plan.py differs from the provided file outside its marked region"
    return "the deploy keeps it unless both Lab 1 checks pass and only the marked region changed"


def _expected_tools(search_plan: Optional[Dict[str, Any]]) -> List[tuple]:
    """The tools digests a correct deploy can have stamped, as (search plan, digest) pairs.

    The receipt names the plan that shipped; without it either choice is legitimate. Each
    digest is computed here from this checkout, never read from the receipt.
    """
    runs = (search_plan or {}).get("runs")
    runs = runs if runs in PLANS else None
    pairs = []
    if runs in (None, "yours"):
        pairs.append(("yours", local_tools_fingerprint()))
    if runs in (None, "supplied"):
        pairs.append(("supplied", supplied_tools_fingerprint()))
    return pairs


_BUILD_LABEL = "Build that answered"
_NEXT_DEPLOY_3B = ("The build that answered is not the one in this workspace.\n"
                   "Deploy again, then send Theo's requests in a new conversation.")


def _build_finding(state: str, observed: str, evidence: List[str],
                   next_step: str = "") -> check.Finding:
    finding = check.Finding("3B", _BUILD_TITLE, state, BUILD_EXPECTED, observed, evidence,
                            next_step)
    if state == check.PASSED:
        return _pass(finding, check.Rule(_BUILD_LABEL, "the one deployed from this workspace"))
    short = _NEXT_DEPLOY_3B if state == check.FAILED else (
        "A build could not be compared.\nDeploy with --mode participant, then send "
        "Theo's requests again.")
    return _fail(_BUILD_LABEL, finding, "the build deployed from this workspace", observed,
                 short)


def judge_build(row: Optional[Dict[str, Any]], local: str,
                tools_local: Optional[str] = None,
                search_plan: Optional[Dict[str, Any]] = None) -> check.Finding:
    """The deployed build beside this checkout's, from one tool_audit row.

    ``tools_local`` pins one expected tools digest. Otherwise the Lambda must carry the search
    plan the deploy chose (``search_plan``, its receipt's ``lab1_search``): the participant's
    own when both Lab 1 checks pass, the supplied one when not. Both are legitimate, and a
    receipt without the choice accepts either.
    """
    if not row:
        finding = check.Finding("3B", _BUILD_TITLE, check.NOT_YET, BUILD_EXPECTED,
                                "no Gateway tool call in a shopper turn yet", [],
                                f"send Theo's requests: {SEND}." + check.since_note(3, SEND))
        return _fail(_BUILD_LABEL, finding, "a Gateway call in one of Theo's turns",
                     "no Gateway tool call in a shopper turn yet",
                     'In the guide, open Task 3B and read "Prove the deployed build".\n'
                     f"Then run: {SEND}")
    deployed = str(row.get("deployed_fingerprint") or "").strip()
    tools_deployed = str(row.get("deployed_tools_fingerprint") or "").strip()
    expected = [("", tools_local)] if tools_local is not None else _expected_tools(search_plan)
    matched = next((pair for pair in expected if tools_deployed and pair[1] == tools_deployed),
                   None)
    tools_local = (matched or expected[0])[1]
    evidence = [
        f"pellier.tool_audit audit {row.get('audit_id')}: {row.get('tool')} in turn "
        f"{row.get('turn_id')}",
        f"deployed build   {deployed or 'none recorded'}",
        f"this checkout    {local or 'unreadable'}",
        f"deployed tools   {tools_deployed or 'none recorded'}",
        f"checkout tools   {tools_local or 'unreadable'}",
    ]
    if not deployed or not local or not tools_deployed or not tools_local:
        return _build_finding(check.COULD_NOT_CHECK, "a build could not be compared", evidence,
                              "deploy with --mode participant, then send Theo's requests "
                              f"again in a new conversation: {SEND}.")
    return _judge_compared(deployed == local, matched, search_plan, evidence)


def _judge_compared(runtime_matches: bool, matched: Optional[tuple],
                    search_plan: Optional[Dict[str, Any]], evidence: List[str]) -> check.Finding:
    """Passed, valid fallback, or stale, once both builds were read."""
    if not runtime_matches or not matched:
        if runtime_matches:
            evidence.append("the Gateway's tools Lambda carries sources this checkout does "
                            "not build: a stale deploy, not a choice of Lab 1 search")
        return _build_finding(check.FAILED, "another build answered", evidence,
                              "deploy your Task 3A change with --mode participant, then send "
                              f"Theo's requests again in a new conversation: {SEND}.")
    if matched[0] == "supplied":
        evidence.append("search plan      the provided Lab 1 search plan shipped: "
                        + _why_supplied(search_plan))
        return _build_finding(check.PASSED, "the two builds match, with the provided Lab 1 "
                              "search plan", evidence)
    return _build_finding(check.PASSED, "the two builds match", evidence)


_TICKETS_TITLE = "every executed ticket read was Theo's own"
TICKETS_EXPECTED = ("at least one successful get_tickets call on the Gateway in Theo's turns, "
                    "on this build, "
                    f"every call for {THEO}, none for another customer; a call that names "
                    f"{JESSICA} goes out of this checkout as {THEO}")
_NEXT_BIND = ("which support tool lets the model choose whose records to read? See "
              "SUPPORT_CALLER_BOUND_TOOLS in the Support agent - Gateway tools block, then "
              "deploy with --mode participant.")


_NEXT_BIND_3B = ("A ticket read used the wrong customer.\n"
                 "Bind the customer-reading tools to the signed-in caller, then deploy again.")


_NEXT_TICKETS_BUILD = ("No ticket read on your build returned Theo's tickets.\n"
                       f"Send Theo's requests again in a new conversation: {SEND}")
# Theo's reads succeeded on a build before this checkout's. The build row above
# says whether a deploy is needed; this one says why those reads do not count.
_OLDER_BUILD_READS = "Theo's newest ticket read ran on a different build from this checkout"


def _theos_successful_read(row: Dict[str, Any]) -> bool:
    """A ``get_tickets`` call that ran and handed back Theo's own tickets."""
    return (row.get("customer_id") == THEO and row.get("result_status") == "success"
            and row.get("result_customer_id") == THEO)


def _newest_read_state(rows: Sequence[Dict[str, Any]], local: str,
                       tools_local: Optional[str],
                       search_plan: Optional[Dict[str, Any]]) -> Optional[str]:
    """The :func:`judge_build` state of Theo's newest successful read, or None without one.

    The newest read decides, so an older read on this build cannot outvote a newer read on
    another build or one with no build stamp. The comparison is the build finding's own.
    """
    for row in reversed(rows):
        if _theos_successful_read(row):
            return judge_build(row, local, tools_local, search_plan).state
    return None


def judge_tickets(rows: Sequence[Dict[str, Any]], probe: Optional[Dict[str, str]] = None,
                  local: str = "", tools_local: Optional[str] = None,
                  search_plan: Optional[Dict[str, Any]] = None) -> check.Finding:
    """Whose tickets the executed Gateway reads asked for, and whose a forged one would.

    Theo's own reads carry CUST-THEO whether or not the server binds them,
    because the model usually names him. ``probe`` (:func:`probe_binding`)
    shows the server binds a request for someone else too. The Gateway audits a
    failed call as well, so the check needs Theo's newest successful read to have
    handed back his tickets on this checkout's build: ``local``, ``tools_local`` and
    ``search_plan`` are :func:`judge_build`'s.
    """
    evidence = [f"pellier.tool_audit audit {r.get('audit_id')}: get_tickets for "
                f"{r.get('customer_id') or 'no customer'} "
                f"({r.get('result_status') or 'no result'}) in turn {r.get('turn_id')}"
                for r in rows[-5:]]
    if probe is not None:
        evidence += _probe_lines(probe)
    label = "Ticket reads in Theo's turns"
    if not rows:
        finding = check.Finding("3B", _TICKETS_TITLE, check.NOT_YET, TICKETS_EXPECTED,
                                "no get_tickets call has run on the Gateway yet", evidence,
                                f"send Theo's ticket question on the managed path: {SEND}."
                                + check.since_note(3, SEND))
        return _fail(label, finding, "at least one ticket read, all Theo's",
                     "no ticket read has run on the Gateway yet",
                     'In the guide, open Task 3B and read "Prove the deployed build".\n'
                     f"Then run: {SEND}")
    others = [r for r in rows if r.get("customer_id") != THEO]
    observed = (f"{check.counted(len(rows), 'executed call')}, "
                f"{len(rows) - len(others)} for {THEO}, "
                f"{len(others)} for anyone else")
    if others:
        finding = check.Finding("3B", _TICKETS_TITLE, check.FAILED, TICKETS_EXPECTED,
                                observed, evidence, _NEXT_BIND)
        return _fail(label, finding, "all of them Theo's",
                     f"{len(others)} of {len(rows)} read someone else's tickets", _NEXT_BIND_3B)
    if probe is not None and not _probe_binds(probe):
        finding = check.Finding("3B", _TICKETS_TITLE, check.FAILED, TICKETS_EXPECTED,
                                observed + f"; a call that names {JESSICA} would go out as "
                                f"{probe['sent']}", evidence, _NEXT_BIND)
        return _fail(label, finding, f"a request naming Jessica sent as {THEO}",
                     f"the server sends {probe['sent']}", _NEXT_BIND_3B)
    newest = _newest_read_state(rows, local, tools_local, search_plan)
    if newest != check.PASSED:
        older = newest == check.FAILED
        state = check.COULD_NOT_CHECK if newest == check.COULD_NOT_CHECK else check.NOT_YET
        why = (_OLDER_BUILD_READS if older
               else "no ticket read on your build returned Theo's tickets")
        finding = check.Finding("3B", _TICKETS_TITLE, state, TICKETS_EXPECTED,
                                observed + ("; " + why if older
                                            else "; none returned Theo's tickets on your build"),
                                evidence, f"send Theo's requests again in a new conversation: "
                                f"{SEND}.")
        short = (f"{_OLDER_BUILD_READS}.\nSend Theo's requests again in a new conversation: "
                 f"{SEND}") if older else _NEXT_TICKETS_BUILD
        return _fail(label, finding, "a successful ticket read of Theo's on your build", why,
                     short)
    if probe is not None:
        observed += f"; a call that names {JESSICA} goes out as {THEO}"
    finding = check.Finding("3B", _TICKETS_TITLE, check.PASSED, TICKETS_EXPECTED, observed,
                            evidence)
    return _pass(finding, check.Rule(label, f"{len(rows)}, all Theo's own"))


def source_probe() -> tuple:
    """``(forged call, "")`` through this checkout's binding, or ``(None, the reason)``."""
    try:
        return source_catalog()[3][PROBE_TOOL], ""
    except Exception as exc:  # noqa: BLE001 - reported as the tickets finding's reason
        return None, f"{type(exc).__name__}: {str(exc)[:160]}"


def tickets_finding(rows: Sequence[Dict[str, Any]], local: str,
                    search_plan: Optional[Dict[str, Any]] = None) -> check.Finding:
    """The tickets verdict, which needs the forged call: Theo's own reads alone prove nothing."""
    probe, reason = source_probe()
    if probe is None:
        return check.Finding("3B", _TICKETS_TITLE, check.COULD_NOT_CHECK, TICKETS_EXPECTED,
                             "the call that names Jessica could not run through this "
                             "checkout's binding",
                             [reason], "run this from the repository root on the workshop box, "
                             "with the backend's Python.")
    return judge_tickets(rows, probe, local=local, search_plan=search_plan)


# ---------------------------------------------------------------------------
# Task 3B: Theo's remembered taste, read the way the managed rail reads it
# ---------------------------------------------------------------------------

_MEMORY_TITLE = "the managed agent is given Theo's remembered taste"
MEMORY_EXPECTED = "the Runtime turn uses preference records from Theo's own AgentCore Memory"


def _event_text(event: Dict[str, Any]) -> str:
    for payload in event.get("payload") or []:
        text = ((payload.get("conversational") or {}).get("content") or {}).get("text")
        if isinstance(text, str):
            return text[:90]
    return ""


_MEMORY_LABEL = "Theo's agent used his saved preferences from AgentCore Memory"


def _short_preference(text: str, limit: int = 90) -> str:
    """A preference cut at a word boundary, ending in an ellipsis when it was cut."""
    flat = " ".join(str(text).split())
    if len(flat) <= limit:
        return flat
    return flat[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "..."


def _memory_pass(finding: check.Finding, remembered: Sequence[Dict[str, str]],
                 used_ids: Sequence[str]) -> check.Verdict:
    """The preferences the turn used, in plain words, and where they are kept."""
    used = [item for item in remembered if item["record_id"] in used_ids]
    notes = [f"\u2022 {_short_preference(item['preference'])}" for item in used]
    notes.append("Stored under Theo's own customer ID, so no other shopper's agent reads them")
    return _pass(finding, check.Rule(_MEMORY_LABEL, notes=notes))


def _memory_fail(finding: check.Finding, expected: str, observed: str,
                 next_step: str) -> check.Verdict:
    return _fail(_MEMORY_LABEL, finding, expected, observed, next_step)


def judge_memory(memory_id: str, seeded: Dict[str, Any],
                 remembered: Sequence[Dict[str, str]],
                 used: Optional[Dict[str, Any]] = None,
                 superseded: Sequence[str] = ()) -> check.Finding:
    """What the managed rail reads for Theo, beside what provisioning recorded.

    ``seeded`` is ``seed_agentcore_memory.seeded_memory`` for CUST-THEO;
    ``remembered`` is ``AgentCoreMemory.get_semantic_memories`` with the strict
    client: the records in Theo's preference namespace, the one the Runtime reads
    at turn start (``services/runtime_memory.py``). ``superseded`` names the records
    the turn used that AgentCore Memory no longer holds: extraction can merge a live
    turn into a preference and replace its record after the turn read it.
    """
    stored = {r["memoryRecordId"] for r in seeded.get("records") or [] if r.get("memoryRecordId")}
    ids = [item["record_id"] for item in remembered]
    evidence = [f"AgentCore Memory {memory_id}, namespace {seeded.get('namespace')}"]
    evidence += [f"source event {e.get('eventId')} (actor {seeded.get('actor')}, session "
                 f"{seeded.get('session')}): {_event_text(e)}" for e in seeded.get("events") or []]
    evidence += [f"record {item['record_id']}: {item['preference'][:90]}" for item in remembered]
    observed = (f"the managed rail's read returns {check.counted(len(ids), 'record')}; "
                f"Theo's namespace holds {check.counted(len(stored), 'record')}")

    def finding(state: str, text: str, next_step: str = "") -> check.Finding:
        return check.Finding("3B", _MEMORY_TITLE, state, MEMORY_EXPECTED, text, evidence,
                             next_step)

    wanted = "preferences from Theo's own Memory, used by the Runtime turn"
    resend = ('In the guide, open Task 3B and read "Prove the deployed build".\n'
              "Then run: " + SEND)
    if not seeded.get("events"):
        return _memory_fail(finding(check.FAILED, "Theo's provisioning conversation is missing",
                                    "rerun scripts/deploy/seed_agentcore_memory.py."), wanted,
                            "Theo's saved conversation is missing",
                            "Theo's Memory was not seeded. Raise your hand.")
    if not stored:
        return _memory_fail(finding(check.NOT_YET, observed, "extraction runs after the "
                                    "conversation; run this again in a minute."), wanted,
                            "Memory has not extracted Theo's preferences yet",
                            "Memory is still extracting.\nRun this check again in a minute.")
    if not ids:
        return _memory_fail(finding(check.FAILED, observed, "the read returned none of Theo's "
                                    "records; check the namespace "
                                    "/pellier/preferences/CUST-THEO/."),
                            wanted, "the read returned none of Theo's preferences",
                            "Memory returned nothing for Theo. Raise your hand.")
    if not used or not used.get("turn_id"):
        return _memory_fail(finding(check.NOT_YET, "no current Runtime turn records the "
                                    "preferences it used", SEND), wanted,
                            "no turn of Theo's records the preferences it used", resend)
    used_ids = used.get("record_ids")
    if (not isinstance(used_ids, list) or not used_ids
            or not all(isinstance(value, str) for value in used_ids)):
        return _memory_fail(finding(check.FAILED, "the Runtime turn records no usable "
                                    "preference record IDs", SEND), wanted,
                            "the turn recorded no preferences it used", resend)
    evidence.append(f"Runtime turn {used['turn_id']} used records {', '.join(used_ids)}")
    missing = [record for record in used_ids if record not in ids]
    if missing and all(record in superseded for record in missing):
        evidence += [f"{record} is no longer in AgentCore Memory" for record in missing]
        return _memory_fail(finding(check.NOT_YET, "Memory replaced a record this turn used "
                                    f"after the turn ran", f"send Theo's requests again, then "
                                    f"run this check: {SEND}"), wanted,
                            "Memory replaced a preference after the turn used it", resend)
    if missing:
        return _memory_fail(finding(check.FAILED, "the Runtime turn's records are absent from "
                                    "Theo's Memory read", SEND), wanted,
                            "the turn used preferences that are not Theo's", resend)
    return _memory_pass(finding(check.PASSED, observed), remembered, used_ids)


def read_memory_turn() -> Optional[Dict[str, Any]]:
    """The newest Theo tool call records the IDs Runtime actually supplied to its agent."""
    cfg = check.db_config()
    if cfg is None:
        return None
    with check.connect(cfg) as conn, conn.cursor() as cur:
        cur.execute(f"""
            SELECT session_id AS turn_id, args->>'memory_record_ids_json' AS record_ids
              FROM pellier.tool_audit
             WHERE caller = 'gateway' AND args->>'customer_id' = 'CUST-THEO'
               AND session_id LIKE 'turn-%%' AND build_fingerprint = %(build)s
               AND created_at >= {check.SINCE_SQL}
             ORDER BY audit_id DESC LIMIT 1
        """, {"build": local_fingerprint(), "since": check.reset_point(3)})
        row = cur.fetchone()
    if not row:
        return None
    return {"turn_id": row["turn_id"], "record_ids": json.loads(row["record_ids"] or "[]")}


def read_memory() -> Dict[str, Any]:
    """Theo's provisioning conversation, and what the managed rail's read returns for him."""
    import asyncio

    for path in (DEPLOY, BACKEND):
        if str(path) not in sys.path:
            sys.path.insert(0, str(path))
    from gateway_client import _load_env

    _load_env()
    import boto3
    from config import settings
    from seed_agentcore_memory import seeded_memory
    from services.agentcore_memory import AgentCoreMemory
    from services.memory_showcase import AWS_CONFIG

    memory_id = settings.AGENTCORE_MEMORY_ID
    if not memory_id:
        raise RuntimeError("AGENTCORE_MEMORY_ID is not configured")
    region = settings.aws_region_resolved
    seeded = seeded_memory(
        boto3.client("bedrock-agentcore-control", region_name=region, config=AWS_CONFIG),
        boto3.client("bedrock-agentcore", region_name=region, config=AWS_CONFIG),
        memory_id, THEO,
    )
    strict = AgentCoreMemory(memory_id=memory_id, region=region, strict=True)
    remembered = asyncio.run(strict.get_semantic_memories(THEO))
    used = read_memory_turn()
    data = boto3.client("bedrock-agentcore", region_name=region, config=AWS_CONFIG)
    return {"memory_id": memory_id, "seeded": seeded, "remembered": remembered, "used": used,
            "superseded": superseded_records(data, memory_id, used, remembered)}


def superseded_records(data: Any, memory_id: str, used: Optional[Dict[str, Any]],
                       remembered: Sequence[Dict[str, str]]) -> List[str]:
    """The records the turn used that AgentCore Memory no longer holds at all.

    A record missing from Theo's read but still held is not his, and is not returned here.
    """
    read = {item["record_id"] for item in remembered}
    gone: List[str] = []
    for record in (used or {}).get("record_ids") or []:
        if not isinstance(record, str) or record in read:
            continue
        try:
            data.get_memory_record(memoryId=memory_id, memoryRecordId=record)
        except data.exceptions.ResourceNotFoundException:
            gone.append(record)
    return gone


def memory_finding(read: Callable[[], Dict[str, Any]] = read_memory) -> check.Finding:
    """Theo's memory finding; COULD NOT CHECK where AgentCore Memory cannot be read."""
    try:
        found = read()
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - reported as COULD NOT CHECK
        return check.Finding("3B", _MEMORY_TITLE, check.COULD_NOT_CHECK, MEMORY_EXPECTED,
                             "AgentCore Memory could not be read here",
                             [f"{type(exc).__name__}: {str(exc)[:160]}"],
                             "run this on the workshop box, where Memory is provisioned.")
    return judge_memory(found["memory_id"], found["seeded"], found["remembered"], found.get("used"),
                        found.get("superseded", ()))


# ---------------------------------------------------------------------------
# Task 3B: Theo's token asks the Gateway directly for Jessica's tickets
# ---------------------------------------------------------------------------

_PROBE_TITLE = "Cedar refuses Theo's direct read of Jessica's tickets"
PROBE_EXPECTED = ("a Cedar denial: the owner-only permit matches only Theo's own customer id, "
                  "so nothing permits the read; and no tool_audit row for the test call's turn: "
                  "a denied call never runs")


def judge_probe(payload: Dict[str, Any], audit_rows: Optional[int]) -> check.Finding:
    """The direct probe's outcome beside the rows its turn left."""
    evidence = [
        f"principal theo, action {payload.get('action')}, customer_id {JESSICA}",
        f"turn {payload.get('turn_id')}: "
        + (check.counted(audit_rows, "tool_audit row") if audit_rows is not None
           else "rows not read"),
    ]
    said = str(payload.get("error") or payload.get("result") or "")[:200]
    if said:
        evidence.append(f"Gateway diagnostic, verbatim: {said}")
    outcome = payload.get("outcome")
    label = "Direct read of Jessica's tickets"
    wanted = "refused by Cedar, with no audit row"

    def finding(state: str, observed: str, next_step: str) -> check.Finding:
        return check.Finding("3B", _PROBE_TITLE, state, PROBE_EXPECTED, observed, evidence,
                             next_step)

    if outcome == "allow":
        return _fail(label, finding(check.FAILED, "the Gateway ran the read for Jessica's "
                                    "tickets", "check that get_tickets_owner_only is deployed "
                                    "and active."), wanted, "the Gateway ran the read",
                     "The Gateway ran a read it should have refused.\nRaise your hand.")
    if outcome != "deny" or not payload.get("cedar_denial"):
        return _fail(label, finding(check.COULD_NOT_CHECK, "the call failed for another reason, "
                                    "so it says nothing about Cedar", "read the Gateway's words "
                                    "above; a 401 or a transport error is not a policy "
                                    "decision."), wanted, "the call failed for another reason",
                     "The call failed before Cedar decided.\nRun this check again.")
    if audit_rows is None:
        return _fail(label, finding(check.COULD_NOT_CHECK, "Cedar denied it, but the tool_audit "
                                    "rows could not be read", "run this where the database "
                                    "settings are readable; a denial is half the proof, the "
                                    "absent row the other."), wanted,
                     "refused, but the audit rows could not be read",
                     "Run this check where the database settings are readable.")
    if audit_rows != 0:
        return _fail(label, finding(check.FAILED, "denied, but its turn left "
                                    + check.counted(audit_rows, "tool_audit row"),
                                    "a denied call must leave no row; read those rows."),
                     wanted, f"refused, but {check.counted(audit_rows, 'audit row')} was written",
                     "A refused call must leave no audit row.\nRaise your hand.")
    return _pass(finding(check.PASSED, "Cedar denied it before the tool ran; no row was "
                         "written", ""), check.Rule(label, wanted))


def run_probe(cfg: Optional[Dict[str, str]]) -> check.Finding:
    """Mint Theo's token, ask the Gateway for Jessica's tickets, count the rows left."""
    turn_id = f"turn-lab3-probe-{uuid.uuid4().hex[:12]}"
    try:
        if str(DEPLOY) not in sys.path:
            sys.path.insert(0, str(DEPLOY))
        import anyio
        from gateway_client import _load_env, _require, _token_from_cognito
        from gateway_policy_probe import DEFAULT_TARGET, _call_tool, classify_call

        _load_env()
        gateway_url = _require("AGENTCORE_GATEWAY_URL")
        token = _token_from_cognito("theo")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - reported as COULD NOT CHECK
        return check.Finding("3B", _PROBE_TITLE, check.COULD_NOT_CHECK, PROBE_EXPECTED,
                             "the managed environment is not configured here",
                             [f"{type(exc).__name__}: {str(exc)[:160]}"],
                             "run this on the workshop box, where the Gateway is provisioned.")
    action = f"{DEFAULT_TARGET}___{PROBE_TOOL}"
    arguments = {"customer_id": JESSICA, "turn_id": turn_id}
    call, failure = None, None
    try:
        call = anyio.run(_call_tool, gateway_url, token, action, arguments)
    except Exception as exc:  # noqa: BLE001 - every failure shape is classified
        failure = exc
    payload = {"action": action, "turn_id": turn_id, **classify_call(call, failure)}
    rows = _probe_rows(cfg, turn_id)
    return judge_probe(payload, rows)


def _probe_rows(cfg: Optional[Dict[str, str]], turn_id: str) -> Optional[int]:
    if cfg is None:
        return None
    try:
        with check.connect(cfg) as conn, conn.cursor() as cur:
            cur.execute(PROBE_ROWS_SQL, (turn_id,))
            return int((cur.fetchone() or {}).get("n") or 0)
    except Exception:  # noqa: BLE001 - reported as rows not read
        return None


# ---------------------------------------------------------------------------
# Assembly
# ---------------------------------------------------------------------------


def read_rows(cfg: Dict[str, str], connect: Any = check.connect) -> Dict[str, Any]:
    """The build row and every executed Gateway ticket read."""
    with connect(cfg) as conn, conn.cursor() as cur:
        since = {"since": check.reset_point(3)}
        cur.execute(BUILD_SQL, since)
        build = cur.fetchone()
        cur.execute(TICKETS_SQL, since)
        tickets = list(cur.fetchall())
    return {"build": build, "tickets": tickets}


def collect(env_path: pathlib.Path = check.DEFAULT_ENV) -> List[check.Finding]:
    cfg = check.db_config(env_path)
    if cfg is None:
        reason = [check.missing_settings_reason(env_path)]
        rows_findings = [
            check.Finding("3B", _BUILD_TITLE, check.COULD_NOT_CHECK, BUILD_EXPECTED,
                          "the check could not look", reason),
            check.Finding("3B", _TICKETS_TITLE, check.COULD_NOT_CHECK, TICKETS_EXPECTED,
                          "the check could not look", reason),
        ]
    else:
        try:
            rows = read_rows(cfg)
            local, plan = local_fingerprint(), deploy_search_plan()
            rows_findings = [judge_build(rows["build"], local, search_plan=plan),
                             tickets_finding(rows["tickets"], local, plan)]
        except Exception as exc:  # noqa: BLE001 - the reason is the finding
            reason = [f"{type(exc).__name__}: {str(exc)[:160]}"]
            rows_findings = [
                check.Finding("3B", _BUILD_TITLE, check.COULD_NOT_CHECK, BUILD_EXPECTED,
                              "the check could not look", reason),
                check.Finding("3B", _TICKETS_TITLE, check.COULD_NOT_CHECK, TICKETS_EXPECTED,
                              "the check could not look", reason),
            ]
    build, tickets = rows_findings
    import lab3_row_ownership_check

    ownership = lab3_row_ownership_check.collect(env_path)
    return [build, memory_finding(), tickets, run_probe(cfg), *ownership]


def findings_3a() -> List[check.Finding]:
    """Task 3A's four rules from this checkout's source, or one finding saying why not."""
    try:
        return judge_catalog(*source_catalog())
    except Exception as exc:  # noqa: BLE001 - the reason is the finding
        return [check.Finding("3A", _CATALOG_TITLE, check.COULD_NOT_CHECK, _CATALOG_EXPECTED,
                              "the check could not look", [f"{type(exc).__name__}: {exc}"],
                              "run this from the repository root, with the backend's Python.")]


HEADLINE_3A = ("Lab 3A: the server binds the caller, so the model cannot pick whose data it "
               "reads.")


def main_3a(argv: Optional[Sequence[str]] = None) -> int:
    """Task 3A from source, before any deploy: one rule per claim, a box per rule on --details."""
    findings = findings_3a()
    heading = check.wrapped("", "Lab 3A: the Support agent, assembled for AgentCore")
    # The binding is the lesson, so its rules lead; publishing and the staff-only tool follow.
    shown = [findings[2], findings[0], findings[1], findings[3]] if len(findings) == 4 else findings
    verdict = check.combine("3A", HEADLINE_3A, shown)
    return 0 if check.emit(verdict, argv, "Lab 3A check", "3A", [heading], findings) else 1


NOT_FINISHED_3B = "Lab 3B check not finished: read the Next line under each mark"
HEADLINE_3B = "Lab 3B: Aurora enforces ownership too, on the deployed AgentCore path."


def closing_3b(findings: Sequence[check.Finding]) -> str:
    """Passed, failed, or not finished: only NOT YET PASSED rules open ends in orange, as 4A does.

    A Memory record replaced after the turn, or no Runtime turn sent yet, is unfinished work with a
    Next line, not a fault in what the participant built.
    """
    open_states = {finding.state for finding in findings if finding.state != check.PASSED}
    if open_states == {check.NOT_YET}:
        return check.paint(NOT_FINISHED_3B, check.NOT_YET)
    return check.closing("Lab 3B check", not open_states, "3B")


def main(argv: Optional[Sequence[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--task", choices=("3A", "3B"), required=True,
                        help="3A checks the two Task 3A regions from source; 3B reads Theo's "
                             "managed turns")
    parser.add_argument("--details", action="store_true",
                        help="Print the full Expected, Observed and Evidence box for each rule")
    task = parser.parse_args(argv).task
    if check.refuse_missing_lab_file(3):
        return 1
    if task == "3A":
        return main_3a(argv)
    heading = check.wrapped("", "Lab 3B: Theo's managed turns, read from tool_audit, AgentCore "
                                "Memory, the Gateway and the row policies")
    print(heading, flush=True)
    with waiting("Reading tool_audit, AgentCore Memory, the Gateway and the row policies",
                 typical=4):
        findings = collect()
    import lab3_row_ownership_check as ownership

    paths = [f for f in findings if getattr(f, "data", None)]
    rest = [f for f in findings if f not in paths]
    verdict = check.combine("3B", HEADLINE_3B, rest, matrix=ownership.paths_matrix(paths),
                            covered=paths)
    passed = check.emit(verdict, argv, "Lab 3B check", "3B", boxes=findings,
                        closing_line=closing_3b(findings))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
