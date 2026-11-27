"""Fixed diagnostic categories, never raw upstream content or credentials."""
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import urllib.error
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import request_performance
import request_timeline
import transport
from test_harness_transport import record


class DiagnosticTests(unittest.TestCase):
    def test_fixed_categories_and_parameter_whitelist(self):
        for remote, expected in [
            ({'message': 'prompt is too long, private body', 'type': 'invalid_request_error'}, 'context_length'),
            ({'message': 'tool_result does not match tool_use private body'}, 'tool_sequence'),
            ({'message': 'private body', 'param': 'messages[1].content.0.type'}, 'invalid_parameter'),
            ({'message': 'private body', 'param': 'messages.private_body'}, 'unknown')]:
            with self.subTest(expected=expected):
                error = transport._http_error(400, {}, 'synthetic-secret', json.dumps({'error': remote}).encode())
                self.assertEqual(error.diagnostics['reason'], expected)
                self.assertNotIn('private body', str(error))
                self.assertNotIn('private_body', json.dumps(error.diagnostics))

    def test_fake_http_retains_stage_bytes_id_and_never_secret_or_body(self):
        secret = 'sk-' + 'syntheticsecret' * 3
        raw = json.dumps({'error': {'message': 'tool_result wrong ' + secret,
                                  'code': secret, 'param': 'messages.' + secret}}).encode()
        failure = urllib.error.HTTPError('https://fixture.invalid', 400, 'secret reason',
            {'x-request-id': 'safe-request-123'}, io.BytesIO(raw))
        events = []
        lifecycle = transport._RequestLifecycle(1, events.append)
        with patch.object(transport.urllib.request, 'build_opener') as opener:
            opener.return_value.open.side_effect = failure
            with self.assertRaises(transport.MicuError) as caught:
                transport._request_with_retry(record('anthropic'), '/v1/messages', {'messages': []},
                    key=secret, request_lifecycle=lifecycle)
        self.assertEqual(opener.return_value.open.call_count, 1)
        details = events[-1]['diagnostics']
        self.assertEqual(details['reason'], 'tool_sequence')
        self.assertEqual(details['phase'], 'http_error_body')
        self.assertEqual(details['response_bytes'], len(raw))
        self.assertEqual(details['request_id'], 'safe-request-123')
        self.assertGreater(details['request_bytes'], 0)
        self.assertNotIn('first_body_ms', events[-1]['performance'])
        combined = json.dumps(events) + str(caught.exception) + caught.exception.code
        for private in (secret, 'secret reason', 'tool_result wrong', 'fixture.invalid'):
            self.assertNotIn(private, combined)

    def test_clean_event_drops_unknown_nested_content(self):
        value = {'seq': 1, 'step': 1, 'request_seq': 1, 'attempt': 1, 'stage': 'error',
                 'timestamp': '2026-10-24T00:00:00Z', 'elapsed_ms': 1, 'http_status': 400,
                 'error_code': 'http_error', 'diagnostics': {'reason': 'raw secret',
                 'message': 'secret', 'body': 'secret', 'param': 'messages.secret',
                 'request_id': 'sk-' + 'a' * 30, 'phase': 'http_error_body'},
                 'performance': {'http_ms': 1, 'first_body_ms': True, 'raw': 'secret'}}
        clean = request_timeline.clean_event(value)
        self.assertEqual(clean['diagnostics'], {'phase': 'http_error_body'})
        self.assertEqual(clean['performance'], {'http_ms': 1})
        self.assertNotIn('secret', json.dumps(clean))

    def test_parameter_and_request_id_are_bounded(self):
        for value in ('messages[secret]', 'messages.__dict__', 'messages.abcdef', 'x'*1000, None):
            self.assertIsNone(request_performance.safe_param(value))
        self.assertIsNone(request_performance.safe_request_id('abc\nsecret'))


if __name__ == '__main__': unittest.main()
