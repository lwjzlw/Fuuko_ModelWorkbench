"""Public CLI progress is saved independently from the answer and native state."""
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from cli_process import ProcessRecorder
from store import Store
from mw import RunWatcher, build_parser, cmd_input, CliError


class CliProcessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-cli-process-')
        self.addCleanup(self.temp.cleanup)
        self.store = Store(self.temp.name)
        project = self.store.add_project('Fixture', self.temp.name)
        self.chat = self.store.create_chat(project['id'], 'fixture', 'model')
        self.message = self.store.add_message(self.chat['id'], 'assistant', '', status='pending')
        self.events = []
        self.sink = ProcessRecorder({'data_dir': self.temp.name, 'assistant_message_id': self.message['id']},
                                    lambda kind, **values: self.events.append({'type': kind, **values}))

    def segments(self):
        return self.store.get_chat(self.chat['id'])['messages'][-1].get('process', [])

    def test_streamed_progress_survives_tools_and_final_without_duplicating_answer(self):
        for i in range(2):
            self.sink('delta', text='相同进度')
            self.sink('tool', name='Read', status='running', call_id=str(i))
            self.sink('tool', name='Read', status='complete', call_id=str(i))
        self.sink('delta', text='最终答案')
        self.sink('result', text='最终答案')
        self.assertEqual([s['text'] for s in self.segments()], ['相同进度', '相同进度'])
        self.assertEqual([s['seq'] for s in self.segments()], [1, 2])
        self.assertTrue(all(e['segment']['saved'] for e in self.events if e['type'] == 'text'))

    def test_explicit_commentary_is_saved_once_and_does_not_pollute_final(self):
        self.sink('delta', text='说明')
        self.sink('text', text='说明', segment={'final': False})
        self.sink('tool', name='Read', status='running')
        self.sink('result', text='答复')
        self.assertEqual([s['text'] for s in self.segments()], ['说明'])

    def test_private_events_and_child_tool_cannot_flush_parent_answer(self):
        self.sink('delta', text='主答复')
        self.sink('tool', name='Read', status='running', agent_id='child')
        self.sink('result', text='主答复')
        self.assertEqual(self.segments(), [])

    def test_error_preserves_partial_public_progress(self):
        self.sink('delta', text='已经检查到一半')
        self.sink('error', text='连接断开')
        self.assertEqual([s['text'] for s in self.segments()], ['已经检查到一半'])
        self.assertEqual(self.events[-1]['type'], 'error')

    def test_complete_long_public_text_and_step_are_saved(self):
        text = 'x' * 200001 + 'FINAL_PUBLIC_TEXT'
        self.sink('delta', text=text[:100000])
        self.sink('delta', text=text[100000:])
        self.sink('tool', name='Read', status='running', call_id='long')
        self.assertEqual(self.segments()[0]['text'], text)
        self.sink.seq = 1024
        self.sink('text', text='LATE_PUBLIC_NOTE', segment={'final': False, 'step': 1025})
        self.assertEqual(self.segments()[-1]['step'], 1025)

    def test_child_public_text_preserves_parent_draft_and_ownership(self):
        self.sink('delta', text='父答复')
        self.sink('text', text='子代理 A：已完成检查', segment={'final': False},
                  agent_id='child-a', parent_call_id='spawn-a', agent_label='A')
        self.assertEqual(self.sink.pending, '父答复')
        self.assertEqual(self.events[-1]['agent_id'], 'child-a')
        self.sink('tool', name='Read', status='running', call_id='parent-read')
        self.assertEqual([s['text'] for s in self.segments()], ['子代理 A：已完成检查', '父答复'])

    def test_running_tool_updates_do_not_split_a_parent_draft(self):
        self.sink('tool', name='commandExecution', status='running', call_id='shell')
        self.sink('delta', text='主模型正在形成答复')
        self.sink('tool', name='commandExecution', status='running', call_id='shell',
                  result={'output': '后台命令的新输出'})
        self.sink('result', text='主模型正在形成答复')
        self.assertEqual(self.segments(), [])

    def test_save_failure_is_visible_and_does_not_replay(self):
        self.sink.store = Mock()
        self.sink.store.save_process_segment.side_effect = OSError('fixture')
        self.sink('text', text='可见文字', segment={'final': False})
        self.sink('text', text='更多文字', segment={'final': False})
        self.assertEqual(sum(e['type'] == 'status' for e in self.events), 1)
        self.assertFalse(self.events[-1]['segment']['saved'])


class CliDisplayTests(unittest.TestCase):
    def test_interactive_reply_is_bound_to_displayed_question(self):
        client, out = Mock(), Mock(json=False, quiet=False)
        watcher = RunWatcher(client, out, 'run', on_ask='prompt')
        watcher.waiting = {'call_id': 'question-1', 'question': '选哪个？', 'options': ['甲', '乙']}
        with patch('builtins.input', return_value='2'):
            watcher._answer_prompt()
        self.assertEqual(client.post.call_args.args[1], {'run_id': 'run', 'text': '乙', 'expected_waiting': 'question-1'})

    def test_send_now_cli_routes_text_and_queued_id_separately(self):
        client, out = Mock(), Mock(json=False)
        client.post.return_value = {'id': 'note', 'kind': 'note'}
        args = build_parser().parse_args(['input', 'run', '--send-now', '新补充'])
        self.assertEqual(cmd_input(client, out, args), 0)
        self.assertEqual(client.post.call_args.args[1], {'run_id': 'run', 'text': '新补充', 'send_now': True})
        args = build_parser().parse_args(['input', 'run', '--send-now', '--input-id', 'note'])
        self.assertEqual(cmd_input(client, out, args), 0)
        self.assertEqual(client.post.call_args.args[1], {'run_id': 'run', 'input_id': 'note', 'send_now': True})
        args = build_parser().parse_args(['input', 'run', '--input-id', 'note'])
        with self.assertRaises(CliError):
            cmd_input(client, out, args)

    def test_queue_answer_ack_and_question_receipt_are_distinct(self):
        out = Mock(json=False, quiet=False)
        watcher = RunWatcher(Mock(), out, 'fixture', on_ask='exit')
        watcher.handle({'type': 'input', 'id': 'n1', 'kind': 'note', 'text': '补充全文'})
        watcher.handle({'type': 'input', 'id': 'a1', 'kind': 'answer', 'text': 'A'})
        watcher.handle({'type': 'input_ack', 'ids': ['n1']})
        watcher.handle({'type': 'input_ack', 'ids': ['a1']})
        watcher.handle({'type': 'tool', 'name': 'ask_user', 'call_id': 'q1', 'status': 'waiting',
                        'arguments': {'question': '选哪个？', 'options': ['A', 'B']}})
        watcher._report_waiting()
        watcher.handle({'type': 'tool', 'name': 'ask_user', 'call_id': 'q1', 'status': 'complete',
                        'arguments': {}, 'result': {'ok': True, 'result': {'answer': 'A'}}})
        shown = '\n'.join(c.args[0] for c in out.info.call_args_list)
        self.assertIn('补充已排队：补充全文', shown)
        self.assertIn('回答已提交：A', shown)
        self.assertIn('模型已收到你的补充', shown)
        self.assertIn('模型已收到你的回答', shown)
        self.assertIn('选哪个？', shown)
        self.assertIn('你的回答：A', shown)
        self.assertNotIn('已送达补充：', shown)


if __name__ == '__main__':
    unittest.main()
