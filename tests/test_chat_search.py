"""Sidebar/phone search finds chats by what was said in them (your messages and the replies), not only by title."""
from pathlib import Path
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from long_memory import LongMemory  # noqa: E402
from store import Store  # noqa: E402


class ChatSearchTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='chat-search-', dir=HERE)
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        (root / 'main').mkdir()
        (root / 'aux').mkdir()
        self.store = Store(root / 'data')
        self.memory = LongMemory(self.store)
        self.main = self.store.add_project('主项目', root / 'main')
        self.aux = self.store.add_project('来源对比', root / 'aux', kind='auxiliary', parent_project_id=self.main['id'])

    def turn(self, project, title, question, answer):
        chat = self.store.create_chat(project['id'], 'fixture', 'fixture-model', title=title)
        self.store.add_message(chat['id'], 'user', question, 'fixture', 'fixture-model', status='complete')
        reply = self.store.add_message(chat['id'], 'assistant', '', 'fixture', 'fixture-model', status='pending')
        self.store.update_message(reply['id'], content=answer, status='complete')
        return chat, reply

    def search(self, query):
        self.memory.sync()
        return self.store.recent_chats(limit=20, query=query)['chats']

    def test_messages_and_replies_are_searched_with_an_excerpt(self):
        asked, _ = self.turn(self.main, '整理侧栏', '帮我把侧栏的搜索也覆盖会话内容', '好的')
        answered, reply = self.turn(self.main, '另一件事', '看看日志', '日志里出现了 WinError 32：文件被占用。')
        self.turn(self.aux, '对比测试', '覆盖会话内容的对比', '结果一致')
        found = {c['id']: c for c in self.search('覆盖会话内容')}
        self.assertEqual(list(found), [asked['id']], '辅助工作 chats stay out of search')
        self.assertEqual(found[asked['id']]['match']['role'], 'user')
        self.assertIn('覆盖会话内容', found[asked['id']]['match']['excerpt'])
        hit = {c['id']: c for c in self.search('winerror 32')}[answered['id']]['match']  # case does not matter
        self.assertEqual((hit['role'], hit['message_id']), ('assistant', reply['id']))
        # Two characters still find recent chats by content; a title hit needs no excerpt.
        self.assertIn(answered['id'], [c['id'] for c in self.search('占用')])
        titled = {c['id']: c for c in self.search('侧栏')}[asked['id']]
        self.assertNotIn('match', titled)
        self.assertEqual(self.search('x'), [])

    def test_without_the_recall_index_search_falls_back_to_titles(self):
        bare = Store(Path(self.temporary.name) / 'bare')
        project = bare.add_project('别处', Path(self.temporary.name) / 'main')
        chat = bare.create_chat(project['id'], 'fixture', 'fixture-model', title='只有标题')
        self.assertEqual([c['id'] for c in bare.recent_chats(limit=5, query='只有标题')['chats']], [chat['id']])
        self.assertEqual(bare.recent_chats(limit=5, query='不存在的内容')['chats'], [])

    def test_project_filter_precedes_paging_and_content_search_limits(self):
        root = Path(self.temporary.name)
        (root / 'other').mkdir()
        other = self.store.add_project('其他项目', root / 'other')
        wanted, _ = self.turn(self.main, '旧会话', 'needle 占用', '好的')
        for n in range(3):
            self.turn(other, f'无关会话 {n}', 'needle 占用', '好的')
        self.memory.sync()
        # Even the content lookup budget must be applied within the selected project.
        with self.store._connection() as db:
            self.assertIn(wanted['id'], self.store._content_hits(db, 'needle', limit=1, project_id=self.main['id']))
        old_budget = Store.CONTENT_SEARCH_CHATS
        try:
            Store.CONTENT_SEARCH_CHATS = 1
            for query in ('needle', '占用'):
                result = self.store.recent_chats(limit=1, query=query, project_id=self.main['id'])
                self.assertEqual([c['id'] for c in result['chats']], [wanted['id']])
                self.assertIsNone(result['next_offset'])
        finally:
            Store.CONTENT_SEARCH_CHATS = old_budget
        second, _ = self.turn(self.main, 'needle 标题', '别的内容', '好的')
        self.memory.sync()
        page = self.store.recent_chats(limit=1, query='needle', project_id=self.main['id'])
        self.assertEqual([c['id'] for c in page['chats']], [second['id']])
        self.assertEqual(page['next_offset'], 1)
        page2 = self.store.recent_chats(limit=1, offset=1, query='needle', project_id=self.main['id'])
        self.assertEqual([c['id'] for c in page2['chats']], [wanted['id']])
        self.assertIsNone(page2['next_offset'])
        with self.assertRaises(ValueError):
            self.store.recent_chats(project_id='missing-project')


if __name__ == '__main__':
    unittest.main()
