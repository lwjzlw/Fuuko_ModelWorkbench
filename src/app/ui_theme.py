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

import hashlib
import json
import os
import re
import tempfile
import threading
from pathlib import Path

import theme_import

FILE_NAME = 'ui_theme.json'
_LOCK = threading.RLock()
_BUILTINS = {
    'mist': ('雾青', '#f4f8f6', '#203833', '#17675b', '#e5efeb', '#ffffff', '#506c64', '#e0efe9'),
    'paper': ('暖纸', '#fcf6eb', '#3c3029', '#964021', '#f3e8d7', '#fffcf6', '#796151', '#f6e6cf'),
    'night': ('星夜', '#151b2b', '#e3eafa', '#a0bcff', '#101522', '#1e273b', '#acb9d2', '#273657'),
    'plum': ('暮紫', '#241d2b', '#f6e6ee', '#f7aaba', '#1d1824', '#332838', '#c8b2c4', '#443043'),
}
MODES = ('mono', 'system', 'custom')
MONO_ACCENT = '#1f1f1f'
DEFAULT_BACKGROUND = '#ffffff'
DEFAULT = {'mode': 'mono', 'accent': MONO_ACCENT, 'background': DEFAULT_BACKGROUND, 'invert': False, 'read_size': 'standard', 'read_font': 'system'}
_HEX = re.compile(r'^#[0-9a-f]{6}$')


def _colour(value, default: str) -> str:
    if value is None:
        return default
    if not isinstance(value, str) or not _HEX.fullmatch(value.lower()):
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


def _path(data_dir, key):
    if not isinstance(key, str) or not re.fullmatch('[0-9a-f]{32}', key):
        raise ValueError('主题编号无效。')
    return Path(data_dir) / 'ui_themes' / (key + '.json')


def profile(data_dir, key):
    if isinstance(key, str) and key in _BUILTINS:
        name, *colors = _BUILTINS[key]
        roles = ('background', 'foreground', 'accent', 'sidebar', 'surface', 'muted', 'userBackground')
        return {'id': key, 'name': name, 'source': 'MW', 'colors': dict(zip(roles, colors)), 'builtin': True}
    path = _path(data_dir, key)
    try:
        if path.is_symlink() or path.stat().st_size > theme_import.MAX_DOCUMENT:
            raise ValueError
        value = theme_import.normalise(json.loads(path.read_text(encoding='utf-8')))
    except (ValueError, OSError, RecursionError):
        raise ValueError('主题文件缺失或损坏，请重新导入。') from None
    return dict(value, id=key)


def _swatch(data_dir, key):
    """Read the small colour card without decoding a saved wallpaper."""
    path = _path(data_dir, key)
    card = path.with_suffix('.swatch')
    try:
        info = path.stat()
        if (info.st_size > 4096 and not path.is_symlink() and not card.is_symlink()
                and card.stat().st_size <= 4096):
            meta = json.loads(card.read_text(encoding='utf-8'))
            if (isinstance(meta, dict) and meta.get('length') == info.st_size
                    and meta.get('modified') == info.st_mtime_ns and 'wallpaper' not in meta):
                return dict(theme_import.normalise(meta), id=key)
    except (OSError, ValueError, RecursionError):
        pass  # Colour cards are optional. A missing/stale card never hides a valid theme.
    p = profile(data_dir, key)
    p.pop('wallpaper', None)
    return p


def catalog(data_dir):
    items = []
    for path in (Path(data_dir) / 'ui_themes').glob('*.json'):
        try:
            items.append(_swatch(data_dir, path.stem))
        except ValueError:
            continue
    items.sort(key=lambda p: (p['source'].casefold(), p['name'].casefold(), p['id']))
    return [profile(data_dir, key) for key in _BUILTINS] + items


def _write(path, content):
    path.parent.mkdir(exist_ok=True, parents=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            temporary = Path(f.name)
            f.write(content)
        os.replace(temporary, path)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


def remember(data_dir, value):
    p = theme_import.normalise(value)
    content = json.dumps(p, sort_keys=True, ensure_ascii=False).encode('utf-8')
    key = hashlib.sha256(content).hexdigest()[:32]
    path = _path(data_dir, key)
    with _LOCK:
        if path.exists():
            if p != theme_import.normalise(profile(data_dir, key)):
                raise ValueError('已有同编号的不同主题，请换一个名称。')
        else:
            _write(path, content)
        if 'wallpaper' in p and len(content) > 4096:
            try:
                info = path.stat()
                meta = {k: p[k] for k in ('name', 'source', 'colors')}
                meta.update(length=info.st_size, modified=info.st_mtime_ns)
                _write(path.with_suffix('.swatch'), json.dumps(meta, ensure_ascii=False).encode('utf-8'))
            except OSError:
                pass  # The full profile was saved successfully.
    return dict(p, id=key)


def forget(data_dir, key):
    path = _path(data_dir, key)
    with _LOCK:
        if load(data_dir).get('profile', {}).get('id') == key:
            raise ValueError('请先切换到其他主题，再移除这套配色。')
        profile(data_dir, key)
        path.unlink()
        path.with_suffix('.swatch').unlink(missing_ok=True)


def terminal(data_dir, key=None):
    """Interactive mw has its own choice. A removed theme falls back to terminal defaults."""
    path = Path(data_dir) / 'terminal_theme.json'
    if key is not None:
        selected = profile(data_dir, key) if key else {}
        _write(path, json.dumps({'id': key}).encode('utf-8'))
        return selected
    try:
        saved = json.loads(path.read_text(encoding='utf-8'))
        if isinstance(saved, dict) and saved.get('id'):
            return profile(data_dir, saved['id'])
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def _attach(pref, p):
    pref.update(profile=p, mode='custom', background=p['colors']['background'], accent=p['colors']['accent'])
    return pref


def load(data_dir: Path) -> dict:
    """Saved preference; missing or damaged file falls back to the black/white default."""
    try:
        raw = json.loads((Path(data_dir) / FILE_NAME).read_text(encoding='utf-8'))
        pref = _normalise(raw)
    except (OSError, ValueError, RecursionError):
        return dict(DEFAULT)
    if raw.get('profile_id') and pref['mode'] == 'custom':
        try:
            _attach(pref, profile(data_dir, raw['profile_id']))
        except ValueError:
            pass  # retain the last base colours and reading settings
    return pref


def save(data_dir: Path, value) -> dict:
    preference = _normalise(value)
    with _LOCK:
        if preference['mode'] == 'custom':
            if 'new_profile' in value:
                _attach(preference, remember(data_dir, value['new_profile']))
            elif value.get('profile_id'):
                _attach(preference, profile(data_dir, value['profile_id']))
        raw = dict(preference)
        if 'profile' in raw:
            raw['profile_id'] = raw.pop('profile')['id']
        _write(Path(data_dir) / FILE_NAME, json.dumps(raw, ensure_ascii=False).encode('utf-8'))
    return preference
