"""Small persistence/process helpers for external CLI adapters; no credential storage."""
from __future__ import annotations
from collections import deque
import copy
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


THOUGHT_LIMIT = 16000  # characters kept per thought segment; longer summaries are clipped with a marker
SILENT_MIN_MS = 1000  # a thought whose text the CLI withholds is kept as a duration row only from this length


class ThoughtTracker:
    """Collect the reasoning summary a CLI already shows its own user ("Thought for N s").

    It becomes one display-only process segment of kind 'thought' with its duration:
    never part of the answer text, never a delta, and the store keeps it out of
    model-facing material. While thinking, a status event carries a short preview.
    """
    STATUS_INTERVAL = 0.8

    def __init__(self, emit, clock=time.monotonic):
        self.emit = emit
        self.clock = clock
        self.parts = []
        self.size = 0
        self.started = None
        self.last_status = None

    @property
    def active(self):
        return self.started is not None

    def start(self):
        if self.started is None:
            self.started = self.clock()
            self.last_status = self.started
            self.emit('status', text='正在思考…', thinking=True)

    def add(self, text):
        if not isinstance(text, str) or not text:
            return
        self.start()
        if self.size <= THOUGHT_LIMIT:
            self.parts.append(text[:THOUGHT_LIMIT + 1 - self.size])
            self.size += len(self.parts[-1])
        now = self.clock()
        if now - self.last_status >= self.STATUS_INTERVAL:
            self.last_status = now
            tail = ' '.join(''.join(self.parts).split())[-160:]
            if tail:
                self.emit('status', text='正在思考…', thinking=True, preview=tail)

    def stop(self, since=None):
        """Close the current thought without emitting; returns (streamed text, elapsed ms or None).

        `since` is the CLI's last visible output: some CLIs announce a reasoning item only
        when it ends, so the quiet stretch before it is the real thinking time.
        """
        elapsed = round(max(0.0, self.clock() - self.started) * 1000) if self.started is not None else None
        if since is not None:
            elapsed = max(elapsed or 0, round(max(0.0, self.clock() - since) * 1000))
        text = ''.join(self.parts).strip()
        self.parts, self.size, self.started, self.last_status = [], 0, None, None
        return text, elapsed

    def emit_segment(self, text, elapsed):
        """Emit one thought. Without visible text (summary withheld by the CLI) only a
        duration row of at least SILENT_MIN_MS is kept, like the CLI's own "Thought for N s"."""
        text = text.strip() if isinstance(text, str) else ''
        if not text and not (type(elapsed) is int and elapsed >= SILENT_MIN_MS):
            return
        if len(text) > THOUGHT_LIMIT:
            text = text[:THOUGHT_LIMIT] + '\n\n…（思考内容过长，已截断）'
        segment = {'final': False, 'kind': 'thought'}
        if type(elapsed) is int:
            segment['elapsed_ms'] = elapsed
        self.emit('text', text=text, segment=segment)

    def finish(self, fallback='', since=None):
        """Close the current thought; `fallback` is the complete summary when nothing streamed."""
        if self.started is None and not (isinstance(fallback, str) and fallback.strip()):
            return
        text, elapsed = self.stop(since)
        self.emit_segment(text or fallback, elapsed)


def _question_files(row):
    """Pass only path hints. Opening one still requires the task's file authorization."""
    paths = []
    for key in ('attachments', 'files', 'images', 'path', 'file', 'image'):
        values = row.get(key)
        for item in values if isinstance(values, list) else [values]:
            path = item.get('path') if isinstance(item, dict) else item
            if (isinstance(path, str) and path.strip() and len(path) <= 2048
                    and '\0' not in path and path not in paths):
                paths.append(path)
                if len(paths) == 12:
                    return [{'path': s} for s in paths]
    return [{'path': s} for s in paths]


def question_arguments(question, options, interaction_kind='question', *, native=None,
                       allow_custom=True, required=True):
    """Keep displayed labels, original order and option-specific previews together."""
    native = native or {}
    labels, details = [], []
    for option in options if isinstance(options, list) else []:
        row = option if isinstance(option, dict) else {'label': option}
        label = row.get('label')
        if not isinstance(label, str) or not label.strip() or '\0' in label:
            continue
        labels.append(label.strip())
        detail = {k: cli_agy._clip(row[k], limit) for k, limit in (('description', 2000), ('preview', 8000))
                  if isinstance(row.get(k), str) and row[k].strip()}
        files = _question_files(row)
        if files:
            detail['attachments'] = files
        details.append(detail)
    # A button must never answer with a truncated or ambiguous caption.
    if (len(labels) > 30 or any(len(s) > 2000 for s in labels) or sum(map(len, labels)) > 12000
            or len(set(labels)) != len(labels)):
        if not allow_custom:
            raise ValueError('提问选项过长或重名，原协议不支持自由回答。')
        question += '\n选项过长或重名，请在下方直接输入回答。\n' + '\n'.join(labels)
        labels, details = [], []
    args = {'question': cli_agy._clip(question, 4000), 'options': labels, 'interaction_kind': interaction_kind}
    if interaction_kind != 'question':
        return args
    args.update(multi_select=bool(labels) and native.get('multiSelect', native.get('multi_select')) is True,
                allow_custom=not labels or (allow_custom and native.get('allowCustom', native.get('allow_custom')) is not False),
                required=native['required'] if type(native.get('required')) is bool else required)
    if any(details):
        args['option_details'] = details
    files = _question_files(native)
    if files:
        args['attachments'] = files
    return args


def acp_choice_card(question, choices):
    """Return a card and the exact visible answers it can resolve to ACP options.

    An opaque optionId may coincide with another option's label. It is for
    the outbound ACP response only, never a second spelling of a user answer.
    """
    names = [row['name'].strip() for row in choices]
    if (not all(names) or len(names) > 30 or len(set(names)) != len(names)
            or len({row['optionId'] for row in choices}) != len(names)
            or any(not row['optionId'].strip() or '\0' in row['name'] for row in choices)):
        return None, {}
    labels = names
    if len(names) > 6 or any(len(name) > 200 for name in names):
        # Keep the whole text visible, including choices beyond the button limit.
        labels = [f'选项 {i}' for i in range(1, len(names) + 1)]
        question += '\n' + '\n'.join(f'{label}：{name}' for label, name in zip(labels, names))
    if len(question) > 4000:
        return None, {}
    return {'question': question, 'options': labels, 'multi_select': False, 'allow_custom': False,
            'required': True}, dict(zip(labels, choices))


def acp_plan_arguments(update):
    """Keep public ACP plan entries structured for persistent todo receipts."""
    entries = update.get('entries')
    if not isinstance(entries, list):
        return None
    todos, unknown = [], set()
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get('content'), str):
            continue
        status = entry.get('status', 'pending')
        if status not in ('pending', 'in_progress', 'completed'):
            unknown.add(str(status))
            status = 'pending'
        todo = {'content': entry['content'], 'status': status}
        if entry.get('priority') in ('high', 'medium', 'low'):
            todo['priority'] = entry['priority']
        todos.append(todo)
    arguments = {'todos': todos}
    if unknown:
        arguments['explanation'] = '原生计划状态 ' + '、'.join(sorted(unknown)) + ' 按待办显示。'
    return cli_agy.tool_preview(arguments)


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


def service_tier_resolver(item):
    """Return a model -> service_tier resolver for gateway forwarding, or None if unconfigured."""
    if not isinstance(item, dict):
        return None
    top = (item.get('options') or {}).get('service_tier')
    overrides = item.get('model_overrides') or {}
    has_override = any(
        isinstance(entry, dict) and isinstance(entry.get('options'), dict) and entry['options'].get('service_tier')
        for entry in overrides.values()
    )
    if not top and not has_override:
        return None
    snapshot = copy.deepcopy(item)

    def resolve(model=''):
        import providers
        effective = providers.effective_provider(snapshot, model or '')
        tier = (effective.get('options') or {}).get('service_tier')
        return tier if isinstance(tier, str) and tier else None

    return resolve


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
    """Read newline-delimited JSON objects from an owned child process."""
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
            for raw in self.process.stdout:
                try:
                    event = json.loads(raw)
                except ValueError:
                    event = {'_invalid': 'not_json'}
                self.events.put(event if isinstance(event, dict) else {'_invalid': 'not_object'})
                # A blocked pipe read should not keep the preceding image payload alive.
                del raw, event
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
