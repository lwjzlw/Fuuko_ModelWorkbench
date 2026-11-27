"""Private local CLI login IPC; the official CLI alone refreshes OAuth.

Windows always defaults to native. Old invocations already running in Linux
retain their WSL paths; this broker never launches WSL. No agent session,
copied refresh token, or custom OAuth request.
Token-mode stdout must always be captured by kimi_auth.
"""
if __name__ == '__main__':  # run by path: the other module folders (see mw_paths.py) become importable
    import sys as _sys, pathlib as _pathlib; _sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
    import mw_paths  # noqa: E402,F401
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import tomllib
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import local_settings

ENDPOINT = 'https://api.kimi.com/coding/v1'


class BrokerCancelled(Exception):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class NativeProcess:
    """Win10+ child tree, atomically created in a non-inherited private Job.

    JOB_LIST avoids the orphan window between spawning and assigning a process.
    KILL_ON_JOB_CLOSE also works when this process is terminated without finally.
    Only NUL and the optional output pipe are inherited; never the Job handle.
    """
    def __init__(self, command, *, cwd=None, env=None, capture=False):
        if os.name != 'nt':
            raise RuntimeError('native Windows CLI required')
        import ctypes
        import msvcrt
        from ctypes import wintypes

        class Basic(ctypes.Structure):
            _fields_ = [('process_time', ctypes.c_int64), ('job_time', ctypes.c_int64),
                ('flags', wintypes.DWORD), ('min_ws', ctypes.c_size_t), ('max_ws', ctypes.c_size_t),
                ('active', wintypes.DWORD), ('affinity', ctypes.c_size_t),
                ('priority', wintypes.DWORD), ('scheduling', wintypes.DWORD)]
        class Counters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_uint64) for name in
                ('read_ops', 'write_ops', 'other_ops', 'read_bytes', 'write_bytes', 'other_bytes')]
        class Extended(ctypes.Structure):
            _fields_ = [('basic', Basic), ('io', Counters), ('process_memory', ctypes.c_size_t),
                ('job_memory', ctypes.c_size_t), ('peak_process_memory', ctypes.c_size_t),
                ('peak_job_memory', ctypes.c_size_t)]
        class Security(ctypes.Structure):
            _fields_ = [('length', wintypes.DWORD), ('descriptor', ctypes.c_void_p),
                ('inherit', wintypes.BOOL)]
        class Startup(ctypes.Structure):
            _fields_ = [('cb', wintypes.DWORD), ('reserved', wintypes.LPWSTR),
                ('desktop', wintypes.LPWSTR), ('title', wintypes.LPWSTR),
                ('x', wintypes.DWORD), ('y', wintypes.DWORD), ('width', wintypes.DWORD),
                ('height', wintypes.DWORD), ('chars_x', wintypes.DWORD), ('chars_y', wintypes.DWORD),
                ('fill', wintypes.DWORD), ('flags', wintypes.DWORD), ('show', wintypes.WORD),
                ('reserved_size', wintypes.WORD), ('reserved_ptr', ctypes.c_void_p),
                ('stdin', wintypes.HANDLE), ('stdout', wintypes.HANDLE), ('stderr', wintypes.HANDLE)]
        class StartupEx(ctypes.Structure):
            _fields_ = [('startup', Startup), ('attributes', ctypes.c_void_p)]
        class ProcessInfo(ctypes.Structure):
            _fields_ = [('process', wintypes.HANDLE), ('thread', wintypes.HANDLE),
                ('pid', wintypes.DWORD), ('tid', wintypes.DWORD)]

        api = ctypes.WinDLL('kernel32', use_last_error=True)
        signatures = {
            'CreateJobObjectW': ([ctypes.c_void_p, wintypes.LPCWSTR], wintypes.HANDLE),
            'SetInformationJobObject': ([wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD], wintypes.BOOL),
            'CreateFileW': ([wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE], wintypes.HANDLE),
            'CreatePipe': ([ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD], wintypes.BOOL),
            'SetHandleInformation': ([wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD], wintypes.BOOL),
            'InitializeProcThreadAttributeList': ([ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p], wintypes.BOOL),
            'UpdateProcThreadAttribute': ([ctypes.c_void_p, wintypes.DWORD, ctypes.c_size_t,
                ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p], wintypes.BOOL),
            'DeleteProcThreadAttributeList': ([ctypes.c_void_p], None),
            'CreateProcessW': ([wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p,
                wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
                ctypes.c_void_p, ctypes.c_void_p], wintypes.BOOL),
            'WaitForSingleObject': ([wintypes.HANDLE, wintypes.DWORD], wintypes.DWORD),
            'GetExitCodeProcess': ([wintypes.HANDLE, ctypes.c_void_p], wintypes.BOOL),
            'CloseHandle': ([wintypes.HANDLE], wintypes.BOOL),
        }
        for name, (args, result) in signatures.items():
            getattr(api, name).argtypes = args
            getattr(api, name).restype = result
        self._api, self._handle, self._job, self.stdout = api, None, None, None
        self.pid, self.returncode = None, None
        null = read = write = attributes = None
        initialized = False
        info = ProcessInfo()
        try:
            self._job = api.CreateJobObjectW(None, None)
            limits = Extended()
            limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not self._job or not api.SetInformationJobObject(
                    self._job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
                raise ctypes.WinError(ctypes.get_last_error())
            security = Security(ctypes.sizeof(Security), None, True)
            null = api.CreateFileW('NUL', 0xC0000000, 3, ctypes.byref(security), 3, 0, None)
            if null == ctypes.c_void_p(-1).value:
                null = None
                raise ctypes.WinError(ctypes.get_last_error())
            handles = [null]
            if capture:
                read, write = wintypes.HANDLE(), wintypes.HANDLE()
                if not api.CreatePipe(ctypes.byref(read), ctypes.byref(write), ctypes.byref(security), 0):
                    raise ctypes.WinError(ctypes.get_last_error())
                if not api.SetHandleInformation(read, 1, 0):
                    raise ctypes.WinError(ctypes.get_last_error())
                handles.append(write.value)
            size = ctypes.c_size_t()
            api.InitializeProcThreadAttributeList(None, 2, 0, ctypes.byref(size))
            attributes = ctypes.create_string_buffer(size.value)
            if not api.InitializeProcThreadAttributeList(attributes, 2, 0, ctypes.byref(size)):
                raise ctypes.WinError(ctypes.get_last_error())
            initialized = True
            inherited = (wintypes.HANDLE * len(handles))(*handles)
            jobs = (wintypes.HANDLE * 1)(self._job)
            for attribute, value in ((0x20002, inherited), (0x2000D, jobs)):
                if not api.UpdateProcThreadAttribute(attributes, 0, attribute,
                        ctypes.byref(value), ctypes.sizeof(value), None, None):
                    raise ctypes.WinError(ctypes.get_last_error())
            startup = StartupEx()
            startup.startup.cb = ctypes.sizeof(StartupEx)
            startup.startup.flags = 0x100  # STARTF_USESTDHANDLES
            startup.startup.stdin = null
            startup.startup.stdout = write.value if capture else null
            startup.startup.stderr = null
            startup.attributes = ctypes.addressof(attributes)
            environment = os.environ if env is None else env
            block = ctypes.create_unicode_buffer('\0'.join(
                str(key) + '=' + str(value) for key, value in sorted(environment.items(), key=lambda item: item[0].upper())) + '\0\0')
            arguments = ctypes.create_unicode_buffer(subprocess.list2cmdline([str(part) for part in command]))
            if not api.CreateProcessW(None, arguments, None, None, True,
                    0x08000000 | 0x00080000 | 0x00000400, block,
                    str(cwd) if cwd is not None else None, ctypes.byref(startup), ctypes.byref(info)):
                raise ctypes.WinError(ctypes.get_last_error())
            self._handle, self.pid = info.process, info.pid
            if capture:
                descriptor = msvcrt.open_osfhandle(read.value, os.O_RDONLY | os.O_BINARY)
                read = None  # descriptor now owns this handle
                self.stdout = os.fdopen(descriptor, 'rb')
        except BaseException:
            self.close()
            raise
        finally:
            if initialized:
                api.DeleteProcThreadAttributeList(attributes)
            for handle in (info.thread, null, read, write):
                if handle:
                    api.CloseHandle(handle)

    def poll(self):
        import ctypes
        from ctypes import wintypes
        if self.returncode is not None:
            return self.returncode
        result = self._api.WaitForSingleObject(self._handle, 0)
        if result == 258:  # WAIT_TIMEOUT
            return None
        if result != 0:
            raise ctypes.WinError(ctypes.get_last_error())
        code = wintypes.DWORD()
        if not self._api.GetExitCodeProcess(self._handle, ctypes.byref(code)):
            raise ctypes.WinError(ctypes.get_last_error())
        self.returncode = code.value
        return self.returncode

    def wait(self, timeout):
        import ctypes
        result = self._api.WaitForSingleObject(self._handle, max(0, min(int(timeout * 1000), 0xFFFFFFFE)))
        if result == 258:
            raise subprocess.TimeoutExpired('private Kimi CLI helper', timeout)
        if result != 0:
            raise ctypes.WinError(ctypes.get_last_error())
        return self.poll()

    def close(self):
        if self._job:
            self._api.CloseHandle(self._job)
            self._job = None
        if self._handle:
            try:
                self.wait(5)
            finally:
                self._api.CloseHandle(self._handle)
                self._handle = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def run_native(command, *, timeout, cwd=None, env=None, limit=65536):
    """Bounded private pipe, including descendants that keep stdout open."""
    output = bytearray()
    with NativeProcess(command, cwd=cwd, env=env, capture=True) as process:
        def drain():
            try:
                while part := process.stdout.read(4096):
                    output.extend(part[:max(0, limit + 1 - len(output))])
            finally:
                process.stdout.close()
        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        try:
            code = process.wait(timeout)
        finally:
            process.close()
            reader.join(timeout=5)
        if reader.is_alive():
            raise RuntimeError('private Kimi CLI pipe did not close')
        return SimpleNamespace(returncode=code, stdout=bytes(output))


def cli_paths(backend):
    if backend == 'wsl':
        home = Path.home() / '.local/share/kimi-code'
        return home / 'bin/kimi', home
    return local_settings.kimi_cli()


def credential(home):
    config = tomllib.loads((home / 'config.toml').read_text(encoding='utf-8-sig'))
    provider = config.get('providers', {}).get('managed:kimi-code', {})
    if provider.get('base_url', '').rstrip('/') != ENDPOINT or not provider.get('oauth'):
        raise ValueError('unmatched login')
    path = home / 'credentials/kimi-code.json'
    if os.name != 'nt' and path.stat().st_uid != os.getuid():
        raise ValueError('unmatched owner')
    value = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(value, dict) or not value.get('access_token') or not value.get('refresh_token'):
        raise ValueError('login missing')
    return value


def fresh(value):
    return float(value.get('expires_at', 0)) - time.time() > 300


def _wsl_data_dir():
    """The Windows data directory as seen from inside WSL (/mnt/<drive>/...), from local_settings."""
    text = str(local_settings.data_dir())
    if len(text) > 2 and text[1] == ':':
        return Path('/mnt/' + text[0].lower() + text[2:].replace('\\', '/'))
    return Path(text)


def refresh(cli, home, backend='native'):
    # The official implementation retains its lock and rotation/revocation logic.
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    work = (_wsl_data_dir() if backend == 'wsl' else local_settings.data_dir()) / 'auth-refresh'
    work.mkdir(parents=True, exist_ok=True)
    env = {key: value for key, value in os.environ.items() if not key.startswith('KIMI_')}
    env['KIMI_CODE_HOME'] = str(home)
    command = [str(cli), 'web', '--host', '127.0.0.1', '--port', str(port), '--no-open']
    if backend == 'wsl':
        process = subprocess.Popen(['/usr/bin/timeout', '--signal=TERM', '--kill-after=5s', '65s'] + command,
            cwd=work, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True)
    else:
        process = NativeProcess(command, cwd=work, env=env)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def request(path, body=None):
        local_token = (home / 'server.token').read_text(encoding='utf-8-sig').strip()
        if not 1 <= len(local_token) <= 8192 or any(ord(char) < 33 or ord(char) > 126 for char in local_token):
            raise ValueError('invalid local token')
        req = urllib.request.Request('http://127.0.0.1:' + str(port) + path,
            data=None if body is None else json.dumps(body).encode(),
            headers={'Authorization': 'Bearer ' + local_token, 'Content-Type': 'application/json'})
        with opener.open(req, timeout=35 if body is not None else 1) as response:
            raw = response.read(262145)
        if len(raw) > 262144:
            raise ValueError('oversized local response')
        return json.loads(raw)

    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError('local CLI exited')
            try:
                request('/api/v1/meta')
                break
            except BrokerCancelled:
                raise
            except Exception:
                time.sleep(.2)
        else:
            raise TimeoutError('local CLI startup')
        if not fresh(credential(home)):
            request('/api/v1/providers:refresh_oauth', {})
        if not fresh(credential(home)):
            raise RuntimeError('login needs renewal')
    finally:
        if backend == 'native':
            process.close()
        else:
            # Only the process group just created here, never another CLI session.
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            finally:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=3)


def parse_invocation(arguments=None):
    """Compatibility for old Linux callers does not start or select WSL on Windows."""
    arguments = list(sys.argv[1:] if arguments is None else arguments)
    if len(arguments) not in (1, 3) or arguments[0] not in ('status', 'token'):
        raise ValueError('invalid broker invocation')
    if len(arguments) == 3:
        if arguments[1] != '--backend' or arguments[2] not in ('native', 'wsl'):
            raise ValueError('invalid broker backend')
        return arguments[0], arguments[2]
    if os.name == 'nt':
        return arguments[0], 'native'
    if os.name == 'posix' and sys.platform.startswith('linux'):
        # The old Windows bridge already started this script inside WSL.
        return arguments[0], 'wsl'
    raise ValueError('unsupported broker runtime')


def main():
    try:
        mode, backend = parse_invocation()
    except ValueError:
        return 2
    timer = None
    try:
        if backend == 'native':
            # Closing this process's Job handles also terminates the CLI tree.
            timer = threading.Timer(70 if mode == 'token' else 20, lambda: os._exit(1))
            timer.daemon = True
            timer.start()
        else:
            def expire(*_):
                raise BrokerCancelled('bounded credential refresh')
            for name in ('SIGALRM', 'SIGTERM', 'SIGHUP'):
                signal.signal(getattr(signal, name), expire)
            signal.alarm(70 if mode == 'token' else 20)
        cli, home = cli_paths(backend)
        value = credential(home)
        if mode == 'status':
            print(json.dumps({'available': cli.is_file()}))
            return 0
        if not cli.is_file():
            raise ValueError('CLI missing')
        if not fresh(value):
            refresh(cli, home, backend)
            value = credential(home)
        print(json.dumps({'access_token': value['access_token']}))
        return 0
    except Exception:
        print(json.dumps({'available': False, 'error': 'kimi_cli_login_unavailable'}))
        return 1
    finally:
        if timer is not None:
            timer.cancel()
        elif backend == 'wsl':
            signal.alarm(0)


if __name__ == '__main__':
    raise SystemExit(main())
