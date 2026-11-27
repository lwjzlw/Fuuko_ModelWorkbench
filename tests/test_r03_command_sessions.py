"""R03: long commands can yield, be polled for new output and be cancelled."""
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import native_tools  # noqa: E402
from native_tools import NativeTools, ToolError  # noqa: E402


@unittest.skipUnless(os.name == 'nt', 'Windows PowerShell process trees')
class CommandSessionTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix='r03-')
        root = Path(self.folder.name)
        (root / 'project').mkdir()
        self.tools = NativeTools({'provider': 'fixture', 'model': 'm', 'mode': 'full',
                                  'workspace': str(root / 'project'), 'data_dir': str(root / 'data'),
                                  'run_id': 'r03', 'project_id': 'p', 'messages': [{'role': 'user', 'content': 'q'}]})

    def tearDown(self):
        self.tools.close()
        self.folder.cleanup()

    def test_short_command_without_yield_is_unchanged(self):
        result = self.tools.call('run_command', {'script': 'Write-Output short-ok'})
        self.assertEqual(result['exit_code'], 0)
        self.assertIn('short-ok', result['stdout'])
        self.assertNotIn('session_id', result)

    def test_yield_then_poll_until_finished(self):
        script = 'Write-Output first; Start-Sleep -Seconds 8; Write-Output second'
        started = time.monotonic()
        result = self.tools.call('run_command', {'script': script, 'yield_seconds': 1})
        self.assertLess(time.monotonic() - started, 7)
        self.assertTrue(result['running'])
        sid = result['session_id']
        # PowerShell cold start can exceed a second: poll while running until
        # 'first' arrives, proving output is visible before the command ends.
        seen = result['new_output']['stdout']
        while 'first' not in seen:
            step = self.tools.call('command_session', {'session_id': sid, 'wait_seconds': 1})
            self.assertTrue(step['running'], 'finished before first output was visible')
            seen += step['new_output']['stdout']
        final = self.tools.call('command_session', {'session_id': sid, 'wait_seconds': 30})
        self.assertFalse(final['running'])
        self.assertEqual(final['exit_code'], 0)
        self.assertIn('second', final['stdout'])
        self.assertNotIn(sid, self.tools.command_sessions)
        with self.assertRaises(ToolError):
            self.tools.call('command_session', {'session_id': sid})

    def test_fast_command_with_yield_returns_final_result(self):
        result = self.tools.call('run_command', {'script': 'Write-Output quick', 'yield_seconds': 10})
        self.assertFalse(result['running'])
        self.assertIn('quick', result['stdout'])
        self.assertEqual(self.tools.command_sessions, {})

    def test_cancel_kills_process_tree(self):
        result = self.tools.call('run_command', {'script': 'Write-Output go; Start-Sleep -Seconds 60', 'yield_seconds': 1})
        session = self.tools.command_sessions[result['session_id']]
        pid = session['process'].process.pid
        cancelled = self.tools.call('command_session', {'session_id': result['session_id'], 'action': 'cancel'})
        self.assertTrue(cancelled['cancelled'])
        self.assertIsNotNone(session['process'].process.poll())
        self.assertEqual(self.tools.command_sessions, {})
        self.assertFalse(Path(session['folder']).exists())
        self.assertGreater(pid, 0)

    def test_timeout_still_applies_to_sessions(self):
        result = self.tools.call('run_command', {'script': 'Start-Sleep -Seconds 60', 'timeout': 2, 'yield_seconds': 1})
        final = self.tools.call('command_session', {'session_id': result['session_id'], 'wait_seconds': 30})
        self.assertTrue(final['timed_out'])
        self.assertFalse(final['running'])

    def test_timeout_without_poll_terminates_the_process(self):
        result = self.tools.call('run_command', {'script': 'Start-Sleep -Seconds 60', 'timeout': 2, 'yield_seconds': 1})
        session = self.tools.command_sessions[result['session_id']]
        self.assertTrue(session['done'].wait(8), 'watchdog did not finish without a poll')
        self.assertIsNotNone(session['process'].process.poll())
        self.assertTrue(session['result']['timed_out'])

    def bind_tools(self, **extra):
        old = self.tools
        project = old.store.add_project('fixture', str(old.workspace))
        chat = old.store.create_chat(project['id'], 'fixture', 'm')
        user = old.store.add_message(chat['id'], 'user', 'run the fixture')
        assistant = old.store.add_message(chat['id'], 'assistant', '', 'fixture', 'm', status='pending')
        self.tools = NativeTools({**old.request, 'project_id': project['id'], 'chat_id': chat['id'],
            'source_message_id': user['id'], 'assistant_message_id': assistant['id'], **extra})
        old.close()

    def test_terminal_output_is_saved_to_launch_call_before_poll_and_drained_once(self):
        self.bind_tools()
        args = {'script': 'Write-Output ("a" * 30000); Write-Output middle-marker; Start-Sleep -Seconds 3; Write-Output tail-marker',
                'yield_seconds': 1}
        initial = self.tools.call_bound('run_command', args, 'launch-call')
        self.assertTrue(initial['running'])
        self.tools.record_tool_receipt('run_command', args, {'ok': True, 'result': initial}, 'launch-call')
        session = self.tools.command_sessions[initial['session_id']]
        self.assertTrue(session['done'].wait(10))
        saved = self.tools.store.get_chat(self.tools.chat_id)['messages'][-1]['tools']
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]['call_id'], 'launch-call')
        final = saved[0]['result']['result']
        self.assertFalse(final['running'])
        self.assertEqual(final['output_evidence']['call_id'], 'launch-call')
        self.assertTrue(final['output_capture']['complete'])
        hits = self.tools.history_evidence_find(self.tools.assistant_message_id, 'middle-marker', call_id='launch-call')
        self.assertTrue(hits['matches'])
        polled = self.tools.call_bound('command_session', {'session_id': initial['session_id']}, 'poll-call')
        self.assertEqual(polled['output_evidence']['call_id'], 'launch-call')
        events = self.tools.settle_command_sessions()
        self.assertEqual([event['call_id'] for event in events], ['launch-call'])
        self.assertTrue(events[0]['model_observed'])
        self.assertEqual(self.tools.settle_command_sessions(), [])

    def test_final_settlement_cancels_and_persists_before_returning(self):
        self.bind_tools()
        args = {'script': 'Write-Output before-cancel; Start-Sleep -Seconds 60', 'yield_seconds': 1}
        initial = self.tools.call_bound('run_command', args, 'launch-cancel')
        self.tools.record_tool_receipt('run_command', args, {'ok': True, 'result': initial}, 'launch-cancel')
        events = self.tools.settle_command_sessions(cancel_running=True)
        self.assertEqual(len(events), 1)
        self.assertFalse(events[0]['result']['ok'])
        self.assertTrue(events[0]['result']['result']['cancelled'])
        self.assertFalse(events[0]['model_observed'])
        self.assertEqual(events[0]['arguments'], args)
        self.assertEqual(self.tools.command_sessions, {})
        saved = self.tools.store.get_chat(self.tools.chat_id)['messages'][-1]['tools']
        self.assertEqual(saved[0]['result'], events[0]['result'])

    def test_cancel_marker_flushes_terminal_event_before_acknowledgement(self):
        self.bind_tools(interactive=True, run_id='b' * 32)
        events = []
        self.tools.emit = lambda kind, **event: events.append((kind, event))
        inbox = self.tools.data / 'run-inbox' / self.tools.run_id
        inbox.mkdir(parents=True)
        args = {'script': 'Write-Output cancel-fixture; Start-Sleep -Seconds 60', 'yield_seconds': 1}
        initial = self.tools.call_bound('run_command', args, 'launch-marker')
        self.tools.record_tool_receipt('run_command', args, {'ok': True, 'result': initial}, 'launch-marker')
        started = time.monotonic()
        (inbox / 'cancel').write_text('cancel', encoding='ascii')
        while not (inbox / 'commands-settled').exists() and time.monotonic() - started < 2:
            time.sleep(0.02)
        self.assertTrue((inbox / 'commands-settled').exists())
        self.assertEqual(len(events), 1)
        self.assertTrue(events[0][1]['result']['result']['cancelled'])
        saved = self.tools.store.get_chat(self.tools.chat_id)['messages'][-1]['tools']
        self.assertEqual(saved[0]['result'], events[0][1]['result'])

    def test_unexpected_terminal_save_failures_are_visible_without_model_poll(self):
        self.bind_tools()
        for number, error in enumerate((RuntimeError('synthetic writer failure'),
                                       sqlite3.OperationalError('synthetic database failure'))):
            with self.subTest(error=type(error).__name__):
                call_id = 'failed-launch-' + str(number)
                args = {'script': 'Start-Sleep -Seconds 2; Write-Output executed-once', 'yield_seconds': 1}
                initial = self.tools.call_bound('run_command', args, call_id)
                self.assertTrue(initial['running'])
                self.tools.record_tool_receipt('run_command', args, {'ok': True, 'result': initial}, call_id)
                session = self.tools.command_sessions[initial['session_id']]
                with patch.object(self.tools.store, 'save_tools', side_effect=error):
                    self.assertTrue(session['done'].wait(8))
                self.assertEqual(session['save_error'].code, 'evidence_save')
                events = self.tools.settle_command_sessions()
                event = next(item for item in events if item['call_id'] == call_id)
                self.assertFalse(event['result']['evidence_saved'])
                self.assertNotIn('evidence', event['result'])
                self.assertEqual(event['result']['error']['code'], 'evidence_save')
                self.assertFalse(event['model_observed'])
                self.assertIn('executed-once', event['result']['result']['stdout'])
                self.assertNotIn(initial['session_id'], self.tools.command_sessions)
                # An earlier UI drain must not hide an unresolved failure at final settlement.
                again = self.tools.settle_command_sessions()
                self.assertTrue(any(item['call_id'] == call_id and item['result']['evidence_saved'] is False
                                    for item in again))

    def test_output_archive_runtime_error_also_blocks_successful_settlement(self):
        self.bind_tools()
        args = {'script': 'Start-Sleep -Seconds 2; Write-Output archive-fixture', 'yield_seconds': 1}
        initial = self.tools.call_bound('run_command', args, 'archive-failure')
        self.tools.record_tool_receipt('run_command', args, {'ok': True, 'result': initial}, 'archive-failure')
        session = self.tools.command_sessions[initial['session_id']]
        with patch.object(self.tools.store, 'save_command_output', side_effect=RuntimeError('synthetic archive failure')):
            self.assertTrue(session['done'].wait(8))
        events = self.tools.settle_command_sessions()
        self.assertFalse(events[0]['result']['evidence_saved'])
        self.assertEqual(events[0]['result']['error']['code'], 'evidence_save')
        self.assertFalse(events[0]['result']['result']['output_archived'])
        saved = self.tools.store.get_chat(self.tools.chat_id)['messages'][-1]['tools']
        self.assertFalse(saved[0]['result']['evidence_saved'])

    def test_close_terminates_running_sessions(self):
        result = self.tools.call('run_command', {'script': 'Start-Sleep -Seconds 60', 'yield_seconds': 1})
        process = self.tools.command_sessions[result['session_id']]['process'].process
        self.tools.close()
        self.assertIsNotNone(process.poll())
        self.assertEqual(self.tools.command_sessions, {})

    def test_argument_validation(self):
        with self.assertRaises(ToolError):
            self.tools.call('run_command', {'script': 'Write-Output x', 'yield_seconds': 0})
        with self.assertRaises(ToolError):
            self.tools.call('run_command', {'script': 'Write-Output x', 'yield_seconds': 5, 'elevated': True})
        with self.assertRaises(ToolError):
            self.tools.call('command_session', {'session_id': 'nope', 'action': 'explode'})

    def test_session_limit(self):
        ids = [self.tools.call('run_command', {'script': 'Start-Sleep -Seconds 30', 'yield_seconds': 1})['session_id']
               for _ in range(native_tools.NativeTools.MAX_COMMAND_SESSIONS)]
        with self.assertRaises(ToolError):
            self.tools.call('run_command', {'script': 'Start-Sleep -Seconds 30', 'yield_seconds': 1})
        for sid in ids:
            self.tools.call('command_session', {'session_id': sid, 'action': 'cancel'})


if __name__ == '__main__':
    unittest.main()
