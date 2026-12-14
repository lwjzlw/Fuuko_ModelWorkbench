"""Offline checks for run-local todos and an explicitly opened work-tree plan."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401
from native_tools import NativeTools, ToolError
from store import Store


class WorkTodoTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix='mw-work-todos-')
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        workspace = self.root / 'workspace'
        workspace.mkdir()
        self.enterContext(patch('local_settings.tool_services_dir', return_value=self.root / 'services'))
        store = Store(self.root / 'data')
        project = store.add_project('synthetic', workspace)
        chat = store.create_chat(project['id'], 'fixture', 'fixture-model')
        store.add_message(chat['id'], 'user', 'Synthetic update', accept_lifecycle=True)
        message = store.add_message(chat['id'], 'assistant', '', 'fixture', 'fixture-model', 'pending')
        self.request = dict(mode='full', provider='fixture', model='fixture-model', run_id='synthetic',
                            chat_id=chat['id'], project_id=project['id'], assistant_message_id=message['id'],
                            workspace=str(workspace), data_dir=str(store.data_dir),
                            messages=[{'role': 'user', 'content': 'Synthetic update'}])
        self.tools = self.make_tools()
        self.graph = self.tools.store.work_graph
        self.snapshot = {'id': 'a' * 32, 'revision': 2, 'path': ['Synthetic', 'Feature']}

    def make_tools(self, **changes):
        tools = NativeTools({**self.request, **changes})
        self.addCleanup(tools.close)
        return tools

    def write(self, *pairs, tools=None):
        return (tools or self.tools).call('todo_write', {
            'todos': [{'content': title, 'status': status} for title, status in pairs]})

    def organize(self, **args):
        return self.tools.call('toolbox_call', {'tool': 'session_organize', 'arguments': args})['result']

    def test_only_a_visible_snapshot_can_be_used_and_success_advances_it(self):
        newer = {**self.snapshot, 'revision': 3}
        with patch.object(self.graph, 'sync_todos', create=True, side_effect=[newer, None]) as sync:
            self.write(('Task', 'pending'))
            sync.assert_not_called()
            self.tools._work_snapshot = self.snapshot
            first = self.write((' Task ', 'in_progress'))
            sync.assert_called_once_with(self.tools.chat_id, self.snapshot,
                                         [{'content': 'Task', 'status': 'in_progress'}])
            second = self.write(('Task', 'completed'))
            self.assertEqual(sync.call_args.args[1], newer)
            self.assertEqual(self.tools._work_snapshot, newer)
            self.assertTrue(first['self_reported'] and second['self_reported'])
            self.assertEqual(first['work_revision'], newer['revision'])
            self.assertNotIn('work_revision', second)
            self.assertNotIn('accepted', second)
            self.assertNotIn('work_tree_note', second)

    def test_read_chat_and_delegation_cannot_sync(self):
        for options in ({'mode': 'read'}, {'mode': 'chat'}, {'delegation_depth': 1},
                        {'delegation_depth': 1, 'team_context': {'role': 'member'}}):
            with self.subTest(options=options):
                tools = self.make_tools(**options)
                tools._work_snapshot = self.snapshot
                with patch.object(tools.store.work_graph, 'sync_todos', create=True) as sync:
                    self.assertEqual(self.write(('Task', 'completed'), tools=tools)['counts']['completed'], 1)
                    sync.assert_not_called()

    def test_absent_plugin_or_mid_turn_disable_prevents_write(self):
        self.tools._work_snapshot = self.snapshot
        with patch.object(self.graph, 'sync_todos', create=True) as sync:
            with patch.dict(self.tools.plugins.bindings, clear=True):
                self.write(('Task', 'in_progress'))
            self.assertIn('session_organize', self.tools.plugins.bindings)
            (self.tools.data / 'plugins.json').write_text(
                json.dumps({'version': 1, 'enabled': {'session': False}}), encoding='utf-8')
            self.assertEqual(self.write(('Task', 'completed'))['counts']['completed'], 1)
            sync.assert_not_called()

    def test_empty_invalid_and_cancelled_todos_never_update_a_plan(self):
        self.write(('Task', 'in_progress'))
        self.tools._work_snapshot = self.snapshot
        with patch.object(self.graph, 'sync_todos', create=True) as sync:
            with self.assertRaises((ValueError, ToolError)):
                self.write(('Task', 'bad'))
            self.assertEqual(self.write()['todos'], [])
            self.tools._todo_list.write([{'content': 'Task', 'status': 'in_progress'}])
            cancel = self.tools.data / 'run-inbox' / self.tools.run_id / 'cancel'
            cancel.parent.mkdir(parents=True, exist_ok=True)
            cancel.touch()
            result = self.write(('Task', 'completed'))
            self.assertTrue(result['cancelled'])
            self.assertEqual(result['counts']['inProgress'], 1)
            sync.assert_not_called()

    def test_sync_failure_does_not_lose_local_progress_or_echo_internal_errors(self):
        self.tools._work_snapshot = self.snapshot
        with patch.object(self.graph, 'sync_todos', create=True, side_effect=RuntimeError('private-cause')):
            result = self.write(('Task', 'completed'))
        self.assertIn('未确认', result['work_tree_note'])
        self.assertNotIn('private-cause', str(result))
        self.assertEqual(self.tools._todo_list.snapshot()['counts']['completed'], 1)
        self.assertEqual(self.tools._work_snapshot, self.snapshot)

    def test_cancellation_between_local_write_and_plugin_check_prevents_sync(self):
        self.tools._work_snapshot = self.snapshot
        def cancelled(_):
            cancel = self.tools.data / 'run-inbox' / self.tools.run_id / 'cancel'
            cancel.parent.mkdir(parents=True, exist_ok=True)
            cancel.touch()
            return {}
        with patch.object(self.graph, 'sync_todos') as sync, patch('work_plugins._settings', side_effect=cancelled):
            self.write(('Task', 'completed'))
            sync.assert_not_called()

    def test_real_plan_progress_advances_without_accepting_or_replacing_the_plan(self):
        self.organize(work_path='Synthetic/Feature', plan=[{'title': 'Inspect'}, {'title': 'Verify'}])
        self.organize()
        def state():
            return self.graph.for_chat(self.tools.chat_id)['node']
        initial = state()
        updated = self.write(('Inspect', 'completed'), ('Verify', 'in_progress'))
        self.assertEqual(state()['progress'], {'done': 1, 'total': 2})
        self.assertGreater(self.tools._work_snapshot['revision'], initial['revision'])
        self.assertEqual(updated['work_revision'], state()['revision'])
        self.write(('Inspect', 'completed'), ('Other', 'completed'))
        self.assertEqual(state()['progress'], {'done': 1, 'total': 2})
        self.write(('Inspect', 'completed'), ('Verify', 'completed'))
        self.assertEqual(state()['progress'], {'done': 2, 'total': 2})
        self.assertNotEqual(state()['state'], 'done')
        self.write(('Inspect', 'pending'), ('Verify', 'pending'))
        self.assertEqual(state()['progress'], {'done': 2, 'total': 2})
        self.write()
        self.assertEqual(state()['progress'], {'done': 2, 'total': 2})

    def test_manual_change_since_snapshot_survives_same_named_todo(self):
        self.organize(work_path='Synthetic/Feature', plan=[{'title': 'Inspect'}])
        node = self.graph.for_chat(self.tools.chat_id)['node']
        self.graph.plan({'id': node['id'], 'revision': node['revision'],
                         'steps': [{'title': 'Inspect', 'status': 'active'}]})
        result = self.write(('Inspect', 'completed'))
        self.assertEqual(result['counts']['completed'], 1)
        self.assertEqual(self.graph.node(node['id'])['node']['steps'], [{'title': 'Inspect', 'status': 'active'}])

    def test_blocked_steps_and_accepted_work_are_preserved(self):
        self.organize(work_path='Synthetic/Blocked',
                      plan=[{'title': 'Inspect', 'status': 'blocked'}, {'title': 'Verify'}])
        self.write(('Inspect', 'completed'), ('Verify', 'in_progress'))
        node = self.graph.for_chat(self.tools.chat_id)['node']
        statuses = [s['status'] for s in self.graph.node(node['id'])['node']['steps']]
        self.assertEqual(statuses, ['blocked', 'active'])
        self.graph.accept({'id': node['id'], 'revision': node['revision']})
        before = self.organize()['work_node']
        result = self.write(('Inspect', 'completed'), ('Verify', 'completed'))
        self.assertNotIn('work_revision', result)
        self.assertEqual(self.organize()['work_node'], before)

    def test_reassigned_chat_never_updates_either_plan_from_stale_snapshot(self):
        shared = [{'title': 'Inspect', 'status': 'pending'}]
        old = self.organize(work_path='Synthetic/One', plan=shared)['work_node']
        new = self.graph.set_plan_for_chat(self.tools.project_id, self.tools.chat_id,
                                           shared, work_path='Synthetic/Two')
        self.write(('Inspect', 'completed'))
        for node in (old, new):
            self.assertEqual(self.graph.node(node['id'])['node']['steps'], shared)


if __name__ == '__main__':
    unittest.main()
