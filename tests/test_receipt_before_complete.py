"""R01: a tool completion event that points at evidence is only emitted after
the receipt is committed. Real NativeTools + isolated Store; no model,
network, MCP or production data."""
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
sys.path.insert(0, str(Path(__file__).resolve().parent))
import native_tools
from store import Store
import worker
from test_harness_parallel_reads import SyntheticReadFixture


class ReceiptBeforeCompleteTests(SyntheticReadFixture):
    def run_script(self, batches, *, save_tools=None, emit_completion=None):
        """Drive the real worker loop with a scripted session.

        Returns events, model step count, executed tool names and the error.
        """
        test, seen = self, {'events': [], 'steps': 0, 'executed': [], 'evidence_checks': []}
        original_save = Store.save_tools

        def factory(*args, **kwargs):
            tools = native_tools.NativeTools(*args, **kwargs)
            test.addCleanup(tools.close)
            original_call = tools.call_bound
            def counted(name, arguments, call_id):
                seen['executed'].append(call_id)
                return original_call(name, arguments, call_id)
            tools.call_bound = counted
            original_search = tools.search_text
            def search(*a, **k):
                seen['executed'].append('search:' + k.get('text', ''))
                return original_search(*a, **k)
            tools.search_text = search
            return tools

        class Session:
            def __init__(self, **kwargs):
                self.position = 0
            def step(self, tool_results=None):
                seen['steps'] += 1
                if self.position == len(batches):
                    return {'text': 'done', 'calls': []}
                calls = copy.deepcopy(batches[self.position]); self.position += 1
                return {'calls': calls}

        def emit(kind, **values):
            event = {'type': kind, **copy.deepcopy(values)}
            seen['events'].append(event)
            result = values.get('result')
            if kind == 'tool' and isinstance(result, dict) and 'evidence' in result:
                # The pointer must already be re-readable at announcement time.
                saved = test.store.get_history_evidence(test.chat, 'fixture', 'model',
                                                        test.assistant['id'], values['call_id'])
                seen['evidence_checks'].append((values['call_id'], json.loads(saved['content'])['ok']))
            if kind == 'tool' and values.get('status') in ('complete', 'error') and emit_completion:
                emit_completion(values)

        save = save_tools or original_save
        with patch.object(worker, 'emit', side_effect=emit), patch.object(worker.transport, 'configure'), \
             patch.object(Store, 'save_tools', save):
            try:
                seen['exit_code'] = worker.run(self.request, session_factory=Session, tools_factory=factory)
            except Exception as error:
                seen['error'] = error
        return seen

    def completions(self, seen):
        return [e for e in seen['events'] if e['type'] == 'tool' and e.get('status') in ('complete', 'error')]

    def test_serial_completion_is_announced_after_receipt_is_readable(self):
        call = {'id': 'read-1', 'name': 'read_file', 'arguments': {'path': 'source.txt'}}
        seen = self.run_script([[call]])
        self.assertNotIn('error', seen)
        self.assertEqual(seen['exit_code'], 0)
        done = self.completions(seen)
        self.assertEqual(len(done), 1)
        self.assertIn('evidence', done[0]['result'])
        self.assertEqual(seen['evidence_checks'], [('read-1', True)])
        self.assertEqual(seen['steps'], 2)

    def test_serial_save_failure_reports_result_without_evidence_and_stops(self):
        call = {'id': 'read-1', 'name': 'read_file', 'arguments': {'path': 'source.txt'}}
        def broken(store, message_id, tools):
            raise OSError('synthetic disk failure')
        seen = self.run_script([[call], [call]], save_tools=broken)
        self.assertEqual(seen['error'].code, 'evidence_save')
        # Executed exactly once, no further model request.
        self.assertEqual(seen['executed'].count('read-1'), 1)
        self.assertEqual(seen['steps'], 1)
        done = self.completions(seen)
        self.assertEqual(len(done), 1)
        self.assertEqual(done[0]['status'], 'error')
        self.assertNotIn('evidence', done[0]['result'])
        self.assertIs(done[0]['result']['evidence_saved'], False)
        self.assertFalse(done[0]['result']['ok'])
        self.assertTrue(done[0]['result']['tool_execution_ok'])
        self.assertEqual(seen['evidence_checks'], [])

    def test_parallel_peer_result_kept_when_first_save_fails(self):
        calls = [self.search_call(0), self.search_call(1)]
        original_save = Store.save_tools
        attempts = []
        def first_fails(store, message_id, tools):
            attempts.append(len(tools))
            if len(attempts) == 1:
                raise OSError('synthetic disk failure')
            return original_save(store, message_id, tools)
        seen = self.run_script([calls, calls], save_tools=first_fails)
        self.assertEqual(seen['error'].code, 'evidence_save')
        self.assertEqual(seen['steps'], 1)
        self.assertEqual(sorted(x for x in seen['executed'] if x.startswith('search:')),
                         ['search:TOKEN_0', 'search:TOKEN_1'])
        done = self.completions(seen)
        self.assertEqual([e['call_id'] for e in done], ['search-0', 'search-1'])
        self.assertNotIn('evidence', done[0]['result'])
        self.assertIs(done[0]['result']['evidence_saved'], False)
        self.assertIn('evidence', done[1]['result'])
        self.assertEqual(seen['evidence_checks'], [('search-1', True)])

    def test_parallel_delivery_failure_preserves_both_receipts_without_more_work(self):
        calls = [self.search_call(i) for i in range(4)]
        def disconnected(values):
            raise BrokenPipeError('synthetic disconnected event sink')
        seen = self.run_script([calls, calls], emit_completion=disconnected)
        self.assertIsInstance(seen['error'], BrokenPipeError)
        self.assertEqual(seen['steps'], 1)
        self.assertEqual(sorted(x for x in seen['executed'] if x.startswith('search:')),
                         ['search:TOKEN_0', 'search:TOKEN_1'])
        self.assertEqual(seen['evidence_checks'], [('search-0', True), ('search-1', True)])
        saved = self.store.get_chat(self.chat)['messages']
        message = next(row for row in saved if row['id'] == self.assistant['id'])
        self.assertEqual([row['call_id'] for row in message['tools']], ['search-0', 'search-1'])

    def test_serial_delivery_failure_preserves_receipt_and_does_not_repeat_call(self):
        call = {'id': 'read-1', 'name': 'read_file', 'arguments': {'path': 'source.txt'}}
        def disconnected(values):
            raise BrokenPipeError('synthetic disconnected event sink')
        seen = self.run_script([[call], [call]], emit_completion=disconnected)
        self.assertIsInstance(seen['error'], BrokenPipeError)
        self.assertEqual(seen['steps'], 1)
        self.assertEqual(seen['executed'].count('read-1'), 1)
        self.assertEqual(seen['evidence_checks'], [('read-1', True)])

    def test_save_error_not_masked_by_delivery_error_and_peer_is_preserved(self):
        original_save = Store.save_tools
        attempts = []
        def first_fails(store, message_id, rows):
            attempts.append(1)
            if len(attempts) == 1:
                raise OSError('synthetic disk failure')
            return original_save(store, message_id, rows)
        def disconnected(values):
            raise BrokenPipeError('synthetic disconnected event sink')
        seen = self.run_script([[self.search_call(0), self.search_call(1)]],
                               save_tools=first_fails, emit_completion=disconnected)
        self.assertEqual(seen['error'].code, 'evidence_save')
        self.assertEqual(len(attempts), 2)
        self.assertEqual(seen['evidence_checks'], [('search-1', True)])

    def test_cleanup_warning_delivery_does_not_mask_primary_error(self):
        primary = native_tools.ToolError('http_failure', 'synthetic primary failure')
        class Tools:
            closed = False
            def settle_command_sessions(self, **kwargs):
                raise native_tools.ToolError('evidence_save', 'synthetic cleanup failure')
            def close(self):
                self.closed = True
        tools = Tools()
        def fail_run(request, *, tools_factory, **kwargs):
            tools_factory(request)
            raise primary
        with patch.object(worker, '_run', side_effect=fail_run), \
             patch.object(worker, 'emit', side_effect=BrokenPipeError('disconnected')):
            with self.assertRaises(native_tools.ToolError) as caught:
                worker.run(self.request, tools_factory=lambda *a, **kw: tools)
        self.assertIs(caught.exception, primary)
        self.assertTrue(tools.closed)


if __name__ == '__main__':
    unittest.main()
