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
    settings = __import__('json').loads((ROOT / '.claude/settings.json').read_text())
    assert settings['permissions']['defaultMode'] == 'manual', 'every command asks first'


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
