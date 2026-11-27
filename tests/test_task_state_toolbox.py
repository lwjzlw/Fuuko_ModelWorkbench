"""On-demand state tools keep native revisions, evidence and continuation intact."""
from contextlib import ExitStack
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import harness_eval
import native_tools
import request_budget
import worker
from test_rule_checkpoint_integration import provider_reply, tool_result


STATE_TOOLS = {'task_state_read', 'task_state_update'}
STATE_MARKER = 'STATE_SAVED_ONCE_WITH_ORIGINAL_USER_SOURCE'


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


class TaskStateToolboxTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        harness_eval.isolate(self.stack)
        directory = self.stack.enter_context(tempfile.TemporaryDirectory(prefix='mw-state-toolbox-'))
        self.harness = harness_eval.Harness(Path(directory))

    def tools(self, **changes):
        native = native_tools.NativeTools({**self.harness.request, **changes})
        self.addCleanup(native.close)
        return native

    def test_bound_modes_discover_state_without_changing_wire_catalog(self):
        for mode in ('read', 'full'):
            with self.subTest(mode=mode):
                native = self.tools(mode=mode)
                before = copy.deepcopy(native.schemas)
                self.assertFalse(STATE_TOOLS & {row['name'] for row in before})
                matches = native.call('toolbox', {'action': 'search', 'query': 'task_state'})['matches']
                self.assertTrue(STATE_TOOLS <= {row['tool'] for row in matches})
                described = native.call('toolbox', {'action': 'describe', 'tool': 'task_state_update'})
                self.assertEqual(described['pack'], 'task_state')
                self.assertEqual(described['parameters']['required'], ['state', 'expected_revision'])
                native.call('toolbox_call', {'tool': 'task_state_read', 'arguments': {}})
                doctor = native.call('toolbox', {'action': 'doctor', 'pack': 'task_state'})['packs'][0]
                self.assertTrue(doctor['available'])
                self.assertFalse(doctor['needs_network'])
                self.assertEqual(native.schemas, before)
                self.assertIn('通过 toolbox 查阅并用 toolbox_call 调用 task_state_read/task_state_update',
                              worker.system_prompt({**self.harness.request, 'mode': mode}, native))

    def test_chat_stays_resident_and_unbound_tasks_cannot_discover_state(self):
        chat = self.tools(mode='chat')
        self.assertTrue(STATE_TOOLS <= {row['name'] for row in chat.schemas})
        self.assertEqual(chat.toolbox.entries, {})
        self.assertFalse({'toolbox', 'toolbox_call'} & {row['name'] for row in chat.schemas})
        self.assertEqual(chat.call('task_state_read', {})['revision'], 0)
        self.assertIn('才用 task_state_read/update',
                      worker.system_prompt({**self.harness.request, 'mode': 'chat'}, chat))
        for mode in ('read', 'full'):
            native = self.tools(mode=mode, chat_id='', assistant_message_id='', source_message_id='')
            self.assertFalse(STATE_TOOLS & native.callable_names())
            self.assertNotIn('task_state', native.toolbox.packs)
            with self.assertRaises(native_tools.ToolError):
                native.call('toolbox_call', {'tool': 'task_state_read', 'arguments': {}})

    def test_internal_pack_does_not_expose_other_native_tools(self):
        native = self.tools(mode='read')
        for name in ('write_file', 'run_command', 'memory_write', 'todo_write', 'toolbox_call'):
            with self.subTest(name=name), self.assertRaises(native_tools.ToolError):
                native.call('toolbox_call', {'tool': name, 'arguments': {}})
        with self.assertRaises(native_tools.ToolError) as caught:
            native.call('toolbox_call', {'tool': 'task_state_update', 'arguments': {
                'state': {}, 'expected_revision': True}})
        self.assertEqual(caught.exception.code, 'arguments')
        self.assertEqual(native.task_state_read()['revision'], 0)
        self.assertEqual(native.failure_identity('toolbox_call', {
            'tool': 'task_state_update', 'arguments': {'state': {}, 'expected_revision': 0}}),
            ('task_state_update', {'state': {}, 'expected_revision': 0}))

    def test_preflight_and_live_tools_have_same_bound_surface(self):
        native = self.tools()
        preview = worker.prompt_tools_preview(self.harness.request, self.harness.store)
        self.assertEqual(preview.schemas, native.schemas)
        self.assertEqual(preview.toolbox.entries['task_state_update'], native.toolbox.entries['task_state_update'])

    def test_three_protocol_state_lifecycle_and_checkpoint_readback(self):
        for protocol in ('chat_completions', 'anthropic', 'responses'):
            with self.subTest(protocol=protocol), tempfile.TemporaryDirectory(prefix='state-wire-') as directory:
                harness = harness_eval.Harness(Path(directory))
                (harness.workspace / 'large.txt').write_text('x' * 30000, encoding='utf-8')
                original = (harness.workspace / 'large.txt').read_bytes()
                source = {'message_id': harness.request['source_message_id'], 'call_id': '', 'quote': 'synthetic eval task'}
                state = {'goal': [{'text': STATE_MARKER, 'sources': [source]}]}
                packets = []

                def state_call(identity, tool, arguments):
                    return provider_reply(protocol, identity, 'toolbox_call', {'tool': tool, 'arguments': arguments})

                def model(h, payload, number):
                    if number == 1:
                        return provider_reply(protocol, 'describe-state', 'toolbox', {
                            'action': 'describe', 'tool': 'task_state_update'})
                    if number == 2:
                        self.assertEqual(tool_result(payload, 'describe-state')['result']['pack'], 'task_state')
                        return state_call('initial-state', 'task_state_read', {})
                    if number == 3:
                        self.assertEqual(tool_result(payload, 'initial-state')['result']['result']['revision'], 0)
                        return state_call('save-state', 'task_state_update', {'state': state, 'expected_revision': 0})
                    if number == 4:
                        saved = tool_result(payload, 'save-state')
                        self.assertTrue(saved['ok'])
                        self.assertEqual(saved['result']['result']['revision'], 1)
                        self.assertEqual(saved['evidence'], {'message_id': h.assistant['id'], 'call_id': 'save-state'})
                        return state_call('stale-state', 'task_state_update', {'state': state, 'expected_revision': 0})
                    if number == 5:
                        self.assertEqual(tool_result(payload, 'stale-state')['error']['code'], 'validation')
                        self.assertIn('toolbox_call(tool="task_state_read", arguments={})',
                                      tool_result(payload, 'stale-state')['error']['message'])
                        forged = {'goal': [{'text': STATE_MARKER, 'sources': [{**source, 'quote': 'FORGED_SOURCE_NEVER_EXISTS'}]}]}
                        return state_call('forged-state', 'task_state_update', {'state': forged, 'expected_revision': 1})
                    if number == 6:
                        self.assertEqual(tool_result(payload, 'forged-state')['error']['code'], 'validation')
                        return state_call('skip-state', 'task_state_update', {'state': state, 'expected_revision': 1})
                    if number == 7:
                        skipped = tool_result(payload, 'skip-state')
                        self.assertTrue(skipped['ok'])
                        self.assertTrue(skipped['result']['result']['skipped'])
                        self.assertFalse(skipped['result']['result']['saved'])
                        self.assertIn('toolbox_call(tool="task_state_read", arguments={})',
                                      skipped['result']['result']['note'])
                        return state_call('current-state', 'task_state_read', {})
                    if number == 8:
                        current = tool_result(payload, 'current-state')['result']['result']
                        self.assertEqual(current['revision'], 1)
                        self.assertEqual(current['goal'], state['goal'])
                        window.input_tokens = request_budget.measure(payload)['input_token_estimate'] + 3000
                        return provider_reply(protocol, 'read-large', 'read_file', {'path': 'large.txt'})
                    if number == 9:
                        packet = checkpoint_packet(payload)
                        self.assertIsNotNone(packet)
                        packets.append(packet)
                        self.assertIn(STATE_MARKER, packet['task_state_reference'])
                        window.input_tokens = 10 ** 9
                        return provider_reply(protocol, 'recover-state', 'history_evidence', {
                            'message_id': h.assistant['id'], 'call_id': 'save-state'})
                    self.assertEqual(number, 10)
                    recovered = json.loads(tool_result(payload, 'recover-state')['result']['content'])
                    self.assertEqual(recovered['result']['tool'], 'task_state_update')
                    self.assertEqual(recovered['result']['result']['goal'], state['goal'])
                    self.assertEqual(recovered['evidence']['call_id'], 'save-state')
                    return provider_reply(protocol)

                with ExitStack() as stack:
                    harness_eval.isolate(stack)
                    window = stack.enter_context(harness_eval.SyntheticTokenWindow(10 ** 9))
                    harness.run_real(model, stack, protocol=protocol)
                self.assertIsNone(harness.error)
                self.assertEqual(harness.exit_code, 0)
                self.assertEqual(harness.steps, 10)
                self.assertEqual(len(packets), 1)
                current = harness.store.get_task_state(harness.chat, 'fixture', 'model')
                self.assertEqual(current['revision'], 1)
                self.assertEqual(current['goal'], state['goal'])
                self.assertEqual((harness.workspace / 'large.txt').read_bytes(), original)


if __name__ == '__main__':
    unittest.main()
