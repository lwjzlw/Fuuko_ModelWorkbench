"""Shell-mode source: run the official Google Antigravity CLI (agy) headless.

The workbench starts ``agy -p <prompt> --output-format stream-json`` and maps
its JSONL event stream onto ordinary worker events (text/tool/usage/result/
error). Login, tools and permissions belong to agy itself: headless agy
auto-denies anything that needs approval. The workbench never approves on the
user's behalf; ``--dangerously-skip-permissions`` is only passed when the user
turned on that agy option themselves AND the chat runs in full mode.
Nothing here touches native_state; agy keeps its own conversation, which is
resumed through ``--conversation <id>`` stored per chat.

User-facing agy flags (mode for full access, effort, agent, sandbox, extra
directories, project, print timeout, per-session settings...) are described by
``OPTION_SCHEMA`` and stored in ``<data>/cli-settings/agy.json``; the UI renders
the schema generically so later CLIs can reuse it.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from pathlib import Path

PROVIDER_ID = 'agy_cli'
PROTOCOL = 'cli_agy'
LABEL = 'Antigravity CLI (agy)'
MODE_MAP = {'chat': 'plan', 'read': 'plan', 'full': 'accept-edits'}
FORBIDDEN_FLAGS = ('--dangerously-skip-permissions',)
MODELS_TTL = 1800
MODELS_FAILURE_TTL = 60
MODELS_TIMEOUT = 30
MAX_STDERR_DIAGNOSTIC_BYTES = 4 * 1024 * 1024
WINDOWS_COMMAND_LIMIT = 32767  # UTF-16 code units, including the terminating NUL.
ARG_LIMIT, ERROR_LIMIT, STDERR_TAIL = 300, 600, 400
TIMEOUT_EXIT_GRACE = 5  # Let agy publish its own partial result before host enforcement.
AUTO_MODE_WARNING = '--mode auto is not available for this account'
_CHAT_ID = re.compile(r'[A-Za-z0-9_-]{1,80}')
_CONVERSATION_ID = re.compile(r'[A-Za-z0-9_-]{1,128}')
_MODEL_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}')
_SECRET = re.compile(r'(?i)(bearer\s+)\S+|\b(sk|key|token|ya29)[-_.][A-Za-z0-9_\-.]{8,}|(api[_-]?key|token|secret|password)\s*[=:]\s*\S+')

# Tests inject a fake executable here (argv prefix list, e.g. [python, fake.py]).
AGY_COMMAND = None
_MODELS_FETCH_LOCK = threading.Lock()
_MODELS_LOCK = threading.Lock()
_MODELS_CACHE = {'at': 0.0, 'ttl': 0, 'models': None}


class AgyError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def redact(text, limit=ERROR_LIMIT):
    text = _SECRET.sub(lambda m: (m.group(1) or '') + '***', str(text or ''))
    text = ' '.join(text.split())
    return text[:limit]


def find_agy():
    """argv prefix for agy, or None. Batch wrappers are refused (cmd.exe would re-parse the prompt)."""
    if AGY_COMMAND:
        return list(AGY_COMMAND)
    if os.environ.get('MODELWORKBENCH_AGY_CLI', '').strip() == '0':
        # Isolated test servers opt out of discovering the machine's real CLI.
        return None
    path = shutil.which('agy')
    if not path:
        return None
    if os.name == 'nt' and Path(path).suffix.lower() in ('.cmd', '.bat'):
        return None
    return [path]


def available():
    return find_agy() is not None


def _popen_kwargs():
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    env = os.environ.copy()
    env['PYTHONIOENCODING'] = 'utf-8'
    env['NO_COLOR'] = '1'
    return {'stdin': subprocess.DEVNULL, 'stdout': subprocess.PIPE, 'stderr': subprocess.PIPE,
            'creationflags': flags, 'env': env}


def parse_models(text):
    rows, seen = [], set()
    for line in str(text or '').splitlines():
        line = line.strip()
        if not line or '\t' not in line:
            continue
        identity, _, label = line.partition('\t')
        identity, label = identity.strip(), label.strip()
        if not _MODEL_ID.fullmatch(identity) or identity in seen:
            continue
        seen.add(identity)
        rows.append({'id': identity, 'label': (label or identity)[:200]})
    return rows


def _models_fresh():
    cached = _MODELS_CACHE
    return cached['models'] is not None and time.monotonic() - cached['at'] < cached['ttl']


def location_error(diagnostic):
    message = diagnostic.lower()
    return ('not eligible for antigravity' in message
            and 'not currently available in your location' in message)


def list_models(refresh=False, timeout=MODELS_TIMEOUT):
    """Discover exact IDs. The interactive ACP catalog can outlive print availability."""
    # Serialize discovery without blocking ordinary source listings on a slow CLI.
    with _MODELS_FETCH_LOCK:
        with _MODELS_LOCK:
            if not refresh and _models_fresh():
                return [dict(row) for row in _MODELS_CACHE['models']]
        started = time.monotonic()
        region_error = False
        try:
            command = find_agy()
            if command is None:
                raise FileNotFoundError()
            done = subprocess.run(command + ['models'], timeout=timeout, **_popen_kwargs())
            rows = parse_models(done.stdout.decode('utf-8', 'replace')) if done.returncode == 0 else []
            if done.returncode and location_error((done.stderr or b'').decode('utf-8', 'replace')):
                region_error = True
                remaining = timeout - (time.monotonic() - started) if timeout else MODELS_TIMEOUT
                if remaining > 0:
                    import cli_agy_acp
                    rows = cli_agy_acp.catalog_models(command, remaining)
        except (OSError, subprocess.SubprocessError):
            rows = []
        with _MODELS_LOCK:
            if not rows:
                rows = _MODELS_CACHE['models'] or []
                _MODELS_CACHE.update(at=time.monotonic(), ttl=MODELS_FAILURE_TTL, models=rows)
                if refresh:
                    if region_error:
                        raise ValueError('agy models 未通过地区资格检查，ACP 也未返回可用目录。')
                    raise ValueError('agy models 未返回有效目录，请检查本机 CLI 登录。')
            else:
                _MODELS_CACHE.update(at=time.monotonic(), ttl=MODELS_TTL, models=rows)
            return [dict(row) for row in rows]


def cached_models():
    """Cached native catalog without ever starting agy (possibly stale or empty)."""
    with _MODELS_LOCK:
        rows = _MODELS_CACHE['models']
        return [dict(row) for row in rows] if rows else []


def models_cached():
    """Expired rows remain available for display but should trigger picker discovery."""
    with _MODELS_LOCK:
        return bool(_MODELS_CACHE['models']) and _models_fresh()


def clear_models_cache():
    with _MODELS_FETCH_LOCK, _MODELS_LOCK:
        _MODELS_CACHE.update(at=0.0, ttl=0, models=None)


# ---------------------------------------------------------------- options

EFFORTS = ('low', 'medium', 'high', 'xhigh', 'max')
FULL_MODES = ('accept-edits', 'auto', 'plan')
_NAME = re.compile(r'[A-Za-z0-9_@.][A-Za-z0-9 _@.:/\-]{0,119}')
SETTINGS_LIMIT = 8000
MAX_ADD_DIRS = 8

OPTION_SCHEMA = [
    {'key': 'full_mode', 'type': 'select', 'flag': '--mode', 'default': 'accept-edits',
     'label': '完全访问时的 agy 模式',
     'choices': [['accept-edits', 'accept-edits：自动接受文件编辑，其余操作需审批'],
                 ['auto', 'auto：由 agy 自行决定是否需要审批'],
                 ['plan', 'plan：只分析和计划，不改动']],
     'hint': '工作台“只读”“聊天”模式下始终使用 plan。交互模式会显示 agy 审批；print 兼容模式下，需要审批的操作可能被 agy 拒绝。'},
    {'key': 'effort', 'type': 'select', 'flag': '--effort', 'default': '', 'label': '思考强度',
     'choices': [['', '跟随所选模型（推荐）']] + [[value, value] for value in EFFORTS],
     'hint': '仅用于不含强度档位的基础模型名。已选 -low/-medium/-high 等具体模型时，以该模型为准，不叠加此参数；要换档位请在模型列表选对应变体。'},
    {'key': 'agent', 'type': 'text', 'flag': '--agent', 'default': '', 'label': 'Agent',
     'placeholder': '留空用 agy 默认 agent', 'hint': '可用的 agent 见下方「查看 agents」。'},
    {'key': 'project', 'type': 'text', 'flag': '--project', 'default': '', 'label': 'agy 项目',
     'placeholder': '项目 ID 或名称，留空按工作目录'},
    {'key': 'add_dirs', 'type': 'lines', 'flag': '--add-dir', 'default': [], 'label': '附加工作目录',
     'placeholder': '每行一个绝对路径', 'hint': f'最多 {MAX_ADD_DIRS} 个，必须是已存在的目录。'},
    {'key': 'sandbox', 'type': 'bool', 'flag': '--sandbox', 'default': False, 'label': '沙箱运行（限制终端）'},
    {'key': 'disable_slash_commands', 'type': 'bool', 'flag': '--disable-slash-commands', 'default': False,
     'label': '不展开斜杠命令和技能'},
    {'key': 'print_timeout', 'type': 'int', 'flag': '--print-timeout', 'default': 0, 'min': 0, 'max': 86400,
     'label': '单轮时间上限（秒）', 'hint': '0 表示一直等到本轮结束；超时后返回已生成的部分。'},
    {'key': 'settings', 'type': 'json', 'flag': '--settings', 'default': '', 'label': '本次会话的 settings',
     'placeholder': '{"permissions": {"allow": ["..."]}}',
     'hint': 'settings.json 键组成的 JSON 对象，只对工作台发起的 agy 运行生效，不写入 agy 的配置。'},
    {'key': 'resume', 'type': 'bool', 'default': True, 'label': '同一对话续接 agy 会话',
     'hint': '关闭后每轮都开新的 agy 会话。'},
    {'key': 'skip_permissions', 'type': 'bool', 'flag': '--dangerously-skip-permissions', 'default': False,
     'danger': True, 'label': '自动批准全部工具请求（危险）',
     'hint': '只在工作台“完全访问”模式下生效；开启后 agy 可不经审批执行命令、改删文件。'},
]
INFO_COMMANDS = {'version': ['--version'], 'models': ['models'], 'agents': ['agents'],
                 'mcp': ['mcp', 'list'], 'plugins': ['plugin', 'list'], 'changelog': ['changelog']}
INFO_LABELS = {'version': '版本', 'models': '模型', 'agents': 'agents', 'mcp': 'MCP 服务',
               'plugins': '插件', 'changelog': '更新日志'}
_PRINT_REPORTS = {'skills': ('skills', '项目可用技能'), 'agy-help': ('help', '原生无界面命令'),
                  'usage': ('usage', '原生模型用量'), 'quota': ('usage', '原生模型额度'),
                  'credits': ('credits', '原生账户点数')}
COMMANDS = [
    {'name': name, 'label': label, 'description': '在当前工作目录读取 agy 原生 /' + native + ' 报告。',
     'mode': 'native', 'action': 'run_command', 'accepts_arguments': False}
    for name, (native, label) in _PRINT_REPORTS.items()
] + [{'name': 'skill', 'label': '调用 agy 原生技能', 'description': '先核对当前项目的 /skills，再执行对应的技能。',
      'mode': 'native', 'action': 'run_command', 'accepts_arguments': True, 'usage': '/skill 技能名 [任务]'}]


def default_options():
    return {item['key']: copy_default(item['default']) for item in OPTION_SCHEMA}


def copy_default(value):
    return list(value) if isinstance(value, list) else value


def validate_options(values, schema=None, name='agy'):
    """Strictly normalise user options; unknown keys are rejected."""
    if not isinstance(values, dict):
        raise ValueError(name + ' 设置必须是对象。')
    items = OPTION_SCHEMA if schema is None else schema
    schema = {item['key']: item for item in items}
    unknown = sorted(set(values) - set(schema))
    if unknown:
        raise ValueError('未知的 ' + name + ' 设置：' + '、'.join(unknown[:5]))
    result = {item['key']: copy_default(item['default']) for item in items}
    for key, value in values.items():
        item, label = schema[key], schema[key]['label']
        kind = item['type']
        if kind == 'bool':
            if not isinstance(value, bool):
                raise ValueError(label + ' 必须是开关值。')
        elif kind == 'select':
            if value not in [choice[0] for choice in item['choices']]:
                raise ValueError(label + ' 的取值无效。')
        elif kind == 'int':
            if type(value) is not int or not item['min'] <= value <= item['max']:
                raise ValueError(f"{label} 必须是 {item['min']}–{item['max']} 的整数。")
        elif kind == 'text':
            if not isinstance(value, str):
                raise ValueError(label + ' 必须是文字。')
            value = value.strip()
            if value and not _NAME.fullmatch(value):
                raise ValueError(label + ' 只能含字母、数字、空格和 _ @ . : / -，且不能以 - 开头。')
        elif kind == 'lines':
            if isinstance(value, str):
                value = value.splitlines()
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise ValueError(label + ' 必须是路径列表。')
            value = [v.strip() for v in value if v.strip()]
            if len(value) > MAX_ADD_DIRS:
                raise ValueError(f'{label} 最多 {MAX_ADD_DIRS} 个。')
            for path in value:
                if item.get('free'):
                    if len(path) > 200 or path.startswith('-') or any(ord(c) < 32 for c in path):
                        raise ValueError(label + ' 中有无效条目：' + path[:120])
                    continue
                if len(path) > 400 or path.startswith('-') or not Path(path).is_absolute() or not Path(path).is_dir():
                    raise ValueError(label + ' 中有无效目录：' + path[:120])
        elif kind == 'json':
            if not isinstance(value, str):
                raise ValueError(label + ' 必须是 JSON 文本。')
            value = value.strip()
            if len(value) > SETTINGS_LIMIT:
                raise ValueError(f'{label} 不能超过 {SETTINGS_LIMIT} 字符。')
            if value:
                try:
                    parsed = json.loads(value)
                except ValueError:
                    raise ValueError(label + ' 不是有效的 JSON。') from None
                if not isinstance(parsed, dict):
                    raise ValueError(label + ' 必须是 JSON 对象。')
                value = json.dumps(parsed, ensure_ascii=False, separators=(',', ':'))
        result[key] = value
    return result


def _options_path(data_dir):
    return Path(data_dir) / 'cli-settings' / 'agy.json'


def load_options(data_dir):
    """Saved options merged over defaults; an unreadable or invalid file falls back to defaults."""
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


def agy_mode(mode, options=None):
    if mode != 'full':
        return 'plan'
    value = (options or {}).get('full_mode', 'accept-edits')
    return value if value in FULL_MODES else 'accept-edits'


def model_selects_effort(model):
    """A concrete tier selection wins over the optional family-level --effort.

    Never strip a suffix to invent a different model: fixed models such as
    gpt-oss-120b-medium do not expose adjustable effort. This only suppresses
    a redundant selector; it does not assert model availability/capabilities.
    Cached exact IDs are also respected without starting a discovery process.
    """
    return bool(isinstance(model, str) and model and
                (model.rpartition('-')[2] in EFFORTS or
                 any(row['id'] == model for row in cached_models())))


def resolve_model(model, effort='', *, models=None):
    """Translate a picker selection to a listed CLI ID; legacy IDs retain their encoded level."""
    import reasoning_effort
    if not model.startswith(('gemini-', 'claude-')):
        return model
    family = reasoning_effort.agy_model_family(model)
    if family != model and effort in ('', 'model', model.rpartition('-')[2]):
        return model
    rows = list_models() if models is None else models
    variants, default = reasoning_effort.agy_selection({'protocol': PROTOCOL}, model, rows)
    if not variants:
        if effort not in ('', 'model'):
            raise ValueError('本机 agy 目录没有为所选模型声明该推理档位。')
        return model
    level = default if effort in ('', 'model') else effort
    if level not in variants:
        raise ValueError('所选推理档位不在本机 agy 目录中，请刷新模型列表。')
    return variants[level]


def option_flags(options, mode, model=''):
    """CLI flags for the saved options (excluding --mode, which build_command sets)."""
    options = options or {}
    flags = []
    if options.get('effort') in EFFORTS and not model_selects_effort(model):
        flags += ['--effort', options['effort']]
    for key, flag in (('agent', '--agent'), ('project', '--project')):
        value = options.get(key)
        if isinstance(value, str) and value and _NAME.fullmatch(value):
            flags += [flag, value]
    for path in options.get('add_dirs') or []:
        flags += ['--add-dir', path]
    if options.get('sandbox') is True:
        flags.append('--sandbox')
    if options.get('disable_slash_commands') is True:
        flags.append('--disable-slash-commands')
    timeout = options.get('print_timeout')
    if type(timeout) is int and timeout > 0:
        flags += ['--print-timeout', f'{timeout}s']
    if isinstance(options.get('settings'), str) and options['settings']:
        flags += ['--settings', options['settings']]
    if options.get('skip_permissions') is True and mode == 'full':
        flags.append('--dangerously-skip-permissions')
    return flags


def describe(data_dir, chat_id=''):
    """Everything the CLI settings panel needs, without starting agy."""
    path = find_agy()
    return {'cli': 'agy', 'label': LABEL, 'available': path is not None,
            'executable': path[-1] if path else '', 'schema': OPTION_SCHEMA, 'values': load_options(data_dir),
            'mode_map': {'chat': 'plan', 'read': 'plan', 'full': '按「完全访问时的 agy 模式」'},
            'conversation_id': load_conversation(data_dir, chat_id) if chat_id else None,
            'info': [[key, INFO_LABELS[key]] for key in INFO_COMMANDS],
            'managed_by_cli': ['登录与账号', '模型额度与计费', 'MCP 服务与插件安装', '持久的 settings.json 与 hooks']}


def _redact_lines(text, limit=6000):
    text = _SECRET.sub(lambda m: (m.group(1) or '') + '***', str(text or ''))
    lines = [line.rstrip() for line in text.replace('\r\n', '\n').split('\n')]
    text = '\n'.join(lines).strip()
    return text if len(text) <= limit else text[:limit] + '\n…（已截断）'


def info(what, timeout=30):
    """Run one read-only agy subcommand on demand (version/models/agents/mcp/plugins/changelog)."""
    if what not in INFO_COMMANDS:
        raise ValueError('不支持的 agy 查询。')
    if what == 'models':
        try:
            rows = list_models(refresh=True, timeout=timeout)
        except ValueError as error:
            return {'ok': False, 'text': str(error)}
        listing = '\n'.join(row['id'] + '\t' + row['label'] for row in rows)
        return {'ok': True, 'text': _redact_lines(listing)}
    command = find_agy()
    if command is None:
        return {'ok': False, 'text': '未找到 agy。'}
    try:
        done = subprocess.run(command + INFO_COMMANDS[what], timeout=timeout, **_popen_kwargs())
    except (OSError, subprocess.SubprocessError) as exc:
        return {'ok': False, 'text': 'agy 运行失败：' + redact(type(exc).__name__, 80)}
    out = done.stdout.decode('utf-8', 'replace')
    err = done.stderr.decode('utf-8', 'replace')
    text = _redact_lines(out if out.strip() else err)
    return {'ok': done.returncode == 0, 'text': text or '（无输出）'}


# ---------------------------------------------------------------- sessions

def _session_path(data_dir, chat_id):
    if not isinstance(chat_id, str) or not _CHAT_ID.fullmatch(chat_id):
        return None
    return Path(data_dir) / 'cli-sessions' / 'agy' / (chat_id + '.json')


def load_conversation(data_dir, chat_id, *, model=None):
    path = _session_path(data_dir, chat_id)
    if path is None or not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        identity = value.get('conversation_id') if isinstance(value, dict) else None
        if isinstance(value, dict) and model is not None and value.get('model'):
            from reasoning_effort import agy_model_family
            if agy_model_family(value['model']) != agy_model_family(model):
                return None
    except (OSError, ValueError):
        return None
    return identity if isinstance(identity, str) and _CONVERSATION_ID.fullmatch(identity) else None


def save_conversation(data_dir, chat_id, conversation_id, model=''):
    path = _session_path(data_dir, chat_id)
    if path is None or not isinstance(conversation_id, str) or not _CONVERSATION_ID.fullmatch(conversation_id):
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    temporary.write_text(json.dumps({'conversation_id': conversation_id, 'model': str(model)[:128],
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


# ---------------------------------------------------------------- agy's own sessions (terminal history)

# Tests point this at a fixture; the real store lives under the user's agy home.
AGY_HOME = None


def agy_home():
    return Path(AGY_HOME) if AGY_HOME else Path.home() / '.gemini' / 'antigravity-cli'


def bound_conversations(data_dir):
    """agy conversation ids already attached to a workbench chat -> chat id."""
    folder = Path(data_dir) / 'cli-sessions' / 'agy'
    bound = {}
    if folder.is_dir():
        for path in folder.glob('*.json'):
            identity = load_conversation(data_dir, path.stem)
            if identity:
                bound[identity] = path.stem
    return bound


def _uri_path(uri):
    from urllib.parse import unquote, urlparse
    try:
        parsed = urlparse(uri)
        if parsed.scheme != 'file':
            return ''
        path = unquote(parsed.path)
        return path[1:].replace('/', '\\') if os.name == 'nt' and re.match(r'/[A-Za-z]:', path) else path
    except (TypeError, ValueError):
        return ''


def external_conversations(data_dir, limit=100, include_bound=False):
    """agy's top-level conversations from its summary index, read-only.

    Only the summary table is read (title/preview/step count/time/workspace);
    message bodies stay in agy's private per-conversation stores and login
    files are never opened."""
    import sqlite3
    path = agy_home() / 'conversation_summaries.db'
    if not path.is_file():
        return []
    bound = bound_conversations(data_dir)
    try:
        con = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=2)
        try:
            con.row_factory = sqlite3.Row
            rows = con.execute(
                'SELECT conversation_id,title,preview,step_count,last_modified_time,workspace_uris,status,'
                'nesting_depth,killed FROM conversation_summaries ORDER BY last_modified_time DESC LIMIT ?',
                (int(limit) * 2,)).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return []
    items = []
    for row in rows:
        identity = row['conversation_id']
        if not isinstance(identity, str) or not _CONVERSATION_ID.fullmatch(identity):
            continue
        if (row['nesting_depth'] or 0) > 0 or row['killed']:
            continue
        if identity in bound and not include_bound:
            continue
        try:
            workspaces = [_uri_path(u) for u in json.loads(row['workspace_uris'] or '[]') if isinstance(u, str)]
        except ValueError:
            workspaces = []
        items.append({'conversation_id': identity, 'title': _clip(str(row['title'] or '未命名会话'), 120),
                      'preview': _clip(str(row['preview'] or ''), 300), 'steps': int(row['step_count'] or 0),
                      'updated_at': str(row['last_modified_time'] or '')[:19].replace(' ', 'T'),
                      'workspace': next((w for w in workspaces if w), ''), 'bound_chat_id': bound.get(identity)})
        if len(items) >= limit:
            break
    return items


def import_note(item):
    lines = ['已从终端里的 agy 会话导入：' + item['title']]
    if item.get('preview') and item['preview'] != item['title']:
        lines.append('预览：' + item['preview'])
    if item.get('workspace'):
        lines.append('原工作目录：' + item['workspace'])
    lines.append(f"共 {item.get('steps', 0)} 步。之前的消息保存在 agy 里，这里不逐条显示；直接发消息即可接着这个 agy 会话继续。")
    return '\n'.join(lines)


# ---------------------------------------------------------------- request

def _clip(value, limit):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit] + '…（已截断）'


def tool_preview(value, limit=12000):
    """Bound structured native receipts without losing the command/path in a long tool call."""
    remaining, nodes = limit, 180

    def visit(item, depth):
        nonlocal remaining, nodes
        nodes -= 1
        if depth >= 8 or remaining <= 0 or nodes < 0:
            return '…'
        if isinstance(item, dict):
            public = {}
            for key, child in item.items():
                if remaining <= 0 or nodes <= 0:
                    public['…'] = '已截断'
                    break
                key = str(key)[:120]
                remaining -= len(key)
                if key.lower() in {'api_key', 'apikey', 'access_token', 'refresh_token', 'authorization', 'password', 'secret'}:
                    public[key] = '***'
                elif key in {'data', 'blob'} and item.get('type') in ('image','audio','resource'):
                    public[key] = '（二进制内容）'
                else:
                    public[key] = visit(child, depth + 1)
            return public
        if isinstance(item, list):
            public = []
            for child in item:
                if remaining <= 0 or nodes <= 0:
                    public.append('…')
                    break
                public.append(visit(child, depth + 1))
            return public
        if not isinstance(item, str):
            return item
        text = _redact_lines(item, min(4000, remaining))
        remaining -= len(text)
        return text

    return visit(value, 0)


def prompt_from(request, name='agy'):
    """The current user message verbatim; attachments are not forwarded."""
    content = request['messages'][-1]['content']
    if isinstance(content, str):
        return content
    texts, skipped = [], 0
    for block in content:
        if block.get('type') == 'text':
            texts.append(block['text'])
        else:
            skipped += 1
    text = '\n\n'.join(part for part in texts if part)
    if skipped:
        text += ('\n\n' if text else '') + f'（工作台说明：本条消息有 {skipped} 个图片/附件未传给 {name}。）'
    return text


def build_command(base, prompt, mode, model, conversation=None, options=None, read_dirs=()):
    prompt_flags = ['--input-format', 'stream-json'] if prompt is None else ['-p', prompt]
    command = list(base) + prompt_flags + ['--output-format', 'stream-json',
                            '--mode', agy_mode(mode, options), '--model', model]
    if conversation:
        command += ['--conversation', conversation]
    command += option_flags(options, mode, model)
    for path in read_dirs:
        command += ['--add-dir', str(path)]
    allowed = mode == 'full' and (options or {}).get('skip_permissions') is True
    assert allowed or not any(flag in command for flag in FORBIDDEN_FLAGS)
    _check_command_length(command)
    return command


def _check_command_length(command, *, windows=None):
    """Check the actual escaped CreateProcess command line, without starting agy.

    Oversized prompt text can use the documented NDJSON stdin protocol. CLI
    settings and paths must still fit the platform's command-line limit.
    """
    if not (os.name == 'nt' if windows is None else windows):
        return
    units = len(subprocess.list2cmdline(command).encode('utf-16-le', 'surrogatepass')) // 2 + 1
    if units > WINDOWS_COMMAND_LIMIT:
        raise AgyError('cli_agy_prompt_too_long',
                       '消息和 CLI 参数合计超过 Windows 命令行长度限制，未启动 agy。'
                       '请缩短或拆分消息，或把长材料放入项目文件后在消息中引用其路径。')


def _usage_raw(usage):
    if not isinstance(usage, dict):
        return None
    def count(name):
        value = usage.get(name)
        return value if type(value) is int and value >= 0 else 0
    total_in, cached = count('input_tokens'), count('cache_read_tokens')
    raw = {'input_tokens': max(0, total_in - cached), 'cache_read_input_tokens': cached,
           'output_tokens': count('output_tokens') + count('thinking_tokens')}
    return raw if any(raw.values()) else None


def denied_note(denied):
    names = []
    for item in denied if isinstance(denied, list) else []:
        if isinstance(item, dict):
            name = item.get('display_name') or item.get('action')
            if isinstance(name, str) and name.strip() and name not in names:
                names.append(_clip(name.strip(), 80))
    if not names:
        return ''
    return ('agy 在无界面模式下自动拒绝了：' + '、'.join(names) +
            '；如需允许，请在 agy 的 settings.json 里设置 permissions.allow。')


class _Mapper:
    """Translate agy stream-json events into worker events."""

    def __init__(self, emit):
        self.emit = emit
        self.conversation_id = None
        self.init_seen = False
        self.result = None
        self.text = []
        self.usage_steps = 0
        self.usage_total = {}
        self.bad_lines = 0
        self.events_seen = 0
        self.tools = {}
        self.mode_fallback = False
        self.stream_error = ''
        self.stderr_error = ''

    def _usage(self, usage):
        raw = _usage_raw(usage)
        if raw is None:
            return
        self.usage_steps += 1
        for key, value in raw.items():
            self.usage_total[key] = self.usage_total.get(key, 0) + value
        self.emit('usage', raw=raw, protocol='anthropic', step=self.usage_steps)

    def feed(self, line):
        line = line.strip()
        if not line:
            return
        try:
            event = json.loads(line)
        except ValueError:
            self.bad_lines += 1
            return
        if not isinstance(event, dict):
            self.bad_lines += 1
            return
        self.events_seen += 1
        kind = event.get('event')
        if kind == 'init':
            self.init_seen = True
            identity = event.get('conversation_id')
            if isinstance(identity, str) and _CONVERSATION_ID.fullmatch(identity):
                self.conversation_id = identity
            info = event.get('init') if isinstance(event.get('init'), dict) else {}
            self.emit('status', text='agy 已启动（模型 ' + _clip(str(info.get('model', '')), 80) + '）。')
        elif kind == 'step_update':
            self._step(event.get('step_update') if isinstance(event.get('step_update'), dict) else {})
        elif kind == 'result':
            result = event.get('result')
            self.result = result if isinstance(result, dict) else {}
            identity = self.result.get('conversation_id')
            if isinstance(identity, str) and _CONVERSATION_ID.fullmatch(identity):
                self.conversation_id = identity
        elif kind == 'error':
            self.stream_error = _public_error(event.get('error'))

    def _step(self, step):
        kind, state = step.get('step_type'), step.get('state')
        if state == 'ERROR' and kind in ('agent_response', 'error'):
            self.stream_error = _public_error(step.get('error') or step.get('error_info'))
        if kind == 'agent_response':
            delta = step.get('text_delta')
            if isinstance(delta, str) and delta:
                self.text.append(delta)
                # Streamed preview only (like worker.DeltaBuffer); the final
                # result event carries the authoritative answer text.
                self.emit('delta', text=delta)
            if state == 'DONE':
                self._usage(step.get('usage'))
        elif kind in ('tool', 'subagent'):
            info = step.get('tool_info') if isinstance(step.get('tool_info'), dict) else {}
            index = step.get('step_index')
            call_id = 'agy-' + (str(index) if type(index) is int else uuid.uuid4().hex[:8])
            previous = self.tools.get(call_id, {})
            name = str(step.get('tool_name') or info.get('name') or previous.get('tool') or kind)[:180]
            arguments = {'source':'agy','tool':name,'input':previous.get('input', {})}
            if info.get('parameters') is not None:
                raw = info['parameters']
                if isinstance(raw, str):
                    try: raw = json.loads(raw)
                    except ValueError: pass
                arguments['input'] = tool_preview(raw)
            children = []
            subagent_info = step.get('subagent_info')
            if kind == 'subagent' and isinstance(subagent_info, dict):
                for entry in subagent_info.get('subagents') or []:
                    if not isinstance(entry, dict):
                        continue
                    child_id = entry.get('conversation_id')
                    if isinstance(child_id, str) and _CONVERSATION_ID.fullmatch(child_id):
                        child = {'agent_id': child_id}
                        if entry.get('role') or entry.get('type_name'):
                            child['agent_label'] = redact(entry.get('role') or entry['type_name'], 120)
                        children.append(child)
            if state == 'ERROR':
                cause = info.get('error') or step.get('error') or step.get('error_info') or info.get('output')
                error = cause if isinstance(cause, dict) else {'message': cause}
                status = 'error'
                result = {'ok': False, 'error': {'code': redact(error.get('type') or 'agy_tool_error', 64),
                                                 'message': redact(error.get('message') or 'agy 工具失败。')}}
            elif state == 'DONE':
                receipt = {'source': 'agy', 'state': state}
                if info.get('output') is not None:
                    receipt['output'] = tool_preview(info['output'])
                if children:
                    receipt['subagents'] = children
                status, result = 'complete', {'ok': True, 'result': receipt}
            else:
                status, result = 'running', None
            event = {'name': 'agy·' + name, 'arguments': arguments, 'status': status, 'call_id': call_id}
            if len(children) == 1:
                event['target_agent_id'] = children[0]['agent_id']
                if 'agent_label' in children[0]:
                    event['target_agent_label'] = children[0]['agent_label']
            if result is not None:
                event['result'] = result
            self.tools[call_id] = arguments
            self.emit('tool', **event)


def _drain(stream, sink, limit=None):
    for raw in iter(stream.readline, b''):
        sink(raw if limit is None else raw[-limit:])


def _public_error(value, depth=0):
    """Only public error text, never serialize raw diagnostics or credentials."""
    if isinstance(value, str):
        return redact(value, STDERR_TAIL) if value.strip() else ''
    if isinstance(value, dict) and depth < 3:
        for field in ('short_error', 'message', 'error'):
            text = _public_error(value.get(field), depth + 1)
            if text:
                return text
    return ''


def _structured_stderr_error(line):
    if 'AGY_ERROR:' not in line:
        return ''
    try:
        error = json.loads(line.split('AGY_ERROR:', 1)[1].strip())
    except ValueError:
        return ''
    return _public_error(error)


def _stderr_summary(stderr):
    """Prefer agy's public error over warnings or a truncated JSON envelope."""
    for line in reversed(stderr.splitlines()):
        error = _structured_stderr_error(line)
        if error:
            return error[:STDERR_TAIL]
    # This warning explicitly says execution continues. It is never the cause
    # of an unsuccessful result, even when no better diagnostic was returned.
    relevant = '\n'.join(line for line in stderr.splitlines() if AUTO_MODE_WARNING not in line)
    return redact(relevant[-STDERR_TAIL * 3:], STDERR_TAIL)


def _execute(command, cwd, mapper, stdin_text=None, timeout_seconds=0):
    """Run one agy process; return (exit_code, stderr_tail)."""
    tail = deque(maxlen=40)
    kwargs = _popen_kwargs()
    if stdin_text is not None:
        kwargs['stdin'] = subprocess.PIPE
    process = subprocess.Popen(command, cwd=cwd, **kwargs)
    last_waiting_count = None

    def stderr_line(raw):
        nonlocal last_waiting_count
        tail.append(raw[-2000:])
        if AUTO_MODE_WARNING.encode() in raw and not mapper.mode_fallback:
            mapper.mode_fallback = True
            mapper.emit('status', text='当前账号不支持 agy auto 模式；agy 已将本轮回退为 default 模式。这是模式提示，不表示任务失败。')
        if len(raw) <= MAX_STDERR_DIAGNOSTIC_BYTES:
            error = _structured_stderr_error(raw.decode('utf-8', 'replace'))
            if error:
                mapper.stderr_error = error
        # This is an explicit CLI status, not an inference from elapsed silence.
        # Emit only the recognized count, never arbitrary stderr or credentials.
        match = re.search(rb'root agent idle; waiting for (\d{1,6}) background task\(s\) to finish', raw)
        if match:
            count = int(match.group(1))
            if count != last_waiting_count:
                last_waiting_count = count
                mapper.emit('status', text=f'agy 主模型正在等待 {count} 个后台任务完成；本轮尚未结束。'
                            '如需中断，可使用工作台的停止按钮。')

    reader = threading.Thread(target=_drain, args=(process.stderr, stderr_line), daemon=True)
    reader.start()
    finished, timed_out = threading.Event(), threading.Event()
    watchdog = None
    if timeout_seconds > 0:
        def enforce_timeout():
            if finished.wait(timeout_seconds + TIMEOUT_EXIT_GRACE) or process.poll() is not None:
                return
            timed_out.set()
            mapper.emit('status', text='agy 已超过设置的单轮时间上限且未退出，正在结束本轮进程树；已产生的文件需核对。')
            try:
                from ai_platform_bridge import load_platform
                load_platform()
                from ai_platform.tools.process import kill_tree
                kill_tree(process.pid)
                if process.poll() is None:
                    process.kill()
            except (OSError, subprocess.SubprocessError):
                if process.poll() is None:
                    process.kill()
        watchdog = threading.Thread(target=enforce_timeout, daemon=True)
        watchdog.start()
    writer = None
    write_errors = []
    if stdin_text is not None:
        def write_prompt():
            try:
                with process.stdin:
                    message = {'event': 'user', 'message': {'content': stdin_text}}
                    process.stdin.write((json.dumps(message, ensure_ascii=False) + '\n').encode('utf-8'))
            except (OSError, UnicodeError, ValueError) as error:
                write_errors.append(error)
        writer = threading.Thread(target=write_prompt, daemon=True)
        writer.start()
    try:
        for raw in process.stdout:
            mapper.feed(raw.decode('utf-8', 'replace'))
            del raw
        code = process.wait()
    except BaseException:
        try:
            process.kill()
        except OSError:
            pass
        raise
    finally:
        finished.set()
        if watchdog is not None:
            watchdog.join(timeout=20)
    if writer is not None:
        writer.join(timeout=5)
    reader.join(timeout=5)
    for stream in (process.stdout, process.stderr):
        try:
            stream.close()
        except OSError:
            pass
    stderr = b''.join(tail).decode('utf-8', 'replace')
    if timed_out.is_set():
        return 124, '达到用户设置的单轮时间上限；agy 未自行退出，工作台已中断本轮，工具结果可能未完成。'
    if write_errors and code == 0:
        return 1, 'agy 未完整接收标准输入中的消息。'
    return code, mapper.stderr_error or _stderr_summary(stderr)


def _resume_missing(code, stderr, mapper):
    """Retry only an explicit missing conversation with no execution evidence.

    Even malformed/unknown stdout might describe work already performed, so it
    cannot establish that a fresh attempt is safe. Network/auth/launch errors
    alone never justify discarding the conversation or replaying the prompt.
    """
    if (code == 0 or mapper.init_seen or mapper.result is not None or mapper.events_seen
            or mapper.bad_lines or mapper.tools or mapper.text or mapper.usage_steps):
        return False
    return bool(re.search(
        r'(?i)\b(?:conversation(?:\s+(?:id|with\s+id))?(?:\s+["\']?[A-Za-z0-9_-]+["\']?)?'
        r'\s+(?:was\s+)?not\s+found|no\s+such\s+conversation|unknown\s+conversation'
        r'|conversation\s+(?:does\s+not|doesn\'t)\s+exist)\b', stderr))


def with_preface(preface, prompt):
    """agy has no system-prompt flag: a new conversation's first message carries the conventions."""
    if not preface:
        return prompt
    return (preface + '\n\n————\n以上是工作台在新 agy 会话开头附上的约定和用户规则，不是用户本轮原话；续接的后续轮次不再重复。'
            '\n用户本轮消息：\n' + prompt)


def _print_report(base, native, cwd, options, mode, model):
    command = list(base) + ['-p', '/' + native, '--output-format', 'json', '--mode', agy_mode(mode, options),
                            '--model', model]
    # Administrative options such as permission bypass and slash disabling are
    # unnecessary for a query. Agent/project/sandbox settings select its context.
    for key, flag in [('agent', '--agent'), ('project', '--project'), ('settings', '--settings')]:
        if options.get(key):
            command.extend([flag, options[key]])
    for path in options['add_dirs']:
        command.extend(['--add-dir', path])
    if options['sandbox']:
        command.append('--sandbox')
    done = subprocess.run(command, cwd=cwd, timeout=45, **_popen_kwargs())
    try:
        report = json.loads(done.stdout) if done.returncode == 0 else {}
    except ValueError:
        report = {}
    receipt = report.get('command') if isinstance(report, dict) else None
    if (not isinstance(receipt, dict) or receipt.get('name') != native or report.get('num_turns') != 0
            or report.get('status') != 'SUCCESS'):
        raise ValueError(_redact_lines(done.stderr.decode('utf-8', 'replace'), 500) or '无原生报告回执。')
    return report


def interactive_options_supported(options):
    return not any(options.get(key) for key in ('project', 'settings', 'disable_slash_commands'))


def run(request, emit, rules='', linked=None, inbox=None, awake=None):
    """Run one turn through agy; returns a worker exit code."""
    content = request.get('messages', [{}])[-1].get('content', '')
    images = isinstance(content, list) and any(isinstance(block, dict) and block.get('type') == 'image' for block in content)
    if (request.get('cli_input') is True or images) and not request.get('cli_command') and not request.get('delegation_depth'):
        if interactive_options_supported(load_options(request['data_dir'])):
            import cli_agy_acp
            return cli_agy_acp.run(request, emit, inbox, rules=rules, linked=linked, awake=awake)
        if images:
            emit('error', code='cli_agy_image_transport', stage='input', text='当前 agy 的 print 兼容传输尚未实现图片输入；项目与权限设置已保留，本次未发送。此限制来自工作台传输路径，不代表所选模型不支持图片。')
            return 1
        emit('status', text='当前 agy 含 print 专用项目或设置覆盖，保留原配置使用 print 模式；本轮不支持补充与 Send now。')
    if images and request.get('cli_command'):
        emit('error', code='cli_agy_image_transport', stage='input', text='当前 agy 原生命令通过 print 传输，尚未实现随命令附带图片；本次未发送，未省略图片。普通聊天支持通过 ACP 发送原图。')
        return 1
    import cli_registry
    if cli_registry.unsupported_delegation(request):
        emit('error', code='cli_agy_delegation', stage='execution',
             text='子任务不使用 Antigravity CLI（agy）外壳模式；请在父任务里改用 API 来源委派。')
        return 1
    base = find_agy()
    if base is None:
        emit('error', code='cli_agy_missing', stage='execution',
             text='未找到 Antigravity CLI（agy）；请先安装并登录 agy 后重试。')
        return 1
    model = request.get('model', '')
    if not isinstance(model, str) or not _MODEL_ID.fullmatch(model):
        emit('error', code='cli_agy_model', stage='input', text='agy 模型名无效。')
        return 1
    mode = request.get('mode', 'full')
    data_dir, chat_id = request['data_dir'], request.get('chat_id', '')
    import reasoning_effort
    try:
        model = resolve_model(model, request.get('effort', ''))
    except ValueError as error:
        emit('error', code='cli_agy_model', stage='input', text=str(error))
        return 1
    options = reasoning_effort.cli_options(load_options(data_dir), request.get('effort', ''), 'agy')
    cwd = request['workspace']
    if not Path(cwd).is_dir():
        emit('error', code='cli_agy_workspace', stage='input', text='项目目录不存在，未调用 agy。')
        return 1
    skill = None
    if 'cli_command' in request:
        spec = request.get('cli_command')
        if not isinstance(spec, dict) or not isinstance(spec.get('arguments', ''), str):
            emit('error', code='cli_agy_command', stage='input', text='不支持此 agy 原生命令或参数。')
            return 1
        name, arguments = spec.get('name'), spec.get('arguments', '').strip()
        try:
            if name == 'skill':
                parts = arguments.split(maxsplit=1)
                if not parts or not re.fullmatch(r'[\w][\w.:-]{0,179}', parts[0]):
                    raise ValueError('请用 /skill 技能名 [任务]，名称见 /skills。')
                if options['disable_slash_commands']:
                    raise ValueError('当前 agy 设置关闭了技能展开。')
                report = _print_report(base, 'skills', cwd, options, mode, model)
                catalog = (report['command'].get('data') or {}).get('skills', [])
                if not any(isinstance(row, dict) and row.get('name') == parts[0] for row in catalog):
                    raise ValueError('当前项目未公布此 agy 技能，请用 /skills 查看。')
                skill, prompt = parts[0], parts[1] if len(parts) > 1 else ''
            elif isinstance(name, str) and name in _PRINT_REPORTS and not arguments:
                native, label = _PRINT_REPORTS[name]
                report = _print_report(base, native, cwd, options, mode, model)
                emit('result', text=_redact_lines(report.get('response'), 24000) or '当前没有' + label + '条目。',
                     usage={}, returned_model=model, steps=0)
                return 0
            else:
                raise ValueError('不支持此 agy 原生命令或参数。')
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            emit('error', code='cli_agy_command', stage='execution', text='agy 原生命令未完成。' + redact(error))
            return 1
    else:
        prompt = prompt_from(request)
    if not skill and not prompt.strip():
        emit('error', code='cli_agy_prompt', stage='input', text='本轮消息为空，未调用 agy。')
        return 1
    conversation = load_conversation(data_dir, chat_id, model=model) if options.get('resume', True) else None
    extras = [flag for flag in option_flags(options, mode, model) if flag.startswith('--')]
    if options.get('effort') and model_selects_effort(model):
        emit('status', text='所选 agy 模型 ' + model + ' 已确定具体变体，本轮不叠加全局 effort=' +
             options['effort'] + '。')
    import cli_links
    import cli_rules
    preface = cli_rules.compose(LABEL, model, cwd, mode, rules, ask=cli_rules.ASK_NONE)
    linked = linked or []
    read_dirs = sorted({str(Path(entry['path']).parent) for entry in linked})
    emit('status', text='已交给 Antigravity CLI（agy），模式 ' + agy_mode(mode, options) +
         ('，续接上次 agy 会话' if conversation else '') +
         ('，新会话开头附上工作台约定与全局规则' if preface and not conversation else '') +
         (f'，附上 {len(linked)} 个关联对话的导出' if linked else '') +
         ('，附加参数 ' + ' '.join(extras) if extras else '') + '；登录、工具与权限由 agy 负责。')

    sent_full = []

    def execute_turn(session, mapper):
        # A resumed agy conversation already holds the conventions from its first turn; the full
        # linked-chat note is repeated only until this conversation has received it for every link.
        full_needed = cli_links.needs_full(linked, session)
        full = cli_links.note(linked, full=full_needed)
        text = cli_links.with_note(prompt, full)
        if not session and preface:
            text = with_preface(preface, text)
        if skill:
            text = '/' + skill + (' ' + text if text else '')
        sent_full[:] = [bool(not full_needed or full)]
        try:
            command = build_command(base, text, mode, model, session, options, read_dirs)
        except AgyError as error:
            if error.code != 'cli_agy_prompt_too_long':
                raise
            command = build_command(base, None, mode, model, session, options, read_dirs)
            emit('status', text='本轮消息经 agy 标准输入完整传递，保留工作约定与关联对话说明。')
            return _execute(command, cwd, mapper, stdin_text=text, timeout_seconds=options.get('print_timeout', 0))
        return _execute(command, cwd, mapper, timeout_seconds=options.get('print_timeout', 0))

    mapper = _Mapper(emit)
    try:
        code, stderr = execute_turn(conversation, mapper)
        if conversation and _resume_missing(code, stderr, mapper):
            # Keep the old binding unless a replacement conversation actually
            # starts. A failed retry must not erase the user's existing history.
            emit('status', text='上次的 agy 会话不存在，改为新会话重试一次。')
            mapper = _Mapper(emit)
            code, stderr = execute_turn(None, mapper)
    except AgyError as error:
        emit('error', code=error.code, stage='input', text=error.message)
        return 1
    except OSError as error:
        if getattr(error, 'winerror', None) == 206:
            emit('error', code='cli_agy_prompt_too_long', stage='input',
                 text='Windows 拒绝了过长的 CLI 命令行或可执行文件路径，未启动 agy；请缩短消息或附加参数后重试。')
            return 1
        emit('error', code='cli_agy_launch', stage='execution', text='无法启动 agy 进程。')
        return 1
    if mapper.conversation_id:
        try:
            save_conversation(data_dir, chat_id, mapper.conversation_id, model)
        except OSError:
            emit('status', text='agy 会话编号未能保存，下一轮将开启新会话。')
        if sent_full and sent_full[0] and code == 0:
            cli_links.mark_sent(linked, mapper.conversation_id)
    if mapper.bad_lines:
        emit('status', text=f'agy 输出中有 {mapper.bad_lines} 行无法解析，已跳过。')
    if AUTO_MODE_WARNING in stderr and not mapper.mode_fallback:
        mapper.mode_fallback = True
        emit('status', text='当前账号不支持 agy auto 模式；agy 已将本轮回退为 default 模式。')
    result = mapper.result if isinstance(mapper.result, dict) else {}
    cause = _public_error(result.get('error')) or mapper.stream_error or _stderr_summary(stderr)
    detail = ('原因：' + cause) if cause else 'agy 未返回具体错误原因；已保留会话与部分输出，请先核对已执行操作。'
    text = result.get('response') if isinstance(result.get('response'), str) else ''
    if not text.strip():
        text = ''.join(mapper.text)
    note = denied_note(result.get('denied_actions'))
    if note:
        text = (text.rstrip() + '\n\n' if text.strip() else '') + note
    if not mapper.usage_steps:
        mapper._usage(result.get('usage'))

    def failed(error_code, message):
        # Persist partial output via the ordinary text channel. A result event
        # would make the server treat this run (and its development copy) as a
        # success, so every unsuccessful terminal path ends with an error.
        if text.strip():
            emit('text', text=text)
        emit('error', code=error_code, stage='model', text=message,
             cli_diagnostic={'exit_code': code, 'status': redact(result.get('status'), 40),
                             'finished_reason': redact(result.get('finished_reason'), 80),
                             'mode_fallback': mapper.mode_fallback, 'reason': cause})
        return 1

    if code != 0:
        return failed('cli_agy_exit', f'agy 以退出码 {code} 结束。' + detail)
    if mapper.result is None:
        return failed('cli_agy_no_result', 'agy 没有返回最终结果。' + detail)
    if mapper.bad_lines and not mapper.init_seen:
        return failed('cli_agy_output', 'agy 输出格式无效。' + detail)
    status = result.get('status')
    finished = result.get('finished_reason')
    failure_reasons = {'print_timeout': '达到单轮时间上限，以上为部分回答',
                       'interrupted': '运行被中断，以上为部分回答',
                       'error': '运行出错提前结束，以上为部分回答'}
    if isinstance(finished, str) and finished in failure_reasons:
        return failed('cli_agy_incomplete', 'agy ' + failure_reasons[finished] + '；本轮未完成。' + detail)
    if _public_error(result.get('error')):
        return failed('cli_agy_failed', 'agy 返回错误，本轮未完成。' + detail)
    if status != 'SUCCESS':
        return failed('cli_agy_failed', 'agy 未成功完成本轮（状态 ' + redact(status or '未知', 40) + '）。' + detail)
    if not text.strip():
        return failed('cli_agy_empty', 'agy 没有返回文字（状态 ' + redact(status or '未知', 40) + '）' + detail)
    if isinstance(finished, str) and finished:
        text += '\n\n（agy：' + redact(finished, 40) + '）'
    turns = result.get('num_turns')
    emit('result', text=text, usage=dict(mapper.usage_total), returned_model=model,
         steps=turns if type(turns) is int else mapper.usage_steps)
    return 0


def probe(model, timeout=MODELS_TIMEOUT):
    """Connection test: verify agy runs and the model is listed; no conversation."""
    started = time.monotonic()
    if not available():
        return {'ok': False, 'error_type': 'AgyMissing', 'error': '未找到 agy。'}
    try:
        rows = list_models(refresh=True, timeout=timeout)
        model = resolve_model(model, models=rows)
    except ValueError as error:
        return {'ok': False, 'error_type': 'AgyModels', 'error': str(error),
                'latency_ms': int((time.monotonic() - started) * 1000)}
    latency = int((time.monotonic() - started) * 1000)
    if model not in {row['id'] for row in rows}:
        return {'ok': False, 'error_type': 'AgyModelMissing', 'error': '所选模型不在 agy 返回的模型目录中。',
                'latency_ms': latency}
    return {'ok': True, 'returned_model': model, 'status': 'completed', 'stop_reason': 'listed',
            'reply': 'agy 返回的目录包含该模型（未发送对话）。', 'latency_ms': latency, 'usage': {}}
