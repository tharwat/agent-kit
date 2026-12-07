# Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License).
"""GitHub effects use a persistent in-memory API fixture; no hosted service is contacted."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'core/scripts'))
from workflow_controller import Incomplete
from workflow_github import Missing, GitHub, github_effects, policy
from workflow_workspace import fingerprint, git, snapshot, host_environment


class Provider:
    def __init__(self, base):
        self.base, self.branch, self.pull = base, None, None
        self.creations = {'branch': 0, 'pull': 0}
        self.tree_changes = []

    def call(self, method, path, data=None):
        if '/git/ref/heads/' in path:
            if path.endswith('/main'):
                return {'object': {'sha': self.base}}
            if self.branch:
                return {'object': {'sha': self.branch}}
            raise Missing('fixture absent')
        if method == 'GET' and '/git/commits/' in path:
            return {'tree': {'sha': 'prepared-tree' if path.endswith('/prepared-commit') else 'base-tree'}}
        if method == 'POST' and path.endswith('/git/blobs'):
            return {'sha': 'fixture-blob'}
        if method == 'POST' and path.endswith('/git/trees'):
            self.tree_changes = data['tree']
            return {'sha': 'prepared-tree'}
        if method == 'POST' and path.endswith('/git/commits'):
            return {'sha': 'prepared-commit'}
        if method == 'POST' and path.endswith('/git/refs'):
            self.branch = data['sha']; self.creations['branch'] += 1
            return {'object': {'sha': self.branch}}
        if method == 'GET' and '/pulls?' in path:
            return [self.pull] if self.pull else []
        if method == 'POST' and path.endswith('/pulls'):
            self.creations['pull'] += 1
            self.pull = {'number': 1, 'html_url': 'https://example.invalid/pull/1', 'head': {'sha': self.branch},
                         'base': {'ref': data['base']}, 'state': 'open', 'merged': False}
            return self.pull
        if method == 'GET' and path.endswith('/pulls/1'):
            return self.pull
        raise AssertionError((method, path))


class GitHubTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        source = self.root / 'source'; source.mkdir()
        (source / 'app.py').write_text('value=0\n')
        git(source, 'init', '-q', '-b', 'main'); git(source, 'add', '.')
        git(source, 'commit', '-qm', 'fixture source')
        candidate = self.root / 'candidate'
        baseline = snapshot(source, 'HEAD', candidate)
        (candidate / 'app.py').write_text('value=1\n')
        host = self.root / 'host'; host.mkdir()
        (host / 'baseline.json').write_text(json.dumps({'snapshot': baseline}))
        self.ticket = SimpleNamespace(workspace=candidate, delivered=host / 'delivered', root=host,
            source_fingerprint=fingerprint, verify_delivered=lambda root: None,
            config={'integration_branch': 'main', 'delivery': {'mode': 'github_pr', 'repository': 'example/project',
                     'authorize_writes': True, 'authorization': 'fixture-scoped PR authorization'}},
            run={'name': 'fixture', 'source_revision': 'fixture-base', 'started': time.time()},
            ticket={'id': 'TASK-1', 'title': 'Change the value'})
        self.provider = Provider('fixture-base')
        self.effects = github_effects(self.ticket, fingerprint(candidate), time.time() + 30, self.provider)[1:]

    def test_branch_and_pr_reconcile_after_action_without_duplicate_creation(self):
        for step in self.effects:
            self.assertIsNone(step.inspect(step.name, time.time() + 30))
            step.apply(step.name, time.time() + 30)
            # Simulate the controller dying before it wrote a receipt: inspect finds the existing action.
            observed = step.inspect(step.name, time.time() + 30)
            self.assertTrue(step.accepts(observed, step.request))
            step.apply(step.name, time.time() + 30)
        self.assertEqual(self.provider.creations, {'branch': 1, 'pull': 1})

    def test_closed_pull_and_changed_branch_never_pass(self):
        branch, pull = self.effects
        branch.apply('branch', time.time() + 30); pull.apply('pull', time.time() + 30)
        self.provider.pull['state'] = 'closed'
        with self.assertRaisesRegex(Incomplete, 'closed without merging'):
            pull.inspect('pull', time.time() + 30)
        self.provider.branch = 'unreviewed-commit'
        with self.assertRaises(Incomplete):
            branch.inspect('branch', time.time() + 30)

    def test_a_rename_deletes_the_original_path_in_the_hosted_tree(self):
        (self.ticket.workspace / 'app.py').rename(self.ticket.workspace / 'renamed.py')
        git(self.ticket.workspace, 'add', '--all')
        effects = github_effects(self.ticket, fingerprint(self.ticket.workspace), time.time()+30, self.provider)
        effects[1].apply('renamed', time.time()+30)
        changes = {entry['path']: entry for entry in self.provider.tree_changes}
        self.assertIsNone(changes['app.py']['sha'])
        self.assertEqual(changes['renamed.py']['sha'], 'fixture-blob')

    def test_an_owner_merge_preserves_the_immutable_pr_receipt(self):
        branch, pull = self.effects
        branch.apply('branch', time.time()+30); pull.apply('pull', time.time()+30)
        original = pull.inspect('pull', time.time()+30)
        self.provider.pull.update(state='closed', merged=True)
        observed = pull.inspect('pull', time.time()+30)
        self.assertEqual(observed, original)
        self.assertTrue(pull.accepts(observed, pull.request))

    def test_environment_auth_is_forwarded_only_to_the_host_github_client(self):
        response = SimpleNamespace(returncode=0, stdout=b'{}', stderr=b'')
        with patch.dict(os.environ, {'GH_TOKEN': 'fixture-host-auth', 'GITHUB_TOKEN': 'fixture-host-secondary'}), \
                patch('workflow_github.shutil.which', return_value='/fixture/gh'), \
                patch('workflow_github.execute', return_value=response) as execute:
            GitHub(self.root, time.time()+30).call('GET', '/repos/example/project')
            environment = execute.call_args.kwargs['environment']
            self.assertEqual(environment['GH_TOKEN'], 'fixture-host-auth')
            self.assertEqual(environment['GITHUB_TOKEN'], 'fixture-host-secondary')
            self.assertNotIn('GH_TOKEN', host_environment())

    def test_hosted_writes_need_scoped_authorization_and_merge_is_not_enabled(self):
        config = self.ticket.config
        config['delivery']['authorize_writes'] = False
        with self.assertRaisesRegex(Incomplete, 'write authorization'):
            policy(config)
        config['delivery'].update(authorize_writes=True, mode='github_merge')
        with self.assertRaisesRegex(Incomplete, 'quality'):
            policy(config)


if __name__ == '__main__':
    unittest.main()
