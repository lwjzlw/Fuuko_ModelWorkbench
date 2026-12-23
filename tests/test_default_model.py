"""Default model for new chats (default_model.py)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import default_model  # noqa: E402

SOURCES = [
    {'id': 'alpha', 'model': 'alpha-1', 'configured': True},
    {'id': 'beta', 'model': 'beta-1', 'configured': True, 'default': True},
    {'id': 'gamma', 'model': 'gamma-1', 'configured': False},
]


class DefaultModelTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='default-model-synthetic-')
        self.addCleanup(self.temporary.cleanup)
        self.data = Path(self.temporary.name)

    def test_auto_uses_marked_default_source(self):
        self.assertEqual(default_model.effective(self.data, SOURCES),
                         {'provider': 'beta', 'model': 'beta-1', 'source': 'auto'})

    def test_auto_with_no_configured_source(self):
        self.assertEqual(default_model.effective(self.data, [SOURCES[2]])['provider'], '')

    def test_save_and_clear_preserve_other_settings(self):
        (self.data / 'settings.json').write_text(json.dumps({'other': 1}), encoding='utf-8')
        saved = default_model.save(self.data, {'provider': 'alpha', 'model': ' custom-x '}, SOURCES)
        self.assertEqual(saved, {'provider': 'alpha', 'model': 'custom-x', 'source': 'user'})
        stored = json.loads((self.data / 'settings.json').read_text(encoding='utf-8'))
        self.assertEqual(stored, {'other': 1, 'default_provider': 'alpha', 'default_model': 'custom-x', 'default_model_chosen': True})
        cleared = default_model.save(self.data, {'provider': '', 'model': ''}, SOURCES)
        self.assertEqual(cleared['source'], 'auto')
        self.assertEqual(json.loads((self.data / 'settings.json').read_text(encoding='utf-8')), {'other': 1})
        self.assertEqual(list(self.data.glob('*.tmp')), [])

    def test_rejects_bad_choices(self):
        for value in ({'provider': 'missing', 'model': 'x'}, {'provider': 'gamma', 'model': 'x'},
                      {'provider': 'alpha', 'model': ''}, {'provider': 'alpha', 'model': 'a*'},
                      {'provider': 'alpha', 'model': 'a\nb'}, {'provider': 'alpha', 'model': 'x' * 201},
                      {'provider': 1, 'model': 'x'}, 'alpha'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                default_model.save(self.data, value, SOURCES)
        self.assertFalse((self.data / 'settings.json').exists())

    def test_saved_choice_falls_back_when_source_unusable(self):
        (self.data / 'settings.json').write_text(
            json.dumps({'default_provider': 'gamma', 'default_model': 'gamma-2'}), encoding='utf-8')
        self.assertEqual(default_model.effective(self.data, SOURCES)['source'], 'auto')
        removed = [s for s in SOURCES if s['id'] != 'gamma']
        self.assertEqual(default_model.effective(self.data, removed)['provider'], 'beta')

    def test_unmarked_old_values_are_legacy(self):
        (self.data / 'settings.json').write_text(
            json.dumps({'default_provider': 'alpha', 'default_model': 'alpha-old', 'default_mode': 'full'}), encoding='utf-8')
        self.assertEqual(default_model.effective(self.data, SOURCES),
                         {'provider': 'alpha', 'model': 'alpha-old', 'source': 'legacy'})
        default_model.save(self.data, {'provider': '', 'model': ''}, SOURCES)
        self.assertEqual(json.loads((self.data / 'settings.json').read_text(encoding='utf-8')), {'default_mode': 'full'})

    def test_projected_picker_preserves_saved_preferences_and_resolves_variants(self):
        before = {'default_provider': 'old', 'default_model': 'gpt-4o-mini', 'default_model_chosen': True}
        path = self.data / 'settings.json'
        path.write_text(json.dumps(before), encoding='utf-8')
        sources = [
            {'id': 'old', 'configured': True, 'picker_filtered': True, 'picker_unavailable': True,
             'model':'gpt-4o-mini', 'models':[]},
            {'id': 'new', 'configured': True, 'picker_filtered': True, 'model': 'gemini-4-carbon-high',
             'models':[{'id':'gemini-4-carbon', 'effort_variants':{'high':'gemini-4-carbon-high'}}]}]
        self.assertEqual(default_model.effective(self.data, sources),
                         {'provider':'new', 'model':'gemini-4-carbon', 'source':'auto'})
        with self.assertRaisesRegex(ValueError, 'Agent'):
            default_model.save(self.data, {'provider':'old', 'model':'gpt-4o-mini'}, sources)
        self.assertEqual(json.loads(path.read_text()), before)
        saved = {**before, 'default_provider':'new', 'default_model':'gemini-4-carbon-high'}
        path.write_text(json.dumps(saved), encoding='utf-8')
        self.assertEqual(default_model.effective(self.data, sources),
                         {'provider':'new', 'model':'gemini-4-carbon-high', 'source':'user'})

    def test_cold_builtin_default_needs_a_declared_eligible_id(self):
        source = {'id':'built', 'protocol':'cli_codex', 'builtin':True, 'models_loaded':False,
                  'picker_filtered':True, 'configured':True, 'model':'gpt-6.2-sol', 'models':[]}
        self.assertEqual(default_model.effective(self.data, [source])['model'], 'gpt-6.2-sol')
        self.assertEqual(default_model.effective(self.data, [{**source, 'model':'gpt-4o-mini'}])['provider'], '')

    def test_run_preferences_protect_default_and_reject_stale_windows(self):
        old = default_model.preferences(self.data)
        self.assertEqual(old, {'parallel_limit': None, 'exclude_auto_sources': []})
        choice = default_model.save(self.data, {'provider':'beta', 'model':'beta-1'}, SOURCES)
        patch = {'previous':old, 'parallel_limit':8, 'exclude_auto_sources':['beta']}
        current = default_model.save_preferences(self.data, patch, SOURCES)
        self.assertEqual(default_model.effective(self.data, SOURCES)['provider'], 'alpha')
        self.assertEqual(default_model.effective(self.data, [dict(s, picker_filtered=True,
            models=[{'id':s['model']}]) for s in SOURCES])['provider'], 'alpha')
        with self.assertRaisesRegex(ValueError, '另一窗口'):
            default_model.save_preferences(self.data, patch, SOURCES)
        with self.assertRaisesRegex(ValueError, '排除'):
            default_model.save(self.data, {'provider':'beta', 'model':'beta-1'}, SOURCES)
        for limit in (0, False, -1, 1.5, '3'):
            with self.assertRaises(ValueError):
                default_model.save_preferences(self.data, {**patch,'previous':current,'parallel_limit':limit}, SOURCES)
        all_off = default_model.save_preferences(self.data, {**patch, 'previous':current,
            'exclude_auto_sources':['alpha','beta']}, SOURCES)
        self.assertFalse(default_model.effective(self.data, SOURCES)['provider'])
        self.assertEqual(default_model.save_preferences(self.data, {**old,'previous':all_off}, SOURCES), old)
        self.assertEqual(default_model.effective(self.data, SOURCES), choice)

    def test_damaged_settings_file(self):
        (self.data / 'settings.json').write_text('{broken', encoding='utf-8')
        self.assertEqual(default_model.effective(self.data, SOURCES)['source'], 'auto')
        saved = default_model.save(self.data, {'provider': 'alpha', 'model': 'alpha-1'}, SOURCES)
        self.assertEqual(saved['source'], 'user')


if __name__ == '__main__':
    unittest.main()
