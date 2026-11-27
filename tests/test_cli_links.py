"""Continued ("接续") chats on CLI sources: linked chats are exported as files the CLI can read."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
sys.path.insert(0, str(ROOT / 'tests'))
import cli_agy  # noqa: E402
import cli_claude  # noqa: E402
import cli_links  # noqa: E402
import worker  # noqa: E402
from store import Store  # noqa: E402
from test_cli_agy import AgyTestBase  # noqa: E402
from test_cli_claude import ClaudeBase  # noqa: E402


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='cli-links-', dir=ROOT / 'tests')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'project').mkdir()
        self.data = self.root / 'data'
        self.store = Store(self.data)
        project = self.store.add_project('Synthetic', str(self.root / 'project'))
        self.grand = self.store.create_chat(project['id'], 'other', 'gpt-x', '最早的对话')
        self.store.add_message(self.grand['id'], 'user', 'GRAND_MARK 角色以示例角色为样例')
        self.source = self.store.continue_chat(self.grand['id'])
        self.store.add_message(self.source['id'], 'user', 'SOURCE_USER_MARK 人格本体与其他设定拆开')
        self.store.add_message(self.source['id'], 'assistant', 'SOURCE_REPLY_MARK 已拆分')
        self.target = self.store.continue_chat(self.source['id'])

    def test_direct_and_nested_sources_are_exported(self):
        entries = cli_links.prepare(self.store, self.data, self.target['id'])
        self.assertEqual([e['source_chat_id'] for e in entries], [self.source['id'], self.grand['id']])
        direct = Path(entries[0]['path']).read_text(encoding='utf-8')
        self.assertIn('SOURCE_USER_MARK', direct)
        self.assertIn('SOURCE_REPLY_MARK', direct)
        self.assertEqual(entries[0]['via'], '')
        nested = Path(entries[1]['path']).read_text(encoding='utf-8')
        self.assertIn('GRAND_MARK', nested)
        self.assertIn('所接续的对话', entries[1]['via'])
        self.assertEqual(Path(entries[0]['path']).parent, cli_links.export_dir(self.data, self.target['id']))

    def test_unlinked_export_is_removed_and_no_links_gives_nothing(self):
        entries = cli_links.prepare(self.store, self.data, self.target['id'])
        self.store.unlink_chats(self.target['id'], self.source['id'])
        self.assertEqual(cli_links.prepare(self.store, self.data, self.target['id']), [])
        lonely = self.store.create_chat(self.target['project_id'], 'other', 'gpt-x', '独立')
        self.assertEqual(cli_links.prepare(self.store, self.data, lonely['id']), [])
        self.assertTrue(Path(entries[0]['path']).exists())  # Left as-is until the next export with links.
        self.store.link_chats(self.target['id'], self.grand['id'])
        again = cli_links.prepare(self.store, self.data, self.target['id'])
        self.assertEqual([e['source_chat_id'] for e in again], [self.grand['id']])
        self.assertFalse(Path(entries[0]['path']).exists())

    def test_long_chat_keeps_first_and_latest_messages(self):
        for index in range(40):
            self.store.add_message(self.source['id'], 'user', f'MSG{index:02d} ' + '长' * 20000)
        text, count = cli_links.transcript(self.store, self.source['id'], '')
        self.assertLessEqual(len(text), cli_links.FILE_LIMIT)
        self.assertIn('SOURCE_USER_MARK', text)
        self.assertIn('MSG39', text)
        self.assertIn('较早的消息因长度未导出', text)
        self.assertEqual(count, 42)

    def test_notes(self):
        entries = cli_links.prepare(self.store, self.data, self.target['id'])
        full, short = cli_links.note(entries), cli_links.note(entries, full=False)
        self.assertIn('先用读文件工具阅读', full)
        self.assertIn(entries[0]['path'], full)
        self.assertIn('SOURCE_USER_MARK', full)  # last user message preview
        self.assertIn(entries[1]['path'], short)
        self.assertLess(len(short), len(full))
        self.assertEqual(cli_links.note([]), '')
        self.assertEqual(cli_links.with_note('问', ''), '问')
        self.assertEqual(cli_links.with_note([{'type': 'image'}], 'N')[0], {'type': 'text', 'text': 'N'})
        self.assertTrue(cli_links.needs_full(entries, None))
        self.assertTrue(cli_links.needs_full(entries, 's1'))
        cli_links.mark_sent(entries, 's1')
        self.assertFalse(cli_links.needs_full(entries, 's1'))
        self.assertTrue(cli_links.needs_full(entries, 's2'))
        self.assertFalse(cli_links.needs_full([], 's1'))

    def test_worker_helper(self):
        request = {'data_dir': str(self.data), 'chat_id': self.target['id']}
        self.assertEqual(len(worker.cli_linked(request)), 2)
        self.assertEqual(worker.cli_linked(dict(request, delegation_depth=1)), [])
        self.assertEqual(worker.cli_linked(dict(request, chat_id='')), [])


def fake_entry(folder):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / 'src1.md'
    path.write_text('# 导出', encoding='utf-8')
    return [{'source_chat_id': 'src1', 'title': '旧对话甲', 'provider': 'p', 'model': 'm', 'message_count': 3,
             'path': str(path), 'via': '', 'last_user_message': '最后要求', 'handoff_summary': ''}]


class ClaudeLinkedTests(ClaudeBase):
    def linked_turn(self, linked, **extra):
        events = []
        code = cli_claude.run(self.request(**extra), lambda kind, **values: events.append({'type': kind, **values}),
                              self.item, linked=linked)
        return code, events

    def test_first_turn_full_note_then_pointer_and_add_dir(self):
        linked = fake_entry(self.data / 'cli-linked' / 'chat_1')
        code, events = self.linked_turn(linked)
        self.assertEqual(code, 0)
        call = self.calls()[0]
        self.assertIn('先用读文件工具阅读', call['prompt'])
        self.assertTrue(call['prompt'].endswith('本轮问题'))
        argv = call['argv']
        self.assertEqual(argv[argv.index('--add-dir') + 1], str(Path(linked[0]['path']).parent))
        self.assertTrue(any('关联对话的导出' in e.get('text', '') for e in events if e['type'] == 'status'))
        self.linked_turn(linked)
        second = self.calls()[1]
        self.assertIn('--resume', second['argv'])
        self.assertNotIn('先用读文件工具阅读', second['prompt'])
        self.assertIn(linked[0]['path'], second['prompt'])

    def test_stale_resume_retry_gets_full_note(self):
        linked = fake_entry(self.data / 'cli-linked' / 'chat_1')
        cli_claude.save_conversation(self.data, 'chat_1', 'gone')
        os.environ['FAKE_CC_STALE'] = '1'
        code, _ = self.linked_turn(linked)
        self.assertEqual(code, 0)
        self.assertIn('先用读文件工具阅读', self.calls()[0]['prompt'])  # 'gone' never had the note either
        self.assertIn('先用读文件工具阅读', self.calls()[1]['prompt'])

    def test_session_bound_before_the_fix_still_gets_full_note_once(self):
        linked = fake_entry(self.data / 'cli-linked' / 'chat_1')
        self.linked_turn([])  # an earlier turn without links binds sess-1
        self.linked_turn(linked)
        self.assertIn('--resume', self.calls()[1]['argv'])
        self.assertIn('先用读文件工具阅读', self.calls()[1]['prompt'])
        self.linked_turn(linked)
        self.assertNotIn('先用读文件工具阅读', self.calls()[2]['prompt'])
        added = linked + [dict(linked[0], source_chat_id='src2', title='新加的关联')]
        self.linked_turn(added)
        self.assertIn('先用读文件工具阅读', self.calls()[3]['prompt'])  # a link added mid-conversation

    def test_without_links_message_is_unchanged(self):
        self.linked_turn([])
        self.assertEqual(self.calls()[0]['prompt'], '本轮问题')
        self.assertNotIn('--add-dir', self.calls()[0]['argv'])


class AgyLinkedTests(AgyTestBase):
    def test_new_conversation_gets_note_and_add_dir(self):
        os.environ['FAKE_AGY_FIXTURE'] = str(ROOT / 'tests' / 'fixtures' / 'agy' / 'out3.jsonl')
        linked = fake_entry(self.data / 'cli-linked' / 'chat_1')
        events = []
        code = cli_agy.run(self.request(), lambda kind, **v: events.append({'type': kind, **v}), linked=linked)
        self.assertEqual(code, 0)
        argv = self.argv()[-1]
        prompt = argv[argv.index('-p') + 1]
        self.assertIn('先用读文件工具阅读', prompt)
        self.assertTrue(prompt.endswith('本轮问题'))
        self.assertEqual(argv[argv.index('--add-dir') + 1], str(Path(linked[0]['path']).parent))
        bound = cli_agy.load_conversation(str(self.data), 'chat_1')
        self.assertTrue(bound)
        cli_agy.run(self.request(), lambda kind, **v: None, linked=linked)
        argv = self.argv()[-1]
        self.assertEqual(argv[argv.index('--conversation') + 1], bound)
        prompt = argv[argv.index('-p') + 1]
        self.assertNotIn('先用读文件工具阅读', prompt)
        self.assertIn(linked[0]['path'], prompt)


if __name__ == '__main__':
    unittest.main()
