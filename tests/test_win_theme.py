"""win_theme reads the HKCU accent palette; use a fake winreg so the test is machine-independent."""
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import win_theme  # noqa: E402


def fake_winreg(values):
    """values: {(key_path, name): value}; missing entries raise OSError like the real API."""
    module = types.SimpleNamespace(HKEY_CURRENT_USER=object())

    class Key:
        def __init__(self, path):
            self.path = path

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def open_key(root, path):
        if not any(key == path for key, _ in values):
            raise OSError("missing key")
        return Key(path)

    def query(key, name):
        if (key.path, name) not in values:
            raise OSError("missing value")
        return values[(key.path, name)], 0

    module.OpenKey = open_key
    module.QueryValueEx = query
    return module


# 7 shades x 4 bytes: Light3, Light2, Light1, Accent, Dark1, Dark2, Dark3, plus padding.
PALETTE = bytes([
    0xA0, 0xB0, 0xC0, 0, 0x90, 0xA0, 0xB0, 0, 0x80, 0x90, 0xA0, 0, 0x70, 0x80, 0x90, 0,
    0x4E, 0x5D, 0x82, 0, 0x30, 0x40, 0x50, 0, 0x20, 0x30, 0x40, 0, 0x10, 0x20, 0x30, 0,
])


class WinThemeTests(unittest.TestCase):
    def current_with(self, values):
        with mock.patch.dict(sys.modules, {"winreg": fake_winreg(values)}):
            return win_theme.current()

    def test_light_mode_uses_dark1_shade(self):
        data = self.current_with({
            (win_theme._PERSONALIZE_KEY, "AppsUseLightTheme"): 1,
            (win_theme._ACCENT_KEY, "AccentPalette"): PALETTE,
        })
        self.assertEqual(data["accent"], "#4e5d82")
        self.assertTrue(data["light"])
        self.assertEqual(data["source"], "AccentPalette")
        self.assertEqual(len(data["palette"]), 7)

    def test_dark_mode_uses_light2_shade(self):
        data = self.current_with({
            (win_theme._PERSONALIZE_KEY, "AppsUseLightTheme"): 0,
            (win_theme._ACCENT_KEY, "AccentPalette"): PALETTE,
        })
        self.assertEqual(data["accent"], "#90a0b0")
        self.assertFalse(data["light"])

    def test_dwm_fallback_is_abgr(self):
        data = self.current_with({(win_theme._DWM_KEY, "AccentColor"): 0xFF825D4E})
        self.assertEqual(data["accent"], "#4e5d82")
        self.assertEqual(data["source"], "DWM")

    def test_missing_registry_falls_back_to_default_blue(self):
        data = self.current_with({})
        self.assertEqual(data["accent"], win_theme.DEFAULT_ACCENT)
        self.assertEqual(data["source"], "default")


if __name__ == "__main__":
    unittest.main()
