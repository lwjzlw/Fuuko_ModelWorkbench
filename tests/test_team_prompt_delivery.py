"""Offline projections of the native and CLI project-team prompts."""
import copy
from contextlib import ExitStack, nullcontext
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: F401
import cli_agy
import cli_agy_acp
import cli_claude
import cli_codex
import cli_kimi
import cli_qoder
import team_client
import worker
from tests import test_cli_agy_acp as acp_fixture
from tests.test_cli_agy import AgyTestBase


NOTICE = '宿主事件接续，没有新增用户授权。前次负责人回复message_id=previous-42'
PRIVATE = 'PRIVATE_NATIVE_REFERENCE'


def team_request(**changes):
    return {
        'mode': 'full', 'provider': 'fixture', 'model': 'fixture-model', 'data_dir': 'unused',
        'workspace': 'fixture', 'workspace_mode': 'shared', 'chat_id': 'chat-0',
        'run_id': 'current-run-3', 'assistant_message_id': 'evidence-3',
        'team_context': {'team_id': 'project-1', 'role': 'coordinator', 'other': PRIVATE},
        'team_continuation': True, 'team_continuation_note': NOTICE,
        'system': PRIVATE, 'turn_context': PRIVATE + '\n' + NOTICE,
        'messages': [{'role': 'user', 'content': '上次要求'}], **changes,
    }


def cli_dispatch(request, protocol):
    """Capture the worker-to-adapter handoff without starting a service or model."""
    captured = []

    def run(incoming, emit, *args, **kwargs):
        captured.append((incoming, kwargs['rules']))
        return 0

    def session(current, emit, **options):
        return nullcontext(team_client.instructions(current, **options))

    with ExitStack() as stack:
        stack.enter_context(patch.object(team_client, 'session', session))
        for target, value in (
            ('worker.cli_source', {'protocol': protocol}), ('worker.cli_linked', []),
            ('worker.global_rules', 'STATIC_RULE'), ('worker.Inbox', object()),
            ('cli_registry.module', SimpleNamespace(run=run, load_options=lambda _: {})),
            ('cli_process.ProcessRecorder', object()), ('mw_toolbox.task_environment', nullcontext()),
            ('cli_session.session', nullcontext('')),
        ):
            stack.enter_context(patch(target, return_value=value))
        if worker.run(request) != 0:
            raise AssertionError('worker failed')
    return captured[0]


class TeamPromptTests(unittest.TestCase):
    def test_one_owner_optional_specialists_and_independent_effort(self):
        for cli in (True, False):
            guide = team_client.instructions(team_request(), cli=cli)
            for text in ('唯一负责人', '决策', '组织分工', '权衡取舍', '验收和最终交付',
                         '不必凑齐岗位', '秘书(secretary)按需辅助', '跟进进度和交接',
                         '前端(frontend)', '后端(backend)', '审查(reviewer)', '由你决定是否通过',
                         '无需固定路线', 'effort', 'auto', '本次派发优先于任务计划',
                         'after_event', 'review_warning', 'outdated_review_targets'):
                self.assertIn(text, guide)
            self.assertNotIn('总监', guide)
            member = team_client.instructions(team_request(team_context={'role': 'member', 'task_id': 's'}), cli=cli)
            self.assertNotIn('唯一负责人', member)
            self.assertIn('不能自行派人', member)

    def test_classic_and_automatic_do_not_add_a_workflow(self):
        base = team_client.instructions(team_request())
        for policy, style in (('classic', 'auto'), ('unrecognized', 'unrecognized')):
            self.assertEqual(team_client.instructions(team_request(
                team_delivery_policy=policy, team_prompt_style=style)), base)
        self.assertNotIn('暂定假设', base)
        self.assertNotIn('短步骤', base)
        self.assertNotIn('小型查验', base)
        self.assertEqual(team_client.instructions(team_request(team_context=None)), '')

    def test_policy_and_route_style_are_independent_and_role_aware(self):
        for policy in ('wish', 'verified'):
            for style in ('auto', 'selective', 'structured'):
                with self.subTest(policy=policy, style=style):
                    request = team_request(team_delivery_policy=policy, team_prompt_style=style)
                    guide = team_client.instructions(request)
                    for term in ('暂定假设', '不重复询问', '给出建议', '只返工受影响部分',
                                 '项目级 criteria', '项目级 review', 'not_run', 'updates_read_args'):
                        self.assertIn(term, guide)
                    self.assertEqual('严格验收' in guide, policy == 'verified')
                    self.assertEqual('宿主提示' in guide, policy == 'wish')
                    self.assertEqual('小型查验' in guide, style == 'selective')
                    self.assertEqual('失败反例' in guide, style == 'structured')
                    request['team_context'].update(task_id='member-2', role='member')
                    member = team_client.instructions(request)
                    self.assertIn('用 message 告知负责人', member)
                    self.assertNotIn('项目级 review', member)
                    self.assertNotIn('只委派', member)
                    self.assertIn('不能自行派人', member)

    def test_native_cache_prefix_is_stable_and_event_is_sent_once(self):
        tools = SimpleNamespace(workspace='workspace', project_instructions=lambda: '')
        request = team_request(team_delivery_policy='verified', team_prompt_style='structured')
        with patch('worker.global_rules', return_value=''):
            stable, context = worker.session_system_parts(request, tools, [])
            stable2, context2 = worker.session_system_parts(
                dict(request, run_id='new-run', assistant_message_id='new-evidence'), tools, [])
        self.assertEqual(stable, stable2)
        self.assertIn('严格验收', stable)
        self.assertIn('失败反例', stable)
        self.assertNotIn('mw tool call project_team', stable)
        self.assertNotIn('current-run-3', stable + context2)
        self.assertIn('current-run-3', context)
        self.assertIn('new-evidence', context2)
        self.assertEqual((stable + context + worker.first_request_note(request, tools)).count(NOTICE), 1)

    def test_only_interactive_owner_is_told_to_wait_for_a_user_answer(self):
        tools = SimpleNamespace(workspace='workspace', project_instructions=lambda: '', schemas=[])
        request = team_request(team_delivery_policy='wish')
        with patch('worker.global_rules', return_value=''):
            _, local = worker.session_schema_parts(request, tools, interactive=True)
            owner, _ = worker.session_system_parts(request, tools, local)
            request['team_context'].update(task_id='member', role='member')
            request['delegation_depth'] = 1
            _, local = worker.session_schema_parts(request, tools, interactive=True)
            member, _ = worker.session_system_parts(request, tools, local)
        self.assertIn('先完成可独立推进的部分', owner)
        self.assertIn('ask_user', owner)
        self.assertNotIn('ask_user', member)
        self.assertIn('用 message 告知负责人', member)

    def test_all_cli_turns_receive_live_identity_and_only_the_public_event(self):
        for protocol, convert in (
            ('cli_agy', cli_agy_acp.prompt_blocks), ('cli_claude', cli_claude.user_content),
            ('cli_codex', cli_codex.user_input), ('cli_dsh', cli_agy.prompt_from),
            ('cli_kimi', cli_kimi._blocks), ('cli_qoder', cli_qoder._blocks),
        ):
            with self.subTest(protocol=protocol):
                request = team_request(team_delivery_policy='wish', team_prompt_style='selective')
                before = copy.deepcopy(request)
                sent, rules = cli_dispatch(request, protocol)
                content = json.dumps(convert(sent), ensure_ascii=False)
                for value in (NOTICE, 'current-run-3', 'evidence-3'):
                    self.assertEqual(content.count(value), 1)
                    self.assertNotIn(value, rules)
                self.assertNotIn(PRIVATE, content + rules)
                self.assertEqual((content + rules).count('小型查验'), 1)
                self.assertEqual((content + rules).count('项目级 criteria'), 1)
                self.assertIn('上次要求', content)
                self.assertEqual(request, before)

    def test_media_and_member_task_keep_current_role_and_original_blocks(self):
        image = {'type': 'image', 'mime': 'image/png', 'data': 'aGVsbG8='}
        request = team_request(team_continuation=False, delegation_depth=1,
                               messages=[{'role': 'user', 'content': [image]}])
        request['team_context'].update(task_id='specific-task', role='member')
        sent = worker.cli_workspace_request(request)
        prefix, media = sent['messages'][0]['content']
        self.assertIn('specific-task', prefix['text'])
        self.assertNotIn(NOTICE, prefix['text'])
        self.assertNotIn(PRIVATE, prefix['text'])
        self.assertEqual(media, image)
        self.assertEqual(request['messages'][0]['content'], [image])

    def test_old_event_fallback_and_command_boundaries(self):
        request = team_request(team_continuation_note=None, workspace_context='共享工作区')
        sent = worker.cli_workspace_request(request)
        text = sent['messages'][-1]['content']
        self.assertIn('没有新增用户授权', text)
        self.assertIn('共享工作区', text)
        self.assertNotIn(PRIVATE, text)
        for change in ({'mode': 'chat'}, {'mode': 'read'}, {'team_context': {}, 'workspace_context': ''}):
            item = dict(request, **change)
            self.assertIs(worker.cli_workspace_request(item), item)
        command = team_request(cli_command={'name': 'review'}, messages=[{'role': 'user', 'content': '/review'}])
        for protocol in ('cli_agy', 'cli_codex'):
            sent, rules = cli_dispatch(command, protocol)
            self.assertIs(sent, command)
            self.assertEqual(sent['messages'][0]['content'], '/review')
            self.assertIn(command['run_id'], rules)
            self.assertNotIn(NOTICE, rules)


class TeamAgyPrintResumeTests(AgyTestBase):
    def test_existing_print_session_gets_team_policy_without_rule_preface(self):
        os.environ['FAKE_AGY_FIXTURE'] = str(ROOT / 'tests/fixtures/agy/out3.jsonl')
        original = team_request(**self.request(mode='full'), team_delivery_policy='verified')
        cli_agy.save_conversation(str(self.data), original['chat_id'], 'conv-1', original['model'])
        sent, rules = cli_dispatch(original, 'cli_agy')
        with patch('cli_rules._image_tool_available', return_value=False):
            self.assertEqual(cli_agy.run(sent, lambda *a, **kw: None, rules=rules), 0)
        argv = self.argv()[-1]
        self.assertIn('--conversation', argv)
        prompt = argv[argv.index('-p') + 1]
        self.assertIn('严格验收', prompt)
        self.assertIn('evidence-3', prompt)
        self.assertIn(NOTICE, prompt)
        self.assertNotIn('STATIC_RULE', prompt)
        self.assertNotIn(PRIVATE, prompt)


class TeamAgyAcpResumeTests(unittest.TestCase):
    setUp = acp_fixture.AgyAcpTests.setUp
    calls = acp_fixture.AgyAcpTests.calls

    def test_existing_acp_session_picks_up_policy_switch_and_fresh_ids(self):
        for index, policy in enumerate(('classic', 'wish')):
            request = team_request(**self.request, team_delivery_policy=policy, run_id='run-' + str(index))
            sent, rules = cli_dispatch(request, 'cli_agy')
            with patch('cli_rules._image_tool_available', return_value=False):
                self.assertEqual(cli_agy.run(sent, lambda *a, **kw: None, rules=rules, inbox=self.inbox), 0)
        calls = self.calls()
        self.assertTrue(any(c.get('method') == 'session/resume' for c in calls))
        first, second = [str(c['params']['prompt']) for c in calls if c.get('method') == 'session/prompt']
        self.assertIn('run-0', first)
        self.assertNotIn('暂定假设', first)
        self.assertNotIn('run-0', second)
        self.assertIn('run-1', second)
        self.assertIn('暂定假设', second)
        self.assertIn(NOTICE, second)
        self.assertNotIn('STATIC_RULE', second)
        self.assertNotIn(PRIVATE, second)


if __name__ == '__main__':
    unittest.main()
