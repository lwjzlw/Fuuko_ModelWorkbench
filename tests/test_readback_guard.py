"""Checkpoint/readback thrash guard (2026-12-06 GPT-6.2 loop regression).

Two sessions re-read the same receipts after every context checkpoint until
the raw archive limit (71 checkpoints, 424 readbacks in one turn). These
synthetic tests pin the per-run allowance, its refusal path and the worker
stop that now ends such a loop before another model request.
"""
import contextlib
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
import native_tools
import readback_guard
import worker
from context_checkpoint import build_checkpoint
from store import Store


class ReadbackGuardUnitTests(unittest.TestCase):
    def test_counts_one_location_and_refuses_the_third_full_read(self):
        guard = readback_guard.ReadbackGuard()
        location = {'message_id': 'a' * 32, 'call_id': 'c1', 'offset': 0, 'limit': 4000}
        self.assertEqual(guard.admit('read', location), (1, None))
        # limit and expected_sha256 never make a new location.
        self.assertEqual(guard.admit('read', {**location, 'limit': 16000, 'expected_sha256': 'f' * 64}), (2, None))
        count, refusal = guard.admit('read', {**location, 'limit': 9000})
        self.assertEqual(count, 3)
        self.assertIn('未返回正文', refusal)
        self.assertIn('history_evidence_find', refusal)
        self.assertEqual(guard.refusals, 1)
        # Pagination, other receipts and linked chats are separate locations.
        self.assertEqual(guard.admit('read', {**location, 'offset': 16000}), (1, None))
        self.assertEqual(guard.admit('read', {**location, 'call_id': 'c2'}), (1, None))
        self.assertEqual(guard.admit('read', {**location, 'source_chat_id': 'b' * 32}), (1, None))
        self.assertEqual(guard.refusals, 1)

    def test_identical_search_is_refused_but_a_new_query_is_not(self):
        guard = readback_guard.ReadbackGuard()
        search = {'message_id': 'a' * 32, 'query': 'Status'}
        self.assertEqual(guard.admit('find', search), (1, None))
        self.assertEqual(guard.admit('find', {**search, 'query': '  status '}), (2, None))
        count, refusal = guard.admit('find', {**search, 'query': 'STATUS'})
        self.assertEqual((count, guard.refusals), (3, 1))
        self.assertIn('关键词', refusal)
        self.assertEqual(guard.admit('find', {**search, 'query': 'exit_code'}), (1, None))
        # Searches never consume the complete-read allowance.
        self.assertEqual(guard.admit('read', {'message_id': 'a' * 32}), (1, None))

    def test_checkpoint_notice_states_the_rule(self):
        notice = readback_guard.READ_NOTICE
        self.assertIn('最多完整回读 2 次', notice)
        self.assertIn('todo_write', notice)


class ReadbackGuardIntegrationTests(unittest.TestCase):
    MARKER = 'EARLIER_RECEIPT_BODY_7731'

    def setUp(self):
        work = ROOT / 'work' / 'readback-guard-20261206'
        work.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='readback-guard-synthetic-', dir=work)
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.workspace = root / 'project'; self.workspace.mkdir()
        self.data = root / 'data'; self.store = Store(self.data)
        self.project = self.store.add_project('Synthetic readback guard', self.workspace)
        self.chat = self.store.create_chat(self.project['id'], 'fixture', 'model')['id']
        self.message('user', 'Check the relay sources')
        self.earlier = self.message('assistant', 'Earlier report')
        self.store.save_tools(self.earlier['id'], [{'name': 'run_command', 'arguments': {'script': 'probe'},
            'call_id': 'probe1', 'status': 'complete', 'result': 'prefix ' + self.MARKER + ' suffix ' + 'x' * 3000}])
        self.user = self.message('user', 'Retry and finish')
        self.assistant = self.message('assistant', '', status='pending')
        self.request = worker.checked_request({
            'provider': 'fixture', 'model': 'model', 'workspace': str(self.workspace),
            'data_dir': str(self.data), 'project_id': self.project['id'], 'chat_id': self.chat,
            'source_message_id': self.user['id'], 'assistant_message_id': self.assistant['id'],
            'run_id': 'synthetic-readback-guard', 'system': '', 'mode': 'read',
            'messages': [{'role': 'user', 'content': self.user['content']}],
        })

    def message(self, role, content, *, status='complete'):
        return self.store.add_message(self.chat, role, content, provider='fixture', model='model', status=status)

    def tools(self):
        tools = native_tools.NativeTools(self.request)
        self.addCleanup(tools.close)
        return tools

    def test_second_read_carries_notice_and_third_returns_no_body(self):
        tools = self.tools()
        location = {'message_id': self.earlier['id'], 'call_id': 'probe1'}
        first = tools.call('history_evidence', location)
        self.assertIn(self.MARKER, first['content'])
        self.assertNotIn('readback_notice', first)
        second = tools.call('history_evidence', {**location, 'limit': 16000})
        self.assertEqual(second['content'], first['content'])
        self.assertEqual(second['readback_notice'], readback_guard.ADAPTIVE_NOTICE)
        with self.assertRaises(native_tools.ToolError) as caught:
            tools.call('history_evidence', location)
        self.assertEqual(caught.exception.code, 'readback_repeat')
        self.assertNotIn(self.MARKER, caught.exception.message)
        self.assertEqual(tools.readback_guard.refusals, 1)
        # Narrower routes to the same evidence stay open.
        found = tools.call('history_evidence_find', {**location, 'query': self.MARKER})
        self.assertEqual(found['match_count'], 1)
        page = tools.call('history_evidence', {**location, 'offset': 7})
        self.assertTrue(page['content'].startswith(self.MARKER))

    def test_advisory_keeps_original_body_and_does_not_stop(self):
        self.request['native_harness'] = {'readback':'advisory'}
        tools = self.tools()
        for i in range(8):
            value = tools.call('history_evidence', {'message_id':self.earlier['id'],'call_id':'probe1'})
            self.assertIn(self.MARKER, value['content'])
            if i:
                self.assertEqual(value['readback_notice'], readback_guard.ADVISORY_NOTICE)
        self.assertEqual(tools.readback_guard.refusals,0)

    def test_recover_user_choice_with_question_and_ordered_options(self):
        self.store.save_tools(self.earlier['id'],[
            {'name':'ask_user','call_id':'q1','status':'complete',
             'arguments':{'question':'格式？','options':['CSV','JSON']},
             'result':{'answer':'第二项','from':'user'}}])
        value = self.tools().call('history_evidence', {'message_id':self.earlier['id'],'call_id':'q1'})
        self.assertIn('第二项',value['content'])
        self.assertIn('格式？',value['question_context'])
        self.assertLess(value['question_context'].index('CSV'),value['question_context'].index('JSON'))

    def test_failed_reads_are_not_counted(self):
        tools = self.tools()
        for _ in range(4):
            with self.assertRaises(native_tools.ToolError) as caught:
                tools.call('history_evidence', {'message_id': 'f' * 32, 'call_id': 'missing'})
            self.assertNotEqual(caught.exception.code, 'readback_repeat')
        self.assertEqual(tools.readback_guard.refusals, 0)

    def test_worker_stops_a_readback_loop_before_another_request(self):
        test, seen = self, {'steps': 0, 'payloads': []}

        class Session:
            def __init__(self, **kwargs):
                pass

            def step(self, tool_results=None, **kwargs):
                seen['steps'] += 1
                if tool_results:
                    seen['payloads'].append(json.loads(tool_results[0]['content']))
                return {'calls': [{'id': 'readback%d' % seen['steps'], 'name': 'history_evidence',
                                   'arguments': {'message_id': test.earlier['id'], 'call_id': 'probe1'}}]}

        output = io.StringIO()
        with patch.object(worker.transport, 'configure'), contextlib.redirect_stdout(output):
            with self.assertRaises(native_tools.ToolError) as caught:
                worker.run(self.request, session_factory=Session, tools_factory=native_tools.NativeTools)
        self.assertEqual(caught.exception.code, 'readback_loop')
        self.assertIn('未标记成功', caught.exception.message)
        # Reads 1-2 succeed, reads 3-5 are refused; no sixth model request.
        self.assertEqual(seen['steps'], 5)
        self.assertEqual([payload['ok'] for payload in seen['payloads']], [True, True, False, False])
        self.assertEqual(seen['payloads'][2]['error']['code'], 'readback_repeat')
        events = [json.loads(line) for line in output.getvalue().splitlines() if line.strip()]
        guard_events = [event for event in events if event.get('phase') == 'readback_guard']
        self.assertEqual(len(guard_events), 2)
        # Every refused call still has a durable error receipt.
        receipts = {item['call_id']: item for item in Store(self.data).get_chat(self.chat)['messages'][-1]['tools']}
        self.assertEqual(receipts['readback5']['status'], 'error')

    def test_checkpoint_material_explains_the_allowance(self):
        trace = [
            {'type': 'function_call', 'id': 'fc1', 'call_id': 'c1', 'name': 'read_file', 'arguments': '{}'},
            {'type': 'function_call_output', 'call_id': 'c1', 'output': json.dumps({
                'ok': True, 'result': 'body', 'evidence': {'message_id': 'a' * 32, 'call_id': 'c1'}})},
        ]
        row = build_checkpoint([], trace, 'responses', max_chars=18000)[0]
        material = json.loads(row['content'][0]['text'])
        self.assertNotIn('每轮最多完整回读 2 次', material['notice'])
        self.assertIn('只取当前步骤必需的片段', material['notice'])
        self.assertIn('todo_write', material['notice'])


if __name__ == '__main__':
    unittest.main()
