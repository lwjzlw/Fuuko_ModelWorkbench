"""Synthetic literal evidence lookup and source-consistency regressions."""
import hashlib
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
from tests.test_harness_context import native


class EvidenceFindTests(unittest.TestCase):
    def setUp(self):
        work = ROOT / 'work' / 'harness-v3-20261019' / 'context'
        work.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='evidence-find-synthetic-', dir=work)
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name); directory = root / 'project'; directory.mkdir()
        self.store = Store(root / 'data')
        self.project = self.store.add_project('Synthetic evidence lookup', directory)
        self.chat = self.store.create_chat(self.project['id'], 'fixture', 'model')['id']

    def message(self, text, *, role='assistant', chat=None, provider='fixture', model='model'):
        return self.store.add_message(chat or self.chat, role, text, provider=provider, model=model)

    def receipt(self, text, *, message=None, call_id='read1'):
        message = message or self.message('Visible assistant report')
        self.store.save_tools(message['id'], [{'name': 'read_file', 'arguments': {'path': 'synthetic.txt'},
            'call_id': call_id, 'status': 'complete', 'result': text}])
        return message

    def find(self, message, query, *, call_id='', **kwargs):
        return self.store.find_history_evidence(self.chat, 'fixture', 'model', message['id'], query, call_id, **kwargs)

    def test_find_unknown_middle_marker_then_read_exact_source_slice(self):
        source = 'a' * 41000 + '\nMIDDLE_MARKER: VX_7193_COMPLETED\n' + 'b' * 51000
        message = self.receipt(source)
        result = self.find(message, 'middle_marker', call_id='read1')
        self.assertEqual(result['match_count'], 1)
        self.assertIsNone(result['next_offset'])
        self.assertIs(result['truncated'], False)
        self.assertEqual(result['query_mode'], 'literal_case_insensitive')
        self.assertNotIn('query', result)
        self.assertIn('未命中不代表原始输出不存在', result['coverage_note'])
        match = result['matches'][0]
        self.assertEqual(match['match_offset'], source.index('MIDDLE_MARKER'))
        self.assertEqual(match['match_end'], source.index('MIDDLE_MARKER') + len('MIDDLE_MARKER'))
        self.assertEqual(match['offset'], match['match_offset'] - 160)
        self.assertEqual(match['end_offset'], match['match_end'] + 360)
        self.assertIn('VX_7193_COMPLETED', match['content'])
        self.assertEqual(match['read_arguments'], {'message_id': message['id'], 'call_id': 'read1',
            'offset': match['offset'], 'limit': match['end_offset'] - match['offset'],
            'expected_sha256': result['source_sha256']})
        page = self.store.get_history_evidence(self.chat, 'fixture', 'model', message['id'], 'read1',
            match['offset'], match['end_offset'] - match['offset'], expected_sha256=result['source_sha256'])
        self.assertEqual(page['content'], match['content'])
        self.assertEqual(page['source_sha256'], hashlib.sha256(source.encode('utf-8')).hexdigest())
        direct = self.store.get_history_evidence(self.chat, 'fixture', 'model', **match['read_arguments'])
        self.assertEqual(direct, page)

    def test_regex_metacharacters_are_literal_not_patterns(self):
        literal = r'[x].*(a)+?^$\d+'
        message = self.message('prefix ' + literal + ' suffix x anything a123', role='user')
        found = self.find(message, literal)
        self.assertEqual(found['match_count'], 1)
        self.assertEqual(found['matches'][0]['match_offset'], len('prefix '))
        self.assertEqual(found['matches'][0]['match_end'], len('prefix ' + literal))
        self.assertEqual(self.find(message, r'^prefix.*suffix$')['matches'], [])

    def test_unicode_case_insensitivity_retains_original_offsets_without_casefold(self):
        text = 'aaİß中文😀 iẞ STRASSE Straße ı END'
        message = self.message(text, role='user')
        cases = {
            '中文': [(text.index('中文'), text.index('中文') + 2)],
            '😀': [(text.index('😀'), text.index('😀') + 1)],
            'i': [(text.index('İ'), text.index('İ') + 1), (text.index('i'), text.index('i') + 1),
                  (text.index('ı'), text.index('ı') + 1)],
            'ß': [(text.index('ß'), text.index('ß') + 1), (text.index('ẞ'), text.index('ẞ') + 1),
                  (text.rindex('ß'), text.rindex('ß') + 1)],
            'ss': [(text.index('SS'), text.index('SS') + 2)],
        }
        for query, expected in cases.items():
            with self.subTest(query=query):
                result = self.find(message, query, max_matches=10)
                self.assertEqual([(item['match_offset'], item['match_end']) for item in result['matches']], expected)
                for match in result['matches']:
                    self.assertEqual(match['content'], text[match['offset']:match['end_offset']])
                    self.assertEqual(match['read_arguments']['call_id'], '')
                    page = self.store.get_history_evidence(self.chat, 'fixture', 'model', **match['read_arguments'])
                    self.assertEqual(page['content'], match['content'])
                    self.assertEqual(page['source_sha256'], result['source_sha256'])

    def test_dense_pagination_advances_by_match_end_without_skipping_context_overlap(self):
        message = self.message('X' * 23, role='user')
        offset, positions, digest = 0, [], ''
        while offset is not None:
            result = self.find(message, 'x', offset=offset, max_matches=5, expected_sha256=digest)
            digest = result['source_sha256']
            self.assertEqual(result['match_count'], len(result['matches']))
            self.assertEqual(result['offset'], offset)
            positions.extend(item['match_offset'] for item in result['matches'])
            if result['truncated']:
                self.assertEqual(result['next_offset'], result['matches'][-1]['match_end'])
            else: self.assertIsNone(result['next_offset'])
            offset = result['next_offset']
        self.assertEqual(positions, list(range(23)))
        huge = self.find(message, 'x', offset=10 ** 100)
        self.assertEqual(huge['matches'], [])
        self.assertEqual(huge['offset'], 10 ** 100)

    def test_no_call_search_is_body_and_index_only_not_all_receipt_contents(self):
        message = self.receipt('RESULT_ONLY_NEEDLE')
        self.assertEqual(self.find(message, 'RESULT_ONLY_NEEDLE')['matches'], [])
        self.assertEqual(self.find(message, 'read1')['match_count'], 1)
        self.assertEqual(self.find(message, 'read_file')['match_count'], 1)
        self.assertEqual(self.find(message, 'Visible assistant')['match_count'], 1)
        found = self.find(message, 'RESULT_ONLY_NEEDLE', call_id='read1')
        self.assertEqual(found['match_count'], 1)
        self.assertEqual(found['scope']['kind'], 'tool_result')
        self.assertEqual(self.find(message, 'read1')['scope']['kind'], 'message_and_tool_index')

    def test_read_arguments_use_original_source_not_current_find_receipt(self):
        source = 'x' * 2000 + ' VERIFIED_MIDDLE_SOURCE ' + 'y' * 2000
        message = self.receipt(source)
        found = self.find(message, 'verified_middle_source', call_id='read1')
        arguments = found['matches'][0]['read_arguments']
        self.store.save_tools(message['id'], [
            {'name': 'read_file', 'arguments': {}, 'call_id': 'read1', 'status': 'complete', 'result': source},
            {'name': 'history_evidence_find', 'arguments': {'message_id': message['id'], 'call_id': 'read1',
                'query': 'verified_middle_source'}, 'call_id': 'find1', 'status': 'complete',
                'result': {'ok': True, 'result': found}}])
        page = self.store.get_history_evidence(self.chat, 'fixture', 'model', **arguments)
        own_receipt = self.store.get_history_evidence(self.chat, 'fixture', 'model', message['id'], 'find1')
        self.assertIn('VERIFIED_MIDDLE_SOURCE', page['content'])
        self.assertIn('VERIFIED_MIDDLE_SOURCE', own_receipt['content'])
        self.assertNotEqual(page['source_sha256'], own_receipt['source_sha256'])
        self.assertEqual(arguments['call_id'], 'read1')
        self.assertEqual(arguments['expected_sha256'], page['source_sha256'])
        with self.assertRaisesRegex(ValueError, '原文已变化'):
            self.store.get_history_evidence(self.chat, 'fixture', 'model', **{**arguments, 'call_id': 'find1'})

    def test_index_read_arguments_keep_empty_call_id_and_roundtrip(self):
        message = self.receipt('RESULT_ONLY_NEEDLE')
        found = self.find(message, 'read_file')
        match = found['matches'][0]
        self.assertEqual(match['read_arguments']['call_id'], '')
        self.assertEqual(set(match['read_arguments']), {'message_id', 'call_id', 'offset', 'limit', 'expected_sha256'})
        page = self.store.get_history_evidence(self.chat, 'fixture', 'model', **match['read_arguments'])
        self.assertEqual(page['content'], match['content'])
        self.assertNotIn('RESULT_ONLY_NEEDLE', page['content'])

    def test_cross_chat_rejected_exact_tool_scope_and_shared_user_body(self):
        user = self.message('USER_BODY_SHARED_ACROSS_MODEL', role='user')
        found = self.store.find_history_evidence(self.chat, 'different', 'other', user['id'], 'user_body_shared')
        self.assertEqual(found['match_count'], 1)
        message = self.receipt('PRIVATE_SCOPE_TOOL_VALUE')
        other_chat = self.store.create_chat(self.project['id'], 'fixture', 'model')['id']
        with self.assertRaises(ValueError):
            self.store.find_history_evidence(other_chat, 'fixture', 'model', message['id'], 'VALUE', 'read1')
        for provider, model in (('different', 'model'), ('fixture', 'other')):
            with self.subTest(provider=provider, model=model), self.assertRaises(ValueError):
                self.store.find_history_evidence(self.chat, provider, model, message['id'], 'VALUE', 'read1')
            self.assertEqual(self.store.find_history_evidence(self.chat, provider, model, message['id'], 'read1')['matches'], [])

    def test_redaction_and_private_native_data_exclusion_for_three_protocols(self):
        secret = 'sk-SYNTHETICNOTAREALKEY1234567890'
        for protocol in ('chat_completions', 'anthropic', 'responses'):
            with self.subTest(protocol=protocol):
                message = self.message('Public visible final text')
                self.store.save_native_state(message['id'], native(protocol, 'VISIBLE_MARKER ' + secret + ' SOURCE_END'))
                found = self.find(message, 'visible_marker', call_id='c1')
                self.assertEqual(found['match_count'], 1)
                self.assertNotIn(secret, json.dumps(found, ensure_ascii=False))
                self.assertIn('[疑似凭据已隐藏]', found['matches'][0]['content'])
                for query in (secret, 'PRIVATE_REASONING', 'OPAQUE_SIGNATURE', 'OPAQUE_ENCRYPTED', 'OPAQUE_REDACTED'):
                    self.assertEqual(self.find(message, query, call_id='c1')['matches'], [])
                    self.assertEqual(self.find(message, query)['matches'], [])
                page = self.store.get_history_evidence(self.chat, 'fixture', 'model', message['id'], 'c1')
                self.assertEqual(found['source_sha256'], page['source_sha256'])
                self.assertEqual(found['source_sha256'], hashlib.sha256(page['content'].encode('utf-8')).hexdigest())

    def test_pending_receipt_rejected_and_legacy_truncation_can_use_native_tail(self):
        message = self.message('Visible report')
        self.store.save_tools(message['id'], [{'name': 'read_file', 'arguments': {}, 'call_id': 'c1', 'status': 'running'}])
        with self.assertRaises(ValueError): self.find(message, 'anything', call_id='c1')
        self.assertEqual(self.find(message, 'c1')['match_count'], 1)
        source = 'x' * 70000 + ' NATIVE_TAIL_NEEDLE'
        self.store.save_native_state(message['id'], native('chat_completions', source))
        self.store.save_tools(message['id'], [{'name': 'read_file', 'arguments': {}, 'call_id': 'c1',
            'status': 'complete', 'result': source[:50000] + '\n[已截断]'}])
        found = self.find(message, 'NATIVE_TAIL_NEEDLE', call_id='c1')
        self.assertEqual(found['match_count'], 1)
        self.assertEqual(found['total_chars'], len(source))
        self.assertEqual(found['source_sha256'], hashlib.sha256(source.encode('utf-8')).hexdigest())

    def test_hash_change_rejects_search_and_read_pagination_without_echoing_source(self):
        message = self.message('FIRST MARKER and second MARKER', role='user')
        first = self.find(message, 'marker', max_matches=1)
        self.store.update_message(message['id'], content='CHANGED MARKER and second MARKER')
        with self.assertRaisesRegex(ValueError, '原文已变化'):
            self.find(message, 'marker', offset=first['next_offset'], expected_sha256=first['source_sha256'])
        with self.assertRaisesRegex(ValueError, '原文已变化'):
            self.store.get_history_evidence(self.chat, 'fixture', 'model', message['id'], expected_sha256=first['source_sha256'])
        with self.assertRaisesRegex(ValueError, '原文已变化'):
            self.store.get_history_evidence(self.chat, 'fixture', 'model', **first['matches'][0]['read_arguments'])
        fresh = self.find(message, 'marker')
        self.assertNotEqual(fresh['source_sha256'], first['source_sha256'])
        page = self.store.get_history_evidence(self.chat, 'fixture', 'model', message['id'])
        self.assertEqual(fresh['source_sha256'], page['source_sha256'])

    def test_invalid_parameters_fail_before_any_database_read_or_mutation(self):
        message = self.message('Unchanged source MARKER', role='user')
        queries = ('', '   ', '\t\n', '\x00', 'x' * 201, None, True)
        invalid = [{'query': query} for query in queries]
        invalid += [{'offset': value} for value in (-1, True, 1.2, '0')]
        invalid += [{'max_matches': value} for value in (0, 11, True, 1.2, '5')]
        invalid += [{'call_id': value} for value in (None, '\x00', 'x' * 301)]
        invalid += [{'expected_sha256': value} for value in (None, True, 'A' * 64, 'g' * 64, 'a' * 63)]
        with patch.object(self.store, '_connection', side_effect=AssertionError('Invalid parameter touched the database')):
            for arguments in invalid:
                params = {'query': 'marker', **arguments}
                with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                    self.store.find_history_evidence(self.chat, 'fixture', 'model', message['id'], **params)
            for digest in (None, True, 'A' * 64, 'g' * 64, 'a' * 63):
                with self.subTest(digest=digest), self.assertRaises(ValueError):
                    self.store.get_history_evidence(self.chat, 'fixture', 'model', message['id'], expected_sha256=digest)
        self.assertEqual(self.find(message, 'MARKER')['match_count'], 1)

    def test_largest_snippets_remain_bounded_even_with_json_escaping(self):
        query = '\x01' * 200
        source = ('\x02' * 600 + query + '\x03' * 600) * 12
        message = self.message(source, role='user')
        found = self.find(message, query, max_matches=10)
        self.assertEqual(found['match_count'], 10)
        self.assertIs(found['truncated'], True)
        self.assertTrue(all(len(match['content']) == 720 for match in found['matches']))
        self.assertLess(len(json.dumps(found, ensure_ascii=False)), 50000)
        self.assertTrue(all(match['match_end'] - match['match_offset'] == 200 for match in found['matches']))


if __name__ == '__main__': unittest.main(verbosity=2)
