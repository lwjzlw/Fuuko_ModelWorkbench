"""Bounded child closing reminders: real worker loop/native protocols, no model IO."""
import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=next(p for p in Path(__file__).resolve().parents if (p/'mw_paths.py').is_file())
sys.path.insert(0,str(ROOT));sys.path.insert(0,str(ROOT/'tests'))
import mw_paths  # noqa: E402,F401  (module folders under src/)
def selected(name):
    base=os.environ.get('CHILD_BUDGET_SOURCE')
    path=Path(base)/(name+'.py') if base else mw_paths.module_file(name)  # src/<group>/ since 0.6.46
    spec=importlib.util.spec_from_file_location('_child_budget_'+name,path)
    module=importlib.util.module_from_spec(spec);sys.modules[spec.name]=module;spec.loader.exec_module(module)
    return module
worker=selected('worker');delegation=selected('delegation')
import local_settings
import providers
import transport
from native_tools import NativeTools,ToolError
from store import Store,validate_native_state
from test_harness_transport import record,reply


class BudgetContextTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='child-budget-');self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);project=self.root/'project';project.mkdir()
        (project/'synthetic.txt').write_text('SCOPE_EVIDENCE',encoding='utf-8')
        self.store=Store(self.root/'data');p=self.store.add_project('fixture',project)
        chat=self.store.create_chat(p['id'],'fixture','fixture-model',origin='delegation')
        user=self.store.add_message(chat['id'],'user','Original explicit task','fixture','fixture-model')
        message=self.store.add_message(chat['id'],'assistant','','fixture','fixture-model',status='pending')
        self.request=worker.checked_request({'provider':'fixture','model':'fixture-model','workspace':str(project),
            'data_dir':str(self.root/'data'),'run_id':'1'*32,'project_id':p['id'],'chat_id':chat['id'],
            'source_message_id':user['id'],'assistant_message_id':message['id'],
            'messages':[{'role':'user','content':'Original explicit task'}],'mode':'full','interactive':True,
            'delegation_depth':1,'delegation_enabled':False,'max_steps':12})
        self.enterContext(patch.object(local_settings,'tool_services_dir',return_value=self.root/'services'))

    def simulated(self,limit=12,finish=12,followup=False,depth=1):
        request={**self.request,'max_steps':limit,'delegation_depth':depth}
        captured={'steps':[],'calls':0}
        class Session:
            def __init__(self,**kwargs):captured['arguments']=copy.deepcopy(kwargs)
            def step(self,**kwargs):
                captured['steps'].append(copy.deepcopy(kwargs));captured['calls']+=1
                number=captured['calls']
                if followup and number==1:
                    inbox=Path(request['data_dir'])/'run-inbox'/request['run_id'];inbox.mkdir(parents=True)
                    (inbox/'000001.json').write_text(json.dumps({'id':'real-followup','text':'Keep the explicit scope'}))
                if number==finish:return {'text':'Delivered with scoped evidence','calls':[]}
                return {'text':'','calls':[{'id':'read-'+str(number),'name':'read_file','arguments':{'path':'synthetic.txt'}}]}
        output=io.StringIO();error=None
        with patch.object(worker,'global_rules',return_value=''),contextlib.redirect_stdout(output):
            try:worker.run(request,session_factory=Session)
            except ToolError as caught:error=caught
        captured['events']=[json.loads(line) for line in output.getvalue().splitlines() if line.startswith('{')]
        return captured,error

    def test_remaining_counts_include_current_and_last_three_prioritize_closing(self):
        captured,error=self.simulated()
        self.assertIsNone(error);self.assertEqual(captured['calls'],12)
        first=captured['arguments']['messages'][0]['content']
        self.assertIn('"remaining_including_current": 12',first)
        self.assertIn('不是用户补充',first)
        for step in range(2,13):
            payload=json.loads(captured['steps'][step-1]['tool_results'][-1]['content'])
            budget=payload['host_context']
            self.assertEqual((budget['current_step'],budget['remaining_including_current']),(step,13-step))
            self.assertLess(len(json.dumps(budget,ensure_ascii=False)),600)
            if step in (10,11):self.assertIn('进入收尾',budget['notice'])
            if step==12:self.assertIn('不带工具调用',budget['notice'])
        self.assertEqual(len([e for e in captured['events'] if e['type']=='result']),1)

    def test_final_tool_call_still_exhausts_budget_never_fabricates_success(self):
        captured,error=self.simulated(limit=3,finish=99)
        self.assertEqual(error.code,'step_limit')
        self.assertEqual(captured['calls'],3)
        self.assertFalse(any(e['type']=='result' for e in captured['events']))
        self.assertEqual(len([e for e in captured['events'] if e['type']=='tool' and e.get('status')=='complete']),3)

    def test_small_budgets_and_early_final_do_not_add_model_steps(self):
        for limit in (1,2,3):
            with self.subTest(limit=limit):
                # Each run needs a fresh message because saved turn notes are immutable.
                a=self.store.add_message(self.request['chat_id'],'assistant','','fixture','fixture-model',status='pending')
                self.request['assistant_message_id']=a['id']
                captured,error=self.simulated(limit=limit,finish=1)
                self.assertIsNone(error);self.assertEqual(captured['calls'],1)
                self.assertIn('"remaining_including_current": '+str(limit),captured['arguments']['messages'][0]['content'])

    def test_persisted_tool_receipt_and_original_user_message_are_unchanged(self):
        captured,error=self.simulated(limit=3,finish=3)
        self.assertIsNone(error)
        with self.store._connection() as db:
            ledger=json.loads(db.execute('SELECT payload FROM message_tools WHERE message_id=?',
                (self.request['assistant_message_id'],)).fetchone()['payload'])
        self.assertNotIn('host_context',json.dumps(ledger))
        view=self.store.get_chat(self.request['chat_id'])
        user=next(m for m in view['messages'] if m['id']==self.request['source_message_id'])
        self.assertEqual(user['content'],'Original explicit task')
        for index in range(2):
            original=ledger[index]['result']
            wire=json.loads(captured['steps'][index+1]['tool_results'][0]['content'])
            self.assertIn('host_context',wire)
            wire.pop('host_context')
            from tool_model_view import model_view
            self.assertEqual(wire,model_view('read_file', original))
        self.assertFalse(any(e['type']=='input_ack' or e.get('name')=='user_followup' for e in captured['events']))

    def test_real_user_followup_remains_separate_and_only_real_input_is_acknowledged(self):
        captured,error=self.simulated(limit=3,finish=3,followup=True)
        self.assertIsNone(error)
        self.assertEqual(captured['steps'][1]['user_notes'],['Keep the explicit scope'])
        self.assertNotIn('user_notes',captured['steps'][2])
        self.assertEqual([e['ids'] for e in captured['events'] if e['type']=='input_ack'],[['real-followup']])
        self.assertEqual([e['call_id'] for e in captured['events'] if e.get('name')=='user_followup'],['note-real-followup'])

    def test_parent_session_receives_no_child_budget_context(self):
        captured,error=self.simulated(limit=3,finish=3,depth=0)
        self.assertIsNone(error)
        self.assertNotIn('delegation_step_budget',json.dumps(captured['arguments'],ensure_ascii=False,default=str))
        self.assertNotIn('host_context',json.dumps(captured['steps']))

    def test_full_tool_surface_and_cache_prefix_do_not_change_with_step_budget(self):
        first,error=self.simulated(limit=4,finish=2)
        a=self.store.add_message(self.request['chat_id'],'assistant','','fixture','fixture-model',status='pending')
        self.request['assistant_message_id']=a['id']
        second,error=self.simulated(limit=12,finish=2)
        self.assertEqual(first['arguments']['tools'],second['arguments']['tools'])
        self.assertEqual(first['arguments']['system'],second['arguments']['system'])
        self.assertEqual(first['arguments']['cache_prefix'],second['arguments']['cache_prefix'])
        names={t['name'] for t in first['arguments']['tools']}
        self.assertTrue({'run_command','read_file','write_file','edit_file'}.issubset(names))

    def test_task_package_states_scope_handoff_without_claiming_cross_scope_failure(self):
        args=delegation.checked_arguments({'task':'fix parse','scope':['parse.py'],'max_steps':12})
        package=delegation.task_package({'request':args})
        self.assertIn('最多 12 次模型步骤',package)
        self.assertIn('保留失败证据',package)
        self.assertIn('原因不明时明确尚未定位',package)
        self.assertIn('辅助任务状态不是收尾必做项',package)
        self.assertIn('不得发起子代理或使用管理员权限',package)

    def test_three_real_protocol_histories_keep_context_host_labeled_and_cache_fixed(self):
        for protocol in ('chat_completions','anthropic','responses'):
            with self.subTest(protocol=protocol):
                a=self.store.add_message(self.request['chat_id'],'assistant','','fixture','fixture-model',status='pending')
                request={**self.request,'assistant_message_id':a['id'],'max_steps':3}
                wires=[];sessions=[]
                def factory(**kwargs):
                    runtime=transport.AgentSession(**kwargs);sessions.append(runtime);return runtime
                def send(item,path,payload,**kwargs):
                    wires.append(copy.deepcopy(payload));index=len(wires)
                    raw=reply(protocol,index<3)
                    raw=json.loads(json.dumps(raw).replace('call-1','call-'+str(index)).replace('item-1','item-'+str(index)))
                    return 'json',raw
                output=io.StringIO()
                with patch.object(worker,'global_rules',return_value=''), \
                     patch.object(providers,'get_provider',return_value=record(protocol)), \
                     patch.object(providers,'get_key',return_value=''), \
                     patch.object(transport,'_request_with_retry',side_effect=send),contextlib.redirect_stdout(output):
                    worker.run(request,session_factory=factory)
                self.assertEqual(len(wires),3)
                wiretext=json.dumps(wires,ensure_ascii=False)
                self.assertTrue('delegation_step_budget' in wiretext,'missing host budget context in native wire')
                histories=[[m for m in p.get('messages',p.get('input',[])) if m.get('role')!='system'] for p in wires]
                self.assertFalse('[执行中用户补充]' in json.dumps(histories,ensure_ascii=False),
                                 'host budget must not become a human follow-up message')
                def system(p):
                    return p.get('system',p.get('instructions',[m for m in p.get('messages',[]) if m.get('role')=='system']))
                self.assertEqual(system(wires[0]),system(wires[1]))
                self.assertEqual(system(wires[1]),system(wires[2]))
                native=sessions[0].export_native_state();validate_native_state(native)
                self.assertIn('host_context',json.dumps(native,ensure_ascii=False))
                self.assertNotIn('[执行中用户补充]',json.dumps(native,ensure_ascii=False))


if __name__=='__main__':unittest.main()
