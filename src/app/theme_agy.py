"""Read Antigravity palettes and common standalone terminal themes.

See https://antigravity.google/docs/themes/ for the two native formats.
Only read supplied values. Do not run a plugin or open paths referenced by it.
MW's shared colour parser validates and converts the returned colour strings.
"""
from __future__ import annotations

import math
import plistlib
import re
from pathlib import PurePath
from xml.parsers.expat import ExpatError


def _theme(name, source, colors, light=None):
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f'{source} 主题名称无效。')
    if not colors:
        raise ValueError(f'{source} 主题没有可用的界面颜色。')
    result = {'name': name.strip(), 'source': source, 'colors': colors}
    if light is not None:
        if not isinstance(light, bool):
            raise ValueError('主题的 light 须为布尔值。')
        result['light'] = light
    return result


def _map(values, roles, defaults=None):
    """For each MW role prefer the first matching entry from the source."""
    colors = dict(defaults or {})
    for role, keys in roles.items():
        for key in keys.split():
            if key not in values:
                continue
            value = values[key]
            if not isinstance(value, str):
                raise ValueError(f'主题颜色 {key} 须为字符串。')
            if value.strip().lower() in ('', 'none'):
                colors.pop(role, None)
            else:
                colors[role] = value.strip()
            break
    return colors


_SEEDS = {
    'background': 'background', 'foreground': 'foreground', 'accent': 'primary',
    'accentText': 'primaryForeground', 'codeForeground': 'codeForeground',
    'sidebar': 'sidebar sidebarStrong', 'surface': 'card cardStrong',
    'border': 'border cardBorder borderStrong cardBorderStrong', 'link': 'link',
    'success': 'success', 'warning': 'warning', 'error': 'error',
}


def _app(data, stem):
    seeds = data['seeds']
    if not isinstance(seeds, dict):
        raise ValueError('Antigravity App 的 seeds 须为颜色对象。')
    name = data.get('label') or data.get('id') or stem
    light = str(data.get('mode', '')).lower() == 'light'
    colors = _map(seeds, _SEEDS)
    if 'codeForeground' not in colors and isinstance(data.get('syntax'), dict):
        colors.update(_map(data['syntax'], {'codeForeground': 'variable'}))
    theme = _theme(name, 'Antigravity App', colors, light)
    # MW has one wallpaper slot. Prefer the full conversation surface and
    # only suggest a basename so the user can choose that file independently.
    wallpapers = data.get('wallpapers')
    if isinstance(wallpapers, dict):
        for key in ('chat', 'chatColumn', 'home'):
            item = wallpapers.get(key)
            src = item.get('src') if isinstance(item, dict) else None
            if not isinstance(src, str):
                continue
            src = src.replace('\\', '/')
            if (src.startswith('/') or '..' in src.split('/') or re.search(r'[:?*<>|"\x00-\x1f]', src)
                    or not src.lower().endswith(('.png', '.jpg', '.jpeg', '.webp', '.svg'))):
                continue
            theme['wallpaperHint'] = src.rsplit('/', 1)[-1]
            opacity = item.get('opacity')
            if type(opacity) in (float, int) and 0 < opacity <= 1:
                theme['opacity'] = opacity
            break
    return theme


# Approximate the named CLI bases for sparse override files. A palette
# expanded by /theme import carries its own colours and takes precedence.
_BASES = {
    'dark': ('#1e1e1e', '#e0e0e0', '#8ab4f8'),
    'light': ('#ffffff', '#202124', '#1967d2'),
    'solarized dark': ('#002b36', '#839496', '#268bd2'),
    'solarized light': ('#fdf6e3', '#657b83', '#268bd2'),
    'tokyo night': ('#1a1b26', '#c0caf5', '#7aa2f7'),
    'colorblind-friendly dark': ('#161b22', '#f0f6fc', '#56b4e9'),
    'colorblind-friendly light': ('#ffffff', '#24292f', '#0072b2'),
    'terminal': (),
}
_CLI = {
    'background': 'bg background', 'foreground': 'fg foreground text',
    'accent': 'accent primary', 'border': 'border', 'userForeground': 'userfg user',
    'success': 'agentfg agent success addfg diffaddfg',
    'error': 'errorfg error removefg diffremovefg', 'warning': 'warningfg warning',
    'link': 'linkfg link', 'muted': 'mutedfg muted dimfg dim linenumfg linenum',
    'selection': 'hoverbg hover searchbg search searchactivebg searchactive',
}
_CLI_KEYS = {key for aliases in _CLI.values() for key in aliases.split()} | {
    'toolfg', 'tool', 'taskfg', 'task', 'addbg', 'diffadded', 'diffaddbg',
    'addwordbg', 'diffaddwordbg', 'removebg', 'diffremoved', 'diffremovebg',
    'removewordbg', 'diffremovewordbg',
}


def _key(key):
    return re.sub(r'[\s_-]', '', key).lower()


def _is_cli(data):
    # Claude Code and some DSH palettes also use base + overrides/colors.
    # Let the more specific parsers handle their own tokens.
    fields = data.get('colors', data.get('overrides'))
    if 'colors' not in data and 'overrides' not in data:
        base = data.get('base')
        return (isinstance(base, str) and base.lower() in _BASES
                and data.keys() <= {'name', 'base', 'light', 'paintScreen', 'cursor',
                                    'chromaStyle', 'logoStyle', 'code'})
    if not isinstance(fields, dict):
        return True  # Give a specific error in _cli.
    if (fields and data.keys() <= {'name', 'base', 'overrides'}
            and data.get('base', 'dark') in ('light', 'dark')
            and fields.keys() <= {'text', 'success', 'error', 'warning'}):
        return False
    keys = {_key(key) for key in fields}
    return keys <= _CLI_KEYS or bool(keys & {'bg', 'fg', 'userfg', 'agentfg', 'toolfg', 'taskfg'})


def _cli(data, stem):
    values = {}
    for field in ('overrides', 'colors'):
        fields = data.get(field, {})
        if not isinstance(fields, dict):
            raise ValueError(f'Antigravity CLI 的 {field} 须为颜色对象。')
        values.update({_key(key): val for key, val in fields.items()})
    base = data.get('base', '')
    if not isinstance(base, str):
        raise ValueError('Antigravity CLI 的 base 须为方案名。')
    base = base.strip().lower()
    if base and base not in _BASES:
        raise ValueError('未知的 Antigravity CLI 基础方案，请提供完整配色。')
    palette = dict(zip(('background', 'foreground', 'accent'), _BASES.get(base, ())))
    light = data.get('light')
    if light is None and palette:
        light = base.endswith('light')
    colors = _map(values, _CLI, palette)
    # Plain identifiers are the closest match to MW's single code text role.
    code = data.get('code', {})
    if not isinstance(code, dict):
        raise ValueError('Antigravity CLI 的 code 须为颜色对象。')
    colors.update(_map(code, {'codeForeground': 'variable'}))
    return _theme(data.get('name') or stem, 'Antigravity CLI', colors, light)


_TERMINAL = {
    'background': 'background', 'foreground': 'foreground',
    'accent': 'blue brightBlue cyan cursorColor', 'selection': 'selectionBackground',
    'success': 'green brightGreen', 'warning': 'yellow brightYellow',
    'error': 'red brightRed', 'link': 'cyan brightCyan blue',
}
_ANSI = ('black', 'red', 'green', 'yellow', 'blue', 'purple', 'cyan', 'white',
         'brightBlack', 'brightRed', 'brightGreen', 'brightYellow',
         'brightBlue', 'brightPurple', 'brightCyan', 'brightWhite')


def _windows(data, stem):
    entries = data.get('schemes', [data])
    if not isinstance(entries, list):
        return []
    themes = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        if (not item.keys() & {'background', 'foreground', 'cursorColor', 'selectionBackground'}
                or not item.keys() & {*_ANSI, 'cursorColor', 'selectionBackground'}):
            continue
        themes.append(_theme(item.get('name') or stem, 'Windows Terminal', _map(item, _TERMINAL)))
    return themes


def _hex(value):
    if not isinstance(value, str) or not re.fullmatch(r'#?[0-9a-fA-F]{6}', value):
        raise ValueError('终端主题颜色须为六位十六进制值。')
    return '#' + value.lstrip('#')


def _ghostty(text, stem):
    aliases = {'background': 'background', 'foreground': 'foreground',
               'cursor-color': 'cursorColor', 'selection-background': 'selectionBackground'}
    palette = {}
    for line in text.splitlines():
        key, sep, value = line.partition('=')
        key = key.strip()
        if not sep or (key != 'palette' and key not in aliases):
            continue
        if key == 'palette':
            idx, sep, value = value.partition('=')
            if not sep or not re.fullmatch(r'[0-9]{1,3}', idx.strip()) or int(idx) > 255:
                raise ValueError('Ghostty 的 palette 须为 0–255 的索引和颜色。')
            if int(idx) >= len(_ANSI):
                continue
            role = _ANSI[int(idx)]
        else:
            role = aliases[key]
        palette[role] = _hex(value.strip())
    return [_theme(stem, 'Ghostty', _map(palette, _TERMINAL))] if palette else []


_BASE16 = {
    'background': 'base00', 'foreground': 'base05', 'accent': 'base0d',
    'sidebar': 'base01', 'surface': 'base01', 'selection': 'base02',
    'border': 'base02', 'muted': 'base04', 'link': 'base0c',
    'success': 'base0b', 'warning': 'base0a', 'error': 'base08',
}


def _base16(data, stem):
    values = data.get('palette', data)
    if not isinstance(values, dict):
        return []
    entries = {k.lower(): v for k, v in values.items() if re.fullmatch(r'base[01][0-9a-f]', k, re.I)}
    if not entries:
        return []
    if not all(f'base{i:02x}' in entries for i in range(16)):
        raise ValueError('Base16/24 主题须包含 base00 到 base0F 的颜色。')
    colors = _map({k: _hex(v) for k, v in entries.items()}, _BASE16)
    source = 'Base24' if 'base17' in entries or data.get('system') == 'base24' else 'Base16'
    name = data.get('name') or data.get('scheme') or stem
    light = {'light': True, 'dark': False}.get(str(data.get('variant')).lower())
    return [_theme(name, source, colors, light)]


def _base_yaml(text, stem):
    # Only the scalar lines in classic Base16 and tinted-theming files.
    # Never interpret YAML directives, tags, anchors or object constructors.
    fields = {}
    for line in text.splitlines():
        key, sep, raw = line.partition(':')
        key = key.strip().lower()
        if not sep or not re.fullmatch(r'base[01][0-9a-f]|scheme|name|variant|system', key):
            continue
        value = raw.strip()
        if value.startswith(('"', "'")):
            content, closed, tail = value[1:].partition(value[0])
            if key.startswith('base') and (not closed or (tail.strip() and not tail.lstrip().startswith('#'))):
                raise ValueError('Base16/24 颜色引号或注释无效。')
            value = content
        else:
            value = value.split(' #', 1)[0].strip()
        fields[key] = value
    return _base16(fields, stem)


def load_plist(text: str, source: str) -> dict:
    """Read XML colour dictionaries shared by TextMate and iTerm2 files."""
    # Accept the static declaration used by Apple's XML plists, never any
    # other DTD or entity declarations. The plist reader gets XML only.
    xml = re.sub(r'<!DOCTYPE\s+plist\s+PUBLIC\s+"-//Apple(?: Computer)?//DTD PLIST 1\.0//EN"'
                 r'\s+"https?://www\.apple\.com/DTDs/PropertyList-1\.0\.dtd"\s*>', '', text)
    if '<!DOCTYPE' in xml or '<!ENTITY' in xml or '\0' in xml:
        raise ValueError(f'{source} 主题不接受自定义 XML 声明。')
    try:
        obj = plistlib.loads(xml.encode('utf-8'), fmt=plistlib.FMT_XML)
    except (ValueError, TypeError, LookupError, OverflowError,
            AttributeError, plistlib.InvalidFileException, ExpatError) as exc:
        raise ValueError(f'{source} 主题须为有效的 XML 属性列表。') from exc
    if not isinstance(obj, dict):
        raise ValueError(f'{source} 主题须为颜色字典。')
    return obj


def _iterm(text, stem):
    obj = load_plist(text, 'iTerm2')
    keys = {'Background Color': 'background', 'Foreground Color': 'foreground',
            'Cursor Color': 'cursorColor', 'Selection Color': 'selectionBackground'}
    keys.update({f'Ansi {i} Color': role for i, role in enumerate(_ANSI)})
    palette = {}
    for key, role in keys.items():
        if key not in obj:
            continue
        entry = obj[key]
        if not isinstance(entry, dict):
            raise ValueError('iTerm2 颜色须为 RGB 字典。')
        rgb = [entry.get(channel + ' Component') for channel in ('Red', 'Green', 'Blue')]
        if not all(type(v) in (int, float) and 0 <= v <= 1 for v in rgb):
            raise ValueError('iTerm2 颜色分量须在 0 到 1 之间。')
        palette[role] = '#' + ''.join(f'{math.floor(v * 255 + 0.5):02x}' for v in rgb)
    return [_theme(stem, 'iTerm2', _map(palette, _TERMINAL))]


def parse(data, text: str, filename: str) -> list[dict]:
    """Return matching themes, [] for other formats, or a diagnostic on damage."""
    stem = PurePath(filename).stem or 'Theme'
    if isinstance(data, dict):
        if 'seeds' in data:
            return [_app(data, stem)]
        if _is_cli(data):
            return [_cli(data, stem)]
        return _base16(data, stem) or _windows(data, stem)
    if data is not None:
        return []
    if filename.lower().endswith('.itermcolors') or (
            '<plist' in text and re.search(r'<key>\s*(?:Background|Foreground|Ansi [0-9]+) Color\s*</key>', text)):
        return _iterm(text, stem)
    return _base_yaml(text, stem) or _ghostty(text, stem)
