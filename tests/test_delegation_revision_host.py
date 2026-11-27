"""Host metadata, public command references and revision protocol gates."""
import contextlib
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import server
import worker
import local_settings
from delegation import DelegationService
from store import Store


class RevisionHostTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='revision-host-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name); self.project = self.root / 'project'; self.project.mkdir()
        self.store = Store(self.root / 'data'); project = self.store.add_project('fixture', self.project)
        self.chat = self.store.create_chat(project['id'], 'fixture', 'exact')
        user = self.store.add_message(self.chat['id'], 'user', 'fixture', 'fixture', 'exact')
        self.message = self.store.add_message(self.chat['id'], 'assistant', '', 'fixture', 'exact', 'pending')
        self.app = server.Workbench.__new__(server.Workbench)
        self.app.store = self.store; self.app.delegations = DelegationService(self.root / 'data')
        self.request = worker.checked_request(dict(provider='fixture', model='exact', workspace=str(self.project),
            data_dir=str(self.root / 'data'), project_id=project['id'], run_id='1'*32, chat_id=self.chat['id'],
            source_message_id=user['id'], assistant_message_id=self.message['id'], messages=[{'role':'user','content':'fixture'}],
            mode='full', interactive=True, delegation_enabled=True, max_steps=8))
        self.enterContext(patch.object(local_settings, 'tool_services_dir', return_value=self.root / 'services'))

    def capture(self, version, replies=None):
        captured = {}
        replies = replies or [{'text': 'done', 'calls': []}]
        class Session:
            def __init__(self, **kwargs): captured.update(kwargs); self.index = 0
            def step(self, **kwargs):
                result = replies[min(self.index, len(replies)-1)]; self.index += 1; return result
        request = {**self.request, 'delegation_protocol_version': version}
        with patch.object(worker, 'global_rules', return_value=''), contextlib.redirect_stdout(io.StringIO()):
            worker.run(request, session_factory=Session)
        return captured

    def test_old_host_does_not_advertise_unsupported_revision(self):
        old = self.capture(0)
        self.assertNotIn('delegation_revise', [item['name'] for item in old['tools']])
        new = self.capture(2)
        self.assertIn('delegation_revise', [item['name'] for item in new['tools']])
        self.assertIn('不退款', new['system'])

    def test_revision_charge_counts_towards_parent_tree_budget(self):
        replies = [{'text':'', 'calls':[{'id':'revision-call','name':'delegation_revise',
            'arguments':{'delegation_id':'a'*32,'result_sha256':'b'*64,'feedback':'fix'}}]}, {'text':'done','calls':[]}]
        with patch('delegation_client.call', return_value={'charged_steps':8,'status':'returned','result':'done'}):
            with self.assertRaises(worker.ToolError) as caught: self.capture(2, replies)
        self.assertEqual(caught.exception.code, 'tree_budget')

    def test_revision_safe_requires_saved_known_workspace_settlement(self):
        child = {'status':'complete','text':'done','dev_copy_plan':{'source':str(self.project)},
            'host_result_saved':True,'host_result':{'kind':'dev_copy','status':'merged',
            'settlement_persisted':True,'uncertain_files':[],'application_state':'applied','copy_presence':'missing'}}
        self.app.runs = {'child': child}
        self.assertTrue(self.app._wait_child({'run_id':'child'})['revision_safe'])
        for change in ({'settlement_persisted':False}, {'uncertain_files':['x']},
                       {'application_state':'unknown'}, {'status':'kept','copy_presence':'missing'}):
            with self.subTest(change=change):
                self.app.runs['child'] = {**child, 'host_result':{**child['host_result'],**change}}
                self.assertFalse(self.app._wait_child({'run_id':'child'})['revision_safe'])
        self.app.runs['child'] = {**child, 'host_result_saved':False}
        self.assertFalse(self.app._wait_child({'run_id':'child'})['revision_safe'])

    def test_terminal_status_cannot_hide_an_unsettled_process(self):
        from delegation import DelegationError
        process = Mock(); process.poll.return_value = None
        self.app.runs = {'child': {'status':'complete','text':'done','process':process}}
        with self.assertRaises(DelegationError) as caught:
            self.app._wait_child({'run_id':'child'})
        self.assertEqual(caught.exception.code, 'delegation_unsettled')
        process.poll.return_value = 0
        self.assertEqual(self.app._wait_child({'run_id':'child'})['status'], 'complete')

    def test_command_links_are_bound_direct_readbacks_not_verdicts(self):
        parent = {'run_id':'parent','chat_id':'parent-chat','message_id':'parent-message',
            'project_id':self.request['project_id'],'provider':'fixture','model':'exact','mode':'full','depth':0,
            'endpoint_fingerprint':'endpoint','max_steps':40,'current_step':1}
        args = {'task':'fixture','context':'','mode':'full','max_steps':2,'timeout_seconds':30}
        record, _ = self.app.delegations.store.prepare(parent, 'child-call', args)
        self.app.delegations.store.attach(record['id'],record['generation'],
            {'run_id':record['child_run_id'],'chat_id':self.chat['id'],'message_id':self.message['id']})
        self.app.delegations.store.finish(record['id'],record['generation'],'returned','done',{'revision_safe':True})
        tools = [{'name':'run_command','call_id':'test-'+str(i),'arguments':{'script':'synthetic'},
            'status':'complete' if i % 2 == 0 else 'error',
            'result':{'ok':i % 2 == 0,'result':{'exit_code':i % 2,'stdout':'fixture-'+str(i)}}} for i in range(5)]
        self.store.save_tools(self.message['id'], tools)
        output = self.app._child_command_references({'delegation_id':record['id']})
        self.assertEqual(len(output['command_evidence']), 3)
        self.assertNotIn('accepted', output)
        for reference in output['command_evidence']:
            read = reference['read_arguments']
            actual = self.store.get_history_evidence(self.chat['id'],'fixture','exact',self.message['id'],
                read['call_id'],expected_sha256=read['sha256'])
            self.assertIn('fixture-', actual['content'])
        self.assertTrue(any(row['tool_status']=='error' for row in output['command_evidence']))
        tools[-1]['result']['result']['stdout'] = 'changed'
        self.store.save_tools(self.message['id'],tools)
        last = output['command_evidence'][-1]['read_arguments']
        with self.assertRaises(ValueError):
            self.store.get_history_evidence(self.chat['id'],'fixture','exact',self.message['id'],
                last['call_id'],expected_sha256=last['sha256'])


if __name__ == '__main__':
    unittest.main()
