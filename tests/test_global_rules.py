"""Tests for the user-maintained global rules injected into the system prompt."""
import sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import worker


class GlobalRulesTests(unittest.TestCase):
    def test_files_joined_in_name_order(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, '20-b.md').write_text('第二条', encoding='utf-8')
            Path(folder, '00-a.md').write_text('\ufeff第一条\n', encoding='utf-8')
            Path(folder, 'notes.txt').write_text('不注入', encoding='utf-8')
            Path(folder, '30-empty.md').write_text('  \n', encoding='utf-8')
            text = worker.global_rules(folder)
        self.assertEqual(text, '【00-a.md】\n第一条\n\n【20-b.md】\n第二条')

    def test_oversized_file_skipped_and_total_capped(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, 'big.md').write_text('x' * (worker.RULES_FILE_LIMIT + 1), encoding='utf-8')
            for index in range(3):
                Path(folder, f'{index}.md').write_text('y' * 30000, encoding='utf-8')
            text = worker.global_rules(folder)
        self.assertNotIn('x' * 100, text)
        self.assertEqual(len(text), worker.RULES_TOTAL_LIMIT)

    def test_missing_folder_is_empty(self):
        self.assertEqual(worker.global_rules(Path(tempfile.gettempdir()) / 'no-such-rules-dir-mw'), '')

    def test_rules_reach_system_prompt(self):
        class Tools:
            workspace = Path(tempfile.gettempdir())
            def project_instructions(self):
                return ''
        request = {'mode': 'read', 'system': '', 'provider': 'p', 'model': 'm'}
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, '00-global.md').write_text('总则', encoding='utf-8')
            Path(folder, '40-workbench.md').write_text('工作台', encoding='utf-8')
            with patch.object(worker, 'RULES_DIR', Path(folder)):
                text = worker.system_prompt(request, Tools())
                chat = worker.system_prompt(dict(request, mode='chat'), Tools())
        self.assertIn('用户维护的全局规则', text)
        self.assertIn('【00-global.md】', text)
        self.assertIn('【40-workbench.md】', text)
        self.assertNotIn('elevated=true', text)
        self.assertNotIn('用户维护的全局规则', chat)

    def test_installed_rules_never_grant_elevation_in_read_mode(self):
        class Tools:
            workspace = Path(tempfile.gettempdir())
            def project_instructions(self):
                return ''
        text = worker.system_prompt({'mode': 'read', 'system': '', 'provider': 'p', 'model': 'm'}, Tools())
        self.assertNotIn('elevated=true', text)


if __name__ == '__main__':
    unittest.main()
