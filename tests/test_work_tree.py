"""Work tree: workstreams, goals, plan steps, closeout writeback and the inbox. Synthetic Store only."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from store import Store
from organization_store import OrganizationError
import plugin_session
import session_closeout
import work_tree


class WorkTreeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='work-tree-'); self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        (root / 'p').mkdir()
        self.store = Store(root / 'data')
        self.project = self.store.add_project('Synthetic', str(root / 'p'))
        self.tree = self.store.work_tree
        self.org = self.store.organization

    def goal(self, title, **fields):
        chat = self.store.create_chat(self.project['id'], 'fixture', 'model', title)
        self.store.add_message(chat['id'], 'user', 'Synthetic request')
        item = self.org.create({'project_id': self.project['id'], 'title': title, **fields})
        item = self.org.chat({'id': item['id'], 'revision': item['revision'], 'chat_id': chat['id'], 'primary': True})
        return item, chat

    def native(self, chat):
        message = self.store.add_message(chat['id'], 'assistant', '', 'fixture', 'model', 'pending')
        return SimpleNamespace(store=self.store, project_id=self.project['id'], chat_id=chat['id'], assistant_message_id=message['id'],
                               provider='fixture', model='model', run_id='run', mode='full', delegated=False, request={}, workspace=self.project['path'])

    def test_auto_goals_stay_loose_until_substantive_and_flat_mode_for_small_projects(self):
        self.goal('只聊了一句')
        item, chat = self.goal('真的在做的事')
        self.tree.set_plan(item['id'], [{'title': '读代码', 'status': 'done'}, {'title': '改代码', 'status': 'active'}])
        data = self.tree.tree(self.project['id'])
        self.assertEqual(data['mode'], 'flat')
        self.assertEqual([g['title'] for g in data['unassigned']], ['真的在做的事'])
        self.assertEqual(data['unassigned'][0]['progress'], {'done': 1, 'total': 2})
        self.assertEqual(data['unassigned'][0]['state'], 'active', 'a plan activates a triage goal')
        self.assertEqual([g['title'] for g in data['loose']], ['只聊了一句'])

    def test_workstreams_switch_the_board_and_rename_moves_goals(self):
        item, _ = self.goal('目标甲')
        moved = self.tree.move_goal({'id': item['id'], 'revision': item['revision'], 'workstream': 'CLI 接入'})['item']
        data = self.tree.tree(self.project['id'])
        self.assertEqual(data['mode'], 'workstreams')
        stream = data['workstreams'][0]
        self.assertEqual((stream['title'], [g['title'] for g in stream['goals']]), ('CLI 接入', ['目标甲']))
        self.tree.save_workstream({'id': stream['id'], 'title': 'CLI 与交互'})
        self.assertEqual(self.tree.goal(item['id'])['goal']['workstream'], 'CLI 与交互')
        self.tree.save_workstream({'id': stream['id'], 'archived': True})
        data = self.tree.tree(self.project['id'])
        self.assertEqual([g['title'] for g in data['unassigned']], ['目标甲'], 'archiving a line keeps its goals')
        with self.assertRaises(OrganizationError):
            self.tree.move_goal({'id': item['id'], 'revision': moved['revision'], 'workstream': 'x'})  # stale revision

    def test_many_goals_use_the_board_even_without_workstreams(self):
        for n in range(work_tree.FLAT_GOAL_LIMIT + 1):
            item, _ = self.goal(f'目标{n}')
            self.org.update({'id': item['id'], 'revision': item['revision'], 'state': 'active'})
        self.assertEqual(self.tree.tree(self.project['id'])['mode'], 'workstreams')

    def test_closeout_updates_goal_and_inbox_then_user_accepts(self):
        item, chat = self.goal('agy 图片')
        session_closeout.call(self.native(chat), {'category': 'code', 'summary': '原图经 ACP 发送', 'changes': ['cli_agy_acp.py'],
                                                  'pending': ['重开工作台后发图验收'], 'next_action': '重开后在 agy 聊天发图'})
        goal = self.tree.goal(item['id'])['goal']
        self.assertEqual((goal['state'], goal['waiting_on'], goal['next_action']), ('waiting', '重开工作台后发图验收', '重开后在 agy 聊天发图'))
        self.assertEqual(goal['closeouts'][0]['summary'], '原图经 ACP 发送')
        inbox = self.tree.inbox()
        self.assertEqual([(r['title'], r['attention']) for r in inbox['items']], [('agy 图片', 'you')])
        accepted = self.tree.accept({'id': item['id'], 'revision': goal['revision']})['item']
        self.assertEqual(accepted['state'], 'done')
        self.assertIn('原图经 ACP 发送', accepted['result'])
        self.assertEqual(self.tree.inbox()['items'], [])
        history = self.org.detail(item['id'])['history']
        self.assertEqual([h['actor'] for h in history[:2]], ['user', 'assistant'])

    def test_finished_work_without_pending_needs_review(self):
        item, chat = self.goal('只读调查')
        session_closeout.call(self.native(chat), {'category': 'analysis', 'summary': '结论', 'changes': ['report.md']})
        self.assertEqual(self.tree.inbox()['items'][0]['attention'], 'review')

    def test_session_organize_plan_goes_to_the_work_graph(self):
        # Plans are filed in the content-based work graph (by work_path), not on the chat's per-project goal.
        item, chat = self.goal('多步任务')
        native = self.native(chat)
        with self.assertRaises(OrganizationError):
            plugin_session.organize(native, {'plan': [{'title': '调查'}]})
        result = plugin_session.organize(native, {'work_path': '工作台/多步任务', 'plan': [{'title': '调查', 'status': 'done'}, {'title': '实现'}]})
        self.assertIn('work_plan', result['changed'])
        self.assertEqual(result['work_plan']['path'], ['工作台', '多步任务'])
        self.assertEqual(self.tree.goal(item['id'])['goal']['steps'], [], 'the per-project goal is left alone')

    def test_import_workstreams_from_status_file(self):
        status = Path(self.project['path']) / 'status'; status.mkdir()
        (status / 'work_items.json').write_text(json.dumps({'work_items': [
            {'id': 'X-1', 'title': '甲', 'workstream': '线一'}, {'id': 'X-2', 'title': '乙', 'workstream': '线一'},
            {'id': 'X-3', 'title': '丙', 'workstream': '线二'}]}, ensure_ascii=False), encoding='utf-8')
        self.assertTrue(self.tree.tree(self.project['id'])['import_available'])
        result = self.tree.import_workstreams({'project_id': self.project['id']})
        self.assertEqual(result['created'], 2)
        streams = self.tree.tree(self.project['id'])['workstreams']
        self.assertEqual([s['title'] for s in streams], ['线一', '线二'])
        self.assertIn('X-1 甲', streams[0]['summary'])
        self.assertEqual(self.tree.import_workstreams({'project_id': self.project['id']})['created'], 2, 'idempotent')
        self.assertEqual(len(self.tree.tree(self.project['id'])['workstreams']), 2)


if __name__ == '__main__':
    unittest.main()
