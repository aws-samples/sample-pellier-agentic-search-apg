"""Regression tests for workshop bootstrap readiness and model resolution."""

from __future__ import annotations

import importlib.util
import copy
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


REPO = Path(__file__).resolve().parents[3]
MODEL_CHECK = REPO / "scripts" / "check_model_access.py"
HEALTH_GATE = REPO / "scripts" / "health-gate.sh"
PROVISIONER = REPO / "scripts" / "provision_agentcore_end_to_end.py"
AGENTCORE_RENDERER = REPO / "scripts" / "deploy" / "render_agentcore_project.py"
BOOTSTRAP = REPO / "scripts" / "bootstrap-labs.sh"
RESET_GOVERNED = REPO / "scripts" / "reset-governed-workshop.sh"
DATABASE_SETUP = REPO / "scripts" / "setup" / "database-setup.sh"
DATABASE_RESET = REPO / "scripts" / "setup" / "database-reset.sh"
CATALOG_SEED = REPO / "scripts" / "seed_pellier_catalog.py"
SCHEMA = REPO / "scripts" / "migrations" / "001_schema.sql"
SEED = REPO / "scripts" / "migrations" / "002_seed.sql"
SEED_PREFERENCES = REPO / "scripts" / "seed-sample-preferences.sh"
FACILITATOR_DRY_RUN = REPO / "scripts" / "dry-run-builders.sh"
WRITE_TEST_CREDENTIALS = REPO / "scripts" / "write-test-credentials.sh"
ENVIRONMENT_BOOTSTRAP = REPO / "scripts" / "bootstrap-environment.sh"


def _load_model_check():
    spec = importlib.util.spec_from_file_location("pellier_model_check", MODEL_CHECK)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for model in module.MODELS:
        model.pop("_resolved_id", None)
    return module


def test_model_preflight_persists_sonnet_5_runtime_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _load_model_check()
    env_file = tmp_path / ".env"
    env_file.write_text(
        "BEDROCK_OPUS_MODEL=stale\n", encoding="utf-8"
    )

    def fake_check(_client, _rerank_client, model):
        if model.get("role") == "editorial":
            return False
        if model.get("role") == "sonnet":
            model["_resolved_id"] = "global.anthropic.claude-sonnet-5-5"
        return True

    monkeypatch.setattr(module, "check_model", fake_check)
    monkeypatch.setattr(module.boto3, "client", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(
        sys, "argv", ["check_model_access.py", "--write-env", str(env_file)]
    )

    module.main()

    values = dict(
        line.split("=", 1)
        for line in env_file.read_text(encoding="utf-8").splitlines()
        if "=" in line
    )
    assert values["BEDROCK_OPUS_MODEL"] == "global.anthropic.claude-sonnet-5-5"
    assert "BEDROCK_CHAT_MODEL" not in values
    assert "BEDROCK_ROUTER_MODEL" not in values
    assert "BEDROCK_FAST_MODEL" not in values
    assert "CLAUDE_CODE_MODEL" not in values
    assert values["AGENT_MODEL_ID"] == "global.anthropic.claude-sonnet-5-5"
    assert values["BEDROCK_MODEL_ACCESS_READY"] == "true"


def test_claude_code_pins_global_sonnet_5_profile() -> None:
    """The CLI must use the same verified global profile as the release."""
    source = BOOTSTRAP.read_text(encoding="utf-8")
    assert "export CLAUDE_CODE_USE_BEDROCK=1" in source
    assert (
        "export ANTHROPIC_MODEL="
        "${ANTHROPIC_MODEL:-global.anthropic.claude-sonnet-5-5}" in source
    )
    assert "ANTHROPIC_MODEL=${ANTHROPIC_MODEL:-sonnet}" not in source
    assert "CLAUDE_CODE_MODEL" not in source


def test_claude_code_leaves_the_pinned_editor_extensions_alone() -> None:
    """A first run in the Code Editor terminal adds no extension to the pinned set.

    Claude Code installs its editor extension from the gallery when it starts in a VS Code
    terminal: the 2026-11-20 event box got anthropic.claude-code 2.1.329 beside the pinned
    2.1.316 CLI. Bootstrap pins every extension by exact version, so the participant's shell
    turns that install off.
    """
    source = BOOTSTRAP.read_text(encoding="utf-8")
    opening = "printf '%s\\n' \"$BASHRC_BEGIN\"\ncat << 'EOF'\n"
    start = source.index(opening) + len(opening)
    participant_shell = source[start:source.index("\nEOF\n", start)].splitlines()
    assert "export CLAUDE_CODE_IDE_SKIP_AUTO_INSTALL=1" in participant_shell


def test_bootstrap_and_preflight_pin_only_claude_5_profiles() -> None:
    """Every Claude model the workshop provisions is a global Claude 5 profile.

    The event accounts are approved for Opus 5.5 and Sonnet 5.5, not Haiku, so Claude Code's
    own fast slot (``ANTHROPIC_DEFAULT_HAIKU_MODEL``) is pinned to Sonnet 5.5.
    """
    for path in (BOOTSTRAP, REPO / "scripts" / "check_model_access.py"):
        source = path.read_text(encoding="utf-8")
        assert not re.search(r"claude-haiku|haiku-\d", source, re.IGNORECASE), path.name
        assert "BEDROCK_FAST_MODEL" not in source, path.name
        for major in re.findall(r"anthropic\.claude-[a-z]+-(\d+)", source):
            assert int(major) >= 5, path.name


@pytest.mark.parametrize(("env_line", "opus"), [
    ("BEDROCK_OPUS_MODEL='global.anthropic.claude-sonnet-5-5'\n",
     "global.anthropic.claude-sonnet-5-5"),
    ("", "global.anthropic.claude-opus-5-5"),
], ids=["account denied Opus", "no preflight value"])
def test_claude_code_pins_its_own_opus_and_fast_models(
    tmp_path: Path, env_line: str, opus: str,
) -> None:
    """Left unset, Claude Code 2.1.316 and 2.1.332 call an unpinned us.* Opus profile on first
    start (a test box, 12 Dec 2026). Its Opus slot follows the profile the model preflight
    proved, so an account denied Opus never sends the coach to Opus."""
    source = BOOTSTRAP.read_text(encoding="utf-8")
    opening = "printf '%s\\n' \"$BASHRC_BEGIN\"\ncat << 'EOF'\n"
    start = source.index(opening) + len(opening)
    participant_shell = source[start:source.index("\nEOF\n", start)]
    env_file = tmp_path / ".env"
    env_file.write_text(env_line)
    shell = participant_shell.replace("/workshop/sample-pellier-agentic-search-apg/.env",
                                      str(env_file))
    result = subprocess.run(
        ["bash", "--noprofile", "--norc", "-c",
         shell + '\nprintf "%s|%s" "$ANTHROPIC_DEFAULT_OPUS_MODEL" '
                 '"$ANTHROPIC_DEFAULT_HAIKU_MODEL"'],
        capture_output=True, text=True, check=True, env={"PATH": "/usr/bin:/bin"},
        cwd=tmp_path,
    )
    assert result.stdout.splitlines()[-1] == f"{opus}|global.anthropic.claude-sonnet-5-5"


def test_facilitator_dry_run_preflights_the_recommended_claude_lane() -> None:
    """Lab 2 recommends Claude Code, so the release gate must prove it starts.

    The two things that drift per account are the CLI package and Bedrock model
    access under the participant instance role. Both fail silently for a
    facilitator until a room hits them, so the rehearsal probes them directly.
    """
    source = FACILITATOR_DRY_RUN.read_text(encoding="utf-8")
    assert "command -v claude" in source
    assert "CLAUDE_CODE_USE_BEDROCK=1" in source
    assert "PELLIER_CLAUDE_READY" in source


def test_facilitator_dry_run_probes_the_pinned_model_not_the_floating_alias() -> None:
    """``--model sonnet`` would override the pin with the CLI's floating alias.

    That alias can change independently of the release, so passing it could
    test a model no participant uses. Selection must come from ANTHROPIC_MODEL,
    which bootstrap pins to the same profile.
    """
    source = FACILITATOR_DRY_RUN.read_text(encoding="utf-8")
    assert "--model sonnet" not in source
    assert 'ANTHROPIC_MODEL="$CLAUDE_MODEL_PIN"' in source
    assert (
        'CLAUDE_MODEL_PIN="${ANTHROPIC_MODEL:-global.anthropic.claude-sonnet-5-5}"'
        in source
    )


def test_facilitator_dry_run_covers_both_lab2_build_sites() -> None:
    source = FACILITATOR_DRY_RUN.read_text(encoding="utf-8")
    assert "agents/stock_agent.py" in source
    assert "stock_agent_solution.py" in source
    assert "WORKSHOP - Stock agent - definition" in source
    assert "sql/lab-2-check-stock-solution.sql" in source
    assert "Lab 2B function check passed" in source
    assert "workshop/starters/lab-2-check-stock.sql" in source


def test_governed_bootstrap_restores_all_participant_starters() -> None:
    bootstrap = BOOTSTRAP.read_text(encoding="utf-8")
    command = "python3.14 scripts/reset_participant_exercises.py --repo \"$REPO_PATH\""
    assert command in bootstrap
    governed_branch = bootstrap.index(
        'log "Governed format: restoring every participant task file to its starter'
    )
    managed_provision = bootstrap.index(
        'log "Provisioning full AgentCore managed path'
    )
    assert governed_branch < bootstrap.index(command) < managed_provision


def test_bootstrap_gives_the_participant_their_claude_code_folder() -> None:
    # Root runs bootstrap under umask 077, so a bare mkdir leaves ~/.claude
    # root:root 0700 and the participant's first `claude` stops on EACCES.
    bootstrap = BOOTSTRAP.read_text(encoding="utf-8")
    owned = 'install -d -o "$CODE_EDITOR_USER" -g "$CODE_EDITOR_USER" -m 0700 "$CLAUDE_HOME"'
    assert owned in bootstrap
    assert 'mkdir -p "$CLAUDE_HOME"' not in bootstrap
    assert bootstrap.index(owned) < bootstrap.index('"$GLOBAL_CLAUDE_TMP" "$GLOBAL_CLAUDE"')


def test_governed_reset_restores_participant_starters_before_health_gate() -> None:
    reset = RESET_GOVERNED.read_text(encoding="utf-8")
    command = '"$PYTHON" "$REPO/scripts/reset_participant_exercises.py"'
    health_gate = "_run_health_gate || exit 1"
    assert command in reset
    assert reset.index(command) < reset.index(health_gate)


def test_governed_identity_bootstrap_covers_jessica_as_a_shopper_principal() -> None:
    bootstrap = BOOTSTRAP.read_text(encoding="utf-8")
    health = HEALTH_GATE.read_text(encoding="utf-8")

    assert "source ~/pellier-token.sh jessica" in bootstrap
    assert "for SHOPPER in marco anna theo jessica" in bootstrap
    assert "for shopper in marco anna theo jessica" in health
    assert "Unknown Cognito username" in bootstrap
    assert 'next((x for x in us if x["username"].lower()==w), us[0])' not in bootstrap


def test_token_helper_names_the_token_without_printing_it(tmp_path: Path) -> None:
    """A participant sources the helper in a terminal that may be on screen or shared."""
    bootstrap = BOOTSTRAP.read_text(encoding="utf-8")
    body = bootstrap.split('cat > "$_TOKEN_HELPER" <<TOKENEOF\n', 1)[1].split("\nTOKENEOF\n", 1)[0]
    render = tmp_path / "render.sh"
    render.write_text(f"cat <<TOKENEOF\n{body}\nTOKENEOF\n", encoding="utf-8")
    helper = subprocess.run(
        ["bash", str(render)], capture_output=True, text=True, check=True, env={"PATH": os.defpath}
    ).stdout
    success = next(line for line in helper.splitlines() if "minted for" in line).strip()

    shown = subprocess.run(
        ["bash", "-c", f"PELLIER_TOKEN=eyJ.fake.jwt; _u=theo; {success}"],
        capture_output=True, text=True, check=True,
    ).stdout

    assert "eyJ.fake.jwt" not in shown
    assert "$PELLIER_TOKEN minted for theo" in shown


def test_the_participants_agentcore_function_runs_in_their_own_shell(tmp_path: Path) -> None:
    """The .bashrc block runs in the participant's shell, where bootstrap's helpers do not exist."""
    bootstrap = BOOTSTRAP.read_text(encoding="utf-8")
    start = bootstrap.index("printf '%s\\n' \"$BASHRC_BEGIN\"\ncat << 'EOF'\n") + len(
        "printf '%s\\n' \"$BASHRC_BEGIN\"\ncat << 'EOF'\n")
    block = bootstrap[start:bootstrap.index("\nEOF\n", start)]
    (tmp_path / "bashrc").write_text(block, encoding="utf-8")
    repo = tmp_path / "repo"
    (repo / "scripts" / "deploy").mkdir(parents=True)
    (repo / "scripts" / "deploy" / "resolve_agentcore_identity.py").write_text(
        f"print({str(tmp_path)!r})\n", encoding="utf-8")
    stubs = tmp_path / "bin"
    stubs.mkdir()
    for name, body in (("python3.14", f'exec {sys.executable} "$@"'), ("npx", 'echo "npx $*"')):
        (stubs / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (stubs / name).chmod(0o755)
    # Only what the block needs: macOS has a /usr/bin/log the workshop's Linux box does not.
    (stubs / "cut").symlink_to(shutil.which("cut"))

    done = subprocess.run(
        [shutil.which("bash"), "--norc", "--noprofile", "-c",
         f"source {tmp_path / 'bashrc'}; agentcore --version"],
        capture_output=True, text=True, timeout=30,
        env={"PATH": str(stubs), "HOME": str(tmp_path), "PELLIER_REPO": str(repo)},
    )

    assert "command not found" not in done.stderr, done.stderr
    assert "AgentCore CLI: pinned" in done.stderr
    assert done.stdout.strip() == "npx -y @aws/agentcore@0.29.0 --version"


def test_cloudformation_waits_for_stage2_readiness_not_only_the_editor() -> None:
    """A box is not ready until the app, managed rail, and receipt gate pass."""
    source = ENVIRONMENT_BOOTSTRAP.read_text(encoding="utf-8")

    assert 'STAGE2_ENV_MANIFEST="/etc/pellier/bootstrap-stage2.env"' in source
    assert 'chmod 600 "$temp_manifest"' in source
    assert 'chown root:root "$temp_manifest"' in source
    for required in (
        "COGNITO_USER_POOL_ID",
        "COGNITO_CLIENT_ID",
        "COGNITO_TEST_CREDENTIALS_SECRET_ARN",
        "DB_SECRET_ARN",
        "STORE_TOOLS_SECRET_ARN",
        "DB_CLUSTER_ARN",
        "AGENTCORE_RUNTIME_LOG_KMS_KEY_ARN",
        "WORKSHOP_SOURCE_REVISION",
    ):
        assert required in source

    stage2 = source.index("Running Stage 2: Labs Bootstrap and governed readiness gate")
    success = source.index('signal_cloudformation \\\n    "SUCCESS"')
    assert stage2 < success
    assert "nohup /tmp/bootstrap-labs.sh" not in source
    assert "pgrep -f bootstrap-labs.sh" not in source
    assert "Authenticated sign-in, managed invocation, and durable evidence receipt passed" in source


def _write_executable(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


def _valid_managed_receipt() -> dict[str, object]:
    provisioner = _load_provisioner()
    local_schema = provisioner._verify_local_schema()
    canonical_names = sorted(provisioner.discoverable_tools_for_claims(
        has_staff_scope=False, has_customer_claim=True
    ))
    target_names = sorted(config["target_name"] for config in
                          [*provisioner.TOOL_SCHEMAS.values(), provisioner.OPERATOR_SCHEMA])
    receipt = {
        "status": "ready",
        "cli": {"package": "@aws/agentcore@0.29.0"},
        "runtime": {"runtime_arn": "arn:aws:bedrock-agentcore:runtime/test"},
        "operator_runtime": {"runtime_arn": "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/operator-test"},
        "memory": {
            "memory_id": "memory-123",
            "seed": {"status": "ready"},
        },
        "gateway": {
            "gateway_id": "gateway-123",
            "gateway_arn": "arn:aws:bedrock-agentcore:gateway/test",
            "gateway_url": "https://gateway.example.test/mcp",
        },
        "policy": {
            "policy_engine_id": "policy-123",
            "mode": "ENFORCE",
        },
        "observability": {
            "transaction_search": {
                "destination": "CloudWatchLogs",
                "status": "ACTIVE",
                "resource_policy": "TransactionSearchXRayAccess",
                "resource_policy_document": (
                    '{"Version":"2012-10-17","Statement":'
                    '[{"Sid":"TransactionSearchXRayAccess"}]}'
                ),
                "cleanup": {
                    "destination_changed": True,
                    "previous_destination": "XRay",
                    "resource_policy_created": True,
                    "previous_resource_policy_document": None,
                },
            },
            "control_plane_audit": {
                "source": "CloudTrail Event History",
                "event_source": "bedrock-agentcore.amazonaws.com",
                "event_name": "CreateAgentRuntime",
                "event_time": "2026-08-13T12:00:00Z",
                "resource_type": "runtime",
            },
            "runtime_log_group": {
                "name": "/aws/bedrock-agentcore/runtimes/pellier_orchestrator-abc123-DEFAULT",
                "kms_key_arn": (
                    "arn:aws:kms:us-east-1:123456789012:"
                    "key/12345678-1234-1234-1234-1234567890ab"
                ),
                "retention_days": 30,
                "cleanup": {
                    "created_by_workshop": True,
                    "previous_kms_key_arn": None,
                    "previous_retention_days": None,
                },
            },
            "trace_log_groups": {
                "groups": [
                    {
                        "name": "aws/spans",
                        "kms_key_arn": (
                            "arn:aws:kms:us-east-1:123456789012:"
                            "key/12345678-1234-1234-1234-1234567890ab"
                        ),
                        "retention_days": 30,
                        "cleanup": {
                            "created_by_workshop": True,
                            "previous_kms_key_arn": None,
                            "previous_retention_days": None,
                        },
                    },
                    {
                        "name": "/aws/application-signals/data",
                        "kms_key_arn": (
                            "arn:aws:kms:us-east-1:123456789012:"
                            "key/12345678-1234-1234-1234-1234567890ab"
                        ),
                        "retention_days": 30,
                        "cleanup": {
                            "created_by_workshop": True,
                            "previous_kms_key_arn": None,
                            "previous_retention_days": None,
                        },
                    },
                ],
                "kms_key_arn": (
                    "arn:aws:kms:us-east-1:123456789012:"
                    "key/12345678-1234-1234-1234-1234567890ab"
                ),
                "retention_days": 30,
            },
            "unified_trace": {
                "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
                "session_id": "builders-smoke-session-0000000000000001",
                "runtime_arn": "arn:aws:bedrock-agentcore:runtime/test",
                "runtime_log_group": (
                    "/aws/bedrock-agentcore/runtimes/"
                    "pellier_orchestrator-abc123-DEFAULT"
                ),
                "span_count": 3,
                "span_names": [
                    "chat",
                    "execute_tool search_products",
                    "invoke_agent pellier_orchestrator",
                ],
                "agent_span": True,
                "model_span": True,
                "tool_span": True,
                "agent_input_observed": True,
                "agent_output_observed": True,
                "tool_input_output_observed": True,
                "tool_input_output_structured": True,
                "tool_input_output_sanitized": True,
                "attribute_contract": {
                    "agent_input": "gen_ai.input.messages",
                    "agent_output": "gen_ai.output.messages",
                    "tool_input": "gen_ai.tool.call.arguments",
                    "tool_output": "gen_ai.tool.call.result",
                },
                "step_latency_observed": True,
                "step_latency_ms": {"agent": 125, "model": 80, "tool": 30},
                "model_ids": ["global.anthropic.claude-sonnet-5-5"],
                "tool_names": ["search_products"],
                "provenance": "agentcore-unified-telemetry",
            },
        },
        "verification": {
            "local_tool_schema": local_schema,
            "gateway_control_plane": {
                "target_count": len(target_names),
                "target_names": target_names,
                "policy_mode": "ENFORCE",
            },
            "targets_attached": True,
            "gateway_tools_discovered": True,
            "gateway_tool_count": len(canonical_names),
            "gateway_tool_names": canonical_names,
            "gateway_prefixed_tool_names": [
                f"{local_schema['target_for'][name]}___{name}"
                for name in canonical_names
            ],
            "memory_seeded": True,
            "live_policy_allow": True,
            "live_policy_deny": True,
            "live_policy_proof": {
                "allow": {
                    "outcome": "allow",
                    "principal": "theo",
                    "tool": "get_return_policy",
                    "action": "pellier-store-tools___get_return_policy",
                    "turn_id": "turn-readiness-fixture-1",
                    "cedar_denial": False,
                    "tool_executed": True,
                    "evidence": {
                        "tool_audit_rows": 1,
                        "tool_audit_row": {"audit_id": 101, "session_id": "turn-readiness-fixture-1"},
                    },
                },
                "deny": {
                    "outcome": "deny",
                    "principal": "theo",
                    "tool": "give_store_credit",
                    "action": "pellier-store-tools___give_store_credit",
                    "idempotency_key": "readiness-fixture-1",
                    "cedar_denial": True,
                    "tool_executed": False,
                    "error_type": "McpError",
                    "error": (
                        "McpError: Tool call not allowed due to policy enforcement "
                        "[Policy evaluation denied due to baseline]"
                    ),
                    "evidence": {
                        "tool_audit_rows": 0,
                        "store_credits_rows": 0,
                    },
                },
            },
            "authenticated_runtime_invoke_smoke": True,
            "transaction_search_ready": True,
            "trace_log_groups_encrypted": True,
            "trace_log_groups_retention_bounded": True,
            "control_plane_audit_verified": True,
            "runtime_log_group_encrypted": True,
            "runtime_log_group_retention_bounded": True,
            "unified_trace_delivered": True,
            "unified_trace_agent_span": True,
            "unified_trace_model_span": True,
            "unified_trace_tool_span": True,
            "unified_trace_agent_input": True,
            "unified_trace_agent_output": True,
            "unified_trace_tool_io_structured": True,
            "unified_trace_tool_io_sanitized": True,
            "unified_trace_step_latency": True,
            "runtime_invoke_smoke": {
                "rail": "gateway-mcp",
                "session_id": "builders-smoke-session-0000000000000001",
                "response_preview": "A live managed response.",
                "build_fingerprint": "fixture-package",
                "build_fingerprint_expected": "fixture-package",
                "build_fingerprint_match": True,
            },
            "runtime_build_fingerprint_match": True,
        },
    }
    observability = receipt["observability"]
    observability["operator_runtime_log_group"] = copy.deepcopy(observability["runtime_log_group"])
    observability["operator_runtime_log_group"]["name"] = "/aws/bedrock-agentcore/runtimes/pellier_operator-test-DEFAULT"
    for kind, prefix in (
        ("gateway", "/aws/vendedlogs/bedrock-agentcore/"),
        ("memory", "/aws/vendedlogs/bedrock-agentcore/memory/APPLICATION_LOGS/"),
    ):
        group = {
            "name": prefix + str(receipt[kind][kind + "_id"]),
            "kms_key_arn": observability["runtime_log_group"]["kms_key_arn"],
            "retention_days": 30,
            "cleanup": {"created_by_workshop": True},
        }
        observability[kind] = {
            "log_group": group["name"], "log_group_protection": group,
            "logs_delivery_id": kind + "-logs", "traces_delivery_id": kind + "-traces",
        }
    receipt["verification"].update({
        "operator_runtime_verified": True,
        "operator_runtime_smoke": {
            "mode": "inspect", "rail": "gateway-mcp", "audit_rows": 1,
            "customer_id": "CUST-JESSICA", "turn_id": "turn-staff-test",
            "tools_fingerprint": "a" * 64, "tools_fingerprint_expected": "a" * 64,
            "tools_fingerprint_match": True,
            "build_fingerprint": "fixture-package", "build_fingerprint_expected": "fixture-package",
            "build_fingerprint_match": True,
            "case_access": {"database_role": "pellier_operator_tools", "visible_orders": ["CUST-JESSICA"],
                            "visible_tickets": ["CUST-JESSICA"]},
        },
        "gateway_tracing_enabled": True, "memory_tracing_enabled": True,
        "service_log_groups_encrypted": True, "service_log_groups_retention_bounded": True,
    })
    log_groups = [
        observability["runtime_log_group"],
        observability["operator_runtime_log_group"],
        *observability["trace_log_groups"]["groups"],
        observability["gateway"]["log_group_protection"],
        observability["memory"]["log_group_protection"],
    ]
    for group in log_groups:
        protection = {
            "kms_key_arn": group["kms_key_arn"],
            "retention_days": group["retention_days"],
        }
        group["requested"] = dict(protection)
        group["observed"] = dict(protection)
    from services.memory_contract import STRATEGIES, namespace
    actor, session = "readiness-test", "learn-test"
    panels = {}
    for kind, spec in STRATEGIES.items():
        path = namespace(kind, actor, session)
        record = {"id": kind + "-record", "strategyId": kind + "-strategy", "raw": "service content", "namespaces": [path],
                  "episode": {key: "observed" for key in ("situation", "intent", "assessment", "justification")} if kind == "episodic" else None}
        panels[kind] = {"type": spec[0], "strategyId": record["strategyId"], "namespace": path,
                        "records": [record], "retrievedRecordIds": [record["id"]]}
    receipt["memory"]["seed"]["acceptance"] = {
        "status": "ready", "source": "agentcore-service", "memoryId": "memory-123",
        "actorId": actor, "sourceSessionId": session, "recallSessionId": "recall-test", "verifiedAt": "2026-09-26",
        "sourceEventIds": ["source-event", "closure-event"], "historyEventsLoaded": 0,
        "namespaceIsolation": True, "eventExpiryDuration": 30, "strategies": panels,
    }
    receipt["verification"]["memory_extraction_verified"] = True
    return receipt


def _run_health_gate(
    tmp_path: Path,
    model_ready: bool,
    *,
    workshop_format: str = "builders",
    managed_ready: bool = False,
    customer_count: int = 4,
    order_count: int = 21,
    table_count: int = 10,
    trigger_count: int = 3,
    rls_policy_count: int = 2,
    managed_receipt: dict[str, object] | None = None,
    shopper_in_operator_group: bool = False,
    group_lookup_error_for: str | None = None,
    operator_token_ready: bool = True,
    shopper_claim_ready: bool = True,
    quarantine: str | None = None,
    provision_state: str | None = None,
    provision_phase: str | None = None,
    schema_query_error: bool = False,
    credential_secret_arn: str | None = "arn:aws:secretsmanager:us-east-1:123:secret:test-credentials",
    node_version: str = "v24.21.0",
    synth_retries: str | None = None,
    reply_retries: str | None = None,
    engine_version: str = "18.6",
    extension_versions: str = "pg_stat_statements 1.12, pg_trgm 1.6, pgaudit 18.0, vector 0.8.2",
) -> subprocess.CompletedProcess[str]:
    repo = tmp_path / "repo"
    fake_bin = tmp_path / "bin"
    # A real-looking access token for the seeded shopper. The gate decodes its
    # payload the way the application does, so the claim has to be inside it.
    import base64 as _b64

    def _jwt_segment(payload: dict) -> str:
        return _b64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")

    shopper_payload = {"sub": "marco-sub", "token_use": "access", "username": "marco"}
    if shopper_claim_ready:
        shopper_payload["custom:customer_id"] = "CUST-MARCO"
    shopper_jwt = ".".join((_jwt_segment({"alg": "none"}), _jwt_segment(shopper_payload), "sig"))
    repo.mkdir()
    if synth_retries is not None:
        (repo / ".agentcore-project").mkdir(exist_ok=True)
        (repo / ".agentcore-project" / "synth-retries.log").write_text(synth_retries)
    if reply_retries is not None:
        (repo / ".agentcore-project").mkdir(exist_ok=True)
        (repo / ".agentcore-project" / "runtime-reply-retries.log").write_text(reply_retries)
    fake_bin.mkdir()
    # Both lifecycle markers default to /var/lib/pellier on a box. Point them at
    # the sandbox so a developer's real markers never leak into the verdict.
    quarantine_file = tmp_path / "quarantine"
    provision_state_file = tmp_path / "provision-state"
    if quarantine is not None:
        quarantine_file.write_text(quarantine, encoding="utf-8")
    # None means a bootstrapped governed box (state written); "" means no state file.
    if provision_state is None and workshop_format == "governed":
        provision_state = "E2E_PROVED"
    if provision_state:
        provision_state_file.write_text(provision_state + "\n", encoding="utf-8")
    env_lines = [
        f"BEDROCK_MODEL_ACCESS_READY={'true' if model_ready else 'false'}",
        f"WORKSHOP_FORMAT={workshop_format}",
    ]
    if managed_ready:
        env_lines.extend(
            [
                "AGENTCORE_MEMORY_ID=memory-123",
                "AGENTCORE_RUNTIME_ENDPOINT=arn:aws:bedrock-agentcore:us-east-1:123:runtime/test",
                (
                    "USE_AGENTCORE_RUNTIME=false"
                    if workshop_format == "governed"
                    else "USE_AGENTCORE_RUNTIME=true"
                ),
                "AGENTCORE_GATEWAY_URL=https://gateway.example.test/mcp",
                "AGENTCORE_GATEWAY_ARN=arn:aws:bedrock-agentcore:us-east-1:123:gateway/test",
                "AGENTCORE_POLICY_ENGINE_ID=policy-123",
                # A provisioned governed box has a pool, and the operator group check
                # and live sign-in check need one. Without it the gate correctly
                # reports the desk unverified.
                "COGNITO_USER_POOL_ID=us-east-1_example",
                "COGNITO_CLIENT_ID=client-123",
                "COGNITO_CLIENT_SECRET=test-client-secret",
                "COGNITO_DOMAIN=pellier-example.auth.us-east-1.amazoncognito.com",
                "WORKSHOP_ID=example",
            ]
        )
        if credential_secret_arn is not None:
            env_lines.append(
                f"COGNITO_TEST_CREDENTIALS_SECRET_ARN={credential_secret_arn}"
            )
        (tmp_path / "managed.json").write_text(
            json.dumps(managed_receipt or _valid_managed_receipt()),
            encoding="utf-8",
        )
    (repo / ".env").write_text("\n".join(env_lines) + "\n", encoding="utf-8")
    _write_executable(
        fake_bin / "curl",
        """#!/bin/bash
case "$*" in
  *api/health*) printf '{"status":"healthy"}' ;;
  *memory/status*) printf '{"live":true,"source":"agentcore-sdk","resource_status":"ACTIVE","strategies_ready":true}' ;;
  *) printf '<!doctype html><div id="root"></div>' ;;
esac
""",
    )
    schema_answer = "exit 1" if schema_query_error else None
    _write_executable(
        fake_bin / "psql",
        f"""#!/bin/bash
case "$*" in
  *engine_version_check*) printf '%s\\n' '{engine_version}' ;;
  *extension_versions_check*) printf '%s\\n' '{extension_versions}' ;;
  *inventory_consistency_check*) printf '0\n' ;;
  *customer_claim_check*) printf 'CUST-MARCO\n' ;;
  *schema_tables_check*) {schema_answer or f"printf '{table_count}\\n'"} ;;
  *evidence_triggers_check*) {schema_answer or f"printf '{trigger_count}\\n'"} ;;
  *row_security_check*) {schema_answer or f"printf '{rls_policy_count}\\n'"} ;;
  *product_catalog*) printf '50000\n' ;;
  *warehouse_inventory*) printf '150000\n' ;;
  *customers*) printf '{customer_count}\n' ;;
  *orders*) printf '{order_count}\n' ;;
esac
""",
    )
    _write_executable(
        fake_bin / "node", '#!/bin/bash\nprintf "%s\\n" "$FAKE_NODE_VERSION"\n',
    )
    # The fake `aws` used to print ENFORCE for every invocation. The operator-group check
    # asks a different question per username, and answering it uniformly would make the
    # shopper-in-group case unrepresentable — which is the case the check exists for.
    _write_executable(
        fake_bin / "aws",
        f"""#!/bin/bash
# The gate hands Cognito credentials over as a file, never as arguments: expose the
# request body to the case below so the fake can still tell the users apart.
request=""
for arg in "$@"; do
  case "$arg" in file://*) request="$(cat "${{arg#file://}}")" ;; esac
done
case "$*$request" in
  *admin-list-groups-for-user*)
    for arg in "$@"; do
      if [[ "$arg" == "{group_lookup_error_for or ''}" ]]; then
        exit 254
      fi
      case "$arg" in
        nadia) printf 'pellier-operators\n'; exit 0 ;;
        marco|anna|theo)
          if [ "{'true' if shopper_in_operator_group else 'false'}" = "true" ]; then
            printf 'pellier-operators\n'
          fi
          exit 0 ;;
      esac
    done
    exit 0 ;;
  *describe-user-pool-client*AllowedOAuthFlows*)
    printf 'code\\n'
    exit 0 ;;
  *describe-user-pool-client*AllowedOAuthScopes*)
    printf 'openid email profile\\n'
    exit 0 ;;
  *admin-initiate-auth*marco*)
    printf '%s\\n' '{shopper_jwt}'
    exit 0 ;;
  *admin-initiate-auth*)
    if [ "{'true' if operator_token_ready else 'false'}" = "true" ]; then
      printf 'operator-access-token\\n'
    else
      printf 'None\\n'
    fi
    exit 0 ;;
  *get-user*)
    printf 'nadia\\n'
    exit 0 ;;
  *get-secret-value*)
    printf '%s\\n' '{{"users": [{{"username": "marco", "password": "pw"}}, {{"username": "nadia", "password": "pw"}}]}}'
    exit 0 ;;
  *) printf 'ENFORCE\n' ;;
esac
""",
    )
    env = os.environ.copy()
    for managed_key in (
        "AGENTCORE_MEMORY_ID",
        "AGENTCORE_RUNTIME_ENDPOINT",
        "USE_AGENTCORE_RUNTIME",
        "AGENTCORE_GATEWAY_URL",
        "AGENTCORE_GATEWAY_ARN",
        "AGENTCORE_POLICY_ENGINE_ID",
        "AGENTCORE_MANAGED_OUTPUT_JSON",
        "COGNITO_TEST_CREDENTIALS_SECRET_ARN",
    ):
        env.pop(managed_key, None)
    env["PATH"] = f"{fake_bin}:{env['PATH']}"
    env["FAKE_NODE_VERSION"] = node_version
    env["PELLIER_REPO"] = str(repo)
    env["PELLIER_QUARANTINE_FILE"] = str(quarantine_file)
    env["PELLIER_PROVISION_STATE_FILE"] = str(provision_state_file)
    env.pop("PELLIER_PROVISION_PHASE", None)
    if provision_phase is not None:
        env["PELLIER_PROVISION_PHASE"] = provision_phase
    if managed_ready:
        env["AGENTCORE_MANAGED_OUTPUT_JSON"] = str(tmp_path / "managed.json")
    return subprocess.run(
        ["bash", str(HEALTH_GATE)],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def test_core_health_gate_allows_missing_optional_agentcore_pillars(
    tmp_path: Path,
) -> None:
    proc = _run_health_gate(tmp_path, model_ready=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "READY" in proc.stdout
    assert "AGENTCORE_MEMORY_ID empty" in proc.stdout
    assert "AGENTCORE_RUNTIME_ENDPOINT empty" in proc.stdout
    assert "AGENTCORE_GATEWAY_URL empty" in proc.stdout


def test_core_health_gate_requires_model_preflight(tmp_path: Path) -> None:
    proc = _run_health_gate(tmp_path, model_ready=False)
    assert proc.returncode == 1
    assert "model-access preflight did not pass" in proc.stdout


def test_governed_health_gate_rejects_missing_agentcore_pillars(
    tmp_path: Path,
) -> None:
    proc = _run_health_gate(
        tmp_path,
        model_ready=True,
        workshop_format="governed",
    )
    assert proc.returncode == 1
    assert "AGENTCORE_MEMORY_ID empty" in proc.stdout
    assert "AGENTCORE_RUNTIME_ENDPOINT empty" in proc.stdout
    assert "AGENTCORE_GATEWAY_URL empty" in proc.stdout
    assert "AGENTCORE_POLICY_ENGINE_ID empty" in proc.stdout
    assert "NOT READY" in proc.stdout


def test_governed_health_gate_requires_complete_managed_receipt(
    tmp_path: Path,
) -> None:
    proc = _run_health_gate(
        tmp_path,
        model_ready=True,
        workshop_format="governed",
        managed_ready=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "gateway-mcp Runtime smoke" in proc.stdout
    assert "Labs 1-2 start in-process" in proc.stdout
    assert "The ten Pellier tables are installed" in proc.stdout
    assert "Row-level security binds pellier_agent" in proc.stdout
    assert "READY" in proc.stdout


@pytest.mark.parametrize("engine, extensions, shown", [
    ("18.6", "pg_stat_statements 1.12, pg_trgm 1.6, pgaudit 18.0, vector 0.8.2",
     "Aurora PostgreSQL 18.6; extensions pg_stat_statements 1.12, pg_trgm 1.6, pgaudit 18.0, "
     "vector 0.8.2"),
    ("18.7", "pg_stat_statements 1.12, pg_trgm 1.6, vector 0.8.3",
     "Aurora PostgreSQL 18.7; extensions pg_stat_statements 1.12, pg_trgm 1.6, vector 0.8.3"),
    ("", "", "Aurora PostgreSQL unknown; extensions none found"),
])
def test_the_database_versions_are_recorded_and_never_decide_readiness(
    tmp_path: Path, engine: str, extensions: str, shown: str,
) -> None:
    proc = _run_health_gate(tmp_path, model_ready=True, workshop_format="governed",
                            managed_ready=True, engine_version=engine,
                            extension_versions=extensions)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert f"  Database: {shown}\n" in proc.stdout
    assert "NOT READY" not in proc.stdout


@pytest.mark.parametrize("node_version", ["v20.20.2", "v22.20.0", "v26.5.0", ""])
def test_governed_health_requires_the_release_lts_runtime(
    tmp_path: Path, node_version: str,
) -> None:
    proc = _run_health_gate(
        tmp_path, model_ready=True, workshop_format="governed",
        managed_ready=True, node_version=node_version,
    )
    assert proc.returncode == 1
    assert "not the workshop's Node 24 LTS runtime" in proc.stdout
    assert "NOT READY" in proc.stdout


def test_schema_query_failure_cannot_report_ready(tmp_path: Path) -> None:
    proc = _run_health_gate(
        tmp_path,
        model_ready=True,
        workshop_format="governed",
        managed_ready=True,
        schema_query_error=True,
    )
    assert proc.returncode == 1
    assert "Pellier schema incomplete (unknown of 10 tables)" in proc.stdout
    assert "Row-level security incomplete" in proc.stdout
    assert "NOT READY" in proc.stdout


def test_bootstrap_persists_the_secret_reference_for_a_fresh_health_process(
    tmp_path: Path,
) -> None:
    """Exercise the real dotenv writer, without inheriting provisioning exports."""
    source = BOOTSTRAP.read_text(encoding="utf-8")
    writer = re.search(
        r'cat > "\$REPO_PATH/\.env" << EOF\n.*?\nEOF',
        source,
        flags=re.DOTALL,
    )
    assert writer is not None
    # The bootstrap runs on AL2023 bash; macOS's system bash predates ${var@Q}.
    bash = next(
        (
            str(path)
            for path in (
                Path("/opt/homebrew/bin/bash"),
                Path("/usr/local/bin/bash"),
                Path(shutil.which("bash") or "/bin/bash"),
            )
            if path.is_file()
        ),
        "/bin/bash",
    )
    generated = tmp_path / "generated"
    generated.mkdir()
    secret_arn = "arn:aws:secretsmanager:us-east-1:123:secret:test-credentials"
    proc = subprocess.run(
        [bash, "-c", writer.group(0)],
        env={
            # Use file-backed heredocs; macOS can block writing this fixture
            # into a pipe before its reader has started.
            "BASH_COMPAT": "50",
            "PATH": os.environ["PATH"],
            "REPO_PATH": str(generated),
            "DB_PASSWORD": "test-password",
            "COGNITO_CLIENT_SECRET": "test-client-secret",
            "COGNITO_TEST_CREDENTIALS_SECRET_ARN": secret_arn,
            "OAUTH_REDIRECT_URI": "https://workspace.example/ports/8000/api/auth/callback",
        },
        text=True,
        capture_output=True,
        check=False,
        timeout=10,
    )
    assert proc.returncode == 0, proc.stderr
    assert "OAUTH_REDIRECT_URI='https://workspace.example/ports/8000/api/auth/callback'" in (generated / ".env").read_text()
    loaded = subprocess.run(
        [
            bash,
            "-c",
            'source "$1"; pellier_load_dotenv "$2"; '
            'printf "%s" "${COGNITO_TEST_CREDENTIALS_SECRET_ARN:-}"',
            "health-config",
            str(REPO / "scripts/lib/dotenv.sh"),
            str(generated / ".env"),
        ],
        env={"PATH": os.environ["PATH"]},
        text=True,
        capture_output=True,
        check=False,
    )
    assert loaded.returncode == 0, loaded.stderr
    assert loaded.stdout == secret_arn
    health = _run_health_gate(
        tmp_path,
        model_ready=True,
        workshop_format="governed",
        managed_ready=True,
        credential_secret_arn=loaded.stdout,
    )
    assert health.returncode == 0, health.stdout + health.stderr


def test_health_gate_rejects_a_missing_credential_secret_reference(tmp_path: Path) -> None:
    proc = _run_health_gate(
        tmp_path,
        model_ready=True,
        workshop_format="governed",
        managed_ready=True,
        credential_secret_arn=None,
    )
    assert proc.returncode == 1
    assert "No seeded shopper credentials" in proc.stdout


@pytest.mark.parametrize("username", ["nadia", "marco", "jessica"])
def test_group_lookup_errors_cannot_prove_authorization(
    tmp_path: Path, username: str
) -> None:
    proc = _run_health_gate(
        tmp_path,
        model_ready=True,
        workshop_format="governed",
        managed_ready=True,
        group_lookup_error_for=username,
    )
    assert proc.returncode == 1
    assert f"Could not verify Cognito group membership for {username}" in proc.stdout
    if username != "nadia":
        assert "No shopper is in pellier-operators" not in proc.stdout


def test_governed_health_gate_rejects_incomplete_managed_receipt(
    tmp_path: Path,
) -> None:
    proc = _run_health_gate(
        tmp_path,
        model_ready=True,
        workshop_format="governed",
        managed_ready=True,
        managed_receipt={"status": "ready"},
    )
    assert proc.returncode == 1
    assert "cli.package" in proc.stdout
    assert "Managed provisioning receipt is incomplete or degraded" in proc.stdout
    assert "NOT READY" in proc.stdout


@pytest.mark.parametrize(
    ("missing_data", "message"),
    [
        ({"customer_count": 0}, "Customer records incomplete"),
        ({"customer_count": 5}, "Customer records incomplete (got: 5, expected 4)"),
        ({"order_count": 20}, "Orders incomplete or missing"),
        ({"table_count": 9}, "Pellier schema incomplete (9 of 10 tables)"),
        ({"trigger_count": 2}, "Evidence triggers missing (2 of 3)"),
        ({"rls_policy_count": 1}, "Row-level security incomplete (1 of 2 owner policies"),
    ],
)
def test_governed_health_gate_rejects_missing_operational_data(
    tmp_path: Path,
    missing_data: dict[str, int | bool],
    message: str,
) -> None:
    proc = _run_health_gate(
        tmp_path,
        model_ready=True,
        workshop_format="governed",
        managed_ready=True,
        **missing_data,
    )
    assert proc.returncode == 1
    assert message in proc.stdout
    assert "NOT READY" in proc.stdout


def test_runtime_arn_is_recorded_before_smoke() -> None:
    source = PROVISIONER.read_text(encoding="utf-8")
    renderer = AGENTCORE_RENDERER.read_text(encoding="utf-8")
    record = source.index('result["runtime"] = {')
    smoke = source.index("runtime_smoke = _authenticated_runtime_smoke(")
    assert record < smoke
    assert "BEDROCK_ROUTER_MODEL" not in renderer
    assert 'os.environ.get("AGENT_MODEL_ID", "global.' not in source


def _load_provisioner():
    spec = importlib.util.spec_from_file_location("pellier_provisioner", PROVISIONER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("audit_rows", [0, 1, 2])
def test_staff_probe_requires_one_execution_of_the_expected_lambda(monkeypatch, tmp_path, audit_rows):
    from services import operator_runtime_client

    # Loading the provisioner puts scripts/deploy on the import path that common.* needs.
    provisioner = _load_provisioner()
    from common.fingerprint import OPERATOR_SOURCE_PATHS, compute_fingerprint

    expected_tools = compute_fingerprint(provisioner.deploy_lambda.package_files(
        str(REPO / "scripts/deploy/pellier_operator_tools.py"), "pellier_operator_tools.lambda_handler"
    ), source_paths=OPERATOR_SOURCE_PATHS)
    monkeypatch.setattr(provisioner, "_cognito_access_token", lambda **_: ("test-token", "nadia"))
    monkeypatch.setattr(provisioner, "_unverified_token_claims", lambda _: {"sub": "staff-subject"})
    calls = []

    def invoke(**kwargs):
        calls.append(kwargs)
        return {"status": "ready", "build_fingerprint": "a" * 64,
                "case_access": {"database_role": "pellier_operator_tools",
                                "visible_orders": ["CUST-JESSICA"], "visible_tickets": ["CUST-JESSICA"]}}

    def execute(**kwargs):
        values = {p["name"]: p["value"]["stringValue"] for p in kwargs["parameters"]}
        assert values == {"turn": calls[0]["turn_id"], "actor": "staff-subject",
                          "build": "a" * 64, "tools": expected_tools}
        assert "args->>'tools_fingerprint' = :tools" in kwargs["sql"]
        assert "args->>'turn_id' = :turn" in kwargs["sql"]
        return {"records": [[{"longValue": audit_rows}]]}

    monkeypatch.setattr(operator_runtime_client, "investigate_on_runtime", invoke)
    monkeypatch.setattr(provisioner.boto3, "client", lambda *_a, **_k: SimpleNamespace(execute_statement=execute))
    args = dict(region="us-east-1", client_secret_arn=None, runtime_arn="staff-runtime",
                expected_fingerprint="a" * 64, required={"cognito_pool": "pool", "cognito_client": "client",
                "credentials_secret": "credentials", "db_cluster_arn": "cluster", "db_secret_arn": "secret"},
                root=tmp_path / "pellier")
    if audit_rows != 1:
        with pytest.raises(RuntimeError, match="unique correlated execution receipt"):
            provisioner._operator_runtime_smoke(**args)
    else:
        proof = provisioner._operator_runtime_smoke(**args)
        assert proof["tools_fingerprint"] == expected_tools
        assert proof["turn_id"] == calls[0]["turn_id"]


def _staff_smoke_with_replies(monkeypatch, tmp_path, replies):
    """Run the staff probe against a Runtime that answers ``replies`` in order (an exception is
    raised); every turn that answers has its one audit row."""
    from services import operator_runtime_client

    provisioner = _load_provisioner()
    monkeypatch.setattr(provisioner, "_cognito_access_token", lambda **_: ("test-token", "nadia"))
    monkeypatch.setattr(provisioner, "_unverified_token_claims", lambda _: {"sub": "staff-subject"})
    monkeypatch.setattr(provisioner.time, "sleep", lambda _s: None)
    answers, calls = iter(replies), []

    def invoke(**kwargs):
        calls.append(kwargs)
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def execute(**kwargs):
        values = {p["name"]: p["value"]["stringValue"] for p in kwargs["parameters"]}
        return {"records": [[{"longValue": 1 if values["turn"] == calls[-1]["turn_id"] else 0}]]}

    monkeypatch.setattr(operator_runtime_client, "investigate_on_runtime", invoke)
    monkeypatch.setattr(provisioner.boto3, "client", lambda *_a, **_k: SimpleNamespace(execute_statement=execute))
    root = tmp_path / "pellier"
    root.mkdir()
    run = lambda: provisioner._operator_runtime_smoke(  # noqa: E731 - one call site per test
        region="us-east-1", client_secret_arn=None, runtime_arn="staff-runtime",
        expected_fingerprint="a" * 64, root=root,
        required={"cognito_pool": "pool", "cognito_client": "client", "credentials_secret": "credentials",
                  "db_cluster_arn": "cluster", "db_secret_arn": "secret"})
    return provisioner, run, calls


_READY_CASE = {"status": "ready", "build_fingerprint": "a" * 64,
               "case_access": {"database_role": "pellier_operator_tools",
                               "visible_orders": ["CUST-JESSICA"], "visible_tickets": ["CUST-JESSICA"]}}


def test_staff_probe_asks_again_in_a_new_turn_after_an_empty_reply(monkeypatch, tmp_path):
    """An empty staff reply is asked again with a fresh turn, so the probe's one-audit-row rule
    still holds for the turn that answered, and the retry is kept for the health gate."""
    from services import operator_runtime_client

    empty = operator_runtime_client.OperatorRuntimeEmptyReply("operator_runtime_invalid_response")
    provisioner, run, calls = _staff_smoke_with_replies(monkeypatch, tmp_path, [empty, dict(_READY_CASE)])
    proof = run()
    assert len(calls) == 2 and calls[0]["turn_id"] != calls[1]["turn_id"]
    assert proof["turn_id"] == calls[1]["turn_id"]
    record = (tmp_path / provisioner.RUNTIME_REPLY_RETRIES).read_text("utf-8")
    assert "staff Runtime" in record and record.count("\n") == 1


def test_empty_staff_replies_do_not_use_up_the_build_attempts(monkeypatch, tmp_path):
    """Three empty replies, then eleven answers from the previous build, then this build: the
    probe passes, because an empty reply says nothing about which build answered."""
    from services import operator_runtime_client

    empty = operator_runtime_client.OperatorRuntimeEmptyReply("operator_runtime_invalid_response")
    stale = {**_READY_CASE, "build_fingerprint": "b" * 64}
    replies = [empty] * 3 + [dict(stale) for _ in range(11)] + [dict(_READY_CASE)]
    _provisioner, run, calls = _staff_smoke_with_replies(monkeypatch, tmp_path, replies)
    assert run()["build_fingerprint"] == "a" * 64 and len(calls) == 15


def test_staff_probe_names_an_empty_reply_that_never_recovers(monkeypatch, tmp_path):
    from services import operator_runtime_client

    provisioner = _load_provisioner()
    tries = provisioner.UNREADABLE_REPLY_TRIES
    empty = operator_runtime_client.OperatorRuntimeEmptyReply("operator_runtime_invalid_response")
    _provisioner, run, calls = _staff_smoke_with_replies(monkeypatch, tmp_path, [empty] * tries)
    with pytest.raises(RuntimeError, match="empty") as failure:
        run()
    assert "did not serve the deployed build" not in str(failure.value) and len(calls) == tries


def test_staff_probe_does_not_ask_again_after_a_refusal(monkeypatch, tmp_path):
    from services import operator_runtime_client

    refused = operator_runtime_client.OperatorRuntimeError("staff_scope_required")
    _provisioner, run, calls = _staff_smoke_with_replies(monkeypatch, tmp_path, [refused, dict(_READY_CASE)])
    with pytest.raises(operator_runtime_client.OperatorRuntimeError, match="staff_scope_required"):
        run()
    assert len(calls) == 1


@pytest.mark.parametrize("mapped", [False, True])
def test_claim_trigger_requires_seeded_customer_identity(
    monkeypatch: pytest.MonkeyPatch, mapped: bool
) -> None:
    provisioner = _load_provisioner()
    mapping = {"marco": "CUST-MARCO"} if mapped else {}
    deployed: list[dict] = []

    def deploy(**kwargs):
        deployed.append(kwargs)
        return {"mappedUsers": len(kwargs["mapping"])}

    monkeypatch.setitem(
        sys.modules,
        "deploy_customer_claim_trigger",
        SimpleNamespace(
            mapping_from_database=lambda *_args, **_kwargs: mapping,
            deploy_trigger=deploy,
        ),
    )
    kwargs = {
        "region": "us-east-1",
        "user_pool_id": "example-pool",
        "db_cluster_arn": "example-cluster",
        "db_secret_arn": "example-secret",
    }
    if mapped:
        assert provisioner._deploy_claim_trigger(**kwargs)["mappedUsers"] == 1
        assert deployed[0]["mapping"] == mapping
    else:
        with pytest.raises(RuntimeError, match="before managed provisioning"):
            provisioner._deploy_claim_trigger(**kwargs)
        assert deployed == []


@pytest.mark.parametrize(
    ("rail", "should_pass"),
    [
        ("gateway-mcp", True),
        ("in-process", False),
        ("", False),
    ],
)
def test_runtime_smoke_requires_gateway_mcp_rail(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    rail: str,
    should_pass: bool,
) -> None:
    module = _load_provisioner()

    class Secrets:
        def get_secret_value(self, *, SecretId):
            if "client" in SecretId:
                return {"SecretString": json.dumps({"client_secret": "secret"})}
            return {
                "SecretString": json.dumps(
                    {"users": [{"username": "Marco", "password": "Password1"}]}
                )
            }

    class Cognito:
        def admin_initiate_auth(self, **_kwargs):
            return {"AuthenticationResult": {"AccessToken": "jwt-token"}}

        def get_user(self, **_kwargs):
            return {"Username": "marco"}

    def fake_client(service, **_kwargs):
        return Secrets() if service == "secretsmanager" else Cognito()

    monkeypatch.setattr(module.boto3, "client", fake_client)

    access_token, username = module._cognito_access_token(
        region="us-east-1",
        user_pool_id="us-east-1_pool",
        client_id="client-id",
        credentials_secret_arn="test-users",
        client_secret_arn="client-secret",
    )
    assert access_token == "jwt-token"
    assert username == "marco"

    runtime_payload = {
        "response": "runtime response",
        "rail": rail,
    }
    monkeypatch.setattr(
        module,
        "_agentcore",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            args=["agentcore", "invoke"],
            returncode=0,
            stdout=json.dumps(
                {
                    "success": True,
                    "response": json.dumps(runtime_payload),
                }
            ),
            stderr="",
        ),
    )

    invoke = lambda: module._authenticated_runtime_smoke(
        root=tmp_path,
        access_token=access_token,
        username=username,
        env={},
    )
    if should_pass:
        assert invoke()["rail"] == "gateway-mcp"
    else:
        with pytest.raises(RuntimeError, match="Gateway MCP"):
            invoke()


def _fake_jwt(claims: dict) -> str:
    import base64

    def part(obj: dict) -> str:
        raw = json.dumps(obj).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    return f"{part({'alg': 'RS256'})}.{part(claims)}.sig"


def _cognito_fakes(tokens: list[str]):
    class Secrets:
        def get_secret_value(self, *, SecretId):
            return {"SecretString": json.dumps(
                {"users": [{"username": "marco", "password": "Password1"}]})}

    class Cognito:
        calls = 0

        def admin_initiate_auth(self, **_kwargs):
            token = tokens[min(Cognito.calls, len(tokens) - 1)]
            Cognito.calls += 1
            return {"AuthenticationResult": {"AccessToken": token}}

        def get_user(self, **_kwargs):
            return {"Username": "marco"}

    return Secrets, Cognito


def test_the_smoke_token_is_minted_again_until_the_customer_claim_appears(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cognito applies a trigger attachment with a lag: on 2026-11-02 a token minted four
    seconds after the attachment carried no claim and the event failed its gate."""
    module = _load_provisioner()
    bare = _fake_jwt({"sub": "s", "token_use": "access"})
    stamped = _fake_jwt({"sub": "s", "token_use": "access", "custom:customer_id": "CUST-MARCO"})
    Secrets, Cognito = _cognito_fakes([bare, bare, stamped])
    monkeypatch.setattr(module.boto3, "client",
                        lambda service, **_k: Secrets() if service == "secretsmanager" else Cognito())
    naps: list[float] = []
    monkeypatch.setattr(module.time, "sleep", naps.append)

    token, username = module._cognito_access_token(
        region="us-east-1", user_pool_id="pool", client_id="client",
        credentials_secret_arn="users", client_secret_arn=None,
        expect_customer_claim=True, claim_attempts=5, claim_wait_seconds=10.0,
    )

    assert token == stamped and username == "marco"
    assert Cognito.calls == 3 and naps == [10.0, 10.0]


def test_a_trigger_that_never_stamps_the_claim_fails_the_proof_with_the_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_provisioner()
    bare = _fake_jwt({"sub": "s", "token_use": "access"})
    Secrets, Cognito = _cognito_fakes([bare])
    monkeypatch.setattr(module.boto3, "client",
                        lambda service, **_k: Secrets() if service == "secretsmanager" else Cognito())
    monkeypatch.setattr(module.time, "sleep", lambda _s: None)

    with pytest.raises(RuntimeError, match="no custom:customer_id after 3 sign-ins"):
        module._cognito_access_token(
            region="us-east-1", user_pool_id="pool", client_id="client",
            credentials_secret_arn="users", client_secret_arn=None,
            expect_customer_claim=True, claim_attempts=3, claim_wait_seconds=0.0,
        )
    assert Cognito.calls == 3


def test_the_proof_token_requires_the_customer_claim() -> None:
    """The smoke's mint asks for the claim; the gateway listing proof relies on it too."""
    source = PROVISIONER.read_text(encoding="utf-8")
    marker = "access_token, smoke_username = _cognito_access_token("
    calls = [i for i in range(len(source)) if source.startswith(marker, i)]
    assert len(calls) >= 2
    for call in calls:
        assert "expect_customer_claim=True" in source[call:call + 500]


def test_agentcore_command_errors_redact_bearer_tokens(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    module = _load_provisioner()
    monkeypatch.setattr(
        module.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            args=[],
            returncode=1,
            stdout="",
            stderr="denied",
        ),
    )

    with pytest.raises(RuntimeError) as exc_info:
        module._run(
            ["agentcore", "invoke", "--bearer-token", "secret-token"],
            cwd=tmp_path,
        )

    assert "secret-token" not in str(exc_info.value)
    assert "--bearer-token <redacted>" in str(exc_info.value)


def test_policy_attachment_is_a_provisioning_hard_gate() -> None:
    source = PROVISIONER.read_text(encoding="utf-8")
    renderer = AGENTCORE_RENDERER.read_text(encoding="utf-8")

    assert '"policyEngineConfiguration"' in renderer
    assert '"mode": "ENFORCE"' in renderer
    assert "policy_state = _require_state_resource(" in source
    assert '"policyEngines", identity.policy_engine_name' in source
    assert 'result["status"] = "ready"' in source
    assert source.index(
        "policy_state = _require_state_resource("
    ) < source.index('result["status"] = "ready"')
    assert "_live_policy_proof(" in source
    assert '"live_policy_allow",' in source and '"live_policy_deny",' in source
    assert source.index("stage(\"live policy allow and deny\")") < source.index(
        "stage(\"authenticated shopper Runtime\")"
    )
    assert "Gateway Policy mode is" in source
    assert "_discover_live_gateway_tools(" in source
    assert '"gateway_tools_discovered"' in source
    assert '"gateway_tool_count"' in source
    assert "len(tools) != len(expected)" in source
    assert "Gateway target mismatch" in source


def test_bootstrap_normalizes_cognito_aliases_before_managed_provisioning() -> None:
    source = BOOTSTRAP.read_text(encoding="utf-8")
    pool_alias = (
        'export COGNITO_POOL="${COGNITO_POOL:-'
        '${COGNITO_POOL_ID:-${COGNITO_USER_POOL_ID:-}}}"'
    )
    client_alias = (
        'export COGNITO_CLIENT="${COGNITO_CLIENT:-'
        '${COGNITO_CLIENT_ID:-}}"'
    )
    provision = "python3.14 '$REPO_PATH/scripts/provision_agentcore_end_to_end.py'"

    assert source.index(pool_alias) < source.index(provision)
    assert source.index(client_alias) < source.index(provision)
    assert "export COGNITO_POOL='${COGNITO_POOL:-}'" in source
    assert "export COGNITO_CLIENT='${COGNITO_CLIENT:-}'" in source
    assert "export AGENTCORE_RUNTIME_LOG_KMS_KEY_ARN=" in source
    assert "export AGENTCORE_RUNTIME_LOG_RETENTION_DAYS=" in source


def test_deploy_wrapper_requires_runtime_log_protection_inputs() -> None:
    source = (REPO / "scripts" / "deploy" / "deploy_all.sh").read_text(
        encoding="utf-8"
    )

    assert "AGENTCORE_RUNTIME_LOG_KMS_KEY_ARN" in source
    assert "AGENTCORE_RUNTIME_LOG_RETENTION_DAYS" in source


def test_a_reset_database_is_built_by_the_fresh_setup_itself() -> None:
    """A reset drops the schema and runs the fresh setup, so the two cannot differ."""
    reset = DATABASE_RESET.read_text(encoding="utf-8")
    assert "DROP SCHEMA IF EXISTS pellier CASCADE;" in reset
    assert reset.index("DROP SCHEMA") < reset.index('bash "$REPO/scripts/setup/database-setup.sh"')
    assert "TRUNCATE" not in reset


def test_the_seed_runs_after_the_catalog_it_reads() -> None:
    """The seed's warehouse rows are derived from the catalog's quantities."""
    setup = DATABASE_SETUP.read_text(encoding="utf-8")
    schema = setup.index("apply 001_schema.sql")
    catalog = setup.index("scripts/seed_pellier_catalog.py --from-cache")
    seed = setup.index("apply 002_seed.sql")
    assert schema < catalog < seed
    seed_sql = SEED.read_text(encoding="utf-8")
    assert "INSERT INTO pellier.warehouse_inventory" in seed_sql
    assert "products disagree with their warehouse rows" in seed_sql


def test_facilitator_dry_run_requires_managed_rail_and_the_stock_audit_row() -> None:
    source = FACILITATOR_DRY_RUN.read_text(encoding="utf-8")
    assert '-H "Authorization: Bearer ${POLICY_TOKEN}"' in source
    assert 'runtime_rail" == "gateway-mcp"' in source
    assert "POLICY_ALLOW_SESSION" not in source
    assert "POLICY_DENY_SESSION" not in source
    assert "tool_audit WHERE tool='check_stock'" in source


def test_preference_seed_uses_access_token() -> None:
    source = SEED_PREFERENCES.read_text(encoding="utf-8")
    assert "AuthenticationResult.AccessToken" in source
    assert "AuthenticationResult.IdToken" not in source


def test_hash_locked_test_requirements_include_async_pytest_plugin() -> None:
    lock = (REPO / "pellier" / "backend" / "requirements.lock").read_text(
        encoding="utf-8"
    )
    assert "pytest-asyncio==1.4.0" in lock


# ---------------------------------------------------------------------------
# Governed database role and row-level security
# ---------------------------------------------------------------------------
#
# 001_schema.sql creates the one application role and its two owner policies,
# and 002_seed.sql writes each customer's Cognito username, which both the
# policies and the pre-token claim trigger read. No bootstrap or reset step
# maps Cognito subjects to customers any more.


def test_the_whole_database_is_two_migration_files() -> None:
    names = sorted(p.name for p in (REPO / "scripts" / "migrations").glob("*.sql"))
    assert names == ["001_schema.sql", "002_seed.sql"]


def test_bootstrap_delegates_database_setup() -> None:
    body = BOOTSTRAP.read_text()
    assert "scripts/setup/database-setup.sh" in body


def test_the_schema_creates_the_role_and_both_owner_policies() -> None:
    sql = SCHEMA.read_text(encoding="utf-8")
    assert "CREATE ROLE pellier_agent NOLOGIN NOINHERIT NOBYPASSRLS;" in sql
    assert "CREATE POLICY orders_own_rows ON pellier.orders TO pellier_agent" in sql
    assert "CREATE POLICY support_tickets_own_rows ON pellier.support_tickets TO pellier_agent" in sql
    assert "current_setting('pellier.principal_username', true)" in sql


def test_the_seed_names_every_shopper_by_their_sign_in() -> None:
    seed = SEED.read_text(encoding="utf-8")
    for username, customer in (("marco", "CUST-MARCO"), ("anna", "CUST-ANNA"),
                               ("theo", "CUST-THEO"), ("jessica", "CUST-JESSICA")):
        assert re.search(rf"'{customer}', '[^']+', '{username}'", seed), customer


def test_reset_refreshes_the_customer_claim_trigger_and_fails_closed() -> None:
    body = RESET_GOVERNED.read_text()
    assert "scripts/deploy/deploy_customer_claim_trigger.py" in body
    assert "_quarantine claim-trigger" in body
    assert 'warn "Customer claim trigger' not in body
    assert "seed_principal_mappings" not in body


def test_health_gate_proves_the_customer_claim_on_a_shopper_token() -> None:
    gate = HEALTH_GATE.read_text(encoding="utf-8")
    assert "custom:customer_id" in gate
    assert "FROM pellier.customers WHERE cognito_username" in gate
    assert "carries no custom:customer_id" in gate
    assert "principal_customers" not in gate


def test_the_health_gate_refuses_a_shopper_token_without_the_customer_claim(tmp_path) -> None:
    """A detached claim trigger denies every owner-scoped read while sign-in still works."""
    proc = _run_health_gate(
        tmp_path, model_ready=True, workshop_format="governed", managed_ready=True,
        shopper_claim_ready=False,
    )
    assert proc.returncode != 0, proc.stdout
    assert "carries no custom:customer_id" in proc.stdout


def test_the_health_gate_passes_a_shopper_token_whose_claim_matches_the_mapping(tmp_path) -> None:
    proc = _run_health_gate(
        tmp_path, model_ready=True, workshop_format="governed", managed_ready=True,
    )
    assert "custom:customer_id=CUST-MARCO, matching the mapping" in proc.stdout, proc.stdout


def test_a_deploy_that_passed_on_its_second_try_is_reported_and_changes_no_verdict(
        tmp_path) -> None:
    """The provisioner retries a deploy whose CDK synth failed; a passing retry is silent
    unless the gate names the record it keeps beside the project folder."""
    record = ("2026-11-08T22:18:28Z agentcore deploy --yes --json: The CDK synth failed, "
              "and passed when run again here; deploying again.\n")
    common = {"model_ready": True, "workshop_format": "governed", "managed_ready": True}
    for name in ("without", "with"):
        (tmp_path / name).mkdir()
    without = _run_health_gate(tmp_path / "without", **common)
    with_record = _run_health_gate(tmp_path / "with", **common, synth_retries=record)
    assert "passed only on a second try" not in without.stdout
    assert ("1 AgentCore deploy(s) passed only on a second try after a CDK synth failure. "
            "Keep ") in with_record.stdout
    assert "Last: 2026-11-08T22:18:28Z agentcore deploy --yes --json: The CDK synth" in (
        with_record.stdout)
    assert with_record.returncode == without.returncode


def test_an_unreadable_runtime_reply_that_was_asked_again_is_reported_and_changes_no_verdict(
        tmp_path) -> None:
    """A smoke, hello or check turn asks again after an empty Runtime reply (a test event,
    25 Nov 2026). A recovered run is otherwise silent; the gate names the record."""
    record = ("2026-11-25T21:11:34Z shopper Runtime smoke, ask 1 of 4, session builders-smoke-1: "
              "AgentCore CLI reported success with an empty Runtime reply\n")
    common = {"model_ready": True, "workshop_format": "governed", "managed_ready": True}
    for name in ("without", "with"):
        (tmp_path / name).mkdir()
    without = _run_health_gate(tmp_path / "without", **common)
    with_record = _run_health_gate(tmp_path / "with", **common, reply_retries=record)
    assert "Runtime probe failures recorded" not in without.stdout
    assert "Runtime probe failures recorded: 1. Keep " in with_record.stdout
    assert "Last: 2026-11-25T21:11:34Z shopper Runtime smoke" in with_record.stdout
    assert with_record.returncode == without.returncode


def test_the_reset_finds_uv_whoever_starts_it(tmp_path) -> None:
    """Bootstrap starts its closing reset with `sudo -u participant bash -c`, whose PATH lacks
    the participant's ~/.local/bin. The reset's starter redeploy rebuilds the Runtime with uv,
    and on the 2026-11-08 test event its CDK synth failed: "uv is required"."""
    (line,) = [line for line in RESET_GOVERNED.read_text().splitlines()
               if line.startswith("export PATH=")]
    uv = tmp_path / ".local" / "bin" / "uv"
    uv.parent.mkdir(parents=True)
    uv.write_text("#!/bin/sh\n")
    uv.chmod(0o755)
    done = subprocess.run(["bash", "-c", f"{line}\ncommand -v uv"], capture_output=True,
                          text=True, env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"})
    assert done.stdout.strip() == str(uv), done.stderr


def test_the_runtime_role_never_requests_bypassrls() -> None:
    """A runtime role with BYPASSRLS would void every policy silently.

    Scoped to role-defining statements. The health gate then checks the live
    attribute, because a role changed after setup would not show in the schema file.
    ``ALTER ROLE <name> SET|RESET <setting>`` only sets a session default and
    cannot change a role attribute, so it is not a role-defining statement.

    The one exception is the credit function's owner. It cannot log in, only the
    database owner can SET ROLE to it, and it stands in for the table owner the
    function ran as before, whom row-level security never bound either. No
    session runs as it except through the function's fixed body.
    """
    for line in SCHEMA.read_text().splitlines():
        stripped = line.strip()
        lowered = stripped.lower()
        if stripped.startswith("--") or not ("create role" in lowered or "alter role" in lowered):
            continue
        if re.search(r"\balter role\s+\S+\s+(set|reset)\s", lowered):
            continue
        if lowered.startswith("create role pellier_credit_owner "):
            assert re.search(r"\bnologin\b", lowered), f"the owner must not log in: {stripped}"
            continue
        assert "nobypassrls" in lowered, f"role statement may grant BYPASSRLS: {stripped}"
    assert "NOT r.rolbypassrls" in HEALTH_GATE.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Participant workspace: Code Editor conventions
#
# Derived from delivery experience across sibling workshops, not from this
# repo's own behaviour, so the assertions cannot cement a local bug.
# ---------------------------------------------------------------------------

BOOTSTRAP_ENV = REPO / "scripts" / "bootstrap-environment.sh"
# Participants like to go deep with the code, so the Explorer shows the whole source. These
# stay hidden: build and cache output, runtime state, and the files that hold the box's
# configuration and credentials. Nothing else.
HIDDEN_NOISE_AND_SECRETS = {
    "**/.git", "**/.vscode", "**/.venv", "**/__pycache__", "**/.pytest_cache",
    "**/.ruff_cache", "**/.DS_Store", "**/node_modules", "**/dist", "logs", "tmp",
    "package.zip", ".workshop-ref.json", ".agentcore-project", ".local", ".worktrees",
    "**/.env", "**/.env.*", "**/.provision.env",
}
# Source a participant may want to read, which earlier versions hid.
SHOWN_SOURCE = (
    "tests", "docs", "data", ".github", ".claude", "LICENSE", "NOTICE", "VOICE.md",
    "WORKSHOP.md", "package.json", "package-lock.json", ".gitignore",
    "workshop/architecture-diagrams", "workshop/starters", "workshop/participant-files.json",
    "workshop/story-arc.json", "workshop/lab-3-otel-contract.jq",
)
# The exercises and queries the lab guide opens or runs.
GUIDE_WORKSHEETS = (
    "workshop/lab-1-fusion.sql",
    "workshop/lab-1-index.sql",
    "workshop/lab-1-meaning.sql",
    "workshop/lab-1-receipt.sql",
    "workshop/lab-3-agent-workload.sql",
    "workshop/lab-3-row-ownership.sql",
    "workshop/lab-4-absence.sql",
    "workshop/wrap-up-reconstruct.sql",
)


def _settings_blocks() -> list[dict]:
    """Return every Code Editor settings heredoc as parsed JSON."""
    source = BOOTSTRAP_ENV.read_text(encoding="utf-8")
    blocks = []
    for tag in ("VSCODE_SETTINGS", "WORKSPACE_SETTINGS"):
        match = re.search(rf"<< '{tag}'\n(.*?)\n{tag}\n", source, re.S)
        assert match, f"{tag} heredoc not found"
        blocks.append(json.loads(match.group(1)))
    return blocks


def test_both_settings_files_are_valid_json() -> None:
    """A malformed settings file is ignored silently; the editor just looks wrong."""
    assert len(_settings_blocks()) == 2


def test_the_editor_opens_without_a_dialog() -> None:
    """Any first-run prompt costs every participant the same minute."""
    user_settings, _workspace = _settings_blocks()
    assert user_settings["workbench.startupEditor"] == "none"
    assert user_settings["workbench.tips.enabled"] is False
    assert user_settings["update.showReleaseNotes"] is False
    # VS Code's setting id carries the `workbench.` prefix. Asserting the
    # abbreviated form some notes use would fail against correct settings.
    assert (
        user_settings["workbench.welcomePage.walkthroughs.openOnInstall"] is False
    )
    trust = [k for k in user_settings if k.startswith("security.workspace.trust")]
    assert len(trust) >= 4, f"workspace-trust prompts not fully disabled: {trust}"


def test_the_ui_scales_for_a_projector() -> None:
    """Editor font alone leaves the sidebar, tabs, and palette unreadable.

    `window.zoomLevel` is the setting that scales the whole interface, which is
    what a participant reading from the back of a room actually needs.
    """
    for settings in _settings_blocks():
        assert settings.get("window.zoomLevel", 0) >= 1
        assert settings["terminal.integrated.fontSize"] >= 18
        assert settings["workbench.colorTheme"] == "Default Dark Modern"


def test_code_editor_terminals_start_at_the_root_and_a_reload_reattaches() -> None:
    """Every Code Editor terminal starts where the guide's commands run, only the workshop
    terminal prints the welcome, and a reload reattaches it; link badges stay off, and a
    drop-down, not a tab list, picks the terminal."""
    user_settings, _workspace = _settings_blocks()
    assert user_settings["task.reconnection"] is True
    # The tab list's hover actions put Rerun Task over the workshop terminal's name.
    assert user_settings["terminal.integrated.tabs.enabled"] is False
    assert user_settings["explorer.decorations.badges"] is False
    assert user_settings["workbench.editor.decorations.badges"] is False
    source = BOOTSTRAP_ENV.read_text(encoding="utf-8")
    block = source[source.index('if [[ $- == *i* && "${TERM_PROGRAM:-}" == "vscode" ]]'):]
    block = block[: block.index("\nEOF")]
    assert "cd /workshop/sample-pellier-agentic-search-apg" in block
    assert 'if [[ -n "${PELLIER_WORKSHOP_TERMINAL:-}" ]]' in block
    assert "bash scripts/workshop-banner.sh" in block
    assert (REPO / "scripts" / "workshop-banner.sh").is_file()


def test_show_tabs_in_the_terminal_drop_down_is_undone() -> None:
    """The drop-down's "Show Tabs" deletes the tabs setting for the rest of the event; a path
    unit on the user settings file runs keep_terminal_tabs_off.py, as the participant, to put
    it back, and the unit is enabled and started at bootstrap."""
    source = BOOTSTRAP_ENV.read_text(encoding="utf-8")
    service = source[source.index("cat > /etc/systemd/system/pellier-terminal-tabs.service"):]
    service = service[: service.index("\nEOF")]
    watcher = source[source.index("cat > /etc/systemd/system/pellier-terminal-tabs.path"):]
    watcher = watcher[: watcher.index("\nEOF")]
    assert "User=$CODE_EDITOR_USER" in service
    assert ("ExecStart=/usr/bin/python3 $HOME_FOLDER/$REPO_NAME/scripts/keep_terminal_tabs_off.py "
            "$SETTINGS_DIR/settings.json") in service
    assert "StartLimitIntervalSec=0" in service
    assert "PathChanged=$SETTINGS_DIR/settings.json" in watcher
    assert "systemctl enable --now pellier-terminal-tabs.path" in source
    assert source.index('SETTINGS_DIR="') < source.index("pellier-terminal-tabs.path <<")
    assert (REPO / "scripts" / "keep_terminal_tabs_off.py").is_file()


def test_the_automatic_terminal_task_can_actually_fire() -> None:
    """A folderOpen task only runs from the .vscode of the folder that opened.

    It also needs automatic tasks allowed, or the editor prompts instead of
    running it - which is the same as not having the task.
    """
    _user, workspace = _settings_blocks()
    assert workspace["task.allowAutomaticTasks"] == "on"
    source = BOOTSTRAP_ENV.read_text(encoding="utf-8")
    configurator = (REPO / "scripts" / "configure_participant_workspace.py").read_text(
        encoding="utf-8"
    )
    assert '"runOn": "folderOpen"' in configurator
    # The task is written into the repo folder's .vscode, not the parent.
    assert 'vscode = repo / ".vscode"' in configurator
    assert '--repo "$HOME_FOLDER/$REPO_NAME"' in source


def test_source_control_is_hidden_from_the_editor() -> None:
    """An injected lab seam otherwise reads as a mistake worth reverting."""
    user_settings, _workspace = _settings_blocks()
    assert user_settings["git.enabled"] is False
    assert user_settings["git.decorations.enabled"] is False
    assert user_settings["scm.diffDecorations"] == "none"


def test_pyright_resolves_the_backends_own_imports_from_the_lab_files() -> None:
    """Seen on event 20: without it every lab Python file opened yellow with "Import
    'services...' could not be resolved", which a participant reads as their edit being wrong."""
    user_settings, _workspace = _settings_blocks()
    paths = user_settings["python.analysis.extraPaths"]
    assert paths == ["/workshop/sample-pellier-agentic-search-apg/pellier/backend"]
    assert (REPO / "pellier" / "backend" / "services").is_dir()


def test_the_explorer_shows_the_whole_source_and_hides_only_noise_and_secrets() -> None:
    """Participants like to go deep with the code. Both the user settings and the workspace
    hide exactly build and cache output, runtime state and the files that hold the box's
    configuration and credentials; tests, docs, data, CI, the story arc and every other
    source file stay in the Explorer and in Quick Open and search, which inherit
    files.exclude."""
    user_settings, _workspace = _settings_blocks()
    excludes = user_settings["files.exclude"]
    workspace_excludes = json.loads(
        (REPO / "Pellier.code-workspace").read_text(encoding="utf-8"))["settings"]["files.exclude"]
    for listing in (excludes, workspace_excludes):
        assert {pattern for pattern, hidden in listing.items() if hidden} == (
            HIDDEN_NOISE_AND_SECRETS)
        for shown in (*SHOWN_SOURCE, "policies", "skills", "solutions", "pellier",
                      "pellier/frontend", "takeaway", "workshop", "scripts",
                      *GUIDE_WORKSHEETS):
            assert shown not in listing, f"{shown} must stay visible in the Explorer"


def test_restarting_the_backend_raises_no_port_forwarding_toast() -> None:
    """Every lab restart re-binds port 8000, and auto-forwarding announced it each time.

    "Your application running on port 8000 is available" covered the terminal's next command
    at the moment participants read it. Pellier is served through Code Editor's /ports/8000/
    proxy, which does not depend on auto-forwarding (proved on a live event).
    """
    user_settings, _workspace = _settings_blocks()
    assert user_settings["remote.autoForwardPorts"] is False


def test_the_settings_comment_says_why_so_little_is_hidden() -> None:
    source = BOOTSTRAP_ENV.read_text(encoding="utf-8")
    comment = source[source.index("# files.exclude"):source.index("cat > \"$SETTINGS_DIR")]
    assert "whole source" in comment
    for stale in ("Repo meta", "facilitator brief (WORKSHOP.md)", "hidden from the tree"):
        assert stale not in comment


def test_the_workspace_is_detached_from_git_on_every_path() -> None:
    """Hiding the panel does not stop `git checkout -- .` in a terminal.

    The fallback clone always deleted .git. The CloudFormation path did not, so
    an event box shipped a live detached checkout and a participant could revert
    the exercise mid-lab, or stash it, with nothing on screen to explain where
    their work went. Both paths must converge.
    """
    source = (REPO / "scripts" / "bootstrap-labs.sh").read_text(encoding="utf-8")
    moves = re.findall(r'mv "\$REPO_PATH/\.git" "\$LAB_SOURCE_GIT"', source)
    assert moves, "bootstrap no longer moves .git out of the workspace"
    assert 'rm -rf "$REPO_PATH/.git"' not in source

    # The removal must not be reachable only from inside the clone branch.
    guard = 'if [ -d "$REPO_PATH/.git" ]; then'
    assert guard in source, "unconditional .git removal guard is missing"
    assert source.index(guard) > source.index('log "✅ Repository exists"'), (
        ".git removal must sit after the clone branch, so it covers the event path"
    )


def test_provenance_survives_removing_git() -> None:
    """After .git is gone, a file must still answer which content this box runs."""
    source = (REPO / "scripts" / "bootstrap-labs.sh").read_text(encoding="utf-8")
    assert source.count(".workshop-ref.json") >= 2, (
        "provenance is written on only one of the two paths"
    )
    assert "cloudformation-userdata" in source
    assert "bootstrap-fallback" in source


def test_participant_psql_is_proven_during_bootstrap() -> None:
    """Every SQL step in the guide is typed as a bare `psql`.

    If that path is broken, Lab 2 is where a participant finds out. The check
    must run as the participant with no PGPASSWORD, so a pass means `.pgpass`
    was found and readable; running it as root with the script's own password
    would prove something no participant does.
    """
    source = (REPO / "scripts" / "bootstrap-labs.sh").read_text(encoding="utf-8")
    probe = re.search(
        r"sudo -u \"\$CODE_EDITOR_USER\" env -i(.*?)psql -X -Atc 'SELECT 1'",
        source,
        re.S,
    )
    assert probe, "no participant psql probe in bootstrap"
    env_block = probe.group(1)
    assert "PGPASSWORD" not in env_block, (
        "the probe passes PGPASSWORD, so it cannot prove .pgpass works"
    )
    assert "PGSSLMODE=require" in env_block
    assert 'HOME="$PGPASS_DIR"' in env_block, "probe must resolve the user's .pgpass"


def test_a_bare_psql_negotiates_tls() -> None:
    """Aurora accepts TLS but does not require it unless rds.force_ssl is on."""
    source = (REPO / "scripts" / "bootstrap-labs.sh").read_text(encoding="utf-8")
    assert "export PGSSLMODE=require" in source


@pytest.mark.parametrize("probe_status", [0, 1])
def test_participant_sql_is_required_after_database_setup(probe_status: int) -> None:
    source = BOOTSTRAP.read_text(encoding="utf-8")
    start = source.index("# Verify the participant connection after database setup")
    end = source.index("# Memory is created once", start)
    assert source.index('if wait "$PID_DB"; then') < start
    program = f"""
set -euo pipefail
log() {{ :; }}
warn() {{ :; }}
fail() {{ printf '%s\\n' "$*" >&2; exit 1; }}
sudo() {{ return {probe_status}; }}
{source[start:end]}
printf 'continue_bootstrap\\n'
"""
    result = subprocess.run(
        ["bash", "-c", program],
        env={
            "PATH": os.environ["PATH"],
            "CODE_EDITOR_USER": "participant",
            "WORKSHOP_FORMAT": "governed",
            "PGPASS_DIR": "/nonexistent-participant-home",
            "DB_HOST": "db.example",
            "DB_PORT": "5432",
            "DB_USER": "test",
            "DB_NAME": "test",
        },
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == probe_status
    assert ("continue_bootstrap" in result.stdout) == (probe_status == 0)
    if probe_status:
        assert "after database setup" in result.stderr


def test_the_pgpass_file_is_not_world_readable() -> None:
    source = (REPO / "scripts" / "bootstrap-labs.sh").read_text(encoding="utf-8")
    assert 'chmod 600 "$PGPASS_DIR/.pgpass"' in source
    # And the shell profile belongs in the user's own .bashrc, never in
    # /etc/profile.d, which every account on the box can read.
    assert "/etc/profile.d" not in source


def test_the_health_gate_refuses_a_shopper_in_the_operator_group(tmp_path) -> None:
    """The specific regression the operator-group check exists to catch.

    `require_operator` used to accept any valid token, so `marco` could confirm, decline
    and execute any review. Adding a shopper to `pellier-operators` restores exactly that
    behaviour through a legitimate-looking configuration change, and no other check would
    notice: the group exists, the operator is in it, the API and Cedar both enforce
    membership, and the shopper simply has it.
    """
    proc = _run_health_gate(
        tmp_path,
        model_ready=True,
        workshop_format="governed",
        managed_ready=True,
        shopper_in_operator_group=True,
    )
    assert proc.returncode == 1, proc.stdout
    assert "shopper(s) in pellier-operators" in proc.stdout
    assert "marco" in proc.stdout


def test_the_health_gate_passes_when_only_the_operator_is_in_the_group(tmp_path) -> None:
    proc = _run_health_gate(
        tmp_path, model_ready=True, workshop_format="governed", managed_ready=True
    )
    assert proc.returncode == 0, proc.stdout
    assert "Operator group pellier-operators authorizes nadia" in proc.stdout
    assert "No shopper is in pellier-operators" in proc.stdout
    assert "Hosted UI client is configured for OAuth authorization-code sign-in" in proc.stdout
    assert "Seeded Operator can complete Cognito sign-in" in proc.stdout


def test_the_health_gate_refuses_an_operator_that_cannot_sign_in(tmp_path) -> None:
    proc = _run_health_gate(
        tmp_path,
        model_ready=True,
        workshop_format="governed",
        managed_ready=True,
        operator_token_ready=False,
    )
    assert proc.returncode == 1, proc.stdout
    assert "Seeded Operator cannot obtain a Cognito access token" in proc.stdout


# ---------------------------------------------------------------------------
# Quarantine marker and provisioning state machine
#
# A reset that could not clean AgentCore Memory or restore Cedar enforcement has
# left the box with someone else's residue or with denials that silently do not
# happen. Both used to exit 1 into a log nobody reads while the next `health`
# read green. The marker makes that state durable until a full reset clears it.
#
# The provisioning state file answers "how far did bootstrap actually get" for
# CloudFormation and for every later gate run: PROVISIONING -> APP_READY ->
# MANAGED_READY -> E2E_PROVED, or FAILED.
# ---------------------------------------------------------------------------

QUARANTINE_DEFAULT = '"${PELLIER_QUARANTINE_FILE:-/var/lib/pellier/quarantine}"'
PROVISION_STATE_DEFAULT = '"${PELLIER_PROVISION_STATE_FILE:-/var/lib/pellier/provision-state}"'


def _run_reset(
    tmp_path: Path,
    *,
    memory_exit: int = 0,
    policy_exit: int = 0,
    quarantine_seed: str | None = None,
    backend_listening: bool = False,
    baseline_ok: bool = True,
    deployment_suffix: str = "",
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Run the real reset against a sandbox repo with every external binary faked.

    The reset's own contract tests read its text. This one runs it, because the
    quarantine marker is a FILE the health gate reads, and "the script contains the
    string `_quarantine memory`" does not prove a marker is ever written, nor that a
    leg the box legitimately lacks avoids writing one.

    Args:
        tmp_path: The pytest sandbox.
        memory_exit: Exit status the faked interpreter returns for the Memory leg.
        policy_exit: Exit status the faked interpreter returns for the Policy leg.
        quarantine_seed: Marker content to place before the run, to prove a clean
            run clears it.
        backend_listening: Whether the faked curl answers /api/health. True also
            sets PELLIER_RESET_ALLOW_LIVE, since a listening backend with no systemd
            unit is exactly what the reset refuses to race.

    Returns:
        The completed process and the path the quarantine marker would occupy.
    """
    repo = tmp_path / "repo"
    fake_bin = tmp_path / "bin"
    (repo / "scripts" / "migrations").mkdir(parents=True)
    (repo / "pellier" / "backend" / ".venv" / "bin").mkdir(parents=True)
    project_name = f"pellier{deployment_suffix}"
    (repo / ".agentcore-project" / project_name / "agentcore").mkdir(parents=True)
    fake_bin.mkdir()

    quarantine_file = tmp_path / "quarantine"
    if quarantine_seed is not None:
        quarantine_file.write_text(quarantine_seed, encoding="utf-8")
    (repo / ".env").write_text(
        "DB_NAME=pellier\nDB_USER=pellier\nDB_HOST=localhost\nDB_PORT=5432\n"
        f"PELLIER_DEPLOYMENT_SUFFIX='{deployment_suffix}'\n",
        encoding="utf-8",
    )
    (repo / ".agentcore-project" / project_name / "agentcore" / "agentcore.json").write_text(
        "{}\n", encoding="utf-8"
    )
    for migration in (REPO / "scripts" / "migrations").glob("*.sql"):
        (repo / "scripts" / "migrations" / migration.name).touch()
    # The real database reset and setup run against the faked psql and interpreter below.
    (repo / "scripts" / "setup").mkdir()
    shutil.copy2(DATABASE_RESET, repo / "scripts" / "setup" / DATABASE_RESET.name)
    shutil.copy2(DATABASE_SETUP, repo / "scripts" / "setup" / DATABASE_SETUP.name)
    (repo / "scripts" / "lib").mkdir()
    shutil.copy2(REPO / "scripts" / "lib" / "agentcore-reset.sh",
                 repo / "scripts" / "lib" / "agentcore-reset.sh")
    _write_executable(repo / "scripts" / "health-gate.sh", "#!/bin/bash\nexit 0\n")
    _write_executable(
        repo / "pellier" / "backend" / ".venv" / "bin" / "python",
        f"""#!/bin/bash
case "$1" in
  *resolve_agentcore_identity.py) shift; exec '{sys.executable}' '{REPO / "scripts/deploy/resolve_agentcore_identity.py"}' "$@" ;;
  *reset_memory_runtime.py) exit {memory_exit} ;;
  *policy_mode.py) exit {policy_exit} ;;
  -) printf '%s\\n' "$*" >> '{repo / "cli-config-inspection.log"}'; exit 10 ;;
esac
exit 0
""",
    )
    # Baseline verification reads real counts: the lab tables empty, the seeded
    # tables at their fresh counts, and Jessica's two returns open.
    approvals = "0" if baseline_ok else "1"
    _write_executable(
        fake_bin / "psql",
        f"""#!/bin/bash
case "$*" in
  *CUST-JESSICA*) printf '2\\n' ;;
  *"FROM pellier.approvals;"*) printf '{approvals}\\n' ;;
  *"FROM pellier.product_catalog;"*) printf '50000\\n' ;;
  *"FROM pellier.warehouse_inventory;"*) printf '150000\\n' ;;
  *"FROM pellier.customers;"*) printf '4\\n' ;;
  *"FROM pellier.orders;"*) printf '21\\n' ;;
  *"FROM pellier.support_tickets;"*) printf '3\\n' ;;
  *"count(*)"*) printf '0\\n' ;;
esac
exit 0
""",
    )
    _write_executable(
        fake_bin / "curl",
        "#!/bin/bash\n"
        + ("printf '{\"status\":\"healthy\"}'\n" if backend_listening else "exit 1\n"),
    )
    # No systemd on this host, which is the developer-clone branch of the contract.
    _write_executable(fake_bin / "systemctl", "#!/bin/bash\nexit 1\n")
    _write_executable(
        fake_bin / "jq",
        f"""#!/bin/bash
printf '%s\\n' "$*" >> '{repo / "cli-config-inspection.log"}'
case "$*" in
  *policyEngines*) exit 1 ;;
  *agentCoreGateways*) printf 'ENFORCE\\n' ;;
esac
exit 0
""",
    )

    env = os.environ.copy()
    env["PATH"] = f"{fake_bin}:{env['PATH']}"
    env["PELLIER_REPO"] = str(repo)
    env["PELLIER_QUARANTINE_FILE"] = str(quarantine_file)
    for inherited in ("PELLIER_RESET_SKIP_MEMORY", "PELLIER_RESET_SKIP_AGENTCORE"):
        env.pop(inherited, None)
    if backend_listening:
        env["PELLIER_RESET_ALLOW_LIVE"] = "1"
    else:
        env.pop("PELLIER_RESET_ALLOW_LIVE", None)
    proc = subprocess.run(
        ["bash", str(RESET_GOVERNED)],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    return proc, quarantine_file


def test_reset_resolves_isolated_project_and_policy_engine(tmp_path: Path) -> None:
    proc, quarantine_file = _run_reset(
        tmp_path, deployment_suffix="rehearsal", backend_listening=True
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not quarantine_file.exists()
    inspected = (tmp_path / "repo/cli-config-inspection.log").read_text()
    # Lab 4's starter is declared in the isolated project, for its own engine.
    assert "pellier_rehearsal_policy_engine" in inspected
    assert "workshop/starters/credit_limit.cedar" in inspected
    assert "/.agentcore-project/pellierrehearsal/agentcore/agentcore.json" in inspected
    assert "Lab 4 policy credit_limit already declares its starter" in proc.stdout


def test_a_reset_that_leaves_a_stray_review_is_not_ready(tmp_path: Path) -> None:
    proc, _ = _run_reset(tmp_path, baseline_ok=False, backend_listening=True)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "Baseline: pellier.approvals should be empty, has 1" in proc.stdout
    assert "Baseline verified" not in proc.stdout


@pytest.mark.parametrize(
    ("leg", "reason"),
    [
        ("memory", "Could not clean AgentCore Memory runtime"),
        ("policy", "Could not restore live Cedar enforcement mode"),
    ],
)
def test_a_failed_restore_leg_actually_writes_the_marker_the_gate_reads(
    tmp_path: Path, leg: str, reason: str
) -> None:
    """The gate's READ is behavioral; without this the WRITE was only asserted as text."""
    proc, quarantine_file = _run_reset(
        tmp_path,
        memory_exit=1 if leg == "memory" else 0,
        policy_exit=1 if leg == "policy" else 0,
        backend_listening=leg == "policy",
    )
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert quarantine_file.exists(), proc.stdout + proc.stderr
    marker = json.loads(quarantine_file.read_text(encoding="utf-8"))
    assert marker["step"] == leg
    assert marker["reason"] == reason
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", marker["at"]), marker


def test_a_box_with_no_policy_engine_is_reported_not_quarantined(tmp_path: Path) -> None:
    """Exit 4 from policy_mode.py means "no engine provisioned", not "restore failed".

    Quarantining on it strands the box permanently: only a full successful reset
    clears the marker, and on a box with no engine that reset can never happen, so
    `health` fails forever. The seeded marker proves the recovery direction too.
    """
    proc, quarantine_file = _run_reset(
        tmp_path,
        policy_exit=4,
        quarantine_seed='{"reason": "stale", "step": "policy", "at": "2026-09-01T00:00:00Z"}',
        backend_listening=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not quarantine_file.exists(), proc.stdout
    assert "NOT_EVALUATED" in proc.stdout
    assert "Could not restore live Cedar enforcement mode" not in proc.stdout


def test_a_policy_mode_usage_or_project_error_is_a_failed_restore(tmp_path: Path) -> None:
    """Exit 2 is "no CLI project here" or a bad flag: the mode was not restored."""
    proc, quarantine_file = _run_reset(tmp_path, policy_exit=2, backend_listening=True)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert quarantine_file.exists(), proc.stdout
    assert "NOT_EVALUATED" not in proc.stdout
    assert "Could not restore live Cedar enforcement mode" in proc.stdout


def test_a_box_with_no_memory_resource_is_reported_not_quarantined(tmp_path: Path) -> None:
    """The Memory leg carries the same distinction on its own reserved exit code."""
    proc, quarantine_file = _run_reset(
        tmp_path, memory_exit=3, backend_listening=True
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not quarantine_file.exists(), proc.stdout
    assert "Could not clean AgentCore Memory runtime" not in proc.stdout


def test_the_reset_writes_a_quarantine_marker_when_memory_or_policy_cannot_be_restored() -> None:
    reset = RESET_GOVERNED.read_text(encoding="utf-8")
    assert f"QUARANTINE_FILE={QUARANTINE_DEFAULT}" in reset
    assert "_quarantine() {" in reset
    assert "sudo -n tee" in reset
    for key in ('"reason"', '"step"', '"at"'):
        assert key in reset, f"quarantine JSON lacks {key}"
    memory = reset[reset.index("reset_memory_runtime.py"):reset.index("# STEP 7")]
    lib = (REPO / "scripts" / "lib" / "agentcore-reset.sh").read_text(encoding="utf-8")
    assert "policy_mode.py" in lib
    assert 'PELLIER_RESET_FAILED_STEP="policy-mode"' in lib
    policy = reset[reset.index("_quarantine_for_failed_step() {"):
                   reset.rindex("_restart_services_and_wait || exit 1")]
    assert "_quarantine memory" in memory
    assert "_quarantine policy" in policy
    # A full success clears it, and only after both legs have actually run.
    assert "_clear_quarantine() {" in reset
    assert "_clear_quarantine\n" in reset
    assert reset.rindex("_clear_quarantine\n") > reset.index("_quarantine policy")


def test_the_health_gate_refuses_a_quarantined_box(tmp_path: Path) -> None:
    marker = json.dumps(
        {
            "reason": "Could not clean AgentCore Memory runtime",
            "step": "memory",
            "at": "2026-09-04T10:00:00Z",
        }
    )
    proc = _run_health_gate(
        tmp_path,
        model_ready=True,
        workshop_format="governed",
        managed_ready=True,
        quarantine=marker,
    )
    assert proc.returncode == 1, proc.stdout
    assert "Box is quarantined:" in proc.stdout
    assert '"step": "memory"' in proc.stdout
    assert "NOT READY" in proc.stdout
    assert f"QUARANTINE_FILE={QUARANTINE_DEFAULT}" in HEALTH_GATE.read_text(encoding="utf-8")


def test_bootstrap_creates_the_lifecycle_state_directory_for_the_participant() -> None:
    """The participant runs reset and must be able to write and clear the marker.

    No sudoers line for `tee`/`rm` on one path: the directory is group-writable by
    the participant's group instead, which is narrower than a passwordless rm.
    """
    bootstrap = BOOTSTRAP.read_text(encoding="utf-8")
    assert 'mkdir -p "$PELLIER_STATE_DIR"' in bootstrap
    assert 'PELLIER_STATE_DIR="/var/lib/pellier"' in bootstrap
    assert 'chown "root:$CODE_EDITOR_USER" "$PELLIER_STATE_DIR"' in bootstrap
    assert 'chmod 0775 "$PELLIER_STATE_DIR"' in bootstrap
    assert "/var/lib/pellier/quarantine" not in bootstrap.split("PELLIER_STATE_DIR=")[0]
    # Assert the GRANT, not the shell around it. The old slice ended at `visudo`,
    # so its `" rm " not in ...` could never see the `rm -f "$SUDOERS_FILE"` that
    # sits after it, and the assertion could not fail for the thing it named.
    granted = next(
        line for line in bootstrap.splitlines() if "NOPASSWD:" in line
    ).partition("NOPASSWD:")[2]
    assert "quarantine" not in granted
    assert "tee" not in granted
    assert re.search(r"\brm\b", granted) is None, granted
    assert "${SYSTEMCTL_BIN}" in granted, granted


def test_bootstrap_advances_the_provision_state_in_lifecycle_order() -> None:
    bootstrap = BOOTSTRAP.read_text(encoding="utf-8")
    assert f"PROVISION_STATE_FILE={PROVISION_STATE_DEFAULT}" in bootstrap
    assert "set_provision_state() {" in bootstrap
    assert 'chmod 0644 "$PROVISION_STATE_FILE"' in bootstrap
    positions = [
        bootstrap.index(f"set_provision_state {state}")
        for state in ("PROVISIONING", "APP_READY", "MANAGED_READY", "E2E_PROVED")
    ]
    assert positions == sorted(positions), "provision states are not written in order"
    # FAILED comes from the one function every fatal path already calls.
    fail_fn = bootstrap[bootstrap.index("fail() {"):]
    fail_fn = fail_fn[: fail_fn.index("\n")]
    assert "set_provision_state FAILED" in fail_fn
    # APP_READY means the service answered, not that systemd spawned it.
    app_ready = bootstrap.index("set_provision_state APP_READY")
    assert "api/health" in bootstrap[app_ready - 1500:app_ready]
    # MANAGED_READY sits with the managed proof, E2E_PROVED with the health gate.
    managed_ready = bootstrap.index("set_provision_state MANAGED_READY")
    assert bootstrap.index("AGENTCORE_OK=true") < managed_ready
    e2e_proved = bootstrap.index("set_provision_state E2E_PROVED")
    assert bootstrap.index("HEALTH_GATE_OK=true") < e2e_proved
    e2e = bootstrap[bootstrap.index("set_provision_state E2E_PROVED") - 400:]
    assert '"${WORKSHOP_FORMAT}" = "governed"' in e2e[:400]


def test_the_gate_verdict_starts_false_so_an_absent_gate_cannot_prove_anything() -> None:
    """E2E_PROVED and a CloudFormation SUCCESS both hang off this one flag.

    Initialised to true, a health-gate.sh that is missing or not executable skipped
    the `if` entirely and the flag stayed true: governed bootstrap reported a proved
    environment with no gate evidence at all. Only a gate that ran and passed may
    set it.
    """
    bootstrap = BOOTSTRAP.read_text(encoding="utf-8")
    assignments = re.findall(r"^\s*HEALTH_GATE_OK=(\w+)", bootstrap, re.M)
    assert assignments, "the health gate verdict flag is gone"
    assert assignments[0] == "false", f"the flag is initialised {assignments[0]}"
    # Exactly one place may raise it, and it sits inside the gate invocation.
    assert assignments.count("true") == 1
    gate_call = bootstrap.index("bash '$REPO_PATH/scripts/health-gate.sh'")
    assert gate_call < bootstrap.index("HEALTH_GATE_OK=true")
    # A missing or non-executable gate must say so rather than pass in silence.
    guard = bootstrap.index('if [ -x "$REPO_PATH/scripts/health-gate.sh" ]')
    assert "health gate" in bootstrap[guard:gate_call + 2000].lower()
    assert 'warn "No health gate' in bootstrap


def test_bootstrap_marks_its_own_gate_runs_as_the_proving_phase() -> None:
    """The gate demands E2E_PROVED, which bootstrap cannot have written yet.

    Bootstrap runs the gate twice before that state exists: once inside the
    governed reset, once at STEP 19. Both are marked as the proving run.
    """
    bootstrap = BOOTSTRAP.read_text(encoding="utf-8")
    reset_call = bootstrap.index("bash '$REPO_PATH/scripts/reset-governed-workshop.sh'")
    gate_call = bootstrap.index("bash '$REPO_PATH/scripts/health-gate.sh'")
    for position in (reset_call, gate_call):
        assert "export PELLIER_PROVISION_PHASE=bootstrap" in bootstrap[position - 400:position]


def test_fresh_bootstrap_creates_operator_before_the_reset_health_gate() -> None:
    """An empty pool cannot pass reset's full health gate before staff setup."""
    bootstrap = BOOTSTRAP.read_text(encoding="utf-8")
    credentials = bootstrap.index('CREDENTIALS_FILE="$HOME_FOLDER/test-credentials.txt"')
    operator = bootstrap.index('export OPERATOR_GROUP_SEEDED="$OPERATOR_GROUP_OK"')
    reset = bootstrap.index("bash '$REPO_PATH/scripts/reset-governed-workshop.sh'")
    preferences = bootstrap.index('bash "$REPO_PATH/scripts/seed-sample-preferences.sh"')
    final_gate = bootstrap.index("bash '$REPO_PATH/scripts/health-gate.sh'")
    managed = bootstrap.index('log "Provisioning full AgentCore managed path')
    assert operator < managed < credentials < reset < preferences < final_gate
    assert bootstrap.index('scripts/store_operator_credential.py') < operator


def test_stage_one_signals_success_only_from_the_proved_state() -> None:
    source = ENVIRONMENT_BOOTSTRAP.read_text(encoding="utf-8")
    assert f"PROVISION_STATE_FILE={PROVISION_STATE_DEFAULT}" in source
    read_state = source.index('cat "$PROVISION_STATE_FILE"')
    success = source.index('signal_cloudformation \\\n    "SUCCESS"')
    assert read_state < success
    decision = source[read_state:success]
    assert "E2E_PROVED" in decision
    assert "APP_READY" in decision and "MANAGED_READY" in decision
    assert 'signal_cloudformation "FAILURE"' in decision
    assert "${provision_state:-absent}" in decision


@pytest.mark.parametrize(
    ("state", "phase", "ready"),
    [
        ("E2E_PROVED", None, True),
        ("FAILED", None, False),
        ("MANAGED_READY", None, False),
        ("MANAGED_READY", "bootstrap", True),
        ("FAILED", "bootstrap", False),
    ],
)
def test_the_health_gate_requires_the_proved_state_outside_bootstrap(
    tmp_path: Path, state: str, phase: str | None, ready: bool
) -> None:
    proc = _run_health_gate(
        tmp_path,
        model_ready=True,
        workshop_format="governed",
        managed_ready=True,
        provision_state=state,
        provision_phase=phase,
    )
    assert f"Provision state: {state}" in proc.stdout
    if ready:
        assert proc.returncode == 0, proc.stdout
    else:
        assert proc.returncode == 1, proc.stdout
        assert "NOT READY" in proc.stdout


def test_the_health_gate_refuses_an_absent_state_file(tmp_path: Path) -> None:
    proc = _run_health_gate(
        tmp_path, model_ready=True, workshop_format="governed", managed_ready=True,
        provision_state="",
    )
    assert proc.returncode == 1, proc.stdout
    assert "Provision state: absent" in proc.stdout
    assert "Provision state absent at" in proc.stdout


def test_governed_bootstrap_makes_the_participant_credentials_file_required() -> None:
    bootstrap = BOOTSTRAP.read_text(encoding="utf-8")

    assert 'CREDENTIALS_FILE="$HOME_FOLDER/test-credentials.txt"' in bootstrap
    assert 'OUT_FILE="$CREDENTIALS_FILE"' in bootstrap
    assert '"$USER" == "nadia"' not in WRITE_TEST_CREDENTIALS.read_text()
    assert "pellier-oauth-callback.service" not in bootstrap
    assert "OAuth callback registration is a CloudFormation readiness dependency" in bootstrap


def test_credential_file_routes_participants_through_pellier_not_a_raw_hosted_ui_login() -> None:
    credentials_writer = WRITE_TEST_CREDENTIALS.read_text(encoding="utf-8")

    assert "open PellierURL from the Workshop Studio outputs" in credentials_writer
    assert "do not open a raw Hosted UI /login link" in credentials_writer
    assert 'echo "Sign-in URL: $HOSTED_UI"' not in credentials_writer


def _probe_payload(expected: str, **overrides) -> dict:
    proof = _valid_managed_receipt()["verification"]["live_policy_proof"][expected]
    payload = json.loads(json.dumps(proof))
    for key, value in overrides.items():
        if key == "evidence":
            payload["evidence"].update(value)
        else:
            payload[key] = value
    return payload


def _fake_probe_run(payloads: dict[str, dict], calls: list[list[str]]):
    def run(cmd, cwd=None, env=None, **_):
        calls.append([str(part) for part in cmd])
        tool = cmd[cmd.index("--tool") + 1]
        return SimpleNamespace(stdout=json.dumps(payloads[tool]), stderr="", returncode=0)

    return run


def test_live_policy_proof_probes_the_money_tool_as_a_shopper(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    provisioner = _load_provisioner()
    calls: list[list[str]] = []
    monkeypatch.setattr(provisioner, "_run", _fake_probe_run(
        {"get_return_policy": _probe_payload("allow"), "give_store_credit": _probe_payload("deny")},
        calls,
    ))

    proofs = provisioner._live_policy_proof(
        repo=tmp_path, deploy_dir=tmp_path / "deploy", env={}, probe_id="rc-1"
    )

    assert set(proofs) == {"allow", "deny"}
    assert [call[1].endswith("gateway_policy_probe.py") for call in calls] == [True, True]
    allow_cmd, deny_cmd = calls
    assert allow_cmd[allow_cmd.index("--user") + 1] == "theo"
    assert deny_cmd[deny_cmd.index("--user") + 1] == "theo"
    assert allow_cmd[allow_cmd.index("--turn-id") + 1] == "turn-readiness-rc-1"
    deny_args = json.loads(deny_cmd[deny_cmd.index("--arguments") + 1])
    assert deny_args == {
        "customer_id": "CUST-READINESS-PROBE",
        "amount_cents": 100,
        "reason": "readiness probe",
        "idempotency_key": "readiness-rc-1",
    }
    assert "--turn-id" not in deny_cmd


@pytest.mark.parametrize(
    ("expected", "payload", "message"),
    [
        (
            "deny",
            lambda: _probe_payload("deny", evidence={"tool_audit_rows": 1}),
            "left rows for idempotency key",
        ),
        (
            "deny",
            lambda: _probe_payload("deny", evidence={"store_credits_rows": 1}),
            "store_credits_rows",
        ),
        (
            "allow",
            lambda: _probe_payload("allow", evidence={"tool_audit_rows": 0, "tool_audit_row": None}),
            "did not leave exactly one tool_audit row",
        ),
        (
            "deny",
            lambda: _probe_payload(
                "deny", outcome="error", cedar_denial=False,
                error_type="HTTPStatusError", error="HTTPStatusError: 401 Unauthorized",
            ),
            "not a policy decision",
        ),
        (
            "deny",
            lambda: _probe_payload(
                "deny", outcome="allow", cedar_denial=False, error_type=None, error=None,
                evidence={"tool_audit_rows": 1, "store_credits_rows": 1},
            ),
            "Cedar did not block the credit tool",
        ),
    ],
)
def test_live_policy_proof_refuses_anything_but_the_expected_evidence(
    expected: str, payload, message: str,
) -> None:
    provisioner = _load_provisioner()
    with pytest.raises(RuntimeError) as exc_info:
        provisioner._check_policy_proof(expected, payload())
    assert message in str(exc_info.value)
    assert "theo -> pellier-store-tools___" in str(exc_info.value)


def test_policy_probe_id_is_legal_inside_a_lambda_turn_id() -> None:
    provisioner = _load_provisioner()
    probe_id = provisioner._policy_probe_id("rc/2026.10")
    assert re.fullmatch(r"[A-Za-z0-9_-]+", probe_id)
    assert re.fullmatch(r"turn-[A-Za-z0-9_-]{6,}", f"turn-readiness-{probe_id}")


def test_the_code_editor_installs_the_servers_psql_major() -> None:
    """Aurora runs PostgreSQL 18; a 17 client prints a version warning in every psql session."""
    source = ENVIRONMENT_BOOTSTRAP.read_text(encoding="utf-8")
    assert re.search(r"^\s+postgresql18\s*$", source, re.MULTILINE)
    assert "postgresql17" not in source


def _psql_major_block() -> str:
    source = BOOTSTRAP.read_text(encoding="utf-8")
    start = source.index("        local client_major server_num server_major\n")
    end = source.index("        # ---- 1-3. The schema, the catalog", start)
    return source[start:end]


@pytest.mark.parametrize(("client", "server", "says"), [
    ("psql (PostgreSQL) 18.6", "180003", "OK psql client 18 is at least the server's major (18)"),
    ("psql (PostgreSQL) 17.6", "180003", "WARN psql 17 < server 18: install postgresql18"),
    ("psql (PostgreSQL) 18.6", "", "WARN could not compare psql ('18') with the server ('')"),
])
def test_bootstrap_compares_the_psql_major_with_the_servers(
    client: str, server: str, says: str, tmp_path: Path
) -> None:
    """Runs the bootstrap's own block with a stand-in psql on PATH, and reads its real output."""
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash is not installed")
    fake = tmp_path / "psql"
    fake.write_text(f'#!/bin/sh\nif [ "$1" = --version ]; then echo "{client}"; '
                    f'else printf "%s" "{server}"; fi\n', encoding="utf-8")
    fake.chmod(0o755)
    program = (
        'log() { echo "OK ${1#✅ }"; }\nwarn() { echo "WARN $1"; }\n'
        "DB_PASSWORD=x DB_HOST=h DB_PORT=5432 DB_USER=u DB_NAME=d\n"
        f"check() {{\n{_psql_major_block()}}}\ncheck\n"
    )
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}
    done = subprocess.run([bash, "-c", program], capture_output=True, text=True, timeout=10,
                          env=env)
    assert done.stdout.strip() == says, done.stdout + done.stderr
