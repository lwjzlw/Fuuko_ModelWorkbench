"""Final wire token gates, including large text and transport resource limits."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers
import request_budget
import transport
from test_harness_transport import record, reply


class TokenRuntimeLimitsTests(unittest.TestCase):
    def test_large_known_window_does_not_stop_at_six_hundred_thousand_characters(self):
        for text in ('a' * 800000, '中' * 300000):
            with self.subTest(cjk=text[0] == '中'):
                payload = {'model': 'claude-opus-5-5', 'messages': [{'role': 'user', 'content': text}]}
                metrics = request_budget.check(payload, {}, 32000)
                self.assertLess(metrics['input_token_estimate'], 500000)
                self.assertEqual(metrics['token_estimator'], 'unicode_weighted_estimate')

    def test_more_than_two_million_characters_can_be_sent_within_token_window(self):
        # A large derived summary can contain substantial indentation/spacing.
        text = 'summary ' + ' ' * 2100000
        for protocol in ('anthropic', 'chat_completions', 'responses'):
            with self.subTest(protocol=protocol), \
                    patch.object(providers, 'get_provider', return_value=record(protocol)), \
                    patch.object(providers, 'get_key', return_value=''), \
                    patch.object(transport, '_request_with_retry', return_value=('json', reply(protocol))) as send:
                contexts = []
                session = transport.AgentSession('fixture', 'claude-opus-5-5',
                    [{'role': 'user', 'content': text}], max_tokens=32000, context_listener=contexts.append)
                self.assertEqual(session.step()['text'], 'done')
                self.assertEqual(send.call_count, 1)
                self.assertGreater(contexts[-1]['request_chars'], 2000000)
                self.assertLess(contexts[-1]['input_token_estimate'], contexts[-1]['input_token_limit'])
                self.assertIsNone(contexts[-1]['request_char_limit'])

    def test_message_resource_bound_counts_utf8_bytes_and_sums_blocks(self):
        metadata = providers.model_metadata('fixture')
        with patch.object(transport, 'MAX_MESSAGE_TEXT_BYTES', 12):
            accepted = transport._prepare_messages([{'role': 'user', 'content': '中' * 4}], 'anthropic', metadata)
            self.assertEqual(accepted[0]['content'], '中' * 4)
            for content in ('x' * 13, '中' * 5, [{'type': 'text', 'text': '中' * 3}, {'type': 'text', 'text': '中' * 2}]):
                with self.subTest(blocks=isinstance(content, list)), self.assertRaises(providers.MicuError) as caught:
                    transport._prepare_messages([{'role': 'user', 'content': content}], 'anthropic', metadata)
                self.assertEqual(caught.exception.code, 'message_size')


if __name__ == '__main__':
    unittest.main()
