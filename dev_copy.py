"""F1 development copies: a full run edits a private real-file copy, then the
host merges its changes back file by file (PARALLEL_EXECUTION.md 6.1-6.4).

Scope and limits (coordinated copy, not a sandbox):
- The copy separates ordinary file-tool paths and the default command cwd.
  A script that writes an absolute path into the original still reaches it.
- Excluded directories (work, .git, node_modules, caches ...) are not copied.
  Relative paths and explicit copy paths use the copy for both tools and
  commands. Only explicit original excluded paths use the shared original.
- The base is the exact bytes copied per file; there is no cross-file
  snapshot, so an outside editor changing files during copy is only caught
  later by the three-way check at merge time.
- Merge is per file: base == target -> apply; target == candidate -> already
  there; anything else is a conflict that stays in the copy. Overwritten or
  deleted originals are saved first under <copy root>/<id>/before/.
- A settled copy is removed only after its result is saved and a complete
  scan confirms no unique or excluded artifacts remain. Other copies stay.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import time
import uuid

EXCLUDED_DIRS = frozenset({'.git', '.hg', '.svn', 'node_modules', '__pycache__', '.venv', 'venv',
                           '.mypy_cache', '.pytest_cache', '.ruff_cache', '.tox', 'work'})
# Optional caller limits, not project-size policy. Ordinary files are never
# silently omitted because of their size.
MAX_FILES = None
MAX_BYTES = None
DISK_RESERVE_BYTES = 1024 * 1024 * 1024
COPY_CHUNK_BYTES = 1024 * 1024
PROGRESS_INTERVAL = 0.25
RECORD = 'devcopy.json'
MERGE_PROGRESS = 'merge-progress.jsonl'
CREDENTIAL_DIRS = frozenset({'.ssh', '.aws', '.azure', '.kube', '.gnupg', '.private', 'credentials', 'secrets',
                             'gcloud', '.codex', '.kimi', '.kimi-code'})
CREDENTIAL_FILES = frozenset({'auth.json', 'credentials.json', 'credentials.toml', '.npmrc', '.pypirc',
                              'id_rsa', 'id_ed25519', 'id_ecdsa'})
CREDENTIAL_SUFFIXES = ('.dpapi', '.pem', '.key', '.pfx', '.p12', '.kdbx')
ENV_TEMPLATES = frozenset({'.env.example', '.env.sample', '.env.template', '.env.defaults'})


class DevCopyError(ValueError):
    pass


class DevCopyCancelled(DevCopyError):
    """Creation stopped before a model was started."""


class DevCopyCapacityError(DevCopyError):
    """An explicit caller limit or the available disk budget was exceeded."""


class MergeProgressError(DevCopyError):
    """Stop applying files when the independent write-ahead record cannot save."""


def copies_root(data_dir):
    """Sibling of the data directory: outside managed data, outside app scans."""
    data = Path(os.path.abspath(data_dir))
    return data.parent / (data.name + '-devcopies')


def _norm(path):
    return os.path.normcase(os.path.abspath(str(path)))


def _within(path, root):
    path, root = _norm(path), _norm(root).rstrip('\\/')
    return path == root or path.startswith(root + os.sep)


def _relative(path, root):
    return Path(os.path.relpath(os.path.abspath(str(path)), os.path.abspath(str(root))))


def _excluded(rel):
    """Omitted from the initial snapshot and automatic merge. Explicit
    original paths remain available; newly created copy artifacts stay in
    the copy. Credential-looking files are never duplicated by the host."""
    parts = [part.lower() for part in rel.parts]
    if not parts:
        return False
    if parts[0] in EXCLUDED_DIRS or '__pycache__' in parts or set(parts) & CREDENTIAL_DIRS:
        return True
    name = parts[-1]
    if name in CREDENTIAL_FILES or name.endswith(CREDENTIAL_SUFFIXES):
        return True
    return name == '.env' or (name.startswith('.env.') and name not in ENV_TEMPLATES)


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _file_digest(path, *, expected_identity=None, cancelled=None):
    try:
        digest = hashlib.sha256()
        with Path(path).open('rb') as stream:
            if expected_identity is not None:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != expected_identity:
                    raise DevCopyError('汇入暂存文件身份已变化。')
            for block in iter(lambda: stream.read(COPY_CHUNK_BYTES), b''):
                _check_cancelled(cancelled)
                digest.update(block)
        if expected_identity is not None:
            info = Path(path).stat(follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != expected_identity:
                raise DevCopyError('汇入暂存文件身份已变化。')
        return digest.hexdigest()
    except FileNotFoundError:
        return None


def _check_cancelled(cancelled):
    if cancelled and cancelled():
        raise DevCopyCancelled('开发副本操作已取消。')


class _CopyProgress:
    def __init__(self, callback):
        self.callback, self.phase, self.last = callback, None, 0.0

    def emit(self, phase, files, size, planned_files=0, planned_bytes=0, *, force=False):
        now = time.monotonic()
        if self.callback and (force or phase != self.phase or now - self.last >= PROGRESS_INTERVAL):
            self.callback({'phase': phase, 'files': files, 'bytes': size,
                           'planned_files': planned_files, 'planned_bytes': planned_bytes})
            self.last = now
        self.phase = phase


def _disk_free(path):
    # The copy root normally does not exist until the first copy is made.
    ancestor = Path(path)
    while not ancestor.exists():
        if ancestor.parent == ancestor:
            raise DevCopyError('无法查询开发副本所在磁盘。')
        ancestor = ancestor.parent
    return shutil.disk_usage(ancestor).free


class _CopySpace:
    """Budget both the copy and one potential merge preimage, plus headroom.

    Refresh disk state periodically; debit every written block in between.
    This is a preflight/ongoing check, not an OS-level disk reservation.
    Concurrent disk consumers can still cause an ordinary I/O failure.
    """
    def __init__(self, root, planned):
        self.root = root
        self.free = self.initial_free = _disk_free(root)
        self.at_written, self.at_time = 0, time.monotonic()
        self.check(planned, 0)

    def check(self, projected, written, *, refresh=False):
        now = time.monotonic()
        if refresh or now - self.at_time >= 0.5 or written - self.at_written >= 64 * 1024 * 1024:
            self.free, self.at_written, self.at_time = _disk_free(self.root), written, now
        available = self.free - (written - self.at_written)
        required = DISK_RESERVE_BYTES + 2 * projected - written
        if available < required:
            raise DevCopyCapacityError('开发副本磁盘空间不足：当前可用 '+str(max(0, available))
                +' 字节，需要 '+str(required)+' 字节（副本及潜在汇入前态，另预留 '
                +str(DISK_RESERVE_BYTES)+' 字节）。')
        return available


def _stream_copy(origin, destination, *, before_write=None, after_write=None, created=None):
    """Create an exclusive real file and hash precisely the bytes written."""
    digest, size, owned = hashlib.sha256(), 0, None
    try:
        with Path(origin).open('rb') as source, Path(destination).open('xb') as target:
            info = os.fstat(target.fileno())
            owned = (info.st_dev, info.st_ino)
            if created:
                created(owned)
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise DevCopyError('复制来源已不是普通文件：'+str(origin))
            while True:
                block = source.read(COPY_CHUNK_BYTES)
                if not block:
                    break
                if before_write:
                    before_write(len(block))
                target.write(block)
                digest.update(block)
                size += len(block)
                if after_write:
                    after_write(len(block))
    except Exception:
        if owned:
            _unlink_owned(destination, owned)
        raise
    return digest.hexdigest(), size


def _unlink_owned(path, identity):
    """A failed staging operation cannot delete a preexisting/replaced file."""
    try:
        info = Path(path).stat(follow_symlinks=False)
        if stat.S_ISREG(info.st_mode) and (info.st_dev, info.st_ino) == identity:
            Path(path).unlink()
    except OSError:
        pass  # retain a staging artifact when cleanup cannot be confirmed


def _is_link(path):
    return Path(path).is_symlink() or (os.name == 'nt' and os.path.isjunction(path))


def _directory_identity(path):
    """A replaced root is not the directory against which the base was made."""
    path = Path(path)
    try:
        info = path.stat(follow_symlinks=False)
        if _is_link(path) or not stat.S_ISDIR(info.st_mode):
            raise DevCopyError('目录已不是普通目录：'+str(path))
        return {'resolved': _norm(path.resolve(strict=True)), 'device': info.st_dev, 'inode': info.st_ino}
    except OSError as error:
        raise DevCopyError('无法确认目录身份：'+str(path)+'（'+type(error).__name__+'）') from None


def _verify_root(path, expected):
    if not expected or _directory_identity(path) != expected:
        raise DevCopyError('目录身份缺失或已变化，保留副本，未自动汇入：'+str(path))


def _checked_path(root, key):
    """Reject a changed parent/leaf link before reading or mutating a path."""
    rel = Path(key)
    if rel.is_absolute() or '..' in rel.parts:
        raise DevCopyError('副本记录包含无效路径。')
    destination = Path(root) / rel
    cursor = Path(root)
    for part in rel.parts:
        cursor = cursor / part
        if _is_link(cursor):
            raise DevCopyError('路径包含符号链接或目录联接：'+str(cursor))
        if cursor != destination and cursor.exists() and not cursor.is_dir():
            raise DevCopyError('路径父级不是目录：'+str(cursor))
    if not _within(destination.resolve(strict=False), Path(root).resolve(strict=True)):
        raise DevCopyError('路径已移出原目录：'+str(destination))
    return destination


def _under_key(key, prefix):
    key, prefix = (os.path.normcase(value).replace('\\', '/') for value in (key, prefix))
    return prefix == '.' or key == prefix or key.startswith(prefix.rstrip('/') + '/')


def _plain_entries(root, *, report_excluded=False, cancelled=None, tick=None):
    """Ordinary files under root, skipping excluded names and any link/junction."""
    stack = [Path(root)]
    while stack:
        _check_cancelled(cancelled)
        folder = stack.pop()
        try:
            with os.scandir(folder) as iterator:
                entries = []
                for entry in iterator:
                    _check_cancelled(cancelled)
                    if tick:
                        tick()
                    entries.append(entry)
        except OSError:
            yield _relative(folder, root), 'unreadable'
            continue
        for entry in entries:
            _check_cancelled(cancelled)
            if tick:
                tick()
            path = Path(entry.path)
            rel = _relative(path, root)
            if _excluded(rel):
                if report_excluded:
                    yield rel, 'excluded'
                continue
            try:
                if entry.is_symlink() or (os.name == 'nt' and entry.is_dir(follow_symlinks=False)
                                          and os.path.isjunction(entry.path)):
                    yield rel, 'link'
                    continue
                if entry.is_dir(follow_symlinks=False):
                    stack.append(path)
                elif entry.is_file(follow_symlinks=False):
                    yield rel, 'file'
                else:
                    yield rel, 'unsupported'
            except OSError:
                yield rel, 'unreadable'


def map_path(value, *, copy, origins, shared_root):
    """Map a path aimed at an original project root into the copy.

    Explicit copy paths always stay in the copy. Excluded paths aimed
    explicitly at an origin keep that exact origin (including a parent's
    retained artifacts), matching shell absolute paths. Paths outside
    every known root are returned unchanged.
    """
    text = os.path.abspath(str(value))
    if _within(text, copy):
        return Path(text)
    for root in origins:
        if root and _within(text, root):
            rel = _relative(text, root)
            if str(rel) == '.':
                return Path(copy)
            if _excluded(rel):
                return Path(text)
            return Path(copy) / rel
    return Path(text)


def narrowed_plan(plan, scope):
    """Copy plan limited to the deepest folder holding every ``scope`` path.

    Used when the whole working tree exceeds the copy limits (for example a
    workspace that is a folder of many projects). Every origin, the shared
    root and the merge target move down by the same relative folder, so the
    mapping and the merge keep pointing at matching locations. Returns None
    when the scope is missing, leaves the source, touches excluded folders,
    or has no common folder below the source root.
    """
    if not isinstance(scope, (list, tuple)) or not scope:
        return None
    source = os.path.abspath(plan['source'])
    common = None
    for item in scope:
        if not isinstance(item, str) or not item.strip():
            return None
        path = Path(item.strip())
        if not path.is_absolute():
            path = Path(source) / path
        mapped = os.path.abspath(str(map_path(path, copy=source, origins=list(plan.get('origins') or []),
                                              shared_root=plan.get('shared_root') or source)))
        if not _within(mapped, source):
            return None
        rel = _relative(mapped, source)
        if str(rel) == '.' or _excluded(rel):
            return None
        parts = rel.parts if Path(mapped).is_dir() else rel.parts[:-1]
        if common is None:
            common = list(parts)
        else:
            size = 0
            while size < min(len(common), len(parts)) and os.path.normcase(common[size]) == os.path.normcase(parts[size]):
                size += 1
            common = common[:size]
        if not common:
            return None
    rel = Path(*common)
    down = lambda root: str(Path(os.path.abspath(root)) / rel)
    return {**plan, 'source': down(source), 'origins': [down(item) for item in plan.get('origins') or []],
            'shared_root': down(plan.get('shared_root') or source), 'target': down(plan.get('target') or source),
            'narrowed_from': source, 'narrowed': rel.as_posix()}


class DevCopies:
    def __init__(self, data_dir, *, max_files=MAX_FILES, max_bytes=MAX_BYTES):
        for value in (max_files, max_bytes):
            if value is not None and (type(value) is not int or value < 0):
                raise DevCopyError('开发副本显式上限必须是非负整数或 None。')
        self.root = copies_root(data_dir)
        self.data = Path(os.path.abspath(data_dir))
        self.max_files, self.max_bytes = max_files, max_bytes

    def _record_path(self, identity):
        return self.root / identity / RECORD

    def get(self, identity):
        return json.loads(self._record_path(identity).read_text(encoding='utf-8'))

    def _save(self, record):
        target = self._record_path(record['id'])
        temporary = target.with_suffix('.tmp')
        temporary.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding='utf-8')
        os.replace(temporary, target)

    def _save_progress(self, record, progress):
        target = self.root / record['id'] / MERGE_PROGRESS
        change = progress['inflight'] or progress['applied'][-1]
        event = {'version': 1, 'id': record['id'], 'state': 'intent' if progress['inflight'] else 'applied',
                 'change': change}
        try:
            # Fixed-size events avoid rewriting all prior paths for every file.
            # A torn final line is uncertainty, never permission to replay it.
            with target.open('a', encoding='utf-8', newline='\n') as stream:
                stream.write(json.dumps(event, ensure_ascii=False, separators=(',', ':'))+'\n')
                stream.flush()
                os.fsync(stream.fileno())
        except OSError as error:
            raise MergeProgressError('汇入写入账无法保存：'+type(error).__name__) from error

    def _read_progress(self, record):
        target = self.root / record['id'] / MERGE_PROGRESS
        try:
            text = target.read_text(encoding='utf-8')
        except FileNotFoundError:
            return None
        if not text or not text.endswith('\n'):
            raise DevCopyError('汇入写入账格式无效，不能确认原目录写入状态。')
        progress = {'version': 1, 'id': record['id'], 'applied': [], 'inflight': None}
        for line in text.splitlines():
            event = json.loads(line)
            change = event.get('change') if isinstance(event, dict) else None
            if (not isinstance(event, dict) or event.get('id') != record['id'] or event.get('version') != 1
                    or event.get('state') not in ('intent', 'applied') or not isinstance(change, dict)
                    or not isinstance(change.get('path'), str) or change.get('op') not in ('add', 'modify', 'delete')):
                raise DevCopyError('汇入写入账格式无效，不能确认原目录写入状态。')
            if event['state'] == 'intent':
                if progress['inflight'] is not None:
                    raise DevCopyError('汇入写入账含未结算写入，不能自动重放。')
                progress['inflight'] = change
            else:
                pending = progress['inflight']
                if pending is None or any(pending.get(k) != change[k] for k in ('path', 'op')):
                    raise DevCopyError('汇入写入账顺序不符，不能确认原目录写入状态。')
                progress['applied'].append({'path': change['path'], 'op': change['op']})
                progress['inflight'] = None
        return progress

    def _check_limits(self, files, size):
        if self.max_files is not None and files > self.max_files:
            raise DevCopyCapacityError('项目超过调用方指定的开发副本文件上限：'+str(self.max_files)+'。')
        if self.max_bytes is not None and size > self.max_bytes:
            raise DevCopyCapacityError('项目超过调用方指定的开发副本字节上限：'+str(self.max_bytes)+'。')

    def _remove_incomplete(self, home, root_identity, home_identity):
        """Only this invocation's newly-created home may be removed."""
        _verify_root(self.root, root_identity)
        _verify_root(home, home_identity)
        if home.parent != self.root or home.resolve().parent != self.root.resolve():
            raise DevCopyError('半成品目录已移出独立副本根，已保留待核对：'+str(home))
        shutil.rmtree(home)

    def create(self, source, *, owner_run, reason, shared_root=None, target=None,
               cancelled=None, progress=None):
        """Plan and stream a private copy. Limits are explicit caller options;
        default capacity comes from free disk (copy + preimage + 1 GiB).

        ``cancelled()`` returns bool; ``progress(event)`` receives throttled
        scan/plan/copy/complete events with files/bytes/planned_files/planned_bytes.
        No model may start until this returns a durable complete record.
        """
        _check_cancelled(cancelled)
        source = Path(os.path.abspath(source))
        source_identity = _directory_identity(source)
        target = Path(os.path.abspath(target or source))
        target_identity = _directory_identity(target)
        # A child may copy its parent's copy (source inside root); the copy
        # root itself must not sit inside the project being copied.
        if _within(self.root, source):
            raise DevCopyError('副本目录位于项目内部，无法为该项目创建开发副本。')
        started = time.monotonic()
        events = _CopyProgress(progress)
        files, total, skipped = [], 0, []
        events.emit('scan', 0, 0)
        try:
            tick = lambda: events.emit('scan', len(files), total)
            for rel, kind in _plain_entries(source, cancelled=cancelled, tick=tick):
                if kind != 'file':
                    skipped.append({'path': str(rel), 'reason': kind})
                    continue
                info = _checked_path(source, rel).stat(follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode):
                    raise DevCopyError('来源已不是普通文件：'+str(rel))
                files.append((rel, info.st_size))
                total += info.st_size
                self._check_limits(len(files), total)
                tick()
            if skipped:
                raise DevCopyError('项目内含链接或无法完整读取的路径（'
                    +'、'.join(item['path'] for item in skipped[:5])+'），未创建副本。')
            _check_cancelled(cancelled)
            space = _CopySpace(self.root, total)
            events.emit('plan', len(files), total, len(files), total)
            _check_cancelled(cancelled)
        except OSError as error:
            raise DevCopyError('扫描项目或查询磁盘失败：'+type(error).__name__) from error
        identity = time.strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:6]
        home = self.root / identity
        copy = home / source.name
        manifest, written, remaining = {}, 0, total
        home_identity = root_identity = None
        try:
            _check_cancelled(cancelled)
            self.root.mkdir(parents=True, exist_ok=True)
            root_identity = _directory_identity(self.root)
            home.mkdir()  # exclusive: never adopt or remove a preexisting home
            home_identity = _directory_identity(home)
            copy.mkdir()
            copy_identity = _directory_identity(copy)
            events.emit('copy', 0, 0, len(files), total)
            for rel, planned_size in files:
                _check_cancelled(cancelled)
                _verify_root(source, source_identity)
                origin, destination = _checked_path(source, rel), copy / rel
                destination.parent.mkdir(parents=True, exist_ok=True)
                remaining -= planned_size
                file_written = 0
                def before_write(size):
                    _check_cancelled(cancelled)
                    projected = written - file_written + max(planned_size, file_written + size) + remaining
                    self._check_limits(len(files), written + size)
                    space.check(projected, written)
                def after_write(size):
                    nonlocal written, file_written
                    written += size
                    file_written += size
                    events.emit('copy', len(manifest), written, len(files), total)
                digest, _ = _stream_copy(origin, destination, before_write=before_write, after_write=after_write)
                try:
                    shutil.copystat(origin, destination)
                except OSError:
                    pass
                manifest[rel.as_posix()] = digest
                events.emit('copy', len(manifest), written, len(files), total)
            _check_cancelled(cancelled)
            _verify_root(source, source_identity)
            _verify_root(target, target_identity)
            _verify_root(copy, copy_identity)
            available = space.check(written, written, refresh=True)
            record = {'id': identity, 'source': str(source), 'copy': str(copy),
                  'target': str(target), 'target_identity': target_identity,
                  'copy_identity': copy_identity,
                  'shared_root': str(Path(os.path.abspath(shared_root or source))),
                  'owner_run': owner_run, 'reason': reason, 'status': 'active', 'merge_journal_version': 1,
                  'created_at': time.strftime('%Y-%m-%dT%H:%M:%S'), 'files': len(manifest), 'bytes': written,
                  'planned_files': len(files), 'planned_bytes': total,
                  'budget': {'mode': 'available_disk', 'reserve_bytes': DISK_RESERVE_BYTES,
                             'required_free_bytes_at_plan': 2 * total + DISK_RESERVE_BYTES,
                             'free_bytes_at_plan': space.initial_free, 'free_bytes_at_complete': available,
                             'max_files': self.max_files, 'max_bytes': self.max_bytes},
                  'copy_seconds': round(time.monotonic() - started, 3), 'skipped': skipped[:200],
                  'excluded_dirs': sorted(EXCLUDED_DIRS), 'base': manifest, 'merge': None}
            self._save(record)
            events.emit('complete', len(manifest), written, len(files), total, force=True)
        except Exception as error:
            # No worker has received this copy. Cleanup must not follow a root
            # replacement or touch a preexisting/other invocation's home.
            retained_path = None
            if home_identity:
                try:
                    self._remove_incomplete(home, root_identity, home_identity)
                except (OSError, DevCopyError) as cleanup_error:
                    retained_path = str(home)
                    error.add_note('半成品清理失败：'+type(cleanup_error).__name__)
            if isinstance(error, OSError) or retained_path:
                message = '复制项目文件失败：'+type(error).__name__ if isinstance(error, OSError) else str(error)
                if retained_path:
                    message += '；半成品未清理，请核对 '+retained_path
                error_type = type(error) if isinstance(error, DevCopyError) else DevCopyError
                failure = error_type(message)
                if retained_path:
                    failure.retained_path = retained_path
                raise failure from error
            raise
        return record

    def changes(self, record):
        """Candidate changes in the copy relative to its base."""
        copy, base = Path(record['copy']), record['base']
        _verify_root(copy, record.get('copy_identity'))
        seen, changes, unknown = set(), [], []
        for rel, kind in _plain_entries(copy):
            key = rel.as_posix()
            if kind != 'file':
                changes.append({'path': key, 'op': 'unsupported', 'reason': kind})
                unknown.append(key)
                continue
            seen.add(key)
            try:
                digest = _file_digest(_checked_path(copy, rel))
                if digest is None:
                    raise FileNotFoundError(str(rel))
            except (OSError, DevCopyError):
                changes.append({'path': key, 'op': 'unsupported', 'reason': 'unreadable'})
                unknown.append(key)
                continue
            if key not in base:
                changes.append({'path': key, 'op': 'add', 'base': None, 'candidate': digest})
            elif digest != base[key]:
                changes.append({'path': key, 'op': 'modify', 'base': base[key], 'candidate': digest})
        for key, digest in base.items():
            if key not in seen and not any(_under_key(key, prefix) for prefix in unknown):
                changes.append({'path': key, 'op': 'delete', 'base': digest, 'candidate': None})
        return sorted(changes, key=lambda item: item['path'])

    def _cleanup_inventory(self, record, changes):
        """Return paths whose contents were not proven redundant by this merge."""
        copy = Path(record['copy'])
        expected = dict(record['base'])
        for change in changes:
            if change['op'] == 'delete':
                expected.pop(change['path'], None)
            elif change['op'] in ('add', 'modify'):
                expected[change['path']] = change['candidate']
        retained, seen = [], set()
        try:
            _verify_root(copy, record.get('copy_identity'))
            for rel, kind in _plain_entries(copy, report_excluded=True):
                key = rel.as_posix()
                seen.add(key)
                if kind != 'file':
                    retained.append(key)
                elif key not in expected or _file_digest(_checked_path(copy, rel)) != expected[key]:
                    retained.append(key)
            retained.extend(key for key in expected if key not in seen)
        except (OSError, DevCopyError):
            retained.append('.')
        return sorted(set(retained))

    def merge(self, identity, *, lock=None, cancelled=None):
        """Apply candidate changes to the target. Returns the saved merge report.

        ``lock`` is an acquired-on-entry context (the managed write lock) so the
        three-way check and the replace of each file cannot interleave with
        another workbench write.
        """
        record = self.get(identity)
        if record['status'] != 'active':
            raise DevCopyError('副本已结算（'+record['status']+'），不再重复汇入。')
        copy, target, home = Path(record['copy']), Path(record['target']), self.root / identity
        report = {'applied': [], 'already': [], 'conflicts': [], 'unsupported': [], 'before_dir': str(home / 'before')}
        changes = self.changes(record)
        context = lock if lock is not None else _NullLock()
        with context:
            _verify_root(copy, record.get('copy_identity'))
            _verify_root(target, record.get('target_identity'))
            progress = self._read_progress(record)
            if progress and progress.get('inflight') is not None:
                raise DevCopyError('上次汇入有未确认的写入；保留副本与写入账，不自动重放，请先核对原目录。')
            progress = progress or {'version': 1, 'id': identity, 'applied': [], 'inflight': None}
            report['applied'] = list(progress['applied'])
            was_cancelled = bool(cancelled and cancelled())
            for change in changes:
                if was_cancelled or (cancelled and cancelled()):
                    was_cancelled = True
                    break
                key = change['path']
                if change['op'] == 'unsupported':
                    report['unsupported'].append(key)
                    continue
                try:
                    _verify_root(target, record.get('target_identity'))
                    destination = _checked_path(target, key)
                    current = _file_digest(destination) if destination.is_file() else (
                        'not-a-file' if destination.exists() else None)
                except (OSError, DevCopyError) as error:
                    report['conflicts'].append({'path': key, 'op': change['op'],
                                                'reason': 'target_unavailable:' + type(error).__name__})
                    continue
                if current == change['candidate']:
                    report['already'].append(key)
                    continue
                if current != change['base']:
                    report['conflicts'].append({'path': key, 'op': change['op'],
                                                'reason': 'target_changed' if change['base'] else 'target_exists'})
                    continue
                temporary, temporary_identity = None, None
                try:
                    _verify_root(copy, record.get('copy_identity'))
                    candidate = _checked_path(copy, key)
                    if change['op'] == 'delete':
                        try:
                            candidate.lstat()
                        except FileNotFoundError:
                            pass
                        else:
                            report['conflicts'].append({'path': key, 'op': change['op'], 'reason': 'copy_changed'})
                            continue
                    else:
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        _checked_path(target, key)
                        temporary = destination.with_name(destination.name + '.devcopy-' + uuid.uuid4().hex)
                        def stage_created(identity):
                            nonlocal temporary_identity
                            temporary_identity = identity
                        staged_digest, _ = _stream_copy(candidate, temporary, created=stage_created,
                            before_write=lambda size: _check_cancelled(cancelled))
                        if staged_digest != change['candidate']:
                            report['conflicts'].append({'path': key, 'op': change['op'], 'reason': 'copy_changed'})
                            continue
                        try:
                            shutil.copystat(candidate, temporary)
                        except OSError:
                            pass
                    if cancelled and cancelled():
                        was_cancelled = True
                        break
                    # Staging a large candidate can take seconds. The managed
                    # lock does not stop external editors, so recheck afterwards.
                    _verify_root(target, record.get('target_identity'))
                    destination = _checked_path(target, key)
                    latest = _file_digest(destination)
                    if latest == change['candidate']:
                        report['already'].append(key)
                        continue
                    if latest != current:
                        report['conflicts'].append({'path': key, 'op': change['op'], 'reason': 'target_changed'})
                        continue
                    if current is not None:
                        saved = _checked_path(home, Path('before') / key)
                        saved.parent.mkdir(parents=True, exist_ok=True)
                        if not saved.exists():
                            before_stage = saved.with_name(saved.name + '.devcopy-' + uuid.uuid4().hex)
                            before_identity = None
                            def before_created(identity):
                                nonlocal before_identity
                                before_identity = identity
                            try:
                                saved_digest, _ = _stream_copy(destination, before_stage, created=before_created,
                                    before_write=lambda size: _check_cancelled(cancelled))
                                if saved_digest != current or _file_digest(before_stage,
                                        expected_identity=before_identity, cancelled=cancelled) != current:
                                    report['conflicts'].append({'path': key, 'op': change['op'], 'reason': 'target_changed'})
                                    continue
                                try:
                                    shutil.copystat(destination, before_stage)
                                except OSError:
                                    pass
                                _check_cancelled(cancelled)
                                os.replace(before_stage, saved)
                            finally:
                                if before_identity is not None:
                                    _unlink_owned(before_stage, before_identity)
                        else:
                            saved_digest = _file_digest(saved)
                        if saved_digest != current:
                            report['conflicts'].append({'path': key, 'op': change['op'], 'reason': 'target_changed'})
                            continue
                    if temporary is not None and _file_digest(temporary,
                            expected_identity=temporary_identity, cancelled=cancelled) != change['candidate']:
                        report['conflicts'].append({'path': key, 'op': change['op'], 'reason': 'staging_changed'})
                        continue
                    _verify_root(target, record.get('target_identity'))
                    if _file_digest(_checked_path(target, key), cancelled=cancelled) != current:
                        report['conflicts'].append({'path': key, 'op': change['op'], 'reason': 'target_changed'})
                        continue
                    _check_cancelled(cancelled)
                    progress['inflight'] = {key: change[key] for key in ('path', 'op', 'base', 'candidate')}
                    self._save_progress(record, progress)
                    if change['op'] == 'delete':
                        destination.unlink()
                    else:
                        _checked_path(target, key)
                        os.replace(temporary, destination)
                    report['applied'].append({'path': key, 'op': change['op']})
                    progress['applied'] = list(report['applied'])
                    progress['inflight'] = None
                    self._save_progress(record, progress)
                except MergeProgressError:
                    raise
                except DevCopyCancelled:
                    was_cancelled = True
                    break
                except (OSError, DevCopyError) as error:
                    report['conflicts'].append({'path': key, 'op': change['op'], 'reason': 'io:' + type(error).__name__})
                    # A write may have failed after reaching the target. Leave
                    # its durable intention unresolved; never attempt another
                    # file or erase that uncertainty with a later intention.
                    if progress.get('inflight') is not None:
                        raise MergeProgressError('原目录写入未能确认；已保留写入账，请先核对。') from error
                finally:
                    if temporary is not None and temporary_identity is not None:
                        _unlink_owned(temporary, temporary_identity)
        was_cancelled = was_cancelled or bool(cancelled and cancelled())
        if was_cancelled:
            record['status'] = 'kept'
            report['not_merged'] = '任务已取消；已汇入的文件见记录，其余改动保留在副本中'
        elif not changes:
            record['status'] = 'clean'
        else:
            record['status'] = 'conflict' if report['conflicts'] or report['unsupported'] else 'merged'
        record['merge'] = {**report, 'merged_at': time.strftime('%Y-%m-%dT%H:%M:%S')}
        record['merge']['application_state'] = ('partial' if was_cancelled or report['conflicts'] or report['unsupported']
                                                else 'applied') if report['applied'] else 'not_applied'
        may_cleanup = record['status'] in ('clean', 'merged')
        retained = self._cleanup_inventory(record, changes) if may_cleanup else []
        record['merge']['retained'] = retained
        record['copy_removed'] = False
        # Never remove the recovery source while the durable record is active.
        self._save(record)
        if may_cleanup and not retained:
            # Recheck after saving too: a late output must stay visible even
            # when it appeared while the terminal record was being persisted.
            late_retained = self._cleanup_inventory(record, changes)
            if late_retained:
                record['merge']['retained'] = late_retained
            else:
                shutil.rmtree(copy, ignore_errors=True)
                record['copy_removed'] = not copy.exists()
            try:
                self._save(record)
            except OSError:
                # The saved terminal state already prevents a destructive retry.
                record['cleanup_note'] = '汇入状态已保存，清理状态未能更新。'
        return record

    def abandon(self, identity, reason):
        """Keep the copy (unique evidence) but mark it not merged."""
        record = self.get(identity)
        if record['status'] == 'active':
            applied, uncertain = [], []
            try:
                progress = self._read_progress(record)
                if progress:
                    applied = list(progress['applied'])
                    if progress.get('inflight') is not None:
                        uncertain = [progress['inflight']['path']]
                elif record.get('merge_journal_version') != 1:
                    uncertain = ['旧副本缺少写入账']
            except (OSError, ValueError):
                uncertain = ['写入账无法读取或格式无效']
            record['status'] = 'kept'
            record['merge'] = {'not_merged': reason, 'at': time.strftime('%Y-%m-%dT%H:%M:%S'),
                'applied': applied, 'uncertain': uncertain,
                'application_state': 'unknown' if uncertain else 'partial' if applied else 'not_applied',
                'before_dir': str(self.root / identity / 'before'),
                'journal_path': str(self.root / identity / MERGE_PROGRESS)}
            try:
                self._save(record)
            except OSError:
                # The independent write-ahead record can still reconstruct
                # known/uncertain writes after restart. Report the save failure.
                record['settlement_persisted'] = False
        return record

    def list(self):
        rows = []
        if not self.root.is_dir():
            return rows
        for folder in sorted(self.root.iterdir()):
            try:
                record = self.get(folder.name)
            except (OSError, ValueError):
                continue
            rows.append({k: record.get(k) for k in ('id', 'source', 'copy', 'target', 'status', 'reason',
                                                     'owner_run', 'created_at', 'files', 'bytes')})
        return rows


class _NullLock:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def summary(record):
    """Short Chinese report for the run's final answer and the parent."""
    merge = record.get('merge') or {}
    copy = record['copy']
    if record['status'] == 'kept':
        applied_count = len(merge.get('applied', []))
        prefix = ('开发副本汇入状态未确认，已记录 '+str(applied_count)+' 个文件写入'
                  if merge.get('application_state') == 'unknown' else
                  '开发副本已有 '+str(applied_count)+' 个文件汇入' if applied_count else '开发副本未汇入')
        note = prefix+'（'+str(merge.get('not_merged', ''))+'），其余改动保留在 '+copy+'。'
        if record.get('settlement_persisted') is False:
            note += '结算记录未落盘，继续前须核对原目录和写入账 '+merge.get('journal_path', '')+'。'
        return note
    applied, already, conflicts = merge.get('applied', []), merge.get('already', []), merge.get('conflicts', [])
    unsupported = merge.get('unsupported', [])
    retained = merge.get('retained', [])
    if not (applied or already or conflicts or unsupported or retained):
        return ''
    labels = {'add': '新增', 'modify': '修改', 'delete': '删除'}
    lines = ['开发副本已汇入 '+record['target']+'：'+str(len(applied))+' 个文件'
             + ('，'+str(len(already))+' 个已相同' if already else '') + '。']
    for item in applied[:20]:
        lines.append('- '+labels.get(item['op'], item['op'])+' '+item['path'])
    if conflicts or unsupported:
        lines.append('有 '+str(len(conflicts) + len(unsupported))+' 个文件未汇入（原项目在此期间被改过或类型不支持），'
                     '保留在副本 '+copy+'，需要人工核对：')
        for item in conflicts[:20]:
            lines.append('- '+item['path']+'（'+item['reason']+'）')
        for item in unsupported[:10]:
            lines.append('- '+item+'（链接或不可读）')
    if applied and merge.get('before_dir'):
        lines.append('被覆盖或删除的原文件已先保存到 '+merge['before_dir']+'。')
    if retained:
        lines.append('副本中另有未汇入或无法确认的产物，整个副本已保留：')
        for key in retained[:20]:
            lines.append('- '+str(Path(copy) / key))
    return '\n'.join(lines)
