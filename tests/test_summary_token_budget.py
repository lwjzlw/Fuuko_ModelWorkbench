"""Token-budget capture and real loopback summary subprocess coverage."""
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
import handoff_worker
import providers
import request_budget
import runtime_compaction
import transport
from handoff import SUMMARY_SYSTEM, serialize
from handoff_store import HandoffError, HandoffStore
from store import Store
from token_estimation import estimate_text
import test_handoff_manager as manager_fixtures
from test_handoff_worker import reply


class SummaryTokenCaptureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='summary-token-capture-')
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        (root / 'project').mkdir()
        self.store = Store(root / 'data')
        self.project = self.store.add_project('Synthetic', root / 'project')
        self.handoffs = HandoffStore(self.store)

    def history(self, text):
        chat = self.store.create_chat(self.project['id'], 'fixture', 'exact-fixture')
        rows = []
        for number in range(4):
            rows.append(self.store.add_message(chat['id'], 'user',
                'Original human instruction: keep all original evidence ' + str(number), 'fixture', 'exact-fixture'))
            rows.append(self.store.add_message(chat['id'], 'assistant', text, 'fixture', 'exact-fixture'))
        return chat, rows

    def capture(self, chat, **options):
        return self.handoffs.capture(chat['id'], 'fixture', 'exact-fixture', 'synthetic-binding', **options)

    def test_over_120k_capture_keeps_full_prefix_originals_quotes_and_recent_turns(self):
        chat, rows = self.history('Public result. ' + 'a' * 80000)
        receipt = {'call_id': 'file-write-1', 'name': 'write_file', 'arguments': {'path': 'output.txt'},
                   'status': 'complete', 'result': {'ok': True, 'result': {'written': True}}}
        self.store.save_tools(rows[1]['id'], [receipt])
        with self.store._connection() as db:
            before = [tuple(row) for row in db.execute('SELECT * FROM messages WHERE chat_id=? ORDER BY sequence', (chat['id'],))]
            tools_before = db.execute('SELECT payload FROM message_tools WHERE message_id=?', (rows[1]['id'],)).fetchone()[0]
            db.execute('INSERT INTO message_native VALUES(?,?,?,?,?,?,?)',
                (rows[1]['id'], 'fixture', 'exact-fixture', 'chat_completions', 'https://synthetic.invalid', 'PRIVATE_NATIVE_SENTINEL', '2026-11-02'))
        record = self.capture(chat, max_input_chars=None, max_input_tokens=100000)
        self.assertGreater(record['model_input_chars'], 120000)
        self.assertLessEqual(record['model_input_token_estimate'], 100000)
        self.assertEqual(record['covered_message_ids'], [row['id'] for row in rows[:4]])
        self.assertEqual(record['retained_message_ids'], [row['id'] for row in rows[4:]])
        self.assertNotIn('PRIVATE_NATIVE_SENTINEL', serialize(record))
        material = json.loads(record['model_input'])
        original = next(s for s in material['sources'] if s['kind'] == 'message' and s['role'] == 'user')
        ref = {'source_id': original['source_id'], 'quote': original['text'][:40]}
        summary = {'schema_version': 1, 'items': [
            {'section': section, 'text': 'Preserve evidence: ' + section, 'verification': 'reported', 'sources': [ref]}
            for section in ('objective', 'unfinished', 'next_action')]}
        self.assertEqual(self.handoffs.ready(record['id'], summary)['state'], 'ready')
        self.assertEqual(self.handoffs.install(record['id'], 'synthetic-binding')['state'], 'installed')
        with self.store._connection() as db:
            self.assertEqual(before, [tuple(row) for row in db.execute('SELECT * FROM messages WHERE chat_id=? ORDER BY sequence', (chat['id'],))])
            self.assertEqual(tools_before, db.execute('SELECT payload FROM message_tools WHERE message_id=?', (rows[1]['id'],)).fetchone()[0])

    def test_same_token_budget_selects_different_complete_prefixes_by_script(self):
        english, english_rows = self.history('a' * 30000)
        chinese, chinese_rows = self.history('中' * 30000)
        records = [self.capture(chat, max_input_tokens=50000) for chat in (english, chinese)]
        self.assertEqual(records[0]['covered_message_ids'], [row['id'] for row in english_rows[:4]])
        self.assertEqual(records[1]['covered_message_ids'], [row['id'] for row in chinese_rows[:2]])
        self.assertGreater(records[0]['model_input_chars'], records[1]['model_input_chars'])
        for record in records:
            self.assertLessEqual(estimate_text(serialize(record['model_input'])), 50000)

    def test_unknown_character_fallback_and_impossible_whole_turn_preserve_history(self):
        chat, rows = self.history('a' * 130000)
        with self.assertRaises(HandoffError) as raised:
            self.capture(chat)
        self.assertEqual(raised.exception.code, 'handoff_input_large')
        with self.assertRaises(HandoffError) as raised:
            self.capture(chat, max_input_tokens=1000)
        self.assertEqual(raised.exception.code, 'handoff_input_large')
        with self.store._connection() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM messages WHERE chat_id=?', (chat['id'],)).fetchone()[0], len(rows))
            self.assertEqual(db.execute('SELECT COUNT(*) FROM handoffs WHERE chat_id=?', (chat['id'],)).fetchone()[0], 0)


class SummaryTokenWorkerTests(unittest.TestCase):
    def test_budget_reserves_actual_output_and_system_once_for_input_only_models(self):
        item = providers.normalize({'id': 'fixture', 'protocol': 'chat_completions',
            'base_url': 'http://127.0.0.1:9', 'auth': {'mode': 'none'},
            'model': 'exact-fixture', 'max_output_tokens': 4096, 'context_window_tokens': 32768})
        overhead = estimate_text(serialize(SUMMARY_SYSTEM)) + 2048
        self.assertEqual(handoff_worker.summary_input_token_limit(item, 'exact-fixture'), 32768 - 4096 - overhead)
        reference = {'tokens': 32768, 'kind': 'input', 'source': 'synthetic', 'reference': 'offline fixture'}
        item['context_window_tokens'] = 0
        with patch.dict(providers.KNOWN_CONTEXT_CAPABILITIES, {'exact-fixture': reference}):
            self.assertEqual(handoff_worker.summary_input_token_limit(item, 'exact-fixture'), 32768 - overhead)
        # Unregistered: the long-context assumption, a total window with the output reserved.
        self.assertEqual(handoff_worker.summary_input_token_limit(item, 'exact-fixture'),
                         providers.ASSUMED_CONTEXT_WINDOW_TOKENS - 4096 - overhead)
        # Only a configured legacy character budget leaves the summarizer without a token limit.
        item['context_chars'] = 50000
        self.assertIsNone(handoff_worker.summary_input_token_limit(item, 'exact-fixture'))

    def test_small_known_window_material_fits_actual_wire_and_preserves_inputs(self):
        from test_handoff_worker import HandoffWorkerTests
        fixture = HandoffWorkerTests()
        fixture.setUp()
        try:
            for protocol in ('chat_completions', 'anthropic', 'responses'):
                fixture.configure(protocol, context_window_tokens=8192)
                item = providers.effective_provider(providers.get_provider('fixture'), 'exact-fixture')
                budget = handoff_worker.summary_input_token_limit(item, 'exact-fixture')
                initial = [{'role': 'user', 'content': '中文原始任务。' * 4000}]
                before = copy.deepcopy(initial)
                packet, text = runtime_compaction.material_for(initial, [], [], '保留证据' * 1000,
                    max_input_tokens=budget, model='exact-fixture')
                self.assertEqual(initial, before)
                self.assertLessEqual(estimate_text(serialize(text)), budget)
                request = {**fixture.request(), 'model_input': text}
                with patch.object(transport, '_request', return_value=reply(protocol, serialize({'schema_version': 1, 'items': []}))) as call:
                    result = handoff_worker.run(request)
                self.assertTrue(result['ok'], result)
                payload = call.call_args.args[2]
                self.assertLessEqual(request_budget.measure(payload)['input_token_estimate'] + 1024, 8192)
                self.assertEqual(call.call_count, 1)
                self.assertNotIn('tools', payload)
        finally:
            fixture.tearDown()


class SummaryTokenManagerTests(unittest.TestCase):
    setUp = manager_fixtures.HandoffManagerTests.setUp
    tearDown = manager_fixtures.HandoffManagerTests.tearDown
    configure = manager_fixtures.HandoffManagerTests.configure
    new_chat = manager_fixtures.HandoffManagerTests.new_chat
    wait = manager_fixtures.HandoffManagerTests.wait
    finished = manager_fixtures.HandoffManagerTests.finished

    def test_automatic_known_window_uses_large_token_capture_and_retains_pending_turn(self):
        from test_auto_handoff_manager import AutomaticHandoffManagerTests
        self.configure(context_window_tokens=1048576)
        with self.store._connection() as db:
            db.execute("UPDATE messages SET content=? WHERE chat_id=? AND role='assistant'",
                ('Original public evidence. ' + '中' * 100000, self.binding['chat_id']))
        run, request = AutomaticHandoffManagerTests.pending(self)
        request['auto_handoff_pressure'].update(input_token_estimate=950000,
            context_window_tokens=1048576, output_tokens=1024)
        result = self.manager.prepare(self.binding, run, request)
        self.assertTrue(result['installed'], result)
        record = self.app.handoff_store.get(result['handoff_id'])
        self.assertGreater(record['model_input_chars'], 120000)
        self.assertNotIn(request['source_message_id'], record['covered_message_ids'])
        self.assertNotIn(request['assistant_message_id'], record['covered_message_ids'])
        self.assertEqual(len(self.requests), 1)
        self.assertFalse(run['cancel'])

    def test_real_process_all_protocols_exceed_old_input_and_ipc_limits(self):
        self.manager.timeout_seconds = 15
        for protocol in ('chat_completions', 'anthropic', 'responses'):
            with self.subTest(protocol=protocol):
                self.protocol = protocol
                self.configure(context_window_tokens=1048576)
                binding = self.new_chat()
                with self.store._connection() as db:
                    db.execute("UPDATE messages SET content=? WHERE chat_id=? AND role='assistant'",
                        ('Public evidence. ' + '中' * 200000, binding['chat_id']))
                job = self.manager.start(binding)
                result = self.finished(job, binding)
                self.assertEqual(result['status'], 'complete', result)
                record = self.app.handoff_store.get(job['handoff_id'])
                self.assertGreater(record['model_input_chars'], 120000)
                self.assertGreater(len(record['model_input'].encode('utf-8')), 1024 * 1024)
                self.assertLessEqual(record['model_input_token_estimate'], record['model_input_token_limit'])
                payload = self.requests[-1][0]
                self.assertLessEqual(request_budget.measure(payload)['input_token_estimate'] + 1024, 1048576)
                self.assertNotIn('tools', payload)
                self.assertEqual(result['trigger'], 'manual')
                self.assertEqual(record['state'], 'ready')


if __name__ == '__main__':
    unittest.main()
