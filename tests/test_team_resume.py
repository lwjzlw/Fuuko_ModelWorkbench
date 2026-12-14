"""Event-driven coordinator continuation without models or invented user turns."""
from __future__ import annotations

import threading
import unittest
from unittest.mock import patch

from tests import test_team_runtime_integration as integration
from tests import test_team_host_safety as safety


class TeamResumeTests(unittest.TestCase):
    request = integration.TeamRuntimeIntegrationTests.request
    send = integration.TeamRuntimeIntegrationTests.send
    wait = integration.TeamRuntimeIntegrationTests.wait
    event = safety.TeamHostSafetyTests.event

    def setUp(self):
        integration.TeamRuntimeIntegrationTests.setUp(self)
        self.executions = []
        self.execution_lock = threading.Lock()
        self.execute_patch = patch.object(self.app, 'execute', side_effect=self.capture)
        self.execute_patch.start()

    def capture(self, run, request):
        with self.execution_lock:
            self.executions.append((run, request))

    def tearDown(self):
        # These execute calls were captured, so no worker exists to settle them.
        for run in self.app.runs.values():
            if run['status'] == 'running':
                self.finish(run, 'cancelled')
        self.execute_patch.stop()
        integration.TeamRuntimeIntegrationTests.tearDown(self)

    def initial(self):
        run = self.send('Original human project goal')
        self.wait(lambda: any(r['id'] == run['id'] for r, _ in self.executions))
        return run, run['team_context']['team_id']

    def finish(self, run, status='complete'):
        run.update(status=status, text='Synthetic settled run', final_content='Synthetic settled run')
        self.app.store.update_message(run['message_id'], status=status, content='Synthetic settled run')
        if run.get('team_id'):
            self.app.team_budget.observe(run['team_id'], run['id'], steps=1, status=status)

    def append_event(self, team_id, kind='attempt_settled', payload=None):
        with self.app.teams._db(True) as db:
            self.app.teams._event(db, team_id, kind, payload or {'task_id': 'synthetic-member'})

    def messages(self):
        with self.app.store._connection() as db:
            return [dict(r) for r in db.execute('SELECT * FROM messages WHERE chat_id=? ORDER BY sequence',
                                                (self.chat['id'],))]

    def dispatch_member(self, coordinator):
        context = coordinator['team_context']
        team = self.app.teams.get(context['team_id'])
        self.app.teams.call(context, 'plan', {'expected_revision': team['revision'], 'tasks': [{
            'id': 'member-return', 'goal': 'Return a result', 'write_scope': ['result.txt'],
            'criteria': [{'id': 'done', 'description': 'result checked', 'kind': 'judgment'}]}]})
        result = self.app.teams.call(context, 'dispatch', {})
        self.assertEqual(result['started_count'], 1)
        member = self.app.runs[result['started'][0]['handle']['run_id']]
        self.wait(lambda: any(r['id'] == member['id'] for r, _ in self.executions))
        return member

    def test_settled_member_resumes_same_chat_without_new_user_message(self):
        coordinator, team_id = self.initial()
        member = self.dispatch_member(coordinator)
        self.finish(coordinator)
        before = self.messages()
        self.finish(member)
        self.app.team_after_settle(member, member['team_request'])
        self.wait(lambda: len(self.executions) == 3)
        resumed, request = self.executions[-1]
        self.assertNotEqual(resumed['id'], coordinator['id'])
        self.assertEqual(resumed['chat_id'], self.chat['id'])
        self.assertEqual(resumed['team_id'], team_id)
        self.assertTrue(request['team_continuation'])
        self.assertIsNone(request['max_steps'])
        self.assertEqual(request['mode'], 'full')
        self.assertEqual(request['workspace_mode'], 'shared')
        self.assertEqual(request['workspace'], str(self.workspace))
        self.assertFalse(request['delegation_enabled'])
        self.assertFalse(request['auto_handoff_enabled'])
        self.assertEqual(request['source_message_id'], coordinator['team_request']['source_message_id'])
        self.assertEqual(request['messages'][-1]['role'], 'user')
        self.assertEqual(request['messages'][-1]['content'], 'Original human project goal')
        self.assertIn('没有新增用户授权', request['turn_context'])
        after = self.messages()
        self.assertEqual([m['id'] for m in before if m['role'] == 'user'],
                         [m['id'] for m in after if m['role'] == 'user'])
        self.assertEqual(len(after), len(before) + 1)
        self.assertEqual(after[-1]['id'], resumed['message_id'])
        self.assertEqual(after[-1]['role'], 'assistant')
        team = self.app.teams.get(team_id)
        self.assertEqual(team['coordinator']['run_id'], resumed['id'])
        self.assertEqual(team['tasks'][0]['status'], 'returned', 'return is not acceptance')
        self.assertIsNone(self.app._resume_team_coordinator(team_id), 'one coordinator at a time')
        self.finish(resumed)
        self.assertIsNone(self.app._resume_team_coordinator(team_id), 'same settled event is not replayed')
        with self.app.teams._db() as db:
            cursor = db.execute('SELECT event_id FROM team_runtime_cursor WHERE team_id=?', (team_id,)).fetchone()
            settled = db.execute("SELECT MAX(id) FROM team_events WHERE team_id=? AND kind='attempt_settled'",
                                 (team_id,)).fetchone()[0]
        self.assertGreaterEqual(cursor['event_id'], settled)

    def test_only_member_progress_for_coordinator_triggers_automatic_resume(self):
        coordinator, team_id = self.initial()
        self.finish(coordinator)
        self.assertIsNone(self.app._resume_team_coordinator(team_id), 'no model timer loop')
        self.append_event(team_id, 'message', {'from_task_id': '', 'to_task_id': '', 'text': 'own report'})
        self.append_event(team_id, 'message', {'from_task_id': 'member-a', 'to_task_id': 'member-b', 'text': 'peer note'})
        self.assertIsNone(self.app._resume_team_coordinator(team_id))
        self.append_event(team_id, 'message', {'from_task_id': 'member-a', 'to_task_id': '', 'text': 'ready for review'})
        self.assertIsNotNone(self.app._resume_team_coordinator(team_id))
        self.wait(lambda: len(self.executions) == 2)

    def test_paused_cancelled_completed_states_never_wake(self):
        coordinator, team_id = self.initial()
        self.finish(coordinator)
        self.append_event(team_id)
        before = len(self.messages())
        for status in ('paused', 'cancelled', 'cancelling', 'completed'):
            with self.subTest(status=status):
                with self.app.teams._db(True) as db:
                    db.execute('UPDATE teams SET status=? WHERE id=?', (status, team_id))
                self.assertIsNone(self.app._resume_team_coordinator(team_id))
                self.assertIsNone(self.app._resume_team_coordinator(team_id, explicit=True))
        self.assertEqual(len(self.messages()), before)
        self.assertEqual(len(self.executions), 1)

    def test_running_or_failed_coordinator_requires_correct_resume_path(self):
        coordinator, team_id = self.initial()
        self.append_event(team_id)
        self.assertIsNone(self.app._resume_team_coordinator(team_id))
        self.assertIsNone(self.app._resume_team_coordinator(team_id, explicit=True))
        self.finish(coordinator, 'error')
        self.assertIsNone(self.app._resume_team_coordinator(team_id), 'failed coordinator is not silently restarted')
        self.assertIsNotNone(self.app._resume_team_coordinator(team_id, explicit=True))
        self.wait(lambda: len(self.executions) == 2)

    def test_http_resume_explicitly_restarts_paused_idle_team_without_new_event(self):
        coordinator, team_id = self.initial()
        self.finish(coordinator)
        self.assertEqual(self.request('POST', '/api/team', {'chat_id': self.chat['id'], 'action': 'pause'})[0], 200)
        before_users = [m['id'] for m in self.messages() if m['role'] == 'user']
        code, result = self.request('POST', '/api/team', {'chat_id': self.chat['id'], 'action': 'resume'})
        self.assertEqual(code, 200, result)
        self.wait(lambda: len(self.executions) == 2)
        self.assertTrue(self.executions[-1][1]['team_continuation'])
        self.assertEqual(self.app.teams.get(team_id)['status'], 'active')
        self.assertEqual(before_users, [m['id'] for m in self.messages() if m['role'] == 'user'])

    def test_explicit_budget_still_blocks_automatic_and_manual_resume(self):
        coordinator, team_id = self.initial()
        self.finish(coordinator)
        self.append_event(team_id)
        with patch.object(self.app.team_budget, 'check', return_value={'stop': True, 'reason': 'user budget'}):
            self.assertIsNone(self.app._resume_team_coordinator(team_id))
            self.assertIsNone(self.app._resume_team_coordinator(team_id, explicit=True))
        self.assertEqual(len(self.executions), 1)

    def test_manual_resume_failure_preserves_pause_and_picker_before_context_build(self):
        coordinator, team_id = self.initial()
        self.finish(coordinator)
        body = {'chat_id': self.chat['id']}
        self.assertEqual(self.request('POST', '/api/team', {**body, 'action': 'pause'})[0], 200)
        resume = {**body, 'action': 'resume'}
        original = self.app.teams.get(team_id)
        with patch.object(self.app.team_budget, 'check', return_value={'stop': True, 'reason': 'budget exhausted'}):
            code, error = self.request('POST', '/api/team', resume)
            self.assertEqual(code, 400, error)
            self.assertIn('budget exhausted', error['error'])
        with patch.object(self.app, '_source_fingerprint', return_value='different-source'):
            code, error = self.request('POST', '/api/team', resume)
            self.assertEqual(code, 400, error)
            self.assertIn('来源配置已变化', error['error'])
        self.assertEqual(self.app.teams.get(team_id)['revision'], original['revision'])
        ordinary = self.send('ordinary follow-up', mode='chat')
        self.finish(ordinary)
        with patch.object(self.app.store, 'build_context', side_effect=AssertionError('not authorized')):
            code, error = self.request('POST', '/api/team', resume)
        self.assertEqual(code, 400, error)
        self.assertIn('新的用户消息', error['error'])
        self.assertIsNone(self.app.team_selection(self.chat['id']))
        self.assertEqual(self.app.teams.get(team_id)['status'], 'paused')
        self.assertEqual(self.app.teams.get(team_id)['revision'], original['revision'])
        self.assertEqual(len(self.executions), 2)

    def test_pause_and_resume_dispatch_while_owner_running_does_not_start_twice(self):
        coordinator, team_id = self.initial()
        for action in ('pause', 'resume'):
            code, result = self.request('POST', '/api/team', {'chat_id': self.chat['id'], 'action': action})
            self.assertEqual(code, 200, result)
        state = self.app.teams.get(team_id)
        self.assertEqual((state['status'], state['coordinator']['run_id']), ('active', coordinator['id']))
        self.assertEqual(len(self.executions), 1)

    def ordinary_turn_cannot_authorize_continuation(self, mode):
        coordinator, team_id = self.initial()
        member = self.dispatch_member(coordinator)
        self.finish(coordinator)
        ordinary = self.send('Later ordinary human question', mode=mode)
        self.wait(lambda: len(self.executions) == 3)
        self.assertEqual(ordinary['mode'], mode)
        self.finish(ordinary)
        before = len(self.messages())
        self.finish(member)
        self.app.team_after_settle(member, member['team_request'])
        self.assertEqual(len(self.executions), 3)
        self.assertEqual(len(self.messages()), before)
        self.assertEqual(self.app.teams.get(team_id)['coordinator']['run_id'], coordinator['id'])
        self.assertEqual(self.app.teams.get(team_id)['settings']['source_message_id'],
                         coordinator['team_request']['source_message_id'])
        with self.assertRaisesRegex(ValueError, '新的用户消息|完全访问授权'):
            self.app._resume_team_coordinator(team_id, explicit=True)
        self.assertFalse(any(request.get('team_continuation') for _, request in self.executions))

    def test_later_chat_message_cannot_be_promoted_to_full_access(self):
        self.ordinary_turn_cannot_authorize_continuation('chat')

    def test_later_read_message_cannot_be_promoted_to_full_access(self):
        self.ordinary_turn_cannot_authorize_continuation('read')

    def test_shutdown_handover_prevents_any_new_coordinator(self):
        coordinator, team_id = self.initial()
        self.finish(coordinator)
        self.append_event(team_id)
        self.app.shutdown(handover=True)
        self.assertTrue(self.app._team_shutting_down)
        self.assertIsNone(self.app._resume_team_coordinator(team_id))
        self.assertIsNone(self.app._resume_team_coordinator(team_id, explicit=True))
        self.assertEqual(len(self.executions), 1)

    def test_pause_applied_while_context_is_built_is_rechecked_before_launch(self):
        coordinator, team_id = self.initial()
        self.finish(coordinator)
        self.append_event(team_id)
        build = self.app.store.build_context

        def pause_during_build(*args, **kwargs):
            result = build(*args, **kwargs)
            self.app.teams.call(coordinator['team_context'], 'pause', {})
            return result

        with patch.object(self.app.store, 'build_context', side_effect=pause_during_build):
            self.assertIsNone(self.app._resume_team_coordinator(team_id))
        self.assertEqual(self.app.teams.get(team_id)['status'], 'paused')
        self.assertEqual(len(self.executions), 1)

    def test_http_pause_serializes_with_coordinator_launch(self):
        coordinator, team_id = self.initial()
        self.finish(coordinator)
        self.append_event(team_id)
        entered, release, pause_started = threading.Event(), threading.Event(), threading.Event()
        resumed, paused, failures = [], [], []
        build = self.app.store.build_context

        def blocked_build(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise RuntimeError('test context release timed out')
            return build(*args, **kwargs)

        def launch():
            try: resumed.append(self.app._resume_team_coordinator(team_id))
            except Exception as error: failures.append(error)

        def pause():
            pause_started.set()
            try: paused.append(self.request('POST', '/api/team', {'chat_id': self.chat['id'], 'action': 'pause'}))
            except Exception as error: failures.append(error)

        with patch.object(self.app.store, 'build_context', side_effect=blocked_build):
            launch_thread = threading.Thread(target=launch)
            pause_thread = threading.Thread(target=pause)
            launch_thread.start()
            self.assertTrue(entered.wait(5))
            pause_thread.start()
            self.assertTrue(pause_started.wait(5))
            try:
                # A state mutation cannot commit between launch authorization and binding.
                self.assertEqual(self.app.teams.get(team_id)['status'], 'active')
            finally:
                release.set()
                launch_thread.join(5)
                pause_thread.join(5)
        self.assertFalse(launch_thread.is_alive())
        self.assertFalse(pause_thread.is_alive())
        self.assertFalse(failures, failures)
        self.assertIsNotNone(resumed[0])
        self.assertEqual(paused[0][0], 200, paused)
        self.assertEqual(self.app.teams.get(team_id)['status'], 'paused')
        self.assertIsNone(self.app._resume_team_coordinator(team_id))

    def test_http_cancel_stops_coordinator_as_well_as_members(self):
        coordinator, team_id = self.initial()
        member = self.dispatch_member(coordinator)
        code, result = self.request('POST', '/api/team', {'chat_id': self.chat['id'], 'action': 'cancel'})
        self.assertEqual(code, 200, result)
        self.assertTrue(coordinator['cancel'])
        self.assertTrue(member['cancel'])
        self.assertIsNone(self.app._resume_team_coordinator(team_id, explicit=True))
        self.assertEqual(len(self.executions), 2)

    def test_member_message_bridge_wakes_coordinator_before_member_settles(self):
        coordinator, team_id = self.initial()
        member = self.dispatch_member(coordinator)
        team = self.app.teams.get(team_id)
        self.app.teams.call(coordinator['team_context'], 'plan', {'expected_revision': team['revision'],
            'tasks': [{'id': 'peer-other', 'goal': 'another task', 'write_scope': ['other.txt'],
                      'criteria': [{'id': 'done', 'description': 'checked', 'kind': 'judgment'}]}]})
        self.finish(coordinator)
        peer = self.event(member, member['team_request'], 'message',
            {'to_task_id': 'peer-other', 'text': 'peer note'}, 'peer-note')
        self.assertNotIn('error', peer, peer)
        self.assertEqual(len(self.executions), 2)
        question = self.event(member, member['team_request'], 'message',
            {'text': 'Need a coordination decision before continuing'}, 'coordinator-question')
        self.assertNotIn('error', question, question)
        self.wait(lambda: len(self.executions) == 3, timeout=5)
        self.assertEqual(member['status'], 'running', 'member can wait while coordinator answers')
        self.assertTrue(self.executions[-1][1]['team_continuation'])

    def test_missing_in_memory_run_requires_persisted_complete_status(self):
        coordinator, team_id = self.initial()
        self.append_event(team_id)
        self.app.runs.pop(coordinator['id'])
        self.assertIsNone(self.app._resume_team_coordinator(team_id), 'pending after restart is not completion')
        self.assertEqual(len(self.executions), 1)
        self.finish(coordinator)
        resumed_id = self.app._resume_team_coordinator(team_id)
        self.assertIsNotNone(resumed_id)
        self.wait(lambda: len(self.executions) == 2)
        request = self.executions[-1][1]
        self.assertTrue(request['team_continuation'])
        self.assertEqual(request['source_message_id'], coordinator['team_request']['source_message_id'])

    def test_restart_does_not_silently_switch_changed_source(self):
        coordinator, team_id = self.initial()
        self.finish(coordinator)
        self.append_event(team_id)
        self.app.runs.pop(coordinator['id'])
        with patch.object(self.app, '_source_fingerprint', return_value='different-source-config'):
            with self.assertRaisesRegex(ValueError, '来源配置已变化'):
                self.app._resume_team_coordinator(team_id)
        self.assertEqual(len(self.executions), 1)


if __name__ == '__main__':
    unittest.main()
