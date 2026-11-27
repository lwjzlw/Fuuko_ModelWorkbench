"""Offline estimator invariants; these are not provider-token accuracy tests."""
import base64
import json
from pathlib import Path
import random
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from token_estimation import ESTIMATOR_NAME, estimate_text


class TokenEstimationTests(unittest.TestCase):
    def test_explicit_estimate_and_model_independence(self):
        self.assertEqual(ESTIMATOR_NAME, 'unicode_weighted_estimate')
        text = '模型 context 中文 JSON: {"ok":true} 😀'
        for model in ('', 'claude-opus-5-5', 'gpt-6-astra', 'grok-4.7', 'unknown'):
            self.assertEqual(estimate_text(text, model), estimate_text(text))
        self.assertEqual(estimate_text(''), 0)
        with self.assertRaises(TypeError):
            estimate_text(None)

    def test_chinese_is_not_utf8_bytes(self):
        text = '这是用于检查上下文接续的中文材料。' * 100
        self.assertGreaterEqual(estimate_text(text), len(text))
        self.assertLessEqual(estimate_text(text), (len(text) * 3 + 1) // 2)
        self.assertLess(estimate_text(text), len(text.encode('utf-8')))
        # Supplementary Han is still CJK, rather than a four-byte emoji.
        self.assertEqual(estimate_text('\U00020000' * 4), 5)

    def test_english_code_and_json_remain_material(self):
        samples = (
            'The next checkpoint preserves tool receipts and the current plan. ' * 100,
            'def next_step(data):\n    return {"ok": True, "size": len(data)}\n' * 100,
            json.dumps({'result': ['中文', True, 123, {'path': r'D:\\work\\run.json'}] * 100}, ensure_ascii=False),
        )
        for text in samples:
            with self.subTest(sample=text[:30]):
                self.assertGreater(estimate_text(text), len(text) // 4)
                self.assertLess(estimate_text(text), len(text.encode('utf-8')))

    def test_random_ascii_base64_and_whitespace_are_not_free(self):
        generator = random.Random(20261102)
        text = base64.b64encode(generator.randbytes(4096)).decode('ascii')
        self.assertGreaterEqual(estimate_text(text), len(text) // 3)
        self.assertLessEqual(estimate_text(text), len(text))
        self.assertEqual(estimate_text(' \t\r\n' * 100), 100)
        self.assertEqual(estimate_text('!{}[]:,' * 100), 350)
        self.assertGreaterEqual(estimate_text('\x00\x01\x02'), 3)

    def test_emoji_combining_and_unpaired_unicode(self):
        for text in ('😀', '👨‍👩‍👧‍👦', '🇨🇳', '👍🏽', 'e\u0301', '\ud800', '\ufffd'):
            with self.subTest(text=repr(text)):
                self.assertGreaterEqual(estimate_text(text), len(text))
                self.assertLessEqual(estimate_text(text), 3 * len(text))
        self.assertEqual(estimate_text('😀' * 4), 12)

    def test_append_is_monotone_and_split_rounding_is_bounded(self):
        generator = random.Random(11)
        alphabet = 'aZ9 {}[]:\n\t中文かな한글é😀\u200d\ufe0f\ud800'
        text = ''.join(generator.choice(alphabet) for _ in range(300))
        previous = 0
        for boundary in range(len(text) + 1):
            prefix = estimate_text(text[:boundary])
            self.assertGreaterEqual(prefix, previous)
            previous = prefix
            split = prefix + estimate_text(text[boundary:])
            self.assertIn(split - estimate_text(text), (0, 1))
        # Even the smallest character weight grows by one token in four chars.
        for char in alphabet:
            self.assertGreaterEqual(estimate_text(text + char * 4) - estimate_text(text), 1)

    def test_large_text_is_not_subject_to_character_caps(self):
        text = 'context continuation ' * 40000
        self.assertGreater(len(text), 600000)
        self.assertGreater(estimate_text(text), 0)
        self.assertLess(estimate_text(text), 500000)


if __name__ == '__main__':
    unittest.main()
