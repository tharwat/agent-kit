# Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License).
"""No model requests: verify runtime isolation arguments and durable budgets."""
import json
import io
import os
import shutil
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch, Mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'core/scripts'))
from workflow_controller import Incomplete
from workflow_codex import Budget, Runtime, configuration_metadata, proxy
from workflow_workspace import execute


@unittest.skipIf(sys.version_info < (3, 11), 'optional restricted runner requires Python 3.11')
class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.workspace = self.root / 'workspace'
        self.workspace.mkdir()
        self.budget = Budget(self.root / 'host/budget.sqlite', time.time() + 30, 2, 3)

    def runtime(self):
        fake = self.root / 'fake-codex.py'
        shutil.copyfile(Path(__file__).with_name('test_runner_fixture.py'), fake)
        fake.chmod(0o755)
        return Runtime({'workspace': str(self.workspace), 'control': str(self.root / 'host'),
            'path': os.environ.get('PATH', os.defpath), 'codex': str(fake), 'tool_roots': ['/usr/bin'],
            'metadata': {'servers': []}, 'fingerprint': lambda root: 'fixture-source'}, self.budget), fake

    def test_interrupted_review_resumes_saved_thread_and_cached_result_costs_no_session(self):
        runtime, fake = self.runtime()
        fake.with_suffix('.review.json').write_text(json.dumps({'fail_first': True}))
        with self.assertRaisesRegex(Incomplete, 'review failed'):
            runtime.review(self.workspace, [], self.budget.deadline, 'final')
        before = self.budget.summary()['requests'][0]
        self.assertTrue(before['thread'])
        result = runtime.review(self.workspace, [], self.budget.deadline, 'final')
        self.assertEqual(result['review_mode'], 'final')
        calls = [json.loads(line) for line in fake.with_suffix('.invocations.jsonl').read_text().splitlines()]
        self.assertNotIn('resume', calls[0])
        self.assertIn('resume', calls[1])
        self.assertEqual(calls[1][-2], before['thread'])
        self.assertEqual(runtime.review(self.workspace, [], self.budget.deadline, 'final'), result)
        self.assertEqual(len(fake.with_suffix('.invocations.jsonl').read_text().splitlines()), 2)
        self.assertEqual(len(self.budget.summary()['requests']), 1)
        self.assertEqual(self.budget.summary()['requests'][0]['turns'], 2)

    def test_partial_review_never_becomes_complete_or_restarts_silently(self):
        runtime, fake = self.runtime()
        fake.with_suffix('.review.json').write_text(json.dumps({'partial': True}))
        for attempt in range(2):
            with self.assertRaisesRegex(Incomplete, 'missing or partial'):
                runtime.review(self.workspace, [], self.budget.deadline, 'final')
        self.assertEqual(len(fake.with_suffix('.invocations.jsonl').read_text().splitlines()), 1)
        self.assertNotEqual(self.budget.summary()['requests'][0]['status'], 'complete')

    def test_contract_approval_is_separate_from_final_code_approval(self):
        runtime, fake = self.runtime()
        contract = runtime.review(self.workspace, [], self.budget.deadline, 'same-key', mode='contract')
        final = runtime.review(self.workspace, [], self.budget.deadline, 'same-key', mode='final')
        self.assertEqual((contract['review_mode'], final['review_mode']), ('contract', 'final'))
        self.assertEqual(len(self.budget.summary()['requests']), 2)
        self.assertEqual(len(self.budget.summary()['reported_review_turn_usage']), 2)

    def test_restart_cannot_extend_any_budget(self):
        for deadline, sessions, turns in ((self.budget.deadline + 1, 2, 3),
                                          (self.budget.deadline, 3, 3), (self.budget.deadline, 2, 4)):
            with self.assertRaisesRegex(Incomplete, 'cannot change'):
                Budget(self.budget.path, deadline, sessions, turns)

    def test_package_checks_keep_the_project_boundary_and_use_the_requested_directory(self):
        runtime, fake = self.runtime()
        package = self.workspace / 'package'
        package.mkdir()
        environment = runtime.environment()
        argv = runtime.launcher(self.workspace, package, [sys.executable, '-B', '-c',
            'import json,os,pathlib;print(json.dumps({"cwd":str(pathlib.Path.cwd()),"scratch":os.environ["TMPDIR"]}))'], environment)
        self.assertEqual(argv[argv.index('--cd') + 1], str(self.workspace))
        response = execute(argv, package, self.budget.deadline, environment=environment)
        observed = json.loads(response.stdout)
        self.assertEqual(observed['cwd'], str(package))
        self.assertTrue(Path(observed['scratch']).is_relative_to(self.workspace))

    def test_request_and_turn_limits_survive_restart(self):
        row, fresh = self.budget.claim('one', 'implementation', self.root / 'one')
        self.assertTrue(fresh)
        self.budget.turn('one')
        self.budget.update('one', thread='saved-thread')
        reopened = Budget(self.budget.path, self.budget.deadline, 2, 3)
        row, fresh = reopened.claim('one', 'implementation', self.root / 'one')
        self.assertFalse(fresh)
        self.assertEqual(row['thread'], 'saved-thread')
        reopened.claim('two', 'review', self.root / 'two')
        with self.assertRaisesRegex(Incomplete, 'session budget'):
            reopened.claim('three', 'review', self.root / 'three')
        reopened.turn('one'); reopened.turn('two')
        with self.assertRaisesRegex(Incomplete, 'turn budget'):
            reopened.turn('two')

    def proxy_configuration(self):
        runtime, _ = self.runtime()
        settings = dict(runtime.settings, budget_database=str(self.budget.path), deadline=self.budget.deadline,
                        max_sessions=2, max_turns=3, worker_key='TASK-1:implementation')
        path = self.root / 'proxy.json'
        settings.pop('fingerprint')
        path.write_text(json.dumps(settings))
        return path

    def test_ambiguous_implementation_start_cannot_launch_an_uncounted_new_thread(self):
        config = self.proxy_configuration()
        self.budget.claim('TASK-1:implementation', 'implementation', self.root)
        with patch('workflow_codex.GuardedProcess') as launch:
            with self.assertRaisesRegex(Incomplete, 'session identity.*reconciliation'):
                proxy(config)
        launch.assert_not_called()
        self.assertEqual(len(self.budget.summary()['requests']), 1)

    def test_saved_implementation_identity_resumes_instead_of_starting_another_thread(self):
        config = self.proxy_configuration()
        self.budget.claim('TASK-1:implementation', 'implementation', self.root)
        self.budget.update('TASK-1:implementation', thread='saved-worker-thread')
        from threading import Event
        written = Event()
        messages = []
        transport = Mock()
        transport.poll.return_value = 0
        transport.returncode = 0
        def send(text):
            messages.append(json.loads(text)); written.set()
        transport.stdin.write.side_effect = send
        def responses():
            self.assertTrue(written.wait(5))
            yield json.dumps({'id': 17, 'result': {'thread': {'id': 'saved-worker-thread'}}}) + '\n'
        transport.stdout = responses()
        request = json.dumps({'id': 17, 'method': 'thread/start', 'params': {}}) + '\n'
        with patch('workflow_codex.GuardedProcess', return_value=transport), \
                patch('workflow_codex.sys.stdin', io.StringIO(request)), \
                patch('workflow_codex.sys.stdout', io.StringIO()):
            self.assertEqual(proxy(config), 0)
        self.assertEqual(messages[0]['method'], 'thread/resume')
        self.assertEqual(messages[0]['params']['threadId'], 'saved-worker-thread')
        self.assertEqual(len(self.budget.summary()['requests']), 1)

    def test_metadata_discards_configured_service_values(self):
        config = self.root / 'config.toml'
        config.write_text('model="configured-model"\n[mcp_servers.example]\ncommand="unused-fixture"\n')
        self.assertEqual(configuration_metadata(config), {'model': 'configured-model', 'servers': ['example']})

    def test_profiles_disable_services_and_protect_controller_inputs(self):
        runtime = Runtime({'workspace': str(self.workspace), 'control': str(self.root / 'host'),
            'path': os.defpath, 'codex': 'codex', 'tool_roots': ['/usr/bin'],
            'metadata': {'model': 'configured-model', 'servers': ['example']},
            'protected': ['AGENTS.md', '.claude/scripts']}, self.budget)
        overrides = runtime.overrides()
        self.assertFalse(overrides['mcp_servers.example.enabled'])
        self.assertFalse(overrides['features.apps'])
        self.assertFalse(overrides['permissions.kit_worker.network.enabled'])
        rules = overrides['permissions.kit_worker.filesystem']
        self.assertEqual(rules[':root'], 'deny')
        self.assertEqual(rules[str(self.workspace / '.git')], 'read')
        self.assertEqual(rules[str(self.workspace / 'AGENTS.md')], 'read')
        self.assertNotIn('HOME', overrides['shell_environment_policy.set'])

    def test_read_grants_cannot_expose_host_controls_or_custom_run_state(self):
        runtime, _ = self.runtime()
        host = self.root / 'custom-state'
        runtime.settings.update(tool_roots=[str(self.root)], host_roots=[str(host)])
        for profile in ('kit_worker', 'kit_review'):
            rules = runtime.overrides()['permissions.' + profile + '.filesystem']
            self.assertEqual(rules[str(self.root)], 'read')
            self.assertEqual(rules[str(runtime.control)], 'deny')
            self.assertEqual(rules[str(host)], 'deny')


if __name__ == '__main__':
    unittest.main()
