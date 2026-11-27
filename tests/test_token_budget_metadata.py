"""Token decisions remain visible after the performance/storage sanitizers."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from request_performance import clean_checkpoint_details
from store import Store


class TokenBudgetMetadataTests(unittest.TestCase):
    def test_checkpoint_token_gain_survives_with_no_private_content(self):
        value = {'input_tokens_before': 830000, 'input_tokens_after': 200000, 'gain_tokens': 630000,
                 'request_chars_before': 2300000, 'request_chars_after': 700000, 'gain_chars': 1600000,
                 'gain_percent': 75, 'reason': 'soft_budget', 'prompt': 'private text'}
        clean = clean_checkpoint_details(value)
        self.assertEqual(clean['gain_tokens'], 630000)
        self.assertNotIn('prompt', clean)
        metrics = Store._context_metrics({'request_chars': 700000, 'input_token_estimate': 200000,
            'input_token_limit': 968000, 'soft_input_token_limit': 822800, 'budget_mode': 'tokens',
            'window_kind': 'total', 'request_char_limit': None, 'categories': {}, 'checkpoint_details': clean})
        self.assertIsNone(metrics['request_char_limit'])
        self.assertEqual(metrics['input_token_limit'], 968000)
        self.assertEqual(metrics['checkpoint_details']['input_tokens_before'], 830000)


if __name__ == '__main__':
    unittest.main()
