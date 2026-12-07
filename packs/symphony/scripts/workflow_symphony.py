# Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License).
"""Persistent five-stage host for Symphony's existing local GraphQL tool protocol."""
from contextlib import contextmanager
import fcntl
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import threading
import time

from workflow_controller import Incomplete, encoded


class SymphonyHost:
    def __init__(self, factory, run, workspace, delivered, reviewer, effects, deadline,
                 title='Configured workflow', description='Complete the authorized local workflow.', *, validate_stage,
                 peer_reviewer=None, review_accepted=None):
        self.factory, self.run = factory, run
        self.workspace, self.delivered = Path(workspace).resolve(), Path(delivered).resolve()
        self.reviewer, self.effects = reviewer, effects
        self.validate_stage = validate_stage
        self.peer_reviewer, self.review_accepted = peer_reviewer, review_accepted
        self.title, self.description = title, description
        self.thread = None
        controller = factory()
        self.path = controller.path
        try:
            if (self.path.is_relative_to(self.workspace) or self.path.is_relative_to(self.delivered) or
                    self.workspace.is_relative_to(self.delivered) or self.delivered.is_relative_to(self.workspace)):
                raise Incomplete('host journal and both checkouts must be separate')
            controller.db.execute('''CREATE TABLE IF NOT EXISTS workflow (
                run TEXT PRIMARY KEY, stage TEXT, pending TEXT, attempt INTEGER, error TEXT, feedback TEXT)''')
            if controller.db.execute('SELECT 1 FROM runs WHERE id=?', (run,)).fetchone() is None:
                controller.create(run, self.workspace, controller.fingerprint(self.workspace), deadline)
            elif controller.state(run)['workspace'] != str(self.workspace):
                raise Incomplete('restart workspace differs from the stored run')
            controller.db.execute('INSERT OR IGNORE INTO workflow VALUES(?,NULL,NULL,0,NULL,NULL)', (run,))
        finally:
            controller.close()

    @contextmanager
    def job_lock(self):
        with self.path.with_suffix('.host.lock').open('a') as stream:
            try: fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error: raise Incomplete('host verification is active') from error
            try: yield
            finally: fcntl.flock(stream, fcntl.LOCK_UN)

    def status(self):
        controller = self.factory()
        try:
            run = controller.state(self.run)
            row = dict(controller.db.execute('SELECT * FROM workflow WHERE run=?', (self.run,)).fetchone())
            done = run['status'] == 'complete'
            failures=[]
            for check in controller.db.execute('SELECT * FROM checks WHERE run=? AND fingerprint=?',(self.run,run['fingerprint'])):
                evidence=json.loads(check['evidence'])
                if evidence['exit_code']:
                    failures.append({'phase':check['phase'],'name':check['name'],
                                     'exit_code':evidence['exit_code'],'output':evidence['output']})
            return {'ticket': self.run, 'stage': 'discharge' if done else row['stage'],
                    'status': 'complete' if done else 'checking' if row['pending'] else 'repair required' if row['error'] else 'ready',
                    'pending': None if done else row['pending'], 'error': row['error'],
                    'deadline': run['deadline'], 'fingerprint': run['fingerprint'],
                    'state': 'Delivered' if done else 'Todo' if row['stage'] is None else 'In Progress',
                    'latest_feedback': json.loads(row['feedback']) if row['feedback'] else None,
                    'verification_failures': failures,
                    'created_followups': 0, 'delivered': run['delivered']}
        finally: controller.close()

    def response(self, status, message):
        return {'status': status, 'stage': self.status()['stage'], 'message': message}

    def request(self, stage, note=''):
        if self.status()['status'] == 'complete':
            return self.response('accepted', 'Verified local delivery is complete.')
        try:
            with self.job_lock():
                controller = self.factory()
                try:
                    row = controller.db.execute('SELECT * FROM workflow WHERE run=?', (self.run,)).fetchone()
                    if row['pending']:
                        return self.response('checking', 'Host verification is active; no user action is needed.')
                    allowed = {'triage': [None], 'operate': ['triage'], 'post-op': ['operate', 'post-op', 'peer-review'],
                               'peer-review': ['post-op'], 'discharge': ['peer-review']}
                    if stage not in allowed or row['stage'] not in allowed[stage]:
                        return self.response('rejected', 'Invalid stage order; inspect trialStatus.')
                    if time.time() >= controller.state(self.run)['deadline']:
                        return self.response('rejected', 'Recorded run budget exhausted; restart does not extend it.')
                    controller.db.execute('UPDATE workflow SET pending=?,attempt=attempt+1,error=NULL WHERE run=?', (stage, self.run))
                    controller.event(self.run, requested_stage=stage, note=str(note)[:2000])
                finally: controller.close()
            self.resume()
            return self.response('checking', 'Host work started; poll trialStatus. No user action is needed.')
        except Incomplete as error:
            return self.response('checking', str(error))

    def resume(self):
        """Start a persisted pending operation; never create a fresh run or deadline."""
        if self.status()['status'] == 'complete': return
        if self.thread is not None and self.thread.is_alive(): return
        if self.status()['pending']:
            self.thread = threading.Thread(target=self.run_pending, daemon=True)
            self.thread.start()

    def run_pending(self):
        try:
            with self.job_lock():
                controller = self.factory()
                try:
                    row = controller.db.execute('SELECT * FROM workflow WHERE run=?', (self.run,)).fetchone()
                    stage = row['pending']
                    if stage is None: return
                    if time.time() >= controller.state(self.run)['deadline']:
                        raise Incomplete('recorded run budget exhausted')
                    if stage in ('triage', 'operate', 'post-op'):
                        # Trusted host adapter validates real stage evidence, not worker narrative alone.
                        if self.validate_stage(stage, self.workspace, self.run) is not True:
                            raise Incomplete('stage evidence is incomplete: ' + stage)
                    if stage in ('operate', 'post-op'):
                        controller.adopt_candidate(self.run, controller.fingerprint(self.workspace))
                        controller.verify(self.run, self.workspace, stage)
                    if stage == 'post-op':
                        state = controller.current(self.run)
                        prior = [dict(x) for x in controller.db.execute('SELECT * FROM findings WHERE run=?', (self.run,))]
                        report = self.reviewer(self.workspace, prior, state['deadline'], f'{self.run}:review:{row["attempt"]}')
                        controller.db.execute('UPDATE workflow SET feedback=? WHERE run=?', (encoded(report), self.run))
                        controller.approve_review(self.run, report)
                        if self.review_accepted is not None:
                            self.review_accepted(report)
                    if stage == 'peer-review':
                        if controller.current(self.run)['review'] is None:
                            raise Incomplete('mandatory post-op review is incomplete')
                        if self.peer_reviewer is not None:
                            state = controller.current(self.run)
                            prior = [dict(x) for x in controller.db.execute('SELECT * FROM findings WHERE run=?', (self.run,))]
                            report = self.peer_reviewer(self.workspace, prior, state['deadline'], f'{self.run}:peer:{row["attempt"]}')
                            controller.db.execute('UPDATE workflow SET feedback=? WHERE run=?', (encoded(report), self.run))
                            controller.approve_review(self.run, report)
                            if self.review_accepted is not None:
                                self.review_accepted(report)
                    if stage == 'discharge':
                        controller.deliver(self.run, self.effects(), self.delivered)
                    controller.db.execute('UPDATE workflow SET stage=?,pending=NULL,error=NULL WHERE run=?', (stage, self.run))
                    controller.event(self.run, accepted_stage=stage)
                except Exception as error:
                    message = ('delivery dependency failed: ' if stage == 'discharge' else '') + str(error)
                    controller.db.execute('UPDATE workflow SET pending=NULL,error=? WHERE run=?', (message, self.run))
                    controller.event(self.run, host_error=message)
                finally: controller.close()
        except Incomplete:
            # Another host owns the same durable job. Leave its pending intent intact.
            return

    def issue(self):
        state = self.status()
        return {'id': self.run, 'identifier': self.run, 'title': self.title, 'description': self.description,
                'priority': 1, 'state': {'name': state['state']}, 'branchName': 'workflow/' + self.run.lower(),
                'url': 'http://127.0.0.1/local/' + self.run, 'labels': {'nodes': [{'name': 'local-workflow'}]},
                'inverseRelations': {'nodes': []}, 'assignee': None,
                'createdAt': '2026-01-01T00:00:00Z', 'updatedAt': '2026-01-01T00:00:00Z'}

    def graphql(self, payload):
        query, variables = payload.get('query', ''), payload.get('variables') or {}
        if 'trialStage' in query:
            return {'data': {'trialStage': self.request(variables.get('stage'), variables.get('note', ''))}}
        if 'trialStatus' in query: return {'data': {'trialStatus': self.status()}}
        if 'mutation' in query: return {'errors': [{'message': 'Only the restricted workflow-stage mutation is supported.'}]}
        if 'issues' in query:
            issue = self.issue()
            match = (not variables.get('ids') or self.run in variables['ids']) and (
                not variables.get('stateNames') or issue['state']['name'] in variables['stateNames'])
            return {'data': {'issues': {'nodes': [issue] if match else [], 'pageInfo': {'hasNextPage': False, 'endCursor': None}}}}
        if 'issue(' in query: return {'data': {'issue': self.issue()}}
        return {'errors': [{'message': 'Unsupported local query.'}]}

    def server(self, token, port=0):
        import hmac
        if not isinstance(token, str) or len(token) < 32:
            raise Incomplete('local endpoint requires a host-generated capability token of at least 32 characters')
        host = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_): pass
            def do_POST(self):
                if not hmac.compare_digest(self.headers.get('Authorization', ''), 'Bearer ' + token):
                    self.send_error(403)
                    return
                try:
                    size = int(self.headers.get('Content-Length', 0))
                    if size < 1 or size > 65536: raise ValueError('request too large')
                    result = host.graphql(json.loads(self.rfile.read(size)))
                except Exception as error:
                    result = {'errors': [{'message': str(error)}]}
                data = json.dumps(result).encode()
                self.send_response(200); self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data))); self.end_headers(); self.wfile.write(data)
        self.resume()
        return HTTPServer(('127.0.0.1', port), Handler)
