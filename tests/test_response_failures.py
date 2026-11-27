"""Empty and filtered responses must be distinguishable without leaking bodies."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import native_tools, providers, store, transport, worker
from test_harness_transport import record, reply


class ResponseFailureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='response-failure-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / 'project'
        self.project.mkdir()
        self.data = self.root / 'data'
        self.store = store.Store(self.data)
        project = self.store.add_project('Fixture', str(self.project))
        chat = self.store.create_chat(project['id'], 'fixture', 'fixture-model')
        user = self.store.add_message(chat['id'], 'user', 'Synthetic task.')
        self.request = worker.checked_request({
            'provider':'fixture', 'model':'fixture-model', 'project_id':project['id'],
            'chat_id':chat['id'], 'source_message_id':user['id'],
            'workspace':str(self.project), 'data_dir':str(self.data),
            'run_id':'failure-regression', 'mode':'full',
            'messages':[{'role':'user','content':user['content']}],
        })

    def check_worker(self, protocol, response, code, phrase):
        events = []
        with mock.patch.object(worker.transport, 'configure'), \
             mock.patch.object(providers, 'get_provider', return_value=record(protocol)), \
             mock.patch.object(providers, 'get_key', return_value=''), \
             mock.patch.object(transport, '_request', return_value=('json',response)) as send, \
             mock.patch.object(native_tools.NativeTools, 'call') as call, \
             mock.patch.object(worker, 'emit', side_effect=lambda kind, **v: events.append({'type':kind, **v})), \
             self.assertRaises(native_tools.ToolError) as caught:
            worker.run(self.request)
        self.assertEqual(caught.exception.code, code)
        self.assertIn(phrase, caught.exception.message)
        self.assertNotIn('可能达到', caught.exception.message)
        self.assertEqual(send.call_count, 1)
        call.assert_not_called()
        self.assertEqual(sum(e['type']=='usage' for e in events), 1)
        self.assertFalse(any(e['type'] in ('result','native_state','tool') for e in events))
        return caught.exception, events

    def test_chat_content_filter_is_not_reported_as_budget(self):
        response = reply('chat_completions', True)
        response['choices'][0]['finish_reason'] = 'content_filter'
        response['choices'][0]['message']['content'] = 'Visible partial response.'
        error, events = self.check_worker('chat_completions',response,'content_filter','内容过滤')
        self.assertIn('content_filter',error.message)
        self.assertTrue(any(e['type']=='text' and 'Visible partial' in e['text'] for e in events))

    def test_anthropic_refusal_is_explicit_without_tools_or_retry(self):
        response = reply('anthropic', True)
        response['stop_reason'] = 'refusal'
        error, _ = self.check_worker('anthropic',response,'refusal','拒绝')
        self.assertIn('不是网络或 TLS 连接失败', error.message)
        self.assertIn('未提供可识别的拒绝类别', error.message)

    def test_anthropic_refusal_categories_reach_error_without_remote_details(self):
        for category in ('cyber', 'bio', 'frontier_llm', 'reasoning_extraction', 'general_harms'):
            with self.subTest(category=category):
                response = reply('anthropic', True)
                response.update(stop_reason='refusal', stop_details={
                    'type':'refusal', 'category':category,
                    'explanation':'PRIVATE-REFUSAL-EXPLANATION',
                    'recommended_model':'PRIVATE-RECOMMENDATION'})
                error, events = self.check_worker('anthropic',response,'refusal',category)
                self.assertIn('不是网络或 TLS 连接失败', error.message)
                self.assertNotIn('PRIVATE-', error.message + json.dumps(events))

    def test_native_refusal_exports_only_validated_category_for_json_and_sse(self):
        response = {'stop_reason':'refusal', 'content':[], 'stop_details':{
            'type':'refusal', 'category':'cyber', 'explanation':'PRIVATE-EXPLANATION',
            'recommended_model':'PRIVATE-RECOMMENDATION'}}
        wire = '\n\n'.join('data: ' + json.dumps(event) for event in (
            {'type':'message_start','message':{'content':[], 'usage':{}}},
            {'type':'message_delta','delta':{
                'stop_reason':'refusal','stop_details':response['stop_details']}},
            {'type':'message_stop'})) + '\n\n'
        for kind, raw in (('json',response), ('sse',wire)):
            with self.subTest(kind=kind), \
                 mock.patch.object(providers,'get_provider',return_value=record('anthropic')), \
                 mock.patch.object(providers,'get_key',return_value=''), \
                 mock.patch.object(transport,'_request',return_value=(kind,raw)):
                session = transport.AgentSession('fixture','fixture-model',self.request['messages'])
                result = session.step()
                self.assertEqual(result['refusal_category'], 'cyber')
                self.assertEqual(result['status'], 'incomplete')
                self.assertEqual(result['calls'], [])
                self.assertNotIn('stop_details', result)
                self.assertNotIn('PRIVATE-', json.dumps(result))

    def test_refusal_details_missing_unknown_or_malformed_are_not_guessed(self):
        for details in (None, {}, [], {'type':'refusal', 'category':None},
                        {'type':'refusal', 'category':'PRIVATE-CATEGORY'},
                        {'type':'refusal', 'category':['cyber']},
                        {'type':'PRIVATE-TYPE', 'category':'cyber'},
                        {'category':'cyber'}):
            with self.subTest(details=details):
                response = reply('anthropic', True)
                response.update(stop_reason='refusal', stop_details=details)
                error, events = self.check_worker('anthropic',response,'refusal','未提供可识别')
                self.assertNotIn('PRIVATE-', error.message + json.dumps(events))
                self.assertNotIn('cyber', error.message)

    def test_refusal_category_ignored_without_anthropic_refusal(self):
        for protocol in ('anthropic', 'responses', 'chat_completions'):
            response = reply(protocol)
            response['stop_details'] = {'type':'refusal', 'category':'cyber'}
            with self.subTest(protocol=protocol), \
                 mock.patch.object(providers,'get_provider',return_value=record(protocol)), \
                 mock.patch.object(providers,'get_key',return_value=''), \
                 mock.patch.object(transport,'_request',return_value=('json',response)):
                session = transport.AgentSession('fixture','fixture-model',self.request['messages'])
                result = session.step()
                self.assertEqual(result['status'], 'complete')
                self.assertNotIn('refusal_category', result)
        for category in ('PRIVATE-CATEGORY', ['cyber']):
            error = worker.incomplete_error('refusal', category)
            self.assertIn('未提供可识别', error.message)
            self.assertNotIn('PRIVATE-', error.message)

    def test_responses_filter_has_the_same_safe_boundary(self):
        response = reply('responses', True)
        response.update(status='incomplete', incomplete_details={'reason':'content_filter'})
        self.check_worker('responses',response,'content_filter','内容过滤')

    def test_output_context_pause_and_unknown_reasons_stay_distinct(self):
        for reason, phrase in [('max_tokens','输出 token 上限'),
                               ('model_context_window_exceeded','上下文窗口上限'),
                               ('pause_turn','暂停'),
                               ('PRIVATE-SECRET-REASON','未说明具体原因')]:
            with self.subTest(reason=reason):
                response = reply('responses', True)
                response.update(status='incomplete', incomplete_details={'reason':reason})
                error, _ = self.check_worker('responses',response,'incomplete',phrase)
                self.assertNotIn('PRIVATE-SECRET',error.message)

    def test_observed_empty_response_keeps_diagnostics_after_bounded_retry(self):
        raw = {'stop_reason':'end_turn','content':[], 'usage':{'output_tokens':1}}
        sent, usage = [], []
        provider = {**record('anthropic'), 'retry_count':3}
        def send(item,path,payload,**kwargs):
            sent.append(copy.deepcopy(payload))
            return 'json', copy.deepcopy(raw)
        with mock.patch.object(providers,'get_provider',return_value=provider), \
             mock.patch.object(providers,'get_key',return_value=''), \
             mock.patch.object(transport,'_sleep'), \
             mock.patch.object(transport,'_request',side_effect=send):
            session = transport.AgentSession('fixture','fixture-model',self.request['messages'],
                usage_listener=lambda raw, protocol: usage.append(raw))
            before = copy.deepcopy(session.history)
            with self.assertRaises(transport.MicuError) as caught:
                session.step()
        self.assertEqual(caught.exception.code,'empty_response')
        self.assertIn('已自动重试 1 次仍为空',caught.exception.message)
        self.assertIn('end_turn',caught.exception.message)
        self.assertIn('返回条目 0',caught.exception.message)
        self.assertNotIn('内容过滤',caught.exception.message)
        self.assertEqual(len(sent),2)
        self.assertEqual(sent[0],sent[1])
        self.assertEqual(session.history,before)
        self.assertFalse(session.finished)
        self.assertEqual(usage,[{'output_tokens':1}]*2)

    def test_empty_diagnostics_never_include_private_response_content(self):
        responses = {
            'anthropic': {'stop_reason':'end_turn','content':[{'type':'thinking','thinking':'PRIVATE-SECRET','signature':'PRIVATE-SECRET'}]},
            'responses': {'status':'completed','output':[{'type':'reasoning','encrypted_content':'PRIVATE-SECRET'}]},
            'chat_completions': {'choices':[{'finish_reason':'stop','message':{'role':'assistant','content':None,'reasoning_content':'PRIVATE-SECRET'}}]},
        }
        for protocol,response in responses.items():
            with self.subTest(protocol=protocol), \
                 mock.patch.object(providers,'get_provider',return_value={**record(protocol),'retry_count':0}), \
                 mock.patch.object(providers,'get_key',return_value=''), \
                 mock.patch.object(transport,'_request',return_value=('json',response)):
                session = transport.AgentSession('fixture','fixture-model',self.request['messages'])
                with self.assertRaises(transport.MicuError) as caught:
                    session.step()
                self.assertIn(protocol,caught.exception.message)
                self.assertNotIn('PRIVATE-SECRET',str(caught.exception))
                self.assertNotIn('PRIVATE-SECRET',json.dumps(getattr(caught.exception,'diagnostics',{})))


if __name__ == '__main__':
    unittest.main()
