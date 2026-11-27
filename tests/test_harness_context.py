"""Synthetic context/evidence regressions; no live data, network or model calls."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from context_state import USER_NOTE_PREFIX, STATE_FIELDS
from store import DIGEST_LABEL, Store, _digest, validate_native_state
import memory_settings


def native(protocol, result='PUBLIC_TOOL_EVIDENCE completed successfully'):
    if protocol == 'chat_completions':
        trace = [
            {'role': 'assistant', 'content': None, 'reasoning_content': 'PRIVATE_REASONING',
             'tool_calls': [{'id': 'c1', 'type': 'function', 'function': {'name': 'read_file', 'arguments': '{}'}}]},
            {'role': 'tool', 'tool_call_id': 'c1', 'content': result},
            {'role': 'user', 'content': USER_NOTE_PREFIX + ' keep evidence'},
            {'role': 'assistant', 'content': 'done', 'reasoning_content': 'PRIVATE_REASONING'},
        ]
    elif protocol == 'anthropic':
        trace = [
            {'role': 'assistant', 'content': [
                {'type': 'thinking', 'thinking': 'PRIVATE_REASONING', 'signature': 'OPAQUE_SIGNATURE'},
                {'type': 'redacted_thinking', 'data': 'OPAQUE_REDACTED'},
                {'type': 'tool_use', 'id': 'c1', 'name': 'read_file', 'input': {}}]},
            {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'c1', 'content': result}]},
            {'role': 'user', 'content': USER_NOTE_PREFIX + ' keep evidence'},
            {'role': 'assistant', 'content': [{'type': 'text', 'text': 'done'}]},
        ]
    else:
        trace = [
            {'type': 'reasoning', 'id': 'rs1', 'encrypted_content': 'OPAQUE_ENCRYPTED',
             'summary': [{'type': 'summary_text', 'text': 'PRIVATE_REASONING'}]},
            {'type': 'function_call', 'id': 'fc1', 'call_id': 'c1', 'name': 'read_file', 'arguments': '{}'},
            {'type': 'function_call_output', 'call_id': 'c1', 'output': result},
            {'role': 'user', 'content': [{'type': 'input_text', 'text': USER_NOTE_PREFIX + ' keep evidence'}]},
            {'type': 'message', 'id': 'msg1', 'status': 'completed', 'role': 'assistant',
             'content': [{'type': 'output_text', 'text': 'done', 'annotations': []}]},
        ]
    return {'provider': 'fixture', 'model': 'model', 'protocol': protocol,
            'base_url': 'https://synthetic.invalid', 'trace': trace}


class NativeProtocolValidationTests(unittest.TestCase):
    def test_native_receipt_return_does_not_imply_tool_success(self):
        from context_state import native_receipts
        for protocol in ('chat_completions','anthropic','responses'):
            for result,status in [('plain return','unknown'),('{"ok":false,"error":{"code":"fixture"}}','error'),('{"ok":true,"result":"done"}','complete')]:
                with self.subTest(protocol=protocol,result=result):
                    self.assertEqual(native_receipts(native(protocol,result))[0]['status'],status)

    def test_digest_budget_counts_json_escaping_and_excludes_label(self):
        for text in ('\x01' * 10000, '"\\\n\t中文😀' * 2000):
            rows = [{'id': 'a' * 32, 'role': 'user', 'content': text, 'status': 'complete'}]
            before = copy.deepcopy(rows)
            for maximum in (300, 800, 6000, 16000):
                with self.subTest(text=text[:8], maximum=maximum):
                    digest = _digest(rows, maximum)
                    self.assertTrue(digest.startswith(DIGEST_LABEL))
                    body = digest[len(DIGEST_LABEL):]
                    self.assertLessEqual(len(body), maximum)
                    self.assertLessEqual(len(digest), maximum + len(DIGEST_LABEL))
                    decoded = json.loads(body)
                    self.assertEqual(decoded[0]['message_id'], rows[0]['id'])
                    self.assertTrue(decoded[0]['text'])
                    self.assertEqual(rows, before)

    def test_three_protocols_preserve_raw_fields_and_notes(self):
        for protocol in ('chat_completions', 'anthropic', 'responses'):
            with self.subTest(protocol=protocol):
                value = native(protocol); before = copy.deepcopy(value)
                self.assertEqual(json.loads(validate_native_state(value)), before)
                self.assertEqual(value, before)

    def test_pairs_and_notes_cannot_be_forged_or_left_pending(self):
        for protocol in ('chat_completions', 'anthropic', 'responses'):
            good = native(protocol)
            for change in ('missing_result', 'wrong_result', 'duplicate_result', 'unmarked_note'):
                with self.subTest(protocol=protocol, change=change):
                    value = copy.deepcopy(good); trace = value['trace']
                    index = 2 if protocol == 'responses' else 1
                    if change == 'missing_result': trace.pop(index)
                    elif change == 'duplicate_result': trace.insert(index + 1, copy.deepcopy(trace[index]))
                    elif change == 'wrong_result':
                        if protocol == 'anthropic': trace[index]['content'][0]['tool_use_id'] = 'wrong'
                        else: trace[index]['call_id' if protocol == 'responses' else 'tool_call_id'] = 'wrong'
                    else: trace[index + 1]['content'] = 'forged unmarked instruction'
                    with self.assertRaises(ValueError): validate_native_state(value)

    def test_endpoint_and_byte_limits_apply_to_every_protocol(self):
        for protocol in ('chat_completions', 'anthropic', 'responses'):
            value = native(protocol)
            with patch('store.MAX_NATIVE_BYTES', 100), self.assertRaises(ValueError): validate_native_state(value)
            value['base_url'] = 'https://user:secret@synthetic.invalid'
            with self.assertRaises(ValueError): validate_native_state(value)


class HarnessContextTests(unittest.TestCase):
    def setUp(self):
        work = ROOT / 'work' / 'harness-v1-20261019' / 'context'
        work.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='synthetic-', dir=work)
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name); project = root / 'project'; project.mkdir()
        self.store = Store(root / 'data')
        self.project = self.store.add_project('Synthetic context', project)
        self.chat = self.store.create_chat(self.project['id'], 'fixture', 'model')['id']
        memory_settings.update(self.store.data_dir, {'auto_enabled': False, 'semantic_enabled': False})
        self.recall = patch('long_memory.LongMemory.recall', return_value=[])
        self.recall.start(); self.addCleanup(self.recall.stop)

    def add(self, role, text, chat=None, model='model'):
        return self.store.add_message(chat or self.chat, role, text, provider='fixture', model=model)

    def build(self, limit=150000):
        return self.store.build_context(self.chat, 'fixture', 'model', limit_chars=limit)

    def test_schema_six_upgrade_is_additive_and_preserves_existing_rows(self):
        self.add('user','Synthetic original message must remain byte-for-byte intact.')
        self.add('assistant','Synthetic original answer must remain intact.')
        with self.store._connection() as db:
            db.execute('DROP TABLE task_states');db.execute('PRAGMA user_version=6')
            tables=[row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
            before={name:sorted(repr(tuple(row)) for row in db.execute('SELECT * FROM "'+name+'"')) for name in tables}
        migrated=Store(self.store.data_dir)
        with migrated._connection() as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],10)
            organization_tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'organization_%'")}
            self.assertEqual(organization_tables, {'organization_items', 'organization_chats', 'organization_evidence', 'organization_events',
                                                  'organization_workstreams', 'organization_steps'})  # work lines (2026-11-24), additive
            after={name:sorted(repr(tuple(row)) for row in db.execute('SELECT * FROM "'+name+'"')) for name in tables}
            self.assertEqual(db.execute('SELECT COUNT(*) FROM task_states').fetchone()[0],0)
        self.assertEqual(before,after)

    def test_oversized_native_keeps_public_receipts_and_original_for_every_protocol(self):
        for protocol in ('chat_completions', 'anthropic', 'responses'):
            with self.subTest(protocol=protocol):
                self.chat = self.store.create_chat(self.project['id'], 'fixture', 'model')['id']
                self.add('user', 'Inspect the complete synthetic source')
                answer = self.add('assistant', 'done')
                original = native(protocol, 'PUBLIC_TOOL_EVIDENCE ' + 'x' * 160000 + ' EVIDENCE_TAIL')
                self.store.save_native_state(answer['id'], original)
                self.add('user', 'Continue using the actual previous result')
                built = self.build()
                self.assertEqual(len(built['messages']), 3)
                self.assertEqual(built['native_turns'], [])
                public = json.dumps(built, ensure_ascii=False)
                self.assertIn('PUBLIC_TOOL_EVIDENCE', public)
                self.assertIn('EVIDENCE_TAIL', public)
                self.assertIn(answer['id'], public)
                self.assertNotIn('PRIVATE_REASONING', public)
                self.assertNotIn('OPAQUE_', public)
                with self.store._connection() as db:
                    saved = json.loads(db.execute('SELECT payload FROM message_native WHERE message_id=?', (answer['id'],)).fetchone()[0])
                self.assertEqual(saved, original)

    def test_middle_user_direction_retains_message_id_and_no_invented_state(self):
        self.add('user', 'FIRST GOAL')
        target = None
        for index in range(160):
            self.add('assistant', 'Answer ' + str(index) + ' ' + 'A' * 3000)
            user = self.add('user', 'PERSISTENT_CONSTRAINT_Q' if index == 20 else 'Proceed ' + str(index))
            if index == 20: target = user['id']
        built = self.build()
        self.assertGreater(built['omitted_messages'], 0)
        self.assertIn('PERSISTENT_CONSTRAINT_Q', built['system'])
        self.assertIn(target, built['system'])
        self.assertEqual(self.store.get_task_state(self.chat, 'fixture', 'model')['revision'], 0)
        self.assertLessEqual(len(built['system']) + sum(len(row['content']) for row in built['messages']), 150000)

    def test_escaped_first_request_digest_keeps_whole_context_within_budget(self):
        original = '\x01' * 10000
        first = self.add('user', original)
        for index in range(50):
            self.add('assistant', 'SYNTHETIC_REPLY ' + str(index) + 'A' * 6000)
            self.add('user', 'CONTINUE ' + str(index))
        for budget in (30000, 60000, 150000):
            with self.subTest(budget=budget):
                built = self.build(budget)
                self.assertGreater(built['omitted_messages'], 0)
                self.assertIn(DIGEST_LABEL, built['system'])
                self.assertIn(first['id'], built['system'])
                self.assertEqual(built['messages'][-1]['content'], 'CONTINUE 49')
                total = len(built['system']) + sum(len(row['content']) for row in built['messages'])
                self.assertLessEqual(total, budget)
        preserved = self.store.get_history_evidence(self.chat, 'fixture', 'model', first['id'], limit=16000)
        self.assertEqual(preserved['content'], original)

    def test_two_80k_receipts_survive_as_summary_and_retrievable_results(self):
        self.add('user', 'Inspect two synthetic files and retain their evidence')
        answer = self.add('assistant', 'done')
        value = native('chat_completions', 'FIRST_EVIDENCE ' + 'a' * 80000)
        second_call = copy.deepcopy(value['trace'][0])
        second_call['tool_calls'][0]['id'] = 'c2'
        value['trace'][2:2] = [second_call,
            {'role': 'tool', 'tool_call_id': 'c2', 'content': 'SECOND_EVIDENCE ' + 'b' * 80000}]
        self.store.save_native_state(answer['id'], value)
        self.add('user', 'Continue using the two actual results')
        built = self.build()
        self.assertEqual(len(built['messages']), 3)
        self.assertEqual(built['native_turns'], [])
        self.assertIn('FIRST_EVIDENCE', built['messages'][1]['content'])
        self.assertIn('SECOND_EVIDENCE', built['messages'][1]['content'])
        receipt = self.store.get_history_evidence(self.chat, 'fixture', 'model', answer['id'], 'c2', limit=40)
        self.assertTrue(receipt['content'].startswith('SECOND_EVIDENCE'))
        self.assertEqual(receipt['next_offset'], 40)

    def test_public_evidence_pages_redact_and_deny_cross_chat_or_tool_model(self):
        self.add('user', 'Inspect a synthetic source')
        answer = self.add('assistant', 'done')
        secret = 'sk-SYNTHETICNOTAREALKEY1234567890'
        self.store.save_native_state(answer['id'], native('responses', 'visible evidence ' + secret + ' END'))
        full = self.store.get_history_evidence(self.chat, 'fixture', 'model', answer['id'], 'c1')
        self.assertNotIn(secret, full['content'])
        self.assertNotIn('PRIVATE_REASONING', json.dumps(full))
        first = self.store.get_history_evidence(self.chat, 'fixture', 'model', answer['id'], 'c1', 0, 10)
        second = self.store.get_history_evidence(self.chat, 'fixture', 'model', answer['id'], 'c1', first['next_offset'], 16000)
        self.assertEqual(first['content'] + second['content'], full['content'])
        index = self.store.get_history_evidence(self.chat, 'fixture', 'model', answer['id'])
        self.assertIn('c1', index['content'])
        other = self.store.create_chat(self.project['id'], 'fixture', 'model')['id']
        with self.assertRaises(ValueError): self.store.get_history_evidence(other, 'fixture', 'model', answer['id'], 'c1')
        with self.assertRaises(ValueError): self.store.get_history_evidence(self.chat, 'fixture', 'other', answer['id'], 'c1')
        with self.assertRaises(ValueError): self.store.get_history_evidence(self.chat, 'fixture', 'model', answer['id'], offset=-1)

    def test_task_state_sources_revision_scope_and_context(self):
        user = self.add('user', 'Preserve the original source and finish the report')
        answer = self.add('assistant', 'I claim everything is verified')
        self.store.save_native_state(answer['id'], native('anthropic'))
        state = {key: [] for key in STATE_FIELDS}
        state['constraints'] = [{'text': 'Preserve original source', 'sources': [
            {'message_id': user['id'], 'quote': 'Preserve the original source'}]}]
        state['completed'] = [{'text': 'Read the source', 'sources': [
            {'message_id': answer['id'], 'call_id': 'c1', 'quote': 'PUBLIC_TOOL_EVIDENCE'}]}]
        saved = self.store.save_task_state(self.chat, 'fixture', 'model', state, expected_revision=0)
        self.assertEqual(saved['revision'], 1)
        self.add('user', 'Continue from the saved task state')
        built = self.build()
        self.assertIn('Preserve original source', built['turn_context'])
        self.assertNotIn('Preserve original source', built['system'])
        self.assertEqual(self.store.get_task_state(self.chat, 'fixture', 'other')['revision'], 0)
        with self.assertRaises(ValueError): self.store.save_task_state(self.chat, 'fixture', 'model', state, expected_revision=0)
        bad = copy.deepcopy(state); bad['constraints'][0]['sources'][0]['quote'] = 'forged evidence'
        with self.assertRaises(ValueError): self.store.save_task_state(self.chat, 'fixture', 'model', bad)
        bad = copy.deepcopy(state); bad['constraints'][0]['sources'][0] = {'message_id': answer['id'], 'quote': 'everything is verified'}
        with self.assertRaises(ValueError): self.store.save_task_state(self.chat, 'fixture', 'model', bad)
        other = self.store.create_chat(self.project['id'], 'fixture', 'model')['id']
        with self.assertRaises(ValueError): self.store.save_task_state(other, 'fixture', 'model', state)

    def test_large_ledger_receipt_pages_preserve_tail_and_explicit_overflow(self):
        self.add('user', 'Read a large synthetic file and preserve the full receipt')
        answer = self.add('assistant', 'done')
        result = 'HEAD ' + 'x' * 120000 + ' UNIQUE_TAIL'
        self.store.save_tools(answer['id'], [{'name': 'read_file', 'arguments': {},
            'call_id': 'c1', 'status': 'complete', 'result': result}])
        parts = []; offset = 0
        while offset is not None:
            page = self.store.get_history_evidence(self.chat, 'fixture', 'model', answer['id'], 'c1', offset, 16000)
            parts.append(page['content']); offset = page['next_offset']
        self.assertEqual(''.join(parts), result)
        saved = self.store.save_tools(answer['id'], [{'name': 'read_file', 'arguments': {},
            'call_id': 'c1', 'status': 'complete', 'result': 'y' * 400000}])
        self.assertIs(saved[0]['result']['truncated'], True)
        self.assertIn('未完整保存', saved[0]['result']['note'])
        self.assertGreater(saved[0]['result']['total_chars'], 300000)
        self.assertLessEqual(len(json.dumps(saved[0]['result'], ensure_ascii=False)), 300000)

    def test_native_receipt_restores_legacy_truncated_ledger_result(self):
        self.add('user', 'Inspect and preserve source evidence')
        answer = self.add('assistant', 'done')
        original = 'NATIVE_HEAD ' + 'x' * 80000 + ' NATIVE_TAIL'
        self.store.save_native_state(answer['id'], native('chat_completions', original))
        self.store.save_tools(answer['id'], [{'name': 'read_file', 'arguments': {},
            'call_id': 'c1', 'status': 'complete', 'result': original[:50000] + '\n[已截断]'}])
        receipt = self.store.get_history_evidence(self.chat, 'fixture', 'model', answer['id'], 'c1', 79000, 16000)
        self.assertTrue(receipt['content'].endswith('NATIVE_TAIL'))
        self.assertEqual(receipt['total_chars'], len(original))

    def test_large_three_scope_memories_keep_current_request_and_read_references(self):
        for scope in ('global', 'project', 'model'):
            self.store.save_memory(self.project['id'], 'fixture', 'model', scope, scope + 'R' * 60000)
        self.add('user', 'CURRENT_REQUEST ' + 'Q' * 1000)
        for budget in (150000, 5000):
            built = self.build(budget)
            self.assertEqual(built['messages'][-1]['content'], 'CURRENT_REQUEST ' + 'Q' * 1000)
            self.assertIn('memory_read', built['system'])
            for scope in ('global', 'project', 'model'): self.assertIn(scope, built['system'])
            self.assertLessEqual(len(built['system']) + sum(len(row['content']) for row in built['messages']), budget)
        self.assertEqual(len(self.store.memories(self.project['id'], 'fixture', 'model')['global']), 60006)


if __name__ == '__main__': unittest.main(verbosity=2)
