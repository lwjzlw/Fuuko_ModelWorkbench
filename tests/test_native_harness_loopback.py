"""Loopback-only regression of a real MW server, stock worker and mock model API."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401
import server
from tests.test_handoff_worker import reply
from tests.test_server import ServerTests as _Api

# Borrow only the local authenticated HTTP client, without collecting other suites.
_request = _Api.request
del _Api


class NativeHarnessLoopback(unittest.TestCase):
    request = _request

    def serve(self, handler, app=None):
        listener = ThreadingHTTPServer(('127.0.0.1', 0), handler)
        if app:
            listener.app = app
        thread = threading.Thread(target=listener.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(listener.server_close)
        self.addCleanup(listener.shutdown)
        return listener

    def post(self, path, **payload):
        status, response = self.request('POST',path,payload)
        self.assertEqual(status,200,response)
        return response

    def test_live_worker_honors_profile_and_redirects_before_write(self):
        requests = []
        started = threading.Event()
        release = threading.Event()
        class Model(BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass

            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                step = len(requests)
                if step == 1:
                    started.set()
                    release.wait(12)
                    _, response = reply('chat_completions','',tool=True)
                    function = response['choices'][0]['message']['tool_calls'][0]['function']
                    function.update(name='write_file',arguments=json.dumps({
                        'path':'obsolete.txt','content':'old task','create_only':True}))
                elif step == 2:
                    _, response = reply('chat_completions','',tool=True)
                    call = response['choices'][0]['message']['tool_calls'][0]
                    call.update(id='question-2', function={'name':'ask_user','arguments':json.dumps({
                        'question':'Choose output','options':['CSV','JSON']})})
                else:
                    _, response = reply('chat_completions','Confirmed JSON')
                body=json.dumps(response).encode('utf8')
                self.send_response(200)
                self.send_header('Content-Type','application/json')
                self.send_header('Content-Length',str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        tmp=tempfile.TemporaryDirectory(prefix='mw-native-loopback-')
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        workspace=root/'project'
        workspace.mkdir()
        model=self.serve(Model)
        self.app=server.Workbench(root/'data')
        self.addCleanup(self.app.shutdown)
        self.httpd=self.serve(server.Handler,self.app)
        self.app.httpd=self.httpd
        provider=self.post('/api/providers',label='Synthetic',protocol='chat_completions',
            base_url='http://127.0.0.1:'+str(model.server_port),auth={'mode':'none'},retry_count=0,
            model='base',models=['base','exact-fixture'],harness={
                'default':{'style':'autonomous','steering':'next_step'},
                'models':{'exact-fixture':{'style':'guided','steering':'immediate'}}})['provider']['id']
        project=self.app.store.add_project('Synthetic',workspace)
        chat=self.app.store.create_chat(project['id'],provider,'exact-fixture')
        sent=self.post('/api/send',chat_id=chat['id'],provider=provider,model='exact-fixture',mode='full',text='Task A')
        identity=sent['run_id']
        run=self.app.runs[identity]
        def wait_for(check):
            deadline=time.monotonic()+22
            while not check() and run['status']=='running' and time.monotonic()<deadline:
                time.sleep(.03)
            self.assertTrue(check(),str((run['status'],run.get('final_content'),len(requests))))
        try:
            wait_for(started.is_set)
            self.post('/api/run/input',run_id=identity,text='STOP_WRITE')
            release.set()
            wait_for(lambda:run.get('waiting')=='question-2')
            self.post('/api/run/input',run_id=identity,text='OPTION_TWO',expected_waiting='question-2')
            wait_for(lambda:run['status']!='running')
            self.assertEqual(run['status'],'complete',run.get('final_content'))
            self.assertFalse((workspace/'obsolete.txt').exists())
            self.assertEqual(len(requests),3)
            rendered=[json.dumps(r,ensure_ascii=False) for r in requests]
            self.assertIn('失败反例',rendered[0])
            self.assertNotIn('native_harness',rendered[0])
            self.assertIn('input_superseded',rendered[1])
            self.assertIn('STOP_WRITE',rendered[1])
            self.assertIn('OPTION_TWO',rendered[2])
            self.assertEqual([i['kind'] for i in run['inputs'] if i['consumed']],['note','answer'])
            self.assertEqual(run['inputs'][1]['question_id'],'question-2')
        finally:
            release.set()
            if run['status']=='running':
                self.app.cancel(identity)
                wait_for(lambda:run['status']!='running')
            with self.app.lock:
                pass
