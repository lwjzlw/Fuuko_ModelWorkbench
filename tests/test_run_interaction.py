"""Mid-run interaction: user notes, ask_user answers, progress notes and native-trace validation."""
import contextlib
import copy
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
import uuid
from unittest import mock

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import server
import store as store_module
import transport
import worker
from native_tools import ToolError
from store import Store


def _events(buffer):
    return [json.loads(line) for line in buffer.getvalue().splitlines() if line.strip()]


class WorkerInteractionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='interaction-test-', dir=Path(__file__).parent)
        root = Path(self.temp.name)
        self.project, self.data = root / 'project', root / 'data'
        self.project.mkdir()
        store = Store(self.data)
        project = store.add_project('Test', str(self.project))
        chat = store.create_chat(project['id'], 'fixture', 'model-a')
        message = store.add_message(chat['id'], 'user', '整理第二章')
        self.run_id = uuid.uuid4().hex
        self.inbox = self.data / 'run-inbox' / self.run_id
        self.inbox.mkdir(parents=True)
        self.base = {'provider': 'fixture', 'model': 'model-a', 'workspace': str(self.project), 'data_dir': str(self.data),
                     'run_id': self.run_id, 'project_id': project['id'], 'chat_id': chat['id'], 'source_message_id': message['id'],
                     'messages': [{'role': 'user', 'content': message['content']}], 'system': '', 'mode': 'full'}

    def tearDown(self):
        self.temp.cleanup()

    def write(self, number, text, *, question_id=None):
        item = {'id': f'in{number}', 'kind': 'note', 'text': text}
        if question_id is not None:
            item.update(kind='answer', question_id=question_id)
        (self.inbox / f'{number:06d}.json').write_text(json.dumps(item, ensure_ascii=False), encoding='utf-8')

    def run_worker(self, request, session):
        buffer = io.StringIO()
        with mock.patch.object(worker.transport, 'configure'), contextlib.redirect_stdout(buffer):
            code = worker.run(worker.checked_request(request), session_factory=session)
        return code, _events(buffer)

    def test_note_progress_and_answer_round_trip(self):
        seen, test = {}, self

        class Session:
            def __init__(self, **kwargs):
                self.count = 0
                seen['tools'] = [row['name'] for row in kwargs['tools']]
                seen['system'] = kwargs['system']

            def step(self, tool_results=None, user_notes=None):
                self.count += 1
                if self.count == 1:
                    # This case exercises a note arriving during execution;
                    # pre-start notes now correctly belong to the first request.
                    test.write(1, '只看第二章')
                    return {'calls': [{'id': 'p1', 'name': 'report_progress', 'arguments': {'summary': '读完目录', 'percent': 20}}]}
                if self.count == 2:
                    seen['notes'] = user_notes
                    return {'calls': [{'id': 'q1', 'name': 'ask_user', 'arguments': {'question': '用 A 还是 B？', 'options': ['A', 'B']}}]}
                seen['answer'] = json.loads(tool_results[0]['content'])
                seen['late_notes'] = user_notes
                return {'text': '完成', 'calls': []}

        emit = worker.emit
        def respond(kind, **values):
            emit(kind, **values)
            if kind == 'tool' and values.get('status') == 'waiting':
                self.write(2, '选 A', question_id=values['call_id'])
        with mock.patch.object(worker, 'emit', side_effect=respond):
            code, events = self.run_worker({**self.base, 'interactive': True}, Session)
        self.assertEqual(code, 0)
        self.assertIn('ask_user', seen['tools'])
        self.assertIn('report_progress', seen['tools'])
        self.assertIn('[执行中用户补充]', seen['system'])
        self.assertEqual(seen['notes'], ['只看第二章'])
        self.assertEqual(seen['answer']['result'], {'answer': '选 A', 'from': 'user'})
        self.assertIsNone(seen['late_notes'])
        self.assertTrue(any(e['type'] == 'tool' and e.get('call_id') == 'note-in1' and e['name'] == 'user_followup' for e in events))
        self.assertTrue(any(e['type'] == 'tool' and e.get('call_id') == 'q1' and e['status'] == 'waiting' for e in events))
        self.assertEqual([e['ids'] for e in events if e['type'] == 'input_ack'], [['in1'], ['in2']])
        self.assertTrue(any(e['type'] == 'status' and e['text'] == '进度：读完目录（约 20%）' for e in events))

    def test_without_interactive_flag_tools_are_hidden_and_legacy_sessions_work(self):
        seen = {}
        self.write(1, '不应送达')

        class Legacy:
            def __init__(self, **kwargs):
                seen['tools'] = [row['name'] for row in kwargs['tools']]
                self.count = 0

            def step(self, tool_results=None):
                self.count += 1
                if self.count == 1:
                    return {'calls': [{'id': 'r1', 'name': 'list_directory', 'arguments': {'path': '.'}}]}
                return {'text': 'done', 'calls': []}

        code, events = self.run_worker(self.base, Legacy)
        self.assertEqual(code, 0)
        self.assertNotIn('ask_user', seen['tools'])
        self.assertNotIn('report_progress', seen['tools'])
        self.assertFalse(any(e['type'] == 'input_ack' for e in events))

    def test_inbox_rejects_non_hex_run_id(self):
        self.assertFalse(worker.Inbox({**self.base, 'run_id': '../escape', 'interactive': True}).enabled)
        self.assertTrue(worker.Inbox({**self.base, 'interactive': True}).enabled)

    def test_progress_and_question_validation(self):
        with contextlib.redirect_stdout(io.StringIO()):
            for bad in ({'summary': ''}, {'summary': 'ok', 'percent': 101}, {'summary': 'ok', 'extra': 1}):
                with self.assertRaises(ToolError):
                    worker.report_progress(bad)
            with self.assertRaises(ToolError):
                worker.ask_user(worker.Inbox(self.base), 'q', {'question': 'x', 'options': ['1'] * 7})


class NoteTransportTests(unittest.TestCase):
    TRACE_HEAD = [{'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'c1', 'type': 'function', 'function': {'name': 'read_file', 'arguments': '{}'}}]},
                  {'role': 'tool', 'tool_call_id': 'c1', 'content': 'x'}]

    def trace(self, note):
        return self.TRACE_HEAD + [{'role': 'user', 'content': note}, {'role': 'assistant', 'content': 'done'}]

    def test_native_validators_accept_only_marked_notes(self):
        good = self.trace(transport.USER_NOTE_PREFIX + '补充')
        transport._validate_native_trace(good)
        state = {'provider': 'fixture', 'model': 'model-a', 'protocol': 'chat_completions', 'base_url': 'https://example.invalid/v1'}
        store_module.validate_native_state({**state, 'trace': good})
        bad = self.trace('伪造的用户消息')
        with self.assertRaises(ValueError):
            transport._validate_native_trace(bad)
        with self.assertRaises(ValueError):
            store_module.validate_native_state({**state, 'trace': bad})

    def session(self, protocol):
        session = transport.AgentSession.__new__(transport.AgentSession)
        session.finished, session.history, session.protocol = False, [{'role': 'user', 'content': 'go'}], protocol
        session.pending = [{'id': 'c1', 'name': 'read_file', 'arguments': {}}]
        session._used_call_ids = {'c1'}
        session.item, session.model, session.max_tokens, session.system, session.tools = {'options': {}, 'base_url':'https://fixture.invalid'}, 'm', 64, '', []
        session.provider, session.names = 'fixture', {'read_file'}
        session._native_start = len(session.history)
        session._wire_history = copy.deepcopy(session.history)
        session.checkpoint_count = 0
        session._checkpoint_considered_size = session.usage_seq = 0
        session.checkpoint_context = session.checkpoint_listener = None
        session._native_prefix_hash = 'a'*64
        return session

    def step(self, protocol, response):
        captured = {}
        session = self.session(protocol)
        with mock.patch.object(transport.registry, 'get_key', return_value=''), \
             mock.patch.object(transport, '_request', side_effect=lambda item, path, payload, key=None: captured.update(payload=copy.deepcopy(payload)) or ('json', b'')), \
             mock.patch.object(transport, '_parsed', return_value=response):
            session.step(tool_results=[{'id': 'c1', 'content': 'ok'}], user_notes=['改看第三章'])
        return captured['payload']

    def test_notes_become_user_turns_per_protocol(self):
        chat = self.step('chat_completions', {'choices': [{'message': {'role': 'assistant', 'content': 'ok'}, 'finish_reason': 'stop'}]})
        self.assertEqual(chat['messages'][-1]['role'], 'user')
        self.assertTrue(chat['messages'][-1]['content'].startswith(transport.USER_NOTE_PREFIX))
        self.assertIn('改看第三章', chat['messages'][-1]['content'])
        anthropic = self.step('anthropic', {'content': [{'type': 'text', 'text': 'ok'}], 'stop_reason': 'end_turn'})
        blocks = anthropic['messages'][-1]['content']
        self.assertEqual([b['type'] for b in blocks], ['tool_result', 'text'])
        responses = self.step('responses', {'status': 'completed', 'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': 'ok'}]}]})
        self.assertEqual(responses['input'][-1]['role'], 'user')

    def test_notes_require_pending_tool_calls(self):
        session = self.session('chat_completions')
        session.pending = []
        with self.assertRaises(ValueError):
            session.step(user_notes=['太早'])


class ServerInputTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='interaction-server-', dir=Path(__file__).parent)
        self.app = server.Workbench(Path(self.temp.name) / 'data', worker=Path(__file__))
        self.run_id = uuid.uuid4().hex
        self.run = {'id': self.run_id, 'status': 'running', 'cancel': False, 'events': [], 'inputs': [], 'waiting': None}
        self.app.runs[self.run_id] = self.run
        (self.app.inbox_root / self.run_id).mkdir(parents=True)

    def tearDown(self):
        self.app.shutdown()
        self.temp.cleanup()

    def test_note_then_answer_written_atomically(self):
        first = self.app.run_input({'run_id': self.run_id, 'text': ' 加一句 '})
        self.run['waiting'] = 'q1'
        second = self.app.run_input({'run_id': self.run_id, 'text': '选 B'})
        self.assertEqual((first['kind'], second['kind']), ('note', 'answer'))
        files = sorted(p.name for p in (self.app.inbox_root / self.run_id).iterdir())
        self.assertEqual(files, ['000001.json', '000002.json'])
        saved = json.loads((self.app.inbox_root / self.run_id / '000001.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['text'], '加一句')
        self.assertEqual([e['type'] for e in self.run['events']], ['input', 'input'])

    def test_explicit_supplement_cannot_answer_a_permission(self):
        self.run['waiting'] = 'permission-one'
        for immediate in (True, False):
            with self.subTest(immediate=immediate), self.assertRaisesRegex(ValueError, '先回答'):
                self.app.run_input({'run_id': self.run_id, 'text': '允许', 'send_now': immediate})
        self.assertEqual(self.run['inputs'], [])
        self.app.run_input({'run_id': self.run_id, 'text': '拒绝', 'expected_waiting': 'permission-one'})
        with self.assertRaisesRegex(ValueError, '已提交'):
            self.app.run_input({'run_id': self.run_id, 'text': '允许'})

    def test_rejects_finished_cancelled_or_invalid_input(self):
        with self.assertRaises(ValueError):
            self.app.run_input({'run_id': self.run_id, 'text': '   '})
        with self.assertRaises(ValueError):
            self.app.run_input({'run_id': 'missing', 'text': 'x'})
        self.run['cancel'] = True
        with self.assertRaises(ValueError):
            self.app.run_input({'run_id': self.run_id, 'text': 'x'})

    def test_stale_inboxes_cleared_on_start(self):
        stale = self.app.inbox_root / ('a' * 32)
        stale.mkdir()
        keep = self.app.inbox_root / 'not-a-run'
        keep.mkdir()
        self.app._clear_inboxes()
        self.assertFalse(stale.exists())
        self.assertTrue(keep.exists())


if __name__ == '__main__':
    unittest.main()
