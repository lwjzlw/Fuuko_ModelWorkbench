"""Real team dispatch + local transcripts, with all worker launches captured."""
import json
import unittest
from unittest.mock import patch

from tests import test_team_resume as resume


class MemberChatTests(unittest.TestCase):
    tearDown = resume.TeamResumeTests.tearDown
    capture = resume.TeamResumeTests.capture
    request = resume.TeamResumeTests.request
    send = resume.TeamResumeTests.send
    wait = resume.TeamResumeTests.wait
    initial = resume.TeamResumeTests.initial
    finish = resume.TeamResumeTests.finish

    def setUp(self):
        resume.TeamResumeTests.setUp(self)
        coordinator, self.team = self.initial()
        self.ctx = coordinator['team_context']
        self.teams = self.app.teams

    def start(self, identity, **options):
        task = {'id': identity, 'goal': 'Complete ' + identity, 'route_id': 'team_b::fixture-model',
                'write_scope': [identity + '.md'], 'criteria': [
                    {'id': 'done', 'description': 'Check result', 'kind': 'judgment'}], **options}
        self.teams.call(self.ctx, 'plan', {'expected_revision': self.teams.get(self.team)['revision'], 'tasks': [task]})
        result = self.teams.call(self.ctx, 'dispatch', {'task_id': identity})
        self.assertEqual(result['started_count'], 1, result.get('waiting'))
        run = self.app.runs[result['started'][0]['handle']['run_id']]
        self.wait(lambda: any(r['id'] == run['id'] for r, _ in self.executions))
        return run

    def settle(self, run, status='complete'):
        self.finish(run, status)
        self.teams.tick(self.team)

    def continuity(self, run):
        task = next(t for t in self.teams.get(self.team)['tasks'] if t['id'] == run['team_task_id'])
        return task['attempts'][-1]['continuity']

    def assertFresh(self, old, new):
        self.assertNotEqual(old['chat_id'], new['chat_id'])
        self.assertEqual(self.continuity(new)['status'], 'fresh')
        self.assertTrue(self.continuity(new)['reason'])
        self.assertEqual(len(new['team_request']['messages']), 1)
        self.assertNotIn('native_turns', new['team_request'])

    def test_explicit_continuation_new_authority_preserved_history_and_receipt_identity(self):
        a = self.start('advice', consult=True, role='analyst', write_scope=[])
        note = 'Prior wire-only reference\n'
        self.app.store.save_turn_note(a['message_id'], a['team_request']['source_message_id'], note)
        self.app.store.save_native_state(a['message_id'], {
            'provider': 'team_b', 'model': 'fixture-model', 'protocol': 'chat_completions',
            'base_url': 'https://synthetic.invalid/v1',
            'trace': [{'role': 'assistant', 'content': 'Synthetic settled run'}]})
        self.app.store.save_tools(a['message_id'], [{'name': 'run_command', 'call_id': 'one', 'status': 'complete',
            'arguments': {}, 'result': {'ok': True, 'result': {'exit_code': 0}}}])
        self.settle(a)
        # Continuity must survive evicting the host's in-memory run.
        del self.app.runs[a['id']]
        b = self.start('write', continue_from='advice', role='author')
        self.assertEqual(a['chat_id'], b['chat_id'])
        self.assertNotEqual(a['id'], b['id'])
        self.assertNotEqual(a['message_id'], b['message_id'])
        self.assertEqual(self.continuity(b)['from_attempt_id'], a['team_context']['attempt_id'])
        self.assertEqual(self.continuity(b)['status'], 'reused')
        req = b['team_request']
        self.assertEqual(req['delegation_scope'], ['write.md'])
        self.assertEqual(req['team_context']['task_id'], 'write')
        self.assertEqual(req['team_context']['run_id'], b['id'])
        self.assertEqual([m['role'] for m in req['messages']], ['user', 'assistant', 'user'])
        self.assertEqual(req['messages'][0]['content'], note + a['team_request']['messages'][0]['content'])
        self.assertEqual(req['native_turns'][0]['message_id'], a['message_id'])
        self.assertEqual(req['native_turns'][0]['index'], 1)
        self.assertIn('task_id: write', req['messages'][-1]['content'])
        self.assertIn('旧范围不再授权', req['messages'][-1]['content'])
        with self.assertRaises(ValueError):
            self.teams.authorize(a['team_context'])
        with self.assertRaises(ValueError):
            self.teams.authorize({**b['team_context'], 'attempt_id': a['team_context']['attempt_id']})
        old = [{'message_id': a['message_id'], 'call_id': 'one'}]
        with self.assertRaisesRegex(ValueError, '历史对话'):
            self.teams.call(b['team_context'], 'publish', {'summary': 'old', 'evidence': old})
        self.assertTrue(self.app._team_evidence(self.ctx, old, '')[0]['successful'])
        self.app.store.save_tools(b['message_id'], [{'name': 'run_command', 'call_id': 'one', 'status': 'complete',
            'arguments': {}, 'result': {'ok': True, 'result': {'exit_code': 0}}}])
        self.teams.call(b['team_context'], 'publish', {'summary': 'new',
            'evidence': [{'message_id': b['message_id'], 'call_id': 'one'}]})

    def test_old_receipt_after_a_fresh_chat_cannot_be_claimed_by_either_party(self):
        a = self.start('proof')
        self.app.store.save_tools(a['message_id'], [{'name':'run_command','call_id':'ok','status':'complete',
            'arguments':{}, 'result':{'ok':True,'result':{'exit_code':0}}}])
        self.settle(a)
        b = self.start('proof', goal='verify new work', fresh_context=True)
        self.assertFresh(a,b)
        evidence = [{'message_id':a['message_id'],'call_id':'ok'}]
        for context in (b['team_context'], self.ctx):
            with self.assertRaisesRegex(ValueError, '较早尝试'):
                self.teams.call(context, 'publish', {'task_id':'proof','summary':'old','evidence':evidence})

    def test_same_task_retry_then_fresh_and_failed_retry(self):
        a = self.start('revise')
        self.settle(a)
        b = self.start('revise', goal='Revise the draft')
        self.assertEqual(a['chat_id'], b['chat_id'])
        self.assertEqual(b['team_request']['messages'][1]['content'], 'Synthetic settled run')
        self.settle(b)
        c = self.start('revise', goal='Start over', fresh_context=True)
        self.assertFresh(b, c)
        self.settle(c, 'error')
        d = self.start('revise', goal='Try again', fresh_context=False)
        self.assertFresh(c, d)

    def test_no_fork_from_occupied_or_superseded_conversation(self):
        a = self.start('prior')
        self.assertFresh(a, self.start('busy', continue_from='prior'))
        self.settle(a)
        b = self.start('next', continue_from='prior')
        self.assertEqual(a['chat_id'], b['chat_id'])
        self.assertFresh(a, self.start('conflict', continue_from='prior'))
        self.settle(b)
        self.assertFresh(a, self.start('stale', continue_from='prior'))
        self.assertEqual(b['chat_id'], self.start('latest', continue_from='next')['chat_id'])

    def test_reviewer_route_identity_and_history_guards(self):
        a = self.start('original')
        self.settle(a)
        self.assertFresh(a, self.start('unrelated'))
        audit = self.start('audit', role='reviewer', continue_from='original')
        self.assertFresh(a, audit)
        self.settle(audit)
        self.assertFresh(audit, self.start('after-audit', continue_from='audit'))
        self.assertFresh(a, self.start('route', route_id='team_a::fixture-model', continue_from='original'))
        with patch.object(self.app, '_source_fingerprint', return_value='another source'):
            self.assertFresh(a, self.start('changed', continue_from='original'))
        with patch.object(self.app, '_context_options', return_value={'limit_chars': 100, 'limit_tokens': None}):
            self.assertFresh(a, self.start('small', continue_from='original'))
        self.assertEqual(len(self.app.store.get_chat(a['chat_id'])['messages']), 2)
        self.app.store.add_message(a['chat_id'], 'user', 'unexpected', 'team_b', 'fixture-model')
        self.assertFresh(a, self.start('unexpected', continue_from='original'))

    def test_missing_or_changed_authority_and_unsettled_host_call(self):
        a = self.start('prior')
        self.settle(a)
        a['team_calls'] = {'in-flight'}
        self.assertFresh(a, self.start('pending', continue_from='prior'))
        a['team_calls'].clear()
        with self.teams._db(True) as db:
            db.execute("UPDATE team_attempts SET details=json_set(details,'$.permission','read') WHERE id=?",
                       (a['team_context']['attempt_id'],))
        self.assertFresh(a, self.start('changed', continue_from='prior'))
        with self.teams._db(True) as db:
            db.execute("""UPDATE team_attempts SET details=json_remove(
                            json_set(details,'$.permission','full'),'$.member_binding') WHERE id=?""",
                       (a['team_context']['attempt_id'],))
        self.assertFresh(a, self.start('legacy', continue_from='prior'))

    def test_agy_cli_effort_variant_requires_same_model_family(self):
        import cli_agy
        from team_member_chat import _cli_session
        route = {'protocol': 'cli_agy', 'model': 'gemini-fixture'}
        cli_agy.save_conversation(self.data, 'fixture-chat', 'fixture-session', 'gemini-fixture-high')
        self.assertTrue(_cli_session(self.app, route, 'fixture-chat'))
        self.assertFalse(_cli_session(self.app, {**route, 'model': 'gemini-other'}, 'fixture-chat'))
        with patch.object(cli_agy, 'load_options', return_value={'resume': False}):
            self.assertFalse(_cli_session(self.app, route, 'fixture-chat'))

    def test_cli_requires_same_saved_session_and_sends_only_current_assignment(self):
        import cli_codex
        original = self.app._team_route_catalog
        def catalog(*args, **kwargs):
            return [dict(r, protocol='cli_codex') for r in original(*args, **kwargs)]
        with patch.object(self.app, '_team_route_catalog', catalog), patch.object(self.teams, 'route_catalog', catalog):
            a = self.start('shell')
            cli_codex.save_conversation(self.data, a['chat_id'], 'session-one', 'fixture-model', 'fixture-source')
            self.settle(a)
            del self.app.runs[a['id']]
            b = self.start('shell-next', continue_from='shell')
            self.assertEqual(a['chat_id'], b['chat_id'])
            self.assertEqual(len(b['team_request']['messages']), 1)
            self.assertIn('task_id: shell-next', b['team_request']['messages'][0]['content'])
            self.assertNotIn('session-one', json.dumps(self.teams.get(self.team)))
            self.settle(b)
            cli_codex.save_conversation(self.data, b['chat_id'], 'swapped', 'fixture-model', 'fixture-source')
            self.assertFresh(b, self.start('swap', continue_from='shell-next'))
            cli_codex.forget_conversation(self.data, b['chat_id'])
            self.assertFresh(b, self.start('gone', continue_from='shell-next'))
