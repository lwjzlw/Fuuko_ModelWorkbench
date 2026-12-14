"""Bound plan changes, continuations and large-project map regressions. Synthetic data only."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401
import cli_session
import plugin_session
import session_closeout
import worker
from native_tools import NativeTools
from organization_store import OrganizationError
import test_work_graph as fixtures


class WorkFlowTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.WorkGraphTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.store, self.graph = self.f.store, self.f.graph
        self.a, self.b = self.f.a, self.f.b
        self.chat = self.f.chat(self.a)
        self.native = self.f.native(self.a, self.chat)
        self.enterContext(patch('local_settings.tool_services_dir', return_value=self.store.data_dir / 'services'))

    def organize(self, **args):
        return plugin_session.organize(self.native, args)

    def plan(self):
        return self.organize(work_path='软件/图形', plan=[{'title':'取样', 'status':'done'}, {'title':'对比'}])['work_node']

    def test_stale_plan_and_invalid_plan_rollback_title_and_formal_changes(self):
        node = self.plan()
        query = self.organize()
        self.assertEqual(query['work_node']['progress'], {'done':1, 'total':2})
        self.assertEqual(query['work_node']['steps'][1]['title'], '对比')
        self.graph.plan({'id':node['id'], 'revision':node['revision'], 'steps':[{'title':'人工新增'}]})
        for extra in ({}, {'work_revision':node['revision']}, {'work_revision':None}, {'work_path':'软件/图形'}):
            with self.assertRaises(ValueError):
                self.organize(title='过期', title_revision=query['title_revision'], plan=[{'title':'覆盖'}], **extra)
        fresh = self.organize()
        self.assertEqual(fresh['title'], query['title'])
        self.assertEqual(fresh['work_node']['steps'][0]['title'], '人工新增')
        with self.assertRaises(ValueError):
            self.organize(title='失败', title_revision=query['title_revision'], formal_action='create',
                          fields={'title':'无效'}, work_path='新工作', plan=[{'title':'x', 'status':'broken'}])
        self.assertIsNone(self.organize()['formal_item'])
        self.assertEqual(self.organize()['title_revision'], query['title_revision'])
        self.assertNotIn('新工作', self.graph.known_paths())
        self.organize(plan=[{'title':'人工新增', 'status':'done'}], work_revision=fresh['work_node']['revision'])

    def test_continuation_receives_same_small_reference_in_preview_worker_and_cli(self):
        node = self.plan()
        follow = self.store.continue_chat(self.chat['id'])
        self.store.add_message(follow['id'], 'user', '继续')
        native = self.f.native(self.a, follow)
        req = dict(project_id=self.a['id'], chat_id=follow['id'], provider='fixture', model='model', mode='full',
                   data_dir=str(self.store.data_dir), workspace=self.a['path'], run_id='synthetic', max_steps=10,
                   assistant_message_id=native.assistant_message_id, messages=[{'role':'user','content':'继续'}])
        preview = worker.prompt_tools_preview(req, self.store)
        note = worker.first_request_note(req, preview)
        self.assertIn('软件/图形', note)
        self.assertIn('对比', note)
        self.assertNotIn('取样', note)
        with self.subTest('native'):
            tools = NativeTools(req)
            self.addCleanup(tools.close)
            self.assertEqual(note, worker.first_request_note(req, tools))
            self.assertEqual(tools._work_snapshot['id'], node['id'])
        for args in ({'mode':'read'}, {'mode':'chat'}, {'delegation_depth':1}):
            changed = dict(req, **args)
            self.assertNotIn('软件/图形', worker.first_request_note(changed, worker.prompt_tools_preview(changed, self.store)))
        notes = []
        with cli_session.session(req, lambda *a, **k: None, work_notes=notes):
            wire = worker.cli_workspace_request(req, work_notes=notes)
            self.assertIn('软件/图形', str(wire['messages']))
            self.assertNotIn('软件/图形', str(req['messages']))
            cmd = dict(req, cli_command='status')
            self.assertIs(worker.cli_workspace_request(cmd, work_notes=notes), cmd)

    def test_no_implicit_plan_limit_and_long_plan_paging(self):
        long_plan = [{'title': f'{i:03} ' + 'a'*150} for i in range(93)]
        node = self.organize(work_path='任务/长计划', plan=long_plan)['work_node']
        titles = []
        while True:
            titles.extend(s['title'] for s in node['steps'])
            if 'next_plan_offset' not in node:
                break
            self.assertEqual(node['next_plan_offset'], len(titles))
            node = self.organize(plan_offset=len(titles))['work_node']
        self.assertEqual(titles, [s['title'] for s in long_plan])
        self.assertEqual(node['progress']['total'], len(long_plan))
        with self.assertRaises(ValueError):
            self.organize(plan_offset=-1)

    def test_no_ghost_after_move_and_deleted_target_rolls_back_closeout(self):
        node = self.plan()
        moved = self.graph.update({'id':node['id'], 'revision':node['revision'], 'title':'图形新版'})['node']
        with self.assertRaises(OrganizationError):
            self.organize(work_path='软件/图形', plan=[{'title':'继续'}])
        with self.assertRaises(OrganizationError):
            session_closeout.call(self.native, {'category':'code','summary':'改名前的回执','work_path':'软件/图形'})
        self.assertNotIn('软件/图形', self.graph.known_paths())
        self.graph.remove({'id':node['id'], 'revision':moved['revision']})
        for extra in ({'work_node':node['id']}, {'work_node':node['id'], 'work_path':'a'}):
            with self.assertRaises(ValueError):
                session_closeout.call(self.native, {'category':'analysis','summary':'不应保存',**extra})
        self.assertEqual(session_closeout.call(self.native, {'action':'list'})['total_available'], 0)
        self.assertIsNone(self.organize()['work_node'])

    def test_late_path_repairs_only_a_single_current_response(self):
        other = self.f.closeout(self.a, self.chat, summary='先前的工作')
        now = session_closeout.call(self.native, {'category':'analysis', 'summary':'本轮工作', 'pending':['等确认']})
        result = self.organize(work_path='新任务/核对')
        self.assertEqual(result['filed_closeout_id'], now['id'])
        self.assertEqual(result['work_node']['waiting_on'], '等确认')
        self.assertEqual([r['id'] for r in self.graph.graph()['unfiled']], [other['id']])
        self.assertNotIn('filed_closeout_id', self.organize(work_path='新任务/核对'))
        separate = self.f.native(self.a, self.f.chat(self.a))
        for label in ('甲', '乙'):
            session_closeout.call(separate, {'category':'analysis', 'summary':label})
        self.assertNotIn('filed_closeout_id', plugin_session.organize(separate, {'work_path':'任务乙'}))
        self.assertEqual(self.graph.graph()['unfiled_total'], 3)

    def test_unique_sibling_reused_but_never_guess_between_topics(self):
        node = self.plan()
        org = self.store.organization
        item = org.create({'project_id':self.a['id'], 'title':'同一工作'})
        follow = self.f.chat(self.a)
        other = self.f.chat(self.a)
        for chat in (self.chat, follow, other):
            org.chat({'id':item['id'], 'revision':org.detail(item['id'])['item']['revision'], 'chat_id':chat['id']})
        self.assertEqual(self.graph.chat_summary(follow['id'])['id'], node['id'])
        self.f.closeout(self.a, other, work_path='另一项')
        self.assertIsNone(self.graph.chat_summary(follow['id']))
        self.assertTrue(self.f.closeout(self.a, follow)['work_node']['unfiled'])

    def test_one_auto_next_step_expires_manual_edit_survives(self):
        self.organize(formal_action='create', fields={'title':'正式工作'})
        node = self.plan()
        self.f.closeout(self.a,self.chat,next_action='旧动作')
        self.f.closeout(self.a,self.chat,summary='完成')
        self.assertEqual(self.organize()['work_node']['next_action'], '')
        self.assertEqual(self.organize()['formal_item']['next_action'], '')
        live = self.graph.node(node['id'])['node']
        self.graph.update({'id':node['id'],'revision':live['revision'],'next_action':'用户写入'})
        self.f.closeout(self.a,self.chat)
        self.assertEqual(self.organize()['work_node']['next_action'],'用户写入')

    def test_new_work_reopens_accepted_node_without_losing_result(self):
        node = self.plan()
        self.graph.accept({'id':node['id'],'revision':node['revision'],'result':'上次验收'})
        self.organize()
        self.organize(plan=[{'title':'新步骤','status':'active'}])
        row = self.graph.node(node['id'])['node']
        self.assertEqual(row['state'], 'active')
        self.assertIn('上次验收', row['result'])

    def test_deep_branch_and_older_removed_nodes_remain_reachable(self):
        path = '/'.join(f'组{i}' for i in range(72))
        node = self.organize(work_path=path)['work_node']
        self.assertEqual('/'.join(node['path']), path)
        self.assertEqual(len(self.graph.graph()['nodes']), 72)
        self.assertIn(path, self.graph.known_paths(project_id=self.a['id']))
        with self.store.organization.connection(True) as db:
            for i in range(45):
                self.graph.resolve(db, f'旧节点{i}')
            db.execute("UPDATE work_nodes SET archived=1 WHERE title LIKE '旧节点%'")
        self.assertEqual(len(self.graph.removed()['nodes']), 45)

    def test_project_filter_precedes_preview_and_candidate_paths(self):
        node = self.plan()
        other = self.f.chat(self.b)
        self.assertNotIn('软件/图形', plugin_session.organize(self.f.native(self.b, other), {})['work_paths'])
        for i in range(10):
            self.graph.link_chat({'chat_id':self.f.chat(self.b, f'其他 {i}')['id'],'node_id':node['id']})
        project = self.graph.graph(self.a['id'])
        self.assertEqual({n['title'] for n in project['nodes']}, {'软件','图形'})
        self.assertEqual([c['id'] for n in project['nodes'] for c in n['chats']], [self.chat['id']])
        self.assertIn('软件/图形', self.graph.known_paths(project_id=self.b['id']))
        self.f.closeout(self.b, other, pending=['待确认'])
        self.assertEqual(self.graph.graph(self.a['id'])['unfiled_total'], 0)
        self.assertEqual(self.graph.graph(self.b['id'])['unfiled_total'], 1)


if __name__ == '__main__':
    unittest.main()
