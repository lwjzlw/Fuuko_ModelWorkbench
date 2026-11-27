"""M1 first step: a new note with a near-duplicate title gets an advisory hint."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from native_tools import NativeTools
from store import Store


class NoteSimilarityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='mwb-note-sim-')
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        project = root / 'project'
        project.mkdir()
        store = Store(root / 'data')
        row = store.add_project('fixture', str(project))
        chat = store.create_chat(row['id'], 'fixture', 'model')
        user = store.add_message(chat['id'], 'user', '记一下子代理的进展', 'fixture', 'model')
        answer = store.add_message(chat['id'], 'assistant', '', 'fixture', 'model', status='pending')
        self.tools = NativeTools({'workspace': str(project), 'data_dir': str(root / 'data'), 'run_id': 'note-fixture',
                                  'project_id': row['id'], 'provider': 'fixture', 'model': 'model', 'mode': 'full',
                                  'chat_id': chat['id'], 'source_message_id': user['id'],
                                  'assistant_message_id': answer['id']})
        self.addCleanup(self.tools.close)

    def write(self, title, **extra):
        return self.tools.memory_note_write(title=title, content='内容 '+title, reason='测试', **extra)

    def test_similar_title_is_reported_unrelated_is_not(self):
        first = self.write('ModelWorkbench 子代理并行 进展 2026-10-27')
        self.assertNotIn('similar_notes', first)
        second = self.write('ModelWorkbench 子代理并行 进展 2026-10-28')
        self.assertEqual([item['id'] for item in second['similar_notes']], [first['id']])
        self.assertIn('note_id', second['similar_note'])
        unrelated = self.write('LocalLLM 显存交接 实测')
        self.assertNotIn('similar_notes', unrelated)

    def test_revision_with_note_id_skips_hint(self):
        first = self.write('STATUS 归档 规则')
        revised = self.write('STATUS 归档 规则', note_id=first['id'])
        self.assertNotIn('similar_notes', revised)

    def test_unspaced_chinese_title_variation_has_advice(self):
        first = self.write('子代理并行开发进展')
        second = self.write('子代理并行开发进度')
        self.assertEqual([item['id'] for item in second['similar_notes']], [first['id']])
        # Advice never merges notes: the second one is saved separately (and takes effect, no subject clash).
        self.assertNotEqual(first['id'], second['id'])
        self.assertEqual(second['status'], 'active')

    def test_shared_chinese_topic_word_does_not_match_unrelated_title(self):
        self.write('子代理并行开发进展')
        unrelated = self.write('子代理预算耗尽后的恢复规则')
        self.assertNotIn('similar_notes', unrelated)


if __name__ == '__main__':
    unittest.main()
