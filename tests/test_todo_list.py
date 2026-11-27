"""DSH-compatible planning semantics and real native receipt integration, offline."""
import contextlib
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = next(path for path in HERE.parents if (path/'mw_paths.py').exists())
sys.path.insert(0,str(ROOT)); sys.path.insert(0,str(HERE))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from todo_list import TodoList, TODO_SCHEMA, record_todo_receipt
import native_tools
from native_tools import NativeTools, ToolError
from store import Store
from ai_platform.agent_runtime.tool_batch import ToolBatchHooks, run_tool_batch


class TodoTests(unittest.TestCase):
    def test_schema_is_only_the_complete_content_status_list(self):
        schema=TODO_SCHEMA['parameters']
        self.assertEqual(schema['required'],['todos'])
        self.assertEqual(set(schema['properties']),{'todos'})
        item=schema['properties']['todos']['items']
        self.assertEqual(set(item['properties']),{'content','status'})
        self.assertEqual(item['properties']['status']['enum'],['pending','in_progress','completed'])

    def test_trim_replace_clear_and_counts_match_dsh(self):
        plan=TodoList('run')
        self.assertIsNone(plan.snapshot())
        first=plan.write([{'content':'  检查价格  ','status':'in_progress'},{'content':'运行测试','status':'pending'}])
        self.assertEqual(first['todos'][0]['content'],'检查价格')
        self.assertEqual(first['counts'],{'pending':1,'inProgress':1,'completed':0})
        last=plan.write([{'content':'运行测试','status':'completed'}])
        self.assertEqual(len(last['todos']),1)
        self.assertEqual(last['counts']['completed'],1)
        self.assertTrue(last['self_reported'])
        self.assertNotIn('accepted',last)
        self.assertEqual(plan.write([])['todos'],[])

    def test_parallel_policy_matches_upstream_not_exactly_one(self):
        active=[{'content':'A','status':'in_progress'},{'content':'B','status':'in_progress'}]
        self.assertEqual(TodoList('parallel').write(active)['counts']['inProgress'],2)
        single=TodoList('single',allow_parallel=False)
        with self.assertRaises(ValueError):single.write(active)
        self.assertEqual(single.write([{'content':'A','status':'pending'}])['counts']['inProgress'],0)

    def test_invalid_updates_leave_last_good_list_intact(self):
        plan=TodoList('run'); before=plan.write([{'content':'A','status':'pending'}])
        invalid=['bad',[{'content':' ','status':'pending'}],[{'content':'A','status':'doing'}],
            [{'content':'A','status':'pending','quote':'not required'}],
            [{'content':' A ','status':'pending'},{'content':'A','status':'completed'}],
            [{'content':123,'status':'pending'}],[{'content':'a'*301,'status':'pending'}]]
        for value in invalid:
            with self.subTest(value=value),self.assertRaises(ValueError):plan.write(value)
            self.assertEqual(plan.snapshot(),before)

    def test_parent_child_and_later_run_have_independent_state(self):
        parent=TodoList('parent'); child=TodoList('child'); later=TodoList('later')
        parent.write([{'content':'父集成','status':'in_progress'}])
        child.write([{'content':'子实现','status':'completed'}])
        self.assertIsNone(later.snapshot())
        self.assertEqual(parent.snapshot()['todos'][0]['status'],'in_progress')
        self.assertEqual(child.snapshot()['todos'][0]['content'],'子实现')

    def test_input_output_and_checkpoint_are_deep_copies(self):
        plan=TodoList('run'); supplied=[{'content':'A','status':'pending'}]
        result=plan.write(supplied); supplied[0]['content']='injected'
        result['todos'][0]['status']='completed'
        checkpoint=plan.snapshot(); checkpoint['todos'].clear()
        self.assertEqual(plan.snapshot()['todos'],[{'content':'A','status':'pending'}])

    def test_cancel_never_promotes_or_accepts_a_later_fake_completion(self):
        plan=TodoList('run'); plan.write([{'content':'未完成','status':'in_progress'}])
        plan.mark_cancelled()
        result=plan.write([{'content':'未完成','status':'completed'}])
        self.assertFalse(result['updated']); self.assertTrue(result['cancelled'])
        self.assertEqual(result['todos'][0]['status'],'in_progress')

    def test_owner_is_required(self):
        with self.assertRaises(ValueError):TodoList('')


class CandidateNativeTools(NativeTools):
    """Candidate wiring only; the product source is not modified."""
    def __init__(self,request):
        super().__init__(request)
        self._todo_list=TodoList(self.run_id)

    def _allowed_names(self):
        return super()._allowed_names() | {'todo_write'}

    def todo_write(self,todos):
        if (self.data/'run-inbox'/self.run_id/'cancel').exists():
            self._todo_list.mark_cancelled()
        return self._todo_list.write(todos)

    def record_tool_receipt(self,name,arguments,payload,call_id):
        if name=='todo_write':
            with self._command_lock:
                return record_todo_receipt(self._save_receipt_entry,arguments,payload,call_id)
        return super().record_tool_receipt(name,arguments,payload,call_id)


class NativeTodoTests(unittest.TestCase):
    def setUp(self):
        scratch=HERE/'test-work';scratch.mkdir(exist_ok=True)
        temp=tempfile.TemporaryDirectory(dir=scratch,prefix='todo-');self.addCleanup(temp.cleanup)
        self.root=Path(temp.name); workspace=self.root/'workspace';workspace.mkdir()
        (workspace/'business.txt').write_text('real business result',encoding='utf-8')
        store=Store(self.root/'data');project=store.add_project('fixture',workspace)
        chat=store.create_chat(project['id'],'fixture','exact')
        message=store.add_message(chat['id'],'assistant','','fixture','exact','pending')
        self.request={'provider':'fixture','model':'exact','mode':'full','workspace':str(workspace),
            'data_dir':str(self.root/'data'),'run_id':'parent','project_id':project['id'],'chat_id':chat['id'],
            'assistant_message_id':message['id'],'messages':[{'role':'user','content':'do work'}]}
        self.enterContext(patch.object(native_tools,'SCHEMAS',[*native_tools.SCHEMAS,TODO_SCHEMA]))
        self.enterContext(patch('local_settings.tool_services_dir',return_value=self.root/'services'))
        self.tools=CandidateNativeTools(self.request);self.addCleanup(self.tools.close)

    def batch(self,calls):
        hooks=ToolBatchHooks(begin_batch=lambda:None,before_group=lambda:None,parallel_ready=lambda:False,
            measure_group=lambda group:contextlib.nullcontext({}),
            execute=lambda call:self.tools.call_bound(call['name'],call['arguments'],call['id']),
            read_pair=lambda group:[],remember=lambda *a:None,persist=self.tools.record_tool_receipt,
            emit=lambda *a,**k:None,track_failure=lambda *a:None,render=json.dumps,
            record_readback=lambda *a:None,evidence_message_id=self.request['assistant_message_id'])
        return run_tool_batch(calls,hooks=hooks)

    def test_real_native_schema_call_and_ledger_save_without_evidence_arguments(self):
        self.assertIn('todo_write',[row['name'] for row in self.tools.schemas])
        result=self.batch([{'id':'plan','name':'todo_write','arguments':{
            'todos':[{'content':'做业务测试','status':'completed'}]}}])
        payload=json.loads(result[0]['content'])
        self.assertTrue(payload['result']['self_reported'])
        self.assertNotIn('evidence',payload)
        saved=self.tools.store.get_chat(self.tools.chat_id)['messages'][-1]['tools'][0]
        self.assertEqual(saved['name'],'todo_write')
        self.assertEqual(saved['result']['result']['counts']['completed'],1)

    def test_todo_save_failure_does_not_stop_next_business_tool(self):
        original=self.tools.store.save_tools;attempts=[]
        def save(message,ledger):
            attempts.append(1)
            if len(attempts)==1:raise OSError('synthetic save failure')
            return original(message,ledger)
        with patch.object(self.tools.store,'save_tools',side_effect=save):
            results=self.batch([
                {'id':'plan','name':'todo_write','arguments':{'todos':[{'content':'计划','status':'pending'}]}},
                {'id':'business','name':'read_file','arguments':{'path':'business.txt'}}])
        plan=json.loads(results[0]['content']);business=json.loads(results[1]['content'])
        self.assertEqual(plan['receipt_persistence'],'unconfirmed')
        self.assertFalse(plan['evidence_saved']);self.assertNotIn('evidence',plan)
        self.assertTrue(business['ok']);self.assertIn('real business result',business['result']['content'])
        self.assertEqual(self.tools._todo_list.snapshot()['todos'][0]['content'],'计划')

    def test_post_commit_exception_is_unconfirmed_not_claimed_absent(self):
        original=self.tools.store.save_tools
        def save_then_fail(message,ledger):
            original(message,ledger);raise OSError('after commit')
        with patch.object(self.tools.store,'save_tools',side_effect=save_then_fail):
            results=self.batch([{'id':'plan','name':'todo_write','arguments':{
                'todos':[{'content':'计划','status':'pending'}]}}])
        payload=json.loads(results[0]['content'])
        self.assertEqual(payload['receipt_persistence'],'unconfirmed')
        self.assertNotIn('未保存',payload['persistence_note'])
        self.assertEqual(self.tools.store.get_chat(self.tools.chat_id)['messages'][-1]['tools'][0]['call_id'],'plan')

    def test_business_receipt_save_failure_still_raises(self):
        with patch.object(self.tools.store,'save_tools',side_effect=OSError('write failed')):
            with self.assertRaises(ToolError):self.batch([
                {'id':'business','name':'read_file','arguments':{'path':'business.txt'}}])

    def test_cancel_marker_does_not_complete_or_mutate_plan(self):
        self.tools.todo_write([{'content':'尚未完成','status':'pending'}])
        path=self.tools.data/'run-inbox'/self.tools.run_id;path.mkdir(parents=True)
        (path/'cancel').write_text('cancel',encoding='ascii')
        result=self.tools.call_bound('todo_write',{'todos':[{'content':'尚未完成','status':'completed'}]},'late')
        self.assertTrue(result['cancelled']);self.assertFalse(result['updated'])
        self.assertEqual(result['counts']['completed'],0)


if __name__=='__main__':unittest.main()
