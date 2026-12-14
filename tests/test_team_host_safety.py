"""Host-owned evidence, identity and launch boundaries; isolated data only."""
from __future__ import annotations

import hashlib
import json
import unittest
from unittest.mock import patch

from tests import test_team_runtime_integration as integration
from team_client import fingerprint, reply_path


class TeamHostSafetyTests(unittest.TestCase):
    # Reuse the real Workbench/HTTP fixture without inheriting its scenario tests.
    setUp = integration.TeamRuntimeIntegrationTests.setUp
    tearDown = integration.TeamRuntimeIntegrationTests.tearDown
    request = integration.TeamRuntimeIntegrationTests.request
    send = integration.TeamRuntimeIntegrationTests.send
    wait = integration.TeamRuntimeIntegrationTests.wait

    def team_owner(self):
        answer = self.app.store.add_message(self.chat['id'], 'assistant', 'Synthetic public receipt',
            'team_a', 'fixture-model', status='complete')
        run = {'id': 'host-test-coordinator', 'chat_id': self.chat['id'],
               'message_id': answer['id'], 'status': 'complete', 'cancel': False,
               'events': [], 'tools': []}
        settings = self.app.team_routes.settings(self.project['id'])
        settings['workspace'] = str(self.workspace)
        self.app.teams.ensure(self.chat['id'], self.project['id'], 'host boundary checks', settings,
            {'run_id': run['id'], 'chat_id': run['chat_id'], 'message_id': run['message_id'],
             'provider': 'team_a', 'model': 'fixture-model'})
        context = self.app.teams.context_for_chat(self.chat['id'], run['id'])
        request = {'data_dir': str(self.data), 'run_id': run['id'], 'chat_id': run['chat_id'],
            'assistant_message_id': run['message_id'], 'project_id': self.project['id'],
            'provider': 'team_a', 'model': 'fixture-model', 'team_context': context,
            'mode': 'full', 'source_fingerprint': 'synthetic-host-source'}
        return run, request, context

    def receipt(self, context, message_id, payload, call_id='host-check', name='run_command'):
        self.app.store.save_tools(message_id, [{'name': name, 'arguments': {}, 'call_id': call_id,
                                                'status': 'complete', 'result': payload}])
        return self.app._team_evidence(context, [{'message_id': message_id, 'call_id': call_id}], '')[0]

    def event(self, run, request, action, args, call_id='host-event'):
        arguments = {'action': action, 'args': args}
        target = reply_path(request, call_id)
        self.app.handle_team_event(run, request, {'call_id': call_id, 'arguments': arguments,
            'request_sha256': fingerprint(request, call_id, arguments)})
        self.wait(target.exists, timeout=5)
        return json.loads(target.read_text(encoding='utf-8'))

    def test_failed_evidence_persistence_is_never_successful(self):
        run, _, context = self.team_owner()
        for scope in ('envelope', 'result'):
            for flag in ('evidence_saved', 'output_archived'):
                with self.subTest(scope=scope, flag=flag):
                    payload = {'ok': True, 'result': {'exit_code': 0, 'stdout': 'passed'}}
                    (payload if scope == 'envelope' else payload['result'])[flag] = False
                    result = self.receipt(context, run['message_id'], payload)
                    self.assertFalse(result['successful'])
        self.assertTrue(self.receipt(context, run['message_id'],
            {'ok': True, 'result': {'exit_code': 0, 'stdout': 'passed'}})['successful'])

    def test_unarchived_truncated_receipt_is_not_successful(self):
        run, _, context = self.team_owner()
        result = self.receipt(context, run['message_id'],
            {'ok': True, 'truncated': True, 'preview': 'success',
             'result': {'exit_code': 0}}, name='search_files')
        self.assertFalse(result['successful'])

    def projected(self, run, payload, call_id='projected-check'):
        reference = self.app.store.save_command_output(run['chat_id'], 'team_a', 'fixture-model',
            run['message_id'], call_id, payload)
        return {'ok': payload['ok'], 'truncated': True, 'preview': 'short preview',
                'full_result_evidence': reference}, call_id

    def test_complete_archive_makes_truncated_preview_usable(self):
        run, _, context = self.team_owner()
        payload = {'ok': True, 'result': {'matches': ['actual result'] * 6000}}
        preview, call_id = self.projected(run, payload)
        result = self.receipt(context, run['message_id'], preview, call_id, name='search_files')
        self.assertTrue(result['successful'])
        with self.app.store._connection() as db:
            _, full_text, _ = self.app.store._history_evidence_data(db, run['chat_id'],
                'team_a', 'fixture-model', run['message_id'], call_id)
        self.assertEqual(json.loads(full_text), payload)
        self.assertEqual(result['receipt_sha256'], hashlib.sha256(full_text.encode()).hexdigest())
        self.assertNotEqual(full_text, preview['preview'])

    def test_archived_failure_cannot_be_hidden_by_successful_preview(self):
        run, _, context = self.team_owner()
        for flag in ('evidence_saved', 'output_archived'):
            with self.subTest(flag=flag):
                payload = {'ok': True, 'result': {flag: False, 'matches': ['actual result'] * 6000}}
                preview, call_id = self.projected(run, payload, 'projected-' + flag)
                result = self.receipt(context, run['message_id'], preview, call_id, name='search_files')
                self.assertFalse(result['successful'], 'full archived payload remains authoritative')

    def test_old_coordinator_cannot_read_evidence_after_rebind(self):
        run, request, context = self.team_owner()
        self.receipt(context, run['message_id'],
            {'ok': True, 'result': {'exit_code': 0, 'stdout': 'public result'}})
        args = {'message_id': run['message_id'], 'call_id': 'host-check'}
        current = self.event(run, request, 'evidence', args, 'before-rebind')
        self.assertIn('result', current, current)
        self.app.teams.ensure(self.chat['id'], self.project['id'], coordinator={
            'run_id': 'new-host-coordinator', 'chat_id': self.chat['id'],
            'provider': 'team_a', 'model': 'fixture-model'})
        stale = self.event(run, request, 'evidence', args, 'after-rebind')
        self.assertIn('error', stale, stale)
        self.assertNotIn('result', stale)
        self.assertRegex(stale['error'], '主负责人运行已变更|归属已变化')

    def test_coordinator_bind_error_does_not_leave_running_ghost(self):
        with patch.object(self.app, 'bind_team_request', side_effect=ValueError('synthetic bind failure')):
            code, result = self.request('POST', '/api/send', {'chat_id': self.chat['id'],
                'provider': 'team_a', 'model': 'fixture-model', 'mode': 'team', 'text': 'TEAM_IDLE'})
        self.assertEqual(code, 400, result)
        self.assertIn('synthetic bind failure', result['error'])
        self.assertFalse(any(r['status'] == 'running' for r in self.app.runs.values()))
        self.assertEqual(self.app._executing_count(), 0)
        self.assertTrue(all(r.get('process') is None for r in self.app.runs.values()))
        messages = self.request('GET', '/api/chat?id=' + self.chat['id'])[1]['chat']['messages']
        answer = next(m for m in reversed(messages) if m['role'] == 'assistant')
        self.assertEqual(answer['status'], 'error')
        self.assertIn('synthetic bind failure', answer['content'])
        recovered = self.send('ordinary after failed bind', mode='chat')
        self.wait(lambda: recovered['status'] != 'running')
        self.assertEqual(recovered['status'], 'complete')

    def test_revoked_route_cannot_dispatch_again_or_launch_from_stale_catalog(self):
        coordinator = self.send('TEAM_IDLE')
        self.wait(lambda: coordinator.get('process') is not None)
        context = coordinator['team_context']
        team = self.app.teams.get(context['team_id'])
        stale_route = next(r for r in self.app._team_route_catalog(team) if r['provider'] == 'team_b')
        self.app.teams.call(context, 'plan', {'expected_revision': team['revision'], 'tasks': [
            {'id': 'hold-before', 'goal': 'keep prior authorized work', 'write_scope': ['hold-before.started'],
             'route_id': 'team_b::fixture-model',
             'criteria': [{'id': 'done', 'description': 'work is done', 'kind': 'judgment'}]},
            {'id': 'hold-after', 'goal': 'must not start after route revoked', 'write_scope': ['hold-after.started'],
             'route_id': 'team_b::fixture-model',
             'criteria': [{'id': 'done', 'description': 'work is done', 'kind': 'judgment'}]}]})
        started = self.app.teams.call(context, 'dispatch', {'task_ids': ['hold-before']})
        self.assertEqual(started['started_count'], 1)
        self.wait(lambda: (self.workspace / 'hold-before.started').exists())
        settings = self.app.team_routes.settings(self.project['id'])
        code, saved = self.request('POST', '/api/team/settings', {'project_id': self.project['id'],
            'settings': {'revision': settings['revision'], 'allowed_routes': ['team_a::fixture-model']}})
        self.assertEqual(code, 200, saved)
        result = self.event(coordinator, coordinator['team_request'], 'dispatch',
                            {'task_ids': ['hold-after']}, 'dispatch-after-revoke')
        self.assertNotIn('error', result, result)
        self.assertEqual(result['result']['started_count'], 0)
        self.assertIn('允许路线', result['result']['waiting'][0]['reason'])
        self.assertFalse((self.workspace / 'hold-after.started').exists())
        previous = self.app.runs[started['started'][0]['handle']['run_id']]
        self.assertEqual(previous['status'], 'running', 'revocation affects new dispatches')
        run_ids = set(self.app.runs)
        with self.assertRaisesRegex(ValueError, '不可用|允许集合'):
            self.app._start_team_task(team, {'id': 'hold-stale', 'title': 'stale route'}, stale_route, 'task')
        self.assertEqual(set(self.app.runs), run_ids)


if __name__ == '__main__':
    unittest.main()
