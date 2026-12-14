"""Public process segments: persistence contract and worker-loop integration.

Real Store and real NativeTools; scripted session, no model, network, MCP or
production data. Segments are UI history only — never model context or evidence.
"""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import memory_settings
import native_tools
import providers
from store import Store
import transport
import worker


class StoreFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='process-synthetic-', dir=Path(__file__).parent)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = Store(self.root / 'data')
        self.project = self.store.add_project('Synthetic process tests', self.root)
        self.chat = self.store.create_chat(self.project['id'], 'fixture', 'model')['id']
        self.user = self.store.add_message(self.chat, 'user', 'synthetic task', provider='fixture', model='model')
        self.assistant = self.store.add_message(self.chat, 'assistant', '', provider='fixture', model='model', status='pending')

    def set_status(self, status):
        with self.store._connection() as db:
            db.execute('UPDATE messages SET status=? WHERE id=?', (status, self.assistant['id']))

    def segments(self):
        message = next(m for m in self.store.get_chat(self.chat)['messages'] if m['id'] == self.assistant['id'])
        return message.get('process', [])


class ProcessSegmentStoreTests(StoreFixture):
    def test_save_and_read_back_in_order(self):
        self.store.save_process_segment(self.assistant['id'], 2, 2, '进度说明乙')
        self.store.save_process_segment(self.assistant['id'], 1, 1, '进度说明甲')
        segments = self.segments()
        self.assertEqual([s['seq'] for s in segments], [1, 2])
        self.assertEqual([s['text'] for s in segments], ['进度说明甲', '进度说明乙'])
        self.assertEqual([s['step'] for s in segments], [1, 2])
        self.assertTrue(all(s['kind'] == 'text' and s['created_at'] for s in segments))

    def test_same_seq_redelivery_is_ignored(self):
        first = self.store.save_process_segment(self.assistant['id'], 1, 1, '进度说明甲')
        again = self.store.save_process_segment(self.assistant['id'], 1, 1, '进度说明甲')
        self.assertEqual((first['saved'], again['saved']), (True, False))
        self.assertEqual(len(self.segments()), 1)

    def test_same_text_from_different_steps_is_kept(self):
        self.store.save_process_segment(self.assistant['id'], 1, 1, '相同的说明')
        self.store.save_process_segment(self.assistant['id'], 2, 2, '相同的说明')
        self.assertEqual(len(self.segments()), 2)

    def test_finished_message_rejects_new_segments(self):
        self.set_status('complete')
        with self.assertRaises(ValueError):
            self.store.save_process_segment(self.assistant['id'], 1, 1, '进度说明')

    def test_validation(self):
        for seq, step, kind, text in ((0, 1, 'text', 'x'), ('1', 1, 'text', 'x'), (True, 1, 'text', 'x'),
                                      (1, 0, 'text', 'x'), (1, 1, 'thinking', 'x'), (1, 1, 'text', ''),
                                      (1, 1, 'text', '   ')):
            with self.subTest(seq=seq, step=step, kind=kind, text=text), self.assertRaises(ValueError):
                self.store.save_process_segment(self.assistant['id'], seq, step, text, kind=kind)

    def test_process_text_has_no_fixed_segment_or_total_character_ceiling(self):
        text = '过' * 200010 + 'EXACT_TAIL'
        for seq in range(1, 22):
            result = self.store.save_process_segment(self.assistant['id'], seq, seq, text)
            self.assertTrue(result['saved'])
            self.assertFalse(result['truncated'])
        segments = self.segments()
        self.assertEqual(len(segments), 21)
        self.assertTrue(all(segment['text'] == text for segment in segments))

    def test_process_sequence_and_step_have_no_fixed_count_ceiling(self):
        result = self.store.save_process_segment(self.assistant['id'], 1025, 1025, '完整保存')
        self.assertTrue(result['saved'])
        self.assertEqual(self.segments()[0]['seq'], 1025)

    def test_messages_without_segments_have_no_process_key(self):
        self.set_status('complete')
        message = next(m for m in self.store.get_chat(self.chat)['messages'] if m['id'] == self.assistant['id'])
        self.assertNotIn('process', message)


class ProcessSegmentWorkerTests(StoreFixture):
    def setUp(self):
        super().setUp()
        memory_settings.update(self.root / 'data', {'auto_enabled': False, 'semantic_enabled': False})
        (self.root / 'data' / 'plugins.json').write_text(json.dumps({'version': 1, 'enabled': {
            name: False for name in ('document', 'spreadsheet', 'git', 'web', 'research')}}), encoding='utf-8')
        (self.root / 'source.txt').write_text('synthetic evidence\n', encoding='utf-8')
        self.request = worker.checked_request({'provider': 'fixture', 'model': 'model',
            'workspace': str(self.root), 'data_dir': str(self.root / 'data'), 'project_id': self.project['id'],
            'chat_id': self.chat, 'source_message_id': self.user['id'], 'assistant_message_id': self.assistant['id'],
            'run_id': 'synthetic-process', 'mode': 'read', 'system': '', 'timeout': 0, 'max_steps': 8,
            'messages': [{'role': 'user', 'content': self.user['content']}]})
        for target, name, value in ((worker, 'global_rules', ''),
                                    (native_tools.NativeTools, 'project_instructions', '')):
            guard = patch.object(target, name, return_value=value)
            guard.start(); self.addCleanup(guard.stop)
        for target, name in ((transport, '_request'), (transport, '_request_with_retry'), (providers, 'get_key')):
            guard = patch.object(target, name, side_effect=AssertionError('External operation prohibited'))
            guard.start(); self.addCleanup(guard.stop)

    def run_script(self, replies):
        seen = {'events': []}

        class Session:
            def __init__(self, **kwargs):
                self.position = 0
            def step(self, tool_results=None, user_notes=None):
                reply = copy.deepcopy(replies[min(self.position, len(replies) - 1)])
                self.position += 1
                return reply

        def emit(kind, **values):
            seen['events'].append({'type': kind, **copy.deepcopy(values)})

        with patch.object(worker, 'emit', side_effect=emit), patch.object(worker.transport, 'configure'):
            seen['exit_code'] = worker.run(self.request, session_factory=Session)
        return seen

    def test_process_segments_persisted_before_text_events(self):
        read = lambda n: {'id': 'read-' + str(n), 'name': 'read_file', 'arguments': {'path': 'source.txt'}}
        seen = self.run_script([
            {'text': '进度说明甲', 'calls': [read(1)]},
            {'text': '进度说明乙', 'calls': [read(2)]},
            {'text': '最终答复', 'calls': []},
        ])
        self.assertEqual(seen['exit_code'], 0)
        texts = [e for e in seen['events'] if e['type'] == 'text']
        self.assertEqual(len(texts), 3)
        # Two non-final segments flagged saved; the final answer is not a process segment.
        self.assertEqual([(t['segment']['final'], t['segment'].get('saved', True)) for t in texts],
                         [(False, True), (False, True), (True, True)])
        result = next(e for e in seen['events'] if e['type'] == 'result')
        self.assertEqual(result['text'], '最终答复')
        self.assertEqual([s['text'] for s in self.segments()], ['进度说明甲', '进度说明乙'])

    def test_provider_reasoning_becomes_a_thought_before_the_step_text(self):
        """Native steps: DeepSeek-style reasoning_content is shown as a display-only thought, never as the answer."""
        read = {'id': 'read-1', 'name': 'read_file', 'arguments': {'path': 'source.txt'}}
        replies = [({'text': '进度说明甲', 'calls': [read]}, '先读文件再说'), ({'text': '最终答复', 'calls': []}, '')]
        seen = {'events': []}

        class Session:
            def __init__(self, **kwargs):
                self.position, self.history = 0, [{'role': 'user', 'content': 'q'}]
            def step(self, tool_results=None, user_notes=None):
                reply, reasoning = replies[min(self.position, len(replies) - 1)]
                if tool_results:
                    self.history.append({'role': 'tool', 'content': 'r'})
                self.history.append({'role': 'assistant', 'content': reply['text'],
                                     **({'reasoning_content': reasoning} if reasoning else {})})
                self.position += 1
                return copy.deepcopy(reply)

        with patch.object(worker, 'emit', side_effect=lambda kind, **v: seen['events'].append({'type': kind, **copy.deepcopy(v)})), \
                patch.object(worker.transport, 'configure'):
            self.assertEqual(worker.run(self.request, session_factory=Session), 0)
        texts = [e for e in seen['events'] if e['type'] == 'text']
        self.assertEqual([(t['segment'].get('kind', 'text'), t['text'].strip()) for t in texts],
                         [('thought', '先读文件再说'), ('text', '进度说明甲'), ('text', '最终答复')])
        self.assertTrue(texts[0]['segment']['saved'])
        self.assertIsInstance(texts[0]['segment']['elapsed_ms'], int)
        self.assertEqual(next(e for e in seen['events'] if e['type'] == 'result')['text'], '最终答复')
        self.assertEqual([(s['kind'], s['text']) for s in self.segments()], [('thought', '先读文件再说'), ('text', '进度说明甲')])

    def test_direct_final_answer_creates_no_segments(self):
        seen = self.run_script([{'text': '最终答复', 'calls': []}])
        self.assertEqual(seen['exit_code'], 0)
        self.assertEqual([e for e in seen['events'] if e['type'] == 'text' and not e['segment']['final']], [])
        self.assertEqual(self.segments(), [])


if __name__ == '__main__':
    unittest.main()
