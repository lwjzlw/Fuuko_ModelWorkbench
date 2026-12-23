"""Tool placement in the desktop work log, from worker events to saved history."""
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server
from store import Store


class WorkFlowOrderTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='mw-work-order-')
        self.addCleanup(temp.cleanup)
        self.store = Store(temp.name)
        project = self.store.add_project('Fixture', temp.name)
        self.chat_id = self.store.create_chat(project['id'], 'fixture', 'model')['id']
        self.message_id = self.store.add_message(self.chat_id, 'assistant', '', status='pending')['id']

    def history(self):
        return self.store.get_chat(self.chat_id)['messages'][-1]['tools']

    def test_interleaved_tools_keep_first_position_live_and_after_handover(self):
        app = server.Workbench.__new__(server.Workbench)
        app.lock = threading.RLock()
        early = dict(type='tool', name='read_file', call_id='early')
        nested = dict(type='tool', name='cc·Read', call_id='nested', agent_id='child')
        journal = [
            dict(early, status='running', arguments={'path': 'early.txt'}),
            dict(type='text', text='Progress', segment={'seq': 4, 'final': False}),
            dict(nested, status='running', arguments={'path': 'nested.txt'}, after_segment=999),
            dict(type='text', text='Further progress', segment={'seq': 7, 'final': False}),
            dict(early, status='running', arguments={'path': 'early.txt'}),
            dict(nested, status='complete', arguments={}, result={'ok': True}),
            dict(early, status='error', result={'ok': False}),
            dict(type='text', text='Answer', segment={'seq': 8, 'final': True}),
            dict(type='tool', name='read_file', call_id='last', arguments={}, status='complete'),
        ]
        expected = [('early', 0), ('nested', 4), ('early', 0), ('nested', 4), ('early', 0), ('last', 7)]
        # During an update, starts can be replayed and completions arrive live.
        for boundary in (0, 4, len(journal)):
            with self.subTest(replay_lines=boundary):
                run = dict(events=[], tools=[], cancel=False, text='', waiting=None)
                outcome = server.RunOutcome()
                for i, event in enumerate(journal):
                    app._run_event(run, {}, json.dumps(event).encode(), outcome, replay=i < boundary)
                live = [(e['call_id'], e['after_segment']) for e in run['events'] if e['type'] == 'tool']
                self.assertEqual(live, expected)
                tools = run['tools']
                self.assertEqual([(t['call_id'], t['after_segment'], t['status']) for t in tools],
                                 [('early', 0, 'error'), ('nested', 4, 'complete'), ('last', 7, 'complete')])
                self.assertEqual(tools[1]['agent_id'], 'child')
                self.assertEqual(tools[1]['arguments'], {'path': 'nested.txt'})
                self.store.save_tools(self.message_id, tools)
                self.assertEqual(self.history(), tools)

    def test_store_accepts_legacy_and_safe_positions_and_rejects_invalid_updates(self):
        tool = dict(name='read_file', arguments={})
        valid = [tool, dict(tool, after_segment=0), dict(tool, after_segment=2**53 - 1)]
        self.store.save_tools(self.message_id, valid)
        self.assertEqual(self.history(), valid)
        for value in (-1, 2**53, True, False, 1.0, '2', None):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.store.save_tools(self.message_id, [dict(tool, after_segment=value)])
                self.assertEqual(self.history(), valid)

    def test_command_watcher_terminal_result_survives_closeout_with_start_position(self):
        command = dict(name='run_command', call_id='cmd', arguments={'script': 'echo fixture'})
        terminal = dict(command, status='complete',
                        result={'ok': True, 'result': {'running': False, 'session_id': 'session', 'exit_code': 0}})
        # The watcher can finish before the server closes out its older running snapshot.
        self.store.save_tools(self.message_id, [terminal])
        self.store.save_tools(self.message_id, [dict(command, status='running', after_segment=3)])
        self.assertEqual(self.history(), [dict(terminal, after_segment=3)])


if __name__ == '__main__':
    unittest.main()
