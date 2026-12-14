"""Proactive checkpoint safety and hysteresis, three protocols, synthetic only."""
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import checkpoint_policy
import auto_handoff
import providers
import request_budget
from harness_eval import SyntheticTokenWindow
import transport
from test_harness_checkpoint import envelope
from test_harness_transport import record, reply, TOOLS


class CheckpointPolicyTests(unittest.TestCase):
    def test_token_threshold_matches_pre_send_after_output_reservation(self):
        for output in (0, 1000, 20000, 99000):
            available = 100000 - output
            for estimate in (max(0, available * 85 // 100 - 1), available * 85 // 100,
                             available * 85 // 100 + 1):
                with self.subTest(output=output, estimate=estimate):
                    before = auto_handoff.decide(input_chars=100, context_chars=500000,
                        input_token_estimate=estimate, context_window_tokens=100000, output_tokens=output)
                    during = checkpoint_policy.should_consider({'request_chars': 100, 'input_token_estimate': estimate},
                        {'context_window_tokens': 100000}, output, 500000)
                    self.assertEqual(during, before['needed'])

    def test_impossible_output_reservation_considers_recovery(self):
        for output in (100000, 100001):
            with self.subTest(output=output):
                self.assertTrue(checkpoint_policy.should_consider(
                    {'request_chars': 0, 'input_token_estimate': 0},
                    {'context_window_tokens': 100000}, output, 500000))

    def test_soft_threshold_gain_and_regrowth(self):
        metrics = {'request_chars': 85000, 'input_token_estimate': 85000}
        # Character mode needs a configured context_chars since 2026-12-06.
        chars = {'context_chars': 100000}
        self.assertTrue(checkpoint_policy.should_consider(metrics, chars, 1000, 100000))
        self.assertFalse(checkpoint_policy.should_consider(metrics, chars, 1000, 100000, 80000))
        self.assertTrue(checkpoint_policy.should_consider(metrics, chars, 1000, 100000, 75000))
        # No window and no characters: the long-context assumption, counted in tokens.
        soft = ((providers.ASSUMED_CONTEXT_WINDOW_TOKENS - 1000) * 85 + 99) // 100
        self.assertFalse(checkpoint_policy.should_consider({'request_chars': 0, 'input_token_estimate': soft - 1}, {}, 1000))
        self.assertTrue(checkpoint_policy.should_consider({'request_chars': 0, 'input_token_estimate': soft}, {}, 1000))
        self.assertFalse(checkpoint_policy.worth_replacing(metrics, {'request_chars': 70000, 'input_token_estimate': 82000}))
        self.assertTrue(checkpoint_policy.worth_replacing(metrics, {'request_chars': 85000, 'input_token_estimate': 70000}))
        self.assertTrue(checkpoint_policy.should_consider({'request_chars':10000,'input_token_estimate':85000},
            {'context_window_tokens':100000}, 1000, 600000))
        self.assertTrue(checkpoint_policy.should_consider({'request_chars':30000,'input_token_estimate':90000},
            {'context_window_tokens':100000}, 1000, 600000, 25000))

    def session(self, protocol, checkpoints):
        return transport.AgentSession('fixture', 'fixture-model', [{'role':'user','content':'original user'}],
            tools=TOOLS, checkpoint_context=lambda: 'persisted task state', checkpoint_listener=checkpoints.append)

    def test_three_protocols_proactive_checkpoint_preserves_archive_and_note(self):
        for protocol in ('chat_completions', 'anthropic', 'responses'):
            with self.subTest(protocol=protocol), patch.object(providers, 'get_provider', return_value=record(protocol)), \
                    patch.object(providers, 'get_key', return_value=''), SyntheticTokenWindow(20000):
                checkpoints, payloads = [], []
                session = self.session(protocol, checkpoints)
                def send(item, path, payload, **kwargs):
                    payloads.append(copy.deepcopy(payload))
                    return 'json', reply(protocol, len(payloads) == 1)
                with patch.object(transport, '_request_with_retry', side_effect=send):
                    session.step()
                    original = copy.deepcopy(session.history)
                    result = session.step([{'id':'call-1', 'content':envelope('call-1', result='R'*52000)}],
                                          user_notes=['exact latest user instruction'])
                self.assertEqual(result['text'], 'done')
                self.assertEqual(session.history[:len(original)], original)
                self.assertEqual(len(checkpoints), 1)
                self.assertEqual(checkpoints[0]['reason'], 'soft_budget')
                self.assertLess(checkpoints[0]['request_chars_before'], 60000)
                self.assertGreater(checkpoints[0]['gain_chars'], 4096)
                self.assertIn('exact latest user instruction', json.dumps(payloads[-1]))
                self.assertIn('R'*50000, json.dumps(session.history))
                self.assertNotIn('R'*50000, json.dumps(payloads[-1]))
                self.assertFalse(session.export_native_state()['replayable'])

    def test_hard_budget_ignores_hysteresis_and_requires_saved_evidence(self):
        with patch.object(providers, 'get_provider', return_value=record('anthropic')), \
                patch.object(providers, 'get_key', return_value=''), SyntheticTokenWindow(3333):
            checkpoints = []
            session = self.session('anthropic', checkpoints)
            session._checkpoint_considered_size = 10**9
            with patch.object(transport, '_request_with_retry', side_effect=[('json', reply('anthropic', True)), ('json', reply('anthropic'))]):
                session.step()
                session.step([{'id':'call-1', 'content':envelope('call-1', result='R'*52000)}])
            self.assertEqual(checkpoints[0]['reason'], 'hard_budget')
            session = self.session('anthropic', [])
            with patch.object(transport, '_request_with_retry', return_value=('json', reply('anthropic', True))) as send:
                session.step()
                with self.assertRaises(providers.MicuError) as caught:
                    session.step([{'id':'call-1', 'content':'R'*52000}])
                self.assertEqual(caught.exception.code, 'context_budget')
                self.assertEqual(send.call_count, 1)

    def test_required_invalidation_callback_failure_prevents_send(self):
        with patch.object(providers, 'get_provider', return_value=record('anthropic')), \
                patch.object(providers, 'get_key', return_value=''), SyntheticTokenWindow(20000):
            session = self.session('anthropic', [])
            session.checkpoint_listener = lambda _: (_ for _ in ()).throw(RuntimeError('invalidation failed'))
            with patch.object(transport, '_request_with_retry', return_value=('json', reply('anthropic', True))) as send:
                session.step()
                with self.assertRaisesRegex(RuntimeError, 'invalidation failed'):
                    session.step([{'id':'call-1','content':envelope('call-1', result='R'*52000)}])
                self.assertEqual(send.call_count, 1)

    def test_soft_failure_preserves_uncompressed_valid_request(self):
        with patch.object(providers, 'get_provider', return_value=record('anthropic')), \
                patch.object(providers, 'get_key', return_value=''), SyntheticTokenWindow(20000):
            session = self.session('anthropic', [])
            with patch.object(transport, '_request_with_retry', side_effect=[('json', reply('anthropic', True)),
                    ('json', reply('anthropic'))]) as send:
                session.step()
                # Valid protocol tool result, but no persisted evidence envelope:
                # optional compression must retain it verbatim, never omit it.
                session.step([{'id':'call-1', 'content':'R'*52000}])
                self.assertIn('R'*52000, json.dumps(send.call_args.args[2]))
                self.assertEqual(session.checkpoint_count, 0)


if __name__ == '__main__': unittest.main()
