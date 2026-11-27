import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from auto_handoff import decide, get_settings, update_settings


class AutoHandoffPolicyTests(unittest.TestCase):
    def test_default_enabled_and_atomic_toggle(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(get_settings(directory), {'auto_enabled': True, 'threshold_ratio': .85})
            self.assertFalse(update_settings(directory, {'auto_enabled': False})['auto_enabled'])
            self.assertFalse(get_settings(directory)['auto_enabled'])
            self.assertTrue(update_settings(directory, {'auto_enabled': True})['auto_enabled'])
            self.assertEqual(list(Path(directory).glob('*.tmp')), [])

    def test_untrusted_settings_fields_and_values_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            for value in ({}, {'auto_enabled': 1}, {'auto_enabled': 'false'},
                          {'auto_enabled': True, 'threshold_ratio': 1}, None):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    update_settings(directory, value)

    def test_damaged_settings_fall_back_to_documented_default(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'auto_handoff_settings.json'
            for value in ('{', '[]', json.dumps({'auto_enabled': 'false'})):
                path.write_text(value, encoding='utf-8')
                self.assertTrue(get_settings(directory)['auto_enabled'])

    def test_failed_atomic_save_preserves_previous_choice(self):
        with tempfile.TemporaryDirectory() as directory:
            update_settings(directory, {'auto_enabled': False})
            with patch('auto_handoff.os.replace', side_effect=OSError('synthetic write failure')):
                with self.assertRaises(OSError):
                    update_settings(directory, {'auto_enabled': True})
            self.assertFalse(get_settings(directory)['auto_enabled'])
            self.assertEqual(list(Path(directory).glob('*.tmp')), [])

    def test_character_threshold_boundary(self):
        self.assertFalse(decide(input_chars=849, context_chars=1000)['needed'])
        self.assertTrue(decide(input_chars=850, context_chars=1000)['needed'])

    def test_output_budget_reserved_from_token_window(self):
        result = decide(input_chars=100, context_chars=10000, input_token_estimate=6800,
                        context_window_tokens=10000, output_tokens=2000)
        self.assertEqual(result['token_ratio'], .85)
        self.assertTrue(result['needed'])

    def test_known_window_ignores_character_pressure_even_above_old_hard_cap(self):
        result = decide(input_chars=2400000, context_chars=150000, input_token_estimate=700000,
                        context_window_tokens=1000000, output_tokens=32000)
        self.assertFalse(result['needed'])
        self.assertIsNone(result['char_ratio'])
        self.assertEqual(result['budget_mode'], 'tokens')

    def test_actual_token_boundary_and_input_only_limit(self):
        for tokens, expected in ((822799, False), (822800, True)):
            self.assertEqual(decide(input_chars=100, input_token_estimate=tokens,
                input_token_limit=968000)['needed'], expected)
        self.assertFalse(decide(input_chars=3000000, input_token_estimate=880000,
            context_window_tokens=1048576, output_tokens=32000, input_token_limit=1048576)['needed'])
        self.assertTrue(decide(input_chars=1, input_token_estimate=1, input_token_limit=0)['needed'])

    def test_missing_token_measurement_does_not_fall_back_to_character_window(self):
        result = decide(input_chars=2400000, context_chars=150000, context_window_tokens=1000000)
        self.assertFalse(result['needed'])
        self.assertEqual(result['reason'], 'estimate_unknown')

    def test_omitted_uncovered_history_triggers_even_when_selected_is_small(self):
        result = decide(input_chars=100, context_chars=10000, omitted_messages=8)
        self.assertTrue(result['needed'])
        self.assertEqual(result['reason'], 'history_omitted')

    def test_disabled_overrides_pressure_and_unknown_estimate_stays_unknown(self):
        result = decide(input_chars=10000, context_chars=1000, omitted_messages=8, enabled=False)
        self.assertFalse(result['needed'])
        self.assertEqual(result['reason'], 'disabled')
        self.assertIsNone(result['token_ratio'])

    def test_bad_pressure_rejected(self):
        for extra in ({'input_chars': True}, {'context_chars': 0}, {'input_token_estimate': -1},
                      {'threshold': True}, {'threshold': 1}, {'output_tokens': '100'}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                decide(**({'input_chars': 100, 'context_chars': 1000} | extra))


if __name__ == '__main__':
    unittest.main()
