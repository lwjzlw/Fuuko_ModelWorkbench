"""Bound real Store receipts accept both JSON layouts without changing evidence."""
from pathlib import Path
import copy
import hashlib
import json
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from context_state import STATE_FIELDS
from store import Store


class CompactQuoteStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-compact-quote-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        workspace = self.root / 'project'; workspace.mkdir()
        self.store = Store(self.root / 'data')
        project = self.store.add_project('Synthetic quote compatibility', workspace)
        self.chat = self.store.create_chat(project['id'], 'fixture', 'model')['id']
        self.user = self.store.add_message(self.chat, 'user', '{"path": "user-only.txt", "content": "two  spaces"}',
                                           provider='fixture', model='model')['id']
        self.answer = self.store.add_message(self.chat, 'assistant', '', provider='fixture', model='model', status='pending')['id']
        self.payload = {'ok': True, 'result': {'path': 'x.txt', 'content': 'VALUE two  spaces\nnext',
                                              'file_sha256': 'a' * 64, 'truncated': False, 'next_offset': None}}
        self.save_receipt(self.payload)

    def save_receipt(self, payload, name='read_file', arguments=None, identity='read1'):
        self.store.save_tools(self.answer, [{'name': name, 'arguments': arguments or {},
                              'call_id': identity, 'status': 'complete', 'result': copy.deepcopy(payload)}])

    def save_state(self, quote, *, call_id='read1', message_id=None, chat=None, provider='fixture', model='model'):
        state = {key: [] for key in STATE_FIELDS}
        source = {'message_id': message_id or self.answer, 'quote': quote}
        if call_id:
            source['call_id'] = call_id
        state['completed'] = [{'text': 'Observed synthetic result', 'sources': [source]}]
        return self.store.save_task_state(chat or self.chat, provider, model, state)

    def evidence(self, **changes):
        return self.store.get_history_evidence(self.chat, 'fixture', 'model', self.answer, 'read1', **changes)

    def test_compact_wire_fragment_is_accepted_without_rewriting_quote_or_history(self):
        before = self.evidence()
        self.assertIn('"path": "x.txt"', before['content'])
        self.assertNotIn('"path":"x.txt"', before['content'])
        saved = self.save_state('"path":"x.txt"')
        self.assertEqual(saved['completed'][0]['sources'][0]['quote'], '"path":"x.txt"')
        after = self.evidence(expected_sha256=before['source_sha256'])
        self.assertEqual(after, before)
        self.assertEqual(after['source_sha256'], hashlib.sha256(before['content'].encode('utf-8')).hexdigest())

    def test_original_spaced_json_fragment_and_old_hash_remain_valid(self):
        before = self.evidence()
        saved = self.save_state('"path": "x.txt"')
        self.assertEqual(saved['revision'], 1)
        self.assertEqual(self.evidence(expected_sha256=before['source_sha256']), before)

    def test_model_view_quote_bridging_omitted_metadata_keeps_canonical_hash(self):
        self.payload['result'] = {'path':'x.txt', 'requested_max_bytes':262144,
                                  'bytes_read':4, 'content':'fact'}
        self.save_receipt(self.payload)
        before = self.evidence()
        quote = '"path":"x.txt","content":"fact"'
        self.assertNotIn(quote, before['content'])
        saved = self.save_state(quote)
        self.assertEqual(saved['completed'][0]['sources'][0]['quote'], quote)
        self.assertEqual(self.evidence(expected_sha256=before['source_sha256']), before)
        self.save_receipt(self.payload, name='unrelated_plugin')
        with self.assertRaisesRegex(ValueError, '出处原文不在'):
            self.save_state(quote)

    def test_content_whitespace_cannot_be_normalized(self):
        for quote in ('VALUE two spaces', 'VALUEtwo  spaces', '"content":"VALUE two spaces\\nnext"'):
            with self.subTest(quote=quote), self.assertRaisesRegex(ValueError, '出处原文不在'):
                self.save_state(quote)
        self.assertEqual(self.store.get_task_state(self.chat, 'fixture', 'model')['revision'], 0)
        self.assertEqual(self.save_state('"content":"VALUE two  spaces\\nnext"')['revision'], 1)

    def test_user_json_does_not_gain_alternative_representation(self):
        with self.assertRaisesRegex(ValueError, '出处原文不在'):
            self.save_state('"path":"user-only.txt"', call_id='', message_id=self.user)
        saved = self.save_state('"path": "user-only.txt"', call_id='', message_id=self.user)
        self.assertEqual(saved['revision'], 1)

    def test_wrong_call_provider_model_message_and_chat_still_fail(self):
        other = self.store.create_chat(self.store.get_chat(self.chat)['project_id'], 'fixture', 'model')['id']
        for changes in ({'call_id': 'missing'}, {'provider': 'other'}, {'model': 'other'},
                        {'message_id': 'f' * 32}, {'chat': other}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.save_state('"path":"x.txt"', **changes)

    def test_quote_cannot_match_arguments_or_call_metadata(self):
        self.save_receipt(self.payload, arguments={'path': 'argument-only.txt'})
        for quote in ('"path":"argument-only.txt"', '"call_id":"read1"', '"name":"read_file"'):
            with self.subTest(quote=quote), self.assertRaisesRegex(ValueError, '出处原文不在'):
                self.save_state(quote)

    def test_todo_remains_rejected_even_if_json_layout_matches(self):
        self.save_receipt(self.payload, name='todo_write')
        with self.assertRaisesRegex(ValueError, '自报计划'):
            self.save_state('"path":"x.txt"')

    def test_plain_string_receipt_is_not_parsed_or_reformatted(self):
        self.save_receipt('{"path": "plain-string.txt"}')
        with self.assertRaisesRegex(ValueError, '出处原文不在'):
            self.save_state('"path":"plain-string.txt"')
        self.assertEqual(self.save_state('"path": "plain-string.txt"')['revision'], 1)

    def test_archived_result_preview_cannot_supply_a_different_quote(self):
        original = {'ok': True, 'result': {'content': 'ORIGINAL_ARCHIVE_CONTENT'}}
        reference = self.store.save_command_output(self.chat, 'fixture', 'model', self.answer, 'read1', original)
        projected = {'ok': True, 'truncated': True, 'full_result_evidence': reference,
                     'result': {'path': 'preview-only.txt'}, 'preview': 'PREVIEW_ONLY_CONTENT'}
        self.save_receipt(projected)
        before = self.evidence()
        self.assertIn('ORIGINAL_ARCHIVE_CONTENT', before['content'])
        self.assertNotIn('preview-only.txt', before['content'])
        with self.assertRaisesRegex(ValueError, '出处原文不在'):
            self.save_state('"path":"preview-only.txt"')
        self.assertEqual(self.save_state('ORIGINAL_ARCHIVE_CONTENT')['revision'], 1)
        self.assertEqual(self.evidence(expected_sha256=before['source_sha256']), before)

    def test_archived_command_preview_cannot_supply_a_different_quote(self):
        reference = self.store.save_command_output(self.chat, 'fixture', 'model', self.answer, 'read1',
                                                   {'stdout': 'ORIGINAL_COMMAND_OUTPUT', 'stderr': ''})
        payload = {'ok': True, 'result': {'stdout': 'PREVIEW_ONLY_OUTPUT', 'stderr': '', 'exit_code': 0,
                                         'output_evidence': reference}}
        self.save_receipt(payload, name='run_command')
        before = self.evidence()
        self.assertIn('ORIGINAL_COMMAND_OUTPUT', before['content'])
        with self.assertRaisesRegex(ValueError, '出处原文不在'):
            self.save_state('"stdout":"PREVIEW_ONLY_OUTPUT"')
        self.assertEqual(self.save_state('ORIGINAL_COMMAND_OUTPUT')['revision'], 1)
        self.assertEqual(self.evidence(expected_sha256=before['source_sha256']), before)


if __name__ == '__main__':
    unittest.main(verbosity=2)
