"""Execution-route authorization, evidence semantics and concurrent settings."""
import concurrent.futures
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import mw_paths
import reasoning_effort
from team_presets import TeamPresets
from team_routes import (DEFAULTS, TeamRouteError, TeamRoutes, catalog_priority, configuration_fingerprint,
                         resolve_effort, route_id, route_with_effort)


def sources():
    return [
        {'id': 'official', 'label': '官方 API', 'vendor': 'OpenAI', 'protocol': 'responses',
         'base_url': 'https://api.openai.com/v1', 'auth': {'mode': 'bearer'}, 'configured': True,
         'models': [{'id': 'model-x', 'capabilities': [], 'capability_source': 'name_inference'}],
         'model': 'model-x', 'headers': {'secret': 'do-not-copy'}, 'options': {'secret': 'also-private'}},
        {'id': 'cli-relay', 'label': 'CLI 经中转', 'vendor': 'Relay', 'protocol': 'cli_codex',
         'api_source_id': 'relay', 'base_url': 'https://user:password@relay.invalid/v1?token=private#secret',
         'auth': {'mode': 'bearer'}, 'configured': True, 'models': [{'id': 'model-x'}]},
        {'id': 'native', 'label': '原生 CLI', 'vendor': 'Codex', 'protocol': 'cli_codex',
         'base_url': '', 'auth': {'mode': 'cli'}, 'builtin': True, 'configured': True,
         'models': [{'id': 'model-x'}]},
        {'id': 'missing', 'label': '未配置', 'protocol': 'chat_completions',
         'base_url': 'https://example.invalid', 'auth': {'mode': 'bearer'}, 'configured': False,
         'models': [{'id': 'unknown'}]},
    ]


class TeamRoutesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.routes = TeamRoutes(self.temp.name)
        self.sources = sources()
        self.mock = patch('providers.providers', side_effect=lambda: copy.deepcopy(self.sources))
        self.mock.start()
        self.addCleanup(self.mock.stop)
        self.addCleanup(self.temp.cleanup)

    def save(self, **changes):
        return self.routes.save_settings({'revision': self.routes.settings()['revision'], **changes})

    def subscription(self, cli, rows):
        """Model the real login cache and the much smaller ordinary picker."""
        import providers
        adapter = 'cli_' + cli
        cache = patch(adapter + '.cached_models', side_effect=lambda: copy.deepcopy(rows))
        cache.start()
        self.addCleanup(cache.stop)
        discovery = patch(adapter + '.list_models', side_effect=AssertionError('no live discovery'))
        discovery.start()
        self.addCleanup(discovery.stop)
        source = {'id': cli + '_cli', 'protocol': adapter, 'label': cli, 'configured': True,
                  'builtin': True, 'base_url': '', 'auth': {'mode': 'none' if cli == 'agy' else 'cli'},
                  'model': next((r['id'] for r in rows if r.get('default')), ''),
                  'models_loaded': bool(rows), 'picker_filtered': True}
        source['models'] = providers.picker_catalog(source, [providers.model_metadata(row) for row in rows])
        self.sources.append(source)
        return source

    def test_login_catalog_switches_owner_and_member_without_leaking_into_api_cli(self):
        from unittest.mock import Mock
        from team_runtime import TeamRuntimeMixin
        self.sources = [self.sources[1]]  # Same CLI, but linked to an API provider.
        rows = [{'id': 'gpt-6.2-astra', 'default': True},
                {'id': 'gpt-6.2-sol'}, {'id': 'gpt-extra', 'label': 'Alternate',
                 'supported_reasoning_efforts': ['low', 'high'], 'default_reasoning_effort': 'low'}]
        source = self.subscription('codex', rows)
        self.assertNotIn('gpt-extra', [m['id'] for m in source['models']])
        default, second, extra = [route_id('codex_cli', r['id']) for r in rows]
        with patch('cli_codex.load_options', return_value={'effort': ''}):
            catalog = {r['route_id']: r for r in self.routes.catalog()}
        self.assertEqual(set(catalog), {default, second, extra, 'cli-relay::model-x'})
        self.assertIn('Alternate', catalog[extra]['label'])
        self.assertEqual(catalog[extra]['billing_kind'], 'subscription')
        self.assertEqual(catalog['cli-relay::model-x']['source_kind'], 'cli_api')
        self.assertFalse(catalog[extra]['allowed'])
        self.assertEqual(catalog[extra]['effort_capability']['default'], 'low')
        self.assertEqual([o['value'] for o in catalog[extra]['effort_capability']['options']], ['low', 'high'])
        runtime = TeamRuntimeMixin()
        runtime.store = Mock()
        runtime.store.chat_header.return_value = {'id': 'c', 'project_id': 'p'}
        runtime.team_routes = self.routes
        runtime.team_presets = TeamPresets(self.temp.name, self.routes)
        for owner, member in [(default, second), (second, extra), (extra, default)]:
            self.save(coordinator={'route_id': owner}, allowed_routes=[member],
                      role_bindings={'reviewer': {'route_id': member}})
            resolved, settings = runtime.prepare_team_request({'chat_id': 'c', 'provider': 'codex_cli',
                'model': source['model'], 'team_config': {'mode': 'auto'}})
            self.assertEqual(route_id(resolved['provider'], resolved['model']), owner)
            self.assertEqual(self.routes.resolve(settings['role_bindings']['reviewer'])['route_id'], member)
            self.assertEqual(self.routes.catalog(only_route_id=owner)[0]['label'], catalog[owner]['label'])

    def test_deepseek_pro_only_by_explicit_assignment(self):
        from project_team import ProjectTeam
        from team_runtime import TeamRuntimeMixin
        self.sources = []
        self.subscription('qoder', [{'id':'dmodel', 'label':'DeepSeek-V4-Pro', 'default':True},
                                    {'id':'dfmodel', 'label':'DeepSeek-Flash'}])
        pro, flash = 'qoder_cli::dmodel', 'qoder_cli::dfmodel'
        self.save(allowed_routes=[pro, flash])
        self.assertEqual(self.routes.resolve()['route_id'], flash)
        self.assertEqual(self.routes.resolve(pro)['route_id'], pro)

        # The host passes a complete pool to dispatch. Explicit assignments,
        # unlike automatic retries, still need to find the exact old route.
        host = TeamRuntimeMixin()
        host.team_routes = self.routes
        team = {'project_id': 'p', 'coordinator': {'provider':'qoder_cli', 'model':'dfmodel'},
                'settings':self.routes.settings()}
        routes = host._team_route_catalog(team, settings=team['settings'])
        self.assertEqual({r['route_id'] for r in routes}, {flash, pro})
        dispatcher = ProjectTeam(self.temp.name, None)
        task = {'role':'backend', 'route_id':'', 'preferred_collaborator':pro}
        auto, _ = dispatcher._assignment(team, task, routes, {})
        self.assertEqual(auto['route_id'], flash)
        old = [r for r in routes if r['route_id']==pro]
        self.assertEqual(dispatcher._assignment(team, task, old, {}), (None, None))
        for declared, args in ((task, {'route_id':pro}), (dict(task, route_id=pro), {})):
            route, _ = dispatcher._assignment(team, declared, old, args)
            self.assertEqual(route['route_id'], pro)
        team['settings']['role_bindings'] = {'backend':{'route_id':pro}}
        route, reason = dispatcher._assignment(team, task, routes, {})
        self.assertEqual((route['route_id'], reason['source']), (pro, 'role'))
        self.save(allowed_routes=[pro])
        with self.assertRaises(TeamRouteError):
            self.routes.resolve()

    def test_deepseek_named_variants_and_unrelated_pro_models(self):
        models = ['deepseek-v4-pro', 'DeepSeek-V4-Pro-0813', 'vanchin/deepseek-v4-pro',
                  'deepseek-flash', 'deepseek-v4.1-flash', 'dmodel', 'kimi-k3.1-pro']
        routes = [dict(route_id=m, model=m, allowed=True, available=True) for m in models]
        routes.append(dict(route_id='opaque', model='alias', protocol='cli_qoder',
                           label='DeepSeek-V4-Pro · Qoder', allowed=True, available=True))
        ranked = TeamRoutes.recommend({'preferred_route':models[0]}, routes)
        self.assertEqual([r['model'] for r in ranked], models[3:])

    def test_login_refresh_and_cold_cache_keep_saved_exact_models(self):
        self.sources = []
        rows = [{'id': 'auto', 'default': True}, {'id': 'route-a', 'label': 'qwen4-max'},
                {'id': 'route-b', 'label': 'qwen3.8-max'}, {'id': 'voice', 'selectable': False}]
        source = self.subscription('qoder', rows)
        self.assertEqual([m['id'] for m in source['models']], ['route-a'])
        owner, custom = 'qoder_cli::route-b', route_id('qoder_cli', 'org/foo:v2')
        self.save(coordinator={'route_id': owner}, allowed_routes=[custom])
        before = self.routes.path.read_bytes()
        rows.append({'id': 'fresh', 'label': 'Newly discovered'})
        catalog = {r['model']: r for r in self.routes.catalog()}
        self.assertEqual(set(catalog), {'auto', 'route-a', 'route-b', 'fresh', 'org/foo:v2'})
        self.assertIn('qwen3.8-max', catalog['route-b']['label'])
        rows.clear()
        source.update(models_loaded=False, models=[], model='')
        self.assertEqual({r['route_id'] for r in self.routes.catalog()}, {owner, custom})
        self.assertEqual(self.routes.resolve(custom)['model'], 'org/foo:v2')
        self.assertEqual(self.routes.settings()['coordinator']['route_id'], owner)
        self.assertEqual(self.routes.path.read_bytes(), before)

    def test_pasted_owner_keeps_canonical_id_on_reload_and_rejects_real_conflicts(self):
        model = 'org/MyModel:V2'
        saved = self.save(coordinator={'provider': 'native', 'model': '  ' + model + '  '})
        owner = saved['coordinator']
        self.assertEqual(owner['model'], model)
        self.assertEqual(self.routes.settings()['coordinator'], owner)
        self.assertEqual(self.routes.resolve(owner)['model'], model)
        legacy = json.loads(self.routes.path.read_bytes())
        legacy['global']['coordinator']['model'] = model + ' '
        self.routes.path.write_text(json.dumps(legacy), encoding='utf-8')
        before = self.routes.path.read_bytes()
        self.assertEqual(self.routes.settings()['coordinator'], owner)
        with self.assertRaisesRegex(TeamRouteError, '不一致'):
            self.save(coordinator={**owner, 'model': 'other'})
        self.assertEqual(self.routes.path.read_bytes(), before)

    def test_login_cache_only_models_include_kimi_aliases_and_folded_agy_variants(self):
        self.sources = []
        self.subscription('kimi', [{'id': 'kimi-code/own-profile'}])
        self.subscription('claude', [{'id': 'claude-custom'}, {'id': 'claude-other'}])
        self.subscription('agy', [{'id': 'gemini-4-neon'}, {'id': 'gemini-extra-low'},
                                  {'id': 'gemini-extra-high'}])
        catalog = {r['model']: r for r in self.routes.catalog()}
        self.assertEqual(set(catalog), {'kimi-code/own-profile', 'claude-custom', 'claude-other',
                                        'gemini-4-neon', 'gemini-extra'})
        agy = catalog['gemini-extra']
        self.assertEqual(agy['access_channel'], 'native_login')
        self.assertEqual([o['value'] for o in agy['effort_capability']['options']], ['low', 'high'])

    def test_cli_brand_is_not_proof_of_a_different_upstream(self):
        from team_routes import upstream_key
        cli = {'service_origin':'official','operator':'Codex CLI','source_evidence':'native_cli_registration'}
        self.assertEqual(upstream_key(cli), '')
        self.assertEqual(upstream_key(dict(cli,upstream=' OpenAI ')), 'openai')
        self.assertEqual(upstream_key(dict(cli,source_evidence='configured_endpoint',operator='OpenAI')), 'openai')
        self.assertEqual(upstream_key({'upstream':'Kimi'}),upstream_key({'upstream':'Moonshot'}))

    def test_optional_review_budget_and_ranking(self):
        self.save(review_policy='upstream', use_role_scores=False, pause_on_unknown_cost=True)
        cfg = self.routes.settings('project')
        self.assertEqual(cfg['review_policy'], 'upstream')
        self.assertTrue(cfg['pause_on_unknown_cost'])
        self.assertFalse(cfg['use_role_scores'])
        for key in ('use_role_scores','pause_on_unknown_cost'):
            with self.assertRaises(TeamRouteError):
                self.save(**{key: 'false'})
        route = {'route_id': 'p::m','allowed': True,'available': True, 'use_role_scores':False,
                 'role_scores': {'backend': {'samples': 5, 'first_pass_rate': 1, 'score': .9, 'low_sample': False}}}
        score = TeamRoutes.recommend({'role': 'backend'}, [route])[0]
        self.assertEqual(score['recommendation_score'], 0)
        self.assertIn('已关闭', ''.join(score['recommendation_reasons']))

    def test_defaults_have_no_member_concurrency_or_implicit_budget(self):
        values = self.routes.settings()
        self.assertEqual(values['delivery_policy'], 'classic')
        legacy = {k: v for k, v in DEFAULTS.items() if k not in ('delivery_policy','pause_on_unknown_cost','use_role_scores')}
        body = json.dumps(legacy, sort_keys=True, separators=(',', ':')).encode()
        self.assertEqual(configuration_fingerprint(values), hashlib.sha256(body).hexdigest())
        self.assertNotEqual(configuration_fingerprint(values), configuration_fingerprint({'delivery_policy': 'wish'}))
        self.assertTrue(all(row['prompt_style'] == 'auto' for row in self.routes.catalog()))
        self.assertEqual(values['workspace_policy'], 'shared')
        self.assertTrue(all(values[k] is None for k in ('max_cash', 'max_runtime', 'max_steps')))
        self.assertFalse(set(DEFAULTS) & {'parallel_limit', 'max_members', 'concurrency'})
        self.assertTrue(all(not r['allowed'] for r in self.routes.catalog()))
        with self.assertRaises(TeamRouteError):
            self.save(parallel_limit=3)
        with self.assertRaises(TeamRouteError):
            self.save(workspace_policy='candidate')

    def test_delivery_and_route_styles_are_independent_and_inherit_by_project(self):
        api = route_id('official', 'model-x')
        cli = route_id('native', 'model-x')
        self.save(allowed_routes=[api, cli], delivery_policy='wish', route_profiles={
            api: {'prompt_style': 'selective', 'enabled': False},
            cli: {'prompt_style': 'structured'}})
        inherited = self.routes.settings('project')
        self.assertEqual(inherited['delivery_policy'], 'wish')
        self.assertEqual(self.routes.resolve(cli, 'project')['prompt_style'], 'structured')
        initial = self.routes.resolve(cli, 'project')['config_fingerprint']
        project = self.routes.save_settings({'revision': inherited['revision'], 'delivery_policy': 'verified',
            'route_profiles': {api: {'prompt_style': 'structured'}, cli: {'operator': 'local'}}}, 'project')
        self.assertEqual(project['delivery_policy'], 'verified')
        self.assertEqual(project['route_profile_overrides'], {api: ['prompt_style'], cli: ['operator']})
        self.assertFalse(project['route_profiles'][api]['enabled'])
        self.assertEqual(self.routes.resolve(cli, 'project')['prompt_style'], 'structured')
        self.save(route_profiles={api: {'prompt_style': 'auto', 'price': {'per_request': 2}},
                                  cli: {'prompt_style': 'selective'}})
        self.assertEqual(self.routes.resolve(api)['prompt_style'], 'auto')
        self.assertEqual(self.routes.resolve(api, 'project')['prompt_style'], 'structured')
        self.assertEqual(self.routes.resolve(api, 'project')['price']['per_request'], 2)
        self.assertEqual(self.routes.resolve(cli, 'project')['prompt_style'], 'selective')
        self.assertNotEqual(initial, self.routes.resolve(cli)['config_fingerprint'])
        self.assertEqual(self.routes.settings('other')['delivery_policy'], 'wish')
        restored = self.routes.save_settings({'revision': self.routes.settings()['revision'],
                                              'inherit': ['delivery_policy', 'route_profiles']}, 'project')
        self.assertEqual(restored['delivery_policy'], 'wish')
        self.assertEqual(restored['route_profile_overrides'], {})
        self.assertEqual(self.routes.resolve(api, 'project')['prompt_style'], 'auto')

    def test_policy_and_style_enums_reject_unknown_or_non_text_without_writing(self):
        for invalid in ('', 'unknown', None, [], {}, False):
            with self.assertRaises(TeamRouteError):
                self.save(delivery_policy=invalid)
            with self.assertRaises(TeamRouteError):
                self.save(route_profiles={route_id('official', 'model-x'): {'prompt_style': invalid}})
        self.assertFalse(self.routes.path.exists())

    def test_empty_allowlist_means_only_coordinator_and_supports_uncatalogued_model(self):
        self.save(coordinator={'provider': 'official', 'model': 'new/model:custom', 'effort': 'ultra'})
        identity = route_id('official', 'new/model:custom')
        available = [r for r in self.routes.catalog() if r['allowed']]
        self.assertEqual([r['route_id'] for r in available], [identity])
        chosen = self.routes.resolve(identity)
        self.assertEqual(chosen['effort'], '', 'a coordinator override is never a member default')
        self.assertEqual(self.routes.resolve(self.routes.settings()['coordinator'])['effort'], 'ultra')
        self.assertIsNone(chosen['effective_effort'])

    def test_legacy_settings_use_normalized_public_values_without_a_write_on_read(self):
        identity = 'official::model-x'
        doc = {'schema_version': 1, 'revision': 8,
               'global': {'coordinator': {'provider': 'official', 'model': 'model-x'},
                   'route_profiles': {identity: {'network_proxy': 'https://user:fake@proxy.invalid/path?token=secret',
                                                  'preferences': ['整理'], 'effort': 'medium'}}},
               'projects': {'p': {'route_profiles': {identity: {'effort': 'low'}}}}}
        self.routes.path.write_text(json.dumps(doc), encoding='utf-8')
        before = self.routes.path.read_bytes()
        project = self.routes.settings('p')
        self.assertEqual(project['coordinator']['route_id'], identity)
        self.assertEqual(project['route_profile_overrides'], {identity: ['effort']})
        self.assertEqual(project['route_profiles'][identity]['preferred_for'], ['整理'])
        self.assertEqual(self.routes.resolve(identity, 'p')['effort'], 'low')
        self.assertEqual(self.routes.resolve(identity)['effort'], 'medium')
        self.assertEqual(self.routes.resolve(identity)['network_proxy'], 'https://proxy.invalid/path')
        self.assertNotIn('fake', json.dumps(project))
        self.assertEqual(self.routes.path.read_bytes(), before)

    def test_exact_launch_lookup_skips_unrelated_models_and_scores_and_keeps_authorization(self):
        identity = 'official::model-x'
        self.save(allowed_routes=[identity])
        self.routes.record_observation(identity, 'text', 'success')
        self.routes.record_observation('native::model-x', 'text', 'failure')
        full = self.routes.catalog()[0]
        with patch('team_scores.read_score_history', side_effect=AssertionError('not used for launch')), \
                patch('cli_codex.load_options', side_effect=AssertionError('unrelated CLI')), \
                patch('reasoning_effort.capability', wraps=reasoning_effort.capability) as capability:
            self.assertEqual(self.routes.catalog(only_route_id=identity), [full])
            self.assertEqual(self.routes.catalog(only_route_id='absent::m'), [])
            self.assertEqual(capability.call_count, 1)
            manual = route_id('official', 'folder/name:custom')
            selected, = self.routes.catalog(only_route_id=manual)
            self.assertEqual(selected['model'], 'folder/name:custom')
            self.assertFalse(selected['allowed'])
            self.assertFalse(selected['observations'])
            selected, = self.routes.catalog(settings={'allowed_routes': [manual]}, only_route_id=manual)
            self.assertTrue(selected['allowed'])
            self.sources[0]['configured'] = False
            self.assertFalse(self.routes.catalog(only_route_id=identity)[0]['available'])
            with self.assertRaises(TeamRouteError):
                self.routes.catalog(only_route_id='bad')

    def test_directory_indexes_scores_and_uses_request_local_cli_defaults(self):
        import providers
        self.sources[0]['models'].extend({'id': 'm' + str(i)} for i in range(9))
        history = {'roles': [{'role': 'frontend', 'routes': [{'route_id': 'official::m1', 'samples': 3}]},
                             {'role': 'reviewer', 'routes': [{'route_id': 'official::m1', 'samples': 2}]}]}
        with patch('team_scores.read_score_history', return_value=history), \
                patch('providers.effective_provider', wraps=providers.effective_provider) as provider, \
                patch('cli_codex.load_options', side_effect=[{'effort': 'low'}, {'effort': 'high'}]) as cli:
            rows = {row['route_id']: row for row in self.routes.catalog()}
            self.assertEqual(set(rows['official::m1']['role_scores']), {'frontend', 'reviewer'})
            self.assertEqual(rows['official::m2']['role_scores'], {})
            self.assertTrue(provider.call_count)
            self.assertTrue(all('models' not in call.args[0] for call in provider.call_args_list))
            self.assertEqual(cli.call_count, 1)
            self.assertEqual(rows['native::model-x']['effort_capability']['default'], 'low')
            again = {row['route_id']: row for row in self.routes.catalog()}
            self.assertEqual(cli.call_count, 2)
            self.assertEqual(again['native::model-x']['effort_capability']['default'], 'high')

    def test_effort_only_bindings_work_for_presets_and_do_not_grant_model_access(self):
        values = self.save(coordinator={'effort': 'high'}, role_bindings={
            'reviewer': {'effort': 'auto'}, 'frontend': {'route_id': '', 'effort': ''}})
        self.assertEqual(values['coordinator'], {'effort': 'high'})
        self.assertEqual(values['role_bindings'], {'reviewer': {'effort': 'auto'}, 'frontend': {'effort': ''}})
        self.assertFalse(any(r['allowed'] for r in self.routes.catalog(settings=values)))
        with self.assertRaisesRegex(TeamRouteError, '已允许'):
            self.routes.resolve(values['coordinator'])
        presets = TeamPresets(self.temp.name, self.routes)
        saved = presets.save('仅强度', values, 0)['preset']
        actual = {'route_id': 'official::model-x', 'effort': 'high'}
        used = presets.record_history(values, actual, 'p')
        for mode, entry in [('preset', saved), ('history', used)]:
            resolved = presets.resolve({'mode': mode, 'id': entry['id']}, 'p')
            self.assertEqual(values['role_bindings'], resolved['role_bindings'])
            self.assertEqual(resolved['coordinator'].get('route_id'), actual['route_id'] if mode == 'history' else None)
            self.assertEqual(resolved['coordinator']['effort'], 'high')
        before = self.routes.path.read_bytes()
        for changes in ({'coordinator': {'effort': 'bogus'}}, {'coordinator': {'model': 'model-x', 'effort': 'high'}},
                        {'role_bindings': {'backend': {'route_id': 'native::model-x', 'effort': 'auto'}}},
                        {'role_bindings': {'frontend': {'effort': []}}}):
            with self.assertRaises(TeamRouteError):
                self.save(**changes)
            self.assertEqual(before, self.routes.path.read_bytes())

    def test_project_effort_override_does_not_shadow_global_route_controls(self):
        identity = 'official::model-x'
        original = {'enabled': False, 'effort': 'medium', 'price': {'per_request': 1}, 'prompt_style': 'structured'}
        result = self.save(allowed_routes=[identity], route_profiles={identity: original})
        for override in ({'effort': 'auto'}, {'effort': '', 'prompt_style': 'selective'}):
            result = self.routes.save_settings({'revision': result['revision'],
                                                'route_profiles': {identity: override}}, 'p')
            self.assertEqual(result['route_profiles'][identity], {**original, **override})
            self.assertEqual(result['route_profile_overrides'][identity], sorted(override))
            self.assertFalse(self.routes.catalog('p')[0]['available'])
        self.save(route_profiles={identity: {**original, 'enabled': True, 'price': {'per_request': 3}}})
        self.assertEqual(self.routes.resolve(identity, 'p')['price'], {'per_request': 3})
        self.assertEqual(self.routes.resolve(identity, 'p')['effort'], '')
        self.assertEqual(self.routes.resolve(identity, 'other')['effort'], 'medium')
        self.assertEqual(self.routes.resolve(identity, 'other')['prompt_style'], 'structured')

    def test_capability_matches_source_model_and_probe_history_from_one_local_read(self):
        api, native = 'official::model-x', 'native::model-x'
        self.sources[0]['model_overrides'] = {'model-x': {'options': {'reasoning_effort': 'high'}}}
        self.sources[2]['models'][0].update(supported_reasoning_efforts=['low', 'medium'],
                                            default_reasoning_effort='medium')
        self.save(allowed_routes=[native, api])
        reasoning_effort.record(self.temp.name, 'official', 'model-x', 'high', {'ok': False, 'error': 'private error'})
        reasoning_effort.record(self.temp.name, 'official', 'model-x', 'medium', {'ok': True}, origin='actual_use')
        catalog = reasoning_effort.load_catalog(self.temp.name)
        with patch('reasoning_effort.load_catalog', return_value=catalog) as read, \
                patch('cli_codex.load_options', return_value={'effort': 'low'}), \
                patch('cli_codex.list_models', side_effect=AssertionError('no network or CLI discovery')):
            rows = {r['route_id']: r for r in self.routes.catalog()}
            read.assert_called_once_with(self.routes.data_dir)
        self.assertNotIn('private error', json.dumps(rows))
        for identity, source, default in [(api, self.sources[0], 'high'), (native, self.sources[2], 'low')]:
            self.assertEqual(rows[identity]['effort_capability'], reasoning_effort.capability(
                source, 'model-x', catalog=catalog, default=default, models=source['models']))
        with patch('cli_codex.load_options', return_value={'effort': ''}):
            self.assertEqual(self.routes.resolve(native)['effort_capability']['default'], 'medium')
        self.assertNotIn('high', [o['value'] for o in rows[api]['effort_capability']['options']])
        self.assertEqual(resolve_effort('auto', rows[api]['effort_capability'], {'role': 'reviewer'}), 'medium')
        self.assertEqual(self.routes.resolve({'effort': 'ultra'})['route_id'], api)
        fallback = self.routes.resolve({'effort': 'high'})
        self.assertEqual(fallback['effort'], '')
        self.assertIn('来源默认', fallback['warnings'][-1])
        # A successful real turn supersedes the older rejection immediately.
        reasoning_effort.record(self.temp.name, 'official', 'model-x', 'high', {'ok': True}, origin='actual_use')
        self.assertEqual(self.routes.resolve({'effort': 'high'})['effort'], 'high')

    def test_legacy_agy_id_and_picker_family_share_the_declared_variants(self):
        model = 'gemini-4-neon'
        item = {'id': 'agy', 'protocol': 'cli_agy', 'configured': True, 'model': model + '-high', 'picker_filtered': True}
        raw = [{'id': model + '-low'}, {'id': model + '-high'}]
        item['models'] = reasoning_effort.fold_model_variants(item, raw)
        self.sources = [item]
        family, exact = route_id('agy', model), route_id('agy', model + '-low')
        self.save(allowed_routes=[family, exact])
        with patch('cli_agy.list_models', side_effect=AssertionError('must use local variants')):
            caps = {r['route_id']: r['effort_capability'] for r in self.routes.catalog()}
        self.assertEqual(caps[family]['default'], 'high')
        self.assertEqual(caps[exact]['default'], 'low')
        self.assertEqual(self.routes.resolve(exact)['catalog_notice'], '', 'a folded tier still belongs to the picker')
        self.assertEqual(caps[family]['options'], caps[exact]['options'])
        self.assertEqual(resolve_effort('auto', caps[family], {'role': '审查'}), 'high')
        self.assertEqual(resolve_effort('auto', caps[family], {'title': '改名'}), 'low')
        self.assertEqual(resolve_effort('medium', caps[family]), '')
        item['models'] = [{'id': 'different-picker-row'}]
        with patch('cli_agy.cached_models', return_value=raw), \
                patch('cli_agy.list_models', side_effect=AssertionError('no discovery for legacy IDs')):
            self.assertEqual(self.routes.resolve(exact)['effort_capability'], caps[exact])

    def test_auto_uses_task_and_strategy_without_cache_leaking_between_attempts(self):
        identity = 'official::model-x'
        settings = self.save(allowed_routes=[identity], coordinator={'route_id': identity, 'effort': 'low'},
                             route_profiles={identity: {'effort': 'auto'}})
        base = self.routes.catalog()[0]
        self.assertEqual(base['effort'], 'auto')
        normal = self.routes.resolve(identity)
        self.assertEqual(normal['effort'], 'medium')
        review = self.routes.resolve(identity, task={'role': 'reviewer'})
        self.assertEqual(review['effort'], 'high')
        self.assertEqual(review['config_fingerprint'], route_with_effort(base, 'high')['config_fingerprint'])
        self.assertNotEqual(review['config_fingerprint'], normal['config_fingerprint'])
        self.assertEqual(self.routes.resolve(identity)['config_fingerprint'], normal['config_fingerprint'])
        fast = self.save(strategy='time')
        self.assertNotEqual(configuration_fingerprint(fast), configuration_fingerprint(settings))
        self.assertEqual(self.routes.resolve(identity)['effort'], 'low')
        self.assertEqual(self.routes.resolve(identity, task={'dependencies': ['a', 'b', 'c']})['effort'], 'high')
        self.assertEqual(self.routes.resolve(identity, task={'strategy': 'quality'})['effort'], 'high')
        self.assertEqual(self.routes.resolve({'route_id': identity, 'effort': ''})['effort'], '')
        self.assertEqual(self.routes.catalog(settings=settings)[0]['selection_strategy'], 'balanced')
        self.assertEqual(self.routes.settings()['route_profiles'][identity]['effort'], 'auto')

    def test_auto_does_not_guess_unsupported_or_doubtful_levels(self):
        def cap(**levels):
            return {'mode': 'level', 'options': [{'value': k, 'status': v} for k, v in levels.items()]}
        self.assertEqual(resolve_effort('auto', None), '')
        self.assertEqual(resolve_effort('high', None), 'high', 'old snapshots retain explicit effort')
        self.assertEqual(resolve_effort('auto', {'mode': 'none', 'options': []}), '')
        self.assertEqual(resolve_effort('auto', cap(max='unverified', high='doubtful')), '')
        levels = cap(low='declared', medium='unverified', high='verified')
        self.assertEqual(resolve_effort('auto', levels, {'complexity': 'simple'}), 'low')
        self.assertEqual(resolve_effort('auto', levels, {'goal': '并发根因分析'}, 'cash'), 'high')
        self.assertEqual(resolve_effort('medium', levels), 'medium')
        self.assertEqual(resolve_effort('auto', cap(high='declared', low='unverified'), {'role': '秘书'}), 'high')
        with self.assertRaises(TeamRouteError):
            resolve_effort('unknown', levels)

    def test_picker_notices_deprioritize_but_do_not_revoke_an_exact_model(self):
        listed, exact, unavailable, missing_cli = ('official::model-x', 'official::legacy',
                                                    'official::old', 'cli-relay::model-x')
        self.sources[0].update(picker_filtered=True, picker_unavailable_models=['old'])
        self.sources[1].update(picker_filtered=True, picker_unavailable=True, models=[], model='model-x')
        self.save(allowed_routes=[missing_cli, unavailable, exact, listed])
        rows = self.routes.recommend({'preferred_route': missing_cli}, self.routes.catalog())
        self.assertEqual([r['route_id'] for r in rows], [listed, exact, missing_cli, unavailable])
        self.assertEqual([catalog_priority(r) for r in rows], [0, 1, 2, 2])
        self.assertEqual([r['catalog_notice'] for r in rows], ['', '未在单聊目录中', '来源当前不可用', '型号当前不可用'])
        for identity in (exact, unavailable, missing_cli):
            self.assertTrue(self.routes.resolve(identity)['available'])
        self.save(allowed_routes=[exact, unavailable])
        self.assertEqual(self.routes.resolve()['route_id'], exact)
        self.sources[0].update(models_loaded=False)
        self.assertEqual(self.routes.resolve(exact)['catalog_notice'], '', 'a cold cache is not a model rejection')
        self.save(route_profiles={exact: {'enabled': False}})
        with self.assertRaisesRegex(TeamRouteError, '停用'):
            self.routes.resolve(exact)

    def test_auto_selection_prefers_adjustable_model_among_healthy_routes(self):
        self.sources[0]['models'] = [{'id': 'gpt-4o'}, {'id': 'model-x'}]
        plain, adjustable = 'official::gpt-4o', 'official::model-x'
        self.save(allowed_routes=[plain, adjustable])
        self.assertEqual(self.routes.resolve()['route_id'], plain)
        self.assertEqual(self.routes.resolve({'effort': 'auto'}, task={'role': 'reviewer'})['effort'], 'high')
        self.assertEqual(self.routes.resolve({'effort': 'auto'})['route_id'], adjustable)
        self.sources[0]['picker_unavailable_models'] = ['model-x']
        selected = self.routes.resolve({'effort': 'auto'})
        self.assertEqual((selected['route_id'], selected['effort']), (plain, ''))
        self.assertIn('来源默认', selected['warnings'][-1])

    def test_role_effort_rechecks_observation_fingerprints_without_mutating_the_catalog(self):
        route = self.routes.catalog()[0]
        strong = route_with_effort(route, 'high')
        route['observations'] = [
            {'config_fingerprint': route['config_fingerprint'], 'stale': False},
            {'config_fingerprint': strong['config_fingerprint'], 'stale': True}]
        actual = route_with_effort(route, 'high')
        self.assertEqual([o['stale'] for o in actual['observations']], [True, False])
        self.assertEqual([o['stale'] for o in route['observations']], [False, True])

    def test_unknown_capabilities_and_false_inferred_flags_do_not_block(self):
        self.sources[0]['models'][0].update(capabilities=['text_only', 'non_chat'], selectable=False)
        identity = route_id('official', 'model-x')
        self.save(allowed_routes=[identity])
        result = self.routes.resolve({'provider': 'official', 'model': 'model-x'}, task={'required_capabilities': ['image']})
        self.assertTrue(result['available'])
        self.assertIsNone(result['cash_cost'])
        self.assertEqual(result['cost_state'], 'unknown')
        self.assertEqual(len(self.routes.recommend({'required_capabilities': ['image']}, [result])), 1)

    def test_subscription_auth_is_separate_from_api_harness(self):
        self.sources[0]['auth'] = {'mode': 'kimi_cli'}
        self.sources[0]['base_url'] = 'https://api.kimi.com/coding/v1'
        identity = route_id('official', 'model-x')
        self.save(allowed_routes=[identity])
        result = self.routes.resolve(identity)
        self.assertEqual(result['harness'], 'MW')
        self.assertEqual(result['source_kind'], 'api')
        self.assertEqual(result['billing_kind'], 'subscription')

    def test_preserve_subscription_strategy_does_not_prefer_consuming_it(self):
        api, native = route_id('official', 'model-x'), route_id('native', 'model-x')
        self.save(strategy='subscription', allowed_routes=[native, api])
        choices = self.routes.recommend({}, self.routes.catalog())
        self.assertEqual(choices[0]['route_id'], api)

    def test_resolve_enforces_explicit_permission_and_actual_configuration(self):
        identity = route_id('official', 'model-x')
        with self.assertRaisesRegex(TeamRouteError, '允许集合'):
            self.routes.resolve(identity)
        missing = route_id('missing', 'unknown')
        self.save(allowed_routes=[missing])
        with self.assertRaisesRegex(TeamRouteError, '尚未配置'):
            self.routes.resolve(missing)

    def test_official_harness_and_third_party_source_are_independent_and_no_secrets(self):
        identity = route_id('cli-relay', 'model-x')
        self.save(allowed_routes=[identity], route_profiles={identity: {'service_origin': 'relay',
                  'operator': '中转商 A', 'upstream': '未知', 'effort': 'high'}})
        route = self.routes.resolve(identity)
        self.assertEqual(route['harness'], 'Codex')
        self.assertEqual(route['source_kind'], 'cli_api')
        self.assertEqual(route['service_origin'], 'relay')
        self.assertEqual(route['account_pool'], 'relay')
        self.assertEqual(route['endpoint'], 'https://relay.invalid/v1')
        text = json.dumps(self.routes.catalog())
        for secret in ('password', 'private', 'do-not-copy', 'also-private'):
            self.assertNotIn(secret, text)
        self.assertNotIn('headers', text)
        with self.assertRaises(TeamRouteError):
            self.save(route_profiles={identity: {'api_key': 'cannot-store'}})

    def test_settings_survive_new_instance_with_project_inheritance_and_cas(self):
        initial = self.save(strategy='quality', max_cash=0, max_runtime=None)
        project = self.routes.save_settings({'revision': initial['revision'], 'strategy': 'time'}, 'project-1')
        self.assertEqual(project['strategy'], 'time')
        self.assertEqual(project['max_cash'], 0)
        self.assertIn('max_cash', project['inherited'])
        fresh = TeamRoutes(self.temp.name)
        self.assertEqual(fresh.settings('project-1'), project)
        with self.assertRaisesRegex(TeamRouteError, '其他操作'):
            fresh.save_settings({'revision': initial['revision'], 'strategy': 'cash'})
        restored = fresh.save_settings({'revision': project['revision'], 'inherit': ['strategy']}, 'project-1')
        self.assertEqual(restored['strategy'], 'quality')
        self.assertNotIn('strategy', restored['overrides'])

    def test_simultaneous_cas_allows_only_one_writer(self):
        def change(strategy):
            try:
                return TeamRoutes(self.temp.name).save_settings({'revision': 0, 'strategy': strategy})['revision']
            except TeamRouteError as error:
                return error.code
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(change, ['time', 'quality']))
        self.assertCountEqual(outcomes, [1, 'team_settings_conflict'])
        self.assertEqual(self.routes.settings()['revision'], 1)

    def test_failed_atomic_write_preserves_original(self):
        self.save(strategy='quality')
        before = self.routes.path.read_bytes()
        with patch('team_routes.os.replace', side_effect=OSError('injected')):
            with self.assertRaises(OSError):
                self.save(strategy='time')
        self.assertEqual(self.routes.path.read_bytes(), before)
        self.assertFalse(list(Path(self.temp.name).glob('*.tmp')))

    def test_observation_failure_advisory_then_recovery_and_config_staleness(self):
        identity = route_id('official', 'model-x')
        self.save(allowed_routes=[identity])
        route = self.routes.resolve(identity)
        self.routes.record_observation(identity, 'image', 'failure', {'summary': '真实传输拒绝'},
                                       'run-1', route['config_fingerprint'])
        failed = self.routes.resolve(identity)
        self.assertTrue(failed['available'])
        self.assertFalse(failed['observations'][0]['stale'])
        score = self.routes.recommend({'required_capabilities': ['image']}, [failed])[0]['recommendation_score']
        self.routes.record_observation(identity, 'image', 'success', {'receipt_id': 'r2'},
                                       'run-2', route['config_fingerprint'])
        recovered = self.routes.resolve(identity)
        self.assertGreater(self.routes.recommend({'required_capabilities': ['image']}, [recovered])[0]['recommendation_score'], score)
        self.sources[0]['base_url'] = 'https://changed.invalid/v1'
        self.assertTrue(all(r['stale'] for r in self.routes.resolve(identity)['observations']))
        with self.assertRaises(TeamRouteError):
            self.routes.record_observation(identity, 'image', 'failure', {'headers': {'Authorization': 'secret'}})

    def test_bad_schema_and_nonfinite_budget_rejected_without_mutation(self):
        for changes in ({'max_cash': float('nan')}, {'max_steps': True}, {'max_runtime': 0},
                        {'cash_currency': 'USD-token'}, {'review_policy': []}):
            with self.assertRaises(TeamRouteError):
                self.save(**changes)
        self.assertFalse(self.routes.path.exists())


if __name__ == '__main__':
    unittest.main()
