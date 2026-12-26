"""Plugin registry integration: synthetic settings and loopback HTTP only."""
from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import native_tools
import server
import work_plugins
from native_tools import ToolError,NativeTools
from store import Store


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='registry-synthetic-')
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.data=self.root/'data';self.data.mkdir()
        self.project=self.root/'project';self.project.mkdir()
    def runtime(self,mode='full'):
        return work_plugins.PluginRuntime(SimpleNamespace(data=self.data,mode=mode))
    def native(self,mode):
        store=Store(self.data)
        project=store.add_project('Synthetic plugin test',self.project)
        return NativeTools({'mode':mode,'workspace':str(self.project),'data_dir':str(self.data),
            'run_id':'synthetic','project_id':project['id'],'provider':'fixture','model':'fixture-model','messages':[]})
    def test_catalog_has_fixed_plugins_and_no_module_loading_input(self):
        catalog=work_plugins.catalog(self.data)
        expected={'document','spreadsheet','git','web','research','bilibili','deepseek_web','laozhang_image',
                  'session','preview','vision','skills','dsh','office','office_write','composition','composition_write',
                  'composition_live','project_team','web_video','video_generation'}
        expected |= set(work_plugins.OPTIONAL_PACK_INFO)
        self.assertEqual({row['id'] for row in catalog['plugins']}, expected)
        self.assertTrue(all(row['enabled'] for row in catalog['plugins']))
        self.assertTrue(all('module' not in row for row in catalog['plugins']))
        for identity in ('../plugin','os','__import__'):
            with self.assertRaises(ValueError):work_plugins.set_enabled(self.data,identity,True)
        with self.assertRaises(ValueError):work_plugins.set_enabled(self.data,'git','true')
    def test_settings_persist_and_concurrent_updates_do_not_lose_other_switches(self):
        ids=[row['id'] for row in work_plugins.CATALOG]
        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(lambda identity:work_plugins.set_enabled(self.data,identity,False),ids))
        saved=json.loads((self.data/'plugins.json').read_text(encoding='utf-8'))
        self.assertEqual(saved,{'version':1,'enabled':{identity:False for identity in ids}})
        self.assertTrue(all(not row['enabled'] for row in work_plugins.catalog(self.data)['plugins']))
        work_plugins.set_enabled(self.data,'web',True)
        enabled={row['id']:row['enabled'] for row in work_plugins.catalog(self.data)['plugins']}
        self.assertEqual([key for key,value in enabled.items() if value],['web'])
    def test_modes_chat_memory_read_local_full_network(self):
        names={mode:self.native(mode).callable_names() for mode in ('chat','read','full')}
        memory={'memory_read','memory_write','memory_search','memory_get','memory_note_write'}
        self.assertEqual(names['chat'],memory)
        self.assertTrue(memory|{'read_file','git_status'}<=names['read'])
        self.assertTrue({'web_read','papers_search','paper_lookup','fetch_url','run_command'}<=names['full'])
        self.assertFalse({'web_read','papers_search','paper_lookup','fetch_url','run_command'} & names['read'])
    def test_disable_is_checked_before_call_but_enable_cannot_expand_turn(self):
        runtime=self.runtime();identity,module,_=runtime.bindings['web_read']
        with patch.object(module,'call',return_value={'text':'synthetic'}) as invoke:
            work_plugins.set_enabled(self.data,'web',False)
            with self.assertRaises(ToolError) as caught:runtime.call('web_read',{'url':'https://example.org'})
            self.assertEqual(caught.exception.code,'plugin_disabled');invoke.assert_not_called()
            disabled=self.runtime()
            self.assertNotIn('web_read',{row['name'] for row in disabled.schemas})
            work_plugins.set_enabled(self.data,'web',True)
            with self.assertRaises(ToolError):disabled.call('web_read',{'url':'https://example.org'})
            self.assertEqual(runtime.call('web_read',{'url':'https://example.org'}),{'text':'synthetic'})
            self.assertEqual(invoke.call_count,1)
    def test_schema_copies_boolean_unknown_and_large_arguments(self):
        runtime=self.runtime();_,module,_=runtime.bindings['git_diff']
        schema=next(row for row in runtime.schemas if row['name']=='git_diff')
        schema['parameters']['properties'].clear()
        with patch.object(module,'call',return_value={'text':'fixture'}) as invoke:
            self.assertEqual(runtime.call('git_diff',{'staged':True}),{'text':'fixture'})
            for bad in ({'staged':1},{'staged':'true'},{'unlisted':True},{'path':'x'*50001}):
                with self.assertRaises(ToolError):runtime.call('git_diff',bad)
            self.assertEqual(invoke.call_count,1)
    def test_result_limit_and_obvious_secret_redaction(self):
        runtime=self.runtime();_,module,_=runtime.bindings['web_read']
        secret='sk-'+'SYNTHETIC'*4
        with patch.object(module,'call',return_value={'text':'test '+secret}):
            result=runtime.call('web_read',{'url':'https://example.org'})
            self.assertTrue(result['redacted']);self.assertNotIn(secret,json.dumps(result))
        with patch.object(module,'call',return_value={'text':'x'*60001}):
            with self.assertRaises(ToolError) as caught:runtime.call('web_read',{'url':'https://example.org'})
        self.assertEqual(caught.exception.code,'plugin_result')
    def test_structured_secret_fields_are_redacted_recursively(self):
        runtime=self.runtime();_,module,_=runtime.bindings['web_read']
        secret='SyntheticPasswordValue123456'
        result={'metadata':{'password':secret,'api_key':secret,'access_token':secret},'text':'public text'}
        with patch.object(module,'call',return_value=result):
            returned=runtime.call('web_read',{'url':'https://example.org'})
        self.assertNotIn(secret,json.dumps(returned))
    def test_json_credential_text_is_redacted(self):
        runtime=self.runtime();_,module,_=runtime.bindings['web_read']
        secret='SyntheticPasswordValue123456'
        for text in (json.dumps({'password':secret}),json.dumps({'api_key':secret}),json.dumps({'access_token':secret})):
            with self.subTest(text_type=text.split(':',1)[0]),patch.object(module,'call',return_value={'text':text}):
                returned=runtime.call('web_read',{'url':'https://example.org'})
            self.assertNotIn(secret,json.dumps(returned))
    def test_native_dispatch_wraps_plugin_errors_without_raw_detail(self):
        native=self.native('full');_,module,_=native.plugins.bindings['web_read']
        with patch.object(module,'call',side_effect=ValueError('SYNTHETIC_PRIVATE_DETAIL')):
            with self.assertRaises(ToolError) as caught:native.call('web_read',{'url':'https://example.org'})
        self.assertNotIn('SYNTHETIC_PRIVATE_DETAIL',caught.exception.message)
    def test_native_dispatch_shows_curated_plugin_reason(self):
        native=self.native('full');_,module,_=native.plugins.bindings['web_read']
        with patch.object(module,'call',side_effect=ValueError('只读解析支持已存在、非空、最多 200 MiB 的文件。')):
            with self.assertRaises(ToolError) as caught:native.call('web_read',{'url':'https://example.org'})
        self.assertIn('200 MiB',caught.exception.message)
    def test_malformed_settings_fail_closed(self):
        for value in ({'version':1,'enabled':{'web':'false'}},{'version':1,'enabled':{'unknown':True}},[]):
            (self.data/'plugins.json').write_text(json.dumps(value),encoding='utf-8')
            with self.assertRaises(ValueError):work_plugins.catalog(self.data)


class RegistryHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='registry-http-')
        self.root=Path(self.temp.name)
        self.app=server.Workbench(self.root/'data')
        self.httpd=ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
        self.httpd.daemon_threads=True;self.httpd.app=self.app;self.app.httpd=self.httpd
        self.thread=threading.Thread(target=self.httpd.serve_forever,daemon=True);self.thread.start()
    def tearDown(self):
        self.httpd.shutdown();self.httpd.server_close();self.thread.join(timeout=3);self.temp.cleanup()
    def request(self,method,body=None,*,auth=True,headers=None,send_body=True):
        fields={'Content-Type':'application/json'}
        if auth:fields['X-Workbench-Token']=self.app.token
        fields.update(headers or {})
        connection=http.client.HTTPConnection('127.0.0.1',self.httpd.server_port,timeout=5)
        try:
            raw=json.dumps(body).encode() if body is not None else None
            if not send_body and raw is not None:
                # Auth must reject from headers before reading a promised body.
                # Sending that body races an early close on Windows (10053).
                fields['Content-Length']=str(len(raw))
                raw=None
            connection.request(method,'/api/plugins',raw,fields)
            response=connection.getresponse();return response.status,json.loads(response.read())
        finally:connection.close()
    def test_get_post_require_token_host_origin_and_validate_input(self):
        for method in ('GET','POST'):
            body={'id':'web','enabled':False} if method=='POST' else None
            self.assertEqual(self.request(method,body,auth=False,send_body=False)[0],401)
            self.assertEqual(self.request(method,body,headers={'X-Workbench-Token':'wrong'},send_body=False)[0],401)
            self.assertEqual(self.request(method,body,headers={'Host':'attacker.invalid'},send_body=False)[0],403)
            self.assertEqual(self.request(method,body,headers={'Origin':'https://attacker.invalid'},send_body=False)[0],403)
        self.assertFalse((self.root/'data/plugins.json').exists())
        self.assertEqual(self.request('GET')[0],200)
        code,body=self.request('POST',{'id':'web','enabled':False})
        self.assertEqual(code,200);self.assertFalse(next(row for row in body['plugins'] if row['id']=='web')['enabled'])
        self.assertEqual(self.request('POST',{'id':'web','enabled':'false'})[0],400)
        self.assertEqual(self.request('POST',{'id':'unknown','enabled':True})[0],400)


if __name__=='__main__':unittest.main(verbosity=2)
