# Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License).
"""Offline behavioral tests; all provider effects are local, persistent fixtures."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from workflow_controller import Check, Controller, Effect, Incomplete, codex_sandbox_command, verification_environment


def fingerprint(root):
    return hashlib.sha256((Path(root) / 'source.txt').read_bytes()).hexdigest()


class Crash(BaseException):
    pass


class Fixture:
    def __init__(self, root, checkpoint=None, check=None, candidate_folder='candidate'):
        self.root = Path(root)
        self.candidate = self.root / candidate_folder
        self.delivery = self.root / 'delivered'
        self.provider = self.root / 'provider.sqlite'
        self.candidate.mkdir(parents=True,exist_ok=True)
        if not (self.candidate / 'source.txt').exists():
            (self.candidate / 'source.txt').write_text('reviewed source\n')
        self.hash = fingerprint(self.candidate)
        self.check = check or Check('runtime', (sys.executable, '-B', '-c',
            "import os,pathlib,tempfile; p=pathlib.Path(tempfile.mkdtemp()); assert p.is_relative_to(pathlib.Path.cwd()); print(p)"))
        self.controller = Controller(self.root / 'host/journal.sqlite', fingerprint, [self.check],
                                     {'PATH': os.defpath, 'TMPDIR': str(self.candidate / 'old-temp')}, checkpoint=checkpoint)

    def start(self, deadline=None):
        self.controller.create('sample-run', self.candidate, self.hash, deadline or time.time() + 30)
        self.controller.approve_review('sample-run', {'fingerprint': self.hash, 'findings': [], 'resolutions': []})

    def effect(self):
        def inspect(key, deadline):
            if not self.provider.exists():return None
            with sqlite3.connect(self.provider) as db:
                row=db.execute('SELECT value FROM receipts WHERE id=?',(key,)).fetchone()
            return json.loads(row[0]) if row else None

        def apply(key, deadline):
            self.delivery.mkdir(exist_ok=True)
            (self.delivery / 'source.txt').write_bytes((self.candidate / 'source.txt').read_bytes())
            with sqlite3.connect(self.provider) as db:
                db.execute('CREATE TABLE IF NOT EXISTS receipts(id TEXT PRIMARY KEY,value TEXT)')
                db.execute('INSERT OR IGNORE INTO receipts VALUES(?,?)',(key,json.dumps({'id':key,'fingerprint':self.hash})))
                count=db.execute('SELECT COUNT(*) FROM receipts').fetchone()[0]
            (self.root / 'effect-count.txt').write_text(str(count))

        return Effect('publish', {'fingerprint': self.hash}, inspect, apply,
                      lambda result, request: result['fingerprint'] == request['fingerprint'], retry_safe=True)

    def deliver(self):
        return self.controller.deliver('sample-run', [self.effect()], self.delivery)


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.fixture = Fixture(self.temporary.name)
        self.addCleanup(lambda: self.fixture.controller.close())

    def reopen(self, **kwargs):
        self.fixture.controller.close()
        self.fixture = Fixture(self.temporary.name, **kwargs)

    def test_correct_delivery_covers_both_checkouts_and_repeats_no_effect(self):
        f = self.fixture; f.start()
        self.assertEqual(f.deliver()['status'], 'complete')
        self.assertEqual(f.deliver()['status'], 'complete')
        self.assertEqual((f.root / 'effect-count.txt').read_text(), '1')
        completions = [json.loads(row[0]) for row in f.controller.db.execute('SELECT detail FROM events')]
        self.assertEqual(sum(item.get('status') == 'complete' for item in completions), 1)
        evidence = f.controller.db.execute('SELECT evidence FROM checks').fetchall()
        self.assertEqual(len(evidence), 2)
        self.assertEqual({json.loads(x[0])['tmpdir'] for x in evidence},
                         {str((x / '.claude/state/tmp').resolve()) for x in [f.candidate, f.delivery]})

    def test_missing_or_stale_review_cannot_publish(self):
        f = self.fixture
        f.controller.create('sample-run', f.candidate, f.hash, time.time() + 30)
        with self.assertRaisesRegex(Incomplete, 'review is required'):
            f.deliver()
        with self.assertRaises(Incomplete):
            f.controller.approve_review('sample-run', {'fingerprint': 'stale', 'findings': [], 'resolutions': []})
        self.assertFalse(f.provider.exists())

    def test_unresolved_or_omitted_or_duplicate_prior_finding_blocks(self):
        f = self.fixture; f.start()
        entries = [[], [{'id':'one','status':'unresolved','evidence':'confirmed wrong behavior still exists'}],
                   [{'id':'one','status':'resolved','evidence':'short'}],
                   [{'id':'one','status':'resolved','evidence':'verified fixed by the regression trace'}] * 2]
        for resolutions in entries:
            with self.subTest(resolutions=resolutions), self.assertRaises(Incomplete):
                f.controller.approve_review('sample-run', {'fingerprint':f.hash,'findings':[], 'resolutions':resolutions}, ['one'])

    def test_changed_source_invalidates_approval(self):
        f = self.fixture; f.start()
        (f.candidate / 'source.txt').write_text('unreviewed edit')
        with self.assertRaisesRegex(Incomplete, 'stale'):
            f.deliver()
        self.assertFalse(f.provider.exists())

    def test_failed_check_is_incomplete_not_complete(self):
        self.reopen(check=Check('failing', (sys.executable, '-c', 'raise SystemExit(7)')))
        f = self.fixture; f.start()
        with self.assertRaises(Incomplete): f.deliver()
        self.assertEqual(f.controller.state('sample-run')['status'], 'incomplete')
        self.assertFalse(f.provider.exists())

    def test_resume_after_each_crash_boundary_has_one_effect(self):
        for boundary in ['publish:intent','publish:applied','publish:observed','publish:recorded','completion:verified']:
            with self.subTest(boundary=boundary), tempfile.TemporaryDirectory() as folder:
                def stop(actual):
                    if actual == boundary: raise Crash(actual)
                f = Fixture(folder, checkpoint=stop); f.start()
                with self.assertRaises(Crash): f.deliver()
                f.controller.close()
                resumed = Fixture(folder)
                try:
                    self.assertEqual(resumed.deliver()['status'], 'complete')
                    self.assertEqual((resumed.root / 'effect-count.txt').read_text(), '1')
                finally: resumed.controller.close()

    def test_actual_process_exit_after_effect_recovers_without_repeating(self):
        f = self.fixture; f.start(); f.controller.close()
        code = "from test_workflow_controller import Fixture; import os,sys; f=Fixture(sys.argv[1], checkpoint=lambda p: os._exit(23) if p=='publish:applied' else None); f.deliver()"
        result = subprocess.run([sys.executable, '-B', '-c', code, str(f.root)], cwd=Path(__file__).parent,
                                env={'PATH':os.defpath,'PYTHONDONTWRITEBYTECODE':'1'}, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 23, result.stderr.decode())
        self.fixture = Fixture(self.temporary.name)
        self.assertEqual(self.fixture.deliver()['status'], 'complete')
        self.assertEqual((f.root / 'effect-count.txt').read_text(), '1')

    def test_resume_does_not_extend_deadline(self):
        f = self.fixture; f.start()
        deadline=f.controller.state('sample-run')['deadline']
        def crash(boundary):raise Crash(boundary)
        f.controller.checkpoint=crash
        with self.assertRaises(Crash):f.deliver()
        self.reopen()
        with patch('workflow_controller.time.time',return_value=deadline+1), self.assertRaisesRegex(Incomplete,'budget exhausted'):
            self.fixture.deliver()
        self.assertEqual(self.fixture.controller.state('sample-run')['deadline'],deadline)
        self.assertFalse(f.provider.exists())

    def test_later_failed_review_revokes_earlier_approval(self):
        f=self.fixture;f.start()
        with self.assertRaises(Incomplete):
            f.controller.approve_review('sample-run',{'fingerprint':f.hash,'findings':[{'id':'bug','trigger':'wrong result'}],'resolutions':[]})
        with self.assertRaisesRegex(Incomplete,'review is required'):f.deliver()
        self.assertFalse(f.provider.exists())

    def test_finding_cannot_be_omitted_after_restart(self):
        f=self.fixture;f.start()
        with self.assertRaises(Incomplete):
            f.controller.approve_review('sample-run',{'fingerprint':f.hash,'findings':[{'id':'bug','trigger':'wrong result'}],'resolutions':[]})
        self.reopen();f=self.fixture
        with self.assertRaisesRegex(Incomplete,'each prior finding'):
            f.controller.approve_review('sample-run',{'fingerprint':f.hash,'findings':[],'resolutions':[]})
        f.controller.approve_review('sample-run',{'fingerprint':f.hash,'findings':[],'resolutions':[{
            'id':'bug','status':'resolved','evidence':'An independent reproduction confirms the corrected result.'}]})
        self.assertEqual(f.deliver()['status'],'complete')

    def test_expired_budget_refuses_verification(self):
        f = self.fixture
        f.controller.create('sample-run', f.candidate, f.hash, time.time()-1)
        with self.assertRaisesRegex(Incomplete, 'budget exhausted'): f.deliver()
        with self.assertRaisesRegex(Incomplete, 'run exists'):
            f.controller.create('sample-run', f.candidate, f.hash, time.time()+300)

    def test_changed_policy_cannot_reuse_records(self):
        f = self.fixture; f.start()
        self.reopen(check=Check('different', (sys.executable,'-c','pass')))
        with self.assertRaisesRegex(Incomplete, 'policy changed'): self.fixture.deliver()

    def test_second_controller_cannot_write_while_locked(self):
        f = self.fixture; f.start(); other = Fixture(f.root)
        try:
            with f.controller.locked(), self.assertRaisesRegex(Incomplete, 'another delivery'):
                other.deliver()
        finally: other.controller.close()

    def test_changed_receipt_or_missing_result_is_not_silently_recreated(self):
        f = self.fixture; f.start(); f.deliver()
        with sqlite3.connect(f.provider) as db:
            db.execute('UPDATE receipts SET value=?',(json.dumps({'id':'different','fingerprint':f.hash}),))
        with self.assertRaisesRegex(Incomplete, 'differs'): f.deliver()
        self.assertEqual((f.root/'effect-count.txt').read_text(),'1')
        f.provider.rename(f.root/'preserved-provider.sqlite')
        with self.assertRaisesRegex(Incomplete, 'disappeared'):f.deliver()
        self.assertFalse(f.provider.exists())

    def test_ambiguous_non_idempotent_effect_is_not_retried(self):
        f=self.fixture;f.start()
        effect=f.effect()
        unsafe=Effect(effect.name,effect.request,effect.inspect,effect.apply,effect.accepts)
        def crash(boundary):raise Crash(boundary)
        f.controller.checkpoint=crash
        with self.assertRaises(Crash):f.controller.deliver('sample-run',[unsafe],f.delivery)
        self.reopen();f=self.fixture;effect=f.effect()
        unsafe=Effect(effect.name,effect.request,effect.inspect,effect.apply,effect.accepts)
        with self.assertRaisesRegex(Incomplete,'outcome is unknown'):
            f.controller.deliver('sample-run',[unsafe],f.delivery)
        self.assertFalse(f.provider.exists())

    def test_failed_delivered_verification_never_reports_complete(self):
        f = self.fixture; f.start()
        def mutate(boundary):
            if boundary == 'publish:recorded':
                (f.delivery/'source.txt').write_text('wrong delivered bytes')
        f.controller.checkpoint=mutate
        with self.assertRaisesRegex(Incomplete, 'does not match'): f.deliver()
        self.assertEqual(f.controller.state('sample-run')['status'],'incomplete')

    def test_scratch_symlink_is_rejected_without_outside_writes(self):
        f=self.fixture; outside=f.root/'outside'; outside.mkdir()
        (f.candidate/'.claude').symlink_to(outside, target_is_directory=True)
        with self.assertRaises(Incomplete):verification_environment(f.candidate,{})
        self.assertEqual(list(outside.iterdir()),[])

    def test_codex_policy_override_uses_current_verification_checkout(self):
        f=self.fixture;env=verification_environment(f.candidate,{})
        argv=codex_sandbox_command(['codex','-c','shell_environment_policy.set.TMPDIR="old"'],
                                   'verification',f.candidate,['python3','-V'],env)
        self.assertIn('shell_environment_policy.set.TMPDIR='+json.dumps(env['TMPDIR']),argv)
        self.assertGreater(argv.index('shell_environment_policy.set.TMPDIR='+json.dumps(env['TMPDIR'])),argv.index('shell_environment_policy.set.TMPDIR="old"'))

    def test_budget_expiring_during_inspection_cannot_start_a_delivery_write(self):
        f = self.fixture; f.start()
        deadline = f.controller.state('sample-run')['deadline']
        clock = [deadline - 1]
        writes = []
        def inspect(*args):
            clock[0] = deadline + 1
        effect = Effect('bounded', {}, inspect, lambda *args: writes.append('write'), lambda *args: True)
        with patch('workflow_controller.time.time', side_effect=lambda: clock[0]):
            with self.assertRaisesRegex(Incomplete, 'budget exhausted'):
                f.controller.deliver('sample-run', [effect], f.delivery)
        self.assertEqual(writes, [])

    def test_unbounded_deadline_is_rejected(self):
        for deadline in [float('inf'), float('nan'), None]:
            with self.subTest(deadline=deadline), self.assertRaisesRegex(Incomplete, 'finite timestamp'):
                self.fixture.controller.create('unbounded', self.fixture.candidate, self.fixture.hash, deadline)

    def test_changed_environment_invalidates_previous_evidence(self):
        f = self.fixture; f.start()
        other = Controller(f.controller.path, fingerprint, [f.check], {'PATH': os.defpath})
        try:
            with self.assertRaisesRegex(Incomplete, 'policy changed'):
                other.state('sample-run')
        finally:
            other.close()


if __name__=='__main__': unittest.main()
