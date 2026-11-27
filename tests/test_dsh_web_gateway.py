"""Isolated DSH networking security and wire-protocol regression tests."""
import http.client
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from cli_gateway import Gateway
import cli_dsh
import dsh_web_gateway as web
import plugin_deepseek_web


class DSHNetworkTests(unittest.TestCase):
    def test_local_system_proxy_and_loopback_bypass(self):
        env = {'NO_PROXY': 'example.org', 'no_proxy': 'example.net'}
        result = web.network_environment(env, {'http':'http://127.0.0.1:7890', 'https':'http://127.0.0.1:7890'})
        self.assertEqual(result['HTTPS_PROXY'], 'http://127.0.0.1:7890')
        self.assertEqual(result['https_proxy'], result['HTTPS_PROXY'])
        self.assertEqual(result['NO_PROXY'], result['no_proxy'])
        for host in (*web.LOOPBACK_BYPASS, 'example.org', 'example.net'):
            self.assertIn(host, result['NO_PROXY'].split(','))
        self.assertNotIn('HTTPS_PROXY', env)

    def test_reject_nonlocal_or_authenticated_system_proxy(self):
        for raw in ('http://proxy.invalid:80', 'http://user:password@127.0.0.1:80',
                    'socks5://127.0.0.1:7890', 'http://127.0.0.1:7890/path', 'http://127.0.0.1:99999'):
            self.assertNotIn('HTTPS_PROXY', web.network_environment({}, {'https':raw}))
        self.assertEqual(web.network_environment({'HTTPS_PROXY':'http://explicit.invalid:8'}, {})['HTTPS_PROXY'],
                         'http://explicit.invalid:8')

    def test_profile_uses_search_api_not_auxiliary_model(self):
        for mode in ('full', 'read', 'chat'):
            cfg = {r['id']:r for r in cli_dsh.patch_config({}, 'm', 'http://127.0.0.1:2', cli_dsh.default_options(), mode, '.')}
            self.assertEqual(cfg['web']['config'], {'searchProvider':'deepseek-search-api', 'fetchProvider':'deepseek-fetch-api'})
            self.assertTrue(cfg['web-search-deepseek']['disabled'])
            search = cfg['web-deepseek-api']['config']
            self.assertEqual(search['baseURL'], 'http://127.0.0.1:2/mw/dsh')
            self.assertEqual(search['apiKeyEnv'], 'MW_DSH_API_KEY')
            self.assertFalse(search['sendOriginalQuestion'])
            self.assertEqual(cfg['tool-web']['config'], {'search':mode=='full','fetch':mode=='full'})

    def test_existing_plugin_only_receives_explicit_query(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(plugin_deepseek_web, 'call', return_value={'results':[]}) as call:
            result = web.search_handler({'mode':'full','data_dir':temp})(
                {'query':'public reference', 'count':3, 'need_content':False})
            self.assertEqual(result, {'results':[]})
            args = call.call_args.args
            self.assertEqual(args[1:], ('deepseek_search', {'query':'public reference','limit':3}))
            self.assertEqual(args[0].mode, 'full')

    def test_invalid_arguments_never_invoke_plugin(self):
        invalid = [{}, {'query':' '}, {'query':'x'*129}, {'query':'x','count':True},
                   {'query':'x','count':11}, {'query':'x','ori_question':'private prompt'},
                   {'query':'x','need_content':True}, {'query':'x','url':'https://other.invalid'}]
        with patch.object(plugin_deepseek_web, 'call') as call:
            for body in invalid:
                with self.assertRaises(ValueError): web.search_handler({'mode':'full'})(body)
            for mode in ('read','chat'):
                with self.assertRaises(ValueError): web.search_handler({'mode':mode})({'query':'x'})
            call.assert_not_called()

    def request(self, gateway, path='/mw/dsh/search', method='POST', body=b'{"query":"public"}', token=None, length=None):
        conn=http.client.HTTPConnection('127.0.0.1',int(gateway.url.rsplit(':',1)[1]),timeout=5)
        headers={'Authorization':'Bearer '+(gateway.token if token is None else token)}
        if length is not None: headers['Content-Length']=str(length)
        conn.request(method,path,body,headers)
        response=conn.getresponse(); data=response.read(); status=response.status;conn.close()
        return status,data

    def test_gateway_auth_exact_route_and_no_upstream_forwarding(self):
        callback=Mock(return_value={'results':[]}); opener=Mock()
        with Gateway('https://model.invalid','synthetic-source-key',opener=opener,dsh_search=callback) as gateway:
            self.assertEqual(self.request(gateway, token='wrong')[0],401)
            callback.assert_not_called()
            self.assertEqual(self.request(gateway, path='/mw/dsh/search?url=x')[0],404)
            self.assertEqual(self.request(gateway, method='GET')[0],405)
            self.assertEqual(self.request(gateway, body=b'[]')[0],400)
            self.assertEqual(self.request(gateway, length=16385)[0],413)
            status,data=self.request(gateway)
            self.assertEqual(status,200);self.assertEqual(json.loads(data),{'results':[]})
            callback.assert_called_once_with({'query':'public'})
            opener.open.assert_not_called()
        self.assertIsNone(gateway._server.dsh_search)

    def test_route_opt_in_and_error_redaction(self):
        with Gateway('https://model.invalid','synthetic-key') as gateway:
            self.assertEqual(self.request(gateway)[0],404)
        def fail(body): raise RuntimeError('sensitive-exception-context')
        with Gateway('https://model.invalid','synthetic-key',dsh_search=fail) as gateway:
            status,data=self.request(gateway)
            self.assertEqual(status,502);self.assertNotIn(b'sensitive',data)


class DSHFetchTests(unittest.TestCase):
    request = DSHNetworkTests.request

    def test_fetch_fixed_plugin_and_truncation_notice(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(plugin_deepseek_web, 'call', return_value={'content':'public text','truncated':True}) as call:
            result = web.fetch_handler({'mode':'full','data_dir':temp})({'url':'https://example.com/'})
            self.assertIn('public text', result['content'])
            self.assertIn('truncated', result['content'])
            self.assertIn('status unknown', result['content'])
            self.assertEqual(call.call_args.args[1:], ('deepseek_fetch', {'url':'https://example.com/','max_chars':40000}))

    def test_fetch_rejects_private_and_sensitive_urls_before_service(self):
        bad = ('http://example.com/', 'https://localhost/', 'https://127.0.0.1/',
               'https://192.168.1.1/', 'https://198.18.0.1/', 'https://169.254.169.254/',
               'https://[::1]/', 'https://user:password@example.com/',
               'https://example.com/?api_key=synthetic', 'https://example.com:8443/')
        with patch.object(plugin_deepseek_web, 'call') as call:
            for url in bad:
                with self.assertRaises(Exception): web.fetch_handler({'mode':'full'})({'url':url})
            for body in ({}, {'url':'https://example.com/','headers':{}}, {'url':123}):
                with self.assertRaises(Exception): web.fetch_handler({'mode':'full'})(body)
            for mode in ('read','chat'):
                with self.assertRaises(ValueError): web.fetch_handler({'mode':mode})({'url':'https://example.com/'})
            call.assert_not_called()

    def test_fetch_gateway_auth_bounds_exact_route_cleanup(self):
        callback=Mock(return_value={'content':'public'}); opener=Mock()
        with Gateway('https://model.invalid','synthetic',opener=opener,dsh_fetch=callback) as gateway:
            path='/mw/dsh/fetch'; body=b'{"url":"https://example.com/"}'
            self.assertEqual(self.request(gateway,path=path,body=body,token='wrong')[0],401)
            self.assertEqual(self.request(gateway,path=path+'?x=1',body=body)[0],404)
            self.assertEqual(self.request(gateway,path=path,method='GET')[0],405)
            self.assertEqual(self.request(gateway,path=path,length=16385)[0],413)
            self.assertEqual(self.request(gateway,path=path,body=b'[]')[0],400)
            status,data=self.request(gateway,path=path,body=body)
            self.assertEqual(status,200); self.assertEqual(json.loads(data),{'content':'public'})
            callback.assert_called_once_with({'url':'https://example.com/'})
            opener.open.assert_not_called()
        self.assertIsNone(gateway._server.dsh_fetch)

    def test_fetch_dns_private_answer_still_rejected(self):
        from ai_platform.tools import web as reader
        import socket
        import time
        with patch.object(socket,'getaddrinfo', return_value=[(2,1,6,'',('10.0.0.1',443))]):
            with self.assertRaises(Exception): reader._addresses('example.com', time.monotonic()+1)


if __name__ == '__main__': unittest.main()
