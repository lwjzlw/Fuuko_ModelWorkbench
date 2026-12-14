"""Runtime checkpoints follow the selected exact model token window."""
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers
import request_budget
import transport
from test_harness_checkpoint import envelope
from test_harness_transport import record, reply, TOOLS


class RuntimeContextBudgetTests(unittest.TestCase):
    def service(self, item, model):
        service = transport._WorkbenchSessionServices()
        with patch.object(providers, 'get_provider', return_value=item):
            effective = service.resolve_provider('fixture', model)
        return service, effective

    def pressure(self, service, item, chars, considered=0):
        return service.should_consider({'request_chars': chars, 'input_token_estimate': chars},
                                       item, 1024, considered)

    def test_selected_model_controls_automatic_budget_not_source_default(self):
        source = {**record('anthropic'), 'model': 'unknown-default', 'context_chars': 0,
                  'context_window_tokens': 0}
        service, item = self.service(source, 'claude-opus-5-5')
        self.assertEqual(item['model'], 'unknown-default')
        boundary = ((1000000 - 1024) * 85 + 99) // 100
        self.assertFalse(self.pressure(service, item, boundary - 1))
        self.assertTrue(self.pressure(service, item, boundary))
        source['model'] = 'claude-opus-5-5'
        service, item = self.service(source, 'unknown-selected')
        # An unregistered selected model gets the long-context assumption (2026-12-06).
        assumed = ((providers.ASSUMED_CONTEXT_WINDOW_TOKENS - 1024) * 85 + 99) // 100
        self.assertFalse(self.pressure(service, item, assumed - 1))
        self.assertTrue(self.pressure(service, item, assumed))

    def test_exact_model_character_override_controls_runtime_threshold(self):
        source = {**record('anthropic'), 'context_chars': 150000,
                  'model_overrides': {'selected-model': {'context_chars': 80000}}}
        service, item = self.service(source, 'selected-model')
        self.assertFalse(self.pressure(service, item, 67999))
        self.assertTrue(self.pressure(service, item, 68000))

    def test_unknown_model_explicit_fallback_has_no_uniform_character_ceiling(self):
        service, item = self.service({**record('anthropic'), 'context_chars': 1000000}, 'selected-model')
        self.assertFalse(self.pressure(service, item, 849999))
        self.assertTrue(self.pressure(service, item, 850000))
        self.assertIsNone(service.request_char_limit())

    def test_growth_hysteresis_tracks_effective_soft_budget(self):
        service, item = self.service({**record('anthropic'), 'context_chars': 100000}, 'selected-model')
        self.assertFalse(self.pressure(service, item, 94999, 85000))
        self.assertTrue(self.pressure(service, item, 95000, 85000))

    def test_soft_budget_does_not_become_a_new_hard_rejection(self):
        service, item = self.service({**record('anthropic'), 'context_chars': 20000,
                                     'context_window_tokens': 0}, 'selected-model')
        metrics = {'request_chars': 550000, 'input_token_estimate': 550000}
        self.assertEqual(service.check_budget(metrics, item, 1024), metrics)
        self.assertEqual(service.check_budget({**metrics, 'request_chars': 2000000}, item, 1024)['request_chars'], 2000000)

    def test_known_large_window_ignores_legacy_chars_and_reports_token_limits(self):
        service, item = self.service({**record('anthropic'), 'context_chars': 20000}, 'claude-opus-5-5')
        metrics = {'request_chars': 1600000, 'input_token_estimate': 800000}
        self.assertEqual(service.check_budget(metrics, item, 32000), metrics)
        self.assertFalse(service.should_consider(metrics, item, 32000, 0))
        limits = service.context_limits(item, 32000)
        self.assertEqual(limits['input_token_limit'], 968000)
        self.assertEqual(limits['soft_input_token_limit'], 822800)
        self.assertIsNone(limits['request_char_limit'])
        self.assertEqual(limits['budget_mode'], 'tokens')

    def test_input_only_window_never_deducts_output_twice(self):
        service, item = self.service(record('chat_completions'), 'gemini-3.1-pro-preview')
        limit = 1048576
        service.check_budget({'request_chars': 3000000, 'input_token_estimate': limit}, item, 32000)
        with self.assertRaises(providers.MicuError):
            service.check_budget({'request_chars': 3000000, 'input_token_estimate': limit + 1}, item, 32000)
        self.assertEqual(service.context_limits(item, 32000)['input_token_limit'], limit)

    def test_three_protocols_checkpoint_by_token_pressure(self):
        for protocol in ('anthropic', 'chat_completions', 'responses'):
            with self.subTest(protocol=protocol):
                source = {**record(protocol), 'context_chars': 20000, 'context_window_tokens': 9000}
                checkpoints, payloads = [], []
                with patch.object(providers, 'get_provider', return_value=source), \
                        patch.object(providers, 'get_key', return_value=''):
                    session = transport.AgentSession('fixture', 'fixture-model',
                        [{'role': 'user', 'content': 'Preserve evidence and continue.'}], tools=TOOLS, max_tokens=1000,
                        checkpoint_context=lambda: 'persisted synthetic task state',
                        checkpoint_listener=checkpoints.append)
                    def send(item, path, payload, **kwargs):
                        payloads.append(copy.deepcopy(payload))
                        return 'json', reply(protocol, len(payloads) == 1)
                    with patch.object(transport, '_request_with_retry', side_effect=send):
                        session.step()
                        result = session.step([{'id': 'call-1',
                            'content': envelope('call-1', result='R' * 22000)}])
                self.assertEqual(result['text'], 'done')
                self.assertEqual(len(payloads), 2)
                self.assertEqual(len(checkpoints), 1)
                self.assertEqual(checkpoints[0]['reason'], 'soft_budget')
                self.assertGreater(checkpoints[0]['gain_tokens'], 1024)
                self.assertNotIn('R' * 20000, json.dumps(payloads[-1]))
                self.assertIn('R' * 20000, json.dumps(session.history))


if __name__ == '__main__':
    unittest.main()
