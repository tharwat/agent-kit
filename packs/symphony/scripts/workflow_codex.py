# Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License).
"""Built-in restricted Codex runtime, durable review requests and Symphony protocol bridge."""
import json
from contextlib import contextmanager
import math
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import threading
import time

from workflow_controller import Incomplete, codex_sandbox_command, digest, verification_environment
from workflow_workspace import execute, host_environment, stop
from workflow_process import GuardedProcess


DISABLED = ('apps', 'plugins', 'hooks', 'computer_use', 'browser_use', 'browser_use_external',
            'multi_agent', 'shell_snapshot')
FINDING = {'type': 'object', 'additionalProperties': False,
           'properties': {key: {'type': 'string'} for key in ('id', 'file', 'trigger', 'wrong', 'expected', 'origin')},
           'required': ['id', 'file', 'trigger', 'wrong', 'expected', 'origin']}
RESOLUTION = {'type': 'object', 'additionalProperties': False,
              'properties': {'id': {'type': 'string'}, 'status': {'type': 'string', 'enum': ['resolved', 'not_a_defect', 'unresolved']},
                             'evidence': {'type': 'string'}}, 'required': ['id', 'status', 'evidence']}
REVIEW_SCHEMA = {'type': 'object', 'additionalProperties': False,
                'properties': {'findings': {'type': 'array', 'items': FINDING},
                               'resolutions': {'type': 'array', 'items': RESOLUTION},
                               'vectors': {'type': 'array', 'items': {'type': 'string'}}},
                'required': ['findings', 'resolutions', 'vectors']}
CONTRACT_SCHEMA = dict(REVIEW_SCHEMA, properties=dict(REVIEW_SCHEMA['properties'],
    plan_status={'type': 'string', 'enum': ['ready', 'revise']},
    plan_issues={'type': 'array', 'items': {'type': 'string'}}),
    required=[*REVIEW_SCHEMA['required'], 'plan_status', 'plan_issues'])


def configuration_metadata(path=None):
    """Read only model/effort/server names; never forward transports, credentials or hooks."""
    try:
        import tomllib
    except ImportError as error:
        raise Incomplete('the restricted Codex runtime requires Python 3.11 or later') from error
    target = Path(path) if path is not None else Path.home() / '.codex/config.toml'
    data = tomllib.loads(target.read_text()) if target.is_file() else {}
    result = {key: data[key] for key in ('model', 'model_reasoning_effort') if isinstance(data.get(key), str)}
    names = sorted(data.get('mcp_servers', {}))
    if any(not re.fullmatch(r'[A-Za-z0-9_-]+', name) for name in names):
        raise Incomplete('unsupported inherited server name; cannot safely disable its configuration')
    result['servers'] = names
    return result


class Budget:
    """One host ledger bounds launches/turns across every restart, including failed requests."""
    def __init__(self, database, deadline, max_sessions, max_turns):
        self.path, self.deadline = Path(database), deadline
        self.max_sessions, self.max_turns = max_sessions, max_turns
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS model_requests (
              key TEXT PRIMARY KEY, kind TEXT, status TEXT, directory TEXT, thread TEXT, turns INTEGER DEFAULT 0);
              CREATE TABLE IF NOT EXISTS model_events (sequence INTEGER PRIMARY KEY, key TEXT, event TEXT);
              CREATE TABLE IF NOT EXISTS budget_policy (id INTEGER PRIMARY KEY, deadline REAL, sessions INTEGER, turns INTEGER);''')
            if (not isinstance(deadline, (int, float)) or not math.isfinite(deadline) or
                    not isinstance(max_sessions, int) or max_sessions <= 0 or
                    not isinstance(max_turns, int) or max_turns <= 0):
                raise Incomplete('run budgets must have a finite deadline and positive session/turn limits')
            row = db.execute('SELECT deadline,sessions,turns FROM budget_policy WHERE id=1').fetchone()
            if row and tuple(row) != (deadline, max_sessions, max_turns):
                raise Incomplete('recorded model budget cannot change on resume')
            db.execute('INSERT OR IGNORE INTO budget_policy VALUES(1,?,?,?)', (deadline, max_sessions, max_turns))

    @contextmanager
    def connect(self):
        result = sqlite3.connect(self.path, timeout=5)
        result.row_factory = sqlite3.Row
        try:
            with result:
                yield result
        finally:
            result.close()

    def remaining(self):
        seconds = self.deadline - time.time()
        if seconds <= 0:
            raise Incomplete('recorded run budget exhausted')
        return seconds

    def claim(self, key, kind, directory):
        self.remaining()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM model_requests WHERE key=?', (key,)).fetchone()
            if row:
                return dict(row), False
            count = db.execute('SELECT COUNT(*) FROM model_requests').fetchone()[0]
            if count >= self.max_sessions:
                raise Incomplete('authorized model-session budget exhausted')
            db.execute('INSERT INTO model_requests(key,kind,status,directory) VALUES(?,?,?,?)',
                       (key, kind, 'intent', str(directory)))
            return dict(db.execute('SELECT * FROM model_requests WHERE key=?', (key,)).fetchone()), True

    def update(self, key, *, status=None, thread=None):
        with self.connect() as db:
            if status is not None:
                db.execute('UPDATE model_requests SET status=? WHERE key=?', (status, key))
            if thread is not None:
                db.execute('UPDATE model_requests SET thread=? WHERE key=?', (thread, key))

    def turn(self, key):
        self.remaining()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            total = db.execute('SELECT COALESCE(SUM(turns),0) FROM model_requests').fetchone()[0]
            if total >= self.max_turns:
                raise Incomplete('authorized model-turn budget exhausted')
            db.execute('UPDATE model_requests SET turns=turns+1,status=? WHERE key=?', ('running', key))

    def event(self, key, event):
        with self.connect() as db:
            db.execute('INSERT INTO model_events(key,event) VALUES(?,?)', (key, json.dumps(event)))

    def summary(self):
        with self.connect() as db:
            requests = [dict(row) for row in db.execute('SELECT key,kind,status,thread,turns FROM model_requests')]
            latest = {}
            review_usage = []
            for row in db.execute('SELECT key,event FROM model_events ORDER BY sequence'):
                event = json.loads(row['event'])
                if event.get('method') == 'thread/tokenUsage/updated':
                    latest[row['key']] = event.get('params', {}).get('tokenUsage', {}).get('total')
                if event.get('type') == 'turn.completed' and isinstance(event.get('usage'), dict):
                    review_usage.append({'request': row['key'], 'usage': event['usage']})
        return {'requests': requests, 'latest_cumulative_usage': latest,
                'reported_review_turn_usage': review_usage,
                'usage_scope': 'observed runtime events; missing events are unknown, not zero',
                'session_limit': self.max_sessions, 'turn_limit': self.max_turns,
                'deadline': self.deadline, 'dollar_cost': None}


class Runtime:
    def __init__(self, settings, budget):
        self.settings, self.budget = settings, budget
        self.workspace = Path(settings['workspace']).resolve()
        self.control = Path(settings['control']).resolve()
        if self.control.is_relative_to(self.workspace):
            raise Incomplete('runtime control directory must be outside the worker checkout')

    def environment(self, workspace=None):
        root = Path(workspace or self.workspace).resolve()
        environment = {key: value for key, value in host_environment().items()
                       if key in ('HOME', 'USER', 'LOGNAME', 'LANG', 'LC_ALL')}
        environment.update(PATH=self.settings['path'], PYTHONDONTWRITEBYTECODE='1', NO_COLOR='1',
                           OPENSSL_CONF='/dev/null', GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1',
                           npm_config_offline='true', npm_config_update_notifier='false',
                           npm_config_userconfig='/dev/null', npm_config_globalconfig='/dev/null')
        environment.update(self.settings.get('test_environment', {}))
        bins = [str(root / entry['destination'] / 'bin') for entry in self.settings.get('dependencies', [])
                if Path(entry['destination']).name in ('.venv', 'venv')]
        if bins:
            environment['PATH'] = os.pathsep.join([*bins, environment['PATH']])
        return verification_environment(root, environment)

    def overrides(self, workspace=None):
        root = Path(workspace or self.workspace).resolve()
        env = self.environment(root)
        overrides = {key: value for key, value in self.settings['metadata'].items()
                     if key in ('model', 'model_reasoning_effort')}
        if self.settings.get('model'):
            overrides['model'] = self.settings['model']
        if self.settings.get('reasoning_effort'):
            overrides['model_reasoning_effort'] = self.settings['reasoning_effort']
        overrides.update({'mcp_servers': {}, 'default_permissions': 'kit_worker', 'web_search': 'disabled',
                          'shell_environment_policy.inherit': 'none',
                          'shell_environment_policy.set': {key: value for key, value in env.items()
                                                           if key not in ('HOME', 'USER', 'LOGNAME')}})
        overrides.update({'features.' + name: False for name in DISABLED})
        for name in self.settings['metadata']['servers']:
            overrides['mcp_servers.' + name + '.enabled'] = False
        for profile, access in (('kit_worker', 'write'), ('kit_review', 'read')):
            rules = {':root': 'deny', ':minimal': 'read', ':tmpdir': access, ':slash_tmp': 'deny'}
            rules.update({path: 'read' for path in self.settings['tool_roots']})
            for entry in self.settings.get('dependencies', []):
                rules[entry['source']] = 'read'
                rules[str(root / entry['destination'])] = 'read'
                rules.update({path: 'deny' for path in entry['denied']})
            for protected in [self.control, *self.settings.get('host_roots', [])]:
                rules[str(Path(protected).resolve())] = 'deny'
            rules[':workspace_roots'] = {'.': access}
            # Source-control metadata and workflow inputs have a single trusted host writer.
            for path in self.settings.get('protected', []):
                rules[str(root / path)] = 'read'
            rules[str(root / '.git')] = 'read'
            overrides.update({'permissions.' + profile + '.extends': ':workspace' if access == 'write' else ':read-only',
                              'permissions.' + profile + '.filesystem': rules,
                              'permissions.' + profile + '.network.enabled': False})
        return overrides

    def arguments(self, workspace=None):
        args = [self.settings['codex'], '--no-daemon']
        for key, value in self.overrides(workspace).items():
            if key != 'mcp_servers':
                args += ['-c', key + '=' + toml_value(value)]
        args += ['-c', 'mcp_servers={}']
        return args

    def launcher(self, root, cwd, argv, environment):
        root, cwd = Path(root).resolve(), Path(cwd).resolve()
        if not cwd.is_relative_to(root):
            raise Incomplete('verification directory leaves its isolated source')
        command = list(argv)
        if cwd != root:
            # --cd binds the native workspace root; preserve that boundary while entering the
            # package directory inside it. The CLI otherwise resets the child's cwd to root.
            command = [self.settings.get('python', sys.executable), '-B', '-c',
                       'import os,sys;os.chdir(sys.argv[1]);os.execvpe(sys.argv[2],sys.argv[2:],os.environ)',
                       str(cwd), *command]
        return codex_sandbox_command(self.arguments(root), 'kit_worker', root, command, environment)

    def review(self, workspace, prior, deadline, key, *, contract='', mode='final'):
        before = self.settings['fingerprint'](Path(workspace))
        identity = digest([key, before, contract, mode])
        directory = self.control / 'reviews' / identity
        directory.mkdir(parents=True, exist_ok=True)
        row, fresh = self.budget.claim(identity, 'review-' + mode, directory)
        output, result = directory / 'output.json', directory / 'accepted.json'
        if result.is_file():
            return json.loads(result.read_text())
        exit_record = directory / 'exit.json'
        already_finished = exit_record.is_file() and json.loads(exit_record.read_text()).get('exit_code') == 0
        if not fresh and not already_finished and not row.get('thread'):
            raise Incomplete('independent review was interrupted before its session identity was saved; reconciliation required')
        if not already_finished:
            schema = directory / 'schema.json'
            schema.write_text(json.dumps(CONTRACT_SCHEMA if mode == 'contract' else REVIEW_SCHEMA))
            prompt = ('REVIEW ONLY. You are independent of the implementer. Do not edit source or propose patches. '
                      'Inspect the ticket, contract, source and callers. Report only concrete wrong behavior: '
                      'id, file/line, trigger, wrong outcome, expected outcome and origin. Include discovered existing '
                      'bugs; a separate tracker ticket is not repair. Disprove false reports with concrete evidence. '
                      'For EVERY prior finding return one resolution with repair/test or disproof evidence. '
                      'Unresolved real defects must also remain in findings. No speculative safeguards or style findings. '
                      'Trace retained state through failure then recovery, repeated or sibling actions, and another '
                      'writer changing the same record. Inspect the actual reader after each transition: current '
                      'status follows authoritative state. Retained status, errors and guidance are current by '
                      'default and must retire or update when their condition ends. A history exception requires '
                      'an explicit request or existing project policy plus unmistakable past-event presentation; '
                      'a proposed plan, implementation comment or new test cannot establish that intent. Duration, '
                      'persistence and manual-dismiss rules do not authorize retaining a resolved failure as history. '
                      'Past tense or action/target wording does not change the reported retention outcome. Require '
                      'history authority that explicitly covers retention after authoritative resolution; otherwise '
                      'prove retirement or update after same-subject success and independent resolution, preserving '
                      'unrelated and unresolved records. A counterfactual removing recovery cleanup must fail; '
                      'retained wording or a test asserting retention is not disproof. Existing stores and helpers '
                      'do not exempt changed writes from lifecycle proof. '
                      'Return vectors (specific hostile inputs and expected results) for a pre-code contract review; '
                      'return [] for vectors on a final-code review.\nMode: ' + mode + '\nContract:\n' + contract +
                      '\nPrior findings:\n' + json.dumps(prior))
            if mode == 'contract':
                prompt = ('PRE-CODE PLAN REVIEW. Read only. Review the original request, proposed acceptance/proof '
                          'and affected callers for concrete omissions or contradictions. Return plan_status ready '
                          'when the plan owns the requested behavior and every retained reported defect with a '
                          'specific repair/disproof oracle; otherwise return revise and actionable plan_issues. '
                          'A ready plan can still have baseline code defects: implementation comes after this gate. '
                          'Report those defects in findings with exact trigger, wrong/expected outcome, location '
                          'and origin. Keep their ids stable when already reported. Do not claim a code defect '
                          'resolved merely because its repair is planned. Final code review will require actual '
                          'repair/disproof. The requested feature being absent from baseline is the work to do. '
                          'Review lifecycle coverage for new or changed writes even through existing stores or '
                          'helpers. A lifecycles_none reason based only on reuse is insufficient. Require concrete '
                          'proof for applicable failure-to-recovery transitions, repeated or sibling actions, and '
                          'another writer changing the record. Retained status, errors and guidance are current '
                          'by default and retire or update when their condition ends. Require an explicit request '
                          'or existing project policy and unmistakable past-event presentation for a history '
                          'exception; the proposed plan, a comment or a new test cannot establish that intent. '
                          'Duration, persistence and manual-dismiss rules are not authority to retain a resolved '
                          'failure. History authority must explicitly cover retention after authoritative resolution. '
                          'Past tense or action/target wording alone does not change the reported retention outcome. '
                          'Otherwise require same-subject success and independent resolution to retire or update the '
                          'record, preserving unrelated and unresolved records. Include a counterfactual that fails '
                          'when recovery cleanup is removed; a test asserting retention is not disproof. '
                          'Use this default without another owner question; retain the existing representation '
                          'when it suffices. '
                          'Supply brief hostile input/expected-result vectors for the affected behavior. '
                          'plan_issues must be empty for ready. This is plan approval, never final-code approval.\n'
                          'Original request, plan and proof:\n' + contract + '\nPrior reports:\n' + json.dumps(prior))
            args = self.arguments(workspace) + ['-c', 'default_permissions="kit_review"', 'exec', '-C', str(workspace)]
            if not fresh:
                args += ['resume']
            args += ['--ignore-user-config', '--ignore-rules', '--json', '--skip-git-repo-check',
                     '--output-schema', str(schema), '-o', str(output)]
            if not fresh:
                args += [row['thread'], 'Continue the interrupted independent review on the same source. ' + prompt]
            else:
                args += [prompt]
            self.budget.turn(identity)
            with (directory / 'diagnostic.log').open('ab') as diagnostic, (directory / 'events.jsonl').open('ab') as events:
                process = GuardedProcess(args, deadline=min(deadline, self.budget.deadline), cwd=workspace,
                    env=self.environment(workspace), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=diagnostic)
                timer = threading.Timer(max(0, min(deadline, self.budget.deadline) - time.time()), stop, [process])
                timer.start()
                try:
                    for line in process.stdout:
                        events.write(line)
                        events.flush()
                        try:
                            event = json.loads(line)
                            self.budget.event(identity, event)
                            if event.get('type') == 'thread.started' and event.get('thread_id'):
                                self.budget.update(identity, thread=event['thread_id'])
                        except (ValueError, TypeError):
                            pass
                    process.wait(timeout=max(0.1, min(deadline, self.budget.deadline) - time.time()))
                except BaseException:
                    stop(process)
                    raise
                finally:
                    timer.cancel()
                    timer.join(timeout=5)
                    process.stdout.close()
            exit_record.write_text(json.dumps({'exit_code': process.returncode}))
            if process.returncode:
                self.budget.update(identity, status='failed')
                raise Incomplete('independent review failed; see its host-owned diagnostic log')
        try:
            report = json.loads(output.read_text())
        except (OSError, ValueError) as error:
            raise Incomplete('independent review output is missing or partial') from error
        if (not isinstance(report, dict) or not isinstance(report.get('findings'), list) or
                not isinstance(report.get('resolutions'), list) or not isinstance(report.get('vectors'), list)):
            raise Incomplete('independent review output is incomplete')
        for finding in report['findings']:
            if (not isinstance(finding, dict) or set(finding) != set(FINDING['required']) or
                    any(not isinstance(finding[name], str) or not finding[name].strip() for name in FINDING['required'])):
                raise Incomplete('independent review finding is incomplete')
        for resolution in report['resolutions']:
            if (not isinstance(resolution, dict) or set(resolution) != set(RESOLUTION['required']) or
                    not isinstance(resolution['id'], str) or not resolution['id'].strip() or
                    resolution['status'] not in ('resolved', 'not_a_defect', 'unresolved') or
                    not isinstance(resolution['evidence'], str) or len(resolution['evidence'].strip()) < 20):
                raise Incomplete('independent review resolution lacks a concrete disposition and evidence')
        if any(not isinstance(vector, str) or not vector.strip() for vector in report['vectors']):
            raise Incomplete('independent review vector is incomplete')
        if mode == 'contract':
            if (report.get('plan_status') not in ('ready', 'revise') or not isinstance(report.get('plan_issues'), list) or
                    any(not isinstance(issue, str) or not issue.strip() for issue in report['plan_issues']) or
                    (report['plan_status'] == 'ready' and report['plan_issues']) or
                    (report['plan_status'] == 'revise' and not report['plan_issues'])):
                raise Incomplete('independent plan review lacks an explicit readiness decision and actionable issues')
        if self.settings['fingerprint'](Path(workspace)) != before:
            raise Incomplete('source changed during independent review')
        report['fingerprint'] = before
        report['review_mode'] = mode
        result.write_text(json.dumps(report))
        self.budget.update(identity, status='complete')
        return report


def toml_value(value):
    if isinstance(value, dict):
        return '{' + ','.join(json.dumps(key) + '=' + toml_value(item) for key, item in value.items()) + '}'
    return json.dumps(value)


def proxy(config_path):
    """Persist thread identity and translate Symphony's legacy sandbox fields, never its tools."""
    settings = json.loads(Path(config_path).read_text())
    budget = Budget(settings['budget_database'], settings['deadline'], settings['max_sessions'], settings['max_turns'])
    runtime = Runtime(settings, budget)
    row, fresh = budget.claim(settings['worker_key'], 'implementation', Path(config_path).parent)
    if not fresh and not row.get('thread'):
        raise Incomplete('implementation start was interrupted before its session identity was saved; reconciliation required')
    process = GuardedProcess(runtime.arguments() + ['app-server'], deadline=settings.get('execution_deadline', settings['deadline']),
                             env=runtime.environment(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=sys.stderr, text=True, bufsize=1)
    pending_threads = set()
    failure = []

    def forward():
        try:
            for line in sys.stdin:
                budget.remaining()
                if time.time() >= settings.get('execution_deadline', settings['deadline']):
                    raise Incomplete('ticket execution deadline exhausted')
                message = json.loads(line)
                method = message.get('method')
                if method in ('thread/start', 'thread/resume', 'turn/start'):
                    params = message.setdefault('params', {})
                    params.pop('sandbox', None)
                    params.pop('sandboxPolicy', None)
                    params['permissions'] = 'kit_worker'
                    if method == 'thread/start':
                        params['config'] = runtime.overrides()
                        if row.get('thread'):
                            message['method'] = 'thread/resume'
                            params['threadId'] = row['thread']
                        pending_threads.add(message.get('id'))
                    elif method == 'turn/start':
                        budget.turn(settings['worker_key'])
                process.stdin.write(json.dumps(message) + '\n')
                process.stdin.flush()
        except BaseException as error:
            failure.append(str(error))
            process.terminate()
        finally:
            try:
                process.stdin.close()
            except OSError:
                pass
            if process.poll() is None:
                process.terminate()

    forwarding = threading.Thread(target=forward, daemon=True)
    forwarding.start()
    try:
        for line in process.stdout:
            message = json.loads(line)
            if message.get('id') in pending_threads:
                thread = message.get('result', {}).get('thread', {}).get('id')
                if thread:
                    row['thread'] = thread
                    budget.update(settings['worker_key'], thread=thread)
            if message.get('method') in ('thread/tokenUsage/updated', 'turn/completed', 'turn/failed'):
                budget.event(settings['worker_key'], message)
                if message.get('method') == 'turn/completed':
                    budget.update(settings['worker_key'], status='idle')
            sys.stdout.write(line)
            sys.stdout.flush()
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)
    if failure:
        raise Incomplete(failure[0])
    return process.returncode
