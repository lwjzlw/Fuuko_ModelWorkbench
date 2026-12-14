"""Kimi ACP adapter contracts, using only a synthetic subprocess and fake API key."""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import cli_kimi as kimi


class Inbox:
    enabled = True
    def __init__(self): self.notes = []
    def take(self):
        notes, self.notes = self.notes, []
        return notes


class KimiTests(unittest.TestCase):
    def test_public_progress_and_plan_survive_without_repeating_in_final_answer(self):
        self.assertEqual(self.run_case('progress_and_plan'), 0)
        self.assertEqual(self.events[-1]['text'], 'Only the final answer.')
        progress = [event for event in self.events if event['type'] == 'text']
        self.assertEqual([event['text'] for event in progress], ['Public progress before reading.'])
        self.assertTrue(all(event['segment']['final'] is False for event in progress))
        plans = [event for event in self.events if event['type'] == 'tool' and event['name'] == 'cli_plan']
        self.assertEqual(len(plans), 2)
        self.assertEqual(plans[0]['call_id'], plans[1]['call_id'])
        self.assertEqual([row['status'] for row in plans[0]['arguments']['todos']], ['in_progress', 'pending'])
        self.assertEqual([row['status'] for row in plans[1]['arguments']['todos']], ['completed', 'completed'])

    def test_plan_statuses_and_run_local_identity_remain_structured(self):
        def client():
            value = object.__new__(kimi._Acp)
            value.session, value.accept_updates, value.tools = 'parent', True, {}
            value.emit = self.emit
            return value

        first = client()
        update = {'method': 'session/update', 'params': {'sessionId': 'parent', 'update': {
            'sessionUpdate': 'plan', 'entries': [{'content': 'Read fixture', 'status': 'completed'},
                {'content': 'Wait for input', 'status': 'blocked'}, {'content': 'Verify fixture', 'status': 'in_progress'}]}}}
        first._event(update)
        first._event(update)
        second = client()
        second._event(update)
        plans = [event for event in self.events if event['type'] == 'tool' and event['name'] == 'cli_plan']
        self.assertEqual(len(plans), 3)
        self.assertEqual(plans[0]['call_id'], plans[1]['call_id'])
        self.assertNotEqual(plans[0]['call_id'], plans[2]['call_id'])
        self.assertEqual([row['status'] for row in plans[0]['arguments']['todos']], ['completed', 'pending', 'in_progress'])
        self.assertIn('blocked', plans[0]['arguments']['explanation'])

    def test_other_session_text_cannot_enter_parent_answer(self):
        client = object.__new__(kimi._Acp)
        client.session, client.accept_updates, client.text, client.output_size = 'parent', True, [], 0
        client.emit = self.emit
        client._event({'method': 'session/update', 'params': {'sessionId': 'child', 'update': {
            'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'Child-only text'}}}})
        self.assertEqual(client.text, [])
        self.assertEqual(self.events, [])

    def test_acp_tool_identity_sparse_updates_failure_and_bounded_details(self):
        acp = object.__new__(kimi._Acp)
        acp.emit, acp.tools = self.emit, {}
        acp._tool_event({'toolCallId':'native-1','name':'Shell','title':'Preparing command','status':'pending',
                         'rawInput':{'command':'echo fixture','password':'sensitive_fixture','source_text':'x'*90000}})
        acp._tool_event({'toolCallId':'native-1','title':'Running echo','rawInput':None,'locations':[{'path':'input.txt'}],
                         'content':[{'type':'content','content':{'type':'text','text':'first line\nsecond line'}}]})
        acp._tool_event({'toolCallId':'native-1','status':'failed','rawOutput':None})
        for event in self.events:
            self.assertEqual((event['name'],event['call_id']),('kimi·Shell','native-1'))
            self.assertEqual(event['arguments']['input']['command'],'echo fixture')
            self.assertNotIn('sensitive_fixture',str(event))
            self.assertLess(len(json.dumps(event)),20000)
        self.assertEqual(self.events[-1]['result']['error']['message'],'first line\nsecond line')
        self.assertEqual(self.events[-1]['arguments']['locations'],[{'path':'input.txt'}])
        acp._tool_event({'toolCallId':'native-2','name':'Read','status':'completed','rawOutput':False})
        self.assertIs(self.events[-1]['result']['result']['output'],False)

    def test_agent_id_comes_only_from_the_native_agent_header(self):
        acp = object.__new__(kimi._Acp)
        acp.session, acp.accept_updates, acp.tools = 'parent', True, {}
        acp.emit = self.emit
        for name, call, expected in [('Agent', 'a', 'agent-0'), ('Read', 'b', None)]:
            base = {'method':'session/update','params':{'sessionId':'parent'}}
            base['params']['update'] = {'sessionUpdate':'tool_call','toolCallId':call,'title':name,'status':'pending'}
            acp._event(base)
            base['params']['update'] = {'sessionUpdate':'tool_call_update','toolCallId':call,'status':'completed',
                                        'rawOutput':'agent_id: agent-0\nactual_subagent_type: explore\nstatus: completed\n'}
            acp._event(base)
            self.assertEqual(self.events[-1].get('target_agent_id'), expected)
            self.assertNotIn('agent_id',self.events[-1])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mw-kimi-test-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.data = self.root / 'data'; self.data.mkdir()
        self.project = self.root / 'project'; self.project.mkdir()
        self.log = self.root / 'rpc.jsonl'
        self.item = {'id': 'kimi_native', 'protocol': 'cli_kimi', 'auth': {'mode': 'cli'}, 'base_url': '', 'model': 'fixture-model'}
        self.request = {'model': 'fixture-model', 'workspace': str(self.project), 'data_dir': str(self.data), 'chat_id': 'chat1',
                        'mode': 'full', 'cli_input': True, 'messages': [{'role': 'user', 'content': 'Synthetic prompt'}]}
        self.events, self.inbox = [], Inbox()
        self.addCleanup(patch.stopall)
        patch.object(kimi, 'KIMI_COMMAND', [sys.executable, '-u', str(ROOT / 'tests/fake_kimi_acp.py')]).start()
        patch.dict(os.environ, {'MW_KIMI_TEST_LOG': str(self.log), 'MW_KIMI_TEST_SCENARIO': 'success'}).start()
        kimi._MODELS_CACHE.update(at=0, models=[])

    def emit(self, kind, **values):
        self.events.append({'type': kind, **values})

    def run_case(self, scenario='success', emit=None, **kwargs):
        with patch.dict(os.environ, {'MW_KIMI_TEST_SCENARIO': scenario}):
            return kimi.run(self.request, emit or self.emit, self.item, inbox=self.inbox, **kwargs)

    def calls(self):
        return [json.loads(line) for line in self.log.read_text(encoding='utf-8').splitlines()] if self.log.exists() else []

    def test_options_roundtrip_and_reject_invalid_or_bypass_flags(self):
        self.assertEqual(kimi.default_options()['full_mode'], 'default')
        self.assertEqual(kimi.default_options()['approval'], 'ask')
        for mode in ('default', 'yolo', 'auto', 'plan'):
            for approval in ('ask', 'allow', 'deny'):
                with self.subTest(mode=mode, approval=approval):
                    options = kimi.save_options(self.data, {'full_mode': mode, 'approval': approval, 'effort': 'high', 'resume': False})
                    self.assertEqual(kimi.load_options(self.data), options)
        for value in ({'skip_permissions': True}, {'full_mode': 'bypass'}, {'approval': 'always'}, {'effort': 'xhigh'}, {'timeout_seconds': -1}):
            with self.subTest(value=value), self.assertRaises(ValueError): kimi.validate_options(value)
        self.assertFalse(kimi.describe(self.data)['supports_steer'])

    def test_large_acp_initialize_response_allows_turn_to_complete(self):
        self.assertEqual(self.run_case('large_init'), 0)
        self.assertEqual(self.events[-1]['text'], 'new answer')

    def test_success_tools_rules_and_binding(self):
        self.assertEqual(self.run_case(rules='使用简体中文并保留证据'), 0)
        self.assertTrue(kimi.load_conversation(self.data, 'chat1').startswith('fake-'))
        final = self.events[-1]
        self.assertEqual(final['type'], 'result'); self.assertEqual(final['text'], 'new answer')
        self.assertEqual(final['completion_basis'], 'cli_terminal_only')
        self.assertTrue(any(e.get('status') == 'complete' and e.get('name') == 'kimi·Read' for e in self.events))
        prompt = next(c for c in self.calls() if c.get('method') == 'session/prompt')['params']['prompt']
        self.assertIn('使用简体中文并保留证据', prompt[0]['text'])
        self.assertTrue(any(c.get('method') == 'session/close' for c in self.calls()))

    def test_resume_does_not_replay_old_history_as_new_answer(self):
        self.assertEqual(self.run_case(rules='same rules'), 0)
        self.events.clear(); self.log.write_text('', encoding='utf-8')
        self.assertEqual(self.run_case(rules='same rules'), 0)
        self.assertTrue(any(c.get('method') == 'session/resume' for c in self.calls()))
        self.assertNotIn('OLD HISTORY', json.dumps(self.events))
        prompt = next(c for c in self.calls() if c.get('method') == 'session/prompt')['params']['prompt']
        self.assertEqual(prompt, [{'type': 'text', 'text': 'Synthetic prompt'}])

    def test_source_change_starts_new_session(self):
        self.assertEqual(self.run_case(), 0)
        self.log.write_text('', encoding='utf-8'); self.item['id'] = 'other-native'
        self.assertEqual(self.run_case(), 0)
        self.assertTrue(any(c.get('method') == 'session/new' for c in self.calls()))
        self.assertFalse(any(c.get('method') == 'session/resume' for c in self.calls()))

    def test_broken_resume_is_not_retried_after_possible_execution(self):
        self.assertEqual(self.run_case(), 0)
        self.log.write_text('', encoding='utf-8'); self.events.clear()
        self.assertEqual(self.run_case('missing_session'), 1)
        self.assertFalse(any(c.get('method') in ('session/new', 'session/prompt') for c in self.calls()))

    def test_native_command_is_exact_and_requires_advertisement(self):
        self.request['cli_command'] = {'name': 'usage', 'arguments': ''}
        self.assertEqual(self.run_case(rules='Do not prefix commands'), 0)
        prompt = next(c for c in self.calls() if c.get('method') == 'session/prompt')['params']['prompt']
        self.assertEqual(prompt, [{'type': 'text', 'text': '/usage'}])
        kimi.forget_conversation(self.data, 'chat1'); self.log.write_text('', encoding='utf-8')
        self.assertEqual(self.run_case('missing_command'), 1)
        self.assertFalse(any(c.get('method') == 'session/prompt' for c in self.calls()))

    def test_compact_is_not_fake_native_success(self):
        self.request['cli_command'] = {'name': 'compact', 'arguments': ''}
        self.assertEqual(self.run_case(), 1)
        self.assertFalse(any(c.get('method') == 'session/prompt' for c in self.calls()))
        self.assertEqual(next(c for c in kimi.COMMANDS if c['name'] == 'compact')['mode'], 'terminal')

    def test_skills_list_and_invoke_only_advertised_skills(self):
        self.request['cli_command'] = {'name': 'skills'}
        self.assertEqual(self.run_case(), 0)
        self.assertEqual(self.events[-1]['text'], '/skill skill:synthetic')
        self.assertFalse(any(c.get('method') == 'session/prompt' for c in self.calls()))
        self.request['cli_command'] = {'name': 'skill', 'arguments': 'usage'}
        self.assertEqual(self.run_case(), 1)
        self.assertFalse(any(c.get('method') == 'session/prompt' for c in self.calls()))
        self.request['cli_command'] = {'name': 'skill', 'arguments': 'synthetic example task'}
        self.assertEqual(self.run_case(rules='synthetic convention'), 0)
        prompt = next(c for c in self.calls() if c.get('method') == 'session/prompt')['params']['prompt'][0]['text']
        self.assertTrue(prompt.startswith('/skill:synthetic '))
        self.assertIn('synthetic convention', prompt)
        self.assertTrue(prompt.endswith('example task'))

    def test_fork_requires_bound_session_then_preserves_original_on_invalid_reply(self):
        self.request['cli_command'] = {'name': 'fork'}
        self.assertEqual(self.run_case(), 1)
        self.assertFalse(self.calls())
        self.request.pop('cli_command')
        self.assertEqual(self.run_case(), 0)
        original = kimi.load_conversation(self.data, 'chat1')
        self.request['cli_command'] = {'name': 'fork'}
        self.assertEqual(self.run_case('self_fork'), 1)
        self.assertEqual(kimi.load_conversation(self.data, 'chat1'), original)
        self.assertEqual(self.run_case(), 0)
        self.assertEqual(kimi.load_conversation(self.data, 'chat1'), 'branched-session')

    def test_rpc_exit_malformed_empty_cancel_fail_without_success(self):
        for scenario in ('rpc_error', 'exit', 'late_exit', 'malformed', 'empty', 'cancelled', 'version'):
            with self.subTest(scenario=scenario):
                kimi.forget_conversation(self.data, 'chat1'); self.events.clear()
                self.assertEqual(self.run_case(scenario), 1)
                self.assertEqual(self.events[-1]['type'], 'error')
                self.assertFalse(any(e['type'] == 'result' for e in self.events))

    def test_timeout_sends_cancel_and_fails(self):
        kimi.save_options(self.data, {'timeout_seconds': 1})
        self.assertEqual(self.run_case('timeout'), 1)
        self.assertEqual(self.events[-1]['code'], 'cli_kimi_timeout')
        self.assertTrue(any(c.get('method') == 'session/cancel' for c in self.calls()))

    def test_permission_requires_exact_user_answer(self):
        def emit(kind, **values):
            self.emit(kind, **values)
            if kind == 'tool' and values.get('status') == 'waiting':
                self.inbox.notes.append({'id':'human1','kind':'answer','question_id':values['call_id'],'text':'Approve once'})
        self.assertEqual(self.run_case('permission', emit=emit), 0)
        reply = next(c for c in self.calls() if c.get('id') == 'permission-1')
        self.assertEqual(reply['result']['outcome'], {'outcome': 'selected', 'optionId': 'approve_once'})
        self.assertTrue(any(e['type'] == 'input_ack' and e['ids'] == ['human1'] for e in self.events))

    def test_preexisting_input_is_preserved_as_followup_not_permission(self):
        original = kimi._Acp._permission
        injected = False
        answers = []

        def permission(client, params):
            nonlocal injected
            if not injected:
                injected = True
                self.inbox.notes.append({'id': 'queued-before-question', 'text': 'Approve once'})
            return original(client, params)

        def emit(kind, **values):
            self.emit(kind, **values)
            if kind == 'tool' and values.get('status') == 'waiting':
                identity = 'fresh-reject-' + str(len(answers) + 1)
                answers.append(identity)
                self.inbox.notes.append({'id':identity,'kind':'answer','question_id':values['call_id'],'text':'Reject'})

        with patch.object(kimi._Acp, '_permission', permission):
            self.assertEqual(self.run_case('permission', emit=emit), 0)
        calls = self.calls()
        replies = [c for c in calls if c.get('id') == 'permission-1' and 'result' in c]
        self.assertEqual(len(replies), 2)
        self.assertTrue(all(c['result']['outcome']['optionId'] == 'reject' for c in replies))
        prompts = [c for c in calls if c.get('method') == 'session/prompt']
        self.assertEqual(len(prompts), 2)
        self.assertIn('Approve once', prompts[1]['params']['prompt'][0]['text'])
        acknowledgements = [e['ids'] for e in self.events if e['type'] == 'input_ack']
        self.assertEqual(acknowledgements, [[answers[0]], ['queued-before-question'], [answers[1]]])

    def test_consecutive_permissions_do_not_reuse_queued_followups(self):
        client = kimi._Acp.__new__(kimi._Acp)
        client.session, client.mode = 'fake-session', 'full'
        client.options, client.inbox = kimi.default_options(), self.inbox
        client.process = SimpleNamespace(poll=lambda: None)
        client.awake, client.deadline, client.pending = None, None, []
        replies, waiting = [], []
        client.send = replies.append

        def emit(kind, **values):
            self.emit(kind, **values)
            if kind == 'tool' and values.get('status') == 'waiting':
                waiting.append(values['call_id'])
                self.inbox.notes.extend([{'id':'outdated','kind':'answer','question_id':'old-question','text':'Approve once'},
                    {'id':'fresh-' + str(len(waiting)),'kind':'answer','question_id':values['call_id'],'text':'Reject'}])
                if len(waiting) == 1:
                    self.inbox.notes.append({'id': 'extra-after-first-question', 'text': 'Approve once'})

        client.emit = emit
        for index in (1, 2):
            self.inbox.notes.append({'id': 'queued-before-' + str(index), 'text': 'Approve once'})
            client._event({'id': 'permission-' + str(index), 'method': 'session/request_permission',
                           'params': {'sessionId': client.session, 'toolCall': {'title': 'Synthetic write'},
                                      'options': [{'optionId': 'approve_once', 'name': 'Approve once', 'kind': 'allow_once'},
                                                  {'optionId': 'reject', 'name': 'Reject', 'kind': 'reject_once'}]}})
        self.assertEqual(len(set(waiting)), 2)
        self.assertEqual([r['result']['outcome']['optionId'] for r in replies], ['reject', 'reject'])
        self.assertTrue(all(event['arguments']['interaction_kind'] == 'permission' for event in self.events if event['type']=='tool'))
        self.assertEqual([e['ids'] for e in self.events if e['type'] == 'input_ack'], [['fresh-1'], ['fresh-2']])
        self.assertEqual([n['id'] for n in client.pending],
                         ['queued-before-1', 'extra-after-first-question', 'queued-before-2'])
        self.assertFalse(self.inbox.notes)

    def test_read_mode_denies_tools_but_question_can_be_answered(self):
        self.request['mode'] = 'read'
        self.assertEqual(self.run_case('permission'), 0)
        reply = next(c for c in self.calls() if c.get('id') == 'permission-1')
        self.assertEqual(reply['result']['outcome']['optionId'], 'reject')
        self.log.write_text('', encoding='utf-8')
        def emit(kind, **values):
            self.emit(kind, **values)
            if kind == 'tool' and values.get('status') == 'waiting': self.inbox.notes.append({'id':'human2','kind':'answer','question_id':values['call_id'],'text':'Blue'})
        self.assertEqual(self.run_case('question', emit=emit), 0)
        reply = next(c for c in self.calls() if c.get('id') == 'permission-1')
        self.assertEqual(reply['result']['outcome']['optionId'], 'q0_opt_0')

    def test_full_mode_yolo_and_auto_set_acp_mode_only_in_full(self):
        for full_mode in ('yolo', 'auto'):
            with self.subTest(full_mode=full_mode):
                kimi.forget_conversation(self.data, 'chat1'); self.log.write_text('', encoding='utf-8')
                kimi.save_options(self.data, {'full_mode': full_mode})
                self.request['mode'] = 'full'
                self.assertEqual(self.run_case(), 0)
                set_modes = [c['params']['modeId'] for c in self.calls() if c.get('method') == 'session/set_mode']
                self.assertEqual(set_modes, [full_mode])
        for request_mode in ('read', 'chat'):
            with self.subTest(request_mode=request_mode):
                kimi.forget_conversation(self.data, 'chat1'); self.log.write_text('', encoding='utf-8')
                kimi.save_options(self.data, {'full_mode': 'auto', 'approval': 'allow'})
                self.request['mode'] = request_mode
                self.assertEqual(self.run_case(), 0)
                set_modes = [c['params']['modeId'] for c in self.calls() if c.get('method') == 'session/set_mode']
                self.assertEqual(set_modes, ['plan'])

    def test_approval_allow_auto_approves_tools_in_full_without_asking(self):
        kimi.save_options(self.data, {'approval': 'allow'})
        for scenario, expected_option in (('permission_always', 'approve_always'), ('permission', 'approve_once')):
            for inbox in (None, self.inbox):
                with self.subTest(scenario=scenario, has_inbox=inbox is not None):
                    kimi.forget_conversation(self.data, 'chat1'); self.log.write_text('', encoding='utf-8'); self.events.clear()
                    self.request['cli_input'] = inbox is not None
                    with patch.dict(os.environ, {'MW_KIMI_TEST_SCENARIO': scenario}):
                        self.assertEqual(kimi.run(self.request, self.emit, self.item, inbox=inbox), 0)
                    reply = next(c for c in self.calls() if c.get('id') == 'permission-1')
                    self.assertEqual(reply['result']['outcome'], {'outcome': 'selected', 'optionId': expected_option})
                    self.assertFalse(any(e['type'] == 'tool' and e.get('name') == 'ask_user' for e in self.events))

    def test_approval_allow_still_asks_questions_and_plan_review_and_denies_in_read_mode(self):
        kimi.save_options(self.data, {'full_mode': 'auto', 'approval': 'allow'})
        for scenario, answer, expected in (('question', 'Blue', 'q0_opt_0'), ('plan_review', 'Approve', 'plan_approve')):
            with self.subTest(scenario=scenario):
                kimi.forget_conversation(self.data, 'chat1'); self.log.write_text('', encoding='utf-8'); self.events.clear()
                def emit(kind, **values):
                    self.emit(kind, **values)
                    if kind == 'tool' and values.get('status') == 'waiting':
                        self.inbox.notes.append({'id':'human-' + scenario,'kind':'answer','question_id':values['call_id'],'text':answer})
                self.assertEqual(self.run_case(scenario, emit=emit), 0)
                reply = next(c for c in self.calls() if c.get('id') == 'permission-1')
                self.assertEqual(reply['result']['outcome'], {'outcome': 'selected', 'optionId': expected})
                self.assertTrue(any(e['type'] == 'tool' and e.get('name') == 'ask_user' and e.get('status') == 'waiting' for e in self.events))
        for request_mode in ('read', 'chat'):
            with self.subTest(request_mode=request_mode):
                kimi.forget_conversation(self.data, 'chat1'); self.log.write_text('', encoding='utf-8'); self.events.clear()
                self.request['mode'] = request_mode
                self.assertEqual(self.run_case('permission'), 0)
                reply = next(c for c in self.calls() if c.get('id') == 'permission-1')
                self.assertEqual(reply['result']['outcome'], {'outcome': 'selected', 'optionId': 'reject'})
                self.assertFalse(any(e['type'] == 'tool' and e.get('name') == 'ask_user' for e in self.events))

    def test_profile_preserves_kimi_permission_choices(self):
        import cli_registry
        conservative = kimi.default_options()
        conservative.update(effort='low', resume=False)
        kept = cli_registry.profile(self.item, conservative)['values']
        self.assertEqual((kept['full_mode'], kept['approval']), ('default', 'ask'))
        self.assertEqual((kept['effort'], kept['resume']), ('high', True))
        permissive = kimi.save_options(self.data, {'full_mode': 'yolo', 'approval': 'allow'})
        kept_permissive = cli_registry.profile(self.item, permissive)['values']
        self.assertEqual((kept_permissive['full_mode'], kept_permissive['approval']), ('yolo', 'allow'))

    def test_arbitrary_free_text_does_not_approve(self):
        def emit(kind, **values):
            self.emit(kind, **values)
            if kind == 'tool' and values.get('status') == 'waiting': self.inbox.notes.append({'id':'human3','kind':'answer','question_id':values['call_id'],'text':'write anything'})
        self.assertEqual(self.run_case('permission', emit=emit), 0)
        reply = next(c for c in self.calls() if c.get('id') == 'permission-1')
        self.assertEqual(reply['result']['outcome']['outcome'], 'cancelled')

    def test_input_queues_as_second_prompt_after_first_completed(self):
        def emit(kind, **values):
            self.emit(kind, **values)
            if kind == 'delta' and values['text'] == 'new answer': self.inbox.notes.append({'id': 'steer1', 'text': 'Also verify.'})
        self.assertEqual(self.run_case(emit=emit), 0)
        prompts = [c for c in self.calls() if c.get('method') == 'session/prompt']
        self.assertEqual(len(prompts), 2)
        self.assertIn('Also verify.', prompts[1]['params']['prompt'][0]['text'])
        self.assertEqual(self.events[-1]['steps'], 2)
        self.assertFalse(kimi.SUPPORTS_STEER)

    def test_send_now_interrupts_the_active_turn_and_sends_at_once(self):
        def emit(kind, **values):
            self.emit(kind, **values)
            if kind == 'delta' and values['text'] == 'partial work':
                self.inbox.notes.append({'id': 'now1', 'kind': 'note', 'text': 'Stop and check the tests first.', 'send_now': True})
        self.assertEqual(self.run_case('long_turn', emit=emit), 0)
        flow = [c.get('method') for c in self.calls() if c.get('method') in ('session/prompt', 'session/cancel')]
        self.assertEqual(flow, ['session/prompt', 'session/cancel', 'session/prompt'])
        prompts = [c for c in self.calls() if c.get('method') == 'session/prompt']
        self.assertIn('Stop and check the tests first.', prompts[1]['params']['prompt'][0]['text'])
        result = self.events[-1]
        self.assertEqual((result['type'], result['steps']), ('result', 2))
        self.assertTrue(result['text'].startswith('follow-up answer:'), result['text'])
        progress = [event for event in self.events if event['type'] == 'text']
        self.assertEqual([event['text'] for event in progress], ['partial work'])
        self.assertIn('now1', [i for e in self.events if e['type'] == 'input_ack' for i in e['ids']])
        self.assertTrue(any('打断' in e.get('text', '') for e in self.events if e['type'] == 'status'))

    def test_flush_control_interrupts_for_a_queued_note_and_never_becomes_a_prompt(self):
        def emit(kind, **values):
            self.emit(kind, **values)
            if kind == 'delta' and values['text'] == 'partial work':
                self.inbox.notes.append({'id': 'q1', 'kind': 'note', 'text': 'Queued follow-up.', 'send_now': False})
                self.inbox.notes.append({'id': 'q2', 'kind': 'note', 'text': 'Leave this queued.'})
            if kind == 'status' and '已收到补充' in values.get('text', ''):
                self.inbox.notes.append({'id': 'f1', 'kind': 'flush', 'text': '', 'send_now': True, 'input_id': 'q1'})
        self.assertEqual(self.run_case('long_turn', emit=emit), 0)
        prompts = [c for c in self.calls() if c.get('method') == 'session/prompt']
        self.assertEqual(len(prompts), 3)
        self.assertEqual([b['text'] for b in prompts[1]['params']['prompt'] if b['type'] == 'text'][0].count('Queued follow-up.'), 1)
        self.assertNotIn('Leave this queued.',str(prompts[1]))
        self.assertIn('Leave this queued.',str(prompts[2]))
        self.assertEqual(sum(c.get('method') == 'session/cancel' for c in self.calls()), 1)

    def test_send_now_is_the_default_and_can_switch_back_to_queueing(self):
        import cli_registry
        info = kimi.describe(self.data)
        self.assertEqual((info['supports_send_now'], info['send_now_mode']), (True, 'interrupt'))
        self.assertTrue(cli_registry.capabilities(self.item, self.data)['supports_send_now'])
        kimi.save_options(self.data, {'supplement': 'queue'})
        self.assertTrue(kimi.describe(self.data)['supports_send_now'])
        self.assertFalse(kimi.describe(self.data)['default_send_now'])
        self.assertTrue(cli_registry.capabilities(self.item, self.data)['supports_send_now'])
        with self.assertRaises(ValueError):
            kimi.validate_options({'supplement': 'steer'})
        # An unreadable settings file must not break the source list; the default applies.
        (self.data / 'cli-settings' / 'kimi.json').write_text('{broken', encoding='utf-8')
        self.assertTrue(cli_registry.capabilities(self.item, self.data)['supports_send_now'])

    def test_a_cancel_the_client_did_not_request_is_still_reported(self):
        self.assertEqual(self.run_case('cancelled'), 1)
        self.assertTrue(any(e['type'] == 'error' and 'cancelled' in e.get('code', '') for e in self.events), self.events[-3:])

    def test_images_and_capability_check(self):
        self.request['messages'][-1]['content'] = [{'type': 'text', 'text': 'Inspect'}, {'type': 'image', 'mime': 'image/png', 'data': 'aGVsbG8='}]
        self.assertEqual(self.run_case(), 0)
        prompt = next(c for c in self.calls() if c.get('method') == 'session/prompt')['params']['prompt']
        self.assertEqual(prompt[1], {'type': 'image', 'mimeType': 'image/png', 'data': 'aGVsbG8='})
        kimi.forget_conversation(self.data, 'chat1'); self.log.write_text('', encoding='utf-8')
        self.assertEqual(self.run_case('no_images'), 1)
        self.assertFalse(any(c.get('method') == 'session/prompt' for c in self.calls()))

    def test_api_protocols_keep_real_key_out_of_config_and_output(self):
        secret = 'sk-synthetic-test-key-never-write'
        for protocol, expected in kimi._PROVIDER_TYPES.items():
            with self.subTest(protocol=protocol), patch('providers.get_key', return_value=secret):
                self.item = {'id': 'external-' + protocol, 'protocol': 'cli_kimi', 'auth': {'mode': 'bearer'},
                             'base_url': 'https://synthetic.invalid/v1', 'model': 'fixture-model', 'cli_api_protocol': protocol}
                self.events.clear()
                self.assertEqual(self.run_case(), 0)
                files = list((self.data / 'cli-home' / 'kimi').rglob('config.toml'))
                self.assertTrue(files)
                text = '\n'.join(p.read_text(encoding='utf-8') for p in files)
                self.assertIn('type = "' + expected + '"', text)
                self.assertIn('api_key_env = "MW_KIMI_GATEWAY_TOKEN"', text)
                self.assertNotIn(secret, text + json.dumps(self.events))
                self.assertNotIn('api_key =', text)

    def test_model_discovery_uses_exact_local_aliases_and_current_default(self):
        cfg = self.root / 'config.toml'
        cfg.write_text('[providers.fixture]\napi_key = "synthetic-secret"\n'
                       '[models."custom/other"]\nmodel = "wire-id"\n'
                       '[models.fixture-model]\nmodel = "different-wire-id"\n', encoding='utf-8')
        summary = {'ok': True, 'text': 'fixture type=test models=2 source=custom\nDefault model: fixture-model'}
        with patch.dict(os.environ, {'KIMI_CODE_HOME': str(self.root)}), patch.object(kimi, 'info', return_value=summary):
            rows = kimi.list_models(refresh=True)
            self.assertEqual([r['id'] for r in rows], ['custom/other', 'fixture-model'])
            self.assertEqual([r['default'] for r in rows], [False, True])
            cfg.write_text('[models.fixture-model]\n', encoding='utf-8')
            with self.assertRaises(ValueError):
                kimi.list_models(refresh=True)
        self.assertEqual(kimi.cached_models(), rows)
        self.assertFalse(self.log.exists())  # No ACP session or prompt for discovery.

    def test_native_and_private_homes_use_the_configured_executable(self):
        fake = self.root / 'configured-kimi.exe'
        fake.touch()
        with patch.object(kimi, 'KIMI_COMMAND', None), patch.object(kimi.local_settings, 'kimi_cli', return_value=(fake, self.root)):
            with patch.dict(os.environ):
                os.environ.pop('KIMI_CODE_HOME', None)
                self.assertEqual(kimi.find_kimi(), [str(fake)])
                self.assertEqual(kimi.child_env()['KIMI_CODE_HOME'], str(self.root))
                gateway = SimpleNamespace(url='http://127.0.0.1:1', token='fixture')
                private = kimi.child_env(self.data, self.item, gateway, 'fixture-model')
                self.assertTrue(Path(private['KIMI_CODE_HOME']).is_relative_to(self.data))

    def test_api_context_size_follows_the_model_window(self):
        # 2026-12-06: before, every API model got the 262144 fallback option (1M Claude included).
        gateway = SimpleNamespace(url='http://127.0.0.1:1', token='fixture')
        def size(model, **item):
            env = kimi.child_env(self.data, {**self.item, 'id': 'kimi-api', **item}, gateway, model)
            text = (Path(env['KIMI_CODE_HOME']) / 'config.toml').read_text(encoding='utf-8')
            return int(text.split('max_context_size = ')[1].split()[0])
        self.assertEqual(size('claude-opus-5-5'), 1000000)
        self.assertEqual(size('gpt-6.2-sol'), 922000)
        self.assertEqual(size('claude-opus-5-5', context_window_tokens=65536), 65536)  # source declaration first
        self.assertEqual(size('fixture-model'), kimi.default_options()['api_context_tokens'])  # fallback option

    def test_private_api_environment_clears_ambient_model_overrides(self):
        with patch.dict(os.environ, {'KIMI_MODEL_API_KEY': 'ambient-secret', 'KIMI_MODEL_NAME': 'unexpected', 'KIMI_CODE_CUSTOM_HEADERS': 'Authorization: secret'}):
            env = kimi.child_env()
        self.assertNotIn('KIMI_MODEL_API_KEY', env)
        self.assertNotIn('KIMI_MODEL_NAME', env)
        self.assertNotIn('KIMI_CODE_CUSTOM_HEADERS', env)


if __name__ == '__main__': unittest.main()
