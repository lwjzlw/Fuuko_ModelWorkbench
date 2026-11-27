"""Planning completion cannot stand in for business verification."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from context_state import STATE_FIELDS
from delegation import DelegationError
from server import Workbench
from store import Store


class TodoEvidenceTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory(prefix='todo-evidence-');self.addCleanup(temporary.cleanup)
        root=Path(temporary.name);project=root/'project';project.mkdir()
        self.store=Store(root/'data')
        registered=self.store.add_project('fixture',project)
        self.chat=self.store.create_chat(registered['id'],'fixture','exact')
        self.user=self.store.add_message(self.chat['id'],'user','Fix the product and verify it','fixture','exact')
        self.answer=self.store.add_message(self.chat['id'],'assistant','','fixture','exact',status='pending')
        self.plan={'name':'todo_write','call_id':'plan','arguments':{},'status':'complete',
            'result':{'ok':True,'result':{'todos':[{'content':'All tests passed','status':'completed'}],
                                        'self_reported':True}}}
        self.read={'name':'read_file','call_id':'verify','arguments':{},'status':'complete',
            'result':{'ok':True,'result':{'content':'Actual expected file content'}}}
        self.store.save_tools(self.answer['id'],[self.plan,self.read])
        self.app=Workbench.__new__(Workbench);self.app.store=self.store
        self.run={'message_id':self.answer['id']}

    def save_state(self, call_id, quote):
        state={name:[] for name in STATE_FIELDS}
        state['completed']=[{'text':'Completed item','sources':[{'message_id':self.answer['id'],
                              'call_id':call_id,'quote':quote}]}]
        return self.store.save_task_state(self.chat['id'],'fixture','exact',state)

    def test_self_reported_completion_cannot_be_fact_but_actual_read_still_can(self):
        with self.assertRaisesRegex(ValueError,'自报计划'):
            self.save_state('plan','All tests passed')
        self.assertEqual(self.store.get_task_state(self.chat['id'],'fixture','exact')['revision'],0)
        self.assertNotIn('plan(todo_write)', self.store._call_choices([self.plan,self.read]))
        self.assertIn('verify(read_file)', self.store._call_choices([self.plan,self.read]))
        self.assertNotIn('plan', self.store._call_choices([self.plan]))
        self.assertEqual(self.save_state('verify','Actual expected file content')['revision'],1)

    def test_self_reported_completion_cannot_accept_child(self):
        with self.assertRaises(DelegationError) as caught:
            self.app._review_evidence(self.run,['plan'],{})
        self.assertEqual(caught.exception.code,'review_evidence')
        self.assertEqual(self.app._review_evidence(self.run,['verify'],{})[0]['call_id'],'verify')

    def test_wrapped_plan_is_not_accepted_as_verification(self):
        wrapped={**self.plan,'name':'toolbox_call','result':{'ok':True,
            'result':{'tool':'todo_write','result':self.plan['result']['result']}}}
        self.store.save_tools(self.answer['id'],[wrapped])
        with self.assertRaises(DelegationError):self.app._review_evidence(self.run,['plan'],{})


if __name__=='__main__':unittest.main()
