"""Real synthetic file I/O; no model, network, MCP or production data."""
from concurrent.futures import ThreadPoolExecutor
import copy
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch, PropertyMock

ROOT = next(p for p in Path(__file__).resolve().parents if (p/'mw_paths.py').exists())
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import memory_settings
import native_tools
import providers
from store import Store
import transport
import worker


class SyntheticReadFixture(unittest.TestCase):
    def setUp(self):
        work = ROOT / 'work/dsh-performance-20261101/runtime/test-work'
        work.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='parallel-synthetic-', dir=work)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = self.root / 'project'; self.workspace.mkdir()
        self.data = self.root / 'data'
        self.store = Store(self.data)
        memory_settings.update(self.data, {'auto_enabled': False, 'semantic_enabled': False})
        (self.data / 'plugins.json').write_text(json.dumps({'version': 1, 'enabled': {
            name: False for name in ('document', 'spreadsheet', 'git', 'web', 'research')}}), encoding='utf-8')
        self.project = self.store.add_project('Synthetic parallel read tests', self.workspace)
        self.chat = self.store.create_chat(self.project['id'], 'fixture', 'model')['id']
        self.user = self.store.add_message(self.chat, 'user', 'Read the synthetic evidence once', provider='fixture', model='model')
        self.assistant = self.store.add_message(self.chat, 'assistant', '', provider='fixture', model='model', status='pending')
        self.request = worker.checked_request({'provider': 'fixture', 'model': 'model',
            'workspace': str(self.workspace), 'data_dir': str(self.data), 'project_id': self.project['id'],
            'chat_id': self.chat, 'source_message_id': self.user['id'], 'assistant_message_id': self.assistant['id'],
            'run_id': 'synthetic-parallel-read', 'mode': 'read', 'system': '', 'timeout': 0, 'max_steps': 8,
            'messages': [{'role': 'user', 'content': self.user['content']}]})
        (self.workspace / 'source.txt').write_text(''.join('TOKEN_' + str(i) + ' visible evidence ' + str(i) + '\n'
                                                        for i in range(8)), encoding='utf-8')
        self.owner = threading.get_ident()
        for target, name, value in ((worker, 'global_rules', ''),
                                     (native_tools.NativeTools, 'project_instructions', '')):
            guard = patch.object(target, name, return_value=value)
            guard.start(); self.addCleanup(guard.stop)
        for target, name in ((transport, '_request'), (transport, '_request_with_retry'), (providers, 'get_key')):
            guard = patch.object(target, name, side_effect=AssertionError('External operation prohibited'))
            guard.start(); self.addCleanup(guard.stop)
        guard = patch('mcp_plugins.Runtime', side_effect=AssertionError('MCP startup prohibited'))
        guard.start(); self.addCleanup(guard.stop)

    def tools(self, **changes):
        tools = native_tools.NativeTools({**self.request, **changes})
        self.addCleanup(tools.close)
        return tools

    def search_call(self, index, **changes):
        return {'id': 'search-' + str(index), 'name': 'search_text',
                'arguments': {'path': 'source.txt', 'text': 'TOKEN_' + str(index), **changes}}


class NativeReadonlyTests(SyntheticReadFixture):
    def test_parallel_rule_pages_are_staged_until_consumed_and_render_can_invalidate(self):
        folder = self.workspace / 'sub'; folder.mkdir()
        rule = folder / 'AGENTS.md'; raw = b'scoped rule\n' * 800; rule.write_bytes(raw)
        tools = self.tools(mode='full'); tools.begin_rule_batch()
        half = len(raw) // 2
        partial = tools.call_readonly('read_file', {'path':'sub/AGENTS.md', 'max_bytes':10})
        self.assertTrue(partial['truncated'])
        self.assertNotIn(str(rule), tools._rules_staged)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(tools.call_readonly, 'read_file',
                {'path':'sub/AGENTS.md', 'offset':offset, 'max_bytes':half}) for offset in (0, half)]
            pages = [future.result() for future in futures]
        self.assertEqual(pages[0]['file_sha256'], pages[1]['file_sha256'])
        self.assertEqual(tools._rules_staged[str(rule)], pages[0]['file_sha256'])
        self.assertNotIn(str(rule), tools._rules_seen)
        tools.complete_rule_batch()
        self.assertEqual(tools._rules_seen[str(rule)], pages[0]['file_sha256'])
        tools.invalidate_rule_visibility(); tools.begin_rule_batch()
        tools.call_readonly('read_file', {'path':'sub/AGENTS.md', 'max_bytes':len(raw)})
        projected = worker.render_tool_payload({'ok':True, 'result':{'padding':'x' * 160000}},
            on_truncate=tools.invalidate_rule_visibility)
        self.assertTrue(json.loads(projected)['truncated'])
        tools.complete_rule_batch()
        self.assertNotIn(str(rule), tools._rules_seen)

    def test_readonly_rule_pages_from_different_versions_cannot_combine(self):
        folder = self.workspace / 'sub'; folder.mkdir()
        rule = folder / 'AGENTS.md'; raw = b'original rule\n' * 400; rule.write_bytes(raw)
        tools = self.tools(mode='full'); tools.begin_rule_batch()
        half = len(raw) // 2
        first = tools.call_readonly('read_file', {'path':'sub/AGENTS.md', 'max_bytes':half})
        rule.write_bytes(raw.replace(b'original', b'modified'))
        second = tools.call_readonly('read_file', {'path':'sub/AGENTS.md', 'offset':half, 'max_bytes':half})
        self.assertNotEqual(first['file_sha256'], second['file_sha256'])
        self.assertNotIn(str(rule), tools._rules_staged)
        tools.complete_rule_batch()
        self.assertNotIn(str(rule), tools._rules_seen)

    def test_native_reads_are_parallel_and_receipts_are_owned_by_caller(self):
        self.assertEqual(native_tools.PARALLEL_READ_TOOLS, frozenset({'search_text', 'read_file', 'list_directory'}))
        tools = self.tools()
        schemas = copy.deepcopy(tools.schemas)
        result = tools.call_readonly('search_text', {'path': 'source.txt', 'text': 'TOKEN_0'})
        self.assertIn('TOKEN_0', result['matches'][0]['text'])
        self.assertEqual(tools.receipts, [])
        tools.remember_receipt('search_text', result)
        self.assertEqual(json.loads(tools.receipts[0]), result)
        serial = tools.call('search_text', {'path': 'source.txt', 'text': 'TOKEN_1'})
        self.assertEqual(json.loads(tools.receipts[-1]), serial)
        self.assertEqual(len(tools.receipts), 2)
        self.assertEqual(tools.schemas, schemas)

    def test_thread_read_never_uses_schema_plugin_or_database(self):
        tools = self.tools()
        class Poison:
            def __getattribute__(self, name):
                raise AssertionError('Worker thread accessed plugin state: ' + name)
        original_plugins = tools.plugins
        tools.plugins = Poison()
        try:
            with (patch.object(native_tools.NativeTools, 'schemas', new_callable=PropertyMock,
                              side_effect=AssertionError('Worker thread read schemas')),
                 patch.object(tools.store, '_connection', side_effect=AssertionError('Worker thread read database')),
                 ThreadPoolExecutor(max_workers=1) as executor):
                future = executor.submit(tools.call_readonly, 'search_text', {'path': 'source.txt', 'text': 'TOKEN_2'})
                result = future.result(timeout=10)
            self.assertIn('TOKEN_2', result['matches'][0]['text'])
            self.assertEqual(tools.receipts, [])
        finally:
            tools.plugins = original_plugins

    def test_mode_path_and_argument_guards_match_serial_native_execution(self):
        tools = self.tools(mode='full')
        for name in ('run_command', 'write_file', 'memory_read',
                     'task_state_read', 'plugin_call', 'document_read'):
            with self.subTest(name=name), self.assertRaises(native_tools.ToolError) as caught:
                tools.call_readonly(name, {})
            self.assertEqual(caught.exception.code, 'tool_not_allowed')
        with self.assertRaises(native_tools.ToolError) as caught:
            self.tools(mode='chat').call_readonly('search_text', {'path': 'source.txt', 'text': 'TOKEN_0'})
        self.assertEqual(caught.exception.code, 'tool_not_allowed')
        read = self.tools()
        (self.root / 'outside.txt').write_text('TOKEN_0 outside', encoding='utf-8')
        invalid = [None, {}, {'path': 'source.txt', 'text': 'TOKEN_0', 'max_results': True},
                   {'path': 'source.txt', 'text': 'TOKEN_0', 'extra': 1},
                   {'path': 'source.txt', 'text': 'TOKEN_0', 'max_results': 0},
                   {'path': str(self.root / 'outside.txt'), 'text': 'TOKEN_0'},
                   {'path': '.env', 'text': 'TOKEN_0'}, {'path': str(self.data), 'text': 'TOKEN_0'}]
        for arguments in invalid:
            errors = []
            for invoke in (read.call, read.call_readonly):
                with self.subTest(arguments=arguments, method=invoke.__name__), self.assertRaises(native_tools.ToolError) as caught:
                    invoke('search_text', arguments)
                errors.append((caught.exception.code, caught.exception.message))
            self.assertEqual(errors[0], errors[1])
        self.assertEqual(read.receipts, [])

    def test_shared_error_conversion_and_receipt_limits_remain_unchanged(self):
        tools = self.tools()
        for error, expected in ((OSError('synthetic private OS detail'), 'io'),
                                (ValueError('synthetic validation message'), 'validation')):
            for invoke in (tools.call, tools.call_readonly):
                with patch.object(tools, 'search_text', side_effect=error), self.assertRaises(native_tools.ToolError) as caught:
                    invoke('search_text', {'path': 'source.txt', 'text': 'TOKEN_0'})
                self.assertEqual(caught.exception.code, expected)
        for index in range(15): tools.remember_receipt('search_text', {'index': index})
        self.assertEqual([json.loads(value)['index'] for value in tools.receipts], list(range(3, 15)))
        tools.remember_receipt('task_state_read', {'ignored': True})
        self.assertEqual(len(tools.receipts), 12)
        tools.remember_receipt('run_command', {'stdout': 'x' * 110000})
        self.assertEqual(len(tools.receipts[-1]), 100000)

    def test_serial_plugin_branch_keeps_its_original_receipt_behavior(self):
        tools = self.tools()
        spec = {'name': 'synthetic_plugin', 'parameters': {'type': 'object', 'properties': {}, 'required': []}}
        tools.plugins.bindings = {'synthetic_plugin': ('document', None, spec)}
        with patch.object(tools.plugins, 'call', return_value={'visible': 'plugin evidence'}):
            self.assertEqual(tools.call('synthetic_plugin', {}), {'visible': 'plugin evidence'})
        self.assertEqual(json.loads(tools.receipts[-1]), {'visible': 'plugin evidence'})
        with self.assertRaises(native_tools.ToolError): tools.call_readonly('synthetic_plugin', {})

    def test_native_schema_and_anthropic_prefix_stay_identical_after_search(self):
        tools = self.tools()
        before = copy.deepcopy(tools.schemas)
        item = providers.normalize({'id': 'fixture', 'protocol': 'anthropic', 'base_url': 'https://synthetic.invalid',
                                    'model': 'model', 'prompt_cache': 'anthropic_5m'})
        def prefix(schemas):
            with patch.object(providers, 'get_provider', return_value=item):
                value = transport.AgentSession('fixture', 'model', [{'role': 'user', 'content': 'Same synthetic task'}],
                                               system='Stable synthetic prefix', cache_prefix='Stable synthetic prefix', tools=schemas)
            return value._native_prefix_hash
        old_hash = prefix(before)
        tools.call_readonly('search_text', {'path': 'source.txt', 'text': 'TOKEN_3'})
        self.assertEqual(tools.schemas, before)
        self.assertEqual(prefix(tools.schemas), old_hash)


class WorkerParallelReadTests(SyntheticReadFixture):
    def run_batches(self, batches, *, force_out_of_order=False):
        owner, test = self.owner, self
        monitor = {'starts': [], 'completions': [], 'remember': [], 'persist': [],
                   'events': [], 'active': 0, 'peak': 0, 'tools': None, 'results': []}
        lock = threading.Lock()
        barrier = threading.Barrier(2, timeout=5)
        completed_odd = {0: threading.Event(), 2: threading.Event()}

        def factory(request, emit):
            tools = native_tools.NativeTools(request, emit=emit); monitor['tools'] = tools
            for name in ('search_text', 'read_file', 'list_directory'):
                original = getattr(tools, name)
                def measured(*args, _name=name, _original=original, **kwargs):
                    index = int(kwargs['text'].split('_')[-1]) if force_out_of_order and _name == 'search_text' and threading.get_ident() != owner else None
                    with lock:
                        monitor['starts'].append((_name, threading.get_ident(), copy.deepcopy(kwargs)))
                        monitor['active'] += 1; monitor['peak'] = max(monitor['peak'], monitor['active'])
                    try:
                        if index is not None: barrier.wait()
                        result = _original(*args, **kwargs)
                        if index is not None and index % 2 == 0:
                            test.assertTrue(completed_odd[index].wait(5), 'Pair never completed concurrently')
                        return result
                    finally:
                        with lock:
                            monitor['active'] -= 1
                            monitor['completions'].append((_name, threading.get_ident(), copy.deepcopy(kwargs)))
                        if index is not None and index % 2:
                            completed_odd[index - 1].set()
                setattr(tools, name, measured)
            original_remember = tools.remember_receipt
            def remember(name, result):
                test.assertEqual(threading.get_ident(), owner)
                monitor['remember'].append((name, copy.deepcopy(result)))
                return original_remember(name, result)
            tools.remember_receipt = remember
            original_persist = tools.record_tool_receipt
            def persist(name, arguments, payload, call_id):
                test.assertEqual(threading.get_ident(), owner)
                monitor['persist'].append(call_id)
                return original_persist(name, arguments, payload, call_id)
            tools.record_tool_receipt = persist
            return tools

        class Session:
            def __init__(self, **kwargs):
                self.position = 0; monitor['schemas'] = copy.deepcopy(kwargs['tools'])
            def step(self, tool_results=None):
                if tool_results is not None:
                    expected = batches[self.position - 1]
                    test.assertEqual([row['id'] for row in tool_results], [row['id'] for row in expected])
                    monitor['results'].append(copy.deepcopy(tool_results))
                    for row in tool_results:
                        saved = test.store.get_history_evidence(test.chat, 'fixture', 'model', test.assistant['id'], row['id'])
                        persisted = json.loads(saved['content'])
                        payload = json.loads(row['content'])
                        host = payload.pop('host_context', None)
                        from tool_model_view import model_view
                        name = next(call['name'] for call in expected if call['id'] == row['id'])
                        test.assertEqual(model_view(name, persisted), payload)
                        if name == 'read_file' and persisted.get('ok'):
                            test.assertIn('bytes_read', persisted['result'])
                            test.assertIn('requested_max_bytes', persisted['result'])
                        test.assertNotIn('host_context', persisted)
                        if host is not None:
                            test.assertEqual(set(host), {'repeat_tool_reminder'})
                            reminder = host['repeat_tool_reminder']
                            test.assertEqual(set(reminder), {'origin', 'source', 'count', 'notice'})
                            test.assertEqual(reminder['origin'], 'host_runtime')
                            test.assertEqual(reminder['source'], {'kind': 'repeat-tool-reminder', 'form': 'notice'})
                            test.assertIn(reminder['count'], (3, 5, 8))
                            test.assertIn('不代表工具成功', reminder['notice'])
                if self.position == len(batches): return {'text': 'Finished synthetic reads.', 'calls': []}
                calls = copy.deepcopy(batches[self.position]); self.position += 1
                return {'calls': calls}

        connection = Store._connection
        def main_connection(store):
            test.assertEqual(threading.get_ident(), owner, 'Database operation in read worker')
            return connection(store)
        def emit(kind, **values):
            test.assertEqual(threading.get_ident(), owner, 'UI event in read worker')
            monitor['events'].append({'type': kind, **copy.deepcopy(values)})
        with patch.object(Store, '_connection', main_connection), patch.object(worker, 'emit', side_effect=emit), \
             patch.object(worker.transport, 'configure'):
            try:
                monitor['exit_code'] = worker.run(self.request, session_factory=Session, tools_factory=factory)
            except native_tools.ToolError as error:
                monitor['error'] = error
        return monitor

    def test_four_real_searches_overlap_but_remember_emit_and_persist_in_model_order(self):
        calls = [self.search_call(i) for i in range(4)]
        seen = self.run_batches([calls], force_out_of_order=True)
        self.assertNotIn('error', seen)
        self.assertEqual(seen['exit_code'], 0)
        self.assertEqual(seen['peak'], 2)
        self.assertTrue(all(thread != self.owner for _, thread, _ in seen['starts']))
        self.assertEqual([row[2]['text'] for row in seen['completions']], ['TOKEN_1', 'TOKEN_0', 'TOKEN_3', 'TOKEN_2'])
        self.assertEqual(seen['persist'], [row['id'] for row in calls])
        self.assertEqual([item['call_id'] for item in seen['events'] if item.get('status') == 'complete'], seen['persist'])
        self.assertEqual(len(seen['remember']), 4)
        for index, (_, result) in enumerate(seen['remember']):
            self.assertEqual(result['matches'][0]['text'], 'TOKEN_' + str(index) + ' visible evidence ' + str(index))
        self.assertEqual(seen['tools'].schemas, seen['schemas'])

    def test_read_list_and_mixed_native_reads_use_worker_threads(self):
        batches = [
            [{'id': 'read-' + str(i), 'name': 'read_file', 'arguments': {'path': 'source.txt'}} for i in range(2)],
            [{'id': 'list-' + str(i), 'name': 'list_directory', 'arguments': {'path': '.'}} for i in range(2)],
            [self.search_call(0), {'id': 'read-mixed', 'name': 'read_file', 'arguments': {'path': 'source.txt'}}],
        ]
        for batch in batches:
            with self.subTest(names=[row['name'] for row in batch]):
                seen = self.run_batches([batch])
                self.assertNotIn('error', seen)
                self.assertTrue(all(thread != self.owner for _, thread, _ in seen['starts']))
                self.assertEqual(seen['persist'], [row['id'] for row in batch])
                self.assertEqual(seen['tools'].schemas, seen['schemas'])

    def test_more_than_four_searches_stay_serial(self):
        batch = [self.search_call(i) for i in range(5)]
        seen = self.run_batches([batch])
        self.assertNotIn('error', seen)
        self.assertEqual(seen['peak'], 1)
        self.assertTrue(all(thread == self.owner for _, thread, _ in seen['starts']))
        self.assertEqual(seen['persist'], [row['id'] for row in batch])

    def test_four_same_search_failures_all_execute_and_only_remind_next_model(self):
        calls = [self.search_call(i, text='TOKEN_0', max_results=0) for i in range(4)]
        seen = self.run_batches([calls])
        self.assertNotIn('error', seen)
        self.assertEqual(seen['exit_code'], 0)
        self.assertEqual(len(seen['starts']), 4)
        self.assertEqual(seen['persist'], ['search-0', 'search-1', 'search-2', 'search-3'])
        self.assertEqual(seen['remember'], [])
        done = [event for event in seen['events'] if event.get('status') == 'error']
        self.assertEqual([event['call_id'] for event in done], [call['id'] for call in calls])
        self.assertEqual([event['result']['error']['code'] for event in done], ['range'] * 4)
        self.assertTrue(all(event['result']['ok'] is False for event in done))
        self.assertTrue(all('host_context' not in event['result'] for event in done))
        wire = [json.loads(row['content']) for row in seen['results'][0]]
        self.assertEqual([index for index, payload in enumerate(wire) if 'host_context' in payload], [3])
        self.assertEqual(wire[-1]['host_context']['repeat_tool_reminder']['count'], 3)
        self.assertEqual(seen['events'][-1]['type'], 'result')

    def test_prior_failure_does_not_disable_next_eligible_parallel_batch(self):
        failed = [self.search_call(7, text='TOKEN_0', max_results=0)]
        next_batch = [self.search_call(0), self.search_call(1)]
        seen = self.run_batches([failed, next_batch], force_out_of_order=True)
        self.assertNotIn('error', seen)
        self.assertEqual(seen['peak'], 2)
        self.assertEqual(seen['starts'][0][1], self.owner)
        self.assertTrue(all(thread != self.owner for _, thread, _ in seen['starts'][1:]))
        self.assertEqual(seen['persist'], ['search-7', 'search-0', 'search-1'])
        self.assertFalse(json.loads(seen['results'][0][0]['content'])['ok'])
        self.assertTrue(all(json.loads(row['content'])['ok'] for row in seen['results'][1]))


if __name__ == '__main__': unittest.main(verbosity=2)
