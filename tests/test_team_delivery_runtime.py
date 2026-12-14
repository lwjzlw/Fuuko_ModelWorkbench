"""Verify public steering, version binding and route selection with a real local host."""
import json
import unittest

from tests import test_team_resume as resume
from tests import test_team_config_runtime as config
from server import RunOutcome


class DeliveryRuntimeTests(unittest.TestCase):
    setUp = resume.TeamResumeTests.setUp
    tearDown = resume.TeamResumeTests.tearDown
    capture = resume.TeamResumeTests.capture
    request = resume.TeamResumeTests.request
    send = resume.TeamResumeTests.send
    wait = resume.TeamResumeTests.wait
    initial = resume.TeamResumeTests.initial
    finish = resume.TeamResumeTests.finish
    append_event = resume.TeamResumeTests.append_event
    dispatch_member = resume.TeamResumeTests.dispatch_member
    event = resume.TeamResumeTests.event
    save_preset = config.TeamConfigRuntimeTests.save_preset
    send_preset = config.TeamConfigRuntimeTests.send_preset

    def configure(self, policy='wish'):
        opts = self.app.team_routes.settings(self.project['id'])
        self.app.team_routes.save_settings({'revision': opts['revision'], 'delivery_policy': policy,
            'route_profiles': {'team_a::fixture-model': {'prompt_style': 'selective'},
                               'team_b::fixture-model': {'prompt_style': 'structured'}}}, self.project['id'])

    def emit(self, run, kind, **fields):
        wire = json.dumps({'type': kind, **fields}).encode()
        self.app._run_event(run, run['team_request'], wire, RunOutcome())

    def note(self, run, text):
        return self.app.run_input({'run_id': run['id'], 'text': text})['id']

    def test_new_goal_and_confirmed_notes_survive_rebind_dispatch_and_restart(self):
        self.configure('verified')
        first, team_id = self.initial()
        self.finish(first)
        run = self.send('只导出当前选择')
        self.wait(lambda: len(self.executions) == 2)
        req = run['team_request']
        self.assertEqual(req['team_prompt_style'], 'selective')
        self.assertEqual(req['team_delivery_policy'], 'verified')
        pending = self.note(run, 'do-not-forward')
        self.emit(run, 'input_delivery', ids=[pending], state='delivered')
        delivered = self.note(run, '保留字段单位')
        self.emit(run, 'input_ack', ids=[delivered])
        before = self.app.teams.get(team_id)
        self.emit(run, 'input_ack', ids=[delivered])
        state = self.app.teams.get(team_id)
        self.assertEqual(state['revision'], before['revision'])
        self.assertEqual(state['goal'], 'Original human project goal')
        self.assertEqual(state['delivery']['current_request'], '只导出当前选择')
        self.assertIn('保留字段单位', state['delivery']['latest_update']['text'])
        self.assertNotIn('do-not-forward', json.dumps(state))
        self.assertEqual(len([m for m in state['messages'] if m['kind'] == 'user_update']), 1)
        current = self.event(run, req, 'overview', {})['result']
        self.assertEqual(current['policy']['delivery_policy'], 'verified')
        self.assertEqual(current['delivery'], state['delivery'])
        self.app.teams.call(run['team_context'], 'plan', {'expected_revision': current['revision'], 'tasks': [{
            'id': 'writer', 'goal': '导出', 'route_id': 'team_b::fixture-model',
            'criteria': [{'description': '选区内容完整'}]}]})
        response = self.event(run, req, 'dispatch', {}, 'send-writer')
        self.assertNotIn('error', response, response)
        self.wait(lambda: len(self.executions) == 3)
        member, assignment = self.executions[-1]
        self.assertEqual(assignment['team_prompt_style'], 'structured')
        self.assertEqual(assignment['team_delivery_policy'], 'verified')
        for expected in ('只导出当前选择', '保留字段单位'):
            self.assertIn(expected, assignment['messages'][-1]['content'])
        self.assertNotIn('do-not-forward', assignment['messages'][-1]['content'])
        self.finish(member)
        self.finish(run)
        self.app.runs.pop(run['id'])
        self.append_event(team_id)
        self.app._resume_team_coordinator(team_id)
        self.wait(lambda: len(self.executions) == 4)
        resumed = self.executions[-1][1]
        self.assertEqual(resumed['team_prompt_style'], 'selective')
        self.assertEqual(resumed['team_delivery_policy'], 'verified')
        self.assertIn(delivered, resumed['team_continuation_note'])
        self.assertNotIn(pending, resumed['team_continuation_note'])
        self.assertEqual(resumed['messages'][-1]['content'], '只导出当前选择')
        self.assertNotIn('只导出当前选择', json.dumps(self.app.team_presets.listing(), ensure_ascii=False))

    def test_clarification_reference_only_and_never_permission_answers(self):
        self.configure()
        run, team_id = self.initial()
        for kind in ('permission', 'plan_review', 'question'):
            self.emit(run, 'tool', name='ask_user', call_id=kind, status='waiting',
                arguments={'question': 'choose', 'options': ['CSV', 'PDF'], 'interaction_kind': kind})
            identity = self.note(run, 'private-answer-' + kind)
            self.emit(run, 'input_ack', ids=[identity])
            self.emit(run, 'tool', name='ask_user', call_id=kind, status='complete',
                      result={'ok': True, 'result': {'answer': 'private-answer-' + kind}})
        snapshot = self.app.teams.get(team_id)
        updates = [m for m in snapshot['messages'] if m['kind'] == 'user_update']
        self.assertEqual(len(updates), 1)
        self.assertIn('call_id=question', updates[0]['text'])
        self.assertNotIn('private-answer', json.dumps(snapshot))
        for kind in ('question', 'permission', 'plan_review'):
            reply = self.event(run, run['team_request'], 'evidence',
                               {'message_id': run['message_id'], 'call_id': kind}, 'read-' + kind)
            self.assertNotIn('error', reply, reply)
            if kind == 'question':
                self.assertEqual(json.loads(reply['result']['question_context'])['options'], ['CSV', 'PDF'])
                self.assertIn('private-answer-question', reply['result']['content'])
            else:
                self.assertNotIn('question_context', reply['result'])

    def test_classic_and_member_notes_are_not_promoted(self):
        run, team_id = self.initial()
        self.emit(run, 'input_ack', ids=[self.note(run, 'classic-text')])
        self.assertFalse(any(m['kind'] == 'user_update' for m in self.app.teams.get(team_id)['messages']))
        self.finish(run)
        self.configure()
        coordinator = self.send('second team turn')
        member = self.dispatch_member(coordinator)
        self.emit(member, 'input_ack', ids=[self.note(member, 'private-member-note')])
        self.assertFalse(any(m['kind'] == 'user_update' for m in self.app.teams.get(team_id)['messages']))

    def test_frozen_profile_wins_over_automatic_settings_on_resume(self):
        preset = self.save_preset(delivery_policy='wish',
            route_profiles={'team_b::fixture-model': {'prompt_style': 'selective'}})
        run = self.send_preset(preset)
        self.configure('verified')
        self.finish(run)
        self.append_event(run['team_id'])
        self.app._resume_team_coordinator(run['team_id'])
        self.wait(lambda: len(self.executions) == 2)
        for _, req in self.executions:
            self.assertEqual((req['team_delivery_policy'], req['team_prompt_style']), ('wish', 'selective'))

    def test_late_ack_reopens_completed_delivery_and_wakes_exactly_once(self):
        self.configure()
        run, team_id = self.initial()
        context = run['team_context']
        def call(action, **args):
            return self.app.teams.call(context, action, {
                'expected_revision': self.app.teams.get(team_id)['revision'], **args})
        call('plan', criteria=[{'id': 'a', 'kind': 'judgment', 'description': '清楚易懂'}])
        publication = call('publish', summary='示例')['publication']
        call('review', manifest_sha256=publication['manifest_sha256'], verdict='accepted', note='已阅读',
             criteria=[{'id': 'a', 'status': 'passed', 'reason': '目的明确'}])
        self.assertEqual(call('complete')['status'], 'completed')
        self.emit(run, 'input_ack', ids=[self.note(run, '另附标签')])
        state = self.app.teams.get(team_id)
        self.assertEqual(state['status'], 'active')
        self.assertFalse(state['review']['current'])
        self.finish(run)
        self.app.team_after_settle(run, run['team_request'])
        self.wait(lambda: len(self.executions) == 2)
        resumed, req = self.executions[-1]
        self.assertIn('user_update', req['team_continuation_note'])
        self.finish(resumed)
        self.assertIsNone(self.app._resume_team_coordinator(team_id))

    def test_note_receipt_is_not_a_successful_artifact_check(self):
        self.configure()
        run, _ = self.initial()
        note_id = self.note(run, '要求已补充')
        self.emit(run, 'input_ack', ids=[note_id])
        with self.assertRaisesRegex(ValueError, '验证证据'):
            self.app._team_evidence(run['team_context'], [{'message_id': run['message_id'],
                                    'call_id': 'note-' + note_id}], '')
