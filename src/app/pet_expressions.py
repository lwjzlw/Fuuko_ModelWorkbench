"""Read one companion's optional, locally indexed reactions.

The catalog is metadata only. Paths never come from API parameters and
selecting an action only reads the one or two files declared for that id.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import stat

import theme_pet


_MAX_INDEX = 2 * 1024 * 1024
_MAX_MEDIA = 16 * 1024 * 1024
_TRIGGERS = ('wave', 'complete', 'thinking', 'waiting', 'failed', 'tool', 'output', 'review', 'idle')
_INDEX_ERROR = '角色表情索引无效，请检查本地素材包。'
_FILE_ERROR = '表情素材缺失、已改变或无法安全读取，请检查本地素材包。'
_VIDEO_ERROR = '表情视频须为有效的 WebM 文件。'
_DEVICE = re.compile(r'(?:CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³]) *(?:\.|$)', re.I)


def _linked(info):
    return stat.S_ISLNK(info.st_mode) or (
        getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _read(root, parts, limit):
    """Do not follow symlinks, Windows junctions or hard-linked files."""
    path = Path(root)
    for part in ('community', *parts):
        parent = path.lstat()
        if _linked(parent) or not stat.S_ISDIR(parent.st_mode):
            raise ValueError(_FILE_ERROR)
        path = path / part
    info = path.lstat()
    if (_linked(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_size > limit):
        raise ValueError(_FILE_ERROR)
    with path.open('rb') as stream:
        # Refuse a replacement between the pathname check and the open.
        opened = os.fstat(stream.fileno())
        if not os.path.samestat(info, opened) or opened.st_nlink != 1:
            raise ValueError(_FILE_ERROR)
        data = stream.read(limit + 1)
    if len(data) != info.st_size:
        raise ValueError(_FILE_ERROR)
    return data


def _entries(root, pet_id):
    if not isinstance(pet_id, str) or not re.fullmatch('[0-9a-f]{32}', pet_id):
        raise ValueError('角色编号无效。')
    try:
        raw = _read(root, ('expressions.json',), _MAX_INDEX)
        index = json.loads(raw.decode('utf-8-sig'))
        if (not isinstance(index, dict) or type(index.get('version')) is not int
                or index['version'] != 1 or not isinstance(index.get('pets'), dict)):
            raise ValueError
        rows = index['pets'].get(pet_id, [])
        if not isinstance(rows, list):
            raise ValueError
        by_id = {}
        for row in rows:
            key = row.get('id') if isinstance(row, dict) else None
            if not isinstance(key, str) or not re.fullmatch('[0-9a-f]{16}', key) or key in by_id:
                raise ValueError
            by_id[key] = row
        return by_id
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError):
        raise ValueError(_INDEX_ERROR) from None


def _file_parts(file):
    path = file.get('path') if isinstance(file, dict) else None
    if not isinstance(path, str) or len(path) > 512:
        raise ValueError(_INDEX_ERROR)
    parts = path.split('/')
    # Strict POSIX spelling, including on Windows. Forbid drives, alternate
    # streams, device names, empty components and trailing dots or spaces.
    if any(not re.fullmatch(r'[\w .()\-]+', p) or p.endswith(('.', ' ')) or _DEVICE.match(p)
           for p in parts):
        raise ValueError(_INDEX_ERROR)
    if (type(file.get('size')) is not int or not 0 < file['size'] <= _MAX_MEDIA
            or not isinstance(file.get('sha256'), str) or not re.fullmatch('[0-9a-f]{64}', file['sha256'])):
        raise ValueError(_INDEX_ERROR)
    return parts


def _describe(row):
    duration = row.get('duration')
    files = row.get('files')
    if (type(duration) is not int or not 1 <= duration <= 120000
            or not isinstance(files, list) or len(files) not in (1, 2)):
        raise ValueError(_INDEX_ERROR)
    sources = [(_file_parts(file), file) for file in files]
    extensions = [Path(parts[-1]).suffix.lower() for parts, _ in sources]
    if sum(file['size'] for file in files) > _MAX_MEDIA:
        raise ValueError('单个表情的素材合计不能超过 16 MiB。')
    if extensions == ['.png', '.png']:
        kind = 'pair'
    elif extensions == ['.webm']:
        kind = 'video'
    elif len(files) == 1 and extensions[0] in ('.png', '.gif', '.webp'):
        kind = 'image'
    else:
        raise ValueError(_INDEX_ERROR)
    item = {'id': row['id'], 'duration': duration, 'kind': kind}
    for key in ('name', 'group'):
        value = row.get(key)
        if (not isinstance(value, str) or not value.strip() or len(value) > 128
                or re.search(r'[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]', value)):
            raise ValueError(_INDEX_ERROR)
        item[key] = value.strip()
    if 'trigger' in row:
        if row['trigger'] not in _TRIGGERS:
            raise ValueError(_INDEX_ERROR)
        item['trigger'] = row['trigger']
    return item, sources


def _vint(data, pos, *, tag=False):
    """Read a bounded EBML element ID or size. IDs retain their width marker."""
    if pos >= len(data) or not data[pos]:
        raise ValueError(_VIDEO_ERROR)
    width = 9 - data[pos].bit_length()
    end = pos + width
    if end > len(data) or (tag and width > 4):
        raise ValueError(_VIDEO_ERROR)
    value = int.from_bytes(data[pos:end], 'big')
    if tag:
        return value, end
    mask = (1 << (7 * width)) - 1
    length = value & mask
    return (None if length == mask else length), end


def _check_webm(raw):
    # "webm" must be the DocType element inside the EBML header, not a
    # substring in the media payload or a Matroska title.
    if not raw.startswith(b'\x1a\x45\xdf\xa3'):
        raise ValueError(_VIDEO_ERROR)
    size, pos = _vint(raw, 4)
    if size is None or size > 65536:
        raise ValueError(_VIDEO_ERROR)
    boundary = pos + size
    if not raw.startswith(b'\x18\x53\x80\x67', boundary):
        raise ValueError(_VIDEO_ERROR)
    # Unlike the EBML header, streaming WebM segments can have unknown size.
    length, start = _vint(raw, boundary + 4)
    if start >= len(raw) or (length is not None and not 0 < length <= len(raw) - start):
        raise ValueError(_VIDEO_ERROR)
    found = False
    while pos < boundary:
        tag, pos = _vint(raw, pos, tag=True)
        length, pos = _vint(raw, pos)
        if length is None or pos + length > boundary:
            raise ValueError(_VIDEO_ERROR)
        if tag == 0x4282:
            if found or raw[pos:pos + length] != b'webm':
                raise ValueError(_VIDEO_ERROR)
            found = True
        pos += length
    if not found:
        raise ValueError(_VIDEO_ERROR)


def _url(root, parts, file):
    try:
        raw = _read(root, parts, file['size'])
    except OSError:
        raise ValueError(_FILE_ERROR) from None
    if len(raw) != file['size'] or hashlib.sha256(raw).hexdigest() != file['sha256']:
        raise ValueError(_FILE_ERROR)
    ext = Path(parts[-1]).suffix[1:].lower()
    if ext == 'webm':
        _check_webm(raw)
        mime = 'video/webm'
    else:
        theme_pet._inspect(raw, ext)
        mime = 'image/' + ext
    return 'data:' + mime + ';base64,' + base64.b64encode(raw).decode('ascii')


def catalog(root, pet_id):
    """Return the selected companion's public labels without opening any artwork."""
    return [_describe(row)[0] for row in _entries(root, pet_id).values()]


def get(root, pet_id, expression_id):
    """Read exactly one indexed action and verify the original bytes."""
    if not isinstance(expression_id, str) or not re.fullmatch('[0-9a-f]{16}', expression_id):
        raise ValueError('表情编号无效。')
    row = _entries(root, pet_id).get(expression_id)
    if row is None:
        raise ValueError('没有找到这个角色的表情，请重新选择。')
    item, sources = _describe(row)
    item['images'] = [_url(root, parts, file) for parts, file in sources]
    return item
