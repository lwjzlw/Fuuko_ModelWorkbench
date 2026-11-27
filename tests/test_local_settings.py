"""Portable native CLI defaults; never reads machine-private settings."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import local_settings


class KimiSettingsTests(unittest.TestCase):
    def test_default_and_legacy_settings_are_native(self):
        self.assertEqual(local_settings.kimi_backend({}), 'native')
        self.assertEqual(local_settings.kimi_backend({'kimi_wsl_distro':'Synthetic'}), 'native')

    def test_wsl_requires_explicit_selection_and_unknown_is_rejected(self):
        self.assertEqual(local_settings.kimi_backend({'kimi_cli_backend':'wsl'}), 'wsl')
        with self.assertRaises(ValueError):
            local_settings.kimi_backend({'kimi_cli_backend':'auto'})

    def test_native_settings_use_configured_paths(self):
        self.assertEqual(local_settings.kimi_cli({'kimi_cli_path':'C:/Synthetic/kimi.exe',
            'kimi_cli_home':'C:/Synthetic/private'}), (Path('C:/Synthetic/kimi.exe'), Path('C:/Synthetic/private')))

    def test_portable_default_uses_path_and_standard_home(self):
        with patch.object(local_settings.shutil,'which',return_value='C:/Synthetic/bin/kimi.exe'):
            self.assertEqual(local_settings.kimi_cli({}), (Path('C:/Synthetic/bin/kimi.exe'), Path.home()/'.kimi-code'))
        with patch.object(local_settings.shutil,'which',return_value=None):
            self.assertEqual(local_settings.kimi_cli({})[0], Path('kimi.exe'))


if __name__ == '__main__':
    unittest.main()
