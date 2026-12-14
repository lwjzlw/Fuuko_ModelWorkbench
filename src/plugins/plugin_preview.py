"""网页预览工具包（toolbox pack ``preview``）。

- page_screenshot：用本机无界面 Edge/Chrome 渲染 HTML 文件或网址并截图，图片随本批工具结果
  一起交给模型查看，形成“写、看、改”的循环。项目组按实际调用观察能力。

截图用一次性浏览器配置目录，不读取用户浏览器的登录资料；结束后删除该临时目录。
"""
from __future__ import annotations

import base64
from contextlib import ExitStack, contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import mimetypes
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
from urllib.parse import quote, unquote, urlsplit
import zlib

BROWSERS = (
    r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
    r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
    r'C:\Program Files\Google\Chrome\Application\chrome.exe',
    r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
)
TIMEOUT_SECONDS = 60

SPECS = {'preview': [
    {'name': 'page_screenshot',
     'description': ('用无界面浏览器渲染本地 HTML 文件或 http(s) 网址并截图；截图随本批工具结果附给你查看，'
                     '用于检查前端页面的排版、配色和动画某一时刻的效果，看完再改。只截视口；需要长页面时调大 height。'
                     '只读项目使用静态预览，禁脚本和外部资源；动态页面需完全访问。'
                     'save_to 可把 PNG 另存到项目里给用户看（仅完全访问模式）。'),
     'parameters': {'type': 'object', 'properties': {
         'target': {'type': 'string', 'description': 'HTML 文件路径（项目内相对或绝对）或 http(s) 网址'},
         'width': {'type': 'integer', 'description': '视口宽度，默认 1280，范围 320–3840'},
         'height': {'type': 'integer', 'description': '视口高度，默认 800，范围 200–6000'},
         'wait_ms': {'type': 'integer', 'description': '截图前让页面脚本/动画运行的虚拟时间，默认 1000，最多 30000'},
         'save_to': {'type': 'string', 'description': '可选：把截图另存为该 .png 路径'}},
         'required': ['target'], 'additionalProperties': False}},
]}


def find_browsers():
    found, seen = [], set()
    for path in BROWSERS:
        key = os.path.normcase(os.path.abspath(path))
        if key not in seen and os.path.isfile(path):
            found.append(path)
            seen.add(key)
    return found


def find_browser():
    return next(iter(find_browsers()), None)


def image_capable(model):
    try:
        import providers
        return 'text_only' not in providers.model_metadata(model)['capabilities']
    except Exception:
        return False


def team_capability_observation(native):
    """Team permission changes capability discovery, never tool access scope."""
    request = getattr(native, 'request', {})
    return bool(isinstance(request, dict) and (request.get('team_context') or request.get('team_bridge'))
                or getattr(native, 'team_bridge', False))


def available(native):
    return (hasattr(native, 'queue_image') and find_browser() is not None
            and (team_capability_observation(native) or image_capable(getattr(native, 'model', ''))))


def call(native, name, arguments):
    from native_tools import ToolError
    if name != 'page_screenshot':
        raise ToolError('plugin_tool', '未知网页预览工具。')
    try:
        return screenshot(native, arguments)
    except ValueError as error:
        raise ToolError('validation', str(error)) from None


def _bounded(arguments, key, default, low, high):
    value = arguments.get(key, default)
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'{key} 须是 {low}–{high} 之间的整数。')
    return value


def _target(native, value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('target 不能为空。')
    value = value.strip()
    parts = urlsplit(value)
    if parts.scheme in ('http', 'https'):
        if native.mode != 'full':
            raise ValueError('只读模式只能预览项目内的 HTML 文件。')
        if not parts.hostname:
            raise ValueError('网址缺少主机名。')
        return value, value
    if parts.scheme and len(parts.scheme) > 1:
        raise ValueError('target 只支持本地文件或 http(s) 网址。')
    path = native.path(value)
    if not path.is_file():
        raise ValueError('找不到要预览的文件：' + str(path))
    return path.as_uri(), str(path)


@contextmanager
def _read_preview(native, path):
    """Serve a static project origin and reject every other proxy destination.

    A file:// entry page inherits the browser's access to adjacent local files.
    Serving validated project resources over HTTP removes that access. The CSP
    sandbox and disabled scripting make read preview intentionally static;
    the explicit proxy also blocks external navigation and CONNECT tunnels.
    This is a browser permission boundary, not an operating-system sandbox.
    """
    workspace = native.workspace.resolve()
    relative = path.relative_to(workspace).as_posix()
    csp = ("default-src 'self'; script-src 'none'; connect-src 'none'; "
           "style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self' data:; "
           "media-src 'self'; frame-src 'self'; object-src 'none'; worker-src 'none'; "
           "base-uri 'none'; form-action 'none'; sandbox allow-same-origin")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def handle(self):
            try:
                super().handle()
            except (ConnectionResetError, BrokenPipeError):
                pass  # Our owned renderer may close a keep-alive connection after capture.

        def deny(self):
            self.send_response(403)
            self.send_header('Content-Length', '0')
            self.send_header('Connection', 'close')
            self.end_headers()

        def do_CONNECT(self):
            self.deny()

        do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_CONNECT

        def do_HEAD(self):
            self.serve(head=True)

        def do_GET(self):
            self.serve(head=False)

        def serve(self, *, head):
            # Also handles absolute-form requests arriving through the proxy.
            endpoint = '127.0.0.1:' + str(self.server.server_port)
            try:
                target = urlsplit(self.path)
                if (self.headers.get('Host') != endpoint or self.headers.get('Upgrade')
                        or target.scheme and (target.scheme != 'http' or target.netloc != endpoint)
                        or not target.scheme and target.netloc):
                    self.deny()
                    return
                decoded = unquote(target.path, errors='strict')
                if not decoded.startswith('/') or '\\' in decoded or '\x00' in decoded:
                    self.deny()
                    return
                # NativeTools.path enforces project containment, protected-file
                # exclusions, and the resolved destination of directory links.
                candidate = native.path(str(workspace / decoded.lstrip('/')))
                if candidate.is_dir():
                    candidate = native.path(str(candidate / 'index.html'))
                if not candidate.is_file():
                    self.deny()
                    return
                with candidate.open('rb') as source:
                    self.send_response(200)
                    self.send_header('Content-Type', mimetypes.guess_type(candidate.name)[0] or 'application/octet-stream')
                    self.send_header('Content-Length', str(os.fstat(source.fileno()).st_size))
                    self.send_header('Content-Security-Policy', csp)
                    self.send_header('X-DNS-Prefetch-Control', 'off')
                    self.send_header('X-Content-Type-Options', 'nosniff')
                    self.send_header('Referrer-Policy', 'no-referrer')
                    self.send_header('Cache-Control', 'no-store')
                    self.end_headers()
                    if not head:
                        shutil.copyfileobj(source, self.wfile)
            except (ValueError, OSError):
                self.deny()
            except Exception as error:
                from native_tools import ToolError
                if isinstance(error, ToolError):
                    self.deny()
                else:
                    raise

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = 'http://127.0.0.1:' + str(server.server_port)
    try:
        yield endpoint + '/' + quote(relative, safe='/'), [
            '--proxy-server=' + endpoint, '--proxy-bypass-list=<-loopback>',
            '--host-resolver-rules=EXCLUDE 127.0.0.1, MAP * ~NOTFOUND', '--dns-prefetch-disable',
            '--disable-quic', '--force-webrtc-ip-handling-policy=disable_non_proxied_udp',
            '--disable-background-networking',
            '--disable-component-update', '--disable-sync', '--no-pings',
        ]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


from windows_job import WindowsJob as _BrowserJob


@contextmanager
def _browser_process(command, timeout):
    """Keep ownership after a launcher exits; its renderer may still be writing PNG."""
    if os.name != 'nt':
        raise OSError('Private browser process ownership currently requires Windows.')
    job, process = None, None
    try:
        job = _BrowserJob()
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW | 0x00000004)  # CREATE_SUSPENDED
        job.attach_and_resume(process.pid)
        stdout, stderr = process.communicate(timeout=timeout)
        yield subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
    finally:
        if job is not None:
            job.close()
        if process is not None:
            if process.poll() is None:
                process.kill()  # Only our own launcher, including assignment failures.
            try:
                process.communicate(timeout=1)
            except subprocess.TimeoutExpired:
                pass
            for stream in (process.stdout, process.stderr):
                if stream is not None:
                    stream.close()


def _png_output(path):
    """Accept only a fully written, CRC-valid PNG ending in IEND."""
    try:
        with path.open('rb') as source:
            raw = source.read()
    except OSError:
        return None, 'missing_output'
    return (raw, None) if valid_png(raw) else (None, 'incomplete_or_invalid_png')


def valid_png(raw):
    """Verify the signature, chunk boundaries, CRCs and final IEND."""
    if not raw.startswith(b'\x89PNG\r\n\x1a\n'):
        return False
    cursor, image_data = 8, False
    while cursor + 12 <= len(raw):
        length = int.from_bytes(raw[cursor:cursor + 4], 'big')
        end = cursor + 12 + length
        if end > len(raw):
            break
        kind = raw[cursor + 4:cursor + 8]
        checksum = int.from_bytes(raw[end - 4:end], 'big')
        if zlib.crc32(raw[cursor + 4:end - 4]) & 0xffffffff != checksum:
            break
        if cursor == 8 and (kind != b'IHDR' or length != 13):
            break
        image_data = image_data or kind == b'IDAT'
        if kind == b'IEND':
            if length == 0 and end == len(raw) and image_data:
                return True
            break
        cursor = end
    return False


def _render_screenshot(browsers, scratch, url, boundary, width, height, wait_ms, deadline):
    attempts = []
    for index, browser in enumerate(browsers):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        # Reserve a fair share for each remaining installed browser, with one total budget.
        attempt_deadline = time.monotonic() + remaining / (len(browsers) - index)
        directory = scratch / str(index)
        directory.mkdir()
        output = directory / 'shot.png'
        command = [browser, '--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
                   '--hide-scrollbars', '--disable-extensions', '--user-data-dir=' + str(directory / 'profile'),
                   *boundary, f'--window-size={width},{height}', f'--virtual-time-budget={wait_ms}',
                   '--screenshot=' + str(output), url]
        started = time.monotonic()
        row = {'browser': Path(browser).name, 'status': 'launch_error', 'returncode': None,
               'stdout_bytes': 0, 'stderr_bytes': 0}
        raw = None
        try:
            with _browser_process(command, max(.001, attempt_deadline - time.monotonic())) as completed:
                row.update(returncode=completed.returncode, stdout_bytes=len(completed.stdout),
                           stderr_bytes=len(completed.stderr))
                if completed.stderr:
                    row['stderr_sha256'] = hashlib.sha256(completed.stderr).hexdigest()
                if completed.returncode != 0:
                    row['status'] = 'exit_nonzero'
                else:
                    # Some Edge launchers exit before their child writes the screenshot.
                    while True:
                        raw, reason = _png_output(output)
                        row['status'] = 'ok' if raw is not None else reason
                        if raw is not None or reason == 'image_too_large' or time.monotonic() >= attempt_deadline:
                            break
                        time.sleep(min(.05, max(0, attempt_deadline - time.monotonic())))
        except subprocess.TimeoutExpired as error:
            row.update(status='timeout', stdout_bytes=len(error.stdout or b''), stderr_bytes=len(error.stderr or b''))
        except OSError as error:
            row.update(status='launch_error', error_code=getattr(error, 'winerror', None) or error.errno)
        finally:
            row['elapsed_ms'] = round((time.monotonic() - started) * 1000)
            attempts.append(row)
        if raw is not None:
            return raw, attempts
    # Never include stderr or the navigation URL; either can carry credentials/query tokens.
    details = '; '.join(f"{row['browser']}:{row['status']}(rc={row['returncode']},"
                        f"out={row['stdout_bytes']},err={row['stderr_bytes']},"
                        f"stderr_sha256={row.get('stderr_sha256', '-')})" for row in attempts)
    raise ValueError(f'浏览器未完成有效截图（总预算 {TIMEOUT_SECONDS} 秒）。' + details)


def screenshot(native, arguments):
    width = _bounded(arguments, 'width', 1280, 320, 3840)
    height = _bounded(arguments, 'height', 800, 200, 6000)
    wait_ms = _bounded(arguments, 'wait_ms', 1000, 0, 30000)
    url, shown = _target(native, arguments.get('target'))
    save_to = arguments.get('save_to')
    if save_to is not None:
        if not isinstance(save_to, str) or not save_to.lower().endswith('.png'):
            raise ValueError('save_to 须是 .png 文件路径。')
        save_to = native.path(save_to, write=True)
    browsers = find_browsers()
    if not browsers:
        raise ValueError('本机没有找到 Edge 或 Chrome。')
    scratch = Path(tempfile.mkdtemp(prefix='mwb-preview-'))
    try:
        deadline = time.monotonic() + TIMEOUT_SECONDS
        with ExitStack() as resources:
            boundary = []
            if native.mode == 'read':
                url, boundary = resources.enter_context(_read_preview(native, Path(shown)))
            raw, attempts = _render_screenshot(browsers, scratch, url, boundary, width, height, wait_ms, deadline)
    finally:
        # Job closure ends only our renderers; allow their Windows file locks to release.
        cleanup_deadline = time.monotonic() + .5
        while True:
            shutil.rmtree(scratch, ignore_errors=True)
            if not scratch.exists() or time.monotonic() >= cleanup_deadline:
                break
            time.sleep(.05)
    digest = hashlib.sha256(raw).hexdigest()
    saved = None
    if save_to is not None:
        save_to.parent.mkdir(parents=True, exist_ok=True)
        save_to.write_bytes(raw)
        saved = str(save_to)
    label = f'page_screenshot {Path(shown).name if "://" not in shown else shown} {width}×{height}'
    native.queue_image('image/png', base64.b64encode(raw).decode('ascii'), label[:200])
    return {'target': shown, 'width': width, 'height': height, 'wait_ms': wait_ms,
            'bytes': len(raw), 'sha256': digest, 'saved': saved,
            'browser': attempts[-1]['browser'], 'browser_attempts': attempts,
            'preview_mode': 'static_project' if native.mode == 'read' else 'dynamic',
            'limitations': '只读静态预览：脚本、外部资源和外部连接已禁用；动态页面需完全访问。' if native.mode == 'read' else None,
            'note': '截图已附在本批工具结果之后，下一步即可看到。'}
