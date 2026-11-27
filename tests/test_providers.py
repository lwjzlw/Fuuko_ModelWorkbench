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

    def test_no_window_extrapolation(self):
        # Pages show both a total window and an input ceiling. Keep fallback
        # until both limits can be represented, rather than guessing a policy.
        for name in IDS:
            self.assertEqual(providers.context_window_for({}, name), 0)
        self.assertEqual(providers.context_window_for({}, 'gpt-6.1-sol'), 1050000)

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
            self.assertEqual([r['id'] for r in rows], [old, *IDS])
            self.assertTrue(rows[0]['verified'])
            self.assertTrue(rows[0]['default'])
            for row in rows[1:]:
                self.assertTrue(row['selectable'])
                self.assertIn('image_input', row['capabilities'])
                self.assertFalse(row['verified'])
                self.assertFalse(row['default'])
            after = providers.get_provider('synthetic')
            for field in before.keys() - {'models'}:
                self.assertEqual(after[field], before[field], field)
            with patch.object(providers, '_api_model_ids', side_effect=AssertionError('no network')):
                self.assertEqual(providers.models('synthetic'), rows)

if __name__ == '__main__':
    unittest.main()