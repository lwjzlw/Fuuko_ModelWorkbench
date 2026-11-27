"""An undeclared tool name or broken JSON arguments costs one error result, not the whole turn."""
import contextlib
import copy
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / 'tests'))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers
import transport
import worker
from store import Store, validate_native_state
from test_harness_transport import record
from test_plugin_preview import call_reply, done_reply

TOOLS = [{'name': 'read_file', 'description': 'read', 'parameters': {'type': 'object', 'properties': {}}}]


def raw_arguments_reply(protocol, text):
    """A call whose arguments are not complete JSON (as after an output cut-off)."""
    reply = call_reply(protocol, 1, 'read_file', {})
    if protocol == 'anthropic':
        reply['content'][1]['input'] = text
    elif protocol == 'responses':
        reply['output'][1]['arguments'] = text
    else:
        reply['choices'][0]['message']['tool_calls'][0]['function']['arguments'] = text
    return reply


class SessionToleranceTests(unittest.TestCase):
    def run_session(self, protocol, first):
        wires = []
        replies = [first, done_reply(protocol)]
        def send(item, path, payload, **kwargs):
            wires.append(copy.deepcopy(payload)); return 'json', replies[len(wires) - 1]
        with patch.object(providers, 'get_provider', return_value=record(protocol)), \
             patch.object(providers, 'get_key', return_value=''), \
             patch.object(transport, '_request_with_retry', side_effect=send):
            session = transport.AgentSession('fixture', 'fixture-model', [{'role': 'user', 'content': 'go'}], tools=TOOLS)
            calls = session.step()['calls']
            self.assertEqual(len(calls), 1)
            session.step(tool_results=[{'id': calls[0]['id'], 'content': '{"ok":false}'}])
            validate_native_state(session.export_native_state())
        return calls[0], wires

    def test_undeclared_name_is_answered_not_fatal(self):
        for protocol in ('anthropic', 'responses', 'chat_completions'):
            with self.subTest(protocol=protocol):
                call, wires = self.run_session(protocol, call_reply(protocol, 1, 'Bash', {'command': 'ls'}))
                self.assertEqual(call['rejected']['code'], 'tool_name')
                self.assertIn('read_file', call['rejected']['message'])
                self.assertEqual(call['arguments'], {})
                self.assertEqual(len(wires), 2)

    def test_broken_arguments_are_answered_not_fatal(self):
        for protocol in ('responses', 'chat_completions'):
            with self.subTest(protocol=protocol):
                call, _ = self.run_session(protocol, raw_arguments_reply(protocol, '{"path": "a.txt", "con'))
                self.assertEqual(call['rejected']['code'], 'tool_arguments')
                self.assertEqual(call['name'], 'read_file')

    def test_declared_call_is_unchanged_and_missing_id_stays_fatal(self):
        call, _ = self.run_session('anthropic', call_reply('anthropic', 1))
        self.assertNotIn('rejected', call)
        bad = call_reply('chat_completions', 1, 'Bash')
        bad['choices'][0]['message']['tool_calls'][0]['id'] = ''
        with patch.object(providers, 'get_provider', return_value=record('chat_completions')), \
             patch.object(providers, 'get_key', return_value=''), \
             patch.object(transport, '_request_with_retry', return_value=('json', bad)):
            session = transport.AgentSession('fixture', 'fixture-model', [{'role': 'user', 'content': 'go'}], tools=TOOLS)
            with self.assertRaises(transport.MicuError):
                session.step()


class WorkerToleranceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='tool-tolerance-', dir=ROOT / 'tests')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / 'project'; self.project.mkdir()
        self.store = Store(self.root / 'data')
        self.project_row = self.store.add_project('fixture', self.project)
        self.chat = self.store.create_chat(self.project_row['id'], 'fixture', 'fixture-model')

    def request(self):
        user = self.store.add_message(self.chat['id'], 'user', 'go', 'fixture', 'fixture-model')
        message = self.store.add_message(self.chat['id'], 'assistant', '', 'fixture', 'fixture-model', status='pending')
        return worker.checked_request({'provider': 'fixture', 'model': 'fixture-model', 'workspace': str(self.project),
            'data_dir': str(self.root / 'data'), 'run_id': '3' * 32, 'project_id': self.project_row['id'],
            'chat_id': self.chat['id'], 'source_message_id': user['id'], 'assistant_message_id': message['id'],
            'mode': 'full', 'max_steps': 4, 'messages': [{'role': 'user', 'content': 'go'}]})

    def test_turn_continues_after_rejected_call(self):
        for protocol in ('anthropic', 'chat_completions'):
            wires = []
            replies = [call_reply(protocol, 1, 'page_screenshot', {'target': 'x.html'}), done_reply(protocol)]
            def send(item, path, payload, **kwargs):
                wires.append(copy.deepcopy(payload)); return 'json', replies[len(wires) - 1]
            with self.subTest(protocol=protocol), patch.object(worker, 'global_rules', return_value=''), \
                 patch.object(providers, 'get_provider', return_value=record(protocol)), \
                 patch.object(providers, 'get_key', return_value=''), \
                 patch.object(transport, '_request_with_retry', side_effect=send), \
                 contextlib.redirect_stdout(io.StringIO()) as output:
                code = worker.run(self.request(), session_factory=lambda **kwargs: transport.AgentSession(**kwargs))
            log = output.getvalue()
            self.assertEqual(code, 0, log[-2000:])
            self.assertEqual(len(wires), 2)
            self.assertIn('toolbox_call', json.dumps(wires[1], ensure_ascii=False))
            events = [json.loads(line) for line in log.splitlines() if line.startswith('{')]
            tool_errors = [e for e in events if e.get('type') == 'tool' and e.get('status') == 'error']
            self.assertEqual(tool_errors[0]['result']['error']['code'], 'tool_name')
            self.assertTrue(any(e.get('type') == 'result' for e in events))


if __name__ == '__main__':
    unittest.main()
