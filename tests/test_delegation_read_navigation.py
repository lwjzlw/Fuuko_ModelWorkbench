"""Actual host/read store: bounded child references stay in the correct namespace."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import server
from delegation import DelegationService
from delegation_client import reply_path
from store import Store

class DelegationReadNavigationTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory(prefix='read-navigation-');self.addCleanup(temp.cleanup)
        self.root=Path(temp.name);project=self.root/'project';project.mkdir()
        self.app=server.Workbench.__new__(server.Workbench)
        self.app.store=Store(self.root/'data');self.app.delegations=DelegationService(self.root/'data')
        registered=self.app.store.add_project('fixture',project)
        self.parent_chat=self.app.store.create_chat(registered['id'],'fixture','exact')
        message=self.app.store.add_message(self.parent_chat['id'],'assistant','parent','fixture','exact')
        self.run={'id':'a'*32,'chat_id':self.parent_chat['id'],'message_id':message['id'],'cancel':False}
        self.request={'data_dir':str(self.root/'data'),'run_id':self.run['id'],'project_id':registered['id'],
            'provider':'fixture','model':'exact','mode':'full','max_steps':48,'source_fingerprint':'endpoint',
            'delegation_enabled':True,'delegation_protocol_version':2}
        parent=self.app._delegation_parent(self.run,self.request,1)
        self.record,_=self.app.delegations.store.prepare(parent,'child',{'task':'fixture','context':'',
            'mode':'full','max_steps':2,'timeout_seconds':30})
        self.child=self.app.store.create_chat(registered['id'],'fixture','exact')
        self.message=self.app.store.add_message(self.child['id'],'assistant','child evidence','fixture','exact')
        self.app.delegations.store.attach(self.record['id'],self.record['generation'],
            {'run_id':self.record['child_run_id'],'chat_id':self.child['id'],'message_id':self.message['id']})
        self.app.delegations.store.finish(self.record['id'],self.record['generation'],'returned','done',{})
        self.count=0

    def save_commands(self,count):
        self.app.store.save_tools(self.message['id'],[{'name':'run_command','call_id':'cmd-'+str(i),
            'arguments':{'script':'synthetic'},'status':'complete',
            'result':{'ok':True,'result':{'exit_code':0,'stdout':'actual-'+str(i)}}} for i in range(count)])

    def call(self,args,run=None):
        self.count+=1;call_id='read-'+str(self.count)
        self.app._handle_delegation(run or self.run,self.request,
            {'action':'read','call_id':call_id,'arguments':args,'step':2})
        return json.loads(reply_path(self.request,call_id,'read').read_text(encoding='utf-8'))

    def test_index_direct_refs_work_without_changing_content_or_source_hash(self):
        self.save_commands(5)
        args={'delegation_id':self.record['id'],'source':'evidence','limit':40}
        page=self.call(args)['result']
        direct=self.app.store.get_history_evidence(self.child['id'],'fixture','exact',self.message['id'],limit=40)
        for key in ('content','source_sha256','offset','next_offset','total_chars'):
            self.assertEqual(page[key],direct[key])
        self.assertEqual(page['read_tool'],'delegation_read');self.assertTrue(page['command_evidence_partial'])
        self.assertEqual(len(page['command_evidence']),3)
        self.assertIn('不能用于父任务',page['read_note'])
        for ref in page['command_evidence']:
            self.assertEqual(ref['read_tool'],'delegation_read')
            result=self.call(ref['read_arguments'])['result']
            self.assertIn('actual-',result['content']);self.assertIsNone(result['next_read_arguments'])
            self.assertEqual(result['source_sha256'],ref['read_arguments']['sha256'])

    def test_paging_keeps_exact_child_call_and_hash_and_stops_at_eof(self):
        self.save_commands(1)
        page=self.call({'delegation_id':self.record['id'],'source':'evidence','call_id':'cmd-0','limit':7})['result']
        content=page['content'];digest=page['source_sha256']
        while page['next_read_arguments'] is not None:
            args=page['next_read_arguments'];self.assertEqual(args['sha256'],digest)
            self.assertEqual(args['call_id'],'cmd-0');page=self.call(args)['result'];content+=page['content']
        direct=self.app.store.get_history_evidence(self.child['id'],'fixture','exact',self.message['id'],'cmd-0')
        self.assertEqual(content,direct['content'])

    def test_truncated_tool_index_can_page_body_for_later_command(self):
        self.save_commands(60)
        page=self.call({'delegation_id':self.record['id'],'source':'evidence','limit':512})['result']
        self.assertTrue(page['tool_index_truncated']);self.assertTrue(page['command_evidence_partial'])
        self.assertNotIn('cmd-59',[ref['call_id'] for ref in page['command_evidence']])
        content=page['content']
        while page['next_read_arguments']:
            page=self.call(page['next_read_arguments'])['result'];content+=page['content']
        self.assertIn('cmd-59',content)
        self.assertIn('actual-59',self.call({'delegation_id':self.record['id'],'source':'evidence','call_id':'cmd-59'})['result']['content'])

    def test_stale_hash_and_other_parent_are_still_rejected(self):
        self.save_commands(1)
        ref=self.call({'delegation_id':self.record['id'],'source':'evidence'})['result']['command_evidence'][0]
        refused=self.call({**ref['read_arguments'],'sha256':'b'*64});self.assertIn('error',refused)
        refused=self.call(ref['read_arguments'],{**self.run,'chat_id':'other-chat'});self.assertIn('error',refused)
        with self.assertRaises(ValueError):
            self.app.store.get_history_evidence(self.parent_chat['id'],'fixture','exact',self.message['id'],'cmd-0')

    def test_pending_result_is_not_mislabelled_as_completed_page(self):
        result=self.app._delegation_read_navigation({'pending':True,'delegation_id':self.record['id']},self.record['id'],'result','',6)
        self.assertTrue(result['pending']);self.assertIsNone(result['next_read_arguments'])

    def test_result_pages_use_result_digest(self):
        page=self.call({'delegation_id':self.record['id'],'source':'result','limit':2})['result']
        self.assertEqual(page['next_read_arguments']['sha256'],page['sha256'])
        self.assertEqual(self.call(page['next_read_arguments'])['result']['text'],'ne')

if __name__=='__main__':unittest.main()
