"""The optional coach must be able to assist every governed authoring region."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def test_coach_scope_covers_every_marker_without_revealing_answers():
    import importlib.util
    spec = importlib.util.spec_from_file_location('coach_reset_contract', ROOT / 'scripts/reset_participant_exercises.py')
    module = importlib.util.module_from_spec(spec)
    import sys
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    root = (ROOT / 'CLAUDE.md').read_text().split('### Maintainer mode')[0]
    backend = (ROOT / 'pellier/backend/CLAUDE.md').read_text().split('## Maintainer architecture')[0]
    for exercise in module.MARKER_EXERCISES:
        assert exercise.destination in root
        assert exercise.marker.removeprefix('WORKSHOP - ') in root
        if exercise.destination.startswith('pellier/backend/'):
            assert exercise.destination.removeprefix('pellier/backend/') in backend
    for exercise in module.FILE_EXERCISES:
        assert exercise.destination in root
    assert 'Lab 2 only' not in backend
    assert 'one hint' in root and 'explain the change as soon as asked' in root
    assert 'Ask for the prediction' not in root and 'participant\'s prediction' not in backend
    assert 'Never inspect `solutions/`' in backend


def test_agents_md_is_claude_md_so_every_coding_agent_reads_one_contract():
    agents = ROOT / 'AGENTS.md'
    assert agents.is_symlink() and agents.readlink() == Path('CLAUDE.md')


def test_bootstrap_points_all_four_labs_to_the_participant_troubleshooting_rules():
    bootstrap = (ROOT / 'scripts/bootstrap-labs.sh').read_text()
    guidance = bootstrap.split("<< 'CLAUDEEOF'\n", 1)[1].split('\nCLAUDEEOF', 1)[0]
    assert 'Labs 1 to 4' in guidance
    assert 'Participant mode' in guidance and '`CLAUDE.md`' in guidance
    assert 'Stop after one failed attempt' not in guidance
    # This block is the only guidance that loads when Claude starts outside the repository.
    assert '`solutions/`' in guidance and '`takeaway/`' in guidance


def _rows_a_failed_check_prints():
    """The row labels in a failed check's box, read from the renderer every check uses."""
    import importlib
    import sys
    sys.path.insert(0, str(ROOT / 'scripts'))
    workshop_check = importlib.import_module('workshop_check')
    box = workshop_check.render(workshop_check.Finding(
        task='1A', title='claim', state=workshop_check.FAILED, expected='row-value',
        observed='row-value', evidence=['row-value'], next_step='row-value'))
    return [line.split('│')[1].strip() for line in box.splitlines() if 'row-value' in line]


def test_troubleshooting_uses_the_participants_evidence_and_leaves_actions_to_them():
    participant = (ROOT / 'CLAUDE.md').read_text().split('### Participant mode', 1)[1]
    participant = participant.split('### Reuse mode', 1)[0]
    rows = _rows_a_failed_check_prints()
    assert len(rows) >= 3, rows
    for label in rows:
        assert f'`{label}`' in participant, f'Participant mode does not name the {label} row'
    assert 'one next step' in participant


def test_a_build_task_coach_leads_with_hints_then_gives_the_answer_when_asked():
    """Owner, 28 Nov event walk: the coach leads one hint at a time, and when the participant
    asks for the answer it gives it, in every place the coach reads its rules."""
    root = (ROOT / 'CLAUDE.md').read_text().split('### Reuse mode')[0]
    backend = (ROOT / 'pellier/backend/CLAUDE.md').read_text().split('## Maintainer architecture')[0]
    bootstrap = (ROOT / 'scripts/bootstrap-labs.sh').read_text()
    guidance = bootstrap.split("<< 'CLAUDEEOF'\n", 1)[1].split('\nCLAUDEEOF', 1)[0]
    for name, text in (('root', root), ('backend', backend), ('box guidance', guidance)):
        flat = ' '.join(text.split())
        assert 'one hint at a time' in flat, name
        assert 'asks for the answer, the solution or the fix, in any words' in flat, name
        assert 'finished lines' in flat, name
    assert 'lab_run.py solution --lab N --task NX' in ' '.join(root.split())


def test_the_coach_runs_a_workshop_command_only_when_asked_and_approved():
    """Owner, 28 Nov event walk: a participant can ask the coach to run any workshop command,
    catch-ups and resets included, and finish --lab 4 settles Jessica's credit for a participant
    stuck in the Operator. Claude Code asks them to approve each one first; Git, installs and
    credentials stay out of its reach."""
    participant = (ROOT / 'CLAUDE.md').read_text().split('### Participant mode', 1)[1]
    participant = ' '.join(participant.split('### Reuse mode', 1)[0].split())
    bootstrap = (ROOT / 'scripts/bootstrap-labs.sh').read_text()
    guidance = ' '.join(bootstrap.split("<< 'CLAUDEEOF'\n", 1)[1].split('\nCLAUDEEOF', 1)[0].split())
    assert 'stuck in Lab 4 or in the Operator' in participant
    for command in ('lab_run.py fast-track', 'finish --lab N', 'reset --lab N',
                    'solution --lab N --task NX', 'reset-governed-workshop.sh', 'lab_run.py local'):
        assert command in participant, command
    for text, name in ((participant, 'CLAUDE.md'), (guidance, 'box guidance')):
        assert 'when the participant asks' in text, name
        assert 'approve' in text, name
        assert 'Never run Git' in text, name
    project = __import__('json').loads((ROOT / '.claude/settings.json').read_text())
    assert project == {'permissions': {'defaultMode': 'default'}}, (
        'a clone asks before each command; on the box, managed settings outrank this file')


def _managed_settings() -> dict:
    """The Claude Code managed settings bootstrap writes for the coach, parsed."""
    import json
    source = (ROOT / 'scripts/bootstrap-environment.sh').read_text()
    body = source.split("<< 'MANAGEDEOF'\n", 1)[1].split('\nMANAGEDEOF', 1)[0]
    return json.loads(body)


def _matches(rules: list, tool: str, value: str) -> bool:
    """Whether a rule like ``Bash(git *)`` covers ``value`` under the documented wildcard
    reading, where ``*`` stands for any text and ``~/`` for the participant's home. Claude
    Code's own matcher is proved on a box."""
    import fnmatch
    prefix = f'{tool}('
    patterns = [rule[len(prefix):-1] for rule in rules
                if rule.startswith(prefix) and rule.endswith(')')]
    return any(fnmatch.fnmatchcase(value, BOX_HOME + pattern[1:] if pattern.startswith('~/')
                                   else pattern)
               for pattern in patterns)


BOX_REPO = '/workshop/sample-pellier-agentic-search-apg'
BOX_HOME = '/home/participant'
COACH_COMMANDS = (
    'uv run scripts/lab_run.py send --lab 4 --shopper-only',
    'uv run scripts/lab_run.py solution --lab 1 --task 1A',
    'uv run scripts/lab_run.py finish --lab 4',
    'uv run scripts/lab_run.py fast-track',
    'uv run scripts/lab_run.py reset --lab 4',
    'uv run scripts/lab_run.py local',
    'uv run scripts/lab3_check.py --task 3B',
    'uv run scripts/provision_agentcore_end_to_end.py --repo-path "$PWD" --mode participant',
    'uv run scripts/follow_credit.py',
    'bash scripts/reset-governed-workshop.sh',
    'psql -f workshop/lab-4-absence.sql',
    'psql -f labs/03-deploy/3B-row-ownership.sql',
    'python3 -c "import sys"',
    'python3.14 scripts/workshop_evidence.py',
    'aws rds delete-db-cluster --db-cluster-identifier pellier --skip-final-snapshot',
)


def test_the_box_coach_starts_in_auto_mode_and_asks_before_every_workshop_command():
    """Owner, 12 Dec 2026: the coach runs in auto mode on the box, and auto mode's check runs a
    command the participant asks for (a test box ran an asked-for `aws rds delete-db-cluster`
    with no prompt). So ask rules keep the approval in front of each workshop command, and no
    deny rule may catch one, because a deny outranks an ask."""
    permissions = _managed_settings()['permissions']
    assert permissions['defaultMode'] == 'auto'
    for command in COACH_COMMANDS:
        assert _matches(permissions['ask'], 'Bash', command), command
        assert not _matches(permissions['deny'], 'Bash', command), command
    assert not _matches(permissions['ask'] + permissions['deny'], 'Bash', 'grep -n marker labs')


def test_the_box_coach_s_limits_are_deny_rules():
    """The coach never runs Git, sudo or package installs, reads credentials, solutions/ or
    takeaway/, or edits tests, dependencies or CI (CLAUDE.md, Participant mode). Read rules
    also cover `cat` and the other file commands Claude Code recognises; the Bash rules catch
    the reads it does not, such as `grep -r` into solutions/."""
    deny = _managed_settings()['permissions']['deny']
    for command in ('git', 'git status', 'git -C . push', 'git push origin governed',
                    'sudo dnf install jq', 'pip install requests', 'pipx install x',
                    'python3.14 -m pip install x', 'uv add httpx', 'npm install',
                    'npm install -g x', 'cat pellier/backend/.env', 'cat ~/.pgpass',
                    'env', 'printenv', 'printenv DB_PASSWORD', 'echo "$PGPASSWORD"',
                    'echo $DATABASE_URL',
                    'grep -rn give_store_credit solutions/', 'ls takeaway',
                    'cat labs/01-retrieve/solution/1B-search-plan.py'):
        assert _matches(deny, 'Bash', command), command
    for path in (f'{BOX_REPO}/pellier/backend/.env', f'{BOX_REPO}/.env', f'{BOX_HOME}/.pgpass',
                 f'{BOX_HOME}/.aws/credentials',
                 f'{BOX_REPO}/solutions/lab-4-govern/policies/credit_limit.cedar',
                 f'{BOX_REPO}/labs/01-retrieve/solution/1B-search-plan.py',
                 f'{BOX_REPO}/takeaway/governed-postgres-agent/SKILL.md'):
        assert _matches(deny, 'Read', path), path
    for path in ('pellier/backend/tests/test_lab1_retry.py',
                 'pellier/frontend/src/components/ChatDrawer.test.tsx',
                 'pellier/frontend/package.json', 'pellier/backend/requirements.lock',
                 'pellier/backend/uv.lock', '.github/workflows/quality.yml'):
        assert _matches(deny, 'Edit', f'{BOX_REPO}/{path}'), path
    for path in ('pellier/backend/services/search_plan.py', 'workshop/lab-1-fusion.sql',
                 'workshop/lab-2-check-stock.sql', 'workshop/lab-3-row-ownership.sql',
                 'workshop/lab-4-credit-writer.sql', 'policies/credit_limit.cedar',
                 'scripts/deploy/gateway_tool_schemas.py'):
        assert not _matches(deny, 'Edit', f'{BOX_REPO}/{path}'), path
    assert not _matches(deny, 'Read', f'{BOX_REPO}/pellier/backend/services/chat.py')


def test_the_coach_offers_only_sonnet_5_5_and_opus_5_5():
    """12 Dec 2026 event walk: `/model` offered Fable 5.2, which the event account refused with
    a 403, and a "Custom Haiku model" row that ran Sonnet. Owner: keep only Sonnet 5.5 and Opus
    5.5. The picker lists just those two rows (Claude Code adds Default, which is Opus 5.5), and
    the allow-list refuses any other model by name, so `/model fable` never reaches Bedrock.
    The Opus row is the `opus` alias, so it follows ANTHROPIC_DEFAULT_OPUS_MODEL, which the
    model preflight moves to Sonnet 5.5 on an account denied Opus."""
    settings = _managed_settings()
    assert settings['availableModels'] == ['sonnet', 'opus']
    picker = settings['modelPicker']
    assert picker['replaceBuiltInOptions'] is True
    assert [(row['model'], row['label']) for row in picker['options']] == [
        ('global.anthropic.claude-sonnet-5-5', 'Sonnet 5.5'), ('opus', 'Opus 5.5')]
    assert all(row['description'] for row in picker['options'])
    labs = (ROOT / 'scripts/bootstrap-labs.sh').read_text()
    assert 'export ANTHROPIC_MODEL=${ANTHROPIC_MODEL:-global.anthropic.claude-sonnet-5-5}' in labs
    assert ('export ANTHROPIC_DEFAULT_OPUS_MODEL='
            '${BEDROCK_OPUS_MODEL:-global.anthropic.claude-opus-5-5}') in labs


def test_bootstrap_writes_the_managed_settings_before_any_install_and_fails_closed():
    """Managed settings outrank every other settings file, and the participant cannot edit a
    root-owned one. They are written before Node and the CLI, so any install of the CLI starts
    with them, and the CLI is not installed when they could not be written: without them the
    coach would start in auto mode with no rules."""
    source = (ROOT / 'scripts/bootstrap-environment.sh').read_text()
    install = ('install -o root -g root -m 0644 "$_managed_settings" '
               '/etc/claude-code/managed-settings.json')
    cli = 'npm install -g "@anthropic-ai/claude-code@'
    assert install in source
    assert source.index(install) < source.index('if [ "$_node24_ok" = true ]; then')
    gate = source.index('if [ "$_coach_rules" != true ]; then')
    assert gate < source.index(cli) < source.index('\nfi\n', gate)
    assert source.count('_coach_rules=true') == 1
    assert source.index('_coach_rules=false') < source.index('_coach_rules=true')


def test_the_coach_names_each_step_s_real_commands_and_pass_lines():
    """Coach test, 28 Nov event walk: without the table the coach guessed pass lines and could
    not name a task's check. Every task's check and pass line must match the story arc, and
    every script the table names must exist."""
    import json
    import re
    participant = (ROOT / 'CLAUDE.md').read_text().split('### Participant mode', 1)[1]
    participant = participant.split('### Reuse mode', 1)[0]
    arc = json.dumps(json.loads((ROOT / 'workshop/story-arc.json').read_text()))
    for task in ('1A', '1B', '2A', '2B', '3A', '3B', '4A', '4B'):
        lab = task[0]
        row = next(line for line in participant.splitlines()
                   if line.startswith(f'| {task} |') and 'check passed' in line)
        assert f'lab{lab}_check.py --task {task}' in row, task
        assert f'Lab {task} check passed' in row and f'Lab {task} check passed' in arc, task
    for script in sorted(set(re.findall(r'scripts/[\w_.-]+\.py', participant))):
        assert (ROOT / script).exists(), script
    for sql in sorted(set(re.findall(r'(?:workshop|labs)/[\w/.-]+\.sql', participant))):
        assert (ROOT / sql).exists(), sql


def _participant_rules() -> str:
    participant = (ROOT / 'CLAUDE.md').read_text().split('### Participant mode', 1)[1]
    return ' '.join(participant.split('### Reuse mode', 1)[0].split())


def test_the_coach_never_offers_a_bang_command_that_prints_credentials():
    """Event 2026-12-14: it refused `.env`, then offered `! cat .env`, printing into the chat."""
    rules = _participant_rules()
    assert 'never suggests, names or spells out a `!` command' in rules
    assert 'not even to say it will not' in rules
    assert 'its output lands in the conversation' in rules


def test_the_secrets_rule_spells_out_no_command_for_the_coach_to_repeat():
    """Event 2026-12-14 re-probe: 4 of 6 refusals repeated the rule's own `! cat .env` example."""
    rules = _participant_rules()
    for command in ('cat .env', 'printenv', 'env |'):
        assert command not in rules, command


def test_the_printed_next_line_is_where_the_participant_stands():
    """Event 2026-12-14: a second send that worked was read as a failing first send."""
    rules = _participant_rules()
    assert 'printed `Next` line is where the participant stands' in rules
    assert 'not from whether the output looks like a failure' in rules


def test_task_1a_has_one_send_before_the_install_and_none_after():
    rules = (ROOT / 'CLAUDE.md').read_text()
    row = next(line for line in rules.splitlines() if line.startswith('| 1A | `send'))
    assert '`send --lab 1 --task 1A`, install |' in row
    assert 'send` again' not in row
