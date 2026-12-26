"""Current GPT options: isolated metadata and dynamic refresh regression."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers

IDS = ('gpt-6.2-astra', 'gpt-6.2-sol')

class CurrentGptOptionsTests(unittest.TestCase):
    def test_current_exact_ids(self):
        for name in IDS:
            row = providers.model_metadata(name)
            self.assertEqual(row['family'], 'gpt')
            self.assertTrue(row['selectable'])
            self.assertEqual(set(row['capabilities']), {'text', 'tools', 'image_input'})
            self.assertEqual(row['image_input_source'], 'official_model_docs')
            self.assertEqual(row['capability_source'], 'name_inference')
            self.assertFalse(row['verified'])
            self.assertFalse(row['default'])
            self.assertEqual(row['tier'], 'unknown')

    def test_exact_reference_and_explicit_text_only(self):
        for name in IDS:
            self.assertNotIn('image_input', providers.model_metadata(name + '-alias')['capabilities'])
            row = providers.model_metadata({'id': name, 'capabilities': ['text', 'text_only']})
            self.assertNotIn('image_input', row['capabilities'])
            self.assertEqual(row['image_input_source'], 'configured')
        for name in ('gpt-image-2.6-sunburst', 'gpt-image-2.6-flare', 'gpt-realtime-2.1'):
            self.assertFalse(providers.model_metadata(name)['selectable'])

    def test_input_ceiling_states_both_limits(self):
        # Pages show a 1,050,000 window, "Maximum input tokens: 922,000" and
        # 128,000 max output. Ceiling plus maximum output is the whole window, so
        # an input-kind entry is exact (2026-12-06). The former character
        # fallback made both models thrash checkpoints and readbacks.
        for name in IDS:
            self.assertEqual(providers.context_window_for({}, name), 922000)
            for output in (8192, providers.DEFAULT_MAX_OUTPUT_TOKENS, 128000):
                policy = providers.context_policy({}, name, output_tokens=output)
                self.assertEqual(policy['window_kind'], 'input')
                self.assertEqual(policy['available_input_tokens'], 922000)
                self.assertLessEqual(policy['available_input_tokens'] + output, 1050000)
        # GPT-6.1 Sol's page shows the same ceiling (re-verified 2026-12-06).
        self.assertEqual(providers.context_window_for({}, 'gpt-6.1-sol'), 922000)
        # Aliases are never extrapolated from the exact IDs.
        self.assertEqual(providers.context_window_for({}, 'gpt-6.2-sol-alias'), 0)

    def test_refresh_preserves_defaults_and_metadata(self):
        with tempfile.TemporaryDirectory(prefix='gpt-options-') as temporary, patch.object(providers, '_DATA', Path(temporary)), patch.object(providers, '_builtin_cli', return_value=None):
            old = 'gpt-6.1-sol'
            record = providers.normalize({'id': 'synthetic', 'protocol': 'responses',
                'base_url': 'https://synthetic.invalid', 'auth': {'mode': 'none'},
                'model': old, 'models': [{'id': old, 'verified': True, 'default': True}],
                'model_overrides': {old: {'max_output_tokens': 4096}}})
            path = Path(temporary) / 'providers.json'
            path.write_text(json.dumps({'schema_version': 1, 'providers': [record]}), encoding='utf-8')
            before = copy.deepcopy(providers.get_provider('synthetic'))
            with patch.object(providers, '_api_model_ids', return_value=[old, *IDS]) as listing:
                rows = providers.models('synthetic', refresh=True)
                listing.assert_called_once()
            self.assertEqual([r['id'] for r in rows], [*IDS, old])
            self.assertTrue(rows[-1]['verified'])
            self.assertTrue(rows[-1]['default'])
            for row in rows[:-1]:
                self.assertTrue(row['selectable'])
                self.assertIn('image_input', row['capabilities'])
                self.assertFalse(row['verified'])
                self.assertFalse(row['default'])
            after = providers.get_provider('synthetic')
            for field in before.keys() - {'models'}:
                self.assertEqual(after[field], before[field], field)
            with patch.object(providers, '_api_model_ids', side_effect=AssertionError('no network')):
                self.assertEqual(providers.models('synthetic'), rows)

    def test_empty_upstream_listing_keeps_the_catalog(self):
        # 2026-12-06: a 4Router group with no usable channel listed nothing and
        # a refresh replaced ten configured models with an empty catalog.
        with tempfile.TemporaryDirectory(prefix='gpt-options-') as temporary, patch.object(providers, '_DATA', Path(temporary)), patch.object(providers, '_builtin_cli', return_value=None):
            record = providers.normalize({'id': 'synthetic', 'protocol': 'anthropic',
                'base_url': 'https://synthetic.invalid', 'auth': {'mode': 'none'},
                'model': 'claude-opus-5', 'models': [{'id': 'claude-opus-5', 'default': True}, {'id': 'claude-opus-5-5'}]})
            path = Path(temporary) / 'providers.json'
            path.write_text(json.dumps({'schema_version': 1, 'providers': [record]}), encoding='utf-8')
            before = path.read_bytes()
            with patch.object(providers, '_api_model_ids', return_value=[]):
                with self.assertRaises(providers.MicuError) as caught:
                    providers.models('synthetic', refresh=True)
            self.assertEqual(caught.exception.code, 'models_empty')
            self.assertIn('已保留原目录', caught.exception.message)
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(providers.models('synthetic'), [])
            self.assertEqual([row['id'] for row in providers.get_provider('synthetic')['models']],
                             ['claude-opus-5', 'claude-opus-5-5'])
            # A non-empty listing still replaces the catalog as before.
            with patch.object(providers, '_api_model_ids', return_value=['claude-opus-5-5']):
                self.assertEqual([row['id'] for row in providers.models('synthetic', refresh=True)], ['claude-opus-5-5'])


class PickerCatalogTests(unittest.TestCase):
    def test_local_gateway_only_exposes_registered_public_modes_on_its_own_source(self):
        source = {'id': 'local_llm', 'vendor': 'local', 'protocol': 'chat_completions',
                  'base_url': 'http://127.0.0.1:18081/v1', 'configured': True}
        rows = [providers.model_metadata(name) for name in ('daily', 'auto', 'fast', 'vision', 'precise')]
        before = copy.deepcopy(rows)
        public = providers.picker_catalog(source, rows)
        self.assertEqual([(m['id'], m['label']) for m in public],
                         [('auto', '本机自动'), ('fast', '本机轻档'), ('daily', '本机强档')])
        self.assertTrue(all(m['picker_brand'] == '本地 AI' and not m['verified'] for m in public))
        self.assertEqual(providers.picker_catalog(source, public), public)
        self.assertEqual(rows, before)
        for change in ({'id': 'different'}, {'vendor': 'relay'}, {'base_url': 'https://remote.invalid/v1'},
                       {'base_url': 'https://www.localhost/v1'},
                       {'protocol': 'cli_dsh', 'api_source_id': 'local_llm'}, {'configured': False},
                       {'picker_unavailable': True}):
            with self.subTest(change=change):
                self.assertEqual(providers.picker_catalog({**source, **change}, rows), [])
        self.assertEqual(providers.picker_catalog(source, []), [])
        rows[0]['selectable'] = False
        rows[2] = providers.model_metadata({'id': 'fast', 'capabilities': ['text']})
        self.assertEqual(providers.picker_catalog({**source, 'picker_unavailable_models': ['auto']}, rows), [])

    def test_local_gateway_refresh_keeps_mode_metadata_and_default_provider(self):
        import default_model
        with tempfile.TemporaryDirectory() as tmp, patch.object(providers, '_DATA', Path(tmp)), \
                patch.object(providers, '_builtin_cli', return_value=None), patch('cli_registry.available', return_value=True):
            root = Path(tmp)
            online = providers.normalize({'id': 'online', 'protocol': 'chat_completions',
                'base_url': 'https://example.invalid', 'auth': {'mode': 'none'}, 'model': 'deepseek-flash'})
            local = providers.normalize({'id': 'local_llm', 'vendor': 'local', 'protocol': 'chat_completions',
                'base_url': 'http://127.0.0.1:18081/v1', 'auth': {'mode': 'none'}, 'label': '本地 AI',
                'model': 'auto', 'models': ['auto', {'id': 'fast', 'capabilities': ['text','tools','text_only']},
                    {'id': 'daily', 'capabilities': ['text','tools','image_input']}],
                'model_overrides': {'fast': {'context_window_tokens': 8192}}})
            bound = providers.normalize({'id': 'local_dsh', 'protocol': 'cli_dsh', 'api_source_id': 'local_llm',
                'base_url': local['base_url'], 'model': 'auto', 'models': []})
            (root/'providers.json').write_text(json.dumps({'schema_version': 1, 'providers': [online, local, bound]}))
            settings = root/'settings.json'
            settings.write_text(json.dumps({'default_provider': 'online', 'default_model': 'deepseek-flash'}))
            prior = settings.read_bytes()
            with patch.object(providers, '_api_model_ids', return_value=['daily', 'auto', 'fast', 'special']) as fetch:
                initial = providers.model_catalogs('local_llm')
                fetch.assert_not_called()
                updated = providers.model_catalogs('local_llm', refresh=True)
                fetch.assert_called_once()
            self.assertEqual(initial, updated)
            self.assertEqual(updated['source_catalogs']['local_dsh'], [])
            models = {row['id']: row for row in updated['models']}
            self.assertIn('text_only', models['fast']['capabilities'])
            self.assertIn('image_input', models['daily']['capabilities'])
            raw = providers.get_provider('local_llm')
            self.assertEqual(raw['model_overrides']['fast']['context_window_tokens'], 8192)
            self.assertIn('special', {row['id'] for row in raw['models']})
            self.assertEqual(default_model.effective(root, providers.providers())['provider'], 'online')
            self.assertEqual(settings.read_bytes(), prior)

    def test_targeted_families_and_same_source_snapshots(self):
        hidden = ['qwen1.5-7b-chat', 'qwen2.5-math-1.5b-instruct', 'gpt-5.4-mini-2026-03-17',
                  'gemini-2.5-flash-lite', 'deepseek-r1-distill-qwen-1.5b', 'MiniMax/speech-02-turbo',
                  'qwen3.7-text-rerank', 'qwen3.5-omni-flash-realtime', 'qwen-vl-ocr',
                  'gpt-5.5-2026-04-23', 'o3-2025-04-16', 'claude-opus-4-5-20251101']
        visible = ['gpt-5.5', 'o3', 'claude-opus-4-5', 'deepseek-flash', 'gpt-6.2-sol', 'qwen3.8-flash',
                   'gpt-5.4-2026-03-05', 'my-mini', 'custom/ocr', 'custom-2026-03-17']
        rows = [providers.model_metadata(mid) for mid in hidden + visible]
        self.assertEqual([r['id'] for r in providers.picker_catalog({}, rows)], ['gpt-6.2-sol', 'deepseek-flash'])
        self.assertEqual([r['id'] for r in rows], hidden + visible)

    def test_shared_owner_refresh_keeps_explicit_routes_and_complete_storage(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(providers, '_DATA', Path(tmp)), \
                patch.object(providers, '_builtin_cli', return_value=None), patch('cli_registry.available', return_value=True):
            source = providers.normalize({'id': 'owner', 'protocol': 'responses', 'base_url': 'https://example.invalid',
                'model': 'gpt-6.2-sol', 'models': ['gpt-6.2-sol', 'gpt-5-mini', 'gpt-5-nano', 'gpt-4o-mini',
                    'qwen1.5-7b-chat', {'id': 'gpt-5.4-nano', 'capabilities': ['text', 'tools']}],
                'auth': {'mode': 'none'}, 'model_overrides': {'gpt-4o-mini': {'max_output_tokens': 4096}}})
            bound = providers.normalize({'id': 'bound', 'protocol': 'cli_codex', 'api_source_id': 'owner',
                'base_url': source['base_url'], 'model': 'gpt-5-mini', 'models': []})
            path = Path(tmp, 'providers.json')
            path.write_text(json.dumps({'schema_version': 1, 'providers': [source, bound]}), encoding='utf-8')
            Path(tmp, 'settings.json').write_text(json.dumps({'default_provider': 'bound', 'default_model': 'gpt-5-nano'}))
            all_ids = [row['id'] for row in source['models']]
            expected = ['gpt-6.2-sol']
            for item in providers.providers():
                self.assertEqual([row['id'] for row in item['models']], expected)
                self.assertEqual(providers.picker_catalog(item, item['models']), item['models'])
            for identity in ('owner', 'bound'):
                with patch.object(providers, '_api_model_ids', return_value=all_ids):
                    self.assertEqual([row['id'] for row in providers.models(identity, refresh=True)], expected)
                self.assertEqual([row['id'] for row in providers.get_provider(identity)['models']], all_ids)
            self.assertEqual([row['id'] for row in json.loads(path.read_text())['providers'][0]['models']], all_ids)

    def test_only_best_eligible_model_per_bailian_or_qoder_brand(self):
        api = {'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1'}
        ids = ['qwen4-max', 'qwen3.8-max', 'qwen-flash', 'ZHIPU/GLM-5.4', 'glm-5.3',
               'stepfun/step-5', 'kimi/kimi-k3.1-pro', 'kimi-k3.1-pro']
        rows = [providers.model_metadata(mid) for mid in ids]
        self.assertEqual([r['id'] for r in providers.picker_catalog(api, rows)],
                         ['qwen4-max', 'kimi-k3.1-pro', 'ZHIPU/GLM-5.4', 'stepfun/step-5'])
        api['picker_unavailable_models'] = ['qwen4-max']
        self.assertEqual(providers.picker_catalog(api, rows)[0]['id'], 'qwen3.8-max')
        cli = {'protocol': 'cli_qoder'}
        rw = [providers.model_metadata({'id': k, 'label': v, 'capabilities': ['text', 'tools']})
              for k, v in [('auto', 'Auto'), ('dmodel', 'DeepSeek-V4-Pro'), ('dfmodel', 'DeepSeek-Flash'),
                           ('qmodel_latest', 'Qwen4-Max'), ('qmodel_38max', 'Qwen3.8-Max')]]
        self.assertEqual([r['id'] for r in providers.picker_catalog(cli, rw)], ['dfmodel', 'qmodel_latest'])
        self.assertEqual(providers.picker_catalog(cli, [rw[1]]), [])
        incapable = providers.model_metadata({'id': 'gpt-6.2-sol', 'capabilities': ['text']})
        self.assertFalse(providers.picker_catalog({}, [incapable]))

    def test_flash_only_picker_keeps_exact_pro_metadata(self):
        raw = [providers.model_metadata(m) for m in
               ('deepseek-v4-pro', 'vanchin/deepseek-v4-pro-0813', 'deepseek-v4.1-flash', 'deepseek-flash')]
        before = copy.deepcopy(raw)
        for host in ('api.deepseek.com', 'dashscope.aliyuncs.com'):
            source = {'base_url': 'https://' + host + '/v1', 'protocol': 'chat_completions'}
            self.assertEqual(providers.picker_catalog(source, raw)[0]['id'], 'deepseek-flash')
            self.assertEqual(providers.picker_catalog(source, raw[:2]), [])
            source['picker_unavailable_models'] = ['deepseek-flash', 'deepseek-v4.1-flash']
            self.assertEqual(providers.picker_catalog(source, raw), [])
        self.assertEqual(raw, before)
        self.assertTrue(raw[0]['selectable'])

    def test_no_health_or_directory_history_is_eligible_and_rank_is_not_identity(self):
        source = {'id': 'new', 'configured': True, 'protocol': 'chat_completions',
                  'base_url': 'https://new.invalid', 'label':'私有接口',
                  'models': [providers.model_metadata(mid) for mid in
                             ('k3.1-pro-highspeed', 'k3-256k', 'k3', 'k3.1-pro')]}
        with tempfile.TemporaryDirectory() as tmp, patch.object(providers, '_DATA', Path(tmp)):
            public = providers._picker_sources([source], {})[0]
            self.assertFalse(public['picker_unavailable'])
            self.assertEqual([r['id'] for r in public['models']], ['k3.1-pro', 'k3.1-pro-highspeed', 'k3', 'k3-256k'])

    def test_short_labels_distinguish_only_real_groups_and_bound_cli(self):
        import agent_catalog
        upstream = {'id':'one', 'label':'Sub2API · ChatGPT-Pro【稳定】', 'vendor':'Sub2API',
                    'base_url':'https://relay.invalid', 'group':'ChatGPT-Pro【稳定】', 'protocol':'responses',
                    'models':[{'id':'gpt-6.2-sol'}]}
        second = {**upstream, 'id':'two', 'group':'Claude-Kiro【稳定】'}
        bound = {**upstream, 'id':'shell', 'api_source_id':'one', 'protocol':'cli_codex'}
        builtin = {'id':'codex_cli', 'protocol':'cli_codex', 'builtin':True, 'label':'Codex · 本机登录'}
        agent_catalog.set_labels([upstream, second, bound, builtin])
        self.assertEqual([row['picker_label'] for row in (upstream, second, bound, builtin)],
                         ['Sub2API · ChatGPT-Pro', 'Sub2API · Claude-Kiro', 'Sub2API · ChatGPT-Pro · Codex', 'Codex'])
        agent_catalog.set_labels([upstream, bound])
        self.assertEqual(bound['picker_label'], 'Sub2API · Codex')

    def test_unavailable_and_below_floor_groups_do_not_qualify_visible_source_label(self):
        active = {'id':'active', 'configured': True, 'base_url':'https://4router.net',
                  'group':'ClaudeMax', 'protocol':'cli_claude', 'label':'4Router · Claude Code（ClaudeMax）',
                  'models':[providers.model_metadata('claude-opus-5-5')]}
        unavailable = {**active, 'id':'retired', 'group':'ccMax-sale'}
        below_floor = {**active, 'id':'legacy', 'group':'old', 'models':[providers.model_metadata('gpt-4o-mini')]}
        with tempfile.TemporaryDirectory() as tmp, patch.object(providers, '_DATA', Path(tmp)), \
                patch('cli_registry.available', return_value=True):
            projected = providers._picker_sources([active, unavailable, below_floor], {})
        self.assertEqual(projected[0]['picker_label'], '4Router · Claude Code')
        self.assertEqual(projected[0]['label'], '4Router · Claude Code（ClaudeMax）')
        self.assertTrue(projected[1]['picker_unavailable'])
        self.assertFalse(projected[2]['models'])

    def test_source_health_group_recovery_and_shared_catalogs(self):
        import source_health
        with tempfile.TemporaryDirectory() as tmp, patch.object(providers, '_DATA', Path(tmp)), \
                patch.object(providers, '_builtin_cli', return_value=None), patch('cli_registry.available', return_value=True):
            owner = providers.normalize({'id': 'test', 'base_url':'https://4router.net/v1',
                'group':'ClaudeExtern', 'protocol':'anthropic', 'auth':{'mode':'none'},
                'models':['claude-opus-5-5', 'claude-sonnet-5-5']})
            shell = providers.normalize({'id':'shell', 'protocol':'cli_claude', 'api_source_id':'test',
                'base_url':owner['base_url'], 'model':'claude-opus-5-5'})
            Path(tmp, 'providers.json').write_text(json.dumps({'schema_version':1, 'providers':[owner, shell]}))
            self.assertTrue(all(s['picker_unavailable'] for s in providers.providers()))
            with patch.object(providers, '_api_model_ids', return_value=['claude-opus-5-5','claude-sonnet-5-5']) as fetch:
                result = providers.model_catalogs('shell', refresh=True)
                fetch.assert_called_once()
            self.assertEqual(len(result['models']), 2)
            source_health.record(Path(tmp), 'shell', 'claude-opus-5-5', origin='probe', ok=False, kind='model_unavailable')
            group = providers.model_catalogs('test')['source_catalogs']
            self.assertEqual([r['id'] for r in group['shell']], ['claude-sonnet-5-5'])
            self.assertEqual(len(group['test']), 2)
            source_health.record(Path(tmp), 'test', 'claude-sonnet-5-5', origin='probe', ok=False, kind='billing')
            self.assertTrue(all(s['picker_unavailable'] and not s['models'] for s in providers.providers()))

if __name__ == '__main__':
    unittest.main()
