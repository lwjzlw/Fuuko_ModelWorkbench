"""User-chosen UI palette, kept in the data directory.

The page origin includes the backend's random port, so browser localStorage
would be lost on every restart; the choice is stored server-side instead.

mode (accent colour):
  mono    black/white (default)
  system  follow the Windows accent colour (see win_theme.py)
  custom  a fixed #rrggbb accent picked in the palette dialog
background: page base colour #rrggbb (default white); greys are mixed from it.
invert:     show the negative of both background and accent (true/false).
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

FILE_NAME = 'ui_theme.json'
MODES = ('mono', 'system', 'custom')
MONO_ACCENT = '#1f1f1f'
DEFAULT_BACKGROUND = '#ffffff'
DEFAULT = {'mode': 'mono', 'accent': MONO_ACCENT, 'background': DEFAULT_BACKGROUND, 'invert': False, 'read_size': 'standard', 'read_font': 'system'}
_HEX = re.compile(r'^#[0-9a-f]{6}$')


def _colour(value, default: str) -> str:
    if value is None:
        return default
    if not isinstance(value, str) or not _HEX.match(value.lower()):
        raise ValueError('颜色须为 #rrggbb 格式。')
    return value.lower()


def _normalise(value) -> dict:
    """Return a valid preference, or raise ValueError with a user-facing message.

    Files written before background/invert existed still load: missing keys take defaults.
    """
    if not isinstance(value, dict):
        raise ValueError('配色设置格式无效。')
    mode = value.get('mode')
    if mode not in MODES:
        raise ValueError('未知的配色方案。')
    invert = value.get('invert', False)
    if not isinstance(invert, bool):
        raise ValueError('反色设置须为 true 或 false。')
    read_size = value.get('read_size', 'standard')
    read_font = value.get('read_font', 'system')
    if read_size not in ('compact', 'standard', 'large'):
        raise ValueError('阅读字号须为 compact、standard 或 large。')
    if read_font not in ('system', 'noto', 'serif'):
        raise ValueError('阅读字体须为 system、noto 或 serif。')
    return {
        'read_size': read_size,
        'read_font': read_font,
        'mode': mode,
        'accent': _colour(value.get('accent'), MONO_ACCENT),
        'background': _colour(value.get('background'), DEFAULT_BACKGROUND),
        'invert': invert,
    }


def load(data_dir: Path) -> dict:
    """Saved preference; missing or damaged file falls back to the black/white default."""
    try:
        raw = json.loads((Path(data_dir) / FILE_NAME).read_text(encoding='utf-8'))
        return _normalise(raw)
    except (OSError, ValueError):
        return dict(DEFAULT)


def save(data_dir: Path, value) -> dict:
    preference = _normalise(value)
    target = Path(data_dir) / FILE_NAME
    temporary = target.with_suffix('.tmp')
    temporary.write_text(json.dumps(preference, ensure_ascii=False), encoding='utf-8')
    os.replace(temporary, target)
    return preference
