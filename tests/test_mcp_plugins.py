"""Synthetic-only MCP/install tests. No network, real credentials or projects."""
import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import mcp_plugins as m
from mcp_protocol import Client, MCPError

SERVER = r'''
import json, sys, time, os
def send(item):
    print(json.dumps({'jsonrpc':'2.0', **item}),flush=True)
for line in sys.stdin:
    msg=json.loads(line); method=msg.get('method'); rid=msg.get('id')
    if rid is None: continue
    if method=='initialize':
        send({'id':rid,'result':{'protocolVersion':'2025-11-25','capabilities':{'tools':{}}}})
    elif method=='tools/list':
        send({'id':rid,'result':{'tools':[{'name':'echo','inputSchema':{'type':'object'}}]}})
    elif method=='tools/call':
        args=msg['params']['arguments']
        if args.get('sleep'): time.sleep(3)
        if args.get('error'):
            send({'id':rid,'error':{'code':-32602,'message':'sk-SYNTHETICsecretABC123456789'}}); continue
        if args.get('roots'):
            send({'id':'root-check','method':'roots/list'})
            roots=json.loads(sys.stdin.readline())['result']['roots']
            send({'id':rid,'result':{'content':[{'type':'text','text':json.dumps(roots)}]}}); continue
        if args.get('flood'):
            print('X'*1100000,flush=True); continue
        send({'id':rid,'result':{'content':[{'type':'text','text':'synthetic-ok'}]}})
'''


def make_ready(root, identity='sequential-thinking', folder=None):
    item = m._definition(identity)
    folder = folder or root/'plugins'/identity
    base = folder/'node_modules'/item['package']
    base.mkdir(parents=True, exist_ok=True)
    (base/'package.json').write_text(json.dumps({'name':item['package'],'version':item['version']}))
    (base/item['entry']).parent.mkdir(parents=True, exist_ok=True)
    (base/item['entry']).write_text('// synthetic only')
    (folder/'package-lock.json').write_text(json.dumps({'packages':{'node_modules/'+item['package']:
        {'version':item['version'],'integrity':item['integrity']}}}))
    (folder/'installed.json').write_text(json.dumps({'package':item['package'],'version':item['version']}))


class FakeClient:
    instances=[]
    def __init__(self, command, workspace, env, allowed, **kwargs):
        self.command=command;self.workspace=workspace;self.env=env;self.allowed=allowed;self.closed=False
        self.__class__.instances.append(self)
    def request(self, method, params, timeout):
        if not self.allowed():raise MCPError('plugin_disabled','disabled')
        if method=='tools/list':return {'tools':[
            {'name':'echo','inputSchema':{'type':'object','properties':{'flag':{'type':'boolean'},'path':{'type':'string'}},'additionalProperties':False}},
            {'name':'browser_run_code','inputSchema':{'type':'object'}}]}
        return {'content':[{'type':'text','text':'okay'}]}
    def close(self):self.closed=True


class Tests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='mcp-synthetic-')
        self.root=Path(self.temp.name)/'data';self.root.mkdir()
        self.workspace=Path(self.temp.name)/'project';self.workspace.mkdir()
        FakeClient.instances=[]
    def tearDown(self):
        m.shutdown(self.root)
        self.temp.cleanup()

    def test_catalog_pinned_query_and_invalid_install(self):
        rows=m.catalog(self.root)['plugins']
        self.assertEqual({r['id'] for r in rows},{'playwright','sequential-thinking'})
        self.assertTrue(all(r['version'] and r['status']=='not_installed' for r in rows))
        self.assertEqual(len(m.catalog(self.root,'浏览器')['plugins']),1)
        with self.assertRaises(MCPError):m.install(self.root,'evil; npm install other')
        with self.assertRaises(MCPError):m.install_status(self.root,'../../outside')

    def test_settings_parallel_and_persistent(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda i:m.set_enabled(self.root,i,False),['playwright','sequential-thinking']))
        self.assertTrue(all(not r['enabled'] for r in m.catalog(self.root)['plugins']))
        with self.assertRaises(MCPError):m.set_enabled(self.root,'playwright',1)

    def test_environment_does_not_inherit_credentials_or_node_hooks(self):
        with patch.dict(os.environ, {'OPENAI_API_KEY':'synthetic','NODE_OPTIONS':'--require evil',
                   'NPM_TOKEN':'synthetic','HTTP_PROXY':'http://user:password@proxy.invalid','PATH':'evil'}):
            env=m._environment(self.root/'home')
        self.assertNotIn('OPENAI_API_KEY',env);self.assertNotIn('NODE_OPTIONS',env)
        self.assertNotIn('NPM_TOKEN',env);self.assertNotIn('HTTP_PROXY',env)
        self.assertNotIn('evil',env['PATH']);self.assertEqual(env['DISABLE_THOUGHT_LOGGING'],'true')

    def test_runtime_modes_stateful_enable_and_close(self):
        make_ready(self.root)
        for mode in ['chat','read']:
            runtime=m.Runtime(self.root,self.workspace,mode)
            with self.assertRaisesRegex(MCPError,'完全访问'):runtime.tools('sequential-thinking')
            runtime.close()
        with patch.object(m,'Client',FakeClient):
            runtime=m.Runtime(self.root,self.workspace)
            runtime.tools('sequential-thinking');runtime.call('sequential-thinking','echo',{'flag':True})
            self.assertEqual(len(FakeClient.instances),1)
            m.set_enabled(self.root,'sequential-thinking',False)
            with self.assertRaises(MCPError):runtime.call('sequential-thinking','echo',{})
            self.assertTrue(FakeClient.instances[0].closed)
            runtime.close()

    def test_browser_isolated_args_and_project_path(self):
        make_ready(self.root,'playwright')
        with patch.object(m,'Client',FakeClient):
            runtime=m.Runtime(self.root,self.workspace)
            names=[r['name'] for r in runtime.tools('playwright')['tools']]
            self.assertNotIn('browser_run_code',names)
            cmd=FakeClient.instances[0].command
            self.assertIn('--isolated',cmd);self.assertNotIn('--user-data-dir',cmd)
            self.assertEqual(FakeClient.instances[0].workspace,self.workspace)
            for args in [{'path':'../outside'}, {'path':'.ssh/id_rsa'}, {'flag':1}]:
                with self.assertRaises(MCPError):runtime.call('playwright','echo',args)
            with self.assertRaises(MCPError):runtime.call('playwright','unlisted',{})
            with self.assertRaises(MCPError):runtime.call('playwright','echo',{'password':'synthetic-secret-value'})
            runtime.close()

    def test_workbench_data_cannot_be_project_or_file_argument(self):
        with self.assertRaises(MCPError):m.Runtime(self.root,self.root)
        runtime=m.Runtime(self.root,self.root.parent)
        with self.assertRaises(MCPError):runtime._paths({'path':str(self.root/'providers.json')})
        if os.name=='nt':
            with self.assertRaises(MCPError):runtime._paths({'path':'project/a.txt:stream'})
        runtime.close()

    def test_managed_daily_project_allowed_but_private_paths_still_denied(self):
        project=self.root/'projects'/'日常对话';project.mkdir(parents=True)
        nested=project/'notes';nested.mkdir()
        credentials=self.root/'credentials';credentials.mkdir()
        for workspace in (project,nested):
            runtime=m.Runtime(self.root,workspace)
            runtime._paths({'path':str(workspace/'normal.txt')})
            for blocked in (self.root,self.root/'projects',credentials, self.root/'providers.json',project/'.private'/'key'):
                with self.assertRaises(MCPError):runtime._paths({'path':str(blocked)})
            runtime.close()
        for workspace in (self.root,self.root/'projects',credentials):
            with self.assertRaises(MCPError):m.Runtime(self.root,workspace)

    def test_results_bounded_redacted_media_not_claimed(self):
        result=m._safe_result({'content':[{'type':'image','data':'ABC'},{'type':'text','text':'api_key="syntheticSecret1234567"'}],
                              'structuredContent':{'password':'private-value'}})
        rendered=json.dumps(result)
        self.assertNotIn('syntheticSecret',rendered);self.assertNotIn('private-value',rendered)
        self.assertNotIn('ABC',rendered);self.assertTrue(result['sanitized'])
        large=m._safe_result({'content':[{'type':'text','text':'z'*100000}]})
        self.assertTrue(large['truncated']);self.assertLess(len(json.dumps(large)),60000)
        text=m._safe_result({'content':[{'type':'text','text':'Authorization: Bearer syntheticToken12345678'}]})
        self.assertNotIn('syntheticToken',json.dumps(text))

    def client(self):
        return Client([sys.executable,'-u','-c',SERVER],self.workspace,m._environment(self.root/'home'))

    def test_real_stdio_handshake_list_call_roots_close(self):
        client=self.client()
        self.assertEqual(client.request('tools/list',{})['tools'][0]['name'],'echo')
        result=client.request('tools/call',{'name':'echo','arguments':{'roots':True}})
        roots=json.loads(result['content'][0]['text'])
        self.assertEqual(roots[0]['uri'],self.workspace.as_uri())
        client.close();self.assertIsNotNone(client.process.poll())

    def test_stdio_timeout_no_retry_kills(self):
        client=self.client();start=time.monotonic()
        with self.assertRaises(MCPError) as error:
            client.request('tools/call',{'name':'echo','arguments':{'sleep':True}},.15)
        self.assertEqual(error.exception.code,'timeout')
        self.assertLess(time.monotonic()-start,2)
        self.assertIsNotNone(client.process.poll())

    def test_stdio_remote_error_no_secret(self):
        client=self.client()
        with self.assertRaises(MCPError) as error:
            client.request('tools/call',{'name':'echo','arguments':{'error':True}})
        self.assertEqual(error.exception.code,'remote_error');self.assertNotIn('SYNTHETIC',str(error.exception))
        self.assertIsNotNone(client.process.poll())

    def test_stdio_wire_limit(self):
        client=self.client()
        with self.assertRaises(MCPError) as error:
            client.request('tools/call',{'name':'echo','arguments':{'flood':True}})
        self.assertEqual(error.exception.code,'wire_limit')

    def test_stdin_backpressure_has_absolute_timeout(self):
        source="import json,sys,time; m=json.loads(sys.stdin.readline()); print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':{'protocolVersion':'2025-11-25','capabilities':{'tools':{}}}}),flush=True); time.sleep(30)"
        client=Client([sys.executable,'-u','-c',source],self.workspace,m._environment(self.root/'home'))
        start=time.monotonic()
        with self.assertRaises(MCPError) as error:
            client.request('tools/call',{'name':'echo','arguments':{'text':'x'*800000}},.2)
        self.assertEqual(error.exception.code,'timeout')
        self.assertLess(time.monotonic()-start,2)
        self.assertIsNotNone(client.process.poll())

    def test_disable_while_request_running(self):
        make_ready(self.root)
        allowed=lambda:m._enabled(m._root(self.root),'sequential-thinking')
        client=Client([sys.executable,'-u','-c',SERVER],self.workspace,m._environment(self.root/'home'),allowed)
        timer=threading.Timer(.15,lambda:m.set_enabled(self.root,'sequential-thinking',False));timer.start()
        try:
            with self.assertRaises(MCPError) as error:
                client.request('tools/call',{'name':'echo','arguments':{'sleep':True}},2)
            self.assertEqual(error.exception.code,'plugin_disabled')
            self.assertIsNotNone(client.process.poll())
        finally:timer.join();client.close()

    def test_async_install_idempotent_and_verified_publish(self):
        calls=[]
        class FakeProcess:
            pid=99999999
            def __init__(inner, command, **kwargs):
                calls.append(command);inner.returncode=None;inner.start=time.monotonic()
                folder=Path(command[command.index('--prefix')+1]);make_ready(self.root,folder=folder)
            def poll(inner):
                if time.monotonic()-inner.start>.2:inner.returncode=0
                return inner.returncode
        with patch.object(m,'NODE',Path(sys.executable)),patch.object(m,'NPM',Path(sys.executable)), \
             patch.object(m.subprocess,'Popen',FakeProcess),patch('ai_platform.tools.process._windows_job',return_value=lambda:None):
            first=m.install(self.root,'sequential-thinking');second=m.install(self.root,'sequential-thinking')
            self.assertEqual(first['job_id'],second['job_id'])
            self.assertTrue(m.has_active_install(self.root))
            deadline=time.monotonic()+3
            while time.monotonic()<deadline:
                state=m.install_status(self.root,first['job_id'])
                if state['status'] in ('ready','failed'):break
                time.sleep(.02)
        self.assertEqual(state['status'],'ready',state)
        self.assertEqual(len(calls),1)
        self.assertIn('--ignore-scripts',calls[0]);self.assertIn('--fetch-retries=0',calls[0])
        self.assertEqual(calls[0][-1],m.CATALOG[0]['package']+'@'+m.CATALOG[0]['version'])
        self.assertTrue(m.catalog(self.root)['plugins'][0]['installed'])

    def test_catalog_dead_owner_reports_interrupted(self):
        root=m._root(self.root)
        m._write_json(root/'_latest'/'playwright.json',{'job_id':'a'*32,'status':'installing','owner_pid':12345})
        with patch.object(m,'_owner_alive',return_value=False):
            row=next(row for row in m.catalog(self.root)['plugins'] if row['id']=='playwright')
        self.assertEqual(row['status'],'interrupted')
        self.assertFalse(m.has_active_install(self.root))

    def test_unverified_existing_folder_not_overwritten(self):
        target=self.root/'plugins'/'sequential-thinking';target.mkdir(parents=True)
        (target/'original.txt').write_text('original')
        with patch.object(m,'NODE',Path(sys.executable)),patch.object(m,'NPM',Path(sys.executable)):
            with self.assertRaises(MCPError) as error:m.install(self.root,'sequential-thinking')
        self.assertEqual(error.exception.code,'install_exists')
        self.assertEqual((target/'original.txt').read_text(),'original')

    def test_shutdown_only_owned_installers(self):
        key=(str(m._root(self.root)),'sequential-thinking');event=threading.Event()
        class FakeProcess:
            pid=23456
            def poll(self):return None
        m._JOBS[key]=event;m._OWNED[key]=FakeProcess()
        try:
            with patch('ai_platform.tools.process.kill_tree') as kill:
                m.shutdown(self.root);kill.assert_called_once_with(23456)
            self.assertTrue(event.is_set())
        finally:m._JOBS.pop(key);m._OWNED.pop(key)


if __name__=='__main__':unittest.main()
