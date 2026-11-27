"""Provider/gateway context overflow: compact once and resend (after DSH overflow recovery).

Synthetic only: no database, files, model or network calls.
"""
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers
import transport
from ai_platform.providers.native_transport import _http_error
from test_harness_checkpoint import envelope
from test_harness_transport import reply, TOOLS


def record(window=200000):
    return providers.normalize({'id': 'fixture', 'label': 'Fixture', 'protocol': 'chat_completions',
        'base_url': 'https://fixture.invalid', 'model': 'fixture-model', 'retry_count': 0,
        'context_window_tokens': window})


def overflow(status=400):
    body = json.dumps({'error': {'code': 'context_length_exceeded', 'type': 'invalid_request_error',
                                 'message': 'estimated input exceeds the selected window'}}).encode()
    return _http_error(status, {}, '', body)


class OverflowRecoveryTests(unittest.TestCase):
    def run_session(self, failures, *, checkpoint=True):
        """failures: set of 1-based request numbers that the source rejects."""
        checkpoints, retries, sent = [], [], []
        options = dict(checkpoint_context=lambda: 'persisted task state',
                       checkpoint_listener=checkpoints.append) if checkpoint else {}
        with patch.object(providers, 'get_provider', return_value=record()), \
                patch.object(providers, 'get_key', return_value=''), \
                patch.object(transport, '_retry_listener', retries.append):
            session = transport.AgentSession('fixture', 'fixture-model',
                [{'role': 'user', 'content': 'start'}], tools=TOOLS, max_tokens=1000, **options)
            def send(item, path, payload, **kwargs):
                sent.append(copy.deepcopy(payload))
                if len(sent) in failures:
                    raise failures[len(sent)]
                return 'json', reply('chat_completions', len(sent) == 1)
            with patch.object(transport, '_request_with_retry', side_effect=send):
                session.step()
                try:
                    result = session.step([{'id': 'call-1', 'content': envelope('call-1', result='R' * 30000)}])
                except providers.MicuError as error:
                    result = error
        return result, checkpoints, retries, sent, session

    def test_overflow_rejection_compacts_once_and_resends(self):
        result, checkpoints, retries, sent, session = self.run_session({2: overflow()})
        self.assertEqual(result['text'], 'done')
        self.assertEqual(len(sent), 3)
        self.assertIn('R' * 30000, json.dumps(sent[1]))
        self.assertNotIn('R' * 30000, json.dumps(sent[2]))
        self.assertLess(len(json.dumps(sent[2])), len(json.dumps(sent[1])))
        self.assertEqual(len(checkpoints), 1)
        self.assertEqual(checkpoints[0]['trigger'], 'provider_overflow')
        self.assertEqual(checkpoints[0]['reason'], 'hard_budget')
        self.assertEqual(session.checkpoint_count, 1)
        self.assertEqual([event['code'] for event in retries], ['context_length'])

    def test_second_overflow_in_same_step_is_reported(self):
        result, checkpoints, _, sent, _ = self.run_session({2: overflow(), 3: overflow()})
        self.assertIsInstance(result, providers.MicuError)
        self.assertEqual(result.diagnostics['reason'], 'context_length')
        self.assertEqual(len(sent), 3)
        self.assertEqual(len(checkpoints), 1)

    def test_without_checkpoint_support_error_is_unchanged(self):
        result, checkpoints, _, sent, _ = self.run_session({2: overflow()}, checkpoint=False)
        self.assertIsInstance(result, providers.MicuError)
        self.assertEqual(len(sent), 2)
        self.assertEqual(checkpoints, [])

    def test_other_http_errors_and_server_errors_are_not_resent(self):
        other = _http_error(400, {}, '', json.dumps({'error': {'message': 'bad tool_call_id'}}).encode())
        for error in (other, overflow(500)):
            with self.subTest(code=error.code, status=error.http_status):
                result, checkpoints, _, sent, _ = self.run_session({2: error})
                self.assertIsInstance(result, providers.MicuError)
                self.assertEqual(len(sent), 2)
                self.assertEqual(checkpoints, [])


if __name__ == '__main__':
    unittest.main()
