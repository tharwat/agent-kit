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
from workflow_workspace import fingerprint, git, local_delivery, secret_path, snapshot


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
        self.assertEqual((self.source / 'main.py').read_text(), 'print("baseline")\n')


if __name__ == '__main__':
    unittest.main()
