"""Offline balance/quota tests: loopback stubs stand in for every vendor."""
from contextlib import redirect_stdout
import gzip
import http.client
import io
import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import laozhang_usage
import local_settings
import mw
import providers
import quota
import server

# Synthetic provider lists must not discover/query the machine's real CLI login.
_real_local_codex_discovery = quota._local_codex_discovery
_local_codex_patch = patch.object(quota, '_local_codex_discovery',
                                  return_value={'command': None, 'logged_in': False})


def setUpModule():
    _local_codex_patch.start()


def tearDownModule():
    _local_codex_patch.stop()

KEY = 'sk-synthetic-quota-key-000000'
EXPECTED = 'https://synthetic.invalid'


def source(base, identity='synthetic', protocol='chat_completions', auth='bearer', cli=False):
    return {'id': identity, 'label': identity, 'protocol': protocol, 'base_url': base,
            'auth': {'mode': auth}, 'models': [{'id': 'exact-model'}],
            'cli': cli, 'timeout_seconds': 5}


class Stub:
    """Route table for one loopback upstream; records what was requested."""

    def __init__(self):
        self.routes = {}
        self.requests = []
        self.delay = 0.0
        self.lock = threading.Lock()
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), self._handler())
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base = 'http://127.0.0.1:{0}'.format(self.httpd.server_port)

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)

    def route(self, path, body, status=200, headers=None, delay=None):
        with self.lock:
            self.routes[path] = {'body': body, 'status': status,
                                 'headers': headers or {}, 'delay': delay}

    def seen(self, path):
        with self.lock:
            return [item for item in self.requests if item[0] == path]

    def _handler(stub):
        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                pass

            def do_GET(self):
                path = self.path.split('?')[0]
                with stub.lock:
                    stub.requests.append((path, dict(self.headers), self.path))
                    entry = stub.routes.get(path)
                if entry is None:
                    body = json.dumps({'error': 'not found'}).encode()
                    code, headers = 404, {}
                    delay = 0.0
                else:
                    raw = entry['body']
                    body = raw if isinstance(raw, bytes) else json.dumps(raw).encode()
                    code, headers, delay = entry['status'], entry['headers'], entry['delay'] or 0.0
                if delay:
                    import time
                    time.sleep(delay)
                self.send_response(code)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        return Handler


class LaoZhangTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = self.root / 'runtime'
        self.services = self.root / 'services'
        self.enterContext(patch.object(local_settings, 'tool_services_dir', return_value=self.services))
        self.enterContext(patch.object(providers, 'get_key', side_effect=AssertionError('no model key')))
        self.enterContext(patch.object(providers, 'providers', return_value=[]))
        self.enterContext(patch.object(providers, '_DATA', self.data))
        self.enterContext(patch.object(quota, '_DATA', None))
        self.enterContext(patch.object(quota, '_CACHE', {}))
        self.enterContext(patch.object(quota, '_CACHE_AT', 0.0))
        self.enterContext(patch.object(mw, '_setup_streams'))
        self.enterContext(patch.object(mw.Client, 'connect', side_effect=AssertionError('no MW backend')))
        self.token = 'nap_' + 'synthetic_only_' * 3
        self.profile = {'success': True, 'data': {'quota': 1250000, 'used_quota': 500001,
                                                  'access_token': 'response-private', 'email': 'do-not-store'}}
        self.logs = {'success': True, 'data': [
            {'type': 2, 'model_name': 'gpt-image-2.6-flare', 'quota': 25000, 'token_name': 'private-name'},
            {'type': 2, 'model_name': 'gpt-image-2.6-sunburst', 'quota': 50000, 'other': '{"n":2}'},
            {'type': 2, 'model_name': 'gpt-5-mini', 'quota': 99999},
            {'type': 1, 'model_name': 'gpt-image-2.6-flare', 'quota': 20000},
            {'type': 2, 'model_name': 'gpt-image-2.6-flare', 'quota': 0},
            {'type': 2, 'model_name': 'gpt-image-2.6-flare', 'quota': 25000, 'image_count': 0}]}

    def cli(self, *args):
        output = io.StringIO()
        with redirect_stdout(output), patch('sys.stderr', output):
            status = mw.main(['--data-dir', str(self.data), '--json', *args])
        self.safe(output.getvalue())
        return status, json.loads(output.getvalue())

    def safe(self, text):
        for private in (self.token, 'response-private', 'do-not-store', 'private-name'):
            self.assertNotIn(private, text)

    @unittest.skipUnless(sys.platform == 'win32', 'DPAPI')
    def test_local_import_is_atomic_verified_and_create_only(self):
        source_file = self.root / 'input'
        raw = ('\ufeff' + self.token + '\r\n').encode('utf8')
        source_file.write_bytes(raw)
        path = laozhang_usage._credential(self.data)
        with patch('urllib.request.OpenerDirector.open', side_effect=AssertionError('no HTTP')) as network:
            with patch.object(laozhang_usage.os, 'rename', side_effect=OSError(self.token)):
                self.assertEqual(self.cli('laozhang-import', '--file', str(source_file))[0], 1)
            self.assertFalse(path.exists())
            self.assertFalse(list(path.parent.glob('*.tmp')))
            self.assertEqual(self.cli('laozhang-import', '--file', str(source_file)), (0, {'imported': True}))
            ciphertext = path.read_bytes()
            self.assertNotIn(self.token.encode(), ciphertext)
            self.assertEqual(laozhang_usage.read_token(self.data), self.token)
            self.assertEqual(source_file.read_bytes(), raw)
            self.assertEqual(self.cli('laozhang-import', '--file', str(source_file))[0], 1)
            self.assertEqual(path.read_bytes(), ciphertext)
            self.assertFalse((path.parent / 'laozhang-image.dpapi').exists())
            network.assert_not_called()

    def test_cli_only_gets_profile_and_usage_and_decodes_gzip(self):
        stub = Stub()
        self.addCleanup(stub.close)
        stub.route('/api/user/self', gzip.compress(json.dumps(self.profile).encode()),
                   headers={'Content-Encoding': 'gzip'})
        stub.route('/api/log/self', self.logs)
        with patch.object(laozhang_usage, 'ORIGIN', stub.base), \
                patch.object(laozhang_usage, 'read_token', return_value=self.token):
            status, value = self.cli('laozhang-balance')
        self.assertEqual(status, 0)
        self.assertEqual([req[2] for req in stub.requests], ['/api/user/self', '/api/log/self?type=2&p=0'])
        for _, headers, _ in stub.requests:
            self.assertEqual(headers['Authorization'], self.token)
        self.assertEqual((value['balance_usd'], value['used_usd']), (2.5, 1.000002))
        self.assertEqual((value['sample_images'], value['avg_usd_per_image']), (3, 0.05))
        self.assertEqual((value['remaining_images'], value['threshold_images'], value['low_balance']), (50, 50, False))
        self.assertIsNotNone(datetime.fromisoformat(value['checked_at']).tzinfo)
        self.assertFalse(self.data.exists())

    def test_no_credential_no_network_and_no_card(self):
        with patch.object(quota, '_request_json') as request:
            status, value = self.cli('laozhang-balance')
            self.assertEqual(status, 1)
            self.assertIsNone(value['low_balance'])
            self.assertIn('凭据', value['error'])
            quota.configure(self.data)
            self.assertEqual(quota.cached()['accounts'], [])
            request.assert_not_called()

    def test_targeted_refresh_safe_cache_threshold_and_rotation(self):
        path = laozhang_usage._credential(self.data)
        path.parent.mkdir(parents=True)
        path.write_bytes(b'synthetic')
        quota.configure(self.data)
        with patch.object(laozhang_usage, 'read_token', return_value=self.token) as decrypt, \
                patch.object(quota, '_request_json', side_effect=[(200, doc, '') for doc in
                             (self.profile, self.logs)]) as get:
            self.assertIsNone(quota.cached()['accounts'][0]['result'])
            quota.refresh(['other'])
            decrypt.assert_not_called()
            data = quota.refresh([laozhang_usage.SOURCE_ID])
            self.assertEqual([call.args[0] for call in get.call_args_list],
                             ['https://api.laozhang.ai/api/user/self', 'https://api.laozhang.ai/api/log/self?type=2&p=0'])
            card = data['accounts'][0]
            self.assertEqual(card['members'][0]['label'], '老张 API（生图）')
            result = card['result']
            self.assertEqual(result['balance'], {'amount': 2.5, 'unit': 'USD'})
            self.assertEqual(result['used']['amount'], 1.000002)
            self.assertIn('约还能生成 50 张', result['extra'])
            self.assertFalse(result['low_balance'])
            self.safe(json.dumps(data))
            self.safe((self.data / quota.CACHE_FILE).read_text('utf8'))
            quota.set_laozhang_threshold(51)
            self.assertTrue(quota.cached()['accounts'][0]['result']['low_balance'])
            self.assertEqual(laozhang_usage.threshold(self.data), 51)
            path.write_bytes(b'changed synthetic')
            self.assertIsNone(quota.cached()['accounts'][0]['result'])
            path.unlink()
            self.assertEqual(quota.cached()['accounts'], [])
            self.assertEqual(get.call_count, 2)

    def test_bad_profile_redirect_or_error_does_not_leak(self):
        with patch.object(laozhang_usage, 'read_token', return_value=self.token):
            for status, doc, reason in [
                (200, {'success': False, 'message': self.token, 'code': 'ACCESS_TOKEN_SCOPE_DENIED'}, 'profile:read'),
                (200, {'success': True, 'data': {'quota': True, 'used_quota': 1}}, '字段'),
                (302, {'message': self.token}, '跳转'),
                (401, {'code': 'ACCESS_TOKEN_EXPIRED', 'message': self.token}, '过期')]:
                with patch.object(quota, '_request_json', return_value=(status, doc, self.token)) as get:
                    code, result = self.cli('laozhang-balance')
                    self.assertEqual(code, 1)
                    self.assertIn(reason, result['error'])
                    self.assertIsNone(result['balance_usd'])
                    self.assertEqual(get.call_count, 1)
            with patch.object(quota, '_request_json', side_effect=quota.ProbeError(self.token)):
                self.assertEqual(self.cli('laozhang-balance')[0], 1)

    def test_missing_logs_keep_wallet_without_fictitious_estimate(self):
        with patch.object(laozhang_usage, 'read_token', return_value=self.token):
            for status, doc, reason in [
                (403, {'code': 'ACCESS_TOKEN_SCOPE_DENIED', 'message': self.token}, 'usage:read'),
                (200, {'success': True, 'data': []}, '生图记录'),
                (200, {'success': False, 'message': self.token}, '查询失败')]:
                with patch.object(quota, '_request_json', side_effect=[(200, self.profile, ''), (status, doc, '')]):
                    code, value = self.cli('laozhang-balance')
                    self.assertEqual((code, value['balance_usd']), (0, 2.5))
                    self.assertIn(reason, value['note'])
                    self.assertIsNone(value['remaining_images'])
                    self.assertIsNone(value['low_balance'])

    def test_exact_floor_and_empty_wallet(self):
        with patch.object(laozhang_usage, 'read_token', return_value=self.token):
            for available, remaining in [(1249999, 49), (0, 0), (-10, 0)]:
                self.profile['data']['quota'] = available
                with patch.object(quota, '_request_json', side_effect=[(200, self.profile, ''), (200, self.logs, '')]):
                    value = quota.laozhang_balance(self.data)
                    self.assertEqual((value['remaining_images'], value['low_balance']), (remaining, True))


class QuotaProbeTests(unittest.TestCase):
    def setUp(self):
        self.stub = Stub()
        self.addCleanup(self.stub.close)

    def newapi_status(self, currency='CNY', rate=1):
        self.stub.route('/api/status', {'success': True, 'data': {
            'quota_per_unit': 500000, 'display_in_currency': True,
            'quota_display_type': currency, 'usd_exchange_rate': rate,
            'system_name': '样站', 'setup': True}})

    def test_deepseek_official_balance(self):
        self.stub.route('/user/balance', {'is_available': True, 'balance_infos': [
            {'currency': 'CNY', 'total_balance': '110.00', 'granted_balance': '10.00',
             'topped_up_balance': '100.00'}]})
        result = quota.check(source(self.stub.base + '/v1', 'deepseek'), key=KEY, adapter='deepseek')
        self.assertEqual(result['status'], 'ok', result)
        self.assertEqual(result['kind'], 'balance')
        self.assertEqual(result['balance'], {'amount': 110.0, 'unit': 'CNY'})
        self.assertIn('充值 ¥100.00', result['extra'][0])
        self.assertIn('赠送 ¥10.00', result['extra'][0])
        self.assertEqual(self.stub.seen('/user/balance')[0][1]['Authorization'], 'Bearer ' + KEY)
        self.assertEqual(self.stub.seen('/user/balance')[0][1]['User-Agent'], quota.DEFAULT_AGENT)

    def test_deepseek_rejected_key_is_redacted(self):
        self.stub.route('/user/balance', {'error': {'message': 'Authentication Fails ' + KEY}},
                        status=401)
        result = quota.check(source(self.stub.base + '/v1', 'deepseek'), key=KEY, adapter='deepseek')
        self.assertEqual(result['status'], 'unauthorized')
        self.assertIn('401', result['error'])
        self.assertNotIn(KEY, json.dumps(result, ensure_ascii=False))

    def test_relay_account_wallet_from_billing(self):
        # micuapi style: unlimited tokens, billing reports the account wallet.
        self.newapi_status()
        self.stub.route('/v1/dashboard/billing/subscription', {'hard_limit_usd': 700})
        self.stub.route('/v1/dashboard/billing/usage', {'total_usage': 59427.77})
        self.stub.route('/api/usage/token/', {'code': True, 'data': {
            'unlimited_quota': True, 'total_used': 134000000}})
        result = quota.check(source(self.stub.base, 'relay'), key=KEY, adapter='relay')
        self.assertEqual(result['status'], 'ok', result)
        self.assertEqual(result['kind'], 'balance')
        self.assertEqual(result['scope'], 'account')
        self.assertAlmostEqual(result['balance']['amount'], 105.7223)
        self.assertEqual(result['balance']['unit'], 'CNY')
        self.assertAlmostEqual(result['total']['amount'], 700)
        self.assertTrue(result['account_key'].startswith('relay|'))
        # Usage window must cover lifetime spend, not just the last 30 days.
        query = self.stub.seen('/v1/dashboard/billing/usage')[0][2]
        self.assertIn('start_date=', query)
        self.assertLess(query.split('start_date=')[1][:4], '2025')

    def test_relay_usd_panel_with_rate_stays_usd(self):
        self.newapi_status('CNY', 7.2)
        self.stub.route('/v1/dashboard/billing/subscription', {'hard_limit_usd': 20})
        self.stub.route('/v1/dashboard/billing/usage', {'total_usage': 500})
        result = quota.check(source(self.stub.base, 'relay'), key=KEY, adapter='relay')
        self.assertEqual(result['balance'], {'amount': 15.0, 'unit': 'USD'})

    def test_relay_unlimited_token_on_per_token_panel(self):
        # zhiqiao style: billing returns the unlimited sentinel, no wallet visible.
        self.newapi_status('USD', 6.8)
        self.stub.route('/v1/dashboard/billing/subscription', {'hard_limit_usd': 100000000})
        self.stub.route('/v1/dashboard/billing/usage', {'total_usage': 1424.53})
        self.stub.route('/api/usage/token/', {'code': True, 'data': {
            'unlimited_quota': True, 'total_used': 7122650}})
        result = quota.check(source(self.stub.base, 'relay'), key=KEY, adapter='relay')
        self.assertEqual(result['status'], 'ok', result)
        self.assertEqual(result['kind'], 'token_only')
        self.assertIsNone(result['balance'])
        self.assertAlmostEqual(result['used']['amount'], 14.2453)
        self.assertIn('余额看站点', result['note'])
        self.assertIsNone(result['account_key'])

    def test_relay_limited_token_is_marked_as_token_scope(self):
        self.newapi_status()
        self.stub.route('/v1/dashboard/billing/subscription', {'hard_limit_usd': 1.5})
        self.stub.route('/v1/dashboard/billing/usage', {'total_usage': 50})
        self.stub.route('/api/usage/token/', {'code': True, 'data': {
            'unlimited_quota': False, 'total_granted': 750000, 'total_used': 250000,
            'total_available': 500000}})
        result = quota.check(source(self.stub.base, 'relay'), key=KEY, adapter='relay')
        self.assertEqual(result['scope'], 'token')
        self.assertAlmostEqual(result['balance']['amount'], 1.0)
        self.assertIsNone(result['account_key'])

    def test_relay_without_any_endpoint_explains_itself(self):
        # No balance interface is "unsupported" (nothing to fix), not a failed query.
        result = quota.check(source(self.stub.base, 'relay'), key=KEY, adapter='relay')
        self.assertEqual(result['status'], 'unsupported')
        self.assertEqual(result['error'], '')
        self.assertIn('没有可查询的余额接口', result['note'])
        self.assertTrue(self.stub.seen('/v1/usage'), 'the Sub2API usage endpoint is tried last')

    def test_sub2api_usage_reports_the_keys_remaining_quota(self):
        self.stub.route('/v1/usage', {'remaining': 12.5, 'unit': 'USD', 'is_active': True})
        result = quota.check(source(self.stub.base + '/v1', 'relay'), key=KEY, adapter='relay')
        self.assertEqual((result['status'], result['kind'], result['scope']), ('ok', 'balance', 'token'), result)
        self.assertEqual(result['balance'], {'amount': 12.5, 'unit': 'USD'})
        self.assertEqual(result['endpoint'], '/v1/usage')
        self.assertEqual(self.stub.seen('/v1/usage')[0][1]['Authorization'], 'Bearer ' + KEY)
        self.stub.route('/v1/usage', {'quota': {'remaining': '3.2', 'used': '6.8', 'unit': 'CNY'}, 'is_active': False})
        nested = quota.check(source(self.stub.base + '/v1', 'relay'), key=KEY, adapter='relay')
        self.assertEqual((nested['balance'], nested['used']), ({'amount': 3.2, 'unit': 'CNY'}, {'amount': 6.8, 'unit': 'CNY'}))
        self.assertTrue(any('停用' in line for line in nested['extra']))
        # An answer without recognisable figures is not turned into a guessed number.
        self.stub.route('/v1/usage', {'object': 'list', 'data': []})
        unknown = quota.check(source(self.stub.base + '/v1', 'relay'), key=KEY, adapter='relay')
        self.assertEqual(unknown['status'], 'unsupported')
        self.assertIsNone(unknown['balance'])
        self.stub.route('/v1/usage', {'error': 'bad key ' + KEY}, status=401)
        rejected = quota.check(source(self.stub.base + '/v1', 'relay'), key=KEY, adapter='relay')
        self.assertEqual(rejected['status'], 'unauthorized')
        self.assertNotIn(KEY, json.dumps(rejected, ensure_ascii=False))

    def test_sub2api_wallet_is_one_account_balance(self):
        # Both group keys of one Sub2API account answer with the same wallet.
        self.stub.route('/v1/usage', {
            'balance': 90.79199242, 'remaining': 90.79199242, 'unit': 'USD',
            'planName': '钱包余额', 'isValid': True,
            'usage': {'total': {'actual_cost': 314.71, 'requests': 2588}}})
        result = quota.check(source(self.stub.base + '/v1', 'relay'), key=KEY, adapter='relay')
        self.assertEqual((result['status'], result['kind'], result['scope']), ('ok', 'balance', 'account'), result)
        self.assertAlmostEqual(result['balance']['amount'], 90.792)
        self.assertEqual(result['balance']['unit'], 'USD')
        self.assertIsNone(result['used'], 'per-key usage totals must not become account usage')
        self.assertIsNone(result['total'])
        self.assertIsNone(result['account_key'], 'the page merges identical wallet readings itself')
        self.assertIn('钱包余额', result['extra'][0])

    def test_local_and_unknown_cli_are_unsupported(self):
        local = quota.check(source('http://127.0.0.1:18081/v1', 'local_llm'))
        self.assertEqual(local['status'], 'unsupported')
        other = quota.check(source('', 'other_cli', 'cli_other', 'none'), adapter='cli')
        self.assertEqual(other['status'], 'unsupported')

    def test_adapter_detection(self):
        self.assertEqual(quota.adapter_for(source('', 'agy_cli', 'cli_agy', 'none')), 'agy')
        self.assertEqual(quota.adapter_for(source('https://api.kimi.com/coding/v1', 'k', auth='kimi_cli')),
                         'kimi_code')
        self.assertEqual(quota.adapter_for(source('https://api.deepseek.com/v1', 'd')), 'deepseek')
        self.assertEqual(quota.adapter_for(source('https://relay.example/v1', 'r')), 'relay')

    def test_plain_http_off_loopback_is_refused(self):
        with self.assertRaises(quota.ProbeError):
            quota._request_json('http://example.com/v1/models', {}, 5)

    def test_redirect_is_reported_instead_of_followed(self):
        self.stub.route('/user/balance', b'', status=302,
                        headers={'Location': 'https://evil.invalid/collect'})
        result = quota.check(source(self.stub.base + '/v1', 'deepseek'), key=KEY, adapter='deepseek')
        self.assertEqual(result['status'], 'error')
        self.assertIn('跳转', result['error'])

    def test_timeout_is_reported(self):
        self.stub.route('/user/balance', {'is_available': True}, delay=1.5)
        result = quota.check(source(self.stub.base + '/v1', 'deepseek'), key=KEY, timeout=0.3,
                             adapter='deepseek')
        self.assertEqual(result['status'], 'error')
        self.assertIn('超时', result['error'])

    def test_unusable_address_is_reported_not_raised(self):
        result = quota.check(source('https://user:secret@host.invalid/v1', 'broken'), key=KEY,
                             adapter='relay')
        self.assertEqual(result['status'], 'error')
        self.assertIn('来源地址无效', result['error'])


class QuotaOpenAiTests(unittest.TestCase):
    """The official platform answers credits (wallet) or spend (Admin key) only."""

    def setUp(self):
        self.stub = Stub()
        self.addCleanup(self.stub.close)
        self.item = source(self.stub.base + '/v1', 'openai_official')

    def probe(self, **kwargs):
        return quota.check(self.item, key=KEY, adapter='openai', **kwargs)

    def test_credit_grants_reports_the_wallet(self):
        self.stub.route('/v1/dashboard/billing/credit_grants', {
            'object': 'credit_summary', 'total_granted': 18.0, 'total_used': 4.25,
            'total_available': 13.75})
        result = self.probe()
        self.assertEqual(result['status'], 'ok', result)
        self.assertEqual(result['kind'], 'balance')
        self.assertEqual(result['balance'], {'amount': 13.75, 'unit': 'USD'})
        self.assertEqual(result['used'], {'amount': 4.25, 'unit': 'USD'})
        self.assertEqual(result['total'], {'amount': 18.0, 'unit': 'USD'})
        self.assertEqual(result['used_label'], '已用')
        self.assertTrue(result['account_key'].startswith('openai|'))
        headers = self.stub.seen('/v1/dashboard/billing/credit_grants')[0][1]
        self.assertEqual(headers['Authorization'], 'Bearer ' + KEY)
        # The wallet was found, so the Admin spend endpoint was not touched.
        self.assertEqual(self.stub.seen('/v1/organization/costs'), [])

    def test_credit_grants_without_available_field_is_derived(self):
        self.stub.route('/v1/dashboard/billing/credit_grants', {
            'total_granted': 10, 'total_used': 2.5})
        result = self.probe()
        self.assertEqual(result['status'], 'ok', result)
        self.assertEqual(result['balance'], {'amount': 7.5, 'unit': 'USD'})

    def test_admin_key_falls_back_to_organization_costs(self):
        self.stub.route('/v1/dashboard/billing/credit_grants', {'error': {'message': 'no wallet'}},
                        status=403)
        self.stub.route('/v1/organization/costs', {'object': 'page', 'has_more': False, 'data': [
            {'object': 'bucket', 'results': [
                {'amount': {'value': 0.5, 'currency': 'usd'}},
                {'amount': {'value': 0.25, 'currency': 'usd'}}]},
            {'object': 'bucket', 'results': [{'amount': {'value': 0.05, 'currency': 'usd'}}]}]})
        result = self.probe()
        self.assertEqual(result['status'], 'ok', result)
        self.assertEqual(result['kind'], 'spend')
        self.assertEqual(result['used'], {'amount': 0.8, 'unit': 'USD'})
        self.assertEqual(result['used_label'], '近 30 天已用')
        self.assertIsNone(result['balance'])
        self.assertIn('Admin', result['note'])
        self.assertTrue(result['link'].startswith('https://platform.openai.com/'))
        self.assertIn('start_time=', self.stub.seen('/v1/organization/costs')[0][2])

    def test_ordinary_secret_key_points_to_web_billing(self):
        # Observed 2026-11-04 with a real project key: both endpoints answer 403.
        self.stub.route('/v1/dashboard/billing/credit_grants', {'error': {'message':
                        'Your request to GET /v1/dashboard/billing/credit_grants must be made with a '
                        'session key (that is, it can only be made from the browser).'}}, status=403)
        self.stub.route('/v1/organization/costs', {'error': {'message':
                        'You have insufficient permissions for this operation. Missing scopes: api.usage.read.'}},
                        status=403)
        result = self.probe()
        self.assertEqual((result['status'], result['kind']), ('unsupported', 'web_only'), result)
        self.assertEqual(result['error'], '')
        self.assertTrue(result['link'].startswith('https://platform.openai.com/'))
        self.assertIn('普通密钥', result['note'])
        self.assertNotIn('api.usage.read', json.dumps(result, ensure_ascii=False))

    def test_monthly_estimate_rides_on_the_web_only_card(self):
        self.stub.route('/v1/dashboard/billing/credit_grants', {'error': {'message': 'session key'}},
                        status=403)
        self.stub.route('/v1/organization/costs', {'error': {'message': 'Missing scopes: api.usage.read.'}},
                        status=403)
        self.item['quota_estimate'] = {'monthly_usd': 100.0, 'reset_day': 8}
        fake = {'balance': {'amount': 90.0, 'unit': 'USD'}}
        with patch.object(quota, 'estimate', return_value=fake) as called:
            result = self.probe()
        called.assert_called_once()
        self.assertEqual(result['kind'], 'web_only')
        self.assertEqual(result['estimate'], fake)

    def test_project_key_without_admin_rights_explains_itself(self):
        self.stub.route('/v1/dashboard/billing/credit_grants',
                        {'error': {'message': 'Incorrect API key provided ' + KEY}}, status=401)
        self.stub.route('/v1/organization/costs',
                        {'error': {'message': 'You have insufficient permissions for this operation.'}},
                        status=403)
        result = self.probe()
        self.assertEqual(result['status'], 'unauthorized', result)
        self.assertIn('Admin', result['error'])
        self.assertIn('401', result['error'])
        self.assertNotIn(KEY, json.dumps(result, ensure_ascii=False))

    def test_unexpected_answers_are_reported_not_invented(self):
        self.stub.route('/v1/dashboard/billing/credit_grants', {'unexpected': True})
        self.stub.route('/v1/organization/costs', {'unexpected': True})
        result = self.probe()
        self.assertEqual(result['status'], 'error', result)
        self.assertIn('没有返回余额', result['error'])

    def test_detection_keeps_azure_on_the_relay_adapter(self):
        self.assertEqual(quota.adapter_for(source('https://api.openai.com/v1', 'o')), 'openai')
        self.assertEqual(quota.adapter_for(source('https://api.openai.azure.com/openai/v1', 'a')),
                         'relay')

    def test_bailian_is_console_only(self):
        item = source('https://dashscope.aliyuncs.com/compatible-mode/v1', 'ali')
        self.assertEqual(quota.adapter_for(item), 'bailian')
        result = quota.check(item, key='sk-test')
        self.assertEqual(result['status'], 'unsupported')
        self.assertEqual(result['link'], 'https://bailian.console.aliyun.com/')
        self.assertIn('余额', result['note'])


class QuotaEstimateTests(unittest.TestCase):
    """Monthly grant minus spend this workbench recorded, priced from the list."""

    def make_db(self, rows):
        import sqlite3
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / 'workbench.sqlite3'
        db = sqlite3.connect(path)
        db.execute('CREATE TABLE messages (id TEXT, provider TEXT, model TEXT, created_at TEXT)')
        db.execute('CREATE TABLE message_usage (message_id TEXT, payload TEXT)')
        for index, (provider, model, at, records) in enumerate(rows):
            db.execute('INSERT INTO messages VALUES (?,?,?,?)', (str(index), provider, model, at))
            db.execute('INSERT INTO message_usage VALUES (?,?)', (str(index), json.dumps(records)))
        db.commit()
        db.close()
        return path

    def test_period_wraps_around_the_reset_day(self):
        tz = timezone(timedelta(hours=8))
        start, nxt = quota.estimate_period(8, datetime(2026, 11, 4, 12, tzinfo=tz))
        self.assertEqual((start.month, start.day, nxt.month, nxt.day), (10, 8, 11, 8))
        start, nxt = quota.estimate_period(8, datetime(2026, 12, 9, tzinfo=tz))
        self.assertEqual((start.year, start.month, nxt.year, nxt.month), (2026, 12, 2027, 1))
        start, _ = quota.estimate_period(8, datetime(2027, 1, 3, tzinfo=tz))
        self.assertEqual((start.year, start.month), (2026, 12))

    def test_request_cost_prices_cache_and_long_prompts(self):
        price = quota.price_for('gpt-6.1-sol')
        self.assertEqual(price, (2.00, 0.10, 10.00))
        self.assertEqual(quota.price_for('gpt-5.4-mini-2026-03-01'), quota.OPENAI_PRICES['gpt-5.4-mini'])
        self.assertIsNone(quota.price_for('gpt-unknown'))
        cost = quota.request_cost({'input_tokens': 1_000_000, 'cache_read_tokens': 0,
                                   'output_tokens': 100_000}, price)
        self.assertAlmostEqual(cost, 2.0 * 2 + 1.0 * 1.5)  # >272K input: 2x in, 1.5x out
        cost = quota.request_cost({'input_tokens': 200_000, 'cache_read_tokens': 100_000,
                                   'cache_write_tokens': 50_000, 'output_tokens': 10_000}, price)
        self.assertAlmostEqual(cost, (50_000 * 2 + 100_000 * 0.1 + 50_000 * 2.5 + 10_000 * 10) / 1e6)

    def test_estimate_counts_only_this_source_and_this_period(self):
        tz = timezone(timedelta(hours=8))
        now = datetime(2026, 11, 20, tzinfo=tz)
        usage = [{'input_tokens': 100_000, 'cache_read_tokens': 0, 'output_tokens': 10_000}]
        path = self.make_db([
            ('openai', 'gpt-6.1-sol', '2026-11-10T00:00:00.000000Z', usage),
            ('openai', 'gpt-6.1-sol', '2026-11-01T00:00:00.000000Z', usage),  # previous period
            ('other', 'gpt-6.1-sol', '2026-11-10T00:00:00.000000Z', usage),   # other source
            ('openai', 'mystery-model', '2026-11-12T00:00:00.000000Z', usage),
        ])
        item = {'id': 'openai', 'quota_estimate': {'monthly_usd': 100.0, 'reset_day': 8}}
        value = quota.estimate(item, now=now, db_path=path)
        one = (100_000 * 2.0 + 10_000 * 10.0) / 1e6
        self.assertAlmostEqual(value['used']['amount'], round(one, 4))
        self.assertAlmostEqual(value['balance']['amount'], round(100 - one, 4))
        self.assertEqual(value['total'], {'amount': 100.0, 'unit': 'USD'})
        self.assertEqual(value['requests'], 2)
        self.assertEqual(value['unpriced'], ['mystery-model（1 次）'])
        self.assertTrue(value['reset_at'].startswith('2026-12-08'))
        self.assertIsNone(quota.estimate({'id': 'openai'}, now=now, db_path=path))

    def test_provider_setting_is_validated(self):
        normalize = providers._normalize_quota_estimate
        self.assertEqual(normalize({'monthly_usd': 100, 'reset_day': 8}),
                         {'monthly_usd': 100.0, 'reset_day': 8})
        self.assertIsNone(normalize({}))
        self.assertIsNone(normalize({'monthly_usd': 0, 'reset_day': 8}))
        for bad in ({'monthly_usd': -1}, {'monthly_usd': 100, 'reset_day': 31},
                    {'monthly_usd': 'x'}, {'extra': 1}, [],
                    {'monthly_usd': 100, 'reset_day': 8, 'correction_usd': 1.1}):
            with self.assertRaises(ValueError):
                normalize(bad)
        self.assertEqual(normalize({'grant_usd': 42, 'grant_date': '2026-11-01'}),
                         {'grant_usd': 42.0, 'grant_date': '2026-11-01'})
        for bad in ({'grant_usd': 42}, {'grant_usd': 42, 'grant_date': '2026-13-01'},
                    {'grant_usd': 42, 'grant_date': 'x'},
                    {'grant_usd': 42, 'monthly_usd': 10, 'reset_day': 1}):
            with self.assertRaises(ValueError):
                normalize(bad)

    def test_read_tolerates_unknown_quota_estimate_keys(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        previous_data = providers._DATA
        self.addCleanup(setattr, providers, '_DATA', previous_data)
        providers.configure(folder.name)
        (Path(folder.name) / 'providers.json').write_text(json.dumps({
            'schema_version': 1,
            'providers': [
                {'id': 'openai', 'label': 'OpenAI', 'protocol': 'responses',
                 'base_url': 'https://api.openai.com/v1',
                 'quota_estimate': {'monthly_usd': 100, 'reset_day': 8, 'future_key': 1}},
                {'id': 'other', 'label': 'Other', 'protocol': 'chat_completions',
                 'base_url': 'https://example.invalid/v1'},
            ],
        }), encoding='utf-8')
        items = providers._read()
        self.assertEqual([item['id'] for item in items], ['openai', 'other'])
        self.assertEqual(providers.get_provider('other')['id'], 'other')
        self.assertEqual(providers.get_provider('openai')['quota_estimate'],
                         {'monthly_usd': 100.0, 'reset_day': 8})

    def test_one_time_period_adjustment_applies_only_to_matching_cycle(self):
        import sqlite3
        tz = timezone(timedelta(hours=8))
        path = self.make_db([])
        root = path.parent
        previous_quota_data = quota._DATA
        previous_providers_data = providers._DATA
        self.addCleanup(setattr, quota, '_DATA', previous_quota_data)
        self.addCleanup(setattr, providers, '_DATA', previous_providers_data)
        self.addCleanup(quota._CACHE.clear)
        quota._CACHE.clear()
        quota._DATA = None
        quota.configure(root)
        quota.set_period_adjustment('openai', '2026-12-08', -1.02)

        item = {'id': 'openai', 'label': 'OpenAI 官方', 'protocol': 'responses',
                'base_url': 'https://api.openai.com/v1',
                'quota_estimate': {'monthly_usd': 100.0, 'reset_day': 8}}
        now_dec9 = datetime(2026, 12, 9, 13, tzinfo=tz)
        value = quota.estimate(item, now=now_dec9, db_path=path)
        self.assertEqual(value['balance'], {'amount': 98.98, 'unit': 'USD'})
        self.assertEqual(value['used'], {'amount': 0.0, 'unit': 'USD'})
        self.assertEqual(value['total'], {'amount': 100.0, 'unit': 'USD'})
        self.assertEqual(value['adjustment'], {'period_start': '2026-12-08', 'delta_usd': -1.02})
        self.assertIn('含本期一次性月初修正 -$1.02', value['note'])

        usage = [{'input_tokens': 100_000, 'cache_read_tokens': 0, 'output_tokens': 10_000}]
        one = (100_000 * 2.0 + 10_000 * 10.0) / 1e6
        db = sqlite3.connect(path)
        db.execute('INSERT INTO messages VALUES (?,?,?,?)',
                   ('m1', 'openai', 'gpt-6.1-sol', '2026-12-15T00:00:00.000000Z'))
        db.execute('INSERT INTO message_usage VALUES (?,?)', ('m1', json.dumps(usage)))
        db.commit()
        db.close()

        now_dec20 = datetime(2026, 12, 20, 12, tzinfo=tz)
        value_dec20 = quota.estimate(item, now=now_dec20, db_path=path)
        self.assertAlmostEqual(value_dec20['used']['amount'], round(one, 4))
        self.assertAlmostEqual(value_dec20['balance']['amount'], round(98.98 - one, 4))
        self.assertIn('含本期一次性月初修正 -$1.02', value_dec20['note'])

        # Next reset cycle ignores the December one-time adjustment.
        now_jan8 = datetime(2027, 1, 8, 12, tzinfo=tz)
        value_jan8 = quota.estimate(item, now=now_jan8, db_path=path)
        self.assertEqual(value_jan8['balance'], {'amount': 100.0, 'unit': 'USD'})
        self.assertEqual(value_jan8['used'], {'amount': 0.0, 'unit': 'USD'})
        self.assertNotIn('adjustment', value_jan8)
        self.assertEqual(value_jan8['note'], quota.ESTIMATE_NOTE)

        # cached() recomputes the live local estimate without calling upstream.
        cached_row = dict(quota._base_result(item, 'openai'), status='unsupported', kind='web_only',
                          estimate={'balance': {'amount': 100.0, 'unit': 'USD'},
                                    'used': {'amount': 0.0, 'unit': 'USD'},
                                    'total': {'amount': 100.0, 'unit': 'USD'}})
        quota._CACHE['openai'] = cached_row
        orig_estimate = quota.estimate
        with patch.object(providers, 'providers', return_value=[item]), \
             patch.object(quota, 'estimate', side_effect=lambda p: orig_estimate(p, now=now_dec20, db_path=path)):
            snap_dec20 = quota.cached()
        live_est = snap_dec20['accounts'][0]['result']['estimate']
        self.assertAlmostEqual(live_est['balance']['amount'], round(98.98 - one, 4))
        self.assertIn('含本期一次性月初修正 -$1.02', live_est['note'])

        with patch.object(providers, 'providers', return_value=[item]), \
             patch.object(quota, 'estimate', side_effect=lambda p: orig_estimate(p, now=now_jan8, db_path=path)):
            snap_jan8 = quota.cached()
        live_est_jan8 = snap_jan8['accounts'][0]['result']['estimate']
        self.assertEqual(live_est_jan8['balance'], {'amount': 100.0, 'unit': 'USD'})
        self.assertNotIn('adjustment', live_est_jan8)

        self.assertEqual(quota.set_period_adjustment('openai', '2026-12-08', 0), {})

    def test_one_time_grant_counts_spend_from_its_start_date(self):
        tz = timezone(timedelta(hours=8))
        now = datetime(2026, 11, 20, tzinfo=tz)
        usage = [{'input_tokens': 100_000, 'cache_read_tokens': 0, 'output_tokens': 10_000}]
        path = self.make_db([
            ('bailian', 'gpt-6.1-sol', '2026-11-10T00:00:00.000000Z', usage),
            ('bailian', 'gpt-6.1-sol', '2026-10-01T00:00:00.000000Z', usage),  # before the grant
            ('other', 'gpt-6.1-sol', '2026-11-10T00:00:00.000000Z', usage),    # other source
        ])
        item = {'id': 'bailian', 'quota_estimate': {'grant_usd': 42.0, 'grant_date': '2026-11-01'}}
        value = quota.estimate(item, now=now, db_path=path)
        one = (100_000 * 2.0 + 10_000 * 10.0) / 1e6
        self.assertEqual(value['period'], 'grant')
        self.assertNotIn('reset_at', value)
        self.assertAlmostEqual(value['used']['amount'], round(one, 4))
        self.assertAlmostEqual(value['balance']['amount'], round(42.0 - one, 4))
        self.assertEqual(value['total'], {'amount': 42.0, 'unit': 'USD'})
        self.assertEqual(value['requests'], 1)


class QuotaCliTests(unittest.TestCase):
    KIMI = {'limits': [{'window': {'duration': 300, 'timeUnit': 'TIME_UNIT_MINUTE'},
                        'detail': {'limit': '100', 'remaining': '100', 'resetTime': '2026-11-03T09:43:44Z'}}],
            'usages': {'limit_5h': {'used_ratio': 0, 'reset_time': '2026-11-03T09:43:44Z'},
                       'limit_month_total': {'used_ratio': 0.4562, 'reset_time': '2026-11-20T00:00:00Z'}}}
    AGY = {'status': 'SUCCESS', 'command': {'name': 'usage', 'data': {'groups': [
        {'name': 'Gemini Models', 'buckets': [
            {'window': 'weekly', 'remaining_fraction': 0.98, 'reset_time': '2026-11-06T14:49:44Z'},
            {'window': '5h', 'remaining_fraction': 0.5, 'reset_time': '2026-11-03T09:57:54Z'}]},
        {'name': 'Gemini 4 Argon', 'buckets': [
            {'window': 'weekly', 'remaining_fraction': 0, 'reset_time': '2026-11-06T13:40:49Z'}]}]}}}

    def test_parse_kimi_usages(self):
        windows = quota.parse_kimi_usages(self.KIMI)
        self.assertEqual([w['name'] for w in windows], ['5 小时', '本月总量'])
        self.assertAlmostEqual(windows[1]['remaining'], 0.5438)

    def test_parse_kimi_legacy_limits(self):
        windows = quota.parse_kimi_usages({'usage': {'limit': 200, 'used': 50},
                                           'limits': self.KIMI['limits']})
        self.assertEqual([w['name'] for w in windows], ['每周', '5 小时'])
        self.assertAlmostEqual(windows[0]['remaining'], 0.75)

    def test_parse_agy_usage(self):
        windows = quota.parse_agy_usage(self.AGY)
        self.assertEqual(len(windows), 3)
        self.assertEqual(windows[0]['group'], 'Gemini Models')
        self.assertEqual(windows[1]['name'], '5 小时')
        self.assertEqual(windows[2]['remaining'], 0)
        self.assertEqual(quota.parse_agy_usage({'response': 'x'}), [])

    def test_kimi_code_uses_cli_login_token(self):
        import kimi_auth
        token = 'kimi-synthetic-token-000000'
        captured = {}

        def fake_request(url, headers, timeout):
            captured.update(url=url, auth=headers.get('Authorization'))
            return 200, self.KIMI, json.dumps(self.KIMI)
        with patch.object(kimi_auth, 'get_token', return_value=token), \
                patch.object(quota, '_request_json', side_effect=fake_request):
            result = quota.check(source('https://api.kimi.com/coding/v1', 'kimi_code', auth='kimi_cli'))
        self.assertEqual(result['status'], 'ok', result)
        self.assertEqual(result['kind'], 'windows')
        self.assertEqual(captured['url'], quota.KIMI_USAGE_URL)
        self.assertEqual(captured['auth'], 'Bearer ' + token)
        self.assertNotIn(token, json.dumps(result, ensure_ascii=False))

    def test_kimi_code_logged_out(self):
        import kimi_auth
        with patch.object(kimi_auth, 'get_token', side_effect=RuntimeError('x')):
            result = quota.check(source('https://api.kimi.com/coding/v1', 'kimi_code', auth='kimi_cli'))
        self.assertEqual(result['status'], 'error')
        self.assertIn('/login', result['error'])

    def test_agy_runs_usage_slash_command(self):
        import cli_agy
        import subprocess
        calls = []

        def fake_run(command, **kwargs):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0, json.dumps(self.AGY).encode(), b'')
        with patch.object(cli_agy, 'find_agy', return_value=['agy']), \
                patch.object(subprocess, 'run', side_effect=fake_run):
            result = quota.check(source('', 'agy_cli', 'cli_agy', 'none'))
        self.assertEqual(result['status'], 'ok', result)
        self.assertEqual(len(result['windows']), 3)
        self.assertEqual(calls[0][:3], ['agy', '-p', '/usage'])
        self.assertIn('plan', calls[0])

    def test_agy_missing(self):
        import cli_agy
        with patch.object(cli_agy, 'find_agy', return_value=None):
            result = quota.check(source('', 'agy_cli', 'cli_agy', 'none'))
        self.assertEqual(result['status'], 'error')
        self.assertIn('agy', result['error'])


class QuotaGroupingTests(unittest.TestCase):
    def setUp(self):
        quota._CACHE.clear()
        self.addCleanup(quota._CACHE.clear)

    def test_sources_on_one_wallet_merge_into_one_card(self):
        records = [source('https://relay.example', 'a'), source('https://relay.example', 'b'),
                   source('https://relay.example', 'c'), source('https://api.deepseek.com/v1', 'd')]
        wallet = {'status': 'ok', 'kind': 'balance', 'account_key': 'relay|credential|verified-same-key',
                  'identity_version': quota.IDENTITY_VERSION}
        quota._CACHE.update({
            'a': dict(wallet, id='a'), 'b': dict(wallet, id='b'),
            'c': {'id': 'c', 'status': 'ok', 'kind': 'token_only', 'account_key': None},
            'd': {'id': 'd', 'status': 'ok', 'kind': 'balance', 'account_key': 'deepseek|y'},
            'gone': {'id': 'gone', 'status': 'ok'}})
        with patch.object(quota.providers, 'providers', return_value=records):
            snapshot = quota.cached()
        self.assertEqual([acc['ids'] for acc in snapshot['accounts']], [['a', 'b'], ['c'], ['d']])
        self.assertNotIn('account_key', json.dumps(snapshot))
        self.assertNotIn('gone', quota._CACHE)

    def test_matching_old_balances_do_not_establish_account_identity(self):
        records = [source('https://relay.example', 'a'), source('https://relay.example', 'b')]
        old = {'status': 'ok', 'kind': 'balance', 'account_key': 'relay|https://relay.example|100.00|0.00'}
        quota._CACHE.update({'a': dict(old, id='a'), 'b': dict(old, id='b')})
        with patch.object(providers, 'providers', return_value=records):
            self.assertEqual([a['ids'] for a in quota.cached()['accounts']], [['a'], ['b']])

    def test_aliases_and_native_kimi_share_only_their_declared_owner(self):
        owner = source('https://api.kimi.com/coding/v1', 'kimi_code', auth='kimi_cli')
        alias = dict(source('https://api.kimi.com/coding/v1', 'ref', 'cli_dsh'), api_source_id='kimi_code')
        native = dict(source('', 'kimi_cli', 'cli_kimi'), builtin=True)
        records = [owner, alias, native]
        result = dict(quota._base_result(owner, 'kimi_code'), status='ok', kind='windows', account_key='kimi_code')
        with patch.object(providers, 'providers', return_value=records), patch.object(quota, 'check', return_value=result) as check:
            snapshot = quota.refresh(['ref', 'kimi_cli'])
            check.assert_called_once_with(owner, None, quota.DEFAULT_TIMEOUT)
            self.assertEqual(len(snapshot['accounts']), 1)
            self.assertEqual(snapshot['accounts'][0]['ids'], ['kimi_code', 'ref', 'kimi_cli'])
            self.assertEqual(snapshot['accounts'][0]['probe_ids'], ['kimi_code'])
            self.assertTrue(snapshot['accounts'][0]['members'][1]['alias'])

    def test_newest_account_result_is_visible_even_when_it_failed(self):
        records = [source('https://relay.example', 'a'), source('https://relay.example', 'b')]
        shared = {'identity_version': quota.IDENTITY_VERSION, 'account_key': 'relay|credential|same'}
        quota._CACHE.update({'a': dict(shared, id='a', status='ok', checked_at='2026-11-01T10:00:00+00:00'),
                             'b': dict(shared, id='b', status='error', error='latest failed', checked_at='2026-11-01T11:00:00+00:00')})
        with patch.object(providers, 'providers', return_value=records):
            result = quota.cached()['accounts'][0]['result']
        self.assertEqual(result['status'], 'error')
        self.assertTrue(result['stale'])
        self.assertNotIn('account_key', result)
        self.assertNotIn('identity_version', result)

    def test_changed_source_binding_does_not_show_another_account_cache(self):
        item = source('https://relay.example', 'a')
        quota._CACHE['a'] = dict(quota._base_result(item, 'relay'), status='ok')
        changed = dict(item, base_url='https://different.example')
        with patch.object(providers, 'providers', return_value=[changed]):
            self.assertIsNone(quota.cached()['accounts'][0]['result'])

    def test_credential_identity_ignores_balance_and_distinguishes_keys(self):
        item = source('https://relay.example', 'a')
        self.assertEqual(quota._credential_account(item, 'relay', KEY),
                         quota._credential_account(dict(item, id='b'), 'relay', KEY))
        self.assertNotEqual(quota._credential_account(item, 'relay', KEY),
                            quota._credential_account(item, 'relay', KEY + 'different'))
        self.assertNotIn(KEY, quota._credential_account(item, 'relay', KEY))

    def test_cli_api_uses_api_wallet_and_native_subscriptions_use_their_own_adapter(self):
        self.assertEqual(quota.adapter_for(source('https://4router.net', 'cc', 'cli_claude')), 'relay')
        self.assertEqual(quota.adapter_for(dict(source('', 'codex_cli', 'cli_codex'), builtin=True)), 'codex')
        self.assertEqual(quota.adapter_for(dict(source('', 'kimi_cli', 'cli_kimi'), builtin=True)), 'kimi_code')


    def test_local_sources_get_no_card(self):
        records = [source('http://127.0.0.1:18081/v1', 'local_llm'),
                   source('https://api.deepseek.com/v1', 'd')]
        with patch.object(quota.providers, 'providers', return_value=records), \
                patch.object(quota, 'check', side_effect=AssertionError('must not probe')):
            self.assertEqual([acc['ids'] for acc in quota.cached()['accounts']], [['d']])
            self.assertEqual(quota.refresh(['local_llm'])['accounts'][0]['ids'], ['d'])


class CodexQuotaTests(unittest.TestCase):
    def test_quota_only_card_requires_verified_local_login_and_keeps_api_references(self):
        api = source('https://relay.example', 'owner')
        reference = dict(source('https://relay.example', 'codex_ref', 'cli_codex'), api_source_id='owner')
        records = [api, reference]
        with patch.object(providers, 'providers', return_value=records), \
             patch.object(quota, '_local_codex_discovery', return_value={'command':['codex'], 'logged_in':False}):
            self.assertEqual([p['id'] for p in quota._quota_records()], ['owner', 'codex_ref'])
        with patch.object(providers, 'providers', return_value=records), \
             patch.object(quota, '_local_codex_discovery', return_value={'command':['codex'], 'logged_in':True}):
            listed = quota.sources()
            self.assertEqual([p['id'] for p in listed], ['owner', 'codex_ref', 'codex_local_quota'])
            self.assertEqual(listed[1]['owner_id'], 'owner')
            self.assertEqual(listed[2]['adapter'], 'codex')
            with patch.object(quota, 'check', side_effect=lambda item, *args: quota._base_result(item, 'codex')) as check:
                quota.refresh(['codex_local_quota'])
                self.assertEqual(check.call_count, 1)
                self.assertEqual(check.call_args.args[0]['id'], 'codex_local_quota')
        self.assertEqual([p['id'] for p in records], ['owner', 'codex_ref'])

    def test_native_codex_registry_card_does_not_add_another_quota_card(self):
        native = dict(source('', 'codex_cli', 'cli_codex'), builtin=True)
        with patch.object(providers, 'providers', return_value=[native]), \
             patch.object(quota, '_local_codex_discovery', side_effect=AssertionError('unnecessary discovery')):
            self.assertEqual([p['id'] for p in quota._quota_records()], ['codex_cli'])

    def test_local_discovery_caches_only_read_only_login_verification(self):
        previous = dict(quota._CODEX_DISCOVERY)
        try:
            quota._CODEX_DISCOVERY.update(at=0, signature=None, command=None, logged_in=False)
            with patch.object(quota, '_discover_codex_command', return_value=['installed-codex']) as find, \
                 patch.object(quota, '_verify_local_codex_login', return_value=True) as verify:
                self.assertTrue(_real_local_codex_discovery()['logged_in'])
                self.assertEqual(_real_local_codex_discovery()['command'], ['installed-codex'])
                find.assert_called_once()
                verify.assert_called_once_with(['installed-codex'])
        finally:
            quota._CODEX_DISCOVERY.update(previous)

    def test_local_login_status_accepts_chatgpt_and_never_starts_login(self):
        import subprocess
        with patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, b'', b'Logged in using ChatGPT')) as run:
            self.assertTrue(quota._verify_local_codex_login(['codex']))
            self.assertEqual(run.call_args.args[0], ['codex', 'login', 'status'])
        with patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, b'', b'Logged in using an API key')):
            self.assertFalse(quota._verify_local_codex_login(['codex']))

    def test_agy_login_error_and_legacy_cache_never_return_oauth_urls(self):
        import subprocess
        import cli_agy
        stderr = b'Authentication required. Please visit https://accounts.google.com/o/oauth2/auth?client_id=private&state=sensitive to log in'
        with patch.object(cli_agy, 'find_agy', return_value=['agy']), \
             patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, b'', stderr)):
            result = quota.check(source('', 'agy_cli', 'cli_agy'))
        self.assertEqual(result['status'], 'unauthorized')
        self.assertNotIn('https:', result['error'])
        legacy = quota._public_result({'adapter':'agy','status':'error','error':stderr.decode()})
        self.assertEqual(legacy['status'], 'unauthorized')
        self.assertNotIn('private', str(legacy))
        self.assertNotIn('sensitive', str(legacy))

    def test_multibucket_payload_and_missing_percent_are_not_zero(self):
        row = {'limitId': 'codex', 'primary': {'usedPercent': 40, 'windowDurationMins': 10080, 'resetsAt': 1795170545},
               'secondary': {'usedPercent': None, 'windowDurationMins': 300}}
        doc = {'rateLimits': row, 'rateLimitsByLimitId': {'codex': row}}
        windows = quota.parse_codex_limits(doc)
        self.assertEqual(len(windows), 1)
        self.assertEqual(windows[0]['name'], '每周')
        self.assertEqual(windows[0]['remaining'], .6)
        self.assertTrue(windows[0]['reset_at'])
        self.assertEqual(quota.parse_codex_limits({'rateLimits': {'primary': {'usedPercent': False}}}), [])

    def test_reads_limits_without_starting_a_thread_or_turn(self):
        import cli_codex
        import cli_adapter_common as common
        from unittest.mock import MagicMock
        rpc, process = MagicMock(), MagicMock()
        rpc.call.side_effect = [{}, {'rateLimits': {'primary': {'usedPercent': 25, 'windowDurationMins': 300}}}]
        with patch.object(cli_codex, 'find_codex', return_value=['codex']), \
             patch.object(common, 'JsonProcess', return_value=process), patch.object(cli_codex, 'RPC', return_value=rpc):
            result = quota.check(dict(source('', 'codex_cli', 'cli_codex'), builtin=True))
        self.assertEqual(result['status'], 'ok')
        self.assertEqual([c.args[0] for c in rpc.call.call_args_list], ['initialize', 'account/rateLimits/read'])
        process.close.assert_called_once()
        self.assertEqual(result['windows'][0]['remaining'], .75)

    def test_query_failure_closes_owned_process_and_returns_safe_error(self):
        import cli_codex
        import cli_adapter_common as common
        from unittest.mock import MagicMock
        process, rpc = MagicMock(), MagicMock()
        rpc.call.side_effect = RuntimeError('must-not-show-secret')
        with patch.object(cli_codex, 'find_codex', return_value=['codex']), \
             patch.object(common, 'JsonProcess', return_value=process), patch.object(cli_codex, 'RPC', return_value=rpc):
            result = quota.check(dict(source('', 'codex_cli', 'cli_codex'), builtin=True))
        self.assertEqual(result['status'], 'error')
        self.assertNotIn('must-not-show-secret', str(result))
        process.close.assert_called_once()



class QuotaCacheTests(unittest.TestCase):
    """Probe results survive a backend restart through the on-disk snapshot."""

    def setUp(self):
        self.stub = Stub()
        self.addCleanup(self.stub.close)
        self.temporary = tempfile.TemporaryDirectory(prefix='quota-cache-', dir=HERE)
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.item = source(self.stub.base + '/v1', 'openai_official')
        quota._CACHE.clear()
        quota._CACHE_AT = 0.0
        self.addCleanup(quota._CACHE.clear)
        self.addCleanup(setattr, quota, '_DATA', None)
        self.patches = [patch.object(providers, 'providers', return_value=[self.item]),
                        patch.object(providers, 'get_key', return_value=KEY),
                        patch.object(quota, 'adapter_for', side_effect=lambda item: 'openai')]
        for patcher in self.patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def wallet(self, available=87.5, used=12.5):
        self.stub.route('/v1/dashboard/billing/credit_grants', {
            'total_granted': available + used, 'total_used': used, 'total_available': available})

    def restart(self):
        """Drop the in-memory cache the way a new backend process would."""
        quota._CACHE.clear()
        quota._CACHE_AT = 0.0
        quota._DATA = None

    def test_refresh_writes_a_snapshot_without_key_material(self):
        self.wallet()
        quota.configure(self.root)
        snapshot = quota.refresh(['openai_official'])
        self.assertEqual(snapshot['accounts'][0]['result']['status'], 'ok')
        path = self.root / 'quota-cache.json'
        self.assertTrue(path.is_file())
        document = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(document['version'], quota.CACHE_VERSION)
        self.assertIn('openai_official', document['results'])
        self.assertNotIn(KEY, path.read_text(encoding='utf-8'))

    def test_restart_shows_the_saved_figures_without_probing(self):
        self.wallet()
        quota.configure(self.root)
        quota.refresh(['openai_official'])
        requests = len(self.stub.requests)
        self.restart()
        quota.configure(self.root)
        snapshot = quota.cached()
        result = snapshot['accounts'][0]['result']
        self.assertIsNotNone(result, 'a restarted backend must reuse the snapshot')
        self.assertEqual(result['balance'], {'amount': 87.5, 'unit': 'USD'})
        self.assertIsNotNone(snapshot['updated_at'])
        self.assertEqual(len(self.stub.requests), requests, 'no upstream request on reopen')

    def test_unreadable_or_foreign_snapshot_is_ignored(self):
        path = self.root / 'quota-cache.json'
        path.write_text('{not json', encoding='utf-8')
        quota.configure(self.root)
        self.assertIsNone(quota.cached()['accounts'][0]['result'])
        path.write_text(json.dumps({'version': 0, 'results': {
            'openai_official': {'id': 'openai_official', 'status': 'ok'}}}), encoding='utf-8')
        self.restart()
        quota.configure(self.root)
        self.assertIsNone(quota.cached()['accounts'][0]['result'])

    def test_switching_data_directory_cannot_reuse_the_other_accounts_cache(self):
        quota.configure(self.root)
        quota._CACHE['openai_official'] = dict(quota._base_result(self.item, 'openai'), status='ok')
        quota.configure(self.root / 'another-profile')
        self.assertEqual(quota._CACHE, {})
        self.assertIsNone(quota.cached()['accounts'][0]['result'])

    def test_replaced_credential_file_invalidates_cached_account(self):
        quota.configure(self.root)
        credential = self.root / 'credentials/openai_official.dpapi'
        credential.parent.mkdir()
        credential.write_bytes(b'synthetic encrypted bytes')
        quota._CACHE['openai_official'] = dict(quota._base_result(self.item, 'openai'), status='ok')
        self.assertIsNotNone(quota.cached()['accounts'][0]['result'])
        credential.write_bytes(b'changed synthetic encrypted bytes')
        self.assertIsNone(quota.cached()['accounts'][0]['result'])

    def test_snapshot_of_a_deleted_source_is_dropped(self):
        document = {'version': quota.CACHE_VERSION, 'updated_at': '2026-11-04T20:00:00+08:00',
                    'results': {'gone': {'id': 'gone', 'status': 'ok', 'kind': 'balance'}}}
        (self.root / 'quota-cache.json').write_text(json.dumps(document), encoding='utf-8')
        quota.configure(self.root)
        snapshot = quota.cached()
        self.assertEqual([account['ids'] for account in snapshot['accounts']], [['openai_official']])
        self.assertIsNone(snapshot['accounts'][0]['result'])


class QuotaConcurrencyTests(unittest.TestCase):
    """A slow source must not hold back other sources, nor be probed twice at once."""

    def setUp(self):
        self.fast, self.slow = Stub(), Stub()
        for stub in (self.fast, self.slow):
            self.addCleanup(stub.close)
        self.fast.route('/user/balance', {'is_available': True, 'balance_infos': [{'currency': 'CNY', 'total_balance': '1.00'}]})
        self.slow.route('/user/balance', {'is_available': True, 'balance_infos': [{'currency': 'CNY', 'total_balance': '2.00'}]},
                        delay=1.5)
        self.temporary = tempfile.TemporaryDirectory(prefix='quota-parallel-', dir=HERE)
        self.addCleanup(self.temporary.cleanup)
        quota._CACHE.clear()
        quota._CACHE_AT = 0.0
        self.addCleanup(quota._CACHE.clear)
        self.addCleanup(setattr, quota, '_DATA', None)
        items = [source(self.fast.base + '/v1', 'fast'), source(self.slow.base + '/v1', 'slow')]
        for patcher in (patch.object(providers, 'providers', return_value=items),
                        patch.object(providers, 'get_key', return_value=KEY),
                        patch.object(quota, 'adapter_for', side_effect=lambda item: 'deepseek')):
            patcher.start()
            self.addCleanup(patcher.stop)
        quota.configure(Path(self.temporary.name))

    def status(self, snapshot, identity):
        account = next(a for a in snapshot['accounts'] if identity in a['ids'])
        return (account['result'] or {}).get('status')

    def test_other_sources_refresh_while_a_slow_one_is_in_flight(self):
        before = quota.cached()['revision']
        slow = threading.Thread(target=quota.refresh, args=(['slow'],))
        slow.start()
        self.addCleanup(slow.join, 10)
        for _ in range(100):
            if quota.cached()['refreshing'] == ['slow']:
                break
            threading.Event().wait(0.02)
        self.assertEqual(quota.cached()['refreshing'], ['slow'])
        started = datetime.now()
        snapshot = quota.refresh(['fast'])
        self.assertLess((datetime.now() - started).total_seconds(), 1.2, 'fast source waited for the slow one')
        self.assertEqual(self.status(snapshot, 'fast'), 'ok')
        self.assertIsNone(self.status(snapshot, 'slow'))
        self.assertFalse(snapshot['busy'])
        # Asking for the in-flight source again reports it busy instead of probing twice.
        again = quota.refresh(['slow'])
        self.assertTrue(again['busy'])
        slow.join(10)
        self.assertEqual(len(self.slow.seen('/user/balance')), 1)
        final = quota.cached()
        self.assertEqual((self.status(final, 'fast'), self.status(final, 'slow')), ('ok', 'ok'))
        self.assertEqual(final['refreshing'], [])
        self.assertGreater(final['revision'], before)
        saved = json.loads((Path(self.temporary.name) / 'quota-cache.json').read_text(encoding='utf-8'))
        self.assertEqual(set(saved['results']), {'fast', 'slow'}, 'overlapping saves keep both results')

    def test_refresh_all_publishes_each_source_as_it_answers(self):
        runner = threading.Thread(target=quota.refresh)
        runner.start()
        self.addCleanup(runner.join, 10)
        seen_partial = False
        for _ in range(150):
            snapshot = quota.cached()
            if self.status(snapshot, 'fast') == 'ok' and self.status(snapshot, 'slow') is None:
                seen_partial = True
                break
            threading.Event().wait(0.02)
        self.assertTrue(seen_partial, 'the fast result must be visible before the slow one finishes')
        runner.join(10)
        self.assertEqual(self.status(quota.cached(), 'slow'), 'ok')


class QuotaHttpTests(unittest.TestCase):
    """The page talks to GET/POST /api/quota through the real handler."""

    def setUp(self):
        self.stub = Stub()
        self.addCleanup(self.stub.close)
        self.temporary = tempfile.TemporaryDirectory(prefix='quota-synthetic-', dir=HERE)
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        quota._CACHE.clear()
        quota._CACHE_AT = 0.0
        self.app = server.Workbench(self.root / 'data', worker=Path(__file__))
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.daemon_threads = True
        self.httpd.app = self.app
        self.app.httpd = self.httpd
        self.addCleanup(self._close_server)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.item = source(self.stub.base + '/v1', 'deepseek')
        # The stub speaks plain HTTP on loopback, which the product treats as a
        # local source; the adapter override lets the real HTTP path be tested.
        self.patches = [patch.object(providers, 'providers', return_value=[self.item]),
                        patch.object(providers, 'get_key', return_value=KEY),
                        patch.object(quota, 'adapter_for', side_effect=lambda item: 'deepseek')]
        for patcher in self.patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def _close_server(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)
        quota._CACHE.clear()

    def request(self, method, path, body=None):
        fields = {'Content-Type': 'application/json', 'X-Workbench-Token': self.app.token}
        raw = json.dumps(body).encode() if body is not None else None
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=20)
        try:
            connection.request(method, path, raw, fields)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_quota_endpoints_require_the_workbench_token(self):
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=5)
        try:
            connection.request('GET', '/api/quota', None, {'Content-Type': 'application/json'})
            self.assertEqual(connection.getresponse().status, 401)
        finally:
            connection.close()

    def test_cached_view_then_explicit_refresh(self):
        code, data = self.request('GET', '/api/quota')
        self.assertEqual(code, 200)
        self.assertEqual([acc['ids'] for acc in data['accounts']], [['deepseek']])
        self.assertIsNone(data['accounts'][0]['result'])
        self.assertIsNone(data['updated_at'])
        self.assertEqual(len(self.stub.requests), 0)

        self.stub.route('/user/balance', {'is_available': True, 'balance_infos': [
            {'currency': 'CNY', 'total_balance': '7.50'}]})
        code, data = self.request('POST', '/api/quota', {'action': 'refresh'})
        self.assertEqual(code, 200)
        result = data['accounts'][0]['result']
        self.assertEqual(result['status'], 'ok')
        self.assertAlmostEqual(result['balance']['amount'], 7.5)
        self.assertIsNotNone(data['updated_at'])
        self.assertNotIn(KEY, json.dumps(data, ensure_ascii=False))

        code, data = self.request('GET', '/api/quota')
        self.assertEqual(data['accounts'][0]['result']['status'], 'ok')

    def test_targeted_refresh_and_invalid_input(self):
        code, data = self.request('POST', '/api/quota', {'action': 'refresh', 'ids': ['unknown']})
        self.assertEqual(code, 200)
        self.assertEqual(len(self.stub.requests), 0)
        self.assertIsNone(data['updated_at'])
        code, _ = self.request('POST', '/api/quota', {'action': 'wipe'})
        self.assertEqual(code, 400)
        code, _ = self.request('POST', '/api/quota', {'action': 'refresh', 'ids': [1]})
        self.assertEqual(code, 400)

    def test_laozhang_setting_round_trip_without_network(self):
        with patch.object(local_settings, 'tool_services_dir', return_value=self.root / 'service'), \
                patch.object(quota, '_request_json') as get:
            path = laozhang_usage._credential(self.root)
            path.parent.mkdir(parents=True)
            path.write_bytes(b'synthetic')
            self.assertEqual(self.request('GET', '/api/bootstrap')[1]['laozhang_threshold_images'], 50)
            body = {'action': 'laozhang_threshold', 'threshold_images': 21}
            self.assertEqual(self.request('POST', '/api/quota', body), (200, {'threshold_images': 21}))
            self.assertEqual(self.request('GET', '/api/bootstrap')[1]['laozhang_threshold_images'], 21)
            for bad in (False, -1, 0, 1000001, '10', 4.5, None):
                body['threshold_images'] = bad
                self.assertEqual(self.request('POST', '/api/quota', body)[0], 400)
            self.assertEqual(laozhang_usage.threshold(self.root), 21)
            get.assert_not_called()

    def test_collapsed_cards_are_a_saved_page_preference(self):
        code, data = self.request('GET', '/api/quota')
        self.assertEqual(data['collapsed'], [])
        code, data = self.request('POST', '/api/quota', {'action': 'collapse', 'key': 'host|mdkj.lol', 'collapsed': True})
        self.assertEqual((code, data['collapsed']), (200, ['host|mdkj.lol']))
        code, data = self.request('POST', '/api/quota', {'action': 'collapse', 'key': 'account|agy_cli', 'collapsed': True})
        self.assertEqual(data['collapsed'], ['host|mdkj.lol', 'account|agy_cli'])
        self.assertEqual(self.request('GET', '/api/quota')[1]['collapsed'], ['host|mdkj.lol', 'account|agy_cli'])
        code, data = self.request('POST', '/api/quota', {'action': 'collapse', 'key': 'host|mdkj.lol', 'collapsed': False})
        self.assertEqual(data['collapsed'], ['account|agy_cli'])
        for bad in ({'key': 'other|x', 'collapsed': True}, {'key': 'host|x', 'collapsed': 'yes'},
                    {'key': 'host|' + 'x' * 400, 'collapsed': True}, {'collapsed': True}):
            self.assertEqual(self.request('POST', '/api/quota', {'action': 'collapse', **bad})[0], 400, bad)
        self.assertEqual(len(self.stub.requests), 0, 'folding a card never probes upstream')


if __name__ == '__main__':
    unittest.main()
