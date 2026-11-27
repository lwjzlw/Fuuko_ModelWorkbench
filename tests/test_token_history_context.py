"""Token-window history selection; isolated synthetic stores, no model calls."""
import base64
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from store import Store
from token_estimation import estimate_text


class TokenHistoryContextTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='token-history-')
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.store = Store(root / 'data')
        self.project = self.store.add_project('Synthetic', root)
        self.chat = self.store.create_chat(self.project['id'], 'fixture', 'exact')
        recall = patch('long_memory.LongMemory.recall', return_value=[])
        recall.start()
        self.addCleanup(recall.stop)

    def message(self, role, text, status='complete'):
        return self.store.add_message(self.chat['id'], role, text, 'fixture', 'exact', status=status)

    def context(self, tokens, **kwargs):
        return self.store.build_context(self.chat['id'], 'fixture', 'exact',
                                        limit_chars=None, limit_tokens=tokens, **kwargs)

    def test_known_window_preserves_more_than_one_million_characters(self):
        originals = [('user', 'a' * 410000), ('assistant', 'b' * 410000), ('user', 'c' * 410000)]
        for role, text in originals:
            self.message(role, text)
        result = self.context(900000)
        self.assertEqual([(row['role'], row['content']) for row in result['messages']], originals)
        self.assertGreater(sum(len(row['content']) for row in result['messages']), 1000000)
        self.assertEqual(result['omitted_uncovered_messages'], 0)
        self.assertEqual(result['history_budget_mode'], 'tokens')

    def test_token_budget_is_authoritative_even_with_legacy_char_argument(self):
        self.message('user', 'a' * 30000)
        result = self.store.build_context(self.chat['id'], 'fixture', 'exact',
                                         limit_chars=20000, limit_tokens=30000)
        self.assertEqual(len(result['messages'][0]['content']), 30000)
        with self.assertRaisesRegex(ValueError, '最新完整消息'):
            self.store.build_context(self.chat['id'], 'fixture', 'exact', limit_chars=20000)

    def test_dense_history_selects_complete_recent_user_boundary(self):
        for index in range(8):
            self.message('user', f'USER{index} ' + '汉' * 1500)
            self.message('assistant', f'ANSWER{index} ' + '汉' * 1500)
        self.message('user', 'Latest request')
        result = self.context(9000)
        self.assertGreater(result['omitted_uncovered_messages'], 0)
        self.assertEqual(result['messages'][0]['role'], 'user')
        self.assertEqual(result['messages'][-1]['content'], 'Latest request')
        measured = estimate_text(result['system']) + estimate_text(result['turn_context'])
        measured += sum(estimate_text(json.dumps(row, ensure_ascii=False)) for row in result['messages'])
        self.assertLessEqual(measured, 9000)

    def test_native_trace_is_counted_instead_of_only_visible_reply(self):
        self.message('user', 'First task')
        reply = self.message('assistant', 'Done')
        self.store.save_native_state(reply['id'], {'provider': 'fixture', 'model': 'exact',
            'protocol': 'chat_completions', 'base_url': 'https://fixture.invalid',
            'trace': [{'role': 'assistant', 'content': '原始轨迹' * 10000}]})
        self.message('user', 'Continue')
        small = self.context(7000)
        large = self.context(100000)
        self.assertEqual(small['native_turns'], [])
        self.assertEqual(len(large['native_turns']), 1)
        self.assertEqual(large['messages'][large['native_turns'][0]['index']]['content'], 'Done')

    def test_saved_turn_note_uses_tokens_and_survives_when_it_fits(self):
        user = self.message('user', 'First task')
        reply = self.message('assistant', '', 'pending')
        note = '原始工作台引用' * 1500
        self.store.save_turn_note(reply['id'], user['id'], note)
        self.store.update_message(reply['id'], content='Done', status='complete')
        self.message('user', 'Continue')
        small, large = self.context(6000), self.context(30000)
        self.assertEqual([row['content'] for row in small['messages']], ['Continue'])
        self.assertEqual(large['messages'][0]['content'], note + 'First task')

    def test_image_cost_is_independent_of_tiny_base64_size(self):
        import attachments
        from request_budget import IMAGE_TOKEN_ESTIMATE
        raw = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aZ1sAAAAASUVORK5CYII=')
        image = attachments.create(self.store, self.project['id'], 'pixel.png', raw)
        user = self.message('user', 'Describe')
        self.store.attach_message(user['id'], [image['id']])
        with self.assertRaisesRegex(ValueError, '最新完整消息'):
            self.context(IMAGE_TOKEN_ESTIMATE)
        result = self.context(IMAGE_TOKEN_ESTIMATE + 10000)
        self.assertTrue(any(block['type'] == 'image' for block in result['messages'][0]['content']))

    def test_invalid_token_budgets_rejected_without_char_fallback(self):
        self.message('user', 'task')
        for invalid in (0, -1, True, 1.5):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, 'token'):
                self.context(invalid)

    def test_metrics_keep_only_budget_enums_and_numeric_limits(self):
        value = {'categories': {}, 'request_chars': 700000, 'input_token_estimate': 250000,
                 'input_token_limit': 968000, 'soft_input_token_limit': 822800,
                 'window_kind': 'total', 'budget_mode': 'tokens', 'request_char_limit': None,
                 'token_estimator': 'provider_usage_anchor_plus_estimated_delta'}
        clean = self.store._context_metrics(value)
        for key in ('input_token_limit', 'soft_input_token_limit', 'window_kind', 'budget_mode',
                    'request_char_limit', 'token_estimator'):
            self.assertEqual(clean[key], value[key])
        bad = self.store._context_metrics({**value, 'window_kind': 'PRIVATE', 'budget_mode': 'PRIVATE',
                                         'token_estimator': 'PRIVATE', 'input_token_limit': True})
        self.assertNotIn('PRIVATE', json.dumps(bad))
        self.assertIsNone(bad['input_token_limit'])


class TokenHandoffContextTests(unittest.TestCase):
    def setUp(self):
        from test_handoff_context import HandoffContextTests
        HandoffContextTests.setUp(self)

    def build(self, tokens):
        return self.store.build_context(self.chat['id'], 'fixture', 'exact', limit_chars=None,
                                        limit_tokens=tokens, handoff_fingerprint='fingerprint')

    def test_installed_handoff_and_uncovered_suffix_use_same_token_budget(self):
        result = self.build(20000)
        self.assertEqual(result['handoff_id'], self.record['id'])
        self.assertEqual(result['omitted_uncovered_messages'], 0)
        self.assertEqual(result['messages'][-1]['content'], self.latest['content'])

    def test_handoff_fallback_preserves_token_mode(self):
        actual = self.build(3000)
        expected = self.store.build_context(self.chat['id'], 'fixture', 'exact',
                                            limit_chars=None, limit_tokens=3000)
        self.assertEqual(actual, expected)
        self.assertEqual(actual['history_budget_mode'], 'tokens')
        self.assertIsNone(actual['handoff_id'])


if __name__ == '__main__':
    unittest.main()
