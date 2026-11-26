"""Wire formatting preserves tool data and the existing truncation boundary."""
import copy
import json
import unittest

from worker import render_tool_payload


class CompactToolRenderTests(unittest.TestCase):
    def test_rules_code_and_unknown_fields_keep_their_exact_values(self):
        payload = {'ok': False, 'result': {'path': 'C:/with  spaces/甲.txt',
                   'content': 'A, B\n  indent\t😀', 'future_extension': {'flags': [False, 0, None]},
                   'exit_code': 7, 'running': False, 'cancelled': True,
                   'applicable_rules': [{'content': 'RULE  unchanged\n', 'truncated': False}]},
                   'error': {'code': 'fixture', 'message': 'two  spaces : , \\ "'},
                   'evidence': {'message_id': 'm' * 32, 'call_id': 'rule-page'}}
        before = copy.deepcopy(payload)
        self.assertEqual(json.loads(render_tool_payload(payload)), payload)
        self.assertEqual(payload, before)

    def test_complete_result_fits_without_formatting_padding(self):
        payload = {'ok': True, 'result': {'items': [{'value': 1, 'more': False}] * 5500},
                   'evidence': {'message_id': 'm' * 32, 'call_id': 'directory'}}
        self.assertGreater(len(json.dumps(payload, ensure_ascii=False)), 150000)
        invalidated = []
        rendered = render_tool_payload(payload, on_truncate=lambda: invalidated.append(True))
        self.assertEqual(json.loads(rendered), payload)
        self.assertLessEqual(len(rendered), 150000)
        self.assertEqual(invalidated, [])

    def test_escaped_overflow_keeps_reference_and_invalidates_once(self):
        for body in ('\\' * 170000, '"' * 170000, '\x01' * 100000, '\n\t"\\' * 90000):
            with self.subTest(prefix=repr(body[:8])):
                payload = {'ok': False, 'result': {'content': body},
                           'evidence': {'message_id': 'm' * 32, 'call_id': 'escaped'}}
                before = copy.deepcopy(payload)
                invalidated = []
                rendered = render_tool_payload(payload, on_truncate=lambda: invalidated.append(True))
                parsed = json.loads(rendered)
                self.assertLessEqual(len(rendered), 150000)
                self.assertFalse(parsed['ok'])
                self.assertTrue(parsed['truncated'])
                self.assertEqual(parsed['evidence'], payload['evidence'])
                self.assertEqual(len(invalidated), 1)
                self.assertEqual(payload, before)
