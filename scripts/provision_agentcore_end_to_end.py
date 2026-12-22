#!/usr/bin/env python3
"""Provision and prove Pellier's managed AgentCore path.

AgentCore CLI is the only control-plane deployment path for Runtime, Memory,
Gateway, Gateway target registrations, AgentCore-managed service roles, Policy
engine, and Cedar policies. ``deploy_lambda.py`` owns the external Lambda
functions and their Lambda execution roles. The remaining Python/AWS SDK code
is limited to Aurora preflight, Memory data seeding, authentication, and
post-deploy proof.
"""

from __future__ import annotations

import argparse
import copy
import base64
import difflib
import hashlib
import hmac
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError


SCRIPTS_DIR = Path(__file__).resolve().parent
DEPLOY_DIR = SCRIPTS_DIR / "deploy"
for _path in (SCRIPTS_DIR, DEPLOY_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from wait_progress import Progress  # noqa: E402
import workshop_check  # noqa: E402
import deploy_lambda  # noqa: E402
import deploy_lock  # noqa: E402
from lab1_retry import LAB_1A_RESULT_ENV  # noqa: E402
from gateway_tool_schemas import (  # noqa: E402
    STAFF_ONLY_GATEWAY_TOOLS,
    TOOL_SCHEMAS,
    discoverable_tools_for_claims,
    schema_for,
    workshop_published_tools,
)
from runtime_log_delivery import ensure_runtime_log_delivery  # noqa: E402
from gateway_tool_schemas import OPERATOR_SCHEMA  # noqa: E402
from render_agentcore_project import (  # noqa: E402
    CREDIT_LIMIT_POLICY,
    CREDIT_LIMIT_SOURCE,
    CREDIT_LIMIT_STARTER,
    DeploymentIdentity,
    deployment_identity,
    DEPLOYMENT_SUFFIX,
    AGENTCORE_CDK_LOCKFILE,
    AGENTCORE_CLI,
    FINGERPRINT_ENV_VAR,
    project_root,
    render_project,
    runtime_build_environment,
)
from services.memory_contract import REQUIRED_STRATEGIES  # noqa: E402


# Lambda names carry the deployment suffix so a release candidate's functions
# sit beside a live set; target names inside the Gateway do not, because the
# Cedar action ids the workshop teaches embed them and a Gateway scopes them.
_SERVER_PREFIX = f"pellier-{DEPLOYMENT_SUFFIX}" if DEPLOYMENT_SUFFIX else "pellier"
EXPECTED_TARGETS = {
    "store": {
        "handler": "pellier_store_tools.lambda_handler",
        "server_name": f"{_SERVER_PREFIX}-store-tools-server",
        "entrypoint": "scripts/deploy/pellier_store_tools.py",
    },
    "operator": {
        "handler": "pellier_operator_tools.lambda_handler",
        "server_name": f"{_SERVER_PREFIX}-operator-tools-server",
        "entrypoint": "scripts/deploy/pellier_operator_tools.py",
    },
}


def _deployment_targets(identity: DeploymentIdentity) -> dict[str, dict[str, str]]:
    """Keep tool metadata fixed while resolving the external Lambda namespace."""
    return {
        surface: {
            **config,
            "server_name": identity.server_prefix + config["server_name"].removeprefix(_SERVER_PREFIX),
        }
        for surface, config in EXPECTED_TARGETS.items()
    }

AWS_CONFIG = Config(
    retries={"total_max_attempts": 5, "mode": "adaptive"},
    connect_timeout=10,
    read_timeout=60,
)
TRANSACTION_SEARCH_POLICY = "TransactionSearchXRayAccess"
# AWS documents up to ten minutes for first-time Transaction Search activation.
# Allow a propagation margin; PENDING must never count as managed readiness.
TRANSACTION_SEARCH_ACTIVATION_TIMEOUT_SECONDS = 900
TRANSACTION_SEARCH_POLL_SECONDS = 5
TRANSACTION_SEARCH_PROGRESS_SECONDS = 30
# Unified traces reach CloudWatch minutes after the invoke: on 2026-09-10 a smoke
# session's trace was listed only after the first 4-minute wait had expired,
# although it did arrive. The bound is generous because a false "no trace"
# here fails a deploy whose every other proof passed; the list window is wider
# than the wait so a late trace is still inside it.
TRACE_DELIVERY_TIMEOUT_SECONDS = 900
TRACE_LIST_WINDOW = "30m"
CLOUDTRAIL_AUDIT_TIMEOUT_SECONDS = 300
CLOUDTRAIL_AUDIT_LOOKBACK_SECONDS = 60
CLOUDTRAIL_AGENTCORE_EVENT_SOURCE = "bedrock-agentcore.amazonaws.com"
_RUNTIME_LOG_RETENTION_DAYS = frozenset(
    {
        1,
        3,
        5,
        7,
        14,
        30,
        60,
        90,
        120,
        150,
        180,
        365,
        400,
        545,
        731,
        1827,
        2192,
        2557,
        2922,
        3288,
        3653,
    }
)
_TRACE_LOG_GROUP_NAMES = (
    "aws/spans",
    "/aws/application-signals/data",
)
_SHARED_TRACE_LOG_CHANGES_ENV = "AGENTCORE_ALLOW_SHARED_TRACE_LOG_CHANGES"
_AGENT_INPUT_ATTRIBUTE_KEYS = (
    "gen_ai.input.messages",
    "gen_ai.request.input",
    "gen_ai.prompt",
)
_AGENT_OUTPUT_ATTRIBUTE_KEYS = (
    "gen_ai.output.messages",
    "gen_ai.response.output",
    "gen_ai.completion",
)
_TOOL_INPUT_ATTRIBUTE_KEYS = (
    "gen_ai.tool.call.arguments",
    "gen_ai.tool.input",
    "gen_ai.tool.parameters",
)
_TOOL_OUTPUT_ATTRIBUTE_KEYS = (
    "gen_ai.tool.call.result",
    "gen_ai.tool.output",
    "gen_ai.tool.result",
)
_SENSITIVE_TRACE_VALUE = re.compile(
    r"(authorization|bearer\s|access[_-]?token|id[_-]?token|refresh[_-]?token|"
    r"api[_-]?key|client[_-]?secret|password|secret[_-]?key)",
    re.IGNORECASE,
)


_SECRET_FLAGS = frozenset({"--bearer-token", "--token", "--password", "--client-secret"})
TWO_DEPLOYS = (
    "Two deploys follow: a Cedar policy can name a Gateway tool only after that tool's "
    "schema is published, so the schemas deploy first and the policies second."
)

# How long each participant-deploy step usually takes, in seconds, for its progress bar.
# Measured in Code Editor on the 2026-10-21 test event, Lab 3's deploy, 3:33 in all: the
# check under 1 s, the two deploys 67 and 76 s, the Gateway check 2 s, the Runtime proof
# 21 s and the move onto AgentCore 45 s. Every step prints its real duration. On the
# 2026-11-09 test event the deploys took 85, 109 and 85 s, past the 75 s the bar then promised,
# so the deploy step's usual time is the median of the five measurements (85 s), rounded up.
STEP_SECONDS = {
    "check": 5,
    "deploy": 90,
    "gateway": 5,
    "smoke": 25,
    "move": 45,
}


def participant_typical(steps: int | None) -> float:
    """How long a participant deploy of this many steps usually takes, for a follower's bar.

    Five steps when nothing new is published: the four checks and deploys, then the step that
    moves Pellier onto AgentCore (Lab 3) or proves that it already runs there (Lab 4 and
    repeats), which makes one turn either way. A sixth publishes the policies for newly
    published tools. Unknown counts as the longest.
    """
    four = (STEP_SECONDS["check"] + STEP_SECONDS["deploy"] + STEP_SECONDS["gateway"]
            + STEP_SECONDS["smoke"])
    longer = {5: STEP_SECONDS["move"], 6: STEP_SECONDS["deploy"] + STEP_SECONDS["move"]}
    return float(four + longer.get(steps or 6, 0))


def _redacted(cmd: Sequence[str]) -> list[str]:
    """The command with the value after any secret-bearing flag replaced."""
    redacted = list(cmd)
    for index, value in enumerate(redacted[:-1]):
        if value in _SECRET_FLAGS:
            redacted[index + 1] = "<redacted>"
    return redacted


_PARTICIPANT_VIEW = {"on": False}
_ELIDED_ARG = 20


def _shopper_tools_line(visible: Sequence[str], published: frozenset[str]) -> str:
    """How many published tools a signed-in shopper's listing holds, and which ones it leaves out.

    Discovery is filtered by policy, so the listing is shorter than the published set by the
    staff-only tools. Saying which ones keeps the count from contradicting Task 3A's "9 of 9".
    """
    line = f"A shopper sees {len(visible)} of {len(published)} Gateway tools"
    hidden = sorted(published - set(visible))
    if not hidden:
        return line
    verb = "is" if len(hidden) == 1 else "are"
    if set(hidden) <= STAFF_ONLY_GATEWAY_TOOLS:
        return f"{line}; {' and '.join(hidden)} {verb} staff-only"
    return f"{line}; not listed: {', '.join(hidden)}"


def _stage_line(name: str) -> str | None:
    """The provisioning stage for setup logs. A participant's deploy shows numbered steps instead."""
    return None if _PARTICIPANT_VIEW["on"] else f"Managed AgentCore stage: {name}"


def _fitted_to_terminal() -> bool:
    """True only for a person watching a participant deploy: in a terminal, or through a
    catch-up that relays this output to one and has passed its width down."""
    watched = sys.stdout.isatty() or workshop_check.relayed_columns() is not None
    return _PARTICIPANT_VIEW["on"] and watched


def _human(text: str, prefix: str = "") -> str:
    """A sentence for a person: wrapped to the terminal in a participant deploy, else as is."""
    if not _fitted_to_terminal():
        return prefix + text
    return workshop_check.wrapped(prefix, text, workshop_check.terminal_width())


def _echoed(args: Sequence[str], suffix: str = "") -> str:
    """The ``+ agentcore ...`` line, redacted, and in a participant terminal kept within width.

    Too wide, a long value (a session id, a prompt) becomes ``...``; still too wide, the line
    names only the subcommand. The command that runs is never changed.
    """
    shown = _redacted(args)
    full = "+ agentcore " + " ".join(shown) + suffix
    if not _fitted_to_terminal():
        return full
    room = workshop_check.terminal_width() - len(suffix)
    if len("+ agentcore " + " ".join(shown)) <= room:
        return full
    short = [item if item.startswith("-") or len(item) <= _ELIDED_ARG else "..." for item in shown]
    line = "+ agentcore " + " ".join(short)
    if len(line) > room:
        line = "+ agentcore " + (shown[0] + " ..." if len(shown) > 1 else shown[0])
    return line + suffix


def _run(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
    stream_stderr: bool = False,
) -> subprocess.CompletedProcess[str]:
    if stream_stderr:
        # The Memory verifier reports bounded progress on stderr. Relay that
        # progress while preserving stdout as its private JSON result. Drain
        # both pipes concurrently so a large acceptance result cannot deadlock.
        with subprocess.Popen(
            cmd, cwd=str(cwd), env=env or os.environ.copy(),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ) as child:
            def relay() -> str:
                lines = []
                assert child.stderr is not None
                for line in child.stderr:
                    lines.append(line)
                    sys.stderr.write(line)
                    sys.stderr.flush()
                return "".join(lines)

            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(relay)
                assert child.stdout is not None
                stdout = child.stdout.read()
                returncode = child.wait()
                stderr = pending.result()
            proc = subprocess.CompletedProcess(cmd, returncode, stdout, stderr)
    else:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            env=env or os.environ.copy(),
            capture_output=True,
            text=True,
            check=False,
        )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Command failed: {' '.join(_redacted(cmd))}\n"
            f"stdout:\n{proc.stdout}\n"
            f"stderr:\n{proc.stderr}"
        )
    return proc


def _load_env_fallback(repo: Path) -> None:
    """Load saved runtime and provisioning inputs for a fresh participant shell.

    Bootstrap exports additional inputs that an interactive Lab 3 deployment
    does not inherit. It also saves them in `.provision.env` as `export KEY=value`.
    Read those assignments as literal data, after the runtime configuration;
    an explicit environment value always wins, including an empty suffix.
    """
    for candidate in (
        repo / "pellier" / "backend" / ".env",
        repo / ".env",
        repo / ".provision.env",
    ):
        if not candidate.is_file():
            continue
        for line in candidate.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            if key.startswith("export "):
                key = key.removeprefix("export ").strip()
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                continue
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            # setdefault, not assignment: a variable the caller exported is the caller's
            # decision and a stale file must never quietly win over it.
            if key == "PELLIER_DEPLOYMENT_SUFFIX" and key in os.environ:
                continue
            if key and value and not os.environ.get(key, "").strip():
                os.environ[key] = value


def _require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def _region_from_arn(arn: str, fallback: str) -> str:
    match = re.match(r"^arn:[^:]+:[^:]+:([^:]+):", arn or "")
    return match.group(1) if match else fallback


def _runtime_log_group_name(runtime_arn: str) -> str:
    """Return the one AgentCore Runtime log group this provisioner owns."""
    runtime_id = runtime_arn.rsplit("/", 1)[-1].strip()
    if not runtime_id:
        raise RuntimeError("AgentCore Runtime ARN did not include a runtime id")
    return f"/aws/bedrock-agentcore/runtimes/{runtime_id}-DEFAULT"


# Values that mean "leave retention exactly as deployed".
#
# A deployed installation may legitimately have no retention policy at all, and
# a tool that cannot express that cannot reproduce it. This is deliberately NOT
# the same as `"0"`, which stays rejected below: `0` is not a CloudWatch value,
# and accepting it as a synonym for unbounded would quietly weaken the bounded
# retention contract for anyone who typed it by mistake.
_RETENTION_UNMANAGED = frozenset({"", "never", "never-expire", "unset", "none"})


def _runtime_log_retention_days(value: str) -> int | None:
    """Validate the CloudWatch retention contract, or return None if unmanaged.

    ``None`` means "this deployment does not manage retention": no policy is
    written and none is asserted. Every relevant Pellier log group in the live
    test account is in exactly that state, so refusing to represent it made the
    provisioner unable to describe its own installation.
    """
    if str(value or "").strip().lower() in _RETENTION_UNMANAGED:
        return None
    try:
        days = int(value)
    except (TypeError, ValueError) as exc:
        raise RuntimeError(
            "AGENTCORE_RUNTIME_LOG_RETENTION_DAYS must be a supported "
            "CloudWatch Logs retention value, or one of "
            f"{sorted(_RETENTION_UNMANAGED - {''})} to leave it unmanaged"
        ) from exc
    if days not in _RUNTIME_LOG_RETENTION_DAYS:
        supported = ", ".join(str(item) for item in sorted(_RUNTIME_LOG_RETENTION_DAYS))
        raise RuntimeError(
            "AGENTCORE_RUNTIME_LOG_RETENTION_DAYS must be one of: "
            f"{supported}"
        )
    return days


def _find_runtime_log_group(logs: Any, log_group_name: str) -> dict[str, Any] | None:
    """Find one exact log group without relying on a truncated list response."""
    paginator = logs.get_paginator("describe_log_groups")
    for page in paginator.paginate(logGroupNamePrefix=log_group_name):
        for group in page.get("logGroups", []):
            if group.get("logGroupName") == log_group_name:
                return group
    return None


def _save_participant_receipt(receipt: Path) -> None:
    """Copy the participant receipt out of memory-backed /tmp so a reboot keeps it.

    Readers (health-gate.sh, lab3-start.sh, the Lab 3 reset) fall back to this copy
    when /tmp/pellier-agentcore-participant.json is gone. Best effort: a missing
    state directory must not fail a deploy that succeeded.
    """
    state_dir = Path(os.environ.get("PELLIER_STATE_DIR", "/var/lib/pellier"))
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        saved = state_dir / "participant-receipt.json"
        if not saved.exists() or not saved.samefile(receipt):
            shutil.copy2(receipt, saved)
    except OSError as exc:
        print(f"Could not save the participant receipt under {state_dir}: {exc}",
              file=sys.stderr, flush=True)


def _write_result(path: Path, result: dict[str, Any]) -> None:
    """Atomically checkpoint a private receipt without following a temp symlink."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(result, indent=2) + "\n"
    fd, filename = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp",
    )
    temporary = Path(filename)
    try:
        # mkstemp creates the file exclusively with mode 0600 before any data
        # is written. Replacing the destination replaces a symlink itself.
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


# deploy/own-account keeps a copy here, because a reboot clears /tmp.
SAVED_FULL_RECEIPT = Path("/var/lib/pellier/managed-receipt.json")
# The receipt key for what earlier runs recorded, so a run that fails early loses none of it.
EARLIER_OBSERVABILITY = "earlier_observability"
# What cleanup restores for the whole account, without the resource ARNs of this run.
ACCOUNT_WIDE_RECORDS = ("transaction_search", "trace_log_groups")


def _earlier_observability(output_path: Path, region: str) -> dict[str, Any]:
    """What an earlier run on this box recorded it changed in this Region, or nothing."""
    for path in (output_path, SAVED_FULL_RECEIPT):
        try:
            if path.is_symlink() or path.stat().st_uid != os.geteuid():
                continue
            earlier = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(earlier, dict) and earlier.get("region") == region:
            recorded = {**(earlier.get(EARLIER_OBSERVABILITY) or {}),
                        **(earlier.get("observability") or {})}
            if recorded:
                return recorded
    return {}


def _carry_transaction_search(current: dict[str, Any], earlier: dict[str, Any]) -> dict[str, Any]:
    """``current`` with the values Transaction Search held before this box's first change."""
    now, first = dict(current.get("cleanup") or {}), earlier.get("cleanup") or {}
    if first.get("destination_changed") and not now.get("destination_changed"):
        now.update({key: first.get(key) for key in ("destination_changed", "previous_destination")})
    try:
        policy_is_ours = json.loads(now.get("previous_resource_policy_document") or "null") == (
            json.loads(current.get("resource_policy_document") or "{}"))
    except ValueError:
        policy_is_ours = False
    if policy_is_ours and "resource_policy_created" in first:
        now.update({key: first.get(key) for key in (
            "resource_policy_created", "previous_resource_policy_document")})
    if first.get("indexing_rule_update_started") and not now.get("indexing_rule_changed"):
        now.update({key: first.get(key) for key in (
            "previous_indexing_rule", "indexing_rule_changed", "indexing_rule_update_started")})
    return {**current, "cleanup": now}


def _carry_log_group(current: dict[str, Any], earlier: dict[str, Any]) -> dict[str, Any]:
    """``current`` with the ownership and settings the group had before this box's first change."""
    carried = dict(current)
    first, now = earlier.get("cleanup") or {}, current.get("cleanup") or {}
    key = current.get("kms_key_arn")
    if (
        first and not first.get("creation_pending") and not earlier.get("kept_existing_protection")
        and key and earlier.get("kms_key_arn") == key and now.get("previous_kms_key_arn") == key
    ):
        carried["cleanup"] = dict(first)
        if "kept_existing_protection" in current:
            carried["kept_existing_protection"] = False
    delivery, before = current.get("delivery"), earlier.get("delivery")
    if (
        isinstance(delivery, dict) and isinstance(before, dict)
        and delivery.get("resource_arn") == before.get("resource_arn")
        and (before.get("cleanup") or {}).get("policy_changed") is True
        and (delivery.get("cleanup") or {}).get("policy_changed") is not True
    ):
        carried["delivery"] = {**delivery, "cleanup": dict(before["cleanup"])}
    return carried


def _keep_earlier_records(result: dict[str, Any], earlier: dict[str, Any]) -> None:
    """Start this run's receipt with what cleanup needs from earlier ones.

    The first checkpoint replaces the earlier receipt, and this run may fail before it
    records anything of its own. The account-wide records go where cleanup reads them.
    """
    if not earlier:
        return
    result[EARLIER_OBSERVABILITY] = copy.deepcopy(earlier)
    result["observability"].update({
        name: copy.deepcopy(earlier[name]) for name in ACCOUNT_WIDE_RECORDS if name in earlier})


def _carry_first_cleanup(observability: dict[str, Any], earlier: dict[str, Any]) -> None:
    """Keep the prior state an earlier run captured when this run finds that run's own changes.

    A rerun reads the values the first run wrote and would record them as the ones to
    restore, so cleanup would leave the account on them. New dicts replace the old ones: a
    background thread may still hold what it queued.
    """
    current, before = observability.get("transaction_search"), earlier.get("transaction_search")
    if isinstance(current, dict) and isinstance(before, dict):
        observability["transaction_search"] = _carry_transaction_search(current, before)
    traces, before = observability.get("trace_log_groups"), earlier.get("trace_log_groups")
    if isinstance(traces, dict) and isinstance(before, dict):
        by_name = {group.get("name"): group for group in before.get("groups") or []}
        observability["trace_log_groups"] = {**traces, "groups": [
            _carry_log_group(group, by_name.get(group.get("name"), {}))
            for group in traces.get("groups") or []]}
    for name in ("runtime_log_group", "operator_runtime_log_group"):
        current, before = observability.get(name), earlier.get(name)
        if isinstance(current, dict) and isinstance(before, dict) and (
                current.get("name") == before.get("name")):
            observability[name] = _carry_log_group(current, before)
    for kind in ("gateway", "memory"):
        current = (observability.get(kind) or {}).get("log_group_protection")
        before = (earlier.get(kind) or {}).get("log_group_protection")
        if isinstance(current, dict) and isinstance(before, dict) and (
                current.get("name") == before.get("name")):
            observability[kind] = {**observability[kind],
                                   "log_group_protection": _carry_log_group(current, before)}


def _validate_log_kms_key_arn(kms_key_arn: str) -> None:
    """Validate a supplied key ARN. An empty value means "no key", not "invalid".

    Inspection helpers must be able to express a group with no customer key.
    Release provisioning separately requires a key. A supplied value must be
    a concrete key ARN; an alias is rejected.
    """
    if not str(kms_key_arn or "").strip():
        return
    if not re.fullmatch(
        r"arn:[^:]+:kms:[^:]+:\d{12}:key/"
        r"(?:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|mrk-[0-9a-f]{32})",
        kms_key_arn,
    ):
        raise RuntimeError(
            "AGENTCORE_RUNTIME_LOG_KMS_KEY_ARN must be a customer-managed KMS key ARN"
        )


def _require_release_log_protection(kms_key_arn: str, retention_days: int | None) -> None:
    """Require the declared workshop contract before provisioning resources."""
    _validate_log_kms_key_arn(kms_key_arn)
    if not kms_key_arn:
        raise RuntimeError(
            "Managed readiness requires AGENTCORE_RUNTIME_LOG_KMS_KEY_ARN. "
            "Use the governed workshop's Code Editor log key; an existing "
            "deployment without an approved key is not release-ready."
        )
    if type(retention_days) is not int or retention_days not in _RUNTIME_LOG_RETENTION_DAYS:
        raise RuntimeError(
            "Managed readiness requires AGENTCORE_RUNTIME_LOG_RETENTION_DAYS "
            "with a supported positive retention period."
        )


def _verify_log_kms_key(
    kms_key_arn: str, *, region: str, account_id: str, partition: str,
) -> None:
    """Fail before provisioning if the declared log key cannot serve this root."""
    _validate_log_kms_key_arn(kms_key_arn)
    prefix = f"arn:{partition}:kms:{region}:{account_id}:key/"
    if not kms_key_arn.startswith(prefix):
        raise RuntimeError("The log KMS key must belong to the deployment account and region")
    kms = boto3.client("kms", region_name=region, config=AWS_CONFIG)
    key = kms.describe_key(KeyId=kms_key_arn).get("KeyMetadata", {})
    if (
        key.get("Arn") != kms_key_arn
        or key.get("AWSAccountId") != account_id
        or key.get("KeyManager") != "CUSTOMER"
        or key.get("KeyState") != "Enabled"
        or key.get("Enabled") is not True
        or key.get("KeySpec") != "SYMMETRIC_DEFAULT"
        or key.get("KeyUsage") != "ENCRYPT_DECRYPT"
    ):
        raise RuntimeError("The log KMS key must be an enabled customer-managed symmetric encryption key")


def _log_protection_checks(
    groups: list[dict[str, Any]], *, kms_key_arn: str, retention_days: int | None,
) -> tuple[bool, bool]:
    """Derive verification from read-back settings, never requested values."""
    observed = [group.get("observed") for group in groups]
    encrypted = bool(groups) and bool(kms_key_arn) and all(
        isinstance(group, dict) and group.get("kms_key_arn") == kms_key_arn
        for group in observed
    )
    bounded = (
        bool(groups)
        and type(retention_days) is int
        and retention_days in _RUNTIME_LOG_RETENTION_DAYS
        and all(
            isinstance(group, dict)
            and type(group.get("retention_days")) is int
            and group.get("retention_days") == retention_days
            for group in observed
        )
    )
    return encrypted, bounded


def _already_protected(group: dict[str, Any]) -> bool:
    """True for an existing group already encrypted with a KMS key and given bounded retention."""
    days = group.get("retentionInDays")
    return (
        bool(group.get("kmsKeyId"))
        and type(days) is int
        and days in _RUNTIME_LOG_RETENTION_DAYS
    )


def _trace_protection_checks(groups: list[dict[str, Any]]) -> tuple[bool, bool]:
    """Verify each trace group against its own target, from read-back settings.

    A group the workshop created or changed targets the workshop's key and
    retention; a shared group kept as found targets the protection it already
    had. Either way the observed settings must equal the target.
    """
    def observed(group: dict[str, Any]) -> dict[str, Any]:
        value = group.get("observed")
        return value if isinstance(value, dict) else {}

    encrypted = len(groups) == len(_TRACE_LOG_GROUP_NAMES) and all(
        bool(group.get("kms_key_arn"))
        and observed(group).get("kms_key_arn") == group["kms_key_arn"]
        for group in groups
    )
    bounded = len(groups) == len(_TRACE_LOG_GROUP_NAMES) and all(
        type(group.get("retention_days")) is int
        and group["retention_days"] in _RUNTIME_LOG_RETENTION_DAYS
        and observed(group).get("retention_days") == group["retention_days"]
        for group in groups
    )
    return encrypted, bounded


def _require_existing_log_group_change_authorization(
    groups: list[dict[str, Any]],
    *,
    kms_key_arn: str,
    retention_days: int | None,
    allow_existing_changes: bool,
) -> None:
    """Keep account-wide trace destinations unchanged without owner approval."""
    if allow_existing_changes:
        return
    changing = [
        str(group["logGroupName"])
        for group in groups
        if (kms_key_arn and group.get("kmsKeyId") != kms_key_arn)
        or (retention_days is not None and group.get("retentionInDays") != retention_days)
    ]
    if changing:
        raise RuntimeError(
            "Existing shared trace log groups require changes: "
            + ", ".join(changing)
            + f". Set {_SHARED_TRACE_LOG_CHANGES_ENV}=true only with authorization "
            "to change these account-wide groups and retain the key for their "
            "encrypted history. Cleanup restores future ingestion settings; "
            "it does not re-encrypt existing log events."
        )


def _ensure_protected_log_group(
    *,
    logs: Any,
    log_group_name: str,
    kms_key_arn: str,
    retention_days: int | None,
    on_cleanup_state: Callable[[dict[str, Any]], None] | None = None,
    allow_existing_changes: bool = True,
) -> dict[str, Any]:
    """Create or repair one CloudWatch Logs destination."""
    observed_previous = _find_runtime_log_group(logs, log_group_name)
    previous = dict(observed_previous) if observed_previous is not None else None
    _require_existing_log_group_change_authorization(
        [previous] if previous is not None else [],
        kms_key_arn=kms_key_arn,
        retention_days=retention_days,
        allow_existing_changes=allow_existing_changes,
    )
    creation_pending = previous is None
    created_by_workshop = False

    def receipt() -> dict[str, Any]:
        return {
            "name": log_group_name,
            "kms_key_arn": kms_key_arn,
            "retention_days": retention_days,
            "requested": {
                "kms_key_arn": kms_key_arn or None,
                "retention_days": retention_days,
            },
            "cleanup": {
                "created_by_workshop": created_by_workshop,
                "creation_pending": creation_pending,
                "previous_kms_key_arn": (
                    previous.get("kmsKeyId")
                    if isinstance(previous, dict)
                    else None
                ),
                "previous_retention_days": (
                    previous.get("retentionInDays")
                    if isinstance(previous, dict)
                    else None
                ),
            },
        }

    if on_cleanup_state is not None:
        on_cleanup_state(receipt())

    if creation_pending:
        if log_group_name == "aws/spans":
            raise RuntimeError("aws/spans must be created by Transaction Search, not CreateLogGroup")
        try:
            create_args: dict[str, Any] = {"logGroupName": log_group_name}
            if kms_key_arn:
                create_args["kmsKeyId"] = kms_key_arn
            logs.create_log_group(**create_args)
        except logs.exceptions.ResourceAlreadyExistsException:
            raced = _find_runtime_log_group(logs, log_group_name)
            if raced is None:
                raise RuntimeError(
                    "CloudWatch reported an existing log group that could not "
                    f"be read: {log_group_name}"
                )
            previous = dict(raced)
            creation_pending = False
            if on_cleanup_state is not None:
                on_cleanup_state(receipt())
        else:
            created_by_workshop = True
            creation_pending = False
            if on_cleanup_state is not None:
                on_cleanup_state(receipt())

    observed = _find_runtime_log_group(logs, log_group_name)
    if observed is None:
        raise RuntimeError(f"CloudWatch log group was not created: {log_group_name}")
    if not created_by_workshop:
        # A group may appear or change after the two-group preflight. Never
        # treat winning a create race as ownership of the other writer's group.
        _require_existing_log_group_change_authorization(
            [observed],
            kms_key_arn=kms_key_arn,
            retention_days=retention_days,
            allow_existing_changes=allow_existing_changes,
        )

    # Only manage what this deployment declares. An unset key or retention means
    # "leave it as deployed", so the provisioner neither writes nor asserts it.
    # Changing encryption posture as a side effect of an unrelated migration is
    # exactly the churn a vocabulary change must not cause.
    if kms_key_arn and observed.get("kmsKeyId") != kms_key_arn:
        logs.associate_kms_key(logGroupName=log_group_name, kmsKeyId=kms_key_arn)
    if retention_days is not None and observed.get("retentionInDays") != retention_days:
        logs.put_retention_policy(
            logGroupName=log_group_name,
            retentionInDays=retention_days,
        )

    verified = _find_runtime_log_group(logs, log_group_name)
    if verified is None:
        raise RuntimeError(f"CloudWatch log group disappeared: {log_group_name}")
    if kms_key_arn and verified.get("kmsKeyId") != kms_key_arn:
        raise RuntimeError(
            f"CloudWatch log group KMS key is incorrect: {log_group_name}"
        )
    if retention_days is not None and verified.get("retentionInDays") != retention_days:
        raise RuntimeError(
            f"CloudWatch log group retention is incorrect: {log_group_name}"
        )

    result = receipt()
    result["observed"] = {
        "kms_key_arn": verified.get("kmsKeyId"),
        "retention_days": verified.get("retentionInDays"),
    }
    result.update(result["observed"])
    return result


def _deploy_claim_trigger(
    *,
    region: str,
    user_pool_id: str,
    db_cluster_arn: str,
    db_secret_arn: str,
) -> dict[str, Any]:
    """Attach the customer-claim trigger to the workshop pool. Idempotent."""
    deploy_path = str(Path(__file__).resolve().parent / "deploy")
    if deploy_path not in sys.path:
        sys.path.insert(0, deploy_path)
    import deploy_customer_claim_trigger as trigger

    mapping = trigger.mapping_from_database(
        region,
        cluster_arn=db_cluster_arn,
        secret_arn=db_secret_arn,
        allow_empty=True,
    )
    if not mapping:
        raise RuntimeError(
            "pellier.customers is empty; run scripts/setup/database-setup.sh before "
            "managed provisioning so shopper tokens carry their customer claim"
        )
    return trigger.deploy_trigger(region=region, pool_id=user_pool_id, mapping=mapping)


def _enable_gateway_observability(
    *,
    region: str,
    account_id: str,
    gateway_arn: str,
    gateway_id: str,
    kms_key_arn: str,
    retention_days: int,
    on_cleanup_state: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Deliver Gateway telemetry only after protecting its log destination."""
    return _enable_resource_observability(
        region=region, account_id=account_id, resource_arn=gateway_arn,
        resource_id=gateway_id,
        log_group=f"/aws/vendedlogs/bedrock-agentcore/{gateway_id}",
        kms_key_arn=kms_key_arn, retention_days=retention_days,
        on_cleanup_state=on_cleanup_state,
    )


def _enable_memory_observability(
    *, region: str, account_id: str, memory_arn: str, memory_id: str,
    kms_key_arn: str, retention_days: int,
    on_cleanup_state: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Expose real extraction/consolidation diagnostics before CreateEvent."""
    return _enable_resource_observability(
        region=region, account_id=account_id, resource_arn=memory_arn,
        resource_id=memory_id,
        log_group=f"/aws/vendedlogs/bedrock-agentcore/memory/APPLICATION_LOGS/{memory_id}",
        kms_key_arn=kms_key_arn, retention_days=retention_days,
        on_cleanup_state=on_cleanup_state,
    )


# CloudWatch Logs refuses delivery source and destination names over 60 characters.
_DELIVERY_NAME_LIMIT = 60


def _delivery_name(resource_id: str, kind: str) -> str:
    """``<resource id>-<kind>``, keeping the id's unique tail when that is too long.

    A suffixed deployment's Gateway id, such as
    ``pellierfourlab-pellier-fourlab-gateway-ru1p9ac0r0``, plus ``-traces-source``
    is 64 characters, and PutDeliverySource refuses it. The tail keeps the
    service-generated part of the id that makes the name unique. A name that
    already fits is unchanged, so existing deliveries keep their names.
    """
    name = f"{resource_id}-{kind}"
    if len(name) <= _DELIVERY_NAME_LIMIT:
        return name
    return f"{resource_id[-(_DELIVERY_NAME_LIMIT - len(kind) - 1):]}-{kind}"


def _enable_resource_observability(
    *, region: str, account_id: str, resource_arn: str, resource_id: str,
    log_group: str, kms_key_arn: str, retention_days: int,
    on_cleanup_state: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Deliver a resource's application logs and traces to CloudWatch.

    Vended-log deliveries, as the AgentCore observability guide configures them:
    a delivery source per log type on the resource ARN, a CloudWatch Logs
    destination for application logs, an X-Ray destination for traces, and one
    delivery joining each pair. Every call is an upsert or tolerates an existing
    delivery, so a re-run leaves the configuration as it is.
    """
    _require_release_log_protection(kms_key_arn, retention_days)
    logs = boto3.client("logs", region_name=region, config=AWS_CONFIG)
    protection = _ensure_protected_log_group(
        logs=logs, log_group_name=log_group, kms_key_arn=kms_key_arn,
        retention_days=retention_days, on_cleanup_state=on_cleanup_state,
    )
    partition = resource_arn.split(":", 2)[1]
    log_group_arn = f"arn:{partition}:logs:{region}:{account_id}:log-group:{log_group}"

    logs_source = logs.put_delivery_source(
        name=_delivery_name(resource_id, "logs-source"), logType="APPLICATION_LOGS", resourceArn=resource_arn
    )["deliverySource"]["name"]
    traces_source = logs.put_delivery_source(
        name=_delivery_name(resource_id, "traces-source"), logType="TRACES", resourceArn=resource_arn
    )["deliverySource"]["name"]
    logs_destination = logs.put_delivery_destination(
        name=_delivery_name(resource_id, "logs-destination"),
        deliveryDestinationType="CWL",
        deliveryDestinationConfiguration={"destinationResourceArn": log_group_arn},
    )["deliveryDestination"]["arn"]
    traces_destination = logs.put_delivery_destination(
        name=_delivery_name(resource_id, "traces-destination"), deliveryDestinationType="XRAY"
    )["deliveryDestination"]["arn"]

    def _deliver(source: str, destination: str) -> str:
        try:
            return str(logs.create_delivery(
                deliverySourceName=source, deliveryDestinationArn=destination
            )["delivery"]["id"])
        except logs.exceptions.ConflictException:
            next_token = None
            while True:
                page = logs.describe_deliveries(**({"nextToken": next_token} if next_token else {}))
                for delivery in page.get("deliveries", []):
                    if (
                        delivery.get("deliverySourceName") == source
                        and delivery.get("deliveryDestinationArn") == destination
                    ):
                        return str(delivery["id"])
                next_token = page.get("nextToken")
                if not next_token:
                    break
            raise

    return {
        "log_group": log_group,
        "log_group_protection": protection,
        "logs_delivery_id": _deliver(logs_source, logs_destination),
        "traces_delivery_id": _deliver(traces_source, traces_destination),
    }


def _ensure_runtime_log_group(
    *,
    region: str,
    runtime_arn: str,
    kms_key_arn: str,
    retention_days: int | None,
    on_cleanup_state: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Create or repair the Runtime log group before it receives a smoke turn.

    AgentCore emits Runtime payloads to this group. A deployment receipt is
    useful only when the payload-bearing destination has a customer key and
    bounded retention, so this check happens before Runtime invocation.
    """
    _validate_log_kms_key_arn(kms_key_arn)
    logs = boto3.client("logs", region_name=region, config=AWS_CONFIG)
    protection = _ensure_protected_log_group(
        logs=logs,
        log_group_name=_runtime_log_group_name(runtime_arn),
        kms_key_arn=kms_key_arn,
        retention_days=retention_days,
        on_cleanup_state=on_cleanup_state,
    )

    def checkpoint_delivery(delivery: dict[str, Any]) -> None:
        if on_cleanup_state is not None:
            on_cleanup_state({**protection, "delivery": delivery})

    protection["delivery"] = ensure_runtime_log_delivery(
        logs, runtime_arn, on_checkpoint=checkpoint_delivery,
    )
    return protection


def _ensure_trace_log_groups(
    *,
    region: str,
    kms_key_arn: str,
    retention_days: int | None,
    on_cleanup_state: Callable[[dict[str, Any]], None] | None = None,
    allow_existing_changes: bool = False,
    activate_transaction_search: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Preflight shared state, activate service-owned spans, then protect it.

    AWS reserves aws/spans: only Transaction Search can create it. Protect the
    ordinary destination first and the service-created group before deploying
    workshop runtimes. Never claim deletion ownership of the reserved group.
    """
    _validate_log_kms_key_arn(kms_key_arn)
    logs = boto3.client("logs", region_name=region, config=AWS_CONFIG)
    # Inspect both account-wide destinations before creating or changing either
    # one. A refusal on the second group must not partially modify the first.
    existing = [
        group
        for name in _TRACE_LOG_GROUP_NAMES
        if (group := _find_runtime_log_group(logs, name)) is not None
    ]
    # A shared group another owner already protects (a KMS key and bounded
    # retention) is kept exactly as found: the workshop verifies it against its
    # own key and never re-keys account-wide history. Only an unprotected group
    # needs authorization to change. A fresh account has neither group, so the
    # workshop creates and protects both with its own key.
    kept = {} if allow_existing_changes else {
        group["logGroupName"]: (group["kmsKeyId"], group["retentionInDays"])
        for group in existing
        if _already_protected(group)
    }
    _require_existing_log_group_change_authorization(
        [group for group in existing if group["logGroupName"] not in kept],
        kms_key_arn=kms_key_arn,
        retention_days=retention_days,
        allow_existing_changes=allow_existing_changes,
    )
    spans_existed = any(group["logGroupName"] == "aws/spans" for group in existing)
    if not spans_existed and activate_transaction_search is None:
        raise RuntimeError("Missing aws/spans requires Transaction Search activation")
    application_key, application_days = kept.get(
        "/aws/application-signals/data", (kms_key_arn, retention_days))
    application_group = _ensure_protected_log_group(
        logs=logs,
        log_group_name="/aws/application-signals/data",
        kms_key_arn=application_key,
        retention_days=application_days,
        on_cleanup_state=on_cleanup_state,
        allow_existing_changes=allow_existing_changes,
    )
    if activate_transaction_search is not None:
        activate_transaction_search()
    deadline = time.monotonic() + 120
    while _find_runtime_log_group(logs, "aws/spans") is None:
        if time.monotonic() >= deadline:
            raise RuntimeError("Transaction Search did not create aws/spans within 120 seconds")
        time.sleep(5)
    spans_key, spans_days = kept.get("aws/spans", (kms_key_arn, retention_days))
    spans_group = _ensure_protected_log_group(
        logs=logs,
        log_group_name="aws/spans",
        kms_key_arn=spans_key,
        retention_days=spans_days,
        on_cleanup_state=on_cleanup_state,
        # An absent reserved group is created by the activation above. Capture
        # its service defaults for restoration, while preserving shared history.
        allow_existing_changes=allow_existing_changes or not spans_existed,
    )
    groups = [spans_group, application_group]
    for group in groups:
        group["kept_existing_protection"] = group["name"] in kept
    return {
        "groups": groups,
        "kms_key_arn": kms_key_arn,
        "retention_days": retention_days,
    }


def _default_indexing_rule(xray: Any) -> dict[str, Any]:
    """Read the restorable Default rule; never invent an implicit prior value."""
    token: str | None = None
    while True:
        response = xray.get_indexing_rules(**({"NextToken": token} if token else {}))
        for rule in response.get("IndexingRules", []):
            if rule.get("Name") != "Default":
                continue
            sampling = rule.get("Rule", {}).get("Probabilistic", {})
            desired = sampling.get("DesiredSamplingPercentage")
            if (
                type(desired) not in {int, float}
                or not math.isfinite(desired)
                or not 0 <= desired <= 100
            ):
                raise RuntimeError("X-Ray Default indexing rule has no valid prior sampling percentage")
            observed: dict[str, Any] = {
                "name": "Default", "desired_sampling_percentage": desired,
            }
            if "ActualSamplingPercentage" in sampling:
                observed["actual_sampling_percentage"] = sampling["ActualSamplingPercentage"]
            if rule.get("ModifiedAt") is not None:
                observed["modified_at"] = str(rule["ModifiedAt"])
            return observed
        token = response.get("NextToken")
        if not token:
            raise RuntimeError(
                "X-Ray did not return the Default indexing rule. Cannot change "
                "account sampling without a captured prior value for cleanup."
            )


def _configure_transaction_search(
    *,
    region: str,
    account_id: str,
    partition: str,
    on_cleanup_state: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Install the scoped X-Ray delivery policy and require an active destination."""
    logs = boto3.client("logs", region_name=region, config=AWS_CONFIG)
    xray = boto3.client("xray", region_name=region, config=AWS_CONFIG)
    previous_policy: dict[str, Any] | None = None
    next_token: str | None = None
    while True:
        request = {"nextToken": next_token} if next_token else {}
        response = logs.describe_resource_policies(**request)
        previous_policy = next(
            (
                item
                for item in response.get("resourcePolicies", [])
                if item.get("policyName") == TRANSACTION_SEARCH_POLICY
            ),
            None,
        )
        if previous_policy is not None:
            break
        next_token = response.get("nextToken")
        if not next_token:
            break

    destination = xray.get_trace_segment_destination()
    previous_destination = str(destination.get("Destination") or "")
    if previous_destination not in {"XRay", "CloudWatchLogs"}:
        raise RuntimeError(
            "Transaction Search returned an unsupported prior trace destination"
        )
    previous_indexing_rule = _default_indexing_rule(xray)
    cleanup = {
        "destination_changed": previous_destination != "CloudWatchLogs",
        "previous_destination": previous_destination,
        "resource_policy_created": previous_policy is None,
        "previous_resource_policy_document": (
            previous_policy.get("policyDocument") if previous_policy else None
        ),
        "previous_indexing_rule": previous_indexing_rule,
        "indexing_rule_changed": previous_indexing_rule["desired_sampling_percentage"] != 100,
        "indexing_rule_update_started": False,
    }
    policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "TransactionSearchXRayAccess",
                "Effect": "Allow",
                "Principal": {"Service": "xray.amazonaws.com"},
                "Action": "logs:PutLogEvents",
                "Resource": [
                    (
                        f"arn:{partition}:logs:{region}:{account_id}:"
                        "log-group:aws/spans:*"
                    ),
                    (
                        f"arn:{partition}:logs:{region}:{account_id}:"
                        "log-group:/aws/application-signals/data:*"
                    ),
                ],
                "Condition": {
                    "StringEquals": {"aws:SourceAccount": account_id},
                    "ArnLike": {
                        "aws:SourceArn": (
                            f"arn:{partition}:xray:{region}:{account_id}:*"
                        )
                    },
                },
            }
        ],
    }
    policy_document = json.dumps(policy, separators=(",", ":"))
    configuring_receipt = {
        "destination": "CloudWatchLogs",
        "status": "CONFIGURING",
        "resource_policy": TRANSACTION_SEARCH_POLICY,
        "resource_policy_document": policy_document,
        "span_log_group": "aws/spans",
        "indexing_rule": {"name": "Default", "desired_sampling_percentage": 100},
        "cleanup": cleanup,
    }
    if on_cleanup_state is not None:
        on_cleanup_state(configuring_receipt)

    logs.put_resource_policy(
        policyName=TRANSACTION_SEARCH_POLICY,
        policyDocument=policy_document,
    )

    if previous_destination != "CloudWatchLogs":
        xray.update_trace_segment_destination(Destination="CloudWatchLogs")

    started = time.monotonic()
    deadline = started + TRANSACTION_SEARCH_ACTIVATION_TIMEOUT_SECONDS
    next_progress = started
    last_observed: tuple[str, str] | None = None
    while True:
        destination = xray.get_trace_segment_destination()
        observed = (
            str(destination.get("Destination") or "UNKNOWN"),
            str(destination.get("Status") or "UNKNOWN"),
        )
        now = time.monotonic()
        elapsed = int(now - started)
        if observed == ("CloudWatchLogs", "ACTIVE"):
            if cleanup["indexing_rule_changed"]:
                # The private checkpoint precedes the write so a lost update
                # response still leaves a guarded restoration path.
                cleanup["indexing_rule_update_started"] = True
                if on_cleanup_state is not None:
                    on_cleanup_state(configuring_receipt)
                xray.update_indexing_rule(
                    Name="Default",
                    Rule={"Probabilistic": {"DesiredSamplingPercentage": 100}},
                )
            indexing_rule = _default_indexing_rule(xray)
            if indexing_rule["desired_sampling_percentage"] != 100:
                raise RuntimeError("X-Ray Default indexing rule did not retain 100 percent sampling")
            # Actual sampling is retained separately when AWS reports it. A
            # requested percentage alone does not prove live trace delivery.
            configuring_receipt["indexing_rule"] = indexing_rule
            if on_cleanup_state is not None:
                on_cleanup_state(configuring_receipt)
            print(
                f"Transaction Search ACTIVE after {elapsed}s "
                "(destination=CloudWatchLogs)",
                flush=True,
            )
            return {
                **configuring_receipt,
                "status": "ACTIVE",
            }
        if observed != last_observed or now >= next_progress or now >= deadline:
            waiting_receipt = {
                **configuring_receipt,
                "status": (
                    "PENDING"
                    if observed == ("CloudWatchLogs", "PENDING")
                    else "CONFIGURING"
                ),
                "observed_destination": observed[0],
                "observed_status": observed[1],
                "elapsed_seconds": elapsed,
                "timeout_seconds": TRANSACTION_SEARCH_ACTIVATION_TIMEOUT_SECONDS,
            }
            if on_cleanup_state is not None:
                on_cleanup_state(waiting_receipt)
            print(
                f"Waiting for Transaction Search: destination={observed[0]}, "
                f"status={observed[1]}, elapsed={elapsed}s, "
                f"timeout={TRANSACTION_SEARCH_ACTIVATION_TIMEOUT_SECONDS}s",
                flush=True,
            )
            last_observed = observed
            next_progress = now + TRANSACTION_SEARCH_PROGRESS_SECONDS
        if now >= deadline:
            message = (
                "Transaction Search trace destination did not become "
                f"CloudWatchLogs/ACTIVE within "
                f"{TRANSACTION_SEARCH_ACTIVATION_TIMEOUT_SECONDS}s; "
                f"last observed destination={observed[0]}, status={observed[1]}"
            )
            print(message, file=sys.stderr, flush=True)
            raise RuntimeError(message)
        time.sleep(min(TRANSACTION_SEARCH_POLL_SECONDS, deadline - now))


def _ensure_store_tools_login(region: str, required: dict[str, str], db_name: str) -> None:
    """Give the store tools' login its password and prove its secret signs in as it.

    Runs before every Lambda deploy, so a Lambda never ships with a secret that cannot sign in.
    """
    deploy_path = str(Path(__file__).resolve().parent / "deploy")
    if deploy_path not in sys.path:
        sys.path.insert(0, deploy_path)
    import store_tools_login

    store_tools_login.ensure_login(
        secrets=boto3.client("secretsmanager", region_name=region, config=AWS_CONFIG),
        rds_data=boto3.client("rds-data", region_name=region, config=AWS_CONFIG),
        cluster_arn=required["db_cluster_arn"],
        master_secret_arn=required["db_secret_arn"],
        login_secret_arn=required["store_tools_secret_arn"],
        database=db_name,
    )
    print(f"Store tools sign in to Aurora as {store_tools_login.LOGIN}")
    # This idempotent block also upgrades existing events without resetting data.
    schema = (SCRIPTS_DIR / "migrations" / "001_schema.sql").read_text()
    block = schema.split("-- === OPERATOR DATABASE ROLE: START ===", 1)[1].split(
        "-- === OPERATOR DATABASE ROLE: END ===", 1)[0].strip()
    data = boto3.client("rds-data", region_name=region, config=AWS_CONFIG)
    data.execute_statement(resourceArn=required["db_cluster_arn"],
                           secretArn=required["db_secret_arn"], database=db_name, sql=block)
    store_tools_login.ensure_login(
        secrets=boto3.client("secretsmanager", region_name=region, config=AWS_CONFIG),
        rds_data=data, cluster_arn=required["db_cluster_arn"],
        master_secret_arn=required["db_secret_arn"],
        login_secret_arn=required["operator_tools_secret_arn"], database=db_name,
        login="pellier_operator_tools",
    )
    print("Staff tools sign in to Aurora as pellier_operator_tools")


def _ensure_data_api_enabled(region: str, db_cluster_arn: str) -> None:
    rds = boto3.client("rds", region_name=region, config=AWS_CONFIG)
    cluster_id = db_cluster_arn.rsplit(":", 1)[-1]

    def enabled() -> bool:
        response = rds.describe_db_clusters(DBClusterIdentifier=cluster_id)
        return bool(response["DBClusters"][0].get("HttpEndpointEnabled"))

    if enabled():
        return

    print(f"Enabling Aurora Data API on {cluster_id}...")
    rds.enable_http_endpoint(ResourceArn=db_cluster_arn)
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        time.sleep(5)
        if enabled():
            time.sleep(10)
            return
    raise RuntimeError(f"Aurora Data API did not become ready on {cluster_id}")


def _compute_secret_hash(username: str, client_id: str, client_secret: str) -> str:
    digest = hmac.new(
        client_secret.encode("utf-8"),
        msg=f"{username}{client_id}".encode("utf-8"),
        digestmod=hashlib.sha256,
    ).digest()
    return base64.b64encode(digest).decode("utf-8")


def _cognito_access_token(
    *,
    region: str,
    user_pool_id: str,
    client_id: str,
    credentials_secret_arn: str,
    client_secret_arn: str | None,
    expect_customer_claim: bool = False,
    requested_user: str = "",
    expect_staff_scope: bool = False,
    claim_attempts: int = 12,
    claim_wait_seconds: float = 10.0,
) -> tuple[str, str]:
    """Sign the seeded shopper in and return an access token with their username.

    ``expect_customer_claim`` requires the token to carry ``custom:customer_id``.
    The pre-token trigger that stamps it is attached to the user pool moments
    before the first proof token is minted, and Cognito applies a trigger
    attachment with a short lag: on 2026-11-02 a token minted four seconds
    after the attachment carried no claim, the Runtime refused it as
    ``customer_identity_unmapped``, and the event failed its gate while every
    later sign-in carried the claim. Mint again, bounded, until it does.
    """
    secrets = boto3.client("secretsmanager", region_name=region, config=AWS_CONFIG)
    cognito = boto3.client("cognito-idp", region_name=region, config=AWS_CONFIG)
    credentials_raw = secrets.get_secret_value(
        SecretId=credentials_secret_arn
    ).get("SecretString", "")
    credentials = json.loads(credentials_raw) if credentials_raw else {}
    users = credentials.get("users", [])
    if not users:
        raise RuntimeError("Cognito test credentials secret has no users")

    from gateway_client import select_credential
    user = select_credential(users, requested_user)
    username = str(user.get("username", ""))
    password = str(user.get("password", ""))
    if not username or not password:
        raise RuntimeError("Cognito test credentials are missing username/password")

    auth_parameters = {"USERNAME": username, "PASSWORD": password}
    if client_secret_arn:
        client_secret_raw = secrets.get_secret_value(
            SecretId=client_secret_arn
        ).get("SecretString", "")
        client_secret_payload = json.loads(client_secret_raw) if client_secret_raw else {}
        client_secret = str(client_secret_payload.get("client_secret", ""))
        if client_secret:
            auth_parameters["SECRET_HASH"] = _compute_secret_hash(
                username, client_id, client_secret
            )

    access_token = None
    for attempt in range(1, max(1, claim_attempts) + 1):
        response = cognito.admin_initiate_auth(
            UserPoolId=user_pool_id,
            ClientId=client_id,
            AuthFlow="ADMIN_USER_PASSWORD_AUTH",
            AuthParameters=auth_parameters,
        )
        access_token = response.get("AuthenticationResult", {}).get("AccessToken")
        if not access_token:
            raise RuntimeError("Cognito did not return an access token")
        if not expect_customer_claim and not expect_staff_scope:
            break
        claim_name = "custom:staff_scope" if expect_staff_scope else "custom:customer_id"
        claim = str(_unverified_token_claims(str(access_token)).get(claim_name) or "")
        claim_matches = claim == "returns" if expect_staff_scope else bool(claim.strip())
        if claim_matches:
            break
        if attempt < claim_attempts:
            print(
                f"The access token carries no {claim_name} yet (the pre-token "
                f"trigger attachment is still taking effect); minting again in "
                f"{claim_wait_seconds:g}s ({attempt}/{claim_attempts})",
                flush=True,
            )
            time.sleep(claim_wait_seconds)
    else:
        raise RuntimeError(
            f"The access token carried no {claim_name} after {claim_attempts} "
            "sign-ins: the pre-token claim trigger is attached but not stamping tokens, "
            "so this caller cannot reach the Runtime"
        )
    verified_user = cognito.get_user(AccessToken=str(access_token))
    verified_username = str(verified_user.get("Username", "")).strip()
    if not verified_username:
        raise RuntimeError("Cognito GetUser did not return a username")
    if verified_username.casefold() != username.casefold():
        raise RuntimeError(
            "Cognito authenticated username did not match the seeded user"
        )
    if verified_username != verified_username.casefold():
        raise RuntimeError(
            "Cognito username is not lowercase; identity-bound workshop policy "
            "would not match lowercase customer_id arguments"
        )
    return str(access_token), verified_username


def _scaffold_cli_project(
    *,
    repo: Path,
    env: dict[str, str],
    identity: DeploymentIdentity | None = None,
) -> Path:
    identity = identity or deployment_identity()
    root = project_root(repo, identity.suffix)
    config_path = root / "agentcore" / "agentcore.json"
    output_dir = root.parent
    output_dir.mkdir(parents=True, exist_ok=True)

    legacy_root = repo / "pellier" / "backend" / ".agentcore-project"
    if legacy_root.exists():
        shutil.rmtree(legacy_root, ignore_errors=True)

    if not config_path.is_file():
        if root.exists():
            shutil.rmtree(root, ignore_errors=True)
        _run(
            [
                "npx",
                "-y",
                AGENTCORE_CLI,
                "create",
                "--project-name",
                identity.project_name,
                "--no-agent",
                "--skip-git",
                "--skip-python-setup",
                "--skip-install",
                "--output-dir",
                str(output_dir),
                "--json",
            ],
            cwd=output_dir,
            env=env,
        )
    _install_locked_cdk_tree(root, env)
    return root


def _install_locked_cdk_tree(root: Path, env: dict[str, str]) -> None:
    """Install the CDK project's dependencies exactly as the pinned CLI's lockfile names them.

    `npm ci` writes node_modules/.package-lock.json only when it finishes, so an
    interrupted install, which leaves a partial node_modules, runs again next time.
    """
    cdk_dir = root / "agentcore" / "cdk"
    if (cdk_dir / "node_modules" / ".package-lock.json").is_file():
        return
    if not (cdk_dir / "package.json").is_file():
        raise RuntimeError(f"{AGENTCORE_CLI} create left no CDK project at {cdk_dir}")
    shutil.copyfile(AGENTCORE_CDK_LOCKFILE, cdk_dir / "package-lock.json")
    _run(["npm", "ci", "--no-audit", "--no-fund"], cwd=cdk_dir, env=env)


def _agentcore(
    root: Path,
    *args: str,
    env: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    # Pellier stores the Runtime ARN in this application variable. The pinned
    # CLI instead reads it as an endpoint alias, including when deriving the
    # CloudWatch log-group name. Keep the CLI's DEFAULT alias in its child
    # process without replacing the application's ARN.
    cli_env = {**env, "AGENTCORE_RUNTIME_ENDPOINT": "DEFAULT"}
    if args and args[0] == "deploy":
        cli_env = runtime_build_environment(root, cli_env)
    # Printed as a participant would type it: on the workshop box, `agentcore` is the
    # shell function that runs this pinned CLI from the project folder.
    print(_echoed(args), flush=True)
    command = ["npx", "-y", AGENTCORE_CLI, *args]
    try:
        return _run(command, cwd=root, env=cli_env)
    except RuntimeError as exc:
        if not args or args[0] != "deploy" or _SYNTH_FAILED not in str(exc):
            raise
    # A deploy that failed in synthesis deployed nothing, so one retry is safe.
    found = _synth_error(root, cli_env)
    print(found, flush=True)
    _record_synth_retry(root, " ".join(_redacted(args)), found)
    print(_echoed(args, "    # again: the synth deployed nothing"), flush=True)
    return _run(command, cwd=root, env=cli_env)


# How the pinned CLI reports a CDK app that exited during synthesis. It drops the app's own
# error output; a test event hit one such failure that did not repeat (2026-11-08).
_SYNTH_FAILED = "CDK synth failed"
# Beside every deployment's project folder, so health-gate.sh finds it without the suffix.
SYNTH_RETRIES = "synth-retries.log"


def _synth_error(root: Path, env: dict[str, str]) -> str:
    """Run the CDK app once here and describe the end of its error output, which the CLI drops.

    Diagnostic only: it never raises, and its output directory is thrown away.
    """
    cdk = root / "agentcore" / "cdk"
    with tempfile.TemporaryDirectory(prefix="pellier-synth-") as out:
        try:
            done = subprocess.run(["node", "dist/bin/cdk.js"], cwd=str(cdk),
                                  env={**env, "CDK_OUTDIR": out}, capture_output=True,
                                  text=True, timeout=300, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return f"The CDK synth failed; running it again here failed too ({exc})."
    if done.returncode == 0:
        return "The CDK synth failed, and passed when run again here; deploying again."
    tail = "\n".join(f"    {line}" for line in done.stderr.strip().splitlines()[-20:])
    return f"The CDK synth failed. The CDK app's own error (exit {done.returncode}):\n{tail}"


def _record_synth_retry(root: Path, command: str, found: str) -> None:
    """Keep each retry where the health gate reports it, since a passing retry is otherwise
    silent. One unindented line per retry, then what the app printed, indented."""
    at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    first, _, rest = found.partition("\n")
    try:
        with (root.parent / SYNTH_RETRIES).open("a", encoding="utf-8") as record:
            record.write(f"{at} agentcore {command}: {first}\n" + (f"{rest}\n" if rest else ""))
    except OSError as exc:
        print(f"Could not keep this retry in {root.parent / SYNTH_RETRIES} ({exc}).", flush=True)


# The declaration last deployed, kept beside the CLI project (never inside agentcore/, which
# the CLI reads) while an update runs. The update overwrites agentcore.json before its deploys
# finish, and a kill runs no cleanup, so a retry reads the deployed declaration from here.
LAST_DEPLOYED = ".pellier-last-deployed.json"


def _declared_policies(declaration: dict[str, Any], engine_name: str) -> set[str]:
    engine = next((item for item in declaration.get("policyEngines") or []
                   if item.get("name") == engine_name), {})
    return {policy["name"] for policy in engine.get("policies") or []}


def _last_deployed(root: Path, active: set[str], engine_name: str) -> dict[str, Any]:
    """The declaration the live project was last deployed from.

    agentcore.json when it declares every active policy: the last run's deploys landed, even
    one whose CLI was killed while CloudFormation finished. Otherwise the record a killed run
    kept of the declaration it started from, when there is one.
    """
    current = json.loads((root / "agentcore" / "agentcore.json").read_text())
    kept = root / LAST_DEPLOYED
    if active <= _declared_policies(current, engine_name) or not kept.is_file():
        return current
    return json.loads(kept.read_text())


def _keep_last_deployed(root: Path, declaration: dict[str, Any]) -> None:
    """Write the kept record whole or not at all: a kill mid-write leaves the old one."""
    staging = root / (LAST_DEPLOYED + ".tmp")
    staging.write_text(json.dumps(declaration, indent=2) + "\n")
    os.replace(staging, root / LAST_DEPLOYED)


def _deploy_cli_project(
    *,
    repo: Path,
    account_id: str,
    region: str,
    cognito_pool: str,
    cognito_client: str,
    lambda_arns: dict[str, str],
    model_id: str,
    workshop_id: str,
    env: dict[str, str],
    opus_model_id: str | None = None,
    sonnet_model_id: str | None = None,
    identity: DeploymentIdentity | None = None,
    after_first_deploy: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Deploy resources, then bind Cedar policies and telemetry to their IDs.

    ``after_first_deploy`` receives the state the first deploy wrote, once Runtime,
    Memory, Gateway and the policy engine exist, so work that needs only those can
    start while the policy deploys run.
    """
    identity = identity or deployment_identity()
    root = _scaffold_cli_project(repo=repo, env=env, identity=identity)
    common = {
        "repo": repo,
        "account_id": account_id,
        "region": region,
        "cognito_pool": cognito_pool,
        "cognito_client": cognito_client,
        "lambda_arns": lambda_arns,
        "model_id": model_id,
        "opus_model_id": opus_model_id or model_id,
        "sonnet_model_id": sonnet_model_id or model_id,
        "workshop_id": workshop_id,
        "identity": identity,
    }

    # This run redeploys the whole project, so a record a killed reset left no longer
    # describes it; kept through a failure here, a later reset would trust it.
    (root / LAST_DEPLOYED).unlink(missing_ok=True)
    render_project(**common, include_policies=False)
    _agentcore(root, "validate", env=env)
    _agentcore(root, "deploy", "--yes", "--json", env=env)

    state = _read_deployed_state(root)
    gateway_state = _require_gateway_state(state, identity.gateway_name)
    _require_state_resource(state, "policyEngines", identity.policy_engine_name)
    runtime_arns = {name: str(_require_state_resource(state, "runtimes", name)["runtimeArn"])
                    for name in (identity.runtime_name, identity.operator_runtime_name)}
    if after_first_deploy is not None:
        after_first_deploy(state)

    # The first deploy supplies physical Gateway and Runtime IDs. Bind Cedar
    # policies and the Runtime exporter to those IDs in the second render.
    render_project(
        **common,
        include_policies=True,
        gateway_arn=str(gateway_state["gatewayArn"]),
        runtime_arns=runtime_arns,
    )
    # The baseline lands before Lab 4's starter forbid. A permit validated
    # beside a forbid that blocks every credit could read as ineffective, so the
    # starter is added in a deploy of its own once the baseline is active.
    config_path = root / "agentcore" / "agentcore.json"
    desired = json.loads(config_path.read_text())
    baseline_first = json.loads(json.dumps(desired))
    for engine in baseline_first["policyEngines"]:
        engine["policies"] = [
            policy for policy in engine["policies"] if policy["name"] != CREDIT_LIMIT_POLICY
        ]
    try:
        config_path.write_text(json.dumps(baseline_first, indent=2) + "\n")
        _agentcore(root, "validate", env=env)
        _agentcore(root, "deploy", "--yes", "--json", env=env)
    finally:
        config_path.write_text(json.dumps(desired, indent=2) + "\n")
    print("Adding Lab 4's original Cedar rule (it forbids every credit until Lab 4)", flush=True)
    _agentcore(root, "validate", env=env)
    _agentcore(root, "deploy", "--yes", "--json", env=env)
    return root, _read_deployed_state(root)


def _read_deployed_state(root: Path) -> dict[str, Any]:
    path = root / "agentcore" / ".cli" / "deployed-state.json"
    if not path.is_file():
        raise RuntimeError(f"AgentCore CLI deployed state not found: {path}")
    try:
        state = json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"AgentCore CLI deployed state is invalid JSON: {path}") from exc
    if not isinstance(state.get("targets"), dict):
        raise RuntimeError("AgentCore CLI deployed state has no targets map")
    return state


def _state_resources(state: dict[str, Any]) -> dict[str, Any]:
    target = state.get("targets", {}).get("default")
    if not isinstance(target, dict):
        target = next(iter(state.get("targets", {}).values()), {})
    resources = target.get("resources", {}) if isinstance(target, dict) else {}
    if not isinstance(resources, dict):
        raise RuntimeError("AgentCore CLI deployed state has no resources")
    return resources


def _require_state_resource(
    state: dict[str, Any],
    category: str,
    name: str,
) -> dict[str, Any]:
    value = _state_resources(state).get(category, {}).get(name)
    if not isinstance(value, dict):
        raise RuntimeError(
            f"AgentCore CLI deployed state is missing {category}.{name}"
        )
    return value


def _require_gateway_state(
    state: dict[str, Any],
    name: str,
) -> dict[str, Any]:
    mcp = _state_resources(state).get("mcp", {})
    value = mcp.get("gateways", {}).get(name) if isinstance(mcp, dict) else None
    if not isinstance(value, dict):
        raise RuntimeError(
            f"AgentCore CLI deployed state is missing mcp.gateways.{name}"
        )
    return value


def _deploy_lambdas(
    *,
    repo: Path,
    deploy_dir: Path,
    region: str,
    db_region: str,
    db_cluster_arn: str,
    store_tools_secret_arn: str,
    operator_tools_secret_arn: str,
    db_name: str,
    identity: DeploymentIdentity | None = None,
) -> dict[str, str]:
    """Deploy the store tools' Lambda, which reaches Aurora with its own login's secret."""
    lambda_client = boto3.client("lambda", region_name=region, config=AWS_CONFIG)
    arns: dict[str, str] = {}
    for surface, config in _deployment_targets(identity or deployment_identity()).items():
        _run(
            [
                sys.executable,
                str(deploy_dir / "deploy_lambda.py"),
                "--region",
                region,
                "--server-name",
                config["server_name"],
                "--db-cluster-arn",
                db_cluster_arn,
                "--db-region",
                db_region,
                "--secret-arn",
                operator_tools_secret_arn if surface == "operator" else store_tools_secret_arn,
                "--database",
                db_name,
                "--mcp-server-path",
                str(repo / config["entrypoint"]),
                "--handler",
                config["handler"],
            ],
            cwd=repo,
        )
        function_name = f"{config['server_name']}-function"
        response = lambda_client.get_function(FunctionName=function_name)
        arns[surface] = response["Configuration"]["FunctionArn"]
    return arns


def _lab4_rule_gate(repo: Path) -> str:
    """Refuse to deploy a Lab 4 rule the local Cedar check contradicts or could not check.

    Lab 4's policy deploys with ``IGNORE_ALL_FINDINGS`` (the starter's
    forbid-all is overly restrictive on purpose), so AWS's semantic analysis
    does not assess the participant's rule. ``scripts/lab4_check.py --task 4A``
    evaluates it with real Cedar beside the rendered baseline in about a
    second; a rule it marks FAILED would cost a redeploy and could deny
    every shopper tool, so it is refused here, before any AWS change. NOT YET PASSED
    (the starter, a reset) and PASSED deploy. COULD NOT CHECK, a check that could
    not run (``cedarpy`` missing, say), deploys the byte-identical starter with
    a warning, so bootstrap and Lab 3 are unaffected, and refuses an edited
    rule, which nothing else would assess before it reached the Gateway.

    Returns:
        The check's state.

    Raises:
        RuntimeError: the check marks the rule FAILED, or could not
            check a rule that differs from the starter.
    """
    scripts = Path(__file__).resolve().parent
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    rule = starter = None
    try:
        rule = (repo / CREDIT_LIMIT_SOURCE).read_text(encoding="utf-8")
        starter = (repo / CREDIT_LIMIT_STARTER).read_text(encoding="utf-8")
        import lab4_policy

        finding = lab4_policy.local_check(rule, starter).finding
    except Exception as exc:  # noqa: BLE001 - an unrun check refuses an edit, never passes it
        reason = f"{type(exc).__name__}: {str(exc)[:160]}"
        _refuse_an_unchecked_edit(rule, starter, reason)
        print(_human(f"Lab 4's rule was not checked before this deploy: {reason}", "WARNING: "),
              file=sys.stderr)
        return "COULD NOT CHECK"
    if finding.state == "FAILED":
        print(lab4_policy.check.render(finding), file=sys.stderr)
        raise RuntimeError(
            f"Lab 4's rule in {CREDIT_LIMIT_SOURCE} fails the Cedar check, so it was not "
            "deployed. Run uv run scripts/lab4_check.py --task 4A to read the decisions, "
            "apply the provided rule (uv run scripts/lab_run.py solution --lab 4 --task 4A), "
            "then deploy again."
        )
    if finding.state == "COULD NOT CHECK":
        _refuse_an_unchecked_edit(rule, starter, finding.observed)
        print(_human(f"Lab 4's Cedar check could not decide: {finding.observed}", "WARNING: "),
              file=sys.stderr)
    return finding.state


def _refuse_an_unchecked_edit(rule: str | None, starter: str | None, reason: str) -> None:
    """Raise when the Cedar check could not run on a rule other than the starter.

    A rule that could not be read is left to the deploy itself, which reads
    the same file and fails with its own error.
    """
    if rule is None or rule == starter:
        return
    raise RuntimeError(
        f"Lab 4's rule in {CREDIT_LIMIT_SOURCE} does not match the original rule, and the Cedar "
        f"check could not run ({reason}), so it was not deployed. Run python3 "
        "scripts/lab4_check.py --task 4A to see why, then deploy again."
    )


def _verify_local_schema() -> dict[str, Any]:
    """Assert the canonical schema is internally consistent, not a fixed count.

    The count was hardcoded once and silently became wrong the moment a tool
    was published, so a full provision run would have failed its own
    precondition against a correct schema. What
    actually matters is that every published name is unique and that each one
    resolves to exactly one target, which is what Cedar action ids depend on.
    """
    names: list[str] = []
    target_for: dict[str, str] = {}
    for surface, config in {**TOOL_SCHEMAS, "operator": OPERATOR_SCHEMA}.items():
        for tool in (OPERATOR_SCHEMA["tools"] if surface == "operator"
                     else schema_for(surface, workshop=True)):
            names.append(tool["name"])
            target_for.setdefault(tool["name"], config["target_name"])

    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise RuntimeError(
            "Canonical Gateway schema publishes duplicate tool names, so a Cedar "
            f"action id would be ambiguous: {duplicates}"
        )
    if not names:
        raise RuntimeError("Canonical Gateway schema publishes no tools")

    return {
        "count": len(names),
        "canonical_names": sorted(names),
        "target_for": target_for,
    }


def _verify_gateway_control_plane(
    *,
    region: str,
    gateway_id: str,
) -> dict[str, Any]:
    control = boto3.client(
        "bedrock-agentcore-control",
        region_name=region,
        config=AWS_CONFIG,
    )
    expected = {schema["target_name"] for schema in TOOL_SCHEMAS.values()} | {OPERATOR_SCHEMA["target_name"]}
    observed: set[str] = set()
    paginator = control.get_paginator("list_gateway_targets")
    for page in paginator.paginate(gatewayIdentifier=gateway_id):
        observed.update(
            str(item["name"])
            for item in page.get("items", [])
            if item.get("name")
        )
    if observed != expected:
        raise RuntimeError(
            "Gateway target mismatch: "
            f"expected {sorted(expected)}, observed {sorted(observed)}"
        )
    gateway = control.get_gateway(gatewayIdentifier=gateway_id)
    policy_config = gateway.get("policyEngineConfiguration", {})
    if policy_config.get("mode") != "ENFORCE":
        raise RuntimeError("Gateway Policy mode is not ENFORCE")
    return {
        "target_count": len(observed),
        "target_names": sorted(observed),
        "status": gateway.get("status", "UNKNOWN"),
        "policy_mode": policy_config.get("mode"),
    }


def _as_utc(value: Any) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _cloudtrail_resource_type(
    event: dict[str, Any],
    *,
    expected_resources: dict[str, str],
) -> str | None:
    """Correlate an Event History entry without retaining its request payload."""
    cloudtrail_event = event.get("CloudTrailEvent")
    try:
        payload = json.loads(cloudtrail_event) if isinstance(cloudtrail_event, str) else {}
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None

    resource_data = {
        "resources": event.get("Resources", []),
        "requestParameters": payload.get("requestParameters"),
        "responseElements": payload.get("responseElements"),
    }
    searchable = json.dumps(resource_data, sort_keys=True, default=str)
    for resource_type, identifier in expected_resources.items():
        if identifier and identifier in searchable:
            return resource_type
    return None


def _verify_agentcore_control_plane_audit(
    *,
    region: str,
    deployment_started_at: datetime,
    runtime_arn: str,
    gateway_arn: str,
    memory_id: str,
    policy_engine_id: str,
) -> dict[str, str]:
    """Require a recent, correlated AgentCore management event in Event History.

    CloudTrail Event History keeps management events for 90 days without a
    separately configured trail. The receipt retains only safe proof metadata:
    never the CloudTrail user identity, source address, or request contents.
    """
    cloudtrail = boto3.client("cloudtrail", region_name=region, config=AWS_CONFIG)
    started_at = _as_utc(deployment_started_at)
    if started_at is None:
        raise RuntimeError("AgentCore deployment start time must be timezone-aware")
    search_start = started_at - timedelta(seconds=CLOUDTRAIL_AUDIT_LOOKBACK_SECONDS)
    expected_resources = {
        "runtime": runtime_arn,
        "gateway": gateway_arn,
        "memory": memory_id,
        "policy_engine": policy_engine_id,
    }
    deadline = time.monotonic() + CLOUDTRAIL_AUDIT_TIMEOUT_SECONDS

    while time.monotonic() < deadline:
        paginator = cloudtrail.get_paginator("lookup_events")
        for page in paginator.paginate(
            LookupAttributes=[
                {
                    "AttributeKey": "EventSource",
                    "AttributeValue": CLOUDTRAIL_AGENTCORE_EVENT_SOURCE,
                }
            ],
            StartTime=search_start,
            PaginationConfig={"PageSize": 50},
        ):
            for event in page.get("Events", []):
                if not isinstance(event, dict):
                    continue
                event_time = _as_utc(event.get("EventTime"))
                if event_time is None or event_time < search_start:
                    continue
                if event.get("EventSource") != CLOUDTRAIL_AGENTCORE_EVENT_SOURCE:
                    continue
                resource_type = _cloudtrail_resource_type(
                    event,
                    expected_resources=expected_resources,
                )
                if resource_type is None:
                    continue
                event_name = str(event.get("EventName", "")).strip()
                if not event_name:
                    continue
                return {
                    "source": "CloudTrail Event History",
                    "event_source": CLOUDTRAIL_AGENTCORE_EVENT_SOURCE,
                    "event_name": event_name,
                    "event_time": event_time.isoformat().replace("+00:00", "Z"),
                    "resource_type": resource_type,
                }
        time.sleep(10)

    raise RuntimeError(
        "CloudTrail Event History did not contain a recent AgentCore management "
        "event correlated to this deployment"
    )


def _unverified_token_claims(access_token: str) -> dict[str, Any]:
    """Read a token's payload without verifying it.

    The Gateway verifies this token; here it is only being asked what claims it
    carries, so the expected discovery set can be shaped like the policy that
    filters it. Nothing security-relevant is decided from this.
    """
    try:
        payload = access_token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload).decode("utf-8"))
    except Exception:  # pragma: no cover - a malformed token fails the call below
        return {}


def _discover_live_gateway_tools(
    *,
    deploy_dir: Path,
    gateway_url: str,
    access_token: str,
) -> dict[str, Any]:
    """Assert the Gateway publishes what this caller is allowed to discover.

    Gateway evaluates Cedar on MCP discovery, so the listing is per identity, not
    per deployment. Comparing it against every published tool reported a
    working staff-only boundary as a failed deploy (live, 2026-09-10): a shopper
    token cannot see `give_store_credit` and never will.

    A shopper's listing therefore carries a second assertion worth more than the
    count: the staff-only tool is absent, proved against the live Gateway rather
    than against the policy text that is supposed to cause it.
    """
    deploy_path = str(deploy_dir)
    if deploy_path not in sys.path:
        sys.path.insert(0, deploy_path)
    from test_gateway_tools import discover_gateway_tools

    tools = discover_gateway_tools(gateway_url, access_token)
    full_names = sorted(str(tool.name) for tool in tools)
    canonical_names = {name.rsplit("__", 1)[-1] for name in full_names}

    claims = _unverified_token_claims(access_token)
    has_staff_scope = bool(str(claims.get("custom:staff_scope") or "").strip())
    has_customer_claim = bool(str(claims.get("custom:customer_id") or "").strip())
    expected = set(
        discoverable_tools_for_claims(
            has_staff_scope=has_staff_scope,
            has_customer_claim=has_customer_claim,
        )
    )
    published = {
        tool["name"]
        for surface in TOOL_SCHEMAS
        for tool in schema_for(surface, workshop=True)
    }
    operator_names = {tool["name"] for tool in OPERATOR_SCHEMA["tools"]}
    published |= operator_names
    if has_staff_scope:
        expected |= operator_names
    if len(tools) != len(expected) or canonical_names != expected:
        raise RuntimeError(
            "Live Gateway discovery mismatch for a caller with "
            f"staff_scope={has_staff_scope} customer_claim={has_customer_claim}: "
            f"expected {sorted(expected)}, observed {sorted(canonical_names)} "
            f"(published tools are {sorted(published)})"
        )
    leaked = sorted(canonical_names & (STAFF_ONLY_GATEWAY_TOOLS | operator_names)) if not has_staff_scope else []
    if leaked:
        raise RuntimeError(
            f"Staff-only tools are discoverable by a non-staff token: {leaked}"
        )
    return {
        "count": len(tools),
        "canonical_names": sorted(canonical_names),
        "prefixed_names": full_names,
        "published_count": len(published),
        "caller_claims": {
            "staff_scope": has_staff_scope,
            "customer_id": has_customer_claim,
        },
        "staff_only_hidden_from_caller": sorted(
            STAFF_ONLY_GATEWAY_TOOLS - canonical_names
        ),
    }


def _seed_memory(
    *,
    repo: Path,
    memory_id: str,
    region: str,
    env: dict[str, str],
) -> dict[str, Any]:
    proc = _run(
        [
            sys.executable,
            str(repo / "scripts" / "deploy" / "seed_agentcore_memory.py"),
            "--memory-id",
            memory_id,
            "--region",
            region,
        ],
        cwd=repo,
        env=env,
        stream_stderr=True,
    )
    return json.loads(proc.stdout)


def _rendered_build_fingerprint(root: Path) -> str:
    """The build digest the renderer injected into the project's Runtime.

    Read back from the rendered project rather than recomputed, so the smoke
    compares against exactly the value the deployed container was given.
    Empty when the project carries none.
    """
    path = root / "agentcore" / "agentcore.json"
    if not path.is_file():
        return ""
    stack: list[Any] = [json.loads(path.read_text())]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            if node.get("name") == FINGERPRINT_ENV_VAR and isinstance(node.get("value"), str):
                return node["value"].strip()
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return ""


def _operator_tools_fingerprint() -> str:
    """The digest the staff tools Lambda stamps on its receipts when it runs this checkout's
    package: the one a full provision builds, and a participant deploy keeps current
    (`_ship_participant_modules`)."""
    from common.fingerprint import OPERATOR_SOURCE_PATHS, compute_fingerprint
    return compute_fingerprint(deploy_lambda.package_files(
        str(DEPLOY_DIR / "pellier_operator_tools.py"), "pellier_operator_tools.lambda_handler"
    ), source_paths=OPERATOR_SOURCE_PATHS)


def _operator_runtime_smoke(*, region: str, required: dict, client_secret_arn: str | None,
                            runtime_arn: str, expected_fingerprint: str, root: Path) -> dict:
    """Prove staff identity, Gateway access, RLS visibility and the deployed build.

    Inspection runs no model and creates no proposal. It invokes a real staff
    tool whose unfiltered order/ticket reads must return only the selected case.
    Each attempt has its own turn; the audit row is correlated to that attempt.
    An empty reply is asked again in a new turn (UNREADABLE_REPLY_TRIES), and kept for the
    health gate; any other failure stops the probe.
    """
    from services.operator_runtime_client import OperatorRuntimeEmptyReply, investigate_on_runtime
    tools_fingerprint = _operator_tools_fingerprint()
    token, _username = _cognito_access_token(
        region=region, user_pool_id=required["cognito_pool"], client_id=required["cognito_client"],
        credentials_secret_arn=required["credentials_secret"], client_secret_arn=client_secret_arn,
        requested_user="nadia", expect_staff_scope=True,
    )
    subject = _unverified_token_claims(token).get("sub")
    if not isinstance(subject, str) or not subject:
        raise RuntimeError("Staff token has no subject")
    empty_replies = 0
    attempt = 0
    # An empty reply does not count against the twelve build attempts: it says nothing about
    # which build answered, and its own bound (UNREADABLE_REPLY_TRIES) stops the probe.
    while attempt < 12:
        turn = f"turn-staff-smoke-{uuid.uuid4().hex}"
        try:
            result = investigate_on_runtime(
                customer_id="CUST-JESSICA", operator_sub=subject, access_token=token, turn_id=turn,
                emit=lambda _step: None, operation="inspect", endpoint=runtime_arn, region=region,
            )
        except OperatorRuntimeEmptyReply as exc:
            empty_replies += 1
            _record_reply_retry(root, f"staff Runtime smoke, ask {empty_replies} of "
                                      f"{UNREADABLE_REPLY_TRIES}, turn {turn}: empty reply")
            if empty_replies == UNREADABLE_REPLY_TRIES:
                raise RuntimeError(
                    f"Staff Runtime gave an empty reply on all {empty_replies} asks, each in a new turn"
                ) from exc
            if not _PARTICIPANT_VIEW["on"]:
                print(f"Staff Runtime gave an empty reply; asking again in a new turn in "
                      f"{UNREADABLE_REPLY_WAIT_SECONDS:g}s ({empty_replies + 1} of "
                      f"{UNREADABLE_REPLY_TRIES})", flush=True)
            time.sleep(UNREADABLE_REPLY_WAIT_SECONDS)
            continue
        if result["build_fingerprint"] == expected_fingerprint:
            break
        attempt += 1
        if attempt < 12:
            time.sleep(20)
    else:
        raise RuntimeError("Staff Runtime did not serve the deployed build")
    expected_case = {"database_role": "pellier_operator_tools", "visible_orders": ["CUST-JESSICA"],
                     "visible_tickets": ["CUST-JESSICA"]}
    if result.get("status") != "ready" or result.get("case_access") != expected_case:
        raise RuntimeError("Staff Runtime case/RLS proof failed")
    db = boto3.client("rds-data", region_name=os.environ.get("DB_REGION", region), config=AWS_CONFIG)
    records = db.execute_statement(
        resourceArn=required["db_cluster_arn"], secretArn=required["db_secret_arn"],
        database=os.environ.get("DB_NAME", "postgres"),
        sql="SELECT count(*) FROM pellier.tool_audit WHERE tool = 'operator_get_case' "
            "AND args->>'turn_id' = :turn AND args->>'operator_sub' = :actor "
            "AND args->>'customer_id' = 'CUST-JESSICA' AND build_fingerprint = :build "
            "AND args->>'tools_fingerprint' = :tools",
        parameters=[{"name": name, "value": {"stringValue": value}} for name, value in
                    (("turn", turn), ("actor", subject), ("build", expected_fingerprint),
                     ("tools", tools_fingerprint))],
    ).get("records", [])
    if records != [[{"longValue": 1}]]:
        raise RuntimeError("Staff Runtime proof has no unique correlated execution receipt")
    return {"mode": "inspect", "turn_id": turn, "customer_id": "CUST-JESSICA",
            "build_fingerprint": result["build_fingerprint"], "build_fingerprint_expected": expected_fingerprint,
            "build_fingerprint_match": True, "case_access": expected_case, "audit_rows": 1,
            "tools_fingerprint": tools_fingerprint, "tools_fingerprint_expected": tools_fingerprint,
            "tools_fingerprint_match": True,
            "rail": "gateway-mcp"}


# The AgentCore data plane can answer a completed invocation with an empty body. On a test event
# (25 Nov 2026) the Runtime logged "Invocation completed successfully" and the pinned CLI reported
# success with "response": "", and the stack failed; the next invoke answered. A read-only ask is
# therefore asked again, in a new session, a few times, and each such reply is kept for the
# health gate. A refusal, a CLI failure or an error from the entrypoint is never asked again.
UNREADABLE_REPLY_TRIES = 4
UNREADABLE_REPLY_WAIT_SECONDS = 10.0
# Beside every deployment's project folder, like SYNTH_RETRIES, so health-gate.sh finds it.
RUNTIME_REPLY_RETRIES = "runtime-reply-retries.log"
SMOKE_PROMPT = "Smoke test: find one linen item under 150. Do not mutate data."


class UnreadableRuntimeReply(RuntimeError):
    """The CLI reported success, but the Runtime's reply was empty or not a JSON object."""


def _decode_runtime_invoke(proc: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    """The Runtime's own JSON envelope from one CLI invoke.

    Raises UnreadableRuntimeReply when the CLI reported success but the reply cannot be read,
    and RuntimeError when the CLI itself failed. Messages give a length, never the content.
    """
    try:
        cli_payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError("AgentCore CLI invoke did not return JSON") from exc
    if cli_payload.get("success") is not True:
        raise RuntimeError("AgentCore CLI invoke did not report success")

    raw_response = cli_payload.get("response")
    if isinstance(raw_response, dict):
        return raw_response
    if not isinstance(raw_response, str):
        raise UnreadableRuntimeReply("AgentCore CLI reported success with no Runtime reply")
    if not raw_response.strip():
        raise UnreadableRuntimeReply("AgentCore CLI reported success with an empty Runtime reply")
    try:
        decoded = json.loads(raw_response)
    except json.JSONDecodeError as exc:
        raise UnreadableRuntimeReply(
            f"AgentCore CLI Runtime reply was not JSON ({len(raw_response)} characters)"
        ) from exc
    if not isinstance(decoded, dict):
        raise UnreadableRuntimeReply("AgentCore CLI Runtime reply was not a JSON object")
    return decoded


def _record_reply_retry(root: Path, what: str) -> None:
    """Keep one line per unreadable reply where the health gate reports it."""
    at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        with (root.parent / RUNTIME_REPLY_RETRIES).open("a", encoding="utf-8") as record:
            record.write(f"{at} {what}\n")
    except OSError as exc:
        if not _PARTICIPANT_VIEW["on"]:
            print(f"Could not keep this retry in {root.parent / RUNTIME_REPLY_RETRIES} ({exc}).",
                  flush=True)


def _ask_runtime_readably(
    root: Path, *, identity: DeploymentIdentity, access_token: str, env: dict[str, str]
) -> tuple[dict[str, Any], str]:
    """One smoke invoke whose reply could be read, and the Runtime session that answered it.

    Only an unreadable reply after a successful invoke is asked again, each time in a new
    session; a participant's deploy shows no line for it, and the record keeps every one.
    """
    for ask in range(1, UNREADABLE_REPLY_TRIES + 1):
        # A prior session may remain attached to an older Runtime sandbox.
        session = f"builders-smoke-{uuid.uuid4().hex}"
        proc = _agentcore(
            root, "invoke", "--runtime", identity.runtime_name, "--session-id", session,
            "--bearer-token", access_token, "--prompt", SMOKE_PROMPT, "--json", env=env,
        )
        try:
            return _decode_runtime_invoke(proc), session
        except UnreadableRuntimeReply as exc:
            _record_reply_retry(root, f"shopper Runtime smoke, ask {ask} of "
                                      f"{UNREADABLE_REPLY_TRIES}, session {session}: {exc}")
            if ask == UNREADABLE_REPLY_TRIES:
                raise RuntimeError(
                    f"{exc}, on all {ask} asks, each in a new session; the Runtime's own log "
                    "shows whether the turns ran"
                ) from exc
            if not _PARTICIPANT_VIEW["on"]:
                print(f"{exc}; asking again in a new session in "
                      f"{UNREADABLE_REPLY_WAIT_SECONDS:g}s ({ask + 1} of {UNREADABLE_REPLY_TRIES})",
                      flush=True)
            time.sleep(UNREADABLE_REPLY_WAIT_SECONDS)
    raise AssertionError("unreachable: the last ask returns or raises")


def _authenticated_runtime_smoke(
    *,
    root: Path,
    access_token: str,
    username: str,
    env: dict[str, str],
    expected_fingerprint: str = "",
    attempts: int = 12,
    wait_seconds: float = 20.0,
    identity: DeploymentIdentity | None = None,
) -> dict[str, Any]:
    """Invoke the deployed Runtime and require the answer to come from THIS build.

    A runtime endpoint reports the new version as live before every warm
    container of the previous version has been retired, so the first invoke
    after a deploy can be answered by yesterday's package. The entrypoint
    echoes the build digest it was started with; the smoke keeps invoking,
    bounded, until that digest is the one the renderer injected, and fails
    with a distinct message when it never is. Without the comparison a smoke
    passing against the old container would certify a package that never ran.

    The budget is sized from a measured swap, not a guess. On 2026-09-10 a Lab 3
    style package change kept answering from the previous container through
    eight attempts spread over about four and a half minutes, then served the
    new build roughly a minute later. Twelve attempts at twenty seconds covers
    that with margin, and costs nothing on the common path where the first
    invoke already carries the expected digest.
    """
    identity = identity or deployment_identity()
    decoded: dict[str, Any] = {}
    answered_by = ""
    for attempt in range(1, max(1, attempts) + 1):
        decoded, runtime_session_id = _ask_runtime_readably(
            root, identity=identity, access_token=access_token, env=env
        )
        # An entrypoint that refused the request reports no build digest, so
        # retrying would misreport its refusal as the previous version.
        if decoded.get("error"):
            raise RuntimeError(
                "Runtime smoke was rejected by the deployed entrypoint: "
                f"{decoded['error']}"
            )
        answered_by = str(decoded.get("build_fingerprint") or "").strip()
        if not expected_fingerprint or answered_by == expected_fingerprint:
            break
        if attempt < attempts:
            print(
                f"Runtime answered with build {answered_by[:12] or 'unknown'}, "
                f"expected {expected_fingerprint[:12]}; the endpoint is still serving "
                f"the previous version, retrying in {wait_seconds:g}s "
                f"({attempt}/{attempts})",
                flush=True,
            )
            time.sleep(wait_seconds)
    else:
        raise RuntimeError(
            f"Runtime answered with build {answered_by or 'unknown'} after {attempts} "
            f"attempts; expected {expected_fingerprint}. The endpoint is still serving "
            "the previous version, so this package has not been proved to run."
        )

    answer = decoded.get("response")
    if not isinstance(answer, str) or not answer.strip():
        raise RuntimeError("Runtime smoke returned an empty response or a non-text answer")
    if decoded.get("rail") != "gateway-mcp":
        raise RuntimeError(
            "Runtime smoke did not use Gateway MCP "
            f"(rail={decoded.get('rail') or 'missing'})"
        )
    return {
        "username": username,
        "session_id": runtime_session_id,
        "rail": decoded["rail"],
        "intent": decoded.get("intent"),
        "specialist": decoded.get("specialist"),
        "gateway_tools": decoded.get("gateway_tools", []),
        "response_preview": answer[:200],
        "build_fingerprint": answered_by,
        "build_fingerprint_expected": expected_fingerprint,
        "build_fingerprint_match": bool(expected_fingerprint) and answered_by == expected_fingerprint,
        "attempts": attempt,
    }


_REDACTED_CONTENT_MARKER = "[REDACTED]"
_CONTENT_ATTRIBUTE_KEYS = (
    _AGENT_INPUT_ATTRIBUTE_KEYS
    + _AGENT_OUTPUT_ATTRIBUTE_KEYS
    + _TOOL_INPUT_ATTRIBUTE_KEYS
    + _TOOL_OUTPUT_ATTRIBUTE_KEYS
)


def _runtime_redacts_content() -> bool:
    """Whether the deployed entrypoint withholds model and tool content from spans.

    Mirrors ``_env_flag("OTEL_REDACT_MODEL_CONTENT", default=True)`` in
    ``agentcore_runtime.py``: redaction is on unless the variable says otherwise,
    and the trace proof has to expect what the container was told to do.
    """
    raw = os.environ.get("OTEL_REDACT_MODEL_CONTENT", "").strip().lower()
    if not raw:
        return True
    return raw not in {"0", "false", "no", "off"}


def _clear_text_content_keys(spans: list[dict[str, Any]]) -> list[str]:
    """Content attributes that reached the trace as anything but the redaction marker."""
    leaked: set[str] = set()
    for span in spans:
        attributes = span.get("attributes") or {}
        for key in _CONTENT_ATTRIBUTE_KEYS:
            value = attributes.get(key)
            if value is None or value == "":
                continue
            if str(value).strip() == _REDACTED_CONTENT_MARKER:
                continue
            leaked.add(key)
    return sorted(leaked)


def _summarize_trace_records(
    records: Any,
    *,
    trace_id: str,
    session_id: str,
    runtime_arn: str,
    content_redacted: bool = False,
) -> dict[str, Any]:
    """Validate the downloaded unified trace and return bounded proof metadata.

    ``content_redacted`` states what the deployed entrypoint was told to do. When
    the Runtime redacts model content, Strands emits no prompt, completion, or
    tool input/output attributes at all, so the proof is that none reached the
    trace in clear text while the agent, model, tool and session structure
    still did. When redaction is off, the trace must carry sanitized,
    structured tool input and output as before.
    """
    if not isinstance(records, list):
        raise RuntimeError("AgentCore trace download must be a JSON array")

    spans: list[dict[str, Any]] = []
    for record in records:
        if not isinstance(record, dict):
            continue
        message = record.get("@message")
        if isinstance(message, str):
            try:
                message = json.loads(message)
            except json.JSONDecodeError:
                continue
        if isinstance(message, dict) and message.get("traceId") == trace_id:
            spans.append(message)

    if not spans:
        raise RuntimeError(f"Unified trace {trace_id} contained no span records")

    def attribute_value(value: Any) -> Any:
        """Unwrap both JSON-log and OTLP typed attribute value shapes."""
        if not isinstance(value, dict):
            return value
        for key in (
            "stringValue",
            "boolValue",
            "intValue",
            "doubleValue",
            "arrayValue",
            "kvlistValue",
        ):
            if key in value:
                return value[key]
        if "value" in value:
            return attribute_value(value["value"])
        return value

    def attribute_map(value: Any) -> dict[str, Any]:
        if isinstance(value, dict):
            return {str(key): attribute_value(item) for key, item in value.items()}
        if not isinstance(value, list):
            return {}
        mapped: dict[str, Any] = {}
        for item in value:
            if not isinstance(item, dict) or not item.get("key"):
                continue
            mapped[str(item["key"])] = attribute_value(item.get("value"))
        return mapped

    def attributes(span: dict[str, Any]) -> dict[str, Any]:
        return attribute_map(span.get("attributes"))

    def resource_attributes(span: dict[str, Any]) -> dict[str, Any]:
        resource = span.get("resource")
        value = resource.get("attributes") if isinstance(resource, dict) else None
        return attribute_map(value)

    def first_attribute(
        span_list: list[dict[str, Any]], keys: tuple[str, ...]
    ) -> tuple[str | None, Any]:
        for span in span_list:
            span_attributes = attributes(span)
            for key in keys:
                value = span_attributes.get(key)
                if value not in (None, "", [], {}):
                    return key, value
        return None, None

    def structured_value(value: Any) -> Any:
        """Decode JSON-bearing OTEL values without evaluating free-form text."""
        current = attribute_value(value)
        if isinstance(current, str):
            try:
                current = json.loads(current)
            except json.JSONDecodeError:
                return None
        return current if isinstance(current, (dict, list)) else None

    def numeric_value(value: Any) -> int | None:
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)) and value >= 0:
            return int(value)
        if isinstance(value, str) and re.fullmatch(r"\d+(?:\.\d+)?", value):
            return int(float(value))
        return None

    def duration_ms(span: dict[str, Any]) -> int | None:
        for key in ("durationMs", "duration_ms"):
            value = numeric_value(span.get(key))
            if value is not None:
                return value
        for key in ("durationNanos", "duration_nanos"):
            value = numeric_value(span.get(key))
            if value is not None:
                return int(value / 1_000_000)
        for start_key, end_key in (
            ("startTimeUnixNano", "endTimeUnixNano"),
            ("start_time_unix_nano", "end_time_unix_nano"),
        ):
            start = numeric_value(span.get(start_key))
            end = numeric_value(span.get(end_key))
            if start is not None and end is not None:
                if end >= start:
                    return int((end - start) / 1_000_000)
        return None

    def contains_sensitive_value(value: Any) -> bool:
        if isinstance(value, dict):
            return any(
                _SENSITIVE_TRACE_VALUE.search(str(key))
                or contains_sensitive_value(item)
                for key, item in value.items()
            )
        if isinstance(value, list):
            return any(contains_sensitive_value(item) for item in value)
        return bool(_SENSITIVE_TRACE_VALUE.search(str(value or "")))

    if not all(
        runtime_arn in str(resource_attributes(span).get("cloud.resource_id", ""))
        for span in spans
    ):
        raise RuntimeError("Unified trace includes a span from another Runtime")

    observed_sessions = {
        str(attributes(span).get("session.id"))
        for span in spans
        if attributes(span).get("session.id")
    }
    if session_id not in observed_sessions:
        raise RuntimeError(
            "Unified trace did not preserve the authenticated Runtime session id"
        )

    agent_spans = [
        span for span in spans if str(span.get("name", "")).startswith("invoke_agent")
    ]
    model_spans = [
        span
        for span in spans
        if span.get("name") == "chat"
        and attributes(span).get("gen_ai.request.model")
    ]
    tool_spans = [
        span
        for span in spans
        if str(span.get("name", "")).startswith("execute_tool")
        and attributes(span).get("gen_ai.tool.name")
    ]
    missing = [
        label
        for label, values in (
            ("agent", agent_spans),
            ("model", model_spans),
            ("tool", tool_spans),
        )
        if not values
    ]
    if missing:
        raise RuntimeError(
            "Unified trace is missing required span classes: " + ", ".join(missing)
        )

    # Service telemetry can include unnamed transport spans. Keep their count,
    # but only report names that were actually observed for the receipt reader.
    span_names = sorted({
        span["name"] for span in spans
        if isinstance(span.get("name"), str) and span["name"].strip()
    })

    if content_redacted:
        leaked = _clear_text_content_keys(spans)
        if leaked:
            raise RuntimeError(
                "Unified trace exported model or tool content in clear text although "
                "the Runtime redacts it: " + ", ".join(leaked)
            )
        step_latencies = {
            "agent": duration_ms(agent_spans[0]),
            "model": duration_ms(model_spans[0]),
            "tool": duration_ms(tool_spans[0]),
        }
        if any(value is None for value in step_latencies.values()):
            raise RuntimeError(
                "Unified trace is missing per-step latency for agent, model, or tool"
            )
        return {
            "trace_id": trace_id,
            "session_id": session_id,
            "runtime_arn": runtime_arn,
            "span_count": len(spans),
            "span_names": span_names,
            "provenance": "agentcore-unified-telemetry",
            "agent_span": True,
            "model_span": True,
            "tool_span": True,
            "content_redacted": True,
            "agent_input_observed": False,
            "agent_output_observed": False,
            "tool_input_output_observed": False,
            "tool_input_output_structured": None,
            "tool_input_output_sanitized": True,
            "attribute_contract": {
                "agent_input": None,
                "agent_output": None,
                "tool_input": None,
                "tool_output": None,
            },
            "step_latency_observed": True,
            "step_latency_ms": step_latencies,
            "model_ids": sorted(
                {str(attributes(span)["gen_ai.request.model"]) for span in model_spans}
            ),
            "tool_names": sorted(
                {str(attributes(span)["gen_ai.tool.name"]) for span in tool_spans}
            ),
        }

    agent_input_key, agent_input = first_attribute(
        spans, _AGENT_INPUT_ATTRIBUTE_KEYS
    )
    agent_output_key, agent_output = first_attribute(
        spans, _AGENT_OUTPUT_ATTRIBUTE_KEYS
    )
    tool_input_key, tool_input = first_attribute(
        tool_spans, _TOOL_INPUT_ATTRIBUTE_KEYS
    )
    tool_output_key, tool_output = first_attribute(
        tool_spans, _TOOL_OUTPUT_ATTRIBUTE_KEYS
    )
    if agent_input is None or agent_output is None:
        raise RuntimeError(
            "Unified trace is missing required Agent input/output attributes"
        )
    if tool_input is None or tool_output is None:
        raise RuntimeError(
            "Unified trace is missing required sanitized tool input/output attributes"
        )
    structured_tool_input = structured_value(tool_input)
    structured_tool_output = structured_value(tool_output)
    if structured_tool_input is None or structured_tool_output is None:
        raise RuntimeError(
            "Unified trace tool input/output must be structured JSON values"
        )
    if contains_sensitive_value(
        structured_tool_input
    ) or contains_sensitive_value(structured_tool_output):
        raise RuntimeError(
            "Unified trace tool input/output contains a secret or credential marker"
        )

    step_latencies = {
        "agent": duration_ms(agent_spans[0]),
        "model": duration_ms(model_spans[0]),
        "tool": duration_ms(tool_spans[0]),
    }
    if any(value is None for value in step_latencies.values()):
        raise RuntimeError(
            "Unified trace is missing per-step latency for agent, model, or tool"
        )

    return {
        "trace_id": trace_id,
        "session_id": session_id,
        "runtime_arn": runtime_arn,
        "span_count": len(spans),
        "span_names": span_names,
        "agent_span": True,
        "model_span": True,
        "tool_span": True,
        "content_redacted": False,
        "agent_input_observed": True,
        "agent_output_observed": True,
        "tool_input_output_observed": True,
        "tool_input_output_structured": True,
        "tool_input_output_sanitized": True,
        "attribute_contract": {
            "agent_input": agent_input_key,
            "agent_output": agent_output_key,
            "tool_input": tool_input_key,
            "tool_output": tool_output_key,
        },
        "step_latency_observed": True,
        "step_latency_ms": step_latencies,
        "model_ids": sorted(
            {
                str(attributes(span)["gen_ai.request.model"])
                for span in model_spans
            }
        ),
        "tool_names": sorted(
            {
                str(attributes(span)["gen_ai.tool.name"])
                for span in tool_spans
            }
        ),
        "provenance": "agentcore-unified-telemetry",
    }


def _wait_for_unified_trace(
    *,
    root: Path,
    session_id: str,
    runtime_arn: str,
    env: dict[str, str],
    identity: DeploymentIdentity | None = None,
) -> dict[str, Any]:
    """Poll the pinned CLI until the smoke invocation has a complete trace."""
    identity = identity or deployment_identity()
    started = time.monotonic()
    deadline = started + TRACE_DELIVERY_TIMEOUT_SECONDS
    next_progress = started
    last_error = "trace not listed yet"

    while (now := time.monotonic()) < deadline:
        if now >= next_progress:
            print(
                f"Waiting for unified agent, model and tool trace: "
                f"elapsed={int(now - started)}s, timeout={TRACE_DELIVERY_TIMEOUT_SECONDS}s",
                flush=True,
            )
            next_progress = now + 30
        try:
            listed = _agentcore(
                root,
                "traces",
                "list",
                "--runtime",
                identity.runtime_name,
                "--since",
                TRACE_LIST_WINDOW,
                "--limit",
                "20",
                "--json",
                env=env,
            )
            payload = json.loads(listed.stdout)
            if payload.get("success") is not True:
                raise RuntimeError("AgentCore CLI trace listing did not report success")
            traces = payload.get("traces")
            if not isinstance(traces, list):
                raise RuntimeError("AgentCore CLI trace listing has no traces array")
            match = next(
                (
                    trace
                    for trace in traces
                    if isinstance(trace, dict)
                    and trace.get("sessionId") == session_id
                    and trace.get("traceId")
                ),
                None,
            )
            if match is None:
                last_error = f"no trace listed for session {session_id}"
                time.sleep(10)
                continue

            trace_id = str(match["traceId"])
            # The CLI writes model/tool trace data. A randomized 0700 directory
            # protects both creation and reading from shared-/tmp path races.
            with tempfile.TemporaryDirectory(prefix="pellier-agentcore-trace-") as directory:
                trace_path = Path(directory) / "trace.json"
                downloaded = _agentcore(
                    root,
                    "traces",
                    "get",
                    trace_id,
                    "--runtime",
                    identity.runtime_name,
                    "--since",
                    TRACE_LIST_WINDOW,
                    "--output",
                    str(trace_path),
                    "--json",
                    env=env,
                )
                download_payload = json.loads(downloaded.stdout)
                if download_payload.get("success") is not True:
                    raise RuntimeError(
                        "AgentCore CLI trace download did not report success"
                    )
                records = json.loads(trace_path.read_text(encoding="utf-8"))
            proof = _summarize_trace_records(
                records,
                trace_id=trace_id,
                session_id=session_id,
                runtime_arn=runtime_arn,
                content_redacted=_runtime_redacts_content(),
            )
            proof["listed_span_count"] = int(match.get("spanCount") or 0)
            proof["runtime_log_group"] = _runtime_log_group_name(runtime_arn)
            return proof
        except (OSError, ValueError, RuntimeError) as exc:
            last_error = str(exc)
            time.sleep(10)

    raise RuntimeError(
        "Unified AgentCore trace did not become complete within "
        f"{TRACE_DELIVERY_TIMEOUT_SECONDS}s: {last_error}"
    )


def _policy_probe_id(suffix: str) -> str:
    """One id for both halves of a proof, legal inside a Lambda turn id."""
    return re.sub(r"[^A-Za-z0-9_-]", "-", f"{suffix or 'default'}-{int(time.time())}")


def _live_policy_proof(
    *,
    repo: Path,
    deploy_dir: Path,
    env: dict[str, str],
    probe_id: str,
) -> dict[str, Any]:
    """Prove the deployed Gateway enforces Cedar on the credit tool, both ways.

    Two real calls as Theo, a shopper, through ``gateway_policy_probe.py``:

    * ``get_return_policy`` must be ALLOWed and leave exactly one
      ``tool_audit`` row for its turn id. This is the positive control: the
      DENY below cannot then be a broken Gateway, a 401 or a transport error.
    * ``give_store_credit`` for a customer that does not exist must be a Cedar
      DENY with zero ``tool_audit`` and ``store_credits`` rows for its
      idempotency key. The supplied baseline has no shopper permit
      for the tool; if Cedar failed open, the call would execute and those rows
      would expose it without crediting a real account.

    The shopper's credit is denied by the supplied baseline, which has no
    shopper permit for it, and also by Lab 4's starter forbid, deployed with it.
    This proof does not tell the two apart; ``scripts/lab4_check.py --task 4A``
    does, locally, by evaluating the baseline alone. The $100 rule belongs to
    that checker.
    """
    helper = deploy_dir / "gateway_policy_probe.py"
    turn_id = f"turn-readiness-{probe_id}"
    idempotency_key = f"readiness-{probe_id}"
    probes: dict[str, tuple[str, dict[str, Any], list[str]]] = {
        "allow": ("get_return_policy", {"department": "Home"}, ["--turn-id", turn_id]),
        "deny": (
            "give_store_credit",
            {
                "customer_id": "CUST-READINESS-PROBE",
                "amount_cents": 100,
                "reason": "readiness probe",
                "idempotency_key": idempotency_key,
            },
            [],
        ),
    }
    proofs: dict[str, Any] = {}
    for expected, (tool, arguments, extra) in probes.items():
        proc = _run(
            [
                sys.executable,
                str(helper),
                "--user",
                "theo",
                "--tool",
                tool,
                "--arguments",
                json.dumps(arguments),
                *extra,
            ],
            cwd=repo,
            env=env,
        )
        payload = json.loads(proc.stdout)
        _check_policy_proof(expected, payload)
        proofs[expected] = payload
    return proofs


def _check_policy_proof(expected: str, payload: dict[str, Any]) -> None:
    """Fail provisioning unless one probe produced exactly its expected evidence."""
    call = f"{payload.get('principal')} -> {payload.get('action')}"
    evidence = payload.get("evidence") if isinstance(payload.get("evidence"), dict) else {}
    observed = (
        f"outcome={payload.get('outcome')!r}, cedar_denial={payload.get('cedar_denial')!r}, "
        f"error_type={payload.get('error_type')!r}, "
        f"error={str(payload.get('error') or '')[:300]!r}, "
        f"evidence={json.dumps(evidence, sort_keys=True)}"
    )
    if expected == "allow":
        turn_id = payload.get("turn_id")
        if payload.get("outcome") != "allow":
            raise RuntimeError(
                f"Policy ALLOW probe ({call}) expected a successful tool result with one "
                f"tool_audit row for turn {turn_id!r}; observed {observed}"
            )
        if evidence.get("tool_audit_rows") != 1 or not isinstance(
            evidence.get("tool_audit_row"), dict
        ):
            raise RuntimeError(
                f"Policy ALLOW probe ({call}) returned a result but did not leave exactly "
                f"one tool_audit row for turn {turn_id!r}; observed {observed}"
            )
        return
    key = payload.get("idempotency_key")
    if payload.get("outcome") != "deny" or payload.get("cedar_denial") is not True:
        raise RuntimeError(
            f"Policy DENY probe ({call}) expected a Cedar policy denial for idempotency key "
            f"{key!r}; observed {observed}. A 401, a validation failure or a transport error "
            "is not a policy decision, and an allow means Cedar did not block the credit tool."
        )
    nonzero = {
        name: evidence.get(name)
        for name in ("tool_audit_rows", "store_credits_rows")
        if evidence.get(name) != 0
    }
    if nonzero:
        raise RuntimeError(
            f"Policy DENY probe ({call}) was denied but left rows for idempotency key "
            f"{key!r}: {nonzero}; observed {observed}"
        )


def _existing_lambda_arns(
    *,
    region: str,
    identity: DeploymentIdentity,
) -> dict[str, str]:
    """Read the Gateway targets' Lambda ARNs without republishing them.

    No Lab 3 or Lab 4 edit changes how a Lambda is built, so the participant
    update looks the functions up by their deterministic names instead of
    repackaging them. It swaps only the modules a lab edits inside the deployed
    packages (`_ship_participant_modules`). A missing function means the
    environment was never provisioned, which no participant edit can repair.
    """
    lambda_client = boto3.client("lambda", region_name=region, config=AWS_CONFIG)
    arns: dict[str, str] = {}
    for surface, config in _deployment_targets(identity).items():
        function_name = f"{config['server_name']}-function"
        try:
            response = lambda_client.get_function(FunctionName=function_name)
        except ClientError as exc:
            raise RuntimeError(
                f"Gateway target function {function_name} is not deployed. "
                "The participant update edits a provisioned environment; ask a "
                "facilitator to run the full provisioner."
            ) from exc
        arns[surface] = response["Configuration"]["FunctionArn"]
    return arns


# Lab 1's two modules in the Gateway Lambda's package, by their path inside it.
_STORE_TOOLS, _SEARCH_PLAN = "services/store_tools.py", "services/search_plan.py"
# The Gateway's tool schemas, which both tools Lambdas import and Task 3A edits, and the
# supplied Task 3A file that a participant's copy must match outside its marked block.
_TOOL_SCHEMAS = "gateway_tool_schemas.py"
_CHECKOUT_TOOL_SCHEMAS = DEPLOY_DIR / _TOOL_SCHEMAS
_SUPPLIED_TOOL_SCHEMAS = (SCRIPTS_DIR.parent / "solutions" / "lab-3-deploy" / "gateway"
                          / "gateway_tool_schemas_solution.py")
# A region a participant builds, from its START marker to its END marker.
_MARKED_REGION = re.compile(
    r"# === WORKSHOP - [^\n]*: START ===.*?# === WORKSHOP - [^\n]*: END ===", re.DOTALL)


def _supplied(module: str) -> Path:
    return (DEPLOY_DIR / deploy_lambda.SOLUTION_COPIES[module]).resolve()


def _your_search_plan(repo: Path) -> Path:
    return repo / "pellier" / "backend" / _SEARCH_PLAN


def _edited_outside_region(yours: Path, supplied: Path) -> bool:
    """Whether ``yours`` differs from ``supplied`` anywhere but inside its marked regions."""
    def outside(path: Path) -> str:
        return _MARKED_REGION.sub("", path.read_text(encoding="utf-8"))
    return outside(yours) != outside(supplied)


def _lab1_checks_failing(repo: Path, env: dict[str, str]) -> list[str]:
    """The Lab 1 tasks whose check, the command the guide gives, does not pass here.

    Task 1A runs once. Its result goes to Task 1B's check, which would otherwise run the live
    1A probe again for a summary this gate discards.
    """
    def passes(task: str, extra: dict[str, str]) -> bool:
        return subprocess.run(
            [sys.executable, str(repo / "scripts" / "lab1_check.py"), "--task", task],
            cwd=repo, env={**env, **extra}, capture_output=True, text=True).returncode == 0

    vector_passes = passes("1A", {})
    retry_passes = passes("1B", {LAB_1A_RESULT_ENV: "passed" if vector_passes else "failed"})
    return [task for task, ok in (("1A", vector_passes), ("1B", retry_passes)) if not ok]


def _ship_lab1_search(
    repo: Path,
    *,
    region: str,
    identity: DeploymentIdentity,
    env: dict[str, str],
    also: dict[str, Path] | None = None,
) -> dict[str, Any]:
    """Put the participant's own search plan in the Gateway's Lambda when both Lab 1 checks
    pass and the file matches the supplied one outside its marked region, and the supplied
    plan otherwise.

    The search plan holds Task 1B, the Lab 1 code participants build. ``store_tools.py``
    always ships as supplied: it holds all nine tools, the one that moves money among them,
    the Lab 1 checks test only its search, and its Lab 1 change (1A) is applied by command.
    Labs 3 and 4 then search with the participant's own retry, and neither a half-finished
    Lab 1 nor an edit outside the region can reach the Gateway. Returns what it runs.
    """
    failing = _lab1_checks_failing(repo, env)
    yours = _your_search_plan(repo)
    edited = _edited_outside_region(yours, _supplied(_SEARCH_PLAN))
    ships_yours = not failing and not edited
    sources = {_STORE_TOOLS: _supplied(_STORE_TOOLS),
               _SEARCH_PLAN: yours if ships_yours else _supplied(_SEARCH_PLAN), **(also or {})}
    function_name = f"{_deployment_targets(identity)['store']['server_name']}-function"
    updated = deploy_lambda.replace_package_modules(
        boto3.client("lambda", region_name=region, config=AWS_CONFIG), function_name, sources)
    return {"runs": "yours" if ships_yours else "supplied", "failing_checks": failing,
            "edited_outside_region": edited, "updated": updated}


def _outside_block_lines(path: Path) -> list[str]:
    """``path``'s lines outside its marked blocks, without blank lines or trailing spaces."""
    text = _MARKED_REGION.sub("", path.read_text(encoding="utf-8"))
    return [line.rstrip() for line in text.splitlines() if line.strip()]


def _check_task_3a_file(shown: int = 6) -> None:
    """Refuse a Task 3A file changed outside its marked block, and show what changed.

    Blank lines and trailing spaces do not count: they cannot break either Lambda's import
    or the Gateway's schemas. The message names the way back, which keeps the
    participant's version beside the file.

    Raises:
        RuntimeError: a line outside the block differs from the supplied file.
    """
    supplied, yours = (_outside_block_lines(path)
                       for path in (_SUPPLIED_TOOL_SCHEMAS, _CHECKOUT_TOOL_SCHEMAS))
    if yours == supplied:
        return
    changed = [line for line in difflib.unified_diff(supplied, yours, lineterm="", n=0)
               if line[:1] in "+-" and not line.startswith(("+++", "---"))]
    more = [f"... and {len(changed) - shown} more"] if len(changed) > shown else []
    lines = "\n".join(f"    {line}" for line in [*changed[:shown], *more])
    raise RuntimeError(
        "labs/03-deploy/3A-1-publish-tool.py changed outside its marked block, so nothing "
        "was deployed. Lines that differ from the supplied file (- supplied, + yours):\n"
        f"{lines}\n"
        "Undo them, or put the supplied Task 3A change back, which keeps your version "
        "beside the file: uv run scripts/lab_run.py solution --lab 3 --task 3A. "
        "Then deploy again.")


def _ship_participant_modules(
    repo: Path,
    *,
    region: str,
    identity: DeploymentIdentity,
    env: dict[str, str],
    reset_to_starters: bool,
) -> dict[str, Any]:
    """Put the modules the labs edit into the tools Lambdas' deployed packages.

    Both Lambdas import the Gateway's tool schemas, and Task 3A edits them, so every
    participant deploy and reset ships this checkout's copy to both. Each Lambda then imports
    the schemas its Gateway publishes, and stamps the tools fingerprint that the staff proof
    and Task 3B compute from this checkout. The store Lambda takes them in the same upload as
    Lab 1's search (`_ship_lab1_search`); a reset to the starters leaves that search alone.
    Returns what each upload did; a package that already carries the files is not uploaded.

    Raises:
        RuntimeError: the Task 3A file changed outside its marked block. Nothing ships and
            nothing deploys: the Gateway and both Lambdas would run the change, and the
            supplied copy in its place would leave the Lambdas on other schemas than the
            Gateway's.
    """
    _check_task_3a_file()
    schemas = {_TOOL_SCHEMAS: _CHECKOUT_TOOL_SCHEMAS}
    targets = _deployment_targets(identity)
    client = boto3.client("lambda", region_name=region, config=AWS_CONFIG)

    def ship(surface: str) -> bool:
        return deploy_lambda.replace_package_modules(
            client, f"{targets[surface]['server_name']}-function", schemas)

    shipped: dict[str, Any] = {}
    if reset_to_starters:
        store = ship("store")
    else:
        shipped["lab1_search"] = _ship_lab1_search(repo, region=region, identity=identity,
                                                   env=env, also=schemas)
        store = shipped["lab1_search"]["updated"]
    shipped["tool_schemas"] = {"store": store, "operator": ship("operator")}
    return shipped


def _active_policy_names(*, region: str, policy_engine_id: str) -> set[str]:
    """Read the policies a participant update must preserve at every stage."""
    control = boto3.client("bedrock-agentcore-control", region_name=region, config=AWS_CONFIG)
    names: set[str] = set()
    for page in control.get_paginator("list_policies").paginate(policyEngineId=policy_engine_id):
        for policy in page.get("policies", []):
            if policy.get("status") != "ACTIVE":
                raise RuntimeError(f"Policy {policy.get('name')} is not ACTIVE; finish its deployment first")
            names.add(str(policy["name"]))
    if not names:
        raise RuntimeError("Participant deployment requires an active policy baseline")
    return names


def _redeploy_participant_edits(
    *,
    repo: Path,
    account_id: str,
    region: str,
    cognito_pool: str,
    cognito_client: str,
    lambda_arns: dict[str, str],
    model_id: str,
    opus_model_id: str,
    sonnet_model_id: str,
    workshop_id: str,
    env: dict[str, str],
    identity: DeploymentIdentity,
    reset_to_starters: bool = False,
    progress: Progress | None = None,
    steps_after: int = 0,
) -> tuple[Path, dict[str, Any]]:
    """Publish new tool schemas before policies that refer to their actions.

    Each deploy is one ``progress`` step. Once the plan says how many deploys follow,
    ``progress`` learns the total: the steps begun so far, those deploys, and the
    ``steps_after`` the caller runs next.

    The pinned CLI makes Gateway targets depend on policies. Adding both at once
    therefore validates a new action before its schema exists. First deploy the
    edited schemas with every existing policy retained and ENFORCE unchanged;
    the new action remains default-denied. Then deploy its new owner-only permit.
    An update with no new policies needs only the final deployment.

    A participant deploy never removes an active policy. ``reset_to_starters`` is
    the workshop reset's deploy from the restored starters: it may retire a policy
    the project itself declared last time and the starters no longer render (Lab 3's
    ``get_tickets_owner_only``), in the reverse order: the permit first, while the
    schema it names is still published, then the starter render withdraws the
    schema. A policy the project never declared was added outside the CLI and is
    still refused.
    """
    root = project_root(repo, identity.suffix)
    if not (root / "agentcore" / "agentcore.json").is_file():
        raise RuntimeError(
            f"No deployed AgentCore project at {root}. The participant update "
            "edits an existing deployment; ask a facilitator to run the full "
            "provisioner first."
        )
    deployed_state = _read_deployed_state(root)
    gateway_state = _require_gateway_state(deployed_state, identity.gateway_name)
    policy_state = _require_state_resource(deployed_state, "policyEngines", identity.policy_engine_name)
    runtime_arns = {name: str(_require_state_resource(deployed_state, "runtimes", name)["runtimeArn"])
                    for name in (identity.runtime_name, identity.operator_runtime_name)}
    active_policies = _active_policy_names(
        region=region, policy_engine_id=str(policy_state["policyEngineId"])
    )
    config_path = root / "agentcore" / "agentcore.json"
    previous = _last_deployed(root, active_policies, identity.policy_engine_name)
    _keep_last_deployed(root, previous)
    render_project(
        repo=repo,
        account_id=account_id,
        region=region,
        cognito_pool=cognito_pool,
        cognito_client=cognito_client,
        lambda_arns=lambda_arns,
        model_id=model_id,
        opus_model_id=opus_model_id,
        sonnet_model_id=sonnet_model_id,
        workshop_id=workshop_id,
        identity=identity,
        include_policies=True,
        gateway_arn=str(gateway_state["gatewayArn"]),
        runtime_arns=runtime_arns,
    )
    desired = json.loads(config_path.read_text())
    engine = next(item for item in desired["policyEngines"] if item["name"] == identity.policy_engine_name)
    desired_names = {policy["name"] for policy in engine["policies"]}
    missing = active_policies - desired_names
    if missing and not reset_to_starters:
        raise RuntimeError(
            "Participant render would remove active policies: " + ", ".join(sorted(missing))
        )
    staging = not missing and bool(desired_names - active_policies)
    progress = progress or Progress()
    progress.expect(progress.number + (2 if missing or staging else 1) + steps_after)
    if missing:
        _retire_policies(root, previous, desired, missing, identity=identity, env=env,
                         progress=progress)
        final = ("Deploying the restored original files", "Deployed the restored original files")
    elif staging:
        staged = json.loads(json.dumps(desired))
        staged_engine = next(item for item in staged["policyEngines"] if item["name"] == identity.policy_engine_name)
        staged_engine["policies"] = [policy for policy in engine["policies"] if policy["name"] in active_policies]
        progress.end()
        print(_human(TWO_DEPLOYS), flush=True)
        print("Publishing Gateway schemas with the active policy baseline retained", flush=True)
        progress.begin("Publishing Gateway schemas", typical=STEP_SECONDS["deploy"],
                       done="Published Gateway schemas, active policies kept")
        try:
            config_path.write_text(json.dumps(staged, indent=2) + "\n")
            _agentcore(root, "validate", env=env)
            _agentcore(root, "deploy", "--yes", "--json", env=env)
        finally:
            config_path.write_text(json.dumps(desired, indent=2) + "\n")
        progress.end()
        print("Publishing policies for the newly registered Gateway actions", flush=True)
        final = ("Publishing policies", "Published policies for the new Gateway actions")
    else:
        final = ("Deploying your changes", "Deployed your changes")
    progress.begin(final[0], typical=STEP_SECONDS["deploy"], done=final[1])
    _agentcore(root, "validate", env=env)
    _agentcore(root, "deploy", "--yes", "--json", env=env)
    (root / LAST_DEPLOYED).unlink(missing_ok=True)
    progress.end()
    return root, _read_deployed_state(root)


def _retire_policies(
    root: Path,
    previous: dict[str, Any],
    desired: dict[str, Any],
    missing: set[str],
    *,
    identity: DeploymentIdentity,
    env: dict[str, str],
    progress: Progress,
) -> None:
    """Deploy the last project without ``missing``, schemas unchanged; leave ``desired`` on disk.

    ``previous`` is the last confirmed declaration. A failed check or deploy puts it back on
    disk, and ``LAST_DEPLOYED`` keeps it through a kill, so a retry still finds the retiring
    policies declared and can finish the reset; ``desired`` is written only after the retiring
    deploy succeeded.
    """
    config_path = root / "agentcore" / "agentcore.json"
    try:
        _deploy_without(root, previous, missing, identity=identity, env=env, progress=progress)
    except BaseException:
        config_path.write_text(json.dumps(previous, indent=2) + "\n")
        raise
    config_path.write_text(json.dumps(desired, indent=2) + "\n")
    progress.end()


def _deploy_without(
    root: Path,
    previous: dict[str, Any],
    missing: set[str],
    *,
    identity: DeploymentIdentity,
    env: dict[str, str],
    progress: Progress,
) -> None:
    """Validate and deploy ``previous`` minus the ``missing`` policies, schemas unchanged."""
    declared = _declared_policies(previous, identity.policy_engine_name)
    if foreign := missing - declared:
        raise RuntimeError(
            "Starter render would remove active policies: " + ", ".join(sorted(foreign))
            + " (never declared by this project, so added outside the CLI)"
        )
    retiring = json.loads(json.dumps(previous))
    retiring_engine = next(
        item for item in retiring["policyEngines"] if item["name"] == identity.policy_engine_name
    )
    retiring_engine["policies"] = [
        policy for policy in retiring_engine["policies"] if policy["name"] not in missing
    ]
    config_path = root / "agentcore" / "agentcore.json"
    progress.end()
    print(_human("Retiring policies the original files no longer declare: "
                 + ", ".join(sorted(missing))), flush=True)
    progress.begin("Retiring those policies", typical=STEP_SECONDS["deploy"],
                   done="Retired the policies the original files no longer declare")
    config_path.write_text(json.dumps(retiring, indent=2) + "\n")
    _agentcore(root, "validate", env=env)
    _agentcore(root, "deploy", "--yes", "--json", env=env)


# A ready participant deploy moves the storefront onto the agents it just deployed. The move
# is lab3-start.sh, which re-validates the receipts, writes USE_AGENTCORE_RUNTIME, restarts
# the service and proves one managed turn; this only decides whether it is still needed.
MOVED_ONTO_AGENTCORE = "Pellier is now using AgentCore. Continue with Theo's requests."
ALREADY_ON_AGENTCORE = "Pellier is already using AgentCore."
# A catch-up (lab_run.py finish) performs the next actions itself and sets PELLIER_NO_NEXT.
NEXT_AFTER_MOVE = ("\nNext: when your ownership tests have passed, send Theo's three requests.\n"
                   "      uv run scripts/lab_run.py send --lab 3")
RUN_ENV_FILE = Path(os.environ.get("PELLIER_RUN_ENV", "/etc/pellier/run.env"))


def _rail_is_managed(repo: Path, run_env: Path = RUN_ENV_FILE) -> bool:
    """USE_AGENTCORE_RUNTIME as the service reads it: the service file over the repository's."""
    scripts = str(Path(__file__).resolve().parent)
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    from workshop_check import parse_dotenv

    values: dict[str, str] = {}
    for env_file in (repo / ".env", repo / "pellier" / "backend" / ".env"):
        if env_file.is_file():
            values.update(parse_dotenv(env_file))
            break
    try:
        values.update(parse_dotenv(run_env))
    except OSError:
        pass  # unreadable to this user: the repository's value stands, and a rerun is harmless
    return values.get("USE_AGENTCORE_RUNTIME", "").strip().lower() == "true"


def move_onto_agentcore(
    repo: Path,
    *,
    credit_rule_ready: bool = False,
    run: Callable[..., Any] = deploy_lock.run_logged,
    run_env: Path = RUN_ENV_FILE,
    progress: Progress | None = None,
) -> int:
    """Switch the storefront onto AgentCore unless it already runs there; return the status.

    The switch is the deploy's last step. lab3-start.sh prints its own lines and draws
    its own bars, so this step prints a start line instead of redrawing one. Its lines
    pass through the deploy's output into the deploy log, so a window following the
    deploy sees them, and the reason when the switch fails.

    USE_AGENTCORE_RUNTIME=true alone never earns ALREADY_ON_AGENTCORE: lab3-start.sh writes
    it before the restart and the turn that prove the switch, so a restart or a turn that
    failed leaves it set. When it is set, ``lab3-start.sh --verify-only`` makes one signed-in
    turn against the running application, and only a turn answered on the managed rail
    prints the line. Any other result runs the full switch, which restarts and proves it.
    """
    progress = progress or Progress()
    managed = _rail_is_managed(repo, run_env)
    start = ["bash", str(repo / "scripts" / "lab3-start.sh")]
    if managed:
        progress.begin("Checking that Pellier runs on AgentCore", typical=STEP_SECONDS["move"],
                       done="Checked that Pellier runs on AgentCore", animate=False)
        if run([*start, "--verify-only", "theo"], cwd=str(repo)).returncode == 0:
            progress.finish()
            print(workshop_check.paint(ALREADY_ON_AGENTCORE, workshop_check.PASSED), flush=True)
            return 0
        progress.amend("Moved Pellier onto AgentCore")
    else:
        progress.begin("Moving Pellier onto AgentCore", typical=STEP_SECONDS["move"],
                       done="Moved Pellier onto AgentCore", animate=False)
    # Both labs use the same deploy command. The Cedar preflight identifies the Lab 4 rule
    # even if a retry or a switch back to local agents changed the current rail.
    if credit_rule_ready:
        switch_args = ["--lab-4", "theo"]
        moved_line = "Pellier is now using AgentCore."
        next_line = ("\nNext: when Task 4B passes, open Jessica's approved review "
                     "in Operator > Reviews.")
    else:
        switch_args = ["theo"]
        moved_line = MOVED_ONTO_AGENTCORE
        next_line = NEXT_AFTER_MOVE
    completed = run([*start, *switch_args], cwd=str(repo))
    if completed.returncode != 0:
        progress.fail()
        print(
            _human("The deploy is ready, but Pellier did not move onto AgentCore; the lines "
                   "above say why. Fix that, then run: bash scripts/lab3-start.sh "
                   f"{' '.join(switch_args)}"),
            file=sys.stderr,
            flush=True,
        )
        return completed.returncode
    progress.finish()
    print(workshop_check.paint(moved_line, workshop_check.PASSED), flush=True)
    if not os.environ.get("PELLIER_NO_NEXT"):
        print(next_line, flush=True)
    return 0


def _participant_then_move(
    update: Callable[[], int],
    move: Callable[[], int],
    *,
    reset_to_starters: bool,
) -> int:
    """Run the participant update, then the move, only when the update reported ready.

    A failed update raises or returns non-zero and leaves the rail as it was. A workshop
    reset deploys the starters and is no reason to change the rail either.
    """
    status = update()
    if status != 0 or reset_to_starters:
        return status
    return move()


def _participant_update(
    *,
    repo: Path,
    deploy_dir: Path,
    output_path: Path,
    region: str,
    required: dict[str, Any],
    opus_model_id: str,
    sonnet_model_id: str,
    client_secret_arn: str | None,
    account_id: str,
    identity: DeploymentIdentity,
    env: dict[str, str],
    result: dict[str, Any],
    checkpoint: Callable[[], None],
    reset_to_starters: bool = False,
    progress: Progress | None = None,
) -> int:
    """Deploy a participant's Lab 3 and Lab 4 edits and prove only what the lab asks.

    Lab 3's edits change the Gateway schemas and the Runtime package; Lab 4's
    changes the declared ``credit_limit`` statement, which this
    render reads from ``policies/credit_limit.cedar``. Either way it
    is one update of the deployed project.

    Its first step also puts the modules the labs edit into the tools Lambdas
    (`_ship_participant_modules`): the Gateway's tool schemas into both, and the
    participant's Lab 1 search plan into the Gateway's when both Lab 1 checks pass and
    nothing outside its marked region was edited, the supplied one otherwise; a reset
    to the starters leaves the search plan.

    Environment preparation belongs to the facilitator's full provision. Lambda
    dependencies, trace and Runtime log groups, Transaction Search activation, the
    CloudTrail control-plane audit, the Cognito claim trigger, Gateway
    observability and Memory seeding are all unchanged by either Lab 3 edit, and
    each carries a wait a participant can neither shorten nor act on: the two
    longest bound 900 seconds apiece.

    This path answers the four questions the lab actually asks. The control
    plane accepted the configuration, the package contains the participant's
    code, the running revision serves that package, and an authenticated request
    reaches it. It deliberately writes its own receipt: the full receipt at
    `/tmp/pellier-agentcore-managed.json` records the facilitator's complete
    managed contract, which `lab3-start.sh` and `health-gate.sh` both validate,
    and a narrower document at that path would fail them.
    """
    result["mode"] = "participant"
    result["reset_to_starters"] = reset_to_starters
    progress = progress or Progress()
    progress.begin("Checking your files and the deployed project", typical=STEP_SECONDS["check"],
                   done="Checked your files and the deployed project")
    # Gateway and Runtime checks follow the deploys; then the step that moves onto AgentCore, or
    # proves that Pellier already runs there.
    moving = not reset_to_starters
    lambda_arns = _existing_lambda_arns(region=region, identity=identity)
    result["lambdas"] = {
        surface: {"function_arn": arn} for surface, arn in lambda_arns.items()
    }
    result.update(_ship_participant_modules(repo, region=region, identity=identity, env=env,
                                            reset_to_starters=reset_to_starters))
    if not reset_to_starters:
        progress.amend("Checked your files and the deployed project; the Gateway "
                       + ("runs your Lab 1 search" if result["lab1_search"]["runs"] == "yours"
                          else "keeps the provided Lab 1 search"))
    checkpoint()

    root, state = _redeploy_participant_edits(
        repo=repo,
        account_id=account_id,
        region=region,
        cognito_pool=required["cognito_pool"],
        cognito_client=required["cognito_client"],
        lambda_arns=lambda_arns,
        model_id=required["model_id"],
        opus_model_id=opus_model_id,
        sonnet_model_id=sonnet_model_id,
        workshop_id=required["workshop_id"],
        env=env,
        identity=identity,
        reset_to_starters=reset_to_starters,
        progress=progress,
        steps_after=2 + moving,
    )
    result["cli"]["project_root"] = str(root)

    gateway_state = _require_gateway_state(state, identity.gateway_name)
    runtime_state = _require_state_resource(state, "runtimes", identity.runtime_name)
    gateway_id = str(gateway_state["gatewayId"])
    gateway_url = str(gateway_state.get("gatewayUrl", ""))
    if not gateway_url:
        raise RuntimeError("AgentCore CLI state did not include Gateway URL")
    result["gateway"] = {
        "gateway_id": gateway_id,
        "gateway_arn": str(gateway_state["gatewayArn"]),
        "gateway_url": gateway_url,
    }
    result["runtime"] = {
        "runtime_arn": str(runtime_state["runtimeArn"]),
        "agent_model_id": required["model_id"],
    }
    result["operator_runtime"] = {
        "runtime_arn": str(_require_state_resource(state, "runtimes", identity.operator_runtime_name)["runtimeArn"]),
    }
    # The participant's render carries the Cedar policies, and Lab 3's own proof
    # is that a foreign customer's ticket read is denied. A deploy that quietly
    # dropped the policy engine would leave that read allowed, so attachment is
    # a gate here exactly as it is on the full path.
    policy_state = _require_state_resource(
        state, "policyEngines", identity.policy_engine_name
    )
    result["policy"] = {
        "policy_engine_id": str(policy_state["policyEngineId"]),
        "policy_engine_arn": policy_state.get("policyEngineArn"),
        "mode": "ENFORCE",
        "gated_tool": "give_store_credit",
    }
    checkpoint()

    progress.begin("Checking the Gateway's published tools", typical=STEP_SECONDS["gateway"])
    control_proof = _verify_gateway_control_plane(region=region, gateway_id=gateway_id)
    result["verification"]["gateway_control_plane"] = control_proof
    result["verification"]["targets_attached"] = control_proof["target_count"] == len(EXPECTED_TARGETS)

    access_token, smoke_username = _cognito_access_token(
        region=region,
        user_pool_id=required["cognito_pool"],
        client_id=required["cognito_client"],
        credentials_secret_arn=required["credentials_secret"],
        client_secret_arn=client_secret_arn,
            expect_customer_claim=True,
    )
    live_gateway = _discover_live_gateway_tools(
        deploy_dir=deploy_dir,
        gateway_url=gateway_url,
        access_token=access_token,
    )
    result["verification"]["gateway_tools_discovered"] = True
    result["verification"]["gateway_tool_count"] = live_gateway["count"]
    result["verification"]["gateway_tool_names"] = live_gateway["canonical_names"]
    result["verification"]["gateway_prefixed_tool_names"] = live_gateway[
        "prefixed_names"
    ]
    checkpoint()
    progress.end(_shopper_tools_line(live_gateway["canonical_names"], workshop_published_tools()))

    progress.begin("Proving your build answers on AgentCore Runtime",
                   typical=STEP_SECONDS["smoke"],
                   done="Your build answers on AgentCore Runtime")
    runtime_smoke = _authenticated_runtime_smoke(
        root=root,
        access_token=access_token,
        username=smoke_username,
        env=env,
        expected_fingerprint=_rendered_build_fingerprint(root),
        identity=identity,
    )
    result["verification"]["authenticated_runtime_invoke_smoke"] = True
    result["verification"]["runtime_invoke_smoke"] = runtime_smoke
    result["verification"]["runtime_build_fingerprint_match"] = runtime_smoke[
        "build_fingerprint_match"
    ]
    result["verification"]["operator_runtime_smoke"] = _operator_runtime_smoke(
        region=region, required=required, client_secret_arn=client_secret_arn,
        runtime_arn=result["operator_runtime"]["runtime_arn"], expected_fingerprint=_rendered_build_fingerprint(root),
        root=root,
    )
    result["verification"]["operator_runtime_verified"] = True
    progress.end()

    # Named apart from the full run's `required_checks` on purpose: that gate is
    # the complete managed contract, and a narrower list must never be mistaken
    # for it by a reader or by a contract test scanning this source.
    participant_checks = (
        "operator_runtime_verified",
        "targets_attached",
        "gateway_tools_discovered",
        "authenticated_runtime_invoke_smoke",
        "runtime_build_fingerprint_match",
    )
    missing = [
        check
        for check in participant_checks
        if result["verification"].get(check) is not True
    ]
    if missing:
        raise RuntimeError(
            "Participant update checks did not pass: " + ", ".join(missing)
        )
    result["status"] = "ready"
    checkpoint()
    if not _fitted_to_terminal():
        print(
            json.dumps(
                {
                    "status": "ready",
                    "mode": "participant",
                    "gateway_tool_count": live_gateway["count"],
                    "build_fingerprint_match": runtime_smoke["build_fingerprint_match"],
                    "output_json": str(output_path),
                }
            ),
            flush=True,
        )
    if reset_to_starters:
        progress.finish()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-path", default=os.environ.get("REPO_PATH", "."))
    parser.add_argument(
        "--mode",
        choices=("full", "participant"),
        default="full",
        help=(
            "full: provision and verify the complete managed environment. "
            "participant: deploy an already-provisioned environment's edited "
            "tool schemas and Runtime package, then verify the published tools "
            "and the executed build fingerprint."
        ),
    )
    parser.add_argument(
        "--reset-to-starters",
        action="store_true",
        help=(
            "participant mode only, for the workshop reset: deploy the restored "
            "starters and retire the policies this project declared that they no "
            "longer render."
        ),
    )
    parser.add_argument("--output-json", default=None)
    args = parser.parse_args()
    if args.reset_to_starters and args.mode != "participant":
        parser.error("--reset-to-starters needs --mode participant")

    _PARTICIPANT_VIEW["on"] = args.mode == "participant"
    repo = Path(args.repo_path).resolve()
    deploy_dir = repo / "scripts" / "deploy"
    # The full receipt records the complete managed contract, and both
    # lab3-start.sh and health-gate.sh validate it. A participant update proves
    # four of those checks, so it writes its own document instead of replacing a
    # complete receipt with a narrower one.
    output_path = Path(
        args.output_json
        or (
            "/tmp/pellier-agentcore-managed.json"
            if args.mode == "full"
            else "/tmp/pellier-agentcore-participant.json"
        )
    )
    # Before the first _require_env, or the fallback cannot help.
    _load_env_fallback(repo)
    identity = deployment_identity()
    # Before anything is written, so a second run leaves the running deploy's receipt alone.
    kind = "reset" if args.reset_to_starters else args.mode
    lock_path = deploy_lock.lock_path(project_root(repo, identity.suffix))
    try:
        lock = deploy_lock.hold(lock_path, kind)
    except deploy_lock.DeployAlreadyRunning as running:
        if kind != "participant":
            print(deploy_lock.wrapped(str(running)), file=sys.stderr, flush=True)
            return 1
        # A deploy started in a window Code Editor no longer shows: show it here instead.
        return deploy_lock.follow(lock_path, kind, typical=participant_typical)
    lock.tee_output()
    code = 1
    try:
        code = _provision(args, repo=repo, deploy_dir=deploy_dir, output_path=output_path,
                          identity=identity)
        if code == 0 and args.mode == "participant":
            _save_participant_receipt(output_path)
    finally:
        lock.release(code)
    return code


def _provision(
    args: argparse.Namespace,
    *,
    repo: Path,
    deploy_dir: Path,
    output_path: Path,
    identity: DeploymentIdentity,
) -> int:
    """Everything a deploy does once it holds the lock; returns its exit status."""
    region = _require_env("AWS_REGION")
    required = {
        "db_cluster_arn": _require_env("DB_CLUSTER_ARN"),
        "db_secret_arn": _require_env("DB_SECRET_ARN"),
        "store_tools_secret_arn": _require_env("STORE_TOOLS_SECRET_ARN"),
        "operator_tools_secret_arn": _require_env("OPERATOR_TOOLS_SECRET_ARN"),
        "cognito_pool": _require_env("COGNITO_POOL"),
        "cognito_client": _require_env("COGNITO_CLIENT"),
        "credentials_secret": _require_env(
            "COGNITO_TEST_CREDENTIALS_SECRET_ARN"
        ),
        # Canonical for a FRESH deployment. Deliberately not used to discover or
        # adopt existing resources: the live test account carries three different
        # values across resources provisioned in separate runs
        # (`dat416-readiness-sweep`, `local-screenshot-20260817`, `unknown`), and
        # picking one of those to match on would silently adopt the wrong set.
        # Existing resources are adopted by ARN; this tag only labels new ones.
        "workshop_id": os.environ.get("WORKSHOP_ID", "").strip() or "dat416",
        "model_id": _require_env("AGENT_MODEL_ID"),
        # Helpers can inspect unmanaged groups. Full managed readiness requires
        # the workshop's declared key and retention before provisioning starts.
        "runtime_log_kms_key_arn": os.environ.get(
            "AGENTCORE_RUNTIME_LOG_KMS_KEY_ARN", ""
        ).strip(),
    }
    runtime_log_retention_days = _runtime_log_retention_days(
        os.environ.get("AGENTCORE_RUNTIME_LOG_RETENTION_DAYS", "")
    )
    opus_model_id = (
        os.environ.get("BEDROCK_OPUS_MODEL", "").strip()
        or required["model_id"]
    )
    sonnet_model_id = (
        os.environ.get("BEDROCK_SONNET_MODEL", "").strip()
        or required["model_id"]
    )
    client_secret_arn = (
        os.environ.get("COGNITO_CLIENT_SECRET_ARN", "").strip() or None
    )
    db_region = os.environ.get("DB_REGION", "").strip() or _region_from_arn(
        required["db_cluster_arn"], region
    )
    db_name = os.environ.get("DB_NAME", "pellier")
    deploy_env = os.environ.copy()
    deploy_env.update({"AWS_REGION": region, "AWS_DEFAULT_REGION": region})

    result: dict[str, Any] = {
        "status": "provisioning",
        "region": region,
        "cli": {"package": AGENTCORE_CLI},
        "lambdas": {},
        "gateway": {},
        "memory": {},
        "observability": {},
        "policy": {},
        "runtime": {},
        "verification": {},
    }

    # Read before the first checkpoint replaces it.
    earlier_observability = (
        _earlier_observability(output_path, region) if args.mode == "full" else {})
    _keep_earlier_records(result, earlier_observability)

    # Background threads never touch ``result``: they queue what they created, and the
    # main thread applies it at its next checkpoint, so the receipt has one writer.
    queued: list[tuple[Callable[[dict[str, Any]], None], dict[str, Any]]] = []
    queued_lock = threading.Lock()

    def queue_for_receipt(apply: Callable[[dict[str, Any]], None]) -> Callable[[dict[str, Any]], None]:
        def record(payload: dict[str, Any]) -> None:
            with queued_lock:
                queued.append((apply, payload))
        return record

    def checkpoint() -> None:
        with queued_lock:
            pending = queued[:]
            queued.clear()
        for apply, payload in pending:
            apply(payload)
        _carry_first_cleanup(result["observability"], earlier_observability)
        result["updated_at"] = datetime.now(timezone.utc).isoformat()
        _write_result(output_path, result)

    def stage(name: str) -> None:
        result["stage"] = name
        checkpoint()
        line = _stage_line(name)
        if line:
            print(line, flush=True)

    def apply_trace_log_group(group: dict[str, Any]) -> None:
        trace_log_groups = result["observability"].setdefault(
            "trace_log_groups",
            {
                "groups": [],
                "kms_key_arn": required["runtime_log_kms_key_arn"],
                "retention_days": runtime_log_retention_days,
            },
        )
        groups = trace_log_groups.setdefault("groups", [])
        groups[:] = [
            existing
            for existing in groups
            if existing.get("name") != group.get("name")
        ]
        groups.append(group)

    def apply_transaction_search(receipt: dict[str, Any]) -> None:
        result["observability"]["transaction_search"] = receipt

    def checkpoint_runtime_log_group(group: dict[str, Any]) -> None:
        result["observability"]["runtime_log_group"] = group
        checkpoint()

    def checkpoint_service_log_group(kind: str, group: dict[str, Any]) -> None:
        result["observability"].setdefault(kind, {})["log_group_protection"] = group
        checkpoint()

    background: ThreadPoolExecutor | None = None
    progress = (
        Progress("Deploying the restored original files to AgentCore" if args.reset_to_starters
                 else "Deploying your changes to AgentCore")
        if args.mode == "participant" else None
    )
    try:
        stage("managed resource provisioning")
        sts = boto3.client("sts", region_name=region, config=AWS_CONFIG)
        caller = sts.get_caller_identity()
        account_id = caller["Account"]
        result["account_id"] = account_id
        partition = str(caller.get("Arn", "arn:aws:")).split(":", 2)[1]
        local_schema = _verify_local_schema()
        result["verification"]["local_tool_schema"] = local_schema
        lab4_rule_check = _lab4_rule_gate(repo)
        result["verification"]["lab4_rule_check"] = lab4_rule_check

        # A participant update creates no log group and activates no telemetry,
        # so the readiness that governs those resources is not its gate.
        if args.mode == "participant":
            return _participant_then_move(
                lambda: _participant_update(
                    repo=repo,
                    deploy_dir=deploy_dir,
                    output_path=output_path,
                    region=region,
                    required=required,
                    opus_model_id=opus_model_id,
                    sonnet_model_id=sonnet_model_id,
                    client_secret_arn=client_secret_arn,
                    account_id=account_id,
                    identity=identity,
                    env=deploy_env,
                    result=result,
                    checkpoint=checkpoint,
                    reset_to_starters=args.reset_to_starters,
                    progress=progress,
                ),
                lambda: move_onto_agentcore(
                    repo, credit_rule_ready=lab4_rule_check == workshop_check.PASSED,
                    progress=progress,
                ),
                reset_to_starters=args.reset_to_starters,
            )

        _require_release_log_protection(
            required["runtime_log_kms_key_arn"], runtime_log_retention_days,
        )
        _verify_log_kms_key(
            required["runtime_log_kms_key_arn"], region=region,
            account_id=account_id, partition=partition,
        )
        # Transaction Search takes minutes to turn ACTIVE (361 s on 2026-10-18). No
        # workshop resource emits a span until Gateway and Memory tracing are enabled
        # below, and the Runtime is first invoked after that, so the trace log groups
        # and the activation run beside the Lambdas and the deploys and are joined
        # before that tracing starts.
        background = ThreadPoolExecutor(max_workers=2, thread_name_prefix="provision")

        def activate_transaction_search() -> None:
            record = queue_for_receipt(apply_transaction_search)
            record(_configure_transaction_search(
                region=region,
                account_id=account_id,
                partition=partition,
                on_cleanup_state=record,
            ))

        trace_future = background.submit(
            _ensure_trace_log_groups,
            region=region,
            kms_key_arn=required["runtime_log_kms_key_arn"],
            retention_days=runtime_log_retention_days,
            on_cleanup_state=queue_for_receipt(apply_trace_log_group),
            activate_transaction_search=activate_transaction_search,
            allow_existing_changes=(
                os.environ.get(_SHARED_TRACE_LOG_CHANGES_ENV, "").strip().lower()
                == "true"
            ),
        )
        _ensure_data_api_enabled(db_region, required["db_cluster_arn"])

        _ensure_store_tools_login(db_region, required, db_name)
        lambda_arns = _deploy_lambdas(
            repo=repo,
            deploy_dir=deploy_dir,
            region=region,
            db_region=db_region,
            db_cluster_arn=required["db_cluster_arn"],
            store_tools_secret_arn=required["store_tools_secret_arn"],
            operator_tools_secret_arn=required["operator_tools_secret_arn"],
            db_name=db_name,
            identity=identity,
        )
        result["lambdas"] = {
            surface: {"function_arn": arn}
            for surface, arn in lambda_arns.items()
        }

        # Memory exists after the first deploy. Its proof waits minutes for AWS to
        # extract records, so it runs beside the policy deploys and the checks below.
        memory_future: Future[dict[str, Any]] | None = None

        def start_memory_proof(first_state: dict[str, Any]) -> None:
            nonlocal memory_future
            first_memory = _require_state_resource(first_state, "memories", identity.memory_name)
            memory_future = background.submit(
                _seed_memory,
                repo=repo,
                memory_id=str(first_memory["memoryId"]),
                region=region,
                env=deploy_env,
            )

        agentcore_deployment_started_at = datetime.now(timezone.utc)
        root, state = _deploy_cli_project(
            repo=repo,
            account_id=account_id,
            region=region,
            cognito_pool=required["cognito_pool"],
            cognito_client=required["cognito_client"],
            lambda_arns=lambda_arns,
            model_id=required["model_id"],
            opus_model_id=opus_model_id,
            sonnet_model_id=sonnet_model_id,
            workshop_id=required["workshop_id"],
            env=deploy_env,
            identity=identity,
            after_first_deploy=start_memory_proof,
        )
        result["cli"]["project_root"] = str(root)

        runtime_state = _require_state_resource(state, "runtimes", identity.runtime_name)
        memory_state = _require_state_resource(state, "memories", identity.memory_name)
        gateway_state = _require_gateway_state(state, identity.gateway_name)
        policy_state = _require_state_resource(
            state, "policyEngines", identity.policy_engine_name
        )
        runtime_arn = str(runtime_state["runtimeArn"])
        memory_id = str(memory_state["memoryId"])
        gateway_id = str(gateway_state["gatewayId"])
        gateway_arn = str(gateway_state["gatewayArn"])
        gateway_url = str(gateway_state.get("gatewayUrl", ""))
        from output_guardrail import ensure_permission
        result["verification"]["output_guardrail_configuration"] = ensure_permission(
            boto3.client("bedrock-agentcore-control", region_name=region, config=AWS_CONFIG),
            boto3.client("iam", region_name=region, config=AWS_CONFIG),
            gateway_id=gateway_id, region=region,
        )
        policy_engine_id = str(policy_state["policyEngineId"])
        if not gateway_url:
            raise RuntimeError("AgentCore CLI state did not include Gateway URL")

        control_plane_audit = _verify_agentcore_control_plane_audit(
            region=region,
            deployment_started_at=agentcore_deployment_started_at,
            runtime_arn=runtime_arn,
            gateway_arn=gateway_arn,
            memory_id=memory_id,
            policy_engine_id=policy_engine_id,
        )
        result["observability"]["control_plane_audit"] = control_plane_audit
        result["verification"]["control_plane_audit_verified"] = True

        result["runtime"] = {
            "runtime_arn": runtime_arn,
            "agent_model_id": required["model_id"],
            "opus_model_id": opus_model_id,
            "sonnet_model_id": sonnet_model_id,
        }
        result["operator_runtime"] = {
            "runtime_arn": str(_require_state_resource(state, "runtimes", identity.operator_runtime_name)["runtimeArn"]),
        }
        runtime_log_group = _ensure_runtime_log_group(
            region=region,
            runtime_arn=runtime_arn,
            kms_key_arn=required["runtime_log_kms_key_arn"],
            retention_days=runtime_log_retention_days,
            on_cleanup_state=checkpoint_runtime_log_group,
        )
        result["observability"]["runtime_log_group"] = runtime_log_group
        def checkpoint_operator_log(group):
            result["observability"]["operator_runtime_log_group"] = group
            checkpoint()

        operator_log_group = _ensure_runtime_log_group(
            region=region, runtime_arn=result["operator_runtime"]["runtime_arn"],
            kms_key_arn=required["runtime_log_kms_key_arn"], retention_days=runtime_log_retention_days,
            on_cleanup_state=checkpoint_operator_log,
        )
        result["observability"]["operator_runtime_log_group"] = operator_log_group
        checkpoint()
        encrypted, bounded = _log_protection_checks(
            [runtime_log_group, operator_log_group],
            kms_key_arn=required["runtime_log_kms_key_arn"],
            retention_days=runtime_log_retention_days,
        )
        result["verification"]["runtime_log_group_encrypted"] = encrypted
        result["verification"]["runtime_log_group_retention_bounded"] = bounded
        result["memory"] = {
            "memory_id": memory_id,
            "memory_arn": memory_state.get("memoryArn"),
        }
        result["gateway"] = {
            "gateway_id": gateway_id,
            "gateway_arn": gateway_arn,
            "gateway_url": gateway_url,
        }
        result["policy"] = {
            "policy_engine_id": policy_engine_id,
            "policy_engine_arn": policy_state.get("policyEngineArn"),
            "mode": "ENFORCE",
            "gated_tool": "give_store_credit",
        }

        control_proof = _verify_gateway_control_plane(
            region=region,
            gateway_id=gateway_id,
        )
        result["verification"]["gateway_control_plane"] = control_proof
        result["verification"]["targets_attached"] = (
            control_proof["target_count"] == len(EXPECTED_TARGETS)
        )

        # Identity reaches Cedar as a claim, so the pool's pre-token trigger is
        # part of the authorization boundary and deploys before any token is
        # minted for a proof. The map is read from customers.cognito_username,
        # the column RLS reads; the database seed writes it before this
        # deployment. An empty map is a provisioning failure because no shopper
        # would carry a customer claim.
        claim_trigger = _deploy_claim_trigger(
            region=region,
            user_pool_id=required["cognito_pool"],
            db_cluster_arn=required["db_cluster_arn"],
            db_secret_arn=required["db_secret_arn"],
        )
        result["identity"] = {"claim_trigger": claim_trigger}
        result["verification"]["claim_trigger_attached"] = (
            claim_trigger["lambdaConfig"].get("PreTokenGenerationConfig", {}).get("LambdaVersion")
            == "V2_0"
        )
        result["verification"]["claim_trigger_mapped_users"] = claim_trigger["mappedUsers"]
        checkpoint()

        # Gateway spans, including the policy engine's own decision attributes,
        # reach aws/spans only once trace delivery is configured on the Gateway.
        stage("trace log groups and Transaction Search (started before the Lambdas)")
        trace_log_groups = trace_future.result()
        result["observability"]["trace_log_groups"] = trace_log_groups
        checkpoint()
        encrypted, bounded = _trace_protection_checks(trace_log_groups["groups"])
        result["verification"]["trace_log_groups_encrypted"] = encrypted
        result["verification"]["trace_log_groups_retention_bounded"] = bounded
        result["verification"]["transaction_search_ready"] = True

        gateway_observability = _enable_gateway_observability(
            region=region,
            account_id=account_id,
            gateway_arn=gateway_arn,
            gateway_id=gateway_id,
            kms_key_arn=required["runtime_log_kms_key_arn"],
            retention_days=runtime_log_retention_days,
            on_cleanup_state=lambda group: checkpoint_service_log_group("gateway", group),
        )
        result["observability"]["gateway"] = gateway_observability
        result["verification"]["gateway_tracing_enabled"] = bool(
            gateway_observability.get("traces_delivery_id")
        )
        checkpoint()

        memory_observability = _enable_memory_observability(
            region=region, account_id=account_id,
            memory_arn=str(memory_state["memoryArn"]), memory_id=memory_id,
            kms_key_arn=required["runtime_log_kms_key_arn"],
            retention_days=runtime_log_retention_days,
            on_cleanup_state=lambda group: checkpoint_service_log_group("memory", group),
        )
        result["observability"]["memory"] = memory_observability
        result["verification"]["memory_tracing_enabled"] = bool(memory_observability["traces_delivery_id"])
        encrypted, bounded = _log_protection_checks(
            [gateway_observability["log_group_protection"], memory_observability["log_group_protection"]],
            kms_key_arn=required["runtime_log_kms_key_arn"],
            retention_days=runtime_log_retention_days,
        )
        result["verification"]["service_log_groups_encrypted"] = encrypted
        result["verification"]["service_log_groups_retention_bounded"] = bounded
        checkpoint()

        access_token, smoke_username = _cognito_access_token(
            region=region,
            user_pool_id=required["cognito_pool"],
            client_id=required["cognito_client"],
            credentials_secret_arn=required["credentials_secret"],
            client_secret_arn=client_secret_arn,
            expect_customer_claim=True,
        )
        live_gateway = _discover_live_gateway_tools(
            deploy_dir=deploy_dir,
            gateway_url=gateway_url,
            access_token=access_token,
        )
        result["verification"]["gateway_tools_discovered"] = True
        result["verification"]["gateway_tool_count"] = live_gateway["count"]
        result["verification"]["gateway_tool_names"] = live_gateway[
            "canonical_names"
        ]
        result["verification"]["gateway_prefixed_tool_names"] = live_gateway[
            "prefixed_names"
        ]

        stage("memory extraction and retrieval (started after the first deploy, maximum 1200s)")
        if memory_future is None:
            raise RuntimeError("The memory proof did not start after the first deploy")
        memory_seed = memory_future.result()
        result["memory"]["seed"] = memory_seed
        result["verification"]["memory_seeded"] = memory_seed.get("status") == "ready"
        result["verification"]["memory_extraction_verified"] = (
            memory_seed.get("acceptance", {}).get("status") == "ready"
            and memory_seed["acceptance"].get("memoryId") == memory_id
            and set(REQUIRED_STRATEGIES) <= set(memory_seed["acceptance"].get("strategies", {}))
        )

        stage("live policy allow and deny")
        proof_env = deploy_env.copy()
        proof_env.update(
            {
                "AGENTCORE_GATEWAY_URL": gateway_url,
                "COGNITO_POOL_ID": required["cognito_pool"],
                "COGNITO_CLIENT_ID": required["cognito_client"],
                "COGNITO_TEST_CREDENTIALS_SECRET_ARN": required["credentials_secret"],
            }
        )
        if client_secret_arn:
            proof_env["COGNITO_CLIENT_SECRET_ARN"] = client_secret_arn
        policy_proof = _live_policy_proof(
            repo=repo,
            deploy_dir=deploy_dir,
            env=proof_env,
            probe_id=_policy_probe_id(identity.suffix),
        )
        result["verification"]["live_policy_allow"] = True
        result["verification"]["live_policy_deny"] = True
        result["verification"]["live_policy_proof"] = policy_proof

        stage("authenticated shopper Runtime")
        runtime_smoke = _authenticated_runtime_smoke(
            root=root,
            access_token=access_token,
            username=smoke_username,
            env=deploy_env,
            expected_fingerprint=_rendered_build_fingerprint(root),
            identity=identity,
        )
        result["verification"]["authenticated_runtime_invoke_smoke"] = True
        result["verification"]["runtime_invoke_smoke"] = runtime_smoke
        result["verification"]["runtime_build_fingerprint_match"] = runtime_smoke[
            "build_fingerprint_match"
        ]
        stage("unified agent, model and tool trace (maximum 900s)")
        result["verification"]["operator_runtime_smoke"] = _operator_runtime_smoke(
            region=region, required=required, client_secret_arn=client_secret_arn,
            runtime_arn=result["operator_runtime"]["runtime_arn"], expected_fingerprint=_rendered_build_fingerprint(root),
            root=root,
        )
        result["verification"]["operator_runtime_verified"] = True
        trace_proof = _wait_for_unified_trace(
            root=root,
            session_id=runtime_smoke["session_id"],
            runtime_arn=runtime_arn,
            env=deploy_env,
            identity=identity,
        )
        result["observability"]["unified_trace"] = trace_proof
        result["verification"]["unified_trace_delivered"] = True
        result["verification"]["unified_trace_agent_span"] = trace_proof["agent_span"]
        result["verification"]["unified_trace_model_span"] = trace_proof["model_span"]
        result["verification"]["unified_trace_tool_span"] = trace_proof["tool_span"]
        result["verification"]["unified_trace_agent_input"] = trace_proof[
            "agent_input_observed"
        ]
        result["verification"]["unified_trace_agent_output"] = trace_proof[
            "agent_output_observed"
        ]
        result["verification"]["unified_trace_tool_io_sanitized"] = trace_proof[
            "tool_input_output_sanitized"
        ]
        result["verification"]["unified_trace_tool_io_structured"] = trace_proof[
            "tool_input_output_structured"
        ]
        result["verification"]["unified_trace_step_latency"] = trace_proof[
            "step_latency_observed"
        ]
        result["verification"]["unified_trace_content_redacted"] = bool(
            trace_proof.get("content_redacted")
        )

        required_checks = (
            "operator_runtime_verified",
            "targets_attached",
            "gateway_tools_discovered",
            "memory_seeded",
            "memory_extraction_verified",
            "live_policy_allow",
            "live_policy_deny",
            "authenticated_runtime_invoke_smoke",
            "transaction_search_ready",
            "trace_log_groups_encrypted",
            "trace_log_groups_retention_bounded",
            "control_plane_audit_verified",
            "runtime_log_group_encrypted",
            "memory_tracing_enabled",
            "service_log_groups_encrypted",
            "service_log_groups_retention_bounded",
            "runtime_log_group_retention_bounded",
            "unified_trace_delivered",
            "unified_trace_agent_span",
            "unified_trace_model_span",
            "unified_trace_tool_span",
            "unified_trace_tool_io_sanitized",
            "unified_trace_step_latency",
        )
        # What a complete trace contains depends on whether the Runtime was told
        # to redact model content, which it is by default. Under redaction the
        # trace carries no prompt, completion, or tool payload at all, and
        # `_summarize_trace_records` has already refused any that leaked. Asking
        # for the content anyway failed a correct deployment for doing the
        # private thing (live, 2026-09-10).
        if result["verification"]["unified_trace_content_redacted"]:
            required_checks += ("unified_trace_content_redacted",)
        else:
            required_checks += (
                "unified_trace_agent_input",
                "unified_trace_agent_output",
                "unified_trace_tool_io_structured",
            )
        missing = [
            check
            for check in required_checks
            if result["verification"].get(check) is not True
        ]
        if missing:
            raise RuntimeError(
                "Managed readiness checks did not pass: " + ", ".join(missing)
            )
        result["status"] = "ready"
        checkpoint()
        print(json.dumps({"status": "ready", "output_json": str(output_path)}))
        return 0
    except (ClientError, RuntimeError, OSError, ValueError) as exc:
        result["status"] = "failed"
        result["error"] = str(exc)
        checkpoint()
        if progress is not None:
            # The receipt keeps the error; the participant needs it on screen too.
            progress.fail()
            print(f"Deploy failed: {exc}", file=sys.stderr, flush=True)
        print(
            json.dumps(
                {"status": "failed", "output_json": str(output_path)}
            ),
            file=sys.stderr,
        )
        return 1
    finally:
        if progress is not None:
            progress.fail()  # a step still running here was interrupted
        if background is not None:
            # After a failure, Transaction Search or the memory proof may still be
            # running. Wait for them, so what they created reaches the receipt that
            # teardown reads.
            background.shutdown(wait=True)
            checkpoint()


if __name__ == "__main__":
    raise SystemExit(main())
