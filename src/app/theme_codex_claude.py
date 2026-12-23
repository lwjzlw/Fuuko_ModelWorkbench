"""Extract static palettes from Codex, VS Code/TextMate and Claude themes.

Only pass named colour values to the shared colour validator. Never follow
theme references, apply terminal configuration, or evaluate mod code.
"""
from __future__ import annotations

import json
import re
from pathlib import PurePath

from theme_agy import load_plist


def _dict(value):
    return value if isinstance(value, dict) else {}


def _pick(values, **roles):
    """Each space-separated list is in preference order."""
    colors = {}
    for role, keys in roles.items():
        for key in keys.split():
            value = values.get(key)
            if isinstance(value, str) and value.strip():
                colors[role] = value.strip()
                break
    return colors


def _theme(source, name, colors, variant=None):
    if not colors:
        raise ValueError(f'{source} 主题缺少可用的配色。')
    result = {'source': source, 'name': name or source, 'colors': colors}
    if variant in ('light', 'dark'):
        result['light'] = variant == 'light'
    return result


def _name(data, filename):
    for key in ('name', 'label', 'id'):
        if isinstance(data.get(key), str) and data[key].strip():
            return data[key].strip()
    return PurePath(filename).stem


def _codex(data, filename):
    values = _dict(data.get('theme', data))
    colors = _pick(values, background='surface', foreground='ink', accent='accent')
    if 'background' not in colors or 'foreground' not in colors:
        raise ValueError('Codex 主题需要 theme.surface 和 theme.ink 颜色。')
    colors.update(_pick(_dict(values.get('semanticColors')), success='diffAdded', error='diffRemoved'))
    return _theme('Codex', _name(data, filename), colors, data.get('variant'))


def _codex_toml(text, filename):
    # ychampion/codex-themes manifests also include config patches. Ignore them.
    try:
        import tomllib
    except ImportError:
        raise ValueError('Codex Themes 的 TOML 主题需要 Python 3.11 或更高版本。') from None
    try:
        data = tomllib.loads(text)
    except (ValueError, RecursionError, OverflowError):
        raise ValueError('无法读取 Codex Themes 的 TOML 主题。') from None
    values = _dict(data.get('tokens'))
    colors = _pick(values, background='bg_primary', foreground='fg_primary', accent='accent_primary',
                   sidebar='bg_secondary', surface='bg_tertiary', border='border', muted='fg_muted fg_secondary',
                   link='link', success='success diff_add', warning='warning', error='error diff_remove',
                   codeForeground='syntax_plain', selection='selection_bg', userForeground='user_msg')
    return _theme('Codex Themes', _name(data, filename), colors, data.get('appearance'))


def _syntax(rows):
    """Read global settings plus a few representative TextMate scopes."""
    if not isinstance(rows, list):
        return {}
    values = {}
    for row in rows:
        settings = _dict(_dict(row).get('settings'))
        scopes = _dict(row).get('scope')
        if not scopes:
            values.update(settings)
            continue
        if isinstance(scopes, str):
            scopes = scopes.split(',')
        if isinstance(scopes, list) and isinstance(settings.get('foreground'), str):
            for scope in scopes:
                if isinstance(scope, str):
                    values.setdefault('scope:' + scope.strip(), settings['foreground'])
    return _pick(values, background='background', foreground='foreground', selection='selection',
                 codeBackground='background', codeForeground='foreground', muted='scope:comment',
                 accent='scope:keyword scope:entity.name.function caret', link='scope:markup.underline.link',
                 success='scope:markup.inserted', warning='scope:markup.changed', error='scope:markup.deleted')


def _textmate(text, filename):
    data = load_plist(text, 'TextMate')
    if not isinstance(data.get('settings'), list):
        raise ValueError('TextMate 主题中缺少 settings 列表。')
    return _theme('Codex CLI · TextMate', _name(data, filename), _syntax(data['settings']))


def _vscode(data, filename):
    colors = _syntax(data.get('tokenColors'))
    colors.update(_pick(_dict(data.get('colors')),
                        background='editor.background terminal.background',
                        foreground='editor.foreground foreground terminal.foreground',
                        accent='button.background focusBorder textLink.foreground terminal.ansiBlue',
                        accentText='button.foreground', sidebar='sideBar.background',
                        surface='editorWidget.background panel.background input.background',
                        border='sideBar.border panel.border input.border contrastBorder',
                        muted='descriptionForeground editorLineNumber.foreground',
                        link='textLink.foreground', selection='editor.selectionBackground selection.background',
                        codeForeground='editor.foreground', codeBackground='textCodeBlock.background editor.background',
                        success='testing.iconPassed gitDecoration.addedResourceForeground terminal.ansiGreen',
                        warning='editorWarning.foreground terminal.ansiYellow',
                        error='errorForeground editorError.foreground terminal.ansiRed',
                        userBackground='chat.requestBackground'))
    name = _name(data, filename)
    variant = data.get('type')
    if variant is None and not ('background' in colors or 'foreground' in colors):
        # Inherited themes such as Dark+ have only syntax rules. Use the name
        # to select MW's fallback surface, without opening the include path.
        hint = re.search(r'(?<![a-z])(light|dark)(?![a-z])', name, re.I)
        if hint:
            variant = hint[1].lower()
    return _theme('VS Code', name, colors, variant)


_CLAUDE_KEYS = {'claude', 'claudeShimmer', 'clawd_body', 'briefLabelClaude', 'promptBorder', 'inverseText',
                'inactive', 'subtle', 'suggestion', 'userMessageBackground', 'composerSidebarBackground',
                'selectionBg', 'bashMessageBackgroundColor', 'diffAddedWord', 'autoAccept', 'permission'}
_CLAUDE_BASES = ('dark', 'light', 'dark-ansi', 'light-ansi', 'dark-daltonized', 'light-daltonized')


def _claude_code(data, filename, key):
    values = data[key]
    # Most terminals own the background. Community themes often use inverseText
    # for that colour, with no explicit background token.
    colors = _pick(values, background='background inverseText', foreground='text',
                   accent='claude briefLabelClaude permission suggestion autoAccept claudeShimmer',
                   sidebar='composerSidebarBackground', muted='inactive subtle', border='promptBorder bashBorder',
                   link='suggestion ide', selection='selectionBg', success='success diffAddedWord',
                   warning='warning', error='error diffRemovedWord', userBackground='userMessageBackground',
                   codeBackground='bashMessageBackgroundColor')
    if key == 'colors':
        # Legacy tweakcc themes such as Winter use 'background' for a badge.
        # When the inverse and mascot canvas agree, prefer that shared colour.
        if values.get('inverseText') and values.get('inverseText') == values.get('clawd_background'):
            colors.update(_pick(values, background='inverseText'))
        return _theme('Claude Code · tweakcc', _name(data, filename), colors)
    base = data.get('base', 'dark')
    if base not in _CLAUDE_BASES:
        raise ValueError('Claude Code 主题的 base 应为深色或浅色预设。')
    return _theme('Claude Code', _name(data, filename), colors, base.split('-')[0])


def _claude_desktop(palette, filename):
    if palette.get('v') != 1:
        raise ValueError('只支持 Claude 桌面主题的 v1 静态色板。')
    inputs = _dict(palette.get('inputs'))
    name = _name(palette, filename)
    themes = []
    for variant, suffix in (('dark', '深色'), ('light', '浅色')):
        if variant not in inputs:
            continue
        light = variant == 'light'
        colors = _pick(_dict(inputs[variant]),
                       background='gray-0' if light else 'gray-850 gray-830',
                       foreground='gray-900' if light else 'gray-50 gray-0',
                       sidebar='gray-20' if light else 'gray-900',
                       surface='gray-10' if light else 'gray-800',
                       muted='gray-400', border='gray-100' if light else 'gray-700',
                       accent='role-accent-fill role-accent-450', accentText='role-accent-on',
                       link='role-accent-600' if light else 'role-accent-300',
                       success='text-git-added role-success-fill', error='text-git-removed role-danger-fill',
                       warning='text-git-modified role-warning-fill')
        title = f'{name} · {suffix}' if 'dark' in inputs and 'light' in inputs else name
        themes.append(_theme('Claude Desktop', title, colors, variant))
    if not themes:
        raise ValueError('Claude 桌面主题缺少 inputs.dark 或 inputs.light 色板。')
    return themes


def parse(data, text: str, filename: str) -> list[dict]:
    """Return matching static palettes. The caller handles JSONC and validates colours."""
    text = text.lstrip('\ufeff \t\r\n')
    filename = filename or ''
    if filename.lower().endswith('.tmtheme') or (text.startswith('<') and '<plist' in text
                                                  and re.search(r'<key>\s*settings\s*</key>', text)):
        return [_textmate(text, filename)]
    if text.startswith('codex-theme-v1:'):
        if data is None:
            try:
                data = json.loads(text.partition(':')[2])
            except (ValueError, RecursionError):
                raise ValueError('无法读取 Codex 分享串，请复制完整的 codex-theme-v1: 内容。') from None
        return [_codex(_dict(data), filename)]
    if data is None and '[tokens]' in text and ('[targets.codex]' in text or 'codexthemes.dev/schemas/' in text):
        return [_codex_toml(text, filename)]
    if data is None and 'ThemeSetArgs' in text and '$.theme.set(' in text:
        # Skynettheone/claude-themes: accept one JSON literal, never JS/TS expressions.
        match = re.search(r'\bcolors\s*:\s*(?=\{)', text)
        if match:
            try:
                palette, _ = json.JSONDecoder().raw_decode(text, match.end())
            except (ValueError, RecursionError):
                raise ValueError('Claude 桌面插件仅可导入静态 JSON 色板，无法读取动态脚本。') from None
            return _claude_desktop(palette, filename)
    if not isinstance(data, dict):
        return []
    body = _dict(data.get('theme', data))
    if ('surface' in body and 'ink' in body) or ('codeThemeId' in data and 'theme' in data):
        return [_codex(data, filename)]
    colors = _dict(data.get('colors'))
    if any(key in colors for key in ('editor.background', 'editor.foreground', 'sideBar.background',
                                     'terminal.background', 'button.background')) or 'tokenColors' in data:
        return [_vscode(data, filename)]
    palette = colors or data
    if 'inputs' in palette and 'v' in palette and ('label' in palette or 'codeTheme' in palette):
        return _claude_desktop(palette, filename)
    overrides = _dict(data.get('overrides'))
    # agy also has base + overrides. Claim only distinctive Claude tokens
    # or a sparse preset using exclusively common Claude token names.
    sparse = (overrides and data.keys() <= {'name', 'base', 'overrides'}
              and data.get('base', 'dark') in _CLAUDE_BASES
              and overrides.keys() <= {'text', 'success', 'error', 'warning'})
    if 'colors' not in data and (_CLAUDE_KEYS.intersection(overrides) or sparse):
        return [_claude_code(data, filename, 'overrides')]
    if 'base' not in data and _CLAUDE_KEYS.intersection(colors):
        return [_claude_code(data, filename, 'colors')]
    return []
