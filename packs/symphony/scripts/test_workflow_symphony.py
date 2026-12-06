# Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License).
"""Exercise the stage adapter using durable local providers and independent fixture reviews."""
import json
from http.client import HTTPConnection
import sys
sys.dont_write_bytecode = True
# In the kit tests core scripts live separately; installed modules share one directory.
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[3] / 'core/scripts'))
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
import threading
from unittest.mock import patch, Mock

from workflow_controller import Incomplete
from workflow_symphony import SymphonyHost
from test_workflow_controller import Fixture, fingerprint


class HostFixture:
    def __init__(self, directory, checkpoint=None, findings=None, runtime_fixture=False):
        self.root=Path(directory)
        folder='workspaces/LOCAL-1' if runtime_fixture else 'candidate'
        initial=Fixture(self.root,candidate_folder=folder);initial.controller.close()
        self.workspace=self.root/folder;self.delivered=self.root/'delivered'
        records=self.workspace/'.claude/state';records.mkdir(parents=True,exist_ok=True)
        for name in ['triage','operate','post-op']:(records/(name+'.md')).write_text('fixture stage evidence\n')
        def factory():return Fixture(self.root,checkpoint=checkpoint,candidate_folder=folder).controller
        def effects():
            fixture=Fixture(self.root,candidate_folder=folder);effect=fixture.effect();fixture.controller.close();return [effect]
        def reviewer(workspace,prior,deadline,key):
            count=self.root/'review-count.txt'
            count.write_text(str((int(count.read_text()) if count.exists() else 0)+1))
            return {'fingerprint':fingerprint(workspace),'findings':findings or [],'resolutions':[
                {'id':row['id'],'status':'resolved','evidence':'Independent fixture trace verifies the repaired behavior.'} for row in prior]}
        self.host=SymphonyHost(factory,'LOCAL-1',self.workspace,self.delivered,reviewer,effects,time.time()+180,
            validate_stage=lambda stage, workspace, ticket: (workspace/'.claude/state'/(stage+'.md')).is_file())

    def stage(self, stage):
        result=self.host.request(stage)
        if result['status']=='rejected':return result
        self.host.thread.join(timeout=10)
        if self.host.thread.is_alive():raise AssertionError('host job did not finish')
        return self.host.status()

    def ready(self):
        for stage in ['triage','operate','post-op','peer-review']:
            result=self.stage(stage)
            if result.get('error'):raise AssertionError(result)


class HostTests(unittest.TestCase):
    def setUp(self):
        self.temporary=tempfile.TemporaryDirectory();self.addCleanup(self.temporary.cleanup)
        self.fixture=HostFixture(self.temporary.name)

    def test_five_stages_reach_verified_delivery(self):
        f=self.fixture;f.ready()
        self.assertEqual(f.stage('discharge')['status'],'complete')
        self.assertEqual((f.root/'effect-count.txt').read_text(),'1')

    def test_original_budget_is_not_replaced_when_host_reopens(self):
        before=self.fixture.host.status()['deadline']
        reopened=HostFixture(self.temporary.name)
        self.assertEqual(reopened.host.status()['deadline'],before)

    def test_premature_discharge_and_arbitrary_mutations_are_rejected(self):
        self.assertEqual(self.fixture.stage('discharge')['status'],'rejected')
        self.assertIn('errors',self.fixture.host.graphql({'query':'mutation { issueCreate { id } }'}))

    def test_candidate_edits_before_postop_are_adopted_and_reviewed(self):
        f=self.fixture;f.stage('triage');f.stage('operate')
        (f.workspace/'source.txt').write_text('implemented source\n')
        result=f.stage('post-op')
        self.assertEqual(result['stage'],'post-op');self.assertIsNone(result['error'])
        f.stage('peer-review');self.assertEqual(f.stage('discharge')['status'],'complete')

    def test_failed_review_cannot_be_skipped_or_discarded_on_restart(self):
        f=HostFixture(self.temporary.name,findings=[{'id':'bug','trigger':'fixture wrong behavior'}])
        f.stage('triage');f.stage('operate');result=f.stage('post-op')
        self.assertEqual(result['status'],'repair required')
        self.assertEqual(f.stage('peer-review')['status'],'rejected')
        resumed=HostFixture(self.temporary.name)
        self.assertEqual(resumed.host.status()['stage'],'operate')
        self.assertEqual(resumed.stage('post-op')['stage'],'post-op')
        resumed.stage('peer-review');self.assertEqual(resumed.stage('discharge')['status'],'complete')

    def test_durable_pending_delivery_resumes_without_agent_or_new_effect(self):
        f=self.fixture;f.ready()
        controller=f.host.factory()
        controller.db.execute("UPDATE workflow SET pending='discharge' WHERE run='LOCAL-1'")
        controller.close()
        reopened=HostFixture(self.temporary.name);reopened.host.resume()
        reopened.host.thread.join(timeout=10)
        self.assertEqual(reopened.host.status()['status'],'complete')
        self.assertEqual((f.root/'effect-count.txt').read_text(),'1')

    def test_tracker_refuses_to_offer_delivered_ticket_for_more_agent_work(self):
        f=self.fixture;f.ready();f.stage('discharge')
        result=f.host.graphql({'query':'query { issues { nodes { id } } }','variables':{'stateNames':['Todo','In Progress']}})
        self.assertEqual(result['data']['issues']['nodes'],[])

    def test_invalid_stage_evidence_does_not_advance(self):
        self.fixture.host.validate_stage = lambda *args: False
        status = self.fixture.stage('triage')
        self.assertIsNone(status['stage'])
        self.assertIn('stage evidence is incomplete', status['error'])

    def test_status_tolerates_a_brief_host_commit_lock(self):
        controller = self.fixture.host.factory()
        controller.db.execute('BEGIN EXCLUSIVE')
        results = []
        def read():
            try: results.append(self.fixture.host.status())
            except Exception as error: results.append(error)
        thread = threading.Thread(target=read)
        thread.start()
        try:
            time.sleep(0.03)
        finally:
            controller.db.execute('COMMIT')
            controller.close()
            thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results[0]['status'], 'ready')

    def test_local_endpoint_requires_a_capability(self):
        with self.assertRaisesRegex(Incomplete, 'capability token'):
            self.fixture.host.server('short')
        with patch('workflow_symphony.HTTPServer') as server:
            self.fixture.host.server('a' * 40)
        handler_type = server.call_args.args[1]
        handler = handler_type.__new__(handler_type)
        handler.headers = {}
        handler.send_error = Mock()
        handler.do_POST()
        handler.send_error.assert_called_once_with(403)

    def test_loopback_protocol_checks_capability_and_rejects_arbitrary_mutations(self):
        server = self.fixture.host.server('a' * 40)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            connection = HTTPConnection(*server.server_address, timeout=3)
            try:
                payload = json.dumps({'query': 'query { trialStatus }'})
                connection.request('POST', '/', payload, {'Content-Type': 'application/json'})
                response = connection.getresponse()
                self.assertEqual(response.status, 403)
                response.read()
                headers = {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + 'a' * 40}
                connection.request('POST', '/', payload, headers)
                response = connection.getresponse()
                self.assertEqual(json.loads(response.read())['data']['trialStatus']['status'], 'ready')
                connection.request('POST', '/', json.dumps({'query': 'mutation { issueCreate { id } }'}), headers)
                response = connection.getresponse()
                self.assertIn('errors', json.loads(response.read()))
                self.assertFalse((self.fixture.root / 'provider.sqlite').exists())
            finally:
                connection.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        self.assertFalse(thread.is_alive())


if __name__=='__main__':unittest.main()
