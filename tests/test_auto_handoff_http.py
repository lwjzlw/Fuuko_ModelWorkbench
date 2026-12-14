"""Real HTTP/prepare/install sequence with temporary synthetic workers only."""
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import threading
import unittest
from unittest.mock import patch
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import auto_handoff
import server
import test_auto_handoff_integration as fixture

class AutoHandoffHTTPTests(unittest.TestCase):
    setUp = fixture.AutomaticHostTests.setUp
    tearDown = fixture.AutomaticHostTests.tearDown
    wait = fixture.AutomaticHostTests.wait
    finished = fixture.AutomaticHostTests.finished

    def send_http(self):
        httpd=ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
        httpd.app=self.app
        thread=threading.Thread(target=httpd.serve_forever,daemon=True)
        thread.start()
        connection=http.client.HTTPConnection('127.0.0.1',httpd.server_port,timeout=5)
        try:
            connection.request('POST','/api/send',json.dumps({**self.binding,'mode':'chat','text':'LATEST: preserve originals and verify locally.'}),{'Content-Type':'application/json','X-Workbench-Token':self.app.token})
            response=connection.getresponse()
            data=json.loads(response.read())
            self.assertEqual(response.status,200,data)
            return self.app.runs[data['run_id']]
        finally:
            connection.close()
            httpd.shutdown()
            httpd.server_close()
            thread.join(3)

    def exercise(self,reject_fit=False):
        order=[]
        prepare,build,pressure,emit,popen=self.app.handoffs.prepare,self.app.store.build_context,self.app._handoff_pressure,self.app.emit,server.subprocess.Popen
        def prepared(*a,**k):
            order.append('prepare')
            result=prepare(*a,**k)
            if result.get('installed'): order.append('db-installed')
            return result
        def built(*a,**k):
            result=build(*a,**k)
            if 'db-installed' in order: order.append('rebuilt')
            return result
        def measured(*a,**k):
            result=pressure(*a,**k)
            if 'db-installed' in order:
                order.append('rechecked')
                if reject_fit: result.update(input_chars=10**9,input_token_estimate=10**9,context_chars=1,input_token_limit=1)
            return result
        def emitted(run,event):
            if event.get('auto_handoff',{}).get('state')=='installed': order.append('installed-event')
            return emit(run,event)
        def launched(args,*a,**k):
            if str(self.app.worker) in args: order.append('business-worker')
            return popen(args,*a,**k)
        with patch.object(self.app.handoffs,'prepare',side_effect=prepared),patch.object(self.app.store,'build_context',side_effect=built),patch.object(self.app,'_handoff_pressure',side_effect=measured),patch.object(self.app,'emit',side_effect=emitted),patch.object(server.subprocess,'Popen',side_effect=launched):
            run=self.send_http()
            sent=self.finished(run)
        self.assertEqual(run['status'],'complete',run['events'])
        self.assertEqual(order.count('business-worker'),1,order)
        expected=['prepare','db-installed','rebuilt','rechecked']+([] if reject_fit else ['installed-event'])+['business-worker']
        self.assertEqual(sorted(expected,key=order.index),expected,order)
        if reject_fit:
            self.assertNotIn('installed-event',order)
            self.assertTrue(any(e.get('auto_handoff',{}).get('state')=='fallback' for e in run['events']))
        else:
            self.assertEqual(order.count('installed-event'),1)
            self.assertIn('derived_history_handoff',json.dumps(sent['messages']))
        print('HTTP lifecycle:',order)

    def test_native_http_real_prepare_recheck_single_dispatch(self): self.exercise()
    def test_install_without_fitting_context_is_not_reported_installed(self): self.exercise(True)
    def test_disabled_skips_prepare(self):
        auto_handoff.update_settings(self.data,{'auto_enabled':False})
        with patch.object(self.app.handoffs,'prepare',side_effect=AssertionError('prepare forbidden')):
            run=self.send_http()
            sent=self.finished(run)
        self.assertEqual(run['status'],'complete',run['events'])
        self.assertFalse(sent['auto_handoff_enabled'])
    def test_cli_bypasses_native_pressure_and_prepare(self):
        with patch.object(self.app,'_is_cli_source',return_value=True),patch.object(self.app,'_handoff_pressure',side_effect=AssertionError('pressure forbidden')),patch.object(self.app.handoffs,'prepare',side_effect=AssertionError('prepare forbidden')):
            run=self.send_http()
            sent=self.finished(run)
        self.assertEqual(run['status'],'complete',run['events'])
        self.assertFalse(sent['auto_handoff_enabled'])
    def test_mw_same_route_static_contract_only(self):
        self.assertIn("'/api/send'",(Path(__file__).resolve().parents[1]/'mw.py').read_text(encoding='utf-8'))
