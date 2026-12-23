"""A failed CLI launch may have delivered no user text to its own session."""
import unittest
from unittest.mock import patch

from tests import test_team_resume as resume
from tests import test_team_delivery_runtime as delivery
import worker


class TeamRetryDirectiveTests(unittest.TestCase):
    setUp = resume.TeamResumeTests.setUp
    tearDown = resume.TeamResumeTests.tearDown
    capture = resume.TeamResumeTests.capture
    request = resume.TeamResumeTests.request
    send = resume.TeamResumeTests.send
    wait = resume.TeamResumeTests.wait
    finish = resume.TeamResumeTests.finish
    messages = resume.TeamResumeTests.messages
    event = resume.TeamResumeTests.event
    dispatch_member = resume.TeamResumeTests.dispatch_member
    configure = delivery.DeliveryRuntimeTests.configure
    emit = delivery.DeliveryRuntimeTests.emit
    note = delivery.DeliveryRuntimeTests.note

    def test_bare_retry_reaches_cli_native_and_member_without_rewriting_evidence(self):
        self.configure('verified')
        self.finish(self.send('写一份讲稿'))
        previous = self.send('报告平铺直叙，不要中途提问')
        original = previous['team_request']['source_message_id']
        self.emit(previous, 'input_ack', ids=[self.note(previous, '保留最后的问答')])
        self.finish(previous, 'error')
        retry = self.send('重试')
        request = retry['team_request']
        source = request['source_message_id']
        self.assertNotEqual(source, original)
        self.assertEqual(request['messages'][-1]['content'], '重试')
        wire = worker.cli_workspace_request({**request, 'messages': request['messages'][-1:]})
        self.assertIn('不要中途提问', wire['messages'][-1]['content'])
        self.assertIn('不要中途提问', request['turn_context'])
        self.assertTrue(wire['messages'][-1]['content'].endswith('重试'))
        state = self.app.teams.get(retry['team_id'])
        self.assertEqual(state['delivery']['source_message_id'], source)
        self.assertEqual(state['delivery']['retry_target_read_args']['args']['message_id'], original)
        self.assertEqual(state['tasks'], [])
        self.assertEqual([m['content'] for m in self.messages() if m['role'] == 'user'],
                         ['写一份讲稿', '报告平铺直叙，不要中途提问', '重试'])
        self.emit(retry, 'input_ack', ids=[self.note(retry, '共十五分钟')])
        updates = self.app.teams.call(retry['team_context'], **state['delivery']['updates_read_args'])
        self.assertEqual([m['text'].splitlines()[-1] for m in updates['messages']], ['保留最后的问答', '共十五分钟'])
        member = self.dispatch_member(retry)
        self.assertIn('不要中途提问', member['team_request']['messages'][-1]['content'])
        self.finish(member)
        self.finish(retry)
        following = self.send('明天换题')
        current = self.app.teams.get(following['team_id'])['delivery']
        self.assertEqual(current['current_request'], '明天换题')
        self.assertNotIn('retry_target_read_args', current)
        self.assertNotIn('updates_read_args', current)

    def test_legacy_failed_retry_recovers_on_explicit_resume_or_another_retry(self):
        self.configure()
        original = self.send('保留最终问答')
        self.finish(original, 'error')
        with patch.object(self.app, '_team_retry_notice', return_value=''):
            old = self.send('重试')
        self.finish(old, 'error')
        self.app.runs.pop(old['id'])
        team_id = old['team_id']
        self.assertIsNone(self.app._resume_team_coordinator(team_id))
        self.assertEqual(self.app.teams.get(team_id)['delivery']['current_request'], '重试')
        body = {'chat_id': self.chat['id'], 'action': 'resume', 'args': {'retry_run_id': old['id']}}
        code, response = self.request('POST', '/api/team', body)
        self.assertEqual(code, 200, response)
        self.assertNotEqual(response['team']['coordinator']['run_id'], old['id'])
        self.assertNotEqual(self.request('POST', '/api/team', body)[0], 200, 'stale retry must not run twice')
        self.wait(lambda: len(self.executions) == 3)
        resumed, req = self.executions[-1]
        self.assertIn('保留最终问答', req['team_continuation_note'])
        self.assertEqual(req['source_message_id'], old['team_request']['source_message_id'])
        self.assertEqual(self.app.teams.get(team_id)['delivery']['current_request'], '保留最终问答')
        self.assertEqual(len([m for m in self.messages() if m['role'] == 'user']), 2)
        self.finish(resumed, 'error')
        third = self.send('重试')
        self.assertIn('保留最终问答', third['team_request']['turn_context'])
        self.assertTrue(self.app.teams.get(team_id)['delivery']['retry_target_read_args'])

    def test_repeated_retries_and_rejection_of_unrelated_turns(self):
        self.configure()
        self.finish(self.send('保留表格'), 'error')
        self.finish(self.send('重试'), 'error')
        retry = self.send('Retry!')
        self.assertIn('保留表格', retry['team_request']['turn_context'])
        self.finish(retry, 'error')
        for text, status in [('重试，改成只要摘要', 'complete'), ('重试', 'cancelled'), ('重试', 'complete')]:
            run = self.send(text)
            self.assertNotIn('retry_sources', self.app.teams.get(run['team_id'])['settings'])
            self.finish(run, status)
        self.finish(self.send('只在普通对话执行', mode='full'), 'error')
        run = self.send('重试')
        self.assertNotIn('retry_sources', self.app.teams.get(run['team_id'])['settings'])

    def test_previous_review_cannot_complete_the_retry(self):
        self.configure('verified')
        run = self.send('说明费用')
        team_id = run['team_id']
        def call(action, **args):
            return self.app.teams.call(run['team_context'], action, {
                'expected_revision': self.app.teams.get(team_id)['revision'], **args})
        call('plan', criteria=[{'id': 'a', 'kind': 'judgment', 'description': '清楚易懂'}])
        publication = call('publish', summary='示例')['publication']
        call('review', manifest_sha256=publication['manifest_sha256'], verdict='accepted', note='已阅读',
             criteria=[{'id': 'a', 'status': 'passed', 'reason': '目的明确'}])
        self.assertEqual(call('complete')['status'], 'completed')
        self.finish(run)
        self.finish(self.send('补充预算'), 'error')
        run = self.send('重试')
        state = self.app.teams.get(team_id)
        self.assertFalse(state['review']['current'])
        with self.assertRaises(ValueError):
            call('complete')
        self.assertEqual(call('publish', summary='修订')['publication']['source_message_id'],
                         run['team_request']['source_message_id'])
