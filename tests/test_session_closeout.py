"""Synthetic Store/native only: never connect to production storage."""
import copy
import hashlib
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

    def test_version_is_bound_to_reported_input_and_project_not_current_bytes(self):
        root = Path(self.project['path'])
        target = root / 'artifact.txt'
        target.write_bytes(b'one')
        digest = hashlib.sha256(b'one').hexdigest()
        check = dict(self.receipt({'exit_code': 0}), path=target.name, sha256=digest.upper(), test_dir='.')
        result = self.record(work_path='复测', checks=[check, dict(status='passed', summary='声明', path=target.name)])
        node = result['work_node']['id']
        def history():
            return self.store.work_graph.history(node, 'contributions', project_id=self.project['id'])['items'][0]['checks']
        first, second = history()
        self.assertEqual((first['version_status'], first['sha256'], first['verification']), ('matched', digest, 'receipt_linked'))
        self.assertEqual((second['version_status'], second['verification']), ('unverified', 'declared_unverified'))
        self.assertNotIn('sha256', second)
        with self.store._connection() as db:
            before = db.execute('SELECT payload FROM task_closeouts').fetchone()[0]
        target.write_bytes(b'two')
        self.assertEqual(history()[0]['version_status'], 'stale')
        check = closeout.call(self.native, {'action':'list'})['recent'][0]['checks'][0]
        self.assertEqual((check['version_status'], check['sha256']), ('stale', digest))
        self.assertNotIn(hashlib.sha256(b'two').hexdigest(), str(check))
        target.unlink()
        self.assertEqual(history()[0]['version_status'], 'unverified')
        with self.store._connection() as db:
            self.assertEqual(db.execute('SELECT payload FROM task_closeouts').fetchone()[0], before)

    def test_command_requires_declared_target_matching_workspace_directory_and_terminal(self):
        root = Path(self.project['path'])
        (root/'tests').mkdir()
        target = root/'artifact.txt'
        target.write_bytes(b'one')
        digest = hashlib.sha256(b'one').hexdigest()
        launch = dict(workspace=str(root),cwd=str(root/'tests'),development_copy_id='',semantics='launch_only')
        check = dict(status='passed',summary='合成检查',path=target.name,test_dir='tests',
                     message_id=self.native.assistant_message_id,call_id='check-1')
        def grade(name='run_command',context=launch,paths=None,**fields):
            result=dict(exit_code=0,launch_context=context,verification_files={target.name:digest})
            receipt=dict(name=name,arguments={'verify_paths':paths if paths is not None else [target.name]},
                         call_id='check-1',status='complete',result={'ok':True,'result':result})
            self.store.save_tools(self.native.assistant_message_id,[receipt])
            return self.record(checks=[dict(check,**fields)])['recent'][0]['checks'][0]
        for reason, arguments in [
            ('source_only',{'name':'read_file'}),
            ('launch_unverified',{'context':None}),
            ('workspace_mismatch',{'context':dict(launch,development_copy_id='old')}),
            ('workspace_mismatch',{'context':dict(launch,workspace=str(root.parent/'other'))}),
            ('directory_mismatch',{'context':dict(launch,cwd=str(root))}),
            ('coverage_unverified',{'paths':[]}),
            ('target_mismatch',{'paths':['other.txt']}),
        ]:
            with self.subTest(reason=reason):
                row=grade(**arguments)
                self.assertEqual(row['command_evidence'],reason)
                self.assertNotIn('command_sha256',row)
                self.assertEqual(row['version_status'],'unverified')
        correct = grade(paths=[str(target)])
        self.assertEqual(correct['command_evidence'],'revision_recorded')
        self.assertEqual(correct['version_status'],'matched')
        self.assertNotIn('sha256',correct)
        target.write_bytes(b'two')
        stale = grade(sha256=hashlib.sha256(b'two').hexdigest())
        self.assertEqual(stale['command_evidence'],'digest_mismatch')
        self.assertEqual(stale['version_status'],'stale')
        self.assertEqual(stale['command_sha256'],digest)

    def test_copy_is_distinct_from_registered_workspace_and_other_copies(self):
        root = Path(self.project['path'])
        copy_root = root.parent/'other'
        target = copy_root/'same.txt'
        target.write_bytes(b'copy')
        (root/target.name).write_bytes(b'original')
        native = self.native
        native.workspace = copy_root
        native.dev_copy = dict(id='copy1',origins=[str(root)])
        for identity,expected in [('copy1','revision_recorded'),('copy2','workspace_mismatch')]:
            launch=dict(cwd=str(copy_root),workspace=str(copy_root),development_copy_id=identity,semantics='launch_only')
            result=dict(exit_code=0,launch_context=launch,verification_files={target.name:hashlib.sha256(b'copy').hexdigest()})
            self.store.save_tools(native.assistant_message_id,[dict(name='run_command',arguments=dict(verify_paths=[target.name]),
                call_id='copy',status='complete',result=dict(ok=True,result=result))])
            entry=dict(status='passed',summary='copy check',message_id=native.assistant_message_id,call_id='copy',
                       path=target.name,test_dir='.')
            row=self.record(checks=[entry])['recent'][0]['checks'][0]
            self.assertEqual(row['command_evidence'],expected)
            self.assertEqual((row['scope'],row['version_status']),('development_copy','unverified'))

    def test_real_host_hashes_are_bounded_and_skip_untrusted_or_changed_targets(self):
        from unittest.mock import patch
        tools = self.real_tools()
        root = tools.workspace
        target = root/'artifact.txt'
        target.write_bytes(b'one')
        (root/'credentials.json').write_bytes(b'synthetic')
        (root/'alias.txt').hardlink_to(root/'credentials.json')
        with (root/'large.bin').open('wb') as stream:
            stream.truncate(8*1024*1024+1)
        attempted = [target.name,'../other/missing','alias.txt','credentials.json','large.bin',
                     str(root.parent/'other'/'anything'),'//host/share/file','NUL','ignored.txt']
        (root/'ignored.txt').write_bytes(b'ignored')
        args = dict(script='fixture',verify_paths=attempted)
        def run(**kwargs):
            with patch('native_tools.shutil.which',return_value='fake'),patch('native_tools.run_process',**kwargs):
                return tools.call_bound('run_command',args,'command-1')
        outcome = run(return_value={'exit_code':0})
        self.assertEqual(outcome['verification_files'],{target.name:hashlib.sha256(b'one').hexdigest()})
        tools.record_tool_receipt('run_command',args,dict(ok=True,result=outcome),'command-1')
        org = self.store.organization
        item = org.create({'project_id':self.project['id'],'title':'测试'})
        org.chat({'id':item['id'],'revision':item['revision'],'chat_id':self.native.chat_id,'primary':True})
        check=dict(path=target.name,status='passed',summary='fixture',message_id=tools.assistant_message_id,call_id='command-1')
        row=self.record(checks=[check],work_path='核对版次')
        node=row['work_node']['id']
        def change(*args,**kwargs):
            target.write_bytes(b'two')
            return dict(exit_code=0)
        outcome=run(side_effect=change)
        self.assertEqual(outcome['verification_files'],{target.name:None})
        with patch.object(closeout.VersionCheck,'digest') as default_read:
            self.store.work_tree.goal(item['id'])
            default_read.assert_not_called()
        goal=self.store.work_tree.goal(item['id'],versions=True)['goal']
        history=self.store.work_graph.history(node,'contributions')['items'][0]
        for record in (history,goal['closeouts'][0]):
            entry=record['checks'][0]
            self.assertEqual((entry['command_evidence'],entry['version_status']),('revision_recorded','stale'))
        with patch.object(closeout.VersionCheck,'digest',side_effect=OSError('unavailable')):
            self.assertNotIn('verification_files',run(return_value=dict(exit_code=0)))
        with patch.object(closeout.VersionCheck,'digest') as digest:
            args.pop('verify_paths')
            self.assertEqual(run(return_value=dict(exit_code=0))['exit_code'],0)
            digest.assert_not_called()

    def test_project_paths_and_version_metadata_guard(self):
        root = Path(self.project['path'])
        other = root.parent / 'other' / 'secret.txt'
        other.write_bytes(b'outside')
        (root / 'alias.txt').hardlink_to(other)
        (root / 'normal.txt').write_bytes(b'data')
        (root / 'credentials.json').write_bytes(b'private')
        bad = [{'path': p} for p in ['../other/secret.txt', str(other), 'alias.txt', 'normal.txt:stream',
                                     'credentials.json', '.env', '.', '//host/share/file', 'NUL', 'C:file']]
        bad.extend([{'sha256':'a'*64}, {'path':'normal.txt','sha256':'x'*64}, {'test_dir':'normal.txt'},
                    {'test_dir':'..'}, {'test_dir': str(root)}, {'path':'normal.txt','test_dir':'../other'}])
        for fields in bad:
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.record(checks=[dict(status='passed', summary='合成', **fields)])
        self.assertEqual(self.stored_count(), 0)
        self.record(checks=[dict(status='passed', summary='合成', path='normal.txt', sha256='0'*64)])
        (root/'normal.txt').unlink()
        (root/'normal.txt').hardlink_to(other)
        row = closeout.call(self.native, {'action':'list'})['recent'][0]
        self.assertEqual(row['checks'][0]['version_status'], 'unverified')

    def test_distinct_waits_limits_and_checks_without_reclassifying_history(self):
        graph = self.store.work_graph
        def current():
            return graph.for_chat(self.native.chat_id)['node']
        self.record(work_path='复核', limitations=['单机'], next_action='后续建议')
        node = current()
        self.assertEqual((node['state'], node['attention'], node['waiting_on']), ('active', None, ''))
        self.assertEqual(node['latest']['limitations'], ['单机'])
        self.record(checks=[dict(status='not_run', summary='未运行')])
        self.assertEqual((current()['attention'], current()['wait_origin']), ('verify', None))
        self.record(pending=['旧待办'])
        self.assertEqual(current()['wait_origin'], 'legacy')
        for actor in ('user', 'external'):
            self.record(pending=['确认输入'], waiting_for=actor)
            node = current()
            self.assertEqual((node['attention'], node['wait_origin']), (actor, actor))
            self.assertEqual(graph.graph(self.project['id'])['inbox'][0]['wait_origin'], actor)
        graph.update({'id': node['id'], 'revision': node['revision'], 'waiting_on':'手工等待'})
        self.record(limitations=['只检查合成样本'], checks=[dict(status='not_run',summary='未跑'),dict(status='failed',summary='失败')])
        node = current()
        self.assertEqual((node['wait_origin'], node['waiting_on']), ('manual', '手工等待'))
        self.assertEqual(node['check_counts'], {'failed':1, 'not_run':1})
        self.assertEqual(node['attention'], 'failed')
        for args in ({'waiting_for':'user'}, {'waiting_for':'nobody','pending':['a']}, {'limitations':'a'}):
            with self.assertRaises(ValueError):
                self.record(**args)

    def test_old_goal_manual_block_survives_typed_closeout(self):
        org = self.store.organization
        item = org.create({'project_id':self.project['id'],'title':'人工','state':'blocked','waiting_on':'保留'})
        org.chat({'id':item['id'],'revision':item['revision'],'chat_id':self.native.chat_id,'primary':True})
        self.record(waiting_for='user',pending=['确认'])
        goal = self.store.work_tree.goal(item['id'])['goal']
        self.assertEqual((goal['state'],goal['waiting_on'],goal['wait_origin']), ('blocked','保留','manual'))
        org.update({'id':item['id'],'revision':goal['revision'],'state':'active','waiting_on':''})
        self.assertIsNone(self.store.work_tree.goal(item['id'])['goal']['attention'])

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
