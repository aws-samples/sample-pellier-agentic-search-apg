"""Static tests for Pellier's AgentCore CLI 0.29 project contract."""

from __future__ import annotations

import importlib.util
import json
import pathlib
import os
import re
import shutil
import subprocess
import sys
import types
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "pellier" / "backend"
DEPLOY_DIR = REPO_ROOT / "scripts" / "deploy"
DEPLOY_SCRIPT = DEPLOY_DIR / "deploy_all.sh"
PROVISIONER_PATH = REPO_ROOT / "scripts" / "provision_agentcore_end_to_end.py"
RENDERER_PATH = DEPLOY_DIR / "render_agentcore_project.py"
ENTRYPOINT = BACKEND_DIR / "agentcore_runtime.py"
RUNTIME_SERVICE = BACKEND_DIR / "services" / "agentcore_runtime.py"
RUNTIME_SOLUTION = (
    REPO_ROOT / "solutions" / "lab-3-deploy" / "services" / "agentcore_runtime.py"
)
PYPROJECT = BACKEND_DIR / "pyproject.toml"

if str(DEPLOY_DIR) not in sys.path:
    sys.path.insert(0, str(DEPLOY_DIR))

import gateway_tool_schemas as schemas_module  # noqa: E402
import render_agentcore_project as renderer  # noqa: E402


def _load_provisioner() -> Any:
    spec = importlib.util.spec_from_file_location(
        "pellier_agentcore_provisioner", PROVISIONER_PATH
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _lambda_arns() -> dict[str, str]:
    return {
        surface: f"arn:aws:lambda:us-east-1:123456789012:function:pellier-{surface}"
        for surface in [*renderer.TOOL_SCHEMAS, "operator"]
    }


def _seed_runtime_sources(repo: Path) -> None:
    backend = repo / "pellier" / "backend"
    for relative in (
        Path("pyproject.toml"),
        Path("uv.lock"),
        *renderer.RUNTIME_SOURCE_FILES,
    ):
        source = BACKEND_DIR / relative
        destination = backend / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
    # The checked-in skills and Lab 4's policy sit beside pellier/ at the repository root.
    for relative in (*renderer.RUNTIME_SKILL_FILES, renderer.CREDIT_LIMIT_SOURCE):
        destination = repo / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO_ROOT / relative, destination)


def _render(tmp_path: Path, *, include_policies: bool, runtime_arns=None) -> tuple[Path, dict[str, Any]]:
    repo = tmp_path / "repo"
    _seed_runtime_sources(repo)
    root = renderer.render_project(
        repo=repo,
        account_id="123456789012",
        region="us-east-1",
        cognito_pool="us-east-1_example",
        cognito_client="client-id",
        lambda_arns=_lambda_arns(),
        model_id="global.anthropic.claude-sonnet-5-5",
        workshop_id="p12345678",
        include_policies=include_policies,
        gateway_arn=TEST_GATEWAY_ARN if include_policies else "",
        runtime_arns=runtime_arns,
    )
    config = json.loads((root / "agentcore" / "agentcore.json").read_text())
    return root, config


TEST_GATEWAY_ARN = "arn:aws:bedrock-agentcore:us-east-1:000000000000:gateway/test-gw"


def test_the_codezip_runtime_exports_to_the_group_the_cli_queries(tmp_path):
    identity = renderer.deployment_identity()
    arns = {
        identity.runtime_name: "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/pellier_orchestrator-abc123",
        identity.operator_runtime_name: "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/pellier_operator-abc123",
    }
    _, project = _render(tmp_path, include_policies=False, runtime_arns=arns)
    for runtime in project["runtimes"]:
        env = {item["name"]: item["value"] for item in runtime["envVars"]}
        identifier = arns[runtime["name"]].rsplit("/", 1)[-1]
        group = "/aws/bedrock-agentcore/runtimes/" + identifier + "-DEFAULT"
        assert env["OTEL_EXPORTER_OTLP_TRACES_HEADERS"] == f"x-aws-log-group={group},x-aws-log-stream=spans"
        assert "x-aws-log-stream=runtime-logs" in env["OTEL_EXPORTER_OTLP_LOGS_HEADERS"]
        assert group in env["OTEL_EXPORTER_OTLP_LOGS_HEADERS"]


def test_agentcore_cli_is_pinned_once() -> None:
    assert renderer.AGENTCORE_CLI == "@aws/agentcore@0.29.0"
    source = PROVISIONER_PATH.read_text()
    assert "AGENTCORE_CLI" in source
    assert "@aws/agentcore@latest" not in source


def test_the_pinned_clis_cdk_project_has_a_lockfile() -> None:
    """The vended CDK project names tilde ranges, so each provision resolved its own tree.
    A lockfile resolved from the pinned CLI's scaffold holds the tree the test events
    installed, and a new CLI pin needs a lockfile of its own."""
    version = renderer.AGENTCORE_CLI.rsplit("@", 1)[1]
    lockfile = renderer.AGENTCORE_CDK_LOCKFILE
    assert (lockfile.parent.name, lockfile.name) == (f"agentcore-cdk-{version}", "package-lock.json")
    lock = json.loads(lockfile.read_text(encoding="utf-8"))
    assert lock["lockfileVersion"] == 3
    assert lock["packages"][""]["name"] == "agentcore-cdk-app"
    for path, entry in lock["packages"].items():
        if path and not entry.get("inBundle"):
            assert entry["resolved"].startswith("https://registry.npmjs.org/"), path
            assert entry["integrity"].startswith("sha512-"), path


def test_the_cdk_lockfile_is_audited_where_github_and_ci_can_read_it() -> None:
    """Under its own name, beside the scaffold's package.json, the lockfile is a manifest
    GitHub's dependency graph reads, and CI audits it on every push."""
    lockfile = renderer.AGENTCORE_CDK_LOCKFILE
    manifest = json.loads((lockfile.parent / "package.json").read_text(encoding="utf-8"))
    root = json.loads(lockfile.read_text(encoding="utf-8"))["packages"][""]
    for section in ("dependencies", "devDependencies"):
        assert manifest[section] == root[section], section
    quality = (REPO_ROOT / ".github" / "workflows" / "quality.yml").read_text(encoding="utf-8")
    step = quality.split("working-directory: " + lockfile.parent.relative_to(REPO_ROOT).as_posix())
    assert len(step) == 2, "quality.yml does not audit the CDK lockfile's directory"
    assert "npm audit --json" in step[1] and "npm_audit_gate.py" in step[1].split("- name:")[0]


def test_ci_installs_the_cdk_lockfile_the_way_a_box_does() -> None:
    """A lockfile patched outside the scaffold's ranges, such as a newer aws-cdk-lib, passes
    the audit but fails the box's npm ci. CI scaffolds with the pinned CLI and runs that
    npm ci itself, so the failure lands in CI instead of at an event."""
    quality = (REPO_ROOT / ".github" / "workflows" / "quality.yml").read_text(encoding="utf-8")
    name = "- name: Install the locked AgentCore CDK project as a box does"
    assert name in quality, "quality.yml does not install the CDK lockfile"
    step = quality.split(name, 1)[1].split("- name:", 1)[0]
    lock_dir = renderer.AGENTCORE_CDK_LOCKFILE.parent.relative_to(REPO_ROOT).as_posix()
    assert f"npx -y {renderer.AGENTCORE_CLI} create" in step
    assert "--skip-install" in step
    assert f"diff {lock_dir}/package.json" in step
    assert f"cp {lock_dir}/package-lock.json" in step
    assert "npm ci" in step


def test_scaffold_installs_the_locked_cdk_tree_until_an_install_completes(
    tmp_path: Path, monkeypatch
) -> None:
    """An interrupted `npm ci` leaves a partial node_modules, which the CLI's own sync
    would deploy against; only a finished install writes node_modules/.package-lock.json."""
    provisioner = _load_provisioner()
    commands: list[list[str]] = []

    def run(command: list[str], *, cwd: Path, **_: Any) -> None:
        commands.append(command)
        if "create" in command:
            name = command[command.index("--project-name") + 1]
            output = Path(command[command.index("--output-dir") + 1])
            (output / name / "agentcore" / "cdk").mkdir(parents=True)
            (output / name / "agentcore" / "agentcore.json").write_text("{}")
            (output / name / "agentcore" / "cdk" / "package.json").write_text("{}")
        if command[:2] == ["npm", "ci"]:
            (cwd / "node_modules").mkdir(exist_ok=True)
            (cwd / "node_modules" / ".package-lock.json").write_text("{}")

    monkeypatch.setattr(provisioner, "_run", run)
    root = provisioner._scaffold_cli_project(repo=tmp_path, env={})
    cdk = root / "agentcore" / "cdk"
    create, install = commands
    assert "--skip-install" in create
    assert install[:2] == ["npm", "ci"]
    lock = cdk / "package-lock.json"
    assert lock.read_bytes() == renderer.AGENTCORE_CDK_LOCKFILE.read_bytes()

    commands.clear()
    provisioner._scaffold_cli_project(repo=tmp_path, env={})
    assert commands == []

    shutil.rmtree(cdk / "node_modules")
    (cdk / "node_modules").mkdir()
    provisioner._scaffold_cli_project(repo=tmp_path, env={})
    assert [command[:2] for command in commands] == [["npm", "ci"]]


@pytest.mark.parametrize("command", [("traces", "list"), ("traces", "get"), ("invoke",)])
def test_cli_endpoint_alias_does_not_inherit_or_replace_application_arn(
    tmp_path: Path, monkeypatch, command: tuple[str, ...],
) -> None:
    provisioner = _load_provisioner()
    application_env = {
        "AGENTCORE_RUNTIME_ENDPOINT": (
            "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/test-runtime"
        ),
        "AWS_REGION": "us-east-1",
    }
    observed = {}

    def run(args, *, cwd, env):
        observed.update(args=args, cwd=cwd, env=env)
        return subprocess.CompletedProcess(args, 0, stdout='{"success": true}')

    monkeypatch.setattr(provisioner, "_run", run)
    result = provisioner._agentcore(tmp_path, *command, env=application_env)
    assert result.returncode == 0
    assert observed["env"]["AGENTCORE_RUNTIME_ENDPOINT"] == "DEFAULT"
    assert observed["env"]["AWS_REGION"] == application_env["AWS_REGION"]
    assert observed["args"][-len(command):] == list(command)
    assert observed["cwd"] == tmp_path
    assert application_env["AGENTCORE_RUNTIME_ENDPOINT"].startswith("arn:")


def test_each_cli_command_is_printed_as_typed_without_the_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    provisioner = _load_provisioner()
    monkeypatch.setattr(provisioner, "_run", lambda args, *, cwd, env: subprocess.CompletedProcess(
        args, 0, stdout=""))
    provisioner._agentcore(tmp_path, "invoke", "--runtime", "pellier_orchestrator",
                           "--bearer-token", "header.payload.signature", "--prompt", "hi",
                           env={})
    printed = capsys.readouterr().out
    assert ("+ agentcore invoke --runtime pellier_orchestrator --bearer-token <redacted> "
            "--prompt hi") in printed
    assert "header.payload.signature" not in printed


SYNTH_FAILED = ('Command failed: npx -y @aws/agentcore@0.29.0 deploy --yes --json\nstdout:\n'
                '{"success":false,"error":"CDK synth failed: node dist/bin/cdk.js: '
                'Subprocess exited with error 1"}\nstderr:\n')


def _cli_calls(monkeypatch, provisioner, outcomes: list):
    """Fake the CLI: each call takes the next outcome, an exception message or success."""
    calls: list[list[str]] = []

    def run(args, *, cwd, env):
        calls.append(list(args))
        outcome = outcomes.pop(0)
        if outcome:
            raise RuntimeError(outcome)
        return subprocess.CompletedProcess(args, 0, stdout="{}")

    monkeypatch.setattr(provisioner, "_run", run)
    return calls


def _diagnostic_synths(monkeypatch, provisioner, returncode: int = 1,
                       stderr: str = "Error: the app could not read its project"):
    synths: list[dict] = []

    def run(args, **kwargs):
        synths.append({"args": args, **kwargs})
        return subprocess.CompletedProcess(args, returncode, stdout="", stderr=stderr)

    monkeypatch.setattr(provisioner.subprocess, "run", run)
    return synths


def test_a_deploy_that_failed_in_synthesis_shows_the_apps_error_and_runs_once_more(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """The pinned CLI drops the CDK app's error. A test event's closing reset failed once that
    way and passed when run again (2026-11-08); a synth failure deploys nothing."""
    provisioner = _load_provisioner()
    root = _with_staged_lock(tmp_path / "pellier")
    calls = _cli_calls(monkeypatch, provisioner, [SYNTH_FAILED, None])
    synths = _diagnostic_synths(monkeypatch, provisioner)

    provisioner._agentcore(root, "deploy", "--yes", "--json", env={"PATH": "/usr/bin"})

    assert [call[-3:] for call in calls] == [["deploy", "--yes", "--json"]] * 2
    (synth,) = synths
    assert synth["args"] == ["node", "dist/bin/cdk.js"]
    assert synth["cwd"] == str(root / "agentcore" / "cdk")
    assert synth["env"]["CDK_OUTDIR"] and synth["env"]["UV_CONSTRAINT"]
    printed = capsys.readouterr().out
    assert "    Error: the app could not read its project" in printed
    assert "# again: the synth deployed nothing" in printed
    # A passing retry is otherwise silent: health-gate.sh reports this record.
    header, error = (tmp_path / "synth-retries.log").read_text().splitlines()
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ agentcore deploy --yes --json: The CDK "
                        r"synth failed\. The CDK app's own error \(exit 1\):", header), header
    assert error == "    Error: the app could not read its project"


def test_a_retry_that_cannot_be_recorded_still_deploys(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    provisioner = _load_provisioner()
    root = _with_staged_lock(tmp_path / "pellier")
    _cli_calls(monkeypatch, provisioner, [SYNTH_FAILED, None])
    _diagnostic_synths(monkeypatch, provisioner, returncode=0, stderr="")
    tmp_path.chmod(0o500)
    try:
        provisioner._agentcore(root, "deploy", "--yes", "--json", env={})
    finally:
        tmp_path.chmod(0o700)
    printed = capsys.readouterr().out
    assert "passed when run again here" in printed and "Could not keep this retry" in printed


def test_a_synth_that_fails_twice_stops_the_deploy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    provisioner = _load_provisioner()
    root = _with_staged_lock(tmp_path / "pellier")
    calls = _cli_calls(monkeypatch, provisioner, [SYNTH_FAILED, SYNTH_FAILED])
    _diagnostic_synths(monkeypatch, provisioner)
    with pytest.raises(RuntimeError, match="CDK synth failed"):
        provisioner._agentcore(root, "deploy", "--yes", "--json", env={})
    assert len(calls) == 2


@pytest.mark.parametrize("args", [("deploy", "--yes", "--json"), ("validate",)])
def test_other_failures_are_not_retried(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, args: tuple,
) -> None:
    """A CloudFormation or validation failure may have changed something; only a deploy that
    stopped in synthesis is known to have deployed nothing."""
    provisioner = _load_provisioner()
    root = _with_staged_lock(tmp_path / "pellier")
    failure = SYNTH_FAILED if args[0] != "deploy" else "Command failed: stack UPDATE_FAILED"
    calls = _cli_calls(monkeypatch, provisioner, [failure, None])
    synths = _diagnostic_synths(monkeypatch, provisioner)
    with pytest.raises(RuntimeError):
        provisioner._agentcore(root, *args, env={})
    assert len(calls) == 1 and synths == []


LOCK = BACKEND_DIR / "uv.lock"


def _locked(name: str) -> str:
    import tomllib

    return next(p["version"] for p in tomllib.loads(LOCK.read_text())["package"]
                if p["name"] == name)


def _with_staged_lock(root: Path) -> Path:
    (root / "runtime-src").mkdir(parents=True)
    shutil.copy2(LOCK, root / "runtime-src" / "uv.lock")
    return root


def test_the_runtime_build_installs_the_locked_versions(tmp_path: Path) -> None:
    """The CLI builds the CodeZip with `uv pip install -r pyproject.toml`, which never reads
    uv.lock: on test event 17 the Runtime ran strands-agents 1.62.0 and mcp 2.1.1 against a
    lock of 1.48.0 and 1.30.0. UV_CONSTRAINT pins that install to the lock."""
    env = renderer.runtime_build_environment(_with_staged_lock(tmp_path),
                                             {"AWS_REGION": "us-east-1"})
    constraints = Path(env["UV_CONSTRAINT"])
    pins = constraints.read_text().split()
    for name in ("strands-agents", "mcp", "bedrock-agentcore", "pydantic", "opentelemetry-sdk"):
        assert f"{name}=={_locked(name)}" in pins
    assert not any(pin.startswith("pellier-backend==") for pin in pins)
    assert env["AWS_REGION"] == "us-east-1"
    assert constraints.parent == tmp_path  # beside the project, not packaged in runtime-src


def _run_reset_helper(tmp_path: Path, project: Path, *cli_args: str) -> tuple[
        subprocess.CompletedProcess[str], list[str]]:
    """Run the reset library's `_agentcore` in a clean bash child with a stand-in CLI.

    The stand-in records its arguments and the UV_CONSTRAINT it was started with.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    record = tmp_path / "cli-calls.txt"
    stub = bin_dir / "agentcore"
    stub.write_text(
        '#!/usr/bin/env bash\n'
        f'printf "%s|%s\\n" "$*" "${{UV_CONSTRAINT:-}}" >> "{record}"\n')
    stub.chmod(0o755)
    script = (
        f'REPO="{REPO_ROOT}" PYTHON="{sys.executable}" AGENTCORE_PROJECT="{project}"\n'
        'pass() { :; }; fail() { :; }; warn() { :; }\n'
        f'. "{REPO_ROOT}/scripts/lib/agentcore-reset.sh"\n'
        '_agentcore "$@"\n')
    result = subprocess.run(
        ["bash", "-c", script, "bash", *cli_args], capture_output=True, text=True,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path),
             "PYTHONDONTWRITEBYTECODE": "1"})
    calls = record.read_text().splitlines() if record.exists() else []
    return result, calls


def test_the_reset_deploy_builds_the_runtime_from_the_locked_versions(tmp_path: Path) -> None:
    """The shell deploy the resets run pins the Runtime build like the Python deploys do."""
    project = _with_staged_lock(tmp_path / "project")
    result, calls = _run_reset_helper(tmp_path, project, "deploy", "--yes", "--json")

    assert result.returncode == 0, result.stderr
    args, constraint = calls[0].split("|")
    assert args == "deploy --yes --json"
    assert constraint == str(project / renderer.RUNTIME_CONSTRAINTS_FILE)
    assert f"strands-agents=={_locked('strands-agents')}" in Path(constraint).read_text().split()


def test_the_reset_deploy_stops_before_the_cli_when_the_lock_is_missing(tmp_path: Path) -> None:
    project = tmp_path / "project"
    (project / "runtime-src").mkdir(parents=True)
    result, calls = _run_reset_helper(tmp_path, project, "deploy", "--yes", "--json")

    assert result.returncode != 0
    assert calls == [], "the CLI must not run against an unpinned build"
    assert "cannot pin the Runtime build" in result.stderr


def test_a_reset_validate_needs_no_runtime_lock(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    result, calls = _run_reset_helper(tmp_path, project, "validate", "--json")

    assert result.returncode == 0, result.stderr
    assert calls == ["validate --json|"]


def test_every_cli_deploy_is_pinned_to_the_lock(tmp_path: Path, monkeypatch) -> None:
    provisioner = _load_provisioner()
    seen: list[dict[str, str]] = []

    def run(args, *, cwd, env):
        seen.append(env)
        return subprocess.CompletedProcess(args, 0, stdout="")

    monkeypatch.setattr(provisioner, "_run", run)
    provisioner._agentcore(_with_staged_lock(tmp_path), "deploy", "--yes", "--json", env={})
    assert Path(seen[0]["UV_CONSTRAINT"]).is_file()


def test_a_missing_lock_stops_the_deploy_before_the_cli_runs(tmp_path: Path, monkeypatch) -> None:
    provisioner = _load_provisioner()
    monkeypatch.setattr(provisioner, "_run",
                        lambda *args, **kwargs: pytest.fail("the CLI built an unpinned Runtime"))
    with pytest.raises(RuntimeError, match="uv.lock"):
        provisioner._agentcore(tmp_path, "deploy", "--yes", env={})


def test_a_policy_mode_deploy_is_pinned_to_the_lock(tmp_path: Path, monkeypatch) -> None:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import policy_mode

    seen: dict[str, Any] = {}

    def run(command, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    returncode, _ = policy_mode.deploy(_with_staged_lock(tmp_path))
    assert returncode == 0
    assert Path(seen["env"]["UV_CONSTRAINT"]).is_file()


SUPPLIED_SEARCH = {
    "services/store_tools.py": REPO_ROOT / "solutions" / "lab-1-retrieve" / "retrieval"
    / "store_tools_solution.py",
    "services/search_plan.py": REPO_ROOT / "solutions" / "lab-1-retrieve" / "retrieval"
    / "search_plan_solution.py",
}
YOUR_SEARCH_PLAN = BACKEND_DIR / "services" / "search_plan.py"


def _ship(monkeypatch, failing: list[str], your_plan: Path = YOUR_SEARCH_PLAN):
    provisioner = _load_provisioner()
    swaps: list[Any] = []
    monkeypatch.setattr(provisioner, "_lab1_checks_failing", lambda repo, env: failing)
    monkeypatch.setattr(provisioner, "_your_search_plan", lambda repo: your_plan)
    monkeypatch.setattr(provisioner.boto3, "client", lambda *args, **kwargs: "lambda-client")
    monkeypatch.setattr(provisioner.deploy_lambda, "replace_package_modules",
                        lambda client, name, modules: swaps.append((client, name, modules))
                        or True)
    identity = provisioner.deployment_identity()
    shipped = provisioner._ship_lab1_search(REPO_ROOT, region="us-east-1", identity=identity,
                                            env={})
    ((client, name, modules),) = swaps
    assert client == "lambda-client" and name.endswith("store-tools-server-function")
    return shipped, {k: Path(v).resolve() for k, v in modules.items()}


def test_a_passing_lab_1_puts_the_participants_own_search_plan_on_the_gateway(
        monkeypatch) -> None:
    shipped, modules = _ship(monkeypatch, failing=[])
    assert modules == {"services/store_tools.py": SUPPLIED_SEARCH["services/store_tools.py"],
                       "services/search_plan.py": YOUR_SEARCH_PLAN.resolve()}
    assert shipped == {"runs": "yours", "failing_checks": [], "edited_outside_region": False,
                       "updated": True}


def test_store_tools_always_ships_as_supplied(monkeypatch) -> None:
    """store_tools.py holds all nine tools, the credit tool among them, and Lab 1's change to it
    is applied by command: a participant's copy never reaches the Gateway."""
    for failing in ([], ["1B"]):
        _, modules = _ship(monkeypatch, failing=failing)
        assert modules["services/store_tools.py"] == SUPPLIED_SEARCH["services/store_tools.py"]


def test_a_lab_1_that_does_not_pass_keeps_the_supplied_search(monkeypatch) -> None:
    shipped, modules = _ship(monkeypatch, failing=["1B"])
    assert modules == SUPPLIED_SEARCH
    assert shipped["runs"] == "supplied" and shipped["failing_checks"] == ["1B"]


def test_an_edit_outside_the_marked_region_keeps_the_supplied_search(monkeypatch,
                                                                      tmp_path: Path) -> None:
    """The checks test the search, not the rest of the file: a stray edit outside the region
    the participant builds would pass them and still reach the Gateway."""
    stray = tmp_path / "search_plan.py"
    stray.write_text(YOUR_SEARCH_PLAN.read_text() + "\nSTRAY = True\n")
    shipped, modules = _ship(monkeypatch, failing=[], your_plan=stray)
    assert modules == SUPPLIED_SEARCH
    assert shipped["runs"] == "supplied" and shipped["edited_outside_region"] is True


def test_the_gate_runs_the_guides_two_lab_1_checks(monkeypatch) -> None:
    provisioner = _load_provisioner()
    ran: list[list[str]] = []

    def run(command, **kwargs):
        ran.append(command)
        return subprocess.CompletedProcess(command, 0 if command[-1] == "1A" else 1, "", "")

    monkeypatch.setattr(provisioner.subprocess, "run", run)
    assert provisioner._lab1_checks_failing(REPO_ROOT, {}) == ["1B"]
    assert [command[1:] for command in ran] == [
        [str(REPO_ROOT / "scripts" / "lab1_check.py"), "--task", "1A"],
        [str(REPO_ROOT / "scripts" / "lab1_check.py"), "--task", "1B"]]


@pytest.mark.parametrize(("code_1a", "code_1b", "failing", "handed_on"), [
    (0, 0, [], "passed"),
    (0, 1, ["1B"], "passed"),
    (1, 0, ["1A"], "failed"),
    (1, 1, ["1A", "1B"], "failed"),
])
def test_the_gate_evaluates_task_1a_once_and_hands_its_result_to_1b(
    monkeypatch, code_1a: int, code_1b: int, failing: list[str], handed_on: str,
) -> None:
    """The gate keeps both checks and each verdict. Task 1B's check reads the 1A result the
    gate already has, so the live 1A probe runs once, not again behind 1B's summary."""
    provisioner = _load_provisioner()
    calls: list[tuple[str, dict[str, str]]] = []

    def run(command, **kwargs):
        calls.append((command[-1], kwargs["env"]))
        return subprocess.CompletedProcess(command, code_1a if command[-1] == "1A" else code_1b)

    monkeypatch.setattr(provisioner.subprocess, "run", run)
    assert provisioner._lab1_checks_failing(REPO_ROOT, {"HOME": "x"}) == failing
    assert [task for task, _ in calls] == ["1A", "1B"]
    assert provisioner.LAB_1A_RESULT_ENV not in calls[0][1]
    assert calls[1][1][provisioner.LAB_1A_RESULT_ENV] == handed_on


@pytest.mark.parametrize("failing", [["1A"], ["1B"], ["1A", "1B"]])
def test_either_failing_lab_1_check_ships_the_supplied_search(monkeypatch, failing) -> None:
    shipped, modules = _ship(monkeypatch, failing=failing)
    assert modules == SUPPLIED_SEARCH
    assert shipped["runs"] == "supplied" and shipped["failing_checks"] == failing


def test_renderer_emits_valid_cdk_managed_project_shape(tmp_path: Path) -> None:
    root, project = _render(tmp_path, include_policies=False)

    assert project["managedBy"] == "CDK"
    assert project["name"] == "pellier"
    assert project["version"] == 1
    assert project["credentials"] == []
    assert project["payments"] == []
    assert json.loads((root / "agentcore" / "aws-targets.json").read_text()) == [
        {
            "name": "default",
            "account": "123456789012",
            "region": "us-east-1",
        }
    ]


def _load_deploy_script(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(
        f"{name}_python_version_test", REPO_ROOT / "scripts" / "deploy" / f"{name}.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_runtime_and_both_lambdas_run_the_python_the_lock_is_compiled_for(
    tmp_path: Path,
) -> None:
    """The box runs Python 3.14 and requirements.lock is compiled for it. The managed
    Runtime and both Lambdas run the same version, so a tool cannot behave one way in
    the terminal and another behind the Gateway."""
    lock = (REPO_ROOT / "pellier" / "backend" / "requirements.lock").read_text()
    assert "--python-version 3.14" in lock
    _, project = _render(tmp_path, include_policies=False)
    assert project["runtimes"][0]["runtimeVersion"] == "PYTHON_3_14"
    assert _load_deploy_script("deploy_lambda").LAMBDA_PYTHON == "3.14"
    assert _load_deploy_script("deploy_customer_claim_trigger").LAMBDA_RUNTIME == "python3.14"


def test_runtime_uses_cli_managed_role_and_resource_discovery(tmp_path: Path) -> None:
    root, project = _render(tmp_path, include_policies=False)
    runtime = project["runtimes"][0]

    assert runtime["name"] == renderer.RUNTIME_NAME
    assert runtime["build"] == "CodeZip"
    assert runtime["entrypoint"] == "agentcore_runtime.py"
    assert runtime["runtimeVersion"] == "PYTHON_3_14"
    assert runtime["protocol"] == "HTTP"
    assert runtime["networkMode"] == "PUBLIC"
    assert runtime["tags"]["PellierDeploymentClass"] == "workshop"
    assert (
        runtime["tags"]["PellierRuntimeExposure"]
        == renderer.WORKSHOP_RUNTIME_EXPOSURE
    )
    assert "workshop-only public runtime" in runtime["description"]
    assert runtime["requestHeaderAllowlist"] == ["Authorization"]
    assert runtime["authorizerType"] == "CUSTOM_JWT"
    assert "executionRoleArn" not in runtime
    assert Path(runtime["codeLocation"]) == root / "runtime-src"

    env = {item["name"]: item["value"] for item in runtime["envVars"]}

    # The build fingerprint is a content digest of the staged sources, so it
    # changes whenever the runtime source changes -- which is the point. Assert
    # its shape and that it matches what the renderer digested, then compare the
    # rest of the environment exactly.
    build_fingerprint = env.pop(renderer.FINGERPRINT_ENV_VAR)
    assert len(build_fingerprint) == 64
    assert set(build_fingerprint) <= set("0123456789abcdef")
    assert build_fingerprint == renderer.compute_fingerprint(
        root / "runtime-src", skills_root=root / "runtime-src"
    )

    assert env == {
        "PELLIER_COGNITO_ISSUER": "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_example",
        "PELLIER_COGNITO_CLIENT_ID": "client-id",
        "AGENT_MODEL_ID": "global.anthropic.claude-sonnet-5-5",
        "BEDROCK_OPUS_MODEL": "global.anthropic.claude-sonnet-5-5",
        "BEDROCK_REPORTING_MODEL": "global.anthropic.claude-sonnet-5-5",
        "BEDROCK_SONNET_MODEL": "global.anthropic.claude-sonnet-5-5",
        "UNIFIED_TRACES_DESTINATION_ENABLED": "true",
    }
    assert runtime["instrumentation"] == {"enableOtel": True}
    assert "AGENTCORE_GATEWAY_URL" not in env
    assert "AGENTCORE_MEMORY_ID" not in env


def test_runtime_bundle_contains_only_managed_import_graph(tmp_path: Path) -> None:
    root, _ = _render(tmp_path, include_policies=False)
    runtime_dir = root / "runtime-src"
    actual = {
        path.relative_to(runtime_dir)
        for path in runtime_dir.rglob("*")
        if path.is_file()
    }
    assert actual == {
        Path("pyproject.toml"),
        Path("uv.lock"),
        *renderer.RUNTIME_SOURCE_FILES,
        *renderer.RUNTIME_SKILL_FILES,
    }
    assert Path("config.py") not in actual
    assert Path("services/specialist_models.py") in actual
    # The skills ship inside the bundle's skills package, where the loader
    # looks when there is no repository root beside it.
    assert Path("skills/gifts/SKILL.md") in actual
    assert not any("tests" in path.parts for path in actual)


def test_the_staged_bundle_loads_its_own_skills_into_the_managed_prompt(tmp_path: Path) -> None:
    """From the bundle alone, the managed Support agent carries its skills and output rules."""
    root, _ = _render(tmp_path, include_policies=False)
    runtime_dir = root / "runtime-src"
    env = os.environ.copy()
    env.update({
        "PELLIER_DISABLE_DOTENV": "1",
        "AGENTCORE_GATEWAY_URL": "https://gateway.example.test/mcp",
        "AGENT_MODEL_ID": "test-model",
        "PYTHONPATH": str(runtime_dir),
    })
    env.pop("PELLIER_SKILLS_DIR", None)
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import json; from services.agentcore_gateway import _managed_specialist_spec; "
                "_, prompt, _, skills = _managed_specialist_spec('support'); "
                "print(json.dumps({'names': [s['name'] for s in skills], "
                "'paths': [s['path'] for s in skills], "
                "'in_prompt': 'The Care Card' in prompt, "
                "'rules': 'Set credit_request to true only when' in prompt}))"
            ),
        ],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = json.loads(proc.stdout.strip().splitlines()[-1])
    assert report["names"] == ["care-and-returns", "evidence"]
    assert report["paths"] == ["skills/care-and-returns/SKILL.md", "skills/evidence/SKILL.md"]
    assert report["in_prompt"] is True
    assert report["rules"] is True


def test_runtime_bridges_cli_injected_discovery_names() -> None:
    """The entrypoint resolves the injected names by shape, not by spelling.

    The CLI names the variables after the project's resources, so the default
    ``pellier-gateway`` and a suffixed ``pellier-rc-gateway`` inject different
    names; a hardcoded spelling left a suffixed Runtime without its Gateway.
    """
    from services.runtime_env import bridge_cli_injected_names

    source = ENTRYPOINT.read_text()
    assert "bridge_cli_injected_names(os.environ)" in source
    assert "AGENTCORE_GATEWAY_PELLIER_GATEWAY_URL" not in source

    default = {
        "AGENTCORE_GATEWAY_PELLIER_GATEWAY_URL": "https://d/mcp",
        "MEMORY_PELLIERMEMORY_ID": "mem-d",
    }
    assert bridge_cli_injected_names(default) == {
        "AGENTCORE_GATEWAY_URL": "https://d/mcp", "AGENTCORE_MEMORY_ID": "mem-d",
    }
    suffixed = {
        "AGENTCORE_GATEWAY_PELLIER_RC_GATEWAY_URL": "https://rc/mcp",
        "AGENTCORE_GATEWAY_PELLIER_RC_GATEWAY_AUTH_TYPE": "CUSTOM_JWT",
        "MEMORY_PELLIERRCMEMORY_ID": "mem-rc",
    }
    assert bridge_cli_injected_names(suffixed) == {
        "AGENTCORE_GATEWAY_URL": "https://rc/mcp", "AGENTCORE_MEMORY_ID": "mem-rc",
    }
    explicit = {**suffixed, "AGENTCORE_GATEWAY_URL": "https://x/mcp", "AGENTCORE_MEMORY_ID": "m"}
    assert bridge_cli_injected_names(explicit) == {}
    assert bridge_cli_injected_names({"MCP_GATEWAY_URL": "https://legacy/mcp"}) == {
        "AGENTCORE_GATEWAY_URL": "https://legacy/mcp",
    }
    assert bridge_cli_injected_names({}) == {}


def test_memory_gateway_targets_and_policy_engine_share_one_project(
    tmp_path: Path,
) -> None:
    root, project = _render(tmp_path, include_policies=False)

    memory = project["memories"][0]
    assert memory["name"] == renderer.MEMORY_NAME
    assert [s["type"] for s in memory["strategies"]] == ["USER_PREFERENCE", "SEMANTIC", "SUMMARIZATION", "EPISODIC"]
    assert memory["eventExpiryDuration"] == 30
    assert memory["strategies"][-1]["reflectionNamespaceTemplates"] == ["/pellier/episodes/{actorId}/"]

    gateway = project["agentCoreGateways"][0]
    assert gateway["name"] == renderer.GATEWAY_NAME
    assert gateway["protocolType"] == "MCP"
    assert gateway["policyEngineConfiguration"] == {
        "policyEngineName": renderer.POLICY_ENGINE_NAME,
        "mode": "ENFORCE",
    }
    assert [t["name"] for t in gateway["targets"]] == ["pellier-store-tools", "pellier-operator-tools"]
    assert {target["targetType"] for target in gateway["targets"]} == {
        "lambdaFunctionArn"
    }
    assert {
        target["lambdaFunctionArn"]["lambdaArn"] for target in gateway["targets"]
    } == set(_lambda_arns().values())

    schemas = sorted((root / "tool-schemas").glob("*.json"))
    assert [path.name for path in schemas] == ["operator.json", "store.json"]
    # 8 at the start, not the canonical 9: `get_tickets` is deferred until Lab 3a
    # publishes it. Derived rather than written as a literal, because the literal is
    # what went stale.
    assert sum(len(json.loads(path.read_text())) for path in schemas) == sum(
        len(tools) for tools in schemas_module.workshop_target_tools().values())

    engine = project["policyEngines"][0]
    assert engine["name"] == renderer.POLICY_ENGINE_NAME
    assert engine["policies"] == []


def test_second_phase_attaches_the_baseline_cedar_set(tmp_path: Path) -> None:
    """The rendered project carries the baseline policies, whatever they are.

    This test used to enumerate all eighteen policy names, which duplicated
    ``baseline_policies`` in a second place and is how the set drifted to a shape nobody
    had validated: an eighteen-policy model with username/customer ownership baked into
    the baseline, so a fresh stack shipped the Lab 4 answer. The policy-by-policy
    contract now lives in ``test_fresh_policy_set.py``. What belongs HERE is the
    project-level property: every policy the renderer produces reaches the project's
    single engine, enforced and validated, with no wildcard among them.
    """
    _, project = _render(tmp_path, include_policies=True)
    policies = project["policyEngines"][0]["policies"]
    baseline = renderer.baseline_policies(gateway_arn=TEST_GATEWAY_ARN)
    output = renderer.output_guardrail_policy(TEST_GATEWAY_ARN)
    credit_limit = renderer.credit_limit_policy(
        gateway_arn=TEST_GATEWAY_ARN, source=REPO_ROOT / renderer.CREDIT_LIMIT_SOURCE)
    expected = baseline + [output, credit_limit]

    assert [policy["name"] for policy in policies] == [p["name"] for p in expected]
    assert all(policy["enforcementMode"] == "ACTIVE" for policy in policies)
    lenient = [p["name"] for p in policies[:-2] if p["validationMode"] != "FAIL_ON_ANY_FINDINGS"]
    assert lenient == ["baseline_permit_workshop_tools"]
    assert policies[-2] == output
    assert output["statement"].startswith("suppressOutput")
    assert output["validationMode"] == "IGNORE_ALL_FINDINGS"
    # Lab 4's starter is deployed at provisioning, so the live DENY comes
    # before any edit. It forbids every credit, which semantic validation
    # reports as overly restrictive, so only schema checks run on it.
    assert policies[-1] == credit_limit
    assert credit_limit["name"] == "credit_limit"
    assert credit_limit["validationMode"] == "IGNORE_ALL_FINDINGS"
    assert "unless {\n  false\n};" in credit_limit["statement"]
    assert "${PELLIER_GATEWAY_ARN}" not in credit_limit["statement"]
    statements = "\n".join(policy["statement"] for policy in policies)
    assert renderer.GIVE_STORE_CREDIT_ACTION in statements
    assert renderer.STORE_TARGET == "pellier-store-tools"
    # Tool-specific policies must pin the deployed Gateway by ARN; the service
    # rejects `resource is AgentCore::Gateway` for a constrained action.
    assert f'resource == AgentCore::Gateway::"{TEST_GATEWAY_ARN}"' in statements
    assert "resource is AgentCore::Gateway" not in statements
    # A wildcard permit authorizes any action published later, including one added after
    # this project was reviewed. Default-deny is the whole reason the allow-list is
    # written out action by action.
    assert "permit (principal, action, resource" not in statements
    assert "permit (\n  principal,\n  action,\n" not in statements


def test_the_published_schema_and_the_permits_agree(tmp_path: Path) -> None:
    """`get_tickets` is deferred, so it is neither published nor permitted at the start.

    No permit names a deferred tool, so publishing it later is denied by default until
    its own owner-only permit lands in the same deployment. `give_store_credit` is
    published, and only its staff-scope permit names it.
    """
    _, project = _render(tmp_path, include_policies=True)
    policies = project["policyEngines"][0]["policies"]

    permits = [
        policy["statement"]
        for policy in policies
        if policy["statement"].lstrip().startswith("permit")
    ]
    assert permits, "the baseline emitted no permit at all"
    for statement in permits:
        assert f"{renderer.STORE_TARGET}___get_tickets" not in statement, (
            "a permit reaches get_tickets before Task 3A publishes it"
        )
    credit = [s for s in permits if renderer.GIVE_STORE_CREDIT_ACTION in s]
    assert len(credit) == 1
    assert 'principal.getTag("custom:staff_scope") == "returns"' in credit[0]

    schemas = sorted(Path(tmp_path).rglob("tool-schemas/*.json"))
    published = {
        tool["name"]
        for path in schemas
        for tool in json.loads(path.read_text())
    }
    assert "get_tickets" not in published
    assert "give_store_credit" in published
    assert len(published) == 8 + len(renderer.OPERATOR_SCHEMA["tools"])


def test_deployed_state_reads_mcp_gateway_shape() -> None:
    provisioner = _load_provisioner()
    state = {
        "targets": {
            "default": {
                "resources": {
                    "mcp": {
                        "gateways": {
                            renderer.GATEWAY_NAME: {
                                "gatewayId": "gateway-1",
                                "gatewayArn": "arn:aws:bedrock-agentcore:us-east-1:123:gateway/gateway-1",
                                "gatewayUrl": "https://gateway.example/mcp",
                            }
                        }
                    }
                }
            }
        }
    }

    gateway = provisioner._require_gateway_state(state, renderer.GATEWAY_NAME)
    assert gateway["gatewayId"] == "gateway-1"


def test_deployed_state_rejects_obsolete_flat_gateway_shape() -> None:
    provisioner = _load_provisioner()
    state = {
        "targets": {
            "default": {
                "resources": {
                    "gateways": {renderer.GATEWAY_NAME: {"gatewayId": "wrong"}}
                }
            }
        }
    }

    with pytest.raises(RuntimeError, match=r"mcp\.gateways\.pellier-gateway"):
        provisioner._require_gateway_state(state, renderer.GATEWAY_NAME)


def test_cloudtrail_audit_receipt_is_recent_correlated_and_sanitized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provisioner = _load_provisioner()
    deployment_started_at = datetime(2026, 8, 13, 12, 0, tzinfo=timezone.utc)
    requested: dict[str, Any] = {}

    class _Paginator:
        def paginate(self, **kwargs: Any) -> list[dict[str, list[dict[str, Any]]]]:
            requested.update(kwargs)
            return [
                {
                    "Events": [
                        {
                            "EventSource": "bedrock-agentcore.amazonaws.com",
                            "EventName": "CreateAgentRuntime",
                            "EventTime": deployment_started_at,
                            "CloudTrailEvent": json.dumps(
                                {
                                    "requestParameters": {
                                        "agentRuntimeName": renderer.RUNTIME_NAME
                                    },
                                    "responseElements": {
                                        "agentRuntimeArn": (
                                            "arn:aws:bedrock-agentcore:us-east-1:"
                                            "123456789012:runtime/pellier-runtime"
                                        )
                                    },
                                    "userIdentity": {
                                        "arn": "must-not-appear-in-receipt"
                                    },
                                }
                            ),
                        }
                    ]
                }
            ]

    class _CloudTrail:
        def get_paginator(self, name: str) -> _Paginator:
            assert name == "lookup_events"
            return _Paginator()

    monkeypatch.setattr(
        provisioner.boto3,
        "client",
        lambda service, **_: _CloudTrail() if service == "cloudtrail" else None,
    )

    proof = provisioner._verify_agentcore_control_plane_audit(
        region="us-east-1",
        deployment_started_at=deployment_started_at,
        runtime_arn=(
            "arn:aws:bedrock-agentcore:us-east-1:123456789012:"
            "runtime/pellier-runtime"
        ),
        gateway_arn="arn:aws:bedrock-agentcore:us-east-1:123456789012:gateway/gateway",
        memory_id="memory-123",
        policy_engine_id="policy-123",
    )

    assert requested["LookupAttributes"] == [
        {
            "AttributeKey": "EventSource",
            "AttributeValue": "bedrock-agentcore.amazonaws.com",
        }
    ]
    assert proof == {
        "source": "CloudTrail Event History",
        "event_source": "bedrock-agentcore.amazonaws.com",
        "event_name": "CreateAgentRuntime",
        "event_time": "2026-08-13T12:00:00Z",
        "resource_type": "runtime",
    }
    assert "userIdentity" not in proof
    assert "must-not-appear-in-receipt" not in json.dumps(proof)


def test_transaction_search_setup_is_scoped_and_requires_active_destination(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provisioner = _load_provisioner()

    class _Logs:
        policy_name = ""
        policy_document = ""

        def describe_resource_policies(self, **_: Any) -> dict[str, Any]:
            return {"resourcePolicies": []}

        def put_resource_policy(
            self, *, policyName: str, policyDocument: str
        ) -> None:
            self.policy_name = policyName
            self.policy_document = policyDocument

    class _XRay:
        updated_to = ""
        responses = iter(
            (
                {"Destination": "XRay", "Status": "ACTIVE"},
                {"Destination": "CloudWatchLogs", "Status": "ACTIVE"},
            )
        )

        def get_trace_segment_destination(self) -> dict[str, str]:
            return next(self.responses)

        def get_indexing_rules(self) -> dict[str, Any]:
            return {"IndexingRules": [{"Name": "Default", "Rule": {
                "Probabilistic": {"DesiredSamplingPercentage": 100},
            }}]}

        def update_trace_segment_destination(self, *, Destination: str) -> None:
            self.updated_to = Destination

    logs = _Logs()
    xray = _XRay()

    def _client(service: str, **_: Any) -> Any:
        return {"logs": logs, "xray": xray}[service]

    monkeypatch.setattr(provisioner.boto3, "client", _client)
    monkeypatch.setattr(provisioner.time, "sleep", lambda _: None)

    proof = provisioner._configure_transaction_search(
        region="us-east-1",
        account_id="123456789012",
        partition="aws",
    )

    assert xray.updated_to == "CloudWatchLogs"
    assert proof == {
        "destination": "CloudWatchLogs",
        "status": "ACTIVE",
        "resource_policy": "TransactionSearchXRayAccess",
        "resource_policy_document": logs.policy_document,
        "span_log_group": "aws/spans",
        "indexing_rule": {"name": "Default", "desired_sampling_percentage": 100},
        "cleanup": {
            "destination_changed": True,
            "previous_destination": "XRay",
            "resource_policy_created": True,
            "previous_resource_policy_document": None,
            "previous_indexing_rule": {"name": "Default", "desired_sampling_percentage": 100},
            "indexing_rule_changed": False,
            "indexing_rule_update_started": False,
        },
    }
    assert logs.policy_name == "TransactionSearchXRayAccess"
    policy = json.loads(logs.policy_document)
    statement = policy["Statement"][0]
    assert statement["Principal"] == {"Service": "xray.amazonaws.com"}
    assert statement["Action"] == "logs:PutLogEvents"
    assert statement["Resource"] == [
        "arn:aws:logs:us-east-1:123456789012:log-group:aws/spans:*",
        (
            "arn:aws:logs:us-east-1:123456789012:"
            "log-group:/aws/application-signals/data:*"
        ),
    ]
    assert statement["Condition"] == {
        "StringEquals": {"aws:SourceAccount": "123456789012"},
        "ArnLike": {
            "aws:SourceArn": "arn:aws:xray:us-east-1:123456789012:*"
        },
    }


def test_runtime_log_group_is_customer_encrypted_and_retention_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provisioner = _load_provisioner()
    runtime_arn = (
        "arn:aws:bedrock-agentcore:us-east-1:123456789012:"
        "runtime/pellier_orchestrator-abc123"
    )
    kms_key_arn = (
        "arn:aws:kms:us-east-1:123456789012:"
        "key/12345678-1234-1234-1234-1234567890ab"
    )

    class _Paginator:
        def __init__(self, logs: Any) -> None:
            self.logs = logs

        def paginate(self, **_: Any) -> list[dict[str, list[dict[str, Any]]]]:
            return [{"logGroups": [self.logs.group]}]

    class _Logs:
        class exceptions:
            class ResourceAlreadyExistsException(Exception):
                pass

        def __init__(self) -> None:
            self.group = {
                "logGroupName": provisioner._runtime_log_group_name(runtime_arn),
                "kmsKeyId": "arn:aws:kms:us-east-1:123456789012:key/old",
                "retentionInDays": 7,
            }
            self.associated_kms_key = ""
            self.retention_days = 0

        def create_log_group(self, **_: Any) -> None:
            raise self.exceptions.ResourceAlreadyExistsException()

        def get_paginator(self, name: str) -> _Paginator:
            assert name == "describe_log_groups"
            return _Paginator(self)

        def associate_kms_key(self, *, logGroupName: str, kmsKeyId: str) -> None:
            assert logGroupName == self.group["logGroupName"]
            self.associated_kms_key = kmsKeyId
            self.group["kmsKeyId"] = kmsKeyId

        def put_retention_policy(
            self, *, logGroupName: str, retentionInDays: int
        ) -> None:
            assert logGroupName == self.group["logGroupName"]
            self.retention_days = retentionInDays
            self.group["retentionInDays"] = retentionInDays

    logs = _Logs()
    def initialize_delivery(client: Any, arn: str, **_: Any) -> dict[str, bool]:
        assert client is logs
        assert arn == runtime_arn
        assert logs.group["kmsKeyId"] == kms_key_arn
        assert logs.group["retentionInDays"] == 30
        return {"initialized_after_protection": True}

    monkeypatch.setattr(provisioner, "ensure_runtime_log_delivery", initialize_delivery)
    monkeypatch.setattr(
        provisioner.boto3,
        "client",
        lambda service, **_: logs if service == "logs" else None,
    )

    proof = provisioner._ensure_runtime_log_group(
        region="us-east-1",
        runtime_arn=runtime_arn,
        kms_key_arn=kms_key_arn,
        retention_days=30,
    )

    assert proof.pop("delivery") == {"initialized_after_protection": True}
    assert proof == {
        "name": "/aws/bedrock-agentcore/runtimes/pellier_orchestrator-abc123-DEFAULT",
        "kms_key_arn": kms_key_arn,
        "retention_days": 30,
        "requested": {"kms_key_arn": kms_key_arn, "retention_days": 30},
        "observed": {"kms_key_arn": kms_key_arn, "retention_days": 30},
        "cleanup": {
            "created_by_workshop": False,
            "creation_pending": False,
            "previous_kms_key_arn": (
                "arn:aws:kms:us-east-1:123456789012:key/old"
            ),
            "previous_retention_days": 7,
        },
    }
    assert logs.associated_kms_key == kms_key_arn
    assert logs.retention_days == 30


def test_runtime_log_group_rejects_alias_and_unbounded_retention() -> None:
    provisioner = _load_provisioner()

    with pytest.raises(RuntimeError, match="customer-managed KMS key ARN"):
        provisioner._ensure_runtime_log_group(
            region="us-east-1",
            runtime_arn="arn:aws:bedrock-agentcore:us-east-1:123:runtime/test",
            kms_key_arn="arn:aws:kms:us-east-1:123456789012:alias/pellier",
            retention_days=30,
        )
    with pytest.raises(RuntimeError, match="must be one of"):
        provisioner._runtime_log_retention_days("0")


def test_trace_log_groups_are_created_encrypted_and_retention_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provisioner = _load_provisioner()
    kms_key_arn = (
        "arn:aws:kms:us-east-1:123456789012:"
        "key/12345678-1234-1234-1234-1234567890ab"
    )

    class _Paginator:
        def __init__(self, logs: Any) -> None:
            self.logs = logs

        def paginate(self, **kwargs: Any) -> list[dict[str, Any]]:
            name = kwargs["logGroupNamePrefix"]
            group = self.logs.groups.get(name)
            return [{"logGroups": [group] if group else []}]

    class _Logs:
        class exceptions:
            class ResourceAlreadyExistsException(Exception):
                pass

        def __init__(self) -> None:
            self.groups: dict[str, dict[str, Any]] = {}

        def create_log_group(
            self, *, logGroupName: str, kmsKeyId: str
        ) -> None:
            assert logGroupName != "aws/spans", "AWS reserves this name"
            self.groups[logGroupName] = {
                "logGroupName": logGroupName,
                "kmsKeyId": kmsKeyId,
            }

        def get_paginator(self, name: str) -> _Paginator:
            assert name == "describe_log_groups"
            return _Paginator(self)

        def associate_kms_key(
            self, *, logGroupName: str, kmsKeyId: str
        ) -> None:
            self.groups[logGroupName]["kmsKeyId"] = kmsKeyId

        def put_retention_policy(
            self, *, logGroupName: str, retentionInDays: int
        ) -> None:
            self.groups[logGroupName]["retentionInDays"] = retentionInDays

    logs = _Logs()
    monkeypatch.setattr(provisioner.boto3, "client", lambda *_args, **_kwargs: logs)

    def activate() -> None:
        assert logs.groups["/aws/application-signals/data"]["retentionInDays"] == 30
        logs.groups["aws/spans"] = {"logGroupName": "aws/spans"}

    proof = provisioner._ensure_trace_log_groups(
        region="us-east-1",
        kms_key_arn=kms_key_arn,
        retention_days=30,
        activate_transaction_search=activate,
    )

    assert [group["name"] for group in proof["groups"]] == [
        "aws/spans",
        "/aws/application-signals/data",
    ]
    assert all(group["kms_key_arn"] == kms_key_arn for group in proof["groups"])
    assert all(group["retention_days"] == 30 for group in proof["groups"])
    assert all(
        group["cleanup"]
        == {
            "created_by_workshop": group["name"] != "aws/spans",
            "creation_pending": False,
            "previous_kms_key_arn": None,
            "previous_retention_days": None,
        }
        for group in proof["groups"]
    )
    assert {
        name: (group["kmsKeyId"], group["retentionInDays"])
        for name, group in logs.groups.items()
    } == {
        "aws/spans": (kms_key_arn, 30),
        "/aws/application-signals/data": (kms_key_arn, 30),
    }


def test_log_group_create_race_checkpoints_existing_ownership_before_repair() -> None:
    provisioner = _load_provisioner()
    kms_key_arn = (
        "arn:aws:kms:us-east-1:123456789012:"
        "key/12345678-1234-1234-1234-1234567890ab"
    )
    log_group_name = "/aws/application-signals/data"
    events: list[str] = []
    checkpoints: list[dict[str, Any]] = []

    class _Paginator:
        def __init__(self, logs: Any) -> None:
            self.logs = logs

        def paginate(self, **_: Any) -> list[dict[str, Any]]:
            return [{"logGroups": [self.logs.group] if self.logs.group else []}]

    class _Logs:
        class exceptions:
            class ResourceAlreadyExistsException(Exception):
                pass

        def __init__(self) -> None:
            self.group: dict[str, Any] | None = None

        def get_paginator(self, _: str) -> _Paginator:
            return _Paginator(self)

        def create_log_group(self, **_: Any) -> None:
            events.append("create")
            self.group = {
                "logGroupName": log_group_name,
                "kmsKeyId": "arn:aws:kms:us-east-1:123456789012:key/external",
                "retentionInDays": 7,
            }
            raise self.exceptions.ResourceAlreadyExistsException()

        def associate_kms_key(self, **_: Any) -> None:
            events.append("associate")
            assert self.group is not None
            self.group["kmsKeyId"] = kms_key_arn

        def put_retention_policy(self, **_: Any) -> None:
            events.append("retention")
            assert self.group is not None
            self.group["retentionInDays"] = 30

    def checkpoint(group: dict[str, Any]) -> None:
        checkpoints.append(json.loads(json.dumps(group)))
        if group["cleanup"]["creation_pending"]:
            ownership = "pending"
        elif group["cleanup"]["created_by_workshop"]:
            ownership = "created"
        else:
            ownership = "preexisting"
        events.append(f"checkpoint:{ownership}")

    proof = provisioner._ensure_protected_log_group(
        logs=_Logs(),
        log_group_name=log_group_name,
        kms_key_arn=kms_key_arn,
        retention_days=30,
        on_cleanup_state=checkpoint,
    )

    assert events == [
        "checkpoint:pending",
        "create",
        "checkpoint:preexisting",
        "associate",
        "retention",
    ]
    assert checkpoints[-1]["cleanup"] == {
        "created_by_workshop": False,
        "creation_pending": False,
        "previous_kms_key_arn": (
            "arn:aws:kms:us-east-1:123456789012:key/external"
        ),
        "previous_retention_days": 7,
    }
    assert proof["cleanup"] == checkpoints[-1]["cleanup"]


def test_trace_log_group_failure_keeps_partial_cleanup_receipts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provisioner = _load_provisioner()
    kms_key_arn = (
        "arn:aws:kms:us-east-1:123456789012:"
        "key/12345678-1234-1234-1234-1234567890ab"
    )
    checkpoints: list[dict[str, Any]] = []

    class _Paginator:
        def __init__(self, logs: Any) -> None:
            self.logs = logs

        def paginate(self, **kwargs: Any) -> list[dict[str, Any]]:
            group = self.logs.groups.get(kwargs["logGroupNamePrefix"])
            return [{"logGroups": [group] if group else []}]

    class _Logs:
        class exceptions:
            class ResourceAlreadyExistsException(Exception):
                pass

        def __init__(self) -> None:
            self.groups: dict[str, dict[str, Any]] = {}

        def get_paginator(self, _: str) -> _Paginator:
            return _Paginator(self)

        def create_log_group(
            self,
            *,
            logGroupName: str,
            kmsKeyId: str,
        ) -> None:
            if logGroupName == "/aws/application-signals/data":
                raise RuntimeError("injected create failure")
            self.groups[logGroupName] = {
                "logGroupName": logGroupName,
                "kmsKeyId": kmsKeyId,
            }

        def associate_kms_key(self, **_: Any) -> None:
            raise AssertionError("new groups already use the required key")

        def put_retention_policy(
            self,
            *,
            logGroupName: str,
            retentionInDays: int,
        ) -> None:
            self.groups[logGroupName]["retentionInDays"] = retentionInDays

    logs = _Logs()
    monkeypatch.setattr(provisioner.boto3, "client", lambda *_args, **_kwargs: logs)

    activated = []
    with pytest.raises(RuntimeError, match="injected create failure"):
        provisioner._ensure_trace_log_groups(
            region="us-east-1",
            kms_key_arn=kms_key_arn,
            retention_days=30,
            activate_transaction_search=lambda: activated.append(True),
            on_cleanup_state=lambda group: checkpoints.append(
                json.loads(json.dumps(group))
            ),
        )

    assert not activated, "ordinary destination protection must precede activation"
    assert [group["name"] for group in checkpoints] == ["/aws/application-signals/data"]
    assert checkpoints[0]["cleanup"] == {
        "created_by_workshop": False,
        "creation_pending": True,
        "previous_kms_key_arn": None,
        "previous_retention_days": None,
    }
    assert logs.groups == {}



def test_transaction_search_checkpoints_prior_state_before_policy_mutation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provisioner = _load_provisioner()
    events: list[str] = []
    checkpoints: list[dict[str, Any]] = []

    class _Logs:
        def describe_resource_policies(self, **_: Any) -> dict[str, Any]:
            return {"resourcePolicies": []}

        def put_resource_policy(self, **_: Any) -> None:
            events.append("put-policy")
            raise RuntimeError("injected policy failure")

    class _XRay:
        def get_trace_segment_destination(self) -> dict[str, str]:
            return {"Destination": "XRay", "Status": "ACTIVE"}

        def get_indexing_rules(self) -> dict[str, Any]:
            return {"IndexingRules": [{"Name": "Default", "Rule": {
                "Probabilistic": {"DesiredSamplingPercentage": 100},
            }}]}

    logs = _Logs()
    xray = _XRay()
    monkeypatch.setattr(
        provisioner.boto3,
        "client",
        lambda service, **_: logs if service == "logs" else xray,
    )

    def checkpoint(receipt: dict[str, Any]) -> None:
        events.append("checkpoint")
        checkpoints.append(json.loads(json.dumps(receipt)))

    with pytest.raises(RuntimeError, match="injected policy failure"):
        provisioner._configure_transaction_search(
            region="us-east-1",
            account_id="123456789012",
            partition="aws",
            on_cleanup_state=checkpoint,
        )

    assert events == ["checkpoint", "put-policy"]
    policy_document = checkpoints[0].pop("resource_policy_document")
    assert json.loads(policy_document)["Statement"][0]["Sid"] == (
        "TransactionSearchXRayAccess"
    )
    assert checkpoints == [
        {
            "destination": "CloudWatchLogs",
            "status": "CONFIGURING",
            "resource_policy": "TransactionSearchXRayAccess",
            "span_log_group": "aws/spans",
            "indexing_rule": {"name": "Default", "desired_sampling_percentage": 100},
            "cleanup": {
                "destination_changed": True,
                "previous_destination": "XRay",
                "resource_policy_created": True,
                "previous_resource_policy_document": None,
                "previous_indexing_rule": {"name": "Default", "desired_sampling_percentage": 100},
                "indexing_rule_changed": False,
                "indexing_rule_update_started": False,
            },
        }
    ]


def _unified_trace_records(
    *, trace_id: str, session_id: str, runtime_arn: str
) -> list[dict[str, Any]]:
    def resource() -> dict[str, dict[str, str]]:
        return {"attributes": {"cloud.resource_id": runtime_arn}}

    return [
        {
            "@message": {
                "traceId": trace_id,
                "name": "invoke_agent pellier_orchestrator",
                "startTimeUnixNano": "1000000000",
                "endTimeUnixNano": "1900000000",
                "attributes": {
                    "session.id": session_id,
                    "gen_ai.input.messages": {"stringValue": "find linen"},
                    "gen_ai.output.messages": {"stringValue": "linen dress"},
                },
                "resource": resource(),
            }
        },
        {
            "@message": json.dumps(
                {
                    "traceId": trace_id,
                    "name": "chat",
                    "durationNanos": "320000000",
                    "attributes": {
                        "gen_ai.request.model": "global.anthropic.claude-sonnet-5-5"
                    },
                    "resource": resource(),
                }
            )
        },
        {
            "@message": {
                "traceId": trace_id,
                "name": "execute_tool search_products",
                "durationMs": 45,
                "attributes": {
                    "gen_ai.tool.name": "search_products",
                    "gen_ai.tool.call.arguments": {"query": "linen"},
                    "gen_ai.tool.call.result": {"product_ids": ["P-101"]},
                },
                "resource": resource(),
            }
        },
        {
            "@message": {
                "traceId": "another-trace",
                "name": "execute_tool ignored",
                "attributes": {"gen_ai.tool.name": "ignored"},
                "resource": resource(),
            }
        },
    ]


def test_unified_trace_summary_requires_correlated_agent_model_and_tool_spans() -> None:
    provisioner = _load_provisioner()
    trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
    session_id = "runtime-proof-000000000000000000001"
    runtime_arn = (
        "arn:aws:bedrock-agentcore:us-east-1:123456789012:"
        "runtime/pellier_orchestrator-abc123"
    )

    proof = provisioner._summarize_trace_records(
        _unified_trace_records(
            trace_id=trace_id,
            session_id=session_id,
            runtime_arn=runtime_arn,
        ),
        trace_id=trace_id,
        session_id=session_id,
        runtime_arn=runtime_arn,
    )

    assert proof["span_count"] == 3
    assert proof["runtime_arn"] == runtime_arn
    assert proof["agent_span"] is True
    assert proof["model_span"] is True
    assert proof["tool_span"] is True
    assert proof["agent_input_observed"] is True
    assert proof["agent_output_observed"] is True
    assert proof["tool_input_output_structured"] is True
    assert proof["tool_input_output_sanitized"] is True
    assert proof["attribute_contract"] == {
        "agent_input": "gen_ai.input.messages",
        "agent_output": "gen_ai.output.messages",
        "tool_input": "gen_ai.tool.call.arguments",
        "tool_output": "gen_ai.tool.call.result",
    }
    assert proof["step_latency_ms"] == {"agent": 900, "model": 320, "tool": 45}
    assert proof["model_ids"] == ["global.anthropic.claude-sonnet-5-5"]
    assert proof["tool_names"] == ["search_products"]
    assert proof["provenance"] == "agentcore-unified-telemetry"


def test_unified_trace_summary_rejects_spans_from_another_runtime() -> None:
    provisioner = _load_provisioner()
    trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
    session_id = "runtime-proof-000000000000000000001"
    runtime_arn = (
        "arn:aws:bedrock-agentcore:us-east-1:123456789012:"
        "runtime/pellier_orchestrator-abc123"
    )
    records = _unified_trace_records(
        trace_id=trace_id,
        session_id=session_id,
        runtime_arn=runtime_arn,
    )
    records[2]["@message"]["resource"]["attributes"]["cloud.resource_id"] = (
        "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/other"
    )

    with pytest.raises(RuntimeError, match="another Runtime"):
        provisioner._summarize_trace_records(
            records,
            trace_id=trace_id,
            session_id=session_id,
            runtime_arn=runtime_arn,
        )


def test_unified_trace_summary_rejects_secret_bearing_tool_io() -> None:
    provisioner = _load_provisioner()
    trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
    session_id = "runtime-proof-000000000000000000001"
    runtime_arn = (
        "arn:aws:bedrock-agentcore:us-east-1:123456789012:"
        "runtime/pellier_orchestrator-abc123"
    )
    records = _unified_trace_records(
        trace_id=trace_id,
        session_id=session_id,
        runtime_arn=runtime_arn,
    )
    records[2]["@message"]["attributes"]["gen_ai.tool.call.arguments"] = {
        "authorization": "Bearer token"
    }

    with pytest.raises(RuntimeError, match="secret or credential marker"):
        provisioner._summarize_trace_records(
            records,
            trace_id=trace_id,
            session_id=session_id,
            runtime_arn=runtime_arn,
        )


def test_unified_trace_summary_rejects_unstructured_tool_io() -> None:
    provisioner = _load_provisioner()
    trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
    session_id = "runtime-proof-000000000000000000001"
    runtime_arn = (
        "arn:aws:bedrock-agentcore:us-east-1:123456789012:"
        "runtime/pellier_orchestrator-abc123"
    )
    records = _unified_trace_records(
        trace_id=trace_id,
        session_id=session_id,
        runtime_arn=runtime_arn,
    )
    records[2]["@message"]["attributes"]["gen_ai.tool.call.result"] = (
        "free-form result"
    )

    with pytest.raises(RuntimeError, match="structured JSON"):
        provisioner._summarize_trace_records(
            records,
            trace_id=trace_id,
            session_id=session_id,
            runtime_arn=runtime_arn,
        )


def test_trace_poll_uses_pinned_cli_and_downloads_the_matching_session(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    provisioner = _load_provisioner()
    trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
    session_id = f"runtime-proof-{uuid.uuid4().hex}"
    runtime_arn = (
        "arn:aws:bedrock-agentcore:us-east-1:123456789012:"
        "runtime/pellier_orchestrator-abc123"
    )
    calls: list[tuple[str, ...]] = []
    outputs: list[Path] = []
    legacy_path = Path(f"/tmp/pellier-agentcore-trace-{session_id}.json")
    legacy_path.symlink_to(tmp_path / "unrelated-target.json")
    legacy_path.write_text("unrelated local file", encoding="utf-8")

    def _agentcore(
        _root: Path, *args: str, env: dict[str, str]
    ) -> subprocess.CompletedProcess[str]:
        del env
        calls.append(args)
        if args[:2] == ("traces", "list"):
            return subprocess.CompletedProcess(
                args,
                0,
                stdout=json.dumps(
                    {
                        "success": True,
                        "traces": [
                            {
                                "traceId": trace_id,
                                "sessionId": session_id,
                                "spanCount": 3,
                            }
                        ],
                    }
                ),
                stderr="",
            )
        output = Path(args[args.index("--output") + 1])
        outputs.append(output)
        assert output.parent.stat().st_mode & 0o777 == 0o700
        assert output.parent.stat().st_uid == os.geteuid()
        assert not output.exists()
        output.write_text(
            json.dumps(
                _unified_trace_records(
                    trace_id=trace_id,
                    session_id=session_id,
                    runtime_arn=runtime_arn,
                )
            ),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(
            args, 0, stdout='{"success":true}', stderr=""
        )

    monkeypatch.setattr(provisioner, "_agentcore", _agentcore)
    # The fixture trace carries clear-text content, which is the unredacted
    # contract; a redacting Runtime would keep polling for a trace without it.
    monkeypatch.setenv("OTEL_REDACT_MODEL_CONTENT", "0")

    try:
        proof = provisioner._wait_for_unified_trace(
            root=tmp_path,
            session_id=session_id,
            runtime_arn=runtime_arn,
            env={},
        )
        assert legacy_path.is_symlink()
        assert legacy_path.read_text() == "unrelated local file"
    finally:
        legacy_path.unlink(missing_ok=True)

    assert proof["trace_id"] == trace_id
    assert proof["listed_span_count"] == 3
    assert proof["runtime_log_group"].endswith(
        "/pellier_orchestrator-abc123-DEFAULT"
    )
    assert len(outputs) == 1
    assert not outputs[0].exists()
    assert not outputs[0].parent.exists()
    assert calls == [
        (
            "traces",
            "list",
            "--runtime",
            "pellier_orchestrator",
            "--since",
            "30m",
            "--limit",
            "20",
            "--json",
        ),
        (
            "traces",
            "get",
            trace_id,
            "--runtime",
            "pellier_orchestrator",
            "--since",
            "30m",
            "--output",
            str(outputs[0]),
            "--json",
        ),
    ]


def test_failed_trace_download_removes_its_private_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    provisioner = _load_provisioner()
    session_id = f"runtime-proof-{uuid.uuid4().hex}"
    outputs: list[Path] = []
    clock = iter([0.0, 0.0, 2.0])
    monkeypatch.setattr(provisioner, "TRACE_DELIVERY_TIMEOUT_SECONDS", 1)
    monkeypatch.setattr(provisioner.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(provisioner.time, "sleep", lambda _seconds: None)

    def command(_root: Path, *args: str, **_kwargs):
        if args[:2] == ("traces", "list"):
            return subprocess.CompletedProcess(
                args, 0, stdout=json.dumps({
                    "success": True,
                    "traces": [{"traceId": "trace-id", "sessionId": session_id}],
                }),
            )
        output = Path(args[args.index("--output") + 1])
        assert output.parent.stat().st_mode & 0o777 == 0o700
        output.write_text("partial trace", encoding="utf-8")
        outputs.append(output)
        raise RuntimeError("download failed")

    monkeypatch.setattr(provisioner, "_agentcore", command)
    with pytest.raises(RuntimeError, match="download failed"):
        provisioner._wait_for_unified_trace(
            root=tmp_path, session_id=session_id,
            runtime_arn="arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/test",
            env={},
        )
    assert len(outputs) == 1
    assert not outputs[0].parent.exists()


def test_deploy_sequence_validates_both_cli_phases(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    provisioner = _load_provisioner()
    root = tmp_path / "project"
    calls: list[tuple[str, ...]] = []
    after_first: list[tuple[int, dict]] = []
    render_phases: list[bool] = []
    rendered_runtime_arns = []
    state = {
        "targets": {
            "default": {
                "resources": {
                    "runtimes": {
                        renderer.RUNTIME_NAME: {"runtimeArn": "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/pellier_orchestrator-abc123"},
                        renderer.deployment_identity().operator_runtime_name: {"runtimeArn": "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/pellier_operator-abc123"},
                    },
                    "mcp": {
                        "gateways": {
                            renderer.GATEWAY_NAME: {
                                "gatewayId": "gateway-1",
                                "gatewayArn": "arn:gateway",
                            }
                        }
                    },
                    "policyEngines": {
                        renderer.POLICY_ENGINE_NAME: {
                            "policyEngineId": "engine-1",
                            "policyEngineArn": "arn:engine",
                        }
                    },
                }
            }
        }
    }

    monkeypatch.setattr(
        provisioner, "_scaffold_cli_project", lambda **_: root
    )
    config_path = root / "agentcore" / "agentcore.json"
    deployed_policies: list[list[str]] = []

    def render(**kwargs):
        render_phases.append(kwargs["include_policies"])
        rendered_runtime_arns.append(kwargs.get("runtime_arns"))
        names = ["baseline_permit_workshop_tools", renderer.CREDIT_LIMIT_POLICY]
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(json.dumps({"policyEngines": [{
            "name": "engine",
            "policies": [{"name": n} for n in names] if kwargs["include_policies"] else [],
        }]}))

    def agentcore(_root, *args, **_):
        calls.append(args)
        if args[0] == "deploy":
            config = json.loads(config_path.read_text())
            deployed_policies.append([p["name"] for p in config["policyEngines"][0]["policies"]])

    monkeypatch.setattr(provisioner, "render_project", render)
    monkeypatch.setattr(provisioner, "_agentcore", agentcore)
    monkeypatch.setattr(provisioner, "_read_deployed_state", lambda _root: state)

    returned_root, returned_state = provisioner._deploy_cli_project(
        repo=tmp_path,
        account_id="123456789012",
        region="us-east-1",
        cognito_pool="pool",
        cognito_client="client",
        lambda_arns=_lambda_arns(),
        model_id="model",
        workshop_id="workshop",
        env={},
        after_first_deploy=lambda first: after_first.append((len(calls), first)),
    )

    assert returned_root == root
    assert returned_state is state
    # Work that needs only the first deploy's resources starts before the policy deploys.
    assert after_first == [(2, state)]
    assert render_phases == [False, True]
    assert rendered_runtime_arns[0] is None
    assert rendered_runtime_arns[1] == {
        name: resource["runtimeArn"]
        for name, resource in state["targets"]["default"]["resources"]["runtimes"].items()
    }
    assert calls == [
        ("validate",),
        ("deploy", "--yes", "--json"),
        ("validate",),
        ("deploy", "--yes", "--json"),
        ("validate",),
        ("deploy", "--yes", "--json"),
    ]
    # The baseline lands first; Lab 4's starter forbid follows in a deploy of its own.
    assert deployed_policies == [
        [],
        ["baseline_permit_workshop_tools"],
        ["baseline_permit_workshop_tools", renderer.CREDIT_LIMIT_POLICY],
    ]


def test_pyproject_contains_only_runtime_import_roots() -> None:
    deps = PYPROJECT.read_text()
    for package in (
        "strands-agents",
        "aws-opentelemetry-distro",
        "bedrock-agentcore",
        "mcp",
    ):
        assert package in deps
    for app_only_package in ("pydantic-settings", "psycopg", "pgvector", "fastapi"):
        assert app_only_package not in deps


def test_managed_runtime_imports_without_database_configuration(
    tmp_path: Path,
) -> None:
    root, _ = _render(tmp_path, include_policies=False)
    runtime_dir = root / "runtime-src"
    env = os.environ.copy()
    for key in (
        "DB_HOST",
        "DB_NAME",
        "DB_USER",
        "DB_PASSWORD",
        "DATABASE_URL",
    ):
        env.pop(key, None)
    env.update(
        {
            "PELLIER_DISABLE_DOTENV": "1",
            "AGENTCORE_GATEWAY_URL": "https://gateway.example.test/mcp",
            "AGENT_MODEL_ID": "test-model",
            "PYTHONPATH": str(runtime_dir),
        }
    )
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from services.agentcore_gateway import "
                "_managed_specialist_spec, create_gateway_dispatcher; "
                "from services.conversation_context import "
                "build_conversation_prompt; "
                "assert create_gateway_dispatcher('jwt') is not None; "
                "assert _managed_specialist_spec('stock')[0] == 'stock'; "
                "assert build_conversation_prompt('hello') == 'hello'"
            ),
        ],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_entrypoint_is_fail_closed_byo_app() -> None:
    text = ENTRYPOINT.read_text()
    assert "BedrockAgentCoreApp" in text
    assert "@app.entrypoint" in text
    assert '"error": "authentication_required"' in text
    assert '"error": "managed_gateway_unavailable"' in text
    assert "create_gateway_dispatcher" in text
    assert "from agents.orchestrator import create_orchestrator" not in text
    for field in ('"intent"', '"specialist"', '"gateway_tools"'):
        assert field in text


def test_runtime_smoke_uses_pinned_agentcore_cli() -> None:
    provisioner = PROVISIONER_PATH.read_text()
    assert '"invoke"' in provisioner
    assert '"--runtime"' in provisioner
    assert '"--bearer-token"' in provisioner
    assert '"--session-id"' in provisioner
    assert "urllib.request" not in provisioner


def test_bootstrap_runtime_solution_matches_fail_closed_service() -> None:
    assert RUNTIME_SOLUTION.read_text() == RUNTIME_SERVICE.read_text()


def test_obsolete_flat_templates_and_runtime_provisioner_are_removed() -> None:
    for stale in (
        BACKEND_DIR / ".bedrock_agentcore.yaml",
        BACKEND_DIR / "agentcore.json.template",
        BACKEND_DIR / "aws-targets.json.template",
        BACKEND_DIR / "scripts" / "create_local_memory.py",
        REPO_ROOT / "scripts" / "provision_agentcore_runtime.py",
    ):
        assert not stale.exists()


def _scannable_sources():
    excluded_parts = {
        ".agentcore-project", ".git", ".venv", "__pycache__", "node_modules", "tests", ".local",}
    for path in (*REPO_ROOT.rglob("*.py"), *REPO_ROOT.rglob("*.sh")):
        relative = path.relative_to(REPO_ROOT)
        if excluded_parts.intersection(relative.parts):
            continue
        try:
            yield relative, path.read_text()
        except (UnicodeDecodeError, OSError):
            continue


# Runtime, Memory and their IAM live in a CloudFormation stack owned by the CLI project.
# A direct control-plane update would drift the stack from reality, and the next CLI
# deploy would silently revert it.
FORBIDDEN_CONTROL_PLANE_WRITES = (
    "update_agent_runtime",
    "UpdateAgentRuntime",
    "update-agent-runtime",
    "update_memory(",
    "UpdateMemory",
    "update-memory",
)


def test_cfn_owned_resources_are_never_mutated_directly() -> None:
    """Forbidden everywhere in the repository, with no exception module."""
    for relative, source in _scannable_sources():
        for operation in FORBIDDEN_CONTROL_PLANE_WRITES:
            assert operation not in source, (
                f"{relative} mutates a CloudFormation-owned AgentCore resource with "
                f"{operation}; change Runtime and Memory through the CLI project."
            )


def test_the_cli_project_path_is_still_the_only_creator() -> None:
    """Nothing may create AgentCore resources outside the CLI project."""
    for relative, source in _scannable_sources():
        assert "bedrock-agentcore-control create-" not in source, relative
        assert "bedrock-agentcore-control delete-" not in source, relative


def test_deploy_all_is_only_a_canonical_provisioner_wrapper() -> None:
    source = DEPLOY_SCRIPT.read_text()
    assert "provision_agentcore_end_to_end.py" in source
    assert "deploy_gateway.py" not in source
    assert "deploy_policy.py" not in source
    assert "bedrock-agentcore-control create" not in source


def test_a_deployment_suffix_isolates_every_resource_name() -> None:
    """A release candidate deploys beside a live set without touching it."""
    import subprocess

    script = (
        "import render_agentcore_project as r;"
        "print(r.PROJECT_NAME, r.RUNTIME_NAME, r.MEMORY_NAME, r.GATEWAY_NAME, r.POLICY_ENGINE_NAME)"
    )
    env = {**os.environ, "PELLIER_DEPLOYMENT_SUFFIX": "rc", "PYTHONPATH": str(DEPLOY_DIR)}
    out = subprocess.run(
        [sys.executable, "-c", script], cwd=DEPLOY_DIR, env=env,
        capture_output=True, text=True, check=True,
    ).stdout.split()
    assert out == [
        "pellierrc", "pellier_rc_orchestrator", "PellierRcMemory",
        "pellier-rc-gateway", "pellier_rc_policy_engine",
    ]
    bad = subprocess.run(
        [sys.executable, "-c", script], cwd=DEPLOY_DIR,
        env={**env, "PELLIER_DEPLOYMENT_SUFFIX": "Not-Valid"},
        capture_output=True, text=True,
    )
    assert bad.returncode != 0 and "PELLIER_DEPLOYMENT_SUFFIX" in bad.stderr
    # The default, which every workshop box uses, is unchanged.
    assert renderer.PROJECT_NAME == "pellier"
    assert renderer.GATEWAY_NAME == "pellier-gateway"


def test_lambda_names_follow_the_suffix_while_target_names_do_not() -> None:
    """Target names are inside the Cedar action ids the workshop teaches."""
    import subprocess

    script = (
        "import provision_agentcore_end_to_end as p;"
        "print(sorted(c['server_name'] for c in p.EXPECTED_TARGETS.values()))"
    )
    env = {**os.environ, "PELLIER_DEPLOYMENT_SUFFIX": "rc", "PYTHONPATH": f"{DEPLOY_DIR}:{DEPLOY_DIR.parent}"}
    out = subprocess.run(
        [sys.executable, "-c", script], cwd=DEPLOY_DIR.parent, env=env,
        capture_output=True, text=True, check=True,
    ).stdout
    assert out.strip() == "['pellier-rc-operator-tools-server', 'pellier-rc-store-tools-server']"
    schemas = PROVISIONER_PATH.parent / "deploy" / "gateway_tool_schemas.py"
    assert '"target_name": "pellier-store-tools"' in schemas.read_text()


def test_the_provisioner_attaches_identity_and_tracing_before_any_proof() -> None:
    """Claims must exist before a token is minted; tracing before spans are awaited."""
    source = PROVISIONER_PATH.read_text()
    assert source.index("_deploy_claim_trigger(\n") < source.index("access_token, smoke_username = _cognito_access_token(")
    assert source.index("_enable_gateway_observability(\n") < source.index("_discover_live_gateway_tools(\n")
    assert "logType=\"TRACES\"" in source and "deliveryDestinationType=\"XRAY\"" in source
    assert "claim_trigger_attached" in source and "gateway_tracing_enabled" in source


@pytest.mark.parametrize("kind", ["gateway", "memory"])
def test_service_observability_protects_logs_before_delivery_and_reuses_paginated_delivery(
    monkeypatch: pytest.MonkeyPatch, kind: str,
) -> None:
    provisioner = _load_provisioner()
    resource_id = "gw-1" if kind == "gateway" else "memory-1"
    log_group = "/aws/vendedlogs/bedrock-agentcore/" + (
        resource_id if kind == "gateway" else "memory/APPLICATION_LOGS/" + resource_id
    )
    key = "arn:aws:kms:us-east-1:123456789012:key/12345678-1234-1234-1234-1234567890ab"

    class _Logs:
        def __init__(self) -> None:
            self.calls: list[str] = []
            self.group = {"logGroupName": log_group}
            self.exceptions = types.SimpleNamespace(
                ResourceAlreadyExistsException=type("RAE", (Exception,), {}),
                ConflictException=type("Conflict", (Exception,), {}),
            )

        def create_log_group(self, **kw):
            self.calls.append("create_log_group")
            raise self.exceptions.ResourceAlreadyExistsException()

        def get_paginator(self, operation):
            assert operation == "describe_log_groups"
            return types.SimpleNamespace(paginate=lambda **kw: iter([{"logGroups": [dict(self.group)]}]))

        def associate_kms_key(self, **kw):
            self.group["kmsKeyId"] = kw["kmsKeyId"]

        def put_retention_policy(self, **kw):
            self.group["retentionInDays"] = kw["retentionInDays"]

        def put_delivery_source(self, **kw):
            assert self.group.get("kmsKeyId") == key
            assert self.group.get("retentionInDays") == 30
            self.calls.append(f"source:{kw['logType']}")
            return {"deliverySource": {"name": kw["name"]}}

        def put_delivery_destination(self, **kw):
            self.calls.append(f"destination:{kw['deliveryDestinationType']}")
            return {"deliveryDestination": {"arn": f"arn:dest:{kw['name']}"}}

        def create_delivery(self, **kw):
            self.calls.append("create_delivery")
            raise self.exceptions.ConflictException()

        def describe_deliveries(self, **kw):
            if not kw.get("nextToken"):
                return {"deliveries": [], "nextToken": "page-2"}
            return {"deliveries": [
                {"id": "d-logs", "deliverySourceName": f"{resource_id}-logs-source", "deliveryDestinationArn": f"arn:dest:{resource_id}-logs-destination"},
                {"id": "d-traces", "deliverySourceName": f"{resource_id}-traces-source", "deliveryDestinationArn": f"arn:dest:{resource_id}-traces-destination"},
            ]}

    logs = _Logs()
    monkeypatch.setattr(provisioner.boto3, "client", lambda *a, **k: logs)
    enable = getattr(provisioner, f"_enable_{kind}_observability")
    receipt = enable(
        region="us-east-1", account_id="123456789012",
        kms_key_arn=key, retention_days=30,
        **{f"{kind}_arn": f"arn:aws:bedrock-agentcore:us-east-1:123456789012:{kind}/{resource_id}", f"{kind}_id": resource_id},
    )
    assert receipt["log_group"] == log_group
    assert receipt["logs_delivery_id"] == "d-logs"
    assert receipt["traces_delivery_id"] == "d-traces"
    assert receipt["log_group_protection"]["observed"] == {"kms_key_arn": key, "retention_days": 30}
    assert receipt["log_group_protection"]["cleanup"]["created_by_workshop"] is False
    assert "source:TRACES" in logs.calls and "destination:XRAY" in logs.calls


def _cli_invoke_result(fingerprint: str, text: str = "One linen shirt under 150.") -> Any:
    import subprocess

    body = {"response": text, "rail": "gateway-mcp", "build_fingerprint": fingerprint}
    return subprocess.CompletedProcess(
        args=["npx"], returncode=0, stdout=json.dumps({"success": True, "response": body}), stderr=""
    )


def test_runtime_smoke_waits_for_the_deployed_build_to_answer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A warm container of the previous version answers first; the smoke keeps going."""
    provisioner = _load_provisioner()
    answers = iter(["old" * 8, "old" * 8, "new" * 8])
    calls: list[tuple[str, ...]] = []

    def _fake_agentcore(_root: Path, *args: str, env: dict[str, str]) -> Any:
        calls.append(args)
        return _cli_invoke_result(next(answers))

    monkeypatch.setattr(provisioner, "_agentcore", _fake_agentcore)
    monkeypatch.setattr(provisioner.time, "sleep", lambda _s: None)
    smoke = provisioner._authenticated_runtime_smoke(
        root=tmp_path, access_token="t", username="marco", env={},
        expected_fingerprint="new" * 8, attempts=5, wait_seconds=0,
    )
    assert smoke["build_fingerprint_match"] is True and smoke["attempts"] == 3
    assert smoke["build_fingerprint"] == "new" * 8 and len(calls) == 3
    assert all(args[0] == "invoke" and "--session-id" in args for args in calls)


def test_runtime_smoke_refuses_when_only_the_previous_build_ever_answers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    provisioner = _load_provisioner()
    monkeypatch.setattr(provisioner, "_agentcore", lambda _r, *a, env: _cli_invoke_result("old" * 8))
    monkeypatch.setattr(provisioner.time, "sleep", lambda _s: None)
    with pytest.raises(RuntimeError, match="still serving the previous version"):
        provisioner._authenticated_runtime_smoke(
            root=tmp_path, access_token="t", username="marco", env={},
            expected_fingerprint="new" * 8, attempts=3, wait_seconds=0,
        )


def _cli_reply(response: Any, success: bool = True) -> Any:
    """What the pinned CLI prints for one invoke: its own envelope around the Runtime's reply."""
    import subprocess

    return subprocess.CompletedProcess(
        args=["npx"], returncode=0, stdout=json.dumps({"success": success, "response": response}),
        stderr="",
    )


def _smoke_with_replies(provisioner: Any, monkeypatch: pytest.MonkeyPatch, root: Path,
                        replies: list[Any]) -> tuple[Any, list[tuple[str, ...]]]:
    """Run the smoke against a CLI that returns ``replies`` in order; return it and the calls."""
    answers = iter(replies)
    calls: list[tuple[str, ...]] = []

    def _fake_agentcore(_root: Path, *args: str, env: dict[str, str]) -> Any:
        calls.append(args)
        return next(answers)

    monkeypatch.setattr(provisioner, "_agentcore", _fake_agentcore)
    monkeypatch.setattr(provisioner.time, "sleep", lambda _s: None)
    run = lambda: provisioner._authenticated_runtime_smoke(  # noqa: E731 - one call site per test
        root=root, access_token="t", username="marco", env={},
        expected_fingerprint="new" * 8, attempts=3, wait_seconds=0,
    )
    return run, calls


@pytest.mark.parametrize("answer", [None, False, [], {}, "  "])
def test_runtime_smoke_requires_a_text_answer(monkeypatch, tmp_path, answer) -> None:
    provisioner = _load_provisioner()
    run, _ = _smoke_with_replies(provisioner, monkeypatch, tmp_path, [
        _cli_reply({"build_fingerprint": "new" * 8, "rail": "gateway-mcp", "response": answer})
    ])
    with pytest.raises(RuntimeError, match="response"):
        run()


def test_runtime_smoke_asks_again_after_an_empty_reply(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A test event, 25 Nov 2026: the Runtime finished the turn, the CLI reported success with an
    empty reply, and the smoke failed the whole stack. The next ask answers; the smoke must
    take it, and leave a line where the health gate reports it."""
    provisioner = _load_provisioner()
    root = tmp_path / "pellier"
    root.mkdir()
    run, calls = _smoke_with_replies(
        provisioner, monkeypatch, root, [_cli_reply(""), _cli_invoke_result("new" * 8)]
    )
    smoke = run()
    assert smoke["build_fingerprint_match"] is True and len(calls) == 2
    sessions = [args[args.index("--session-id") + 1] for args in calls]
    assert len(set(sessions)) == 2, "each ask needs its own Runtime session"
    record = (tmp_path / provisioner.RUNTIME_REPLY_RETRIES).read_text("utf-8")
    assert "empty" in record and record.count("\n") == 1


def test_runtime_smoke_asks_again_after_a_reply_that_is_not_json(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    provisioner = _load_provisioner()
    root = tmp_path / "pellier"
    root.mkdir()
    run, calls = _smoke_with_replies(
        provisioner, monkeypatch, root,
        [_cli_reply("upstream request timeout"), _cli_invoke_result("new" * 8)],
    )
    assert run()["build_fingerprint_match"] is True and len(calls) == 2


def test_runtime_smoke_names_an_empty_reply_that_never_recovers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Every ask empty: fail with what happened, never as a stale-build message."""
    provisioner = _load_provisioner()
    root = tmp_path / "pellier"
    root.mkdir()
    tries = provisioner.UNREADABLE_REPLY_TRIES
    run, calls = _smoke_with_replies(provisioner, monkeypatch, root, [_cli_reply("")] * tries)
    with pytest.raises(RuntimeError, match="empty") as failure:
        run()
    assert "previous version" not in str(failure.value)
    assert len(calls) == tries


@pytest.mark.parametrize("participant", [False, True])
def test_a_retry_that_cannot_be_recorded_still_answers_and_is_quiet_for_a_participant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    participant: bool,
) -> None:
    provisioner = _load_provisioner()
    root = tmp_path / "pellier"
    root.mkdir()
    (tmp_path / provisioner.RUNTIME_REPLY_RETRIES).mkdir()  # the record cannot be written
    monkeypatch.setitem(provisioner._PARTICIPANT_VIEW, "on", participant)
    run, calls = _smoke_with_replies(
        provisioner, monkeypatch, root, [_cli_reply(""), _cli_invoke_result("new" * 8)]
    )
    assert run()["build_fingerprint_match"] is True and len(calls) == 2
    printed = capsys.readouterr().out
    assert ("Could not keep this retry" in printed) is not participant
    assert ("asking again" in printed) is not participant


def test_runtime_smoke_does_not_ask_again_when_the_cli_reports_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Only a successful invoke with an unreadable reply is asked again."""
    provisioner = _load_provisioner()
    root = tmp_path / "pellier"
    root.mkdir()
    run, calls = _smoke_with_replies(
        provisioner, monkeypatch, root, [_cli_reply("", success=False), _cli_invoke_result("new" * 8)]
    )
    with pytest.raises(RuntimeError, match="did not report success"):
        run()
    assert len(calls) == 1


def test_rendered_build_fingerprint_is_read_from_the_project(tmp_path: Path) -> None:
    provisioner = _load_provisioner()
    assert provisioner._rendered_build_fingerprint(tmp_path) == ""
    config = tmp_path / "agentcore"
    config.mkdir()
    (config / "agentcore.json").write_text(json.dumps({
        "runtimes": [{"name": "r", "environmentVariables": [
            {"name": "OTHER", "value": "x"},
            {"name": provisioner.FINGERPRINT_ENV_VAR, "value": " abc123 "},
        ]}],
    }))
    assert provisioner._rendered_build_fingerprint(tmp_path) == "abc123"


def _strip_content_attributes(records: list) -> list:
    """What a redacting Runtime exports: the same spans without any content attribute."""
    provisioner = _load_provisioner()
    for record in records:
        message = record["@message"]
        encoded = isinstance(message, str)
        span = json.loads(message) if encoded else message
        attrs = span.get("attributes", {})
        for key in provisioner._CONTENT_ATTRIBUTE_KEYS:
            attrs.pop(key, None)
        record["@message"] = json.dumps(span) if encoded else span
    return records


def test_unified_trace_summary_accepts_a_redacted_trace() -> None:
    """With redaction on, Strands emits no content attributes; the structure still proves the turn."""
    provisioner = _load_provisioner()
    trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
    session_id = "runtime-proof-000000000000000000001"
    runtime_arn = "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/pellier_orchestrator-abc123"
    records = _strip_content_attributes(
        _unified_trace_records(trace_id=trace_id, session_id=session_id, runtime_arn=runtime_arn)
    )
    proof = provisioner._summarize_trace_records(
        records, trace_id=trace_id, session_id=session_id, runtime_arn=runtime_arn,
        content_redacted=True,
    )
    assert proof["content_redacted"] is True
    assert proof["agent_span"] and proof["model_span"] and proof["tool_span"]
    assert proof["agent_input_observed"] is False and proof["tool_input_output_observed"] is False
    assert proof["tool_input_output_sanitized"] is True
    assert proof["step_latency_observed"] is True


def test_the_readiness_gate_asks_for_content_only_when_the_runtime_keeps_it() -> None:
    """A deployment that redacts model content must not fail for redacting it.

    The gate used to require `unified_trace_agent_input`, `agent_output` and
    `tool_io_structured` unconditionally. With redaction on by default those are
    False, False and None on a completely healthy stack, and a real provision run
    failed on 2026-09-10 for exactly that reason.
    """
    source = (
        pathlib.Path(__file__).resolve().parents[3]
        / "scripts"
        / "provision_agentcore_end_to_end.py"
    ).read_text(encoding="utf-8")
    start = source.index("required_checks = (")
    gate = source[start:source.index("missing = [", start)]

    # Structure is always required; it is what a redacted trace still proves.
    for always in (
        "unified_trace_agent_span",
        "unified_trace_model_span",
        "unified_trace_tool_span",
        "unified_trace_step_latency",
        "unified_trace_tool_io_sanitized",
    ):
        assert always in gate

    redacted, kept = gate.split("else:", 1)
    # The content checks live only on the not-redacted side.
    for content_check in (
        "unified_trace_agent_input",
        "unified_trace_agent_output",
        "unified_trace_tool_io_structured",
    ):
        assert content_check in kept
        assert content_check not in redacted
    assert "unified_trace_content_redacted" in redacted


def test_unified_trace_summary_rejects_clear_text_content_when_redaction_is_on() -> None:
    provisioner = _load_provisioner()
    trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
    session_id = "runtime-proof-000000000000000000001"
    runtime_arn = "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/pellier_orchestrator-abc123"
    records = _unified_trace_records(trace_id=trace_id, session_id=session_id, runtime_arn=runtime_arn)
    with pytest.raises(RuntimeError, match="clear text"):
        provisioner._summarize_trace_records(
            records, trace_id=trace_id, session_id=session_id, runtime_arn=runtime_arn,
            content_redacted=True,
        )


def test_runtime_redaction_flag_mirrors_the_entrypoint(monkeypatch: pytest.MonkeyPatch) -> None:
    provisioner = _load_provisioner()
    monkeypatch.delenv("OTEL_REDACT_MODEL_CONTENT", raising=False)
    assert provisioner._runtime_redacts_content() is True
    for raw in ("0", "false", "No", "off"):
        monkeypatch.setenv("OTEL_REDACT_MODEL_CONTENT", raw)
        assert provisioner._runtime_redacts_content() is False
    monkeypatch.setenv("OTEL_REDACT_MODEL_CONTENT", "1")
    assert provisioner._runtime_redacts_content() is True


def test_the_publication_view_renders_without_aws() -> None:
    """The handoff's AWS-free gate must run; a required ARN it cannot have is a placeholder."""
    import subprocess

    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "describe_workshop_publication.py")],
        capture_output=True, text=True, env={**os.environ, "PELLIER_DISABLE_DOTENV": "1"},
    )
    assert proc.returncode == 0, proc.stderr[-800:]
    assert "baseline_permit_workshop_tools" in proc.stdout


def _participant_state(identity: Any) -> dict[str, Any]:
    return {
        "targets": {
            "default": {
                "resources": {
                    "runtimes": {
                        identity.runtime_name: {"runtimeArn": "arn:runtime"},
                        identity.operator_runtime_name: {"runtimeArn": "arn:operator-runtime"},
                    },
                    "mcp": {
                        "gateways": {
                            identity.gateway_name: {
                                "gatewayId": "gateway-1",
                                "gatewayArn": "arn:gateway",
                                "gatewayUrl": "https://gateway.example/mcp",
                            }
                        }
                    },
                    "policyEngines": {
                        identity.policy_engine_name: {
                            "policyEngineId": "engine-1",
                            "policyEngineArn": "arn:engine",
                        }
                    },
                }
            }
        }
    }


@pytest.mark.parametrize("new_policy", [False, True])
def test_participant_update_orders_new_actions_before_policies_without_dropping_enforcement(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    new_policy: bool,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A fresh action cannot validate until the preceding deploy publishes it."""
    provisioner = _load_provisioner()
    identity = provisioner.deployment_identity()
    root = tmp_path / "project"
    (root / "agentcore").mkdir(parents=True)
    (root / "agentcore" / "agentcore.json").write_text("{}")

    render_calls: list[dict[str, Any]] = []
    cli_calls: list[tuple[str, ...]] = []
    deployed_configs: list[dict[str, Any]] = []
    existing = {"name": "existing_forbid", "statement": "keep this policy unchanged"}
    policies = [existing] + ([{"name": "new_owner_permit"}] if new_policy else [])
    desired = {
        "policyEngines": [{"name": identity.policy_engine_name, "policies": policies}],
        "agentCoreGateways": [{"policyEngineConfiguration": {"mode": "ENFORCE"}}],
    }

    def render(**kwargs):
        render_calls.append(kwargs)
        (root / "agentcore/agentcore.json").write_text(json.dumps(desired))

    def cli(_root, *args, **_kwargs):
        cli_calls.append(args)
        if args[0] == "deploy":
            config = json.loads((root / "agentcore/agentcore.json").read_text())
            staged_policies = config["policyEngines"][0]["policies"]
            assert existing in staged_policies
            assert config["agentCoreGateways"] == desired["agentCoreGateways"]
            if new_policy and not deployed_configs:
                assert staged_policies == [existing], "new policy would validate before action publication"
            deployed_configs.append(config)

    monkeypatch.setattr(provisioner, "project_root", lambda *_a, **_k: root)
    monkeypatch.setattr(provisioner, "render_project", render)
    monkeypatch.setattr(provisioner, "_active_policy_names", lambda **_k: {"existing_forbid"})
    monkeypatch.setattr(provisioner, "_agentcore", cli)
    monkeypatch.setattr(
        provisioner, "_read_deployed_state", lambda _root: _participant_state(identity)
    )

    returned_root, state = provisioner._redeploy_participant_edits(
        repo=tmp_path,
        account_id="123456789012",
        region="us-east-1",
        cognito_pool="pool",
        cognito_client="client",
        lambda_arns=_lambda_arns(),
        model_id="model",
        opus_model_id="opus",
        sonnet_model_id="sonnet",
        workshop_id="dat416",
        env={},
        identity=identity,
    )

    assert returned_root == root
    assert state == _participant_state(identity)
    assert len(render_calls) == 1
    assert render_calls[0]["include_policies"] is True
    assert render_calls[0]["gateway_arn"] == "arn:gateway"
    assert cli_calls == [("validate",), ("deploy", "--yes", "--json")] * (2 if new_policy else 1)
    assert (provisioner.TWO_DEPLOYS in capsys.readouterr().out) is new_policy
    assert deployed_configs[-1] == desired
    assert json.loads((root / "agentcore/agentcore.json").read_text()) == desired



def test_a_participant_deploy_numbers_its_steps_once_the_plan_is_known(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Off a terminal each deploy prints a start and an end line, counted against the plan."""
    provisioner = _load_provisioner()
    identity = provisioner.deployment_identity()
    root = tmp_path / "project"
    (root / "agentcore").mkdir(parents=True)
    desired = {"policyEngines": [{"name": identity.policy_engine_name, "policies": [
        {"name": "existing_forbid"}, {"name": "new_owner_permit"}]}]}
    monkeypatch.setattr(provisioner, "project_root", lambda *_a, **_k: root)
    monkeypatch.setattr(provisioner, "render_project", lambda **_k: (
        root / "agentcore/agentcore.json").write_text(json.dumps(desired)))
    monkeypatch.setattr(provisioner, "_active_policy_names", lambda **_k: {"existing_forbid"})
    monkeypatch.setattr(provisioner, "_agentcore", lambda *_a, **_k: None)
    monkeypatch.setattr(
        provisioner, "_read_deployed_state", lambda _root: _participant_state(identity)
    )
    (root / "agentcore" / "agentcore.json").write_text("{}")
    progress = provisioner.Progress("Deploying your changes to AgentCore")
    progress.begin("Checking your files", typical=10, done="Checked your files")

    provisioner._redeploy_participant_edits(
        repo=tmp_path, account_id="123456789012", region="us-east-1",
        cognito_pool="pool", cognito_client="client", lambda_arns=_lambda_arns(),
        model_id="model", opus_model_id="opus", sonnet_model_id="sonnet",
        workshop_id="dat416", env={}, identity=identity, progress=progress, steps_after=2,
    )

    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "Deploying your changes to AgentCore"
    assert lines[1] == "  - 1  Checking your files (usually about 0:10)"
    assert lines[2].endswith("1/5  Checked your files")
    assert lines.index(provisioner.TWO_DEPLOYS) == 3, "the plan is explained after the check"
    assert "  - 2/5  Publishing Gateway schemas (usually about 1:30)" in lines
    assert lines[-1].endswith("3/5  Published policies for the new Gateway actions")
    assert lines.index("Publishing policies for the newly registered Gateway actions") < len(
        lines) - 2


def test_participant_update_refuses_to_remove_an_active_policy(monkeypatch, tmp_path) -> None:
    provisioner = _load_provisioner()
    identity = provisioner.deployment_identity()
    root = tmp_path / "project"
    (root / "agentcore").mkdir(parents=True)
    config = {"policyEngines": [{"name": identity.policy_engine_name, "policies": []}]}
    (root / "agentcore/agentcore.json").write_text(json.dumps(config))
    monkeypatch.setattr(provisioner, "project_root", lambda *_a, **_k: root)
    monkeypatch.setattr(provisioner, "render_project", lambda **_k: None)
    monkeypatch.setattr(provisioner, "_read_deployed_state", lambda _r: _participant_state(identity))
    monkeypatch.setattr(provisioner, "_active_policy_names", lambda **_k: {"a_policy_added_by_hand"})
    monkeypatch.setattr(provisioner, "_agentcore", lambda *_a, **_k: pytest.fail("must not deploy"))
    with pytest.raises(RuntimeError, match="would remove active policies: a_policy_added_by_hand"):
        provisioner._redeploy_participant_edits(
            repo=tmp_path, account_id="123456789012", region="us-east-1",
            cognito_pool="pool", cognito_client="client", lambda_arns=_lambda_arns(),
            model_id="model", opus_model_id="opus", sonnet_model_id="sonnet",
            workshop_id="dat416", env={}, identity=identity,
        )


def _starter_reset_project(identity: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """The last participant deploy (Lab 3 published), and the starter render."""
    def project(tools: list[str], policies: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "policyEngines": [{"name": identity.policy_engine_name, "policies": policies}],
            "agentCoreGateways": [{"targets": [{"tools": tools}],
                                   "policyEngineConfiguration": {"mode": "ENFORCE"}}],
        }
    baseline = {"name": "baseline_permit_workshop_tools"}
    orders = {"name": "get_orders_owner_only"}
    tickets = {"name": "get_tickets_owner_only"}
    staff = {"name": "give_store_credit_staff_scope"}
    deployed = project(["get_orders", "get_tickets"],
                       [baseline, orders, tickets, staff,
                        {"name": "credit_limit", "statement": "the participant's rule"}])
    starter = project(["get_orders"],
                      [baseline, orders, staff,
                       {"name": "credit_limit", "statement": "the starter rule"}])
    return deployed, starter


def _run_starter_reset(provisioner, monkeypatch, tmp_path, *, active: set[str]):
    identity = provisioner.deployment_identity()
    root = tmp_path / "project"
    (root / "agentcore").mkdir(parents=True)
    deployed, starter = _starter_reset_project(identity)
    (root / "agentcore/agentcore.json").write_text(json.dumps(deployed))
    deploys: list[dict[str, Any]] = []

    def cli(_root, *args, **_kwargs):
        if args[0] == "deploy":
            deploys.append(json.loads((root / "agentcore/agentcore.json").read_text()))

    monkeypatch.setattr(provisioner, "project_root", lambda *_a, **_k: root)
    monkeypatch.setattr(provisioner, "render_project", lambda **_k: (
        root / "agentcore/agentcore.json").write_text(json.dumps(starter)))
    monkeypatch.setattr(provisioner, "_active_policy_names", lambda **_k: active)
    monkeypatch.setattr(provisioner, "_agentcore", cli)
    monkeypatch.setattr(
        provisioner, "_read_deployed_state", lambda _r: _participant_state(identity)
    )
    provisioner._redeploy_participant_edits(
        repo=tmp_path, account_id="123456789012", region="us-east-1",
        cognito_pool="pool", cognito_client="client", lambda_arns=_lambda_arns(),
        model_id="model", opus_model_id="opus", sonnet_model_id="sonnet",
        workshop_id="dat416", env={}, identity=identity, reset_to_starters=True,
    )
    return root, deployed, starter, deploys


def test_reset_to_starters_retires_a_permit_before_withdrawing_its_schema(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """The reset puts Lab 3 back: the owner-only permit goes first, then the schema it names.

    The pinned CLI validates policies against published actions, so the permit is
    retired while get_tickets is still published; the final deploy is the starter render.
    """
    provisioner = _load_provisioner()
    identity = provisioner.deployment_identity()
    deployed, _ = _starter_reset_project(identity)
    active = {p["name"] for p in deployed["policyEngines"][0]["policies"]}

    root, deployed, starter, deploys = _run_starter_reset(
        provisioner, monkeypatch, tmp_path, active=active)

    assert len(deploys) == 2
    retiring, final = deploys
    assert retiring["agentCoreGateways"] == deployed["agentCoreGateways"]
    assert [p["name"] for p in retiring["policyEngines"][0]["policies"]] == [
        "baseline_permit_workshop_tools", "get_orders_owner_only",
        "give_store_credit_staff_scope", "credit_limit",
    ]
    assert final == starter
    assert json.loads((root / "agentcore/agentcore.json").read_text()) == starter


def test_reset_to_starters_still_refuses_a_policy_added_by_hand(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """Only policies this project's renderer owns can be retired, even by the reset."""
    provisioner = _load_provisioner()
    with pytest.raises(RuntimeError, match="would remove active policies: a_policy_added_by_hand"):
        _run_starter_reset(provisioner, monkeypatch, tmp_path,
                           active={"get_tickets_owner_only", "a_policy_added_by_hand"})


@pytest.mark.parametrize("failing_step", ["validate", "deploy"])
def test_reset_to_starters_can_be_retried_after_the_retiring_step_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failing_step: str,
) -> None:
    """A failed validate or deploy keeps the last declaration, so the retry retires the permit."""
    provisioner = _load_provisioner()
    identity = provisioner.deployment_identity()
    root = tmp_path / "project"
    (root / "agentcore").mkdir(parents=True)
    deployed, starter = _starter_reset_project(identity)
    config = root / "agentcore/agentcore.json"
    config.write_text(json.dumps(deployed))
    active = {p["name"] for p in deployed["policyEngines"][0]["policies"]}
    deploys: list[dict[str, Any]] = []
    failures = [failing_step]

    def cli(_root, *args, **_kwargs):
        if failures and args[0] == failures[0]:
            failures.pop()
            raise RuntimeError(f"{args[0]} failed")
        if args[0] == "deploy":
            deploys.append(json.loads(config.read_text()))

    monkeypatch.setattr(provisioner, "project_root", lambda *_a, **_k: root)
    monkeypatch.setattr(provisioner, "render_project", lambda **_k: config.write_text(
        json.dumps(starter)))
    monkeypatch.setattr(provisioner, "_active_policy_names", lambda **_k: set(active))
    monkeypatch.setattr(provisioner, "_agentcore", cli)
    monkeypatch.setattr(
        provisioner, "_read_deployed_state", lambda _r: _participant_state(identity))

    def reset() -> None:
        provisioner._redeploy_participant_edits(
            repo=tmp_path, account_id="123456789012", region="us-east-1",
            cognito_pool="pool", cognito_client="client", lambda_arns=_lambda_arns(),
            model_id="model", opus_model_id="opus", sonnet_model_id="sonnet",
            workshop_id="dat416", env={}, identity=identity, reset_to_starters=True,
        )

    with pytest.raises(RuntimeError, match=f"{failing_step} failed"):
        reset()
    assert json.loads(config.read_text()) == deployed, "the last declaration must survive"

    reset()

    retiring, final = deploys
    assert retiring["agentCoreGateways"] == deployed["agentCoreGateways"]
    assert "get_tickets_owner_only" not in [
        p["name"] for p in retiring["policyEngines"][0]["policies"]]
    assert final == starter
    assert json.loads(config.read_text()) == starter


def test_a_kill_while_keeping_the_deployed_record_leaves_the_previous_one_whole(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """The kept record may be the only copy that still declares a policy to retire. A kill
    while it is rewritten must not truncate it, or every later run fails to read it."""
    provisioner = _load_provisioner()
    kept = tmp_path / provisioner.LAST_DEPLOYED
    kept.write_text(json.dumps({"policyEngines": [{"name": "engine", "policies": []}]}))
    before = kept.read_text()

    class Killed(Exception):
        """Stands in for a kill between writing the new record and putting it in place."""

    def killed(*_args: Any) -> None:
        raise Killed

    monkeypatch.setattr(provisioner.os, "replace", killed)
    with pytest.raises(Killed):
        provisioner._keep_last_deployed(tmp_path, {"policyEngines": [{"name": "other"}]})
    assert kept.read_text() == before


def test_a_full_provision_that_fails_leaves_no_older_deployed_record(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """A killed reset can leave its record of the last deployed project. A full provision
    redeploys the whole project, so that record stops describing it the moment the provision
    starts; were it kept through a failed provision, a later reset would redeploy the older
    project's Gateway and Runtime while retiring a policy."""
    provisioner = _load_provisioner()
    root = tmp_path / "project"
    (root / "agentcore").mkdir(parents=True)
    kept = root / provisioner.LAST_DEPLOYED
    kept.write_text(json.dumps({"policyEngines": [{"name": "engine", "policies": []}]}))

    monkeypatch.setattr(provisioner, "_scaffold_cli_project", lambda **_: root)
    monkeypatch.setattr(provisioner, "render_project", lambda **_k: (
        root / "agentcore/agentcore.json").write_text(json.dumps({"policyEngines": []})))

    def agentcore(_root, *args, **_kwargs):
        if args[0] == "deploy":
            raise RuntimeError("deploy failed")

    monkeypatch.setattr(provisioner, "_agentcore", agentcore)
    with pytest.raises(RuntimeError, match="deploy failed"):
        provisioner._deploy_cli_project(
            repo=tmp_path, account_id="123456789012", region="us-east-1",
            cognito_pool="pool", cognito_client="client", lambda_arns=_lambda_arns(),
            model_id="model", workshop_id="workshop", env={},
        )
    assert not kept.exists()


@pytest.mark.parametrize("killed_during", ["validate", "deploy"])
def test_reset_to_starters_can_be_retried_after_the_process_is_killed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, killed_during: str,
) -> None:
    """A kill (Ctrl-C through the progress wrapper, a closed terminal) runs no Python cleanup,
    so the disk keeps whatever the run last wrote. The retry still finds the permit declared,
    retires it, and leaves no record of the interrupted run behind."""
    provisioner = _load_provisioner()
    identity = provisioner.deployment_identity()
    root = tmp_path / "project"
    (root / "agentcore").mkdir(parents=True)
    deployed, starter = _starter_reset_project(identity)
    config = root / "agentcore/agentcore.json"
    config.write_text(json.dumps(deployed))
    active = {p["name"] for p in deployed["policyEngines"][0]["policies"]}
    deploys: list[dict[str, Any]] = []
    left_on_disk: list[str] = []

    class Killed(Exception):
        """Stands in for SIGKILL: the test puts back the disk the kill would have left."""

    def cli(_root, *args, **_kwargs):
        if not left_on_disk and args[0] == killed_during:
            left_on_disk.append(config.read_text())
            raise Killed
        if args[0] == "deploy":
            deploys.append(json.loads(config.read_text()))

    monkeypatch.setattr(provisioner, "project_root", lambda *_a, **_k: root)
    monkeypatch.setattr(provisioner, "render_project", lambda **_k: config.write_text(
        json.dumps(starter)))
    monkeypatch.setattr(provisioner, "_active_policy_names", lambda **_k: set(active))
    monkeypatch.setattr(provisioner, "_agentcore", cli)
    monkeypatch.setattr(
        provisioner, "_read_deployed_state", lambda _r: _participant_state(identity))

    def reset() -> None:
        provisioner._redeploy_participant_edits(
            repo=tmp_path, account_id="123456789012", region="us-east-1",
            cognito_pool="pool", cognito_client="client", lambda_arns=_lambda_arns(),
            model_id="model", opus_model_id="opus", sonnet_model_id="sonnet",
            workshop_id="dat416", env={}, identity=identity, reset_to_starters=True,
        )

    with pytest.raises(Killed):
        reset()
    config.write_text(left_on_disk[0])
    assert "get_tickets_owner_only" not in left_on_disk[0], "the kill left the permit undeclared"

    reset()

    retiring, final = deploys
    assert retiring["agentCoreGateways"] == deployed["agentCoreGateways"]
    assert "get_tickets_owner_only" not in [
        p["name"] for p in retiring["policyEngines"][0]["policies"]]
    assert final == starter
    assert sorted(path.name for path in root.iterdir()) == ["agentcore"]


def test_a_reset_after_a_deploy_that_landed_despite_a_kill_trusts_the_landed_project(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """Ctrl-C during Lab 3's deploy stops the CLI, not CloudFormation: the deploy can land and
    leave the record of the declaration before it. That record lacks the policy Lab 3
    published, so a reset that trusted it would refuse that policy as never declared, on every
    retry. The project file declares every active policy, so the reset uses it."""
    provisioner = _load_provisioner()
    identity = provisioner.deployment_identity()
    root = tmp_path / "project"
    (root / "agentcore").mkdir(parents=True)
    deployed, starter = _starter_reset_project(identity)
    config = root / "agentcore/agentcore.json"
    config.write_text(json.dumps(deployed))
    (root / provisioner.LAST_DEPLOYED).write_text(json.dumps(starter))
    active = {p["name"] for p in deployed["policyEngines"][0]["policies"]}
    deploys: list[dict[str, Any]] = []

    def cli(_root, *args, **_kwargs):
        if args[0] == "deploy":
            deploys.append(json.loads(config.read_text()))

    monkeypatch.setattr(provisioner, "project_root", lambda *_a, **_k: root)
    monkeypatch.setattr(provisioner, "render_project", lambda **_k: config.write_text(
        json.dumps(starter)))
    monkeypatch.setattr(provisioner, "_active_policy_names", lambda **_k: set(active))
    monkeypatch.setattr(provisioner, "_agentcore", cli)
    monkeypatch.setattr(
        provisioner, "_read_deployed_state", lambda _r: _participant_state(identity))

    provisioner._redeploy_participant_edits(
        repo=tmp_path, account_id="123456789012", region="us-east-1",
        cognito_pool="pool", cognito_client="client", lambda_arns=_lambda_arns(),
        model_id="model", opus_model_id="opus", sonnet_model_id="sonnet",
        workshop_id="dat416", env={}, identity=identity, reset_to_starters=True,
    )

    retiring, final = deploys
    assert retiring["agentCoreGateways"] == deployed["agentCoreGateways"]
    assert "get_tickets_owner_only" not in [
        p["name"] for p in retiring["policyEngines"][0]["policies"]]
    assert final == starter
    assert not (root / provisioner.LAST_DEPLOYED).exists()


def test_participant_update_refuses_an_unprovisioned_environment(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A participant edit cannot create the environment it is editing."""
    provisioner = _load_provisioner()
    identity = provisioner.deployment_identity()
    monkeypatch.setattr(
        provisioner, "project_root", lambda *_a, **_k: tmp_path / "absent"
    )

    with pytest.raises(RuntimeError) as exc_info:
        provisioner._redeploy_participant_edits(
            repo=tmp_path,
            account_id="123456789012",
            region="us-east-1",
            cognito_pool="pool",
            cognito_client="client",
            lambda_arns=_lambda_arns(),
            model_id="model",
            opus_model_id="opus",
            sonnet_model_id="sonnet",
            workshop_id="dat416",
            env={},
            identity=identity,
        )

    message = str(exc_info.value)
    assert "No deployed AgentCore project" in message
    assert "facilitator" in message


def test_full_provisioning_overlaps_its_waits_but_protects_spans_first() -> None:
    """Transaction Search and the memory proof run beside the deploys, and nothing that
    can emit a span (Gateway or Memory tracing, the Runtime smoke) starts before the
    trace log groups are protected."""
    source = PROVISIONER_PATH.read_text(encoding="utf-8")
    body = source[source.index("\ndef main() -> int:"):]
    started = body.index("background.submit(\n            _ensure_trace_log_groups,")
    joined = body.index("trace_log_groups = trace_future.result()")
    assert started < body.index("lambda_arns = _deploy_lambdas(") < body.index("_deploy_cli_project(") < joined
    for emits_spans in ("_enable_gateway_observability(", "_enable_memory_observability(",
                        "_authenticated_runtime_smoke("):
        assert joined < body.index(emits_spans), emits_spans
    assert "after_first_deploy=start_memory_proof" in body
    assert body.index("memory_seed = memory_future.result()") > joined
    assert "background.shutdown(wait=True)" in body


def test_participant_update_skips_the_preparation_stages_it_cannot_change() -> None:
    """The two 900-second waits must not sit on a participant's critical path."""
    source = PROVISIONER_PATH.read_text(encoding="utf-8")
    start = source.index("def _participant_update(")
    body = source[start : source.index("\n\ndef main() -> int:", start)]

    for skipped in (
        "_deploy_lambdas(",
        "_configure_transaction_search(",
        "_wait_for_unified_trace(",
        "_verify_agentcore_control_plane_audit(",
        "_ensure_trace_log_groups(",
        "_ensure_runtime_log_group(",
        "_deploy_claim_trigger(",
        "_enable_gateway_observability(",
        "_enable_memory_observability(",
        "_seed_memory(",
    ):
        assert skipped not in body, skipped

    # What it must still prove: the deploy landed, the published catalog is
    # live, Cedar survived, and the running revision serves the edited package.
    for required in (
        "_redeploy_participant_edits(",
        "_verify_gateway_control_plane(",
        "_discover_live_gateway_tools(",
        "_authenticated_runtime_smoke(",
        "runtime_build_fingerprint_match",
        '"policyEngines", identity.policy_engine_name',
    ):
        assert required in body, required


def test_participant_mode_never_overwrites_the_full_managed_receipt() -> None:
    """lab3-start.sh and health-gate.sh validate the full receipt during Lab 3."""
    source = PROVISIONER_PATH.read_text(encoding="utf-8")
    start = source.index("output_path = Path(")
    selection = source[start : source.index("\n\n", start)]

    assert '"/tmp/pellier-agentcore-managed.json"' in selection
    assert '"/tmp/pellier-agentcore-participant.json"' in selection
    assert 'args.mode == "full"' in selection


def _lab4_check() -> Any:
    scripts = str(REPO_ROOT / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    return importlib.import_module("lab4_policy")


LAB4_SOLUTION = REPO_ROOT / "solutions/lab-4-govern/policies/credit_limit.cedar"
LAB4_STARTER = REPO_ROOT / "workshop" / "starters" / "credit_limit.cedar"


def _lab4_repo(tmp_path: Path, rule: str) -> Path:
    """A scratch checkout holding ``rule`` as Lab 4's policy beside the real starter."""
    starter = LAB4_STARTER
    (tmp_path / "policies").mkdir()
    (tmp_path / "workshop" / "starters").mkdir(parents=True)
    (tmp_path / "workshop" / "starters" / "credit_limit.cedar").write_text(
        starter.read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "policies" / "credit_limit.cedar").write_text(rule, encoding="utf-8")
    return tmp_path


def test_a_deploy_refuses_a_lab_4_rule_the_cedar_check_contradicts(tmp_path, capsys) -> None:
    """The policy deploys under IGNORE_ALL_FINDINGS, so the local Cedar check is its gate."""
    provisioner = _load_provisioner()
    lab4 = _lab4_check()
    solution = LAB4_SOLUTION.read_text(encoding="utf-8")
    widened = _lab4_repo(tmp_path, lab4.widen_action(solution))
    with pytest.raises(RuntimeError, match="fails the Cedar check, so it was not deployed"):
        provisioner._lab4_rule_gate(widened)
    assert re.search(r"Task 4A\s+\u2502 FAILED", capsys.readouterr().err)


@pytest.mark.parametrize("which, state", [("starter", "NOT YET PASSED"), ("solution", "PASSED")])
def test_a_deploy_allows_the_starter_and_a_correct_rule(tmp_path, which, state) -> None:
    provisioner = _load_provisioner()
    source = {"starter": LAB4_STARTER, "solution": LAB4_SOLUTION}
    repo = _lab4_repo(tmp_path, source[which].read_text(encoding="utf-8"))
    assert provisioner._lab4_rule_gate(repo) == state


def _cedar_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: Any) -> Any:
        raise ImportError("cedarpy is not installed")

    monkeypatch.setattr(_lab4_check(), "local_check", broken)


def test_a_deploy_warns_and_deploys_the_starter_when_the_cedar_check_cannot_run(
    tmp_path, monkeypatch, capsys
) -> None:
    """Bootstrap and Lab 3 deploy the untouched starter; a missing checker must not stop them."""
    provisioner = _load_provisioner()
    _cedar_unavailable(monkeypatch)
    repo = _lab4_repo(tmp_path, LAB4_STARTER.read_text(encoding="utf-8"))
    assert provisioner._lab4_rule_gate(repo) == "COULD NOT CHECK"
    assert "was not checked before this deploy: ImportError" in capsys.readouterr().err


def test_a_deploy_refuses_an_edited_rule_the_cedar_check_cannot_run_on(
    tmp_path, monkeypatch
) -> None:
    """Under IGNORE_ALL_FINDINGS nothing else would assess the edit before the Gateway."""
    provisioner = _load_provisioner()
    _cedar_unavailable(monkeypatch)
    repo = _lab4_repo(tmp_path, LAB4_SOLUTION.read_text(encoding="utf-8"))
    with pytest.raises(RuntimeError, match="does not match the original rule, and the Cedar check could"):
        provisioner._lab4_rule_gate(repo)


def test_a_deploy_refuses_an_edited_rule_the_check_could_not_decide(tmp_path, monkeypatch) -> None:
    provisioner = _load_provisioner()
    lab4 = _lab4_check()
    undecided = types.SimpleNamespace(
        finding=types.SimpleNamespace(state="COULD NOT CHECK", observed="unsound"))
    monkeypatch.setattr(lab4, "local_check", lambda *_args: undecided)
    repo = _lab4_repo(tmp_path, LAB4_SOLUTION.read_text(encoding="utf-8"))
    with pytest.raises(RuntimeError, match=r"could not run \(unsound\)"):
        provisioner._lab4_rule_gate(repo)


def test_delivery_names_fit_the_logs_limit_for_a_suffixed_deployment() -> None:
    """A dev-account deploy with suffix ``fourlab`` failed PutDeliverySource at 64 characters."""
    provisioner = _load_provisioner()
    kinds = ("logs-source", "traces-source", "logs-destination", "traces-destination")
    short = "pellier-pellier-gateway-gwgjwkwczj"
    assert [provisioner._delivery_name(short, kind) for kind in kinds] == [
        f"{short}-{kind}" for kind in kinds
    ]
    for resource_id in (
        "pellierfourlab-pellier-fourlab-gateway-ru1p9ac0r0",
        "pellierabcdefghijkl-pellier-abcdefghijkl-gateway-ru1p9ac0r0",
        "pellierfourlab_PellierFourlabMemory-uuQGPhBbs2",
    ):
        names = [provisioner._delivery_name(resource_id, kind) for kind in kinds]
        assert all(len(name) <= 60 for name in names), names
        assert all(name.endswith(kind) for name, kind in zip(names, kinds))
        assert all(resource_id.rsplit("-", 1)[1] in name for name in names)
        assert len(set(names)) == len(kinds)
