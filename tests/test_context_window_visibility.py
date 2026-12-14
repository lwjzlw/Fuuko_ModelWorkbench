"""Unregistered context windows are visible, never silent (2026-12-06).

The GPT-6.2 loop started from a window nobody knew was missing. The per-source
summary feeds the model picker and `mw models`; a native run states once that
it uses the long-context assumption.
"""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers  # noqa: E402
import worker  # noqa: E402


UNREGISTERED = 'step-5'


class ContextWindowSummaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mw-context-windows-')
        self.addCleanup(self.tmp.cleanup)
        old = providers._DATA
        self.addCleanup(providers.configure, old)
        providers.configure(Path(self.tmp.name) / 'data')
        self.addCleanup(patch.stopall)
        patch.object(providers, '_dpapi', side_effect=lambda value, encrypt=False: value).start()
        patch.object(providers, '_builtin_cli', return_value=None).start()
        # A reviewed picker model without a documented window: since 2026-12-07 the
        # catalog drops unknown ids, so a made-up name would never reach the summary.
        patch.dict(providers.KNOWN_CONTEXT_CAPABILITIES).start()
        providers.KNOWN_CONTEXT_CAPABILITIES.pop(UNREGISTERED, None)
        providers.save_provider({'id': 'api', 'label': 'Synthetic API', 'protocol': 'anthropic',
            'base_url': 'https://synthetic.invalid/v1', 'auth': {'mode': 'anthropic'}, 'model': 'claude-opus-5-5',
            'models': ['claude-opus-5-5', UNREGISTERED],
            'model_overrides': {'declared-model': {'context_window_tokens': 65536}}}, key='synthetic-secret')
        for identity, protocol in (('dsh', 'cli_dsh'), ('kimi', 'cli_kimi'), ('claude_code', 'cli_claude')):
            providers.save_provider({'id': identity, 'label': identity, 'protocol': protocol,
                                     'api_source_id': 'api', 'model': 'claude-opus-5-5'})

    def test_sources_that_use_mw_windows_are_listed(self):
        windows = providers.context_windows()
        self.assertIn('api', windows)
        self.assertIn('dsh', windows)
        self.assertIn('kimi', windows)
        # Claude Code sizes its own context; MW's numbers would only mislead there.
        self.assertNotIn('claude_code', windows)
        known, unknown = windows['api']['claude-opus-5-5'], windows['api'][UNREGISTERED]
        self.assertEqual((known['tokens'], known['source']), (1000000, 'official_model_docs'))
        self.assertEqual((unknown['tokens'], unknown['source']), (providers.ASSUMED_CONTEXT_WINDOW_TOKENS, 'assumed'))
        self.assertEqual(unknown['budget_mode'], 'tokens')
        # Numbers and enums only: nothing that could carry a key, URL or header.
        self.assertNotIn('synthetic', json.dumps(windows))
        self.assertEqual(set(unknown), {'tokens', 'kind', 'source', 'budget_mode', 'available_input_tokens'})


class AssumedWindowNoticeTests(unittest.TestCase):
    def notice(self, item, model):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            worker.assumed_window_notice({'model': model}, SimpleNamespace(item=item))
        return [json.loads(line) for line in output.getvalue().splitlines() if line.strip()]

    def test_states_the_assumption_once_for_api_runs_only(self):
        api = {'id': 'api', 'protocol': 'responses'}
        events = self.notice(api, 'mystery-model')
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['phase'], 'context_window_assumed')
        self.assertEqual(events[0]['window_tokens'], providers.ASSUMED_CONTEXT_WINDOW_TOKENS)
        self.assertIn('mystery-model', events[0]['text'])
        self.assertIn('128K', events[0]['text'])
        self.assertEqual(self.notice(api, 'gpt-6.2-sol'), [])          # documented window
        self.assertEqual(self.notice({**api, 'context_window_tokens': 65536}, 'mystery-model'), [])  # declared
        self.assertEqual(self.notice({**api, 'context_chars': 80000}, 'mystery-model'), [])  # legacy characters
        self.assertEqual(self.notice({'id': 'cli', 'protocol': 'cli_codex'}, 'mystery-model'), [])  # CLI sizes itself
        self.assertEqual(self.notice(None, 'mystery-model'), [])            # never raises


if __name__ == '__main__':
    unittest.main()
