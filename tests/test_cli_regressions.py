"""CLI terminal-state, retry and Windows launch regressions; synthetic only."""
import json
import os
from pathlib import Path
import sys
import unittest
import uuid
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from test_cli_agy import AgyTestBase
import cli_agy


def feed_result(mapper, *, status='SUCCESS', reason='', text='partial output', conversation='new-conv'):
    mapper.feed(json.dumps({'event': 'init', 'conversation_id': conversation, 'init': {}}))
    mapper.feed(json.dumps({'event': 'result', 'result': {
        'status': status, 'finished_reason': reason, 'response': text,
        'conversation_id': conversation, 'usage': {'input_tokens': 5, 'output_tokens': 3}}}))


class TerminalAndRetryTests(AgyTestBase):
    def call(self, execute, **kwargs):
        events = []
        with mock.patch.object(cli_agy, '_execute', execute):
            code = cli_agy.run(self.request(**kwargs), lambda kind, **value: events.append({'type': kind, **value}))
        return code, events

    def test_unsuccessful_terminal_states_preserve_text_and_usage_without_result(self):
        for status, reason in [('ERROR', ''), ('ERROR', 'error'), ('SUCCESS', 'print_timeout'),
                               ('SUCCESS', 'interrupted'), (None, '')]:
            with self.subTest(status=status, reason=reason):
                def execute(command, cwd, mapper, timeout_seconds=0):
                    feed_result(mapper, status=status, reason=reason)
                    return 0, ''
                code, events = self.call(execute)
                self.assertEqual(code, 1)
                self.assertEqual(events[-1]['type'], 'error')
                self.assertFalse(any(event['type'] == 'result' for event in events))
                self.assertEqual([event['text'] for event in events if event['type'] == 'text'], ['partial output'])
                self.assertEqual([event['raw']['output_tokens'] for event in events if event['type'] == 'usage'], [3])

    def test_nonzero_exit_and_missing_result_keep_received_text(self):
        for exit_code in (0, 3):
            with self.subTest(exit_code=exit_code):
                def execute(command, cwd, mapper, timeout_seconds=0):
                    mapper.feed(json.dumps({'event': 'step_update', 'step_update': {
                        'step_type': 'agent_response', 'state': 'ACTIVE', 'text_delta': 'partial delta'}}))
                    return exit_code, 'synthetic failure'
                code, events = self.call(execute)
                self.assertEqual(code, 1)
                self.assertEqual([event['text'] for event in events if event['type'] == 'text'], ['partial delta'])
                self.assertEqual(events[-1]['type'], 'error')

    def test_unrelated_errors_do_not_retry_or_forget_binding(self):
        for error in ('connection refused', 'authentication failed', 'model not found',
                      'invalid conversation arguments', 'no such file', 'request failed'):
            with self.subTest(error=error):
                cli_agy.save_conversation(self.data, 'chat_1', 'old-conv')
                calls = []
                def execute(command, cwd, mapper, timeout_seconds=0):
                    calls.append(command)
                    return 1, error
                code, events = self.call(execute)
                self.assertEqual(code, 1)
                self.assertEqual(len(calls), 1)
                self.assertEqual(cli_agy.load_conversation(self.data, 'chat_1'), 'old-conv')

    def test_any_received_activity_prevents_missing_conversation_retry(self):
        activity = [
            '{broken init json',
            json.dumps({'event': 'step_update', 'step_update': {'step_type': 'tool', 'step_index': 1,
                        'state': 'DONE', 'tool_name': 'write_file', 'tool_info': {'parameters': {}}}}),
            json.dumps({'event': 'step_update', 'step_update': {'step_type': 'agent_response',
                        'state': 'ACTIVE', 'text_delta': 'already started'}}),
            json.dumps({'event': 'unknown_future_event'}),
        ]
        for line in activity:
            with self.subTest(line=line):
                cli_agy.save_conversation(self.data, 'chat_1', 'old-conv')
                calls = []
                def execute(command, cwd, mapper, timeout_seconds=0):
                    calls.append(command)
                    mapper.feed(line)
                    return 1, 'Error: conversation not found'
                code, events = self.call(execute)
                self.assertEqual(code, 1)
                self.assertEqual(len(calls), 1)
                self.assertEqual(cli_agy.load_conversation(self.data, 'chat_1'), 'old-conv')

    def test_failed_fresh_retry_preserves_original_binding(self):
        cli_agy.save_conversation(self.data, 'chat_1', 'old-conv')
        calls = []
        def execute(command, cwd, mapper, timeout_seconds=0):
            calls.append(command)
            return 1, 'Error: conversation not found' if len(calls) == 1 else 'connection refused'
        code, events = self.call(execute)
        self.assertEqual(code, 1)
        self.assertEqual(len(calls), 2)
        self.assertIn('--conversation', calls[0])
        self.assertNotIn('--conversation', calls[1])
        self.assertEqual(cli_agy.load_conversation(self.data, 'chat_1'), 'old-conv')

    def test_explicit_missing_conversation_can_start_one_fresh_attempt(self):
        cli_agy.save_conversation(self.data, 'chat_1', 'old-conv')
        calls = []
        def execute(command, cwd, mapper, timeout_seconds=0):
            calls.append(command)
            if len(calls) == 1:
                return 1, 'Error: conversation not found'
            feed_result(mapper, text='finished', conversation='replacement-conv')
            return 0, ''
        code, events = self.call(execute)
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 2)
        self.assertEqual(cli_agy.load_conversation(self.data, 'chat_1'), 'replacement-conv')
        self.assertEqual(events[-1]['type'], 'result')

    @unittest.skipUnless(os.name == 'nt', 'Windows CreateProcess length boundary')
    def test_long_user_message_uses_stdin_with_original_binding(self):
        cli_agy.save_conversation(self.data, 'chat_1', 'old-conv')
        prompt = '多行😀\n' * 10000
        def execute(command, cwd, mapper, stdin_text, timeout_seconds=0):
            self.assertEqual(stdin_text, prompt)
            self.assertNotIn(prompt, command)
            self.assertEqual(command[command.index('--input-format') + 1], 'stream-json')
            self.assertEqual(command[command.index('--conversation') + 1], 'old-conv')
            feed_result(mapper, text='ok', conversation='old-conv')
            return 0, ''
        with mock.patch.object(cli_agy, '_execute', execute):
            code, events = self.run_agy(messages=[{'role': 'user', 'content': prompt}])
        self.assertEqual((code, events[-1]['text']), (0, 'ok'))
        self.assertEqual(cli_agy.load_conversation(self.data, 'chat_1'), 'old-conv')

    def test_windows_length_uses_escaped_utf16_and_includes_options(self):
        cli_agy._check_command_length(['x' * 32766], windows=True)
        for command in (['x' * 32767], ['"' * 18000], ['😀' * 18000],
                        ['agy.exe', '-p', 'x' * 30000, '--settings', 'y' * 4000]):
            with self.subTest(lengths=[len(part) for part in command]):
                with self.assertRaises(cli_agy.AgyError) as caught:
                    cli_agy._check_command_length(command, windows=True)
                self.assertEqual(caught.exception.code, 'cli_agy_prompt_too_long')


class ServerSettlementTests(AgyTestBase):
    def setUp(self):
        super().setUp()
        import providers
        previous = providers._DATA
        self.addCleanup(lambda: setattr(providers, '_DATA', previous))

    def execute_synthetic(self, status, reason):
        import server
        source = self.dir / ('source-' + uuid.uuid4().hex)
        source.mkdir()
        (source / 'file.txt').write_text('ORIGINAL', encoding='utf-8')
        script = self.dir / 'fake_worker.py'
        script.write_text('''import sys,json,pathlib
sys.path.insert(0, ROOT_LITERAL)
import mw_paths
import cli_agy
request=json.loads(sys.stdin.read())
cli_agy.AGY_COMMAND=['fake']
def fake(command,cwd,mapper,timeout_seconds=0):
 pathlib.Path(cwd,'file.txt').write_text('PARTIAL_EDIT',encoding='utf-8')
 mapper.feed(json.dumps({'event':'init','conversation_id':'fake-conv','init':{}}))
 mapper.feed(json.dumps({'event':'result','result':{'status':request['probe_status'],'finished_reason':request['probe_reason'],'response':'partial result'}}))
 return 0,''
cli_agy._execute=fake
sys.exit(cli_agy.run(request,lambda kind,**values:print(json.dumps({'type':kind,**values}),flush=True)))
'''.replace('ROOT_LITERAL', repr(str(ROOT))), encoding='utf-8')
        app = server.Workbench(self.dir / ('app-' + uuid.uuid4().hex), worker=script)
        project = app.store.add_project('Synthetic', source)
        chat = app.store.create_chat(project['id'], 'agy_cli', 'fake-model')
        user = app.store.add_message(chat['id'], 'user', 'synthetic', 'agy_cli', 'fake-model')
        assistant = app.store.add_message(chat['id'], 'assistant', '', 'agy_cli', 'fake-model', status='pending')
        run = {'id': uuid.uuid4().hex, 'chat_id': chat['id'], 'message_id': assistant['id'], 'status': 'running',
               'events': [], 'process': None, 'group': None, 'text': '', 'cancel': False, 'agent': True,
               'tools': [], 'inputs': [], 'waiting': None, 'mode': 'full', 'project_id': project['id'],
               'dev_copy_plan': {'source': str(source), 'origins': [str(source)], 'shared_root': str(source),
                                 'target': str(source), 'reason': 'same_project'}}
        app.runs[run['id']] = run
        req = self.request(workspace=str(source), data_dir=str(app.data_dir), chat_id=chat['id'], run_id=run['id'],
                           project_id=project['id'], assistant_message_id=assistant['id'], source_message_id=user['id'],
                           auto_handoff_enabled=False, probe_status=status, probe_reason=reason, mode='full')
        with mock.patch.object(app.auto_memory, 'wake'):
            app.execute(run, req)
        return source, run, app.store.get_chat(chat['id'])['messages'][-1]

    def test_failed_or_timed_out_cli_keeps_copy_and_partial_output(self):
        for status, reason in [('ERROR', 'error'), ('SUCCESS', 'print_timeout'), ('SUCCESS', 'interrupted')]:
            with self.subTest(status=status, reason=reason):
                source, run, message = self.execute_synthetic(status, reason)
                self.assertEqual(run['status'], 'error')
                self.assertNotEqual(run['host_result']['status'], 'merged')
                self.assertEqual((source / 'file.txt').read_text(), 'ORIGINAL')
                self.assertIn('partial result', message['content'])
                self.assertEqual(message['status'], 'error')
                self.assertTrue(any(event.get('type') == 'error' for event in run['events']))

    def test_successful_cli_still_merges(self):
        source, run, message = self.execute_synthetic('SUCCESS', '')
        self.assertEqual(run['status'], 'complete')
        self.assertEqual(run['host_result']['status'], 'merged')
        self.assertEqual((source / 'file.txt').read_text(), 'PARTIAL_EDIT')
        self.assertEqual(message['status'], 'complete')


if __name__ == '__main__':
    unittest.main()
