"""GPT official catalog: chat models usable with tools, special-purpose models filtered."""
import sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers


class GptCatalogTests(unittest.TestCase):
    def meta(self, name):
        return providers.model_metadata({'id': name})

    def test_chat_models_get_text_and_tools(self):
        for name in ('gpt-6.1-sol', 'gpt-6-astra', 'gpt-5.5-pro', 'gpt-5.3-codex', 'gpt-4.1', 'o3', 'o4-mini',
                     'o3-2025-04-16', 'chat-latest'):
            item = self.meta(name)
            self.assertEqual(item['family'], 'gpt', name)
            self.assertEqual(item['capabilities'], ['text', 'tools'], name)

    def test_tiers_follow_size_suffix(self):
        self.assertEqual(self.meta('gpt-5.4-nano')['tier'], 'economy')
        self.assertEqual(self.meta('gpt-5.4-mini')['tier'], 'fast')
        self.assertEqual(self.meta('gpt-6.1-sol')['tier'], 'unknown')

    def test_special_purpose_models_are_not_chat(self):
        for name in ('gpt-image-2', 'gpt-4o-mini-tts', 'gpt-realtime-2.1', 'gpt-4o-transcribe',
                     'gpt-audio-mini', 'gpt-5-search-api', 'gpt-3.5-turbo-instruct', 'gpt-live-1',
                     'chatgpt-image-latest', 'davinci-002'):
            caps = self.meta(name)['capabilities']
            self.assertIn('non_chat', caps, name)
            self.assertNotIn('tools', caps, name)

    def test_gpt63_subscription_and_official_model_have_separate_effort_levels(self):
        import reasoning_effort as effort
        import quota
        name = 'gpt-6.3-astra'
        fixed = ['low', 'medium', 'high', 'xhigh', 'max']
        raw = [providers.model_metadata({'id': name, 'supported_reasoning_efforts': [*fixed, 'ultra']})]
        cli = {'id': 'codex_cli', 'protocol': 'cli_codex', 'auth': {'mode': 'cli'}}
        api = {'id': 'owner', 'protocol': 'responses', 'base_url': 'https://api.openai.com/v1'}
        for src in (cli, api):
            rows = providers.picker_catalog(src, [self.meta('gpt-6.2-sol'), *raw])
            self.assertEqual(rows[0]['id'], name)
            self.assertIn('image_input', rows[0]['capabilities'])
        self.assertEqual(providers.context_window_for(api, name), 922000)
        self.assertEqual(quota.price_for(name), (8.0, 0.4, 40.0))
        self.assertEqual(quota.price_for('gpt-6.2-sol'), (2.0, 0.1, 10.0))
        self.assertEqual(quota.price_for('gpt-6.2-astra'), (8.0, 0.4, 40.0))
        for src, expected in ((cli, fixed + ['ultra']), (api, fixed),
                              (dict(api, protocol='cli_codex', api_source_id='owner'), fixed)):
            cap = effort.capability(src, name, models=raw)
            self.assertEqual([o['value'] for o in cap['options']], expected)
            self.assertEqual(effort.probe_levels(src, name, raw), expected)
        relay = dict(api, base_url='https://api.openai.com.example.invalid/v1')
        self.assertIn('ultra', effort.probe_levels(relay, name))
        self.assertEqual(providers.picker_catalog(cli, []), [])
        self.assertEqual(providers.picker_catalog(api, [self.meta('gpt-6.3-astra-healthcare')]), [])

    def test_subscription_directory_ids_require_real_rows(self):
        for mid in ['gpt-6-luna', 'gpt-5.6-luna', 'gemini-pro-orchestrator-argon']:
            source = {'protocol': 'cli_agy' if mid.startswith('gemini') else 'cli_codex'}
            self.assertEqual([m['id'] for m in providers.picker_catalog(source, [self.meta(mid)])], [mid])
        import cli_codex
        from unittest.mock import patch
        rows = [{'id': 'gpt-6.3-astra'}]
        with patch.object(cli_codex, '_MODELS_CACHE', {'at': 10, 'models': rows, 'ttl': 1800}):
            with patch.object(cli_codex.time, 'monotonic', return_value=20):
                self.assertTrue(cli_codex.models_cached())
            with patch.object(cli_codex.time, 'monotonic', return_value=1810):
                self.assertFalse(cli_codex.models_cached())
                self.assertEqual(cli_codex.cached_models(), rows)
        with patch.object(cli_codex, '_MODELS_CACHE', {'at': 10, 'models': [], 'ttl': 60}), \
                patch.object(cli_codex.time, 'monotonic', return_value=20), \
                patch.object(cli_codex, 'find_codex', return_value=None) as find:
            self.assertFalse(cli_codex.models_cached())
            self.assertEqual(cli_codex.list_models(), [])
            find.assert_not_called()
            with self.assertRaises(ValueError):
                cli_codex.list_models(refresh=True)
            find.assert_called_once()

    def test_unrelated_names_unchanged(self):
        self.assertEqual(self.meta('omni-moderation-latest')['family'], 'unknown')
        self.assertEqual(self.meta('claude-opus-5-5')['family'], 'claude')

    def test_verified_context_windows(self):
        # Every model page re-checked 2026-12-06. A page showing "Maximum input tokens"
        # is registered as that input ceiling (ceiling + 128,000 output = the window).
        cases = {922000: ('input', 'gpt-5.6-terra', 'gpt-5.6-luna', 'gpt-5.6-sol', 'gpt-6-astra', 'gpt-6-sol',
                          'gpt-6-luna', 'gpt-6.1-sol', 'gpt-6.1-terra', 'gpt-6.2-sol', 'gpt-6.2-astra'),
                 272000: ('input', 'gpt-5.4-mini', 'gpt-5.4-mini-2026-03-17', 'gpt-5.4-nano', 'gpt-5.3-codex',
                          'gpt-5', 'gpt-5-mini-2025-08-07', 'chat-latest'),
                 1050000: ('total', 'gpt-5.5', 'gpt-5.5-2026-04-23', 'gpt-5.4', 'gpt-5.4-pro-2026-03-05'),
                 400000: ('total', 'gpt-5.2', 'gpt-5.1-2025-11-13', 'gpt-5-pro'),
                 200000: ('total', 'o3', 'o3-2025-04-16'),
                 1047576: ('total', 'gpt-4.1', 'gpt-4.1-mini-2025-04-14'),
                 128000: ('total', 'gpt-4o', 'gpt-4o-2024-11-20', 'gpt-4o-mini-2024-07-18')}
        for tokens, (kind, *names) in cases.items():
            for name in names:
                with self.subTest(model=name):
                    entry = providers.KNOWN_CONTEXT_CAPABILITIES[name]
                    self.assertEqual((entry['tokens'], entry['kind']), (tokens, kind))
                    self.assertTrue(entry['reference'].startswith('https://developers.openai.com/api/docs/models/'))
        # A dated snapshot cites the base model page that lists it.
        self.assertTrue(providers.KNOWN_CONTEXT_CAPABILITIES['gpt-4o-2024-11-20']['reference'].endswith('/gpt-4o'))
        # IDs without a public model page stay on the long-context assumption.
        for name in ('codex-auto-review', 'gpt-6.2-sol-healthcare'):
            self.assertNotIn(name, providers.KNOWN_CONTEXT_CAPABILITIES)
        # The two looping 2026-12-06 sessions ran these in the character fallback.
        for name in ('gpt-6.2-sol', 'gpt-6.2-astra'):
            policy = providers.context_policy({'protocol': 'responses'}, name)
            self.assertEqual(policy['budget_mode'], 'tokens', name)
            self.assertIsNone(policy['context_chars'], name)


if __name__ == '__main__':
    unittest.main()
