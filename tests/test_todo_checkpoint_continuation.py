"""Full worker continuation after lightweight planning, with no model/network calls."""
from contextlib import ExitStack
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import harness_eval
import native_tools
import native_verification
import request_budget
import runtime_compaction
from store import Store
from test_rule_checkpoint_integration import provider_reply, tool_result


PLAN = 'Create exactly one result and recover its original receipt after continuation'
RESULT = 'BUSINESS_RESULT_CREATED_EXACTLY_ONCE_6A21'


def checkpoint_packet(payload):
    for row in payload.get('messages', payload.get('input', [])):
        content = row.get('content')
        texts = [content] if isinstance(content, str) else [
            part.get('text', '') for part in content if isinstance(part, dict)
        ] if isinstance(content, list) else []
        for text in texts:
            if text.startswith('{') and 'visible_tool_receipt_checkpoint' in text[:200]:
                return json.loads(text)
    return None


class TodoCheckpointContinuationTests(unittest.TestCase):
    def exercise(self, protocol, *, semantic=False, unconfirmed=False):
        with tempfile.TemporaryDirectory(prefix='todo-continuation-') as directory:
            harness = harness_eval.Harness(Path(directory))
            harness.request['auto_handoff_enabled'] = semantic
            (harness.workspace / 'large.txt').write_text('x' * 30000, encoding='utf-8')
            target = harness.workspace / 'result.txt'
            writes, checkpoint_packets = [], []
            original_write = native_tools.NativeTools.write_file
            original_save = Store.save_tools
            original_compactor = runtime_compaction.RuntimeCompactor
            summary = Mock(return_value={'ok': False, 'error': 'synthetic summary unavailable'})

            def observed_write(tools, *args, **kwargs):
                writes.append((args, copy.deepcopy(kwargs)))
                return original_write(tools, *args, **kwargs)

            def save(tools_store, message_id, ledger):
                if unconfirmed and len(ledger) == 1 and ledger[0]['name'] == 'todo_write':
                    raise OSError('synthetic auxiliary receipt persistence failure')
                return original_save(tools_store, message_id, ledger)

            def compactor(*args, **kwargs):
                return original_compactor(*args, runner=summary, **kwargs)

            def model(h, payload, number):
                if number == 1:
                    return provider_reply(protocol, 'plan', 'todo_write', {
                        'todos': [{'content': PLAN, 'status': 'in_progress'}]})
                if number == 2:
                    plan = tool_result(payload, 'plan')
                    self.assertTrue(plan['result']['self_reported'])
                    self.assertNotIn('evidence', plan)
                    if unconfirmed:
                        self.assertEqual(plan['receipt_persistence'], 'unconfirmed')
                    return provider_reply(protocol, 'write-once', 'write_file', {
                        'path': 'result.txt', 'content': RESULT, 'create_only': True})
                if number == 3:
                    self.assertTrue(tool_result(payload, 'write-once')['ok'])
                    self.assertEqual(target.read_text(encoding='utf-8'), RESULT)
                    # This counts the actual full tool catalog and system prompt;
                    # the next real file result crosses the whole-request limit.
                    window.input_tokens = request_budget.measure(payload)['input_token_estimate'] + 3000
                    return provider_reply(protocol, 'read-large', 'read_file', {'path': 'large.txt'})
                if number == 4:
                    packet = checkpoint_packet(payload)
                    self.assertIsNotNone(packet, 'the full worker must recover before sending request four')
                    checkpoint_packets.append(packet)
                    self.assertIn(PLAN, packet['task_state_reference'])
                    self.assertIn('self_reported', packet['task_state_reference'])
                    self.assertNotIn('derived_semantic_summary', packet)
                    self.assertEqual(len(writes), 1)
                    self.assertEqual(target.read_text(encoding='utf-8'), RESULT)
                    window.input_tokens = 10 ** 9
                    return provider_reply(protocol, 'recover-write', 'history_evidence', {
                        'message_id': h.assistant['id'], 'call_id': 'write-once', 'offset': 0, 'limit': 8000})
                self.assertEqual(number, 5)
                evidence = tool_result(payload, 'recover-write')
                self.assertTrue(evidence['ok'])
                self.assertIn('result.txt', evidence['result']['content'])
                return provider_reply(protocol)

            with ExitStack() as stack:
                harness_eval.isolate(stack)
                # The one-time write-verification reminder (covered by test_native_execution_b)
                # would add a model request; these scenarios count requests for checkpoints.
                stack.enter_context(patch.object(native_verification.WriteVerification, 'notice', return_value=''))
                stack.enter_context(patch('local_settings.tool_services_dir', return_value=Path(directory) / 'services'))
                window = stack.enter_context(harness_eval.SyntheticTokenWindow(10 ** 9))
                stack.enter_context(patch.object(native_tools.NativeTools, 'write_file', observed_write))
                stack.enter_context(patch.object(Store, 'save_tools', save))
                stack.enter_context(patch.object(runtime_compaction, 'RuntimeCompactor', side_effect=compactor))
                harness.run_real(model, stack, protocol=protocol)

            self.assertIsNone(harness.error)
            self.assertEqual(harness.exit_code, 0)
            self.assertEqual(harness.steps, 5)
            self.assertEqual(harness.executed, [('todo_write', 'plan'), ('write_file', 'write-once'),
                                                ('read_file', 'read-large'), ('history_evidence', 'recover-write')])
            self.assertEqual(len(writes), 1)
            self.assertEqual(len(checkpoint_packets), 1)
            self.assertEqual(target.read_text(encoding='utf-8'), RESULT)
            checkpoints = [event['context_checkpoint'] for event in harness.events if event.get('context_checkpoint')]
            self.assertEqual(len(checkpoints), 1)
            self.assertEqual(checkpoints[0]['reason'], 'hard_budget')
            self.assertLess(checkpoints[0]['request_chars_after'], checkpoints[0]['request_chars_before'])
            self.assertEqual(sum(row['checkpoint'] for row in harness.store.get_context_metrics(harness.assistant['id'])), 1)
            if semantic:
                summary.assert_called_once()
                self.assertEqual(checkpoints[0]['semantic_status'], 'fallback')
            else:
                summary.assert_not_called()
            # The real store still exposes the exact business receipt after
            # the wire is replaced; planning never acquires an evidence claim.
            receipts = harness.store.get_chat(harness.chat)['messages'][-1]['tools']
            business = next(row for row in receipts if row['call_id'] == 'write-once')
            self.assertTrue(business['result']['ok'])
            self.assertEqual(business['result']['evidence'], {
                'message_id': harness.assistant['id'], 'call_id': 'write-once'})
            plan = next((row for row in receipts if row['call_id'] == 'plan'), None)
            if plan is not None:
                self.assertNotIn('evidence', plan['result'])

    def test_full_worker_three_protocols_continue_without_semantic_summary(self):
        for protocol in ('chat_completions', 'anthropic', 'responses'):
            with self.subTest(protocol=protocol):
                self.exercise(protocol)

    def test_full_worker_three_protocols_continue_when_semantic_summary_fails(self):
        for protocol in ('chat_completions', 'anthropic', 'responses'):
            with self.subTest(protocol=protocol):
                self.exercise(protocol, semantic=True)

    def test_unconfirmed_todo_receipt_does_not_block_anthropic_continuation(self):
        self.exercise('anthropic', semantic=True, unconfirmed=True)


if __name__ == '__main__':
    unittest.main()
