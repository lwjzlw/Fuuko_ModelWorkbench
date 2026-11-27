"""Own a native DSH web profile and its loopback browser handoff."""
import hashlib
import os
from pathlib import Path
import re
import subprocess
import threading
from urllib.parse import parse_qsl, urlsplit

import cli_dsh
from cli_terminal import Terminal
from windows_job import WindowsJob


def project_home(data, item, workspace, model=None):
    source = cli_dsh.common.source_binding(item)[:20]
    canonical = os.path.normcase(str(Path(workspace).resolve()))
    project = hashlib.sha256(canonical.encode('utf-8')).hexdigest()[:20]
    home = Path(data) / 'cli-homes' / 'dsh-web' / source / project
    selected = model if model is not None else item.get('model', '')
    if selected:
        home = home / 'models' / hashlib.sha256(selected.encode()).hexdigest()[:20]
    return home


def web_patch_config(item, model, url, options, workspace, effort=''):
    rows = cli_dsh.patch_config(item, model, url, options, 'full', workspace, effort)
    # The Web profile owns approval prompts and mounts tool-web in each Agent
    # preset. Keep both native owners; model and network providers are global.
    rows = [row for row in rows if row.get('id') not in ('approval', 'tool-web')]
    for row in rows:
        if row.get('id') == 'skill-filesystem':
            # Presets discover their own user/project skills. The extra host
            # provider contributes only MW's explicit skill roots to all presets.
            row['disabled'] = False
            row['config'].update(includeDefaultRoots=False, providerName='mw-extra-skills')
    plugin = Path(__file__).resolve().parents[2] / 'dsh_bridge/project-workspace.mjs'
    rows.append({'insert': [{'id': 'mw-project-workspace', 'name': plugin.as_uri(),
                             'config': {'workspace': str(Path(workspace).resolve())}}]})
    return rows


def startup_url(line):
    prefix = b'dsh web: '
    if not line.startswith(prefix) or len(line) > 2048:
        return None
    try:
        url = line[len(prefix):].rstrip(b'\r\n').decode('ascii')
        parsed = urlsplit(url)
        query = parse_qsl(parsed.query, strict_parsing=True)
        if (parsed.scheme == 'http' and parsed.hostname == '127.0.0.1' and parsed.port
                and parsed.netloc == f'127.0.0.1:{parsed.port}' and parsed.path == '/' and not parsed.fragment
                and len(query) == 1 and query[0][0] == 'token' and re.fullmatch(r'[A-Za-z0-9_-]{16,512}', query[0][1])
                and url == f'http://127.0.0.1:{parsed.port}/?token=' + query[0][1]):
            return url
    except (UnicodeError, ValueError):
        pass
    return None


class WebSession(Terminal):
    def __init__(self):
        super().__init__()
        self.web_url = None

    def start(self, command, env, cwd, size):
        owner = WindowsJob()
        self.resources.callback(owner.close)
        self.process = subprocess.Popen(command, env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        creationflags=subprocess.CREATE_NO_WINDOW | 0x00000004)
        try:
            owner.attach_and_resume(self.process.pid)
        except Exception:
            self.process.kill()
            self.process.wait(timeout=5)
            self.process.stdout.close()
            raise
        threading.Thread(target=self._watch_server, daemon=True).start()
        if not self.ready.wait(45) or not self.web_url:
            raise ValueError(self.error or 'DSH 原生网页未在 45 秒内公布本机地址。')

    def _watch_server(self):
        # DSH stdout can contain a credential-bearing URL. Never put this stream
        # into console scrollback, errors, shared status, or diagnostic files.
        try:
            with self.process.stdout as output:
                for line in iter(lambda: output.readline(65536), b''):
                    if self.web_url is None:
                        url = startup_url(line)
                        if url:
                            with self.lock:
                                self.web_url = url
                                self.ready.set()
                                self.lock.notify_all()
        finally:
            self.exit_code = self.process.wait()
            with self.lock:
                if not self.web_url:
                    self.error = f'DSH 原生网页在就绪前退出（退出码 {self.exit_code}）。'
                self.done = True
                self.ready.set()
                self.lock.notify_all()
            self.release()

    def write(self, event):
        raise ValueError('请在 DSH 原生网页中输入。')
