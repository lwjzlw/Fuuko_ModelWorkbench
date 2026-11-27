"""Real product wiring: scripted model, real NativeTools/Store/worker.

No todo method, schema, call dispatcher, or receipt handler is patched. All
files are synthetic, under this candidate directory; no network/model calls.
"""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = next(p for p in HERE.parents if (p/'mw_paths.py').exists())
# The sibling candidate todo_list.py must not shadow the adopted product.
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import memory_settings
import native_tools
import providers
import todo_list
import transport
import worker
from context_state import STATE_FIELDS
from delegation import DelegationError
from server import Workbench
from store import Store


def plan(status='in_progress', content='Create and verify the business file'):
    return {'id': 'plan', 'name': 'todo_write', 'arguments': {
        'todos': [{'content': content, 'status': status}]}}


def business_script():
    return [
        {'calls': [plan()]},
        {'calls': [{'id': 'write', 'name': 'write_file', 'arguments': {
            'path': 'answer.txt', 'content': 'verified synthetic business result', 'create_only': True}}]},
        {'calls': [{'id': 'verify', 'name': 'read_file', 'arguments': {'path': 'answer.txt'}}]},
        {'text': 'The synthetic business file was created and read back.', 'calls': []},
    ]


class IntegratedTodoTests(unittest.TestCase):
    def setUp(self):
        scratch = HERE / 'test-work'
        scratch.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix='integrated-', dir=scratch)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.workspace = self.root / 'workspace'
        self.workspace.mkdir()
        self.data = self.root / 'data'
        self.store = Store(self.data)
        memory_settings.update(self.data, {'auto_enabled': False, 'semantic_enabled': False})
        (self.data / 'plugins.json').write_text(json.dumps({'version': 1, 'enabled': {
            name: False for name in ('document', 'spreadsheet', 'git', 'web', 'research')}}), encoding='utf-8')
        self.project = self.store.add_project('Synthetic todo integration', self.workspace)
        self.request = self.new_request('parent')
        self.enterContext(patch('local_settings.tool_services_dir', return_value=self.root / 'services'))
        self.enterContext(patch.object(worker, 'global_rules', return_value=''))
        self.enterContext(patch.object(transport, 'configure'))
        for target, name in ((transport, '_request'), (transport, '_request_with_retry'), (providers, 'get_key')):
            self.enterContext(patch.object(target, name, side_effect=AssertionError('External operation prohibited')))
        self.enterContext(patch('mcp_plugins.Runtime', side_effect=AssertionError('MCP startup prohibited')))

    def new_request(self, run_id, *, child=False, chat_id=None):
        chat_id = chat_id or self.store.create_chat(self.project['id'], 'fixture', 'exact',
                                                   origin='delegation' if child else 'human')['id']
        user = self.store.add_message(chat_id, 'user', 'Create and verify a synthetic file.', 'fixture', 'exact')
        assistant = self.store.add_message(chat_id, 'assistant', '', 'fixture', 'exact', 'pending')
        return worker.checked_request({
            'provider': 'fixture', 'model': 'exact', 'workspace': str(self.workspace),
            'data_dir': str(self.data), 'project_id': self.project['id'], 'chat_id': chat_id,
            'source_message_id': user['id'], 'assistant_message_id': assistant['id'],
            'run_id': run_id, 'mode': 'full', 'system': '', 'timeout': 0, 'max_steps': 8,
            'delegation_depth': int(child), 'messages': [{'role': 'user', 'content': user['content']}]})

    def tools(self, request=None):
        value = native_tools.NativeTools(request or self.request)
        self.addCleanup(value.close)
        return value

    def drive(self, script, *, request=None, save=None):
        selected = request or self.request
        seen = {'events': [], 'inputs': [], 'instances': [], 'initial_plans': [], 'checkpoints': [],
                'recomputed_prefixes': []}

        def factory(*args, **kwargs):
            value = native_tools.NativeTools(*args, **kwargs)
            seen['instances'].append(value)
            seen['initial_plans'].append(value._todo_list.snapshot())
            return value

        class Session:
            def __init__(self, **kwargs):
                seen['session_arguments'] = kwargs
                self.index = 0

            def step(self, tool_results=None):
                seen['inputs'].append(copy.deepcopy(tool_results))
                seen['recomputed_prefixes'].append(worker.system_prompt_parts(selected, seen['instances'][0])[0])
                callback = seen['session_arguments'].get('checkpoint_context')
                if callback:
                    seen['checkpoints'].append(copy.deepcopy(callback()))
                if self.index >= len(script):
                    raise AssertionError('Worker requested an unexpected extra model step')
                response = copy.deepcopy(script[self.index])
                self.index += 1
                return response

        def emit(kind, **values):
            seen['events'].append({'type': kind, **copy.deepcopy(values)})

        original_save = Store.save_tools
        with patch.object(worker, 'emit', side_effect=emit), patch.object(Store, 'save_tools', save or original_save):
            try:
                seen['exit_code'] = worker.run(selected, session_factory=Session, tools_factory=factory)
            except Exception as error:
                seen['error'] = error
        return seen

    def receipts(self, request=None):
        selected = request or self.request
        message = next(row for row in self.store.get_chat(selected['chat_id'])['messages']
                       if row['id'] == selected['assistant_message_id'])
        return message['tools']

    def observed(self, seen, index=1):
        return json.loads(seen['inputs'][index][0]['content'])

    def assert_finished_business(self, seen):
        self.assertIsNone(seen.get('error'), repr(seen.get('error')))
        self.assertEqual(seen['exit_code'], 0)
        self.assertEqual(len(seen['inputs']), 4)
        self.assertEqual((self.workspace / 'answer.txt').read_text(encoding='utf-8'),
                         'verified synthetic business result')
        self.assertTrue(self.observed(seen, 2)['ok'])
        self.assertIn('verified synthetic business result', self.observed(seen, 3)['result']['content'])
        self.assertEqual(len([event for event in seen['events'] if event['type'] == 'result']), 1)

    def test_product_imports_and_actual_schema_in_parent_child_and_chat(self):
        self.assertEqual(Path(todo_list.__file__).resolve(), mw_paths.module_file('todo_list'))
        self.assertEqual(Path(native_tools.__file__).resolve(), mw_paths.module_file('native_tools'))
        for request in (self.request, self.new_request('child', child=True), {**self.request, 'mode': 'chat'}):
            tools = self.tools(request)
            self.assertIs(type(tools), native_tools.NativeTools)
            self.assertIs(type(tools._todo_list), todo_list.TodoList)
            self.assertEqual(sum(row['name'] == 'todo_write' for row in tools.schemas), 1)
            self.assertIsNone(tools._todo_list.snapshot())

    def test_actual_todo_then_write_read_and_final_without_task_state_maintenance(self):
        seen = self.drive(business_script())
        self.assert_finished_business(seen)
        observed_plan = self.observed(seen)
        self.assertTrue(observed_plan['ok'])
        self.assertTrue(observed_plan['result']['self_reported'])
        self.assertNotIn('evidence', observed_plan)
        self.assertEqual([row['name'] for row in self.receipts()], ['todo_write', 'write_file', 'read_file'])
        self.assertEqual(self.store.get_task_state(self.request['chat_id'], 'fixture', 'exact')['revision'], 0)
        self.assertEqual(seen['instances'][0]._todo_list.snapshot()['counts']['inProgress'], 1)

    def test_todo_save_failure_is_observed_by_next_model_and_business_still_finishes(self):
        original, attempts = Store.save_tools, []

        def first_fails(store, message_id, rows):
            attempts.append([row['name'] for row in rows])
            if len(attempts) == 1:
                raise OSError('synthetic failure before todo receipt commit')
            return original(store, message_id, rows)

        seen = self.drive(business_script(), save=first_fails)
        self.assert_finished_business(seen)
        observed_plan = self.observed(seen)
        self.assertTrue(observed_plan['ok'])
        self.assertFalse(observed_plan['evidence_saved'])
        self.assertEqual(observed_plan['receipt_persistence'], 'unconfirmed')
        self.assertNotIn('evidence', observed_plan)
        self.assertEqual(attempts[0], ['todo_write'])
        self.assertEqual(seen['instances'][0]._todo_list.snapshot()['counts']['inProgress'], 1)
        self.assertIn('verify', [row['call_id'] for row in self.receipts()])

    def test_post_commit_todo_error_is_honest_and_does_not_block_next_model(self):
        original, attempts = Store.save_tools, []

        def first_commits_then_fails(store, message_id, rows):
            saved = original(store, message_id, rows)
            attempts.append(1)
            if len(attempts) == 1:
                raise OSError('synthetic exception after receipt commit')
            return saved

        seen = self.drive(business_script(), save=first_commits_then_fails)
        self.assert_finished_business(seen)
        observed_plan = self.observed(seen)
        self.assertEqual(observed_plan['receipt_persistence'], 'unconfirmed')
        self.assertNotIn('未保存', observed_plan['persistence_note'])
        self.assertNotIn('evidence', observed_plan)

    def test_business_receipt_failure_remains_fatal_after_todo(self):
        original = Store.save_tools

        def business_fails(store, message_id, rows):
            if any(row['name'] == 'write_file' for row in rows):
                raise OSError('synthetic business receipt failure')
            return original(store, message_id, rows)

        seen = self.drive(business_script(), save=business_fails)
        self.assertEqual(seen['error'].code, 'evidence_save')
        self.assertEqual(len(seen['inputs']), 2)
        self.assertFalse(any(event['type'] == 'result' for event in seen['events']))
        self.assertTrue((self.workspace / 'answer.txt').exists())

    def test_real_parent_child_and_later_run_do_not_share_plans(self):
        child = self.new_request('child', child=True)
        parent_seen = self.drive([{'calls': [plan(content='Parent plan only')]}, {'text': 'parent done'}])
        child_seen = self.drive([{'calls': [plan(content='Child plan only')]}, {'text': 'child done'}], request=child)
        later = self.new_request('parent-later', chat_id=self.request['chat_id'])
        later_seen = self.drive([{'text': 'later done'}], request=later)
        for seen in (parent_seen, child_seen, later_seen):
            self.assertNotIn('error', seen)
            self.assertEqual(seen['initial_plans'], [None])
        self.assertEqual(parent_seen['instances'][0]._todo_list.snapshot()['todos'][0]['content'], 'Parent plan only')
        self.assertEqual(child_seen['instances'][0]._todo_list.snapshot()['todos'][0]['content'], 'Child plan only')
        self.assertIsNone(later_seen['instances'][0]._todo_list.snapshot())
        self.assertIn('Child plan only', json.dumps(self.receipts(child)))
        self.assertNotIn('Parent plan only', json.dumps(self.receipts(child)))

    def test_actual_saved_completed_plan_cannot_accept_child_or_source_a_fact(self):
        script = business_script()
        script[0] = {'calls': [plan(status='completed', content='All business tests passed')]}
        seen = self.drive(script)
        self.assert_finished_business(seen)
        app = Workbench.__new__(Workbench)
        app.store = self.store
        run = {'message_id': self.request['assistant_message_id']}
        with self.assertRaises(DelegationError) as rejected:
            app._review_evidence(run, ['plan'], {})
        self.assertEqual(rejected.exception.code, 'review_evidence')
        self.assertEqual(app._review_evidence(run, ['verify'], {})[0]['call_id'], 'verify')
        state = {name: [] for name in STATE_FIELDS}
        state['completed'] = [{'text': 'A claim of completion', 'sources': [{
            'message_id': self.request['assistant_message_id'], 'call_id': 'plan',
            'quote': 'All business tests passed'}]}]
        with self.assertRaisesRegex(ValueError, '自报计划'):
            self.store.save_task_state(self.request['chat_id'], 'fixture', 'exact', state)
        state['completed'][0]['sources'][0].update(call_id='verify', quote='verified synthetic business result')
        self.assertEqual(self.store.save_task_state(self.request['chat_id'], 'fixture', 'exact', state)['revision'], 1)

    def test_real_cancellation_marker_never_promotes_plan_to_completed(self):
        tools = self.tools()
        tools.call_bound('todo_write', plan()['arguments'], 'initial')
        inbox = self.data / 'run-inbox' / self.request['run_id']
        inbox.mkdir(parents=True)
        (inbox / 'cancel').write_text('cancel', encoding='ascii')
        result = tools.call_bound('todo_write', plan(status='completed')['arguments'], 'after-cancel')
        self.assertTrue(result['cancelled'])
        self.assertFalse(result['updated'])
        self.assertEqual(result['counts']['completed'], 0)
        self.assertEqual(result['counts']['inProgress'], 1)

    def test_checkpoint_tracks_current_plan_without_changing_stable_prefix(self):
        first = plan(status='pending', content='Unique first planning item')
        second = plan(status='completed', content='Unique replacement planning item')
        second['id'] = 'plan-replaced'
        seen = self.drive([{'calls': [first]}, {'calls': [second]}, {'text': 'done'}])
        self.assertIsNone(seen.get('error'), repr(seen.get('error')))
        before, initial, replaced = seen['checkpoints']
        self.assertNotIn('Unique first planning item', before)
        self.assertIn('[本轮自报计划；不是验证证据]', initial)
        self.assertIn('Unique first planning item', initial)
        self.assertNotIn('Unique first planning item', replaced)
        self.assertIn('Unique replacement planning item', replaced)
        self.assertIn('"self_reported": true', replaced)
        prefix = seen['session_arguments']['cache_prefix']
        self.assertTrue(all(current == prefix for current in seen['recomputed_prefixes']))
        self.assertNotIn('Unique first planning item', prefix)
        self.assertNotIn('Unique replacement planning item', prefix)

    def test_checkpoint_reference_is_bounded_without_truncating_memory_plan(self):
        todos = [{'content': f'Item {number:02d} ' + ('明' * 275), 'status': 'pending'} for number in range(32)]
        seen = self.drive([{'calls': [{'id': 'large-plan', 'name': 'todo_write', 'arguments': {'todos': todos}}]},
                           {'text': 'The plan remains pending.'}])
        self.assertIsNone(seen.get('error'), repr(seen.get('error')))
        reference = seen['checkpoints'][1]
        self.assertIn('[本轮自报计划；不是验证证据]', reference)
        self.assertIn('[计划引用已截断；内存清单保持完整]', reference)
        self.assertLess(len(reference), 6100)
        self.assertEqual(seen['instances'][0]._todo_list.snapshot()['todos'], todos)
        self.assertEqual(seen['instances'][0]._todo_list.snapshot()['counts']['completed'], 0)


if __name__ == '__main__':
    unittest.main()
