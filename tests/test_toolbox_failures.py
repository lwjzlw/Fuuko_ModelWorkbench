"""Toolbox failure semantics through the real worker, ledger and batch executor.

Only synthetic model responses and MCP outputs; no remote requests or MCP startup.
"""
from __future__ import annotations

import contextlib
import copy
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = next(p for p in Path(__file__).resolve().parents if (p/'mw_paths.py').exists())
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import local_settings
import native_tools
import transport
import work_plugins
import worker
from store import Store


class ToolboxFailureTests(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / 'work/dsh-soft-guidance-20261030/todo/test-adaptation/test-work'
        scratch.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='mw-toolbox-failures-', dir=scratch)
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.project = root / 'project'
        self.project.mkdir()
        self.data = root / 'data'
        self.store = Store(self.data)
        project = self.store.add_project('Synthetic failures', self.project)
        chat = self.store.create_chat(project['id'], 'fixture', 'model')['id']
        user = self.store.add_message(chat, 'user', 'Read synthetic sources.', provider='fixture', model='model')
        assistant = self.store.add_message(chat, 'assistant', '', provider='fixture', model='model', status='pending')
        self.request = worker.checked_request({
            'workspace': str(self.project), 'data_dir': str(self.data), 'project_id': project['id'],
            'chat_id': chat, 'source_message_id': user['id'], 'assistant_message_id': assistant['id'],
            'provider': 'fixture', 'model': 'model', 'mode': 'full', 'run_id': 'synthetic-failures',
            'messages': [{'role': 'user', 'content': user['content']}], 'system': '', 'max_steps': 8})
        for target, name, fields in (
            (local_settings, 'tool_services_dir', {'return_value': root / 'services'}),
            (work_plugins.shutil, 'which', {'return_value': 'git'}),
            (worker, 'global_rules', {'return_value': ''}),
            (native_tools.NativeTools, 'project_instructions', {'return_value': ''}),
            (transport, 'configure', {'return_value': None}),
            (transport, '_request', {'side_effect': AssertionError('Remote request prohibited')}),
        ):
            guard = patch.object(target, name, **fields)
            guard.start()
            self.addCleanup(guard.stop)
        guard = patch('mcp_plugins.Runtime', side_effect=AssertionError('Real MCP prohibited'))
        guard.start()
        self.addCleanup(guard.stop)

    def tools(self):
        tools = native_tools.NativeTools(self.request)
        self.addCleanup(tools.close)
        return tools

    @staticmethod
    def call(index, tool='plugin_call', arguments=None, *, wrapped=True):
        if arguments is None:
            arguments = {'plugin_id': 'synthetic', 'tool': 'synthetic', 'arguments': {}}
        return {'id': 'call-' + str(index), 'name': 'toolbox_call' if wrapped else tool,
                'arguments': {'tool': tool, 'arguments': arguments} if wrapped else arguments}

    def run_calls(self, calls, *more_batches):
        self.model_inputs = []
        observed = self.model_inputs
        responses = iter([{'calls': calls}, *({'calls': batch} for batch in more_batches),
                          {'text': 'Synthetic task ended.', 'calls': []}])
        class Session:
            def __init__(self, **kwargs):
                pass
            def step(self, tool_results=None):
                observed.append(copy.deepcopy(tool_results))
                return next(responses)
        output = io.StringIO()
        error = None
        with contextlib.redirect_stdout(output):
            try:
                worker.run(self.request, session_factory=Session)
            except native_tools.ToolError as caught:
                error = caught
        events = [json.loads(line) for line in output.getvalue().splitlines()]
        receipts = next(row['tools'] for row in self.store.get_chat(self.request['chat_id'])['messages']
                        if row['id'] == self.request['assistant_message_id'])
        saved = {row['call_id']: row['result'] for row in receipts}
        for batch in self.model_inputs:
            for row in batch or []:
                payload = json.loads(row['content'])
                host = payload.pop('host_context', None)
                self.assertEqual(payload, saved[row['id']])  # Original error/result/evidence all unchanged.
                self.assertNotIn('host_context', saved[row['id']])
                if host is not None:
                    self.assertEqual(set(host), {'repeat_tool_reminder'})
                    reminder = host['repeat_tool_reminder']
                    self.assertEqual(set(reminder), {'origin', 'source', 'count', 'notice'})
                    self.assertEqual(reminder['origin'], 'host_runtime')
                    self.assertEqual(reminder['source'], {'kind': 'repeat-tool-reminder', 'form': 'notice'})
                    self.assertIn(reminder['count'], (3, 5, 8))
                    self.assertIn('不代表工具成功', reminder['notice'])
        for event in events:
            if event['type'] == 'tool' and event['status'] in ('complete', 'error'):
                self.assertEqual(event['result'], saved[event['call_id']])
                self.assertNotIn('host_context', event['result'])
        return error, events, receipts

    def test_mcp_errors_stay_failed_and_repetition_only_reminds(self):
        output = {'isError': True, 'content': [{'type': 'text', 'text': 'Synthetic MCP failure'}]}
        with patch.object(native_tools.NativeTools, 'plugin_call', return_value=output) as execute:
            error, events, receipts = self.run_calls([self.call(i) for i in range(3)])
        self.assertIsNone(error)
        self.assertEqual(execute.call_count, 3)
        self.assertEqual(events[-1]['type'], 'result')
        reminder = json.loads(self.model_inputs[1][-1]['content'])['host_context']['repeat_tool_reminder']
        self.assertEqual(reminder['count'], 3)
        self.assertEqual([row['status'] for row in events if row['type'] == 'tool' and row['status'] != 'running'],
                         ['error'] * 3)
        self.assertEqual([row['result']['ok'] for row in receipts], [False] * 3)
        self.assertEqual([row['name'] for row in receipts], ['toolbox_call'] * 3)
        self.assertEqual([row['call_id'] for row in receipts], ['call-' + str(i) for i in range(3)])
        for row in receipts:
            self.assertEqual(row['result']['result']['result'], output)
            self.assertTrue(row['result']['result']['isError'])

    def test_all_existing_outcome_fields_have_direct_call_semantics(self):
        native = self.tools()
        args = {'plugin_id': 'synthetic', 'tool': 'synthetic', 'arguments': {}}
        for result in ({'isError': True}, {'timed_out': True}, {'exit_code': 9},
                       {'isError': False, 'timed_out': False, 'exit_code': 0},
                       {'content': {'isError': True}, 'note': 'isError is quoted source text'}):
            with self.subTest(result=result), patch.object(native, 'plugin_call', return_value=copy.deepcopy(result)):
                direct = native.call('plugin_call', args)
                wrapped = native.call('toolbox_call', {'tool': 'plugin_call', 'arguments': args})
            failed = lambda value: bool(value.get('timed_out') or value.get('exit_code', 0) != 0 or value.get('isError'))
            self.assertEqual(failed(wrapped), failed(direct))
            self.assertEqual(wrapped['result'], direct)
            for field in ('isError', 'timed_out', 'exit_code'):
                self.assertEqual(field in wrapped, field in direct)

    def test_distinct_inner_failures_do_not_share_a_retry_budget(self):
        names = ['document_read', 'table_info', 'web_read', 'papers_search', 'paper_lookup']
        with patch.object(work_plugins.PluginRuntime, 'call', side_effect=native_tools.ToolError('synthetic', 'Source unavailable')):
            error, events, receipts = self.run_calls([self.call(i, name, {}) for i, name in enumerate(names)])
        self.assertIsNone(error)
        self.assertEqual(len(receipts), 5)
        self.assertEqual([row['result']['ok'] for row in receipts], [False] * 5)
        self.assertEqual(events[-1]['type'], 'result')

    def test_changed_arguments_execute_every_call_in_all_five_batches(self):
        batches = [[self.call(b * 10 + i, 'document_read', {'path': f'{b}-{i}'}) for i in range(2)] for b in range(5)]
        with patch.object(work_plugins.PluginRuntime, 'call', side_effect=native_tools.ToolError('synthetic', 'Source unavailable')) as execute:
            error, events, receipts = self.run_calls(*batches)
        self.assertIsNone(error)
        self.assertEqual(execute.call_count, 10)
        self.assertEqual([row['call_id'] for row in receipts], [call['id'] for batch in batches for call in batch])
        self.assertEqual([row['result']['error']['code'] for row in receipts], ['synthetic'] * 10)
        self.assertEqual([row['result']['ok'] for row in receipts], [False] * 10)
        self.assertEqual(len(self.model_inputs), 6)
        self.assertEqual(events[-1]['type'], 'result')
        self.assertFalse(any(event.get('phase') == 'repeat_tool_reminder' for event in events))

    def test_one_batch_of_changed_arguments_does_not_stop(self):
        with patch.object(work_plugins.PluginRuntime, 'call', side_effect=native_tools.ToolError('synthetic', 'Source unavailable')):
            error, _, receipts = self.run_calls([self.call(i, 'document_read', {'path': str(i)}) for i in range(5)])
        self.assertIsNone(error)
        self.assertEqual(len(receipts), 5)

    def test_invented_tool_names_stay_errors_and_do_not_cancel_remaining_calls(self):
        batches = [[self.call(b * 10 + i, 'invented_' + str(b * 10 + i), {}) for i in range(2)] for b in range(5)]
        error, events, receipts = self.run_calls(*batches)
        self.assertIsNone(error)
        self.assertEqual([row['call_id'] for row in receipts], [call['id'] for batch in batches for call in batch])
        self.assertEqual([row['result']['error']['code'] for row in receipts], ['toolbox_unknown'] * 10)
        self.assertEqual([row['result']['ok'] for row in receipts], [False] * 10)
        self.assertEqual(events[-1]['type'], 'result')

    def test_advisory_repetition_does_not_remove_the_overall_step_limit(self):
        self.request['max_steps'] = 4
        batches = [[self.call(i)] for i in range(5)]
        output = {'isError': True, 'content': [{'type': 'text', 'text': 'Synthetic MCP failure'}]}
        with patch.object(native_tools.NativeTools, 'plugin_call', return_value=output) as execute:
            error, events, receipts = self.run_calls(*batches)
        self.assertEqual(error.code, 'step_limit')
        self.assertEqual(execute.call_count, 4)
        self.assertEqual(len(self.model_inputs), 4)
        self.assertEqual([row['call_id'] for row in receipts], ['call-' + str(i) for i in range(4)])
        self.assertEqual([row['result']['ok'] for row in receipts], [False] * 4)
        self.assertEqual(json.loads(self.model_inputs[3][-1]['content'])['host_context']['repeat_tool_reminder']['count'], 3)
        self.assertFalse(any(event['type'] == 'result' for event in events))

    def test_invalid_envelopes_cannot_claim_a_neutral_tool_identity(self):
        tools = self.tools()
        for args in ({'tool': 'report_progress', 'arguments': {}},
                     {'tool': 'document_read', 'arguments': {}, 'unknown': True},
                     {'tool': 'document_read', 'arguments': 'bad'},
                     {'tool': ['document_read'], 'arguments': {}}, None):
            with self.subTest(args=args):
                self.assertEqual(tools.failure_identity('toolbox_call', args), ('toolbox_call', args))


if __name__ == '__main__':
    unittest.main()
