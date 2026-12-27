"""Double-click entry; no console, no services, no startup changes.

Options (all optional):
  --serve              start or reuse the backend only, without the desktop window
                       (used by 风子工作台/Fuuko, which opens the page in its own tab or window)
  --runtime-file PATH  announce the backend in this Fuuko runtime file (app/pid/url/control)
  --data-dir PATH      override the data directory from local_settings.json
"""
import argparse
from contextlib import contextmanager
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request
import urllib.error

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: F401  (module folders under src/)
import local_settings
DATA = local_settings.data_dir()
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
TITLE = '模型工作台'


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _call(session, path, body=None, timeout=1):
    """Authenticated loopback request to the running server; proxies and redirects are refused."""
    url = 'http://127.0.0.1:' + str(session['port']) + path
    headers = {'X-Workbench-Token': session['token']}
    data = None
    if body is not None:
        data = json.dumps(body).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    request = urllib.request.Request(url, data=data, headers=headers, method='POST' if body is not None else 'GET')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(request, timeout=timeout) as response:
        return json.load(response)


def read_session():
    try:
        data = json.loads((DATA / 'session.json').read_text(encoding='utf-8'))
        port = data['port']
        if not isinstance(port, int) or not 1 <= port <= 65535 or not isinstance(data['token'], str):
            return None
        return data
    except Exception:
        return None


def server_status(session):
    """Ping result of the running server, or None when it is not reachable with this session."""
    if os.name == 'nt' and session.get('pid') and wait_exit(session['pid'], 0):
        return None  # stale file from an ordinary shutdown
    try:
        result = _call(session, '/api/ping')
        return result if result.get('ok') and result.get('version') else None
    except urllib.error.HTTPError as error:
        error.close()
        return None
    except Exception:
        return None


def active_session():
    data = read_session()
    return data if data and server_status(data) else None


def wait_exit(pid, seconds):
    """Wait for a process to end; True when it is gone. Uses only SYNCHRONIZE access."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(0x00100000, False, pid)
    if not handle:
        return True  # already exited (or never existed)
    try:
        return kernel32.WaitForSingleObject(handle, int(seconds * 1000)) == 0
    finally:
        kernel32.CloseHandle(handle)


def ask(text):
    # MB_YESNO | MB_ICONQUESTION; IDYES == 6.
    return ctypes.windll.user32.MessageBoxW(None, text, TITLE, 0x4 | 0x20) == 6


def _host_restart(status):
    return (os.environ.get('MW_WORKER_JOB') == '1' and status.get('host_restart') is True
            and status.get('handover') is True)


def replace_outdated(session, status, confirm=ask):
    """Restart a server whose loaded backend code is older than the files on disk.

    Closing the window does not stop the server, so reopening used to keep running old code.
    Returns the session to keep using, or None after the old server has been stopped.
    """
    stale = status.get('stale', True)  # servers before 0.5.4 do not report this; they predate the check
    if stale is False:
        return session
    busy = status.get('busy')
    # Servers since 0.6.46 hand running turns over to the next backend instead of stopping them.
    handover = status.get('handover') is True
    if busy is not False:
        blocked = status.get('handover_blocked') if handover else None
        if handover and isinstance(blocked, list) and not blocked:
            pass  # every running turn continues in the new backend: restart without asking
        elif handover and isinstance(blocked, list):
            names = '、'.join(str(item) for item in blocked[:6]) + ('等' if len(blocked) > 6 else '')
            if not confirm('后台仍在运行旧版本代码，新改动要重启后台才会生效。\n\n运行中的对话任务会由新后台接着执行，'
                           '但以下工作会被中断：' + names + '。\n\n现在重启后台吗？选「否」则继续使用旧版本。'):
                return session
        else:
            reason = '有任务正在运行，重启会中断它。' if busy else '无法确认是否有任务在运行；如果有，重启会中断它。'
            if not confirm('后台仍在运行旧版本代码，新改动要重启后台才会生效。\n\n' + reason + '\n\n现在重启后台吗？选「否」则继续使用旧版本。'):
                return session
    pid = status.get('pid', session.get('pid'))
    body = {'handover': True} if handover else {}
    if _host_restart(status):
        # A native command also belongs to a short-lived, non-breakaway job.
        # Let the authenticated owner create its own successor outside that job.
        body['start_successor'] = True
    try:
        _call(session, '/api/shutdown', body, timeout=5)
    except Exception:
        pass  # the server may close the connection while stopping
    if not wait_exit(pid, 20):
        raise RuntimeError('旧的工作台后台没有在 20 秒内退出。请稍后再打开，或在任务管理器中结束它后重试。')
    return None


def _independent_flags():
    # A worker can request a live update. The replacement server and desktop
    # must outlive that run, even if its new owner cancels it immediately.
    return NO_WINDOW | (getattr(subprocess, 'CREATE_BREAKAWAY_FROM_JOB', 0)
                        if os.environ.get('MW_WORKER_JOB') == '1' else 0)


def start_server(runtime_files=(), *, handover=None):
    python = Path(sys.executable).with_name('python.exe')
    if not python.exists():
        python = Path(sys.executable)
    extra = [part for path in runtime_files for part in ('--runtime-file', str(path))]
    if handover:
        extra.append('--handover-stdin')
    process = subprocess.Popen([str(python), str(ROOT / 'server.py'), '--data-dir', str(DATA),
                                '--from-launcher', *extra], cwd=ROOT,
                               stdin=subprocess.PIPE if handover else subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=_independent_flags(),
                               env={k:v for k,v in os.environ.items() if k != 'MW_WORKER_JOB'})
    if handover:
        # Only the authenticated session we just replaced. No secret in argv or the environment.
        try:
            with process.stdin:
                process.stdin.write(json.dumps({key: handover[key] for key in ('pid', 'port', 'token')}).encode())
        except BrokenPipeError:
            pass  # another server may already own server.lock
    return _wait_for_server(handover)


def _wait_for_server(handover):
    for _ in range(80):
        time.sleep(.25)
        session = read_session()
        # The former session file stays in place until the replacement publishes its own.
        # Never probe the vacated port with the old token while waiting for that write.
        if session and session != handover and server_status(session):
            return session
    return None


@contextmanager
def launcher_lock():
    """Serialize Windows launchers across the entire check / shutdown / publication gap."""
    if os.name != 'nt':
        yield
        return
    import msvcrt
    with (DATA / 'launcher.lock').open('a+b') as lock:
        deadline = time.monotonic() + 50
        while True:
            try:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise RuntimeError('另一个工作台启动器仍在更新后台，请稍后再打开。') from None
                time.sleep(.1)
        yield  # closing the file releases the lock, including on an exception


def parse_args(argv=None):
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--serve', action='store_true')
    parser.add_argument('--runtime-file', action='append', default=[])
    parser.add_argument('--data-dir')
    args, _unknown = parser.parse_known_args(argv)
    return args


def ensure_server(runtime_files):
    session = read_session()
    status = server_status(session) if session else None
    handover = None
    if status:
        if status.get('handover') is True and status.get('pid') == session.get('pid') and session.get('pid'):
            handover = session
        session = replace_outdated(session, status)
    else:
        session = None
    if not session and handover and _host_restart(status):
        session = _wait_for_server(handover)
        if not session:
            raise RuntimeError('后台接管未完成，请重新打开工作台以恢复任务。')
    if not session:
        session = start_server(runtime_files, handover=handover)
    elif runtime_files:
        # The backend was already running (e.g. opened from the desktop shortcut): announce it to Fuuko too.
        for path in runtime_files:
            _call(session, '/api/runtime-file', {'path': path}, timeout=5)
    if not session:
        raise RuntimeError('工作台启动未完成。请确认程序文件完整，并检查 ' + str(DATA) + ' 的写入权限。')
    return session


def main(argv=None):
    global DATA
    args = parse_args(argv)
    if args.data_dir:
        DATA = Path(args.data_dir)
    runtime_files = [str(Path(path).resolve()) for path in args.runtime_file]
    DATA.mkdir(parents=True, exist_ok=True)
    with launcher_lock():
        session = ensure_server(runtime_files)
    if args.serve:
        return
    url = 'http://127.0.0.1:' + str(session['port']) + '/#token=' + session['token']
    host = ROOT / 'desktop' / 'bin' / 'ModelWorkbench.Desktop-0.6.exe'
    if not host.is_file():
        raise RuntimeError('工作台桌面组件缺失。请检查 desktop/bin/ModelWorkbench.Desktop-0.6.exe；不会自动改用浏览器窗口。')
    # The desktop host keeps its WebView2 cache and window state under the same data dir.
    env = dict(os.environ, MODEL_WORKBENCH_DATA_DIR=str(DATA))
    env.pop('MW_WORKER_JOB', None)
    subprocess.Popen([str(host), '--url', url], cwd=ROOT, env=env, creationflags=_independent_flags())


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        message = str(error) if isinstance(error, RuntimeError) else '无法打开工作台。请检查 Python、桌面组件和数据目录的权限。'
        ctypes.windll.user32.MessageBoxW(None, message, TITLE, 0x10)
