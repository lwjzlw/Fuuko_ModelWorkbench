"""Ordinary vs. chat-local team choices, tested through the isolated desktop server."""
import unittest
from unittest.mock import patch

from tests import test_team_resume as resume


class TeamSelectionFlowTests(unittest.TestCase):
    setUp = resume.TeamResumeTests.setUp
    tearDown = resume.TeamResumeTests.tearDown
    request = resume.TeamResumeTests.request
    capture = resume.TeamResumeTests.capture
    finish = resume.TeamResumeTests.finish
    wait = resume.TeamResumeTests.wait

    def local(self):
        local = {'mode': 'chat', 'settings': {'coordinator': {'route_id': 'team_b::fixture-model'},
                                             'strategy': 'time', 'role_bindings': {'secretary': {'effort': 'auto'}}}}
        code, result = self.request('POST', '/api/team/selection', {'chat_id': self.chat['id'], 'selection': local})
        self.assertEqual(code, 200, result)
        return result['selection']

    def test_chat_and_team_switch_share_transaction(self):
        saved = self.local()
        chat_id = self.chat['id']
        before = self.app.store.chat_header(chat_id)
        # Fail the second write after the selection row has already been changed.
        with self.app.store._connection() as db:
            db.execute("CREATE TRIGGER fail_update BEFORE UPDATE OF provider ON chats BEGIN SELECT RAISE(ABORT,'test'); END")
        payload = {'id': chat_id, 'provider': 'team_b', 'model': 'fixture-model', 'select_ordinary': True}
        code, _ = self.request('POST', '/api/chat/update', payload)
        self.assertEqual(code, 400)
        self.assertEqual(self.app.team_selection(chat_id), saved)
        self.assertEqual(self.app.store.chat_header(chat_id), before)
        with self.app.store._connection() as db:
            db.execute('DROP TRIGGER fail_update')
        code, result = self.request('POST', '/api/chat/update', payload)
        self.assertEqual(code, 200, result)
        self.assertIsNone(self.app.team_selection(chat_id))
        self.assertEqual(self.app.store.chat_header(chat_id)['provider'], 'team_b')

    def test_chat_reference_detects_selection_change_during_request(self):
        self.local()
        prepare = self.app.prepare_team_request
        def changed(body):
            resolved = prepare(body)
            self.app._save_team_selection(self.chat['id'], {'mode': 'auto'})
            return resolved
        with patch.object(self.app, 'prepare_team_request', side_effect=changed):
            code, result = self.request('POST', '/api/send', {'chat_id': self.chat['id'], 'mode': 'team',
                    'team_config': {'mode': 'chat'}, 'text': 'Should not be accepted'})
        self.assertEqual(code, 400)
        self.assertIn('配置已变化', str(result))
        self.assertEqual(self.app.team_selection(self.chat['id']), {'mode': 'auto'})
        self.assertFalse(self.app.store.get_chat(self.chat['id'])['messages'])

    def test_local_changes_do_not_rewrite_project_or_named_configs(self):
        project_id = self.project['id']
        initial = self.app.team_routes.settings(project_id)
        listing = self.app.team_presets.listing(project_id)
        selection = self.local()
        self.assertEqual(self.app.team_presets.listing(project_id), listing)
        for choice in [selection, {'mode': 'chat'}]:
            code, response = self.request('POST', '/api/send', {'chat_id': self.chat['id'], 'provider': 'team_a',
                'model': 'fixture-model', 'mode': 'team', 'team_config': choice, 'text': 'Local config'})
            self.assertEqual(code, 200, response)
            run = self.app.runs[response['run_id']]
            self.wait(lambda: any(r['id'] == run['id'] for r, _ in self.executions))
            self.assertEqual(run['provider'], 'team_b')
            team = self.app.teams.get(run['team_id'])
            self.assertEqual(team['settings']['strategy'], 'time')
            self.assertEqual(team['settings']['role_bindings']['secretary'], {'effort': 'auto'})
            self.assertNotIn('_coordinator_capability', team['settings'])
            self.finish(run)
            self.assertEqual(self.app.team_selection(self.chat['id']), selection)
        self.assertEqual(self.app.team_routes.settings(project_id), initial)
        self.assertEqual(self.app.team_presets.listing(project_id)['presets'], listing['presets'])
        self.assertEqual(len(self.app.team_presets.listing(project_id)['history']), 1)
