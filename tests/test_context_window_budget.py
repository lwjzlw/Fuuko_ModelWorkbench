"""Automatic context budget follows documented/declared model windows (2026-11-02)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers
import request_budget


def source(**fields):
    return providers.normalize({'id': 'synthetic', 'protocol': 'anthropic', 'base_url': 'https://synthetic.invalid',
                                'auth': {'mode': 'none'}, 'model': 'exact-model', **fields})


class AutomaticContextBudgetTests(unittest.TestCase):
    def test_known_million_token_models_have_no_character_ceiling(self):
        item = source()
        for model in ('claude-opus-5-5', 'deepseek-flash', 'deepseek-v4-pro', 'k3.1-pro', 'kimi-for-coding'):
            with self.subTest(model=model):
                effective = providers.effective_provider(item, model)
                self.assertIsNone(providers.context_budget(effective, model))
                self.assertGreater(providers.context_policy(effective, model)['available_input_tokens'], 600000)
                # Resolving reference capabilities does not rewrite the source record.
                self.assertEqual(effective['context_window_tokens'], 0)

    def test_actual_request_output_reserve_overrides_source_default(self):
        policy = providers.context_policy(source(), 'grok-4.7', output_tokens=8192)
        self.assertEqual(policy['available_input_tokens'], 491808)
        self.assertEqual(policy['reserved_output_tokens'], 8192)

    def test_256k_model_reserves_output(self):
        item = source()
        self.assertEqual(providers.context_policy(item, 'k3-256k')['available_input_tokens'], 262144 - providers.DEFAULT_MAX_OUTPUT_TOKENS)
        item = source(max_output_tokens=8192)
        self.assertEqual(providers.context_policy(item, 'k3-256k')['available_input_tokens'], 262144 - 8192)

    def test_source_default_model_is_used_without_explicit_model(self):
        item = source(model='k3-256k')
        self.assertEqual(providers.context_policy(item)['available_input_tokens'], 262144 - providers.DEFAULT_MAX_OUTPUT_TOKENS)

    def test_legacy_char_setting_does_not_override_known_token_window(self):
        item = source(context_chars=150000, context_window_tokens=65536)
        self.assertIsNone(providers.context_budget(item, 'claude-opus-5-5'))
        override = source(model_overrides={'k3.1-pro': {'context_chars': 80000}})
        effective = providers.effective_provider(override, 'k3.1-pro')
        self.assertIsNone(providers.context_budget(effective, 'k3.1-pro'))
        self.assertEqual(providers.context_budget(source(context_chars=80000), 'unknown'), 80000)

    def test_declared_window_beats_documented_window(self):
        item = source(context_window_tokens=65536, max_output_tokens=4096)
        self.assertEqual(providers.context_policy(item, 'claude-opus-5-5')['available_input_tokens'], 65536 - 4096)
        tiny = source(context_window_tokens=8192)
        self.assertEqual(providers.context_policy(tiny, 'claude-opus-5-5')['available_input_tokens'], 0)
        self.assertTrue(providers.context_policy(tiny, 'claude-opus-5-5')['output_reserve_exhausts_window'])
        self.assertEqual(providers.context_policy(source(context_window_tokens=8192, max_output_tokens=4096))['available_input_tokens'], 4096)

    def test_unknown_and_case_variant_models_get_the_long_context_assumption(self):
        # 2026-12-06: the former 150,000-character fallback left 1M-class models with
        # ~40K effective tokens and made two GPT-6.2 sessions thrash.
        item = source()
        for model in ('exact-model', 'Claude-Opus-5-5', 'claude-opus-5-5-relay', 'codex-auto-review',
                      'gemini-3.1-pro-preview-high', 'gemini-3.1-flash-image', 'gpt-image-2', ''):
            with self.subTest(model=model):
                policy = providers.context_policy(item, model)
                self.assertEqual(policy['window_source'], 'assumed')
                self.assertEqual(policy['window_tokens'], providers.ASSUMED_CONTEXT_WINDOW_TOKENS)
                self.assertEqual(policy['budget_mode'], 'tokens')
                self.assertEqual(policy['available_input_tokens'],
                                 providers.ASSUMED_CONTEXT_WINDOW_TOKENS - providers.DEFAULT_MAX_OUTPUT_TOKENS)
                self.assertIsNone(providers.context_budget(item, model))
                # Never reported as a known window: CLI shells keep their own fallbacks.
                self.assertEqual(providers.context_window_for(item, model), 0)
                self.assertEqual(item['context_window_tokens'], 0)
        # An explicitly configured character budget is still honoured.
        self.assertEqual(providers.context_budget(source(context_chars=80000), 'exact-model'), 80000)
        self.assertEqual(providers.context_policy(source(context_chars=80000), 'exact-model')['budget_mode'],
                         'characters')

    def test_relay_and_bailian_models_are_registered(self):
        # Spot checks of the 2026-12-06 audit (work/20261206-context-windows/).
        cases = {'claude-3-7-sonnet-20250219': (200000, 'total'), 'claude-opus-4-1-20250805': (200000, 'total'),
                 'qwen4-max': (1000000, 'total'), 'qwen3.7-max-2026-06-08': (1000000, 'total'),
                 'qwen-plus-2025-07-14': (98304, 'input'), 'qwen-long': (10000000, 'total'),
                 'glm-5.4': (1048576, 'total'), 'glm-5.1': (169984, 'input'),
                 'gemma-4-31b-it': (262144, 'input'), 'gemini-pro-latest': (1048576, 'input')}
        for model, (tokens, kind) in cases.items():
            with self.subTest(model=model):
                entry = providers.KNOWN_CONTEXT_CAPABILITIES[model]
                self.assertEqual((entry['tokens'], entry['kind']), (tokens, kind))
                self.assertTrue(entry['reference'])
        self.assertEqual(providers.KNOWN_CONTEXT_CAPABILITIES['gemma-4-31b-it']['source'], 'provider_api')
        self.assertNotIn('aqa', providers.KNOWN_CONTEXT_CAPABILITIES)  # not a chat model
        # Every registered window fits the declared-window bounds.
        for model, entry in providers.KNOWN_CONTEXT_CAPABILITIES.items():
            with self.subTest(model=model):
                self.assertTrue(0 < entry['tokens'] <= providers.MAX_CONTEXT_WINDOW_TOKENS)
                self.assertIn(entry['kind'], ('total', 'input'))

    def test_window_lookup_reports_source(self):
        self.assertEqual(providers.context_window_for(source(), 'deepseek-flash'), 1000000)
        self.assertEqual(providers.context_window_for(source(context_window_tokens=32768), 'deepseek-flash'), 32768)
        self.assertEqual(providers.context_window_for(source(), 'unknown'), 0)

    def test_current_source_models_get_distinct_budgets(self):
        cases = {'grok-4.5': 468000, 'grok-4.6': 468000, 'grok-4.7': 468000,
                 'claude-opus-4-5-20251101': 168000, 'claude-sonnet-4-5-20250929': 168000,
                 'claude-haiku-4-5-20251001': 168000, 'claude-opus-4-6': 968000,
                 'gemini-3.1-pro-preview': 1048576, 'gemini-3.1-pro-preview-customtools': 1048576,
                 # "Maximum input tokens: 922,000" on each model page (re-verified 2026-12-06).
                 'gpt-6-astra': 922000, 'gpt-5.6-sol': 922000, 'gpt-5.6-terra': 922000,
                 'gpt-5.6-luna': 922000, 'kimi-for-coding-highspeed': 230144}
        for model, tokens in cases.items():
            with self.subTest(model=model):
                item = source()
                policy = providers.context_policy(item, model)
                self.assertEqual(policy['available_input_tokens'], tokens)
                self.assertIsNone(policy['context_chars'])
                self.assertEqual(policy['budget_mode'], 'tokens')
                self.assertEqual(item['context_window_tokens'], 0)
                self.assertNotEqual(policy['window_source'], 'configured')

    def test_input_only_limit_does_not_deduct_output_twice(self):
        policy = providers.context_policy(source(max_output_tokens=131072), 'gemini-3.1-pro-preview')
        self.assertEqual(policy['window_kind'], 'input')
        self.assertEqual(policy['available_input_tokens'], 1048576)
        self.assertEqual(policy['reserved_output_tokens'], 131072)
        # An explicitly configured relay limit is still a combined limit.
        policy = providers.context_policy(source(context_window_tokens=200000, max_output_tokens=32000),
                                          'gemini-3.1-pro-preview')
        self.assertEqual(policy['available_input_tokens'], 168000)
        self.assertEqual(policy['window_source'], 'configured')

    def test_selected_model_override_and_local_deployment_are_resolved(self):
        item = source(model='auto', context_window_tokens=32768, max_output_tokens=4096,
                      model_overrides={'long': {'context_window_tokens': 65536}})
        self.assertEqual(providers.context_policy(item, 'auto')['available_input_tokens'], 28672)
        self.assertEqual(providers.context_policy(item, 'long')['available_input_tokens'], 61440)
        self.assertEqual(item['context_window_tokens'], 32768)
        small_relay = source(model_overrides={'grok-4.7': {'context_window_tokens': 100000,
                                                          'max_output_tokens': 8192}})
        self.assertEqual(providers.context_policy(small_relay, 'grok-4.7')['available_input_tokens'], 91808)
        self.assertEqual(providers.context_window_for(small_relay, 'grok-4.7'), 100000)


if __name__ == '__main__':
    unittest.main()
