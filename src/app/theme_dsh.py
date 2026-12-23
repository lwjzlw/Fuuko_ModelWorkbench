"""Read DeepSeek Harness palettes as data. No plugin, stylesheet or asset is loaded."""
from __future__ import annotations

import re
from pathlib import PurePath


# In order of preference. Keep --dsw-* names from ui-theme's design-platform.css.
_WEB = {
    'background': 'alias-bg-base',
    'foreground': 'alias-label-primary',
    'accent': 'alias-brand-primary alias-state-business-primary alias-button-primary-fill alias-brand-text',
    'accentText': 'alias-label-primary-foreground alias-label-primary-inverted',
    'sidebar': 'specific-sidebar-fill alias-bg-module-platform',
    'surface': 'alias-bg-layer-1 specific-input-major alias-bg-layer-2 alias-bg-overlay alias-bg-layer-3',
    'border': 'alias-border-l2 alias-border-l1 alias-border-l3',
    'muted': 'alias-label-secondary alias-label-tertiary alias-state-idle-primary',
    'link': 'alias-link alias-state-business-primary',
    'success': 'alias-state-success-primary',
    'warning': 'alias-state-warn-primary alias-state-warn-label',
    'error': 'alias-state-error-primary',
    'codeBackground': 'alias-markdown-code-block alias-markdown-inline-code',
    'userBackground': 'specific-bubble',
    'selection': 'alias-bg-document-selection specific-bubble-highlight alias-bg-multi-select',
}

# dsh-plugin-colorscheme (roles), SolvasHQ/dsh-theme (custom), mux9056-bot/dsh-theme.
_ROLES = {
    'background': 'bg', 'foreground': 'fg label text', 'accent': 'accent',
    'accentText': 'onAccent accentText', 'sidebar': 'bgSidebar sidebar',
    'surface': 'bgElevated layer surface bgOverlay overlay bgInput',
    'muted': 'fgSecondary label2 text2 fgMuted text3 idle', 'border': 'border border1',
    'success': 'success', 'warning': 'warn', 'error': 'error', 'link': 'link',
    'codeBackground': 'bgCode code', 'selection': 'bgActive',
}

# ccch1mneyyy/dsh-TUI uses "background" as a badge fill. Older themes call
# "accent" claude. The terminal canvas itself is controlled by the terminal.
_TUI = {
    'background': 'inputBackground clawd_background',
    'foreground': 'text', 'accent': 'accent claude activity permission background',
    'accentText': 'inverseText', 'border': 'promptBorder bashBorder',
    'surface': 'toolCardBackground toolCardBackgroundDim', 'muted': 'inactive subtle',
    'success': 'success', 'warning': 'warning', 'error': 'error',
    'codeBackground': 'bashMessageBackgroundColor', 'userBackground': 'userMessageBackground',
    'selection': 'selectionBg',
}
_TUI_MARKERS = {
    'inputBackground', 'clawd_background', 'promptBorder', 'bashBorder', 'selectionBg',
    'userMessageBackground', 'toolCardBackground', 'inactive', 'inverseText', 'permission',
    'activity', 'accentShimmer', 'mascotBody', 'subtle', 'claude', 'suggestion',
}
_MODES = ('light', 'dark')
_COLOR = re.compile(
    r'#(?:[a-f0-9]{3,4}|[a-f0-9]{6}|[a-f0-9]{8})|(?:rgb|hsl)a?\([0-9.,%+\-/\sdeg]+\)'
    r'|ansi256\([0-9]{1,3}\)|ansi:[a-z]+', re.I)
_VAR = re.compile(r'var\(\s*(--[\w-]+)\s*(?:,\s*([^()]+))?\)')


def _literal(values, key, mode):
    """Only follow local variable references, with a fixed bound even for cycles."""
    value = values.get(key)
    for _ in range(16):
        if isinstance(value, dict) and mode:
            value = value.get(mode)
        if not isinstance(value, str) or len(value) > 256:
            break
        value = value.strip()
        if _COLOR.fullmatch(value):
            return value
        var = _VAR.fullmatch(value)
        if not var:
            break
        value = values.get(var[1], var[2])


def _colors(values, mapping, mode=None):
    result = {}
    for role, names in mapping.items():
        for key in names.split():
            value = _literal(values, '--dsw-' + key if mapping is _WEB else key, mode)
            if value:
                result[role] = value
                break
    return result


def _palette(name, colors, mode=None, *, pair=False, source='DSH'):
    if not colors:
        raise ValueError('DSH 主题中没有可用的界面颜色。')
    if pair:
        name += ' · 浅色' if mode == 'light' else ' · 深色'
    result = {'name': name, 'source': source, 'colors': colors}
    if mode:
        result['light'] = mode == 'light'
    return result


def _has_tokens(obj):
    return isinstance(obj, dict) and any(k.startswith('--dsw-') for k in obj)


def _one(obj, fallback):
    if not isinstance(obj, dict):
        return []
    name = next((v.strip() for k in ('displayName', 'nameZh', 'name', 'label', 'id')
                 if isinstance(v := obj.get(k), str) and v.strip()), fallback)
    base = obj.get('base')
    fields = obj.get('colors')
    agy = (any(k in obj for k in ('paintScreen', 'code', 'overrides')) or isinstance(obj.get('light'), bool)
           or (isinstance(fields, dict) and any(k in fields for k in ('bg', 'fg', 'userFg', 'agentFg'))))
    if not agy and 'base' in obj and 'colors' in obj and ('displayName' in obj or base == 'dark-ansi'
            or (isinstance(fields, dict) and _TUI_MARKERS.intersection(fields))):
        if base not in (*_MODES, 'dark-ansi'):
            raise ValueError('DSH TUI 主题的 base 应为 light、dark 或 dark-ansi。')
        if not isinstance(fields, dict):
            raise ValueError('DSH TUI 主题的 colors 应为对象。')
        return [_palette(name, _colors(fields, _TUI), base, source='DSH TUI')]

    tokens = obj.get('tokens', obj if _has_tokens(obj) else {})
    mode = obj.get('colorScheme')
    roles = obj.get('roles', {})
    if (_has_tokens(tokens) or (mode is not None and ('roles' in obj or 'tokens' in obj))
            or obj.get('format') == 'dsh-theme'):
        if mode is not None and mode not in _MODES:
            raise ValueError('DSH 主题的 colorScheme 应为 light 或 dark。')
        if not isinstance(roles, dict) or not isinstance(tokens, dict):
            raise ValueError('DSH 主题的 roles 和 tokens 应为对象。')
        # A ThemeDefinition carries one mode. overrideTokens and Appearance
        # Gallery pair the light and dark values of each token in one dictionary.
        paired = [v for k, v in tokens.items() if k.startswith('--dsw-') and isinstance(v, dict)]
        if any(not all(isinstance(v.get(m), str) for m in _MODES) for v in paired):
            raise ValueError('DSH 双色变量需要同时提供 light 和 dark 颜色。')
        return [_palette(name, _colors(roles, _ROLES) | _colors(tokens, _WEB, m), m, pair=bool(paired))
                for m in (_MODES if paired else (mode,))]

    custom = obj.get('custom', obj)
    if isinstance(custom, dict):
        # Older SolvasHQ exports used a shared accent and lightBg / darkBg.
        if 'custom' in obj and not any(m in custom for m in _MODES):
            custom = custom | {m: {'bg': custom[m + 'Bg']} for m in _MODES if m + 'Bg' in custom}
        modes = [m for m in _MODES if isinstance(custom.get(m), dict) and 'bg' in custom[m]]
        if 'custom' in obj or any('text2' in custom[m] or 'surfaceAlt' in custom[m] for m in modes):
            return [_palette(name, _colors(custom | custom[m], _ROLES), m, pair=len(modes) == 2)
                    for m in modes]
    return []


_THEME_ID = re.compile(r"""\[data-dsh-theme\s*=\s*['"]?([\w.-]{1,96})['"]?\]""")


def _css(text, fallback):
    """Extract variable declarations only. Selectors are hints, never applied."""
    text = re.sub(r'/\*.*?(?:\*/|\Z)', '', text, flags=re.S)
    if text.lstrip().startswith('--') and '{' not in text:
        text = 'body {' + text + '}'
    groups = {}
    stack = [('', None)]
    start = 0
    for brace in re.finditer(r'[{}]', text):
        part = text[start:brace.start()]
        start = brace.end()
        group, mode = stack[-1]
        if brace[0] == '{':
            theme_id = _THEME_ID.search(part)
            if theme_id:
                group = theme_id[1]
            if re.search(r':not\(\s*\[data-ds-dark-theme\]|prefers-color-scheme\s*:\s*light', part):
                mode = 'light'
            elif re.search(r'\[data-ds-dark-theme\b|prefers-color-scheme\s*:\s*dark', part):
                mode = 'dark'
            stack.append((group, mode))
            continue
        if len(stack) <= 1:
            raise ValueError('DSH 样式表中的花括号不完整。')
        stack.pop()
        for declaration in part.split(';'):
            key, _, value = declaration.partition(':')
            key = key.strip()
            if re.fullmatch(r'--[\w-]{1,128}', key) and len(value) <= 256:
                layers = groups.setdefault(group, {None: {}, 'light': {}, 'dark': {}})
                if len(groups) - ('' in groups) > 96:
                    raise ValueError('样式表中最多可包含 96 个 DSH 主题。')
                layers[mode][key] = re.sub(r'\s*!important\s*$', '', value.strip(), flags=re.I)
    if len(stack) != 1:
        raise ValueError('DSH 样式表中的花括号不完整。')

    result = []
    global_vars = groups.get('', {}).get(None, {})
    for group, layers in groups.items():
        if not group and len(groups) > 1:
            continue
        if not any(_has_tokens(layer) for layer in layers.values()):
            continue
        shared = global_vars | layers[None]
        modes = [m for m in _MODES if _has_tokens(layers[m])]
        if 'dark' in modes and 'light' not in modes and _has_tokens(shared):
            modes.insert(0, 'light')
        for mode in modes or [None]:
            colors = _colors(shared | layers[mode], _WEB)
            if colors:
                result.append(_palette(group or fallback, colors, mode, pair=len(modes) == 2, source='DSH CSS'))
                _check_count(result)
    if not result:
        raise ValueError('样式表中没有可用的 DSH 颜色变量。')
    return result


def _check_count(items):
    if len(items) > 96:
        raise ValueError('一个主题文件最多可导入 96 套配色。')


def parse(data, text, filename) -> list[dict]:
    """Return MW candidates from already-decoded JSON(C) or inert CSS text."""
    fallback = PurePath(filename).stem or 'DSH'
    if data is None:
        if '--dsw-' in text and (filename.lower().endswith('.css') or not filename):
            return _css(text, fallback)
        return []
    if isinstance(data, dict):
        if data.get('format') in ('dsh-theme', 'dsh-theme-pack', 'dsh-theme-custom') and data.get('version', 1) != 1:
            raise ValueError('暂不支持这个版本的 DSH 主题文件。')
        active = data.get('active')
        if isinstance(active, dict) and _has_tokens(active.get('tokens')):
            return _one(active, fallback)
        items = data.get('themes', data.get('customThemes'))
    else:
        items = data
    result = []
    for item in items if isinstance(items, list) else [data]:
        result.extend(_one(item, fallback))
        _check_count(result)
    if not result and isinstance(data, dict) and data.get('format') in ('dsh-theme-pack', 'dsh-theme-custom'):
        raise ValueError('DSH 自定义主题缺少可用的配色。')
    return result
