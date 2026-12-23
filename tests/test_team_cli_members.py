"""Project-team members via local simulated CLIs and an actual MW tool bridge."""
import unittest
from unittest.mock import MagicMock, patch

from tests import test_cli_agy as agy, test_cli_codex as codex
from tests import test_cli_claude as claude, test_cli_dsh as dsh
from tests import test_team_cli_bridge as bridge, test_team_resume as resume
import cli_registry
import mw_toolbox
import team_client


def member_args():
    ids = dict(run_id='a' * 32, project_id='project', chat_id='member-chat')
    return dict(**ids, team_context=dict(**ids, team_id='team', task_id='task',
                attempt_id='attempt', role='member'), mode='full', workspace_mode='shared',
                team_delivery_policy='wish', delegation_depth=1, delegation_enabled=False,
                team_bridge={'url': 'http://127.0.0.1:1/team', 'token': 'synthetic'}, cli_input=False)


class TeamShellTests(unittest.TestCase):
    def fixture(self, case):
        fixture = case()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        return fixture

    def test_binding_and_legacy_copy(self):
        for mode in ('classic', 'verified', 'wish'):
            self.assertFalse(cli_registry.unsupported_delegation({**member_args(), 'team_delivery_policy': mode}))
        for change in (dict(team_context={}), dict(team_bridge={}), dict(run_id='different'),
                       dict(chat_id='different'), dict(mode='read'), dict(team_delivery_policy='invalid'), dict(team_delivery_policy=None),
                       dict(workspace_mode='copy'), dict(dev_copy={'id': 'copy'}), dict(elevated=True),
                       dict(cli_command={'name': 'skill'}), dict(delegation_enabled=True)):
            self.assertTrue(cli_registry.unsupported_delegation({**member_args(), **change}))

    def test_codex(self):
        case = self.fixture(codex.CodexTests)
        case.request['delegation_depth'] = 1
        self.assertEqual(case.run_cli(), 1)
        case.request.update(member_args(), team_delivery_policy='classic')
        self.assertEqual(case.run_cli(), 0, case.events)
        start = next(e for e in case.records() if e.get('method') == 'thread/start')
        self.assertEqual(start['params']['sandbox'], 'workspace-write')

    def test_claude(self):
        case = self.fixture(claude.ClaudeBase)
        self.assertEqual(case.turn(delegation_depth=1)[0], 1)
        code, events = case.turn(**member_args())
        self.assertEqual(code, 0, events)
        self.assertEqual(events[-1]['text'], '最终回答')

    def test_agy(self):
        case = self.fixture(agy.AgyTestBase)
        self.assertEqual(case.run_agy('out3.jsonl', delegation_depth=1)[0], 1)
        code, events = case.run_agy('out3.jsonl', **member_args())
        self.assertEqual(code, 0, events)
        self.assertEqual(events[-1]['type'], 'result')
        self.assertNotIn('--dangerously-skip-permissions', case.argv()[0])

    def test_dsh(self):
        case = self.fixture(dsh.DSHTests)
        case.request['delegation_depth'] = 1
        self.assertEqual(case.run_cli(), 1)
        case.request.update(member_args())
        self.assertEqual(case.run_cli(), 0, case.events)
        self.assertEqual(case.events[-1]['type'], 'result')

    def test_dsh_member_never_waits_for_a_hidden_approval_or_answers_for_user(self):
        case = self.fixture(dsh.DSHTests)
        case.request.update(member_args())
        child = MagicMock()
        child.receive.side_effect = [{'type': 'session', 'sessionId': 's1'},
            {'type': 'mw_ask', 'id': 'ask1', 'permission': True, 'question': 'allow?', 'options': ['拒绝']}]
        with patch.object(dsh.cli, 'interactive_available', return_value=True), \
                patch.object(dsh.cli.common, 'JsonProcess', return_value=child):
            self.assertEqual(dsh.cli.run(case.request, case.emit, case.item, inbox=MagicMock(enabled=True)), 1)
        self.assertIn('未代答', case.events[-1]['text'])
        self.assertEqual([c.args[0]['kind'] for c in child.send.call_args_list], ['start'])
        self.assertFalse(any(e.get('status') == 'waiting' for e in case.events))
        child.close.assert_called_once()


class TeamMemberBridgeTests(unittest.TestCase):
    setUp = resume.TeamResumeTests.setUp
    tearDown = resume.TeamResumeTests.tearDown
    capture = resume.TeamResumeTests.capture
    request = resume.TeamResumeTests.request
    send = resume.TeamResumeTests.send
    wait = resume.TeamResumeTests.wait
    initial = resume.TeamResumeTests.initial
    finish = resume.TeamResumeTests.finish
    dispatch_member = resume.TeamResumeTests.dispatch_member
    invoke = bridge.TeamCliBridgeTests.invoke

    def test_live_member_bridge_can_read_but_not_plan(self):
        self.check_active_bridge('wish')

    def test_classic_member_has_same_live_bridge_only(self):
        self.check_active_bridge('classic')

    def check_active_bridge(self, policy):
        settings = self.app.team_routes.settings(self.project['id'])
        self.app.team_routes.save_settings({'revision': settings['revision'], 'delivery_policy': policy},
                                           self.project['id'])
        owner, team_id = self.initial()
        member = self.dispatch_member(owner)
        request = member['team_request']
        def emit(kind, **fields):
            if kind == 'team_request':
                self.app.handle_team_event(member, request, {'type': kind, **fields})
        self.assertTrue(cli_registry.unsupported_delegation(request))
        with team_client.session(request, emit), mw_toolbox.task_environment(request):
            self.assertFalse(cli_registry.unsupported_delegation(request))
            view = self.invoke({'action': 'overview'})['result']
            self.assertEqual(view['id'], team_id)
            self.assertEqual(view['self']['task_id'], 'member-return')
            self.assertEqual(request['team_delivery_policy'], policy)
            if policy == 'wish':
                self.assertEqual(view['delivery']['policy'], 'wish')
            error = self.invoke({'action': 'plan', 'args': {'expected_revision': view['revision']}}, success=False)
            self.assertIn('成员', str(error))
        self.assertTrue(cli_registry.unsupported_delegation(request))
