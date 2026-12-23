"""Live HTTP settings, host tool receipts and synthetic launches. No model requests."""
import unittest
from unittest.mock import patch

from tests import test_team_host_safety as fixture


class DispatchCostTests(unittest.TestCase):
    setUp = fixture.TeamHostSafetyTests.setUp
    tearDown = fixture.TeamHostSafetyTests.tearDown
    request = fixture.TeamHostSafetyTests.request
    team_owner = fixture.TeamHostSafetyTests.team_owner
    event = fixture.TeamHostSafetyTests.event
    wait = fixture.TeamHostSafetyTests.wait

    def set_policy(self, enabled):
        settings = self.app.team_routes.settings(self.project['id'])
        code, response = self.request('POST', '/api/team/settings', {'project_id': self.project['id'],
            'settings': {'revision': settings['revision'], 'pause_on_unknown_cost': enabled}})
        self.assertEqual(code, 200, response)
        self.assertIs(response['settings']['pause_on_unknown_cost'], enabled)

    def test_unknown_cost_holds_batch_between_launches_and_toggle_releases(self):
        self.set_policy(True)
        run, request, context = self.team_owner()
        identity = context['team_id']
        team = self.app.teams.get(identity)
        self.app.teams.call(context, 'plan', {'expected_revision': team['revision'], 'tasks': [
            {'id': name, 'goal': 'synthetic member', 'route_id': 'team_b::fixture-model',
             'write_scope': [name + '.txt'], 'criteria': [
                 {'id': 'done', 'description': 'inspect result', 'kind': 'judgment'}]} for name in ('first', 'second')]})

        def fake_start(team, task, route, package):
            self.app.team_budget.start(identity, task['id'], {**route, 'billing_kind': 'metered', 'price': None})
            self.app.team_budget.observe(identity, task['id'], usage={'step': 1, 'raw': {'output_tokens': 100}})
            return {'run_id': task['id'], 'chat_id': 'chat-' + task['id']}

        with patch.object(self.app.teams, 'start_task', fake_start), \
                patch.object(self.app.teams, 'inspect_run', return_value={'status': 'running'}), \
                patch.object(self.app, 'cancel') as cancel:
            result = self.event(run, request, 'dispatch', {'task_ids': ['first', 'second']}, 'batch')
            self.assertNotIn('error', result, result)
            self.assertEqual(result['result']['started_count'], 1, result)
            self.assertIn('暂停新派发', result['result']['waiting'][0]['reason'])
            self.assertEqual(self.app.teams.get(identity)['tasks'][1]['attempts'], [])
            overview = self.event(run, request, 'overview', {}, 'cost')
            self.assertNotIn('error', overview, overview)
            self.assertIs(overview['result']['policy']['pause_on_unknown_cost'], True)
            self.assertIs(overview['result']['policy']['use_role_scores'], True)
            self.assertTrue(overview['result']['cost']['dispatch_paused'])
            self.assertIn('暂停新派发', self.event(run, request, 'dispatch', {}, 'blocked')['error'])
            state = self.request('GET', '/api/team?chat_id=' + self.chat['id'])[1]['team']
            self.assertTrue(state['cost']['dispatch_paused'])
            self.assertEqual(state['status'], 'active')
            self.set_policy(False)
            state = self.request('GET', '/api/team?chat_id=' + self.chat['id'])[1]['team']
            self.assertFalse(state['cost']['dispatch_paused'])
            resumed = self.event(run, request, 'dispatch', {'task_ids': ['second']}, 'released')
            self.assertEqual(resumed['result']['started_count'], 1)
            cancel.assert_not_called()

    def test_changed_upstream_at_launch_is_rejected_before_worker_creation(self):
        team = {'settings': {'review_policy': 'upstream'}}
        selected = {'route_id': 'synthetic', 'upstream': 'First'}
        changed = {**selected, 'upstream': 'Second'}
        with patch.object(self.app, '_team_route_catalog', return_value=[changed]), \
                patch.object(self.app.store, 'create_chat') as create:
            with self.assertRaisesRegex(ValueError, '上游已变化'):
                self.app._start_team_task(team, {}, selected, 'test')
            create.assert_not_called()
