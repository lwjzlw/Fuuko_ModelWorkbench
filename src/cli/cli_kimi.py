"""Kimi Code ACP adapter; no terminal credential files are read here.

Wire/reference baseline: MoonshotAI/kimi-code commit
2c73f3f50af4fa7f2540ca0d2e33b07a1408e3a7, packages/acp-server.
Native login is delegated to the genuine CLI. API sessions use a private MW
home and an environment reference to a per-run gateway token, never an API key
in TOML.

Mid-run user notes: Kimi 2.5.3's ACP rejects a second ``session/prompt`` while a
turn is active ("another turn is already in progress") and exposes no steer
method, although its engine can steer. "Send now" (the default ``supplement``
option) therefore cancels the active turn with ``session/cancel`` -- completed
steps stay in the session -- and sends the note as the next prompt right away.
With ``supplement=queue`` notes wait for the turn to end, as before.
"""
from __future__ import annotations

from collections import deque
from contextlib import nullcontext
import copy
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import threading
import time
import tomllib
import uuid

import cli_adapter_common as common
import cli_agy
import cli_links
import cli_rules
import local_settings
from cli_gateway import Gateway

PROTOCOL, LABEL = 'cli_kimi', 'Kimi Code CLI'
SUPPORTS_INPUT = True  # Permission/question replies and follow-up prompts.
SUPPORTS_IMAGES = True
SUPPORTS_STEER = False
SEND_NOW_MODE = 'interrupt'  # "Send now" ends the active turn early; it is not in-turn steering.
KIMI_COMMAND = None  # Tests inject [python, fake ACP server].
MAX_OUTPUT = 4 * 1024 * 1024
_ID = re.compile(r'[A-Za-z0-9_-]{1,128}')
_MODEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,199}')
_MODELS_CACHE = {'at': 0.0, 'models': []}
_MODELS_LOCK = threading.RLock()
_PROVIDER_TYPES = {'chat_completions': 'openai', 'responses': 'openai_responses', 'anthropic': 'anthropic'}

OPTION_SCHEMA = [
    {'key': 'full_mode', 'type': 'select', 'default': 'default', 'label': '完全访问时的 Kimi 模式',
     'choices': [['default', 'default：每次询问（仅只读自动）'],
                 ['yolo', 'yolo：常规编辑和命令自动执行，高风险操作与提问仍询问'],
                 ['auto', 'auto：全部自动执行，不询问审批（含高风险命令）'],
                 ['plan', 'plan：仅分析和计划，不改动']],
     'hint': '聊天/只读始终使用 plan，不会自动批准。yolo 自动放行常规操作但保留提问；auto 全部自动执行；均不会申请管理员权限。'},
    {'key': 'approval', 'type': 'select', 'default': 'ask', 'label': '需要审批的操作',
     'choices': [['ask', '在工作台询问'],
                 ['allow', '自动允许（仅完全访问模式）'],
                 ['deny', '拒绝']],
     'hint': '只在工作台“完全访问”模式下生效；选“自动允许”会自动批准工具审批，Kimi 提出的选择问题和计划审阅仍会转给用户。不会把普通 full 等同于管理员权限。'},
    {'key': 'effort', 'type': 'select', 'default': 'high', 'label': '思考强度',
     'choices': [['', 'CLI 默认'], ['off', '关闭'], ['on', '开启'], ['low', 'low'], ['medium', 'medium'],
                 ['high', 'high'], ['max', 'max']],
     'hint': '仅采用当前 ACP 模型实际公布的值；不支持时说明并沿用 CLI 默认。'},
    {'key': 'supplement', 'type': 'select', 'default': 'now', 'label': '运行中补充',
     'choices': [['now', '立即发送：打断当前轮次，已完成的步骤保留，补充马上作为下一轮'],
                 ['queue', '排队：等当前轮次自然结束后再发送']],
     'hint': 'Kimi 的 ACP 不支持在一轮中途插话，“立即发送”靠结束当前轮次实现，正在执行的命令会被中止。'
             '审批和提问的回答不受影响，始终即时送达。'},
    {'key': 'resume', 'type': 'bool', 'default': True, 'label': '同一聊天续接 Kimi 会话'},
    {'key': 'add_dirs', 'type': 'lines', 'default': [], 'label': '附加工作目录',
     'hint': 'ACP 仅新建会话采用；修改后需要新建 CLI 上下文。'},
    {'key': 'api_context_tokens', 'type': 'int', 'default': 262144, 'min': 4096, 'max': 10000000,
     'label': 'API 模型后备窗口（token）',
     'hint': '仅来源未声明窗口时使用；请与实际 API 限制一致。原生登录使用 CLI 自己的配置。'},
    {'key': 'timeout_seconds', 'type': 'int', 'default': 0, 'min': 0, 'max': 86400,
     'label': '单轮等待上限（秒）', 'hint': '0 为不限时；可随时停止。配置握手另有限时。'},
]
INFO_COMMANDS = {'version': ['--version'], 'providers': ['provider', 'list']}
INFO_LABELS = {'version': '版本', 'providers': '原生来源与默认模型'}
COMMANDS = [
    {'name': name, 'label': label, 'description': '通过 Kimi ACP 内建命令读取；不作为普通模型提示发送。',
     'mode': 'native', 'action': 'run_command', 'accepts_arguments': False}
    for name, label in [('usage', '原生用量'), ('mcp', '原生 MCP 状态'), ('tasks', '原生后台任务')]
] + [
    {'name': 'kimi-help', 'label': 'Kimi 原生命令帮助', 'description': '调用 ACP /help，列出实际版本的命令与技能。',
     'mode': 'native', 'action': 'run_command', 'accepts_arguments': False},
    {'name': 'kimi-status', 'label': 'Kimi 原生状态', 'description': '调用 ACP /status，读取实际原生会话。',
     'mode': 'native', 'action': 'run_command', 'accepts_arguments': False},
    {'name': 'skills', 'label': '列出本轮可用技能', 'description': '读取当前项目和来源的 ACP 技能目录。',
     'mode': 'native', 'action': 'run_command', 'accepts_arguments': False},
    {'name': 'skill', 'label': '调用 Kimi 原生技能', 'description': '按 /skills 列出的名称调用，可在名称后附任务。',
     'mode': 'native', 'action': 'run_command', 'accepts_arguments': True, 'usage': '/skill 技能名 [任务]'},
    {'name': 'fork', 'label': '分叉当前 Kimi 会话', 'description': '保留原生会话，将当前 MW 聊天的后续轮次绑定到新分支。',
     'mode': 'native', 'action': 'run_command', 'accepts_arguments': False},
    {'name': 'compact', 'label': '原生压缩', 'description': 'Kimi 2.4.1 ACP 只确认后台压缩已启动；当前逐轮宿主不能确认其完成，请在 Kimi 终端执行。',
     'mode': 'terminal', 'action': 'terminal', 'accepts_arguments': True},
] + [
    {'name': name, 'label': '/' + name, 'description': '该功能尚无工作台已验证的 ACP 映射，请在 Kimi 终端使用；未发送模型请求。',
     'mode': 'terminal', 'action': 'terminal', 'accepts_arguments': True}
    for name in ('login', 'logout', 'provider', 'agents', 'export', 'doctor')
]
_NATIVE_COMMANDS = {'usage': 'usage', 'mcp': 'mcp', 'tasks': 'tasks', 'kimi-help': 'help', 'kimi-status': 'status'}
# Kimi advertises its bundled skills without the "skill:" prefix. Only offer
# recognized bundled names and namespaced project/user skills as skills.
_BUNDLED_SKILLS = {'check-kimi-code-docs', 'import-from-cc-codex', 'mcp-config', 'sub-skill',
                   'sub-skill.consolidate', 'sub-skill.review', 'update-config', 'write-goal'}


def _skill_names(commands):
    return sorted(name for name in commands if name in _BUNDLED_SKILLS or
                  (name.startswith('skill:') and re.fullmatch(r'skill:[^\s/\x00-\x1f]{1,180}', name)))


class KimiError(Exception):
    def __init__(self, message, code='cli_kimi', rpc_code=None):
        super().__init__(message)
        self.message, self.code, self.rpc_code = message, code, rpc_code


def find_kimi():
    if KIMI_COMMAND is not None:
        return list(KIMI_COMMAND)
    executable, _ = local_settings.kimi_cli()
    found = str(executable) if executable.is_file() else shutil.which(str(executable))
    return [found] if found else None


def available():
    return find_kimi() is not None


def default_options():
    return {entry['key']: copy.deepcopy(entry['default']) for entry in OPTION_SCHEMA}


def validate_options(values):
    return cli_agy.validate_options(values, OPTION_SCHEMA, 'Kimi')


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(temp, path)


def load_options(data_dir):
    path = Path(data_dir) / 'cli-settings' / 'kimi.json'
    if not path.exists():
        return default_options()
    try:
        if path.stat().st_size > 32768:
            raise ValueError('Kimi 设置文件过大。')
        value = json.loads(path.read_text(encoding='utf-8'))
        return validate_options(value.get('options', value) if isinstance(value, dict) else value)
    except (OSError, ValueError) as error:
        raise ValueError('无法读取 Kimi 设置：' + str(error)) from None


def save_options(data_dir, values):
    values = validate_options(values)
    _write(Path(data_dir) / 'cli-settings' / 'kimi.json', {'version': 1, 'options': values})
    return values


def _binding_path(data_dir, chat_id):
    return Path(data_dir) / 'cli-sessions' / 'kimi' / (chat_id + '.json') if isinstance(chat_id, str) and _ID.fullmatch(chat_id) else None


def _binding(data_dir, chat_id):
    path = _binding_path(data_dir, chat_id)
    try:
        value = json.loads(path.read_text(encoding='utf-8')) if path and path.is_file() else {}
    except (OSError, ValueError):
        value = {}
    return value if isinstance(value, dict) else {}


def load_conversation(data_dir, chat_id):
    value = _binding(data_dir, chat_id).get('conversation_id')
    return value if isinstance(value, str) and _ID.fullmatch(value) else None


def save_conversation(data_dir, chat_id, conversation_id, model='', **metadata):
    path = _binding_path(data_dir, chat_id)
    if path is None or not isinstance(conversation_id, str) or not _ID.fullmatch(conversation_id):
        return False
    allowed = {k: v for k, v in metadata.items() if k in ('source_fingerprint', 'rules_sha256', 'directories_sha256')}
    _write(path, {'conversation_id': conversation_id, 'model': str(model)[:200],
                  'updated_at': time.strftime('%Y-%m-%dT%H:%M:%S'), **allowed})
    return True


def forget_conversation(data_dir, chat_id):
    path = _binding_path(data_dir, chat_id)
    if path:
        path.unlink(missing_ok=True)


def external_conversations(data_dir, limit=100, include_bound=False):
    # No implicit reading of the user's private CLI session store.
    return []


def import_note(item):
    return 'Kimi 外部历史尚不提供自动导入；可继续当前工作台绑定的会话。'


def child_env(data_dir=None, item=None, gateway=None, model='', chat_id='', options=None):
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(('KIMI_MODEL_', 'KIMI_CODE_CUSTOM_HEADERS'))}
    env['KIMI_DISABLE_TELEMETRY'] = '1'
    if os.name == 'nt' and not env.get('KIMI_SHELL_PATH'):
        git = shutil.which('git.exe')
        if git:
            bash = Path(git).parent.parent / 'bin' / 'bash.exe'
            if bash.is_file():
                env['KIMI_SHELL_PATH'] = str(bash)
    if gateway is None:
        # Genuine native CLI resolves its own login/config. No credential copying.
        env.setdefault('KIMI_CODE_HOME', str(local_settings.kimi_cli()[1]))
        return env
    options = options or default_options()
    protocol = (item or {}).get('cli_api_protocol', 'chat_completions')
    if protocol not in _PROVIDER_TYPES:
        raise KimiError('Kimi API 协议不受支持。')
    tag = hashlib.sha256(str((item or {}).get('id', '')).encode()).hexdigest()[:16]
    chat = chat_id if isinstance(chat_id, str) and _ID.fullmatch(chat_id) else 'probe'
    private = Path(data_dir) / 'cli-home' / 'kimi' / tag / chat
    private.mkdir(parents=True, exist_ok=True)
    # Source declaration, then the exact model's documented window (2026-12-06: before
    # this, every API model ran at the fallback option, e.g. 1M Claude at 262144).
    import providers
    context = ((item or {}).get('context_window_tokens') or providers.context_window_for(item or {}, model)
               or options['api_context_tokens'])
    if type(context) is not int or not 4096 <= context <= 10000000:
        raise KimiError('Kimi API 窗口配置无效。')
    q = lambda value: json.dumps(value, ensure_ascii=False)
    config = ('default_model = "workbench"\ndefault_permission_mode = "manual"\ntelemetry = false\n'
              '[providers.workbench]\n' + 'type = ' + q(_PROVIDER_TYPES[protocol]) + '\n'
              'base_url = ' + q(gateway.url.rstrip('/') + '/v1') + '\n'
              'api_key_env = "MW_KIMI_GATEWAY_TOKEN"\n'
              '[models.workbench]\nprovider = "workbench"\nmodel = ' + q(model) + '\n'
              'max_context_size = ' + str(context) + '\n')
    target = private / 'config.toml'
    temporary = private / ('config.' + uuid.uuid4().hex + '.tmp')
    temporary.write_text(config, encoding='utf-8')
    os.replace(temporary, target)
    env['KIMI_CODE_HOME'] = str(private)
    env['MW_KIMI_GATEWAY_TOKEN'] = gateway.token
    return env


def info(what, timeout=30):
    if what not in INFO_COMMANDS:
        raise ValueError('不支持的 Kimi 信息命令。')
    command = find_kimi()
    if not command:
        return {'ok': False, 'text': '未找到 Kimi Code CLI。'}
    if what == 'providers' and KIMI_COMMAND is None:
        native_home = Path(child_env()['KIMI_CODE_HOME'])
        if not (native_home / 'config.toml').is_file():
            return {'ok': True, 'text': '未发现 Kimi 原生配置；没有为查询创建配置。'}
    try:
        result = subprocess.run(command + INFO_COMMANDS[what], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
                                env=child_env(), creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.SubprocessError):
        return {'ok': False, 'text': 'Kimi 信息查询未完成。'}
    raw = result.stdout if result.stdout.strip() else result.stderr
    return {'ok': result.returncode == 0, 'text': cli_agy._redact_lines(raw.decode('utf-8', 'replace'))}


def _configured_model_ids(home):
    """Read only table names from the CLI-written TOML; skip provider values entirely."""
    path = Path(home) / 'config.toml'
    if path.stat().st_size > 4 * 1024 * 1024:
        raise ValueError('Kimi 原生配置文件过大。')
    names = []
    with path.open(encoding='utf-8-sig') as source:
        for line in source:
            header = line.lstrip()
            if not re.match(r'^\[\s*models\s*\.', header):
                continue
            section = tomllib.loads(header).get('models', {})
            for alias, child in section.items():
                if child == {} and _MODEL.fullmatch(alias):
                    names.append(alias)
    return names


def list_models(refresh=False, timeout=30):
    """Combine the CLI's public provider counts/default with the native model alias keys."""
    with _MODELS_LOCK:
        if not refresh and _MODELS_CACHE['models'] and time.monotonic() - _MODELS_CACHE['at'] < 300:
            return copy.deepcopy(_MODELS_CACHE['models'])
        result = info('providers', timeout)
        summary = result.get('text', '') if result['ok'] else ''
        default = re.search(r'(?m)^Default model:[ \t]*(\S+)[ \t]*$', summary)
        counts = re.findall(r'(?m)^[^\r\n]*\btype=\S+[ \t]+models=(\d+)\b', summary)
        try:
            aliases = _configured_model_ids(child_env()['KIMI_CODE_HOME']) if counts and default else []
        except (OSError, UnicodeError, ValueError):
            aliases = []
        if not aliases or default[1] not in aliases or len(aliases) != sum(map(int, counts)):
            if refresh:
                raise ValueError('无法核对 Kimi 原生模型目录与默认模型，请检查本机 CLI 配置。')
            return copy.deepcopy(_MODELS_CACHE['models'])
        rows = [{'id': alias, 'label': alias + ('（CLI 当前默认）' if alias == default[1] else ''),
                 'default': alias == default[1]} for alias in aliases]
        _MODELS_CACHE.update(at=time.monotonic(), models=rows)
        return copy.deepcopy(rows)


def cached_models():
    with _MODELS_LOCK:
        return copy.deepcopy(_MODELS_CACHE['models'])


def models_cached():
    return bool(cached_models())


def send_now_enabled(options=None):
    return True  # The explicit interrupt-and-resend action also works in queue-by-default mode.


def default_send_now(options=None):
    """Whether ordinary mid-run notes interrupt the active turn (default) instead of queueing."""
    return (options or default_options()).get('supplement', 'now') == 'now'


def describe(data_dir, chat_id=''):
    found = find_kimi()
    values = load_options(data_dir)
    now = default_send_now(values)
    return {'cli': 'kimi', 'label': LABEL, 'available': bool(found), 'executable': found[-1] if found else '',
            'schema': copy.deepcopy(OPTION_SCHEMA), 'values': values,
            'conversation_id': load_conversation(data_dir, chat_id) if chat_id else None,
            'mode_map': {'chat': 'plan', 'read': 'plan', 'full': '按 Kimi 权限模式'},
            'info': [[k, label] for k, label in INFO_LABELS.items()],
            'supports_input': True, 'supports_images': True, 'supports_steer': False,
            'supports_send_now': True, 'default_send_now': now, 'send_now_mode': SEND_NOW_MODE,
            'input_behavior': ('审批/问题即时回答；普通运行中补充会立即打断当前轮次（已完成的步骤保留），并马上作为下一轮发送。'
                               if now else '审批和问题可即时回答。普通补充默认排队，可选中一条立即打断并续发。'),
            'limitations': ['不复制原生登录凭据；API 模式使用独立 Kimi home。',
                            '2.4.1 ACP 部分非认证失败与正常完成同为 end_turn；最终文字不等于业务验收。',
                            'ACP 压缩仅后台触发，当前逐轮适配器不宣称支持完成等待。'],
            'managed_by_cli': ['工具与权限', '上下文与压缩', '原生登录与会话']}


def _fingerprint(item, model, env):
    fields = {k: item.get(k) for k in ('id', 'protocol', 'base_url', 'api_source_id', 'cli_api_protocol', 'auth')}
    fields.update(model=model, home=env.get('KIMI_CODE_HOME', 'native-default'))
    return hashlib.sha256(json.dumps(fields, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _blocks(request):
    content = request.get('messages', [{}])[-1].get('content', '')
    if isinstance(content, str):
        return [{'type': 'text', 'text': content}] if content.strip() else []
    result = []
    for block in content if isinstance(content, list) else []:
        if block.get('type') == 'text' and isinstance(block.get('text'), str):
            result.append({'type': 'text', 'text': block['text']})
        elif block.get('type') == 'image' and block.get('mime') in ('image/png', 'image/jpeg', 'image/webp', 'image/gif') and isinstance(block.get('data'), str):
            result.append({'type': 'image', 'mimeType': block['mime'], 'data': block['data']})
        else:
            raise KimiError('Kimi ACP 不支持本次附件格式；未发送模型请求。')
    return result


def note_blocks(notes, images_ok, emit):
    """Follow-up prompt for supplements received during the turn; attachments keep their own blocks."""
    blocks = [{'type': 'text', 'text': '[执行中收到的用户补充]\n' + '\n\n'.join(r['text'] for r in notes if r.get('text'))}]
    for note in notes:
        extra = _blocks({'messages': [{'content': note['blocks']}]}) if note.get('blocks') else []
        if any(b['type'] == 'image' for b in extra) and not images_ok:
            extra = [b for b in extra if b['type'] != 'image']
            extra.append({'type': 'text', 'text': '（工作台说明：补充里的图片未送达，当前 Kimi ACP 版本未声明图片支持。）'})
            emit('status', text='补充里的图片未送达：当前 Kimi ACP 版本未声明图片支持；文字已送达。')
        blocks.extend(extra)
    return blocks


def _client_capabilities(interactive):
    caps = {'fs': {'readTextFile': False, 'writeTextFile': False}, 'terminal': False}
    if interactive:
        caps['elicitation'] = {'form': {}}
    return caps


def _form_cards(params, tool):
    """Decode the Kimi AskUserQuestion form before exposing any of its fields.

    In Kimi Code 2.5.3 a multi-select field is an array of items.anyOf constants.
    The user-facing question text is in the matched tool input, not the title.
    """
    schema = params.get('requestedSchema')
    if params.get('mode') != 'form' or not isinstance(schema, dict) or schema.get('type') != 'object':
        return None
    properties, required = schema.get('properties'), schema.get('required', [])
    if (not isinstance(properties, dict) or not 1 <= len(properties) <= 8
            or not isinstance(required, list) or any(not isinstance(k, str) or k not in properties for k in required)):
        return None
    raw = tool.get('input')
    questions = raw.get('questions') if isinstance(raw, dict) else None
    lines = str(params.get('message') or '').splitlines()
    cards = []
    for index in range(len(properties)):
        key = f'q{index}'
        field = properties.get(key)
        if (not isinstance(field, dict) or field.get('type') not in ('string', 'array')
                or field.get('format') or field.get('isSecret') or field.get('writeOnly')):
            return None
        multiple = field['type'] == 'array'
        spec = field.get('items') if multiple else field
        if not isinstance(spec, dict) or field.get('minItems', 0) not in (0, 1) or 'maxItems' in field:
            return None
        rows = spec.get('anyOf' if multiple else 'oneOf')
        if rows is None and isinstance(spec.get('enum'), list):
            rows = [{'const': value} for value in spec['enum']]
        if not isinstance(rows, list) or not rows or any(
                not isinstance(o, dict) or not isinstance(o.get('const'), str) or not o['const'].strip()
                or o['const'] != o['const'].strip() or '\0' in o['const'] for o in rows):
            return None
        item = questions[index] if isinstance(questions, list) and len(questions) == len(properties) else {}
        title = item.get('question') if isinstance(item, dict) else None
        if not isinstance(title, str) or not title:
            title = lines[index] if len(lines) == len(properties) else params.get('message')
        if not isinstance(title, str) or not title.strip():
            return None
        header = field.get('title')
        hint = f'（{header}）' if isinstance(header, str) and header else ''
        options = [{'label': r['const'], 'description': r.get('description')} for r in rows]
        try:
            args = common.question_arguments('Kimi 提问' + hint + '：' + title, options,
                native={'multi_select': multiple}, required=key in required, allow_custom=False)
        except ValueError:
            return None
        cards.append((key, args))
    return cards


class _Acp:
    source = 'kimi'

    def __init__(self, command, cwd, env, emit, inbox=None, mode='full', options=None, awake=None):
        self.emit, self.inbox, self.mode, self.options, self.awake = emit, inbox, mode, options or default_options(), awake
        self.messages, self.tail, self.pending = queue.Queue(maxsize=1024), deque(maxlen=24), []
        self.next_id, self.session, self.text, self.tools, self.commands, self.config = 0, None, [], {}, set(), []
        self.accept_updates = False
        self._elicitation_ids = set()
        self.closed = False
        # "Send now": a session/cancel this client sent itself so a note can go out at once.
        self.interrupting = False
        self.output_size, self.deadline, self.segment_start = 0, None, 0
        self.process = subprocess.Popen(command + ['acp'], cwd=cwd, env=env, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.job = None
        try:
            from ai_platform_bridge import load_platform
            load_platform()
            from ai_platform.tools.process import _windows_job
            self.job = _windows_job(self.process)
        except BaseException:
            self.process.kill(); self.process.wait(timeout=5)
            raise
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.err_reader = threading.Thread(target=cli_agy._drain, args=(self.process.stderr, self.tail.append, 2000), daemon=True)
        self.reader.start(); self.err_reader.start()

    def _read(self):
        try:
            for raw in self.process.stdout:
                try:
                    event = json.loads(raw)
                except (ValueError, UnicodeError):
                    self.messages.put(KimiError('Kimi ACP 返回了无效 JSON。')); return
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
            raise KimiError('Kimi ACP 输入通道已关闭。') from None

    def notify(self, method, params):
        self.send({'jsonrpc': '2.0', 'method': method, 'params': params})

    def _input(self):
        # Raw inbox items, flush controls included: the agy ACP subclass reads flushes from here.
        return self.inbox.take() if self.inbox is not None and getattr(self.inbox, 'enabled', False) else []

    def _queue_notes(self, notes):
        # A flush refers to exactly one previous input. It is never prompt text.
        promote = {n.get('input_id') for n in notes if n.get('kind') == 'flush' and n.get('input_id')}
        self.pending.extend(n for n in notes if n.get('kind', 'note') == 'note')
        for note in self.pending:
            if note.get('id') in promote:
                note['send_now'] = True

    def _take_followup(self):
        urgent = [note for note in self.pending if note.get('send_now')]
        if urgent:
            self.pending = [note for note in self.pending if not note.get('send_now')]
            return urgent
        queued, self.pending = self.pending, []
        return queued

    def _collect_notes(self):
        notes = self._input()
        if not notes:
            return
        self._queue_notes(notes)
        urgent = any(note.get('send_now') for note in self.pending)
        if urgent and self.pending and self.session and not self.interrupting:
            self.interrupting = True
            self.notify('session/cancel', {'sessionId': self.session})
            self.emit('status', text='正在打断 Kimi 当前轮次：已完成的步骤保留，补充将立即作为下一轮发送。')
        elif notes and not self.interrupting:
            self.emit('status', text='已收到补充；Kimi 当前原生轮次结束后会继续处理。')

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
                raise KimiError('Kimi ACP 等待超过本轮上限。', 'cli_kimi_timeout')
            if collect_notes and time.monotonic() >= next_input_poll:
                self._collect_notes()
                next_input_poll = time.monotonic() + 0.05
            try:
                event = self.messages.get(timeout=0.05)
            except queue.Empty:
                continue
            if event is None:
                raise KimiError('Kimi ACP 在最终回执前退出。', 'cli_kimi_exit')
            if isinstance(event, BaseException):
                raise event
            if not isinstance(event, dict):
                raise KimiError('Kimi ACP 回执不是对象。')
            if event.get('method'):
                self._event(event)
                continue
            if event.get('id') != identity:
                raise KimiError('Kimi ACP 返回了不匹配的请求编号。')
            if 'error' in event:
                err = event['error'] if isinstance(event['error'], dict) else {}
                raise KimiError('Kimi ACP 请求失败：' + cli_agy.redact(err.get('message', '未知错误')), 'cli_kimi_rpc', err.get('code'))
            if not isinstance(event.get('result'), dict):
                raise KimiError('Kimi ACP 缺少有效结果。')
            return event['result']

    def _event(self, event):
        method, params = event['method'], event.get('params') or {}
        if 'id' in event:
            if (method == 'elicitation/create' and self.source == 'kimi' and self.session
                    and params.get('sessionId') == self.session and self.accept_updates):
                self._elicitation(event['id'], params)
            elif method == 'session/request_permission' and (not self.session or params.get('sessionId') == self.session):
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
            return  # Loading old history must not replay it as this turn's output.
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
                    raise KimiError('Kimi 回复超过宿主归档预算。')
                self.text.append(part); self.emit('delta', text=part)
        elif kind in ('tool_call', 'tool_call_update'):
            self._tool_event(update)
        elif kind == 'plan':
            self._plan_event(update)

    def _thoughts(self):
        tracker = getattr(self, 'thought', None)
        if tracker is None:
            tracker = self.thought = common.ThoughtTracker(self.emit)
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
        arguments = common.acp_plan_arguments(update)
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
        # ACP updates are sparse. In particular null rawInput/rawOutput mean
        # unchanged. Keep the programmatic name separate from a changing title.
        tool = self.tools.setdefault(identity, {})
        for key in ('name','kind','title','status','locations','rawOutput','content'):
            if update.get(key) is not None:
                tool[key] = cli_agy.tool_preview(update[key])
        raw = update.get('rawInput')
        if raw is None:
            raw = update.get('args')  # agy also reports arguments under this extension.
        if raw is not None:
            tool['input'] = cli_agy.tool_preview(raw)
        if update.get('title') and 'initial_title' not in tool:
            tool['initial_title'] = tool['title']
        name = str(tool.get('name') or tool.get('initial_title') or tool.get('kind') or 'tool')[:180]
        arguments = {'source':self.source, 'tool':name, 'input':tool.get('input', {})}
        if tool.get('title') and tool['title'] != name:
            arguments['title'] = tool['title']
        if tool.get('locations'):
            arguments['locations'] = tool['locations']
        status = {'completed':'complete', 'failed':'error'}.get(tool.get('status'), 'running')
        payload = {'name':self.source + '·' + name,'arguments':arguments,'call_id':identity,'status':status}
        if status in ('complete', 'error'):
            output = tool.get('rawOutput')
            if output is None:
                blocks = tool.get('content') or []
                parts = [b.get('content') for b in blocks if isinstance(b, dict) and b.get('type') == 'content']
                if parts and len(parts) == len(blocks) and all(isinstance(p, dict) and p.get('type') == 'text' for p in parts):
                    output = '\n'.join(p.get('text','') for p in parts)
                else:
                    output = blocks
            if status == 'error':
                message = output.get('message') or output.get('error') or output if isinstance(output, dict) else output
                if not isinstance(message, str):
                    message = json.dumps(message, ensure_ascii=False) if message else ''
                payload['result'] = {'ok':False, 'error':{'message':message or '原生工具报告失败。'}}
            else:
                payload['result'] = {'ok':True, 'result':{'output':output}}
            if self.source == 'kimi' and name == 'Agent' and isinstance(output, str):
                header = re.match(r'\Aagent_id: ([A-Za-z0-9_-]{1,128})\r?\nactual_subagent_type: ([^\r\n]{1,120})\r?\n', output)
                if header: payload.update(target_agent_id=header[1], target_agent_label=header[2])
        self.emit('tool', **payload)

    def _elicitation(self, request_id, params):
        origin = params.get('toolCallId')
        tools = getattr(self, 'tools', {})
        tool = tools.get(origin, {}) if isinstance(origin, str) else {}
        cards = _form_cards(params, tool)
        message = {'jsonrpc': '2.0', 'id': request_id}
        if not cards or not getattr(self.inbox, 'enabled', False):
            # Unsupported schemas can use the CLI's own compatibility path.
            self.send({**message, 'error': {'code': -32601, 'message': 'Unsupported Kimi question schema'}})
            return
        if request_id in self._elicitation_ids:
            return
        self._elicitation_ids.add(request_id)
        ownership = {'parent_call_id': origin} if isinstance(origin, str) and 0 < len(origin) <= 300 else {}
        content = {}
        for key, args in cards:
            identity, note = self._wait_reply(args, ownership)
            if note is None:
                self.send({**message, 'result': {'action': 'cancel'}})
                return
            receipt = {'answer': note['text'], 'from': 'user'}
            if note.get('skipped'):
                receipt.update(skipped=True, answered=False)
            else:
                # A comma may be part of a label. Never split a submitted string.
                content[key] = (note.get('selections') or [note['text']]) if args['multi_select'] else note['text']
            self.emit('input_ack', ids=[note['id']])
            self.emit('tool', name='ask_user', arguments=args, call_id=identity, status='complete',
                      result={'ok': True, 'result': receipt}, **ownership)
        self.send({**message, 'result': {'action': 'accept', 'content': content}})

    def _wait_reply(self, arguments, ownership):
        identity = 'kimi-ask-' + uuid.uuid4().hex[:12]
        # Notes queued before this card are follow-ups, never answers.
        self._queue_notes(self._input())
        self.emit('tool', name='ask_user', arguments=arguments, call_id=identity, status='waiting', **ownership)
        held = self.awake is not None and getattr(self.awake, 'active', False)
        if held: self.awake.release()
        answer = None
        try:
            while self.process.poll() is None:
                if self.deadline and time.monotonic() > self.deadline: break
                answer = self._answer_for(identity)
                if answer is not None: break
                time.sleep(0.05)
        finally:
            if held: self.awake.acquire()
        if answer is None:
            self.emit('tool', name='ask_user', arguments=arguments, call_id=identity, status='error',
                      result={'ok': False, 'error': {'message': 'Kimi 已退出或等待到限。'}}, **ownership)
        return identity, answer

    def _permission(self, params):
        options = [r for r in params.get('options', []) if isinstance(r, dict) and isinstance(r.get('optionId'), str) and isinstance(r.get('name'), str)]
        cancelled = {'outcome': {'outcome': 'cancelled'}}
        is_question = bool(options) and all(re.fullmatch(r'q\d+_(?:opt_\d+|skip)', r['optionId']) for r in options)
        is_plan_review = bool(options) and all(re.fullmatch(r'plan_(?:opt_\d+|approve|revise|reject_and_exit)', r['optionId']) for r in options)
        if not is_question and (self.mode != 'full' or self.options['approval'] == 'deny'):
            rejected = next((r for r in options if r.get('kind') in ('reject_once', 'reject_always')), None)
            return {'outcome': {'outcome': 'selected', 'optionId': rejected['optionId']}} if rejected else cancelled
        if not is_question and not is_plan_review and self.mode == 'full' and self.options['approval'] == 'allow':
            allowed = (next((r for r in options if r.get('kind') == 'allow_always'), None)
                       or next((r for r in options if r.get('kind') == 'allow_once'), None))
            return {'outcome': {'outcome': 'selected', 'optionId': allowed['optionId']}} if allowed else cancelled
        if self.inbox is None or not getattr(self.inbox, 'enabled', False) or not options:
            return cancelled
        tool = params.get('toolCall') or {}
        prefix = 'Kimi 提问：' if is_question else 'Kimi 计划审阅：' if is_plan_review else 'Kimi 请求审批：'
        question = prefix + str(tool.get('title') or '请选择')
        if is_question and isinstance(tool.get('content'), list):
            for block in tool['content']:
                content = block.get('content') if isinstance(block, dict) else None
                if (isinstance(content, dict) and content.get('type') == 'text'
                        and isinstance(content.get('text'), str) and content['text'].strip()):
                    question += '\n' + content['text']
        if tool.get('rawInput'):
            question += '\n' + cli_agy.redact(json.dumps(tool['rawInput'], ensure_ascii=False), 1500)
        # ACP replies contain one opaque optionId. A native qN_skip is a
        # first-class skip, never a made-up free-text answer or permission.
        skip = [r for r in options if is_question and r['optionId'].endswith('_skip')]
        if is_question and (len(skip) > 1 or len({r['optionId'].partition('_')[0] for r in options}) != 1):
            return cancelled
        visible = [r for r in options if r not in skip]
        if not visible:
            return cancelled
        arguments, choices = common.acp_choice_card(question, visible)
        if arguments is None:
            self.emit('status', text='Kimi 的问题过长或选项无法区分，已取消选择。')
            return cancelled
        if is_question:
            arguments.update(interaction_kind='question', required=not skip)
        else:
            arguments['interaction_kind'] = 'plan_review' if is_plan_review else 'permission'
        origin = tool.get('toolCallId')
        ownership = {'parent_call_id': origin} if isinstance(origin, str) and 0 < len(origin) <= 300 else {}
        identity, answer = self._wait_reply(arguments, ownership)
        if answer is None:
            return cancelled
        skipped = bool(skip and answer.get('skipped'))
        match = skip[0] if skipped else choices.get(answer['text'].strip())
        self.emit('input_ack', ids=[answer['id']])
        receipt = {'answer': answer['text'], 'from': 'user', 'accepted': match is not None}
        if skipped:
            receipt.update(skipped=True, answered=False)
        self.emit('tool', name='ask_user', arguments=arguments, call_id=identity, status='complete',
                  result={'ok': True, 'result': receipt}, **ownership)
        if not match:
            self.emit('status', text='Kimi ACP 此问题只接受列出的选项；本次自由文本未被当作授权，已取消选择。')
            return cancelled
        return {'outcome': {'outcome': 'selected', 'optionId': match['optionId']}}

    def _answer_for(self, identity):
        """Only the server-bound reply for this exact question can resolve it."""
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
                if os.name == 'nt' and not cancel and self.tools:
                    # 2.5.3 can acknowledge close while libuv still owns handles
                    # from a finished tool. Immediate stdin EOF races their teardown.
                    try:
                        self.process.wait(timeout=0.4)
                    except subprocess.TimeoutExpired:
                        pass
        except (KimiError, OSError):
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
            if self.job: self.job()
            for stream in (self.process.stdout, self.process.stderr):
                try: stream.close()
                except (OSError, ValueError): pass
            self.reader.join(timeout=1); self.err_reader.join(timeout=1)
        return self.process.returncode


def _run(request, emit, item, inbox=None, rules='', awake=None, linked=None, probe_timeout=None):
    command = find_kimi()
    if not command: raise KimiError('未找到 Kimi Code CLI。', 'cli_kimi_missing')
    model = request.get('model', item.get('model', ''))
    if not isinstance(model, str) or not _MODEL.fullmatch(model): raise KimiError('Kimi 模型名无效。')
    cwd = str(Path(request['workspace']).resolve())
    if not Path(cwd).is_dir(): raise KimiError('Kimi 工作目录不存在。')
    data_dir, chat_id = request['data_dir'], request.get('chat_id', '')
    import reasoning_effort
    options = reasoning_effort.cli_options(load_options(data_dir), request.get('effort', ''), 'kimi')
    native = (item.get('auth') or {}).get('mode') == 'cli' and not item.get('base_url')
    if not native:
        import providers
        key = providers.get_key(item['id'], expected=item)
        gateway_context = Gateway(item['base_url'], key, auth=item.get('auth'), headers=item.get('headers'),
                                  user_agent=item.get('user_agent'), service_tier=common.service_tier_resolver(item))
    else:
        gateway_context = nullcontext(None)
    with gateway_context as gateway:
        env = child_env(data_dir, item, gateway, model, chat_id, options)
        fingerprint = _fingerprint(item, model, env)
        directories = sorted(set(options['add_dirs'] + [str(Path(r['path']).parent) for r in linked or []]))
        directory_hash = hashlib.sha256(json.dumps(directories).encode()).hexdigest()
        binding = _binding(data_dir, chat_id)
        session = load_conversation(data_dir, chat_id) if options['resume'] else None
        if session and (binding.get('source_fingerprint') != fingerprint or binding.get('directories_sha256') != directory_hash):
            emit('status', text='Kimi 来源/模型或附加目录已变化，本轮建立新会话；原会话保留。')
            session = None
        cli_command = request.get('cli_command') or {}
        if not isinstance(cli_command, dict):
            raise KimiError('Kimi 原生命令格式无效。')
        name = cli_command.get('name')
        arguments = cli_command.get('arguments', '')
        if not isinstance(arguments, str) or (arguments.strip() and name != 'skill'):
            raise KimiError('此 Kimi 原生命令参数无效。')
        if name == 'fork' and not session:
            raise KimiError('当前聊天没有可续接的 Kimi 会话，请先在当前来源完成一轮。')
        client = _Acp(command, cwd, env, emit, inbox if request.get('cli_input') is True else None, request.get('mode', 'full'), options, awake)
        try:
            if probe_timeout is not None:
                client.deadline = time.monotonic() + probe_timeout
            hello = client.request('initialize', {'protocolVersion': 1,
                'clientCapabilities': _client_capabilities(getattr(client.inbox, 'enabled', False)),
                'clientInfo': {'name': 'ModelWorkbench', 'version': '1'}})
            capabilities = hello.get('agentCapabilities') or {}
            if hello.get('protocolVersion') != 1:
                raise KimiError('Kimi ACP 协议版本不匹配。')
            if session:
                client.session = session
                method = 'session/resume' if 'resume' in capabilities.get('sessionCapabilities', {}) else 'session/load'
                state = client.request(method, {'sessionId': session, 'cwd': cwd, 'mcpServers': []})
            else:
                state = client.request('session/new', {'cwd': cwd, 'mcpServers': [], 'additionalDirectories': directories})
                session = state.get('sessionId')
                if not isinstance(session, str) or not _ID.fullmatch(session): raise KimiError('Kimi 返回了无效会话编号。')
                client.session = session
            client.config = state.get('configOptions') or client.config
            model_options = next((r.get('options', []) for r in client.config if r.get('id') == 'model'), [])
            advertised_models = [r.get('value') for r in model_options]
            selected_model = ('workbench' if 'workbench' in advertised_models else model) if not native else model
            if selected_model not in advertised_models:
                raise KimiError('所选模型不在 Kimi ACP 当前目录中；请刷新原生模型目录或核对 API 配置。')
            state = client.request('session/set_config_option', {'sessionId': session, 'configId': 'model', 'value': selected_model})
            client.config = state.get('configOptions') or client.config
            mode = options['full_mode'] if request.get('mode') == 'full' else 'plan'
            client.request('session/set_mode', {'sessionId': session, 'modeId': mode})
            thinking = next((r for r in client.config if r.get('id') == 'thinking'), {})
            effort = options['effort']
            if effort:
                if effort in [r.get('value') for r in thinking.get('options', [])]:
                    client.request('session/set_config_option', {'sessionId': session, 'configId': 'thinking', 'value': effort})
                else:
                    emit('status', text='当前 Kimi 模型未公布思考强度 ' + effort + '，保留 CLI 默认值。')
            composed = cli_rules.compose('Kimi Code CLI', model, cwd, request.get('mode', 'full'), rules)
            rule_hash = hashlib.sha256(composed.encode()).hexdigest()
            if name == 'fork':
                if 'fork' not in capabilities.get('sessionCapabilities', {}):
                    raise KimiError('此版本 Kimi ACP 未公布会话分叉能力。')
                fork = client.request('session/fork', {'sessionId': session, 'cwd': cwd, 'mcpServers': []})
                branch = fork.get('sessionId')
                if not isinstance(branch, str) or not _ID.fullmatch(branch) or branch == session:
                    raise KimiError('Kimi 没有返回有效的新分支会话编号。')
                if client.close() != 0:
                    raise KimiError('Kimi 已返回分支但进程异常退出，保留原聊天绑定。')
                if not save_conversation(data_dir, chat_id, branch, model, source_fingerprint=fingerprint,
                                         directories_sha256=directory_hash, rules_sha256=binding.get('rules_sha256', '')):
                    raise KimiError('无法将新 Kimi 分支绑定到当前聊天。')
                emit('result', text=f'已从 {session} 建立 Kimi 分支 {branch}。当前聊天将续接新分支。',
                     returned_model=model, steps=0, usage={})
                return 0
            if name == 'skills':
                skills = _skill_names(client.commands)
                if client.close() != 0:
                    raise KimiError('Kimi 技能目录查询未正常结束。')
                listing = '\n'.join('/skill ' + skill for skill in skills) or '当前 Kimi 会话未公布可调用的技能。'
                emit('result', text=listing, returned_model=model, steps=0, usage={})
                return 0
            task_prompt = not cli_command or name == 'skill'
            preface = ''
            if task_prompt:
                if composed and (binding.get('conversation_id') != session or binding.get('rules_sha256') != rule_hash):
                    preface = composed + '\n\n'
                preface += cli_links.note(linked or [], full=cli_links.needs_full(linked or [], session))
            if cli_command:
                if name == 'skill':
                    parts = arguments.split(maxsplit=1)
                    if not parts:
                        raise KimiError('请用 /skill 技能名 [任务]，可用名称见 /skills。')
                    skills = _skill_names(client.commands)
                    key = parts[0]
                    native_command = key if key in skills else 'skill:' + key
                    if native_command not in skills:
                        raise KimiError('当前 Kimi 会话未公布此技能，请用 /skills 查看。')
                    task = parts[1] if len(parts) > 1 else ''
                    if preface:
                        task = '[工作台本轮上下文]\n' + preface + '\n[用户本轮要求]\n' + task
                elif name in _NATIVE_COMMANDS:
                    native_command, task = _NATIVE_COMMANDS[name], ''
                else:
                    raise KimiError('此 Kimi 原生命令未支持或参数无效；未发送。')
                if native_command not in client.commands:
                    raise KimiError('当前 Kimi ACP 版本未公布此命令；未作为普通提示发送。')
                blocks = [{'type': 'text', 'text': '/' + native_command + (' ' + task if task else '')}]
            else:
                blocks = _blocks(request)
                if not blocks: raise KimiError('Kimi 消息为空。')
                if any(b['type'] == 'image' for b in blocks) and not capabilities.get('promptCapabilities', {}).get('image'):
                    raise KimiError('当前 Kimi ACP 版本未声明图片支持。')
                if preface:
                    blocks.insert(0, {'type': 'text', 'text': '[工作台本轮上下文]\n' + preface + '\n[用户本轮要求]'} )
            save_conversation(data_dir, chat_id, session, model, source_fingerprint=fingerprint, directories_sha256=directory_hash,
                              rules_sha256=binding.get('rules_sha256', ''))
            emit('status', text='已交给 Kimi ACP，模式 ' + mode + '；' + ('使用 CLI 原生登录。' if native else '使用本机 API 网关。'))
            client.accept_updates = True
            timeout = probe_timeout if probe_timeout is not None else options['timeout_seconds']
            if client.deadline is None:
                client.deadline = time.monotonic() + timeout if timeout else None
            turns, ack_ids = 0, None
            while True:
                turns += 1
                response = client.request('session/prompt', {'sessionId': session, 'prompt': blocks}, timeout=0, collect_notes=task_prompt, ack_ids=ack_ids)
                reason = response.get('stopReason')
                # Only a cancel this client sent for "send now" continues; any other end is reported.
                interrupted = reason == 'cancelled' and client.interrupting
                client.interrupting = False
                if reason != 'end_turn' and not interrupted:
                    raise KimiError('Kimi 本轮结束原因：' + str(reason), 'cli_kimi_' + ('cancelled' if reason == 'cancelled' else 'incomplete'))
                if task_prompt:
                    client._queue_notes(client._input())
                if interrupted and not client.pending:
                    raise KimiError('Kimi 当前轮次已打断，但补充未能送达。', 'cli_kimi_cancelled')
                if not client.pending or not task_prompt:
                    break
                if interrupted:
                    emit('status', text='Kimi 已停下当前轮次，正在发送补充。')
                client.segment()
                notes = client._take_followup()
                blocks = note_blocks(notes, bool(capabilities.get('promptCapabilities', {}).get('image')), emit)
                # Only acknowledge after the next prompt has been serialized into the pipe.
                ack_ids = [r['id'] for r in notes]
            if client.process.poll() not in (None, 0): raise KimiError('Kimi 进程非零退出。', 'cli_kimi_exit')
            client.finish_thought()
            final = ''.join(client.text[client.segment_start:])
            if not final.strip(): raise KimiError('Kimi ACP 没有返回文字；未报告成功。', 'cli_kimi_empty')
            # A prompt response can race a later process failure. Settle the
            # owned process before producing the one final result event.
            if client.close(cancel=False) != 0:
                raise KimiError('Kimi 返回终态后进程异常退出；未报告成功。', 'cli_kimi_exit')
            if task_prompt:
                save_conversation(data_dir, chat_id, session, model, source_fingerprint=fingerprint, directories_sha256=directory_hash, rules_sha256=rule_hash)
                cli_links.mark_sent(linked or [], session)
            emit('result', text=final, returned_model=model, steps=turns, usage={},
                 completion_basis='cli_terminal_only', native_stop_reason='end_turn')
            return 0
        finally:
            client.close()


def run(request, emit, item, inbox=None, rules='', awake=None, linked=None):
    try:
        return _run(request, emit, item, inbox, rules, awake, linked)
    except (KimiError, OSError, ValueError, subprocess.SubprocessError) as error:
        emit('error', code=getattr(error, 'code', 'cli_kimi'), stage='execution', text=cli_agy.redact(str(error)))
        return 1


def probe(item, model, data_dir, timeout=80, effort=''):
    started, events = time.monotonic(), []
    request = {'model': model, 'workspace': str(Path(data_dir).resolve()), 'data_dir': str(data_dir), 'mode': 'chat', 'effort': effort,
               'messages': [{'role': 'user', 'content': 'Reply with exactly: OK'}], 'chat_id': 'probe-' + uuid.uuid4().hex}
    def emit(kind, **values): events.append({'type': kind, **values})
    try:
        code = _run(request, emit, item, probe_timeout=timeout)
    except (KimiError, OSError, ValueError, subprocess.SubprocessError) as error:
        return {'ok': False, 'error_type': 'KimiProbe', 'error': cli_agy.redact(str(error)), 'latency_ms': int((time.monotonic() - started) * 1000)}
    finally:
        forget_conversation(data_dir, request['chat_id'])
    final = next((e for e in reversed(events) if e['type'] == 'result'), {})
    if code == 0 and effort and any(e['type'] == 'status' and '未公布思考强度' in str(e.get('text', '')) for e in events):
        # The turn ran with the CLI default; the requested level was not applied.
        return {'ok': False, 'error_type': 'KimiEffort', 'error': '此模型未公布推理强度 ' + effort + '，Kimi 沿用默认值。',
                'latency_ms': int((time.monotonic() - started) * 1000)}
    return {'ok': code == 0, 'requested_model': model, 'returned_model': final.get('returned_model', model),
            'status': 'completed' if code == 0 else 'failed', 'stop_reason': 'end_turn',
            'completion_basis': 'cli_terminal_only',
            'reply': str(final.get('text', ''))[:200], 'usage': {}, 'latency_ms': int((time.monotonic() - started) * 1000)}
