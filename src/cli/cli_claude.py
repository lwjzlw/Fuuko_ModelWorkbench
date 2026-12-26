"""Run Claude Code with its own local login or with a workbench API source.

Each source (protocol ``cli_claude``) holds a base URL and a DPAPI-stored key like
any API source, but the workbench never sends API traffic with that key itself:
some relay groups are restricted to Claude Code, so everything goes through the
genuine ``claude`` executable. The key stays in a per-run loopback gateway
(cli_gateway.py); the CLI only sees a throwaway local token. Tools, permissions,
context and compaction belong to Claude Code.

The CLI runs with bidirectional stream-json (``--input-format stream-json`` and
``--permission-prompt-tool stdio``), so the workbench is its host:
* permission prompts arrive as ``can_use_tool`` control requests. Outside full mode
  they are always denied; in full mode the saved approval setting decides
  (ask the user through the ordinary ask_user card, allow, or deny). Nothing is
  approved on the user's behalf unless the user chose "allow";
* Claude Code's own AskUserQuestion is answered through the same ask_user card;
* mid-run user supplements are written to the CLI's stdin as new user messages;
* images in the current message are sent as Anthropic image blocks;
* the CLI conventions (cli_rules.py) and the user's global rules are appended to the
  system prompt from a stable file.
``--dangerously-skip-permissions`` is only passed when the user enabled it AND the
chat runs in full mode. API sources keep the workbench's private CLAUDE_CONFIG_DIR.
The built-in native-login source uses Claude Code's local profile and its skills.
"""
from __future__ import annotations

import hashlib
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
from contextlib import nullcontext
from pathlib import Path

import cli_adapter_common
from cli_adapter_common import question_arguments
import cli_agy
import cli_links
import cli_rules
from cli_gateway import Gateway
from cli_agy import _clip, _redact_lines, redact

PROTOCOL = 'cli_claude'
LABEL = 'Claude Code CLI'
FULL_MODES = ('acceptEdits', 'default', 'auto', 'dontAsk', 'plan')
APPROVALS = ('ask', 'allow', 'deny')
IMAGE_TYPES = ('image/png', 'image/jpeg', 'image/gif', 'image/webp')
SUPPLEMENT_PREFIX = '[执行中用户补充] '
ASK_ALLOW, ASK_ALWAYS, ASK_DENY = '允许', '本轮都允许', '拒绝'
_YES = {'允许', '是', '同意', '可以', '好', 'y', 'yes', 'ok', 'allow'}
PROMPT_LIMIT = 49152
POLL_SECONDS = 0.4
EFFORTS = cli_agy.EFFORTS
FORBIDDEN_FLAGS = ('--dangerously-skip-permissions',)
ARG_LIMIT, ERROR_LIMIT, STDERR_TAIL = 300, 600, 400
TOOL_OUTPUT_LIMIT = 2000
PROBE_TIMEOUT = 80  # Inside model_probe's 90-second host limit, so the CLI is never orphaned.
RUN_END_TIMEOUT = 600  # Native SDK's fallback when a result is never followed by idle.
PROBE_PROMPT = 'Reply with exactly: OK'
_CHAT_ID = re.compile(r'[A-Za-z0-9_-]{1,80}')
_SESSION_ID = re.compile(r'[A-Za-z0-9_-]{1,128}')
_MODEL_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,127}')
_NAME = cli_agy._NAME
_STALE_SESSION = re.compile(r'(?i)no conversation found|session.{0,40}not found')

# Tests inject a fake executable here (argv prefix list, e.g. [python, fake.py]).
CLAUDE_COMMAND = None
_MODEL_LOCK = threading.Lock()
_MODEL_CACHE = {'at': 0, 'models': []}

OPTION_SCHEMA = [
    {'key': 'full_mode', 'type': 'select', 'flag': '--permission-mode', 'default': 'acceptEdits',
     'label': '完全访问时的权限模式',
     'choices': [['acceptEdits', 'acceptEdits：自动接受工作目录内的文件编辑'],
                 ['default', 'default：除只读操作外，每次都按下面的审批方式处理'],
                 ['auto', 'auto：由 Claude Code 判断是否安全'],
                 ['dontAsk', 'dontAsk：只执行已预先允许的操作，其余拒绝'],
                 ['plan', 'plan：只分析和计划，不改动']],
     'hint': '工作台“只读”“聊天”模式下始终使用 plan，需要审批的操作一律拒绝。'},
    {'key': 'approval', 'type': 'select', 'default': 'ask', 'label': '完全访问时需要审批的操作',
     'choices': [['ask', '逐次问我（在对话里弹出提问卡片）'],
                 ['allow', '全部自动允许'],
                 ['deny', '全部自动拒绝']],
     'hint': '只在工作台“完全访问”模式下生效；选“问我”时，没人回答前 Claude Code 会一直等待。'},
    {'key': 'effort', 'type': 'select', 'flag': '--effort', 'default': '', 'label': '思考强度',
     'choices': [['', 'CLI 默认']] + [[value, value] for value in EFFORTS]},
    {'key': 'allowed_tools', 'type': 'lines', 'free': True, 'flag': '--allowedTools', 'default': [],
     'label': '预先允许的工具', 'placeholder': '每行一条，例如 Bash(git *)',
     'hint': '这些工具不再询问审批；其余需要审批的操作按上面的审批方式处理。'},
    {'key': 'disallowed_tools', 'type': 'lines', 'free': True, 'flag': '--disallowedTools', 'default': [],
     'label': '禁用的工具', 'placeholder': '每行一条，例如 WebFetch'},
    {'key': 'agent', 'type': 'text', 'flag': '--agent', 'default': '', 'label': 'Agent',
     'placeholder': '留空用默认 agent'},
    {'key': 'agents', 'type': 'json', 'default': '', 'label': '自定义子代理（JSON）',
     'hint': '接受原生 --agents 对象。每个名称对应描述、提示及其可选工具或模型。'},
    {'key': 'add_dirs', 'type': 'lines', 'flag': '--add-dir', 'default': [], 'label': '附加工作目录',
     'placeholder': '每行一个绝对路径', 'hint': f'最多 {cli_agy.MAX_ADD_DIRS} 个，必须是已存在的目录。'},
    {'key': 'disable_slash_commands', 'type': 'bool', 'flag': '--disable-slash-commands', 'default': False,
     'label': '不展开斜杠命令和技能'},
    {'key': 'settings', 'type': 'json', 'flag': '--settings', 'default': '', 'label': '本次会话的 settings',
     'placeholder': '{"permissions": {"allow": ["..."]}}',
     'hint': 'settings.json 键组成的 JSON 对象，只对工作台发起的运行生效。'},
    {'key': 'resume', 'type': 'bool', 'default': True, 'label': '同一对话续接 Claude Code 会话',
     'hint': '关闭后每轮都开新的会话。'},
    {'key': 'max_budget_usd', 'type': 'int', 'default': 0, 'min': 0, 'max': 10000, 'label': '单轮费用上限（美元，0 不限制）',
     'hint': '由 Claude Code 按其费用口径执行；中转站账单可能不同。'},
    {'key': 'fallback_model', 'type': 'text', 'default': '', 'label': '过载时备用模型',
     'hint': '留空不设置备用；仅使用当前 API 来源可用的模型。'},
    {'key': 'tools', 'type': 'lines', 'free': True, 'default': [], 'label': '可用工具集合',
     'hint': '留空沿用 CLI 工具集；每行一个工具名。这与预先允许审批是两件事。'},
    {'key': 'mcp_config', 'type': 'json', 'default': '', 'label': '附加 MCP 配置（JSON）',
     'hint': '传给 Claude Code 的 mcpServers 配置。不要在普通设置中保存 API 密钥。'},
    {'key': 'strict_mcp_config', 'type': 'bool', 'default': False, 'label': '仅加载上述 MCP 配置'},
    {'key': 'plugin_dirs', 'type': 'lines', 'default': [], 'label': '插件目录'},
    {'key': 'setting_sources', 'type': 'select', 'default': '', 'label': '读取哪些 CLI 设置',
     'choices': [['', 'CLI 默认'], ['project,local', '项目与本地项目设置'], ['user,project,local', '用户、项目与本地项目设置'], ['project', '仅项目设置']]},
    {'key': 'skip_permissions', 'type': 'bool', 'flag': '--dangerously-skip-permissions', 'default': False,
     'danger': True, 'label': '跳过全部权限检查（危险）',
     'hint': '只在工作台“完全访问”模式下生效；开启后 Claude Code 可不经审批执行命令、改删文件。'},
]
INFO_COMMANDS = {'version': ['--version'], 'mcp': ['mcp', 'list'], 'plugins': ['plugin', 'list']}
INFO_LABELS = {'version': '版本', 'mcp': 'MCP 服务', 'plugins': '插件',
               'skills': '当前项目技能与命令', 'agents': '当前项目可用子代理'}
COMMANDS = [
    {'name': name, 'label': label, 'description': description, 'mode': 'native', 'action': 'run_command', 'accepts_arguments': True}
    for name, label, description in (
        ('output-style', '输出风格', '使用 Claude Code print 模式支持的输出风格命令；不带参数列出风格。'),
        ('fast', '快速模式', '传入 on/off，由 Claude Code 切换快速模式；可能改变计费。'),
        ('rename', 'CLI 会话名称', '修改 Claude Code 会话名称，工作台聊天标题独立保留。'),
        ('skill', '调用技能或自定义命令', '参数为 skill-name 与可选要求；交由 Claude Code 原生展开，未安装则由 CLI 报错。'),
    )
]
# Confirmed by the installed CLI's initialize response (2.1.319); these are
# native print-mode commands or bundled skills, not invented model prompts.
COMMANDS += [
    {'name': name, 'label': label, 'description': '由 Claude Code 原生命令/技能分发；可能执行工具或模型调用，沿用本轮权限与预算。',
     'mode': 'native', 'action': 'run_command', 'accepts_arguments': True}
    for name, label in (
        ('compact', '整理上下文'), ('context', '上下文用量'), ('usage', '用量'),
        ('autocompact', '自动压缩窗口'), ('init', '建立项目说明'), ('code-review', '代码审阅'),
        ('review', '代码审阅'), ('security-review', '安全审阅'), ('simplify', '简化代码'),
        ('verify', '验证改动'), ('debug', '诊断问题'), ('doctor', '安装诊断'),
        ('deep-research', '深入调研'), ('recap', '会话回顾'), ('insights', '使用分析'),
        ('reload-plugins', '重载插件'), ('reload-skills', '重载技能'), ('list-agents', '子代理列表'),
    )
]
COMMANDS += [{'name': name, 'label': label, 'description': '此命令需要持续后台会话；本接入按轮启动 CLI，尚未保证长期唤醒与后台审批，请在原生终端使用。',
              'mode': 'terminal', 'action': 'terminal', 'accepts_arguments': True}
             for name, label in [('batch','批量后台任务'),('loop','循环任务'),('goal','持续目标')]]


class ClaudeError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def find_claude():
    """argv prefix for the native claude.exe, or None. npm's .cmd/.ps1 wrappers are never run."""
    if CLAUDE_COMMAND:
        return list(CLAUDE_COMMAND)
    if os.environ.get('MODELWORKBENCH_CLAUDE_CLI', '').strip() == '0':
        return None  # Isolated test servers opt out of discovering the machine's real CLI.
    path = shutil.which('claude')
    if not path:
        return None
    native = Path(path).parent / 'node_modules' / '@anthropic-ai' / 'claude-code' / 'bin' / 'claude.exe'
    if native.is_file():
        return [str(native)]
    return [path] if os.name != 'nt' or Path(path).suffix.lower() == '.exe' else None


def available():
    return find_claude() is not None


def config_dir(data_dir=None):
    if data_dir is None:
        import providers
        data_dir = providers._DATA
    return Path(data_dir) / 'cli-home' / 'claude'


def api_project_scope(item, workspace):
    """Native project-directory namespace for a new external-API session; no account data in the name."""
    import cli_adapter_common
    if not item or _native_auth(item) or not workspace:
        return ''
    project = os.path.normcase(str(Path(workspace).resolve()))
    identity = cli_adapter_common.source_binding(item) + '\0' + project
    return 'mw-' + hashlib.sha256(identity.encode('utf-8')).hexdigest()[:40]


def child_env(data_dir, gateway=None, *, native=False, project_scope=''):
    """Use the native profile only on explicit request. A gateway supplies a short-lived token."""
    # DISABLE_PROMPT_CACHING* would silently turn off CC's own prompt caching.
    env = {name: value for name, value in os.environ.items()
           if not name.upper().startswith(('ANTHROPIC_', 'CLAUDE_', 'DISABLE_PROMPT_CACHING'))}
    # Keep the user's explicit memory opt-out when clearing inherited CLI/account routing.
    if os.environ.get('CLAUDE_CODE_DISABLE_AUTO_MEMORY', '').strip().lower() in ('1', 'true', 'yes', 'on'):
        env['CLAUDE_CODE_DISABLE_AUTO_MEMORY'] = '1'
    if not native:
        folder = config_dir(data_dir)
        folder.mkdir(parents=True, exist_ok=True)
        env['CLAUDE_CONFIG_DIR'] = str(folder)
        if project_scope:
            env['CLAUDE_CODE_PROJECT_DIR_NAME'] = project_scope
    env.update(CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1',
               CLAUDE_CODE_SDK_READS_SESSION_STATE='1',
               DISABLE_AUTOUPDATER='1', NO_COLOR='1', PYTHONIOENCODING='utf-8')
    if gateway is not None:
        env.update(ANTHROPIC_BASE_URL=gateway.url, ANTHROPIC_AUTH_TOKEN=gateway.token)
    return env


def _creation_flags():
    return getattr(subprocess, 'CREATE_NO_WINDOW', 0)


# ---------------------------------------------------------------- options

def default_options():
    return {item['key']: cli_agy.copy_default(item['default']) for item in OPTION_SCHEMA}


def validate_options(values):
    return cli_agy.validate_options(values, schema=OPTION_SCHEMA, name='Claude Code')


def _options_path(data_dir):
    return Path(data_dir) / 'cli-settings' / 'claude.json'


def load_options(data_dir):
    try:
        saved = json.loads(_options_path(data_dir).read_text(encoding='utf-8'))
        values = saved.get('values') if isinstance(saved, dict) else None
        return validate_options(values) if isinstance(values, dict) else default_options()
    except (OSError, ValueError):
        return default_options()


def save_options(data_dir, values):
    values = validate_options(values)
    path = _options_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    temporary.write_text(json.dumps({'schema_version': 1, 'values': values,
                                     'updated_at': time.strftime('%Y-%m-%dT%H:%M:%S')},
                                    ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(temporary, path)
    return values


def permission_mode(mode, options=None):
    if mode != 'full':
        return 'plan'
    value = (options or {}).get('full_mode', 'acceptEdits')
    return value if value in FULL_MODES else 'acceptEdits'


def option_flags(options, mode):
    options = options or {}
    flags = []
    if options.get('effort') in EFFORTS:
        flags += ['--effort', options['effort']]
    if isinstance(options.get('agent'), str) and options['agent'] and _NAME.fullmatch(options['agent']):
        flags += ['--agent', options['agent']]
    for key, flag in (('allowed_tools', '--allowedTools'), ('disallowed_tools', '--disallowedTools')):
        if options.get(key):
            flags += [flag, ','.join(options[key])]
    for path in options.get('add_dirs') or []:
        flags += ['--add-dir', path]
    if options.get('disable_slash_commands') is True:
        flags.append('--disable-slash-commands')
    if isinstance(options.get('settings'), str) and options['settings']:
        flags += ['--settings', options['settings']]
    if options.get('skip_permissions') is True and mode == 'full':
        flags.append('--dangerously-skip-permissions')
    for key, flag in (('agents', '--agents'), ('max_budget_usd', '--max-budget-usd'), ('fallback_model', '--fallback-model'),
                      ('mcp_config', '--mcp-config'), ('setting_sources', '--setting-sources')):
        if options.get(key):
            flags += [flag, str(options[key])]
    if options.get('tools'):
        flags += ['--tools', ','.join(options['tools'])]
    if options.get('strict_mcp_config'):
        flags.append('--strict-mcp-config')
    for path in options.get('plugin_dirs') or []:
        flags += ['--plugin-dir', path]
    return flags


def describe(data_dir, chat_id=''):
    path = find_claude()
    return {'cli': 'claude', 'label': LABEL, 'available': path is not None,
            'executable': path[-1] if path else '', 'schema': OPTION_SCHEMA, 'values': load_options(data_dir),
            'mode_map': {'chat': 'plan', 'read': 'plan', 'full': '按「完全访问时的权限模式」'},
            'conversation_id': load_conversation(data_dir, chat_id) if chat_id else None,
            'info': list(map(list, INFO_LABELS.items())),
            'managed_by_cli': ['工具与权限判断', '上下文与压缩', 'MCP 服务与插件安装']}


def _native_auth(item):
    return bool(item and item.get('builtin') and item.get('auth', {}).get('mode') == 'cli' and not item.get('base_url'))


def _initialize(base, options, cwd, env, timeout, request='initialize'):
    """Get print-mode catalogs from the active profile without a user turn or transcript."""
    import cli_adapter_common
    command = base + ['-p', '--input-format', 'stream-json', '--output-format', 'stream-json',
                      '--verbose', '--no-session-persistence', '--permission-prompts', 'host',
                      '--permission-prompt-tool', 'stdio'] + option_flags(options, 'full')
    process = cli_adapter_common.JsonProcess(command, cwd, env)
    try:
        deadline = time.monotonic() + timeout
        methods = ['initialize'] if request == 'initialize' else ['initialize', request]
        for method in methods:
            process.send({'type': 'control_request', 'request_id': method, 'request': {'subtype': method}})
            while time.monotonic() < deadline:
                event = process.receive()
                if event is None:
                    raise RuntimeError('Claude Code 在返回目录前退出。')
                response = event.get('response') or {}
                if event.get('type') == 'control_response' and response.get('request_id') == method:
                    if response.get('subtype') != 'success' or not isinstance(response.get('response'), dict):
                        raise RuntimeError('Claude Code 拒绝了目录查询。')
                    if method == request:
                        return response['response']
                    break
            else:
                raise TimeoutError('Claude Code 目录查询超时。')
    finally:
        process.close()


def cached_models():
    with _MODEL_LOCK:
        return [dict(r) for r in _MODEL_CACHE['models']]


def models_cached():
    return bool(cached_models())


def list_models(refresh=False, timeout=20):
    with _MODEL_LOCK:
        if not refresh and _MODEL_CACHE['at'] and time.monotonic() - _MODEL_CACHE['at'] < _MODEL_CACHE.get('ttl', 1800):
            return [dict(r) for r in _MODEL_CACHE['models']]
        base = find_claude()
        if not base:
            return []
        try:
            result = _initialize(base, {}, tempfile.gettempdir(), child_env(None, native=True), timeout)
            rows = {}
            for row in result.get('models') or []:
                if not isinstance(row, dict):
                    continue
                model = row.get('resolvedModel') or row.get('value')
                if not isinstance(model, str) or not _MODEL_ID.fullmatch(model):
                    continue
                record = rows.setdefault(model, {'id': model, 'label': model, 'default': False})
                if row.get('value') == 'default':
                    record['default'] = True
                levels = [s for s in row.get('supportedEffortLevels') or [] if s in EFFORTS]
                if levels:
                    record['supported_reasoning_efforts'] = levels
            if not rows:
                raise ValueError('Claude Code 未返回本机模型目录。')
            _MODEL_CACHE.update(at=time.monotonic(), ttl=1800, models=list(rows.values()))
        except (RuntimeError, TimeoutError, ValueError, OSError):
            _MODEL_CACHE.update(at=time.monotonic(), ttl=60)
            if refresh:
                raise ValueError('Claude Code 本机模型目录查询失败，请检查本机 CLI。') from None
        return [dict(r) for r in _MODEL_CACHE['models']]


def info(what, timeout=30, *, data_dir=None, item=None, workspace=None):
    if what not in INFO_LABELS:
        raise ValueError('不支持的 Claude Code 查询。')
    command = find_claude()
    if command is None:
        return {'ok': False, 'text': '未找到 Claude Code。'}
    native = _native_auth(item)
    env = child_env(data_dir, native=native, project_scope=api_project_scope(item, workspace))
    cwd = str(workspace or tempfile.gettempdir())
    try:
        if what in ('skills', 'agents', 'mcp'):
            import providers
            options = load_options(data_dir or providers._DATA)
            if what == 'mcp':
                inventory = _initialize(command, options, cwd, env, timeout, request='mcp_status')
            else:
                inventory = _initialize(command, options, cwd, env, timeout)
            rows = inventory.get({'skills':'commands', 'agents':'agents', 'mcp':'mcpServers'}[what])
            if not isinstance(rows, list):
                raise ValueError('此 Claude Code 版本未提供所查询的目录。')
            names = [row['name'] + ((' · ' + str(row.get('status') or '未知')) if what == 'mcp' else '')
                     for row in rows if isinstance(row, dict) and isinstance(row.get('name'), str)]
            return {'ok': True, 'text': '\n'.join(names) or 'Claude Code 未列出条目。'}
        done = subprocess.run(command + INFO_COMMANDS[what], timeout=timeout, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, cwd=cwd,
                              creationflags=_creation_flags())
    except (OSError, subprocess.SubprocessError, RuntimeError, TimeoutError, ValueError) as error:
        return {'ok': False, 'text': 'Claude Code 运行失败：' + redact(type(error).__name__, 80)}
    out, err = done.stdout.decode('utf-8', 'replace'), done.stderr.decode('utf-8', 'replace')
    return {'ok': done.returncode == 0, 'text': _redact_lines(out if out.strip() else err) or '（无输出）'}


# ---------------------------------------------------------------- sessions

def _session_path(data_dir, chat_id):
    if not isinstance(chat_id, str) or not _CHAT_ID.fullmatch(chat_id):
        return None
    return Path(data_dir) / 'cli-sessions' / 'claude' / (chat_id + '.json')


def load_conversation(data_dir, chat_id):
    path = _session_path(data_dir, chat_id)
    if path is None or not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        identity = value.get('conversation_id') if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None
    return identity if isinstance(identity, str) and _SESSION_ID.fullmatch(identity) else None


def save_conversation(data_dir, chat_id, conversation_id, model='', binding='', project_scope=''):
    path = _session_path(data_dir, chat_id)
    if path is None or not isinstance(conversation_id, str) or not _SESSION_ID.fullmatch(conversation_id):
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    temporary.write_text(json.dumps({'conversation_id': conversation_id, 'model': str(model)[:128], 'binding': binding,
                                     'project_scope':project_scope,
                                     'updated_at': time.strftime('%Y-%m-%dT%H:%M:%S')}), encoding='utf-8')
    os.replace(temporary, path)
    return True


def forget_conversation(data_dir, chat_id):
    path = _session_path(data_dir, chat_id)
    if path is not None:
        try:
            path.unlink()
        except OSError:
            pass


def external_conversations(data_dir, limit=100, include_bound=False):
    """MW continues its own bindings and leaves external terminal sessions alone."""
    return []


# ---------------------------------------------------------------- request

WORKBENCH_NOTE = ('你在用户本机的「模型工作台」里通过 Claude Code 运行，用户在工作台界面或 mw 命令行里看你的输出。'
                  '用户可能在执行中途发送以“' + SUPPLEMENT_PREFIX.strip() + '”开头的消息，那是用户本人的最新指示，按其调整后续工作。'
                  '需要用户取舍、授权或只有用户知道的信息时，可以用 AskUserQuestion 提问，工作台会把问题转给用户并带回回答；'
                  '能用工具查明的不要问。需要审批的操作由工作台按用户设置处理，被拒绝时不要换个办法绕过。')


def system_text(rules=''):
    text = WORKBENCH_NOTE
    if rules:
        # Already composed by cli_rules: CLI adapter conventions followed by the rules verbatim.
        text += ('\n\n'
                 + rules)
    return text


def system_file(data_dir, rules=''):
    """Content-addressed file: identical text gives the identical path, keeping the prompt cache warm."""
    text = system_text(rules)
    digest = hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]
    path = config_dir(data_dir) / 'workbench-system' / (digest + '.md')
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
        temporary.write_text(text, encoding='utf-8')
        os.replace(temporary, path)
    return path


def build_command(base, mode, model, session=None, options=None, system=None, read_dirs=()):
    """Prompt and later supplements go over stdin as stream-json, so no command-line limit applies to them."""
    command = list(base) + ['-p', '--input-format', 'stream-json', '--output-format', 'stream-json', '--verbose',
                            '--include-partial-messages', '--permission-prompts', 'host',
                            '--permission-prompt-tool', 'stdio',
                            '--permission-mode', permission_mode(mode, options), '--model', model]
    if system:
        command += ['--append-system-prompt-file', str(system)]
    for path in read_dirs:
        # Linked-chat exports live outside the project; grant read access without a permission prompt.
        command += ['--add-dir', str(path)]
    if session:
        command += ['--resume', session]
    command += option_flags(options, mode)
    allowed = mode == 'full' and (options or {}).get('skip_permissions') is True
    assert allowed or not any(flag in command for flag in FORBIDDEN_FLAGS)
    return command


def user_content(request):
    """The current user message: text verbatim, images as Anthropic base64 image blocks."""
    content = request['messages'][-1]['content']
    if isinstance(content, str):
        return content
    blocks = []
    for block in content:
        if block.get('type') == 'text' and block.get('text'):
            blocks.append({'type': 'text', 'text': block['text']})
        elif block.get('type') == 'image' and block.get('mime') in IMAGE_TYPES and block.get('data'):
            blocks.append({'type': 'image', 'source': {'type': 'base64', 'media_type': block['mime'],
                                                       'data': block['data']}})
    return blocks


def note_message(note):
    """A supplement as Claude content: the prefixed text, plus attachment blocks when present."""
    text = SUPPLEMENT_PREFIX + note.get('text', '')
    if not note.get('blocks'):
        return text
    return user_content({'messages': [{'content': [{'type': 'text', 'text': text}] + note['blocks']}]})


def _has_content(content):
    if isinstance(content, str):
        return bool(content.strip())
    return any(block['type'] == 'image' or block.get('text', '').strip() for block in content)


def user_message(content):
    return {'type': 'user', 'message': {'role': 'user', 'content': content}, 'parent_tool_use_id': None,
            'session_id': ''}


def _usage_raw(usage):
    if not isinstance(usage, dict):
        return None
    raw = {}
    for name in ('input_tokens', 'output_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens'):
        value = usage.get(name)
        raw[name] = value if type(value) is int and value >= 0 else 0
    return raw if any(raw.values()) else None


def _tool_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return '\n'.join(block.get('text', '') for block in content
                         if isinstance(block, dict) and block.get('type') == 'text')
    return ''


def denied_note(denied):
    names = []
    for item in denied if isinstance(denied, list) else []:
        name = item.get('tool_name') if isinstance(item, dict) else None
        if isinstance(name, str) and name.strip() and name not in names:
            names.append(_clip(name.strip(), 80))
    if not names:
        return ''
    return ('本轮被拒绝的 Claude Code 操作：' + '、'.join(names) +
            '；如需放行，可在「CLI 设置」里调整审批方式或“预先允许的工具”，或在完全访问模式下重试。')


class _Mapper:
    """Translate Claude Code stream-json events into worker events."""

    def __init__(self, emit):
        self.emit = emit
        self.session_id = None
        self.init_seen = False
        self.result = None
        self.results = 0
        self.finals = []  # One per CLI turn; a late supplement adds a turn.
        self.usage = {}
        self.cost_estimates = []
        self.turns = 0
        self.model = ''
        self.text = []
        self.bad_lines = 0
        self.events_seen = 0
        self.tools = {}
        self.agents = {}  # Agent/Task call id -> readable label for its subagent's tools.
        self.task_origins = {}  # Follow-up notifications can omit the initiating tool id.
        self.block_started = False
        self.stream_message_id = ''
        self.streamed_message = False
        self.stream_block_index = -1
        self.stream_blocks = {}  # stream index -> streamed text of that text block
        self.stream_used = set()  # stream indexes already matched by an assistant event
        self.thinking_blocks = set()  # stream indexes of thinking blocks in the current message
        self.thoughts_shown = set()  # thinking texts already emitted for the current message
        self.thought = cli_adapter_common.ThoughtTracker(emit)
        self.silent_thought = None  # duration of a streamed thinking block whose text was withheld
        self.quiet_since = self.thought.clock()  # last visible output (start, text, tool call or result)
        self.assistant_text_seen = set()
        self.system_status = ''

    def feed(self, line):
        """Map one stdout line; returns the parsed event (or None) so the host can answer control requests."""
        line = line.strip()
        if not line:
            return None
        try:
            event = json.loads(line)
        except ValueError:
            self.bad_lines += 1
            return None
        if not isinstance(event, dict):
            self.bad_lines += 1
            return None
        self.events_seen += 1
        kind = event.get('type')
        if (kind == 'result' or kind == 'system' and event.get('subtype') == 'init') and _call_origin(event):
            # The public child answer is already carried by its assistant block.
            # A child result/init must never settle the outer turn or replace its session.
            return None
        if kind == 'system' and event.get('subtype') == 'init':
            self._init(event)
        elif kind == 'system':
            self._system(event)
        elif kind == 'stream_event' and not _call_origin(event):
            self._stream(event.get('event') if isinstance(event.get('event'), dict) else {})
        elif kind == 'assistant':
            self._assistant(event)
        elif kind == 'user':
            self._user(event)
        elif kind == 'result':
            self._settle_thought()
            self.result = event
            self.results += 1
            if isinstance(event.get('result'), str) and event['result'].strip():
                self.finals.append(event['result'])
            cost = event.get('total_cost_usd')
            if type(cost) in (int,float) and 0 <= cost <= 10**9:
                self.cost_estimates.append(cost)
            usage = _usage_raw(event.get('usage'))
            for name, value in (usage or {}).items():
                self.usage[name] = self.usage.get(name, 0) + value
            if type(event.get('num_turns')) is int:
                self.turns += event['num_turns']
        return event

    def _init(self, event):
        self.quiet_since = self.thought.clock()
        identity = event.get('session_id')
        if isinstance(identity, str) and _SESSION_ID.fullmatch(identity):
            self.session_id = identity
        if self.init_seen:
            return  # A supplement that starts another CLI turn re-sends init; announce once.
        self.init_seen = True
        self.emit('status', text='Claude Code ' + _clip(str(event.get('claude_code_version', '')), 40) +
                  ' 已启动（模型 ' + _clip(str(event.get('model', '')), 80) + '，权限模式 ' +
                  _clip(str(event.get('permissionMode', '')), 40) + '）。')

    def _note_model(self, value):
        if isinstance(value, str) and _MODEL_ID.fullmatch(value):
            self.model = value

    def _system(self, event):
        subtype = event.get('subtype')
        text = ''
        if subtype == 'background_tasks_changed' and isinstance(event.get('tasks'), list):
            count = len(event['tasks'])
            text = f'Claude Code 有 {count} 项后台任务运行中。' if count else 'Claude Code 后台任务已退出运行列表，正在接收后续结果。'
        elif subtype in ('task_started', 'task_progress', 'task_notification'):
            label = event.get('description') or event.get('summary') or event.get('task_id')
            label = _redact_lines(label, 180) if isinstance(label, str) else ''
            if subtype == 'task_notification':
                state = {'completed': '已完成', 'failed': '失败', 'stopped': '已停止'}.get(event.get('status'), '已返回通知')
                text = 'Claude Code 后台任务' + state
            else:
                text = 'Claude Code 后台任务' + ('已启动' if subtype == 'task_started' else '运行中')
            if label:
                text += ' · ' + label
        elif subtype == 'session_state_changed':
            text = {'running': 'Claude Code 正在处理…', 'requires_action': 'Claude Code 正在等待操作或回答。'}.get(event.get('state'), '')
        if text and subtype in ('task_started', 'task_progress', 'task_notification'):
            origin = _call_origin(event)
            native = event.get('tool_use_id')
            parent = 'cc-' + native[:64] if isinstance(native, str) else None
            if parent in self.agents:
                origin['parent_call_id'] = parent
            task = event.get('task_id')
            if isinstance(task, str) and task:
                if subtype == 'task_started':
                    self.task_origins.pop(task, None)
                if not parent:
                    origin = {**self.task_origins.get(task, {}), **origin}
                if subtype == 'task_notification':
                    self.task_origins.pop(task, None)
                elif origin:
                    self.task_origins[task] = origin
            if origin:
                if origin.get('parent_call_id') in self.agents:
                    origin['agent_label'] = self.agents[origin['parent_call_id']]
                self.emit('text', text=text, segment={'final': False}, **origin)
                return
        if text and text != self.system_status:
            self.system_status = text
            self.emit('status', text=text)

    def _stream(self, event):
        kind = event.get('type')
        if kind == 'message_start' and isinstance(event.get('message'), dict):
            self._settle_thought()
            self._note_model(event['message'].get('model'))
            self.stream_message_id = event['message'].get('id') or ''
            self.streamed_message = False
            self.stream_block_index = -1
            self.stream_blocks = {}
            self.stream_used = set()
            self.thinking_blocks = set()
            self.thoughts_shown = set()
        elif kind == 'content_block_start':
            self.stream_block_index = event.get('index', self.stream_block_index + 1)
            block = event.get('content_block')
            block_type = block.get('type') if isinstance(block, dict) else None
            self._settle_thought()  # always before the next block can stream text
            if block_type == 'thinking':
                self.thinking_blocks.add(self.stream_block_index)
                self.thought.start()
            if block_type == 'text':
                self.block_started = True
        elif kind == 'content_block_stop':
            if event.get('index', self.stream_block_index) in self.thinking_blocks:
                self._close_thought()
        elif kind == 'content_block_delta':
            delta = event.get('delta')
            if isinstance(delta, dict) and delta.get('type') == 'thinking_delta' and isinstance(delta.get('thinking'), str):
                self.thought.add(delta['thinking'])
            if isinstance(delta, dict) and delta.get('type') == 'text_delta' and isinstance(delta.get('text'), str):
                self._settle_thought()
                text = delta['text']
                index = event.get('index', max(0, self.stream_block_index))
                if type(index) is int:
                    self.stream_blocks[index] = self.stream_blocks.get(index, '') + text
                if self.block_started and self.text and text:
                    text = '\n\n' + text
                if text:
                    self.block_started = False
                    self.streamed_message = True
                    self.text.append(text)
                    self.emit('delta', text=text)
                    self.quiet_since = self.thought.clock()

    def _close_thought(self):
        """A streamed thinking block ended. Streamed text is emitted now; withheld text keeps
        only the duration until the complete block (which may carry it) or the next block."""
        if not self.thought.active:
            return
        text, elapsed = self.thought.stop()
        # The model was thinking for the whole quiet stretch before the block arrived.
        elapsed = max(elapsed or 0, round(max(0.0, self.thought.clock() - self.quiet_since) * 1000))
        if text:
            self.thoughts_shown.add(' '.join(text.split()))
            self.thought.emit_segment(text, elapsed)
        else:
            self.silent_thought = elapsed

    def _settle_thought(self):
        self._close_thought()
        if self.silent_thought is not None:
            elapsed, self.silent_thought = self.silent_thought, None
            self.thought.emit_segment('', elapsed)

    def _streamed_prefix(self, text):
        """Longest unmatched streamed text block that this assistant block continues.

        Claude Code sends one assistant event per content block, so a block's index
        inside the event (always 0) is not its stream index; match by content instead.
        """
        best = None
        for index, streamed in self.stream_blocks.items():
            if index not in self.stream_used and streamed and text.startswith(streamed):
                if best is None or len(streamed) > len(self.stream_blocks[best]):
                    best = index
        if best is not None:
            self.stream_used.add(best)
            return self.stream_blocks[best]
        return ''

    @staticmethod
    def _blocks(event):
        message = event.get('message')
        content = message.get('content') if isinstance(message, dict) else None
        return [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []

    def _assistant(self, event):
        message = event.get('message')
        message_origin = _call_origin(event)
        parent = message_origin.get('parent_call_id')
        if parent in self.agents:
            message_origin['agent_label'] = self.agents[parent]
        if not message_origin and isinstance(message, dict):
            self._note_model(message.get('model'))
        message_id = message.get('id') if isinstance(message, dict) else None
        identity = message_id or event.get('uuid')
        identity = identity if isinstance(identity, str) else ''
        same_message = not message_id or not self.stream_message_id or message_id == self.stream_message_id
        streamed = self.streamed_message and same_message
        for block in self._blocks(event):
            if block.get('type') == 'thinking' and not message_origin:
                thinking = (block.get('thinking') if isinstance(block.get('thinking'), str) else '').strip()
                if self.silent_thought is not None:
                    # The complete block of a just-streamed thought: its text (if any) with the measured duration.
                    elapsed, self.silent_thought = self.silent_thought, None
                    if thinking:
                        self.thoughts_shown.add(' '.join(thinking.split()))
                    self.thought.emit_segment(thinking, elapsed)
                elif thinking and ' '.join(thinking.split()) not in self.thoughts_shown and not (same_message and self.thinking_blocks):
                    self.thoughts_shown.add(' '.join(thinking.split()))  # never streamed: show it once
                    self.thought.emit_segment(thinking, None)
                continue
            if block.get('type') == 'text' and isinstance(block.get('text'), str):
                key = (parent, message_origin.get('agent_id'), identity, block['text'])
                if identity and key in self.assistant_text_seen:
                    continue
                if identity:
                    self.assistant_text_seen.add(key)
                text = block['text']
                if text.strip() and message_origin:
                    label = message_origin.get('agent_label') or message_origin.get('agent_id') or parent or '未命名'
                    self.emit('text', text='子代理 ' + _redact_lines(label, 150) + '\n\n' + _redact_lines(text, 16000),
                              segment={'final': False}, **message_origin)
                elif text and not message_origin:
                    self._settle_thought()
                    prefix = self._streamed_prefix(text) if streamed else ''
                    remaining = text[len(prefix):]
                    if remaining:
                        remaining = ('\n\n' if self.text and not prefix else '') + remaining
                        self.text.append(remaining)
                        self.emit('delta', text=remaining)
                        self.quiet_since = self.thought.clock()
                continue
            if block.get('type') != 'tool_use' or not isinstance(block.get('id'), str):
                continue
            call_id = 'cc-' + block['id'][:64]
            tool = str(block.get('name') or 'tool')[:80]
            name = 'cc·' + tool
            arguments = tool_arguments(tool, block.get('input', {}))
            origin = _call_origin(event)
            parent = origin.get('parent_call_id')
            if parent in self.agents:
                origin['agent_label'] = self.agents[parent]
            if tool in ('Agent', 'Task'):
                label = agent_label(block.get('input'))
                self.agents[call_id] = label
                origin['target_agent_label'] = label
            self.tools[call_id] = name, arguments, origin
            if not message_origin:
                self._settle_thought()
            self.emit('tool', name=name, status='running', call_id=call_id, arguments=arguments, **origin)
            if not message_origin:
                self.quiet_since = self.thought.clock()
        # Stream state lives until the next message_start: Claude Code delivers one
        # assistant event per content block of the same streamed message.

    def _user(self, event):
        if not _call_origin(event):
            self.quiet_since = self.thought.clock()
        for block in self._blocks(event):
            if block.get('type') != 'tool_result' or not isinstance(block.get('tool_use_id'), str):
                continue
            call_id = 'cc-' + block['tool_use_id'][:64]
            text = cli_agy._redact_lines(_tool_text(block.get('content')), TOOL_OUTPUT_LIMIT)
            if block.get('is_error') is True:
                status = 'error'
                result = {'ok': False, 'error': {'code': 'claude_tool_error', 'message': text or 'Claude Code 工具失败。'}}
            else:
                status = 'complete'
                result = {'ok': True, 'result': {'source': 'claude', 'output': text}}
            name, arguments, started = self.tools.get(call_id, ('cc·tool', {'source': 'claude'}, {}))
            origin = {**started, **_call_origin(event)}
            self.emit('tool', name=name, status=status, call_id=call_id, result=result, arguments=arguments, **origin)


TOOL_FIELD_LIMIT, TOOL_INPUT_LIMIT = 4000, 24000
# Long bodies: keep only a head so the card can show what changed without storing whole files.
BODY_FIELDS = {'content': 1200, 'old_string': 800, 'new_string': 1200, 'prompt': 1500, 'new_source': 1200}


def _field(value, limit):
    if isinstance(value, str):
        return cli_agy._redact_lines(value, limit)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    if isinstance(value, list):
        return [_field(item, limit) for item in value[:50]]
    if isinstance(value, dict):
        return {str(k)[:80]: _field(v, limit) for k, v in list(value.items())[:40]}
    return cli_agy._redact_lines(str(value), limit)


def tool_arguments(tool, raw):
    """Readable, redacted tool input for the UI: real fields (command, file_path, pattern, todos...), not a clipped JSON string."""
    if not isinstance(raw, dict):
        return {'source': 'claude', 'tool': tool, 'input': _field(raw, TOOL_FIELD_LIMIT)}
    data, lines = {}, {}
    for key, value in raw.items():
        key = str(key)[:80]
        if key in BODY_FIELDS and isinstance(value, str):
            lines[key] = value.count('\n') + 1 if value else 0
            data[key] = _field(value, BODY_FIELDS[key])
        elif key == 'edits' and isinstance(value, list):
            data[key] = [{k: _field(v, 400) for k, v in item.items()} if isinstance(item, dict) else _field(item, 400)
                         for item in value[:20]]
            lines[key] = len(value)
        else:
            data[key] = _field(value, TOOL_FIELD_LIMIT)
    arguments = {'source': 'claude', 'tool': tool, 'input': data}
    if lines:
        arguments['lines'] = lines
    if len(json.dumps(arguments, ensure_ascii=False)) > TOOL_INPUT_LIMIT:
        arguments['input'] = {k: (v if not isinstance(v, (str, list, dict)) else _clip(v, 600)) for k, v in data.items()}
    return arguments


def agent_label(raw):
    """Short display name for a Claude Code subagent from its Agent/Task call."""
    raw = raw if isinstance(raw, dict) else {}
    kind = raw.get('subagent_type') if isinstance(raw.get('subagent_type'), str) else ''
    description = raw.get('description') if isinstance(raw.get('description'), str) else ''
    label = ' · '.join(part.strip()[:60] for part in (kind, description) if part and part.strip())
    return label or '子代理'


# ---------------------------------------------------------------- host side of the control protocol

def _call_origin(event):
    origin = {}
    for key, target, prefix in [('agent_id','agent_id',''), ('parent_tool_use_id','parent_call_id','cc-')]:
        value = event.get(key)
        if isinstance(value, str) and value:
            origin[target] = prefix + value[:64]
    return origin

class _Writer:
    """Serialized JSON-lines writer for the CLI's stdin."""

    def __init__(self, stream):
        self.stream, self.closed, self.lock = stream, False, threading.Lock()

    def send(self, value):
        with self.lock:
            if self.closed:
                return False
            try:
                self.stream.write((json.dumps(value, ensure_ascii=False) + '\n').encode('utf-8'))
                self.stream.flush()
                return True
            except (OSError, ValueError):
                self.closed = True  # The process exited; its exit status reports why.
                return False

    def close(self):
        with self.lock:
            self.closed = True
            # A failed send marks the protocol closed but may leave the handle open.
            try:
                self.stream.close()
            except (OSError, ValueError):
                pass


def _success(request_id, response):
    return {'type': 'control_response',
            'response': {'subtype': 'success', 'request_id': request_id, 'response': response}}


def _failure(request_id, message):
    return {'type': 'control_response', 'response': {'subtype': 'error', 'request_id': request_id, 'error': message}}


def _deny(message):
    return {'behavior': 'deny', 'message': message}


def _short(value, limit):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return _clip(redact(text, limit * 2), limit)


class _Host:
    """Answers Claude Code's control requests; asks the human through the ask_user card when needed.

    ``inbox`` is the worker's run inbox (None when the run is not interactive).
    Outside full mode every permission request is denied; asking questions is
    always allowed because it cannot change anything.
    """

    def __init__(self, emit, inbox, mode, options, alive=lambda: True, sleep=time.sleep, awake=None):
        self.emit, self.inbox, self.mode, self.awake = emit, inbox, mode, awake
        approval = (options or {}).get('approval', 'ask')
        self.approval = (approval if approval in APPROVALS else 'ask') if mode == 'full' else 'deny'
        self.always = False
        self.alive, self.sleep = alive, sleep
        self.asked = 0
        self.question_requests = set()
        self.suspended_question = None
        self.notes_sent = 0

    @property
    def interactive(self):
        return self.inbox is not None and getattr(self.inbox, 'enabled', False)

    # -- supplements
    def deliver_notes(self, writer, *, turn_done=False):
        """Forward queued mid-run supplements; True when at least one reached the CLI."""
        if not self.interactive or writer.closed:
            return False
        items = self.inbox.take()
        promoted = {item.get('input_id') for item in items if item.get('kind') == 'flush'}
        delivered = []
        for note in items:
            if note.get('kind', 'note') != 'note':
                continue
            if turn_done or note.get('send_now', True) or note['id'] in promoted:
                if writer.send(user_message(note_message(note))):
                    delivered.append(note)
                    continue
            self.inbox.queue.append(note)
        if delivered:
            self.notes_sent += len(delivered)
            self.emit('input_ack', ids=[note['id'] for note in delivered])
            self.emit('status', text=f'已把 {len(delivered)} 条执行中补充交给 Claude Code，它会在下一步前看到。')
        return bool(delivered)

    # -- asking the human
    def _wait_answer(self, call_id, pending_notes):
        while True:
            items = self.inbox.take()
            # A synchronous approval can briefly preempt a Codex asynchronous card.
            # Keep only that specific answer, never use it to satisfy this request.
            pending_notes.extend(item for item in items if item.get('kind') != 'answer'
                                 or (self.suspended_question and item.get('question_id') == self.suspended_question))
            answer = next((item for item in items if item.get('kind') == 'answer'
                           and item.get('question_id') == call_id), None)
            if answer is not None:
                return answer
            if not self.alive():
                return None
            self.sleep(POLL_SECONDS)

    def ask(self, question, options, origin=None, *, interaction_kind='question', native=None,
            allow_custom=True, required=True, structured=False):
        """Return one fresh text or structured reply, or None when nobody can answer."""
        if not self.interactive:
            return None
        self.asked += 1
        call_id = 'cc-ask-' + uuid.uuid4().hex[:12]
        origin = origin or {}
        if origin.get('agent_id'):
            question = '子代理 ' + origin['agent_id'] + ' · ' + question
        arguments = question_arguments(question, options, interaction_kind, native=native,
                                       allow_custom=allow_custom, required=required)
        # A queued supplement (even "允许") predates this question and cannot
        # authorize it. Preserve it for normal delivery after the fresh answer.
        pending_notes = self.inbox.take()
        try:
            self.emit('tool', name='ask_user', arguments=arguments, call_id=call_id, status='waiting', **origin)
            # Human waits may take hours; release the stay-awake lease meanwhile.
            held = self.awake is not None and getattr(self.awake, 'active', False)
            if held:
                self.awake.release()
            try:
                answer = self._wait_answer(call_id, pending_notes)
            finally:
                if held:
                    self.awake.acquire()
        finally:
            self.inbox.queue = pending_notes + list(getattr(self.inbox, 'queue', []))
        if answer is None:
            self.emit('tool', name='ask_user', arguments=arguments, call_id=call_id, status='error', **origin,
                      result={'ok': False, 'error': {'code': 'cli_exited', 'message': 'CLI 已结束，未等到回答。'}})
            return None
        self.emit('input_ack', ids=[answer['id']])
        receipt = {'answer': answer['text'], 'from': 'user'}
        if answer.get('skipped'):
            receipt.update(skipped=True, answered=False)
        self.emit('tool', name='ask_user', arguments=arguments, call_id=call_id, status='complete', **origin,
                  result={'ok': True, 'result': receipt})
        return answer if structured else answer['text']

    # -- control requests
    def handle(self, event):
        request_id = event.get('request_id')
        request = event.get('request') if isinstance(event.get('request'), dict) else {}
        if not isinstance(request_id, str):
            return None
        if request.get('subtype') != 'can_use_tool':
            return _failure(request_id, '模型工作台不处理这种 Claude Code 控制请求：' + _clip(str(request.get('subtype')), 60))
        tool = str(request.get('tool_name') or '')
        payload = request.get('input') if isinstance(request.get('input'), dict) else {}
        origin = {**_call_origin(event), **_call_origin(request)}
        tool_use = request.get('tool_use_id')
        if isinstance(tool_use, str) and tool_use:
            origin['related_call_id'] = 'cc-' + tool_use[:64]
        if tool == 'AskUserQuestion':
            if request_id in self.question_requests:
                return None
            self.question_requests.add(request_id)
            return _success(request_id, self._questions(payload, origin))
        return _success(request_id, self._permission(tool, payload, request, origin))

    def _questions(self, payload, origin=None):
        questions = payload.get('questions') if isinstance(payload.get('questions'), list) else []
        if not self.interactive:
            return _deny('这次运行无法向用户提问；请按合理假设继续，并在最终回答里说明这些假设。')
        if not 1 <= len(questions) <= 8 or any(
                not isinstance(q, dict) or not isinstance(q.get('question'), str) or not q['question'].strip()
                or q.get('isSecret') for q in questions):
            return _deny('提问内容无效或需要秘密输入，无法使用普通问答卡。')
        if len({q['question'] for q in questions}) != len(questions):
            return _deny('题干重复，Claude Code 无法按题干区分回答。请换用不同题干。')
        answers = {}
        for i, item in enumerate(questions, 1):
            index = f' {i}/{len(questions)}' if len(questions) > 1 else ''
            header = f'（{item["header"]}）' if isinstance(item.get('header'), str) else ''
            text = 'Claude Code 提问' + index + header + '：' + item['question']
            answer = self.ask(text, item.get('options'), origin, native=item, structured=True)
            if answer is None:
                return _deny('Claude Code 已结束或无法等待用户回答。')
            # AskUserQuestionInput.answers is keyed by the *unmodified* question text.
            # The installed SDK declares comma-separated strings, not JSON arrays.
            answers[item['question']] = answer['text']
        updated = {**payload, 'answers': answers}
        # A freeform response overrides the whole answer map in the native tool.
        updated.pop('response', None)
        return {'behavior': 'allow', 'updatedInput': updated}

    def _permission(self, tool, payload, request, origin=None):
        if self.mode != 'full':
            if tool == 'ExitPlanMode':
                return _deny('工作台当前不是完全访问模式，不能退出 plan 模式；请把计划直接作为最终回答给出。')
            return _deny('工作台当前不是完全访问模式，' + (tool or '该操作') + ' 已被拒绝。')
        if self.approval == 'allow' or self.always:
            return {'behavior': 'allow', 'updatedInput': payload}
        if self.approval == 'deny':
            return _deny('用户设置为自动拒绝需要审批的操作。')
        reason = request.get('decision_reason') or request.get('description') or ''
        question = ('Claude Code 请求执行 ' + (tool or '未知操作') + '：\n' + _short(payload, 1200)
                    + ('\n原因：' + _short(reason, 300) if reason else '')
                    + '\n是否允许？也可以直接写不允许的原因或改法。')
        answer = self.ask(question, [ASK_ALLOW, ASK_ALWAYS, ASK_DENY], origin, interaction_kind='permission')
        if answer is None:
            return _deny('这次运行无法询问用户，需要审批的操作已被拒绝。')
        value = answer.strip()
        if value == ASK_ALWAYS:
            self.always = True
            return {'behavior': 'allow', 'updatedInput': payload}
        if value.lower() in _YES:
            return {'behavior': 'allow', 'updatedInput': payload}
        if value == ASK_DENY:
            return _deny('用户拒绝了这个操作。')
        return _deny('用户拒绝了这个操作，并说明：' + _clip(value, 2000))


# ---------------------------------------------------------------- process

class _RunLifecycle:
    """A result ends a turn, not necessarily background work or its control requests.

    Use the native SDK's session-state handshake plus the background task level:
    local print mode can report idle while background Bash is still alive.
    Older CLIs emit no state and retain the result/EOF behavior. The fallback
    clock covers unaccounted-for post-result waits, not live jobs or human waits.
    """

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.state = None
        self.result_received = False
        self.deadline = None
        self.background_tasks = []
        self.task_notifications = set()

    def sent_input(self):
        self.result_received = False
        self.deadline = None

    def arm(self):
        self.deadline = None if self.state == 'requires_action' or self.background_tasks else self.clock() + RUN_END_TIMEOUT

    def feed(self, event):
        kind = event.get('type')
        subtype = event.get('subtype')
        if kind == 'system' and subtype == 'background_tasks_changed':
            # Native protocol documents REPLACE semantics, not start/finish
            # edge pairing. In local print mode idle can still have live Bash.
            if isinstance(event.get('tasks'), list):
                before = {task.get('task_id') for task in self.background_tasks if isinstance(task, dict)}
                after = {task.get('task_id') for task in event['tasks'] if isinstance(task, dict)}
                removed = before - after
                if removed - self.task_notifications:
                    # The level and task_notification bookend may arrive in
                    # either order. Neither one makes an old idle/result final.
                    self.result_received = False
                self.task_notifications.difference_update(removed)
                self.background_tasks = event['tasks']
                if removed or self.background_tasks:
                    self.arm()
            return False
        if kind == 'system' and subtype == 'task_notification':
            # Completion queues another model turn. The preceding result/idle
            # belongs to the turn that launched it and cannot close its stdin.
            if isinstance(event.get('task_id'), str):
                self.task_notifications.add(event['task_id'])
            self.result_received = False
            self.arm()
            return False
        if kind == 'result':
            self.result_received = True
            if not self.background_tasks and (self.state is None or self.state == 'idle'):
                return True
            self.arm()
        elif kind == 'system' and subtype == 'session_state_changed':
            state = event.get('state')
            if state not in ('idle', 'running', 'requires_action'):
                return False
            self.state = state
            if state == 'idle' and self.result_received and not self.background_tasks:
                return True
            if state == 'requires_action':
                self.deadline = None
            elif self.result_received:
                self.arm()
        elif kind in ('assistant', 'stream_event') and not _call_origin(event):
            self.deadline = None
        return False

    def expired(self):
        return self.deadline is not None and self.clock() >= self.deadline


def _execute(command, cwd, env, content, mapper, host=None, timeout=None):
    """Run one claude process over bidirectional stream-json; return (exit_code, stderr_tail)."""
    tail = deque(maxlen=40)
    process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, creationflags=_creation_flags())
    lines = queue.Queue()

    def pump():
        try:
            for raw in process.stdout:
                lines.put(raw)
                del raw
        except (OSError, ValueError):
            pass
        lines.put(None)

    output_reader = threading.Thread(target=pump, daemon=True)
    output_reader.start()
    reader = threading.Thread(target=cli_agy._drain, args=(process.stderr, tail.append, 2000), daemon=True)
    reader.start()
    stop_lock = threading.Lock()

    def stop():
        # Stop only this owned CLI tree, including tools holding inherited pipes.
        import cli_adapter_common
        with stop_lock:
            cli_adapter_common.stop_process(process)

    timer = threading.Timer(timeout, stop) if timeout else None
    if timer:
        timer.start()
    writer = _Writer(process.stdin)
    lifecycle = _RunLifecycle()
    lifecycle_error = ''

    def deliver_notes(*, turn_done=False):
        if host is not None and host.deliver_notes(writer, turn_done=turn_done):
            lifecycle.sent_input()
            return True
        return False

    if host is not None:
        host.alive = lambda: process.poll() is None
    try:
        writer.send({'type': 'control_request', 'request_id': 'mwb-init-' + uuid.uuid4().hex[:8],
                     'request': {'subtype': 'initialize'}})
        writer.send(user_message(content))
        next_input_poll = time.monotonic() + POLL_SECONDS
        while True:
            if time.monotonic() >= next_input_poll:
                deliver_notes()
                next_input_poll = time.monotonic() + POLL_SECONDS
            event = None  # Release the preceding event before waiting for more output.
            try:
                raw = lines.get(timeout=POLL_SECONDS)
            except queue.Empty:
                if lifecycle.expired():
                    lifecycle_error = 'Claude Code 回答后未完成会话收尾；等待超时，已结束本次 CLI。'
                    stop()
                    break
                continue
            if raw is None:
                break
            event = mapper.feed(raw.decode('utf-8', 'replace'))
            del raw
            if not isinstance(event, dict):
                continue
            kind = event.get('type')
            if kind == 'control_request':
                if writer.closed:
                    # Nobody can answer any more; never leave the CLI hanging on stdin.
                    stop()
                    continue
                response = host.handle(event) if host is not None else \
                    _success(event.get('request_id'), _deny('工作台连接测试不执行工具。'))
                if response is not None:
                    writer.send(response)
            if lifecycle.feed(event):
                # Only a completed run closes stdin. Background notification turns
                # still need this pipe for can_use_tool and AskUserQuestion.
                if not deliver_notes(turn_done=True):
                    writer.close()
        try:
            code = process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            stop()
            code = process.wait(timeout=5)
        if lifecycle_error:
            code = code or 1
    finally:
        if timer:
            timer.cancel()
        try:
            if process.poll() is None:
                stop()
        finally:
            writer.close()
            output_reader.join(timeout=5)
            reader.join(timeout=5)
            for stream in (process.stdout, process.stderr):
                try:
                    stream.close()
                except OSError:
                    pass
    stderr = b''.join(tail).decode('utf-8', 'replace')
    if lifecycle_error:
        stderr += '\n' + lifecycle_error
    return code, redact(stderr[-STDERR_TAIL * 3:], STDERR_TAIL)


def _errors(result):
    items = result.get('errors') if isinstance(result, dict) else None
    return [str(item) for item in items] if isinstance(items, list) else []


def _stale_session(mapper):
    """Only an explicit unknown session with no execution evidence allows a fresh attempt."""
    if mapper.init_seen or mapper.tools or mapper.text or not isinstance(mapper.result, dict):
        return False
    return any(_STALE_SESSION.search(item) for item in _errors(mapper.result))


def _source_key(item):
    import providers
    from ai_platform.contracts.inference import MicuError
    try:
        return providers.get_key(item['id'], expected=item)
    except MicuError as error:
        raise ClaudeError('cli_claude_key', '这个来源还没有可用的密钥，请在来源设置里保存后重试。') from error


def run(request, emit, item, inbox=None, rules='', awake=None, linked=None):
    """Run one turn through Claude Code; returns a worker exit code."""
    import cli_registry
    if cli_registry.unsupported_delegation(request):
        emit('error', code='cli_claude_delegation', stage='execution',
             text='子任务不使用 Claude Code 外壳；请在父任务里改用 API 来源委派。')
        return 1
    base = find_claude()
    if base is None:
        emit('error', code='cli_claude_missing', stage='execution',
             text='未找到 Claude Code CLI；请先安装 @anthropic-ai/claude-code 后重试。')
        return 1
    model = request.get('model', '')
    if not isinstance(model, str) or not _MODEL_ID.fullmatch(model):
        emit('error', code='cli_claude_model', stage='input', text='Claude Code 模型名无效。')
        return 1
    content = user_content(request)
    cli_command = request.get('cli_command')
    if cli_command:
        checked = cli_registry.validate_run_command(item, cli_command)
        name, arguments = checked['name'], checked['arguments']
        if name == 'fast' and arguments not in ('on', 'off'):
            emit('error', code='cli_command_arguments', stage='input', text='/fast 需要 on 或 off。')
            return 1
        if name in ('rename', 'skill') and not arguments:
            emit('error', code='cli_command_arguments', stage='input', text='此命令需要参数。')
            return 1
        if name == 'skill':
            skill, _, extra = arguments.partition(' ')
            if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_:/-]{0,119}', skill):
                emit('error', code='cli_command_arguments', stage='input', text='技能名称无效。')
                return 1
            content = '/' + skill + (' ' + extra if extra else '')
        else:
            content = '/' + ('code-review' if name == 'review' else name) + (' ' + arguments if arguments else '')
    if not _has_content(content):
        emit('error', code='cli_claude_prompt', stage='input', text='本轮消息为空，未调用 Claude Code。')
        return 1
    cwd = request['workspace']
    if not Path(cwd).is_dir():
        emit('error', code='cli_claude_workspace', stage='input', text='项目目录不存在，未调用 Claude Code。')
        return 1
    mode = request.get('mode', 'full')
    data_dir, chat_id = request['data_dir'], request.get('chat_id', '')
    import reasoning_effort
    options = reasoning_effort.cli_options(load_options(data_dir), request.get('effort', ''), 'claude')
    import cli_adapter_common
    record = cli_adapter_common.session_record(data_dir, 'claude', chat_id) if options.get('resume', True) else {}
    session = record.get('conversation_id')
    binding = cli_adapter_common.source_binding(item)
    native = _native_auth(item)
    new_scope = api_project_scope(item, cwd)
    if session:
        old_binding = record.get('binding')
        if ((old_binding and old_binding != binding) or (not old_binding and (native or item.get('api_source_id')))
                or (record.get('model') and record['model'] != model)
                or (record.get('project_scope') and record['project_scope'] != new_scope)):
            session = None
            if cli_command and cli_command.get('name') == 'compact':
                emit('error', code='cli_claude_session', stage='input', text='当前来源、模型和项目没有可整理的 Claude Code 会话。')
                return 1
            emit('status', text='来源、模型或项目绑定已变化，本轮建立独立 Claude Code 会话；原历史保留。')
    # Existing unscoped sessions keep their native transcript location on resume.
    project_scope = record.get('project_scope', '') if session else new_scope
    try:
        key = None if native else _source_key(item)
    except ClaudeError as error:
        emit('error', code=error.code, stage='input', text=error.message)
        return 1
    try:
        system = system_file(data_dir, cli_rules.compose(LABEL, model, cwd, mode, rules))
    except OSError:
        system = None
        emit('status', text='工作台说明和全局规则未能写入 Claude Code 的系统提示文件，本轮不带这些内容。')
    if inbox is not None and request.get('cli_input') is not True:
        # An older backend refuses CLI answers: a question card would wait forever. Never raise one.
        inbox = None
        emit('status', text='当前后台版本还不能把回答和补充转给 Claude Code，本轮不会向你提问'
             '（需要审批的操作按「CLI 设置」处理，CC 的提问让它按合理假设继续）；关窗重开工作台后即可回答和补充。')
    host = _Host(emit, inbox, mode, options, awake=awake)
    images = sum(1 for block in content if block['type'] == 'image') if isinstance(content, list) else 0
    extras = [flag for flag in option_flags(options, mode) if flag.startswith('--')]
    approval = {'ask': '需要审批时问你', 'allow': '需要审批的操作自动允许', 'deny': '需要审批的操作自动拒绝'}[host.approval]
    emit('status', text='已交给 Claude Code，权限模式 ' + permission_mode(mode, options) + '，' + approval +
         ('，续接上次会话' if session else '') + (f'，附带 {images} 张图片' if images else '') +
         (f'，附上 {len(linked)} 个关联对话的导出' if linked else '') +
         ('，附加参数 ' + ' '.join(extras) if extras else '') +
         ('；由 Claude Code 管理本机登录。' if native else '；密钥只留在本机网关。'))
    read_dirs = sorted({str(Path(entry['path']).parent) for entry in linked or []})
    sent_full = []

    def message_for(current):
        if cli_command:
            return content  # Slash must stay at the beginning; no linked-chat preface.
        # Full linked-chat note until this CLI session has received it for every link; then only file pointers.
        full = cli_links.needs_full(linked or [], current)
        sent_full[:] = [True]  # Either the full note goes out now or the session already had it.
        return cli_links.with_note(content, cli_links.note(linked or [], full=full))

    mapper = _Mapper(emit)
    try:
        manager = nullcontext(None) if native else Gateway(item['base_url'], key, auth=item.get('auth'), headers=item.get('headers'), user_agent=item.get('user_agent'))
        with manager as gateway:
            env = child_env(data_dir, native=True) if native else child_env(data_dir, gateway, project_scope=project_scope)
            code, stderr = _execute(build_command(base, mode, model, session, options, system, read_dirs), cwd, env,
                                    message_for(session), mapper, host)
            if session and _stale_session(mapper):
                project_scope = new_scope
                if project_scope:
                    env['CLAUDE_CODE_PROJECT_DIR_NAME'] = project_scope
                # Keep the old binding unless a replacement session actually starts.
                emit('status', text='上次的 Claude Code 会话不存在，改为新会话重试一次。')
                mapper = _Mapper(emit)
                code, stderr = _execute(build_command(base, mode, model, None, options, system, read_dirs), cwd, env,
                                        message_for(None), mapper, host)
    except OSError:
        emit('error', code='cli_claude_launch', stage='execution', text='无法启动 Claude Code 或本机网关。')
        return 1
    if mapper.init_seen and mapper.session_id:
        try:
            save_conversation(data_dir, chat_id, mapper.session_id, model, binding, project_scope)
        except OSError:
            emit('status', text='Claude Code 会话编号未能保存，下一轮将开启新会话。')
        if sent_full and sent_full[0] and mapper.result is not None:
            cli_links.mark_sent(linked or [], mapper.session_id)
    if mapper.bad_lines:
        emit('status', text=f'Claude Code 输出中有 {mapper.bad_lines} 行无法解析，已跳过。')
    return _finish(mapper, code, stderr, model, emit)


def _finish(mapper, code, stderr, model, emit):
    detail = ('：' + stderr) if stderr else ''
    result = mapper.result if isinstance(mapper.result, dict) else {}
    raw_usage = dict(mapper.usage) if any(mapper.usage.values()) else None
    if raw_usage:
        # The CLI quotes API-equivalent cost, also for subscriptions. It is not a debit.
        estimates = getattr(mapper,'cost_estimates',[])
        quote = {'cli_reference_usd':sum(estimates)} if estimates and len(estimates)==mapper.results else {}
        emit('usage', raw=raw_usage, protocol='anthropic', step=1, **quote)
    final = '\n\n'.join(mapper.finals) if mapper.results > 1 else \
        (result.get('result') if isinstance(result.get('result'), str) else '')
    streamed = ''.join(mapper.text)

    def failed(error_code, message):
        # Persist partial output via the ordinary text channel; a result event
        # would make the server treat this run as a success.
        if streamed.strip():
            emit('text', text=streamed)
        emit('error', code=error_code, stage='model', text=message)
        return 1

    if mapper.result is None:
        if code != 0:
            return failed('cli_claude_exit', f'Claude Code 以退出码 {code} 结束' + detail)
        return failed('cli_claude_no_result', 'Claude Code 没有返回最终结果' + detail)
    if result.get('is_error') is True or result.get('subtype') != 'success':
        status = result.get('api_error_status')
        reason = '；'.join(_errors(result)) or final or redact(result.get('subtype') or '未知错误', 60)
        prefix = f'上游返回 HTTP {status}：' if type(status) is int else ''
        return failed('cli_claude_failed', 'Claude Code 未成功完成本轮。' + prefix + redact(reason))
    if code != 0:
        return failed('cli_claude_exit', f'Claude Code 以退出码 {code} 结束' + detail)
    text = final if final.strip() else streamed
    note = denied_note(result.get('permission_denials'))
    if note:
        text = (text.rstrip() + '\n\n' if text.strip() else '') + note
    if not text.strip():
        return failed('cli_claude_empty', 'Claude Code 没有返回文字。')
    emit('result', text=text, usage=raw_usage or {}, returned_model=mapper.model or model,
         steps=mapper.turns or 1)
    return 0


def probe(item, model, data_dir, timeout=PROBE_TIMEOUT, effort=''):
    """Connection test: one minimal real Claude Code turn with no tools, leaving no session."""
    started = time.monotonic()
    base = find_claude()
    if base is None:
        return {'ok': False, 'error_type': 'ClaudeMissing', 'error': '未找到 Claude Code CLI。'}
    if not isinstance(model, str) or not _MODEL_ID.fullmatch(model):
        return {'ok': False, 'error_type': 'ClaudeModel', 'error': '模型名无效。'}
    command = list(base) + ['-p', '--input-format', 'stream-json', '--output-format', 'stream-json', '--verbose',
                            '--permission-prompts', 'none', '--permission-mode', 'plan', '--no-session-persistence',
                            '--tools', '', '--model', model]
    if effort:
        if effort not in EFFORTS:
            return {'ok': False, 'error_type': 'ClaudeEffort', 'error': 'Claude Code 不支持推理强度 ' + str(effort) + '。'}
        command += ['--effort', effort]
    mapper = _Mapper(lambda *args, **values: None)
    try:
        native = _native_auth(item)
        manager = nullcontext(None) if native else Gateway(item['base_url'], _source_key(item), auth=item.get('auth'), headers=item.get('headers'),
                                                           user_agent=item.get('user_agent'))
        with manager as gateway:
            env = child_env(data_dir, native=True) if native else child_env(data_dir, gateway)
            env['CLAUDE_CODE_DISABLE_AUTO_MEMORY'] = '1'
            cwd = tempfile.gettempdir() if native else str(Path(data_dir))
            code, stderr = _execute(command, cwd, env, PROBE_PROMPT, mapper,
                                    timeout=timeout)
    except ClaudeError as error:
        return {'ok': False, 'error_type': 'ClaudeKey', 'error': error.message}
    except OSError:
        return {'ok': False, 'error_type': 'ClaudeLaunch', 'error': '无法启动 Claude Code 或本机网关。'}
    latency = int((time.monotonic() - started) * 1000)
    result = mapper.result if isinstance(mapper.result, dict) else None
    if result is None or code != 0 or result.get('is_error') is True or result.get('subtype') != 'success':
        reason = '；'.join(_errors(result)) or str((result or {}).get('result') or '') or stderr or f'退出码 {code}'
        return {'ok': False, 'error_type': 'ClaudeProbe', 'error': redact(reason), 'latency_ms': latency}
    return {'ok': True, 'returned_model': mapper.model or model, 'requested_model': model, 'status': 'completed',
            'stop_reason': 'end_turn', 'reply': _clip(str(result.get('result') or ''), 200), 'latency_ms': latency,
            'usage': _usage_raw(result.get('usage')) or {}}
