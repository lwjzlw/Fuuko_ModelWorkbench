"""Host continuation keeps real command work and native protocol histories."""
import copy
from contextlib import ExitStack
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import native_tools
import providers
import transport
import worker
from context_state import HOST_NOTE_PREFIX, USER_NOTE_PREFIX
from store import Store, validate_native_state
from test_harness_transport import record, reply, TOOLS


class HostContinuationTransportTests(unittest.TestCase):
    def test_checkpoints_preserve_separate_host_and_human_origins(self):
        from context_checkpoint import build_checkpoint
        from test_harness_checkpoint import trace_for, text_of
        for protocol in ('chat_completions', 'anthropic', 'responses'):
            with self.subTest(protocol=protocol):
                trace = trace_for(protocol, count=1)
                text = HOST_NOTE_PREFIX + '\nA command is still running.'
                host = {'role': 'user', 'content': text if protocol != 'responses'
                        else [{'type': 'input_text', 'text': text}]}
                trace.append(host)
                before = copy.deepcopy(trace)
                checkpoint = build_checkpoint([], trace, protocol)
                self.assertEqual(text_of(checkpoint[-1]), text)
                self.assertTrue(text_of(checkpoint[-2]).startswith(USER_NOTE_PREFIX))
                self.assertEqual(trace, before)

    def test_three_protocols_resume_export_and_restore_without_rewriting_prefix(self):
        for protocol in ('chat_completions', 'anthropic', 'responses'):
            with self.subTest(protocol=protocol), ExitStack() as stack:
                stack.enter_context(patch.object(providers, 'get_provider', return_value=record(protocol)))
                stack.enter_context(patch.object(providers, 'get_key', return_value=''))
                send = stack.enter_context(patch.object(transport, '_request_with_retry', return_value=('json', reply(protocol))))
                session = transport.AgentSession('fixture', 'fixture-model', [{'role': 'user', 'content': 'task'}], tools=TOOLS)
                session.step()
                prefix = copy.deepcopy(session.history)
                wire = copy.deepcopy(session._wire_history)
                self.assertTrue(session.resume_with_host_notice('A command is still running.'))
                self.assertEqual(session.history[:-1], prefix)
                self.assertEqual(session._wire_history[:-1], wire)
                self.assertIn(HOST_NOTE_PREFIX, json.dumps(session.history, ensure_ascii=False))
                self.assertNotIn(USER_NOTE_PREFIX, json.dumps(session.history, ensure_ascii=False))
                session.step(user_notes=['Keep the revised scope.'])
                exported = session.export_native_state()
                validate_native_state(exported)
                restored = transport.AgentSession('fixture', 'fixture-model', [
                    {'role': 'user', 'content': 'task'}, {'role': 'assistant', 'content': 'done'},
                    {'role': 'user', 'content': 'next'}], tools=TOOLS, native_turns=[{'index': 1, **exported}])
                self.assertIn(HOST_NOTE_PREFIX, json.dumps(restored.history, ensure_ascii=False))
                self.assertIn(USER_NOTE_PREFIX, json.dumps(restored.history, ensure_ascii=False))
                self.assertIn('Keep the revised scope.', json.dumps(restored.history, ensure_ascii=False))
                self.assertEqual(session.history[:len(prefix)], prefix)
                self.assertEqual(send.call_count, 2)

    def test_partial_tool_call_cannot_be_resumed_or_executed(self):
        for protocol in ('chat_completions', 'anthropic', 'responses'):
            raw = reply(protocol, True)
            if protocol == 'chat_completions': raw['choices'][0]['finish_reason'] = 'length'
            elif protocol == 'anthropic': raw['stop_reason'] = 'max_tokens'
            else: raw.update(status='incomplete', incomplete_details={'reason': 'max_output_tokens'})
            with self.subTest(protocol=protocol), patch.object(providers, 'get_provider', return_value=record(protocol)), \
                 patch.object(providers, 'get_key', return_value=''), \
                 patch.object(transport, '_request_with_retry', return_value=('json', raw)):
                session = transport.AgentSession('fixture', 'fixture-model', [{'role': 'user', 'content': 'task'}], tools=TOOLS)
                response = session.step()
                before = copy.deepcopy(session.history)
                self.assertEqual(response['calls'], [])
                self.assertFalse(session.resume_with_host_notice('continue'))
                self.assertEqual(session.history, before)

    def test_responses_incomplete_message_status_requires_fresh_context(self):
        raw = reply('responses')
        raw.update(status='incomplete', incomplete_details={'reason': 'max_output_tokens'})
        raw['output'][-1]['status'] = 'incomplete'
        with patch.object(providers, 'get_provider', return_value=record('responses')), \
             patch.object(providers, 'get_key', return_value=''), \
             patch.object(transport, '_request_with_retry', return_value=('json', raw)):
            session = transport.AgentSession('fixture', 'fixture-model', [{'role': 'user', 'content': 'task'}])
            session.step()
            original = copy.deepcopy(session.history)
            self.assertFalse(session.resume_with_host_notice('continue'))
            self.assertEqual(session.history, original)


class HostContinuationWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='host-continuation-')
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.project = root / 'project'; self.project.mkdir()
        self.store = Store(root / 'data')
        project = self.store.add_project('fixture', str(self.project))
        self.chat = self.store.create_chat(project['id'], 'fixture', 'fixture-model')
        user = self.store.add_message(self.chat['id'], 'user', 'Complete the task.')
        self.assistant = self.store.add_message(self.chat['id'], 'assistant', '', 'fixture', 'fixture-model', status='pending')
        self.request = worker.checked_request({'provider': 'fixture', 'model': 'fixture-model',
            'workspace': str(self.project), 'data_dir': str(root / 'data'), 'run_id': 'continuation',
            'project_id': project['id'], 'chat_id': self.chat['id'], 'source_message_id': user['id'],
            'assistant_message_id': self.assistant['id'], 'mode': 'full', 'max_steps': 7,
            'messages': [{'role': 'user', 'content': user['content']}]})
        self.events, self.sent = [], []

    def run_case(self, callback, protocol='chat_completions', **request):
        self.assistant = self.store.add_message(self.chat['id'], 'assistant', '', 'fixture', 'fixture-model', status='pending')
        request = {'assistant_message_id': self.assistant['id'], **request}
        def factory(*args, **kwargs):
            self.tools = native_tools.NativeTools(*args, **kwargs)
            return self.tools
        def send(item, path, payload, **kwargs):
            self.sent.append(copy.deepcopy(payload))
            return 'json', callback(len(self.sent))
        with ExitStack() as stack:
            stack.enter_context(patch('long_memory.LongMemory.recall', return_value=[]))
            stack.enter_context(patch.object(transport, 'configure'))
            stack.enter_context(patch.object(providers, 'get_provider', return_value=record(protocol)))
            stack.enter_context(patch.object(providers, 'get_key', return_value=''))
            stack.enter_context(patch.object(transport, '_request_with_retry', side_effect=send))
            stack.enter_context(patch.object(worker, 'emit', side_effect=lambda kind, **v: self.events.append({'type': kind, **v})))
            return worker.run({**self.request, **request}, tools_factory=factory)

    @staticmethod
    def command(name, args, identity):
        raw = reply('chat_completions', True)
        raw['choices'][0]['message']['tool_calls'] = [{'id': identity, 'type': 'function',
            'function': {'name': name, 'arguments': json.dumps(args)}}]
        return raw

    @unittest.skipUnless(os.name == 'nt', 'PowerShell integration')
    def test_full_parent_and_child_early_final_polls_live_command(self):
        for depth in (0, 1):
            with self.subTest(depth=depth):
                self.events.clear(); self.sent.clear()
                def callback(step):
                    if step == 1:
                        return self.command('run_command', {'script': 'Start-Sleep -Seconds 3; Write-Output HOST_RECOVERY_OK',
                            'yield_seconds': 1, 'timeout': 20}, f'launch-{depth}')
                    if step == 3:
                        sessions = {**self.tools.command_sessions, **self.tools._command_completed}
                        return self.command('command_session', {'session_id': next(iter(sessions)), 'wait_seconds': 10}, f'poll-{depth}')
                    return reply('chat_completions')
                self.assertEqual(self.run_case(callback, delegation_depth=depth), 0)
                self.assertEqual(len(self.sent), 4)
                phases = [e for e in self.events if e.get('phase') == 'command_continuation']
                self.assertEqual(len(phases), 1)
                texts = [e for e in self.events if e['type'] == 'text']
                self.assertFalse(texts[0]['segment']['final'])
                self.assertTrue(texts[-1]['segment']['final'])
                terminal = self.tools._command_terminal[f'launch-{depth}']['result']['result']
                self.assertNotIn('cancelled', terminal)
                self.assertEqual(terminal['exit_code'], 0)
                self.assertIn('HOST_RECOVERY_OK', terminal['stdout'])
                self.assertFalse(any(e['type'] == 'input_ack' or e.get('name') == 'user_followup' for e in self.events))
                native = next(e['state'] for e in self.events if e['type'] == 'native_state')
                validate_native_state(native)
                users = [m['content'] for m in self.store.get_chat(self.chat['id'])['messages'] if m['role'] == 'user']
                self.assertEqual(users, ['Complete the task.'])

    @unittest.skipUnless(os.name == 'nt', 'PowerShell integration')
    def test_ignored_running_notices_are_bounded_and_never_final(self):
        def callback(step):
            if step == 1:
                return self.command('run_command', {'script': 'Start-Sleep -Seconds 30',
                    'yield_seconds': 1, 'timeout': 40}, 'ignored-launch')
            return reply('chat_completions')
        with self.assertRaises(native_tools.ToolError) as caught:
            self.run_case(callback)
        self.assertEqual(caught.exception.code, 'command_unsettled')
        self.assertEqual(len(self.sent), 4)
        self.assertEqual(sum(e.get('phase') == 'command_continuation' for e in self.events), 2)
        self.assertFalse(any(e['type'] == 'result' or e.get('segment', {}).get('final') for e in self.events))
        self.assertTrue(self.tools._command_terminal['ignored-launch']['result']['result']['cancelled'])

    @unittest.skipUnless(os.name == 'nt', 'PowerShell integration')
    def test_finished_command_notifies_once_and_unreviewed_failure_stays_error(self):
        for exit_code in (0, 7):
            with self.subTest(exit_code=exit_code):
                self.events.clear(); self.sent.clear()
                def callback(step):
                    if step == 1:
                        return self.command('run_command', {'script': f'Start-Sleep -Seconds 2; exit {exit_code}',
                            'yield_seconds': 1, 'timeout': 20}, f'finished-{exit_code}')
                    if step == 2:
                        sessions = {**self.tools.command_sessions, **self.tools._command_completed}
                        self.assertTrue(next(iter(sessions.values()))['done'].wait(10))
                    return reply('chat_completions')
                if exit_code:
                    with self.assertRaises(native_tools.ToolError) as caught:
                        self.run_case(callback)
                    self.assertEqual(caught.exception.code, 'command_unsettled')
                    self.assertFalse(any(e['type'] == 'result' for e in self.events))
                else:
                    self.assertEqual(self.run_case(callback), 0)
                self.assertEqual(len(self.sent), 3)
                notices = [e for e in self.events if e.get('phase') == 'command_continuation']
                self.assertEqual([(e['running'], e['completed']) for e in notices], [(0, 1)])

    @unittest.skipUnless(os.name == 'nt', 'PowerShell integration')
    def test_last_step_does_not_schedule_command_recovery(self):
        def callback(step):
            if step == 1:
                return self.command('run_command', {'script': 'Start-Sleep -Seconds 30',
                    'yield_seconds': 1, 'timeout': 40}, 'last-step')
            return reply('chat_completions')
        with self.assertRaises(native_tools.ToolError) as caught:
            self.run_case(callback, max_steps=2)
        self.assertEqual(caught.exception.code, 'command_unsettled')
        self.assertEqual(len(self.sent), 2)
        self.assertFalse(any(e.get('phase') == 'command_continuation' for e in self.events))
        self.assertTrue(self.tools._command_terminal['last-step']['result']['result']['cancelled'])

    def test_text_only_output_limit_continues_once_for_all_protocols(self):
        for protocol in ('chat_completions', 'anthropic', 'responses'):
            with self.subTest(protocol=protocol):
                self.events.clear(); self.sent.clear()
                def callback(step):
                    raw = reply(protocol)
                    if step == 1:
                        if protocol == 'chat_completions': raw['choices'][0]['finish_reason'] = 'length'
                        elif protocol == 'anthropic': raw['stop_reason'] = 'max_tokens'
                        else: raw.update(status='incomplete', incomplete_details={'reason': 'max_output_tokens'})
                    return raw
                self.assertEqual(self.run_case(callback, protocol), 0)
                self.assertEqual(len(self.sent), 2)
                self.assertEqual(sum(e.get('phase') == 'output_continuation' for e in self.events), 1)
                native = next(e['state'] for e in self.events if e['type'] == 'native_state')
                validate_native_state(native)
                self.store.save_native_state(self.assistant['id'], native)
                for identity in (self.request['source_message_id'], self.assistant['id']):
                    with self.assertRaises(ValueError):
                        self.store.save_task_state(self.chat['id'], 'fixture', 'fixture-model', {
                            'constraints': [{'text': 'host is not human evidence', 'sources': [{
                                'message_id': identity, 'quote': HOST_NOTE_PREFIX}]}]})

    def test_no_extra_request_after_budget_and_consecutive_length_failure(self):
        def callback(step):
            raw = reply('chat_completions'); raw['choices'][0]['finish_reason'] = 'length'
            return raw
        for budget, count in ((1, 1), (7, 2)):
            self.events.clear(); self.sent.clear()
            with self.subTest(budget=budget), self.assertRaises(native_tools.ToolError) as caught:
                self.run_case(callback, max_steps=budget)
            self.assertEqual(caught.exception.code, 'incomplete')
            self.assertEqual(len(self.sent), count)
            self.assertFalse(any(e['type'] == 'result' for e in self.events))

    def test_real_user_note_arriving_during_recovery_is_delivered_separately(self):
        run_id = 'b' * 32
        folder = Path(self.request['data_dir']) / 'run-inbox' / run_id
        folder.mkdir(parents=True)
        def callback(step):
            raw = reply('chat_completions')
            if step == 1:
                (folder / '000001.json').write_text(json.dumps({'id': 'human-one',
                    'text': 'Keep the revised scope.'}), encoding='utf-8')
                raw['choices'][0]['finish_reason'] = 'length'
            return raw
        self.assertEqual(self.run_case(callback, run_id=run_id, interactive=True), 0)
        wire = json.dumps(self.sent[1], ensure_ascii=False)
        self.assertIn(HOST_NOTE_PREFIX, wire)
        self.assertIn(USER_NOTE_PREFIX, wire)
        self.assertIn('Keep the revised scope.', wire)
        self.assertEqual([e['ids'] for e in self.events if e['type'] == 'input_ack'], [['human-one']])
        self.assertEqual([e['call_id'] for e in self.events if e.get('name') == 'user_followup'], ['note-human-one'])
        validate_native_state(next(e['state'] for e in self.events if e['type'] == 'native_state'))

    def test_model_view_is_after_canonical_persistence(self):
        (self.project / 'source.txt').write_text('A short file.', encoding='utf-8')
        def callback(step):
            return self.command('read_file', {'path': 'source.txt'}, 'read') if step == 1 else reply('chat_completions')
        self.assertEqual(self.run_case(callback), 0)
        ledger = self.store.get_chat(self.chat['id'])['messages'][-1]['tools']
        canonical = next(row['result']['result'] for row in ledger if row['call_id'] == 'read')
        self.assertIn('requested_max_bytes', canonical)
        wire = next(row['content'] for row in self.sent[1]['messages'] if row.get('tool_call_id') == 'read')
        self.assertNotIn('requested_max_bytes', json.loads(wire)['result'])
        self.assertEqual(json.loads(wire)['result']['content'], canonical['content'])


if __name__ == '__main__':
    unittest.main()
