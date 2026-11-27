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

    def test_unrelated_names_unchanged(self):
        self.assertEqual(self.meta('omni-moderation-latest')['family'], 'unknown')
        self.assertEqual(self.meta('claude-opus-5-5')['family'], 'claude')

    def test_verified_context_windows(self):
        for name in ('gpt-6.1-sol', 'gpt-6.1-terra', 'gpt-6-sol', 'gpt-6-luna', 'gpt-5.5', 'gpt-5.4'):
            self.assertEqual(providers.KNOWN_CONTEXT_WINDOWS[name], 1050000, name)
        self.assertEqual(providers.KNOWN_CONTEXT_WINDOWS['gpt-5.4-mini'], 400000)


if __name__ == '__main__':
    unittest.main()
