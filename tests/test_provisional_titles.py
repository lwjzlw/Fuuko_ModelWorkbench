"""Placeholder titles (new chats, continuations) follow the first message that says what the work is."""
from pathlib import Path
import sys
import tempfile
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
