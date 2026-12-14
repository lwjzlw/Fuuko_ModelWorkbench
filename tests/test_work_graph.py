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

    def test_create_note_is_atomic_and_reuse_never_overwrites(self):
        added = self.graph.create({'path': '工程 / 分析', 'note': '保留这条说明'})
        self.assertTrue(added['created'])
        self.assertEqual(added['node']['note'], '保留这条说明')
        for lookup in ({'path': '工程／分析。'}, {'parent_id': added['node']['parent_id'], 'title': '分析'}):
            found = self.graph.create({**lookup, 'note': '过期界面填写的新备注'})
            self.assertFalse(found['created'])
            self.assertEqual(found['node'], added['node'])
        with self.assertRaises(OrganizationError):
            self.graph.create({'path': '错误/不应写入', 'note': []})
        self.assertNotIn(('错误',), self.nodes())

    def test_conflicting_revisions_and_invalid_completed_edit_leave_state_intact(self):
        source = self.graph.create({'title': '来源'})['node']
        target = self.graph.create({'title': '目标'})['node']
        done = self.graph.accept({'id': target['id'], 'revision': target['revision']})['node']
        for revision in (None, True, '1', 0):
            with self.assertRaises(OrganizationError) as caught:
                self.graph.update({'id': source['id'], 'revision': revision, 'note': '过时改动'})
            self.assertEqual(caught.exception.status, 409)
        with self.assertRaises(OrganizationError) as caught:
            self.graph.merge({'id': source['id'], 'revision': source['revision'], 'into': done['id'],
                              'into_revision': target['revision']})
        self.assertEqual(caught.exception.status, 409)
        with self.assertRaises(OrganizationError):
            self.graph.update({'id': done['id'], 'revision': done['revision'], 'result': '   '})
        self.assertEqual(self.nodes()[('目标',)]['result'], done['result'])
        self.assertEqual(self.nodes()[('来源',)]['revision'], source['revision'])

    def test_merge_preserves_both_plans_notes_and_moved_child_revision(self):
        a = self.graph.create({'title': '第一项', 'note': '首次核验'})['node']
        b = self.graph.create({'title': '第二项', 'note': '复查结果'})['node']
        child = self.graph.create({'title': '子项', 'parent_id': b['id']})['node']
        self.graph.pin({'id': child['id'], 'dx': 30, 'dy': 40})
        first = [{'title': '同名步骤', 'status': 'done'}]
        second = [{'title': '同名步骤', 'status': 'blocked'}, {'title': '检查', 'status': 'active'}]
        a = self.graph.plan({'id': a['id'], 'revision': a['revision'], 'steps': first})['node']
        b = self.graph.plan({'id': b['id'], 'revision': b['revision'], 'steps': second})['node']
        self.graph.merge({'id': b['id'], 'revision': b['revision'], 'into': a['id'], 'into_revision': a['revision']})
        nodes = self.nodes()
        merged = nodes[('第一项',)]
        self.assertEqual(merged['steps'], first + second)
        self.assertEqual(merged['progress'], {'done': 1, 'total': 3})
        self.assertIn('首次核验', merged['note'])
        self.assertIn('复查结果', merged['note'])
        moved = nodes[('第一项', '子项')]
        self.assertIsNone(moved['pin'])
        self.assertGreater(moved['revision'], child['revision'])
        with self.assertRaises(OrganizationError):
            self.graph.move({'id': child['id'], 'revision': child['revision'], 'parent_id': None})

    def test_merge_into_ancestor_retains_same_named_child_and_recoverable_deletions(self):
        parent = self.graph.create({'title': '父'})['node']
        source = self.graph.create({'path': '父/同名'})['node']
        child = self.graph.create({'path': '父/同名/同名'})['node']
        hidden = self.graph.create({'path': '父/同名/已删'})['node']
        self.graph.remove({'id': hidden['id'], 'revision': hidden['revision']})
        chat = self.chat(self.a)
        self.closeout(self.a, chat, work_node=child['id'], pending=['核验'])
        self.graph.merge({'id': source['id'], 'revision': source['revision'], 'into': parent['id']})
        self.assertEqual(self.nodes()[('父', '同名')]['id'], child['id'])
        self.assertEqual(self.graph.for_chat(chat['id'])['node']['path'], ['父', '同名'])
        removed, = self.graph.removed()['nodes']
        self.assertEqual(removed['path'], ['父', '已删'])
        self.graph.restore({'id': removed['id'], 'revision': removed['revision']})
        self.assertIn(('父', '已删'), self.nodes())

    def test_deleted_ancestor_cannot_receive_chat_or_structure_changes(self):
        root = self.graph.create({'title': '根'})['node']
        leaf = self.graph.create({'path': '根/中/底'})['node']
        live = self.graph.create({'title': '独立'})['node']
        chat = self.chat(self.a)
        self.graph.link_chat({'chat_id': chat['id'], 'node_id': leaf['id']})
        removed = self.graph.remove({'id': root['id'], 'revision': root['revision']})['node']
        self.assertIsNone(self.graph.for_chat(chat['id'])['node'])
        self.assertIsNone(self.graph.chat_summary(chat['id']))
        for action, body in (
            (self.graph.move, {'id': live['id'], 'revision': live['revision'], 'parent_id': leaf['id']}),
            (self.graph.merge, {'id': live['id'], 'revision': live['revision'], 'into': leaf['id']}),
            (self.graph.create, {'parent_id': leaf['id'], 'title': '不可见'}),
            (self.graph.link_chat, {'chat_id': chat['id'], 'node_id': leaf['id']}),
            (self.graph.plan, {'id': leaf['id'], 'revision': leaf['revision'], 'steps': []}),
        ):
            with self.subTest(action=action.__name__), self.assertRaises(OrganizationError):
                action(body)
        self.graph.restore({'id': root['id'], 'revision': removed['revision']})
        self.assertEqual(self.graph.for_chat(chat['id'])['node']['id'], leaf['id'])
        self.assertIn(('独立',), self.nodes())

    def test_restore_only_returns_real_lifts_even_with_same_name_and_repeated_moves(self):
        parent = self.graph.create({'title': '数据'})['node']
        same = self.graph.create({'path': '数据/数据'})['node']
        moved = self.graph.create({'path': '数据/另项'})['node']
        other = self.graph.create({'title': '其他'})['node']
        gone = self.graph.remove({'id': parent['id'], 'revision': parent['revision'], 'keep_children': True})
        restore = {'id': parent['id'], 'revision': gone['node']['revision']}
        with self.assertRaises(OrganizationError):
            self.graph.restore({**restore, 'children': [parent['id']]})
        for destination in (other['id'], None):
            current = self.graph.node(moved['id'])['node']
            self.graph.move({'id': current['id'], 'revision': current['revision'], 'parent_id': destination})
        restored = self.graph.restore({**restore, 'children': [other['id'], *gone['moved_children']]})
        self.assertEqual(restored['moved_back'], [same['id']])
        self.assertEqual(set(self.nodes()), {('数据',), ('数据', '数据'), ('另项',), ('其他',)})

    def test_removed_list_waits_for_all_ancestors(self):
        root = self.graph.create({'title': '根'})['node']
        leaf = self.graph.create({'path': '根/分支/末端'})['node']
        self.graph.remove({'id': leaf['id'], 'revision': leaf['revision']})
        gone = self.graph.remove({'id': root['id'], 'revision': root['revision']})['node']
        self.assertEqual([n['id'] for n in self.graph.removed()['nodes']], [root['id']])
        self.graph.restore({'id': root['id'], 'revision': gone['revision']})
        self.assertEqual([n['id'] for n in self.graph.removed()['nodes']], [leaf['id']])

    def test_refile_and_merge_retire_only_overridden_suggestions(self):
        chat = self.chat(self.a)
        self.closeout(self.a, chat, work_path='原位置', next_action='旧建议')
        self.closeout(self.a, chat, work_path='补充')
        nodes = self.nodes()
        target, source = nodes[('原位置',)], nodes[('补充',)]
        result = self.graph.refile({'closeout_id': source['latest']['id'], 'node_id': target['id']})['node']
        self.assertEqual(result['next_action'], '')
        self.closeout(self.a, chat, work_path='原位置', next_action='再次建议')
        self.closeout(self.a, chat, work_path='补充')
        source = self.nodes()[('补充',)]
        result = self.graph.merge({'id': source['id'], 'revision': source['revision'], 'into': target['id']})['node']
        self.assertEqual(result['next_action'], '')

    def test_same_target_refile_preserves_acceptance_and_revision(self):
        chat = self.chat(self.a)
        self.closeout(self.a, chat, work_path='已审', pending=['等确认'])
        current = self.nodes()[('已审',)]
        accepted = self.graph.accept({'id': current['id'], 'revision': current['revision']})['node']
        twice = self.graph.refile({'node_id': current['id'], 'closeout_id': current['latest']['id']})['node']
        self.assertEqual(twice, accepted)

    def test_paths_grow_the_tree_and_reuse_existing_nodes(self):
        with self.store.organization.connection(True) as db:
            leaf = self.graph.resolve(db, '工作台 / 界面 / 工作地图')
            again = self.graph.resolve(db, '工作台／界面 > 工作地图 ')
            self.assertEqual(leaf['id'], again['id'])
            self.assertEqual(self.graph.path_of(db, leaf['id']), ['工作台', '界面', '工作地图'])
        self.assertEqual(work_graph.split_path('/'.join(['层'] * 10)), ['层'] * 10)
        with self.assertRaises(OrganizationError):
            work_graph.split_path('工作/\x00')
        self.assertEqual(work_graph.split_path('层' * 700), ['层' * 700])
        self.assertEqual(len(self.graph.graph()['nodes']), 3)

    def test_long_content_survives_merge_reassignment_acceptance_and_turn_preview(self):
        prefix = '长标题' * 220
        original = self.graph.create({'title': prefix + '甲', 'note': '甲' * 2200})['node']
        target = self.graph.create({'path': prefix + '乙', 'note': '乙' * 2400})['node']
        merged = self.graph.merge({'id': original['id'], 'revision': original['revision'], 'into': target['id']})['node']
        self.assertEqual(merged['note'], '乙' * 2400 + '\n\n' + '甲' * 2200)
        current = self.chat(self.a)
        wait = '核对' * 1350
        next_step = '下一项' * 1500
        report = self.closeout(self.a, current, work_node=target['id'], pending=[wait], next_action=next_step)
        node = self.graph.node(target['id'])['node']
        self.assertEqual((node['waiting_on'], node['next_action']), (wait, next_step))
        other = self.graph.create({'title': '另一项'})['node']
        self.graph.refile({'closeout_id': report['id'], 'node_id': other['id']})
        node = self.graph.node(target['id'])['node']
        self.assertEqual((node['waiting_on'], node['next_action']), ('', ''))
        result = '结果' * 11000
        accepted = self.graph.accept({'id': target['id'], 'revision': node['revision'], 'result': result})
        self.assertEqual(accepted['node']['result'], '[用户验收] ' + result)
        plan = [{'title': str(i)+'已完成'*80, 'status': 'done'} for i in range(90)]
        plan.append({'title': '最后一项', 'status': 'active'})
        native = self.native(self.b, self.chat(self.b))
        plugin_session.organize(native, {'work_path': '核对进度', 'plan': plan})
        self.assertIn('最后一项', self.graph.turn_context(native))
        self.assertEqual(self.nodes()[('核对进度',)]['steps'], plan)

    def test_delete_checks_full_subtree_even_if_project_filter_hides_children(self):
        self.closeout(self.a, self.chat(self.a), work_path='同一工作')
        old = self.nodes()[('同一工作',)]
        self.closeout(self.b, self.chat(self.b), work_path='同一工作/隐藏的下级')
        self.assertEqual(len(self.graph.graph(self.a['id'])['nodes']), 1)
        info = self.graph.node(old['id'])['node']
        self.assertEqual(info['descendants'], 1)
        with self.assertRaises(OrganizationError):
            self.graph.remove({'id': info['id'], 'revision': info['revision'], 'expected_below': 0})
        self.assertIn(('同一工作', '隐藏的下级'), self.nodes())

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
