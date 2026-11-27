"""Host review of persisted failed commands; real SQLite and one real PowerShell command."""
import contextlib
import ast
import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

HERE = Path(__file__).resolve()
ROOT = next(path for path in HERE.parents if (path/'server.py').is_file() and (path/'mw_paths.py').is_file())
sys.path.insert(0,str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
source = Path(os.environ.get('REVIEW_FAILURE_SERVER',str(ROOT/'server.py')))
import server as base_server
# Execute the selected methods verbatim, while retaining the real app root for
# platform discovery. Importing a server copied under work/ would relocate ROOT.
tree=ast.parse(source.read_text(encoding='utf-8'),filename=str(source))
workbench=next(node for node in tree.body if isinstance(node,ast.ClassDef) and node.name=='Workbench')
names=('_review_evidence','_handle_delegation')
methods=[node for node in workbench.body if isinstance(node,ast.FunctionDef) and node.name in names]
assert len(methods)==2
namespace=dict(vars(base_server))
exec(compile(ast.Module(body=methods,type_ignores=[]),str(source),'exec'),namespace)
server=SimpleNamespace(Workbench=type('ReviewWorkbench',(base_server.Workbench,),{name:namespace[name] for name in names}))
from delegation import DelegationService
from delegation_client import reply_path
from store import Store


class FailedCommandReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='failed-review-')
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.project=self.root/'project';self.project.mkdir()
        self.app=server.Workbench.__new__(server.Workbench)
        self.app.data_dir=self.root/'data'
        self.app.store=Store(self.app.data_dir)
        self.app.delegations=DelegationService(self.app.data_dir)
        project=self.app.store.add_project('fixture',self.project)
        chat=self.app.store.create_chat(project['id'],'fixture','exact')
        user=self.app.store.add_message(chat['id'],'user','Verify the actual implementation','fixture','exact')
        message=self.app.store.add_message(chat['id'],'assistant','Parent fixture','fixture','exact',status='pending')
        self.run={'id':'a'*32,'chat_id':chat['id'],'message_id':message['id'],'cancel':False}
        self.request={'run_id':self.run['id'],'chat_id':chat['id'],'project_id':project['id'],
                      'assistant_message_id':message['id'],'source_message_id':user['id'],
                      'data_dir':str(self.app.data_dir),'workspace':str(self.project),
                      'provider':'fixture','model':'exact','mode':'full','max_steps':64,
                      'source_fingerprint':'endpoint','delegation_enabled':True,
                      'delegation_protocol_version':2,'messages':[]}
        parent=self.app._delegation_parent(self.run,self.request,1)
        args={'task':'Fix the implementation','context':'','mode':'full','max_steps':2,'timeout_seconds':30}
        row,_=self.app.delegations.store.prepare(parent,'delegate',args)
        self.row=self.app.delegations.store.finish(row['id'],row['generation'],'returned','Candidate delivered',
                                                  {'revision_safe':True})
        self.calls=0

    @staticmethod
    def failed_receipt(name='run_command',**output_changes):
        return {'name':name,'call_id':'check','arguments':{'script':'synthetic test'},'status':'error',
                'result':{'ok':False,'result':{'exit_code':1,'stdout':'FAILED: assertion mismatch',
                                             'stderr':'Traceback: synthetic test assertion',**output_changes}}}

    def save(self,item):
        self.app.store.save_tools(self.run['message_id'],[item])

    def review(self,verdict='needs_revision',calls=None):
        self.calls+=1;identity='review-'+str(self.calls)
        args={'delegation_id':self.row['id'],'result_sha256':self.row['result_sha256'],
              'verdict':verdict,'note':'Cite the actual parent integration outcome',
              'evidence_call_ids':['check'] if calls is None else calls}
        self.app._handle_delegation(self.run,self.request,
            {'action':'review','call_id':identity,'arguments':args,'step':3})
        return json.loads(reply_path(self.request,identity,'review').read_text(encoding='utf-8'))

    def assert_rejected(self,item,verdict='needs_revision'):
        self.save(item)
        answer=self.review(verdict)
        self.assertEqual(answer.get('error_code'),'review_evidence',answer)

    def test_needs_revision_keeps_actual_failed_parent_evidence(self):
        self.save(self.failed_receipt())
        answer=self.review()
        self.assertNotIn('error',answer)
        saved=self.app.delegations.store.get(self.row['id'])
        self.assertEqual(saved['parent_acceptance'],'needs_revision')
        self.assertEqual(saved['result_text'],self.row['result_text'])
        evidence=saved['review']['evidence'][0]
        self.assertEqual((evidence['call_id'],evidence['message_id']),('check',self.run['message_id']))
        from context_state import safe_text
        expected=hashlib.sha256(safe_text(self.failed_receipt()['result']).encode()).hexdigest()
        self.assertEqual(evidence['receipt_sha256'],expected)

    def test_rejected_review_can_cite_nonzero_command_session(self):
        self.save(self.failed_receipt('command_session',running=False,session_id='session'))
        answer=self.review('rejected')
        self.assertNotIn('error',answer)
        self.assertEqual(answer['result']['parent_acceptance'],'rejected')

    def test_accepted_never_accepts_nonzero_exit_or_error_payload(self):
        for name in ('run_command','command_session'):
            with self.subTest(name=name):
                self.assert_rejected(self.failed_receipt(name),'accepted')
        self.assertEqual(self.app.delegations.store.get(self.row['id'])['parent_acceptance'],'pending')

    def test_successful_parent_command_and_read_keep_accepted_behavior(self):
        for name,output in (('run_command',{'exit_code':0}),('command_session',{'exit_code':0,'running':False}),
                            ('read_file',{'content':'real source'})):
            with self.subTest(name=name):
                self.save({'name':name,'call_id':'check','arguments':{},'status':'complete',
                           'result':{'ok':True,'result':output}})
                self.assertEqual(self.review('accepted')['result']['parent_acceptance'],'accepted')

    def test_timeout_cancel_running_unknown_exit_and_tool_error_refused(self):
        changes=[{'timed_out':True},{'cancelled':True},{'running':True},{'running':None},
                 {'isError':True},{'exit_code':None},{'exit_code':False},{'exit_code':'1'},
                 {'exit_code':0},{'output_archived':False},{'error':{'code':'host_failure'}}]
        for change in changes:
            with self.subTest(change=change):self.assert_rejected(self.failed_receipt(**change))

    def test_contradictory_status_or_ok_and_missing_result_are_not_failed_commands(self):
        for status,ok in (('complete',True),('complete',False),('error',True),('running',False),('cancelled',False)):
            item=self.failed_receipt();item['status']=status;item['result']['ok']=ok
            with self.subTest(status=status,ok=ok):self.assert_rejected(item)
        item=self.failed_receipt();item['result']={'ok':False,'error':{'code':'io','message':'host failed'}}
        self.assert_rejected(item)

    def test_host_exception_or_evidence_save_failure_with_result_is_rejected(self):
        for extra in ({'error':{'code':'evidence_save','message':'save failed'}},
                      {'error':{}},{'evidence_saved':False}):
            item=self.failed_receipt();item['result'].update(extra)
            with self.subTest(extra=extra):self.assert_rejected(item)

    def test_complete_archived_failure_preview_can_still_support_negative_review(self):
        self.save(self.failed_receipt(output_archived=True,truncated=True,
                                      output_capture={'complete':True}))
        answer=self.review()
        self.assertNotIn('error',answer)
        self.assertEqual(answer['result']['parent_acceptance'],'needs_revision')

    def test_failed_noncommand_delegation_or_wrapped_command_not_admitted(self):
        for name in ('read_file','delegate_task','delegation_revise','delegation_read','delegation_review'):
            with self.subTest(name=name):self.assert_rejected(self.failed_receipt(name))
        wrapped=self.failed_receipt('toolbox_call')
        wrapped['result']['result']={'tool':'run_command','result':{'exit_code':1}}
        self.assert_rejected(wrapped)

    def test_other_run_or_child_message_receipt_does_not_belong_to_parent(self):
        for origin in ('assistant','delegation'):
            other=self.app.store.add_message(self.run['chat_id'],'assistant','Other run','fixture','exact',origin=origin)
            self.app.store.save_tools(other['id'],[self.failed_receipt()])
            self.assertEqual(self.review().get('error_code'),'review_evidence')

    def test_duplicate_call_receipts_are_ambiguous(self):
        self.app.store.save_tools(self.run['message_id'],[self.failed_receipt(),self.failed_receipt()])
        self.assertEqual(self.review().get('error_code'),'review_evidence')

    def test_invalid_verdict_is_checked_before_verification_callback(self):
        self.save(self.failed_receipt())
        with patch.object(self.app,'_review_evidence',side_effect=AssertionError('must not verify')) as verify:
            answer=self.review('not-a-verdict')
        self.assertEqual(answer.get('error_code'),'arguments')
        verify.assert_not_called()

    def test_verification_default_does_not_relax_success_gate(self):
        self.save(self.failed_receipt())
        from delegation import DelegationError
        with self.assertRaises(DelegationError):
            self.app._review_evidence(self.run,['check'],self.row)

    @unittest.skipUnless(os.name=='nt','PowerShell integration fixture')
    def test_real_nonzero_command_batch_persists_and_supports_needs_revision(self):
        import local_settings
        from native_tools import NativeTools
        from ai_platform.agent_runtime.tool_batch import ToolBatchHooks,run_tool_batch
        with patch.object(local_settings,'tool_services_dir',return_value=self.root/'services'):
            tools=NativeTools(self.request)
        self.addCleanup(tools.close)
        hooks=ToolBatchHooks(begin_batch=lambda:None,before_group=lambda:None,
            parallel_ready=lambda:False,measure_group=lambda batch:contextlib.nullcontext({}),
            execute=lambda call:tools.call_bound(call['name'],call['arguments'],call['id']),
            read_pair=lambda batch:[],remember=lambda *a:None,persist=tools.record_tool_receipt,
            emit=lambda *a,**kw:None,track_failure=lambda *a:False,render=json.dumps,
            record_readback=lambda *a:None,evidence_message_id=self.run['message_id'])
        run_tool_batch([{'id':'check','name':'run_command','arguments':{
            'script':"Write-Output 'synthetic integration assertion failed'\nexit 3"}}],hooks=hooks)
        with self.app.store._connection() as db:
            ledger=json.loads(db.execute('SELECT payload FROM message_tools WHERE message_id=?',
                (self.run['message_id'],)).fetchone()['payload'])
        self.assertEqual(ledger[0]['status'],'error')
        self.assertIs(ledger[0]['result']['ok'],False)
        self.assertEqual(ledger[0]['result']['result']['exit_code'],3)
        self.assertNotIn('error',ledger[0]['result'])
        answer=self.review()
        self.assertNotIn('error',answer)
        self.assertEqual(answer['result']['parent_acceptance'],'needs_revision',answer)


if __name__=='__main__':unittest.main()
