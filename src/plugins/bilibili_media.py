"""Bounded Bilibili DASH media bridge. Only local paths leave this module."""
from __future__ import annotations

import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import re
import stat
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

MAX_BYTES = 256 * 1024 * 1024
TIMEOUT = 120
_CACHE_SCHEMA = 'modelworkbench-bilibili-media-v1'
_QUALITIES = {360: 16, 480: 32, 720: 64}


def _error(code, message):
    from native_tools import ToolError
    return ToolError(code, message)


def _checked_path(path):
    path = Path(path).absolute()
    for parent in (*reversed(path.parents), path):
        try:
            info = parent.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise _error('bilibili_media_path', '媒体缓存目录和文件不能使用链接或目录联接。')
        if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
            raise _error('bilibili_media_path', '媒体缓存文件不能使用硬链接。')
    return path


def _cdn_url(value):
    try:
        if not isinstance(value, str) or len(value) > 16384 or any(ord(c) < 33 for c in value) or '\\' in value:
            raise ValueError()
        parsed = urllib.parse.urlsplit(value)
        host = (parsed.hostname or '').lower()
        if (parsed.scheme != 'https' or parsed.port not in (None, 443) or parsed.username is not None
                or parsed.password is not None or parsed.fragment
                or not any(host.endswith('.' + suffix) for suffix in ('bilivideo.com', 'bilivideo.cn'))):
            raise ValueError()
    except (ValueError, UnicodeError):
        raise _error('bilibili_media_url', 'B站媒体流地址不在受支持的HTTPS CDN范围内。') from None
    return value, host


def _number(value):
    return float(value) if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None


def _select(play, kind, quality):
    dash = play.get('dash')
    if not isinstance(dash, dict) or not isinstance(dash.get(kind), list):
        raise _error('bilibili_media_unavailable', 'B站未提供可用DASH单流；可能需要登录、权限或视频已不可用。')
    rows = []
    for item in dash[kind][:128]:
        if not isinstance(item, dict):
            continue
        codec = str(item.get('codecs') or '').lower()
        if kind == 'video':
            height = _number(item.get('height'))
            # Quality IDs are platform tiers; height can be larger for portrait videos.
            tier = item.get('id')
            q = {16: 360, 32: 480, 64: 720}.get(tier)
            if q is None or q > quality or not height or not re.fullmatch(r'avc1\.[0-9a-f]{6}', codec):
                continue
            score = (q, -(_number(item.get('bandwidth')) or 0))
        else:
            if not re.fullmatch(r'mp4a\.[0-9a-f]{1,2}(?:\.[0-9]{1,2})?', codec):
                continue
            score = (0, -(_number(item.get('bandwidth')) or 0))
        rows.append((score, item))
    if not rows:
        raise _error('bilibili_media_format', '没有所请求范围内的AVC视频或AAC音频单流；未提高质量或改用试看。')
    item = max(rows, key=lambda row: row[0])[1]
    url, _ = _cdn_url(item.get('baseUrl') or item.get('base_url'))
    return item, url


def _mp4(path):
    """Check complete top-level ISO BMFF boxes, never trust suffix or MIME alone."""
    size = path.stat().st_size
    if not 24 <= size <= MAX_BYTES:
        raise _error('bilibili_media_container', '媒体文件为空、过小或超过256 MiB。')
    seen, offset, count = set(), 0, 0
    with path.open('rb') as stream:
        while offset < size:
            count += 1
            if count > 100000 or size - offset < 8:
                raise _error('bilibili_media_container', '媒体容器不完整，未作为视频交付。')
            stream.seek(offset)
            box_size, kind = struct.unpack('!I4s', stream.read(8))
            header = 8
            if box_size == 1:
                raw = stream.read(8)
                if len(raw) != 8:
                    raise _error('bilibili_media_container', '媒体容器不完整。')
                box_size, header = struct.unpack('!Q', raw)[0], 16
            elif box_size == 0:
                box_size = size - offset
            if box_size < header or offset + box_size > size or (offset == 0 and kind != b'ftyp'):
                raise _error('bilibili_media_container', '仅接受完整MP4容器，不接受播放列表或网页。')
            if kind == b'ftyp' and box_size < 16:
                raise _error('bilibili_media_container', 'MP4类型头无效。')
            seen.add(kind)
            offset += box_size
    if not {b'ftyp', b'moov', b'mdat'} <= seen:
        raise _error('bilibili_media_container', '媒体文件缺少完整的MP4索引或媒体数据。')
    return size


def _hash(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _network(url, output, source_url):
    # Reuse the reviewed stdlib HTTPS implementation: public DNS pinned to the
    # connection, no redirects, absolute deadline (including slow response bodies).
    from ai_platform.tools import web
    from ai_platform.tools.deepseek_web import _DeadlineIO, _opener
    from native_tools import ToolError
    from plugin_bilibili import UA
    url, host = _cdn_url(url)
    deadline = time.monotonic() + TIMEOUT
    headers = {'User-Agent': UA, 'Referer': source_url, 'Accept': 'video/mp4,audio/mp4,application/octet-stream',
               'Accept-Encoding': 'identity'}
    request = urllib.request.Request(url, headers=headers)
    try:
        addresses = web._addresses(host, deadline)
        with _DeadlineIO(deadline) as watch, _opener(addresses, watch).open(request, timeout=max(.1, deadline - time.monotonic())) as response:
            if response.status != 200:
                raise _error('bilibili_media_http', 'B站媒体下载未返回完整文件（非HTTP 200）。')
            mime = response.headers.get_content_type()
            if mime not in ('video/mp4', 'audio/mp4', 'application/mp4', 'application/octet-stream', 'binary/octet-stream'):
                raise _error('bilibili_media_type', 'B站媒体下载返回了不受支持的内容类型。')
            if response.headers.get('Content-Encoding', 'identity').lower() not in ('', 'identity'):
                raise _error('bilibili_media_type', '媒体下载不接受压缩传输编码。')
            length = response.headers.get('Content-Length')
            if length is not None:
                if not re.fullmatch(r'[0-9]{1,12}', length) or not 24 <= int(length) <= MAX_BYTES:
                    raise _error('bilibili_media_size', '媒体流超过256 MiB或长度无效；未下载。')
                length = int(length)
            total = 0
            while True:
                if time.monotonic() >= deadline:
                    raise _error('bilibili_media_timeout', '媒体下载超过120秒，已停止。')
                chunk = response.read(min(256 * 1024, MAX_BYTES + 1 - total))
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_BYTES:
                    raise _error('bilibili_media_size', '媒体流超过256 MiB，已停止。')
                output.write(chunk)
            output.flush()
            if length is not None and total != length:
                raise _error('bilibili_media_incomplete', '媒体流未完整下载，未作为视频交付。')
    except urllib.error.HTTPError as error:
        code = error.code
        error.close()
        raise _error('bilibili_media_http', 'B站媒体下载失败（HTTP ' + str(code) + '）；未跟随重定向。') from None
    except ToolError as error:
        if error.code.startswith('bilibili_'):
            raise
        raise _error('bilibili_media_network', '媒体下载的公共IP校验或网络截止检查失败。') from None
    except (OSError, TimeoutError, urllib.error.URLError, http.client.HTTPException, ValueError):
        raise _error('bilibili_media_network', '媒体下载失败或超时；未自动重试。') from None


def _cache(root, key, identity):
    from native_tools import ToolError
    manifests = list(root.glob('mw-bilibili-' + key + '-*.json'))
    if len(manifests) > 128:
        raise _error('bilibili_media_cache', '该媒体缓存记录过多，请换一个输出目录。')
    for manifest in manifests:
        try:
            _checked_path(manifest)
            if not manifest.is_file() or manifest.stat().st_size > 8192:
                continue
            item = json.loads(manifest.read_text(encoding='utf-8'))
            if not isinstance(item, dict) or item.get('schema') != _CACHE_SCHEMA or item.get('identity') != identity:
                continue
            canonical = 'https://www.bilibili.com/video/' + identity['bvid'] + '?p=' + str(identity['part'])
            if (item.get('source_url') != canonical or any(item.get(k) != identity[k] for k in ('bvid', 'cid', 'part', 'kind'))
                    or not _number(item.get('duration')) or not isinstance(item.get('codec'), str)
                    or not re.fullmatch(r'avc1\.[0-9a-fA-F]{6}|mp4a\.[0-9a-fA-F]{1,2}(?:\.[0-9]{1,2})?', item['codec'])
                    or any(item.get(k) is not None and _number(item[k]) is None for k in ('width', 'height'))
                    or (identity['kind'] == 'video' and (type(item.get('actual_quality')) is not int
                        or item['actual_quality'] not in _QUALITIES or item['actual_quality'] > identity['quality']))
                    or (identity['kind'] == 'audio' and item.get('actual_quality') is not None)):
                continue
            filename = item.get('filename')
            if filename != manifest.with_suffix('.mp4').name:
                continue
            target = _checked_path(root / filename)
            if (not target.is_file() or type(item.get('bytes')) is not int or target.stat().st_size != item['bytes']
                    or not isinstance(item.get('sha256'), str) or not re.fullmatch('[a-f0-9]{64}', item['sha256'])):
                continue
            _mp4(target)
            if _hash(target) != item['sha256']:
                continue
            return target, item
        except (OSError, ValueError):
            continue
        except ToolError as error:
            if error.code == 'bilibili_media_container':
                continue
            raise
    return None


def _result(path, item, cache_hit):
    fields = ('source_url', 'bvid', 'cid', 'part', 'kind', 'bytes', 'sha256', 'actual_quality', 'width', 'height', 'codec', 'duration')
    return {**{key: item.get(key) for key in fields}, 'path': str(path), 'cache_hit': cache_hit,
            'content_type': 'downloaded_media_only',
            'note': '已保存单独视频流（不含音轨），可用video_frames抽帧；下载不等于已观看。' if item['kind'] == 'video'
                    else '已保存单独AAC音频流，可用于本地转写；下载不等于已听取或识别。'}


def fetch(native, args):
    import plugin_bilibili as bili
    import bilibili_auth
    from ai_platform.control.resources import OperationLock
    if getattr(native, 'mode', '') != 'full':
        raise _error('mode', 'B站媒体下载仅允许完全访问模式。')
    kind = args.get('kind', 'video')
    quality = args.get('quality', 480)
    if kind not in ('video', 'audio') or type(quality) is not int or quality not in _QUALITIES:
        raise _error('arguments', 'kind须为video/audio，quality须为360/480/720。')
    out = args.get('out_dir', str(Path(native.workspace) / 'work' / 'bilibili-media'))
    if not isinstance(out, str) or not out.strip():
        raise _error('arguments', 'out_dir须为非空目录路径。')
    _checked_path(Path(out) if Path(out).is_absolute() else Path(native.workspace) / out)
    root = _checked_path(native.path(out, write=True))
    cookie = bilibili_auth.get_cookie(native.data)
    info, link_part = bili._video(args.get('video'), cookie)
    part = bili._integer(args, 'part', link_part, 1, 10000)
    pages = info.get('pages') or []
    page = next((row for row in pages if isinstance(row, dict) and row.get('page') == part), None)
    bvid = info.get('bvid')
    if (page is None or type(page.get('cid')) is not int or page['cid'] <= 0
            or not isinstance(bvid, str) or not re.fullmatch(r'BV[A-Za-z0-9]{10}', bvid)):
        raise _error('bilibili_media_part', '视频没有有效的指定分P/CID，请先查看视频详情。')
    source = 'https://www.bilibili.com/video/' + bvid + '?p=' + str(part)
    identity = {'bvid': bvid, 'cid': page['cid'], 'part': part, 'kind': kind, 'quality': quality}
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:24]
    root.mkdir(parents=True, exist_ok=True)
    _checked_path(root)
    lock = OperationLock(lambda: _checked_path(root / ('.mw-bilibili-' + key + '.lock')))
    if not lock.acquire(blocking=False):
        raise _error('bilibili_media_busy', '同一媒体正在下载，请稍后重试。')
    created = []
    try:
        cached = _cache(root, key, identity)
        if cached:
            return _result(*cached, True)
        play = bili._api('/x/player/wbi/playurl', {'bvid': bvid, 'cid': page['cid'], 'qn': _QUALITIES[quality], 'fnval': 16, 'fnver': 0}, cookie, signed=True)
        if play.get('is_preview') or play.get('isPreview') or play.get('need_vip'):
            raise _error('bilibili_media_preview', '接口仅提供试看或需要额外权限，未作为完整媒体下载。')
        selected, url = _select(play, kind, quality)
        duration = _number((play.get('dash') or {}).get('duration'))
        expected_duration = _number(page.get('duration'))
        if not duration:
            raise _error('bilibili_media_duration', 'B站未提供有效媒体流时长，未下载无法核对范围的文件。')
        if duration is not None and expected_duration and abs(duration - expected_duration) > max(5, expected_duration * .03):
            raise _error('bilibili_media_duration', '媒体流与指定分P时长不符，可能是试看或匹配错误。')
        stem = 'mw-bilibili-' + key + '-' + uuid.uuid4().hex
        partial = _checked_path(native.path(str(root / (stem + '.partial')), write=True))
        target = _checked_path(native.path(str(root / (stem + '.mp4')), write=True))
        manifest = _checked_path(native.path(str(root / (stem + '.json')), write=True))
        with partial.open('xb') as output:
            created.append(partial)
            _network(url, output, source)
            os.fsync(output.fileno())
        size = _mp4(partial)
        digest = _hash(partial)
        # A unique destination is reserved without clobbering any existing file.
        with target.open('xb') as output:
            created.append(target)
            with partial.open('rb') as source_stream:
                while chunk := source_stream.read(1024 * 1024):
                    output.write(chunk)
            output.flush()
            os.fsync(output.fileno())
        partial.unlink()
        item = {'schema': _CACHE_SCHEMA, 'identity': identity, 'filename': target.name, 'source_url': source,
                **{k: identity[k] for k in ('bvid', 'cid', 'part', 'kind')}, 'bytes': size, 'sha256': digest,
                'actual_quality': {16: 360, 32: 480, 64: 720}.get(selected.get('id')) if kind == 'video' else None,
                'width': _number(selected.get('width')) if kind == 'video' else None,
                'height': _number(selected.get('height')) if kind == 'video' else None,
                'codec': str(selected.get('codecs'))[:80], 'duration': duration}
        with manifest.open('x', encoding='utf-8') as stream:
            created.append(manifest)
            json.dump(item, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        created.clear()
        return _result(target, item, False)
    finally:
        for path in created:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        lock.release()
