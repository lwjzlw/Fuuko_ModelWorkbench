"""Bind original WeChat images to snapshot rows by the image's declared content MD5."""
from datetime import datetime
import hashlib
import os
from pathlib import Path
import re
import shutil
import tempfile

from PIL import Image

from native_tools import ToolError
from ai_platform.control.resources import OperationLock
from wechat_history_view import HistoryViewError
from wechat_image_navigation import open_chat_image
from wechat_media_cache import CachedMedia, _identity, _image_suffix, _regular
from wechat_viewer_save import _Viewer, _wait, save_viewer_images


FORMATS = {'JPEG': '.jpg', 'PNG': '.png', 'GIF': '.gif', 'WEBP': '.webp'}
IMPORT_SUFFIXES = frozenset(FORMATS.values()) | {'.jpeg'}


def _entries(prepared, chat):
    for index, (item, asset) in enumerate(prepared):
        if item.get('category') == 'image' and item.get('chat', chat) == chat and (not asset or asset.kind != 'image'):
            yield index, item


def _digests(item):
    values = item.get('_image_digests') or ()
    if not isinstance(values, (tuple, list)):
        return ()
    return tuple(dict.fromkeys(s.lower() for s in values if isinstance(s, str) and re.fullmatch('[0-9a-fA-F]{32}', s)))


def _root(data_dir, account):
    if not account:
        return None
    key = hashlib.sha256(os.path.normcase(str(Path(account).absolute())).encode('utf-8')).hexdigest()
    base = Path(data_dir).absolute()
    root = base / 'wechat-media' / key
    if root.resolve() != root:
        raise ValueError('图片缓存目录包含重定向。')
    return root


def _inspect(directory, path, wanted):
    """Verify bytes and format on one file handle. Reject a replaced file."""
    if not _regular(directory, path):
        return None
    try:
        with path.open('rb') as source:
            identity = _identity(os.fstat(source.fileno()))
            if _image_suffix(source.read(12)) not in FORMATS.values():
                return None
            source.seek(0)
            digest = hashlib.file_digest(source, 'md5').hexdigest()
            if digest not in wanted:
                return None
            source.seek(0)
            with Image.open(source) as pic:
                suffix = FORMATS.get(pic.format)
                if not suffix or not 0 < pic.width * pic.height <= 100_000_000:
                    return None
                pic.verify()
            source.seek(0)
            with Image.open(source) as pic:
                pic.load()
            if _identity(os.fstat(source.fileno())) != identity:
                return None
        if _regular(directory, path) and _identity(path.stat()) == identity:
            return digest, CachedMedia(directory, path, 'image', suffix, identity)
    except (OSError, ValueError, SyntaxError, EOFError, Image.DecompressionBombError):
        pass
    return None


def _publish(root, digest, source):
    if root is None:
        return source  # A supplied standalone snapshot has no account identity.
    root.mkdir(parents=True, exist_ok=True)
    if root.resolve(strict=True) != root:
        raise ValueError('图片缓存目录包含重定向。')
    target = root / (digest + source.suffix)
    existing = _inspect(root, target, {digest})
    if existing:
        return existing[1]
    if target.is_symlink() or target.resolve() != target:
        raise ValueError('图片缓存文件包含重定向。')
    with tempfile.NamedTemporaryFile(dir=root, prefix='.image-', delete=False) as temporary:
        staged = Path(temporary.name)
    try:
        with source.path.open('rb') as incoming, staged.open('wb') as outgoing:
            if _identity(os.fstat(incoming.fileno())) != source.identity:
                return None
            shutil.copyfileobj(incoming, outgoing)
        verified = _inspect(root, staged, {digest})
        if not verified or verified[1].suffix != source.suffix:
            return None
        # Concurrent fetches must return the same still-live CachedMedia identity.
        with OperationLock(Path(tempfile.gettempdir()) / 'mw-wechat-image-publish.lock'):
            if target.resolve() != target:
                raise ValueError('图片缓存文件包含重定向。')
            existing = _inspect(root, target, {digest})
            if existing:
                return existing[1]
            os.replace(staged, target)
            return CachedMedia(root, target, 'image', source.suffix, verified[1].identity)
    finally:
        staged.unlink(missing_ok=True)


def _attach(prepared, entries, images):
    attached = 0
    for index, item in entries:
        asset = next((images[digest] for digest in _digests(item) if digest in images), None)
        if asset:
            item['text'] = '（图片）已校验原图'
            prepared[index] = (item, asset)
            attached += 1
    return attached


def bind_cached(data_dir, account, chat, prepared, image_dir=None):
    """Reuse verified cache; optionally import exact bytes from a directory's direct children."""
    entries = list(_entries(prepared, chat))
    stats = dict(cache_hits=0, imported=0, fetched=0, remaining=len(entries), reason='')
    if not entries:
        return stats
    try:
        root = _root(data_dir, account)
        wanted = {d for _, item in entries for d in _digests(item)}
        images = {}
        if root:
            for digest in wanted:
                for suffix in FORMATS.values():
                    found = _inspect(root, root / (digest + suffix), {digest})
                    if found and found[1].suffix == suffix:
                        images[digest] = found[1]
                        break
        stats['cache_hits'] = _attach(prepared, entries, images)
        entries = list(_entries(prepared, chat))
        wanted = {d for _, item in entries for d in _digests(item)}
        if image_dir is not None and wanted:
            directory = Path(image_dir).absolute()
            if directory.resolve(strict=True) != directory or not directory.is_dir():
                raise ValueError('提供的原图目录不是可直接读取的普通目录。')
            for path in directory.iterdir():
                if path.suffix.casefold() not in IMPORT_SUFFIXES:
                    continue
                found = _inspect(directory, path, wanted)
                if found:
                    digest, source = found
                    asset = _publish(root, digest, source)
                    if asset:
                        stats['imported'] += _attach(prepared, entries, {digest: asset})
                        entries = list(_entries(prepared, chat))
                        wanted = {d for _, item in entries for d in _digests(item)}
                        if not wanted:
                            break
    except OSError:
        stats['reason'] = '原图目录或缓存读写失败。'
    except (ValueError, RuntimeError) as exc:
        stats['reason'] = str(exc)
    stats['remaining'] = sum(1 for _ in _entries(prepared, chat))
    return stats


def _target_rows(prepared, chat):
    # Count all image rows, even ones already bound: the viewer names images to
    # one-second resolution and must never map an ambiguous second to one row.
    by_stamp = {}
    for index, (item, asset) in enumerate(prepared):
        if item.get('category') != 'image' or item.get('chat', chat) != chat or type(item.get('time')) is not int:
            continue
        try:
            stamp = datetime.fromtimestamp(item['time']).strftime('%Y%m%d%H%M%S')
        except (OSError, ValueError, OverflowError):
            continue
        by_stamp.setdefault(stamp, []).append((index, item, asset))
    targets = {}
    for stamp, rows in by_stamp.items():
        if len(rows) != 1:
            continue
        index, item, asset = rows[0]
        if not _digests(item) or type(item.get('local_id')) is not int or item['local_id'] <= 0:
            continue
        targets[stamp] = (index, item, asset)
    return targets


def _close_owned(native, viewer):
    hwnd, _ = viewer
    if native.viewer(hwnd) != viewer or not native.enabled(hwnd) or native.dialog(viewer):
        return False
    if not native.post(hwnd, 0x0010, 0, 0):  # WM_CLOSE to the verified viewer only.
        return False
    return bool(_wait(lambda: not native.visible(hwnd) or not native.matches(hwnd, '图片和视频'), 1.5))


def fetch_missing(data_dir, account, chat, title, prepared):
    """Open only a newly verified viewer and import its matching originals."""
    stats = bind_cached(data_dir, account, chat, prepared)
    if not stats['remaining'] or stats['reason']:
        return stats
    targets = _target_rows(prepared, chat)
    needed = [s for s, (_, _, a) in targets.items() if not a or a.kind != 'image']
    if not account or not needed:
        stats['reason'] = '没有账号信息，或缺少可唯一定位到秒且带原图校验值的消息。'
        return stats
    start = max(needed)
    # The native viewer advances only one picture at a time. Include verified
    # intervening rows, stopping as soon as the oldest requested item is reached.
    oldest = min(needed)
    stamps = sorted((s for s in targets if oldest <= s <= start), reverse=True)
    ids = {s: targets[s][1]['local_id'] for s in stamps}
    item = targets[start][1]
    lock = OperationLock(Path(tempfile.gettempdir()) / 'mw-wechat-history-navigation.lock')
    if not lock.acquire(blocking=False):
        stats['reason'] = '另一个工作台任务正在读取微信窗口。'
        return stats
    viewer = None
    reasons = []
    try:
        native = _Viewer()
        handle = open_chat_image(title, item['time'], item.get('sender_display') or None)
        viewer = native.viewer(handle)
        native.bound_viewer = viewer
        with tempfile.TemporaryDirectory(prefix='mw-wechat-images-') as folder:
            directory = Path(folder).resolve()
            root = _root(data_dir, account)
            def retain(record):
                stamp = record['timestamp']
                if stamp not in ids or record.get('suggested_local_id') != ids[stamp]:
                    return
                _, message, _ = targets[stamp]
                path = Path(record['path']).absolute()
                if path.parent != directory:
                    return
                found = _inspect(directory, path, _digests(message))
                if found:
                    digest, source = found
                    asset = _publish(root, digest, source)
                    if asset:
                        stats['fetched'] += _attach(prepared, list(_entries(prepared, chat)), {digest: asset})
            for offset in range(0, len(stamps), 200):
                batch = stamps[offset:offset+200]
                if offset:
                    native.previous(viewer)
                saved = save_viewer_images(directory, batch, limit=len(batch), expected_viewer=handle,
                                           expected_local_ids={s: ids[s] for s in batch}, on_saved=retain)
                if len(saved['items']) < len(batch):
                    reasons.append(saved['stop_reason'])
                    break
    except (HistoryViewError, ToolError, ValueError) as exc:
        reasons.append(str(exc))
    except OSError:
        reasons.append('读取微信窗口或保存原图失败。')
    finally:
        if viewer:
            try:
                if not _close_owned(native, viewer):
                    reasons.append('未能确认关闭本次打开的查看器。')
            except (HistoryViewError, OSError):
                reasons.append('查看器已切换，未能确认关闭。')
        lock.release()
    stats['remaining'] = sum(1 for _ in _entries(prepared, chat))
    if stats['remaining'] and not reasons:
        reasons.append('剩余图片缺少唯一匹配或未取得符合消息校验值的原图。')
    stats['reason'] = ' '.join(reasons)
    return stats
