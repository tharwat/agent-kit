# Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License).
"""Source exports and built-in local effects use only disposable repositories."""
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'core/scripts'))
from workflow_controller import Check, Controller, Incomplete
from workflow_workspace import fingerprint, git, local_delivery, secret_path, snapshot, omitted


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / 'source'
        self.source.mkdir()
        (self.source / 'main.py').write_text('print("baseline")\n')
        git(self.source, 'init', '-q', '-b', 'main')
        git(self.source, 'add', '.')
        git(self.source, 'commit', '-qm', 'fixture baseline')

    def test_snapshot_is_fresh_history_and_tracks_modes_and_untracked_source(self):
        workspace = self.root / 'candidate'
        snapshot(self.source, 'HEAD', workspace)
        before = fingerprint(workspace)
        (workspace / 'new.py').write_text('print("new")\n')
        self.assertNotEqual(before, fingerprint(workspace))
        changed = fingerprint(workspace)
        (workspace / 'new.py').chmod(0o755)
        self.assertNotEqual(changed, fingerprint(workspace))
        self.assertEqual(git(workspace, 'rev-list', '--count', 'HEAD').strip(), b'1')

    def test_secret_paths_and_symlinks_never_enter_an_export(self):
        self.assertTrue(secret_path('nested/.env.production'))
        self.assertTrue(secret_path('.mcp.json'))
        for backup in ('.mcp.json.pre-agent-kit', '.npmrc.pre-agent-kit.2', 'key.pem.bak',
                       '.claude/settings.json.pre-agent-kit.3', '.mcp.json.bak.old'):
            self.assertTrue(secret_path(backup), backup)
        self.assertTrue(secret_path('config/private.json', ['config/private.json']))
        self.assertTrue(secret_path('apps/api/.docker/config.json.pre-agent-kit.2'))
        self.assertTrue(secret_path('apps/api/.claude/settings.local.json.pre-agent-kit.3'))
        self.assertTrue(omitted('apps/api/.claude/state/other-ticket.md'))
        (self.source / 'shortcut').symlink_to('main.py')
        git(self.source, 'add', '.')
        git(self.source, 'commit', '-qm', 'fixture link')
        with self.assertRaisesRegex(Incomplete, 'regular files'):
            snapshot(self.source, 'HEAD', self.root / 'candidate')
        self.assertFalse((self.root / 'candidate').exists())

    def test_scratch_and_git_do_not_change_source_fingerprint(self):
        workspace = self.root / 'candidate'
        snapshot(self.source, 'HEAD', workspace)
        before = fingerprint(workspace)
        state = workspace / '.claude/state'
        state.mkdir(parents=True)
        (state / 'record.md').write_text('scratch\n')
        self.assertEqual(before, fingerprint(workspace))

    def test_local_delivery_is_resumable_and_uses_no_source_remote(self):
        candidate, delivered = self.root / 'candidate', self.root / 'delivered'
        snapshot(self.source, 'HEAD', candidate)
        (candidate / 'main.py').write_text('print("implemented")\n')
        for name in ('node_modules/generated.js', 'venv/generated.py', '.agents/generated.md'):
            path = candidate / name; path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('excluded scratch\n')
        expected = fingerprint(candidate)
        controller = Controller(self.root / 'host/journal.sqlite', fingerprint,
            [Check('syntax', (sys.executable, '-B', '-c', 'import ast,pathlib;ast.parse(pathlib.Path("main.py").read_text())'))],
            {'PATH': os.defpath})
        self.addCleanup(controller.close)
        controller.create('ticket', candidate, expected, time.time() + 30)
        controller.approve_review('ticket', {'fingerprint': expected, 'findings': [], 'resolutions': []})
        effect = local_delivery(candidate, delivered, self.root / 'provider.git', expected, fingerprint, time.time() + 30)
        controller.deliver('ticket', [effect], delivered)
        revision = git(delivered, 'rev-parse', 'HEAD')
        controller.deliver('ticket', [effect], delivered)
        self.assertEqual(git(delivered, 'rev-parse', 'HEAD'), revision)
        self.assertEqual(fingerprint(delivered), expected)
        self.assertFalse((delivered / 'node_modules').exists())
        self.assertFalse((delivered / 'venv').exists())
        self.assertFalse((delivered / '.agents').exists())
        self.assertEqual((self.source / 'main.py').read_text(), 'print("baseline")\n')

    def test_ignored_but_tracked_application_source_survives_snapshot_and_delivery(self):
        (self.source / '.gitignore').write_text('generated.py\n')
        (self.source / 'generated.py').write_text('value=1\n')
        git(self.source, 'add', '.gitignore'); git(self.source, 'add', '-f', 'generated.py')
        git(self.source, 'commit', '-qm', 'tracked ignored fixture')
        candidate = self.root / 'candidate'
        snapshot(self.source, 'HEAD', candidate)
        self.assertIn('generated.py', git(candidate, 'ls-files').decode().splitlines())
        expected = fingerprint(candidate)
        effect = local_delivery(candidate, self.root / 'delivered', self.root / 'provider.git', expected, fingerprint, time.time()+30)
        effect.apply('fixture', time.time()+30)
        self.assertEqual((self.root / 'delivered/generated.py').read_text(), 'value=1\n')

    def test_partial_delivery_clone_is_preserved_and_reconstructed(self):
        candidate = self.root / 'candidate'; snapshot(self.source, 'HEAD', candidate)
        delivered = self.root / 'delivered'; delivered.mkdir()
        (delivered / 'partial.txt').write_text('preserve interrupted clone')
        effect = local_delivery(candidate, delivered, self.root / 'provider.git', fingerprint(candidate), fingerprint, time.time()+30)
        effect.apply('fixture', time.time()+30)
        self.assertIsNotNone(effect.inspect('fixture', time.time()+30))
        preserved = list(self.root.glob('delivered.preserved-*'))
        self.assertEqual(len(preserved), 1)
        self.assertEqual((preserved[0] / 'partial.txt').read_text(), 'preserve interrupted clone')

    def test_project_ignore_negations_cannot_include_unverified_scratch_in_delivery(self):
        (self.source / '.gitignore').write_text('!node_modules/\n!node_modules/**\n!venv/\n!venv/**\n')
        git(self.source, 'add', '.gitignore'); git(self.source, 'commit', '-qm', 'explicit scratch inclusion fixture')
        candidate = self.root / 'candidate'; snapshot(self.source, 'HEAD', candidate)
        for name in ('node_modules/generated.js', 'venv/generated.py'):
            path = candidate / name; path.parent.mkdir(parents=True); path.write_text('unverified artifact\n')
        effect = local_delivery(candidate, self.root / 'delivered', self.root / 'provider.git',
                                fingerprint(candidate), fingerprint, time.time()+30)
        effect.apply('fixture', time.time()+30)
        self.assertFalse((self.root / 'delivered/node_modules').exists())
        self.assertFalse((self.root / 'delivered/venv').exists())

    def test_literal_exclusions_preserve_unrelated_suffixes_and_reject_reintroduced_inputs(self):
        for name in ('custom[1]/runs/host.py', 'src/custom[1]/runs/model.py'):
            path = self.source / name; path.parent.mkdir(parents=True); path.write_text('value = 1\n')
        git(self.source, 'add', '--all'); git(self.source, 'commit', '-qm', 'literal boundary fixture')
        candidate = self.root / 'literal-candidate'
        snapshot(self.source, 'HEAD', candidate, excluded_paths=['custom[1]/runs'])
        self.assertFalse((candidate / 'custom[1]/runs').exists())
        self.assertTrue((candidate / 'src/custom[1]/runs/model.py').is_file())
        fingerprint(candidate, excluded_paths=['custom[1]/runs'])
        hidden = candidate / 'custom[1]/runs/host.py'
        hidden.parent.mkdir(parents=True); hidden.write_text('value = 2\n')
        with self.assertRaisesRegex(Incomplete, 'protected host input'):
            fingerprint(candidate, excluded_paths=['custom[1]/runs'])


if __name__ == '__main__':
    unittest.main()
