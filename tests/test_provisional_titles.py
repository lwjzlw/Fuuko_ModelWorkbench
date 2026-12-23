"""Placeholder titles (new chats, continuations) follow the first message that says what the work is."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from store import Store
import session_lifecycle


class ProvisionalTitleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name); (root / 'p').mkdir()
        self.store = Store(root / 'data')
        self.project = self.store.add_project('P', root / 'p')
        self.source = self.store.create_chat(self.project['id'], 'fixture', 'model', '旧对话')

    def send(self, chat, text):
        self.store.add_message(chat['id'], 'user', text, accept_lifecycle=True)
        return self.store.chat_header(chat['id'])

    def test_continuation_title_follows_first_substantive_message(self):
        chat = self.store.continue_chat(self.source['id'])
        self.assertEqual((chat['title'], chat['title_source']), ('接续：旧对话', 'placeholder'))
        chat = self.send(chat, '继续上一个对话的工作')
        self.assertEqual((chat['title'], chat['title_source']), ('接续：旧对话', 'placeholder'), 'generic opener keeps the placeholder')
        chat = self.send(chat, '把工作树改成按工作内容生长，不按项目分')
        self.assertEqual(chat['title_source'], 'auto')
        self.assertTrue(chat['title'].startswith('把工作树改成按工作内容生长'))
        before = chat['title']
        chat = self.send(chat, '再顺手修一下侧栏')
        self.assertEqual(chat['title'], before, 'only the placeholder is replaced, once')

    def test_new_chat_greeting_does_not_become_the_title(self):
        chat = self.store.create_chat(self.project['id'], 'fixture', 'model')
        chat = self.send(chat, '你好')
        self.assertEqual((chat['title'], chat['title_source']), ('新对话', 'placeholder'))
        chat = self.send(chat, '帮我整理一下按钮布局')
        self.assertEqual((chat['title'], chat['title_source']), ('整理一下按钮布局', 'auto'))

    def test_manual_titles_are_not_protected(self):
        # Titles given at creation (continuation, import, a rename) are provisional too: the first substantive message names the chat.
        chat = self.store.continue_chat(self.source['id'], title='创建时给的名字')
        self.assertEqual(chat['title_source'], 'manual')
        chat = self.send(chat, '实现一个新功能并补测试')
        self.assertEqual((chat['title'], chat['title_source']), ('实现一个新功能并补测试', 'auto'))

    def test_rename_after_real_content_is_not_overwritten_by_later_messages(self):
        chat = self.store.create_chat(self.project['id'], 'fixture', 'model')
        self.send(chat, '整理额度页的布局')
        self.store.update_chat(chat['id'], title='改过的名字')
        self.assertEqual(self.store.chat_header(chat['id'])['title_source'], 'manual')
        chat = self.send(chat, '再加一个刷新按钮')
        self.assertEqual(chat['title'], '改过的名字', 'the first substantive message already happened')

    def test_pin_blocks_first_message_and_organize_without_blocking_work_items(self):
        chat = self.source
        native = SimpleNamespace(store=self.store, chat_id=chat['id'], project_id=self.project['id'])
        pinned = self.store.update_chat(chat['id'], title='长期项目', title_revision=chat['title_revision'], title_locked=True)
        self.assertIs(pinned['title_locked'], True)
        self.assertEqual(pinned['title_revision'], chat['title_revision'] + 1)
        after = self.send(chat, '整理工具清单')
        for key in ['title', 'title_locked', 'title_revision', 'title_source']:
            self.assertEqual(after[key], pinned[key])
        result = session_lifecycle.organize(native, {})
        self.assertIs(result['title_editable'], False)
        self.assertEqual(result['formal_item']['title'], '整理工具清单')
        self.assertIs(session_lifecycle.inventory(native, {})['chats'][0]['title_locked'], True)
        with self.assertRaisesRegex(ValueError, '已固定'):
            session_lifecycle.organize(native, {'title': '新标题', 'title_revision': pinned['title_revision']})
        with self.assertRaises(ValueError):
            session_lifecycle.organize(native, {'title_locked': False})
        self.assertIs(Store(self.store.data_dir).chat_header(chat['id'])['title_locked'], True)
        unpinned = self.store.update_chat(chat['id'], title='保留', title_revision=pinned['title_revision'], title_locked=False)
        with self.assertRaisesRegex(ValueError, '冲突'):
            session_lifecycle.organize(native, {'title': '旧版本', 'title_revision': pinned['title_revision']})
        updated = session_lifecycle.organize(native, {'title': '新标题', 'title_revision': unpinned['title_revision']})
        self.assertEqual((updated['title_editable'], updated['title']), (True, '新标题'))

    def test_pin_invalid_and_stale_updates_are_atomic(self):
        chat = self.source
        for fields in [{'title_locked': 1, 'title_revision': 1}, {'title_locked': True},
                       {'title_revision': True}, {'title_revision': None}]:
            with self.assertRaises(ValueError):
                self.store.update_chat(chat['id'], title='无效', **fields)
        self.assertEqual(self.store.chat_header(chat['id']), chat)
        pin = self.store.update_chat(chat['id'], title='固定', title_locked=True, title_revision=chat['title_revision'])
        for fields in [{}, {'title_locked': False, 'title_revision': chat['title_revision']}]:
            with self.assertRaisesRegex(ValueError, '已改变'):
                self.store.update_chat(chat['id'], title='旧窗口', archived=True, **fields)
        self.assertEqual(self.store.chat_header(chat['id']), pin)
        self.assertIs(self.store.continue_chat(chat['id'])['title_locked'], False)
        self.store.update_chat(chat['id'], title='取消固定', title_locked=False, title_revision=pin['title_revision'])
        self.assertEqual(self.send(chat, '第一条重要消息')['title'], '第一条重要消息')

    def test_migrate_existing_chat_keeps_title_and_revision(self):
        with self.store._connection() as db:
            db.execute('ALTER TABLE chats DROP COLUMN title_locked')
        readonly = Store(self.store.data_dir, read_only=True)
        self.assertIs(readonly.chat_header(self.source['id'])['title_locked'], False)
        upgraded = Store(self.store.data_dir).chat_header(self.source['id'])
        self.assertEqual(upgraded, self.source)
        self.assertIs(upgraded['title_locked'], False)

    def test_old_long_chats_are_not_renamed(self):
        chat = self.store.create_chat(self.project['id'], 'fixture', 'model', '旧会话标题')
        for _ in range(3):
            self.store.add_message(chat['id'], 'user', '早先讨论过的具体内容')
        chat = self.send(chat, '后来的一个具体问题')
        self.assertEqual(chat['title'], '旧会话标题')

    def test_generic_detection(self):
        for text in ('继续', '好的，接着做', 'hi', '可以，开始', '继续上一个对话的工作'):
            self.assertIsNone(session_lifecycle.provisional_title(text), text)
        self.assertEqual(session_lifecycle.provisional_title('修复侧栏横向滚动'), '修复侧栏横向滚动')


if __name__ == '__main__':
    unittest.main()
