"""Fixed toolbox entry points for explicitly reviewed DSH pure-tool entries.

The host-owned registry is data_dir/dsh_plugins.json. This module never installs
packages or accepts executable paths from model tool arguments. This is an
interop adapter, not a sandbox; registered code runs with the user's rights.
Only the entry file is hash checked. Relative imports, installed packages,
Node builtins and code loaded by the plugin remain executable dependencies;
registration trusts that closure, which must be reviewed and pinned separately.
Neither this registry nor the bridge prevents code from loading more code.
"""
from __future__ import annotations

import hashlib
import json
import re
import stat
import threading
from pathlib import Path

MAX_REGISTRY_BYTES = 65536
MAX_ENTRY_BYTES = 512 * 1024
BRIDGE_ERROR_CODES = frozenset({
    'node_missing', 'job_object_failed', 'start_failed', 'bridge_exited',
    'bridge_poisoned', 'host_timeout', 'entry_not_file', 'entry_not_reviewed',
    'already_loaded', 'unsupported_dependency', 'load_failed',
    'unsupported_plugin_form', 'unsupported_service', 'unsupported_host_api',
    'unsupported_schema', 'apply_failed', 'not_loaded', 'unknown_tool',
    'invalid_arguments', 'invalid_output', 'output_too_large', 'tool_error',
    'cancelled', 'timeout', 'stop_unconfirmed', 'bad_request', 'unknown_call',
})


def _spec(name, description, properties, required=()):
    return {'name': name, 'description': description,
            'parameters': {'type': 'object', 'properties': properties,
                           'required': list(required), 'additionalProperties': False}}


SPECS = {'dsh': [
    _spec('dsh_catalog', '列出主机已登记且固定入口文件哈希的 DSH 纯工具插件；不加载代码。', {}),
    _spec('dsh_describe', '加载一个已审阅的 DSH 插件并返回工具参数。插件初始化会执行代码。',
          {'plugin': {'type': 'string'}}, ['plugin']),
    _spec('dsh_call', '调用已登记的 DSH 插件工具。仅支持纯工具子集；调用结束即清理本次进程树。',
          {'plugin': {'type': 'string'}, 'tool': {'type': 'string'},
           'arguments': {'type': 'object', 'additionalProperties': True},
           'timeout_seconds': {'type': 'integer', 'description': '默认 30，范围 1–120 秒'}},
          ['plugin', 'tool', 'arguments']),
]}


def _error(code, message):
    from native_tools import ToolError
    return ToolError(code, message)


def _plain_file(path):
    """Refuse reparse points on the entire executable path, including parents."""
    if not path.is_absolute():
        raise _error('dsh_registry', 'DSH 登记入口必须使用绝对路径。')
    try:
        for component in (path, *path.parents):
            value = component.lstat()
            if stat.S_ISLNK(value.st_mode) or getattr(value, 'st_file_attributes', 0) & 0x400:
                raise _error('dsh_registry', 'DSH 登记路径不能含符号链接或目录联接。')
        if not path.is_file() or path.stat().st_size > MAX_ENTRY_BYTES:
            raise _error('dsh_registry', 'DSH 登记入口不是有界普通文件。')
    except OSError:
        raise _error('dsh_registry', 'DSH 登记入口不可读取。') from None
    return path


def _registry(native):
    path = Path(native.data) / 'dsh_plugins.json'
    if not path.exists():
        return []
    try:
        _plain_file(path)
        if path.stat().st_size > MAX_REGISTRY_BYTES:
            raise ValueError()
        value = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(value, dict) or set(value) != {'version', 'plugins'} or value['version'] != 1:
            raise ValueError()
        rows = value['plugins']
        if not isinstance(rows, list) or len(rows) > 32:
            raise ValueError()
        found = set()
        for row in rows:
            if not isinstance(row, dict) or set(row) != {'id', 'entry', 'sha256', 'reviewed_by', 'enabled'}:
                raise ValueError()
            if (not isinstance(row['id'], str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,63}', row['id'])
                    or row['id'] in found or not isinstance(row['entry'], str)
                    or not Path(row['entry']).is_absolute()
                    or not isinstance(row['sha256'], str) or not re.fullmatch(r'[a-f0-9]{64}', row['sha256'])
                    or not isinstance(row['reviewed_by'], str) or not row['reviewed_by'].strip()
                    or len(row['reviewed_by']) > 200 or type(row['enabled']) is not bool):
                raise ValueError()
            found.add(row['id'])
        return rows
    except (OSError, UnicodeError, ValueError, KeyError, TypeError):
        raise _error('dsh_registry', 'DSH 登记文件格式无效。请按兼容说明检查，未执行代码。') from None


def _checked_entry(row):
    entry = _plain_file(Path(row['entry']))
    try:
        digest = hashlib.sha256(entry.read_bytes()).hexdigest()
    except (OSError, ValueError):
        raise _error('dsh_registry', 'DSH 登记入口不可读取。') from None
    if digest != row['sha256']:
        raise _error('dsh_changed', 'DSH 入口与审阅哈希不一致，需重新审阅后登记。')
    return entry


def _cancelled(native):
    return bool(getattr(native, '_commands_closing', False) or
                (Path(native.data) / 'run-inbox' / native.run_id / 'cancel').is_file())


def call(native, name, arguments):
    if native.mode != 'full':
        raise _error('mode', 'DSH 可执行插件仅在完全访问模式提供。')
    from dsh_compat import BridgeClient, BridgeError, find_node
    rows = _registry(native)
    if name == 'dsh_catalog':
        return {'plugins': [{'id': row['id'], 'enabled': row['enabled'],
                             'entry_sha256': row['sha256'], 'reviewed_by': row['reviewed_by']}
                            for row in rows],
                'node_available': bool(find_node()), 'runtime_verified': False,
                'integrity_scope': 'entry_only', 'dependency_integrity_verified': False,
                'note': '登记不代表兼容；入口哈希不覆盖相对模块、第三方包或动态加载代码。登记者须审阅并独立固定依赖。配置格式见 docs/DSH_COMPATIBILITY.md。'}
    if name not in {'dsh_describe', 'dsh_call'}:
        raise _error('dsh_tool', '未知 DSH 入口工具。')
    row = next((item for item in rows if item['id'] == arguments.get('plugin')), None)
    if row is None or not row['enabled']:
        raise _error('dsh_unavailable', '该 DSH 插件未登记或已关闭。')
    seconds = arguments.get('timeout_seconds', 30)
    if type(seconds) is not int or not 1 <= seconds <= 120:
        raise _error('arguments', 'timeout_seconds 必须是 1–120 的整数。')
    entry = _checked_entry(row)
    if _cancelled(native):
        raise _error('cancelled', '本轮已取消，未加载 DSH 插件。')
    stop = threading.Event()
    cancelled = threading.Event()
    watcher = None
    bridge = None
    try:
        with BridgeClient(max_output_bytes=48000) as bridge:
            if _cancelled(native):
                raise _error('cancelled', '本轮已取消，未加载 DSH 插件。')
            def watch():
                while not stop.wait(.1):
                    if _cancelled(native):
                        cancelled.set()
                        bridge.terminate('workbench run cancelled')
                        return
            watcher = threading.Thread(target=watch, daemon=True)
            watcher.start()
            try:
                load_result = bridge.load(entry, row['sha256'], timeout=15)
                result = bridge.describe() if name == 'dsh_describe' else bridge.call(
                    arguments['tool'], arguments['arguments'], timeout_ms=seconds * 1000)
            finally:
                stop.set()
                watcher.join(timeout=2)
        if bridge.proc.poll() is None:
            raise _error('dsh_stop_unconfirmed', 'DSH 进程退出未确认，本次调用不结算为成功。')
        if cancelled.is_set() or _cancelled(native):
            raise _error('cancelled', '本轮已取消；DSH 进程树已清理。')
        return {'plugin': row['id'], 'entry_sha256': row['sha256'],
                'integrity_scope': 'entry_only', 'dependency_integrity_verified': False,
                'load': load_result, 'result': result}
    except BridgeError as exc:
        if bridge is not None and bridge.proc.poll() is None:
            raise _error('dsh_stop_unconfirmed', 'DSH 进程退出未确认，本次调用不结算为成功。') from None
        if cancelled.is_set():
            raise _error('cancelled', '本轮已取消；DSH 进程树已清理。') from None
        # Plugin-provided error text is untrusted and may contain secrets. The
        # fixed boundary code is sufficient; native receipt handling retains it.
        code = str(exc.code)
        if code not in BRIDGE_ERROR_CODES:
            code = 'bridge_error'
        raise _error('dsh_' + code, 'DSH 插件调用失败：' + code) from None
