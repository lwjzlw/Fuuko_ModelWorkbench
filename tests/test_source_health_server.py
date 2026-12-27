"""Server wiring of source health marks (2026-12-06).

Worker events fill RunOutcome; a settled turn records at most one event; a
connection test records its own outcome; GET /api/source-health exposes the
summary. A later success clears an earlier upstream-problem mark.
"""
import json
from pathlib import Path
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers  # noqa: E402
import server  # noqa: E402
import source_health  # noqa: E402


def line(event):
    return json.dumps(event, ensure_ascii=False).encode('utf-8')


def request_event(stage, seq, *, status=None, code=None, reason=None):
    event = {'stage': stage, 'seq': seq, 'step': 1, 'request_seq': seq, 'attempt': 1, 'elapsed_ms': 5,
             'timestamp': '2026-12-06T02:00:00+00:00', 'http_status': status, 'error_code': code}
    if reason:
        event['diagnostics'] = {'reason': reason}
    return {'type': 'request', 'event': event}


class SourceHealthServerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='source-health-server-', dir=HERE)
        self.addCleanup(self.temporary.cleanup)
        self.app = server.Workbench(Path(self.temporary.name) / 'data', worker=Path(__file__))
        self.kinds = {'api_source': {'id': 'api_source', 'protocol': 'responses'},
                      'cli_source': {'id': 'cli_source', 'protocol': 'cli_claude'}}
        lookup = patch.object(providers, 'get_provider', side_effect=self.provider)
        lookup.start()
        self.addCleanup(lookup.stop)

    def provider(self, identity):
        if identity not in self.kinds:
            raise ValueError('unknown')
        return self.kinds[identity]

    def run_turn(self, provider, events, status):
        run = {'id': uuid.uuid4().hex, 'events': [], 'cancel': False, 'tools': [], 'text': ''}
        request = {'provider': provider, 'model': 'model-a'}
        outcome = server.RunOutcome()
        for event in events:
            self.app._run_event(run, request, line(event), outcome)
        self.app._record_source_health(request, outcome, status)
        return outcome

    def mark(self, provider='api_source', model='model-a'):
        return source_health.summary(self.app.data_dir)['providers'][provider]['models'][model]

    def test_worker_events_fill_the_outcome(self):
        outcome = self.run_turn('api_source', [
            request_event('start', 1), request_event('error', 2, status=503, code='http_error', reason='unsupported_model'),
            {'type': 'error', 'stage': 'model', 'code': 'http_error:503', 'http_status': 503,
             'text': 'HTTP 503：来源返回 HTTP 错误；未自动重试。 原因类别：unsupported_model。'}], 'error')
        self.assertEqual([event['stage'] for event in outcome.request_events], ['error'])
        self.assertEqual((outcome.error_stage, outcome.error_code, outcome.error_http_status),
                         ('model', 'http_error:503', 503))
        mark = self.mark()
        self.assertEqual(mark['state'], 'problem')
        self.assertEqual(mark['kind'], 'model_unavailable')
        self.assertEqual(mark['origin'], 'actual_use')

    def test_new_success_clears_the_problem(self):
        self.run_turn('api_source', [request_event('error', 1, code='connection_closed'),
            {'type': 'error', 'stage': 'model', 'code': 'connection_closed',
             'text': '连接在传输中被断开（TLS 层收到意外 EOF）'}], 'error')
        self.assertEqual(self.mark()['label'], '上游异常 · 网络/连接')
        self.run_turn('api_source', [request_event('complete', 1, status=200),
                                     {'type': 'result', 'text': 'done', 'steps': 1}], 'complete')
        self.assertEqual(self.mark()['state'], 'healthy')
        self.assertEqual(self.mark()['label'], '最近正常')

    def test_local_stops_after_upstream_success_count_as_healthy(self):
        self.run_turn('api_source', [request_event('complete', 1, status=200),
            {'type': 'error', 'stage': 'execution', 'code': 'readback_loop', 'text': '已停止本轮'}], 'error')
        self.assertEqual(self.mark()['state'], 'healthy')

    def test_cancelled_turn_without_requests_records_nothing(self):
        self.run_turn('api_source', [], 'cancelled')
        self.assertEqual(source_health.load(self.app.data_dir), {})

    def test_cli_text_errors_are_classified(self):
        self.run_turn('cli_source', [{'type': 'error', 'stage': 'execution', 'code': 'cli_failed',
                                      'text': 'API Error: 429 Too Many Requests'}], 'error')
        self.assertEqual(self.mark('cli_source')['kind'], 'rate_limit')
        self.run_turn('cli_source', [{'type': 'result', 'text': 'ok', 'steps': 1}], 'complete')
        self.assertEqual(self.mark('cli_source')['state'], 'healthy')

    def test_unknown_source_and_broken_store_never_raise(self):
        self.run_turn('missing', [], 'complete')
        with patch.object(source_health, 'record', side_effect=OSError('disk full')):
            self.run_turn('api_source', [request_event('complete', 1, status=200)], 'complete')
        self.assertEqual(source_health.load(self.app.data_dir), {})

    def test_connection_test_results(self):
        self.app.record_probe_health('api_source', 'model-b', {'ok': False, 'error_type': 'MicuError',
            'error': 'HTTP 403：来源拒绝访问，请检查分组、权限及请求头；未自动重试。 原因类别：permission。'})
        mark = self.mark(model='model-b')
        self.assertEqual((mark['kind'], mark['http_status'], mark['origin']), ('auth', 403, 'probe'))
        # Unclassified failures (e.g. a CLI exit code) leave the mark unchanged.
        self.app.record_probe_health('api_source', 'model-b', {'ok': False, 'error': 'ClaudeProbe 退出码 1'})
        self.assertEqual(self.mark(model='model-b')['kind'], 'auth')
        self.app.record_probe_health('api_source', 'model-b', {'ok': True, 'latency_ms': 900})
        self.assertEqual(self.mark(model='model-b')['state'], 'healthy')


if __name__ == '__main__':
    unittest.main()
