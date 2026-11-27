"""Synthetic integration tests for task-state tools and durable in-turn receipts."""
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
import providers
import request_budget
from harness_eval import SyntheticTokenWindow
import worker
from store import Store


class HarnessStateToolTests(unittest.TestCase):
    def setUp(self):
        work = ROOT / 'work' / 'harness-v1-20261019' / 'context'
        work.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='state-tools-synthetic-', dir=work)
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.workspace = root / 'project'; self.workspace.mkdir()
        self.data = root / 'data'; self.store = Store(self.data)
        self.project = self.store.add_project('Synthetic state integration', self.workspace)
        self.chat = self.store.create_chat(self.project['id'], 'fixture', 'model')['id']
        self.user = self.message('user', 'Preserve original source files and finish the synthetic report')
        self.assistant = self.message('assistant', '', status='pending')
        self.request = worker.checked_request({
            'provider': 'fixture', 'model': 'model', 'workspace': str(self.workspace),
            'data_dir': str(self.data), 'project_id': self.project['id'], 'chat_id': self.chat,
            'source_message_id': self.user['id'], 'assistant_message_id': self.assistant['id'],
            'run_id': 'synthetic-state-tools', 'system': '', 'mode': 'read',
            'messages': [{'role': 'user', 'content': self.user['content']}],
        })

    def message(self, role, content, *, chat=None, provider='fixture', model='model', status='complete'):
        return self.store.add_message(chat or self.chat, role, content, provider=provider, model=model, status=status)

    def tools(self, **changes):
        tools = native_tools.NativeTools({**self.request, **changes})
        self.addCleanup(tools.close)
        return tools

    def test_schema_and_calls_cover_read_update_evidence_and_revisions(self):
        tools = self.tools()
        schemas = {item['name']: item['parameters'] for item in tools.schemas}
        schemas.update({name: item[1]['parameters'] for name, item in tools.toolbox.entries.items()})
        for name in ('task_state_read', 'task_state_update', 'history_evidence', 'history_evidence_find'):
            self.assertIn(name, schemas)
            self.assertIs(schemas[name]['additionalProperties'], False)
        self.assertEqual(schemas['task_state_update']['required'], ['state', 'expected_revision'])
        # The wire contract and Store agree on allowed state fields.
        state_schema = schemas['task_state_update']['properties']['state']
        fields = ('goal', 'constraints', 'decisions', 'completed', 'next_steps', 'artifacts')
        self.assertEqual(set(state_schema['properties']), set(fields))
        self.assertIs(state_schema['additionalProperties'], False)
        for field in fields:
            self.assertEqual(state_schema['properties'][field]['items']['required'], ['text', 'sources'])
        with self.assertRaises(Exception):
            tools.call('task_state_update', {'state': {'unknown_field': []}, 'expected_revision': 0})
        self.assertEqual(tools.call('task_state_read', {})['revision'], 0)
        state = {'goal': [{'text': 'Finish the synthetic report', 'sources': [
            {'message_id': self.user['id'], 'quote': 'finish the synthetic report'}]}]}
        result = tools.call('task_state_update', {'state': state, 'expected_revision': 0})
        self.assertEqual(result['revision'], 1)
        self.assertEqual(tools.call('task_state_read', {})['goal'], result['goal'])
        page = tools.call('history_evidence', {'message_id': self.user['id'], 'offset': 0, 'limit': 12})
        self.assertEqual(page['content'], self.user['content'][:12])
        self.assertEqual(page['next_offset'], 12)
        for arguments in ({'state': state}, {'state': state, 'expected_revision': True},
                          {'state': state, 'expected_revision': 0}, {'state': state, 'expected_revision': 1, 'extra': True}):
            with self.subTest(arguments=list(arguments)), self.assertRaises(native_tools.ToolError):
                tools.call('task_state_update', arguments)
        forged = {'goal': [{'text': 'Fabricated claim', 'sources': [
            {'message_id': self.user['id'], 'quote': 'THIS_QUOTE_NEVER_OCCURRED'}]}]}
        with self.assertRaises(native_tools.ToolError):
            tools.call('task_state_update', {'state': forged, 'expected_revision': 1})
        self.assertEqual(tools.call('task_state_read', {})['revision'], 1)

    def test_task_tools_available_in_bound_chat_modes_and_hidden_without_chat(self):
        required = {'task_state_read', 'task_state_update', 'history_evidence', 'history_evidence_find'}
        for mode in ('full', 'read', 'chat'):
            with self.subTest(mode=mode):
                tools = self.tools(mode=mode)
                self.assertTrue(required <= ({item['name'] for item in tools.schemas} | set(tools.toolbox.entries)))
        unbound = self.tools(chat_id='', assistant_message_id='', source_message_id='')
        self.assertFalse(required & {item['name'] for item in unbound.schemas})
        with self.assertRaises(native_tools.ToolError): unbound.call('task_state_read', {})
        with self.assertRaises(native_tools.ToolError):
            unbound.call('history_evidence_find', {'message_id': self.user['id'], 'query': 'source'})

    def test_find_tool_roundtrip_and_changed_source_guard(self):
        tools = self.tools(mode='chat')
        result = tools.call('history_evidence_find', {'message_id': self.user['id'], 'query': 'SOURCE'})
        hit = result['matches'][0]
        page = tools.call('history_evidence', hit['read_arguments'])
        self.assertEqual(page['content'], hit['content'])
        self.assertEqual(page['source_sha256'], result['source_sha256'])
        self.assertIn('history_evidence_find', worker.system_prompt(self.request, tools))
        for name in ('history_evidence', 'history_evidence_find'):
            arguments = {'message_id': self.user['id'], 'expected_sha256': '0'*64}
            if name.endswith('_find'): arguments['query'] = 'source'
            with self.subTest(name=name), self.assertRaises(native_tools.ToolError) as caught:
                tools.call(name, arguments)
            self.assertEqual(caught.exception.code, 'validation')
        for invalid in ({'query': ''}, {'query': 'source', 'offset': True},
                        {'query': 'source', 'max_matches': 11}, {'query': 'source', 'extra': 1}):
            with self.subTest(invalid=invalid), self.assertRaises(native_tools.ToolError):
                tools.call('history_evidence_find', {'message_id': self.user['id'], **invalid})

    def test_assistant_receipt_identity_rejects_wrong_chat_source_model_role_and_status(self):
        other_chat = self.store.create_chat(self.project['id'], 'fixture', 'model')['id']
        candidates = {
            'wrong_chat': self.message('assistant', '', chat=other_chat, status='pending'),
            'wrong_provider': self.message('assistant', '', provider='other', status='pending'),
            'wrong_model': self.message('assistant', '', model='other', status='pending'),
            'wrong_role': self.user,
            'already_complete': self.message('assistant', 'done'),
            'streaming_instead_of_pending': self.message('assistant', 'partial', status='streaming'),
        }
        for reason, message in candidates.items():
            with self.subTest(reason=reason), self.assertRaises(native_tools.ToolError) as caught:
                self.tools(assistant_message_id=message['id'])
            self.assertEqual(caught.exception.code, 'context')

    def test_assistant_receipt_identity_requires_a_bound_chat(self):
        with self.assertRaises(native_tools.ToolError) as caught:
            self.tools(chat_id='')
        self.assertEqual(caught.exception.code, 'context')

    def test_worker_commits_current_receipt_before_state_citation_and_pages_after_return(self):
        marker = 'RECEIPT_CONFIRMED_ORIGINAL_FILE'
        contents = marker + '\n' + 'x' * 26000 + '\nEVIDENCE_TAIL'
        (self.workspace / 'source.txt').write_bytes(contents.encode('utf-8'))
        test = self; seen = {}

        class Session:
            def __init__(self, **kwargs):
                self.step_number = 0
                seen['system'] = kwargs['system']
                seen['messages'] = kwargs['messages']
                seen['tools'] = {item['name'] for item in kwargs['tools']}

            def step(self, tool_results=None):
                self.step_number += 1
                if self.step_number == 1:
                    return {'calls': [{'id': 'read1', 'name': 'read_file', 'arguments': {'path': 'source.txt'}}]}
                payload = json.loads(tool_results[0]['content'])
                if self.step_number == 2:
                    test.assertIs(payload['ok'], True)
                    test.assertEqual(payload['evidence'], {'message_id': test.assistant['id'], 'call_id': 'read1'})
                    test.assertFalse(payload['result']['truncated'])
                    test.assertIsNone(payload['result']['next_offset'])
                    test.assertEqual(payload['result']['content'], contents)
                    test.assertLess(len(tool_results[0]['content']), native_tools.READ_PAGE_CHARS + 1000)
                    test.assertNotIn('full_result_evidence', payload)
                    durable = test.store.get_history_evidence(test.chat, 'fixture', 'model', test.assistant['id'], 'read1')
                    test.assertIn(marker, durable['content'])
                    return {'calls': [{'id': 'state1', 'name': 'toolbox_call', 'arguments': {'tool': 'task_state_update', 'arguments': {
                        'state': {'completed': [{'text': 'Read the original file', 'sources': [
                            {'message_id': test.assistant['id'], 'call_id': 'read1', 'quote': marker}]}]},
                        'expected_revision': 0}}}]}
                if self.step_number == 3:
                    test.assertIs(payload['ok'], True)
                    test.assertEqual(payload['result']['result']['revision'], 1)
                    return {'calls': [{'id': 'forged1', 'name': 'toolbox_call', 'arguments': {'tool': 'task_state_update', 'arguments': {
                        'state': {'completed': [{'text': 'Invented source result', 'sources': [
                            {'message_id': test.assistant['id'], 'call_id': 'read1', 'quote': 'FORGED_QUOTE_NEVER_EXISTS'}]}]},
                        'expected_revision': 1}}}]}
                if self.step_number == 4:
                    test.assertIs(payload['ok'], False)
                    test.assertEqual(payload['error']['code'], 'validation')
                    test.assertEqual(test.store.get_task_state(test.chat, 'fixture', 'model')['revision'], 1)
                    return {'calls': [{'id': 'page1', 'name': 'history_evidence', 'arguments': {
                        'message_id': test.assistant['id'], 'call_id': 'read1', 'offset': 20000, 'limit': 16000}}]}
                test.assertIs(payload['ok'], True)
                test.assertIn('EVIDENCE_TAIL', payload['result']['content'])
                seen['final_page'] = payload['result']
                return {'text': 'Finished synthetic integration.', 'calls': []}

        output = io.StringIO()
        with patch.object(worker.transport, 'configure'), contextlib.redirect_stdout(output):
            code = worker.run(self.request, session_factory=Session, tools_factory=native_tools.NativeTools)
        self.assertEqual(code, 0)
        # R13: per-turn ids ride on the latest user message, not the system prompt.
        latest = seen['messages'][-1]['content']
        self.assertIn(self.user['id'], latest)
        self.assertIn(self.assistant['id'], latest)
        self.assertNotIn(self.user['id'], seen['system'])
        self.assertTrue({'history_evidence', 'toolbox_call'} <= seen['tools'])
        self.assertNotIn('task_state_update', seen['tools'])
        events = [json.loads(line) for line in output.getvalue().splitlines() if line.strip()]
        self.assertEqual(events[-1]['type'], 'result')
        self.assertTrue(any(event.get('call_id') == 'forged1' and event.get('status') == 'error' for event in events))
        # Reopen Store to establish durable pagination after the worker closes.
        reopened = Store(self.data); parts = []; offset = 0
        while offset is not None:
            page = reopened.get_history_evidence(self.chat, 'fixture', 'model', self.assistant['id'], 'read1', offset, 16000)
            parts.append(page['content']); offset = page['next_offset']
        saved_payload = json.loads(''.join(parts))
        self.assertEqual(saved_payload['result']['content'], contents)
        self.assertEqual(saved_payload['evidence']['call_id'], 'read1')
        self.assertEqual(reopened.get_task_state(self.chat, 'fixture', 'model')['revision'], 1)

    def test_real_worker_checkpoints_only_after_receipt_commit(self):
        # Isolate checkpoint ordering with an intentionally enlarged test page.
        # Production uses 32K pages, verified separately by test_read_page_delivery.
        content = 'CHECKPOINT_SOURCE_START\n' + 'x'*80000 + '\nCHECKPOINT_SOURCE_END'
        (self.workspace/'large.txt').write_text(content,encoding='utf-8')
        item = providers.normalize({'id':'fixture','label':'Synthetic','protocol':'anthropic',
            'base_url':'https://synthetic.invalid','model':'model','retry_count':0})
        calls = []
        def model(item,path,payload,**kwargs):
            calls.append(payload)
            if len(calls)==1:
                return 'json',{'stop_reason':'tool_use','content':[
                    {'type':'thinking','thinking':'private synthetic reasoning','signature':'synthetic-signature'},
                    {'type':'tool_use','id':'read-large','name':'read_file','input':{'path':'large.txt'}}]}
            durable = self.store.get_history_evidence(self.chat,'fixture','model',self.assistant['id'],'read-large')
            self.assertIn('CHECKPOINT_SOURCE_START',durable['content'])
            self.assertNotIn('synthetic-signature',json.dumps(payload))
            self.assertIn(self.assistant['id'],json.dumps(payload))
            return 'json',{'stop_reason':'end_turn','content':[{'type':'text','text':'Completed once.'}]}
        output = io.StringIO()
        with patch.object(worker.transport.registry,'get_provider',return_value=item), \
             patch.object(worker.transport.registry,'get_key',return_value=''), \
             patch.object(worker.transport,'_request_with_retry',side_effect=model), \
             SyntheticTokenWindow(20000), \
             patch.object(native_tools,'READ_PAGE_CHARS',100000), contextlib.redirect_stdout(output):
            code = worker.run(self.request)
        self.assertEqual(code,0)
        events = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(len(calls),2)
        self.assertEqual(sum(event.get('status')=='complete' and event.get('name')=='read_file' for event in events),1)
        self.assertEqual(sum('context_checkpoint' in event for event in events),1)
        state = next(event['state'] for event in events if event['type']=='native_state')
        self.assertFalse(state['replayable'])
        self.assertIn('x'*80000,json.dumps(state))
        self.assertEqual(events[-1]['type'],'result')


class ToolPayloadRenderingTests(unittest.TestCase):
    def test_escaped_payload_is_bounded_valid_json_and_preserves_evidence(self):
        evidence = {'message_id': 'a' * 32, 'call_id': 'read-visible-receipt'}
        for text in ('\\' * 170000, '"' * 170000, '\x01' * 100000, '\n\t"\\' * 90000):
            with self.subTest(prefix=repr(text[:8])):
                payload = {'ok': True, 'result': {'content': text}, 'evidence': evidence}
                rendered = worker.render_tool_payload(payload)
                self.assertLessEqual(len(rendered), 150000)
                result = json.loads(rendered)
                self.assertIs(result['truncated'], True)
                self.assertEqual(result['evidence'], evidence)
                self.assertIs(result['ok'], True)

    def test_small_payload_is_unchanged(self):
        value = {'ok': False, 'error': {'code': 'fixture', 'message': 'synthetic error'},
                 'evidence': {'message_id': 'b' * 32, 'call_id': 'c1'}}
        self.assertEqual(json.loads(worker.render_tool_payload(value)), value)


if __name__ == '__main__': unittest.main(verbosity=2)
