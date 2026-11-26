"""Work graph: a content tree independent of projects/chats; closeouts and plans file by work_path."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from store import Store
from organization_store import OrganizationError
import plugin_session
import session_closeout
import work_graph


class WorkGraphTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='work-graph-'); self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for name in ('a', 'b'):
            (root / name).mkdir()
        self.store = Store(root / 'data')
        self.a = self.store.add_project('项目甲', str(root / 'a'))
        self.b = self.store.add_project('项目乙', str(root / 'b'))
        self.graph = self.store.work_graph

    def chat(self, project, title='会话'):
        chat = self.store.create_chat(project['id'], 'fixture', 'model', title)
        self.store.add_message(chat['id'], 'user', '合成请求')
        return chat

    def native(self, project, chat):
        message = self.store.add_message(chat['id'], 'assistant', '', 'fixture', 'model', 'pending')
        return SimpleNamespace(store=self.store, project_id=project['id'], chat_id=chat['id'], assistant_message_id=message['id'],
                               provider='fixture', model='model', run_id='run', mode='full', delegated=False, request={}, workspace=project['path'])

    def closeout(self, project, chat, **extra):
        return session_closeout.call(self.native(project, chat), {'category': 'code', 'summary': '合成收尾', **extra})

    def nodes(self, **query):
        return {tuple(self.graph.node(n['id'])['node']['path']): n for n in self.graph.graph(**query)['nodes']}

    def test_paths_grow_the_tree_and_reuse_existing_nodes(self):
        with self.store.organization.connection(True) as db:
            leaf = self.graph.resolve(db, '工作台 / 界面 / 工作地图')
            again = self.graph.resolve(db, '工作台／界面 > 工作地图 ')
            self.assertEqual(leaf['id'], again['id'])
            self.assertEqual(self.graph.path_of(db, leaf['id']), ['工作台', '界面', '工作地图'])
        with self.assertRaises(OrganizationError):
            work_graph.split_path('/'.join(['层'] * (work_graph.MAX_DEPTH + 1)))
        self.assertEqual(len(self.graph.graph()['nodes']), 3)

    def test_closeouts_file_by_content_across_projects(self):
        first, second = self.chat(self.a), self.chat(self.b)
        ack = self.closeout(self.a, first, work_path='工作台/界面/工作地图', pending=['重开后验收'], changes=['work_map.js'])
        self.assertEqual(ack['work_node']['path'], ['工作台', '界面', '工作地图'])
        # Same work continued from another project (e.g. opened the wrong one): same node, both projects listed.
        self.closeout(self.b, second, work_path='工作台/界面/工作地图', next_action='做拖拽排序')
        node = self.nodes()[('工作台', '界面', '工作地图')]
        self.assertEqual(node['contributions'], 2)
        self.assertEqual(set(node['projects']), {'项目甲', '项目乙'})
        self.assertEqual((node['state'], node['next_action']), ('active', '做拖拽排序'))
        # A later closeout without a path in the same chat follows the chat's node.
        ack = self.closeout(self.b, second, summary='补测试')
        self.assertEqual(ack['work_node']['filed_by'], 'fallback')
        # Filtering by project keeps the node and its ancestors.
        self.assertIn(('工作台',), self.nodes(project_id=self.b['id']))

    def test_unfiled_records_wait_for_the_user_and_can_be_filed(self):
        chat = self.chat(self.a)
        ack = self.closeout(self.a, chat, pending=['确认方向'])
        self.assertTrue(ack['work_node']['unfiled'])
        data = self.graph.graph()
        self.assertEqual(data['unfiled_total'], 1)
        self.assertEqual([r['attention'] for r in data['inbox']], ['file'])
        closeout_id = data['unfiled'][0]['id']
        self.graph.refile({'closeout_id': closeout_id, 'path': '桌宠/人格设定'})
        data = self.graph.graph()
        self.assertEqual(data['unfiled_total'], 0)
        node = self.nodes()[('桌宠', '人格设定')]
        self.assertEqual((node['attention'], node['waiting_on']), ('you', '确认方向'))

    def test_bad_path_is_rejected_before_anything_is_saved(self):
        chat = self.chat(self.a)
        with self.assertRaises(OrganizationError):
            self.closeout(self.a, chat, work_path='   ')
        self.assertEqual(session_closeout.call(self.native(self.a, chat), {'action': 'list'})['total_available'], 0)

    def test_plan_needs_a_path_once_then_follows_the_chat(self):
        chat = self.chat(self.a)
        native = self.native(self.a, chat)
        with self.assertRaises(OrganizationError):
            plugin_session.organize(native, {'plan': [{'title': '调查'}]})
        result = plugin_session.organize(native, {'work_path': '工作台/按钮整理', 'plan': [{'title': '盘点', 'status': 'done'}, {'title': '合并'}]})
        self.assertEqual(result['work_plan']['path'], ['工作台', '按钮整理'])
        result = plugin_session.organize(native, {'plan': [{'title': '盘点', 'status': 'done'}, {'title': '合并', 'status': 'done'}]})
        self.assertEqual(result['work_plan']['steps'], 2)
        node = self.nodes()[('工作台', '按钮整理')]
        self.assertEqual((node['progress'], node['state']), ({'done': 2, 'total': 2}, 'active'))
        self.assertIn('工作台/按钮整理', plugin_session.organize(native, {})['work_paths'])

    def test_user_edits_move_merge_accept(self):
        with self.store.organization.connection(True) as db:
            a = self.graph.resolve(db, '甲/子')
            b = self.graph.resolve(db, '乙/子')
            c = self.graph.resolve(db, '乙/另一个')
        chat = self.chat(self.a)
        self.closeout(self.a, chat, work_node=a['id'], pending=['看一下'])
        moved = self.graph.move({'id': c['id'], 'revision': c['revision'], 'parent_id': None})['node']
        self.assertIsNone(moved['parent_id'])
        with self.assertRaises(OrganizationError):
            self.graph.move({'id': b['parent_id'], 'revision': 1, 'parent_id': b['id']})  # into its own child
        # Merge 甲 into 乙: same-named children merge too, contributions follow.
        with self.store.organization.connection() as db:
            first = self.graph._node(db, a['parent_id']); second = self.graph._node(db, b['parent_id'])
        self.graph.merge({'id': first['id'], 'revision': first['revision'], 'into': second['id']})
        merged = self.nodes()[('乙', '子')]
        self.assertEqual(merged['contributions'], 1)
        self.assertNotIn(('甲',), self.nodes())
        done = self.graph.accept({'id': merged['id'], 'revision': merged['revision']})['node']
        self.assertEqual(done['state'], 'done')
        self.assertTrue(done['result'].startswith('[用户验收] 合成收尾'))
        self.assertEqual([r for r in self.graph.graph()['inbox'] if r['kind'] == 'node'], [])

    def test_dragged_positions_are_kept_cleared_by_moves_and_validated(self):
        with self.store.organization.connection(True) as db:
            child = self.graph.resolve(db, '甲/子')
            other = self.graph.resolve(db, '乙')
        pinned = self.graph.pin({'id': child['id'], 'dx': 120.25, 'dy': -40})
        self.assertEqual(pinned['pin'], {'dx': 120.2, 'dy': -40.0})
        node = next(n for n in self.graph.graph()['nodes'] if n['id'] == child['id'])
        self.assertEqual(node['pin'], {'dx': 120.2, 'dy': -40.0})
        # Pinning is presentation only: no revision bump, so it never races an assistant's update.
        with self.store.organization.connection() as db:
            self.assertEqual(self.graph._node(db, child['id'])['revision'], child['revision'])
        for bad in ({'id': child['id'], 'dx': 'far', 'dy': 0}, {'id': child['id'], 'dx': 1e9, 'dy': 0},
                    {'id': child['id'], 'dx': float('nan'), 'dy': 0}, {'id': child['id'], 'dx': 1, 'dy': 1, 'x': 2}):
            with self.assertRaises(OrganizationError):
                self.graph.pin(bad)
        # A new parent means automatic placement again.
        self.graph.move({'id': child['id'], 'revision': child['revision'], 'parent_id': other['id']})
        self.assertIsNone(next(n for n in self.graph.graph()['nodes'] if n['id'] == child['id'])['pin'])
        self.graph.pin({'id': other['id'], 'dx': 5, 'dy': 6})
        self.assertEqual(self.graph.pin({'id': other['id'], 'clear': True})['pin'], None)
        self.graph.pin({'id': other['id'], 'dx': 5, 'dy': 6})
        self.assertEqual(self.graph.unpin_all({}), {'cleared': 1})
        self.assertTrue(all(n['pin'] is None for n in self.graph.graph()['nodes']))

    def test_import_from_earlier_per_project_structure(self):
        chat = self.chat(self.a, '旧会话')
        item = self.store.organization.create({'project_id': self.a['id'], 'title': '旧目标'})
        self.store.organization.chat({'id': item['id'], 'revision': item['revision'], 'chat_id': chat['id'], 'primary': True})
        item = self.store.organization.list(project_id=self.a['id'])['items'][0]
        self.store.work_tree.move_goal({'id': item['id'], 'revision': item['revision'], 'workstream': 'UI 与交互'})
        other = self.store.organization.create({'project_id': self.b['id'], 'title': '另一个旧目标'})
        self.store.work_tree.move_goal({'id': other['id'], 'revision': other['revision'], 'workstream': 'UI 与交互'})
        self.closeout(self.a, chat)  # closeout bound to the old item via the chat link
        self.assertEqual(self.graph.graph()['legacy'], {'workstreams': 1, 'items': 2})
        result = self.graph.import_legacy({})
        self.assertEqual(result['created'], 3)
        nodes = self.nodes()
        self.assertEqual(set(nodes), {('UI 与交互',), ('UI 与交互', '旧目标'), ('UI 与交互', '另一个旧目标')}, 'projects merged by workstream title')
        self.assertEqual(nodes[('UI 与交互', '旧目标')]['contributions'], 1)
        self.assertIsNone(self.graph.graph()['legacy'])

    def test_import_status_file(self):
        status = Path(self.a['path']) / 'status'; status.mkdir()
        (status / 'work_items.json').write_text(json.dumps({'work_items': [
            {'id': 'X-1', 'title': '微信读取', 'workstream': '本机工具'}, {'id': 'X-2', 'title': '工作地图', 'workstream': '界面'}]}, ensure_ascii=False), encoding='utf-8')
        self.assertEqual(self.graph.import_status_file({'project_id': self.a['id']})['created'], 4)
        self.assertEqual(self.graph.import_status_file({'project_id': self.a['id']})['created'], 0, 'idempotent')
        self.assertIn(('本机工具', '微信读取'), self.nodes())


if __name__ == '__main__':
    unittest.main()
