"""Desktop-only SelectionAI switches for the work plugins dialog, never model tools."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import threading

import local_settings
import work_plugins


_WINDOWS = os.name == 'nt'
_MW_ROOT = Path(__file__).resolve().parents[2]
_HOST = _MW_ROOT / 'desktop' / 'SelectionAI' / 'SelectionAI.exe'
_LOCK = threading.Lock()
_FEATURES = {
    'selection_ai': ('--mw-', '划词 AI', '选中文字后右键翻译或提问，也可以按 Ctrl+Alt+Q 唤起。支持继续追问。'),
    'snip_ai': ('--snip-', '截图 AI', '按 Win+Shift+S，在截图栏旁选择 AI 操作后框选。普通截图不弹窗。'),
}


def _installed(data_dir):
    try:
        return (_WINDOWS and Path(data_dir).resolve() == local_settings.data_dir().resolve()
                and _HOST.is_file())
    except (OSError, RuntimeError, ValueError):
        return False


def _control(identity, enabled=None):
    prefix, name, _ = _FEATURES[identity]
    flag = prefix + ('status' if enabled is None else 'enable' if enabled else 'disable')
    try:
        result = subprocess.run(
            [str(_HOST), flag], cwd=_HOST.parent, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=2 if enabled is None else 6,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        state = json.loads(result.stdout.decode('utf-8-sig'))
    except subprocess.TimeoutExpired:
        raise ValueError(f'{name} 响应超时，请刷新后重试。') from None
    except (OSError, ValueError, subprocess.SubprocessError, RecursionError):
        raise ValueError(f'无法读取{name} 状态，请刷新后重试。') from None
    if isinstance(state, dict) and state.get('ok') is False:
        # The host's documented error field is user-facing. Never echo its stderr or raw stdout.
        message = state.get('error')
        raise ValueError(message[:200] if isinstance(message, str) and message.strip() else f'{name} 操作失败。')
    if (result.returncode or not isinstance(state, dict) or state.get('ok') is not True
            or type(state.get('enabled')) is not bool or type(state.get('running')) is not bool):
        raise ValueError(f'{name} 状态无效，请刷新后重试。')
    if enabled is not None and state['enabled'] != enabled:
        raise ValueError(f'{name} 开关未生效，请刷新后重试。')
    running, enabled = state['running'], state['enabled']
    status = ('正在运行' if running else '尚未运行') if enabled else (
        f'已停用{name}，助手仍在运行' if running else '已关闭')
    return {'enabled': enabled, 'running': running, 'available': True, 'status': status}


def _row(identity, state=None):
    _, name, description = _FEATURES[identity]
    if state is None:
        try:
            state = _control(identity)
        except ValueError as error:
            state = {'enabled': False, 'running': None, 'available': False, 'status': str(error)}
    return {'id': identity, 'category': 'service', 'name': name, 'description': description, 'modes': [], 'tools': [],
            'source': '本机桌面', **state}


def _with_status(data_dir, result):
    if _installed(data_dir):
        # Read both independent switches in parallel. One timeout must not hide the other.
        with ThreadPoolExecutor(max_workers=2) as pool:
            result['plugins'][:0] = list(pool.map(_row, _FEATURES))
    return result


def catalog(data_dir):
    return _with_status(data_dir, work_plugins.catalog(data_dir))


def update(data_dir, body):
    identity, enabled = body.get('id'), body.get('enabled')
    if not isinstance(identity, str):
        raise ValueError('插件或开关无效。')
    if identity not in _FEATURES:
        return _with_status(data_dir, work_plugins.set_enabled(data_dir, identity, enabled))
    if set(body) != {'id', 'enabled'} or type(enabled) is not bool:
        raise ValueError('桌面功能开关参数无效。')
    if not _installed(data_dir):
        raise ValueError('当前工作台没有可用的桌面组件。')
    result = work_plugins.catalog(data_dir)
    if not _LOCK.acquire(blocking=False):
        raise ValueError('正在切换桌面功能，请稍后重试。')
    try:
        # One shared tray may have started or stopped. Read the sibling only after confirmation.
        state = _control(identity, enabled)
        result['plugins'][:0] = [_row(key, state if key == identity else None) for key in _FEATURES]
    finally:
        _LOCK.release()
    return result
