"""Offline accounting tests: protocol semantics, missing data, and safe audit."""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from usage_stats import (FIELDS, MAX_RAW_DEPTH, MAX_RAW_ENTRIES, MAX_SAFE_INTEGER,
                         normalize_usage, sanitize_usage, summarize_usages)


class UsageNormalizationTests(unittest.TestCase):
    def test_anthropic_input_excludes_cache(self):
        usage = normalize_usage({'input_tokens': 10, 'output_tokens': 7,
            'cache_read_input_tokens': 40, 'cache_creation_input_tokens': 50}, 'anthropic')
        self.assertEqual([usage[k] for k in FIELDS], [100, 7, 40, 50, 10])

    def test_anthropic_missing_cache_does_not_invent_zero_or_full_input(self):
        usage = normalize_usage({'input_tokens': 10, 'output_tokens': 7}, 'anthropic')
        self.assertEqual(usage['uncached_input_tokens'], 10)
        self.assertIsNone(usage['input_tokens'])
        self.assertIsNone(usage['cache_read_tokens'])
        self.assertIsNone(usage['cache_write_tokens'])

    def test_reported_zeros_are_measurements(self):
        usage = normalize_usage({'input_tokens': 0, 'output_tokens': 0,
            'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 0}, 'anthropic')
        self.assertEqual([usage[k] for k in FIELDS], [0] * 5)
        result = summarize_usages([usage])
        self.assertEqual(result['cache_reported_requests'], 1)
        self.assertEqual(result['reported_requests'], dict.fromkeys(FIELDS, 1))

    def test_openai_chat_total_is_not_added_to_cache(self):
        usage = normalize_usage({'prompt_tokens': 100, 'completion_tokens': 7,
            'prompt_tokens_details': {'cached_tokens': 40, 'cache_write_tokens': 50}}, 'chat_completions')
        self.assertEqual([usage[k] for k in FIELDS], [100, 7, 40, 50, 10])

    def test_openai_responses_uses_input_details(self):
        usage = normalize_usage({'input_tokens': 100, 'output_tokens': 7,
            'input_tokens_details': {'cached_tokens': 40, 'cache_write_tokens': 50},
            'prompt_tokens': 9999, 'completion_tokens': 9999}, 'responses')
        self.assertEqual([usage[k] for k in FIELDS], [100, 7, 40, 50, 10])

    def test_openai_unreported_write_stays_unknown(self):
        usage = normalize_usage({'prompt_tokens': 100, 'completion_tokens': 7,
            'prompt_tokens_details': {'cached_tokens': 40}}, 'chat_completions')
        self.assertEqual(usage['input_tokens'], 100)
        self.assertEqual(usage['cache_read_tokens'], 40)
        self.assertIsNone(usage['cache_write_tokens'])
        self.assertIsNone(usage['uncached_input_tokens'])

    def test_deepseek_hit_miss_are_explicit_and_can_supply_total(self):
        for prompt in ({}, {'prompt_tokens': 100}):
            usage = normalize_usage({**prompt, 'completion_tokens': 7,
                'prompt_cache_hit_tokens': 40, 'prompt_cache_miss_tokens': 60}, 'chat_completions')
            self.assertEqual([usage[k] for k in FIELDS], [100, 7, 40, None, 60])
            self.assertEqual(usage['semantic'], 'deepseek')

    def test_nested_billing_wins_over_conflicting_outer_aliases(self):
        raw = {'prompt_tokens': 1010, 'completion_tokens': 56,
            'usage_semantic': 'openai', 'usage_source': 'anthropic',
            'input_tokens': 1010, 'output_tokens': 0,
            'prompt_tokens_details': {'cached_tokens': 0, 'cache_write_tokens': 820,
                                     'cached_creation_tokens': 820},
            'billing_usage': {'source': 'claude_messages', 'semantic': 'anthropic',
                'claude_usage': {'input_tokens': 190, 'output_tokens': 56,
                    'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 820,
                    'cache_creation': {'ephemeral_5m_input_tokens': 820},
                    'claude_cache_creation_5_m_tokens': 0, 'claude_cache_creation_1_h_tokens': 0}}}
        usage = normalize_usage(raw, 'chat_completions')
        self.assertEqual([usage[k] for k in FIELDS], [1010, 56, 0, 820, 190])
        self.assertEqual(usage['source'], 'billing_usage.claude_usage')
        self.assertEqual(usage['raw']['output_tokens'], 0)
        self.assertEqual(usage['raw']['billing_usage']['claude_usage']['input_tokens'], 190)
        # Different, valid inner counts must override both outer cache and total.
        raw['billing_usage']['claude_usage']['cache_read_input_tokens'] = 20
        changed = normalize_usage(raw, 'chat_completions')
        self.assertEqual(changed['input_tokens'], 1030)
        self.assertEqual(changed['cache_read_tokens'], 20)

    def test_partial_billing_only_fills_missing_fields_from_outer(self):
        usage = normalize_usage({'prompt_tokens': 100, 'completion_tokens': 7,
            'prompt_tokens_details': {'cached_tokens': 40, 'cache_write_tokens': 50},
            'billing_usage': {'claude_usage': {'input_tokens': 10}}}, 'chat_completions')
        self.assertEqual([usage[k] for k in FIELDS], [100, 7, 40, 50, 10])

    def test_invalid_billing_does_not_replace_valid_outer(self):
        usage = normalize_usage({'prompt_tokens': 100, 'completion_tokens': 7,
            'billing_usage': {'claude_usage': {'input_tokens': 'SYNTHETIC-SECRET',
                                             'output_tokens': True}}}, 'chat_completions')
        self.assertEqual(usage['input_tokens'], 100)
        self.assertEqual(usage['output_tokens'], 7)
        self.assertEqual(usage['source'], 'usage')

    def test_cache_aliases_have_priority_and_are_never_summed(self):
        usage = normalize_usage({'prompt_tokens': 100,
            'prompt_tokens_details': {'cached_tokens': 10, 'cache_write_tokens': 20,
                                     'cached_creation_tokens': 20},
            'claude_cache_creation_5_m_tokens': 20, 'claude_cache_creation_1_h_tokens': 0}, 'chat_completions')
        self.assertEqual(usage['cache_write_tokens'], 20)
        self.assertEqual(usage['uncached_input_tokens'], 70)

    def test_creation_duration_sum_requires_both_reported_components(self):
        raw = {'input_tokens': 10, 'cache_read_input_tokens': 0,
               'cache_creation': {'ephemeral_5m_input_tokens': 20}}
        self.assertIsNone(normalize_usage(raw, 'anthropic')['cache_write_tokens'])
        raw['cache_creation']['ephemeral_1h_input_tokens'] = 5
        usage = normalize_usage(raw, 'anthropic')
        self.assertEqual(usage['cache_write_tokens'], 25)
        self.assertEqual(usage['input_tokens'], 35)

    def test_inconsistent_totals_never_produce_negative_counts(self):
        usage = normalize_usage({'prompt_tokens': 10,
            'prompt_tokens_details': {'cached_tokens': 20, 'cache_write_tokens': 0}}, 'chat_completions')
        self.assertEqual(usage['input_tokens'], 10)
        self.assertIsNone(usage['uncached_input_tokens'])

    def test_unknown_protocol_does_not_guess_input_semantics(self):
        usage = normalize_usage({'input_tokens': 10, 'output_tokens': 7}, 'SYNTHETIC-SECRET')
        self.assertEqual(usage['protocol'], 'unknown')
        self.assertEqual(usage['semantic'], 'unknown')
        self.assertTrue(all(usage[k] is None for k in FIELDS))
        explicit = normalize_usage({'input_tokens': 10, 'output_tokens': 7,
                                    'usage_semantic': 'openai'}, 'unrecognized')
        self.assertEqual(explicit['input_tokens'], 10)


class UsageSafetyAndSummaryTests(unittest.TestCase):
    def test_invalid_counts_are_not_reported_or_retained(self):
        for invalid in (-1, True, False, float('nan'), float('inf'), 0.5, '123',
                        'SYNTHETIC-SECRET', [], {}, MAX_SAFE_INTEGER + 1):
            with self.subTest(kind=type(invalid).__name__):
                raw = {'prompt_tokens': invalid, 'completion_tokens': invalid,
                       'prompt_tokens_details': {'cached_tokens': invalid}}
                usage = normalize_usage(raw, 'chat_completions')
                self.assertTrue(all(usage[k] is None for k in FIELDS))
                self.assertEqual(usage['raw'], {})
                summary = summarize_usages([usage])
                self.assertEqual(summary['usage_reported_requests'], 0)
                self.assertEqual(summary['cache_reported_requests'], 0)
        self.assertEqual(sanitize_usage({'input_tokens': 2.0}), {'input_tokens': 2})

    def test_audit_whitelist_drops_secrets_and_preserves_semantics(self):
        raw = {'prompt_tokens': 100, 'api_key': 'SYNTHETIC-SECRET',
            'source': 'SYNTHETIC-SECRET', 'usage_source': 'anthropic',
            'usage_semantic': 'openai', 'model': 'SYNTHETIC-SECRET',
            'billing_usage': {'semantic': 'anthropic', 'headers': {'Authorization': 'SYNTHETIC-SECRET'},
                             'claude_usage': {'input_tokens': 10}}}
        clean = sanitize_usage(raw)
        self.assertNotIn('SYNTHETIC-SECRET', json.dumps(clean))
        self.assertEqual(clean['usage_semantic'], 'openai')
        self.assertEqual(clean['billing_usage']['claude_usage']['input_tokens'], 10)

    def test_raw_depth_and_size_bounded_even_for_cycles(self):
        node = {'input_tokens': 1}
        node['billing_usage'] = node
        node['claude_usage'] = node
        node['prompt_tokens_details'] = node
        clean = sanitize_usage(node)
        def measure(value, depth=0):
            entries, deepest = 0, depth
            for child in value.values():
                entries += 1
                if isinstance(child, dict):
                    subentries, subdepth = measure(child, depth + 1)
                    entries += subentries
                    deepest = max(deepest, subdepth)
            return entries, deepest
        entries, depth = measure(clean)
        self.assertLessEqual(entries, MAX_RAW_ENTRIES)
        self.assertLessEqual(depth, MAX_RAW_DEPTH)
        json.dumps(clean, allow_nan=False)

    def test_mixed_missing_records_expose_coverage_not_fake_full_totals(self):
        one = normalize_usage({'prompt_tokens': 100, 'completion_tokens': 10,
            'prompt_tokens_details': {'cached_tokens': 60, 'cache_write_tokens': 0}}, 'chat_completions')
        two = normalize_usage({'input_tokens': 50, 'output_tokens': 20}, 'responses')
        result = summarize_usages([one, two, normalize_usage({}, 'anthropic')])
        self.assertEqual(result['requests'], 3)
        self.assertEqual(result['usage_reported_requests'], 2)
        self.assertEqual(result['cache_reported_requests'], 1)
        self.assertEqual(result['known_totals'], dict(zip(FIELDS, [150, 30, 60, 0, 40])))
        self.assertEqual(result['reported_requests'], dict(zip(FIELDS, [2, 2, 1, 1, 1])))
        self.assertTrue(all(result[k] is None for k in FIELDS))

    def test_multiple_requests_accumulate_each_field_once(self):
        first = normalize_usage({'input_tokens': 190, 'output_tokens': 56,
            'cache_creation_input_tokens': 820, 'cache_read_input_tokens': 0}, 'anthropic')
        second = normalize_usage({'input_tokens': 261, 'output_tokens': 22,
            'cache_creation_input_tokens': 820, 'cache_read_input_tokens': 0}, 'anthropic')
        result = summarize_usages([first, second])
        self.assertEqual([result[k] for k in FIELDS], [2091, 78, 0, 1640, 451])
        self.assertEqual(result['reported_requests'], dict.fromkeys(FIELDS, 2))

    def test_empty_and_invalid_records_remain_unknown(self):
        result = summarize_usages([])
        self.assertEqual(result['requests'], 0)
        self.assertTrue(all(result[k] is None for k in FIELDS))
        self.assertTrue(all(result['known_totals'][k] is None for k in FIELDS))
        result = summarize_usages([None, {}, {'input_tokens': True}])
        self.assertEqual(result['requests'], 3)
        self.assertEqual(result['usage_reported_requests'], 0)

    def test_aggregate_overflow_is_explicit_not_rounded(self):
        record = normalize_usage({'prompt_tokens': MAX_SAFE_INTEGER}, 'chat_completions')
        result = summarize_usages([record, record])
        self.assertEqual(result['reported_requests']['input_tokens'], 2)
        self.assertIsNone(result['input_tokens'])
        self.assertIsNone(result['known_totals']['input_tokens'])
        self.assertEqual(result['overflow_fields'], ['input_tokens'])


if __name__ == '__main__':
    unittest.main()
