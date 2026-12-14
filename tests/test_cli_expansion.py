"""Isolated API-source reuse, capability routing, command and gateway contracts."""
import copy
import gzip
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers
import cli_registry
import cli_claude
import cli_adapter_common as common
import cli_gateway
import server
from store import Store


class ExpansionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mw-cli-expansion-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        old = providers._DATA
        self.addCleanup(providers.configure, old)
        providers.configure(self.root/'data')
        self.addCleanup(patch.stopall)
        patch.object(providers, '_dpapi', side_effect=lambda value, encrypt=False: value).start()
        patch.object(providers, '_builtin_cli', return_value=None).start()
        self.source = providers.save_provider({'id':'source_api','label':'Registered API','protocol':'anthropic',
            'base_url':'https://synthetic.invalid/v1','auth':{'mode':'anthropic'},'model':'claude-opus-5-5',
            'models':['claude-opus-5-5']}, key='synthetic-secret')
        self.alias = providers.save_provider({'id':'source_cli','label':'CLI reuse','protocol':'cli_claude',
            'api_source_id':'source_api','model':'claude-opus-5-5'})

    def test_reuse_does_not_duplicate_credentials_and_tracks_endpoint(self):
        self.assertFalse((providers._DATA/'credentials/source_cli.dpapi').exists())
        self.assertEqual(providers.get_key('source_cli', expected=self.alias), 'synthetic-secret')
        updated = dict(self.source, base_url='https://changed.invalid/v1')
        providers.save_provider(updated)
        with self.assertRaisesRegex(Exception, '更改'):
            providers.get_key('source_cli', expected=self.alias)
        self.assertEqual(providers.get_provider('source_cli')['base_url'], updated['base_url'])

    def test_reuse_rejects_incompatible_protocol_cycle_and_key(self):
        with self.assertRaisesRegex(ValueError, '协议'):
            providers.save_provider({'id':'bad_codex','protocol':'cli_codex','api_source_id':'source_api'})
        with self.assertRaisesRegex(ValueError, '引用链'):
            providers.save_provider({'id':'bad_chain','protocol':'cli_claude','api_source_id':'source_cli'})
        with self.assertRaisesRegex(ValueError, '密钥'):
            providers.save_provider(dict(self.alias), key='another-secret')

    def test_catalog_does_not_export_credential_or_auth_fields(self):
        data = cli_registry.catalog()
        self.assertEqual({r['id'] for r in data['types']}, {'agy','claude','codex','dsh','kimi','qoder'})
        self.assertNotIn('synthetic-secret', json.dumps(data))
        self.assertNotIn('auth', data['api_sources'][0])
        self.assertEqual(data['api_sources'][0]['models'][0]['id'], 'claude-opus-5-5')

    def test_cli_references_do_not_duplicate_quota_accounts(self):
        import quota
        # sources() now preserves visible CLI membership; the public account
        # projection and refresh targets must still share the API owner.
        with patch.object(quota, '_quota_records', return_value=[self.source, self.alias]), \
             patch.object(quota, 'check', return_value={'id':'source_api', 'status':'ok', 'kind':'balance', 'balance':5}) as probe, \
             patch.object(quota, '_save_cache'):
            rows = quota.sources()
            self.assertEqual({r['id'] for r in rows}, {'source_api', 'source_cli'})
            self.assertEqual({r['owner_id'] for r in rows}, {'source_api'})
            with patch.dict(quota._CACHE, {}, clear=True):
                result = quota.refresh(['source_cli'])
            self.assertEqual(probe.call_count, 1)
            self.assertEqual(probe.call_args.args[0]['id'], 'source_api')
            self.assertEqual(len(result['accounts']), 1)
            self.assertEqual(set(result['accounts'][0]['ids']), {'source_api', 'source_cli'})

    def test_unknown_commands_and_terminal_commands_cannot_be_run_as_prompts(self):
        with self.assertRaisesRegex(ValueError, '未登记'):
            cli_registry.checked_command(self.alias, '/made-up')
        with self.assertRaisesRegex(ValueError, '原生'):
            cli_registry.validate_run_command(self.alias, {'name':'login'})
        self.assertEqual(cli_registry.validate_run_command(self.alias, {'name':'output-style'})['name'], 'output-style')

    def test_profile_preserves_permission_and_sandbox_choices(self):
        values = cli_claude.default_options()
        values.update(approval='deny', full_mode='plan', skip_permissions=False, effort='low', resume=False)
        desired = cli_registry.profile(self.alias, values)['values']
        self.assertEqual((desired['approval'], desired['full_mode'], desired['skip_permissions']), ('deny','plan',False))
        self.assertEqual((desired['effort'], desired['resume']), ('high',True))

    def test_extended_claude_options_are_real_argv_and_do_not_remove_permissions(self):
        values = cli_claude.validate_options({'max_budget_usd':5,'fallback_model':'fixture-alt',
            'tools':['Read','Edit'],'mcp_config':'{"mcpServers":{}}','strict_mcp_config':True,
            'setting_sources':'project,local'})
        flags = cli_claude.option_flags(values, 'full')
        for name in ('--max-budget-usd','--fallback-model','--tools','--mcp-config','--strict-mcp-config','--setting-sources'):
            self.assertIn(name, flags)
        self.assertNotIn('--dangerously-skip-permissions', flags)

    def test_agy_profile_follows_selected_model_without_changing_permissions(self):
        import cli_agy
        values=cli_agy.default_options()
        values.update(effort='high', full_mode='auto', skip_permissions=True, sandbox=False)
        result=cli_registry.profile({'protocol':'cli_agy'}, values)['values']
        self.assertEqual(result, {**values, 'effort':''})

    def test_claude_probe_uses_the_same_source_auth_as_a_real_turn(self):
        source = dict(self.alias, headers={'X-Tenant':'fixture'}, user_agent='fixture-cli')
        def execute(command, cwd, env, prompt, mapper, **kwargs):
            mapper.result = {'subtype':'success','result':'fixture OK'}
            return 0, ''
        with patch.object(cli_claude, 'find_claude', return_value=['synthetic-claude']), \
             patch.object(cli_claude, '_source_key', return_value='synthetic-secret'), \
             patch.object(cli_claude, 'Gateway') as gateway, \
             patch.object(cli_claude, 'child_env', return_value={}), \
             patch.object(cli_claude, '_execute', side_effect=execute):
            result = cli_claude.probe(source, 'fixture-model', self.root)
        self.assertTrue(result['ok'], result)
        gateway.assert_called_once_with(source['base_url'], 'synthetic-secret',
            auth=source['auth'], headers=source['headers'], user_agent=source['user_agent'])

    def test_host_reset_has_chat_binding_and_running_guards(self):
        store = Store(self.root/'db')
        project = store.add_project('Synthetic', self.root)
        chat = store.create_chat(project['id'], 'source_cli','fixture-model')
        app = SimpleNamespace(data_dir=self.root/'data', store=store, lock=threading.RLock(), runs={}, provider=lambda *a: None)
        body = {'provider':'source_cli','chat_id':chat['id'],'command':'clear'}
        cli_claude.save_conversation(app.data_dir,chat['id'],'fixture-session')
        app.runs={'r':{'id':'r','chat_id':chat['id'],'status':'running'}}
        with self.assertRaisesRegex(ValueError,'当前任务'):
            cli_registry.execute_host(app,body)
        self.assertEqual(cli_claude.load_conversation(app.data_dir,chat['id']),'fixture-session')
        app.runs={}
        self.assertEqual(cli_registry.execute_host(app,body)['action'],'display')
        self.assertIsNone(cli_claude.load_conversation(app.data_dir,chat['id']))
        other=store.create_chat(project['id'],'source_api','fixture-model')
        with self.assertRaisesRegex(ValueError,'不一致'):
            cli_registry.execute_host(app,{**body,'chat_id':other['id']})

    def test_real_http_catalog_options_commands_profile(self):
        store = Store(self.root/'http-db')
        app=SimpleNamespace(data_dir=self.root/'data',store=store,token='synthetic-http',lock=threading.RLock(),runs={})
        httpd=ThreadingHTTPServer(('127.0.0.1',0),server.Handler);httpd.app=app
        thread=threading.Thread(target=httpd.serve_forever,daemon=True);thread.start()
        try:
            for path in ('/api/cli/catalog','/api/cli/options?provider=source_cli','/api/cli/commands?provider=source_cli'):
                conn=http.client.HTTPConnection('127.0.0.1',httpd.server_port,timeout=5)
                conn.request('GET',path,headers={'X-Workbench-Token':app.token}); response=conn.getresponse();data=json.loads(response.read());conn.close()
                self.assertEqual(response.status,200,data)
                self.assertNotIn('synthetic-secret',json.dumps(data))
            conn=http.client.HTTPConnection('127.0.0.1',httpd.server_port,timeout=5)
            conn.request('POST','/api/cli/profile',json.dumps({'provider':'source_cli','apply':True}),{'X-Workbench-Token':app.token,'Content-Type':'application/json'})
            response=conn.getresponse(); data=json.loads(response.read());conn.close()
            self.assertEqual(response.status,200,data)
            self.assertEqual(data['values']['effort'],'high')
        finally:
            httpd.shutdown();httpd.server_close();thread.join(3)


class AuthGatewayTests(unittest.TestCase):
    def test_injected_cli_token_is_replaced_for_anthropic_custom_and_no_auth(self):
        seen=[]
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def do_POST(self):
                seen.append(dict(self.headers)); self.rfile.read(int(self.headers.get('Content-Length','0')))
                self.send_response(200);self.send_header('Content-Length','2');self.end_headers();self.wfile.write(b'{}')
        upstream=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        thread=threading.Thread(target=upstream.serve_forever,daemon=True);thread.start()
        try:
            for auth in ({'mode':'anthropic'},{'mode':'custom','header':'X-Custom-Key','prefix':'Token '},{'mode':'none'}):
                with cli_gateway.Gateway('http://127.0.0.1:'+str(upstream.server_port),'fixture-secret',auth=auth,user_agent='ModelWorkbench/2.0') as gateway:
                    conn=http.client.HTTPConnection('127.0.0.1',int(gateway.url.rsplit(':',1)[1]),timeout=5)
                    conn.request('POST','/v1/messages',b'{}',{'Authorization':'Bearer '+gateway.token,'X-Custom-Key':'not-the-real-key','User-Agent':'genuine-cli'})
                    response=conn.getresponse();response.read();conn.close();self.assertEqual(response.status,200)
                    headers={k.lower():v for k,v in seen[-1].items()}
                    self.assertNotIn(gateway.token,str(headers));self.assertNotIn('authorization',headers)
                    self.assertEqual(headers['user-agent'],'genuine-cli')
                    if auth['mode']=='anthropic': self.assertEqual(headers['x-api-key'],'fixture-secret')
                    if auth['mode']=='custom': self.assertEqual(headers['x-custom-key'],'Token fixture-secret')
                    if auth['mode']=='none': self.assertNotIn('fixture-secret',str(headers))
        finally:
            upstream.shutdown();upstream.server_close();thread.join(3)

    def test_gateway_service_tier_injection_and_compression(self):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get('Content-Length', '0')))
                seen.append({'path': self.path, 'headers': {k.lower(): v for k, v in self.headers.items()}, 'body': body})
                self.send_response(200)
                self.send_header('Content-Length', '2')
                self.end_headers()
                self.wfile.write(b'{}')

        upstream = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        thread.start()
        try:
            item_no_tier = {'id': 'src_none', 'protocol': 'responses', 'options': {}, 'model_overrides': {}}
            self.assertIsNone(common.service_tier_resolver(item_no_tier))

            item = {'id': 'src_tier', 'protocol': 'responses', 'options': {},
                    'model_overrides': {'gpt-6.2-astra': {'options': {'service_tier': 'ultrafast'}},
                                        'gpt-6.1-sol': {'options': {'service_tier': 'priority'}}}}
            resolver = common.service_tier_resolver(item)
            self.assertTrue(callable(resolver))

            with cli_gateway.Gateway('http://127.0.0.1:' + str(upstream.server_port), 'fixture-secret',
                                     service_tier=resolver) as gateway:
                host_port = int(gateway.url.rsplit(':', 1)[1])

                def post(path, raw_body, extra_headers=None):
                    conn = http.client.HTTPConnection('127.0.0.1', host_port, timeout=5)
                    hdrs = {'Authorization': 'Bearer ' + gateway.token, 'Content-Type': 'application/json',
                            **(extra_headers or {})}
                    conn.request('POST', path, raw_body, hdrs)
                    resp = conn.getresponse()
                    resp.read()
                    conn.close()
                    self.assertEqual(resp.status, 200)
                    return seen[-1]

                # Per-model override injection on /v1/responses and /v1/chat/completions
                res1 = post('/v1/responses', json.dumps({'model': 'gpt-6.2-astra', 'input': 'hi'}).encode('utf-8'))
                self.assertEqual(res1['headers']['authorization'], 'Bearer fixture-secret')
                self.assertNotIn(gateway.token, str(res1['headers']))
                self.assertEqual(json.loads(res1['body']), {'model': 'gpt-6.2-astra', 'input': 'hi', 'service_tier': 'ultrafast'})

                res2 = post('/v1/chat/completions', json.dumps({'model': 'gpt-6.1-sol', 'messages': []}).encode('utf-8'))
                self.assertEqual(json.loads(res2['body']), {'model': 'gpt-6.1-sol', 'messages': [], 'service_tier': 'priority'})

                # Model without tier configured stays untouched
                untouched_bytes = b'{"model":"gpt-5.6-sol","input":"keep"}'
                res3 = post('/v1/responses', untouched_bytes)
                self.assertEqual(res3['body'], untouched_bytes)

                # Other paths (e.g. /v1/messages) are untouched
                msg_bytes = b'{"model":"gpt-6.2-astra","messages":[]}'
                res4 = post('/v1/messages', msg_bytes)
                self.assertEqual(res4['body'], msg_bytes)

                # gzip request body is decompressed, injected, and content-encoding stripped
                gz_body = gzip.compress(json.dumps({'model': 'gpt-6.2-astra', 'stream': True}).encode('utf-8'))
                res5 = post('/v1/responses', gz_body, {'Content-Encoding': 'gzip'})
                self.assertNotIn('content-encoding', res5['headers'])
                self.assertEqual(json.loads(res5['body']), {'model': 'gpt-6.2-astra', 'stream': True, 'service_tier': 'ultrafast'})

                # zstd request body when supported
                if cli_gateway._zstd is not None:
                    zst_body = cli_gateway._zstd.compress(json.dumps({'model': 'gpt-6.2-astra', 'input': 'z'}).encode('utf-8'))
                    res6 = post('/v1/responses', zst_body, {'Content-Encoding': 'zstd'})
                    self.assertNotIn('content-encoding', res6['headers'])
                    self.assertEqual(json.loads(res6['body']), {'model': 'gpt-6.2-astra', 'input': 'z', 'service_tier': 'ultrafast'})

            # service_tier=None keeps body byte-for-byte untouched
            with cli_gateway.Gateway('http://127.0.0.1:' + str(upstream.server_port), 'fixture-secret',
                                     service_tier=None) as gateway:
                conn = http.client.HTTPConnection('127.0.0.1', int(gateway.url.rsplit(':', 1)[1]), timeout=5)
                raw_exact = b'{"model": "gpt-6.2-astra",   "input": "exact"}'
                conn.request('POST', '/v1/responses', raw_exact, {'Authorization': 'Bearer ' + gateway.token})
                resp = conn.getresponse()
                resp.read()
                conn.close()
                self.assertEqual(resp.status, 200)
                self.assertEqual(seen[-1]['body'], raw_exact)
        finally:
            upstream.shutdown()
            upstream.server_close()
            thread.join(3)
