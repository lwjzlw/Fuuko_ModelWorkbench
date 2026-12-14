"""Source/model health marks (2026-12-06): classification, persistence, status and run folding.

Written by Qoder from work/20261206-loop-fix/qoder-spec.md; reviewed and adjusted in the host session.
"""
import json
import sys
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import source_health as sh  # noqa: E402

NOW = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)


def iso(hours=0.0, days=0.0):
    return (NOW - timedelta(hours=hours, days=days)).isoformat(timespec='seconds')


class ClassifyTest(unittest.TestCase):
    def test_table(self):
        cases = [
            ({'code': 'connection_closed',
              'text': '连接在传输中被断开（TLS 层收到意外 EOF，通常是代理或网络链路中断，不是证书问题）'}, 'network'),
            ({'code': 'http_error:503', 'http_status': 503, 'reason': 'unsupported_model'}, 'model_unavailable'),
            ({'http_status': 403, 'text': '密钥被拒绝（HTTP 403）：No permission to access this group'}, 'auth'),
            ({'text': 'ClaudeProbe 退出码 1'}, None),
            ({'http_status': 400, 'reason': 'context_length'}, None),
            ({'code': 'tool_call'}, None),
            ({'http_status': 429, 'text': 'insufficient_quota'}, 'billing'),
            ({'http_status': 429, 'text': 'HTTP 429：来源限速、额度或余额不足；未自动重试。 原因类别：rate_limit。 API阶段：HTTP错误响应；请求 207 字节，已收到 176 字节。'}, 'rate_limit'),
            ({'text': 'HTTP 429：来源限速、额度或余额不足；未自动重试。 原因类别：rate_limit。'}, 'rate_limit'),
            ({'http_status': 429, 'text': 'HTTP 429：来源限速、额度或余额不足；insufficient_quota'}, 'billing'),
            ({'http_status': 429}, 'rate_limit'),
            ({'http_status': 404}, 'model_unavailable'),
            ({'code': 'timeout'}, 'timeout'),
            ({'code': 'empty_response'}, 'bad_response'),
            ({'http_status': 400}, None),
            ({'http_status': 401}, 'auth'),
            ({'http_status': 402}, 'billing'),
            ({'http_status': 500}, 'upstream_error'),
            ({'http_status': 599}, 'upstream_error'),
            ({'http_status': 503}, 'upstream_error'),
            ({'reason': 'unsupported_model'}, 'model_unavailable'),
            ({'text': 'This model does not exist'}, 'model_unavailable'),
            ({'text': '无可用渠道'}, 'model_unavailable'),
            ({'text': 'Insufficient Balance'}, 'billing'),
            ({'text': '余额不足，请充值'}, 'billing'),
            ({'text': 'exceeded your current quota'}, 'billing'),
            ({'text': 'context length exceeded'}, None),
            ({'text': 'maximum context tokens reached'}, None),
            ({'text': 'prompt too long'}, None),
            ({'text': '上下文超限'}, None),
            ({'code': 'readback_loop'}, None),
            ({'code': 'cancelled'}, None),
            ({'code': 'task_timeout'}, None),
            ({'code': 'local_failure'}, None),
            ({'code': 'tls'}, 'network'),
            ({'code': 'dns'}, 'network'),
            ({'code': 'connection_refused'}, 'network'),
            ({'code': 'redirect_refused'}, 'network'),
            ({'code': 'sse_incomplete'}, 'bad_response'),
            ({'code': 'api_error'}, 'bad_response'),
            ({'code': 'response_format'}, 'bad_response'),
            ({'code': 'http_error'}, 'upstream_error'),
            ({'code': 'http_error:503'}, 'upstream_error'),
            ({'text': 'API Error: 429 Too Many Requests'}, 'rate_limit'),
            ({'text': 'rate limit reached'}, 'rate_limit'),
            ({'text': '请求过于频繁'}, 'rate_limit'),
            ({'text': 'Unauthorized'}, 'auth'),
            ({'text': 'invalid api key'}, 'auth'),
            ({'text': '认证失败'}, 'auth'),
            ({'text': 'HTTP 502 Bad Gateway'}, 'upstream_error'),
            ({'text': 'overloaded'}, 'upstream_error'),
            ({'text': '上游错误'}, 'upstream_error'),
            ({'text': 'SSL handshake failed'}, 'network'),
            ({'text': 'Connection reset by peer'}, 'network'),
            ({'text': 'getaddrinfo failed'}, 'network'),
            ({'text': '网络错误'}, 'network'),
            ({'text': 'Read timed out'}, 'timeout'),
            ({'text': '请求超时'}, 'timeout'),
            ({'text': '模型没有返回'}, 'timeout'),
            ({'text': 'some random failure'}, None),
            ({}, None),
        ]
        for kwargs, expected in cases:
            with self.subTest(**kwargs):
                self.assertEqual(sh.classify(**kwargs), expected)

    def test_ordering_priorities(self):
        self.assertIsNone(sh.classify(http_status=503, text='prompt too long'))
        self.assertEqual(sh.classify(http_status=401, text='insufficient balance'), 'billing')
        self.assertEqual(sh.classify(http_status=403, text='quota exceeded'), 'billing')
        self.assertEqual(sh.classify(http_status=503, text='model not found'), 'model_unavailable')
        self.assertEqual(sh.classify(http_status=503, reason='unsupported_model'), 'model_unavailable')
        self.assertIsNone(sh.classify(code='tool_call', http_status=503))
        self.assertEqual(sh.classify(code='timeout', http_status=400), 'timeout')
        self.assertIsNone(sh.classify(code='http_error', http_status=400))


class RecordLoadTest(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name

    def test_roundtrip_and_preserve(self):
        first = sh.record(self.dir, 'p', 'm', ok=True, origin='probe', at=iso(hours=2))
        self.assertEqual(first['last_ok_at'], iso(hours=2))
        self.assertEqual(first['last_ok_origin'], 'probe')
        self.assertEqual(first['error_streak'], 0)
        second = sh.record(self.dir, 'p', 'm', ok=False, origin='actual_use', kind='network',
                           http_status=503, error='连接在传输中被断开', at=iso(hours=1))
        self.assertEqual(second['last_ok_at'], iso(hours=2))
        self.assertEqual(second['last_ok_origin'], 'probe')
        self.assertEqual(second['last_error_kind'], 'network')
        self.assertEqual(second['last_error_http_status'], 503)
        self.assertEqual(second['error_streak'], 1)
        self.assertEqual(second['updated_at'], iso(hours=1))
        loaded = sh.load(self.dir)
        self.assertEqual(loaded['p']['m'], second)
        loaded['p']['m']['error_streak'] = 99
        self.assertEqual(sh.load(self.dir)['p']['m']['error_streak'], 1)
        returned = sh.record(self.dir, 'p', 'm', ok=True, origin='actual_use', at=iso())
        returned['last_ok_at'] = 'tampered'
        self.assertEqual(sh.load(self.dir)['p']['m']['last_ok_at'], iso())

    def test_secret_masking(self):
        entry = sh.record(self.dir, 'p', 'm', ok=False, origin='probe', kind='auth',
                          error='密钥 sk-SYNTHETIC-FIXTURE-123456 被拒绝；Authorization: Bearer abc.def', at=NOW)
        self.assertNotIn('sk-SYNTHETIC-FIXTURE-123456', entry['last_error'])
        self.assertNotIn('abc.def', entry['last_error'])
        # Same format as model_probe.clean_error: the whole key-shaped token becomes ***.
        self.assertEqual(entry['last_error'], '密钥 *** 被拒绝；Authorization: Bearer ***')
        entry = sh.record(self.dir, 'p', 'm2', ok=False, origin='probe', kind='auth',
                          error='key-abcdefgh1234 token-abcdefgh1234', at=NOW)
        self.assertEqual(entry['last_error'], '*** ***')

    def test_whitespace_and_truncation(self):
        entry = sh.record(self.dir, 'p', 'm', ok=False, origin='probe', kind='upstream_error',
                          error='  a \n b\t c  ' + 'x' * 500, at=NOW)
        self.assertEqual(len(entry['last_error']), sh.ERROR_TEXT_LIMIT)
        self.assertTrue(entry['last_error'].startswith('a b c '))
        self.assertNotIn('\n', entry['last_error'])

    def test_streak(self):
        for expected in (1, 2, 3):
            entry = sh.record(self.dir, 'p', 'm', ok=False, origin='probe', kind='timeout', at=NOW)
            self.assertEqual(entry['error_streak'], expected)
        entry = sh.record(self.dir, 'p', 'm', ok=True, origin='actual_use', at=NOW)
        self.assertEqual(entry['error_streak'], 0)
        entry = sh.record(self.dir, 'p', 'm', ok=False, origin='probe', kind='timeout', at=NOW)
        self.assertEqual(entry['error_streak'], 1)

    def test_http_status_normalization(self):
        for value, expected in ((503, 503), (100, 100), (599, 599), (99, None),
                                (600, None), ('503', None), (None, None)):
            with self.subTest(value=value):
                entry = sh.record(self.dir, 'p', 'm', ok=False, origin='probe', kind='auth',
                                  http_status=value, at=NOW)
                self.assertEqual(entry['last_error_http_status'], expected)

    def test_at_format(self):
        entry = sh.record(self.dir, 'p', 'm', ok=True, origin='probe',
                          at='2026-12-06T20:00:00+08:00')
        self.assertEqual(entry['last_ok_at'], '2026-12-06T12:00:00+00:00')
        entry = sh.record(self.dir, 'p', 'm', ok=True, origin='probe',
                          at=datetime(2026, 12, 6, 12, 0, 0, 123456, tzinfo=timezone.utc))
        self.assertEqual(entry['last_ok_at'], '2026-12-06T12:00:00+00:00')
        entry = sh.record(self.dir, 'p', 'm', ok=True, origin='probe')
        self.assertTrue(entry['last_ok_at'].endswith('+00:00'))
        self.assertNotIn('.', entry['last_ok_at'])

    def test_validation(self):
        bad_names = ['', 'x' * 257, 'a\nb', 'a\x00b', None, 5]
        for name in bad_names:
            with self.subTest(name=repr(name)):
                with self.assertRaises(ValueError):
                    sh.record(self.dir, name, 'm', ok=True, origin='probe')
                with self.assertRaises(ValueError):
                    sh.record(self.dir, 'p', name, ok=True, origin='probe')
        with self.assertRaises(ValueError):
            sh.record(self.dir, 'p', 'm', ok=1, origin='probe')
        with self.assertRaises(ValueError):
            sh.record(self.dir, 'p', 'm', ok=True, origin='manual')
        with self.assertRaises(ValueError):
            sh.record(self.dir, 'p', 'm', ok=False, origin='probe', kind='oops')
        with self.assertRaises(ValueError):
            sh.record(self.dir, 'p', 'm', ok=False, origin='probe')
        with self.assertRaises(ValueError):
            sh.record(self.dir, 'p', 'm', ok=True, origin='probe',
                      at=datetime(2026, 12, 6, 12, 0, 0))
        with self.assertRaises(ValueError):
            sh.record(self.dir, 'p', 'm', ok=True, origin='probe', at='not-a-date')
        self.assertEqual(sh.load(self.dir), {})


class StatusTest(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(sh.status({}), {'state': 'unknown'})
        self.assertEqual(sh.status(None), {'state': 'unknown'})
        self.assertEqual(sh.status({'error_streak': 0}), {'state': 'unknown'})

    def test_success_overrides_older_error(self):
        entry = {'last_error_at': iso(hours=5), 'last_error_kind': 'network',
                 'last_error_origin': 'probe', 'error_streak': 2,
                 'last_ok_at': iso(hours=1), 'last_ok_origin': 'actual_use'}
        result = sh.status(entry, now=NOW)
        self.assertEqual(result['state'], 'healthy')
        self.assertEqual(result['label'], '最近正常')
        self.assertEqual(result['origin'], 'actual_use')
        self.assertEqual(result['at'], iso(hours=1))
        self.assertEqual(result['age_seconds'], 3600)
        self.assertNotIn('kind', result)

    def test_error_overrides_older_success(self):
        entry = {'last_ok_at': iso(hours=5), 'last_ok_origin': 'probe',
                 'last_error_at': iso(hours=1), 'last_error_kind': 'auth',
                 'last_error_origin': 'actual_use', 'last_error_http_status': 403,
                 'last_error': '密钥被拒绝', 'error_streak': 3}
        result = sh.status(entry, now=NOW)
        self.assertEqual(result['state'], 'problem')
        self.assertIn('认证/权限', result['label'])
        self.assertTrue(result['label'].startswith('上游异常 · '))
        self.assertEqual(result['kind'], 'auth')
        self.assertEqual(result['http_status'], 403)
        self.assertEqual(result['detail'], '密钥被拒绝')
        self.assertEqual(result['streak'], 3)
        self.assertEqual(result['origin'], 'actual_use')
        self.assertEqual(result['age_seconds'], 3600)

    def test_tie_favors_success(self):
        entry = {'last_ok_at': iso(hours=1), 'last_ok_origin': 'probe',
                 'last_error_at': iso(hours=1), 'last_error_kind': 'network',
                 'last_error_origin': 'probe'}
        self.assertEqual(sh.status(entry, now=NOW)['state'], 'healthy')

    def test_stale_success(self):
        result = sh.status({'last_ok_at': iso(hours=30), 'last_ok_origin': 'probe'}, now=NOW)
        self.assertEqual(result['state'], 'stale')
        self.assertEqual(result['label'], '较久未用')
        self.assertEqual(result['age_seconds'], 30 * 3600)

    def test_stale_error(self):
        entry = {'last_error_at': iso(days=8), 'last_error_kind': 'billing',
                 'last_error_origin': 'probe', 'error_streak': 1}
        result = sh.status(entry, now=NOW)
        self.assertEqual(result['state'], 'stale')
        self.assertEqual(result['label'], '曾异常')
        self.assertEqual(result['age_seconds'], 8 * 86400)

    def test_boundaries(self):
        self.assertEqual(sh.status({'last_ok_at': iso(hours=24)}, now=NOW)['state'], 'healthy')
        self.assertEqual(sh.status({'last_ok_at': iso(hours=24, days=0)}, now=NOW)['state'], 'healthy')
        self.assertEqual(sh.status({'last_ok_at': iso(hours=25)}, now=NOW)['state'], 'stale')
        entry = {'last_error_at': iso(days=7), 'last_error_kind': 'network', 'last_error_origin': 'probe'}
        self.assertEqual(sh.status(entry, now=NOW)['state'], 'problem')
        entry = {'last_error_at': iso(days=7, hours=1), 'last_error_kind': 'network', 'last_error_origin': 'probe'}
        self.assertEqual(sh.status(entry, now=NOW)['state'], 'stale')

    def test_future_event_clamped(self):
        result = sh.status({'last_ok_at': iso(hours=-1), 'last_ok_origin': 'probe'}, now=NOW)
        self.assertEqual(result['age_seconds'], 0)
        self.assertEqual(result['state'], 'healthy')

    def test_legacy_generic_429_billing_mark_recovers_to_rate_limit(self):
        entry = {
            'last_error_at': iso(hours=1),
            'last_error_origin': 'probe',
            'last_error_kind': 'billing',
            'last_error_http_status': 429,
            'last_error': 'HTTP 429：来源限速、额度或余额不足；未自动重试。 原因类别：rate_limit。 API阶段：HTTP错误响应；请求 207 字节，已收到 176 字节。',
            'error_streak': 2,
        }
        result = sh.status(entry, now=NOW)
        self.assertEqual(result['state'], 'problem')
        self.assertEqual(result['kind'], 'rate_limit')
        self.assertEqual(result['label'], '上游异常 · 限流')

        with TemporaryDirectory() as tmp:
            sh.record(tmp, 'source_724dd35fb931', 'claude-fable-5-2', ok=False, origin='probe',
                      kind='billing', http_status=429, error=entry['last_error'], at=iso(hours=1))
            rollup = sh.summary(tmp, now=NOW)
            self.assertEqual(rollup['providers']['source_724dd35fb931']['kind'], 'rate_limit')
            self.assertEqual(rollup['providers']['source_724dd35fb931']['label'], '上游异常 · 限流')

            import providers
            rows = [{
                'id': 'source_724dd35fb931', 'label': 'AnyRouter', 'vendor': 'AnyRouter',
                'protocol': 'anthropic', 'prompt_cache': 'anthropic_5m',
                'base_url': 'https://anyrouter.top', 'model': 'claude-fable-5-2',
                'group': '', 'user_agent': 'ModelWorkbench/2.0',
                'auth': {'mode': 'both', 'header': 'X-API-Key', 'prefix': ''}, 'headers': {},
                'models': [providers.model_metadata({'id': 'claude-fable-5-2'})],
                'capabilities': [], 'timeout_seconds': 0, 'max_output_tokens': 0,
                'context_chars': 0, 'retry_count': 5, 'retry_interval_seconds': 5,
                'options': {}, 'context_window_tokens': 0, 'model_overrides': {},
                'configured': True, 'has_key': True,
            }]
            picked = providers._picker_sources(rows, rollup['providers'])
            self.assertFalse(picked[0]['picker_unavailable'])
            self.assertEqual([m['id'] for m in picked[0]['models']], ['claude-fable-5-2'])


class SummaryTest(unittest.TestCase):
    def test_provider_follows_newest_event(self):
        with TemporaryDirectory() as tmp:
            sh.record(tmp, 'p', 'old', ok=True, origin='probe', at=iso(hours=30))
            sh.record(tmp, 'p', 'new', ok=False, origin='actual_use', kind='auth',
                      http_status=401, error='Unauthorized', at=iso(hours=1))
            sh.record(tmp, 'q', 'm', ok=True, origin='probe', at=iso(hours=2))
            result = sh.summary(tmp, now=NOW)
            self.assertEqual(result['version'], 1)
            self.assertEqual(result['generated_at'], iso())
            provider = result['providers']['p']
            self.assertEqual(provider['state'], 'problem')
            self.assertIn('认证/权限', provider['label'])
            self.assertEqual(provider['at'], iso(hours=1))
            self.assertEqual(provider['models']['old']['state'], 'stale')
            self.assertEqual(provider['models']['new']['state'], 'problem')
            self.assertEqual(result['providers']['q']['state'], 'healthy')
            self.assertEqual(result['providers']['q']['models']['m']['label'], '最近正常')

    def test_empty_dir(self):
        with TemporaryDirectory() as tmp:
            result = sh.summary(tmp, now=NOW)
            self.assertEqual(result['providers'], {})
            self.assertEqual(result['version'], 1)


class EvictionTest(unittest.TestCase):
    def test_model_cap(self):
        with TemporaryDirectory() as tmp, \
                patch.object(sh, 'MAX_MODELS_PER_PROVIDER', 3), \
                patch.object(sh, 'MAX_PROVIDERS', 500):
            for index in range(5):
                sh.record(tmp, 'p', f'm{index}', ok=True, origin='probe', at=iso(hours=5 - index))
            models = sh.load(tmp)['p']
            self.assertEqual(set(models), {'m2', 'm3', 'm4'})

    def test_provider_cap(self):
        with TemporaryDirectory() as tmp, \
                patch.object(sh, 'MAX_PROVIDERS', 2), \
                patch.object(sh, 'MAX_MODELS_PER_PROVIDER', 1000):
            sh.record(tmp, 'p1', 'm', ok=True, origin='probe', at=iso(hours=10))
            sh.record(tmp, 'p2', 'old', ok=True, origin='probe', at=iso(hours=20))
            sh.record(tmp, 'p2', 'new', ok=True, origin='probe', at=iso(hours=1))
            sh.record(tmp, 'p3', 'm', ok=True, origin='probe', at=iso(hours=2))
            entries = sh.load(tmp)
            self.assertEqual(set(entries), {'p2', 'p3'})
            self.assertEqual(set(entries['p2']), {'old', 'new'})


class CorruptFileTest(unittest.TestCase):
    def test_recovers_and_keeps_other_files(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / sh.FILE_NAME
            other = Path(tmp) / 'other.json'
            other.write_text('{"keep": true}', encoding='utf-8')
            for content in ('{not json', '[]', '{"entries": 5}', '{"version": 1}'):
                with self.subTest(content=content):
                    path.write_text(content, encoding='utf-8')
                    self.assertEqual(sh.load(tmp), {})
                    entry = sh.record(tmp, 'p', 'm', ok=True, origin='probe', at=NOW)
                    self.assertEqual(entry['last_ok_at'], iso())
                    self.assertEqual(sh.load(tmp)['p']['m']['last_ok_at'], iso())
            self.assertEqual(json.loads(other.read_text(encoding='utf-8')), {'keep': True})

    def test_missing_file(self):
        with TemporaryDirectory() as tmp:
            self.assertEqual(sh.load(tmp), {})
            self.assertEqual(sh.summary(tmp)['providers'], {})


class ConcurrencyTest(unittest.TestCase):
    def test_threads(self):
        with TemporaryDirectory() as tmp:
            barrier = threading.Barrier(8)
            errors = []

            def worker(index):
                try:
                    barrier.wait(timeout=30)
                    for step in range(25):
                        sh.record(tmp, 'p', f't{index}-m{step}', ok=True, origin='probe', at=NOW)
                except Exception as exc:  # noqa: BLE001 - surface worker failures in the test
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(index,)) for index in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=120)
            self.assertEqual(errors, [])
            self.assertTrue(all(not thread.is_alive() for thread in threads))
            entries = sh.load(tmp)
            self.assertEqual(len(entries['p']), 200)
            for index in range(8):
                for step in range(25):
                    self.assertIn(f't{index}-m{step}', entries['p'])
            data = json.loads((Path(tmp) / sh.FILE_NAME).read_text(encoding='utf-8'))
            self.assertEqual(data['version'], 1)
            self.assertEqual(len(data['entries']['p']), 200)


class EventFromRunTest(unittest.TestCase):
    def test_native_success(self):
        requests = [{'stage': 'start'}, {'stage': 'complete', 'http_status': 200}]
        self.assertEqual(sh.event_from_run(status='complete', requests=requests), {'ok': True})

    def test_last_request_error(self):
        requests = [{'stage': 'start'}, {'stage': 'retry'},
                    {'stage': 'error', 'error_code': 'connection_closed', 'http_status': None}]
        event = sh.event_from_run(status='error', requests=requests, error_text='连接在传输中被断开')
        self.assertEqual(event, {'ok': False, 'kind': 'network', 'http_status': None,
                                 'error': '连接在传输中被断开'})

    def test_model_stage_reason(self):
        requests = [{'stage': 'error', 'error_code': 'http_error', 'http_status': 503,
                     'diagnostics': {'reason': 'unsupported_model'}}]
        event = sh.event_from_run(status='error', requests=requests, error_stage='model',
                                  error_code='http_error', http_status=503, error_text='model not found')
        self.assertEqual(event['ok'], False)
        self.assertEqual(event['kind'], 'model_unavailable')
        self.assertEqual(event['http_status'], 503)

    def test_model_stage_unclassified(self):
        self.assertIsNone(sh.event_from_run(status='error', requests=[], error_stage='model',
                                            error_code='tool_call'))

    def test_local_error_after_success(self):
        requests = [{'stage': 'complete', 'http_status': 200}]
        self.assertEqual(sh.event_from_run(status='error', requests=requests,
                                           error_stage='execution', error_code='readback_loop'),
                         {'ok': True})

    def test_complete_run_ignores_earlier_request_error(self):
        requests = [{'stage': 'error', 'error_code': 'timeout'},
                    {'stage': 'complete', 'http_status': 200}]
        self.assertEqual(sh.event_from_run(status='complete', requests=requests), {'ok': True})
        requests = [{'stage': 'error', 'error_code': 'timeout'}]
        self.assertEqual(sh.event_from_run(status='complete', requests=requests), {'ok': True})

    def test_cli_success(self):
        self.assertEqual(sh.event_from_run(status='complete', requests=[], cli=True), {'ok': True})

    def test_cli_rate_limit_text(self):
        event = sh.event_from_run(status='error', requests=[], cli=True,
                                  error_text='API Error: 429 Too Many Requests')
        self.assertEqual(event, {'ok': False, 'kind': 'rate_limit', 'http_status': None,
                                 'error': 'API Error: 429 Too Many Requests'})

    def test_cli_unclassified_text(self):
        self.assertIsNone(sh.event_from_run(status='error', requests=[], cli=True,
                                            error_text='ClaudeProbe 退出码 1'))

    def test_cancelled_without_requests(self):
        self.assertIsNone(sh.event_from_run(status='cancelled', requests=[]))

    def test_native_error_without_requests(self):
        self.assertIsNone(sh.event_from_run(status='error', requests=[], error_code='timeout'))

    def test_unclassified_request_error(self):
        requests = [{'stage': 'error', 'error_code': 'tool_call'}]
        self.assertIsNone(sh.event_from_run(status='error', requests=requests))


if __name__ == '__main__':
    unittest.main()