"""Synthetic SQLite/devcopy/native-read fixtures; no process/model/network IO."""
import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
ROOT = next(path for path in HERE.parents if (path/'server.py').exists())
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(HERE))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import revision_materials as recovery
import server
from dev_copy import DevCopies
from delegation import DelegationService, checked_revision
from native_tools import NativeTools
from store import Store


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        scratch = HERE/'test-work'; scratch.mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=scratch, prefix='recovery-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.workspace = self.root/'project'; (self.workspace/'src').mkdir(parents=True)
        (self.workspace/'src/a.py').write_bytes(b'initial\n')
        (self.workspace/'sibling.py').write_bytes(b'peer original\n')
        self.data = self.root/'data'
        self.store = Store(self.data)
        self.project = self.store.add_project('fixture', self.workspace)
        self.parent_chat = self.store.create_chat(self.project['id'],'fixture','exact')
        self.parent_message = self.store.add_message(self.parent_chat['id'],'assistant','','fixture','exact','pending')
        self.parent_run = {'id':'parent-run','chat_id':self.parent_chat['id'],
            'message_id':self.parent_message['id'],'status':'running','cancel':False}
        self.request = {'mode':'full','delegation_depth':0,'project_id':self.project['id'],
            'provider':'fixture','model':'exact','source_fingerprint':'endpoint','workspace':str(self.workspace)}
        self.parent = {'run_id':'parent-run','chat_id':self.parent_chat['id'],'message_id':self.parent_message['id'],
            'project_id':self.project['id'],'provider':'fixture','model':'exact','endpoint_fingerprint':'endpoint',
            'mode':'full','depth':0,'max_steps':200,'current_step':1}
        self.service = DelegationService(self.data)
        self.source,_ = self.service.store.prepare(self.parent,'original',{'task':'edit src/a.py','context':'',
            'scope':['src/a.py'],'mode':'full','max_steps':12,'timeout_seconds':30})
        old_chat = self.store.create_chat(self.project['id'],'fixture','exact',origin='delegation')
        old_message = self.store.add_message(old_chat['id'],'assistant','unfinished','fixture','exact','error')
        self.service.store.attach(self.source['id'],self.source['generation'],
            {'run_id':self.source['child_run_id'],'chat_id':old_chat['id'],'message_id':old_message['id']})
        self.copies = DevCopies(self.data)
        old_copy = self.copies.create(self.workspace,owner_run=self.source['child_run_id'],reason='delegation')
        self.old_copy = Path(old_copy['copy'])
        (self.old_copy/'src/a.py').write_bytes(b'old unaccepted candidate\n')
        process = Mock(); process.poll.return_value = 0
        self.old_run = {'id':self.source['child_run_id'],'chat_id':old_chat['id'],'message_id':old_message['id'],
            'delegation_id':self.source['id'],'parent_run_id':'parent-run','status':'error','cancel':False,
            'process':process,'dev_copy':old_copy['id'],
            'dev_copy_plan':{'source':str(self.workspace),'target':str(self.workspace),'shared_root':str(self.workspace)}}
        self.app = server.Workbench.__new__(server.Workbench)
        self.app.data_dir=self.data; self.app.store=self.store; self.app.delegations=self.service
        self.app.emit=lambda *a,**k:None
        self.app._source_fingerprint=lambda *a:'endpoint'
        self.app._close_dev_copy(self.old_run,False)
        self.store.save_host_result(old_message['id'],self.old_run['host_result'])
        self.old_run['host_result_saved']=True
        self.source=self.service.store.finish(self.source['id'],self.source['generation'],'budget_exhausted',
            'unfinished candidate',{'revision_safe':True},stop_reason='step_limit')
        self.service.store.review(self.source['id'],self.parent,'needs_revision','fix edge case',self.source['result_sha256'],[])
        self.revision,_=self.service.store.prepare_revision(self.parent,'revision',checked_revision({
            'delegation_id':self.source['id'],'result_sha256':self.source['result_sha256'],
            'feedback':'fix only assigned scope','max_steps':12,'timeout_seconds':30}))
        # A peer changed shared source after the failed attempt; do not overwrite it.
        (self.workspace/'src/a.py').write_bytes(b'new parent and peer version\n')
        (self.workspace/'sibling.py').write_bytes(b'peer current\n')
        new_copy=self.copies.create(self.workspace,owner_run=self.revision['child_run_id'],reason='delegation')
        self.new_copy=Path(new_copy['copy'])
        new_chat=self.store.create_chat(self.project['id'],'fixture','exact',origin='delegation')
        new_user=self.store.add_message(new_chat['id'],'user','revision','fixture','exact')
        new_message=self.store.add_message(new_chat['id'],'assistant','','fixture','exact','pending')
        self.child={'id':self.revision['child_run_id'],'chat_id':new_chat['id'],'message_id':new_message['id'],
            'delegation_id':self.revision['id'],'parent_run_id':'parent-run','status':'running','cancel':False,
            'process':None,'dev_copy':new_copy['id']}
        self.child_request={**self.request,'run_id':self.child['id'],'workspace':str(self.new_copy),
            'data_dir':str(self.data),'chat_id':new_chat['id'],'source_message_id':new_user['id'],
            'assistant_message_id':new_message['id'],'delegation_depth':1,'messages':[{'role':'user','content':'revision'}],
            'dev_copy':{'id':new_copy['id'],'copy':new_copy['copy'],'origins':[str(self.workspace)],'shared_root':str(self.workspace)}}
        self.app.runs={self.old_run['id']:self.old_run,self.child['id']:self.child}

    def install(self):
        return recovery.install_recovery_snapshot(self.app,self.parent_run,self.request,self.revision,self.child,self.child_request)

    def edit_copy_record(self, identity, change):
        record=self.copies.get(identity); change(record); self.copies._save(record)

    def test_snapshot_is_readable_material_only_and_preserves_peer_business_source(self):
        result=self.install(); self.assertTrue(result['available'],result)
        entry=result['files'][0]
        material=self.new_copy/entry['material_path']
        self.assertEqual(material.read_bytes(),b'old unaccepted candidate\n')
        self.assertEqual(entry['sha256'],hashlib.sha256(material.read_bytes()).hexdigest())
        self.assertEqual((self.new_copy/'src/a.py').read_bytes(),b'new parent and peer version\n')
        self.assertEqual((self.new_copy/'sibling.py').read_bytes(),b'peer current\n')
        self.assertEqual((self.workspace/'src/a.py').read_bytes(),b'new parent and peer version\n')
        self.assertFalse(result['accepted'])
        self.assertNotIn(str(self.old_copy),json.dumps(result,ensure_ascii=False))
        with patch('local_settings.tool_services_dir',return_value=self.root/'services'):
            tools=NativeTools(self.child_request)
            try:
                read=tools.call_bound('read_file',{'path':entry['material_path']},'read-material')
                self.assertIn('old unaccepted candidate',read['content'])
            finally: tools.close()
        current=self.service.store.get(self.source['id'])
        self.assertEqual(current['status'],'budget_exhausted')
        self.assertEqual(current['parent_acceptance'],'needs_revision')
        self.assertEqual(self.copies.get(self.old_run['dev_copy'])['status'],'kept')

    def test_materials_do_not_merge_but_business_change_can_merge(self):
        result=self.install(); self.assertTrue(result['available'],result)
        (self.new_copy/'src/a.py').write_bytes(b'new independently reviewed revision\n')
        merged=self.copies.merge(self.child['dev_copy'])
        self.assertEqual((self.workspace/'src/a.py').read_bytes(),b'new independently reviewed revision\n')
        self.assertFalse((self.workspace/'work').exists())
        self.assertTrue((self.new_copy/result['manifest_path']).exists())
        self.assertTrue(any('work' in str(row) for row in merged['merge']['retained']))

    def test_second_install_never_overwrites_material(self):
        first=self.install(); self.assertTrue(first['available'],first)
        path=self.new_copy/first['files'][0]['material_path']; before=path.read_bytes()
        second=self.install(); self.assertFalse(second['available'])
        self.assertEqual(path.read_bytes(),before)

    def test_live_missing_or_unknown_old_process_is_not_reused(self):
        for value in (None,False):
            with self.subTest(value=value):
                self.old_run['process'].poll.return_value=value
                self.assertFalse(self.install()['available'])
        self.old_run['process']=None
        self.assertFalse(self.install()['available'])

    def test_unsaved_or_changed_settlement_is_not_reused(self):
        self.old_run['host_result_saved']=False
        self.assertFalse(self.install()['available'])
        self.old_run['host_result_saved']=True
        self.old_run['host_result']['uncertain_files']=['src/a.py']
        self.assertFalse(self.install()['available'])

    def test_owner_state_root_and_record_id_changes_are_rejected(self):
        identity=self.old_run['dev_copy']; original=self.copies.get(identity)
        for key,value in (('owner_run','another-run'),('status','active'),('id','other'),
                          ('target',str(self.root)),('shared_root',str(self.root)),('copy',str(self.root))):
            with self.subTest(key=key):
                changed=copy.deepcopy(original); changed[key]=value; self.copies._save(changed) if key!='id' else None
                if key=='id':
                    (self.copies.root/identity/'devcopy.json').write_text(json.dumps(changed),encoding='utf-8')
                self.assertFalse(self.install()['available'])
                self.copies._save(original)

    def test_stale_endpoint_review_and_cross_parent_are_rejected(self):
        self.app._source_fingerprint=lambda *a:'changed'
        self.assertFalse(self.install()['available'])
        self.app._source_fingerprint=lambda *a:'endpoint'
        self.parent_run['id']='other-parent'
        self.assertFalse(self.install()['available'])
        self.parent_run['id']='parent-run'
        with self.service.store.connection() as db:
            db.execute('UPDATE delegations SET result_text=? WHERE id=?',('stale',self.source['id']))
        self.assertFalse(self.install()['available'])

    def test_scope_is_bounded_explicit_relative_text_files_only(self):
        for values in ([],['../src/a.py'],['/src/a.py'],['C:/src/a.py'],['work/x'],['.env'],
                       ['src/*.py'],['src/a.py','SRC/A.PY']):
            with self.subTest(values=values),self.assertRaises(recovery.Unavailable):
                recovery.scope_files(values)
        with patch.object(recovery,'scope_files',return_value=['src']):
            self.assertFalse(self.install()['available'])
        (self.old_copy/'src/a.py').write_bytes(b'\0binary')
        self.assertFalse(self.install()['available'])

    def test_hardlinked_old_file_is_not_read_as_recovery_material(self):
        external=self.root/'external.py'; external.write_bytes(b'external')
        path=self.old_copy/'src/a.py'; path.unlink()
        os.link(external,path)
        self.assertFalse(self.install()['available'])
        self.assertEqual(external.read_bytes(),b'external')

    @unittest.skipUnless(os.name=='nt','Windows junction fixture')
    def test_old_scope_or_new_material_junction_is_rejected(self):
        import _winapi
        target=self.root/'outside'; target.mkdir(); (target/'a.py').write_bytes(b'outside')
        oldsrc=self.old_copy/'src'; moved=self.old_copy/'src-held'; oldsrc.rename(moved)
        _winapi.CreateJunction(str(target),str(oldsrc))
        try:
            self.assertFalse(self.install()['available'])
        finally:
            os.rmdir(oldsrc); moved.rename(oldsrc)
        _winapi.CreateJunction(str(target),str(self.new_copy/'work'))
        try:
            self.assertFalse(self.install()['available'])
            self.assertEqual(sorted(p.name for p in target.iterdir()),['a.py'])
        finally: os.rmdir(self.new_copy/'work')

    def test_size_or_record_drift_yields_no_ready_material(self):
        with patch.object(recovery,'MAX_FILE_BYTES',4):
            self.assertFalse(self.install()['available'])
        real=recovery.checked_state; calls=[]
        def changed(*args):
            value=real(*args); calls.append(1)
            if len(calls)==2:
                (self.old_copy/'src/a.py').write_bytes(b'changed while listing\n')
            return value
        with patch.object(recovery,'checked_state',side_effect=changed):
            self.assertFalse(self.install()['available'])
        self.assertFalse((self.new_copy/'work').exists())

    def test_sensitive_names_or_content_are_not_repackaged(self):
        for path in ('.env','.env.example','src/auth.json','credentials/token.txt','src/key.pem',
                     '.codex/config.toml','.aws/config','.npmrc'):
            with self.subTest(path=path),self.assertRaises(recovery.Unavailable):
                recovery.scope_files([path])
        (self.old_copy/'src/a.py').write_text('api_key = "synthetic_key_123456789"',encoding='utf-8')
        result=self.install()
        self.assertFalse(result['available']); self.assertEqual(result['reason'],'sensitive_content')
        self.assertNotIn('synthetic_key',json.dumps(result))
        self.assertFalse((self.new_copy/'work').exists())

    def test_protected_source_ancestor_cannot_be_laundered_by_snapshot(self):
        for ancestor in ('.codex','.aws','credentials','.kimi-code'):
            with self.subTest(ancestor=ancestor),self.assertRaises(recovery.Unavailable):
                recovery.check_original_path(self.root/ancestor/'ordinary-project/src/a.py')
        real=recovery.checked_state
        for field in ('source','shared_root'):
            def protected(*args):
                state=list(real(*args)); state[2]=copy.deepcopy(state[2])
                state[2][field]=str(self.root/'.codex'/'ordinary-project')
                return tuple(state)
            with self.subTest(field=field),patch.object(recovery,'checked_state',side_effect=protected):
                result=self.install()
                self.assertFalse(result['available'])
                self.assertEqual(result['reason'],'source_path_sensitive')
        self.assertFalse((self.new_copy/'work').exists())

    def test_foreign_new_owner_or_started_worker_is_rejected(self):
        self.child['process']=Mock()
        self.assertFalse(self.install()['available'])
        self.child['process']=None
        self.child_request['source_fingerprint']='different'
        self.assertFalse(self.install()['available'])
        self.child_request['source_fingerprint']='endpoint'
        self.edit_copy_record(self.child['dev_copy'],lambda row:row.update(owner_run='another'))
        self.assertFalse(self.install()['available'])

    def test_failed_snapshot_write_never_publishes_ready_manifest(self):
        original=recovery.write_new; writes=[]
        def fail(path,raw):
            writes.append(path)
            if len(writes)==2: raise OSError('synthetic failed write')
            return original(path,raw)
        with patch.object(recovery,'write_new',side_effect=fail):
            result=self.install()
        self.assertFalse(result['available'])
        directory=self.new_copy/'work'/('.mw-revision-'+self.revision['id'])
        self.assertTrue((directory/'UNACCEPTED.txt').exists())
        self.assertFalse((directory/'manifest.json').exists())
        self.assertEqual((self.new_copy/'src/a.py').read_bytes(),b'new parent and peer version\n')


if __name__=='__main__': unittest.main()
