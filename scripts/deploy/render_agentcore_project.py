#!/usr/bin/env python3
"""Render Pellier's declarative AgentCore CLI project.

The AgentCore CLI owns Runtime, Memory, Gateway, Gateway target registrations,
AgentCore-managed service roles, and Policy. ``deploy_lambda.py`` separately
owns the external Lambda functions and their Lambda execution roles. This
renderer only writes CLI project inputs; it does not call AgentCore
control-plane APIs.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import shutil
import sys
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any, NamedTuple

from output_guardrail import policy as output_guardrail_policy
from runtime_log_delivery import runtime_telemetry_environment

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "pellier" / "backend"))
from services.memory_contract import EVENT_EXPIRY_DAYS, strategy_configurations

from gateway_tool_schemas import (
    OWNER_SCOPED_GATEWAY_TOOLS,
    TOOL_SCHEMAS,
    schema_for,
    workshop_target_tools,
)
from gateway_tool_schemas import OPERATOR_SCHEMA, OPERATOR_TARGET


AGENTCORE_CLI = "@aws/agentcore@0.29.0"
# The CDK project that CLI vends names tilde ranges, so every provision resolved its own
# tree. This lockfile holds the tree the 2026-11-01 test events installed: npm 11.19.1
# (Node 24.22.2) resolved the scaffold's package.json, kept verbatim beside it, with
# --package-lock-only --before=2026-11-02T02:00:00Z. CI audits it and GitHub's dependency
# graph reads it. A new CLI pin needs a new directory, proven on a test event.
AGENTCORE_CDK_LOCKFILE = (
    Path(__file__).resolve().parent
    / f"agentcore-cdk-{AGENTCORE_CLI.rsplit('@', 1)[1]}"
    / "package-lock.json"
)

# StackProps from the pinned CLI's agentcore/cdk/bin/cdk.ts scaffold. Keep this
# customization separate from resource naming: labels must not select a new stack.
_CDK_STACK_TAGS = """      tags: {
        'agentcore:project-name': spec.name,
        'agentcore:target-name': target.name,
      },"""
_CDK_STACK_TAGS_WITH_PROJECT = _CDK_STACK_TAGS.replace(
    "      tags: {\n", "      tags: {\n        ...spec.tags,\n", 1
)


# The AgentCore Runtime platform version every runtime in the project is created
# with. From 2026-11-12 AWS creates a runtime that names no version on V2. Pellier
# stays on V1 until AWS retires it; PELLIER_RUNTIME_PLATFORM_VERSION=V2 in
# pellier/backend/.env, which every deploy reads, is kept for that day's test event.
# The pinned CLI has no setting for it, so an Aspect in the reviewed scaffold writes
# it into each AWS::BedrockAgentCore::Runtime the CDK app synthesizes.
# workshop_doctor.py --runtimes confirms it in the readiness record.
PINNED_RUNTIME_PLATFORM = "V1"
RUNTIME_PLATFORM_VERSIONS = ("V1", "V2")
_CDK_LIB_IMPORT = "import { App, type Environment } from 'aws-cdk-lib';"
_CDK_LIB_IMPORT_WITH_ASPECTS = (
    "import { App, Aspects, CfnResource, type Environment } from 'aws-cdk-lib';"
)
_CDK_SYNTH = "\n  app.synth();\n"
_CDK_PLATFORM_PIN = """
  // Pellier: the AgentCore Runtime platform version (render_agentcore_project.py).
  Aspects.of(app).add({
    visit(node) {
      if (
        node instanceof CfnResource &&
        node.cfnResourceType === 'AWS::BedrockAgentCore::Runtime'
      ) {
        node.addPropertyOverride('PlatformVersion', '{version}');
      }
    },
  });
  app.synth();
"""
_PIN_BEFORE, _PIN_AFTER = _CDK_PLATFORM_PIN.split("{version}")
_CDK_PLATFORM_PIN_PATTERN = re.compile(
    re.escape(_PIN_BEFORE) + "(V[12])" + re.escape(_PIN_AFTER)
)


def runtime_platform_version() -> str:
    """The AgentCore Runtime platform version to deploy: V1 unless V2 is under test."""
    value = (os.environ.get("PELLIER_RUNTIME_PLATFORM_VERSION", "").strip().upper()
             or PINNED_RUNTIME_PLATFORM)
    if value not in RUNTIME_PLATFORM_VERSIONS:
        raise SystemExit(
            f"PELLIER_RUNTIME_PLATFORM_VERSION must be V1 or V2, not {value!r}"
        )
    return value


def _unsupported_scaffold(entrypoint: Path) -> SystemExit:
    return SystemExit(
        f"Unsupported {AGENTCORE_CLI} CDK scaffold in {entrypoint}; "
        "review the pinned scaffold before deploying governed labels"
    )


def _reviewed_edit(source: str, original: str, edited: str, entrypoint: Path) -> str:
    """Apply one reviewed scaffold edit exactly once, or keep it if already applied."""
    if source.count(original) == 0 and source.count(edited) == 1:
        return source
    if source.count(original) != 1 or source.count(edited) != 0:
        raise _unsupported_scaffold(entrypoint)
    return source.replace(original, edited, 1)


def _pin_platform_version(source: str, version: str, entrypoint: Path) -> str:
    """Insert the Runtime platform Aspect before synthesis, or set its version."""
    pin = _CDK_PLATFORM_PIN.replace("{version}", version)
    found = _CDK_PLATFORM_PIN_PATTERN.findall(source)
    if len(found) == 1:
        return _CDK_PLATFORM_PIN_PATTERN.sub(lambda _match: pin, source)
    if found or source.count(_CDK_SYNTH) != 1:
        raise _unsupported_scaffold(entrypoint)
    return source.replace(_CDK_SYNTH, pin, 1)


def _customize_governed_cdk_scaffold(config_dir: Path, platform_version: str) -> None:
    """Merge project labels and pin the Runtime platform in the reviewed 0.29.0 scaffold.

    Every edit is checked before the file is written, so an unrecognized scaffold is
    left exactly as the CLI wrote it.
    """
    entrypoint = config_dir / "cdk" / "bin" / "cdk.ts"
    if not entrypoint.exists() and not entrypoint.parent.parent.exists():
        # Configuration-only rendering is also supported. The provisioner creates
        # the CLI scaffold before rendering a project that it will deploy.
        return
    source = entrypoint.read_text(encoding="utf-8")
    edited = _reviewed_edit(source, _CDK_STACK_TAGS, _CDK_STACK_TAGS_WITH_PROJECT, entrypoint)
    edited = _reviewed_edit(edited, _CDK_LIB_IMPORT, _CDK_LIB_IMPORT_WITH_ASPECTS, entrypoint)
    edited = _pin_platform_version(edited, platform_version, entrypoint)
    if edited != source:
        entrypoint.write_text(edited, encoding="utf-8")


def _deployment_suffix(value: str | None = None) -> str:
    """An optional label that isolates a second deployment in one account.

    ``PELLIER_DEPLOYMENT_SUFFIX=rc`` renders ``pellier-rc`` resources and a
    ``pellierrc`` CLI project beside a live ``pellier`` set, so a release
    candidate can be deployed and proved without touching the environment a
    workshop or a demo is running on. Empty by default, which is what every
    workshop box uses. Lowercase letters and digits only, so the label is valid
    in every resource name it lands in; the CLI project name in particular
    accepts nothing but letters and digits.
    """
    raw = (os.environ.get("PELLIER_DEPLOYMENT_SUFFIX", "") if value is None else value).strip().lower()
    if raw and not re.fullmatch(r"[a-z][a-z0-9]{0,11}", raw):
        raise SystemExit(
            "PELLIER_DEPLOYMENT_SUFFIX must be 1-12 lowercase letters or digits"
        )
    return raw


class DeploymentIdentity(NamedTuple):
    suffix: str
    project_name: str
    runtime_name: str
    memory_name: str
    gateway_name: str
    policy_engine_name: str
    server_prefix: str

    @property
    def operator_runtime_name(self) -> str:
        return self.runtime_name.removesuffix("orchestrator") + "operator"


def deployment_identity(suffix: str | None = None) -> DeploymentIdentity:
    """Resolve one immutable set of names after configuration is available."""
    suffix = _deployment_suffix(suffix)
    dash = f"-{suffix}" if suffix else ""
    under = f"_{suffix}" if suffix else ""
    return DeploymentIdentity(
        suffix, f"pellier{suffix}", f"pellier{under}_orchestrator",
        f"Pellier{suffix.capitalize()}Memory",
        f"pellier{dash}-gateway", f"pellier{under}_policy_engine", f"pellier{dash}",
    )


def deployment_identity_from_repo(repo: Path) -> DeploymentIdentity:
    """Read only the saved label as data; explicit process input always wins."""
    if "PELLIER_DEPLOYMENT_SUFFIX" in os.environ:
        return deployment_identity()
    for path in (repo / "pellier/backend/.env", repo / ".env"):
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            key, separator, value = line.strip().partition("=")
            if separator and key.strip() == "PELLIER_DEPLOYMENT_SUFFIX":
                return deployment_identity(value.strip().strip("\"'"))
    return deployment_identity("")


# Compatibility aliases for consumers that inspect the default identity. The
# provisioner passes a resolved identity after loading its saved configuration.
_IDENTITY = deployment_identity()
DEPLOYMENT_SUFFIX = _IDENTITY.suffix
PROJECT_NAME = _IDENTITY.project_name
RUNTIME_NAME = _IDENTITY.runtime_name
MEMORY_NAME = _IDENTITY.memory_name
GATEWAY_NAME = _IDENTITY.gateway_name
POLICY_ENGINE_NAME = _IDENTITY.policy_engine_name


def customer_claim_resource_names() -> tuple[str, str]:
    """Resolve trigger names after callers have loaded their environment."""
    function = f"{deployment_identity().server_prefix}-cognito-customer-claim"
    return function, f"{function}-role"


# The one Gateway target. Cedar action ids embed it, so a policy that names
# ``pellier-store-tools___give_store_credit`` matches only that target's tool.
STORE_TARGET = "pellier-store-tools"
GIVE_STORE_CREDIT_ACTION = f"{STORE_TARGET}___give_store_credit"
WORKSHOP_RUNTIME_EXPOSURE = "public-workshop-only"

# The catalog reads a shopper may call. Every other published tool needs its
# own permit: the two owner-scoped reads, the caller-bound handoff and the
# staff-only credit.
SHOPPER_SAFE_TOOLS: frozenset[str] = frozenset({
    "search_products",
    "browse_department",
    "compare_products",
    "check_stock",
    "get_return_policy",
})

# The handoff may open a credit request on a customer's case, so the customer it
# names must be the caller's own. Naming no customer stays open to any caller.
CALLER_BOUND_TOOL = "ask_a_person"

# The packaged-file list and the digest algorithm live in the backend so that
# what is staged and what is fingerprinted cannot drift apart. Import them
# rather than keeping a second copy of the tuple here: a file added to the
# runtime but not to the shared list would ship unfingerprinted, weakening the
# executed-revision proof silently instead of failing loudly.
_BACKEND_DIR = Path(__file__).resolve().parents[2] / "pellier" / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from services.build_fingerprint import (  # noqa: E402
    FINGERPRINT_ENV_VAR,
    RUNTIME_DEPENDENCY_FILES,
    RUNTIME_SKILL_FILES,
    RUNTIME_SOURCE_FILES,
    compute_fingerprint,
)


def project_root(repo: Path, deployment_suffix: str | None = None) -> Path:
    return repo / ".agentcore-project" / deployment_identity(deployment_suffix).project_name


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n")


def _render_runtime_source(root: Path, backend_dir: Path) -> tuple[Path, str]:
    """Stage the source files reachable from the managed entrypoint, and digest them.

    The checked-in skills are staged inside the bundle's ``skills`` package,
    because the bundle has no repository root for the loader to look beside.

    Returns the staged directory and the content fingerprint of what was staged.
    The fingerprint is injected as an environment variable on the runtime rather
    than written into a staged file, so it cannot alter the very bytes it
    describes.
    """
    runtime_dir = root / "runtime-src"
    shutil.rmtree(runtime_dir, ignore_errors=True)
    runtime_dir.mkdir(parents=True)

    for relative in RUNTIME_DEPENDENCY_FILES:
        shutil.copy2(backend_dir / relative, runtime_dir / relative)
    staged = [(backend_dir / relative, runtime_dir / relative) for relative in RUNTIME_SOURCE_FILES]
    repo_root = backend_dir.parents[1]
    staged += [(repo_root / relative, runtime_dir / relative) for relative in RUNTIME_SKILL_FILES]
    for source, destination in staged:
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)

    # Digest the staged copy, not the working tree: this is the thing that ships.
    return runtime_dir, compute_fingerprint(runtime_dir, skills_root=runtime_dir)


# The CLI builds the Runtime's CodeZip with `uv pip install -r pyproject.toml`, which takes
# the newest release of every dependency and never reads uv.lock. On test event 17 that put
# strands-agents 1.62.0 and mcp 2.1.1 on the Runtime against a lock of 1.48.0 and 1.30.0, so
# code the tests passed failed on AgentCore. uv applies UV_CONSTRAINT to that install.
RUNTIME_CONSTRAINTS_FILE = "runtime-constraints.txt"


def runtime_build_environment(root: Path, env: Mapping[str, str]) -> dict[str, str]:
    """``env`` plus ``UV_CONSTRAINT``: the staged uv.lock's exact versions, so a deploy builds
    the Runtime the tests ran. The file sits beside ``runtime-src`` and is not packaged.

    Raises:
        RuntimeError: the staged lock cannot be read, so the build could not be pinned.
    """
    lock = root / "runtime-src" / "uv.lock"
    try:
        packages = tomllib.loads(lock.read_text(encoding="utf-8"))["package"]
    except (OSError, KeyError, tomllib.TOMLDecodeError) as exc:
        raise RuntimeError(
            f"cannot pin the Runtime build to {lock} ({exc}); render the project again so "
            "runtime-src holds pyproject.toml and uv.lock") from exc
    pins = sorted(f"{package['name']}=={package['version']}" for package in packages
                  if "virtual" not in (package.get("source") or {}))
    constraints = root / RUNTIME_CONSTRAINTS_FILE
    constraints.write_text("\n".join(pins) + "\n", encoding="utf-8")
    return {**env, "UV_CONSTRAINT": str(constraints)}


CUSTOMER_CLAIM = "custom:customer_id"
STAFF_CLAIM = "custom:staff_scope"
STAFF_RETURNS_SCOPE = "returns"
OAUTH_PRINCIPAL = "principal is AgentCore::OAuthUser"


def access_token_authorizer(discovery_url: str, client_id: str) -> dict[str, Any]:
    """Use the same access-token contract at both managed entry points.

    Cognito access tokens use client_id; an ID-token audience is not an API
    permission. The token-use condition also protects direct Gateway callers.
    """
    return {"customJwtAuthorizer": {
        "discoveryUrl": discovery_url,
        "allowedClients": [client_id],
        "customClaims": [{
            "inboundTokenClaimName": "token_use",
            "inboundTokenClaimValueType": "STRING",
            "authorizingClaimMatchValue": {
                "claimMatchOperator": "EQUALS",
                "claimMatchValue": {"matchValueString": "access"},
            },
        }],
    }}


def _gateway_resource(gateway_arn: str) -> str:
    """The resource clause every tool-specific policy must carry.

    The service rejects ``resource is AgentCore::Gateway`` once the action is
    constrained ("constrain the resource to a specific AgentCore::Gateway
    resource when creating tool-specific policies", live 2026-09-09), and the
    CLI passes statements through verbatim. So the ARN is a render-time input,
    which is why policies render only after the Gateway exists.
    """
    if not gateway_arn or not gateway_arn.startswith("arn:"):
        raise SystemExit(
            "refusing to render Cedar policies without the deployed Gateway ARN; "
            "render policies after the first deploy, with --gateway-arn"
        )
    return f'resource == AgentCore::Gateway::"{gateway_arn}"'


def _customer_scoped_permit_statement(action: str, gateway_arn: str) -> str:
    """Permit a customer-scoped read only for the customer the token names.

    The principal is typed: an untyped ``hasTag`` rule fails validation because
    an IAM principal carries no tags, so the analyzer reports it as denying
    every request. ``custom:customer_id`` is stamped by the Cognito pre-token
    trigger from the principal mapping, never from anything a shopper can
    write, and Cedar sees it as a principal tag (live-proved 2026-09-09).
    """
    return (
        f"permit ({OAUTH_PRINCIPAL}, action == AgentCore::Action::\"{action}\", "
        f"{_gateway_resource(gateway_arn)})\n"
        "when {\n"
        f'  principal.hasTag("{CUSTOMER_CLAIM}") &&\n'
        "  context.input has customer_id &&\n"
        f'  principal.getTag("{CUSTOMER_CLAIM}") == context.input.customer_id\n'
        "};"
    )


def _caller_bound_permit_statement(action: str, gateway_arn: str) -> str:
    """Permit a call that names no customer, or names the token's own customer.

    ``ask_a_person`` takes an optional ``customer_id``. Without this condition a
    direct Gateway caller could open a credit request on another customer's
    case. The permit, not a forbid, carries the rule, so the tool stays
    discoverable to every authenticated caller. The right-hand ``has`` repeats
    the guard because Cedar's strict validator does not carry a negated ``has``
    across ``||``; without it the optional attribute read fails validation.
    """
    return (
        f"permit ({OAUTH_PRINCIPAL}, action == AgentCore::Action::\"{action}\", "
        f"{_gateway_resource(gateway_arn)})\n"
        "when {\n"
        "  !(context.input has customer_id) ||\n"
        "  (context.input has customer_id &&\n"
        f'   principal.hasTag("{CUSTOMER_CLAIM}") &&\n'
        f'   principal.getTag("{CUSTOMER_CLAIM}") == context.input.customer_id)\n'
        "};"
    )


def baseline_policies(*, gateway_arn: str) -> list[dict[str, Any]]:
    """The fail-closed Cedar baseline a fresh workshop provision installs.

    Every policy is a permit with a typed principal, pinned to one Gateway ARN,
    and every permit that touches customer data requires an identity claim
    the pre-token trigger stamped from a server-controlled mapping. There is
    no forbid in the baseline: Cedar is default-deny, forbid wins over permit,
    and a forbid scoped too widely would silently block the staff permit as
    well. The one forbid in the workshop is the Lab 4 rule a participant
    writes.

    THE PERMITS

    1. ``baseline_permit_workshop_tools`` is an EXACT allow-list of the
       catalog reads that expose no customer data (``SHOPPER_SAFE_TOOLS``).
       Never a wildcard: a wildcard hands every future published tool a permit
       the moment it appears. Any authenticated ``AgentCore::OAuthUser`` may
       call these. It is the one baseline policy created with
       ``IGNORE_ALL_FINDINGS``: semantic validation reports that breadth, which
       is the permit's purpose, as Overly Permissive and rejects it (measured on
       a live engine, 12 December 2026). Schema checks still run on it, and the
       exact allow-list is held by ``tests/test_fresh_policy_set.py``. Every
       other policy here keeps ``FAIL_ON_ANY_FINDINGS``.

    2. ``get_orders_owner_only`` and, once Lab 3A publishes it,
       ``get_tickets_owner_only`` are the two customer-scoped reads, each
       permitted only when ``custom:customer_id`` equals the requested
       ``customer_id``. The Lambda receives no verified principal, so this is
       the only place the caller's identity meets the caller-controlled input
       before the target runs. The owner-only permit for ``get_tickets`` lands
       in the same deployment as its publication.

    3. ``ask_a_person_caller_bound`` permits the handoff for any caller that
       names no customer, and otherwise only when ``custom:customer_id``
       equals the requested ``customer_id``. The tool can open a credit
       request on the named customer's case, so a direct Gateway caller must
       not name someone else.

    4. ``give_store_credit_staff_scope`` lets staff (principals whose
       ``custom:staff_scope`` is ``returns``) execute a store credit the
       operator desk confirmed. The desk calls the Gateway with the operator's
       own token, so the permit authorizes a person, not a service. No shopper
       permit names ``give_store_credit``, so a shopper token is denied it by
       default. This permit carries NO amount condition on purpose: the $100
       per-credit limit is the Lab 4 rule a participant authors as a forbid,
       and a baseline that imposed it would mask a broken participant policy.
       The $500 ceiling stays where it is, in the schema, the tool and the
       database CHECK, as a safety check distinct from authorization.

    A token with neither claim is an authenticated stranger. It may read the
    catalog and ask for a person without naming a customer, and nothing else.
    This is a teaching baseline, not a claim about a complete production posture.
    """
    gateway = _gateway_resource(gateway_arn)
    published = workshop_target_tools()
    allowed: list[str] = [
        f"{target}___{tool}"
        for target, tools in published.items()
        for tool in tools
        if tool in SHOPPER_SAFE_TOOLS
    ]
    if not allowed:
        raise SystemExit(
            "refusing to render a baseline permit that permits nothing; "
            "check UNPUBLISHED_TOOLS"
        )
    action_list = ",\n".join(
        f'    AgentCore::Action::"{action}"' for action in sorted(allowed)
    )
    policies: list[dict[str, Any]] = [
        {
            "name": "baseline_permit_workshop_tools",
            "description": (
                f"Permit exactly the {len(allowed)} catalog reads that expose no "
                "customer data. No wildcard, so a newly published tool is denied by default."
            ),
            "statement": (
                f"permit (\n  {OAUTH_PRINCIPAL},\n  action in [\n{action_list}\n  ],\n  {gateway}\n);"
            ),
            "validationMode": "IGNORE_ALL_FINDINGS",
            "enforcementMode": "ACTIVE",
        },
    ]
    for tool in sorted(OWNER_SCOPED_GATEWAY_TOOLS):
        target = next(
            (name for name, tools in published.items() if tool in tools), None
        )
        if target is None:
            continue
        policies.append({
            "name": f"{tool}_owner_only",
            "description": (
                f"Permit {tool} only when the token's customer claim names the requested customer"
            ),
            "statement": _customer_scoped_permit_statement(f"{target}___{tool}", gateway_arn),
            "validationMode": "FAIL_ON_ANY_FINDINGS",
            "enforcementMode": "ACTIVE",
        })
    caller_bound_target = next(
        (name for name, tools in published.items() if CALLER_BOUND_TOOL in tools), None
    )
    if caller_bound_target is not None:
        policies.append({
            "name": f"{CALLER_BOUND_TOOL}_caller_bound",
            "description": (
                f"Permit {CALLER_BOUND_TOOL} when it names no customer or the token's own"
            ),
            "statement": _caller_bound_permit_statement(
                f"{caller_bound_target}___{CALLER_BOUND_TOOL}", gateway_arn
            ),
            "validationMode": "FAIL_ON_ANY_FINDINGS",
            "enforcementMode": "ACTIVE",
        })
    policies.append({
        "name": "give_store_credit_staff_scope",
        "description": (
            "Permit staff holding the returns scope to execute a confirmed store credit"
        ),
        "statement": (
            f"permit ({OAUTH_PRINCIPAL}, action == AgentCore::Action::\"{GIVE_STORE_CREDIT_ACTION}\", "
            f"{gateway})\n"
            "when {\n"
            f'  principal.hasTag("{STAFF_CLAIM}") &&\n'
            f'  principal.getTag("{STAFF_CLAIM}") == "{STAFF_RETURNS_SCOPE}"\n'
            "};"
        ),
        "validationMode": "FAIL_ON_ANY_FINDINGS",
        "enforcementMode": "ACTIVE",
    })
    # Keep each conditional statement scoped to one action, as the managed
    # validator requires for the existing customer-scoped permits above.
    for tool in OPERATOR_SCHEMA["tools"]:
        action = f'{OPERATOR_TARGET}___{tool["name"]}'
        policies.append({
            "name": f'{tool["name"]}_staff_scope',
            "description": "Staff case tools require returns scope and the signed staff subject",
            "statement": (
                f'permit ({OAUTH_PRINCIPAL}, action == AgentCore::Action::"{action}", {gateway})\n'
                "when {\n"
                f'  principal.hasTag("{STAFF_CLAIM}") &&\n'
                f'  principal.getTag("{STAFF_CLAIM}") == "{STAFF_RETURNS_SCOPE}" &&\n'
                "  context.input has operator_sub &&\n"
                "  principal.id == context.input.operator_sub\n"
                "};"
            ),
            "validationMode": "FAIL_ON_ANY_FINDINGS",
            "enforcementMode": "ACTIVE",
        })
    return policies


# Lab 4's rule: the participant's amount limit on give_store_credit, authored as
# the final `unless` block of a forbid. Provisioning deploys the starter
# (`unless { false }`, which forbids every credit), so Nadia's first Execute is
# a live DENY before any edit; the participant's step updates this one policy;
# the reset declares the starter again.
CREDIT_LIMIT_POLICY = "credit_limit"
CREDIT_LIMIT_SOURCE = Path("policies") / "credit_limit.cedar"
CREDIT_LIMIT_STARTER = Path("workshop") / "starters" / "credit_limit.cedar"
GATEWAY_ARN_PLACEHOLDER = "${PELLIER_GATEWAY_ARN}"


def credit_limit_policy(*, gateway_arn: str, source: Path) -> dict[str, Any]:
    """Lab 4's policy, rendered from ``source`` for the deployed Gateway.

    Schema checks always run on a policy. Semantic findings are ignored for
    this one: the starter forbids every credit, which the analyzer reports as
    overly restrictive. The provisioner assesses the rule with
    ``scripts/lab4_check.py --task 4A`` and real Cedar before it deploys, and
    refuses one that check marks FAILED, or an edited one it could not
    check (``provision_agentcore_end_to_end._lab4_rule_gate``).
    """
    _gateway_resource(gateway_arn)
    statement = source.read_text(encoding="utf-8").replace(GATEWAY_ARN_PLACEHOLDER, gateway_arn)
    return {
        "name": CREDIT_LIMIT_POLICY,
        "description": (
            "Lab 4: staff may give at most 10000 cents of store credit per approved review"
        ),
        "statement": statement,
        "validationMode": "IGNORE_ALL_FINDINGS",
        "enforcementMode": "ACTIVE",
    }


def declared_gateway_arn(engine: dict[str, Any]) -> str:
    """The Gateway ARN the declared baseline permits name."""
    for policy in engine.get("policies") or []:
        match = re.search(r'AgentCore::Gateway::"(arn:[^"]+)"', str(policy.get("statement") or ""))
        if match:
            return match.group(1)
    raise SystemExit("no declared policy names the deployed Gateway ARN")


def declare_credit_limit(config_path: Path, *, engine_name: str, source: Path) -> bool:
    """Declare Lab 4's policy from ``source`` in a rendered project; True when it changed.

    The reset uses it to declare the starter again, then deploys.
    """
    config = json.loads(config_path.read_text())
    engine = next(e for e in config["policyEngines"] if e["name"] == engine_name)
    policy = credit_limit_policy(gateway_arn=declared_gateway_arn(engine), source=source)
    declared = engine.get("policies") or []
    others = [p for p in declared if p.get("name") != CREDIT_LIMIT_POLICY]
    if [p for p in declared if p.get("name") == CREDIT_LIMIT_POLICY] == [policy]:
        return False
    engine["policies"] = others + [policy]
    _write_json(config_path, config)
    return True


def render_project(
    *,
    repo: Path,
    account_id: str,
    region: str,
    cognito_pool: str,
    cognito_client: str,
    lambda_arns: dict[str, str],
    model_id: str,
    workshop_id: str,
    include_policies: bool,
    opus_model_id: str | None = None,
    sonnet_model_id: str | None = None,
    gateway_arn: str = "",
    identity: DeploymentIdentity | None = None,
    runtime_arns: dict[str, str] | None = None,
) -> Path:
    """Write agentcore.json, aws-targets.json, and the one tool-schema file."""
    # Only "builders" is another format: empty or unset is governed, as
    # `services.governed_execution.is_governed_format` reads it.
    governed = os.environ.get("WORKSHOP_FORMAT", "").strip().lower() != "builders"
    identity = identity or deployment_identity()
    root = project_root(repo, identity.suffix)
    config_dir = root / "agentcore"
    if governed:
        _customize_governed_cdk_scaffold(config_dir, runtime_platform_version())
    schemas_dir = root / "tool-schemas"
    backend_dir = repo / "pellier" / "backend"
    runtime_dir, build_fingerprint = _render_runtime_source(root, backend_dir)
    runtime_opus_model = opus_model_id or model_id
    runtime_sonnet_model = sonnet_model_id or model_id
    discovery_url = (
        f"https://cognito-idp.{region}.amazonaws.com/"
        f"{cognito_pool}/.well-known/openid-configuration"
    )
    tags = {
        "Project": "pellier",
        "PellierWorkshopId": workshop_id,
        "PellierDeploymentClass": "workshop",
        "PellierRuntimeExposure": WORKSHOP_RUNTIME_EXPOSURE,
    }
    if governed:
        tags.update(
            Name="pellier-governed-managed",
            PellierVariant="governed",
            PellierComponent="agentcore",
        )

    targets: list[dict[str, Any]] = []
    for surface, schema in {**TOOL_SCHEMAS, "operator": OPERATOR_SCHEMA}.items():
        schema_path = schemas_dir / f"{surface}.json"
        _write_json(schema_path, OPERATOR_SCHEMA["tools"] if surface == "operator"
                    else schema_for(surface, workshop=True))
        targets.append(
            {
                "name": schema["target_name"],
                "targetType": "lambdaFunctionArn",
                "lambdaFunctionArn": {
                    "lambdaArn": lambda_arns[surface],
                    "toolSchemaFile": str(schema_path.relative_to(root)),
                },
            }
        )

    project = {
        "$schema": "https://raw.githubusercontent.com/aws/agentcore-cli/v0.29.0/schemas/agentcore.schema.v1.json",
        "name": identity.project_name,
        "version": 1,
        "managedBy": "CDK",
        "tags": tags,
        "runtimes": [
            {
                "name": identity.runtime_name,
                "description": (
                    "Pellier governed dispatcher "
                    "(workshop-only public runtime; not production-ready)"
                ),
                "build": "CodeZip",
                "entrypoint": "agentcore_runtime.py",
                "codeLocation": str(runtime_dir),
                "runtimeVersion": "PYTHON_3_14",
                "envVars": [
                    {
                        "name": "PELLIER_COGNITO_ISSUER",
                        "value": discovery_url.removesuffix(
                            "/.well-known/openid-configuration"
                        ),
                    },
                    {"name": "PELLIER_COGNITO_CLIENT_ID", "value": cognito_client},
                    {"name": "AGENT_MODEL_ID", "value": model_id},
                    {
                        "name": "BEDROCK_OPUS_MODEL",
                        "value": runtime_opus_model,
                    },
                    {
                        "name": "BEDROCK_SONNET_MODEL",
                        "value": runtime_sonnet_model,
                    },
                    {
                        "name": "BEDROCK_REPORTING_MODEL",
                        "value": runtime_sonnet_model,
                    },
                    {
                        "name": "UNIFIED_TRACES_DESTINATION_ENABLED",
                        "value": "true",
                    },
                    # The digest of the sources staged immediately above. The
                    # entrypoint echoes it on every response so a participant can
                    # prove Runtime executed the revision they just packaged
                    # rather than a previous deployment. Carried as an env var,
                    # not a staged file, so it cannot change the bytes it
                    # describes.
                    {
                        "name": FINGERPRINT_ENV_VAR,
                        "value": build_fingerprint,
                    },
                ],
                "networkMode": "PUBLIC",
                "instrumentation": {"enableOtel": True},
                "protocol": "HTTP",
                "requestHeaderAllowlist": ["Authorization"],
                "authorizerType": "CUSTOM_JWT",
                "authorizerConfiguration": access_token_authorizer(discovery_url, cognito_client),
                "tags": tags,
            }
        ],
        "memories": [
            {
                "name": identity.memory_name,
                "eventExpiryDuration": EVENT_EXPIRY_DAYS,
                "strategies": strategy_configurations(),
                "tags": tags,
            }
        ],
        "credentials": [],
        "payments": [],
        "evaluators": [],
        "onlineEvalConfigs": [],
        "agentCoreGateways": [
            {
                "name": identity.gateway_name,
                "description": "Pellier MCP tools for search, pricing, curation, and experience",
                "protocolType": "MCP",
                "targets": targets,
                "authorizerType": "CUSTOM_JWT",
                "authorizerConfiguration": access_token_authorizer(discovery_url, cognito_client),
                "enableSemanticSearch": True,
                "exceptionLevel": "NONE",
                "policyEngineConfiguration": {
                    "policyEngineName": identity.policy_engine_name,
                    "mode": "ENFORCE",
                },
                "tags": tags,
            }
        ],
        "policyEngines": [
            {
                "name": identity.policy_engine_name,
                "description": "Cedar authorization for Pellier Gateway tools",
                "tags": tags,
                "policies": (
                    baseline_policies(gateway_arn=gateway_arn)
                    + [output_guardrail_policy(gateway_arn)]
                    + [credit_limit_policy(gateway_arn=gateway_arn,
                                           source=repo / CREDIT_LIMIT_SOURCE)]
                    if include_policies
                    else []
                ),
            }
        ],
    }

    # Keep the staff graph in one deployment with a separate execution role,
    # endpoint and session. It carries no database secret and reads no Memory.
    operator_runtime = copy.deepcopy(project["runtimes"][0])
    operator_runtime.update(name=identity.operator_runtime_name, entrypoint="operator_runtime.py",
                            description="Pellier staff Investigator and Advisor graph")
    operator_runtime["authorizerConfiguration"]["customJwtAuthorizer"]["customClaims"].append({
        "inboundTokenClaimName": STAFF_CLAIM,
        "inboundTokenClaimValueType": "STRING",
        "authorizingClaimMatchValue": {
            "claimMatchOperator": "EQUALS",
            "claimMatchValue": {"matchValueString": STAFF_RETURNS_SCOPE},
        },
    })
    project["runtimes"].append(operator_runtime)

    # CodeZip's platform defaults can still send ADOT spans to aws/spans even
    # with unified tracing enabled. Once deployment supplies the Runtime IDs,
    # render exact headers so the exporter and CLI query the same destination.
    for runtime in project["runtimes"]:
        arn = (runtime_arns or {}).get(runtime["name"])
        if arn:
            parts = arn.split(":", 5)
            if len(parts) != 6 or parts[3:5] != [region, account_id]:
                raise ValueError("Runtime telemetry ARN must match the deployment account and region")
            runtime["envVars"].extend(
                {"name": key, "value": value}
                for key, value in runtime_telemetry_environment(arn).items()
            )
    _write_json(config_dir / "agentcore.json", project)
    _write_json(
        config_dir / "aws-targets.json",
        [{"name": "default", "account": account_id, "region": region}],
    )
    return root


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--account-id", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--cognito-pool", required=True)
    parser.add_argument("--cognito-client", required=True)
    parser.add_argument("--model-id", required=True)
    parser.add_argument("--opus-model-id")
    parser.add_argument("--sonnet-model-id")
    parser.add_argument("--workshop-id", required=True)
    parser.add_argument("--lambda-arns", type=Path, required=True)
    parser.add_argument("--include-policies", action="store_true")
    parser.add_argument(
        "--gateway-arn",
        default="",
        help="Deployed Gateway ARN; required with --include-policies",
    )
    args = parser.parse_args()

    lambda_arns = json.loads(args.lambda_arns.read_text())
    root = render_project(
        repo=args.repo.resolve(),
        account_id=args.account_id,
        region=args.region,
        cognito_pool=args.cognito_pool,
        cognito_client=args.cognito_client,
        lambda_arns=lambda_arns,
        model_id=args.model_id,
        workshop_id=args.workshop_id,
        include_policies=args.include_policies,
        opus_model_id=args.opus_model_id,
        sonnet_model_id=args.sonnet_model_id,
        gateway_arn=args.gateway_arn,
        identity=deployment_identity_from_repo(args.repo.resolve()),
    )
    print(root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
