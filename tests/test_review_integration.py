"""Review fixes and project organization, using synthetic stores and transports."""
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import cli_agy
import model_probe
import providers
import server
from store import Store
import transport
from tests.test_director import DirectorTests as _DirectorTests
from tests.test_cli_agy import ExternalConversationApiTests as _CliApiTests


class ProjectOrganizationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='mw-organize-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.project = self.root / 'project'; self.project.mkdir()
        self.child = self.project / 'work' / 'review'; self.child.mkdir(parents=True)
        self.store = Store(self.root / 'data')
        self.parent = self.store.add_project('Main', self.project)

    def test_grouping_is_metadata_only_and_reversible(self):
        child = self.store.add_project('Review', self.child)
        chat = self.store.create_chat(child['id'], 'fixture', 'model')
        message = self.store.add_message(chat['id'], 'user', 'original evidence')
        before = self.store.get_chat(chat['id'])
        grouped = self.store.update_project(child['id'], kind='auxiliary', parent_project_id=self.parent['id'])
        self.assertEqual(grouped['path'], str(self.child.resolve()))
        self.assertEqual(grouped['parent_project_id'], self.parent['id'])
        self.assertEqual(self.store.get_chat(chat['id']), before)
        self.assertEqual(self.store.add_project('ignored', self.child)['kind'], 'auxiliary')
        restored = self.store.update_project(child['id'], kind='regular')
        self.assertIsNone(restored['parent_project_id'])
        self.assertEqual(self.store.get_chat(chat['id'])['messages'][0]['id'], message['id'])

    def test_invalid_groups_do_not_mutate_existing_metadata(self):
        child = self.store.add_project('Review', self.child, kind='auxiliary', parent_project_id=self.parent['id'])
        for changes in ({'kind':'auxiliary','parent_project_id':child['id']},
                        {'kind':'invalid'}, {'parent_project_id':'missing'}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.store.update_project(child['id'], **changes)
        with self.assertRaises(ValueError):
            self.store.update_project(self.parent['id'], kind='auxiliary')
        self.assertEqual(next(x for x in self.store.projects() if x['id']==child['id'])['parent_project_id'],self.parent['id'])

    def test_legacy_projects_default_to_regular(self):
        with closing(sqlite3.connect(self.store.db_path)) as db, db:
            db.execute('ALTER TABLE projects DROP COLUMN parent_project_id')
            db.execute('ALTER TABLE projects DROP COLUMN kind')
        reopened = Store(self.store.data_dir)
        row = reopened.projects()[0]
        self.assertEqual(row['kind'], 'regular'); self.assertIsNone(row['parent_project_id'])
        self.assertEqual(row['id'], self.parent['id'])


class DirectorOrganizationTests(_DirectorTests):
    # Reuse the existing synthetic HTTP fixture, without rerunning its inherited cases.
    def test_new_auxiliary_project_chooses_nearest_regular_parent(self):
        import director
        parent = self.project.parent
        self.fixture.projects.extend([
            {'id':'outer','name':'Outer','path':str(parent.parent),'kind':'regular'},
            {'id':'nearest','name':'Main','path':str(parent),'kind':'regular'}])
        result = director.Director(self.client, poll_interval=0).run(self.project, 'synthetic')
        self.assertEqual(result['status'], 'complete')
        row = self.fixture.projects[-1]
        self.assertEqual((row['kind'], row['parent_project_id']), ('auxiliary','nearest'))

    def test_regular_project_is_an_explicit_creation_option(self):
        import director
        result = director.Director(self.client, poll_interval=0).run(self.project, 'synthetic',project_kind='regular')
        self.assertEqual(result['status'], 'complete')
        self.assertEqual(self.fixture.projects[-1]['kind'], 'regular')


class CliHostBoundaryTests(_CliApiTests):
    def test_busy_cli_reset_refused_and_idle_reset_allowed(self):
        chat = self.app.store.create_chat(self.project['id'], 'agy_cli', 'gemini-3.8-flash-low')
        cli_agy.save_conversation(self.app.data_dir, chat['id'], 'previous-conv')
        self.app.runs['synthetic']={'chat_id':chat['id'],'status':'running'}
        body={'provider':'agy_cli','chat_id':chat['id']}
        self.assertEqual(self.request('POST','/api/cli/reset-session',body)[0],400)
        self.assertEqual(cli_agy.load_conversation(self.app.data_dir,chat['id']),'previous-conv')
        self.app.runs.clear()
        self.assertEqual(self.request('POST','/api/cli/reset-session',body)[0],200)
        self.assertIsNone(cli_agy.load_conversation(self.app.data_dir,chat['id']))

    def test_cli_followup_rejected_before_queue_write(self):
        self.app.runs['synthetic']={'id':'synthetic','provider':'agy_cli','status':'running','cancel':False,'inputs':[],'waiting':None}
        # agy takes supplements since 0.6.43; keep the boundary for a CLI that cannot take them.
        with patch.object(self.app,'_is_cli_source',return_value=True), patch.object(self.app,'_accepts_cli_input',return_value=False),                 self.assertRaisesRegex(ValueError,'CLI'):
            self.app.run_input({'run_id':'synthetic','text':'must remain unsent'})
        self.assertEqual(self.app.runs['synthetic']['inputs'],[])
        self.assertFalse((self.app.inbox_root/'synthetic').exists())

    def test_project_api_accepts_group_and_restores_archive(self):
        child=self.workspace/'child';child.mkdir()
        code,data=self.request('POST','/api/projects',{'name':'Review','path':str(child),'kind':'auxiliary','parent_project_id':self.project['id']})
        self.assertEqual(code,200); row=data['project']
        self.assertEqual(row['parent_project_id'],self.project['id'])
        code,data=self.request('POST','/api/project/update',{'id':row['id'],'archived':True})
        self.assertEqual(code,200);self.assertTrue(data['project']['archived'])
        code,data=self.request('POST','/api/project/update',{'id':row['id'],'archived':False,'kind':'regular'})
        self.assertEqual(code,200);self.assertIsNone(data['project']['parent_project_id'])


class ProbeAttemptTests(unittest.TestCase):
    def test_probe_never_retries_network_or_empty_responses(self):
        old=providers._DATA;self.addCleanup(lambda:setattr(providers,'_DATA',old))
        with tempfile.TemporaryDirectory(prefix='mw-single-probe-') as folder:
            providers.configure(folder)
            providers.save_provider({'id':'fixture','label':'Fixture','protocol':'chat_completions',
                'base_url':'https://synthetic.invalid','model':'fixture-model','auth':{'mode':'none'},'retry_count':3})
            request={'data_dir':folder,'provider':'fixture','model':'fixture-model'}
            for response in (transport.MicuError('connection_reset','synthetic'),
                ('json',{'choices':[{'finish_reason':'stop','message':{'role':'assistant','content':''}}]})):
                with self.subTest(response=type(response).__name__), \
                     patch.object(transport,'_request',side_effect=response if isinstance(response,Exception) else None,return_value=response) as send, \
                     patch.object(transport,'_sleep',side_effect=AssertionError('must not retry')):
                    with self.assertRaises(transport.MicuError):model_probe.probe(request)
                    self.assertEqual(send.call_count,1)
            self.assertEqual(providers.get_provider('fixture')['retry_count'],3)


# Only use shared setup/teardown; inherited tests are run in their owning suites.
for child,base in ((DirectorOrganizationTests,_DirectorTests),(CliHostBoundaryTests,_CliApiTests)):
    for name in dir(base):
        if name.startswith('test_') and name not in child.__dict__:setattr(child,name,None)
del _DirectorTests, _CliApiTests, child, base, name

if __name__=='__main__':unittest.main()
