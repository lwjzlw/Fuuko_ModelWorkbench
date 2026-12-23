"""Convert local theme *data* to a small, portable MW palette. No plugin runtime or file lookups."""
from __future__ import annotations

import base64
import colorsys
import json
import re

FORMAT = 'mw-theme-v1'
MAX_TEXT = 512 * 1024
MAX_DOCUMENT = 3 * 1024 * 1024
ROLES = ('background', 'foreground', 'accent', 'accentText', 'sidebar', 'surface', 'border',
         'muted', 'link', 'success', 'warning', 'error', 'codeBackground', 'codeForeground',
         'userBackground', 'userForeground', 'selection')
_ANSI = ('000000', '800000', '008000', '808000', '000080', '800080', '008080', 'c0c0c0',
         '808080', 'ff0000', '00ff00', 'ffff00', '0000ff', 'ff00ff', '00ffff', 'ffffff')
_NAMES = ('black', 'red', 'green', 'yellow', 'blue', 'magenta', 'cyan', 'white')


def _ansi(value):
    if value.startswith('ansi:'):
        key = value[5:].replace('-', '').replace('_', '')
        if key in ('gray', 'grey'):
            return '#808080'
        name = key.replace('bright', '')
        if name not in _NAMES:
            return None
        return '#' + _ANSI[_NAMES.index(name) + (8 if key != name else 0)]
    match = re.fullmatch(r'ansi256\((\d{1,3})\)|(\d{1,3})', value)
    if not match:
        return None
    n = int(match[1] or match[2])
    if n < 16:
        return '#' + _ANSI[n]
    if n < 232:
        ramp = (0, 95, 135, 175, 215, 255)
        return '#' + ''.join(f'{ramp[(n-16)//d%6]:02x}' for d in (36, 6, 1))
    if n < 256:
        return '#' + f'{8 + (n-232)*10:02x}' * 3
    return None


def colour(value, base='#ffffff'):
    """Resolve flat colours only. Composite alpha over a known, opaque local surface."""
    if type(value) is int:
        value = str(value)
    if not isinstance(value, str) or len(value) > 100:
        return None
    value = value.strip().lower()
    if value.startswith('hsl'):
        value = re.sub(r'(?<=\d)deg\b', '', value)
    alpha = 1
    if re.fullmatch(r'#[\da-f]{3,4}|#[\da-f]{6}(?:[\da-f]{2})?', value, re.ASCII):
        digits = value[1:]
        if len(digits) <= 4:
            digits = ''.join(x * 2 for x in digits)
        rgb = bytes.fromhex(digits[:6])
        if len(digits) == 8:
            alpha = int(digits[6:], 16) / 255
    else:
        match = re.fullmatch(r'(rgb|hsl)a?\(([-+.,/\d\s%]+)\)', value, re.ASCII)
        if not match:
            return _ansi(value)
        fields = re.split(r'[\s,/]+', match[2].strip())
        if len(fields) not in (3, 4):
            return None
        def unit(field, scale=1):
            return float(field[:-1])/100 if field.endswith('%') else float(field)/scale
        try:
            if len(fields) == 4:
                alpha = unit(fields.pop())
            if match[1] == 'rgb':
                rgb = [unit(x, 255) * 255 for x in fields]
            else:
                h, s, l = fields
                if not (0 <= unit(s) <= 1 and 0 <= unit(l) <= 1):
                    return None
                rgb = [x * 255 for x in colorsys.hls_to_rgb(float(h) % 360 / 360, unit(l), unit(s))]
        except ValueError:
            return None
    if not 0 <= alpha <= 1 or not all(0 <= x <= 255 for x in rgb):
        return None
    return '#' + ''.join(f'{round(c*alpha+b*(1-alpha)):02x}' for c, b in zip(rgb, bytes.fromhex(base[1:])))


def _label(value, default=''):
    if not isinstance(value, str):
        return default
    clean = re.sub(r'[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]', '', ' '.join(value.split()))
    return ' '.join(clean.split())[:72] or default


def _wallpaper(url):
    # Only local raster snapshots. No filenames, stylesheets, HTML, SVG or remote requests.
    if not isinstance(url, str) or len(url) > 2800000:
        raise ValueError('壁纸过大或格式无效，请重新选择。')
    header, _, data = url.partition(',')
    signatures = {'data:image/webp;base64': b'RIFF', 'data:image/png;base64': b'\x89PNG\r\n\x1a\n',
                  'data:image/jpeg;base64': b'\xff\xd8\xff'}
    if header not in signatures:
        raise ValueError('只支持内嵌的 PNG、JPEG 或 WebP 壁纸。')
    try:
        raw = base64.b64decode(data, validate=True)
    except ValueError:
        raise ValueError('壁纸数据无效。') from None
    if not raw.startswith(signatures[header]) or (header.startswith('data:image/webp') and raw[8:12] != b'WEBP'):
        raise ValueError('壁纸内容与格式不符。')
    return url


def normalise(profile, *, external=False):
    if not isinstance(profile, dict) or not isinstance(profile.get('colors'), dict):
        raise ValueError('缺少主题 colors 配色表。')
    raw = profile['colors']
    bg = colour(raw.get('background'))
    fg = colour(raw.get('foreground'), bg or '#ffffff')
    light = profile.get('light')
    if not bg:
        if light is None:
            light = not _bright(fg) if fg else True
        bg = '#fafafa' if light else '#17191f'
    colors, skipped = {}, []
    for key in ROLES:
        if key not in raw:
            continue
        c = colour(raw[key], bg)
        if c:
            colors[key] = c
        elif external:
            skipped.append(key)
        else:
            raise ValueError(f'主题颜色 {key} 无效。')
    if not colors:
        raise ValueError('主题里没有可用的颜色。')
    colors.setdefault('background', bg)
    colors.setdefault('foreground', '#20222a' if _bright(bg) else '#edf0f6')
    colors.setdefault('accent', colors.get('link') or ('#245cad' if _bright(bg) else '#91baff'))
    result = {'name': _label(profile.get('name'), '自定义主题'), 'source': _label(profile.get('source'), 'MW'),
              'colors': colors}
    if not external and profile.get('wallpaper') is not None:
        result['wallpaper'] = _wallpaper(profile['wallpaper'])
    if external:
        hint = _label(profile.get('wallpaperHint')).replace('\\', '/').rsplit('/', 1)[-1]
        if hint:
            result['wallpaperHint'] = hint
        if skipped:
            result['skipped'] = skipped
    if 'wallpaper' in result or 'wallpaperHint' in result:
        opacity = profile.get('opacity', 0.12)
        result['opacity'] = min(opacity, .35) if type(opacity) in (float, int) and 0 <= opacity <= 1 else .12
    return result


def _bright(c):
    r, g, b = bytes.fromhex(c[1:])
    return .299*r + .587*g + .114*b >= 145


def _jsonc(text):
    """Lex strings separately so URLs, escaped quotes and ',}' inside labels survive."""
    if text.startswith('codex-theme-v1:'):
        text = text.partition(':')[2].strip()
    if not text.startswith(('{', '[', '//', '/*')):
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # Scan once. Avoid repeated matches on long unclosed strings/comments.
    clean, i = [], 0
    while i < len(text):
        if text[i] == '"':
            end = json.decoder.scanstring(text, i + 1)[1]
            clean.append(text[i:end])
            i = end
        elif text.startswith('//', i):
            i = text.find('\n', i)
            if i < 0:
                break
            clean.append(' ')
        elif text.startswith('/*', i):
            i = text.index('*/', i + 2) + 2
            clean.append(' ')
        else:
            if text[i] in '}]':
                while clean and clean[-1].isspace():
                    clean.pop()
                if clean and clean[-1] == ',':
                    clean.pop()
            clean.append(text[i])
            i += 1
    return json.loads(''.join(clean))


def preview(text, filename=''):
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_DOCUMENT:
        raise ValueError('请选择主题文件或粘贴内容，单个文件最多 3 MiB。')
    text = text.lstrip('\ufeff').strip()
    filename = _label(filename).replace('\\', '/').rsplit('/', 1)[-1]
    try:
        try:
            data = _jsonc(text)
        except ValueError:
            if text.startswith(('{', '[', 'codex-theme-v1:')) and '--dsw-' not in text and '[tokens]' not in text:
                raise ValueError('主题 JSON 格式错误，请检查引号、括号和逗号。') from None
            data = None  # CSS or static TypeScript constants may begin with comments.
        if isinstance(data, dict) and data.get('format') == FORMAT:
            return [normalise(data)]
        dsh_wallpaper = isinstance(data, dict) and data.get('format') == 'dsh-theme' and data.get('wallpaper')
        if not dsh_wallpaper and len(text.encode('utf-8')) > MAX_TEXT:
            raise ValueError('外部主题文件请控制在 512 KiB 内。')
        import theme_agy
        import theme_codex_claude
        import theme_dsh
        for adapter in (theme_codex_claude, theme_dsh, theme_agy):
            items = adapter.parse(data, text, filename)
            if items:
                if len(items) > 96:
                    raise ValueError('一次最多预览 96 套配色。')
                results = [normalise(p, external=True) for p in items]
                if dsh_wallpaper and len(results) == 1 and adapter is theme_dsh:
                    try:
                        results[0].update(wallpaper=_wallpaper(dsh_wallpaper), opacity=.12)
                    except ValueError:
                        results[0]['skippedImage'] = True
                if isinstance(data, dict) and data.get('include') and results[0]['source'] == 'VS Code':
                    results[0]['inherited'] = True
                return results
    except (RecursionError, TypeError, AttributeError, IndexError, KeyError, OverflowError, UnicodeError):
        raise ValueError('主题结构或字符编码无效。') from None
    raise ValueError('未识别到配色。请选择主题定义文件或粘贴分享串，插件清单和安装包无法直接导入。')
