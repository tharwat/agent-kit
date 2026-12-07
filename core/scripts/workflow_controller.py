# Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License).
"""Host-owned delivery journal and verification, independent of the agent runtime."""
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import time


class Incomplete(RuntimeError):
    pass


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'))


def digest(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def verification_environment(workspace, base):
    """Bind runtime scratch to the exact checkout being verified."""
    root = Path(workspace).resolve(strict=True)
    scratch = root / '.claude/state/tmp'
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for component in ['.claude', 'state', 'tmp']:
            try:
                os.mkdir(component, mode=0o700, dir_fd=directory)
            except FileExistsError:
                pass
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
    except OSError as error:
        raise Incomplete('verification temporary directory is not a safe checkout directory') from error
    finally:
        os.close(directory)
    environment = dict(base)
    environment['TMPDIR'] = str(scratch)
    environment['PYTHONDONTWRITEBYTECODE'] = '1'
    return environment


def codex_sandbox_command(base_arguments, profile, workspace, argv, environment):
    """Override shell policy too: the CLI otherwise replaces the process TMPDIR."""
    return [*base_arguments, '-c', 'shell_environment_policy.set.TMPDIR=' + json.dumps(environment['TMPDIR']),
            'sandbox', '--permission-profile', profile, '--cd', str(Path(workspace).resolve()), *argv]


@dataclass(frozen=True)
class Check:
    name: str
    argv: tuple
    directory: str = '.'
    input: str = None


@dataclass(frozen=True)
class Effect:
    name: str
    request: dict
    inspect: object
    apply: object
    accepts: object
    retry_safe: bool = False


class Controller:
    """Only the host calls this API; its database must be outside worker access."""
    def __init__(self, database, fingerprint, checks, environment, launcher=None, checkpoint=None, policy_id=None,
                 process_factory=None):
        self.path = Path(database).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Status readers and the host job use separate connections. Brief SQLite commit locks
        # must not turn a healthy in-flight job into a failed status request.
        self.db = sqlite3.connect(self.path, isolation_level=None, timeout=5)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
          CREATE TABLE IF NOT EXISTS runs (
            id TEXT PRIMARY KEY, workspace TEXT NOT NULL, fingerprint TEXT NOT NULL,
            deadline REAL NOT NULL, policy TEXT NOT NULL, status TEXT NOT NULL,
            review TEXT, plan TEXT, reason TEXT, delivered TEXT);
          CREATE TABLE IF NOT EXISTS checks (
            run TEXT, phase TEXT, name TEXT, fingerprint TEXT, evidence TEXT,
            PRIMARY KEY(run,phase,name));
          CREATE TABLE IF NOT EXISTS effects (
            run TEXT, name TEXT, request TEXT, result TEXT,
            PRIMARY KEY(run,name));
          CREATE TABLE IF NOT EXISTS events (
            sequence INTEGER PRIMARY KEY AUTOINCREMENT, run TEXT, time REAL, detail TEXT);
          CREATE TABLE IF NOT EXISTS findings (
            run TEXT, id TEXT, status TEXT, evidence TEXT, PRIMARY KEY(run,id));
        ''')
        self.fingerprint = fingerprint
        self.checks = tuple(checks)
        if not self.checks or len({x.name for x in self.checks}) != len(self.checks):
            raise ValueError('verification checks must be nonempty and uniquely named')
        self.environment = dict(environment)
        self.launcher = launcher or (lambda root, cwd, argv, env: argv)
        self.checkpoint = checkpoint or (lambda boundary: None)
        self.process_factory = process_factory
        self.policy = digest({'checks': [(x.name, x.argv, x.directory, x.input) for x in self.checks],
                              'environment': self.environment, 'adapter': policy_id})

    def close(self):
        self.db.close()

    @contextmanager
    def locked(self):
        with self.path.with_suffix(self.path.suffix + '.lock').open('a') as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise Incomplete('another delivery controller owns this repository journal') from error
            try:
                yield
            finally:
                fcntl.flock(stream, fcntl.LOCK_UN)

    def event(self, run, **detail):
        self.db.execute('INSERT INTO events(run,time,detail) VALUES(?,?,?)', (run, time.time(), encoded(detail)))

    def state(self, run):
        row = self.db.execute('SELECT * FROM runs WHERE id=?', (run,)).fetchone()
        if row is None:
            raise Incomplete('unknown run')
        if row['policy'] != self.policy:
            raise Incomplete('verification policy changed; existing evidence cannot be reused')
        return dict(row)

    def create(self, run, workspace, fingerprint, deadline):
        if not isinstance(deadline, (int, float)) or not math.isfinite(deadline):
            raise Incomplete('run deadline must be a finite timestamp')
        root = Path(workspace).resolve(strict=True)
        if self.path.is_relative_to(root):
            raise Incomplete('host journal must be outside the worker checkout')
        with self.locked():
            if self.db.execute('SELECT 1 FROM runs WHERE id=?', (run,)).fetchone():
                raise Incomplete('run exists; resume its recorded workspace and deadline')
            self.db.execute('INSERT INTO runs VALUES(?,?,?,?,?,?,NULL,NULL,NULL,NULL)',
                            (run, str(root), fingerprint, deadline, self.policy, 'ready'))
            self.event(run, status='ready')

    def current(self, run):
        state = self.state(run)
        if time.time() >= state['deadline']:
            raise Incomplete('recorded run budget exhausted; resume does not extend it')
        if self.fingerprint(Path(state['workspace'])) != state['fingerprint']:
            raise Incomplete('candidate changed; required verification and independent review are stale')
        return state

    def adopt_candidate(self, run, fingerprint):
        """Host post-op may advance source before delivery intent, retaining findings and budget."""
        with self.locked():
            state = self.state(run)
            if time.time() >= state['deadline']:
                raise Incomplete('recorded run budget exhausted')
            if self.fingerprint(Path(state['workspace'])) != fingerprint:
                raise Incomplete('candidate fingerprint does not describe the checkout')
            if fingerprint == state['fingerprint']:
                return
            if self.db.execute('SELECT 1 FROM effects WHERE run=?', (run,)).fetchone():
                raise Incomplete('delivery intent already exists; candidate replacement needs a new delivery plan')
            self.db.execute('UPDATE runs SET fingerprint=?,review=NULL,status=?,reason=NULL WHERE id=?',
                            (fingerprint, 'ready', run))
            self.event(run, candidate='adopted', fingerprint=fingerprint)

    def approve_review(self, run, review, prior_ids=()):
        with self.locked():
            state = self.current(run)
            self.db.execute('UPDATE runs SET review=NULL WHERE id=?', (run,))
            self.event(run, review='received', report=review)
            for finding_id in prior_ids:
                self.db.execute('INSERT OR IGNORE INTO findings VALUES(?,?,?,?)',
                                (run, finding_id, 'unresolved', 'prior reported finding'))
            for finding in review.get('findings', []):
                finding_id = finding.get('id') or digest(finding)
                self.db.execute('INSERT OR REPLACE INTO findings VALUES(?,?,?,?)',
                                (run, finding_id, 'unresolved', encoded(finding)))
            if review.get('fingerprint') != state['fingerprint'] or review.get('findings') != []:
                raise Incomplete('independent review is missing, stale, or has unresolved findings')
            resolutions = review.get('resolutions')
            if not isinstance(resolutions, list):
                raise Incomplete('independent finding dispositions are missing')
            ids = [item.get('id') for item in resolutions]
            required = {row['id'] for row in self.db.execute('SELECT id FROM findings WHERE run=?', (run,))}
            if len(ids) != len(set(ids)) or set(ids) != required or any(
                item.get('status') not in ('resolved', 'not_a_defect') or
                len(item.get('evidence', '').strip()) < 20 for item in resolutions):
                raise Incomplete('each prior finding needs one evidenced final disposition')
            for item in resolutions:
                self.db.execute('UPDATE findings SET status=?,evidence=? WHERE run=? AND id=?',
                                (item['status'], item['evidence'], run, item['id']))
            self.db.execute('UPDATE runs SET review=? WHERE id=?', (encoded(review), run))
            self.event(run, review='accepted', fingerprint=state['fingerprint'])

    def verify(self, run, workspace, phase):
        state = self.current(run)
        root = Path(workspace).resolve(strict=True)
        if self.fingerprint(root) != state['fingerprint']:
            raise Incomplete('verification checkout does not match the reviewed candidate')
        environment = verification_environment(root, self.environment)
        for check in self.checks:
            state = self.current(run)
            cwd = (root / check.directory).resolve(strict=True)
            if not cwd.is_relative_to(root):
                raise Incomplete('verification working directory escapes its checkout')
            argv = list(self.launcher(root, cwd, list(check.argv), environment))
            options = {'deadline': state['deadline']} if self.process_factory else {}
            process = (self.process_factory or subprocess.Popen)(argv, cwd=cwd, env=environment, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, stdin=subprocess.PIPE if check.input is not None else None,
                                       text=True, start_new_session=True, **options)
            try:
                output, _ = process.communicate(input=check.input, timeout=max(0, state['deadline'] - time.time()))
            except BaseException:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=2)
                except ProcessLookupError:
                    pass
                raise
            evidence = {'argv': list(check.argv), 'directory': check.directory,
                        'exit_code': process.returncode, 'output': output, 'tmpdir': environment['TMPDIR']}
            self.event(run, check=check.name, phase=phase, fingerprint=state['fingerprint'], evidence=evidence)
            self.db.execute('INSERT OR REPLACE INTO checks VALUES(?,?,?,?,?)',
                            (run, phase, check.name, state['fingerprint'], encoded(evidence)))
            if process.returncode:
                raise Incomplete('required check failed: ' + check.name)
            self.current(run)
            if self.fingerprint(root) != state['fingerprint']:
                raise Incomplete('source changed during verification')

    def effect(self, run, step):
        state = self.current(run)
        request = encoded(step.request)
        row = self.db.execute('SELECT * FROM effects WHERE run=? AND name=?', (run, step.name)).fetchone()
        if row is not None and row['request'] != request:
            raise Incomplete('delivery intent changed while resuming')
        if row is None:
            self.db.execute('INSERT INTO effects VALUES(?,?,?,NULL)', (run, step.name, request))
            self.event(run, effect=step.name, state='intent')
        self.checkpoint(step.name + ':intent')
        key = digest([run, step.name, step.request])
        observed = step.inspect(key, state['deadline'])
        self.current(run)
        if observed is None:
            if row is not None and row['result'] is not None:
                raise Incomplete('a recorded delivery result disappeared; refusing to recreate it silently')
            if row is not None and not step.retry_safe:
                raise Incomplete('delivery outcome is unknown; adapter must support idempotent retry')
            step.apply(key, state['deadline'])
            self.checkpoint(step.name + ':applied')
            self.current(run)
            observed = step.inspect(key, state['deadline'])
            self.current(run)
        if observed is None or not step.accepts(observed, step.request):
            raise Incomplete('delivery result is absent or does not match intent: ' + step.name)
        if row is not None and row['result'] is not None and encoded(observed) != row['result']:
            raise Incomplete('delivery result differs from its recorded receipt')
        self.checkpoint(step.name + ':observed')
        self.db.execute('UPDATE effects SET result=? WHERE run=? AND name=?', (encoded(observed), run, step.name))
        self.event(run, effect=step.name, state='confirmed')
        self.checkpoint(step.name + ':recorded')

    def deliver(self, run, steps, delivered):
        with self.locked():
            state = self.current(run)
            plan = encoded([(step.name, step.request, step.retry_safe) for step in steps])
            if not steps or len({s.name for s in steps}) != len(steps):
                raise Incomplete('delivery effects must be nonempty and uniquely named')
            if state['plan'] is not None and state['plan'] != plan:
                raise Incomplete('delivery plan changed while resuming')
            if state['review'] is None:
                raise Incomplete('independent review is required before delivery')
            target = str(Path(delivered).resolve())
            if state['delivered'] is not None and state['delivered'] != target:
                raise Incomplete('delivery checkout changed while resuming')
            self.db.execute('UPDATE runs SET plan=?,status=?,reason=NULL,delivered=? WHERE id=?',
                            (plan, 'running', target, run))
            try:
                self.verify(run, state['workspace'], 'candidate')
                for step in steps:
                    self.effect(run, step)
                self.verify(run, delivered, 'delivered')
                self.checkpoint('completion:verified')
                self.current(run)
                self.db.execute('UPDATE runs SET status=?,reason=NULL,delivered=? WHERE id=?',
                                ('complete', str(Path(delivered).resolve()), run))
                if state['status'] != 'complete':
                    self.event(run, status='complete', fingerprint=state['fingerprint'])
                return self.state(run)
            except Exception as error:
                self.db.execute('UPDATE runs SET status=?,reason=? WHERE id=?', ('incomplete', str(error), run))
                self.event(run, status='incomplete', reason=str(error))
                raise
