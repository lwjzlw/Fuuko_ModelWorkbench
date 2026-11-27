"""Provider-usage anchored token estimate (after dsh-token-meter); synthetic only."""
import copy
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
from test_harness_transport import reply, TOOLS


def record(window):
    return providers.normalize({'id': 'fixture', 'label': 'Fixture', 'protocol': 'chat_completions',
        'base_url': 'https://fixture.invalid', 'model': 'fixture-model', 'retry_count': 0,
        'context_window_tokens': window})


class AnchorMathTests(unittest.TestCase):
    def test_growth_adds_delta_and_shrink_drops_anchor(self):
        anchor = {'conservative': 40000, 'input_tokens': 10000}
        grown = request_budget.anchored({'request_chars': 1, 'input_token_estimate': 46000}, anchor)
        self.assertEqual(grown['input_token_estimate'], 16000)
        self.assertEqual(grown['conservative_token_estimate'], 46000)
        self.assertEqual(grown['token_estimator'], request_budget.USAGE_ANCHOR_ESTIMATOR)
        shrunk = request_budget.anchored({'request_chars': 1, 'input_token_estimate': 20000}, anchor)
        self.assertEqual(shrunk['input_token_estimate'], 20000)
        plain = {'request_chars': 1, 'input_token_estimate': 7}
        self.assertIs(request_budget.anchored(plain, None), plain)

    def test_anchor_requires_positive_integer_counts(self):
        metrics = {'input_token_estimate': 100}
        self.assertIsNone(request_budget.usage_anchor(metrics, {'input_tokens': None}))
        self.assertIsNone(request_budget.usage_anchor(metrics, {'input_tokens': 0}))
        self.assertIsNone(request_budget.usage_anchor(metrics, {'input_tokens': True}))
        self.assertEqual(request_budget.usage_anchor(metrics, {'input_tokens': 30}),
                         {'conservative': 100, 'input_tokens': 30})


class SessionAnchorTests(unittest.TestCase):
    def run_session(self, usage):
        contexts, checkpoints = [], []
        with patch.object(providers, 'get_provider', return_value=record(50000)), \
                patch.object(providers, 'get_key', return_value=''):
            session = transport.AgentSession('fixture', 'fixture-model',
                [{'role': 'user', 'content': 'x' * 40000}], tools=TOOLS, max_tokens=1000,
                checkpoint_context=lambda: 'persisted task state', checkpoint_listener=checkpoints.append,
                context_listener=contexts.append)
            sent = []
            def send(item, path, payload, **kwargs):
                sent.append(copy.deepcopy(payload))
                answer = reply('chat_completions', len(sent) == 1)
                if usage is not None:
                    answer['usage'] = {'prompt_tokens': usage(len(sent)), 'completion_tokens': 5}
                return 'json', answer
            with patch.object(transport, '_request_with_retry', side_effect=send):
                session.step()
                result = session.step([{'id': 'call-1', 'content': envelope('call-1', result='R' * 6000)}])
        self.assertEqual(result['text'], 'done')
        return contexts, checkpoints, sent

    def test_reported_usage_keeps_history_from_premature_checkpoint(self):
        contexts, checkpoints, sent = self.run_session(lambda n: 10000)
        second = contexts[-1]
        # Real usage replaces the earlier request's estimate; only the newly
        # appended content uses the estimator's current language-aware weights.
        first_estimate = request_budget.measure(sent[0])['input_token_estimate']
        second_estimate = request_budget.measure(sent[1])['input_token_estimate']
        self.assertEqual(second['input_token_estimate'], 10000 + second_estimate - first_estimate)
        self.assertLess(second['input_token_estimate'], second_estimate)
        self.assertEqual(checkpoints, [])
        self.assertFalse(second['checkpoint'])
        self.assertIn('R' * 6000, str(sent[-1]))

    def test_without_usage_estimate_stays_conservative(self):
        contexts, _, sent = self.run_session(None)
        self.assertEqual(contexts[-1]['input_token_estimate'], request_budget.measure(sent[-1])['input_token_estimate'])
        self.assertEqual(contexts[-1]['token_estimator'], 'unicode_weighted_estimate')

    def test_implausible_usage_is_ignored(self):
        # A gateway reporting only a tiny uncached tail must not shrink the budget.
        contexts, _, sent = self.run_session(lambda n: 100)
        self.assertEqual(contexts[-1]['input_token_estimate'], request_budget.measure(sent[-1])['input_token_estimate'])
        self.assertEqual(contexts[-1]['token_estimator'], 'unicode_weighted_estimate')

    def test_hard_budget_still_enforced_for_new_content(self):
        with patch.object(providers, 'get_provider', return_value=record(12000)), \
                patch.object(providers, 'get_key', return_value=''):
            session = transport.AgentSession('fixture', 'fixture-model',
                [{'role': 'user', 'content': 'x' * 12000}], tools=TOOLS, max_tokens=1000)
            calls = []
            def send(item, path, payload, **kwargs):
                calls.append(1)
                answer = reply('chat_completions', True)
                answer['usage'] = {'prompt_tokens': 3000, 'completion_tokens': 5}
                return 'json', answer
            with patch.object(transport, '_request_with_retry', side_effect=send):
                session.step()
                with self.assertRaises(providers.MicuError) as caught:
                    session.step([{'id': 'call-1', 'content': envelope('call-1', result='R' * 40000)}])
        self.assertEqual(caught.exception.code, 'context_budget')
        self.assertEqual(len(calls), 1)


if __name__ == '__main__':
    unittest.main()
