"""Model/background notes take effect without a user click; leftovers are settled automatically.

Covers memory_lifecycle.settle / settle_backlog, the memory_note_write path, undoing an automatic
replacement, and the background job skipping CLI chats. Synthetic data only; no model calls.
"""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from auto_memory import AutoMemory
import memory_lifecycle
import memory_settings
from native_tools import NativeTools
from store import Store


class AutoSettleTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='mwb-auto-settle-')
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        project = root / 'project'
        project.mkdir()
        self.store = Store(root / 'data')
        self.project = self.store.add_project('fixture', str(project))['id']
        self.chat = self.store.create_chat(self.project, 'fixture', 'model')['id']
        self.user = self.store.add_message(self.chat, 'user', '以后提交前先跑单元测试，这是长期要求。', 'fixture', 'model')
        self.tools = NativeTools({'workspace': str(project), 'data_dir': str(root / 'data'), 'run_id': 'settle-fixture',
                                  'project_id': self.project, 'provider': 'fixture', 'model': 'model', 'mode': 'full',
                                  'chat_id': self.chat, 'source_message_id': self.user['id']})
        self.addCleanup(self.tools.close)
        self.memory = self.tools.long_memory
        self.context = (self.project, 'fixture', 'model')

    def note(self, title, content, **kwargs):
        return self.memory.save_note(*self.context, 'model', title, content, '合成依据', actor='model',
                                     chat_id=self.chat, message_id=self.user['id'], **kwargs)

    def history(self, item):
        return self.memory.note_history(*self.context, item['id'])

    def age(self, item, hours):
        stamp = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec='microseconds')
        with self.store._connection() as db:
            db.execute('UPDATE recall_documents SET updated_at=? WHERE id=?', (stamp, item['id']))

    def test_tool_note_is_active_at_once_and_audited(self):
        item = self.tools.call('memory_note_write', {'title': '提交前测试', 'content': '提交前先跑单元测试。', 'reason': '用户要求'})
        self.assertEqual(item['status'], 'active')
        self.assertNotIn('pending_reason', item)
        found = self.memory.search(*self.context, '单元测试', kind='note')['items']
        self.assertEqual([row['id'] for row in found], [item['id']])
        reasons = [(row['actor'], row['reason']) for row in self.history(item)]
        self.assertIn(('model', '自动生效完成：accept'), reasons)
        # The same note again is a duplicate of the one in use, not a second copy.
        again = self.tools.call('memory_note_write', {'title': '提交前测试', 'content': '提交前先跑单元测试。', 'reason': '重复'})
        self.assertEqual(again['id'], item['id'])

    def test_revision_replaces_the_old_note_and_can_be_undone(self):
        first = self.tools.call('memory_note_write', {'title': '测试命令', 'content': '用 pytest 跑测试。', 'reason': '初稿'})
        second = self.tools.call('memory_note_write', {'title': '测试命令', 'content': '用 unittest 跑测试。', 'reason': '纠正',
                                                       'note_id': first['id']})
        self.assertNotEqual(second['id'], first['id'])
        self.assertEqual(second['status'], 'active')
        old = self.memory.get(*self.context, first['id'])
        self.assertEqual((old['status'], old['superseded_by']), ('superseded', second['id']))
        with self.assertRaisesRegex(ValueError, '先撤回那一条'):
            self.memory.transition_note(*self.context, first['id'], 'restore', old['revision'])
        # Undo: withdraw the replacement, then bring the old note back.
        current = self.memory.get(*self.context, second['id'])
        self.memory.transition_note(*self.context, second['id'], 'retract', current['revision'])
        restored = self.memory.transition_note(*self.context, first['id'], 'restore', old['revision'])
        self.assertEqual((restored['status'], restored['superseded_by']), ('active', ''))
        found = {row['id'] for row in self.memory.search(*self.context, '测试', kind='note')['items']}
        self.assertEqual(found, {first['id']})

    def test_subject_conflict_waits_then_is_withdrawn_and_restorable(self):
        user_note = self.memory.save_note(*self.context, 'model', '部署端口', '服务用 8080 端口。', '用户填写',
                                          metadata={'subject': '部署端口'})
        self.assertEqual(user_note['status'], 'active')
        clash = self.note('部署端口（新）', '服务改用 9090 端口。', metadata={'subject': '部署端口'})
        settled = self.memory.settle_note(clash['id'], 'model')
        self.assertEqual(settled['status'], 'candidate')
        self.assertIn('同主题', settled['pending_reason'])
        # Inside the grace period it is only retried.
        self.assertEqual(memory_lifecycle.settle_backlog(self.memory), {'adopted': 0, 'withdrawn': 0, 'pending': 1})
        self.assertEqual(self.memory.get(*self.context, clash['id'])['status'], 'candidate')
        self.age(clash, memory_lifecycle.AUTO_SETTLE_HOURS + 1)
        self.assertEqual(memory_lifecycle.settle_backlog(self.memory), {'adopted': 0, 'withdrawn': 1, 'pending': 0})
        withdrawn = self.memory.get(*self.context, clash['id'])
        self.assertEqual(withdrawn['status'], 'retracted')
        last = self.history(clash)[0]
        self.assertEqual(last['actor'], 'auto')
        self.assertIn('同主题', last['reason'])
        # The user's note is untouched, and the withdrawn one comes back as a candidate on request.
        self.assertEqual(self.memory.get(*self.context, user_note['id'])['status'], 'active')
        back = self.memory.transition_note(*self.context, clash['id'], 'restore', withdrawn['revision'])
        self.assertEqual(back['status'], 'candidate')

    def test_backlog_adopts_candidates_saved_before_automatic_settling(self):
        old = self.note('构建方式', '用 Build.ps1 编译桌面程序。')
        recent = self.note('启动方式', '用 Launch.pyw 启动。')
        self.assertEqual((old['status'], recent['status']), ('candidate', 'candidate'))  # direct save_note: no settling
        self.age(old, memory_lifecycle.AUTO_SETTLE_HOURS + 5)
        with self.store._connection() as db:
            self.assertEqual(memory_lifecycle.pending_count(db), 2)
        # Old or recent, a candidate that passes the checks is adopted on the next sweep.
        self.assertEqual(memory_lifecycle.settle_backlog(self.memory), {'adopted': 2, 'withdrawn': 0, 'pending': 0})
        for item in (old, recent):
            self.assertEqual(self.memory.get(*self.context, item['id'])['status'], 'active')
        with self.store._connection() as db:
            self.assertEqual(memory_lifecycle.pending_count(db), 0)

    def test_user_notes_are_never_settled_automatically(self):
        mine = self.memory.save_note(*self.context, 'model', '我的条目', '手动保存的内容。', '用户填写')
        draft = self.memory.save_note(*self.context, 'model', '我的草稿', '准备替代上一条。', '用户填写',
                                      metadata={'supersedes': [mine['id']], 'related_revisions': {mine['id']: mine['revision']}})
        self.assertEqual(draft['status'], 'candidate')
        self.age(draft, memory_lifecycle.AUTO_SETTLE_HOURS + 1)
        self.assertEqual(memory_lifecycle.settle(self.memory, draft['id'])['status'], 'candidate')
        self.assertEqual(memory_lifecycle.settle_backlog(self.memory), {'adopted': 0, 'withdrawn': 0, 'pending': 0})
        self.assertEqual(self.memory.get(*self.context, mine['id'])['status'], 'active')


class BackgroundSkipsCliTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='mwb-auto-cli-')
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        (root / 'project').mkdir()
        self.store = Store(root / 'data')
        self.project = self.store.add_project('fixture', str(root / 'project'))['id']
        (self.store.data_dir / 'providers.json').write_text(json.dumps({'schema_version': 1, 'providers': [
            {'id': 'fixture', 'protocol': 'chat_completions', 'timeout_seconds': 0},
            {'id': 'gateway_claude', 'protocol': 'cli_claude', 'api_source_id': 'fixture', 'timeout_seconds': 0}]}), encoding='utf-8')
        memory_settings.update(self.store.data_dir, {'semantic_enabled': False, 'idle_seconds': 30})
        self.auto = AutoMemory(self.store, runner=lambda request: {'plan': {'notes': []}})
        self.addCleanup(self.auto.stop)

    def pair(self, provider):
        chat = self.store.create_chat(self.project, provider, 'model')['id']
        self.store.add_message(chat, 'user', '一段已完成的对话内容，用于后台整理。', provider, 'model')
        self.store.add_message(chat, 'assistant', '好的，已记下。', provider, 'model', 'complete')
        return chat

    def test_cli_chats_are_not_consolidated(self):
        for provider in ('claude_cli', 'gateway_claude'):
            self.pair(provider)
        self.assertIsNone(self.auto._batch(force=True))
        api_chat = self.pair('fixture')
        self.assertEqual(self.auto._batch(force=True)['chat_id'], api_chat)
        status = self.auto.status()
        self.assertEqual((status['pending_notes'], status['settle_hours']), (0, memory_lifecycle.AUTO_SETTLE_HOURS))


if __name__ == '__main__':
    unittest.main()
