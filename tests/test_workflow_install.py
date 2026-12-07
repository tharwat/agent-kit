# Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License).
"""Recovery modules use the ordinary installer without starting any services."""
import os
import json
import subprocess
import sys

from kit_testlib import copy_kit, read, snapshot, write, full_answers, write_answers
from test_installer import Base


class WorkflowInstall(Base):
    def test_local_tickets_install_without_mcp_and_refuse_a_conflicting_tracker(self):
        answers = full_answers(self.kit, ['symphony'])
        answers['facts']['TICKET_SYSTEM'] = 'local-tickets'
        answers['facts'] = {key: value for key, value in answers['facts'].items() if not key.startswith('JIRA_')}
        self.apply(write_answers(self.work, answers))
        self.assertFalse(os.path.exists(self.t('.mcp.json')))
        self.assertTrue(os.path.isfile(self.t('.claude/scripts/symphony_run.py')))
        self.assertTrue(os.path.isfile(self.t('docs/workflow/unattended-example.md')))
        self.assertIn('Ticket operations — local files', read(self.t('.claude/rules/ticket-ops.md')))
        before = snapshot(self.target)
        answers['packs'].append('jira')
        rc, out, err = self.cli('apply', write_answers(self.work, answers))
        self.assertEqual(rc, 2, out + err)
        self.assertIn('conflicts with', err)
        self.assertEqual(snapshot(self.target), before)

    def test_core_controller_and_opt_in_host_import_after_install(self):
        self.apply(self.answers())
        self.assertTrue(os.path.isfile(self.t('.claude/scripts/workflow_controller.py')))
        self.assertFalse(os.path.exists(self.t('.claude/scripts/workflow_symphony.py')))
        self.assertFalse(os.path.exists(self.t('.claude/scripts/test_workflow_controller.py')))
        answers = self.answers(packs=['symphony'])
        self.apply(answers)
        result = subprocess.run([sys.executable, '-B', '-c',
            'from workflow_controller import Controller; from workflow_symphony import SymphonyHost'],
            cwd=self.t('.claude/scripts'), capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(os.path.exists(self.t('.claude/scripts/test_workflow_symphony.py')))
        before = snapshot(self.target)
        self.apply(answers)
        self.assertEqual(snapshot(self.target), before)
        rc, out, err = self.cli('verify')
        self.assertEqual(rc, 0, out + err)

    def test_upgrade_preserves_customized_adapter_and_supports_kit_backup(self):
        self.kit = copy_kit(os.path.join(self.work, 'kit'))
        answers = self.answers(packs=['symphony'])
        self.apply(answers)
        host = '.claude/scripts/workflow_symphony.py'
        controller = '.claude/scripts/workflow_controller.py'
        original = read(self.t(host))
        customized = original + '\n# Project customization\n'
        write(self.t(host), customized)
        for src in ('packs/symphony/scripts/workflow_symphony.py', 'core/scripts/workflow_controller.py'):
            path = os.path.join(self.kit, src)
            write(path, read(path) + '\n# Upgrade fixture\n')
        rows = self.rows(answers)
        self.assertEqual(rows[host]['action'], 'conflict')
        self.assertEqual(rows[controller]['action'], 'pull')
        self.apply(self.answers(packs=['symphony'], resolutions={host: 'take-kit'}))
        self.assertEqual(read(self.t(host + '.pre-agent-kit')), customized)
        self.assertIn('# Upgrade fixture', read(self.t(host)))
