"""Fixed local Kimi CLI login bridge. Tokens travel only through captured pipes."""
from pathlib import Path
import json, subprocess, sys, threading, time
import local_settings
from kimi_oauth_broker import run_native

ROOT = Path(__file__).resolve().parents[2]
BROKER = Path(__file__).resolve().with_name('kimi_oauth_broker.py')
_LOCK = threading.RLock()
_STATUS = (0.0, False)

def _command(mode):
    if local_settings.kimi_backend() == 'native':
        executable = Path(sys.executable)
        if executable.name.lower() == 'pythonw.exe':
            executable = executable.with_name('python.exe')
        return [str(executable), '-u', str(BROKER), mode]
    # WSL is opt-in; old distro/account settings alone never start it.
    distro, user = local_settings.kimi_wsl()
    command = ['wsl.exe']
    if distro: command += ['-d', distro]
    if user: command += ['-u', user]
    return command + ['--', 'python3', local_settings.wsl_path(BROKER), mode, '--backend', 'wsl']

def _run(mode):
    command = _command(mode)
    timeout = 80 if mode == 'token' else 25
    if command[0] == 'wsl.exe':
        result = subprocess.run(command,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=timeout, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    else:
        result = run_native(command, timeout=timeout, cwd=ROOT)
    if result.returncode or len(result.stdout)>65536:
        raise RuntimeError('Kimi CLI login unavailable')
    value=json.loads(result.stdout.decode('utf-8'))
    if not isinstance(value,dict): raise RuntimeError('Kimi CLI login unavailable')
    return value

def is_available():
    global _STATUS
    with _LOCK:
        if time.monotonic()-_STATUS[0]<(300 if _STATUS[1] else 15): return _STATUS[1]
        try: available=_run('status').get('available') is True
        except Exception: available=False
        _STATUS=(time.monotonic(),available)
        return available

def get_token():
    with _LOCK:
        try:
            token=_run('token').get('access_token')
            if not isinstance(token,str) or not 1<=len(token)<=8192 or any(ord(c)<33 or ord(c)>126 for c in token):
                raise ValueError()
            return token
        except Exception:
            raise RuntimeError('Kimi CLI login refresh failed; sign in through Kimi CLI again') from None
