"""Native replay metadata and archive-only evidence tests using synthetic stores."""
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

from store import Store, validate_native_state
import memory_settings


PROTOCOLS = ('chat_completions', 'anthropic', 'responses')


def native(protocol, result='PUBLIC_EVIDENCE'):
    if protocol == 'chat_completions':
        trace = [
            {'role': 'assistant', 'content': None, 'reasoning_content': 'PRIVATE_REASONING',
             'tool_calls': [{'id': 'c1', 'type': 'function',
                             'function': {'name': 'read_file', 'arguments': '{}'}}]},
            {'role': 'tool', 'tool_call_id': 'c1', 'content': result},
            {'role': 'assistant', 'content': 'done', 'reasoning_content': 'PRIVATE_REASONING'},
        ]
    elif protocol == 'anthropic':
        trace = [
            {'role': 'assistant', 'content': [
                {'type': 'thinking', 'thinking': 'PRIVATE_REASONING', 'signature': 'OPAQUE_SIGNATURE'},
                {'type': 'tool_use', 'id': 'c1', 'name': 'read_file', 'input': {}}]},
            {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'c1', 'content': result}]},
            {'role': 'assistant', 'content': [{'type': 'text', 'text': 'done'}]},
        ]
    else:
        trace = [
            {'type': 'reasoning', 'id': 'rs1', 'encrypted_content': 'OPAQUE_ENCRYPTED',
             'summary': [{'type': 'summary_text', 'text': 'PRIVATE_REASONING'}]},
            {'type': 'function_call', 'id': 'fc1', 'call_id': 'c1', 'name': 'read_file', 'arguments': '{}'},
            {'type': 'function_call_output', 'call_id': 'c1', 'output': result},
            {'type': 'message', 'id': 'msg1', 'status': 'completed', 'role': 'assistant',
             'content': [{'type': 'output_text', 'text': 'done', 'annotations': []}]},
        ]
    return {'provider': 'fixture', 'model': 'model', 'protocol': protocol,
            'base_url': 'https://synthetic.invalid', 'trace': trace}


class NativePrefixValidationTests(unittest.TestCase):
    def test_optional_metadata_roundtrips_without_rewriting_trace(self):
        for protocol in PROTOCOLS:
            for replayable in (True, False):
                with self.subTest(protocol=protocol, replayable=replayable):
                    value = {**native(protocol), 'prefix_hash': 'a' * 64, 'replayable': replayable}
                    original = copy.deepcopy(value)
                    self.assertEqual(json.loads(validate_native_state(value)), original)
                    self.assertEqual(value, original)

    def test_legacy_missing_metadata_stays_readable_and_unmodified(self):
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol):
                value = native(protocol)
                decoded = json.loads(validate_native_state(value))
                self.assertEqual(decoded, value)
                self.assertNotIn('prefix_hash', decoded)
                self.assertNotIn('replayable', decoded)
                self.assertTrue(decoded.get('replayable', True))

    def test_bad_prefix_hash_and_boolean_types_are_rejected(self):
        bad_hashes = (None, 0, True, '', 'a' * 63, 'a' * 65, 'A' * 64, 'g' * 64, 'a' * 63 + '\n')
        bad_flags = (None, 0, 1, 'false', [], {})
        for protocol in PROTOCOLS:
            for value in bad_hashes:
                with self.subTest(protocol=protocol, prefix_hash=value), self.assertRaises(ValueError):
                    validate_native_state({**native(protocol), 'prefix_hash': value})
            for value in bad_flags:
                with self.subTest(protocol=protocol, replayable=value), self.assertRaises(ValueError):
                    validate_native_state({**native(protocol), 'replayable': value})


class NativeArchiveContextTests(unittest.TestCase):
    def setUp(self):
        work = ROOT / 'work' / 'harness-v2-20261019' / 'native-prefix'
        work.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='synthetic-', dir=work)
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        project = root / 'project'; project.mkdir()
        self.store = Store(root / 'data')
        self.project = self.store.add_project('Synthetic replay archive', project)
        memory_settings.update(self.store.data_dir, {'auto_enabled': False, 'semantic_enabled': False})
        self.recall = patch('long_memory.LongMemory.recall', return_value=[])
        self.recall.start(); self.addCleanup(self.recall.stop)

    def conversation(self, envelope, latest='Continue using the previous evidence'):
        chat = self.store.create_chat(self.project['id'], 'fixture', 'model')['id']
        self.store.add_message(chat, 'user', 'Read the synthetic source and retain evidence', provider='fixture', model='model')
        answer = self.store.add_message(chat, 'assistant', 'done', provider='fixture', model='model')
        self.store.save_native_state(answer['id'], envelope)
        self.store.add_message(chat, 'user', latest, provider='fixture', model='model')
        return chat, answer['id']

    def saved(self, message_id):
        with self.store._connection() as db:
            return json.loads(db.execute('SELECT payload FROM message_native WHERE message_id=?', (message_id,)).fetchone()[0])

    def test_archive_only_trace_never_replays_at_high_or_low_budget(self):
        evidence = 'PUBLIC_EVIDENCE_HEAD ' + 'x' * 160000 + ' PUBLIC_EVIDENCE_TAIL'
        for protocol in PROTOCOLS:
            envelope = {**native(protocol, evidence), 'prefix_hash': 'b' * 64, 'replayable': False}
            original = copy.deepcopy(envelope)
            chat, message_id = self.conversation(envelope)
            for budget in (5000, 300000):
                with self.subTest(protocol=protocol, budget=budget):
                    built = self.store.build_context(chat, 'fixture', 'model', limit_chars=budget)
                    self.assertEqual(built['native_turns'], [])
                    self.assertEqual(len(built['messages']), 3)
                    public = json.dumps(built, ensure_ascii=False)
                    self.assertIn('不可重放的检查点', public)
                    self.assertIn(message_id, public)
                    self.assertIn('PUBLIC_EVIDENCE_HEAD', public)
                    self.assertIn('PUBLIC_EVIDENCE_TAIL', public)
                    self.assertNotIn('PRIVATE_REASONING', public)
                    self.assertNotIn('OPAQUE_', public)
                    total = len(built['system']) + sum(len(row['content']) for row in built['messages'])
                    self.assertLessEqual(total, budget)
                    self.assertEqual(self.saved(message_id), original)
            receipt = self.store.get_history_evidence(chat, 'fixture', 'model', message_id, 'c1', 159900, 16000)
            self.assertTrue(receipt['content'].endswith('PUBLIC_EVIDENCE_TAIL'))
            self.assertEqual(receipt['total_chars'], len(evidence))
            self.assertNotIn('PRIVATE_REASONING', json.dumps(receipt))
            self.assertEqual(envelope, original)

    def test_legacy_and_explicit_replayable_entries_get_db_message_reference(self):
        for protocol in PROTOCOLS:
            for metadata in ({}, {'replayable': True, 'prefix_hash': 'c' * 64}):
                with self.subTest(protocol=protocol, metadata=metadata):
                    envelope = {**native(protocol), **metadata}
                    chat, message_id = self.conversation(envelope)
                    built = self.store.build_context(chat, 'fixture', 'model', limit_chars=150000)
                    self.assertEqual(len(built['native_turns']), 1)
                    turn = built['native_turns'][0]
                    self.assertEqual(turn['index'], 1)
                    self.assertEqual(turn['message_id'], message_id)
                    self.assertEqual(turn['trace'], envelope['trace'])
                    self.assertEqual(self.saved(message_id), envelope)
                    self.assertNotIn('message_id', self.saved(message_id))

    def test_budget_failure_retains_archive_and_retrievable_receipts(self):
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol):
                envelope = {**native(protocol), 'replayable': False}
                chat, message_id = self.conversation(envelope, latest='CURRENT_REQUEST ' + 'Q' * 10000)
                with self.assertRaises(ValueError):
                    self.store.build_context(chat, 'fixture', 'model', limit_chars=1000)
                self.assertEqual(self.saved(message_id), envelope)
                receipt = self.store.get_history_evidence(chat, 'fixture', 'model', message_id, 'c1')
                self.assertEqual(receipt['content'], 'PUBLIC_EVIDENCE')


if __name__ == '__main__':
    unittest.main(verbosity=2)
