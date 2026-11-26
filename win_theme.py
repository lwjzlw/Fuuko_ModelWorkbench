"""Read the current user's Windows personalization accent colour (read-only, HKCU).

Windows 11 apps in light mode use the "Dark 1" shade of the accent palette for
filled controls and the "Light 2" shade in dark mode, so the page follows the
same rule. Any failure falls back to the default Windows 11 blue.
"""
from __future__ import annotations

DEFAULT_ACCENT = '#005fb8'
_ACCENT_KEY = r'Software\Microsoft\Windows\CurrentVersion\Explorer\Accent'
_DWM_KEY = r'Software\Microsoft\Windows\DWM'
_PERSONALIZE_KEY = r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize'


def _hex(r: int, g: int, b: int) -> str:
    return '#%02x%02x%02x' % (r, g, b)


def _value(winreg, path: str, name: str):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return None


def current() -> dict:
    """Return {'accent', 'palette', 'light', 'source'}; never raises."""
    result = {'accent': DEFAULT_ACCENT, 'palette': [], 'light': True, 'source': 'default'}
    try:
        import winreg
    except ImportError:  # non-Windows
        return result
    light = _value(winreg, _PERSONALIZE_KEY, 'AppsUseLightTheme')
    result['light'] = light != 0
    palette = _value(winreg, _ACCENT_KEY, 'AccentPalette')
    if isinstance(palette, (bytes, bytearray)) and len(palette) >= 28:
        shades = [_hex(palette[i], palette[i + 1], palette[i + 2]) for i in range(0, 28, 4)]
        result['palette'] = shades  # Light3, Light2, Light1, Accent, Dark1, Dark2, Dark3
        result['accent'] = shades[4] if result['light'] else shades[1]
        result['source'] = 'AccentPalette'
        return result
    dwm = _value(winreg, _DWM_KEY, 'AccentColor')  # 0xAABBGGRR
    if isinstance(dwm, int):
        result['accent'] = _hex(dwm & 0xFF, (dwm >> 8) & 0xFF, (dwm >> 16) & 0xFF)
        result['source'] = 'DWM'
    return result


if __name__ == '__main__':
    import json
    print(json.dumps(current(), ensure_ascii=False))
