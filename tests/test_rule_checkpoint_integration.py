"""Real request budget/checkpoint must revoke tool-delivered rule visibility."""
from contextlib import ExitStack
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import harness_eval
import native_tools
import native_verification
import request_budget

RULE_MARKER = 'RULE_MIDDLE_MUST_BE_REDELIVERED_2A74'
RULE_TEXT = 'a' * 4000 + RULE_MARKER + 'b' * 4000


def provider_reply(protocol, call_id=None, name=None, arguments=None):
    if protocol == 'chat_completions':
        return harness_eval._chat_call(call_id, name, arguments) if call_id else harness_eval._chat_final()
    if protocol == 'anthropic':
        content = ([{'type': 'tool_use', 'id': call_id, 'name': name, 'input': arguments}]
                   if call_id else [{'type': 'text', 'text': 'done'}])
        return {'model': 'model', 'content': content, 'stop_reason': 'tool_use' if call_id else 'end_turn'}
    output = ([{'type': 'function_call', 'id': 'output-' + call_id, 'call_id': call_id,
                'name': name, 'arguments': json.dumps(arguments)}] if call_id else
              [{'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': 'done'}]}])
    return {'model': 'model', 'status': 'completed', 'output': output}


def tool_result(payload, call_id):
    for row in payload.get('messages', payload.get('input', [])):
        if row.get('role') == 'tool' and row.get('tool_call_id') == call_id:
            return json.loads(row['content'])
        if row.get('type') == 'function_call_output' and row.get('call_id') == call_id:
            return json.loads(row['output'])
        content = row.get('content')
        for block in content if isinstance(content, list) else []:
            if block.get('type') == 'tool_result' and block.get('tool_use_id') == call_id:
                return json.loads(block['content'])
    return None


class RuleCheckpointIntegrationTests(unittest.TestCase):
    def test_real_checkpoint_redelivers_rules_before_one_successful_write(self):
        for protocol in ('chat_completions', 'anthropic', 'responses'):
            with self.subTest(protocol=protocol), tempfile.TemporaryDirectory(prefix='rules-checkpoint-') as temp:
                harness = harness_eval.Harness(Path(temp))
                sub = harness.workspace / 'sub'
                sub.mkdir()
                (sub / 'AGENTS.md').write_text(RULE_TEXT, encoding='utf-8')
                (sub / 'source.txt').write_text('small source', encoding='utf-8')
                (harness.workspace / 'large.txt').write_text('x' * 60000, encoding='utf-8')
                target = sub / 'result.txt'
                writes = []
                original_write = native_tools.NativeTools.write_file

                def observed_write(tools, *args, **kwargs):
                    writes.append((args, dict(kwargs)))
                    return original_write(tools, *args, **kwargs)

                def write_call(identity):
                    return provider_reply(protocol, identity, 'write_file',
                                          {'path': 'sub/result.txt', 'content': 'fixture result', 'create_only': True})

                def model(h, payload, n):
                    wire = json.dumps(payload, ensure_ascii=False)
                    if n == 1:
                        return provider_reply(protocol, 'read-rules', 'read_file', {'path': 'sub/source.txt'})
                    if n == 2:
                        # The model really received the whole rule in this
                        # request before the later request exhausts its budget.
                        first = tool_result(payload, 'read-rules')
                        self.assertTrue(first['ok'])
                        self.assertEqual(first['result']['applicable_rules'][0]['content'], RULE_TEXT)
                        self.assertNotIn('visible_tool_receipt_checkpoint', wire)
                        window.input_tokens = request_budget.measure(payload)['input_token_estimate'] + 3000
                        return provider_reply(protocol, 'read-large', 'read_file', {'path': 'large.txt'})
                    if n == 3:
                        # No checkpoint API is mocked: AgentSession's real
                        # request-budget failure invokes build_checkpoint and
                        # worker's listener before this outgoing request.
                        self.assertIn('visible_tool_receipt_checkpoint', wire)
                        self.assertNotIn(RULE_MARKER, wire)
                        self.assertFalse(target.exists())
                        checkpoints = [e for e in h.events if e.get('context_checkpoint')]
                        self.assertEqual(len(checkpoints), 1)
                        info = checkpoints[0]['context_checkpoint']
                        self.assertGreater(info['input_tokens_before'], window.input_tokens)
                        self.assertLessEqual(info['input_tokens_after'], window.input_tokens)
                        # Only one checkpoint is needed; leave room for the
                        # rule refusal so its full body reaches the next model.
                        window.input_tokens = 10 ** 9
                        return write_call('write-before-reload')
                    if n == 4:
                        rejected = tool_result(payload, 'write-before-reload')
                        self.assertFalse(rejected['ok'])
                        self.assertEqual(rejected['error']['code'], 'rules_unseen')
                        self.assertIn(RULE_TEXT, rejected['error']['message'])
                        self.assertFalse(target.exists())
                        self.assertEqual(writes, [])
                        return write_call('write-after-reload')
                    self.assertEqual(n, 5)
                    self.assertTrue(tool_result(payload, 'write-after-reload')['ok'])
                    self.assertEqual(target.read_bytes(), b'fixture result')
                    return provider_reply(protocol)

                with ExitStack() as stack:
                    harness_eval.isolate(stack)
                    # The one-time write-verification reminder (covered by test_native_execution_b)
                    # would add a model request; these scenarios count requests for checkpoints.
                    stack.enter_context(patch.object(native_verification.WriteVerification, 'notice', return_value=''))
                    window = stack.enter_context(harness_eval.SyntheticTokenWindow(10 ** 9))
                    stack.enter_context(patch.object(native_tools.NativeTools, 'write_file', observed_write))
                    harness.run_real(model, stack, protocol=protocol)
                self.assertIsNone(harness.error)
                self.assertEqual(harness.exit_code, 0)
                self.assertEqual(harness.steps, 5)
                self.assertEqual(len(writes), 1)
                self.assertEqual(harness.executed, [('read_file', 'read-rules'), ('read_file', 'read-large'),
                                                    ('write_file', 'write-before-reload'), ('write_file', 'write-after-reload')])
                receipts = harness.store.get_chat(harness.chat)['messages'][-1]['tools']
                self.assertEqual([r['call_id'] for r in receipts], [identity for _, identity in harness.executed])
                self.assertEqual(receipts[-2]['result']['error']['code'], 'rules_unseen')
                self.assertTrue(receipts[-1]['result']['ok'])
                self.assertEqual(sum(m['checkpoint'] for m in harness.store.get_context_metrics(harness.assistant['id'])), 1)


if __name__ == '__main__':
    unittest.main()
