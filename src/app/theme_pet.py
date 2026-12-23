"""Convert user-selected companion artwork to a self-contained MW pet.

Only local bytes supplied to unpack() are used. A ZIP is a namespace, never
extracted. Keep no plugin code, file references, HTML or executable metadata.
"""
from __future__ import annotations

import base64
import io
import json
from pathlib import PurePosixPath
import re
import stat
import struct
import zipfile
import zlib


MAX_BYTES = 24 * 1024 * 1024
_MAX_FILES = 512
_TYPES = {'.gif': 'gif', '.png': 'png', '.apng': 'png', '.webp': 'webp', '.jpg': 'jpeg', '.jpeg': 'jpeg'}
_ATLAS = {(1536, 1872): 1, (1536, 2288): 2}
_MULTIPLE = '发现多套角色或同名素材，请一次只选一套角色文件。'
_SIZE = '角色文件及 ZIP 解压后的内容合计各不能超过 24 MiB。'
_FORMAT = '角色图片损坏或格式不支持，请使用 PNG、WebP、GIF 或 JPEG。'

# Include names used by claude-desk-pet, DSH whale companions and
# both PNGs of the 450 ms pairs in Gemini-chan's actions.json.
_POSES = {
    'idle': 'idle default smile overlay idle_01 dsh-whale-state-idle-cute',
    'thinking': 'thinking think smile-closed thinking_01',
    'tool': 'tool typing running working running_01 dsh-whale-state-running',
    'waiting': 'waiting wait knock waiting_01 dsh-whale-state-waiting',
    'complete': 'complete completed success done confetti done_01 dsh-whale-state-celebrate',
    'failed': 'failed error failure panic error_01 dsh-whale-state-failure',
    'review': 'review notes reading_01',
    'wave': 'wave greet wave_01 petting_01 dsh-whale-state-greet',
    'output': 'output coding_01',
    'alt': 'alt',
}
_NAMES = {key: role for role, names in _POSES.items() for key in names.split()}
_NAMES.update({k[:-1] + '2': v + '2' for k, v in _NAMES.items() if k.endswith('_01')})
_ROLES = set(_NAMES.values())
_NUMBERED = {
    # Aibie07/whale-girl-desktop-pet
    '1.gif': 'idle', '2.gif': 'thinking', '3.gif': 'alt', '4.gif': 'output', '5.gif': 'complete',
    # ninondev/cc-coco
    '14.png': 'idle', '03.png': 'thinking', '04.png': 'tool', '01.png': 'waiting',
    '06.png': 'wave', '09.png': 'alt', '10.png': 'failed', '12.png': 'complete',
}


def _label(value):
    if not isinstance(value, str):
        raise ValueError('角色名称须为文字。')
    clean = re.sub(r'[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]', '', value)
    return ' '.join(clean.split())[:72] or '我的伙伴'


def _decode(value, remaining):
    if not isinstance(value, str) or not value:
        raise ValueError('缺少角色文件内容。')
    if len(value) > 4 * ((remaining + 2) // 3):
        raise ValueError(_SIZE)
    try:
        raw = base64.b64decode(value, validate=True)
    except ValueError:
        raise ValueError('角色文件的 Base64 编码无效。') from None
    if len(raw) > remaining:
        raise ValueError(_SIZE)
    return raw


def _path(name):
    if not isinstance(name, str) or len(name) > 512 or re.search(r'[:\x00-\x1f\ud800-\udfff]', name):
        raise ValueError('角色文件名无效。')
    name = name.replace('\\', '/')
    if not name or name.startswith('/') or '..' in name.split('/'):
        raise ValueError('角色文件只允许包内相对路径。')
    path = PurePosixPath(name)
    if not path.name:
        raise ValueError('缺少角色文件名。')
    return path


def _archive(raw):
    # Bound the central directory before ZipFile constructs a ZipInfo per entry.
    if raw.count(b'PK\x01\x02') > _MAX_FILES:
        raise ValueError('角色 ZIP 内的文件过多，请仅打包一套角色。')
    result = {}
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as package:
            entries = package.infolist()
            if len(entries) > _MAX_FILES or sum(e.file_size for e in entries) > MAX_BYTES:
                raise ValueError(_SIZE)
            for entry in entries:
                if entry.orig_filename == './':
                    continue
                path = _path(entry.orig_filename)
                kind = stat.S_IFMT(entry.external_attr >> 16)
                if kind not in (0, stat.S_IFREG, stat.S_IFDIR) or entry.flag_bits & 1:
                    raise ValueError('角色 ZIP 不支持链接、特殊文件或加密文件。')
                if entry.is_dir() or '__MACOSX' in path.parts or path.name.startswith('._'):
                    continue
                if path.suffix.lower() not in _TYPES and path.name.lower() != 'pet.json':
                    continue
                if entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise ValueError('角色 ZIP 仅支持存储或 Deflate 压缩。')
                if path in result:
                    raise ValueError(_MULTIPLE)
                result[path] = package.read(entry)
    except (zipfile.BadZipFile, OSError, RuntimeError, UnicodeError, EOFError, zlib.error) as exc:
        raise ValueError('角色 ZIP 损坏或无法读取。') from exc
    return result


def _jpeg(raw):
    if not raw.endswith(b'\xff\xd9'):
        raise ValueError(_FORMAT)
    pos = 2
    for _ in range(4096):
        if pos + 4 > len(raw) or raw[pos] != 255:
            break
        if raw[pos + 1] == 255:  # Padding before the next marker
            pos += 1
            continue
        marker = raw[pos + 1]
        size = int.from_bytes(raw[pos + 2:pos + 4], 'big')
        if size < 2 or pos + 2 + size > len(raw):
            break
        if marker in (0xc0, 0xc1, 0xc2) and size >= 8 and raw.find(b'\xff\xda', pos + 2 + size) >= 0:
            h, w = struct.unpack_from('>HH', raw, pos + 5)
            return w, h
        pos += size + 2
    raise ValueError(_FORMAT)


def _webp(raw):
    if len(raw) < 26 or int.from_bytes(raw[4:8], 'little') != len(raw) - 8:
        raise ValueError(_FORMAT)
    pos, canvas = 12, None
    for _ in range(4096):
        if pos + 8 > len(raw):
            break
        tag, size = struct.unpack_from('<4sI', raw, pos)
        start = pos + 8
        pos = start + size + (size & 1)
        if pos > len(raw):
            break
        if tag == b'VP8X' and size == 10 and start == 20:
            canvas = (1 + int.from_bytes(raw[24:27], 'little'), 1 + int.from_bytes(raw[27:30], 'little'))
            continue
        if tag == b'ANMF' and canvas and size > 24:
            return canvas
        if tag == b'VP8L' and size > 5 and raw[start] == 0x2f:
            value = int.from_bytes(raw[start + 1:start + 5], 'little')
            dims = (1 + (value & 0x3fff), 1 + ((value >> 14) & 0x3fff))
        elif tag == b'VP8 ' and size > 10 and raw[start + 3:start + 6] == b'\x9d\x01\x2a':
            w, h = struct.unpack_from('<HH', raw, start + 6)
            dims = (w & 0x3fff, h & 0x3fff)
        else:
            continue
        if not canvas or canvas == dims:
            return dims
        break
    raise ValueError(_FORMAT)


def _inspect(raw, mime):
    """Check container signatures, dimensions and framing, without decoding pixels."""
    if (mime == 'png' and raw.startswith(b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR')
            and raw.endswith(b'\x00\x00\x00\x00IEND\xaeB\x60\x82') and raw.find(b'IDAT', 33) >= 0
            and zlib.crc32(raw[12:29]) == int.from_bytes(raw[29:33], 'big')):
        w, h = struct.unpack_from('>II', raw, 16)
    elif (mime == 'gif' and raw.startswith((b'GIF87a', b'GIF89a'))
          and raw.find(b'\x2c', 13) >= 0 and raw.endswith(b';')):
        w, h = struct.unpack_from('<HH', raw, 6)
    elif mime == 'jpeg' and raw.startswith(b'\xff\xd8\xff'):
        w, h = _jpeg(raw)
    elif mime == 'webp' and raw.startswith(b'RIFF') and raw[8:12] == b'WEBP':
        w, h = _webp(raw)
    else:
        raise ValueError(_FORMAT)
    if min(w, h) < 1 or max(w, h) > 4096:
        raise ValueError('角色图片宽高须在 1 到 4096 像素之间。')
    return w, h


def _pack(name, kind, images, version=None):
    """Validate one decoded pet, emitting only recognized fields and inline data."""
    if kind == 'codex':
        if images.keys() != {'sheet'}:
            raise ValueError('Codex 角色只能包含一张精灵图。')
    elif kind != 'poses' or not images.keys() <= _ROLES or 'idle' not in images:
        raise ValueError('角色动作图需要 idle 待机图，请检查文件名。')
    elif any(k.endswith('2') and k[:-1] not in images for k in images):
        raise ValueError('两帧动作请同时选择 _01 和 _02 图片。')
    pet = {'name': _label(name), 'kind': kind, 'images': {}}
    pixels = 0
    for key, (mime, raw) in images.items():
        w, h = _inspect(raw, mime)
        pixels += w * h
        if pixels > 64 * 1024 * 1024:
            raise ValueError('整套角色图片像素过多，请缩小后导入。')
        if key == 'sheet':
            actual = _ATLAS.get((w, h))
            if not actual or mime not in ('webp', 'png'):
                raise ValueError('精灵图须为 1536×1872 或 1536×2288 的 WebP 或 PNG。')
            if version is not None and (type(version) is not int or version != actual):
                raise ValueError('精灵图版本与图片尺寸不符。')
            pet['version'] = actual
        pet['images'][key] = f'data:image/{mime};base64,' + base64.b64encode(raw).decode('ascii')
    return pet


def normalize(pet):
    """Revalidate a saved or edited MW companion. Never accept remote images."""
    if not isinstance(pet, dict) or not isinstance(pet.get('images'), dict) or len(pet['images']) > len(_ROLES):
        raise ValueError('角色设置格式无效。')
    images = {}
    remaining = MAX_BYTES
    for key, value in pet['images'].items():
        tag = re.match(r'data:image/(png|gif|webp|jpeg);base64,', value) if isinstance(value, str) else None
        if not tag:
            raise ValueError('只接受内嵌的 PNG、WebP、GIF 或 JPEG 角色图片。')
        raw = _decode(value[tag.end():], remaining)
        remaining -= len(raw)
        images[key] = (tag[1], raw)
    return _pack(pet.get('name', ''), pet.get('kind'), images, pet.get('version'))


def _image(path, raw):
    return _TYPES[path.suffix.lower()], raw


def _manifest(files, manifest):
    raw = files[manifest]
    if len(raw) > 128 * 1024:
        raise ValueError('pet.json 文件过大。')
    try:
        data = json.loads(raw.decode('utf-8-sig'))
    except (ValueError, RecursionError):
        raise ValueError('无法解析 pet.json。') from None
    if not isinstance(data, dict):
        raise ValueError('pet.json 须为对象。')
    ref = data.get('spritesheetPath')
    sheet = manifest.parent / _path('spritesheet.webp' if ref is None or ref == '' else ref)
    if sheet not in files or sheet.suffix.lower() not in _TYPES:
        raise ValueError('请同时选择 pet.json 指定的本地精灵图，或单独选择精灵图。')
    name = data.get('displayName') or data.get('name') or data.get('id') or manifest.parent.name
    result = _pack(name, 'codex', {'sheet': _image(sheet, files[sheet])}, data.get('spriteVersionNumber'))
    grid = data.get('frame', {})
    layout = {'width': 192, 'height': 208, 'columns': 8, 'rows': 11 if result['version'] == 2 else 9}
    if not isinstance(grid, dict) or any(grid.get(k, v) != v for k, v in layout.items()):
        raise ValueError('角色清单中的网格与标准图集尺寸不符。')
    return result


def _pictures(files):
    candidates = [p for p in files if p.suffix.lower() in _TYPES]
    if not candidates:
        raise ValueError('没有找到角色图片。请选择本地图片或包含图片的 ZIP。')
    if len(candidates) == 1:
        path, = candidates
        mime, raw = _image(path, files[path])
        name = path.parent.name or path.stem
        if (path.stem.lower() in ('sheet', 'spritesheet')
                or (mime in ('png', 'webp') and _inspect(raw, mime) in _ATLAS)):
            return _pack(name, 'codex', {'sheet': (mime, raw)})
        return _pack(name, 'poses', {'idle': (mime, raw)})

    poses = {}
    has_celebration = any(path.stem.lower() == 'dsh-whale-state-celebrate' for path in candidates)
    for path in candidates:
        role = _NUMBERED.get(path.name.lower()) or _NAMES.get(path.stem.lower())
        if path.stem.lower() == 'dsh-whale-state-success' and not has_celebration:
            role = 'complete'
        if not role:
            continue
        if role in poses:
            raise ValueError(_MULTIPLE)
        poses[role] = path
    if len({p.parent for p in poses.values()}) > 1:
        raise ValueError(_MULTIPLE)
    if 'idle' not in poses:
        raise ValueError('请选择一套带 idle 待机图的角色，或单独选择一张立绘。')
    name = poses['idle'].parent.name
    return _pack(name, 'poses', {key: _image(p, files[p]) for key, p in poses.items()})


def unpack(files):
    """Import a ZIP or one selection of {name, data} entries with raw base64."""
    if not isinstance(files, list) or not 1 <= len(files) <= _MAX_FILES:
        raise ValueError('请选择一套角色，最多 512 个文件。')
    decoded = {}
    remaining = MAX_BYTES
    for entry in files:
        if not isinstance(entry, dict):
            raise ValueError('角色文件格式无效。')
        path = _path(entry.get('name'))
        if path in decoded:
            raise ValueError(_MULTIPLE)
        raw = _decode(entry.get('data'), remaining)
        remaining -= len(raw)
        decoded[path] = raw
    if any(p.suffix.lower() == '.zip' for p in decoded):
        if len(decoded) != 1:
            raise ValueError('一次只能导入一个角色 ZIP。')
        decoded = _archive(next(iter(decoded.values())))
    manifests = [p for p in decoded if p.name.lower() == 'pet.json']
    if len(manifests) > 1:
        raise ValueError(_MULTIPLE)
    if manifests:
        return _manifest(decoded, manifests[0])
    return _pictures(decoded)
