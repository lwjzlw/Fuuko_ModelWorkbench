"""Work graph: a content tree independent of projects/chats; closeouts and plans file by work_path."""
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

    def test_a_continuation_starts_on_its_source_node(self):
        source = self.chat(self.a, '源会话')
        self.closeout(self.a, source, work_path='工作台/界面/工作地图', pending=['重开后验收'])
        follow = self.store.continue_chat(source['id'])
        self.assertEqual(self.graph.for_chat(follow['id'])['node']['path'], ['工作台', '界面', '工作地图'])
        self.assertIn(follow['id'], [c['id'] for c in self.nodes()[('工作台', '界面', '工作地图')]['chats']])
        # A closeout without a path in the continuation files there instead of waiting in 待归入 ...
        self.store.add_message(follow['id'], 'user', '合成请求')
        ack = self.closeout(self.a, follow, summary='接着做完')
        self.assertEqual((ack['work_node']['path'], ack['work_node']['filed_by']), (['工作台', '界面', '工作地图'], 'fallback'))
        # ... until its assistant names other work: then the chat follows that.
        self.closeout(self.a, follow, work_path='工作台/界面/按钮整理')
        self.assertEqual(self.graph.for_chat(follow['id'])['node']['path'], ['工作台', '界面', '按钮整理'])
        # Nothing to inherit: no node. Continuing into 辅助工作 (tests, probes): none either.
        bare = self.store.continue_chat(self.chat(self.a, '无节点')['id'])
        self.assertIsNone(self.graph.for_chat(bare['id'])['node'])
        aux = self.store.auxiliary_project(self.a['id'], '探测')
        probe = self.store.continue_chat(source['id'], project_id=aux['id'])
        self.assertIsNone(self.graph.for_chat(probe['id'])['node'])

    def test_refiling_gives_each_node_its_own_newest_record(self):
        chat = self.chat(self.a)
        self.closeout(self.a, chat, work_path='猫娘/跨端同步', pending=['实机体验跨端同步'], next_action='重启后体验')
        self.closeout(self.a, chat, work_path='猫娘/跨端同步', pending=['确认不再截断'], next_action='验证无步骤上限')
        source = self.nodes()[('猫娘', '跨端同步')]
        newest, older = [c['id'] for c in self.graph.node(source['id'])['node']['contributions']]
        # The newer record is split out to its own node: each node shows its own newest record, not the same one twice.
        self.graph.refile({'closeout_id': newest, 'path': '猫娘/步骤预算'})
        nodes = self.nodes()
        fields = lambda n: (n['state'], n['waiting_on'], n['next_action'])
        self.assertEqual(fields(nodes[('猫娘', '步骤预算')]), ('waiting', '确认不再截断', '验证无步骤上限'))
        self.assertEqual(fields(nodes[('猫娘', '跨端同步')]), ('waiting', '实机体验跨端同步', '重启后体验'))
        # Its only record moved away too: nothing waits there any more.
        self.graph.refile({'closeout_id': older, 'path': '猫娘/其他'})
        self.assertEqual(fields(self.nodes()[('猫娘', '跨端同步')]), ('open', '', ''))
        # What the user changed after the record is theirs: moving the record leaves it alone.
        self.closeout(self.a, chat, work_path='桌宠/动作', pending=['看动画'], next_action='调速度')
        node = self.nodes()[('桌宠', '动作')]
        self.graph.update({'id': node['id'], 'revision': node['revision'], 'next_action': '先换素材'})
        record = self.graph.node(node['id'])['node']['contributions'][0]['id']
        self.graph.refile({'closeout_id': record, 'path': '桌宠/素材'})
        self.assertEqual(fields(self.nodes()[('桌宠', '动作')]), ('open', '', '先换素材'))

    def test_merging_follows_the_newer_work_merged_in(self):
        first, second = self.chat(self.a), self.chat(self.b)
        self.closeout(self.a, first, work_path='甲/旧', pending=['旧事'], next_action='旧下一步')
        self.closeout(self.b, second, work_path='乙/新', pending=['新事'], next_action='新下一步')
        nodes = self.nodes()
        new, old = nodes[('乙', '新')], nodes[('甲', '旧')]
        self.graph.merge({'id': new['id'], 'revision': new['revision'], 'into': old['id']})
        merged = self.nodes()[('甲', '旧')]
        self.assertEqual((merged['waiting_on'], merged['next_action'], merged['contributions']), ('新事', '新下一步', 2))
        # Older work merged into a node with newer work: the target keeps showing its own newest record.
        self.closeout(self.a, first, work_path='丙/早', pending=['早事'])
        self.closeout(self.a, first, work_path='丙/晚', pending=['晚事'], next_action='晚下一步')
        nodes = self.nodes()
        early, late = nodes[('丙', '早')], nodes[('丙', '晚')]
        self.graph.merge({'id': early['id'], 'revision': early['revision'], 'into': late['id']})
        self.assertEqual((self.nodes()[('丙', '晚')]['waiting_on'], self.nodes()[('丙', '晚')]['next_action']), ('晚事', '晚下一步'))
        # An accepted target stays done when newer work is merged into it.
        late = self.nodes()[('丙', '晚')]
        self.graph.accept({'id': late['id'], 'revision': late['revision']})
        self.closeout(self.a, first, work_path='丙/补充', pending=['补充的事'])
        extra, late = self.nodes()[('丙', '补充')], self.nodes()[('丙', '晚')]
        self.graph.merge({'id': extra['id'], 'revision': extra['revision'], 'into': late['id']})
        self.assertEqual(self.nodes()[('丙', '晚')]['state'], 'done')

    def test_removed_nodes_are_listed_and_can_come_back(self):
        with self.store.organization.connection(True) as db:
            leaf = self.graph.resolve(db, '甲/子/孙')
            child = self.graph._node(db, leaf['parent_id'])
            other = self.graph.resolve(db, '乙/合并源')
            target = self.graph.resolve(db, '乙/合并目标')
        removed = self.graph.update({'id': child['id'], 'revision': child['revision'], 'archived': True})['node']
        self.graph.merge({'id': other['id'], 'revision': other['revision'], 'into': target['id']})
        listed = self.graph.removed()['nodes']
        # The merged node lives on in its target; only the removed one is offered back, with what hangs below it.
        self.assertEqual([(n['title'], n['path'], n['descendants']) for n in listed], [('子', ['甲', '子'], 1)])
        self.assertNotIn(('甲', '子'), self.nodes())
        # A new node took the name meanwhile: restoring is refused with a clear conflict, not a database error.
        with self.store.organization.connection(True) as db:
            twin = self.graph._create(db, child['parent_id'], '子', 'user')
        with self.assertRaises(OrganizationError) as caught:
            self.graph.update({'id': child['id'], 'revision': removed['revision'], 'archived': False})
        self.assertEqual(caught.exception.code, 'conflict')
        self.graph.update({'id': twin['id'], 'revision': twin['revision'], 'title': '子二'})
        back = self.graph.update({'id': child['id'], 'revision': removed['revision'], 'archived': False})['node']
        self.assertFalse(back['archived'])
        self.assertIn(('甲', '子', '孙'), self.nodes())
        self.assertEqual(self.graph.removed()['nodes'], [])

    def test_delete_with_or_without_the_subtree(self):
        with self.store.organization.connection(True) as db:
            leaf = self.graph.resolve(db, '丙/中/叶')
            middle = self.graph._node(db, leaf['parent_id'])
            top = self.graph._node(db, middle['parent_id'])
            self.graph.resolve(db, '丙/叶')  # a name the lifted child would clash with
        # Default: the node and everything below it go together; nothing floats up to the top level.
        gone = self.graph.remove({'id': middle['id'], 'revision': middle['revision']})
        self.assertEqual((gone['moved_children'], gone['removed_below']), ([], 1))
        paths = self.nodes()
        self.assertNotIn(('丙', '中'), paths)
        self.assertFalse(any(path[-1] == '叶' and len(path) == 1 for path in paths), 'no loose fragments: ' + repr(paths))
        back = self.graph.restore({'id': middle['id'], 'revision': gone['node']['revision']})['node']
        self.assertIn(('丙', '中', '叶'), self.nodes())
        # Only this one: its children move up a level; a name clash there is refused before anything changes.
        with self.assertRaises(OrganizationError) as caught:
            self.graph.remove({'id': middle['id'], 'revision': back['revision'], 'keep_children': True})
        self.assertEqual(caught.exception.code, 'conflict')
        self.assertIn(('丙', '中', '叶'), self.nodes())
        clash = self.nodes()[('丙', '叶')]
        self.graph.update({'id': clash['id'], 'revision': clash['revision'], 'title': '叶二'})
        lifted = self.graph.remove({'id': middle['id'], 'revision': back['revision'], 'keep_children': True})
        self.assertEqual(lifted['moved_children'], [leaf['id']])
        self.assertIn(('丙', '叶'), self.nodes())
        self.assertNotIn(('丙', '中'), self.nodes())
        # Undo: the node comes back and the lifted children return under it.
        undone = self.graph.restore({'id': middle['id'], 'revision': lifted['node']['revision'], 'children': lifted['moved_children']})
        self.assertEqual(undone['moved_back'], [leaf['id']])
        self.assertIn(('丙', '中', '叶'), self.nodes())
        self.assertNotIn(('丙', '叶'), self.nodes())
        self.assertEqual(top['title'], '丙')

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
            {'id': 'X-1', 'title': '文档读取', 'workstream': '本机工具'}, {'id': 'X-2', 'title': '工作地图', 'workstream': '界面'}]}, ensure_ascii=False), encoding='utf-8')
        self.assertEqual(self.graph.import_status_file({'project_id': self.a['id']})['created'], 4)
        self.assertEqual(self.graph.import_status_file({'project_id': self.a['id']})['created'], 0, 'idempotent')
        self.assertIn(('本机工具', '文档读取'), self.nodes())


if __name__ == '__main__':
    unittest.main()
