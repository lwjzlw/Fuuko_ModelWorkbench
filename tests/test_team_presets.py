"""Snapshots preserve authorized policy without copying runtime context or secrets."""
import concurrent.futures
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import mw_paths
from team_presets import TeamPresets
from team_routes import DEFAULTS, TeamRouteError, TeamRoutes, route_id


class TeamPresetsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.routes = TeamRoutes(self.temp.name)
        self.presets = TeamPresets(self.temp.name, self.routes)
        self.route = route_id('official', 'model-a')
        self.other = route_id('relay', 'model-b')
        self.source_rows = [
            {'id': 'official', 'protocol': 'responses', 'configured': True,
             'base_url': 'https://api.openai.com/v1', 'auth': {'mode': 'bearer'},
             'model': 'model-a', 'models': [{'id': 'model-a', 'capabilities': ['text_only'],
                                          'capability_source': 'name_inference'}]},
            {'id': 'relay', 'protocol': 'cli_codex', 'configured': True,
             'base_url': 'https://relay.invalid/v1', 'auth': {'mode': 'bearer'},
             'models': [{'id': 'model-b'}]},
        ]
        patcher = patch('providers.providers', side_effect=lambda: copy.deepcopy(self.source_rows))
        patcher.start()
        self.addCleanup(patcher.stop)

    def save(self, name='命名配置', settings=None, id=None):
        return self.presets.save(name, settings or {}, self.presets.listing()['revision'], id)

    def test_chat_selection_is_normalized_and_frozen_without_mutating_project_or_input(self):
        settings = {'coordinator': {'effort': 'auto'}, 'allowed_routes': [self.route],
                    'role_bindings': {'reviewer': {'effort': 'high'}},
                    'route_profiles': {self.route: {'effort': 'medium', 'preferences': ['分析'],
                          'price': {'currency': 'cny', 'per_request': 0}}}}
        selection = {'mode': 'chat', 'settings': settings}
        actual = self.presets.resolve(selection, 'p1')
        frozen = actual['team_config']
        self.assertEqual((frozen['mode'], frozen['name']), ('chat', '本聊天配置'))
        self.assertEqual(set(frozen['settings']), set(DEFAULTS))
        self.assertEqual(frozen['settings']['route_profiles'][self.route]['preferred_for'], ['分析'])
        self.assertEqual(frozen['settings']['route_profiles'][self.route]['price']['currency'], 'CNY')
        self.assertFalse(self.routes.path.exists())
        self.assertFalse(self.presets.path.exists())
        settings['route_profiles'][self.route]['preferences'].append('测试')
        actual['route_profiles'][self.route]['price']['per_request'] = 8
        self.routes.save_settings({'revision': 0, 'strategy': 'quality', 'allowed_routes': [self.other]})
        replay = self.presets.resolve(frozen, 'p1')
        self.assertEqual(replay['team_config'], frozen)
        self.assertEqual(replay['strategy'], 'balanced')
        self.assertEqual(replay['allowed_routes'], [self.route])
        self.assertEqual(replay['route_profiles'][self.route]['preferred_for'], ['分析'])
        self.assertEqual(replay['route_profiles'][self.route]['price']['per_request'], 0)
        history = self.presets.record_history(replay, {'route_id': self.route, 'effort': 'low'}, 'p1')
        self.assertEqual(history['name'], '本聊天配置')
        self.assertEqual(history['settings']['coordinator']['effort'], 'low')
        self.assertNotIn('team_config', history['settings'])
        self.assertEqual(self.presets.listing('p2')['history'], [])
        self.assertEqual(self.presets.listing()['presets'], [])

    def test_chat_rejects_empty_foreign_or_nested_runtime_fields_before_persistence(self):
        for payload in (None, {}, [], {'project_id': 'p1'}, {'strategy': 'time', 'revision': 7},
                        {'workspace': 'elsewhere'}, {'strategy': 'time', 'team_config': {'mode': 'auto'}},
                        {'role_bindings': {'reviewer': {'route_id': self.route}}},
                        {'route_profiles': {self.route: {'api_key': 'injected'}}},
                        {'coordinator': {'effort': 'unsupported'}}, {'allowed_routes': ['invalid']}):
            with self.subTest(payload=payload), self.assertRaises(TeamRouteError):
                self.presets.resolve({'mode': 'chat', 'settings': payload})
        for selection in ({'mode': 'chat'}, {'mode': 'chat', 'settings': {'strategy': 'cash'}, 'id': 'preset'}):
            with self.assertRaises(TeamRouteError):
                self.presets.resolve(selection)
        with self.assertRaises(TeamRouteError):
            self.presets.record_history({}, {'effort': 'high'}, 'p1')
        self.assertFalse(self.presets.path.exists())

    def test_history_lookup_validates_shared_route_ids_once_and_never_builds_a_listing(self):
        import team_routes
        shared = {'allowed_routes': [self.route, self.other], 'route_profiles': {self.route: {'effort': 'auto'}}}
        for n in range(6):
            item = self.presets.record_history({**shared, 'max_steps': n + 1}, {'route_id': self.route}, 'p1')
        with patch('team_routes.unquote', wraps=team_routes.unquote) as decode, \
                patch.object(self.presets, '_listing', side_effect=AssertionError('no bulk copy for one selection')):
            self.assertEqual(self.presets.resolve({'mode': 'history', 'id': item['id']}, 'p1')['max_steps'], 6)
            self.assertEqual(decode.call_count, 4)  # provider + model for each of two stable IDs
        rows = self.presets.listing('p1')['history']
        rows[0]['settings']['route_profiles'][self.route]['effort'] = 'low'
        self.assertEqual(rows[1]['settings']['route_profiles'][self.route]['effort'], 'auto')
        self.assertEqual(self.presets.listing('p1')['history'][0]['settings']['route_profiles'][self.route]['effort'], 'auto')

    def test_defaults_and_explicit_zero_survive_persistence_and_copying(self):
        saved = self.save(settings={'max_cash': 0, 'allowed_routes': [self.route],
                                   'route_profiles': {self.route: {'enabled': False,
                                     'price': {'currency': 'cny', 'per_request': 0}}}})
        item = saved['preset']
        self.assertEqual(set(item['settings']), set(DEFAULTS))
        self.assertEqual(item['settings']['max_cash'], 0)
        self.assertFalse(item['settings']['route_profiles'][self.route]['enabled'])
        self.assertEqual(item['settings']['route_profiles'][self.route]['price']['per_request'], 0)
        item['settings']['allowed_routes'].clear()
        fresh = TeamPresets(self.temp.name, self.routes).listing()
        self.assertEqual(fresh['presets'][0]['settings']['allowed_routes'], [self.route])
        self.assertEqual(fresh['revision'], 1)
        self.assertIsNone(fresh['presets'][0]['settings']['max_runtime'])

    def test_old_presets_skip_defaults_on_disk_but_keep_opt_ins(self):
        self.save()
        self.presets.record_history({}, {'route_id': self.route}, 'p1')
        raw = json.loads(self.presets.path.read_text(encoding='utf8'))
        for key in ('presets','history'):
            self.assertNotIn('use_role_scores', raw[key][0]['settings'])
            self.assertNotIn('pause_on_unknown_cost', raw[key][0]['settings'])
        saved = self.save(settings={'pause_on_unknown_cost':True,'use_role_scores':False,'review_policy':'upstream'})['preset']
        settings = self.presets.resolve({'mode':'preset','id':saved['id']})
        self.assertTrue(settings['pause_on_unknown_cost'])
        self.assertFalse(settings['use_role_scores'])
        self.assertEqual(settings['review_policy'],'upstream')

    def test_legacy_preset_and_history_default_to_classic_even_with_wish_project(self):
        saved = self.save()['preset']
        history = self.presets.record_history({}, {'route_id': self.route}, 'p1')
        self.routes.save_settings({'revision': 0, 'delivery_policy': 'wish',
            'route_profiles': {self.route: {'prompt_style': 'structured'}}}, 'p1')
        raw = json.loads(self.presets.path.read_text(encoding='utf-8'))
        for collection in ('presets', 'history'):
            raw[collection][0]['settings'].pop('delivery_policy')
        raw['history'][0]['settings'].pop('role_bindings')
        self.presets.path.write_text(json.dumps(raw), encoding='utf-8')
        before = self.presets.path.read_bytes()
        for mode, entry in [('preset', saved), ('history', history)]:
            stored = self.presets.resolve({'mode': mode, 'id': entry['id']}, 'p1')
            self.assertEqual(stored['delivery_policy'], 'classic')
            self.assertEqual(stored['role_bindings'], {})
            self.assertEqual(stored['route_profiles'], {})
        self.assertEqual(before, self.presets.path.read_bytes())
        self.assertEqual(self.presets.record_history({}, {'route_id': self.route}, 'p1')['id'], history['id'])
        raw['history'][0]['settings'].pop('max_steps')
        self.presets.path.write_text(json.dumps(raw), encoding='utf-8')
        with self.assertRaises(TeamRouteError):
            self.presets.listing()

    def test_delivery_mode_and_styles_are_part_of_snapshot_and_history_identity(self):
        settings = {'delivery_policy': 'verified', 'allowed_routes': [self.route, self.other],
                    'route_profiles': {self.route: {'prompt_style': 'structured'},
                                       self.other: {'prompt_style': 'selective'}}}
        saved = self.save(settings=settings)['preset']
        coordinator = {'route_id': self.route}
        entry = self.presets.record_history(settings, coordinator, 'p1')
        settings['delivery_policy'] = 'wish'
        second = self.presets.record_history(settings, coordinator, 'p1')
        settings['route_profiles'][self.other]['prompt_style'] = 'auto'
        third = self.presets.record_history(settings, coordinator, 'p1')
        self.assertEqual(len({entry['id'], second['id'], third['id']}), 3)
        for mode, item in [('preset', saved), ('history', entry)]:
            resolved = self.presets.resolve({'mode': mode, 'id': item['id']}, 'p1')
            self.assertEqual(resolved['delivery_policy'], 'verified')
            self.assertEqual(resolved['route_profiles'][self.other]['prompt_style'], 'selective')
            self.assertNotIn('route_profile_overrides', resolved)

    def test_compare_and_swap_create_overwrite_remove(self):
        saved = self.save()
        identity = saved['preset']['id']
        before = self.presets.path.read_bytes()
        with self.assertRaises(TeamRouteError) as raised:
            self.presets.save('stale', {}, 0, identity)
        self.assertEqual(raised.exception.code, 'team_presets_conflict')
        self.assertEqual(before, self.presets.path.read_bytes())
        updated = self.presets.save('改名', {'strategy': 'quality'}, 1, identity)
        self.assertEqual(updated['preset']['created_at'], saved['preset']['created_at'])
        self.assertEqual(updated['preset']['id'], identity)
        self.assertEqual(updated['revision'], 2)
        with self.assertRaises(TeamRouteError):
            self.presets.remove(identity, 1)
        self.assertEqual(self.presets.remove(identity, 2), {'revision': 3, 'removed': identity})
        self.assertEqual(self.presets.listing()['presets'], [])
        with self.assertRaises(TeamRouteError) as raised:
            self.presets.resolve({'mode': 'preset', 'id': identity})
        self.assertEqual(raised.exception.code, 'team_presets_missing')

    def test_simultaneous_writers_have_one_winner(self):
        def write(name):
            try:
                return TeamPresets(self.temp.name, self.routes).save(name, {}, 0)['revision']
            except TeamRouteError as exc:
                return exc.code
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(write, ('A', 'B')))
        self.assertCountEqual(results, [1, 'team_presets_conflict'])
        self.assertEqual(len(self.presets.listing()['presets']), 1)
        self.assertEqual(list(Path(self.temp.name).glob('*.tmp')), [])

    def test_auto_reads_current_project_but_named_snapshot_is_frozen(self):
        self.routes.save_settings({'revision': 0, 'strategy': 'quality'}, 'p1')
        first = self.presets.resolve({'mode': 'auto'}, 'p1')
        self.assertEqual(first['strategy'], 'quality')
        saved = self.save(settings=first)['preset']
        self.routes.save_settings({'revision': 1, 'strategy': 'cash'}, 'p1')
        resolved = self.presets.resolve({'mode': 'preset', 'id': saved['id'], 'name': 'stale'}, 'p2')
        self.assertEqual(resolved['strategy'], 'quality')
        self.assertEqual(resolved['team_config'], {'mode': 'preset', 'id': saved['id'], 'name': '命名配置'})
        self.assertEqual(self.presets.resolve({'mode': 'auto'}, 'p1')['strategy'], 'cash')
        resolved['strategy'] = 'time'
        self.assertEqual(self.presets.resolve({'mode': 'preset', 'id': saved['id']})['strategy'], 'quality')

    def test_history_records_actual_route_effort_and_deduplicates_per_project(self):
        configured = {'coordinator': {'route_id': self.route, 'effort': 'high'},
                      'team_config': {'mode': 'preset', 'name': '实际采用'}, 'max_cash': 0}
        actual = {'provider': 'relay', 'model': 'model-b', 'effort': 'low',
                  'run_id': 'private-run', 'message_id': 'private-message', 'auth': 'private-auth'}
        first = self.presets.record_history(configured, actual, 'p1')
        second = self.presets.record_history({}, {'route_id': self.route, 'effort': 'high'}, 'p1')
        repeated = self.presets.record_history(configured, actual, 'p1')
        self.assertEqual(first['id'], repeated['id'])
        self.assertEqual([row['id'] for row in self.presets.listing('p1')['history']],
                         [first['id'], second['id']])
        fresh = TeamPresets(self.temp.name, self.routes)
        selected = fresh.resolve({'mode': 'history', 'id': first['id']}, 'p1')
        self.assertEqual(selected['coordinator'], {
            'route_id': self.other, 'provider': 'relay', 'model': 'model-b', 'effort': 'low'})
        self.assertEqual(selected['max_cash'], 0)
        self.presets.record_history(configured, actual, 'p2')
        self.assertEqual(len(self.presets.listing()['history']), 3)
        self.assertEqual(len(self.presets.listing('p2')['history']), 1)
        self.assertEqual(self.presets.listing('p3')['history'], [])
        with self.assertRaises(TeamRouteError):
            self.presets.resolve({'mode': 'history', 'id': first['id']}, 'p2')

    def test_history_identity_uses_actual_effort_and_configuration_not_preset_name(self):
        low = self.presets.record_history({'team_config': {'name': 'A'}}, {'route_id': self.route, 'effort': 'low'})
        high = self.presets.record_history({}, {'route_id': self.route, 'effort': 'high'})
        renamed = self.presets.record_history({'team_config': {'name': 'B'}}, {'route_id': self.route, 'effort': 'low'})
        self.assertEqual(low['id'], renamed['id'])
        self.assertNotEqual(low['id'], high['id'])
        self.assertEqual(renamed['name'], 'B')
        with self.assertRaises(TeamRouteError) as raised:
            self.presets.save('stale', {}, 0)
        self.assertEqual(raised.exception.code, 'team_presets_conflict')

    def test_history_stays_usable_after_original_preset_changes_and_is_removed(self):
        preset = self.save(settings={'strategy': 'quality'})['preset']
        settings = self.presets.resolve({'mode': 'preset', 'id': preset['id']})
        history = self.presets.record_history(settings, {'route_id': self.route, 'effort': 'high'}, 'p1')
        self.save(settings={'strategy': 'cash'}, id=preset['id'])
        self.presets.remove(preset['id'], self.presets.listing()['revision'])
        resolved = self.presets.resolve({'mode': 'history', 'id': history['id']}, 'p1')
        self.assertEqual(resolved['strategy'], 'quality')
        self.assertEqual(resolved['coordinator']['route_id'], self.route)
        self.assertEqual(resolved['coordinator']['effort'], 'high')

    def test_runtime_and_secret_fields_never_enter_snapshot(self):
        settings = {'strategy': 'quality', 'api_key': 'secret-key', 'auth': {'token': 'secret-token'},
                    'workspace': 'private-workspace', 'source_message_id': 'private-message',
                    'coordinator_source_fingerprint': 'private-fingerprint', 'revision': 42,
                    'route_profiles': {self.route: {'network_proxy':
                         'https://user:secret-password@proxy.invalid/path?token=secret-query#secret-fragment'}}}
        self.save(settings=settings)
        self.presets.record_history(settings, {'route_id': self.route, 'run_id': 'private-run'})
        body = self.presets.path.read_text(encoding='utf-8')
        for secret in ('secret-', 'private-', 'api_key', 'source_message_id', 'coordinator_source_fingerprint'):
            self.assertNotIn(secret, body)
        self.assertIn('https://proxy.invalid/path', body)
        before = self.presets.path.read_bytes()
        with self.assertRaises(TeamRouteError):
            self.save(settings={'route_profiles': {self.route: {'api_key': 'cannot-persist'}}})
        self.assertEqual(before, self.presets.path.read_bytes())

    def test_snapshot_catalog_freezes_policy_but_checks_live_sources(self):
        snapshot = {'allowed_routes': [self.other], 'strategy': 'quality',
                    'coordinator': {'route_id': self.other, 'effort': 'high'},
                    'route_profiles': {self.other: {'service_origin': 'relay', 'operator': '运营者',
                          'effort': 'low', 'price': {'currency': 'CNY', 'per_request': 0}}}}
        saved = self.save(settings=snapshot)['preset']
        settings = self.presets.resolve({'mode': 'preset', 'id': saved['id']})
        self.routes.save_settings({'revision': 0, 'allowed_routes': [self.route], 'strategy': 'cash',
                                  'route_profiles': {self.other: {'service_origin': 'official', 'effort': 'ultra'}}})
        current = self.routes.catalog()
        frozen = self.routes.catalog(settings=settings)
        self.assertEqual([r['route_id'] for r in current if r['allowed']], [self.route])
        row = next(r for r in frozen if r['route_id'] == self.other)
        self.assertEqual(row['harness'], 'Codex')
        self.assertEqual(row['service_origin'], 'relay')
        self.assertEqual(row['effort'], 'low')
        self.assertEqual(row['selection_strategy'], 'quality')
        self.assertEqual(row['price']['per_request'], 0)
        self.assertEqual([r['route_id'] for r in frozen if r['allowed']], [self.other])
        self.source_rows[1]['configured'] = False
        self.assertFalse(next(r for r in self.routes.catalog(settings=settings) if r['route_id'] == self.other)['available'])

    def test_snapshot_unknown_capabilities_do_not_add_gates_or_limits(self):
        settings = self.save(settings={'coordinator': {'route_id': self.route}})['preset']['settings']
        rows = self.routes.recommend({'required_capabilities': ['image']}, self.routes.catalog(settings=settings))
        self.assertEqual([row['route_id'] for row in rows], [self.route])
        self.assertIsNone(rows[0]['cash_cost'])
        self.assertFalse(set(settings) & {'parallel_limit', 'max_members'})

    def test_malformed_store_is_preserved_and_missing_selection_never_falls_back(self):
        self.presets.path.write_text('{broken', encoding='utf-8')
        with self.assertRaises(TeamRouteError):
            self.presets.listing()
        self.assertEqual(self.presets.path.read_text(encoding='utf-8'), '{broken')
        for selection in ({'mode': 'other'}, {'mode': 'history'}, None):
            with self.assertRaises(TeamRouteError):
                self.presets.resolve(selection)


if __name__ == '__main__':
    unittest.main()
