# Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License).
"""Exercise the installed queue/adapter; optional real Symphony uses only a scripted Codex fixture."""
import importlib.util
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
KIT = HERE.parents[2]
sys.path[:0] = [str(KIT / 'core/scripts'), str(KIT / 'tests')]
from workflow_controller import Incomplete
from workflow_workspace import git
import symphony_run as runner
from kit_testlib import full_answers, run as installer_run


@unittest.skipIf(sys.version_info < (3, 11), 'optional restricted runner requires Python 3.11')
class RunTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / 'project'
        self.project.mkdir()
        answers = full_answers(str(KIT), ['symphony'])
        answers['facts']['TICKET_SYSTEM'] = 'local-tickets'
        answers['facts'] = {key: value for key, value in answers['facts'].items() if not key.startswith('JIRA_')}
        answers['facts']['TEST_COMMANDS'] = ['.: python3 -B -m unittest discover -s tests']
        path = self.root / 'answers.json'
        path.write_text(json.dumps(answers))
        code, out, err = installer_run(['apply', '--kit', str(KIT), '--target', str(self.project), '--answers', str(path)])
        self.assertEqual(code, 0, out + err)
        (self.project / 'main.py').write_text('value = 0\n')
        (self.project / 'task.md').write_text('Set main.value to one. No live services.\n')
        git(self.project, 'init', '-q', '-b', 'main')
        git(self.project, 'add', '.')
        git(self.project, 'commit', '-qm', 'fixture project')
        self.config = runner.initial_config(self.project)
        self.config['checks'] = [{'name': 'actual-behavior', 'argv': [sys.executable, '-B', '-c', 'import main;assert main.value == 1']}]
        self.config['tickets'] = [{'id': 'TASK-1', 'title': 'Set the value', 'input': 'task.md'}]
        self.fake = self.root / 'fake-codex.py'
        shutil.copyfile(HERE / 'test_runner_fixture.py', self.fake)
        self.fake.chmod(0o755)
        spec = importlib.util.spec_from_file_location('record_fixture', KIT / 'core/hooks/test_check_record.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.fake.with_suffix('.forms.json').write_text(json.dumps({'triage': module.GOOD['triage'],
            'operate': module.GOOD['operate'], 'plan': module.PLAN_CHECK, 'inventory': module.INVENTORY,
            'fingerprint': module.FP, 'gates': module.GATES}))
        self.config['runtime']['codex'] = str(self.fake)
        self.config['runtime']['symphony'] = os.environ.get('SYMPHONY_TEST_BINARY', str(self.fake))

    def create(self, name='fixture', sessions=5):
        with patch('symphony_run.native_probe', return_value={'fixture': True}), patch('symphony_run.symphony_identity',
                side_effect=lambda path: hashlib.sha256(Path(path).read_bytes()).hexdigest()):
            return runner.create_run(self.project, self.config, name, 90, sessions, 20)

    def test_init_derives_real_multiline_installed_test_commands(self):
        config = runner.initial_config(self.project)
        self.assertEqual(config['checks'][0]['directory'], '.')
        self.assertEqual(config['checks'][0]['argv'][-1], 'python3 -B -m unittest discover -s tests')
        self.assertFalse((self.project / '.mcp.json').exists())
        self.assertIn('Ticket operations — local files', (self.project / '.claude/rules/ticket-ops.md').read_text())

    def test_queue_parks_a_question_continues_ready_work_and_reuses_original_limits(self):
        self.config['tickets'].append({'id': 'TASK-2', 'title': 'Another independent value', 'input': 'task.md'})
        directory = self.create()
        seen = []
        deadlines = {}
        def execute(record, ticket):
            seen.append(ticket['id'])
            adapter = runner.Ticket(record, ticket)
            deadlines[ticket['id']] = adapter.deadline
            if ticket['id'] == 'TASK-1' and not (adapter.root / 'decisions.json').exists():
                runner.write_json(adapter.root / 'question.json', {'question': 'Which value does the product require?'})
                raise runner.WaitingOnOwner('Which value does the product require?')
        with patch('symphony_run.execute_ticket', side_effect=execute):
            result = runner.supervise(directory)
        self.assertEqual(seen, ['TASK-1', 'TASK-2'])
        self.assertEqual([ticket['status'] for ticket in result['tickets']], ['waiting_on_owner', 'complete'])
        original = runner.read_run(directory)
        original_deadline = deadlines['TASK-1']
        answer = runner.answer_ticket(directory, 'TASK-1', 'Use one for the product value.')
        self.assertEqual(answer['deadline'], original_deadline)
        self.assertEqual(runner.read_run(directory), original)
        with patch('symphony_run.execute_ticket', side_effect=execute):
            result = runner.supervise(directory)
        self.assertEqual(seen, ['TASK-1', 'TASK-2', 'TASK-1'])
        self.assertEqual(deadlines['TASK-1'], original_deadline)
        self.assertEqual(result['status'], 'complete')
        self.assertFalse(result['process_running'])
        projection = directory / 'workspaces/TASK-1/.claude/state/TASK-1/decisions.md'
        self.assertIn('Use one for the product value.', projection.read_text())

    def test_operator_stop_does_not_start_another_ticket(self):
        self.config['tickets'].append({'id': 'TASK-2', 'title': 'Second independent task', 'input': 'task.md'})
        directory = self.create()
        with patch('symphony_run.execute_ticket', side_effect=runner.Interrupted('operator stopped')) as execute:
            result = runner.supervise(directory)
        self.assertEqual(execute.call_count, 1)
        self.assertEqual([ticket['status'] for ticket in result['tickets']], ['incomplete', 'ready'])

    def test_resume_finishes_an_owner_answer_interrupted_after_question_archiving(self):
        directory = self.create()
        record = runner.read_run(directory)
        adapter = runner.Ticket(record, self.config['tickets'][0])
        original_deadline = adapter.deadline
        runner.write_json(adapter.root / 'question.json', {'question': 'Which value is required?'})
        runner.write_json(adapter.root / 'contract.json', {'old': 'plan'})
        with sqlite3.connect(directory / 'queue.sqlite') as db:
            db.execute("UPDATE queue SET status='waiting_on_owner'")
        replace = Path.replace
        def interrupt(source, target):
            result = replace(source, target)
            if source.name == 'question.json':
                raise RuntimeError('interrupted after question archive, before queue commit')
            return result
        with patch.object(Path, 'replace', interrupt):
            with self.assertRaisesRegex(RuntimeError, 'interrupted after question archive'):
                runner.answer_ticket(directory, 'TASK-1', 'Use one.')
        self.assertFalse((adapter.root / 'question.json').exists())
        self.assertTrue((adapter.root / 'answer-pending.json').is_file())
        with sqlite3.connect(directory / 'queue.sqlite') as db:
            self.assertEqual(db.execute('SELECT status FROM queue').fetchone()[0], 'waiting_on_owner')
        def execute(run, ticket):
            resumed = runner.Ticket(run, ticket)
            self.assertEqual(resumed.deadline, original_deadline)
            self.assertIn('Use one.', (resumed.state / 'decisions.md').read_text())
            self.assertFalse((resumed.root / 'contract.json').exists())
        with patch('symphony_run.execute_ticket', side_effect=execute) as worker:
            result = runner.supervise(directory)
        self.assertEqual(worker.call_count, 1)
        self.assertEqual(result['status'], 'complete')
        history = json.loads((adapter.root / 'decisions.json').read_text())
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]['answer'], 'Use one.')
        self.assertFalse((adapter.root / 'answer-pending.json').exists())
        self.assertTrue((adapter.root / 'decision-history/1/answer.json').is_file())
        self.assertEqual(runner.read_run(directory), record)

    def test_status_identifies_its_actual_controller_and_recognizes_a_stopped_run(self):
        directory = self.create()
        root = self.project / '.claude/state/symphony'
        with runner.repository_lock(root, directory):
            self.assertTrue(runner.run_report(directory)['process_running'])
            self.assertFalse(runner.repository_running(root, directory / 'other-run'))
        with sqlite3.connect(directory / 'queue.sqlite') as db:
            db.execute("UPDATE queue SET status='running'")
        report = runner.run_report(directory)
        self.assertFalse(report['process_running'])
        self.assertEqual(report['tickets'][0]['status'], 'incomplete')
        self.assertIn('controller stopped', report['tickets'][0]['error'])

    def test_expired_answer_recovery_does_not_block_an_independent_ready_ticket(self):
        self.config['ticket_seconds'] = 1
        self.config['tickets'].append({'id': 'TASK-2', 'title': 'Independent ticket', 'input': 'task.md'})
        directory = self.create()
        record = runner.read_run(directory)
        adapter = runner.Ticket(record, self.config['tickets'][0])
        runner.write_json(adapter.root / 'question.json', {'question': 'Which value?'})
        runner.write_json(adapter.root / 'answer-pending.json', {'sequence': 1, 'entry': {
            'question': {'question': 'Which value?'}, 'answer': 'One.', 'time': time.time()}})
        with sqlite3.connect(directory / 'queue.sqlite') as db:
            db.execute("UPDATE queue SET status='waiting_on_owner' WHERE id='TASK-1'")
        with patch('symphony_run.time.time', return_value=adapter.deadline + 1), \
                patch('symphony_run.execute_ticket') as execute:
            result = runner.supervise(directory)
        self.assertEqual([call.args[1]['id'] for call in execute.call_args_list], ['TASK-2'])
        self.assertEqual([row['status'] for row in result['tickets']], ['incomplete', 'complete'])
        self.assertEqual(json.loads((adapter.root / 'decisions.json').read_text())[0]['answer'], 'One.')
        self.assertEqual(runner.read_run(directory), record)

    def test_project_relative_secret_globs_deny_files_inside_dependency_grants(self):
        dependency = self.project / 'node_modules/company'
        dependency.mkdir(parents=True)
        target = dependency / 'token.json'; target.write_text('{}\n')
        self.config['dependency_roots'] = [{'source': 'node_modules', 'destination': 'node_modules'}]
        self.config['extra_secret_globs'] = ['node_modules/company/token.json']
        with patch('symphony_run.symphony_identity', return_value='fixture-engine'), \
                patch('symphony_run.configuration_metadata', return_value={'servers': []}):
            settings = runner.runtime_settings(self.project, self.config)
        self.assertIn(str(target), settings['dependencies'][0]['denied'])

    def test_protected_evaluator_cannot_be_exposed_by_a_dependency_read_grant(self):
        dependency = self.project / 'node_modules'; dependency.mkdir()
        (dependency / 'acceptance.py').write_text('assert True\n')
        self.config['dependency_roots'] = [{'source': 'node_modules', 'destination': 'node_modules'}]
        self.config['checks'][0]['input_file'] = 'node_modules/acceptance.py'
        with patch('symphony_run.symphony_identity', return_value='fixture-engine'), \
                patch('symphony_run.configuration_metadata', return_value={'servers': []}):
            with self.assertRaisesRegex(Incomplete, 'protected check input conflicts'):
                runner.runtime_settings(self.project, self.config)

    def test_protected_evaluator_cannot_be_exposed_by_a_tool_read_grant(self):
        tools = self.project / 'tools'; tools.mkdir()
        (tools / 'acceptance.py').write_text('assert True\n')
        self.config['runtime']['tool_roots'] = [str(tools)]
        self.config['checks'][0]['input_file'] = 'tools/acceptance.py'
        with patch('symphony_run.symphony_identity', return_value='fixture-engine'):
            with self.assertRaisesRegex(Incomplete, 'protected check input conflicts with a tool'):
                runner.runtime_settings(self.project, self.config)

    def test_npm_launcher_binds_and_checks_the_native_payload_on_resume(self):
        npm = self.root / 'npm-codex'; (npm / 'bin').mkdir(parents=True)
        launcher = npm / 'bin/codex.js'; launcher.write_text('// unchanged launcher fixture\n')
        launcher.chmod(0o755)
        runner.write_json(npm / 'package.json', {'name': '@openai/codex', 'version': '0.166.0'})
        payload = self.root / 'native-codex.py'; shutil.copyfile(self.fake, payload); payload.chmod(0o755)
        self.config['runtime']['codex'] = str(launcher)
        execute = runner.execute
        def resolve(argv, *args, **options):
            if len(argv) > 2 and argv[1] == '-e' and 'createRequire' in argv[2]:
                return subprocess.CompletedProcess(argv, 0, (str(payload) + '\n').encode(), b'')
            return execute(argv, *args, **options)
        with patch('symphony_run.execute', side_effect=resolve):
            directory = self.create()
        self.assertEqual(runner.read_run(directory)['runtime']['codex'], str(payload))
        payload.write_text(payload.read_text() + '\n# changed native payload\n')
        self.assertEqual(launcher.read_text(), '// unchanged launcher fixture\n')
        with self.assertRaisesRegex(Incomplete, 'runtime executable changed'):
            runner.read_run(directory)

    def test_protected_input_with_glob_metacharacters_is_excluded_as_a_literal_filename(self):
        literal = 'protected[1]?.py'
        (self.project / literal).write_text('assert True\n')
        (self.project / 'protected1x.py').write_text('public_value = 1\n')
        git(self.project, 'add', '--all'); git(self.project, 'commit', '-qm', 'protected filename fixture')
        self.config['checks'][0]['input_file'] = literal
        runner.write_json(self.project / runner.CONFIG_NAME, self.config)
        _, self.config = runner.read_config(self.project)
        directory = self.create()
        adapter = runner.Ticket(runner.read_run(directory), self.config['tickets'][0])
        self.assertFalse((adapter.workspace / literal).exists())
        self.assertTrue((adapter.workspace / 'protected1x.py').exists())
        self.assertEqual(adapter.checks[0].input, 'assert True\n')

    def test_custom_host_state_is_excluded_even_when_previously_committed(self):
        host = self.project / 'custom[1]/runs'
        (host / 'old/control').mkdir(parents=True)
        (host / 'old/control/evaluator.py').write_text('assert True\n')
        unrelated = self.project / 'src/custom[1]/runs'
        unrelated.mkdir(parents=True)
        (unrelated / 'model.py').write_text('public_value = 1\n')
        git(self.project, 'add', '--all'); git(self.project, 'commit', '-qm', 'committed host-state fixture')
        self.config['run_root'] = 'custom[1]/runs'
        runner.write_json(self.project / runner.CONFIG_NAME, self.config)
        _, self.config = runner.read_config(self.project)
        directory = self.create()
        adapter = runner.Ticket(runner.read_run(directory), self.config['tickets'][0])
        self.assertFalse((adapter.workspace / 'custom[1]/runs').exists())
        self.assertEqual((adapter.workspace / 'src/custom[1]/runs/model.py').read_text(), 'public_value = 1\n')
        self.assertIn(str(host), adapter.settings['host_roots'])

    def test_incomplete_export_is_preserved_before_a_new_snapshot(self):
        directory = self.create()
        partial = directory / 'workspaces/TASK-1'
        partial.mkdir(parents=True)
        (partial / 'partial.txt').write_text('preserve interrupted export')
        adapter = runner.Ticket(runner.read_run(directory), self.config['tickets'][0])
        self.assertEqual((adapter.workspace / 'main.py').read_text(), 'value = 0\n')
        preserved = list(partial.parent.glob('TASK-1.partial-*'))
        self.assertEqual(len(preserved), 1)
        self.assertEqual((preserved[0] / 'partial.txt').read_text(), 'preserve interrupted export')

    def test_run_policy_inputs_and_control_hashes_are_immutable(self):
        directory = self.create()
        record = runner.read_run(directory)
        self.assertEqual(record['max_sessions'], 5)
        (directory / 'inputs/TASK-1.md').write_text('changed scope')
        with self.assertRaisesRegex(Incomplete, 'input changed'):
            runner.read_run(directory)

    def test_the_concrete_adapter_runs_all_stages_and_verified_delivery(self):
        directory = self.create()
        record = runner.read_run(directory)
        adapter = runner.Ticket(record, self.config['tickets'][0])
        forms = json.loads(self.fake.with_suffix('.forms.json').read_text())
        state = adapter.state
        (state / 'triage.md').write_text(forms['triage'].replace('ABC-12', 'TASK-1'))
        (state / 'plan-check.json').write_text(json.dumps(dict(forms['plan'], ticket='TASK-1')))

        def stage(name):
            response = adapter.host.request(name)
            self.assertNotEqual(response['status'], 'rejected', response)
            adapter.host.thread.join(timeout=20)
            self.assertFalse(adapter.host.thread.is_alive())
            result = adapter.host.status()
            self.assertIsNone(result['error'], result)
            return result

        stage('triage')
        (adapter.workspace / 'main.py').write_text('value = 1\n')
        fingerprint = adapter.diff_fingerprint()
        (state / 'inventory.json').write_text(json.dumps(dict(forms['inventory'], ticket='TASK-1')))
        (state / 'self-review.md').write_text(forms['operate'].replace('ABC-12', 'TASK-1').replace(forms['fingerprint'], fingerprint))
        stage('operate')
        (state / 'post-op.md').write_text(forms['gates'].replace('✅ Clear', 'pending host review'))
        stage('post-op'); stage('peer-review')
        self.assertEqual(stage('discharge')['status'], 'complete')
        self.assertEqual((self.project / 'main.py').read_text(), 'value = 0\n')
        self.assertEqual((adapter.delivered / 'main.py').read_text(), 'value = 1\n')

    def test_plan_can_own_a_baseline_bug_but_only_final_review_can_clear_it(self):
        (self.project / 'legacy.py').write_text('value = 0\n')
        git(self.project, 'add', 'legacy.py'); git(self.project, 'commit', '-qm', 'existing behavior fixture')
        self.config['checks'].append({'name': 'legacy-regression', 'argv': [sys.executable, '-B', '-c', 'import legacy;assert legacy.value == 1']})
        directory = self.create()
        adapter = runner.Ticket(runner.read_run(directory), self.config['tickets'][0])
        forms = json.loads(self.fake.with_suffix('.forms.json').read_text())
        state = adapter.state
        (state / 'triage.md').write_text(forms['triage'].replace('ABC-12', 'TASK-1'))
        (state / 'plan-check.json').write_text(json.dumps(dict(forms['plan'], ticket='TASK-1')))
        finding = {'id': 'BASELINE-1', 'file': 'legacy.py:1', 'trigger': 'read legacy.value',
                   'wrong': 'returns zero', 'expected': 'returns one', 'origin': 'pre-existing'}
        cleared = [False]
        def review(workspace, prior, deadline, key, **options):
            result = {'fingerprint': adapter.source_fingerprint(workspace), 'findings': [], 'resolutions': [], 'vectors': [],
                      'review_mode': options.get('mode', 'final')}
            if options.get('mode') == 'contract':
                result.update(findings=[finding], plan_status='ready', plan_issues=[])
            elif cleared[0]:
                result['resolutions'] = [{'id': row['id'], 'status': 'resolved',
                    'evidence': 'Controller executed legacy-regression and observed legacy.value equal to one.'} for row in prior]
            return result
        def stage(name):
            adapter.host.request(name); adapter.host.thread.join(timeout=20)
            self.assertFalse(adapter.host.thread.is_alive())
            return adapter.host.status()
        with patch.object(adapter.runtime, 'review', side_effect=review):
            self.assertIsNone(stage('triage')['error'])
            controller = adapter.factory()
            try:
                self.assertIsNone(controller.current('TASK-1')['review'], 'plan approval granted final-code approval')
                reported = [dict(row) for row in controller.db.execute('SELECT * FROM findings')]
                self.assertEqual(len(reported), 1)
                self.assertEqual(reported[0]['status'], 'unresolved')
            finally:
                controller.close()
            (adapter.workspace / 'main.py').write_text('value = 1\n')
            (adapter.workspace / 'legacy.py').write_text('value = 1\n')
            current = adapter.diff_fingerprint()
            (state / 'inventory.json').write_text(json.dumps(dict(forms['inventory'], ticket='TASK-1')))
            (state / 'self-review.md').write_text(forms['operate'].replace('ABC-12', 'TASK-1').replace(forms['fingerprint'], current))
            self.assertIsNone(stage('operate')['error'])
            (state / 'post-op.md').write_text(forms['gates'].replace('✅ Clear', 'pending host review'))
            self.assertIn('each prior finding', stage('post-op')['error'])
            cleared[0] = True
            self.assertIsNone(stage('post-op')['error'])
            self.assertIsNone(stage('peer-review')['error'])
            self.assertEqual(stage('discharge')['status'], 'complete')
        self.assertEqual((adapter.delivered / 'legacy.py').read_text(), 'value = 1\n')
        self.assertEqual((self.project / 'legacy.py').read_text(), 'value = 0\n')

    def test_rejected_plan_still_retains_every_reported_baseline_bug(self):
        directory = self.create()
        adapter = runner.Ticket(runner.read_run(directory), self.config['tickets'][0])
        forms = json.loads(self.fake.with_suffix('.forms.json').read_text())
        (adapter.state / 'triage.md').write_text(forms['triage'].replace('ABC-12', 'TASK-1'))
        (adapter.state / 'plan-check.json').write_text(json.dumps(dict(forms['plan'], ticket='TASK-1')))
        report = {'fingerprint': adapter.source_fingerprint(adapter.workspace), 'review_mode': 'contract',
            'plan_status': 'revise', 'plan_issues': ['Add a concrete regression for the existing wrong result.'],
            'findings': [{'id': 'BASELINE-1', 'file': 'main.py:1', 'trigger': 'existing input',
                          'wrong': 'wrong result', 'expected': 'correct result', 'origin': 'pre-existing'}],
            'resolutions': [], 'vectors': []}
        with patch.object(adapter.runtime, 'review', return_value=report):
            adapter.host.request('triage'); adapter.host.thread.join(timeout=20)
        self.assertIn('revise the proposed plan', adapter.host.status()['error'])
        self.assertFalse((adapter.root / 'contract.json').exists())
        controller = adapter.factory()
        try:
            self.assertEqual(controller.db.execute('SELECT COUNT(*) FROM findings WHERE status=?', ('unresolved',)).fetchone()[0], 1)
            self.assertIsNone(controller.state('TASK-1')['review'])
        finally:
            controller.close()

    @unittest.skipUnless(os.environ.get('SYMPHONY_TEST_BINARY'), 'real Symphony binary not configured for this deterministic integration')
    def test_installed_engine_recovers_a_host_crash_after_provider_action_without_new_sessions(self):
        directory = self.create('crash-recovery')
        script = '''import os,sys
sys.path.insert(0,sys.argv[1]+'/control')
import symphony_run as runner
Original=runner.Controller
def checkpoint(boundary):
 if boundary=='local-delivery:applied': os._exit(23)
def factory(*args,**kwargs):
 kwargs['checkpoint']=checkpoint
 return Original(*args,**kwargs)
runner.Controller=factory
runner.supervise(sys.argv[1])
'''
        result = subprocess.run([sys.executable, '-B', '-c', script, str(directory)],
            capture_output=True, text=True, timeout=100)
        self.assertEqual(result.returncode, 23, result.stdout + result.stderr)
        before = runner.run_report(directory)
        sessions = len(before['usage']['requests'])
        with sqlite3.connect(directory / 'tickets/TASK-1/journal.sqlite') as db:
            original_deadline = db.execute('SELECT deadline FROM runs').fetchone()[0]
            self.assertIsNone(db.execute('SELECT result FROM effects WHERE name=?', ('local-delivery',)).fetchone()[0])
        result = subprocess.run([sys.executable, '-B', str(directory / 'control/symphony_run.py'), 'resume', str(directory)],
            capture_output=True, text=True, timeout=100)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        after = runner.run_report(directory)
        self.assertEqual(after['status'], 'complete')
        self.assertEqual(len(after['usage']['requests']), sessions)
        with sqlite3.connect(directory / 'tickets/TASK-1/journal.sqlite') as db:
            self.assertEqual(db.execute('SELECT deadline FROM runs').fetchone()[0], original_deadline)
            self.assertIsNotNone(db.execute('SELECT result FROM effects WHERE name=?', ('local-delivery',)).fetchone()[0])
        self.assertIn('reconciling persisted host work', result.stdout)

    @unittest.skipUnless(os.environ.get('SYMPHONY_TEST_BINARY'), 'real Symphony binary not configured for this deterministic integration')
    def test_installed_command_uses_the_real_symphony_engine_without_a_model(self):
        directory = self.create()
        result = subprocess.run([sys.executable, '-B', str(directory / 'control/symphony_run.py'), 'resume', str(directory)],
            capture_output=True, text=True, timeout=100)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr + '\n' + (directory / 'tickets/TASK-1/engine.log').read_text()[-2000:])
        report = runner.run_report(directory)
        self.assertEqual(report['status'], 'complete')
        self.assertEqual(report['created_followups'], 0)


if __name__ == '__main__':
    unittest.main()
