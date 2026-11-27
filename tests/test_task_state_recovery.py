"""Offline task-state recovery: real receipts and Store, no provider requests."""
import contextlib
import copy
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import memory_settings
import native_tools
import providers
import transport
import worker
from context_state import STATE_FIELDS
from store import Store


class TaskStateRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-state-recovery-')
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.workspace = root / 'project'
        self.workspace.mkdir()
        self.store = Store(root / 'data')
        project = self.store.add_project('Synthetic state recovery', self.workspace)
        self.chat = self.store.create_chat(project['id'], 'fixture', 'model')['id']
        memory_settings.update(self.store.data_dir, {'auto_enabled': False, 'semantic_enabled': False})
        recall = patch('long_memory.LongMemory.recall', return_value=[])
        recall.start()
        self.addCleanup(recall.stop)
        self.user = self.store.add_message(self.chat, 'user', 'Read the source and preserve original files',
                                          provider='fixture', model='model')
        self.answer = self.store.add_message(self.chat, 'assistant', '', status='pending',
                                            provider='fixture', model='model')
        self.request = worker.checked_request({
            'provider': 'fixture', 'model': 'model', 'workspace': str(self.workspace),
            'data_dir': str(self.store.data_dir), 'project_id': project['id'], 'chat_id': self.chat,
            'source_message_id': self.user['id'], 'assistant_message_id': self.answer['id'],
            'run_id': 'synthetic-state-recovery', 'system': '', 'mode': 'full',
            'messages': [{'role': 'user', 'content': self.user['content']}],
        })
        self.tools = native_tools.NativeTools(self.request)
        self.addCleanup(self.tools.close)
        self.state = {key: [] for key in STATE_FIELDS}
        self.state['constraints'] = [{'text': 'Preserve files', 'sources': [{
            'message_id': self.user['id'], 'quote': 'preserve original files'}]}]
        self.saved = self.tools.call('task_state_update', {'state': self.state, 'expected_revision': 0})
        self.marker = 'SYNTHETIC_SOURCE_READ_CONFIRMED'
        self.evidence = {'message_id': self.answer['id'], 'call_id': 'original-read'}
        self.tools.record_tool_receipt('read_file', {'path': 'source.txt'}, {
            'ok': True, 'result': {'content': self.marker}, 'evidence': self.evidence}, self.evidence['call_id'])

    def merged(self, source):
        result = {key: copy.deepcopy(self.saved[key]) for key in STATE_FIELDS}
        result['completed'] = [{'text': 'Read source', 'sources': [source]}]
        return result

    def source(self):
        return {**self.evidence, 'quote': self.marker}

    def error(self, state, revision=1, first=True):
        with self.assertRaises(native_tools.ToolError) as caught:
            self.tools.call('task_state_update', {'state': state, 'expected_revision': revision})
        self.assertEqual(caught.exception.code, 'validation')
        self.assertIn('尚未确认保存', caught.exception.message)
        self.assertIn('不要自行递增 expected_revision', caught.exception.message)
        self.assertIn('不影响主线', caught.exception.message)
        if not first:
            self.assertIn('本轮不再接受保存', caught.exception.message)
            return caught.exception.message
        self.assertIn('task_state_read', caught.exception.message)
        self.assertIn('外层 evidence', caught.exception.message)
        self.assertIn('不要为修引用重复业务工具', caught.exception.message)
        return caught.exception.message

    def test_repeated_failures_stop_further_saves_without_error(self):
        source = self.source(); source.pop('call_id')
        self.error(self.merged(source))
        self.error(self.merged(source), first=False)
        skipped = self.tools.call('task_state_update', {'state': self.merged(self.source()), 'expected_revision': 1})
        self.assertFalse(skipped['saved'])
        self.assertTrue(skipped['skipped'])
        self.assertIn('不要再修引用', skipped['note'])
        self.assertEqual(self.tools.task_state_read(), self.saved)

    def test_success_resets_failure_streak(self):
        source = self.source(); source.pop('call_id')
        self.error(self.merged(source))
        result = self.tools.call('task_state_update', {'state': self.merged(self.source()), 'expected_revision': 1})
        self.assertEqual(result['revision'], 2)
        self.error(self.merged(source), revision=2)

    def test_missing_call_id_remains_rejected_without_clearing_or_advancing_state(self):
        source = self.source()
        source.pop('call_id')
        message = self.error(self.merged(source))
        self.assertIn('completed[0].sources[0]', message)
        self.assertIn('补上 call_id', message)
        self.assertEqual(self.tools.task_state_read(), self.saved)

    def test_forged_quote_remains_rejected_without_clearing_or_advancing_state(self):
        message = self.error(self.merged({**self.source(), 'quote': 'FORGED_SOURCE_NEVER_OCCURRED'}))
        self.assertIn('出处原文不在', message)
        self.assertEqual(self.tools.task_state_read(), self.saved)

    def test_stale_revision_never_overwrites_newer_state(self):
        current = self.tools.call('task_state_update', {'state': self.state, 'expected_revision': 1})
        message = self.error(self.merged(self.source()), revision=1)
        self.assertIn('任务状态已更新', message)
        self.assertEqual(self.tools.task_state_read(), current)
        self.assertEqual(current['revision'], 2)

    def test_existing_outer_evidence_saves_valid_state_and_preserves_merged_fields(self):
        result = self.tools.call('task_state_update', {'state': self.merged(self.source()), 'expected_revision': 1})
        self.assertEqual(result['revision'], 2)
        self.assertEqual(result['constraints'], self.saved['constraints'])
        self.assertEqual(result['completed'][0]['sources'][0], self.source())

    def test_original_receipt_still_readable_after_recent_choices_are_displaced(self):
        for index in range(9):
            call_id = 'maintenance-' + str(index)
            self.tools.record_tool_receipt('task_state_read', {}, {
                'ok': True, 'result': self.tools.task_state_read(),
                'evidence': {'message_id': self.answer['id'], 'call_id': call_id}}, call_id)
        source = self.source()
        source.pop('call_id')
        message = self.error(self.merged(source))
        self.assertNotIn('original-read(read_file)', message)
        # Read the existing receipt; no second read_file is necessary.
        page = self.tools.call('history_evidence', self.evidence)
        self.assertIn(self.marker, page['content'])
        result = self.tools.call('task_state_update', {'state': self.merged(self.source()), 'expected_revision': 1})
        self.assertEqual(result['revision'], 2)
        self.assertEqual(sum(item['name'] == 'read_file' for item in self.tools.tool_ledger), 1)

    def test_post_commit_readback_error_does_not_claim_no_write_or_guess_revision(self):
        with patch.object(self.tools.store, 'get_task_state', side_effect=ValueError('synthetic readback failure')):
            message = self.error(self.merged(self.source()))
        self.assertNotIn('未保存', message)
        self.assertNotIn('revision 未变', message)
        actual = self.tools.task_state_read()
        self.assertEqual(actual['revision'], 2)
        self.assertEqual(actual['constraints'], self.saved['constraints'])
        self.assertEqual(actual['completed'][0]['sources'][0], self.source())

    def test_native_argument_rejections_keep_existing_state(self):
        for arguments in ({'state': self.state}, {'state': self.state, 'expected_revision': True},
                          {'state': self.state, 'expected_revision': 1, 'extra': True}):
            with self.subTest(arguments=arguments), self.assertRaises(native_tools.ToolError) as caught:
                self.tools.call('task_state_update', arguments)
            self.assertEqual(caught.exception.code, 'arguments')
            self.assertEqual(self.tools.task_state_read(), self.saved)

    def test_readback_failures_at_limit_remain_unknown_after_actual_commits(self):
        # Each save commits before its readback fails. Reaching the auxiliary
        # retry limit must not turn an unknown outcome into "not saved".
        with patch.object(self.tools.store, 'get_task_state', side_effect=ValueError('synthetic readback failure')):
            first = self.error(self.merged(self.source()), revision=1)
            second = self.error(self.merged(self.source()), revision=2, first=False)
        actual = self.tools.task_state_read()
        self.assertEqual(actual['revision'], 3)
        skipped = self.tools.call('task_state_update', {'state': self.state, 'expected_revision': 3})
        self.assertFalse(skipped['saved'])
        self.assertTrue(skipped['skipped'])
        for message in (first, second, skipped['note']):
            self.assertNotIn('状态未保存', message)
            self.assertIn('尚未确认保存', message)
        self.assertEqual(self.tools.task_state_read(), actual)

    def test_source_rules_survive_all_wire_schemas(self):
        tool = next(row for row in native_tools.SCHEMAS if row['name'] == 'task_state_update')
        for protocol in providers.PROTOCOLS:
            with self.subTest(protocol=protocol):
                item = providers.normalize({'id': 'fixture', 'protocol': protocol,
                    'base_url': 'https://synthetic.invalid', 'model': 'model', 'auth': {'mode': 'none'}})
                with patch.object(providers, 'get_provider', return_value=item):
                    session = transport.AgentSession('fixture', 'model', [{'role': 'user', 'content': 'x'}], tools=[tool])
                _, payload = session._payload(session.history)
                row = payload['tools'][0]
                schema = row['input_schema'] if protocol == 'anthropic' else (row['function'] if protocol == 'chat_completions' else row)['parameters']
                for field in STATE_FIELDS:
                    source = schema['properties']['state']['properties'][field]['items']['properties']['sources']['items']
                    self.assertEqual(source['required'], ['message_id', 'quote'])
                    self.assertIs(source['additionalProperties'], False)
                    descriptions = source['properties']
                    self.assertIn('evidence.message_id', descriptions['message_id']['description'])
                    self.assertIn('evidence.call_id', descriptions['call_id']['description'])
                    self.assertIn('用户原话省略', descriptions['call_id']['description'])
                    self.assertIn('不改写或二次转义', descriptions['quote']['description'])
                self.assertIn('history_evidence.content', tool['description'])

    def test_worker_can_report_verified_work_after_auxiliary_failure_without_extra_tools(self):
        (self.workspace / 'source.txt').write_text(self.marker, encoding='utf-8')
        seen = {'steps': 0}
        test = self
        class Session:
            def __init__(self, **kwargs):
                seen['system'] = kwargs['system']
            def step(self, tool_results=None):
                seen['steps'] += 1
                if seen['steps'] == 1:
                    return {'calls': [{'id': 'read-current', 'name': 'read_file', 'arguments': {'path': 'source.txt'}}]}
                payload = json.loads(tool_results[0]['content'])
                if seen['steps'] == 2:
                    test.assertTrue(payload['ok'])
                    test.assertEqual(payload['result']['content'], test.marker)
                    seen['evidence'] = payload['evidence']
                    bad_source = {'message_id': payload['evidence']['message_id'], 'quote': test.marker}
                    return {'calls': [{'id': 'state-invalid', 'name': 'task_state_update', 'arguments': {
                        'state': test.merged(bad_source), 'expected_revision': 1}}]}
                test.assertEqual(seen['steps'], 3)
                test.assertFalse(payload['ok'])
                test.assertEqual(payload['error']['code'], 'validation')
                test.assertIn('外层 evidence', payload['error']['message'])
                return {'text': 'The source was read. Auxiliary state was not confirmed saved.', 'calls': []}
        output = io.StringIO()
        # No provider transport is configured or called; the fake session controls the response.
        with patch.object(worker.transport, 'configure'), contextlib.redirect_stdout(output):
            code = worker.run(self.request, session_factory=Session, tools_factory=native_tools.NativeTools)
        self.assertEqual(code, 0)
        self.assertEqual(seen['steps'], 3)
        self.assertEqual(self.tools.task_state_read(), self.saved)
        events = [json.loads(line) for line in output.getvalue().splitlines() if line.strip()]
        completed_calls = [event for event in events if event['type'] == 'tool' and event.get('status') in ('complete', 'error')]
        self.assertEqual([row['name'] for row in completed_calls], ['read_file', 'task_state_update'])
        self.assertEqual(events[-1]['type'], 'result')
        self.assertIn('task_state 是辅助记录', seen['system'])
        self.assertIn('除非用户明确要求持久化该状态', seen['system'])
        self.assertIn('不能跳过必要核验', seen['system'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
