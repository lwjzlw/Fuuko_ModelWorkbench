"""Synthetic-only lifecycle, CAS, safe inventory and preview contracts."""
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from store import Store
import session_lifecycle as life
import plugin_session


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=ROOT/'tests',prefix='lifecycle-')
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.store=Store(self.root/'data')
        self.project=self.store.add_project('synthetic',self.root)
        self.chat=self.store.create_chat(self.project['id'],'fixture','model')
        self.native=SimpleNamespace(store=self.store,chat_id=self.chat['id'],project_id=self.project['id'],workspace=str(self.root),assistant_message_id='')

    def accepted(self,chat=None,content='请帮我\n修复会话生命周期。保留旧数据'):
        return self.store.add_message((chat or self.chat)['id'],'user',content,accept_lifecycle=True)

    def item(self,chat=None):
        return self.store.organization.for_chat((chat or self.chat)['id'])['item']

    def test_shared_send_entry_native_and_cli_and_failure_boundary(self):
        import server
        app = server.Workbench.__new__(server.Workbench)
        app.store = self.store
        app.data_dir = self.store.data_dir
        from economy import Economy
        app.economy = Economy(app.data_dir)
        app.team_routes = SimpleNamespace(settings=lambda project_id: {})
        app.lock = threading.RLock()
        app.runs = {}
        app.handoffs = SimpleNamespace(busy=lambda chat_id: False)
        app.slots = SimpleNamespace(can_send=lambda: True)
        app.inbox_root = self.root / 'inbox'
        app.httpd = None
        app.provider = lambda provider, model: None
        app._source_fingerprint = lambda provider, model: 'synthetic'
        app._context_options = lambda provider, model: {}
        app._output_budget = lambda provider, model: 1000
        app._accepts_cli_input = lambda provider: False
        app._handoff_pressure = lambda context, request: {}
        app._save_team_selection = lambda chat_id, selection: None  # team store not under test
        app.team_choice = lambda chat_id: {'team_assist': False, 'team_selection': None}
        app.save_team_assist = lambda chat_id, enabled: None
        for cli in (False, True):
            app._is_cli_source = lambda provider: cli
            chat = self.store.create_chat(self.project['id'], 'fixture', 'model')
            with patch('server.threading.Thread') as thread:
                result = app.send({'chat_id': chat['id'], 'provider': 'fixture', 'model': 'model', 'mode': 'chat', 'text': 'please repair lifecycle'})
            self.assertIn(result['run_id'], app.runs)
            self.assertIsNotNone(self.item(chat))
            self.assertEqual(self.item(chat)['state'], 'triage')
            request = thread.call_args.kwargs['args'][1]
            self.assertEqual(request['auto_handoff_enabled'], not cli)
        failed = self.store.create_chat(self.project['id'], 'fixture', 'model')
        app._is_cli_source = lambda provider: False
        with patch.object(self.store, 'build_context', side_effect=ValueError('synthetic context failure')):
            with self.assertRaises(ValueError):
                app.send({'chat_id': failed['id'], 'provider': 'fixture', 'model': 'model', 'mode': 'chat', 'text': 'accepted before context failure'})
        chat = self.store.get_chat(failed['id'])
        self.assertEqual(len(chat['messages']), 1)
        self.assertEqual(chat['messages'][0]['status'], 'error')
        self.assertIsNotNone(self.item(failed))

    def test_v9_upgrade_does_not_guess_old_title_source(self):
        user = self.store.add_message(self.chat['id'], 'user', 'original text')
        with self.store._connection() as db:
            before = [tuple(r) for r in db.execute('SELECT * FROM messages')]
            for column in ('title_source', 'title_revision', 'title_source_message_id'):
                db.execute('ALTER TABLE chats DROP COLUMN ' + column)
            db.execute('ALTER TABLE organization_events DROP COLUMN source_message_id')
            db.execute('PRAGMA user_version=9')
        upgraded = Store(self.store.data_dir)
        row = upgraded.get_chat(self.chat['id'])
        self.assertEqual(row['title_source'], 'unknown')
        self.assertEqual(row['title_revision'], 0)
        self.assertEqual(row['title'], '新对话')
        with upgraded._connection() as db:
            self.assertEqual([tuple(r) for r in db.execute('SELECT * FROM messages')], before)
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 10)

    def test_empty_and_imports_do_not_create_formal_items(self):
        self.assertIsNone(self.item())
        self.store.add_message(self.chat['id'],'user','legacy original')
        self.accepted()
        self.assertIsNone(self.item())
        child=self.store.create_chat(self.project['id'],'fixture','model',origin='delegation')
        self.store.add_message(child['id'],'user','delegated',accept_lifecycle=True)
        self.assertIsNone(self.item(child))
        runtime=self.store.create_chat(self.project['id'],'fixture','model')
        self.store.add_message(runtime['id'],'user','host note',origin='runtime',accept_lifecycle=True)
        self.assertIsNone(self.item(runtime))

    def test_first_acceptance_is_idempotent_and_system_audited(self):
        user=self.accepted()
        item=self.item()
        self.assertEqual(item['state'],'triage')
        self.assertEqual(self.store.get_chat(self.chat['id'])['title'],'修复会话生命周期')
        self.assertEqual(self.store.get_chat(self.chat['id'])['title_source_message_id'],user['id'])
        with self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            life.accept_first(self.store,db,self.store._chat(db,self.chat['id']),user['id'])
            events=[dict(r) for r in db.execute('SELECT actor,source_message_id FROM organization_events')]
        self.assertEqual(len(events),2)
        self.assertTrue(all(e=={'actor':'system','source_message_id':user['id']} for e in events))
        self.accepted(content='second unrelated topic')
        self.assertEqual(self.item()['id'],item['id'])

    def test_existing_explicit_pending_ui_link_is_respected(self):
        item=self.store.organization.create({'project_id':self.project['id'],'title':'chosen'})
        self.store.organization.chat({'id':item['id'],'revision':item['revision'],'chat_id':self.chat['id']})
        self.accepted()
        self.assertEqual(self.item()['id'],item['id'])
        self.assertEqual(len(self.store.organization.list()['items']),1)

    def test_failure_rolls_back_message_title_and_item(self):
        with patch.object(self.store.organization,'event',side_effect=ValueError('synthetic failure')):
            with self.assertRaises(ValueError):
                self.accepted()
        chat=self.store.get_chat(self.chat['id'])
        self.assertEqual(chat['messages'],[])
        self.assertEqual(chat['title_source'],'placeholder')
        self.assertIsNone(self.item())
        self.assertEqual(self.store.organization.list()['items'],[])

    def test_replay_after_explicit_unlink_does_not_reclassify(self):
        user = self.accepted()
        item = self.item()
        self.store.organization.chat({'id': item['id'], 'revision': item['revision'], 'chat_id': self.chat['id'], 'remove': True})
        with self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            life.accept_first(self.store, db, self.store._chat(db, self.chat['id']), user['id'])
        self.assertIsNone(self.item())
        self.assertEqual(len(self.store.organization.list()['items']), 1)

    def test_concurrent_acceptance_creates_one_item(self):
        errors=[]
        def send():
            try:self.accepted()
            except Exception as e:errors.append(e)
        threads=[threading.Thread(target=send) for _ in range(2)]
        for t in threads:t.start()
        for t in threads:t.join()
        self.assertEqual(errors,[])
        self.assertEqual(len(self.store.organization.list()['items']),1)

    def test_title_refinement_allows_manual_with_current_revision(self):
        self.accepted()
        row=life.organize(self.native,{})
        with self.assertRaises(ValueError):life.organize(self.native,{'title':'missing cas'})
        refined=life.organize(self.native,{'title':'简明目标','title_revision':row['title_revision']})
        self.assertEqual(refined['title'],'简明目标')
        with self.assertRaises(ValueError):life.organize(self.native,{'title':'stale','title_revision':row['title_revision']})
        self.store.update_chat(self.chat['id'],title='新对话')
        with self.assertRaises(ValueError):life.organize(self.native,{'title':'override','title_revision':refined['title_revision']})
        manual=life.organize(self.native,{})
        self.assertTrue(manual['title_editable'])
        self.assertTrue(manual['title_revision_required'])
        with self.assertRaisesRegex(ValueError,'title_revision'):
            life.organize(self.native,{'title':'missing cas'})
        changed=life.organize(self.native,{'title':'会话目标','title_revision':manual['title_revision']})
        self.accepted(content='third')
        self.assertEqual(self.store.get_chat(self.chat['id'])['title'],'会话目标')
        self.assertEqual(changed['title_source'],'auto')

    def test_unknown_historical_title_is_not_backfilled_but_can_be_refined(self):
        with self.store._connection() as db:
            db.execute("UPDATE chats SET title_source='unknown',title_revision=0 WHERE id=?",(self.chat['id'],))
        # A historical chat that already has real content keeps its title when new messages arrive.
        self.store.add_message(self.chat['id'],'user','早先已经讨论过的具体工作内容')
        self.accepted()
        self.assertEqual(self.store.get_chat(self.chat['id'])['title'],'新对话')
        with self.assertRaises(ValueError):life.organize(self.native,{'title':'no'})
        changed=life.organize(self.native,{'title':'历史任务','title_revision':0})
        self.assertEqual(changed['title'],'历史任务')
        self.assertEqual(changed['title_revision'],1)

    def test_formal_create_update_actor_and_rollback(self):
        user=self.store.add_message(self.chat['id'],'user','explicit goal')
        assistant=self.store.add_message(self.chat['id'],'assistant','',status='pending')
        self.native.assistant_message_id=assistant['id']
        created=life.organize(self.native,{'formal_action':'create','fields':{'title':'formal'},'work_item':'legacy'})
        item=created['formal_item']
        self.assertNotEqual(item['id'],'legacy')
        self.assertEqual(created['attribution']['work_item'],'legacy')
        with self.assertRaises(ValueError):
            life.organize(self.native,{'title':'rolled back','work_item':'bad','formal_action':'update','item_id':item['id'],'revision':item['revision'],'fields':{'state':'done'}})
        self.assertEqual(self.store.get_chat(self.chat['id'])['title'],'新对话')
        self.assertEqual(self.store.chat_attribution(self.chat['id'])['work_item'],'legacy')
        result=life.organize(self.native,{'formal_action':'update','item_id':item['id'],'revision':item['revision'],'fields':{'next_action':'verify','state':'active'}})
        self.assertEqual(result['formal_item']['state'],'active')
        with self.store._connection() as db:
            events=[dict(r) for r in db.execute('SELECT actor,source_message_id FROM organization_events')]
        self.assertTrue(all(e['actor']=='assistant' and e['source_message_id']==assistant['id'] for e in events))

    def test_inventory_is_bounded_human_only_and_redacted(self):
        self.store.add_message(self.chat['id'],'user','api_key=sk-'+('a'*40)+'\n'+('x'*500))
        self.store.add_message(self.chat['id'],'assistant','DO_NOT_EXPORT_ASSISTANT')
        child=self.store.create_chat(self.project['id'],'fixture','model',origin='delegation')
        folder=self.root/'other';folder.mkdir()
        project=self.store.add_project('other',folder)
        other=self.store.create_chat(project['id'],'fixture','model','other')
        archived=self.store.create_chat(self.project['id'],'fixture','model','archived')
        self.store.update_chat(archived['id'],archived=True)
        default=life.inventory(self.native,{'include_first_human':True})
        self.assertEqual([c['id'] for c in default['chats']],[self.chat['id']])
        rendered=json.dumps(default)
        self.assertNotIn('DO_NOT_EXPORT_ASSISTANT',rendered)
        self.assertNotIn('sk-'+('a'*40),rendered)
        self.assertNotIn(str(self.root),rendered)
        self.assertTrue(default['chats'][0]['first_human']['truncated'])
        all_chats=life.inventory(self.native,{'all_projects':True,'include_archived':True,'limit':1})
        self.assertEqual(all_chats['next_offset'],1)
        ids=[]
        for offset in range(3):ids += [r['id'] for r in life.inventory(self.native,{'all_projects':True,'include_archived':True,'limit':1,'offset':offset})['chats']]
        self.assertEqual(set(ids),{self.chat['id'],other['id'],archived['id']})
        with self.assertRaises(ValueError):life.inventory(self.native,{'limit':101})
        with self.assertRaises(ValueError):life.inventory(self.native,{'sql':'SELECT *'})

    def test_classification_is_stable_preview_only(self):
        self.preview_source()
        user=self.store.add_message(self.chat['id'],'user','explicit goal')
        mapping={'chat_id':self.chat['id'],'new_triage':{'title':'proposed'},'reason':'same explicit goal','source_id':'message:'+user['id']}
        one=life.classification_preview(self.native,{'mappings':[mapping]})
        two=life.classification_preview(self.native,{'mappings':[mapping]})
        self.assertEqual(one['preview_hash'],two['preview_hash'])
        self.assertFalse(one['applied'])
        self.assertIsNone(self.item())
        with self.assertRaises(ValueError):life.classification_preview(self.native,{'mappings':[mapping],'confirmed':True})
        bad=dict(mapping,source_id='message:'+'f'*32)
        with self.assertRaises(ValueError):life.classification_preview(self.native,{'mappings':[bad]})

    def test_safe_redaction_covers_short_password_private_key_and_bearer(self):
        value = 'password=short Bearer abcdef -----BEGIN PRIVATE KEY-----\nPRIVATE_BODY\n-----END PRIVATE KEY-----'
        result = life.safe(value, 1000)
        for raw in ('short', 'abcdef', 'PRIVATE_BODY'):
            self.assertNotIn(raw, result)

    def test_formal_cross_project_and_unknown_nested_fields_rollback(self):
        assistant = self.store.add_message(self.chat['id'], 'assistant', '', status='pending')
        self.native.assistant_message_id = assistant['id']
        with self.assertRaises(ValueError):
            life.organize(self.native, {'title': 'must rollback', 'formal_action': 'create', 'fields': {'title': 'x', 'confirmed': True}})
        self.assertEqual(self.store.get_chat(self.chat['id'])['title'], '新对话')
        folder = self.root / 'other'; folder.mkdir()
        project = self.store.add_project('other', folder)
        item = self.store.organization.create({'project_id': project['id'], 'title': 'foreign'})
        with self.assertRaises(ValueError):
            life.organize(self.native, {'formal_action': 'link', 'item_id': item['id'], 'revision': item['revision']})
        other_chat = self.store.create_chat(project['id'], 'fixture', 'model')
        with self.assertRaises(ValueError):
            life.handoff_status(self.native, {'chat_id': other_chat['id']})
        self.assertIsNone(self.item())

    def test_handoff_absence_unknown_and_cli_reason_no_credentials(self):
        with patch('providers.get_provider',return_value={'kind':'cli'}),patch('providers.is_cli',return_value=True):
            status=life.handoff_status(self.native,{})
        self.assertFalse(status['applicable'])
        self.assertEqual(status['reason'],'cli_owns_context')
        self.assertIsNone(status['handoffs']['count'])
        self.assertIsNone(status['checkpoints']['count'])
        self.assertEqual(status['adopted_by_request'],'unknown')
        with self.assertRaises(ValueError):life.handoff_status(self.native,{'provider':'x'})

    def test_handoff_persisted_whitelist_not_summary(self):
        from handoff_store import HandoffStore
        HandoffStore(self.store)
        with self.store._connection() as db:
            db.execute('''INSERT INTO handoffs(id,chat_id,project_id,provider,model,source_fingerprint,generation,state,owner_job_id,cut_sequence,prefix_hash,task_state_revision,task_state_hash,snapshot_json,model_input,created_at,updated_at,context_text) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',('a'*32,self.chat['id'],self.project['id'],'fixture','model','fp','g','installed','',1,'hash',0,'hash','{}','DO_NOT_EXPORT_SUMMARY','now','now','DO_NOT_EXPORT_SUMMARY'))
        with patch('providers.get_provider',return_value={}),patch('providers.is_cli',return_value=False):
            status=life.handoff_status(self.native,{})
        self.assertEqual(status['handoffs']['count'],1)
        self.assertTrue(status['handoffs']['recent'][0]['installed'])
        self.assertNotIn('DO_NOT_EXPORT_SUMMARY',json.dumps(status))


    def preview_source(self):
        assistant = self.store.add_message(self.chat['id'], 'assistant', '', provider='fixture', model='model', status='pending')
        self.native.assistant_message_id = assistant['id']
        self.native.provider, self.native.model = 'fixture', 'model'
        return assistant

    def preview_batch(self, count=1, item=None):
        self.preview_source()
        chats = [self.store.create_chat(self.project['id'], 'fixture', 'model', 'old title '+str(i)) for i in range(count)]
        mappings = []
        for chat in chats:
            user = self.store.add_message(chat['id'], 'user', 'explicit goal')
            target = {'item_id':item['id']} if item else {'new_triage':{'title':'same title'}}
            mappings.append(dict(chat_id=chat['id'], reason='explicit source', source_id='message:'+user['id'], **target))
        preview = life.classification_preview(self.native, {'mappings':mappings})
        return chats, mappings, preview

    def confirmation(self, preview, *, question=None, answer=None, origin='user', status='complete', wrapper=True, name='ask_user', message=None):
        message = message or self.native.assistant_message_id
        result = {'from':origin, 'answer':answer if answer is not None else preview['confirmation_phrase']}
        if wrapper:
            result = {'ok':True,'result':result}
        self.store.save_tools(message, [{'name':name,'arguments':{'question':question if question is not None else '应用完整预览 '+preview['preview_hash']+'？'}, 'status':status,'call_id':'confirm-1','result':result}])
        return {'preview_hash':preview['preview_hash'],'confirmation_message_id':message,'confirmation_call_id':'confirm-1'}

    def test_apply_grouping_atomic_idempotent_and_preserves_originals(self):
        chats, mappings, preview = self.preview_batch(2)
        self.store.set_chat_attribution(chats[0]['id'], 'legacy', 'note')
        preview = life.classification_preview(self.native, {'mappings':mappings})
        with self.store._connection() as db:
            before = {c['id']:dict(db.execute('SELECT * FROM chats WHERE id=?',(c['id'],)).fetchone()) for c in chats}
            version = db.execute('PRAGMA user_version').fetchone()[0]
        args = self.confirmation(preview)
        result = life.classification_apply(self.native,args)
        again = life.classification_apply(self.native,args)
        self.assertTrue(again['idempotent'])
        self.assertEqual(len({r['item_id'] for r in result['results']}),1)
        self.assertEqual(len(self.store.organization.list()['items']),1)
        self.assertEqual(self.store.chat_attribution(chats[0]['id'])['work_item'],'legacy')
        with self.store._connection() as db:
            for chat in chats:
                self.assertEqual(dict(db.execute('SELECT * FROM chats WHERE id=?',(chat['id'],)).fetchone()),before[chat['id']])
            events = [dict(r) for r in db.execute('SELECT actor,source_message_id FROM organization_events')]
            self.assertEqual(len(events),3)
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],version)
        self.assertTrue(all(e['actor']=='assistant' and e['source_message_id']==self.native.assistant_message_id for e in events))

    def test_apply_rejects_fabricated_receipts_and_unknown_parameters(self):
        chats,_,preview = self.preview_batch()
        args = {'preview_hash':preview['preview_hash'],'confirmation_message_id':self.native.assistant_message_id,'confirmation_call_id':'made-up'}
        with self.assertRaises(ValueError):life.classification_apply(self.native,args)
        for bad in ({'confirmed':True},dict(args,confirmed=True)):
            with self.assertRaises(ValueError):life.classification_apply(self.native,bad)
        self.assertIsNone(self.item(chats[0]))

    def test_apply_rejects_wrong_hash_answer_actor_status_tool_and_error_wrapper(self):
        chats,_,preview = self.preview_batch()
        cases = [{'question':'generic permission'}, {'answer':'yes'}, {'answer':preview['confirmation_phrase']+' '},
                 {'origin':'assistant'}, {'status':'waiting'}, {'name':'other_tool'}]
        for case in cases:
            with self.subTest(case=case):
                args = self.confirmation(preview,**case)
                with self.assertRaises(ValueError):life.classification_apply(self.native,args)
        args = self.confirmation(preview)
        with self.store._connection() as db:
            payload = json.loads(db.execute('SELECT payload FROM message_tools WHERE message_id=?',(self.native.assistant_message_id,)).fetchone()[0])
            payload[0]['result']['ok'] = False
            db.execute('UPDATE message_tools SET payload=? WHERE message_id=?',(json.dumps(payload),self.native.assistant_message_id))
        with self.assertRaises(ValueError):life.classification_apply(self.native,args)
        self.assertIsNone(self.item(chats[0]))

    def test_apply_rejects_expired_plan_without_refreshing_creation(self):
        chats,mappings,preview = self.preview_batch()
        args = self.confirmation(preview)
        with self.store._connection() as db:
            db.execute("UPDATE session_classification_plans SET created_at='2000-01-01T00:00:00Z'")
        repeated = life.classification_preview(self.native,{'mappings':mappings})
        self.assertEqual(repeated['created_at'],'2000-01-01T00:00:00Z')
        with self.assertRaises(ValueError):life.classification_apply(self.native,args)
        self.assertIsNone(self.item(chats[0]))

    def test_apply_rejects_chat_versions_whole_batch(self):
        chats,mappings,preview = self.preview_batch(2)
        for column,value in [('title','changed'),('title_revision',99),('updated_at','changed'),('archived',1)]:
            with self.subTest(column=column):
                preview = life.classification_preview(self.native,{'mappings':mappings})
                args = self.confirmation(preview)
                with self.store._connection() as db:
                    original = db.execute('SELECT '+column+' FROM chats WHERE id=?',(chats[-1]['id'],)).fetchone()[0]
                    db.execute('UPDATE chats SET '+column+'=? WHERE id=?',(value,chats[-1]['id']))
                with self.assertRaises(ValueError):life.classification_apply(self.native,args)
                self.assertEqual(self.store.organization.list()['items'],[])
                with self.store._connection() as db:
                    db.execute('UPDATE chats SET '+column+'=? WHERE id=?',(original,chats[-1]['id']))

    def test_apply_rejects_target_and_old_item_revision_changes(self):
        item = self.store.organization.create({'project_id':self.project['id'],'title':'target'})
        chats,mappings,preview = self.preview_batch(2,item=item)
        args = self.confirmation(preview)
        self.store.organization.update(dict(id=item['id'],revision=item['revision'],title='changed'))
        with self.assertRaises(ValueError):life.classification_apply(self.native,args)
        self.assertTrue(all(self.item(c) is None for c in chats))
        item = self.store.organization.list()['items'][0]
        self.store.organization.chat({'id':item['id'],'revision':item['revision'],'chat_id':chats[0]['id']})
        preview = life.classification_preview(self.native,{'mappings':mappings})
        args = self.confirmation(preview)
        with self.store._connection() as db:db.execute('UPDATE organization_items SET revision=revision+1 WHERE id=?',(item['id'],))
        with self.assertRaises(ValueError):life.classification_apply(self.native,args)
        self.assertIsNone(self.item(chats[1]))

    def test_preview_rejects_implicit_move_and_cross_project(self):
        chats,mappings,preview = self.preview_batch()
        item = self.store.organization.create({'project_id':self.project['id'],'title':'already assigned'})
        self.store.organization.chat({'id':item['id'],'revision':item['revision'],'chat_id':chats[0]['id']})
        with self.assertRaises(ValueError):life.classification_preview(self.native,{'mappings':mappings})
        foreign_dir=self.root/'foreign';foreign_dir.mkdir()
        foreign=self.store.add_project('foreign',foreign_dir)
        other=self.store.create_chat(foreign['id'],'fixture','model')
        user=self.store.add_message(other['id'],'user','explicit')
        bad=dict(mappings[0],chat_id=other['id'],source_id='message:'+user['id'])
        with self.assertRaises(ValueError):life.classification_preview(self.native,{'mappings':[bad]})
        foreign_item=self.store.organization.create({'project_id':foreign['id'],'title':'foreign'})
        bad=dict(mappings[0]);bad.pop('new_triage');bad['item_id']=foreign_item['id']
        with self.assertRaises(ValueError):life.classification_preview(self.native,{'mappings':[bad]})

    def test_apply_rejects_foreign_context_and_receipt(self):
        _,_,preview=self.preview_batch()
        args=self.confirmation(preview)
        original=self.native.chat_id
        other=self.store.create_chat(self.project['id'],'fixture','model')
        other_assistant=self.store.add_message(other['id'],'assistant','',provider='fixture',model='model',status='pending')
        wrong=self.confirmation(preview,message=other_assistant['id'])
        with self.assertRaises(ValueError):life.classification_apply(self.native,wrong)
        self.native.chat_id=other['id'];self.native.assistant_message_id=other_assistant['id']
        with self.assertRaises(ValueError):life.classification_apply(self.native,args)
        self.native.chat_id=original

    def test_apply_confirmation_can_be_later_same_source_but_not_historical_replay(self):
        old=self.preview_source()
        chats,_,preview=self.preview_batch()
        args=self.confirmation(preview,message=old['id'])
        with self.assertRaises(ValueError):life.classification_apply(self.native,args)
        current=self.preview_source()
        args=self.confirmation(preview,wrapper=False,message=current['id'])
        result=life.classification_apply(self.native,args)
        self.assertTrue(result['applied'])
        self.assertIsNotNone(self.item(chats[0]))

    def test_apply_failure_rolls_back_all_items_links_and_plan(self):
        chats,_,preview=self.preview_batch(2)
        args=self.confirmation(preview)
        original=life.link_item
        calls=[]
        def fail_second(*a,**kw):
            calls.append(1)
            if len(calls)==2:raise ValueError('synthetic failure')
            return original(*a,**kw)
        with patch('session_lifecycle.link_item',side_effect=fail_second):
            with self.assertRaises(ValueError):life.classification_apply(self.native,args)
        self.assertEqual(self.store.organization.list()['items'],[])
        self.assertTrue(all(self.item(c) is None for c in chats))
        self.assertTrue(life.classification_apply(self.native,args)['applied'])

    def test_apply_concurrent_calls_create_one_batch(self):
        _,_,preview=self.preview_batch(2)
        args=self.confirmation(preview)
        results,errors=[],[]
        def apply():
            try:results.append(life.classification_apply(self.native,args))
            except Exception as error:errors.append(error)
        threads=[threading.Thread(target=apply) for _ in range(2)]
        for t in threads:t.start()
        for t in threads:t.join()
        self.assertEqual(errors,[])
        self.assertEqual(sorted(r['idempotent'] for r in results),[False,True])
        self.assertEqual(len(self.store.organization.list()['items']),1)

    def test_old_confirmation_cannot_authorize_new_plan_or_provider(self):
        _,mappings,first=self.preview_batch()
        args=self.confirmation(first)
        mappings[0]['reason']='different explicit reason'
        second=life.classification_preview(self.native,{'mappings':mappings})
        self.assertNotEqual(first['preview_hash'],second['preview_hash'])
        with self.assertRaises(ValueError):life.classification_apply(self.native,dict(args,preview_hash=second['preview_hash']))
        self.native.model='other-model'
        with self.assertRaises(ValueError):life.classification_apply(self.native,args)

if __name__=='__main__':unittest.main()
