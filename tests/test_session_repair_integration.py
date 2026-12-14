"""Offline cross-turn replay and durable timing regression tests."""
import copy
from contextlib import ExitStack
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers
import transport
import worker
from store import Store
from turn_notes import turn_note, with_turn_note
from test_harness_transport import record, reply, TOOLS


class RepairIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.store = Store(root / 'data')
        project = root / 'project'; project.mkdir()
        self.project = self.store.add_project('fixture', project)
        self.chat = self.store.create_chat(self.project['id'], 'fixture', 'fixture-model')['id']
        self.recall = patch('long_memory.LongMemory.recall', return_value=[])
        self.recall.start(); self.addCleanup(self.recall.stop)

    def add(self, role, text, status='complete'):
        return self.store.add_message(self.chat, role, text, 'fixture', 'fixture-model', status=status)

    def test_three_real_context_builds_preserve_prior_native_wire_prefix(self):
        with patch.object(providers, 'get_provider', return_value=record('anthropic')), \
             patch.object(providers, 'get_key', return_value=''), \
             patch.object(transport, '_request_with_retry', return_value=('json', reply('anthropic', False))):
            previous = []
            for index in range(3):
                user = self.add('user', f'question {index}')
                context = self.store.build_context(self.chat, 'fixture', 'fixture-model', limit_chars=100000)
                answer = self.add('assistant', '', status='pending')
                note = turn_note({'chat_id': self.chat, 'source_message_id': user['id'],
                                  'assistant_message_id': answer['id'], 'turn_context': f'state {index}'})
                self.store.save_turn_note(answer['id'], user['id'], note)
                session = transport.AgentSession('fixture', 'fixture-model',
                    with_turn_note(context['messages'], note), system=context['system'],
                    tools=TOOLS, native_turns=context['native_turns'])
                self.assertEqual(session.history[:len(previous)], previous)
                session.step()
                previous = copy.deepcopy(session.history)
                self.store.save_native_state(answer['id'], session.export_native_state())
                self.store.update_message(answer['id'], content='done', status='complete')
            visible = self.store.get_chat(self.chat)
            self.assertEqual([m['content'] for m in visible['messages'] if m['role'] == 'user'],
                             ['question 0', 'question 1', 'question 2'])
            self.assertNotIn('turn_note', str(visible))

    def test_reference_binding_and_immutability(self):
        user = self.add('user', 'first')
        answer = self.add('assistant', '', status='pending')
        self.store.save_turn_note(answer['id'], user['id'], 'original')
        self.store.save_turn_note(answer['id'], user['id'], 'original')
        with self.assertRaises(ValueError):
            self.store.save_turn_note(answer['id'], user['id'], 'changed')
        next_user = self.add('user', 'second')
        next_answer = self.add('assistant', '', status='pending')
        with self.assertRaises(ValueError):
            self.store.save_turn_note(next_answer['id'], user['id'], 'wrong user')
        self.store.save_turn_note(next_answer['id'], next_user['id'], 'valid')

    def test_request_events_filter_content_deduplicate_and_survive_reopen(self):
        self.add('user', 'fixture')
        answer = self.add('assistant', '', status='pending')
        base = dict(step=1, request_seq=1, attempt=1, timestamp='2026-10-23T00:00:00Z',
                    elapsed_ms=0, stage='start', seq=1, raw_content='PRIVATE', error_code=None)
        self.store.save_request_event(answer['id'], base)
        self.store.save_request_event(answer['id'], base)
        self.store.save_request_event(answer['id'], dict(base, seq=2, stage='error', elapsed_ms=60000,
                                                        http_status=524, error_code='http'))
        self.store.save_request_event(answer['id'], dict(base, seq=3, stage='retry', elapsed_ms=60000))
        self.store.save_request_event(answer['id'], dict(base, seq=4, attempt=2))
        self.store.save_request_event(answer['id'], dict(base, seq=5, attempt=2, stage='complete', elapsed_ms=500))
        self.store.update_message(answer['id'], content='done', status='complete')
        reopened = Store(self.store.data_dir)
        events = reopened.get_request_events(answer['id'])
        self.assertEqual(len(events), 5)
        self.assertNotIn('PRIVATE', str(events))
        summary = reopened.get_chat(self.chat)['messages'][-1]['requests']
        self.assertEqual((summary['requests'], summary['attempts'], summary['errors'], summary['elapsed_ms']), (1, 2, 1, 60500))
        with self.assertRaises(ValueError):
            reopened.save_request_event(answer['id'], dict(base, seq=6))

    def test_server_stale_snapshot_cannot_downgrade_or_lose_terminal_command(self):
        self.add('user', 'run command')
        answer = self.add('assistant', '', status='pending')
        terminal = dict(name='run_command', arguments={'script': 'fixture'}, call_id='launch',
                        status='error', result={'ok': False, 'result': {
                            'session_id': 'session', 'running': False, 'cancelled': True, 'stdout': 'saved'}})
        self.store.save_tools(answer['id'], [terminal])
        stale = copy.deepcopy(terminal)
        stale['result'] = {'ok': True, 'result': {'session_id': 'session', 'running': True}}
        self.store.save_tools(answer['id'], [stale])
        self.assertEqual(self.store.get_chat(self.chat)['messages'][-1]['tools'], [terminal])
        self.store.save_tools(answer['id'], [])
        self.assertEqual(self.store.get_chat(self.chat)['messages'][-1]['tools'], [terminal])

    def test_worker_cancels_unfinished_command_before_any_final_success(self):
        import harness_eval
        with ExitStack() as stack:
            harness_eval.isolate(stack)
            h = harness_eval.Harness(Path(self.temp.name) / 'worker')
            h.run([[{'id': 'launch', 'name': 'run_command', 'arguments': {
                'script': 'Write-Output fixture-start; Start-Sleep -Seconds 30',
                'yield_seconds': 1, 'timeout': 60}}]], stack)
            self.assertEqual(h.error.code, 'command_unsettled')
            self.assertFalse(any(e['type'] in ('result', 'native_state') for e in h.events))
            self.assertFalse(any(e['type'] == 'text' and e.get('segment', {}).get('final') for e in h.events))
            receipt = h.store.get_history_evidence(h.chat, 'fixture', 'model', h.assistant['id'], 'launch')
            self.assertTrue(json.loads(receipt['content'])['cancelled'])
            self.assertEqual(h.executed, [('run_command', 'launch')])

    def test_cleanup_error_preserves_original_request_error(self):
        from types import SimpleNamespace
        from providers import MicuError
        primary = MicuError('http_error', 'HTTP 524')
        def broken():
            raise RuntimeError('private cleanup details')
        tools = SimpleNamespace(close=broken, settle_command_sessions=lambda **kw: broken())
        def run(request, **kwargs):
            kwargs['tools_factory']()
            raise primary
        events = []
        with patch.object(worker, '_run', side_effect=run), patch.object(worker, 'emit', side_effect=lambda kind, **v: events.append(v)):
            with self.assertRaises(MicuError) as caught:
                worker.run({}, tools_factory=lambda: tools)
        self.assertIs(caught.exception, primary)
        self.assertNotIn('private cleanup details', str(events))

    def test_worker_persists_http_attempts_before_emitting_them(self):
        import harness_eval
        retry = transport._request_with_retry
        with ExitStack() as stack:
            harness_eval.isolate(stack)
            h = harness_eval.Harness(Path(self.temp.name) / 'timing')
            provider = record('chat_completions'); provider['model'] = 'model'
            stack.enter_context(patch.object(providers, 'get_provider', return_value=provider))
            stack.enter_context(patch.object(providers, 'get_key', return_value=''))
            stack.enter_context(patch.object(transport, 'configure'))
            stack.enter_context(patch.object(transport, '_request', return_value=('json', reply('chat_completions'))))
            stack.enter_context(patch.object(transport, '_request_with_retry', retry))
            events, committed = [], []
            def emit(kind, **values):
                if kind == 'request':
                    saved = h.store.get_request_events(h.assistant['id'])
                    committed.append(bool(saved and saved[-1] == values['event']))
                    events.append(values['event'])
            stack.enter_context(patch.object(worker, 'emit', side_effect=emit))
            self.assertEqual(worker.run(h.request, tools_factory=h._factory()), 0)
            self.assertEqual([e['stage'] for e in events], ['start', 'complete'])
            self.assertEqual([e['step'] for e in events], [1, 1])
            self.assertEqual(committed, [True, True])

    def test_poll_receipt_reads_original_archive_only_for_same_session(self):
        import harness_eval
        with ExitStack() as stack:
            harness_eval.isolate(stack)
            h = harness_eval.Harness(Path(self.temp.name) / 'poll')
            def poll(harness):
                output = json.loads(harness.tool_results[-1][0]['content'])['result']
                return [{'id': 'poll', 'name': 'command_session', 'arguments': {
                    'session_id': output['session_id'], 'wait_seconds': 10}}]
            h.run([[{'id': 'launch', 'name': 'run_command', 'arguments': {
                'script': 'Start-Sleep -Seconds 2; Write-Output POLL_ARCHIVE_MARKER',
                'yield_seconds': 1, 'timeout': 30}}], poll], stack)
            self.assertIsNone(h.error)
            evidence = h.store.get_history_evidence(h.chat, 'fixture', 'model', h.assistant['id'], 'poll')
            self.assertIn('POLL_ARCHIVE_MARKER', evidence['content'])
            ledger = h.store.get_chat(h.chat)['messages'][-1]['tools']
            for mutation in ('session', 'launch', 'message', 'hash'):
                with self.subTest(mutation=mutation):
                    forged = copy.deepcopy(ledger)
                    entry = next(row for row in forged if row.get('call_id') == 'poll')
                    output = entry['result']['result']
                    if mutation == 'session': output['session_id'] = 'unrelated'
                    elif mutation == 'launch': output['output_evidence']['call_id'] = 'other'
                    elif mutation == 'message': output['output_evidence']['message_id'] = 'f' * 32
                    else: output['output_evidence']['source_sha256'] = 'f' * 64
                    h.store.save_tools(h.assistant['id'], forged)
                    with self.assertRaises(ValueError):
                        h.store.get_history_evidence(h.chat, 'fixture', 'model', h.assistant['id'], 'poll')


if __name__ == '__main__':
    unittest.main()
