"""Run the Qoder CLI (China build) over its hidden ACP endpoint.

Qoder's China build starts an Agent Client Protocol server with ``--acp``
(``--sdk`` is a private daemon protocol and is not used). ACP gives the
workbench what print mode cannot: ``session/request_permission`` reaches the
ordinary ask_user card, prompts carry images, and sessions resume/load by id.
The CLI keeps its own login; no token or key is copied here.

Model ids come from ``session/new`` (``models.availableModels``), not from the
human-readable ``--list-models`` text: the two differ (``qmodel_latest`` is
"Qwen4-Max"). Per-turn ``_meta.quota.total_credits`` is reported as a status
line; the quota page does not invent a balance from it.
"""
from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from collections import deque
from pathlib import Path

import cli_adapter_common
import cli_agy
import cli_links
import cli_rules
from cli_agy import _clip, _redact_lines, redact

PROTOCOL = 'cli_qoder'
LABEL = 'Qoder CLI'
PROVIDER_ID = 'qoder_cli'
SUPPORTS_INPUT = True
SUPPORTS_IMAGES = True
SUPPORTS_STEER = False
SEND_NOW_MODE = 'queue'
MODES = {'default', 'acceptEdits', 'auto', 'dontAsk', 'yolo'}
EFFORTS = ('none', *cli_agy.EFFORTS)
MAX_OUTPUT = 4 * 1024 * 1024
PROBE_TIMEOUT = 80
_CHAT_ID = re.compile(r'[A-Za-z0-9_-]{1,80}')
_SESSION_ID = re.compile(r'[A-Za-z0-9_-]{1,128}')
_MODEL_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,127}')
_NAME = cli_agy._NAME
IMAGE_MIMES = ('image/png', 'image/jpeg', 'image/webp', 'image/gif')

# Tests inject a fake executable here (argv prefix list, e.g. [python, fake.py]).
QODER_COMMAND = None
_MODEL_LOCK = threading.Lock()
_MODEL_CACHE = {'at': 0, 'models': []}

OPTION_SCHEMA = [
    {'key': 'full_mode', 'type': 'select', 'default': 'acceptEdits', 'label': '完全访问时的权限模式',
     'choices': [['acceptEdits', 'acceptEdits：自动批准编辑工具'],
                 ['default', 'default：每次需要时询问'],
                 ['auto', 'auto：由 Qoder 的安全分类器判断'],
                 ['dontAsk', 'dontAsk：不询问，未预先允许的操作直接拒绝']],
     'hint': '工作台“只读”“聊天”模式下固定使用 dontAsk。'},
    {'key': 'approval', 'type': 'select', 'default': 'ask', 'label': '完全访问时需要审批的操作',
     'choices': [['ask', '逐次问我（在对话里弹出提问卡片）'],
                 ['allow', '全部自动允许'],
                 ['deny', '全部自动拒绝']],
     'hint': '只在工作台“完全访问”模式下生效。'},
    {'key': 'effort', 'type': 'select', 'default': '', 'label': '推理强度',
     'choices': [['', 'CLI 默认']] + [[value, value] for value in EFFORTS],
     'hint': '仅当 Qoder 会话公布对应配置项时设置；否则沿用 CLI 默认。'},
    {'key': 'resume', 'type': 'bool', 'default': True, 'label': '同一对话续接 Qoder 会话'},
]
INFO_COMMANDS = {'version': ['--version'], 'status': ['status']}
INFO_LABELS = {'version': '版本', 'status': '登录与账号', 'models': '可用模型'}
COMMANDS = [
    {'name': 'usage', 'label': '用量（原生页面）', 'description': 'Qoder CLI 的 /usage 只在交互终端里工作；本接入不读取登录凭据，余额请在 qoder.cn 账户页查看。',
     'mode': 'terminal', 'action': 'terminal', 'accepts_arguments': False},
]


class QoderError(Exception):
    def __init__(self, message, code='cli_qoder', rpc_code=None):
        super().__init__(message)
        self.code, self.rpc_code = code, rpc_code


def _home_candidates():
    home = Path.home()
    return [home / '.qoder-cn' / 'bin' / 'qoderclicn' / 'qoderclicn.exe',
            home / '.qoder-cn' / 'bin' / 'qoderclicn' / 'qoderclicn',
            home / '.qoder-cn' / 'bin' / 'qodercn' / 'qodercn.exe',
            home / '.qoder-cn' / 'bin' / 'qodercn' / 'qodercn']


def find_qoder():
    """argv prefix for the native China-build executable, or None.

    The global build has no campus credits on this account (it answers 403),
    so the China build is preferred.
    """
    if QODER_COMMAND:
        return list(QODER_COMMAND)
    override = os.environ.get('MODELWORKBENCH_QODER_CLI', '').strip()
    if override == '0':
        return None
    if override:
        return [override] if Path(override).is_file() else None
    for name in ('qodercn', 'qoderclicn', 'qodercli', 'qoder'):
        path = shutil.which(name)
        if path and (os.name != 'nt' or Path(path).suffix.lower() == '.exe'):
            return [path]
    for path in _home_candidates():
        if path.is_file():
            return [str(path)]
    return None


def available():
    return find_qoder() is not None


def child_env():
    env = cli_adapter_common.isolated_environment()
    env.update(NO_COLOR='1', PYTHONIOENCODING='utf-8')
    return env


def _creation_flags():
    return getattr(subprocess, 'CREATE_NO_WINDOW', 0)


# ---------------------------------------------------------------- options

def default_options():
    return {item['key']: cli_agy.copy_default(item['default']) for item in OPTION_SCHEMA}


def validate_options(values):
    return cli_agy.validate_options(values, schema=OPTION_SCHEMA, name='Qoder')


def load_options(data_dir):
    return cli_adapter_common.options(data_dir, 'qoder', OPTION_SCHEMA)


def save_options(data_dir, values):
    return cli_adapter_common.options(data_dir, 'qoder', OPTION_SCHEMA, values)


def mode_for(request_mode, options=None):
    if request_mode != 'full':
        return 'dontAsk'
    value = (options or {}).get('full_mode', 'acceptEdits')
    return value if value in MODES else 'acceptEdits'


def terminal_flags(item, model, options, effort):
    # The interactive China build accepts display names for catalog models,
    # while ACP selects the opaque modelId. Never translate approval=allow to bypass.
    # A saved chat may be opened before the first catalog refresh. The provider
    # snapshot then predates the effort check that populated the adapter cache.
    rows = list_models() if item.get('models_loaded') is False else item.get('models', [])
    row = next((r for r in rows if r.get('id') == model), {})
    name = (row.get('label') or model).split(' (', 1)[0].strip()
    if not _MODEL_ID.fullmatch(name):
        raise ValueError('Qoder 终端无法识别此模型名称，请刷新模型目录。')
    modes = {'default': 'default', 'acceptEdits': 'accept_edits', 'dontAsk': 'dont_ask', 'auto': 'auto'}
    mode = 'dont_ask' if options['approval'] == 'deny' else modes[options['full_mode']]
    flags = ['--model', name, '--permission-mode', mode]
    level = options.get('effort')
    if level and level in row.get('supported_reasoning_efforts', []):
        flags += ['--reasoning-effort', level]
    elif level and effort == level:
        raise ValueError('Qoder 当前模型没有公布所选推理档位，请刷新模型目录。')
    return flags


def describe(data_dir, chat_id=''):
    path = find_qoder()
    return {'cli': 'qoder', 'label': LABEL, 'available': path is not None,
            'executable': path[-1] if path else '', 'schema': OPTION_SCHEMA, 'values': load_options(data_dir),
            'mode_map': {'chat': 'dontAsk', 'read': 'dontAsk', 'full': '按「完全访问时的权限模式」'},
            'conversation_id': load_conversation(data_dir, chat_id) if chat_id else None,
            'info': list(map(list, INFO_LABELS.items())),
            'supports_input': True, 'supports_images': True, 'supports_steer': False,
            'mandatory_approval': (load_options(data_dir).get('approval', 'ask') == 'ask'),
            'managed_by_cli': ['工具与权限判断', '上下文与压缩', '原生登录与会话'],
            'limits': ['ACP 审批会转成提问卡片；补充默认在当前轮结束后作为下一轮发送。']}


# ---------------------------------------------------------------- ACP client

class _Acp:
    source = 'qoder'

    def __init__(self, command, cwd, env, emit, inbox=None, mode='full', options=None, awake=None):
        self.emit, self.inbox, self.mode, self.options, self.awake = emit, inbox, mode, options or default_options(), awake
        self.messages, self.tail = queue.Queue(maxsize=1024), deque(maxlen=24)
        self.next_id, self.session, self.text, self.tools, self.commands, self.config = 0, None, [], {}, set(), []
        self.accept_updates = False
        self.closed = False
        self.interrupting = False
        self.output_size, self.deadline, self.segment_start = 0, None, 0
        self.credits = None
        self.models = []
        self.modes = []
        self.process = subprocess.Popen(command + ['--acp'], cwd=cwd, env=env, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        creationflags=_creation_flags())
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.err_reader = threading.Thread(target=cli_agy._drain, args=(self.process.stderr, self.tail.append, 2000), daemon=True)
        self.reader.start(); self.err_reader.start()

    def _read(self):
        try:
            for raw in self.process.stdout:
                try:
                    event = json.loads(raw)
                except (ValueError, UnicodeError):
                    self.messages.put(QoderError('Qoder ACP 返回了无效 JSON。')); return
                self.messages.put(event)
                del raw, event
        except (OSError, ValueError):
            pass
        self.messages.put(None)

    def send(self, body):
        raw = (json.dumps(body, ensure_ascii=False, allow_nan=False) + '\n').encode('utf-8')
        try:
            self.process.stdin.write(raw); self.process.stdin.flush()
        except (OSError, ValueError):
            raise QoderError('Qoder ACP 输入通道已关闭。') from None

    def notify(self, method, params):
        self.send({'jsonrpc': '2.0', 'method': method, 'params': params})

    def _input(self):
        return self.inbox.take() if self.inbox is not None and getattr(self.inbox, 'enabled', False) else []

    def _queue_notes(self, notes):
        promote = {n.get('input_id') for n in notes if n.get('kind') == 'flush' and n.get('input_id')}
        if not hasattr(self, 'pending'):
            self.pending = []
        self.pending.extend(n for n in notes if n.get('kind', 'note') == 'note')
        for note in self.pending:
            if note.get('id') in promote:
                note['send_now'] = True

    def _take_followup(self):
        if not hasattr(self, 'pending'):
            self.pending = []
        queued, self.pending = self.pending, []
        return queued

    def _collect_notes(self):
        notes = self._input()
        if notes:
            self._queue_notes(notes)

    def request(self, method, params, timeout=30, collect_notes=False, ack_ids=None):
        self.next_id += 1; identity = self.next_id
        deadline = time.monotonic() + timeout if timeout else None
        next_input_poll = 0
        self.send({'jsonrpc': '2.0', 'id': identity, 'method': method, 'params': params})
        if ack_ids:
            self.emit('input_ack', ids=ack_ids)
        while True:
            if (deadline and time.monotonic() > deadline) or (self.deadline and time.monotonic() > self.deadline):
                if self.session:
                    self.notify('session/cancel', {'sessionId': self.session})
                raise QoderError('Qoder ACP 等待超过本轮上限。', 'cli_qoder_timeout')
            if collect_notes and time.monotonic() >= next_input_poll:
                self._collect_notes()
                next_input_poll = time.monotonic() + 0.05
            try:
                event = self.messages.get(timeout=0.05)
            except queue.Empty:
                continue
            if event is None:
                raise QoderError('Qoder ACP 在最终回执前退出。', 'cli_qoder_exit')
            if isinstance(event, BaseException):
                raise event
            if not isinstance(event, dict):
                raise QoderError('Qoder ACP 回执不是对象。')
            if event.get('method'):
                self._event(event)
                continue
            if event.get('id') != identity:
                raise QoderError('Qoder ACP 返回了不匹配的请求编号。')
            if 'error' in event:
                err = event['error'] if isinstance(event['error'], dict) else {}
                raise QoderError('Qoder ACP 请求失败：' + cli_agy.redact(err.get('message', '未知错误')),
                                 'cli_qoder_rpc', err.get('code'))
            if not isinstance(event.get('result'), dict):
                raise QoderError('Qoder ACP 缺少有效结果。')
            return event['result']

    def _event(self, event):
        method, params = event['method'], event.get('params') or {}
        if 'id' in event:
            if method == 'session/request_permission' and (not self.session or params.get('sessionId') == self.session):
                result = self._permission(params)
                self.send({'jsonrpc': '2.0', 'id': event['id'], 'result': result})
            else:
                self.send({'jsonrpc': '2.0', 'id': event['id'], 'error': {'code': -32601, 'message': 'Client method not supported'}})
            return
        if method != 'session/update' or (self.session and params.get('sessionId') != self.session):
            return
        update = params.get('update') or {}; kind = update.get('sessionUpdate')
        if kind == 'available_commands_update':
            self.commands = {r['name'] for r in update.get('availableCommands', []) if isinstance(r, dict) and isinstance(r.get('name'), str)}
        elif kind == 'config_option_update':
            self.config = update.get('configOptions') or []
        if not self.accept_updates:
            return
        if kind == 'agent_thought_chunk':
            # The CLI shows this reasoning summary to its own user; keep it as a thought, never as reply text.
            content = update.get('content') or {}
            if content.get('type') == 'text' and isinstance(content.get('text'), str) and content['text']:
                tracker = self._thoughts()
                if not tracker.active:
                    self.segment()  # text shown before this thought keeps its place
                tracker.add(content['text'])
            return
        if kind in ('agent_message_chunk', 'tool_call', 'tool_call_update', 'plan'):
            self.finish_thought()
        if kind == 'agent_message_chunk':
            content = update.get('content') or {}
            if content.get('type') == 'text' and isinstance(content.get('text'), str):
                part = content['text']; self.output_size += len(part)
                if self.output_size > MAX_OUTPUT:
                    raise QoderError('Qoder 回复超过宿主归档预算。')
                self.text.append(part); self.emit('delta', text=part)
        elif kind in ('tool_call', 'tool_call_update'):
            self._tool_event(update)
        elif kind == 'plan':
            self._plan_event(update)

    def _thoughts(self):
        tracker = getattr(self, 'thought', None)
        if tracker is None:
            tracker = self.thought = cli_adapter_common.ThoughtTracker(self.emit)
        return tracker

    def finish_thought(self):
        """Close an open reasoning summary (ACP agent_thought_chunk) as a display-only thought segment."""
        tracker = getattr(self, 'thought', None)
        if tracker is not None:
            tracker.finish()

    def segment(self):
        self.finish_thought()
        text = ''.join(self.text[getattr(self, 'segment_start', 0):])
        self.segment_start = len(self.text)
        if text.strip():
            self.emit('text', text=text, segment={'final': False})

    def _plan_event(self, update):
        arguments = cli_adapter_common.acp_plan_arguments(update)
        if arguments is None:
            return
        if not getattr(self, 'plan_call_id', None):
            self.plan_call_id = self.source + '-plan-' + uuid.uuid4().hex
        self.emit('tool', name='cli_plan', call_id=self.plan_call_id, status='complete',
                  arguments=arguments, result={'ok': True})

    def _tool_event(self, update):
        identity = update.get('toolCallId')
        if not isinstance(identity, str) or not identity or len(identity) > 300:
            return
        if identity not in self.tools and getattr(self, 'text', None):
            self.segment()
        tool = self.tools.setdefault(identity, {})
        for key in ('name', 'kind', 'title', 'status', 'locations', 'rawOutput', 'content'):
            if update.get(key) is not None:
                tool[key] = cli_agy.tool_preview(update[key])
        raw = update.get('rawInput')
        if raw is not None:
            tool['input'] = cli_agy.tool_preview(raw)
        if update.get('title') and 'initial_title' not in tool:
            tool['initial_title'] = tool['title']
        name = str(tool.get('name') or tool.get('initial_title') or tool.get('kind') or 'tool')[:180]
        arguments = {'source': self.source, 'tool': name, 'input': tool.get('input', {})}
        if tool.get('title') and tool['title'] != name:
            arguments['title'] = tool['title']
        if tool.get('locations'):
            arguments['locations'] = tool['locations']
        status = {'completed': 'complete', 'failed': 'error'}.get(tool.get('status'), 'running')
        payload = {'name': self.source + '·' + name, 'arguments': arguments, 'call_id': identity, 'status': status}
        if status in ('complete', 'error'):
            output = tool.get('rawOutput')
            if output is None:
                blocks = tool.get('content') or []
                parts = [b.get('content') for b in blocks if isinstance(b, dict) and b.get('type') == 'content']
                if parts and len(parts) == len(blocks) and all(isinstance(p, dict) and p.get('type') == 'text' for p in parts):
                    output = '\n'.join(p.get('text', '') for p in parts)
                else:
                    output = blocks
            if status == 'error':
                message = output.get('message') or output.get('error') if isinstance(output, dict) else output
                if not isinstance(message, str):
                    message = json.dumps(message, ensure_ascii=False) if message else ''
                payload['result'] = {'ok': False, 'error': {'message': message or '原生工具报告失败。'}}
            else:
                payload['result'] = {'ok': True, 'result': {'output': output}}
        self.emit('tool', **payload)

    def _permission(self, params):
        options = [r for r in params.get('options', []) if isinstance(r, dict) and isinstance(r.get('optionId'), str) and isinstance(r.get('name'), str)]
        cancelled = {'outcome': {'outcome': 'cancelled'}}
        if self.mode != 'full' or self.options.get('approval') == 'deny':
            rejected = next((r for r in options if r.get('kind') in ('reject_once', 'reject_always')), None)
            return {'outcome': {'outcome': 'selected', 'optionId': rejected['optionId']}} if rejected else cancelled
        if self.mode == 'full' and self.options.get('approval') == 'allow':
            allowed = (next((r for r in options if r.get('kind') == 'allow_always'), None)
                       or next((r for r in options if r.get('kind') == 'allow_once'), None))
            return {'outcome': {'outcome': 'selected', 'optionId': allowed['optionId']}} if allowed else cancelled
        if self.inbox is None or not getattr(self.inbox, 'enabled', False) or not options:
            return cancelled
        tool = params.get('toolCall') or {}
        question = 'Qoder 请求审批：' + str(tool.get('title') or '请选择')
        if tool.get('rawInput'):
            question += '\\n' + cli_agy.redact(json.dumps(tool['rawInput'], ensure_ascii=False), 1500)
        labels = [r['name'][:200] for r in options]
        if len(set(labels)) != len(labels):
            return cancelled
        identity = 'qoder-ask-' + uuid.uuid4().hex[:12]
        arguments = {'question': question[:4000], 'options': labels[:6], 'interaction_kind': 'permission'}
        origin = tool.get('toolCallId')
        ownership = {'parent_call_id': origin} if isinstance(origin, str) and 0 < len(origin) <= 300 else {}
        self._queue_notes(self._input())
        self.emit('tool', name='ask_user', arguments=arguments, call_id=identity, status='waiting', **ownership)
        held = self.awake is not None and getattr(self.awake, 'active', False)
        if held: self.awake.release()
        answer = None
        try:
            while self.process.poll() is None:
                if self.deadline and time.monotonic() > self.deadline:
                    break
                answer = self._answer_for(identity)
                if answer is not None:
                    break
                time.sleep(0.05)
        finally:
            if held: self.awake.acquire()
        if answer is None:
            self.emit('tool', name='ask_user', arguments=arguments, call_id=identity, status='error',
                      result={'ok': False, 'error': {'message': 'Qoder 已退出或等待到限。'}}, **ownership)
            return cancelled
        match = next((r for r in options if answer['text'].strip() in (r['name'], r['optionId'])), None)
        self.emit('input_ack', ids=[answer['id']])
        self.emit('tool', name='ask_user', arguments=arguments, call_id=identity, status='complete',
                  result={'ok': True, 'result': {'answer': answer['text'], 'from': 'user', 'accepted': match is not None}}, **ownership)
        if not match:
            self.emit('status', text='Qoder 审批只接受列出的选项；自由文本未被当作授权，已取消选择。')
            return cancelled
        return {'outcome': {'outcome': 'selected', 'optionId': match['optionId']}}

    def _answer_for(self, identity):
        answer = None
        notes = self._input()
        self._queue_notes(notes)
        for note in notes:
            if note.get('kind') != 'answer':
                continue
            if answer is None and note.get('question_id') == identity:
                answer = note
            else:
                self.emit('status', text='这条回答不属于当前等待的问题，未提交给工具。')
        return answer

    def close(self, *, cancel=True):
        if self.closed:
            return self.process.returncode
        self.closed = True
        self.accept_updates = False
        try:
            if self.session and self.process.poll() is None:
                if cancel:
                    self.notify('session/cancel', {'sessionId': self.session})
                self.deadline = None
                self.request('session/close', {'sessionId': self.session}, timeout=2)
        except (QoderError, OSError):
            pass
        try:
            self.process.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.process.kill(); self.process.wait(timeout=5)
        finally:
            for stream in (self.process.stdout, self.process.stderr):
                try: stream.close()
                except (OSError, ValueError): pass
            self.reader.join(timeout=1); self.err_reader.join(timeout=1)
        return self.process.returncode


# ---------------------------------------------------------------- models

def _select_model_efforts(client, session, model, state, *, timeout=30):
    # Qoder publishes the selected model's controls in a config_option_update
    # before the set_model reply. An earlier model's controls must never carry over.
    client.config = []
    reply = client.request('session/set_model', {'sessionId': session, 'modelId': model}, timeout=timeout)
    configs = reply.get('configOptions', client.config)
    if not configs and (state.get('models') or {}).get('currentModelId') == model:
        configs = state.get('configOptions') or []
    option = next((c for c in configs if isinstance(c, dict) and c.get('id') == 'reasoning_effort'), {})
    offered = {o.get('value') for o in option.get('options', []) if isinstance(o, dict)}
    levels = [level for level in EFFORTS if level in offered]
    default = option.get('currentValue')
    return levels, default if default in levels else ''


def _model_rows(result):
    models = (result.get('models') or {}).get('availableModels') if isinstance(result, dict) else None
    rows = []
    for row in models if isinstance(models, list) else []:
        if not isinstance(row, dict):
            continue
        identity = row.get('modelId')
        name = row.get('name') if isinstance(row.get('name'), str) else identity
        if not isinstance(identity, str) or not _MODEL_ID.fullmatch(identity):
            continue
        label = name or identity
        folded = label.lower()
        family = next((name for name in ('qwen', 'minimax', 'stepfun', 'deepseek', 'glm', 'kimi')
                       if name in folded), 'unknown')
        tier = ('fast' if 'flash' in folded else
                'flagship' if any(word in folded for word in ('max', 'pro', 'k3.1-pro')) else 'balanced')
        # The CLI's own model list marks these as reasoning + vision models.
        rows.append({'id': identity, 'label': label, 'default': identity == 'auto',
                     'family': family, 'tier': tier,
                     'capabilities': ['text', 'tools', 'image_input']})
    return rows


def _cache_path():
    """On-disk catalog so a fresh backend/猫娘 process sees the same models without a CLI start."""
    try:
        import providers
        data = getattr(providers, '_DATA', None)
    except Exception:  # noqa: BLE001 - a cache is optional
        data = None
    return Path(data) / 'cli-home' / 'qoder-models.json' if data else None


def _has_effort_catalog(rows):
    # An empty list of tiers is a real declaration for Auto/Fast. An absent field
    # is the older cache which only recorded model IDs.
    return bool(rows) and all(isinstance(row.get('supported_reasoning_efforts'), list) for row in rows)


def _seed_from_disk():
    """Called under _MODEL_LOCK; bootstrap exposes old IDs without starting a CLI."""
    if _has_effort_catalog(_MODEL_CACHE['models']):
        return
    path = _cache_path()
    if path is None or not path.is_file():
        return
    try:
        with path.open('r', encoding='utf-8') as stream:
            document = json.load(stream)
            age = max(0.0, time.time() - os.fstat(stream.fileno()).st_mtime)
    except (OSError, ValueError):
        return
    rows = document.get('models') if isinstance(document, dict) else None
    if not isinstance(rows, list) or document.get('version') not in (1, 2):
        return
    rows = [row for row in rows if isinstance(row, dict) and isinstance(row.get('id'), str)][:200]
    if rows:
        # A second process can use a freshly upgraded disk cache immediately.
        at = time.monotonic() - age if _has_effort_catalog(rows) else 0
        _MODEL_CACHE.update(at=at, models=rows)


def _save_disk(rows):
    path = _cache_path()
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
        temporary.write_text(json.dumps({'version': 2, 'models': rows}, ensure_ascii=False), encoding='utf-8')
        os.replace(temporary, path)
    except OSError:
        pass


def list_models(refresh=False, timeout=30):
    """Ask ACP for the account's real model ids (the ``--list-models`` text is display names)."""
    with _MODEL_LOCK:
        _seed_from_disk()
        if not refresh and _has_effort_catalog(_MODEL_CACHE['models']) and time.monotonic() - _MODEL_CACHE['at'] < 300:
            return [dict(row) for row in _MODEL_CACHE['models']]
        base = find_qoder()
        if not base:
            if refresh:
                raise ValueError('未找到 Qoder CLI，原模型目录保留。')
            return [dict(row) for row in _MODEL_CACHE['models']]
        client = None
        try:
            client = _Acp(base, tempfile.gettempdir(), child_env(), lambda *a, **k: None)
            hello = client.request('initialize', {'protocolVersion': 1,
                                                  'clientCapabilities': {'fs': {'readTextFile': False, 'writeTextFile': False}, 'terminal': False},
                                                  'clientInfo': {'name': 'ModelWorkbench', 'version': '1'}}, timeout=timeout)
            if hello.get('protocolVersion') != 1:
                raise QoderError('Qoder ACP 协议版本不匹配。')
            state = client.request('session/new', {'cwd': str(Path(tempfile.gettempdir()).resolve()), 'mcpServers': []}, timeout=timeout)
            identity = state.get('sessionId')
            rows = _model_rows(state)
            if isinstance(identity, str) and _SESSION_ID.fullmatch(identity):
                client.session = identity
                try:
                    deadline = time.monotonic() + timeout
                    for row in rows:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise QoderError('Qoder 模型档位目录查询超时。')
                        levels, default = _select_model_efforts(client, identity, row['id'], state, timeout=remaining)
                        row['supported_reasoning_efforts'] = levels
                        row['default_reasoning_effort'] = default
                finally:
                    try:
                        client.request('session/delete', {'sessionId': identity}, timeout=5)
                    except QoderError:
                        pass
                    client.session = None
            if not rows or not _has_effort_catalog(rows):
                raise QoderError('Qoder 未返回可用模型目录；请确认已登录校园账号。')
            _MODEL_CACHE.update(at=time.monotonic(), models=rows)
            _save_disk(rows)
        except (QoderError, OSError, ValueError):
            if refresh:
                raise ValueError('Qoder 模型目录查询失败，请确认本机登录与网络。') from None
        finally:
            if client:
                client.close()
        return [dict(row) for row in _MODEL_CACHE['models']]


def cached_models():
    """In-memory rows, else the last on-disk catalog; never starts the CLI."""
    with _MODEL_LOCK:
        _seed_from_disk()
        return [dict(row) for row in _MODEL_CACHE['models']]


def models_cached():
    return _has_effort_catalog(cached_models())


def info(what, timeout=30, *, data_dir=None, item=None, workspace=None):
    if what not in INFO_LABELS:
        raise ValueError('不支持的 Qoder 查询。')
    base = find_qoder()
    if base is None:
        return {'ok': False, 'text': '未找到 Qoder CLI。'}
    if what == 'models':
        try:
            rows = list_models(refresh=True, timeout=timeout)
        except ValueError as error:
            return {'ok': False, 'text': str(error)}
        return {'ok': True, 'text': '\\n'.join(row['label'] + ' · ' + row['id'] for row in rows) or 'Qoder 未列出模型。'}
    return cli_adapter_common.info_command(base + INFO_COMMANDS[what], [], env=child_env(), timeout=timeout,
                                           cwd=str(workspace or tempfile.gettempdir()))


# ---------------------------------------------------------------- sessions

def _session_path(data_dir, chat_id):
    if not isinstance(chat_id, str) or not _CHAT_ID.fullmatch(chat_id):
        return None
    return Path(data_dir) / 'cli-sessions' / 'qoder' / (chat_id + '.json')


def load_conversation(data_dir, chat_id):
    record = cli_adapter_common.session_record(data_dir, 'qoder', chat_id)
    identity = record.get('conversation_id')
    return identity if isinstance(identity, str) and _SESSION_ID.fullmatch(identity) else None


def save_conversation(data_dir, chat_id, conversation_id, model='', **metadata):
    return cli_adapter_common.save_session(data_dir, 'qoder', chat_id, conversation_id, model,
                                           metadata.get('binding', ''), metadata.get('rules_hash', ''))


def forget_conversation(data_dir, chat_id):
    cli_adapter_common.forget_session(data_dir, 'qoder', chat_id)


def external_conversations(data_dir, limit=100, include_bound=False):
    return []


# ---------------------------------------------------------------- request

def _blocks(request):
    return _content_blocks(request.get('messages', [{}])[-1].get('content', ''))


def _content_blocks(content):
    if isinstance(content, str):
        return [{'type': 'text', 'text': content}] if content.strip() else []
    result = []
    for block in content if isinstance(content, list) else []:
        if block.get('type') == 'text' and isinstance(block.get('text'), str):
            result.append({'type': 'text', 'text': block['text']})
        elif block.get('type') == 'image' and block.get('mime') in IMAGE_MIMES and isinstance(block.get('data'), str):
            result.append({'type': 'image', 'mimeType': block['mime'], 'data': block['data']})
        else:
            raise QoderError('Qoder ACP 不支持本次附件格式；未发送模型请求。')
    return result


def _followup_blocks(notes):
    header = '[执行中收到的用户补充]\n'
    if not any(note.get('blocks') for note in notes):
        return [{'type': 'text', 'text': header + '\n\n'.join(n['text'] for n in notes if n.get('text'))}]
    blocks = [{'type': 'text', 'text': header}]
    for note in notes:
        blocks.extend(_content_blocks(note.get('text', '')))
        blocks.extend(_content_blocks(note.get('blocks', [])))
    return blocks


def _select_model(state, model):
    rows = _model_rows(state)
    for row in rows:
        if row['id'] == model:
            return row['id']
    # Accept the human-readable `--list-models` name as well.
    folded = model.strip().lower()
    for row in rows:
        if row['label'].strip().lower() == folded or row['label'].split(' (')[0].strip().lower() == folded:
            return row['id']
    return None


def _run(request, emit, item, inbox=None, rules='', awake=None, linked=None, probe_timeout=None):
    base = find_qoder()
    if not base:
        raise QoderError('未找到 Qoder CLI；请先安装中国版 qodercn 后重试。', 'cli_qoder_missing')
    model = request.get('model', '')
    if not isinstance(model, str) or not _MODEL_ID.fullmatch(model):
        raise QoderError('Qoder 模型名无效。', 'cli_qoder_model')
    cwd = str(Path(request['workspace']).resolve())
    if not Path(cwd).is_dir():
        raise QoderError('Qoder 工作目录不存在。', 'cli_qoder_workspace')
    data_dir, chat_id = request['data_dir'], request.get('chat_id', '')
    import reasoning_effort
    options = reasoning_effort.cli_options(load_options(data_dir), request.get('effort', ''), 'qoder')
    binding = cli_adapter_common.source_binding(item)
    record = cli_adapter_common.session_record(data_dir, 'qoder', chat_id) if options.get('resume', True) else {}
    session = record.get('conversation_id') if isinstance(record.get('conversation_id'), str) else None
    if session and (record.get('binding') and record['binding'] != binding
                    or record.get('model') and record['model'] != model):
        session = None
        emit('status', text='来源或模型绑定已变化，本轮建立独立 Qoder 会话；原历史保留。')
    client = _Acp(base, cwd, child_env(), emit, inbox if request.get('cli_input') is True else None,
                  request.get('mode', 'full'), options, awake)
    try:
        if probe_timeout is not None:
            client.deadline = time.monotonic() + probe_timeout
        hello = client.request('initialize', {'protocolVersion': 1,
                                              'clientCapabilities': {'fs': {'readTextFile': False, 'writeTextFile': False}, 'terminal': False},
                                              'clientInfo': {'name': 'ModelWorkbench', 'version': '1'}})
        capabilities = hello.get('agentCapabilities') or {}
        if hello.get('protocolVersion') != 1:
            raise QoderError('Qoder ACP 协议版本不匹配。')
        if session:
            client.session = session
            method = 'session/resume' if 'resume' in capabilities.get('sessionCapabilities', {}) else 'session/load'
            state = client.request(method, {'sessionId': session, 'cwd': cwd, 'mcpServers': []})
        else:
            state = client.request('session/new', {'cwd': cwd, 'mcpServers': []})
            session = state.get('sessionId')
            if not isinstance(session, str) or not _SESSION_ID.fullmatch(session):
                raise QoderError('Qoder 返回了无效会话编号。')
            client.session = session
        selected = _select_model(state, model)
        if not selected:
            # A resumed session may omit the model list; ask once for the account catalog.
            rows = list_models()
            selected = next((row['id'] for row in rows
                             if row['id'] == model or row['label'].split(' (')[0].strip().lower() == model.strip().lower()), None)
        if not selected:
            raise QoderError('所选模型不在 Qoder 当前目录中；请刷新模型目录。', 'cli_qoder_model')
        levels, _ = _select_model_efforts(client, session, selected, state)
        level = options.get('effort')
        if level in levels:
            client.request('session/set_config_option', {'sessionId': session, 'configId': 'reasoning_effort',
                                                         'value': level})
        elif level and request.get('effort') == level:
            raise QoderError('Qoder 当前模型没有公布所选推理档位，请刷新模型目录。', 'cli_qoder_effort')
        mode = mode_for(request.get('mode', 'full'), options)
        client.request('session/set_mode', {'sessionId': session, 'modeId': mode})
        composed = cli_rules.compose(LABEL, model, cwd, request.get('mode', 'full'), rules)
        rule_hash = hashlib_sha(composed)
        blocks = _blocks(request)
        if not blocks:
            raise QoderError('Qoder 消息为空。')
        if request.get('cli_command'):
            raise QoderError('Qoder 的原生命令尚未接入；本轮未发送。', 'cli_qoder_command')
        if composed and (not session or record.get('rules_hash') != rule_hash):
            blocks.insert(0, {'type': 'text', 'text': '[工作台本轮上下文]\n' + composed + '\n[用户要求]'})
        link_note = cli_links.note(linked or [], full=cli_links.needs_full(linked or [], session))
        if link_note:
            blocks.insert(0, {'type': 'text', 'text': link_note})
        save_conversation(data_dir, chat_id, session, model, binding=binding, rules_hash=rule_hash)
        emit('status', text='已交给 Qoder ACP，模式 ' + mode + '；使用 Qoder 原生登录。')
        client.accept_updates = True
        timeout = probe_timeout if probe_timeout is not None else 0
        if client.deadline is None:
            client.deadline = time.monotonic() + timeout if timeout else None
        turns, ack_ids = 0, None
        while True:
            turns += 1
            response = client.request('session/prompt', {'sessionId': session, 'prompt': blocks},
                                      timeout=0, collect_notes=True, ack_ids=ack_ids)
            reason = response.get('stopReason')
            credits = ((response.get('_meta') or {}).get('quota') or {}).get('total_credits')
            if isinstance(credits, (int, float)) and credits > 0:
                client.credits = float(credits)
                emit('status', text='本轮 Qoder 消耗约 %.4f Credits。' % client.credits)
            if reason != 'end_turn':
                raise QoderError('Qoder 本轮结束原因：' + str(reason), 'cli_qoder_incomplete')
            client._queue_notes(client._input())
            if not getattr(client, 'pending', []):
                break
            client.segment()
            notes = client._take_followup()
            blocks = _followup_blocks(notes)
            ack_ids = [r['id'] for r in notes]
        if client.process.poll() not in (None, 0):
            raise QoderError('Qoder 进程非零退出。', 'cli_qoder_exit')
        client.finish_thought()
        final = ''.join(client.text[client.segment_start:])
        if not final.strip():
            raise QoderError('Qoder ACP 没有返回文字；未报告成功。', 'cli_qoder_empty')
        # Qoder answers session/close by ending the process with a non-zero code
        # on some builds; the prompt result is the terminal evidence, not teardown.
        client.close(cancel=False)
        save_conversation(data_dir, chat_id, session, model, binding=binding, rules_hash=rule_hash)
        cli_links.mark_sent(linked or [], session)
        emit('result', text=final, returned_model=model, steps=turns, usage={},
             completion_basis='cli_terminal_only', native_stop_reason='end_turn')
        return 0
    finally:
        client.close()


def hashlib_sha(text):
    import hashlib
    return hashlib.sha256(text.encode('utf-8')).hexdigest() if text else ''


def run(request, emit, item, inbox=None, rules='', awake=None, linked=None):
    try:
        return _run(request, emit, item, inbox, rules, awake, linked)
    except (QoderError, OSError, ValueError, subprocess.SubprocessError) as error:
        emit('error', code=getattr(error, 'code', 'cli_qoder'), stage='execution', text=cli_agy.redact(str(error)))
        return 1


def probe(item, model, data_dir, timeout=PROBE_TIMEOUT, effort=''):
    events = []

    def emit(kind, **values):
        events.append({'type': kind, **values})

    request = {'workspace': str(Path(data_dir)), 'model': model, 'data_dir': data_dir, 'chat_id': '',
               'mode': 'read', 'messages': [{'role': 'user', 'content': 'Reply with exactly: OK'}], 'effort': effort}
    started = time.monotonic()
    try:
        code = _run(request, emit, item, None, '', None, None, probe_timeout=timeout)
    except (QoderError, OSError, ValueError, subprocess.SubprocessError) as error:
        return {'ok': False, 'error_type': 'QoderProbe', 'error': cli_agy.redact(str(error)),
                'latency_ms': int((time.monotonic() - started) * 1000)}
    latency = int((time.monotonic() - started) * 1000)
    result = next((event for event in events if event['type'] == 'result'), None)
    if code != 0 or not result:
        error = next((event for event in events if event['type'] == 'error'), {})
        return {'ok': False, 'error_type': 'QoderProbe', 'error': error.get('text', 'Qoder 探测未完成。'),
                'latency_ms': latency}
    return {'ok': True, 'returned_model': result.get('returned_model') or model, 'requested_model': model,
            'status': 'completed', 'stop_reason': 'end_turn', 'reply': _clip(str(result.get('text') or ''), 200),
            'latency_ms': latency, 'usage': result.get('usage') or {}}
