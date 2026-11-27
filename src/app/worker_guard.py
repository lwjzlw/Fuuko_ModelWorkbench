"""Pre-launch self-check for the worker's own Python modules.

Agents can edit the workbench's code. A syntax error left in a module the worker
imports would make every later run fail before any model could repair it.
Before each launch the server parses those modules; a broken one is replaced
by the last version that started a worker successfully, and the broken copy
is kept under data_dir/backups/worker-broken. Only syntax errors are repaired;
the snapshot lives in the managed data dir, which file tools cannot write.
"""
from __future__ import annotations

import ast
import os
from pathlib import Path
import time
import uuid
import warnings

from ai_platform_bridge import platform_snapshot, PlatformDependencyError


class WorkerGuardError(ValueError):
    """Readable, credential-free failure shown to the user as-is."""


def _parse(raw, path):
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        return ast.parse(raw, filename=str(path))


SHIM_MARK = b'# mw-transition-shim'


def module_path(root, name):
    """Where workbench module file ``name`` lives: src/<group>/ first (as imports resolve), then the root.
    Root-level transition shims left by the src/ move are not module sources."""
    root = Path(root)
    source = root / 'src'
    if source.is_dir():
        for folder in sorted(source.iterdir()):
            if (folder / name).is_file():
                return folder / name
    path = root / name
    try:
        with path.open('rb') as handle:
            if handle.readline().strip() == SHIM_MARK:
                return None
    except OSError:
        return None
    return path


def local_modules(root, entry='worker.py'):
    """Return ({file name: bytes}, [(file name, line, message)]) for entry and its local imports."""
    root = Path(root)
    found, broken, queue = {}, [], [entry]
    while queue:
        name = queue.pop()
        if name in found:
            continue
        path = module_path(root, name)
        if path is None:
            continue
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        found[name] = raw
        try:
            tree = _parse(raw, path)
        except (SyntaxError, ValueError) as error:
            broken.append((name, getattr(error, 'lineno', None), getattr(error, 'msg', None) or '无效源码'))
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            else:
                continue
            for module in names:
                candidate = module.split('.')[0] + '.py'
                if candidate not in found and module_path(root, candidate) is not None:
                    queue.append(candidate)
    return found, broken


def _replace(target, raw):
    temporary = target.with_name('.' + target.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        temporary.write_bytes(raw)
        os.replace(temporary, target)
    finally:
        if temporary.exists():
            temporary.unlink()


class WorkerGuard:
    def __init__(self, root, data_dir):
        self.root = Path(root)
        self.good = Path(data_dir) / 'worker-last-good'
        self.broken_dir = Path(data_dir) / 'backups' / 'worker-broken'

    def check(self):
        """Return (modules, notes); repair syntax errors from the last good copy or raise WorkerGuardError."""
        modules, broken = local_modules(self.root)
        # The application owns only its own source recovery. Shared libraries,
        # including pinned release copies, must never enter last-good snapshots.
        if 'ai_platform_bridge.py' in modules:
            try:
                platform_snapshot(self.root)
            except PlatformDependencyError as error:
                raise WorkerGuardError(str(error)) from error
        notes = []
        for name, line, message in broken:
            where = name + (' 第 ' + str(line) + ' 行' if line else '')
            saved = self.good / name
            try:
                good_raw = saved.read_bytes()
                if good_raw.startswith(SHIM_MARK):
                    raise ValueError('a transition shim is no module source')
                _parse(good_raw, saved)
            except (OSError, SyntaxError, ValueError):
                raise WorkerGuardError('执行器模块 ' + where + '有语法错误（' + str(message)[:80] +
                                       '），没有可用的旧版本可换回；请修复该文件后重试。') from None
            self.broken_dir.mkdir(parents=True, exist_ok=True)
            kept = self.broken_dir / (time.strftime('%Y%m%d-%H%M%S') + '-' + name)
            kept.write_bytes(modules[name])
            _replace(module_path(self.root, name) or self.root / name, good_raw)
            notes.append('执行器模块 ' + where + '有语法错误（' + str(message)[:80] +
                         '），已换回上次可用版本后继续；出错版本保存在 ' + str(kept) + '。')
        if broken:
            modules, broken = local_modules(self.root)
            if broken:
                name, line, message = broken[0]
                raise WorkerGuardError('执行器模块 ' + name + ' 换回旧版本后仍有语法错误，请手动修复后重试。')
        return modules, notes

    def remember(self, modules):
        """Keep the module versions that just started a worker successfully."""
        try:
            self.good.mkdir(parents=True, exist_ok=True)
        except OSError:
            return False
        for name, raw in modules.items():
            target = self.good / name
            try:
                if target.is_file() and target.read_bytes() == raw:
                    continue
                _replace(target, raw)
            except OSError:
                continue
        return True
