"""Model-picker team configuration persistence and execution binding, without upstream calls."""
import copy
import json
import unittest
from unittest.mock import patch

from tests import test_team_resume as resume


class TeamConfigRuntimeTests(unittest.TestCase):
    setUp = resume.TeamResumeTests.setUp
    tearDown = resume.TeamResumeTests.tearDown
    capture = resume.TeamResumeTests.capture
    request = resume.TeamResumeTests.request
    send = resume.TeamResumeTests.send
    wait = resume.TeamResumeTests.wait
    initial = resume.TeamResumeTests.initial
    finish = resume.TeamResumeTests.finish
    append_event = resume.TeamResumeTests.append_event
    messages = resume.TeamResumeTests.messages
    dispatch_member = resume.TeamResumeTests.dispatch_member

    def save_preset(self, **changes):
        from team_routes import DEFAULTS
        settings = {k: copy.deepcopy(v) for k, v in self.app.team_routes.settings(self.project['id']).items() if k in DEFAULTS}
        settings.update(coordinator={'route_id': 'team_b::fixture-model'}, strategy='quality')
        settings.update(changes)
        listed = self.app.team_presets.listing(self.project['id'])
        code, result = self.request('POST', '/api/team/presets', {
            'project_id': self.project['id'], 'action': 'save', 'revision': listed['revision'],
            'name': '跨来源配置', 'settings': settings})
        self.assertEqual(code, 200, result)
        return result['presets'][-1]

    def send_preset(self, preset, **overrides):
        code, result = self.request('POST', '/api/send', {'chat_id': self.chat['id'], 'provider': 'team_a',
            'model': 'fixture-model', 'mode': 'team', 'team_config': {'mode': 'preset', 'id': preset['id']},
            'text': 'Use the saved team', **overrides})
        self.assertEqual(code, 200, result)
        run = self.app.runs[result['run_id']]
        self.wait(lambda: any(r['id'] == run['id'] for r, _ in self.executions))
        return run

    def test_preset_resolves_real_coordinator_before_context_and_history(self):
        preset = self.save_preset()
        run = self.send_preset(preset)
        request = run['team_request']
        self.assertEqual((request['provider'], request['model'], request['mode']), ('team_b', 'fixture-model', 'full'))
        self.assertEqual(self.app.store.chat_header(self.chat['id'])['provider'], 'team_b')
        self.assertEqual({m['provider'] for m in self.messages()}, {'team_b'})
        self.assertEqual(self.app.team_selection(self.chat['id'])['id'], preset['id'])
        history = self.app.team_presets.listing(self.project['id'])['history']
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]['settings']['coordinator']['route_id'], 'team_b::fixture-model')

    def test_snapshot_survives_settings_edit_for_dispatch_cost_and_resume(self):
        preset = self.save_preset(route_profiles={'team_b::fixture-model': {
            'price': {'currency': 'CNY', 'per_request': 0}, 'preferred_for': ['integration']}})
        run = self.send_preset(preset)
        team_id = run['team_id']
        current = self.app.team_routes.settings(self.project['id'])
        code, result = self.request('POST', '/api/team/settings', {'project_id': self.project['id'], 'settings': {
            'revision': current['revision'], 'strategy': 'cash', 'allowed_routes': ['team_a::fixture-model'],
            'route_profiles': {'team_b::fixture-model': {'enabled': False}}, 'max_steps': 1}})
        self.assertEqual(code, 200, result)
        team = self.app.teams.get(team_id)
        self.assertEqual(team['settings']['strategy'], 'quality')
        self.assertIsNone(team['settings']['max_steps'])
        routes = self.app._team_route_catalog(team)
        b = next(r for r in routes if r['provider'] == 'team_b')
        self.assertEqual(b['price']['per_request'], 0)
        self.finish(run)
        self.append_event(team_id)
        resumed = self.app._resume_team_coordinator(team_id)
        self.assertIsNotNone(resumed)
        self.assertEqual(self.app.runs[resumed]['provider'], 'team_b')
        self.assertEqual(self.app.teams.get(team_id)['settings']['strategy'], 'quality')

    def test_history_replays_actual_coordinator(self):
        run = self.send_preset(self.save_preset())
        self.finish(run)
        entry = self.app.team_presets.listing(self.project['id'])['history'][0]
        code, result = self.request('POST', '/api/send', {'chat_id': self.chat['id'], 'provider': 'team_a',
            'model': 'fixture-model', 'mode': 'team', 'team_config': {'mode': 'history', 'id': entry['id']}, 'text': 'Reuse history'})
        self.assertEqual(code, 200, result)
        self.assertEqual(self.app.runs[result['run_id']]['provider'], 'team_b')

    def test_plain_selection_blocks_wakeup_without_a_new_human_message(self):
        run, team_id = self.initial()
        self.finish(run)
        before = self.messages()
        code, result = self.request('POST', '/api/team/selection', {'chat_id': self.chat['id'], 'selection': None})
        self.assertEqual(code, 200, result)
        self.append_event(team_id)
        self.assertIsNone(self.app._resume_team_coordinator(team_id))
        self.assertEqual(self.messages(), before)
        self.assertIsNone(self.app.team_selection(self.chat['id']))
        # Fresh access reads durable null; legacy fallback cannot resurrect it.
        self.app.init_project_teams()
        self.assertIsNone(self.app.team_selection(self.chat['id']))
        code, data = self.request('GET', '/api/chat?id=' + self.chat['id'])
        self.assertEqual(code, 200, data)
        self.assertIsNone(data['chat']['team_selection'])

    def test_legacy_team_fallback_and_explicit_plain_send(self):
        run, team_id = self.initial()
        self.finish(run)
        with self.app.teams._db(True) as db:
            db.execute('DELETE FROM team_chat_selection WHERE chat_id=?', (self.chat['id'],))
        self.assertEqual(self.app.team_selection(self.chat['id'])['mode'], 'auto')
        ordinary = self.send('ordinary full turn', mode='full')
        self.assertIsNone(self.app.team_selection(self.chat['id']))
        self.assertNotIn('team_context', ordinary)

    def test_deleted_preset_fails_before_acceptance(self):
        preset = self.save_preset()
        self.app.team_presets.remove(preset['id'], self.app.team_presets.listing()['revision'])
        code, result = self.request('POST', '/api/send', {'chat_id': self.chat['id'], 'provider': 'team_a',
            'model': 'fixture-model', 'mode': 'team', 'team_config': {'mode': 'preset', 'id': preset['id']}, 'text': 'do not accept'})
        self.assertEqual(code, 400, result)
        self.assertEqual(self.messages(), [])
        self.assertEqual(self.app.team_presets.listing()['history'], [])
        self.assertEqual(self.executions, [])

    def test_automatic_selection_and_explicit_body_precedence(self):
        preset = self.save_preset()
        code, result = self.request('POST', '/api/team/selection', {'chat_id': self.chat['id'],
            'selection': {'mode': 'preset', 'id': preset['id']}})
        self.assertEqual(code, 200, result)
        body, settings = self.app.prepare_team_request({'chat_id': self.chat['id'], 'provider': 'team_a',
            'model': 'fixture-model', 'team_config': {'mode': 'auto'}})
        self.assertEqual(body['provider'], 'team_a')
        self.assertEqual(settings['team_config']['mode'], 'auto')
        current = self.app.team_routes.settings(self.project['id'])
        self.app.team_routes.save_settings({'revision': current['revision'], 'allowed_routes': ['team_b::fixture-model']}, self.project['id'])
        body, settings = self.app.prepare_team_request({'chat_id': self.chat['id'], 'provider': 'team_a',
            'model': 'fixture-model', 'team_config': {'mode': 'auto'}})
        self.assertEqual(body['provider'], 'team_b')
        body, _ = self.app.prepare_team_request({'chat_id': self.chat['id'],
            'team_config': {'mode': 'auto'}})
        self.assertEqual(body['provider'], 'team_b')

    def test_preset_cas_conflict_is_http_409(self):
        self.save_preset()
        code, result = self.request('POST', '/api/team/presets', {'action': 'save', 'revision': 0,
            'name': 'stale edit', 'settings': {}})
        self.assertEqual(code, 409, result)

    def test_preset_route_effort_replaces_unrelated_old_effort(self):
        preset = self.save_preset(coordinator={}, route_profiles={'team_a::fixture-model': {'effort': 'high'}})
        body, settings = self.app.prepare_team_request({'chat_id': self.chat['id'], 'provider': 'team_a',
            'model': 'fixture-model', 'effort': 'low', 'team_config': {'mode': 'preset', 'id': preset['id']}})
        self.assertEqual(body['effort'], 'high')
        self.assertEqual(settings['team_config']['id'], preset['id'])

    def test_explicit_coordinator_effort_survives_restart_without_in_memory_request(self):
        preset = self.save_preset(route_profiles={'team_b::fixture-model': {'effort': 'high'}})
        with patch.object(self.app, 'effort_capability', return_value={'mode': 'level', 'options': [{'value': 'high'}]}):
            run = self.send_preset(preset)
        self.assertEqual(run['team_request']['effort'], 'high')
        self.finish(run)
        self.append_event(run['team_id'])
        self.app.runs.pop(run['id'])
        resumed = self.app._resume_team_coordinator(run['team_id'])
        self.assertIsNotNone(resumed)
        self.wait(lambda: any(r['id'] == resumed for r, _ in self.executions))
        self.assertEqual(self.app.runs[resumed]['team_request']['effort'], 'high')

    def test_actual_auto_effort_is_used_by_route_observation_after_resume(self):
        self.app.store.update_chat(self.chat['id'], effort='high')
        with patch.object(self.app, 'effort_capability', return_value={'mode': 'level', 'options': [{'value': 'high'}]}):
            run, team_id = self.initial()
        self.assertEqual(run['team_request']['effort'], 'high')
        self.assertEqual(run['team_route']['effort'], 'high')
        fingerprint = run['team_route']['config_fingerprint']
        self.finish(run)
        current = self.app.team_routes.settings(self.project['id'])
        self.app.team_routes.save_settings({'revision': current['revision'],
            'route_profiles': {'team_a::fixture-model': {'effort': 'low'}}}, self.project['id'])
        self.append_event(team_id)
        resumed_id = self.app._resume_team_coordinator(team_id)
        resumed = self.app.runs[resumed_id]
        self.assertEqual(resumed['team_request']['effort'], 'high')
        self.assertEqual(resumed['team_route']['effort'], 'high')
        self.assertEqual(resumed['team_route']['config_fingerprint'], fingerprint)

    def test_send_override_and_explicit_reset_last_one_human_turn(self):
        key = 'team_b::fixture-model'
        self.app.store.update_chat(self.chat['id'], effort='low')
        preset = self.save_preset(coordinator={'route_id': key, 'effort': 'high'},
                                  route_profiles={key: {'effort': 'low'}})
        run = self.send_preset(preset, team_effort='medium', effort='low')
        self.assertEqual(run['team_request']['effort'], 'medium')
        self.assertEqual(run['team_route']['effort'], 'medium')
        self.assertEqual(self.app.store.chat_header(self.chat['id'])['effort'], 'low')
        self.finish(run)
        reset = self.send_preset(preset, team_effort='', effort='high')
        self.assertNotIn('effort', reset['team_request'])
        self.assertEqual(reset['team_route']['effort'], '')
        self.assertEqual(self.app.store.chat_header(self.chat['id'])['effort'], 'low')
        self.finish(reset)
        self.append_event(reset['team_id'])
        self.app.runs.pop(reset['id'])
        resumed = self.app.runs[self.app._resume_team_coordinator(reset['team_id'])]
        self.assertEqual(resumed['team_request'].get('effort', ''), '')
        self.assertEqual(resumed['team_route']['config_fingerprint'], reset['team_route']['config_fingerprint'])
        self.finish(resumed)
        fresh = self.send_preset(preset)
        self.assertEqual(fresh['team_request']['effort'], 'high')
        self.assertEqual(self.app.teams.get(fresh['team_id'])['settings']['route_profiles'][key]['effort'], 'low')

    def test_same_model_efforts_are_separate_in_budget_observations_and_attempt(self):
        key = 'team_b::fixture-model'
        preset = self.save_preset(coordinator={'route_id': key, 'effort': 'high'},
                                  route_profiles={key: {'effort': 'low'}}, allowed_routes=[key])
        run = self.send_preset(preset)
        member = self.dispatch_member(run)
        self.assertEqual(run['team_request']['effort'], 'high')
        self.assertEqual(member['team_request']['effort'], 'low')
        self.assertEqual(run['team_route']['route_id'], member['team_route']['route_id'])
        attempt = self.app.teams.get(run['team_id'])['tasks'][0]['attempts'][0]
        self.assertEqual(attempt['route']['effort'], 'low')
        with self.app.team_budget.connection() as db:
            saved = {r['run_id']: json.loads(r['route_json'])['config_fingerprint']
                     for r in db.execute('SELECT run_id,route_json FROM budget_runs WHERE team_id=?', (run['team_id'],))}
        self.assertNotEqual(saved[run['id']], saved[member['id']])
        for live in (run, member):
            self.assertEqual(saved[live['id']], live['team_route']['config_fingerprint'])
        self.finish(member)
        member.pop('team_route')  # A worker adopted after a restart.
        with patch.object(self.app.team_routes, 'record_observation') as record:
            self.app.team_after_settle(member, member['team_request'])
        self.assertEqual(record.call_args.kwargs['config_fingerprint'], saved[member['id']])

    def test_history_replays_explicit_default_while_blank_preset_inherits_route(self):
        key = 'team_b::fixture-model'
        preset = self.save_preset(coordinator={'route_id': key, 'effort': ''},
                                  route_profiles={key: {'effort': 'high'}}, allowed_routes=[key])
        run = self.send_preset(preset)
        self.assertEqual(run['team_request']['effort'], 'high')
        self.finish(run)
        reset = self.send_preset(preset, team_effort='')
        self.finish(reset)
        entry = self.app.team_presets.listing(self.project['id'])['history'][0]
        self.assertEqual(entry['settings']['coordinator']['effort'], '')
        replay = self.send_preset(preset, team_config={'mode': 'history', 'id': entry['id']})
        self.assertEqual(replay['provider'], 'team_b')
        self.assertNotIn('effort', replay['team_request'])
        self.assertEqual(replay['team_route']['config_fingerprint'], reset['team_route']['config_fingerprint'])
        member = self.dispatch_member(replay)
        self.assertEqual(member['team_request']['effort'], 'high')

    def test_effort_only_coordinator_uses_compatible_allowed_model_and_falls_back(self):
        import reasoning_effort
        preset = self.save_preset(coordinator={'effort': 'high'})
        reasoning_effort.record(self.data, 'team_a', 'fixture-model', 'high', {'ok': False})
        run = self.send_preset(preset)
        self.assertEqual((run['provider'], run['team_request']['effort']), ('team_b', 'high'))
        self.finish(run)
        reasoning_effort.record(self.data, 'team_b', 'fixture-model', 'high', {'ok': False})
        fallback = self.send_preset(preset)
        self.assertEqual(fallback['provider'], 'team_a')
        self.assertNotIn('effort', fallback['team_request'])
        self.assertEqual(fallback['team_route']['effort'], '')
        self.assertTrue(any('本轮使用来源默认' in e.get('text', '') for e in fallback['events']))

    def test_auto_coordinator_and_role_without_route_or_member_pool(self):
        preset = self.save_preset(coordinator={'effort': 'auto'}, allowed_routes=[],
                                  role_bindings={'secretary': {'effort': 'auto'}})
        run = self.send_preset(preset, text='审查跨模块迁移')
        self.assertEqual((run['provider'], run['team_request']['effort']), ('team_a', 'high'))
        self.assertIn('自动选模', run['team_request']['team_role_bindings']['secretary'])
        state = self.app.teams.get(run['team_id'])
        self.app.teams.call(run['team_context'], 'plan', {'expected_revision': state['revision'], 'tasks': [{
            'id': 'summary', 'title': '摘要', 'goal': '摘要', 'role': 'secretary',
            'criteria': [{'id': 'done', 'description': '已核对'}]}]})
        result = self.app.teams.call(run['team_context'], 'dispatch', {})
        self.assertEqual(result['started_count'], 1, result)
        member = self.app.runs[result['started'][0]['handle']['run_id']]
        self.assertEqual((member['provider'], member['team_request']['effort']), ('team_a', 'low'))
        self.assertEqual(member['team_route']['effort'], 'low')
        self.finish(member)
        self.finish(run)
        override = self.send_preset(preset, team_effort='medium', text='审查跨模块迁移')
        self.assertEqual(override['team_request']['effort'], 'medium')

    def test_auto_effort_prefers_adjustable_candidate_without_switching_fixed_model(self):
        def capability(provider, model):
            if provider == 'team_a':
                return {'mode': 'none', 'options': []}
            return {'mode': 'level', 'options': [{'value': 'medium', 'status': 'declared'}]}
        preset = self.save_preset(coordinator={'effort': 'auto'})
        with patch.object(self.app, 'effort_capability', side_effect=capability):
            run = self.send_preset(preset)
            self.assertEqual((run['provider'], run['team_request']['effort']), ('team_b', 'medium'))
            self.finish(run)
            fixed = self.save_preset(coordinator={'route_id': 'team_a::fixture-model', 'effort': 'auto'})
            run = self.send_preset(fixed)
            self.assertEqual(run['provider'], 'team_a')
            self.assertEqual(run['team_route']['effort'], '')
            self.assertTrue(any('使用来源默认' in e.get('text', '') for e in run['events']))

    def test_automatic_coordinator_avoids_known_failure_but_keeps_current_exact_model(self):
        import providers
        rows = copy.deepcopy(providers.providers())
        first = next(item for item in rows if item['id'] == 'team_a')
        body = {'chat_id': self.chat['id'], 'provider': 'team_a', 'model': 'fixture-model'}
        preset = self.save_preset(coordinator={'route_id': 'team_a::fixture-model'})
        with patch.object(providers, 'providers', return_value=rows):
            for flag, value in (('picker_unavailable', True), ('picker_unavailable_models', ['fixture-model'])):
                with self.subTest(flag=flag), patch.dict(first, {flag: value}):
                    selected, _ = self.app.prepare_team_request(body)
                    self.assertEqual(selected['provider'], 'team_b')
                    fixed, _ = self.app.prepare_team_request({**body,
                        'team_config': {'mode': 'preset', 'id': preset['id']}})
                    self.assertEqual(fixed['provider'], 'team_a')
            with patch.dict(first, picker_filtered=True, models_loaded=True, models=[]):
                self.assertEqual(self.app.prepare_team_request(body)[0]['provider'], 'team_a')
                self.assertEqual(self.app.prepare_team_request({'chat_id': self.chat['id']})[0]['provider'], 'team_a')
            rows.remove(first)
            self.assertEqual(self.app.prepare_team_request(body)[0]['provider'], 'team_b')

    def test_effort_never_switches_back_to_failed_coordinator_to_get_a_level(self):
        import providers
        rows = copy.deepcopy(providers.providers())
        next(item for item in rows if item['id'] == 'team_a')['picker_unavailable'] = True
        with patch.object(providers, 'providers', return_value=rows), patch.object(
                self.app, 'effort_capability', return_value={'mode': 'none', 'options': []}) as capability:
            for requested in ('auto', 'high'):
                with self.subTest(requested=requested):
                    capability.reset_mock()
                    result, settings = self.app.prepare_team_request({'chat_id': self.chat['id'], 'provider': 'team_a',
                        'model': 'fixture-model', 'team_effort': requested})
                    self.assertEqual((result['provider'], result['effort']), ('team_b', ''))
                    self.assertIn('来源默认', settings['coordinator_effort_notice'])
                    capability.assert_called_once_with('team_b', 'fixture-model')

    def test_member_rechecks_changed_capability_before_launch(self):
        key = 'team_b::fixture-model'
        preset = self.save_preset(allowed_routes=[key], route_profiles={key: {'effort': 'high'}})
        run = self.send_preset(preset)
        with patch.object(self.app, 'effort_capability', return_value={'mode': 'none', 'options': []}):
            member = self.dispatch_member(run)
        attempt = self.app.teams.get(run['team_id'])['tasks'][0]['attempts'][0]
        self.assertEqual(attempt['selection']['requested_effort'], 'high')
        self.assertEqual(attempt['selection']['effective_effort'], '')
        self.assertIn('来源默认', attempt['selection']['effort_reason'])
        self.assertNotIn('effort', member['team_request'])
        self.assertEqual(attempt['route']['effort'], '')
        self.assertEqual(attempt['route']['effort_capability']['options'], [])
        self.assertEqual(attempt['route']['config_fingerprint'], member['team_route']['config_fingerprint'])
        self.assertNotIn('"effort":"high"', member['team_request']['messages'][0]['content'])

    def test_stale_preset_effort_keeps_owner_and_reports_source_default(self):
        preset = self.save_preset(coordinator={'route_id': 'team_b::fixture-model', 'effort': 'ultra'})
        run = self.send_preset(preset)
        self.assertEqual(run['provider'], 'team_b')
        self.assertEqual(run['team_route']['effort'], '')
        self.assertTrue(any('本轮使用来源默认' in e.get('text', '') for e in run['events']))
        self.assertEqual(self.app.team_presets.resolve({'mode': 'preset', 'id': preset['id']},
                         self.project['id'])['coordinator']['effort'], 'ultra')

    def test_one_turn_resolves_live_capability_once_and_does_not_save_probe_data(self):
        key = 'team_b::fixture-model'
        preset = self.save_preset(coordinator={'route_id': key, 'effort': 'auto'},
                                  role_bindings={'backend': {'route_id': key, 'effort': 'low'}})
        with patch.object(self.app.team_routes, 'catalog', wraps=self.app.team_routes.catalog) as catalog, \
             patch.object(self.app, 'effort_capability', wraps=self.app.effort_capability) as capability:
            run = self.send_preset(preset)
            capability.assert_called_once_with('team_b', 'fixture-model')
            self.assertTrue(all(call.kwargs.get('only_route_id') == key for call in catalog.call_args_list))
            self.assertIn('backend', run['team_request']['team_role_bindings'])
            for field in ('_coordinator_capability', '_team_prompt_bindings'):
                self.assertNotIn(field, self.app.teams.get(run['team_id'])['settings'])
                self.assertNotIn(field, run['team_request'])
            self.finish(run)
            self.append_event(run['team_id'])
            catalog.reset_mock()
            capability.reset_mock()
            resumed = self.app.runs[self.app._resume_team_coordinator(run['team_id'])]
            capability.assert_called_once_with('team_b', 'fixture-model')
            self.assertTrue(all(call.kwargs.get('only_route_id') == key for call in catalog.call_args_list))
            self.assertEqual(run['team_request']['team_role_bindings'], resumed['team_request']['team_role_bindings'])

    def test_failed_candidate_does_not_supply_default_for_the_selected_model(self):
        preset = self.save_preset(coordinator={'effort': 'high'})
        def capability(provider, model):
            # Both candidates lack high. Only the second uses a family-specific default.
            if provider == 'team_a':
                return {'mode': 'none', 'options': []}
            return {'mode': 'level', 'executor': 'agy', 'default': 'medium', 'options': [{'value': 'medium'}]}
        with patch.object(self.app, 'effort_capability', side_effect=capability) as calls:
            run = self.send_preset(preset)
        self.assertEqual([call.args[0] for call in calls.call_args_list], ['team_a', 'team_b'])
        self.assertEqual(run['provider'], 'team_a')
        self.assertNotIn('effort', run['team_request'])

    def test_unavailable_saved_level_on_resume_uses_source_default_without_switching_model(self):
        import reasoning_effort
        key = 'team_b::fixture-model'
        preset = self.save_preset(coordinator={'route_id': key, 'effort': 'high'},
                                  route_profiles={key: {'effort': 'low'}})
        run = self.send_preset(preset)
        self.finish(run)
        self.app.runs.pop(run['id'])
        self.append_event(run['team_id'])
        reasoning_effort.record(self.data, 'team_b', 'fixture-model', 'high', {'ok': False})
        resumed = self.app.runs[self.app._resume_team_coordinator(run['team_id'])]
        self.assertEqual((resumed['provider'], resumed['team_request']['effort']), ('team_b', ''))
        self.assertEqual(resumed['team_route']['effort'], '')
        self.assertTrue(any('使用来源默认' in e.get('text', '') for e in resumed['events']))
        self.assertEqual(self.app.teams.get(run['team_id'])['settings']['coordinator_effort'], '')
        self.assertEqual(self.app.team_presets.resolve({'mode': 'preset', 'id': preset['id']},
                         self.project['id'])['coordinator']['effort'], 'high')

    def test_saved_chat_reference_is_local_and_never_substitutes_another_selection(self):
        key = 'team_b::fixture-model'
        chat = {'mode': 'chat', 'settings': {'coordinator': {'route_id': key, 'effort': 'high'},
                'allowed_routes': [key], 'route_profiles': {key: {'effort': 'low'}}}}
        bare = {'mode': 'chat'}
        payload = {'chat_id': self.chat['id'], 'mode': 'team', 'text': 'Run with local settings'}
        before = self.app.team_routes.settings(self.project['id'])
        code, result = self.request('POST', '/api/send', {**payload, 'team_config': chat})
        self.assertEqual(code, 200, result)
        run = self.app.runs[result['run_id']]
        self.assertEqual((run['provider'], run['team_request']['effort']), ('team_b', 'high'))
        member = self.dispatch_member(run)
        self.assertEqual(member['team_request']['effort'], 'low')
        self.finish(member)
        self.finish(run)
        self.assertEqual(self.app.team_routes.settings(self.project['id']), before)
        code, selected = self.request('POST', '/api/team/selection', {'chat_id': self.chat['id'], 'selection': bare})
        self.assertEqual(code, 200, selected)
        self.assertEqual(selected['selection']['settings']['coordinator']['route_id'], key)
        self.app.init_project_teams()
        code, result = self.request('POST', '/api/send', {**payload, 'team_config': bare, 'team_effort': 'medium'})
        self.assertEqual(code, 200, result)
        again = self.app.runs[result['run_id']]
        self.assertEqual((again['provider'], again['team_request']['effort']), ('team_b', 'medium'))
        self.assertEqual(self.app.team_selection(self.chat['id'])['settings']['coordinator']['effort'], 'high')
        self.finish(again)
        other = self.app.store.create_chat(self.project['id'], 'team_a', 'fixture-model')
        for chat_id, selection in ((other['id'], {'mode': 'auto'}), (self.chat['id'], None)):
            self.assertEqual(self.request('POST', '/api/team/selection', {
                'chat_id': chat_id, 'selection': selection})[0], 200)
            previous = self.app.team_selection(chat_id)
            for path, body in (('/api/send', {**payload, 'team_config': bare}),
                               ('/api/team/selection', {'selection': bare})):
                code, result = self.request('POST', path, {**body, 'chat_id': chat_id})
                self.assertEqual(code, 400, result)
                self.assertIn('重新选择', result['error'])
                self.assertEqual(self.app.team_selection(chat_id), previous)

    def test_manual_resume_preserves_next_chat_choice_but_keeps_current_attempt(self):
        run = self.send_preset(self.save_preset())
        self.finish(run)
        body = {'chat_id': self.chat['id']}
        self.assertEqual(self.request('POST', '/api/team', {**body, 'action': 'pause'})[0], 200)
        following = {'mode': 'chat', 'settings': {'coordinator': {'route_id': 'team_a::fixture-model'}}}
        code, result = self.request('POST', '/api/team/selection', {**body, 'selection': following})
        self.assertEqual(code, 200, result)
        choice = self.app.team_selection(self.chat['id'])
        code, result = self.request('POST', '/api/team', {**body, 'action': 'resume'})
        self.assertEqual(code, 200, result)
        resumed = self.app.runs[result['team']['coordinator']['run_id']]
        self.assertEqual(resumed['provider'], 'team_b')
        self.assertEqual(self.app.team_selection(self.chat['id']), choice)
        self.finish(resumed)
        self.assertEqual(self.send('new instruction')['provider'], 'team_a')

    def test_invalid_or_unsupported_explicit_effort_rejected_before_acceptance(self):
        preset = self.save_preset()
        for invalid in (None, False, 'bogus', ['high'], 'ultra'):
            with self.subTest(invalid=invalid):
                code, result = self.request('POST', '/api/send', {'chat_id': self.chat['id'], 'provider': 'team_a',
                    'model': 'fixture-model', 'mode': 'team', 'team_config': {'mode': 'preset', 'id': preset['id']},
                    'team_effort': invalid, 'text': 'reject before acceptance'})
                self.assertEqual(code, 400, result)
        self.assertFalse(self.executions)
        self.assertFalse(self.messages())


if __name__ == '__main__':
    unittest.main()
