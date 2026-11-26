import sys
from pathlib import Path
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from cache_report import summarize


class CacheReportTests(unittest.TestCase):
    def test_unknown_is_not_zero(self):
        result = summarize([(None, 100, None, None), (50, 100, 50, 1000)])
        self.assertEqual(result['hit_median'], .5)
        self.assertEqual(result['coverage'], .5)
        self.assertEqual(result['zero_hit'], 0)

    def test_zero_and_invalid_are_distinct(self):
        result = summarize([(0, 100, 100, None), (False, 100, None, None), (101, 100, None, None)])
        self.assertEqual(result['zero_hit'], 1)
        self.assertEqual(result['cache_unknown'], 2)
        self.assertEqual(result['hit_total'], 0)

    def test_all_unknown_stays_unknown(self):
        self.assertIsNone(summarize([(None, 100, None, None)])['hit_median'])
        self.assertIsNone(summarize([])['coverage'])
