"""Regression for models returning file_path to the canonical read_file(path)."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import native_tools
import providers
import store
import transport
import worker
from test_harness_transport import record, reply


class ReadFileArgumentsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='read-arguments-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / 'project'
        self.project.mkdir()
        self.data = self.root / 'data'
        self.store = store.Store(self.data)
        project = self.store.add_project('Fixture', str(self.project))
        self.chat = self.store.create_chat(project['id'], 'fixture', 'fixture-model')
        user = self.store.add_message(self.chat['id'], 'user', 'Read the synthetic file.')
        self.request = worker.checked_request({
            'provider': 'fixture', 'model': 'fixture-model', 'project_id': project['id'],
            'chat_id': self.chat['id'], 'source_message_id': user['id'],
            'workspace': str(self.project), 'data_dir': str(self.data),
            'run_id': 'read-alias-regression', 'mode': 'full',
            'messages': [{'role': 'user', 'content': user['content']}],
        })
        self.tools = self.make_tools()
        self.contents = 'READ_ALIAS_CONFIRMED\n中文原文\nlast line\n'
        (self.project / 'synthetic.txt').write_bytes(self.contents.encode('utf-8'))

    def make_tools(self, **changes):
        tools = native_tools.NativeTools({**self.request, **changes})
        self.addCleanup(tools.close)
        return tools

    def assert_error(self, arguments, code, tools=None, name='read_file'):
        with self.assertRaises(native_tools.ToolError) as caught:
            (tools or self.tools).call(name, arguments)
        self.assertEqual(caught.exception.code, code)
        return caught.exception

    def test_file_path_reads_same_page_without_mutating_input(self):
        arguments = {'file_path': 'synthetic.txt', 'offset': 2, 'max_bytes': 24}
        before = copy.deepcopy(arguments)
        expected = self.tools.call('read_file', {'path': 'synthetic.txt', 'offset': 2, 'max_bytes': 24})
        self.assertEqual(self.tools.call('read_file', arguments), expected)
        self.assertEqual(arguments, before)

    def test_matching_alias_and_canonical_path_are_unambiguous(self):
        arguments = {'path': 'synthetic.txt', 'file_path': 'synthetic.txt'}
        self.assertEqual(self.tools.call('read_file', arguments)['content'], self.contents)
        self.assertEqual(len(arguments), 2)

    def test_conflicting_paths_are_rejected_before_file_access(self):
        with mock.patch.object(self.tools, 'path') as resolve:
            error = self.assert_error({'path': 'synthetic.txt', 'file_path': 'different.txt'}, 'arguments')
        resolve.assert_not_called()
        self.assertIn('file_path', error.message)
        self.assertIn('path', error.message)
        self.assertNotIn('different.txt', error.message)

    def test_alias_keeps_type_validation(self):
        for value in (None, 123, True, [], {'path': 'synthetic.txt'}):
            with self.subTest(value=value):
                error = self.assert_error({'file_path': value}, 'arguments')
                self.assertIn('path', error.message)

    def test_unknown_and_missing_fields_give_canonical_argument_help(self):
        for arguments in ({}, {'filename': 'synthetic.txt'},
                          {'file_path': 'synthetic.txt', 'limit': 10}):
            with self.subTest(arguments=arguments):
                error = self.assert_error(arguments, 'arguments')
                self.assertIn('path', error.message)
                self.assertIn('offset', error.message)
                self.assertIn('max_bytes', error.message)

    def test_alias_keeps_scope_credentials_managed_data_and_mode_checks(self):
        reader = self.make_tools(mode='read')
        (self.root / 'outside.txt').write_text('outside fixture', encoding='utf-8')
        self.assert_error({'file_path': '../outside.txt'}, 'scope', reader)
        for tools in (reader, self.tools, self.make_tools(elevated=True)):
            with self.subTest(mode=tools.mode, elevated=tools.elevated):
                self.assert_error({'file_path': '.env'}, 'credential_path', tools)
        self.assert_error({'file_path': str(self.data / 'fixture.txt')}, 'managed_data')
        self.assert_error({'file_path': 'synthetic.txt'}, 'tool_not_allowed', self.make_tools(mode='chat'))
        self.assert_error({'file_path': 'missing.txt'}, 'not_found')

    def test_alias_does_not_relax_other_tools_or_advertised_schema(self):
        self.assert_error({'file_path': 'new.txt', 'content': 'fixture'}, 'arguments', name='write_file')
        self.assertFalse((self.project / 'new.txt').exists())
        spec = next(s for s in self.tools.schemas if s['name'] == 'read_file')['parameters']
        self.assertEqual(spec['required'], ['path'])
        self.assertNotIn('file_path', spec['properties'])
        self.assertIs(spec['additionalProperties'], False)

    def test_three_protocol_worker_round_trips_persist_original_arguments(self):
        for protocol in ('anthropic', 'responses', 'chat_completions'):
            with self.subTest(protocol=protocol):
                assistant = self.store.add_message(self.chat['id'], 'assistant', '',
                                                  'fixture', 'fixture-model', 'pending')
                request = {**self.request, 'assistant_message_id': assistant['id']}
                tool_reply = reply(protocol, True)
                arguments = {'file_path': 'synthetic.txt'}
                if protocol == 'anthropic':
                    next(x for x in tool_reply['content'] if x['type'] == 'tool_use')['input'] = arguments
                elif protocol == 'responses':
                    next(x for x in tool_reply['output'] if x['type'] == 'function_call')['arguments'] = json.dumps(arguments)
                else:
                    tool_reply['choices'][0]['message']['tool_calls'][0]['function']['arguments'] = json.dumps(arguments)
                requests = []
                def response(item, path, payload, **kwargs):
                    requests.append(copy.deepcopy(payload))
                    if len(requests) == 1:
                        return 'json', tool_reply
                    self.assertEqual(len(requests), 2, 'A successful read must not be retried.')
                    evidence = self.store.get_history_evidence(
                        self.chat['id'], 'fixture', 'fixture-model', assistant['id'], 'call-1')
                    self.assertIn('READ_ALIAS_CONFIRMED', evidence['content'])
                    return 'json', reply(protocol)
                events = []
                with mock.patch.object(worker.transport, 'configure'), \
                     mock.patch.object(providers, 'get_provider', return_value=record(protocol)), \
                     mock.patch.object(providers, 'get_key', return_value=''), \
                     mock.patch.object(transport, '_request_with_retry', side_effect=response), \
                     mock.patch.object(worker, 'emit', side_effect=lambda kind, **v: events.append({'type': kind, **v})):
                    self.assertEqual(worker.run(request), 0)
                self.assertEqual(len(requests), 2)
                rows = next(m for m in self.store.get_chat(self.chat['id'])['messages'] if m['id'] == assistant['id'])['tools']
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]['arguments'], arguments)
                self.assertIs(rows[0]['result']['ok'], True)
                self.assertEqual(rows[0]['result']['result']['content'], self.contents)
                self.assertEqual(sum(e['type'] == 'result' for e in events), 1)


if __name__ == '__main__':
    unittest.main()
