"""Small persistence/process helpers for external CLI adapters; no credential storage."""
from __future__ import annotations
from collections import deque
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import threading
import time
import uuid

import cli_agy

IDENTITY = re.compile(r'[A-Za-z0-9_-]{1,128}')
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
MAX_LINE = 4 * 1024 * 1024


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def options(data_dir, kind, schema, values=None):
    path = Path(data_dir) / 'cli-settings' / (kind + '.json')
    if values is not None:
        value = cli_agy.validate_options(values, schema, kind)
        atomic_json(path, {'schema_version': 1, 'values': value})
        return value
    try:
        value = json.loads(path.read_text(encoding='utf-8'))['values']
        return cli_agy.validate_options(value, schema, kind)
    except (OSError, ValueError, TypeError, KeyError):
        return cli_agy.validate_options({}, schema, kind)


def session_path(data_dir, kind, chat_id):
    if not isinstance(chat_id, str) or not IDENTITY.fullmatch(chat_id):
        return None
    return Path(data_dir) / 'cli-sessions' / kind / (chat_id + '.json')


def session_record(data_dir, kind, chat_id):
    path = session_path(data_dir, kind, chat_id)
    try:
        value = json.loads(path.read_text(encoding='utf-8')) if path else {}
        identity = value.get('conversation_id')
        return value if isinstance(identity, str) and IDENTITY.fullmatch(identity) else {}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def save_session(data_dir, kind, chat_id, session_id, model='', binding='', rules_hash=''):
    path = session_path(data_dir, kind, chat_id)
    if path is None or not isinstance(session_id, str) or not IDENTITY.fullmatch(session_id):
        return False
    atomic_json(path, {'conversation_id': session_id, 'model': model, 'binding': binding, 'rules_hash': rules_hash,
                       'updated_at': time.strftime('%Y-%m-%dT%H:%M:%S')})
    return True


def forget_session(data_dir, kind, chat_id):
    path = session_path(data_dir, kind, chat_id)
    if path:
        path.unlink(missing_ok=True)


def source_binding(item):
    public = {k: item.get(k) for k in ('id', 'protocol', 'base_url', 'auth', 'headers', 'user_agent',
                                      'api_source_id', 'api_source_snapshot', 'cli_api_protocol')}
    return hashlib.sha256(json.dumps(public, sort_keys=True).encode()).hexdigest()


def source_key(item):
    import providers
    return providers.get_key(item['id'], expected=item)


def isolated_environment():
    # Do not accidentally give a child an unrelated source's API credentials.
    prefixes = ('OPENAI_', 'ANTHROPIC_', 'CLAUDE_', 'DEEPSEEK_', 'MOONSHOT_', 'KIMI_API_')
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(prefixes)}
    env.update(PYTHONIOENCODING='utf-8', PYTHONUTF8='1')
    return env


def stop_process(process):
    if process.poll() is not None:
        return
    if os.name == 'nt':
        subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, creationflags=NO_WINDOW, timeout=10)
    else:
        process.kill()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()


class JsonProcess:
    """Owned child with bounded JSON records; stderr is never copied into model results."""
    def __init__(self, command, cwd, env):
        self.process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
        self.events = queue.Queue()
        self.stderr = deque(maxlen=24)
        self.write_lock = threading.Lock()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        self.err_reader = threading.Thread(target=cli_agy._drain,
            args=(self.process.stderr, self.stderr.append, 1000), daemon=True)
        self.err_reader.start()

    def _read(self):
        try:
            while True:
                raw = self.process.stdout.readline(MAX_LINE + 1)
                if not raw:
                    break
                if len(raw) > MAX_LINE:
                    self.events.put({'_invalid': 'record_too_long'})
                    break
                try:
                    event = json.loads(raw)
                    self.events.put(event if isinstance(event, dict) else {'_invalid': 'not_object'})
                except ValueError:
                    self.events.put({'_invalid': 'not_json'})
        except (OSError, ValueError):
            pass
        finally:
            self.events.put(None)

    def send(self, value):
        encoded = (json.dumps(value, ensure_ascii=False) + '\n').encode()
        with self.write_lock:
            self.process.stdin.write(encoded)
            self.process.stdin.flush()

    def receive(self, timeout=.1):
        try:
            return self.events.get(timeout=timeout)
        except queue.Empty:
            return {'_idle': True}

    def close(self):
        try:
            self.process.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            stop_process(self.process)
        self.reader.join(timeout=2)
        self.err_reader.join(timeout=2)
        for stream in (self.process.stdout, self.process.stderr):
            stream.close()


def info_command(base, args, env=None, timeout=30, cwd=None):
    if not base:
        return {'ok': False, 'text': '未找到对应 CLI。'}
    try:
        p = subprocess.run(base + args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, env=env, cwd=cwd, timeout=timeout, creationflags=NO_WINDOW)
        raw = p.stdout if p.stdout.strip() else p.stderr
        return {'ok': p.returncode == 0, 'text': cli_agy._redact_lines(raw.decode('utf-8', 'replace'))}
    except (OSError, subprocess.SubprocessError) as error:
        return {'ok': False, 'text': 'CLI 查询失败：' + type(error).__name__}
