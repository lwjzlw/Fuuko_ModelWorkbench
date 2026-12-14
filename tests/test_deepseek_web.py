"""Synthetic Search/Fetch contract checks; no real network or credentials."""
import copy
from email.message import Message
import io
import json
from pathlib import Path
import socket
import tempfile
import types
import unittest
import urllib.error
import urllib.request
from unittest.mock import Mock, patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import plugin_deepseek_web as web
import native_tools
import work_plugins
from native_tools import NativeTools, ToolError


KEY = 'OpaqueFixtureCredentialABC123'
ITEM = {'id': 'deepseek', 'enabled': True, 'configured': True, 'revision': 1, 'base_url': 'https://api.deepseek.com/anthropic',
        'protocol': 'anthropic', 'auth': {'mode': 'anthropic'}}
ROW = {'url': 'https://example.org/article?view=full', 'title': '标题',
       'snippet': '公开摘要', 'date': None}
REAL_OPENER = web._opener


class Response:
    def __init__(self, payload=None, *, raw=None, status=200, declared=None,
                 kind='application/json', encoding='identity', on_read=None):
        raw = raw if raw is not None else json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.body = io.BytesIO(raw)
        self.status = status
        self.headers = Message()
        self.headers['Content-Type'] = kind
        self.headers['Content-Encoding'] = encoding
        if declared is not None:
            self.headers['Content-Length'] = str(declared)
        self.sizes, self.closed, self.on_read = [], False, on_read

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True
        self.body.close()

    def read1(self, size):
        self.sizes.append(size)
        if self.on_read:
            self.on_read()
        return self.body.read(size)


class DeepSeekWebTests(unittest.TestCase):
    def setUp(self):
        self.native = types.SimpleNamespace(mode='full', provider='official-test',
                                            messages=['PRIVATE_CONVERSATION_CANARY'])
        self.item = copy.deepcopy(ITEM)
        self.source = Mock(return_value=self.item)
        self.key = Mock(return_value=KEY)
        self.services = types.SimpleNamespace(snapshot=self.source, get_key=self.key)
        self.native.tool_services = self.services
        self.addresses = self.enterContext(patch.object(web.plugin_web, '_addresses', return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 443))]))
        self.opener = Mock()
        self.make_opener = self.enterContext(patch.object(web, '_opener', return_value=self.opener))
        # All test dispatches must terminate in a fake opener, including failures.
        self.enterContext(patch.object(socket, 'socket', side_effect=AssertionError('Real network forbidden')))
        self.enterContext(patch.object(socket, 'getaddrinfo', side_effect=AssertionError('Real DNS forbidden')))

    def result(self, payload, *, name='deepseek_search', arguments=None, **kwargs):
        response = Response(payload, **kwargs)
        self.opener.open.return_value = response
        value = web.call(self.native, name, arguments or {'query': 'explicit words'})
        self.assertTrue(response.closed)
        return value

    def error(self, code, name='deepseek_search', arguments=None):
        with self.assertRaises(ToolError) as raised:
            web.call(self.native, name, arguments or {'query': 'explicit words'})
        self.assertEqual(raised.exception.code, code)
        self.assertNotIn(KEY, str(raised.exception))
        return raised.exception

    def test_availability_never_reads_key_and_requires_official_snapshot(self):
        for mode in ('bearer', 'anthropic', 'both'):
            for prefix in ('', '/v1', '/anthropic', '/anthropic/v1'):
                for port in ('', ':443'):
                    with self.subTest(mode=mode, prefix=prefix, port=port):
                        self.item['auth']['mode'] = mode
                        self.item['base_url'] = 'https://api.deepseek.com' + port + prefix
                        self.assertTrue(web.available(self.native))
        self.key.assert_not_called()
        self.opener.open.assert_not_called()
        self.assertFalse(web.available(types.SimpleNamespace(mode='full')))
        for mode in ('read', 'chat', None):
            self.assertFalse(web.available(types.SimpleNamespace(mode=mode, provider='official-test')))
        self.source.side_effect = ValueError('not configured')
        self.assertFalse(web.available(self.native))

    def test_same_name_third_party_or_ambiguous_url_cannot_expose_tools(self):
        for base in ('http://api.deepseek.com', 'https://api.deepseek.com.evil.test',
                     'https://api.deepseek.com.', 'https://api.deepseek.com:444',
                     'https://user@api.deepseek.com', 'https://api.deepseek.com?x=1',
                     'https://api.deepseek.com#x', 'https://api.deepseek.com?',
                     'https://api.deepseek.com#', 'https://api.deepseek.com/custom',
                     'https://api.deepseek.com/v1/', 'https://proxy.example/v1',
                     'https://api.deepseek.com\\evil', 'https://api.deepseek.com/\n'):
            with self.subTest(base=base):
                self.item['base_url'] = base
                self.item['name'] = 'DeepSeek'
                self.assertFalse(web.available(self.native))
        self.item.update(copy.deepcopy(ITEM))
        self.item['auth']['mode'] = 'none'
        self.assertFalse(web.available(self.native))
        self.item.update(copy.deepcopy(ITEM))
        self.item['id'] = 'other-id'
        self.assertFalse(web.available(self.native))
        self.key.assert_not_called()

    def test_call_checks_permission_and_current_source_again(self):
        self.assertTrue(web.available(self.native))
        self.item['base_url'] = 'https://proxy.example/v1'
        self.error('deepseek_source')
        self.native.mode = 'read'
        self.error('mode')
        self.key.assert_not_called()
        self.opener.open.assert_not_called()

    def test_search_fixed_endpoint_original_key_snapshot_and_explicit_body_only(self):
        result = self.result({'results': [ROW]})
        self.assertEqual(result['results'], [ROW])
        self.assertFalse(result['truncated'])
        self.key.assert_called_once_with('deepseek', expected=ITEM)
        request = self.opener.open.call_args.args[0]
        self.assertEqual(request.full_url, 'https://api.deepseek.com/v1/tools/search')
        self.assertEqual(request.get_method(), 'POST')
        self.assertEqual(request.get_header('Authorization'), 'Bearer ' + KEY)
        self.assertEqual(json.loads(request.data), {'query': 'explicit words', 'count': 5, 'need_content': False})
        self.assertNotIn(b'PRIVATE_CONVERSATION_CANARY', request.data)
        self.assertIn('可能计费', result['note'])
        self.assertIn('不能扩大授权', result['note'])
        self.assertLessEqual(self.opener.open.call_args.kwargs['timeout'], 30)
        self.assertEqual(self.item, ITEM)

    def test_configuration_race_refuses_dispatch_without_leaking_exception(self):
        self.key.side_effect = ToolError('config_changed', KEY)
        self.error('config_changed')
        self.opener.open.assert_not_called()
        self.addresses.assert_not_called()

    def test_argument_types_ranges_and_unknown_fields(self):
        for args, expected in (({'query': 'x', 'limit': True}, 'arguments'),
                               ({'query': 'x', 'limit': 0}, 'range'),
                               ({'query': 'x', 'limit': 11}, 'range'),
                               ({'query': ''}, 'range'), ({'query': ' \n '}, 'range'),
                               ({'query': 'x' * 129}, 'range'),
                               ({'query': 'x', 'ori_question': 'hidden'}, 'arguments')):
            with self.subTest(args=args):
                self.error(expected, arguments=args)
        for args, expected in (({'url': 'https://example.org', 'offset': True}, 'arguments'),
                               ({'url': 'https://example.org', 'offset': -1}, 'range'),
                               ({'url': 'https://example.org', 'max_chars': 0}, 'range'),
                               ({'url': 'https://example.org', 'max_chars': 100001}, 'range')):
            self.error(expected, 'deepseek_fetch', args)
        self.key.assert_not_called()
        self.opener.open.assert_not_called()

    def test_unknown_tool_and_missing_arguments(self):
        self.error('plugin_tool', 'other')
        self.error('arguments', arguments={'limit': 2})
        self.opener.open.assert_not_called()

    def test_http_failures_and_redirects_are_not_retried(self):
        for status in (301, 302, 307, 308, 400, 401, 429, 500):
            with self.subTest(status=status):
                self.opener.open.reset_mock()
                body = io.BytesIO(KEY.encode())
                error = urllib.error.HTTPError('https://elsewhere.invalid', status, KEY, {}, body)
                self.opener.open.side_effect = error
                self.error('redirect_refused' if status < 400 else 'deepseek_http')
                self.opener.open.assert_called_once()
                self.assertTrue(body.closed)
        self.opener.open.side_effect = None
        self.opener.open.return_value = Response({'results': []}, status=302)
        self.error('redirect_refused')
        with self.assertRaises(ToolError):
            web.plugin_web._NoRedirect().redirect_request(None, None, 302, '', {}, 'https://elsewhere.invalid')

    def test_network_error_is_sanitized_once(self):
        for error in (OSError(KEY), urllib.error.URLError(KEY)):
            self.opener.open.reset_mock()
            self.opener.open.side_effect = error
            self.error('deepseek_network')
            self.opener.open.assert_called_once()

    def test_response_mime_encoding_and_declared_size_are_bounded(self):
        for params, code in (({'kind': 'text/html'}, 'deepseek_response'),
                             ({'encoding': 'gzip'}, 'content_encoding'),
                             ({'declared': web.MAX_BYTES + 1}, 'response_size'),
                             ({'declared': -1}, 'response_size'),
                             ({'declared': 'bogus'}, 'deepseek_response')):
            with self.subTest(params=params):
                response = Response({'results': []}, **params)
                self.opener.open.return_value = response
                self.error(code)
                self.assertEqual(response.sizes, [])
                self.assertTrue(response.closed)

    def test_actual_size_limit_applies_without_content_length(self):
        response = Response(raw=b' ' * (web.MAX_BYTES + 1))
        self.opener.open.return_value = response
        self.error('response_size')
        self.assertLessEqual(max(response.sizes), 65536)
        self.assertEqual(response.sizes[-1], 1)

    def test_response_json_and_row_shape_validation(self):
        for raw in (b'\xff', b'not-json', b'[]', b'{"results": NaN}', b'{"results": Infinity}'):
            self.opener.open.return_value = Response(raw=raw)
            self.error('deepseek_response')
        self.opener.open.return_value = Response({'results': None})
        self.error('deepseek_response')
        for payload in ({'results': [dict(ROW, snippet=123)]},
                        {'results': [dict(ROW, date=123)]},
                        {'results': [{k: v for k, v in ROW.items() if k != 'date'}]},
                        {'results': [dict(ROW, url='javascript:alert(1)')]},
                        {'results': [dict(ROW, url='https://u:p@example.org/')]},
                        {'results': [dict(ROW, url='https://example.org/' + 'x' * 4096)]}):
            result = self.result(payload)
            self.assertEqual(result['results'], [])
            self.assertEqual(result['filtered_count'], 1)
            self.assertEqual(result['result_status'], 'filtered_all')
        self.opener.open.return_value = Response({'content': None})
        self.error('deepseek_response', 'deepseek_fetch', {'url': 'https://example.org/'})

    def test_exact_key_echo_is_rejected_even_nested_and_json_escaped(self):
        for key in (KEY, 'Opaque"Fixture\\Credential'):
            self.key.return_value = key
            for payload in ({'results': [dict(ROW, snippet='echo ' + key)]},
                            {'results': [], 'ignored_metadata': {'nested': [key]}},
                            {'results': [], key: 'secret dict key'}):
                self.opener.open.return_value = Response(payload)
                error = self.error('credential_echo')
                self.assertNotIn(key, str(error))
            self.opener.open.reset_mock()
            self.error('url_credential', arguments={'query': 'prefix ' + key})
            self.opener.open.assert_not_called()

    def test_key_formats_and_provider_errors_do_not_leak(self):
        for key in ('', 'bad\nheader', '中文', 'x' * 8193):
            self.key.return_value = key
            self.error('deepseek_credential')
        self.key.side_effect = ToolError('credential', KEY)
        self.error('deepseek_credential')
        self.opener.open.assert_not_called()

    def test_search_bounds_escaped_whole_json_and_preserves_urls(self):
        rows = [dict(ROW, title='"\x01' * 1000, snippet='\\\n\x02' * 4000,
                     url=f'https://example.org/{i}?view=full', date='x' * 200) for i in range(12)]
        result = self.result({'results': rows}, arguments={'query': '查询', 'limit': 10})
        self.assertLessEqual(web._size(result), 58000)
        self.assertTrue(result['truncated'])
        self.assertEqual(result['available_results'], 12)
        self.assertEqual(result['returned_count'], len(result['results']))
        self.assertGreater(result['returned_count'], 0)
        self.assertLessEqual(result['returned_count'], 10)
        for index, row in enumerate(result['results']):
            self.assertEqual(row['url'], rows[index]['url'])
            self.assertLessEqual(len(row['title']), 1000)
            self.assertLessEqual(len(row['snippet']), 3500)
            self.assertLessEqual(len(row['date']), 100)

    def test_fetch_public_url_validation_precedes_credentials_or_request(self):
        for url in ('http://example.org/', 'https://localhost/', 'https://127.0.0.1/',
                    'https://192.168.1.1/', 'https://169.254.169.254/',
                    'https://example.org:444/', 'https://u:p@example.org/',
                    'https://example.org/?api_key=anything'):
            with self.subTest(url=url):
                with self.assertRaises(ToolError):
                    web.call(self.native, 'deepseek_fetch', {'url': url})
        self.key.assert_not_called()
        self.opener.open.assert_not_called()
        self.addresses.assert_not_called()
        self.addresses.side_effect = ToolError('private_address', 'private DNS')
        self.error('private_address', 'deepseek_fetch', {'url': 'https://example.org/'})
        self.key.assert_not_called()

    def test_fetch_unicode_and_escape_pages_are_complete_and_bounded(self):
        original = ('中😀"\\\n\x01' * 14000) + '尾部'
        self.opener.open.side_effect = lambda *args, **kwargs: Response({'content': original})
        offset, restored, pages = 0, '', 0
        while True:
            result = web.call(self.native, 'deepseek_fetch',
                              {'url': ROW['url'], 'offset': offset, 'max_chars': 100000})
            self.assertLessEqual(web._size(result), 58000)
            self.assertEqual(result['offset'], offset)
            self.assertEqual(result['total_chars'], len(original))
            self.assertEqual(result['url'], ROW['url'])
            self.assertNotIn('statusCode', result)
            self.assertIn('目标网页状态码未知', result['note'])
            self.assertIn('每页重新获取', result['note'])
            restored += result['content']
            pages += 1
            if result['next_offset'] is None:
                self.assertFalse(result['truncated'])
                break
            self.assertGreater(result['next_offset'], offset)
            self.assertEqual(result['next_offset'], offset + len(result['content']))
            offset = result['next_offset']
            self.assertLess(pages, 30)
        self.assertEqual(restored, original)
        self.assertGreater(pages, 1)
        for call in self.opener.open.call_args_list:
            request = call.args[0]
            self.assertEqual(request.full_url, 'https://api.deepseek.com/v1/tools/fetch')
            self.assertEqual(json.loads(request.data), {'url': ROW['url']})

    def test_fetch_default_limit_end_page_and_changed_source(self):
        result = self.result({'content': 'x' * 25000}, name='deepseek_fetch',
                             arguments={'url': 'https://example.org/'})
        self.assertEqual(len(result['content']), 20000)
        self.assertEqual(result['next_offset'], 20000)
        self.assertFalse(result['page_limited'])
        result = self.result({'content': '末尾'}, name='deepseek_fetch',
                             arguments={'url': 'https://example.org/', 'offset': 2})
        self.assertEqual(result['content'], '')
        self.assertIsNone(result['next_offset'])
        self.opener.open.return_value = Response({'content': '短'})
        self.error('range', 'deepseek_fetch', {'url': 'https://example.org/', 'offset': 2})

    def test_read_deadline_is_checked_after_each_chunk(self):
        now = [100.0]
        response = Response({'results': []}, on_read=lambda: now.__setitem__(0, 131.0))
        self.opener.open.return_value = response
        with patch.object(web.time, 'monotonic', side_effect=lambda: now[0]):
            self.error('network_timeout')
        self.assertEqual(len(response.sizes), 1)
        self.opener.open.assert_called_once()

    def test_deadline_watchdog_closes_socket_and_rejects_late_socket(self):
        stream, late = Mock(), Mock()
        watch = web._DeadlineIO(web.time.monotonic() + 30)
        with watch:
            watch.track(stream)
            watch._expire()
            stream.shutdown.assert_called_once_with(socket.SHUT_RDWR)
            stream.close.assert_called_once()
            with self.assertRaises(TimeoutError):
                watch.track(late)
            late.close.assert_called_once()
        stream.close.assert_called()

    def test_native_and_runtime_expose_by_service_not_chat_provider(self):
        with tempfile.TemporaryDirectory(prefix='deepseek-contract-') as path:
            root = Path(path)
            workspace = root / 'workspace'
            workspace.mkdir()
            request = {'workspace': str(workspace), 'data_dir': str(root / 'synthetic-data'),
                       'run_id': 'synthetic-tools', 'project_id': 'synthetic',
                       'provider': 'unrelated-chat-provider', 'model': 'unrelated-model', 'messages': []}
            names = {'deepseek_search', 'deepseek_fetch'}
            def make(mode):
                with patch.object(native_tools, 'ToolServiceStore', return_value=self.services):
                    native = NativeTools(dict(request, mode=mode))
                self.addCleanup(native.close)
                return native
            for mode in ('chat', 'read', 'full'):
                native = make(mode)
                self.assertEqual(names & set(native.toolbox.entries),
                                 names if mode == 'full' else set())
            self.key.assert_not_called()
            self.item['enabled'] = False
            self.assertFalse(names & set(make('full').toolbox.entries))
            self.item['enabled'] = True
            native = make('full')
            self.opener.open.return_value = Response({'results': [ROW]})
            result = native.call('deepseek_search', {'query': 'literal explicit query'})
            self.assertEqual(result['results'][0]['url'], ROW['url'])
            self.assertEqual(native.receipts, [])
            self.opener.open.reset_mock()
            self.key.reset_mock()
            work_plugins.set_enabled(native.data, 'deepseek_web', False)
            with self.assertRaises(ToolError) as error:
                native.call('deepseek_search', {'query': 'must not dispatch'})
            self.assertEqual(error.exception.code, 'plugin_disabled')
            self.key.assert_not_called()
            self.opener.open.assert_not_called()
            self.assertFalse(names & set(make('full').toolbox.entries))

    def test_transport_pins_direct_tls_and_preserves_proxy_tunnel(self):
        # Test the actual opener construction with fake sockets and TLS. Network
        # remains forbidden; capture the nested connection through do_open.
        direct = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 443))]
        proxy = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('127.0.0.1', 7890))]
        for tunneled in (False, True):
            with self.subTest(tunneled=tunneled):
                stream, secured, context = Mock(), Mock(), Mock()
                context.wrap_socket.return_value = secured
                watch = Mock(deadline=web.time.monotonic() + 30)
                with patch.object(web.urllib.request, 'build_opener', side_effect=lambda *handlers: handlers), \
                     patch.object(web.ssl, 'create_default_context', return_value=context), \
                     patch.object(socket, 'socket', return_value=stream), \
                     patch.object(socket, 'getaddrinfo', return_value=proxy) as resolver:
                    handlers = REAL_OPENER(direct, watch)
                    self.assertIsInstance(handlers[0], web.plugin_web._NoRedirect)
                    def do_open(connection_type, request, **kwargs):
                        connection = connection_type('proxy.example:7890' if tunneled else 'api.deepseek.com',
                                                     context=kwargs['context'])
                        if tunneled:
                            connection.set_tunnel('api.deepseek.com', 443)
                            connection._tunnel = Mock()
                        connection.connect()
                        return connection
                    handlers[1].do_open = do_open
                    connection = handlers[1].https_open(urllib.request.Request(web.ENDPOINT + 'search'))
                    stream.connect.assert_called_once_with(proxy[0][-1] if tunneled else direct[0][-1])
                    context.wrap_socket.assert_called_once_with(
                        stream, server_hostname='api.deepseek.com', do_handshake_on_connect=False)
                    self.assertEqual([call.args[0] for call in watch.track.call_args_list], [stream, secured])
                    secured.do_handshake.assert_called_once()
                    if tunneled:
                        resolver.assert_called_once_with('proxy.example', 7890, type=socket.SOCK_STREAM)
                        connection._tunnel.assert_called_once()
                    else:
                        resolver.assert_not_called()


if __name__ == '__main__':
    unittest.main()
