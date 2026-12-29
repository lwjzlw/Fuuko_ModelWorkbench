"""Node history through the read-only HTTP dispatcher and an isolated Store."""
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401
import session_closeout
import test_work_graph as fixtures
import work_graph
from organization_store import OrganizationError


class WorkHistoryTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.WorkGraphTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.a, self.b = self.f.a, self.f.b
        self.store, self.graph = self.f.store, self.f.graph
        self.node = self.graph.create({'path': '交付/历史'})['node']
        self.app = SimpleNamespace(store=self.store)

    def page(self, kind, **query):
        path = '/api/work-node/history'
        self.assertIn(path, work_graph.GET_ROUTES)
        return work_graph.http_get(self.app, path, urlencode({'id': self.node['id'], 'kind': kind, **query}))

    def preview(self, project_id=None):
        return next(n for n in self.graph.graph(project_id)['nodes'] if n['id'] == self.node['id'])

    def collect(self, kind, expected, **query):
        items = []
        while True:
            page = self.page(kind, **query)
            self.assertEqual((page['kind'], page['total']), (kind, expected))
            items.extend(page['items'])
            self.assertLessEqual(len(items), expected)
            if page['next_before'] is None:
                break
            self.assertEqual(len(page['items']), 20)
            self.assertEqual(page['next_before'], items[-1]['id'])
            query['before'] = page['next_before']
        self.assertEqual(len(items), expected)
        self.assertEqual(len({item['id'] for item in items}), expected)
        return items

    def test_all_history_beyond_previews_project_counts_and_global_latest(self):
        chats, records = [], []
        for i in range(22):
            chat = self.f.chat(self.a, '历史 %d' % i)
            chats.append(chat['id'])
            for j in range(2):
                record = self.f.closeout(self.a, chat, work_node=self.node['id'], summary='%d-%d' % (i, j))
                records.append(record['id'])
        other = self.f.chat(self.b, '另一个项目')
        latest = self.f.closeout(self.b, other, work_node=self.node['id'], pending=['等待核验'])
        # Ordering must be deterministic even if several links/records have identical timestamps.
        with self.store.organization.connection(True) as db:
            db.execute("UPDATE work_links SET created_at='2025-01-01' WHERE project_id=?", (self.a['id'],))
            db.execute("UPDATE task_closeouts SET created_at='2025-01-01' WHERE project_id=?", (self.a['id'],))
        filtered = self.preview(self.a['id'])
        self.assertEqual((len(filtered['chats']), filtered['chat_count'], filtered['contributions']), (8, 22, 44))
        self.assertEqual(filtered['latest']['id'], latest['id'])
        self.assertEqual(filtered['attention'], 'you')
        self.assertEqual(self.preview()['chat_count'], 23)
        self.assertEqual(self.preview()['contributions'], 45)
        self.assertEqual(len(self.graph.node(self.node['id'])['node']['contributions']), 30)
        for kind, ids in [('chats', chats), ('contributions', records)]:
            items = self.collect(kind, len(ids), project_id=self.a['id'])
            self.assertEqual([item['id'] for item in items], sorted(ids, reverse=True))
            self.assertTrue(all(item['project_id'] == self.a['id'] for item in items))
            self.collect(kind, 1, project_id=self.b['id'])
        self.assertEqual([c['id'] for c in filtered['chats']], sorted(chats)[-8:])
        first = self.page('contributions')
        self.f.closeout(self.b, other, work_node=self.node['id'], summary='较新的收尾')
        second = self.page('contributions', before=first['next_before'])
        self.assertEqual(second['total'], 46)
        self.assertFalse({i['id'] for i in first['items']} & {i['id'] for i in second['items']})

    def test_checks_provenance_and_moved_chat_do_not_rewrite_history(self):
        chat = self.f.chat(self.a, '核验对话')
        native = self.f.native(self.a, chat)
        message_id = native.assistant_message_id
        self.store.save_tools(message_id, [{'name': 'run_command', 'arguments': {}, 'call_id': 'check-1',
                                           'status': 'completed', 'result': {'exit_code': 0}}])
        ack = session_closeout.call(native, {
            'category': 'code', 'work_node': self.node['id'], 'summary': '已提交检查',
            'changes': ['改动甲', '改动乙'], 'backups': ['copies/out.txt'], 'activation': '待刷新',
            'pending': ['真机测试'], 'next_action': '继续核验',
            'checks': [{'status': 'passed', 'summary': '运行通过', 'message_id': message_id, 'call_id': 'check-1'},
                       {'status': 'not_run', 'summary': '尚未执行'}]})
        target = self.store.auxiliary_project(self.a['id'], '临时')
        self.store.move_chat(chat['id'], target['id'])
        old = self.preview(self.a['id'])
        self.assertEqual((old['chat_count'], old['contributions']), (0, 1))
        current = self.preview(target['id'])
        self.assertEqual((current['chat_count'], current['contributions']), (1, 0))
        item, = self.collect('contributions', 1, project_id=self.a['id'])
        self.assertEqual(item['id'], ack['id'])
        self.assertEqual((item['chat_project_id'], item['project_name']), (target['id'], self.a['name']))
        self.assertEqual((item['chat_title'], item['message_id'], item['run_id']), ('核验对话', message_id, 'run'))
        self.assertEqual((item['changes'], item['change_list'], item['backups']), (2, ['改动甲', '改动乙'], ['copies/out.txt']))
        self.assertEqual((item['activation'], item['next_action'], item['pending']), ('待刷新', '继续核验', ['真机测试']))
        self.assertEqual([c['verification'] for c in item['checks']], ['receipt_linked', 'declared_unverified'])
        self.assertEqual(item['checks'][0]['call_id'], 'check-1')
        self.assertNotIn('result', item['checks'][0])
        entry, = self.collect('chats', 1, project_id=target['id'])
        self.assertEqual((entry['project_id'], entry['provider'], entry['model']), (target['id'], 'fixture', 'model'))
        self.assertFalse(entry['archived'])
        self.collect('chats', 0, project_id=self.a['id'])
        self.collect('contributions', 0, project_id=target['id'])

    def test_reset_positions_scoped_to_requested_active_nodes(self):
        def reset(body):
            return work_graph.http_post(self.app, '/api/work-graph/unpin', body)['cleared']

        a = self.node
        b = self.graph.create({'title': '其他项目'})['node']
        hidden = self.graph.create({'path': '归档/分支/保留位置'})['node']
        for project, node in ((self.a, a), (self.b, b)):
            self.graph.link_chat({'chat_id': self.f.chat(project)['id'], 'node_id': node['id']})
        for node in (a, b, hidden):
            self.graph.pin({'id': node['id'], 'dx': 5, 'dy': -6})
        parent = self.graph.create({'title': '归档'})['node']
        removed = self.graph.remove({'id': parent['id'], 'revision': parent['revision']})['node']
        for bad in (None, a['id'], [a['id'], 'bad-id']):
            with self.assertRaises(OrganizationError):
                reset({'ids': bad})
        self.assertEqual(reset({'ids': []}), 0)
        selected = [n['id'] for n in self.graph.graph(self.a['id'])['nodes']]
        self.assertEqual(reset({'ids': selected + [a['id'], hidden['id']]}), 1)
        self.assertEqual(reset({'ids': [hidden['id']]}), 0)
        self.assertIsNone(self.preview()['pin'])
        self.assertEqual(self.f.nodes()[('其他项目',)]['pin'], {'dx': 5, 'dy': -6})
        self.assertEqual(reset({}), 1)
        self.graph.restore({'id': removed['id'], 'revision': removed['revision']})
        self.assertEqual(self.f.nodes()[('归档', '分支', '保留位置')]['pin'], {'dx': 5, 'dy': -6})

    def test_empty_and_explicit_only_history_read_without_mutating_or_creating_closeouts(self):
        chat = self.f.chat(self.a)
        self.graph.link_chat({'chat_id': chat['id'], 'node_id': self.node['id']})
        self.store.update_chat(chat['id'], archived=True)
        before = self.preview()
        with self.store.organization.connection() as db:
            had_closeouts = work_graph._closeouts_exist(db)
        self.assertTrue(self.collect('chats', 1)[0]['archived'])
        self.collect('contributions', 0)
        self.assertEqual(before, self.preview())
        with self.store.organization.connection() as db:
            self.assertEqual(work_graph._closeouts_exist(db), had_closeouts)

    def test_work_sources_share_a_node_without_leaking_links_or_counting_grouping_paths(self):
        aux = self.store.auxiliary_project(self.a['id'], '复核')
        main, helper = self.f.chat(self.a), self.f.chat(aux)
        worker = self.store.create_chat(self.a['id'], 'fixture', 'model', subagent=True)
        self.f.closeout(self.a, main, work_node=self.node['id'])
        latest = self.f.closeout(aux, helper, work_node=self.node['id'], pending=['旧版本留待复查'],
                                 checks=[{'status': 'failed', 'summary': '缺测试材料'}])
        self.graph.link_chat({'chat_id': worker['id'], 'node_id': self.node['id']})
        self.f.closeout(self.a, self.f.chat(self.a), work_path='交付', pending=['主管查看'])
        self.f.closeout(self.b, self.f.chat(self.b), pending=['主工作'])
        self.f.closeout(aux, self.f.chat(aux), pending=['辅助工作'])
        manual = self.graph.create({'path': '手工目录/只在地图创建'})['node']
        with self.store.organization.connection(True) as db:
            db.execute("UPDATE task_closeouts SET created_at='2024-01-01' WHERE project_id=?", (self.a['id'],))
        original = self.graph.graph()
        def select(source):
            return work_graph.http_get(self.app, '/api/work-graph', 'source=' + source)
        primary, secondary, loose = (select(k) for k in ('main', 'auxiliary', 'unlinked'))
        for view, expected in ((primary, [main['id']]), (secondary, [helper['id'], worker['id']])):
            shared = next(n for n in view['nodes'] if n['id'] == self.node['id'])
            self.assertCountEqual([c['id'] for c in shared['chats']], expected)
            self.assertEqual(shared['contributions'], 1)
            self.assertEqual((shared['latest']['id'], shared['attention']), (latest['id'], 'failed'))
            self.assertEqual(shared.get('latest_outside_filter', False), view is primary)
            shared_row = next(row for row in view['inbox'] if row['id'] == shared['id'])
            self.assertIn(shared_row['chat_id'], expected)
            self.assertEqual(shared_row['latest_outside_filter'], view is primary)
        self.assertEqual([r['pending'] for r in primary['unfiled']], [['主工作']])
        self.assertEqual([r['pending'] for r in secondary['unfiled']], [['辅助工作']])
        cursor = secondary['unfiled'][0]['id']
        self.assertEqual(self.graph.unfiled_page(None, cursor, source='auxiliary')['unfiled'], [])
        with self.assertRaises(OrganizationError) as error:
            self.graph.unfiled_page(None, cursor, source='main')
        self.assertEqual(error.exception.status, 409)
        self.assertTrue(next(n for n in secondary['nodes'] if n['title'] == '交付')['path_only'])
        self.assertNotIn('交付', [r['title'] for r in secondary['inbox']])
        self.assertEqual([n['id'] for n in loose['nodes'] if not n.get('path_only')], [manual['id']])
        self.assertEqual(loose['unfiled_total'], 0)
        self.assertCountEqual([row['id'] for row in self.collect('chats', 2, source='auxiliary')],
                              [worker['id'], helper['id']])
        self.assertEqual(self.collect('contributions', 1, source='main')[0]['chat_id'], main['id'])
        with self.assertRaises(OrganizationError):
            self.page('contributions', source='main', before=latest['id'])
        for query in ('source=unknown', 'source=main&project_id=' + self.a['id']):
            with self.assertRaises(OrganizationError):
                work_graph.http_get(self.app, '/api/work-graph', query)
        self.assertEqual(original, self.graph.graph())

    def test_invalid_or_out_of_scope_cursor_is_never_used_to_fetch_foreign_data(self):
        chat = self.f.chat(self.a)
        record = self.f.closeout(self.a, chat, work_node=self.node['id'])
        for kind, opts in [('other', {}), ('chats', {'id': 'invalid'}), ('chats', {'before': ''}),
                           ('chats', {'project_id': 'invalid'}), ('contributions', {'offset': '42'})]:
            with self.subTest(kind=kind, opts=opts), self.assertRaises(OrganizationError):
                self.page(kind, **opts)
        for kind, identity in [('chats', chat['id']), ('contributions', record['id'])]:
            with self.assertRaises(OrganizationError) as caught:
                self.page(kind, before=identity, project_id=self.b['id'])
            self.assertEqual(caught.exception.status, 409)
        self.graph.refile({'closeout_id': record['id'], 'path': '别处'})
        with self.assertRaises(OrganizationError):
            self.page('contributions', before=record['id'])
        parent = self.graph.node(self.node['parent_id'])['node']
        self.graph.remove({'id': parent['id'], 'revision': parent['revision']})
        with self.assertRaises(OrganizationError) as caught:
            self.page('chats')
        self.assertEqual(caught.exception.status, 404)


if __name__ == '__main__':
    unittest.main()
