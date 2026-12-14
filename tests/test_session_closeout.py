"""Synthetic Store/native only: never connect to production storage."""
import copy
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from store import Store
from organization_store import OrganizationStore
import session_closeout as closeout


class CloseoutTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='closeout-')
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / 'data')
        (Path(self.tmp.name) / 'project').mkdir()
        (Path(self.tmp.name) / 'other').mkdir()
        self.project = self.store.add_project('Synthetic', str(Path(self.tmp.name)/'project'))
        self.native = self.make_native(self.project)

    def make_native(self, project, provider='fixture', model='model'):
        chat = self.store.create_chat(project['id'], provider, model, 'Synthetic')
        self.store.add_message(chat['id'], 'user', 'Synthetic human request')
        message = self.store.add_message(chat['id'], 'assistant', '', provider, model, 'pending')
        return SimpleNamespace(store=self.store, project_id=project['id'], chat_id=chat['id'],
                               assistant_message_id=message['id'], provider=provider, model=model,
                               run_id='fixture-run', mode='full', delegated=False, request={})

    def record(self, native=None, **kw):
        native = native or self.native
        result = closeout.call(native, {'category':'code','summary':'Synthetic change',**kw})
        self.assertEqual(result['recent'], [])  # Record ack must not echo history.
        self.assertEqual(result['returned'], 0)
        self.assertTrue(result['truncated'])
        # Existing binding/evidence assertions inspect persisted data via list.
        return {**result, 'recent': closeout.call(native, {'action':'list'})['recent']}

    def receipt(self, result, native=None, status='complete'):
        n=native or self.native
        self.store.save_tools(n.assistant_message_id,[{'name':'run_command','arguments':{},'call_id':'fixture-call','status':status,'result':result}])
        return {'status':'passed','summary':'python -m unittest synthetic','message_id':n.assistant_message_id,'call_id':'fixture-call'}

    def test_record_binding_list_and_no_formal_item(self):
        result=self.record(changes=['src/main.py: changed'], backups=[r'E:\Snapshots\fixture'], activation='Next task; restore snapshot for rollback')
        self.assertTrue(result['recorded'])
        row=result['recent'][0]
        self.assertEqual(row['message_id'], self.native.assistant_message_id)
        self.assertEqual(row['chat_id'],self.native.chat_id)
        self.assertEqual(row['run_id'],'fixture-run')
        self.assertIsNone(row['item_id'])
        self.assertEqual(closeout.call(self.native,{'action':'list'})['recent'][0]['id'],result['id'])

    def test_unverified_claim_is_not_fact(self):
        result=self.record(checks=[{'status':'passed','summary':'Model declaration only'}])
        self.assertEqual(result['recent'][0]['checks'][0]['verification'],'declared_unverified')
        self.assertIn('不是用户验收',result['verification_boundary'])

    def test_original_tool_source_is_linked(self):
        check=self.receipt({'ok':True,'result':{'exit_code':0,'stdout':'OK'}})
        entry=self.record(checks=[check])['recent'][0]['checks'][0]
        self.assertEqual(entry['verification'],'receipt_linked')
        self.assertEqual(entry['message_id'],check['message_id'])
        self.assertEqual(entry['call_id'],check['call_id'])

    def test_explicit_failures_cannot_be_passed(self):
        for result in ({'ok':False},{'ok':True,'result':{'exit_code':1}}, {'result':{'stdout':'FAILED (errors=1)','exit_code':0}}, {'result':{'status':'error'}}):
            with self.subTest(result=result):
                n=self.make_native(self.project)
                check=self.receipt(result,n)
                with self.assertRaisesRegex(ValueError,'passed'):
                    self.record(n,checks=[check])
                check['status']='failed'
                self.assertTrue(self.record(n,checks=[check])['recorded'])

    def test_invalid_or_foreign_source_rejected(self):
        other=self.make_native(self.project)
        check=self.receipt({'ok':True},other)
        with self.assertRaises(ValueError): self.record(checks=[check])
        check['message_id']=self.native.assistant_message_id
        with self.assertRaises(ValueError): self.record(checks=[check])
        for partial in ({'message_id':self.native.assistant_message_id},{'call_id':'fixture-call'}):
            with self.assertRaises(ValueError): self.record(checks=[{'status':'passed','summary':'bad',**partial}])

    def test_project_and_assistant_isolation(self):
        own=self.record()['id']
        other_project=self.store.add_project('Other', str(Path(self.tmp.name)/'other'))
        other=self.make_native(other_project)
        self.assertEqual(closeout.call(other,{'action':'list'})['recent'],[])
        private=self.make_native(self.project,'another-provider','another-model')
        self.record(private)
        rows=closeout.call(self.native,{'action':'list'})['recent']
        self.assertEqual([r['id'] for r in rows],[own])
        changed=copy.copy(self.native); changed.project_id=other_project['id']
        with self.assertRaises(ValueError): self.record(changed)

    def test_full_human_current_bound_context_required(self):
        for changes in ({'mode':'read'},{'mode':'chat'},{'delegated':True},{'chat_id':''},{'run_id':''},{'assistant_message_id':''},{'model':'wrong'},{'request':{'delegation_depth':1}}):
            n=copy.copy(self.native)
            for k,v in changes.items(): setattr(n,k,v)
            with self.subTest(changes=changes),self.assertRaises(ValueError): self.record(n)
        with self.store._connection() as db:
            db.execute("UPDATE chats SET origin='delegation' WHERE id=?",(self.native.chat_id,))
        with self.assertRaises(ValueError): self.record()

    def test_sensitive_values_private_paths_and_invalid_backups_rejected(self):
        for field,value in [('summary','api_key=synthetic-only'),('activation','password: synthetic'),('changes',[r'C:\Users\Public\.codex\memory.md']),('backups',[r'D:\x\.env']),('backups',['https://example.test/path']),('backups',['config=value']),('pending',['Bearer synthetic-only'])]:
            with self.subTest(field=field,value=value),self.assertRaises(ValueError): self.record(**{field:value})
        with self.store._connection() as db:
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='task_closeouts'").fetchone())

    def test_categories_limits_and_schema_whitelist(self):
        for category in closeout.CATEGORIES: self.record(category=category)
        for category in closeout.CATEGORIES:
            rows=closeout.call(self.native,{'action':'list','category':category,'limit':1})['recent']
            self.assertEqual([r['category'] for r in rows],[category])
        for args in ({'category':'unknown'},{'summary':''},{'limit':0},{'limit':51},{'limit':True},{'extra':'no'},{'checks':[{'status':'done','summary':'no'}]}):
            with self.subTest(args=args),self.assertRaises(ValueError): self.record(**args)
        with self.assertRaises(ValueError): closeout.call(self.native,{'summary':'no category'})
        with self.assertRaises(ValueError): self.record(summary='x'*(closeout.MAX_PAYLOAD_CHARS+1))

    def test_shared_record_budget_allows_long_fields_and_many_short_items(self):
        changes = ['变更%d' % i for i in range(130)]
        checks = [{'status': 'not_run', 'summary': '检查%d' % i} for i in range(106)]
        result = self.record(summary='合成摘要'*750, changes=changes, checks=checks)['recent'][0]
        self.assertEqual(result['summary'], '合成摘要'*750)
        self.assertEqual(result['changes'], changes)
        self.assertEqual(len(result['checks']), len(checks))

    def test_incomplete_receipts_and_json_secrets_are_not_passed(self):
        for result in ({'running': True}, {'result': {'truncated': True}}, {'status': 'pending'}):
            n = self.make_native(self.project)
            with self.assertRaises(ValueError):
                self.record(n, checks=[self.receipt(result, n)])
        with self.assertRaises(ValueError):
            self.record(summary='{"api_key": "synthetic-only"}')

    def test_native_prompt_short_route_only_full_human(self):
        import worker
        from unittest.mock import patch
        tools = SimpleNamespace(workspace=Path(self.tmp.name), project_instructions=lambda: '')
        with patch.object(worker, 'global_rules', return_value=''):
            for mode, depth, expected in [('full', 0, True), ('read', 0, False), ('chat', 0, False), ('full', 1, False)]:
                request = {'mode': mode, 'system': '', 'chat_id': self.native.chat_id, 'delegation_depth': depth}
                prompt, _ = worker.system_prompt_parts(request, tools)
                self.assertEqual('会话组织/收尾' in prompt, expected)
                if expected:
                    self.assertIn('session_closeout', prompt)
                    self.assertIn('普通问答、简单只读不强制', prompt)
                    self.assertIn('不重复创建', prompt)

    def test_builtin_closeout_skill_discovered_without_extra_index(self):
        from skill_library import SkillLibrary
        library = SkillLibrary([('builtin', ROOT / 'skills', ROOT)])
        rows = library.discover()
        serialized = str(rows)
        self.assertIn('task-closeout', serialized)
        self.assertIn('配置验证', serialized)

    def test_real_native_context_with_synthetic_store(self):
        import worker
        from native_tools import NativeTools
        request = {'provider': 'fixture', 'model': 'model', 'workspace': str(Path(self.tmp.name) / 'project'),
                   'data_dir': str(Path(self.tmp.name) / 'data'), 'project_id': self.project['id'],
                   'chat_id': self.native.chat_id, 'assistant_message_id': self.native.assistant_message_id,
                   'run_id': 'synthetic-native', 'mode': 'full', 'max_steps': 4,
                   'messages': [{'role': 'user', 'content': 'Synthetic request'}]}
        tools = NativeTools(worker.checked_request(request))
        self.addCleanup(tools.close)
        result = closeout.call(tools, {'category': 'config', 'summary': 'Synthetic native binding'})
        self.assertTrue(result['recorded'])
        self.assertEqual(result['recent'], [])
        row = closeout.call(tools, {'action': 'list'})['recent'][0]
        self.assertEqual(row['run_id'], 'synthetic-native')

    def real_tools(self):
        import worker
        from native_tools import NativeTools
        request = {'provider':'fixture', 'model':'model',
                   'workspace':str(Path(self.tmp.name)/'project'),
                   'data_dir':str(Path(self.tmp.name)/'data'), 'project_id':self.project['id'],
                   'chat_id':self.native.chat_id, 'assistant_message_id':self.native.assistant_message_id,
                   'run_id':'synthetic-native', 'mode':'full', 'max_steps':4,
                   'messages':[{'role':'user','content':'Synthetic request'}]}
        tools = NativeTools(worker.checked_request(request))
        self.addCleanup(tools.close)
        return tools

    def pack(self, tools, args):
        return tools.call('toolbox_call', {'tool':'session_closeout', 'arguments':{'action':'record', **args}})['result']

    def stored_count(self):
        with self.store._connection() as db:
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='task_closeouts'").fetchone()
            return db.execute('SELECT count(*) FROM task_closeouts').fetchone()[0] if exists else 0

    def test_real_toolbox_large_continuous_records_and_bounded_list(self):
        import json
        from work_plugins import MAX_PLUGIN_RESULT_CHARS
        tools = self.real_tools()
        ids = []
        for i in range(3):
            ack = self.pack(tools, {'category':'code','summary':'Synthetic '+str(i),
                                    'changes':['x'*1500 for _ in range(20)], 'limit':50})
            ids.append(ack['id'])
            self.assertTrue(ack['recorded'])
            self.assertEqual(ack['recent'], [])
            self.assertLess(len(json.dumps(ack,ensure_ascii=False)), 2000)
        listing = self.pack(tools, {'action':'list','limit':50})
        self.assertEqual(listing['requested_limit'], 50)
        self.assertEqual(listing['total_available'], 3)
        self.assertEqual(listing['returned'], 1)
        self.assertEqual(listing['recent'][0]['id'], ids[-1])
        self.assertTrue(listing['truncated'])
        self.assertIn('原记录保留', listing['note'])
        self.assertLessEqual(len(json.dumps({'ok':True,'result':listing},ensure_ascii=False)), MAX_PLUGIN_RESULT_CHARS)
        self.assertEqual(self.stored_count(), 3)
        with self.store._connection() as db:
            self.assertEqual({r[0] for r in db.execute('SELECT id FROM task_closeouts')}, set(ids))
            self.assertTrue(all(len(json.loads(r[0])['changes']) == 20 for r in db.execute('SELECT payload FROM task_closeouts')))

    def test_real_toolbox_rejects_payload_full_record_and_ack_before_insert(self):
        from unittest.mock import patch
        from native_tools import ToolError
        tools = self.real_tools()
        self.pack(tools, {'category':'code','summary':'Baseline'})
        before = self.stored_count()
        cases = [
            ({'changes':['x'*1500 for _ in range(30)]}, {}),
            # JSON escaping, not just raw string length, consumes the payload budget.
            ({'changes':['\\'*1500 for _ in range(15)]}, {}),
            ({'changes':['x'*1500 for _ in range(20)]}, {'MAX_RESULT_CHARS':30000}),
            ({}, {'MAX_RESULT_CHARS':100}),
        ]
        for fields, constants in cases:
            with self.subTest(fields=list(fields), constants=constants):
                with patch.multiple(closeout, **(constants or {'MAX_RESULT_CHARS':closeout.MAX_RESULT_CHARS})), self.assertRaises(ToolError):
                    self.pack(tools, {'category':'code','summary':'Rejected', **fields})
                self.assertEqual(self.stored_count(), before)

    def test_real_toolbox_oversized_legacy_row_preserved_and_explicitly_omitted(self):
        import json
        tools = self.real_tools()
        ack = self.pack(tools, {'category':'code','summary':'Legacy fixture'})
        with self.store._connection() as db:
            db.execute('UPDATE task_closeouts SET payload=? WHERE id=?',
                       (json.dumps({'summary':'x'*70000}), ack['id']))
        listing = self.pack(tools, {'action':'list','limit':50})
        self.assertEqual(listing['recent'], [])
        self.assertEqual(listing['returned'], 0)
        self.assertEqual(listing['total_available'], 1)
        self.assertTrue(listing['truncated'])
        self.assertEqual(self.stored_count(), 1)
        narrow = self.pack(tools, {'action':'list','category':'config','limit':50})
        self.assertFalse(narrow['truncated'])
        self.assertEqual(narrow['total_available'], 0)

    def test_list_limit_metadata_distinguishes_partial_index(self):
        for i in range(3): self.record(summary='Small '+str(i))
        short = closeout.call(self.native, {'action':'list','limit':1})
        self.assertEqual((short['returned'], short['requested_limit'], short['total_available']), (1,1,3))
        self.assertTrue(short['truncated'])
        complete = closeout.call(self.native, {'action':'list','limit':50})
        self.assertEqual(complete['returned'], 3)
        self.assertFalse(complete['truncated'])

    def test_existing_formal_item_follows_closeout_but_is_never_marked_done(self):
        org=OrganizationStore(self.store)
        item=org.create({'project_id':self.project['id'],'title':'Synthetic formal item','state':'active'})
        org.chat({'id':item['id'],'revision':item['revision'],'chat_id':self.native.chat_id,'primary':True})
        with self.store._connection() as db:
            before=dict(db.execute('SELECT * FROM organization_items WHERE id=?',(item['id'],)).fetchone())
            version=db.execute('PRAGMA user_version').fetchone()[0]
            events=db.execute('SELECT count(*) FROM organization_events').fetchone()[0]
        result=self.record(pending=['user acceptance'],next_action='Reopen and verify')
        self.assertEqual(result['item_id'],item['id'])
        with self.store._connection() as db:
            after=dict(db.execute('SELECT * FROM organization_items WHERE id=?',(item['id'],)).fetchone())
            # The work tree shows the newest closeout on the goal; acceptance stays with the user.
            self.assertEqual((after['state'],after['waiting_on'],after['next_action'],after['result']),('waiting','user acceptance','Reopen and verify',''))
            self.assertEqual(after['revision'],before['revision']+1)
            self.assertEqual({k:after[k] for k in ('title','kind','workstream','archived')},{k:before[k] for k in ('title','kind','workstream','archived')})
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],version)
            self.assertEqual(db.execute('SELECT count(*) FROM organization_events').fetchone()[0],events+1)
            self.assertEqual(db.execute('SELECT actor,operation FROM organization_events ORDER BY revision DESC LIMIT 1').fetchone()[:],('assistant','closeout'))


if __name__=='__main__': unittest.main()
