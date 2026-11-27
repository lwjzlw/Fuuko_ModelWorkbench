"""Content-free request lifecycle receipts; synthetic requests only."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers
import transport
from test_harness_transport import TOOLS, record, reply

SECRET = 'synthetic-private-lifecycle-secret'
EMPTY = ('json', {'stop_reason': 'end_turn', 'content': []})
DONE = ('json', reply('anthropic'))


class RequestLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        for target, name, kwargs in (
            (providers, 'get_provider', {'return_value': {**record('anthropic'), 'retry_count': 1}}),
            (providers, 'get_key', {'return_value': SECRET}),
            (transport, '_sleep', {'return_value': None}),
        ):
            patcher = patch.object(target, name, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)

    def session(self, **kwargs):
        return transport.AgentSession('fixture', 'fixture-model',
            [{'role': 'user', 'content': 'private-user-content'}], tools=TOOLS,
            request_listener=kwargs.pop('request_listener', self.events.append), **kwargs)

    def test_start_is_emitted_before_request_and_complete_after_parsing(self):
        now = [10.0]
        session = self.session()
        def send(*args, **kwargs):
            self.assertEqual(self.events[-1]['stage'], 'start')
            now[0] += 1.25
            return DONE
        with patch.object(transport.time, 'monotonic', side_effect=lambda: now[0]), \
                patch.object(transport, '_request', side_effect=send):
            self.assertEqual(session.step()['text'], 'done')
        self.assertEqual([e['stage'] for e in self.events], ['start', 'complete'])
        self.assertEqual(self.events[-1]['elapsed_ms'], 1250)
        for event in self.events:
            self.assertEqual(set(event) - {'performance'}, {'request_seq', 'attempt', 'stage', 'timestamp',
                                         'elapsed_ms', 'http_status', 'error_code'})
            self.assertEqual((event['request_seq'], event['attempt']), (1, 1))
            self.assertRegex(event['timestamp'], r'^\d{4}-\d\d-\d\dT.*Z$')
        encoded = json.dumps(self.events)
        for private in (SECRET, 'private-user-content', 'fixture.invalid', 'opaque-signature'):
            self.assertNotIn(private, encoded)

    def test_empty_and_http_retries_share_monotonic_attempt_numbers(self):
        error = providers.MicuError('http_error:untrusted-remote-code', SECRET, 524)
        session = self.session()
        with patch.object(transport, '_request', side_effect=[EMPTY, error, DONE]) as send:
            session.step()
        self.assertEqual([(e['attempt'], e['stage'], e['error_code']) for e in self.events], [
            (1, 'start', None), (1, 'error', 'empty_response'), (1, 'retry', 'empty_response'),
            (2, 'start', None), (2, 'error', 'http_error'), (2, 'retry', 'http_error'),
            (3, 'start', None), (3, 'complete', None)])
        self.assertTrue(all(e['request_seq'] == 1 for e in self.events))
        self.assertEqual([e['http_status'] for e in self.events if e['error_code'] == 'http_error'], [524, 524])
        self.assertEqual(send.call_args_list[0].args[2], send.call_args_list[2].args[2])
        self.assertNotIn('untrusted-remote-code', json.dumps(self.events))

    def test_terminal_http_failure_has_one_terminal_event_per_attempt(self):
        session = self.session()
        with patch.object(transport, '_request', side_effect=providers.MicuError('http_error', SECRET, 524)):
            with self.assertRaises(providers.MicuError):
                session.step()
        self.assertEqual([(e['attempt'], e['stage']) for e in self.events],
                         [(1, 'start'), (1, 'error'), (1, 'retry'), (2, 'start'), (2, 'error')])

    def test_tool_continuation_starts_a_new_request_sequence(self):
        session = self.session()
        with patch.object(transport, '_request', side_effect=[('json', reply('anthropic', True)), DONE]):
            session.step()
            session.step([{'id': 'call-1', 'content': 'private-tool-result'}])
        self.assertEqual([(e['request_seq'], e['attempt'], e['stage']) for e in self.events],
                         [(1, 1, 'start'), (1, 1, 'complete'), (2, 1, 'start'), (2, 1, 'complete')])
        self.assertNotIn('private-tool-result', json.dumps(self.events))

    def test_parse_failure_is_reported_without_payload_or_error_message(self):
        session = self.session()
        with patch.object(transport, '_request', return_value=('json', {'content': SECRET})):
            with self.assertRaises(providers.MicuError):
                session.step()
        self.assertEqual([e['stage'] for e in self.events], ['start', 'error'])
        self.assertEqual(self.events[-1]['error_code'], 'response_format')
        self.assertNotIn(SECRET, json.dumps(self.events))

    def test_unknown_error_code_is_not_exported(self):
        session = self.session()
        with patch.object(transport, '_request', side_effect=providers.MicuError(SECRET, SECRET)):
            with self.assertRaises(providers.MicuError):
                session.step()
        self.assertEqual(self.events[-1]['error_code'], 'unexpected_error')
        self.assertNotIn(SECRET, json.dumps(self.events))

    def test_optional_listener_is_validated_and_failures_do_not_break_requests(self):
        with self.assertRaises(ValueError):
            self.session(request_listener='invalid')
        def broken(_): raise RuntimeError('synthetic callback failure')
        session = self.session(request_listener=broken)
        with patch.object(transport, '_request', return_value=DONE):
            self.assertEqual(session.step()['text'], 'done')


if __name__ == '__main__':
    unittest.main()
