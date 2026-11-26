"""Read only the MW remote's own processes; never enumerate user commands/files."""
import ctypes
from datetime import datetime, timezone
import json
import os
import time


def process_alive(pid):
    if type(pid) is not int or pid <= 0:
        return False
    if os.name == 'nt':
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_uint32()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value == 259)
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def snapshot(gateway):
    now = datetime.now(timezone.utc).isoformat()
    result = {'gateway': {'version': gateway.version, 'pid': os.getpid(),
                          'uptime_seconds': int(time.monotonic() - gateway.started)},
              'checked_at': now, 'runs': [], 'workbench': {'connected': False}}
    try:
        status = json.loads((gateway.state_dir / 'supervisor-status.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        status = {}
    heartbeat = status.get('updated')
    fresh = (isinstance(heartbeat, (int, float)) and 0 <= time.time() - heartbeat < 25
             and status.get('children', {}).get('gateway', {}).get('pid') == os.getpid())
    def process(pid):
        return {'pid': pid if type(pid) is int and pid > 0 else None,
                'running': process_alive(pid) if fresh else None}
    result['bridge'] = {'supervisor': process(status.get('supervisor_pid')),
                        'tunnel': process(status.get('children', {}).get('tunnel', {}).get('pid')),
                        'heartbeat_at': datetime.fromtimestamp(heartbeat, timezone.utc).isoformat() if isinstance(heartbeat, (int, float)) else None,
                        'stale': not fresh}
    # Status viewing must not launch an otherwise stopped workbench.
    client = gateway.status_client_factory()
    try:
        ping = client.connect()
        result['workbench'] = {'connected': True, **{k: ping[k] for k in ('version', 'pid', 'busy', 'stale') if k in ping}}
        result['runs'] = client.get('/api/runs/active').get('runs', [])
    except Exception:
        result['workbench']['error'] = 'MW 未运行或暂时不可达；连接会话时可按需启动。'
    return result
