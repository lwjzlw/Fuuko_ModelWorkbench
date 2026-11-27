"""Offline tests for automatic resend after transient network/gateway errors."""
import sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers as registry
import transport

KEY = 'synthetic-private-key-never-real'
MESSAGES = [{'role': 'user', 'content': 'synthetic task'}]
DONE = ('json', {'model': 'm', 'stop_reason': 'end_turn', 'content': [{'type': 'text', 'text': 'done'}]})
EMPTY = ('json', {'model': 'm', 'stop_reason': 'end_turn', 'content': []})


def record(**extra):
    return {'id': 'custom', 'label': 'Synthetic', 'vendor': 'synthetic', 'protocol': 'anthropic',
            'base_url': 'https://synthetic.invalid', 'model': 'exact-model', 'auth': {'mode': 'both'},
            'models': [{'id': 'exact-model', 'verified': True, 'default': True, 'capabilities': ['tools']}], **extra}


def network(code='connection_reset'):
    return registry.MicuError(code, '连接被重置；未自动重试。 [reason=ConnectionResetError]')


def http(status):
    return registry.MicuError('http_error', 'HTTP ' + str(status) + '：来源返回 HTTP 错误；未自动重试。', status)


class RetryPolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='retry-synthetic-', dir=Path(__file__).parent)
        self.addCleanup(self.temp.cleanup)
        registry.configure(self.temp.name)
        self.sleeps = []
        patcher = patch.object(transport, '_sleep', side_effect=self.sleeps.append)
        patcher.start(); self.addCleanup(patcher.stop)
        key = patch.object(registry, 'get_key', return_value=KEY)
        key.start(); self.addCleanup(key.stop)
        self.events = []
        transport.set_retry_listener(self.events.append)
        self.addCleanup(transport.set_retry_listener, None)

    def session(self, **extra):
        registry.save_provider(record(**extra))
        return transport.AgentSession('custom', 'exact-model', MESSAGES)

    def test_defaults_and_bounds(self):
        item = registry.normalize(record())
        self.assertEqual((item['retry_count'], item['retry_interval_seconds']), (3, 5))
        self.assertEqual(registry.normalize(record(retry_count=0, retry_interval_seconds=1.5))['retry_count'], 0)
        for bad in ({'retry_count': 11}, {'retry_count': -1}, {'retry_count': True}, {'retry_count': 1.5},
                    {'retry_interval_seconds': 0}, {'retry_interval_seconds': 301}, {'retry_interval_seconds': '5'}):
            with self.subTest(bad=bad), self.assertRaises(ValueError): registry.normalize(record(**bad))

    def test_transient_errors_resend_then_succeed(self):
        for error in (network(), network('timeout'), network('dns'), http(502), http(503), http(429), http(529)):
            with self.subTest(code=error.code, status=error.http_status):
                self.sleeps.clear(); self.events.clear()
                session = self.session(retry_count=3, retry_interval_seconds=7)
                with patch.object(transport, '_request', side_effect=[error, error, DONE]) as send:
                    result = session.step()
                self.assertEqual(result['text'], 'done')
                self.assertEqual(send.call_count, 3)
                self.assertEqual(self.sleeps, [7, 7])
                self.assertEqual([e['attempt'] for e in self.events], [1, 2])

    def test_exhausted_retries_report_count(self):
        session = self.session(retry_count=2, retry_interval_seconds=1)
        with patch.object(transport, '_request', side_effect=[http(502)] * 3) as send, \
                self.assertRaises(registry.MicuError) as caught:
            session.step()
        self.assertEqual(send.call_count, 3)
        self.assertIn('已自动重试 2 次仍失败', caught.exception.message)
        self.assertNotIn('未自动重试', caught.exception.message)

    def test_non_transient_errors_are_not_resent(self):
        for error in (http(400), http(401), http(403), http(404), registry.MicuError('response_format', 'x'),
                      registry.MicuError('redirect_refused', 'x', 302)):
            with self.subTest(code=error.code, status=error.http_status):
                session = self.session()
                with patch.object(transport, '_request', side_effect=[error]) as send, self.assertRaises(registry.MicuError):
                    session.step()
                self.assertEqual(send.call_count, 1)

    def test_zero_retries_disables_resend(self):
        session = self.session(retry_count=0)
        with patch.object(transport, '_request', side_effect=[network()]) as send, self.assertRaises(registry.MicuError) as caught:
            session.step()
        self.assertEqual(send.call_count, 1)
        self.assertIn('未自动重试', caught.exception.message)
        self.assertEqual(self.sleeps, [])

    def test_retry_after_header_is_honoured_and_capped(self):
        slow, capped = http(429), http(503)
        slow.retry_after, capped.retry_after = 30, 9999
        session = self.session(retry_count=3, retry_interval_seconds=5)
        with patch.object(transport, '_request', side_effect=[slow, capped, DONE]):
            session.step()
        self.assertEqual(self.sleeps, [30, transport.MAX_RETRY_AFTER_SECONDS])

    def test_empty_response_resent_once_then_succeeds(self):
        session = self.session(retry_count=3, retry_interval_seconds=4)
        with patch.object(transport, '_request', side_effect=[EMPTY, DONE]) as send:
            result = session.step()
        self.assertEqual(result['text'], 'done')
        self.assertEqual(send.call_count, 2)
        self.assertEqual(self.sleeps, [4])
        self.assertEqual([(e['code'], e['attempt'], e['retries']) for e in self.events], [('empty_response', 1, 1)])
        # The discarded empty assistant turn must not remain in the conversation history.
        assistant = [row for row in session.history if row.get('role') == 'assistant']
        self.assertEqual(len(assistant), 1)
        self.assertEqual(assistant[0]['content'][0]['text'], 'done')

    def test_empty_response_twice_reports_retry(self):
        session = self.session(retry_count=3, retry_interval_seconds=1)
        with patch.object(transport, '_request', side_effect=[EMPTY, EMPTY, DONE]) as send, \
                self.assertRaises(registry.MicuError) as caught:
            session.step()
        self.assertEqual(send.call_count, 2)
        self.assertEqual(caught.exception.code, 'empty_response')
        self.assertIn('已自动重试 1 次仍为空', caught.exception.message)
        self.assertFalse(session.finished)

    def test_empty_response_not_resent_when_retries_disabled(self):
        session = self.session(retry_count=0)
        with patch.object(transport, '_request', side_effect=[EMPTY]) as send, self.assertRaises(registry.MicuError) as caught:
            session.step()
        self.assertEqual(send.call_count, 1)
        self.assertTrue(caught.exception.message.startswith('模型未返回可显示文本或工具调用。'))
        self.assertIn('停止原因 end_turn', caught.exception.message)
        self.assertEqual(self.sleeps, [])

    def test_empty_then_network_error_uses_both_policies(self):
        session = self.session(retry_count=3, retry_interval_seconds=2)
        with patch.object(transport, '_request', side_effect=[EMPTY, http(502), DONE]) as send:
            result = session.step()
        self.assertEqual(result['text'], 'done')
        self.assertEqual(send.call_count, 3)
        self.assertEqual([e['code'] for e in self.events], ['empty_response', 'http_error'])

    def test_http_error_parses_retry_after(self):
        error = transport._http_error(503, {'Retry-After': '12'}, KEY)
        self.assertEqual(error.retry_after, 12)
        self.assertIsNone(transport._http_error(503, {'Retry-After': 'Wed, 21 Oct'}, KEY).retry_after)


if __name__ == '__main__':
    unittest.main(verbosity=2)
