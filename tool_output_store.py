"""Bounded, immutable command-output files addressed only by message/call IDs."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import stat
import uuid

MAX_OUTPUT_BYTES = 32 * 1024 * 1024
MAX_MESSAGE_BYTES = 128 * 1024 * 1024
_REF_KEYS = {'kind', 'message_id', 'call_id', 'source_sha256', 'total_chars', 'stored_bytes'}
_REPARSE = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400)


def _identities(message_id, call_id):
    if (not isinstance(message_id, str) or re.fullmatch(r'[0-9a-f]{32}', message_id) is None
            or not isinstance(call_id, str) or not 1 <= len(call_id) <= 300 or '\x00' in call_id):
        raise ValueError('外置命令输出的消息或调用标识无效。')


def _ordinary(info, *, directory=False):
    return (not stat.S_ISLNK(info.st_mode) and not getattr(info, 'st_file_attributes', 0) & _REPARSE
            and (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)))


def _same_file(left, right):
    return (left.st_dev, left.st_ino) == (right.st_dev, right.st_ino)


def _check_directory(path):
    # Inspect lexical ancestors; resolving a link first would hide it.
    for entry in reversed((path, *path.parents)):
        if not _ordinary(entry.lstat(), directory=True):
            raise ValueError('外置命令输出目录包含链接、重解析点或非目录，已拒绝。')


def _directory(data_dir, message_id, *, create):
    root = Path(os.path.abspath(data_dir))
    _check_directory(root)
    for name in ('tool-output', message_id):
        root = root / name
        if create:
            try:
                root.mkdir()
            except FileExistsError:
                pass
        _check_directory(root)
    return root


def _target(directory, call_id):
    return directory / (hashlib.sha256(call_id.encode('utf-8')).hexdigest() + '.txt')


def _read_bytes(path):
    _check_directory(path.parent)
    before = path.lstat()
    if not _ordinary(before) or before.st_size > MAX_OUTPUT_BYTES:
        raise ValueError('外置命令输出不是安全的限长普通文件。')
    descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0))
    with os.fdopen(descriptor, 'rb') as handle:
        opened = os.fstat(handle.fileno())
        if not _ordinary(opened) or not _same_file(before, opened):
            raise ValueError('外置命令输出在读取前发生变化。')
        raw = handle.read(MAX_OUTPUT_BYTES + 1)
        after = os.fstat(handle.fileno())
    _check_directory(path.parent)
    current = path.lstat()
    if (len(raw) > MAX_OUTPUT_BYTES or not _ordinary(current) or not _same_file(opened, current)
            or opened.st_size != after.st_size or opened.st_mtime_ns != after.st_mtime_ns):
        raise ValueError('外置命令输出在读取时发生变化。')
    return raw


def _remove_owned(path, owned):
    """Only remove this operation's own file; never remove a replaced pathname."""
    try:
        _check_directory(path.parent)
        current = path.lstat()
        if _ordinary(current) and _same_file(current, owned):
            path.unlink()
    except (OSError, ValueError):
        pass


@contextmanager
def _message_lock(directory):
    lock = directory / '.write-lock'
    descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    owned = os.fstat(descriptor)
    try:
        _check_directory(directory)
        yield
    finally:
        os.close(descriptor)
        _remove_owned(lock, owned)


def save_text(data_dir, message_id, call_id, text):
    """Publish one already-redacted UTF-8 source, without overwriting old output."""
    _identities(message_id, call_id)
    if not isinstance(text, str):
        raise ValueError('外置命令输出必须是脱敏文本。')
    raw = text.encode('utf-8')
    if not 0 < len(raw) <= MAX_OUTPUT_BYTES:
        raise ValueError('外置命令输出超过单条 32 MiB 上限，未完整保存。')
    ref = {'kind': 'command_output', 'message_id': message_id, 'call_id': call_id,
           'source_sha256': hashlib.sha256(raw).hexdigest(), 'total_chars': len(text), 'stored_bytes': len(raw)}
    ref['read_arguments'] = {'message_id': message_id, 'call_id': call_id, 'offset': 0,
                             'limit': 8000, 'expected_sha256': ref['source_sha256']}
    directory = _directory(data_dir, message_id, create=True)
    target = _target(directory, call_id)
    with _message_lock(directory):
        if target.exists() or target.is_symlink():
            if _read_bytes(target) != raw:
                raise ValueError('同一调用已保存不同的命令输出，未覆盖原记录。')
            return ref
        total = 0
        for child in directory.iterdir():
            if child.name == '.write-lock':
                continue
            info = child.lstat()
            if not _ordinary(info):
                raise ValueError('外置命令输出目录含非普通文件，未保存。')
            total += info.st_size
        if total + len(raw) > MAX_MESSAGE_BYTES:
            raise ValueError('本消息外置命令输出超过 128 MiB 上限，未完整保存。')
        temporary = directory / ('.new-' + uuid.uuid4().hex)
        descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, 'O_BINARY', 0), 0o600)
        owned = os.fstat(descriptor)
        try:
            with os.fdopen(descriptor, 'wb') as handle:
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
            _check_directory(directory)
            # link is atomic and refuses an existing destination on both Windows
            # and POSIX. Filesystems lacking hard links fail without a reference.
            os.link(temporary, target)
            if _read_bytes(target) != raw:
                raise ValueError('外置命令输出发布后的校验失败，未返回引用。')
        finally:
            _remove_owned(temporary, owned)
    return ref


def read_text(data_dir, message_id, call_id, ref):
    """Read an exact bound source; missing or modified artifacts never mean preview."""
    _identities(message_id, call_id)
    if (not isinstance(ref, dict) or not _REF_KEYS <= set(ref) or set(ref) - _REF_KEYS - {'read_arguments'}
            or ref.get('kind') != 'command_output'
            or ref.get('message_id') != message_id or ref.get('call_id') != call_id
            or not isinstance(ref.get('source_sha256'), str)
            or re.fullmatch(r'[0-9a-f]{64}', ref['source_sha256']) is None
            or type(ref.get('stored_bytes')) is not int or not 1 <= ref['stored_bytes'] <= MAX_OUTPUT_BYTES
            or type(ref.get('total_chars')) is not int or not 1 <= ref['total_chars'] <= ref['stored_bytes']):
        raise ValueError('外置命令输出引用无效或与当前来源不匹配。')
    directory = _directory(data_dir, message_id, create=False)
    raw = _read_bytes(_target(directory, call_id))
    if len(raw) != ref['stored_bytes'] or hashlib.sha256(raw).hexdigest() != ref['source_sha256']:
        raise ValueError('外置命令输出已变化，无法读取原始证据。')
    text = raw.decode('utf-8')
    if len(text) != ref['total_chars']:
        raise ValueError('外置命令输出字符长度与原始引用不一致。')
    return text
