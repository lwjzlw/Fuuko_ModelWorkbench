"""Display-only thought segments ("Thought for N s") and the Claude duplicate-text fix.

Synthetic protocol samples only; no model, account or CLI process is started.
"""
import json
from pathlib import Path
from contextlib import closing
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401
import cli_adapter_common as common
import cli_agy_acp
import cli_claude
import cli_codex
import cli_dsh
import cli_kimi
import cli_qoder
from cli_process import ProcessRecorder
from store import Store


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def thoughts(events):
    return [e for e in events if e['type'] == 'text' and (e.get('segment') or {}).get('kind') == 'thought']


class ThoughtTrackerTests(unittest.TestCase):
    def setUp(self):
        self.events, self.clock = [], Clock()
        self.tracker = common.ThoughtTracker(lambda kind, **v: self.events.append({'type': kind, **v}), self.clock)

    def test_thought_becomes_one_segment_with_its_duration(self):
        self.tracker.add('看一下')
        self.clock.now += 2.5
        self.tracker.add('入口文件。')
        self.tracker.finish()
        self.assertEqual(self.events[0], {'type': 'status', 'text': '正在思考…', 'thinking': True})
        self.assertTrue(any(e['type'] == 'status' and e.get('preview') == '看一下入口文件。' for e in self.events))
        [segment] = thoughts(self.events)
        self.assertEqual(segment['text'], '看一下入口文件。')
        self.assertEqual(segment['segment'], {'final': False, 'kind': 'thought', 'elapsed_ms': 2500})
        self.assertFalse(any(e['type'] == 'delta' for e in self.events))
        self.assertFalse(self.tracker.active)

    def test_short_withheld_thought_is_dropped_and_fallback_fills_unstreamed_summary(self):
        self.tracker.start()
        self.clock.now += 0.4
        self.tracker.finish()
        self.assertEqual(thoughts(self.events), [])
        self.tracker.finish('完整摘要')
        [segment] = thoughts(self.events)
        self.assertEqual(segment['text'], '完整摘要')
        self.assertNotIn('elapsed_ms', segment['segment'])

    def test_withheld_thought_of_a_second_or_more_keeps_a_duration_row(self):
        self.tracker.start()
        self.clock.now += 3.2
        self.tracker.finish()
        [segment] = thoughts(self.events)
        self.assertEqual((segment['text'], segment['segment']['elapsed_ms']), ('', 3200))

    def test_long_thought_is_clipped_with_a_marker(self):
        self.tracker.add('x' * (common.THOUGHT_LIMIT + 50))
        self.tracker.finish()
        [segment] = thoughts(self.events)
        self.assertTrue(segment['text'].endswith('已截断）'))
        self.assertLess(len(segment['text']), common.THOUGHT_LIMIT + 40)


class StoreAndRecorderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(self.tmp.name)
        project = self.store.add_project('P', self.tmp.name)
        self.chat = self.store.create_chat(project['id'], 'fixture', 'fixture-model')
        self.store.add_message(self.chat['id'], 'user', 'task')
        self.message = self.store.add_message(self.chat['id'], 'assistant', '', 'fixture', 'fixture-model', status='pending')

    def test_recorder_saves_thoughts_apart_and_keeps_order_with_pending_text(self):
        events = []
        recorder = ProcessRecorder({'assistant_message_id': self.message['id'], 'data_dir': self.tmp.name},
                                   lambda kind, **v: events.append({'type': kind, **v}))
        recorder('delta', text='先说明一下。')
        recorder('text', text='想清楚步骤', segment={'final': False, 'kind': 'thought', 'elapsed_ms': 1200})
        recorder('tool', name='read_file', call_id='t1', status='running', arguments={})
        process = self.store.get_chat(self.chat['id'])['messages'][-1]['process']
        self.assertEqual([(p['kind'], p['text']) for p in process], [('text', '先说明一下。'), ('thought', '想清楚步骤')])
        self.assertEqual(process[1]['elapsed_ms'], 1200)
        self.assertNotIn('elapsed_ms', process[0])
        live = thoughts(events)
        self.assertEqual(live[0]['segment']['kind'], 'thought')
        self.assertEqual(live[0]['segment']['elapsed_ms'], 1200)
        self.assertTrue(live[0]['segment']['saved'])

    def test_duration_only_thought_is_saved_but_empty_text_is_not(self):
        events = []
        recorder = ProcessRecorder({'assistant_message_id': self.message['id'], 'data_dir': self.tmp.name},
                                   lambda kind, **v: events.append({'type': kind, **v}))
        recorder('text', text='', segment={'final': False, 'kind': 'thought', 'elapsed_ms': 4100})
        recorder('text', text='', segment={'final': False, 'kind': 'thought'})
        recorder('text', text='  ', segment={'final': False})
        process = self.store.get_chat(self.chat['id'])['messages'][-1]['process']
        self.assertEqual([(p['kind'], p['text'], p.get('elapsed_ms')) for p in process], [('thought', '', 4100)])
        with self.assertRaises(ValueError):
            self.store.save_process_segment(self.message['id'], 9, 9, '', kind='text')

    def test_store_rejects_bad_kind_or_duration(self):
        with self.assertRaises(ValueError):
            self.store.save_process_segment(self.message['id'], 1, 1, 'x', kind='secret')
        with self.assertRaises(ValueError):
            self.store.save_process_segment(self.message['id'], 1, 1, 'x', kind='text', elapsed_ms=5)
        with self.assertRaises(ValueError):
            self.store.save_process_segment(self.message['id'], 1, 1, 'x', kind='thought', elapsed_ms=-1)

    def test_read_only_store_reads_a_database_without_the_duration_column(self):
        self.store.save_process_segment(self.message['id'], 1, 1, 'public text')
        with closing(sqlite3.connect(Path(self.tmp.name) / 'workbench.sqlite3')) as db, db:
            db.execute('ALTER TABLE message_process DROP COLUMN elapsed_ms')
        process = Store(self.tmp.name, read_only=True).get_chat(self.chat['id'])['messages'][-1]['process']
        self.assertEqual([p['text'] for p in process], ['public text'])
        Store(self.tmp.name)  # a writer migrates it back
        with closing(sqlite3.connect(Path(self.tmp.name) / 'workbench.sqlite3')) as db, db:
            self.assertIn('elapsed_ms', [row[1] for row in db.execute('PRAGMA table_info(message_process)')])


class ClaudeThinkingTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.mapper = cli_claude._Mapper(lambda kind, **v: self.events.append({'type': kind, **v}))

    def feed(self, value):
        self.mapper.feed(json.dumps(value, ensure_ascii=False))

    def stream(self, value):
        self.feed({'type': 'stream_event', 'event': value})

    def deltas(self):
        return ''.join(e.get('text', '') for e in self.events if e['type'] == 'delta')

    def test_text_after_a_streamed_thinking_block_is_not_repeated(self):
        """Claude Code: thinking at stream index 0, text at index 1, one assistant event per block."""
        msg = {'id': 'msg_1', 'model': 'claude-fixture'}
        self.stream({'type': 'message_start', 'message': msg})
        self.stream({'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'thinking', 'thinking': ''}})
        self.stream({'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'thinking_delta', 'thinking': '先看入口。'}})
        self.stream({'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'signature_delta', 'signature': 'sig'}})
        self.stream({'type': 'content_block_stop', 'index': 0})
        self.feed({'type': 'assistant', 'message': {**msg, 'content': [{'type': 'thinking', 'thinking': '先看入口。', 'signature': 'sig'}]}})
        self.stream({'type': 'content_block_start', 'index': 1, 'content_block': {'type': 'text', 'text': ''}})
        self.stream({'type': 'content_block_delta', 'index': 1, 'delta': {'type': 'text_delta', 'text': '我先读项目说明。'}})
        self.stream({'type': 'content_block_stop', 'index': 1})
        self.feed({'type': 'assistant', 'message': {**msg, 'content': [{'type': 'text', 'text': '我先读项目说明。'}]}})
        self.feed({'type': 'assistant', 'message': {**msg, 'content': [{'type': 'tool_use', 'id': 't1', 'name': 'Read', 'input': {'file_path': 'a'}}]}})
        self.assertEqual(self.deltas(), '我先读项目说明。')
        [thought] = thoughts(self.events)
        self.assertEqual(thought['text'], '先看入口。')
        self.assertIsInstance(thought['segment']['elapsed_ms'], int)
        order = [e['type'] if e['type'] != 'text' else 'thought' for e in self.events if e['type'] in ('text', 'delta', 'tool')]
        self.assertEqual(order, ['thought', 'delta', 'tool'])
        self.assertNotIn('先看入口', ''.join(self.mapper.text))

    def test_two_text_blocks_of_one_message_are_both_kept(self):
        msg = {'id': 'msg_2'}
        for text in ('第一段。', '第二段。'):
            self.feed({'type': 'assistant', 'message': {**msg, 'content': [{'type': 'text', 'text': text}]}})
        self.feed({'type': 'assistant', 'message': {**msg, 'content': [{'type': 'text', 'text': '第二段。'}]}})
        self.assertEqual(''.join(self.mapper.text), '第一段。\n\n第二段。')

    def test_unstreamed_thinking_block_is_shown_once_without_duration(self):
        event = {'type': 'assistant', 'message': {'id': 'msg_3', 'content': [
            {'type': 'thinking', 'thinking': '只在完整消息里出现的思考'}, {'type': 'text', 'text': '结论'}]}}
        self.feed(event)
        [thought] = thoughts(self.events)
        self.assertEqual(thought['text'], '只在完整消息里出现的思考')
        self.assertNotIn('elapsed_ms', thought['segment'])
        self.assertEqual(self.deltas(), '结论')

    def test_streamed_thinking_with_withheld_text_becomes_a_duration_row_before_the_answer(self):
        clock = Clock()
        self.mapper.thought.clock = clock
        msg = {'id': 'msg_5'}
        self.stream({'type': 'message_start', 'message': msg})
        self.stream({'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'thinking', 'thinking': ''}})
        clock.now += 6.5
        self.stream({'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'signature_delta', 'signature': 'sig'}})
        self.stream({'type': 'content_block_stop', 'index': 0})
        self.feed({'type': 'assistant', 'message': {**msg, 'content': [{'type': 'thinking', 'thinking': '', 'signature': 'sig'}]}})
        self.stream({'type': 'content_block_start', 'index': 1, 'content_block': {'type': 'text', 'text': ''}})
        self.stream({'type': 'content_block_delta', 'index': 1, 'delta': {'type': 'text_delta', 'text': '答案'}})
        self.feed({'type': 'assistant', 'message': {**msg, 'content': [{'type': 'text', 'text': '答案'}]}})
        [thought] = thoughts(self.events)
        self.assertEqual((thought['text'], thought['segment']['elapsed_ms']), ('', 6500))
        kinds = [('thought' if e['type'] == 'text' else e['type']) for e in self.events if e['type'] in ('text', 'delta')]
        self.assertEqual(kinds, ['thought', 'delta'])
        self.assertEqual(self.deltas(), '答案')

    def test_buffered_thinking_block_counts_the_quiet_time_since_the_tool_result(self):
        """Claude Code sends a withheld thinking block only when complete: start and stop arrive together."""
        clock = Clock()
        self.mapper.thought.clock = clock
        self.feed({'type': 'assistant', 'message': {'id': 'm0', 'content': [{'type': 'tool_use', 'id': 't1', 'name': 'Bash', 'input': {'command': 'dir'}}]}})
        self.feed({'type': 'user', 'message': {'content': [{'type': 'tool_result', 'tool_use_id': 't1', 'content': 'ok'}]}})
        clock.now += 3.0
        msg = {'id': 'm1'}
        self.stream({'type': 'message_start', 'message': msg})
        self.stream({'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'thinking', 'thinking': ''}})
        self.stream({'type': 'content_block_stop', 'index': 0})
        self.feed({'type': 'assistant', 'message': {**msg, 'content': [{'type': 'thinking', 'thinking': '', 'signature': 's'}]}})
        self.assertEqual([(t['text'], t['segment']['elapsed_ms']) for t in thoughts(self.events)], [('', 3000)])

    def test_withheld_duration_is_settled_before_the_next_block_streams(self):
        clock = Clock()
        self.mapper.thought.clock = clock
        msg = {'id': 'msg_6'}
        self.stream({'type': 'message_start', 'message': msg})
        self.stream({'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'thinking', 'thinking': ''}})
        clock.now += 2
        self.stream({'type': 'content_block_stop', 'index': 0})
        self.stream({'type': 'content_block_start', 'index': 1, 'content_block': {'type': 'text', 'text': ''}})
        self.stream({'type': 'content_block_delta', 'index': 1, 'delta': {'type': 'text_delta', 'text': '答'}})
        # A late complete thinking block must not add a second row or split the answer.
        self.feed({'type': 'assistant', 'message': {**msg, 'content': [{'type': 'thinking', 'thinking': '迟到的思考'}]}})
        self.assertEqual([(t['text'], t['segment']['elapsed_ms']) for t in thoughts(self.events)], [('', 2000)])
        self.assertEqual(self.events[-1]['type'], 'delta')

    def test_redacted_or_empty_thinking_produces_nothing(self):
        self.feed({'type': 'assistant', 'message': {'id': 'msg_4', 'content': [
            {'type': 'redacted_thinking', 'data': 'opaque'}, {'type': 'thinking', 'thinking': '', 'signature': 's'},
            {'type': 'text', 'text': '答复'}]}})
        self.assertEqual(thoughts(self.events), [])
        self.assertNotIn('opaque', json.dumps(self.events, ensure_ascii=False))


class AcpThoughtTests(unittest.TestCase):
    def client(self, cls):
        client = object.__new__(cls)
        client.session, client.accept_updates = 's1', True
        client.text, client.segment_start, client.output_size, client.tools = [], 0, 0, {}
        client.source = 'fixture'
        client.emit = lambda kind, **v: self.events.append({'type': kind, **v})
        return client

    def update(self, client, update):
        client._event({'method': 'session/update', 'params': {'sessionId': 's1', 'update': update}})

    def check(self, cls):
        self.events = []
        client = self.client(cls)
        self.update(client, {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': '先看一下。'}})
        for part in ('需要读', '配置文件'):
            self.update(client, {'sessionUpdate': 'agent_thought_chunk', 'content': {'type': 'text', 'text': part}})
        self.update(client, {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': '结论。'}})
        client.finish_thought()
        segments = [e for e in self.events if e['type'] == 'text']
        self.assertEqual([(e['segment'].get('kind', 'text'), e['text']) for e in segments],
                         [('text', '先看一下。'), ('thought', '需要读配置文件')])
        self.assertEqual(''.join(client.text[client.segment_start:]), '结论。')
        self.assertNotIn('配置文件', ''.join(e.get('text', '') for e in self.events if e['type'] == 'delta'))

    def test_kimi_agy_and_qoder_map_thought_chunks_to_thought_segments(self):
        for cls in (cli_kimi._Acp, cli_agy_acp.Acp, cli_qoder._Acp):
            with self.subTest(cls=cls.__module__):
                self.check(cls)


class DshThinkingTests(unittest.TestCase):
    def test_thinking_event_is_a_thought_timed_from_the_step_start(self):
        events, clock = [], Clock()
        mapper = cli_dsh.Mapper(lambda kind, **v: events.append({'type': kind, **v}))
        mapper.thought.clock = clock
        mapper.feed({'type': 'status', 'phase': 'step_start', 'turn': 1, 'step': 1})
        clock.now += 4.0
        mapper.feed({'type': 'thinking', 'text': '先确认文件'})
        mapper.feed({'type': 'text', 'text': '结论'})
        mapper.feed({'type': 'thinking', 'text': '子代理的思考', 'agentId': 'a1'})
        self.assertEqual([(t['text'], t['segment']['elapsed_ms']) for t in thoughts(events)], [('先确认文件', 4000)])
        self.assertEqual([e['type'] for e in events], ['text', 'delta'])


class NativeReasoningTests(unittest.TestCase):
    def test_reasoning_is_read_from_this_steps_assistant_output_only(self):
        import worker
        read = worker.native_reasoning_text
        self.assertEqual(read([{'role': 'user', 'content': 'q'}, {'role': 'assistant', 'reasoning_content': '先算', 'content': '答'}]), '先算')
        self.assertEqual(read([{'role': 'assistant', 'content': [{'type': 'thinking', 'thinking': '想', 'signature': 's'},
                                                                  {'type': 'redacted_thinking', 'data': 'x'}]}]), '想')
        self.assertEqual(read([{'type': 'reasoning', 'summary': [{'type': 'summary_text', 'text': '一'}, {'type': 'summary_text', 'text': '二'}],
                                'encrypted_content': 'opaque'}]), '一\n\n二')
        self.assertEqual(read([{'role': 'assistant', 'reasoning_content': '旧'}, {'role': 'tool', 'content': 'r'},
                               {'role': 'assistant', 'content': '没有推理'}]), '')


class CodexReasoningTests(unittest.TestCase):
    def test_reasoning_summary_becomes_a_thought_before_the_answer(self):
        events = []
        turn = cli_codex.Turn(lambda kind, **v: events.append({'type': kind, **v}), None)
        turn.notify('item/started', {'item': {'type': 'reasoning', 'id': 'r1'}})
        turn.notify('item/reasoning/summaryTextDelta', {'itemId': 'r1', 'delta': '检查测试', 'summaryIndex': 0})
        turn.notify('item/reasoning/summaryPartAdded', {'itemId': 'r1', 'summaryIndex': 1})
        turn.notify('item/reasoning/summaryTextDelta', {'itemId': 'r1', 'delta': '再改代码', 'summaryIndex': 1})
        turn.notify('item/completed', {'item': {'type': 'reasoning', 'id': 'r1', 'summary': ['检查测试', '再改代码']}})
        turn.notify('item/agentMessage/delta', {'delta': '完成'})
        [thought] = thoughts(events)
        self.assertEqual(thought['text'], '检查测试\n\n再改代码')
        self.assertIn('elapsed_ms', thought['segment'])
        self.assertEqual(''.join(turn.streamed), '完成')

    def test_late_reasoning_item_without_summary_counts_the_quiet_time(self):
        events, clock = [], Clock()
        turn = cli_codex.Turn(lambda kind, **v: events.append({'type': kind, **v}), None)
        turn.thought.clock = clock
        turn.notify('turn/started', {'turn': {'id': 'turn-1'}})
        clock.now += 5.0
        turn.notify('item/started', {'item': {'type': 'reasoning', 'id': 'r3'}})
        clock.now += 0.3
        turn.notify('item/completed', {'item': {'type': 'reasoning', 'id': 'r3', 'summary': []}})
        self.assertEqual([(t['text'], t['segment']['elapsed_ms']) for t in thoughts(events)], [('', 5300)])

    def test_unstreamed_summary_uses_the_completed_item(self):
        events = []
        turn = cli_codex.Turn(lambda kind, **v: events.append({'type': kind, **v}), None)
        turn.notify('item/completed', {'item': {'type': 'reasoning', 'id': 'r2', 'summary': ['只有完成事件']}})
        self.assertEqual([t['text'] for t in thoughts(events)], ['只有完成事件'])


if __name__ == '__main__':
    unittest.main()
