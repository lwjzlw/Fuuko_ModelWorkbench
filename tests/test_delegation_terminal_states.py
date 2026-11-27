"""Execution termination classifications, isolated host workers and loopback only."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import local_settings
import memory_settings
import providers
import server
from delegation import DelegationService
from tests.test_delegation_protocols import _reply, _results, _tool_names


SYNTHETIC_WORKER = '''import json,sys
sys.path.insert(0,ROOT_PATH)
import mw_paths  # noqa: E402,F401  (module folders under src/)
from delegation_client import call
def emit(kind,**values):print(json.dumps(dict(type=kind,**values)),flush=True)
request=json.load(sys.stdin)
if request.get('delegation_depth'):
    case=json.loads(request['messages'][0]['content'].split('CASE_JSON=',1)[1].splitlines()[0])
    emit('tool',name='read_file',arguments={'path':'fixture.txt'},call_id='child-evidence',status='complete',
         result={'ok':True,'result':{'content':'SAVED_CHILD_EVIDENCE'}})
    event={'code':case['code'],'text':'Synthetic '+case['code']}
    if case.get('stage') is not None:event['stage']=case['stage']
    emit('error',**event)
    raise SystemExit(1)
result=call(request,emit,'delegate_task',{'task':request['messages'][-1]['content'],'max_steps':1,'timeout_seconds':30},'parent-delegate',1)
evidence=call(request,emit,'delegation_read',{'delegation_id':result['id'],'source':'evidence','call_id':'child-evidence'},'parent-read',2)
emit('result',text=json.dumps({'delegation':result,'evidence':evidence}),steps=3)
'''.replace('ROOT_PATH', repr(str(ROOT)))


def wait_for(predicate, seconds=15):
    until=time.monotonic()+seconds
    while time.monotonic()<until:
        if predicate():return
        time.sleep(.02)
    raise AssertionError('Owned synthetic worker did not finish before deadline')


class DelegationTerminalHostTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='mw-delegation-terminal-')
        root=Path(self.temp.name);project=root/'project';project.mkdir()
        worker=root/'worker.py';worker.write_text(SYNTHETIC_WORKER,encoding='utf-8')
        self.app=server.Workbench(root/'data',worker=worker)
        self.app.provider=lambda *args:None
        self.threads=[];execute=self.app.execute
        def tracked(*args):
            self.threads.append(threading.current_thread())
            return execute(*args)
        self.app.execute=tracked
        self.project=self.app.store.add_project('Synthetic terminal status',project)

    def tearDown(self):
        for run in list(self.app.runs.values()):
            if run['status']=='running':self.app.cancel(run['id'])
        for thread in self.threads:
            thread.join(10);self.assertFalse(thread.is_alive())
        self.app.auto_memory.stop()
        self.temp.cleanup()

    def case(self,code,stage,expected,reason):
        chat=self.app.store.create_chat(self.project['id'],'synthetic-fixture','exact-model')
        launched=self.app.send({'chat_id':chat['id'],'provider':'synthetic-fixture','model':'exact-model',
            'mode':'full','text':'CASE_JSON='+json.dumps({'code':code,'stage':stage})})
        parent=self.app.runs[launched['run_id']]
        wait_for(lambda:parent['status']!='running')
        self.assertEqual(parent['status'],'complete',parent.get('final_content'))
        payload=json.loads(parent['final_content']);result=payload['delegation']
        record=self.app.delegations.store.get(result['id'])
        child=self.app.runs[record['child_run_id']]
        self.assertEqual(child['status'],'error')  # Existing run/message API remains compatible.
        self.assertEqual(result['status'],expected)
        self.assertEqual(result['stop_reason'],reason)
        self.assertTrue(result['isError'])
        self.assertEqual(record['status'],expected)
        self.assertEqual(record['stop_reason'],reason)
        self.assertEqual(record['allocated_steps'],1)
        self.assertEqual(record['delivery_state'],'delivered')
        self.assertEqual(record['parent_acceptance'],'pending')
        self.assertIn('SAVED_CHILD_EVIDENCE',payload['evidence']['content'])
        self.assertEqual(payload['evidence']['message_id'],child['message_id'])
        self.assertEqual(child['process'].poll(),1)
        with self.app.store._connection() as db:
            self.assertEqual(db.execute('SELECT status FROM messages WHERE id=?',(child['message_id'],)).fetchone()[0],'error')

    def test_step_limit_is_budget_exhausted_and_evidence_remains_readable(self):
        self.case('step_limit','execution','budget_exhausted','step_limit')

    def test_tree_budget_is_budget_exhausted_and_evidence_remains_readable(self):
        self.case('tree_budget','execution','budget_exhausted','tree_budget')

    def test_execution_timeout_is_interrupted_and_evidence_remains_readable(self):
        self.case('task_timeout','execution','interrupted','task_timeout')

    def test_model_errors_with_same_codes_do_not_claim_execution_termination(self):
        for code in ('step_limit','tree_budget','task_timeout'):
            with self.subTest(code=code):self.case(code,'model','failed','failed')

    def test_errors_without_execution_stage_keep_ordinary_failure(self):
        for code in ('step_limit','tree_budget','task_timeout'):
            with self.subTest(code=code):self.case(code,None,'failed','failed')

    def test_cancelled_child_keeps_cancelled_status_even_with_old_termination_code(self):
        for code in ('step_limit','tree_budget','task_timeout'):
            self.app.runs['synthetic-cancelled']={'status':'cancelled','termination_code':code,'text':'Saved partial result'}
            self.assertEqual(self.app._wait_child({'run_id':'synthetic-cancelled'})['status'],'cancelled')
        self.app.runs.pop('synthetic-cancelled')


class DelegationTerminationReasonTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='mw-delegation-reason-')
        self.addCleanup(self.temp.cleanup)
        self.service=DelegationService(self.temp.name)
        self.parent={'run_id':'parent','chat_id':'chat','project_id':'project','message_id':'message',
            'provider':'fixture','model':'exact','endpoint_fingerprint':'binding','mode':'full',
            'depth':0,'max_steps':32,'current_step':1}

    def start(self,record,package):
        return {'run_id':record['child_run_id'],'chat_id':'child-chat','message_id':'child-message'}

    def test_stop_reason_requires_matching_terminal_status(self):
        for index,(status,reason,expected) in enumerate([
            ('error','step_limit','failed'),('budget_exhausted','task_timeout','budget_exhausted'),
            ('interrupted','step_limit','interrupted'),('budget_exhausted','unknown','budget_exhausted'),
            ('cancelled','tree_budget','cancelled')]):
            with self.subTest(status=status,reason=reason):
                parent={**self.parent,'run_id':'parent-'+str(index)}
                result=self.service.run(parent,'call',{'task':'Synthetic check','max_steps':1},
                    start_child=self.start,wait_child=lambda *a,**kw:{'status':status,'stop_reason':reason,'text':'Saved'},
                    cancel_child=lambda handle:None)
                self.assertEqual(result['stop_reason'],expected)

    def test_parent_cancel_reason_wins_after_stop_flow_has_started(self):
        checks=[False,False,True,True]
        results=[None,{'status':'budget_exhausted','stop_reason':'step_limit','text':'Saved partial'}]
        cancelled=[]
        result=self.service.run(self.parent,'call',{'task':'Synthetic check','max_steps':1},
            start_child=self.start,wait_child=lambda *a,**kw:results.pop(0),cancel_child=cancelled.append,
            is_cancelled=lambda:checks.pop(0) if checks else True)
        self.assertEqual(result['stop_reason'],'parent_cancelled')
        self.assertTrue(result['parent_cancelled'])
        self.assertEqual(len(cancelled),1)


class DelegationRealWorkerBudgetTests(unittest.TestCase):
    def test_real_default_worker_reports_budget_after_read_and_parent_reads_saved_evidence(self):
        with tempfile.TemporaryDirectory(prefix='mw-real-child-budget-') as folder:
            root=Path(folder);project=root/'project';bootstrap=root/'bootstrap';data=root/'data'
            project.mkdir();bootstrap.mkdir()
            (project/'fixture.txt').write_text('REAL_NATIVE_READ_EVIDENCE',encoding='utf-8')
            settings=root/'local_settings.json'
            settings.write_text(json.dumps({'tool_services_dir':str(root/'tool-services')}),encoding='utf-8')
            seen={'parent':0,'child':0};failures=[];threads=[];app=None
            def respond(payload):
                role='parent' if 'delegate_task' in _tool_names(payload) else 'child'
                seen[role]+=1
                if role=='child':
                    self.assertEqual(seen[role],1)
                    return _reply('chat_completions',call=('child-read','read_file',{'path':'fixture.txt'}))
                if seen[role]==1:
                    return _reply('chat_completions',call=('delegate','delegate_task',
                        {'task':'Read fixture.txt and report the result.','mode':'read','max_steps':1,'timeout_seconds':30}))
                results=_results(payload,'chat_completions')
                if seen[role]==2:
                    result=results['delegate']
                    self.assertFalse(result['ok'])
                    delegated=result['result']
                    self.assertEqual((delegated['status'],delegated['stop_reason']),('budget_exhausted','step_limit'))
                    return _reply('chat_completions',call=('read-evidence','delegation_read',
                        {'delegation_id':delegated['delegation_id'],'source':'evidence','call_id':'child-read'}))
                self.assertEqual(seen[role],3)
                self.assertIn('REAL_NATIVE_READ_EVIDENCE',results['read-evidence']['result']['content'])
                return _reply('chat_completions',text='Child budget exhausted; saved evidence verified.')
            class Handler(BaseHTTPRequestHandler):
                def log_message(self,*args):pass
                def do_POST(self):
                    try:body=respond(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                    except BaseException as exc:
                        failures.append(exc);body=_reply('chat_completions',text='Fixture assertion failed')
                    self.send_response(200);self.send_header('Content-Type','text/event-stream')
                    self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
            httpd=ThreadingHTTPServer(('127.0.0.1',0),Handler);httpd.daemon_threads=True
            http_thread=threading.Thread(target=httpd.serve_forever,daemon=True);http_thread.start()
            (bootstrap/'sitecustomize.py').write_text(
                'import socket\nfrom pathlib import Path\nimport mw_paths,local_settings\n'
                'local_settings.SETTINGS_FILE=Path('+repr(str(settings))+')\n'
                '_connect=socket.socket.connect\n_connect_ex=socket.socket.connect_ex\n'
                '_allowed=("127.0.0.1",'+str(httpd.server_port)+')\n'
                'def check(address):\n    if not isinstance(address,tuple) or address[:2]!=_allowed:raise OSError("non-fixture socket denied")\n'
                'def connect(self,address):\n    check(address)\n    return _connect(self,address)\n'
                'def connect_ex(self,address):\n    check(address)\n    return _connect_ex(self,address)\n'
                'socket.socket.connect=connect\nsocket.socket.connect_ex=connect_ex\n',encoding='utf-8')
            env={'PYTHONPATH':str(bootstrap)+os.pathsep+str(ROOT),'PYTHONDONTWRITEBYTECODE':'1',
                'NO_PROXY':'127.0.0.1,localhost','no_proxy':'127.0.0.1,localhost'}
            env.update({key:'' for key in ('HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','http_proxy','https_proxy','all_proxy')})
            try:
                with patch.object(local_settings,'SETTINGS_FILE',settings),patch.dict(os.environ,env):
                    memory_settings.update(data,{'auto_enabled':False,'semantic_enabled':False})
                    app=server.Workbench(data);original=app.execute
                    def tracked(*args):
                        threads.append(threading.current_thread());return original(*args)
                    app.execute=tracked
                    providers.save_provider({'id':'synthetic-fixture','label':'Synthetic local','vendor':'synthetic',
                        'protocol':'chat_completions','base_url':'http://127.0.0.1:'+str(httpd.server_port),
                        'model':'fixture-model','models':['fixture-model'],'auth':{'mode':'none'},'retry_count':0,
                        'timeout_seconds':5,'max_output_tokens':1024,'capabilities':['tools']})
                    registered=app.store.add_project('Real child budget fixture',project)
                    chat=app.store.create_chat(registered['id'],'synthetic-fixture','fixture-model')
                    launched=app.send({'chat_id':chat['id'],'provider':'synthetic-fixture','model':'fixture-model',
                                      'mode':'full','text':'Delegate one bounded read and inspect its saved receipt.'})
                    parent=app.runs[launched['run_id']];wait_for(lambda:parent['status']!='running',30)
                    if failures:raise failures[0]
                    self.assertEqual(parent['status'],'complete',parent.get('final_content'))
                    self.assertEqual(parent['final_content'],'Child budget exhausted; saved evidence verified.')
                    record=app.delegations.store.get(app.delegations.list_for_chat(chat['id'])[0]['id'])
                    child=app.runs[record['child_run_id']]
                    self.assertEqual(child['termination_code'],'step_limit')
                    self.assertEqual(child['status'],'error')
                    self.assertEqual(record['status'],'budget_exhausted')
                    self.assertEqual(record['stop_reason'],'step_limit')
                    self.assertEqual(record['parent_acceptance'],'pending')
                    self.assertEqual(record['allocated_steps'],1)
                    self.assertEqual(seen,{'parent':3,'child':1})
                    self.assertEqual(child['process'].poll(),1)
                    self.assertEqual(parent['process'].poll(),0)
            finally:
                if app:
                    for run in list(app.runs.values()):
                        if run['status']=='running':app.cancel(run['id'])
                    for thread in threads:
                        thread.join(10);self.assertFalse(thread.is_alive())
                    app.auto_memory.stop()
                httpd.shutdown();httpd.server_close();http_thread.join(5)


if __name__=='__main__':unittest.main()
