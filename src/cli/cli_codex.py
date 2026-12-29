"""Codex app-server adapter. RPC approvals, steering and native maintenance commands.

Native sign-in is owned by Codex. API mode uses a source-isolated CODEX_HOME and
a per-run loopback token, never the upstream key in CLI arguments or config files.
Async message shapes checked against codex-cli 0.180.0-alpha.5.
"""
from __future__ import annotations
from collections import deque
from contextlib import nullcontext
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import uuid

import cli_agy
import cli_claude
import cli_links
import cli_rules
import cli_adapter_common as common
import codex_history
import local_settings
from cli_gateway import Gateway

PROTOCOL = 'cli_codex'
LABEL = 'Codex CLI'
CLIENT_VERSION = '0.7.4'
SUPPORTS_INPUT = True
SUPPORTS_IMAGES = True
SEND_NOW_MODE = 'steer'
CODEX_COMMAND = None
# Codex has no "unlimited" setting. It counts active children on demand and
# adds one for the primary thread. Keep both values within signed 32-bit range.
MW_CODEX_SUBAGENT_CAPACITY = 2**31 - 2
_SUBAGENT_GUIDANCE = ('根据任务需要、可并行性与资源开销决定是否启用子代理及数量。'
                      '并发容量只是技术上限，无需用满。')
_MODELS_LOCK = threading.Lock()
_MODELS_REFRESH = threading.Lock()
_MODELS_CACHE = {'at': 0, 'models': []}
_DESKTOP_LOCK = threading.Lock()
_DESKTOP_CACHE = {'at': 0, 'command': None}
EFFORTS = ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra')
INFO_COMMANDS = {'version': ['--version'], 'help': ['--help'], 'mcp': ['mcp', 'list']}
INFO_LABELS = {'version': '版本', 'help': 'CLI 帮助', 'mcp': 'MCP 服务', 'skills': '当前项目可用技能'}
OPTION_SCHEMA = [
    {'key': 'sandbox', 'type': 'select', 'default': 'workspace-write', 'label': '完全访问时的执行范围',
     'choices': [['workspace-write', '工作目录可写'], ['danger-full-access', '全部文件（不提供系统沙箱）']],
     'hint': '要免逐次审批，可选“全部文件”，并将审批方式设为“范围内直接执行”。命令以当前系统用户身份运行。'},
    {'key': 'approval', 'type': 'select', 'default': 'on-request', 'label': '审批方式',
     'choices': [['on-request', '需要时在工作台询问'], ['untrusted', '仅信任预先允许的命令'], ['never', '范围内直接执行，越界拒绝（never）']]},
    {'key': 'effort', 'type': 'select', 'default': 'high', 'label': '思考强度',
     'choices': [[v, v or 'CLI 默认'] for v in ('', *EFFORTS)]},
    {'key': 'web_search', 'type': 'select', 'default': 'cached', 'label': '网页搜索',
     'choices': [['cached', '缓存搜索'], ['live', '实时搜索'], ['disabled', '关闭']]},
    {'key': 'network_access', 'type': 'bool', 'default': False, 'label': '工作目录沙箱允许联网',
     'hint': '仅作用于工作目录沙箱。选全部文件时命令可使用当前用户的网络。网页搜索单独设置。'},
    {'key': 'add_dirs', 'type': 'lines', 'default': [], 'label': '附加可写目录'},
    {'key': 'resume', 'type': 'bool', 'default': True, 'label': '同一对话续接 Codex 会话'},
    {'key': 'timeout', 'type': 'int', 'default': 0, 'min': 0, 'max': 86400, 'label': '整轮等待上限（秒，0 不限）'},
]
COMMANDS = [
    {'name': 'skill', 'label': '调用项目技能', 'description': '输入 /skill 名称 [要求]。名称取自当前项目的 /skills。', 'mode': 'native', 'action': 'run_command', 'accepts_arguments': True},
    {'name': 'compact', 'label': '整理上下文', 'description': '通过 Codex thread/compact/start 整理当前会话。', 'mode': 'native', 'action': 'run_command', 'accepts_arguments': False},
    {'name': 'review', 'label': '审阅代码', 'description': '通过 Codex review/start 审阅未提交修改；可附审阅要求。', 'mode': 'native', 'action': 'run_command', 'accepts_arguments': True},
    {'name': 'mcp', 'label': 'MCP 服务', 'description': '查看 Codex 自己的 MCP 服务。',
     'mode': 'host', 'action': 'info', 'accepts_arguments': False},
]


def find_codex():
    if CODEX_COMMAND is not None:
        return list(CODEX_COMMAND)
    if os.environ.get('MODELWORKBENCH_CODEX_CLI', '').strip() == '0':
        return None
    configured = local_settings.codex_cli_path()
    if configured:
        exe = Path(configured)
        if not exe.is_absolute() or (os.name == 'nt' and exe.suffix.lower() != '.exe'):
            return None
        return [str(exe)] if exe.is_file() and os.access(exe, os.X_OK) else None
    found = shutil.which('codex.exe') or shutil.which('codex')
    if found and (os.name != 'nt' or Path(found).suffix.lower() == '.exe'):
        return [found]
    if os.name != 'nt':
        return None
    if found:
        # Invoke npm's actual JS entrypoint; cmd.exe would reinterpret argv.
        launcher = Path(found).parent / 'node_modules' / '@openai' / 'codex' / 'bin' / 'codex.js'
        node = shutil.which('node.exe')
        if node and launcher.is_file():
            return [node, str(launcher)]
    with _DESKTOP_LOCK:
        if _DESKTOP_CACHE['at'] == 0 or time.monotonic() - _DESKTOP_CACHE['at'] > 300:
            _DESKTOP_CACHE.update(command=_desktop_command(), at=time.monotonic())
        command = _DESKTOP_CACHE['command']
        return list(command) if command else None


def _desktop_command():
    """The signed MSIX package can exist outside a separately launched MW's PATH."""
    powershell = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    script = "[Console]::OutputEncoding=[Text.UTF8Encoding]::new(); Get-AppxPackage -Name OpenAI.Codex | Where-Object PackageFamilyName -eq 'OpenAI.Codex_2p2nqsd0c76g0' | Select-Object -First 1 -ExpandProperty InstallLocation"
    try:
        done = subprocess.run([str(powershell), '-NoProfile', '-NonInteractive', '-Command', script],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=8, creationflags=common.NO_WINDOW)
        install = done.stdout.decode('utf-8-sig', 'replace').strip()
        if done.returncode or not install or '\n' in install:
            return None
        package = Path(install)
        executable = package / 'app/resources/codex.exe'
        if (package.parent.name.lower() == 'windowsapps' and package.name.startswith('OpenAI.Codex_')
                and package.name.endswith('__2p2nqsd0c76g0') and executable.is_file() and executable.is_absolute()):
            return [str(executable)]
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def available(): return find_codex() is not None

def send_now_enabled(options=None):
    return True  # A live Codex turn accepts turn/steer independently of the saved sandbox.
def default_options(): return cli_agy.validate_options({}, OPTION_SCHEMA, 'Codex')
def validate_options(values): return cli_agy.validate_options(values, OPTION_SCHEMA, 'Codex')
def load_options(data_dir): return common.options(data_dir, 'codex', OPTION_SCHEMA)
def save_options(data_dir, values): return common.options(data_dir, 'codex', OPTION_SCHEMA, values)
def load_conversation(data_dir, chat_id, *, item=None):
    root = common.session_record(data_dir, 'codex', chat_id)
    entry = codex_history.for_source(root, common.source_binding(item)) if item else root
    return entry.get('conversation_id')


def save_conversation(data_dir, chat_id, conversation_id, model='', binding=''): return common.save_session(data_dir, 'codex', chat_id, conversation_id, model, binding)
def forget_conversation(data_dir, chat_id):
    # An explicit reset is different from entering an existing chat for the first time.
    path = common.session_path(data_dir, 'codex', chat_id)
    if path:
        common.atomic_json(path, {'reset': True})


def external_conversations(data_dir, limit=100, include_bound=False): return []
def cached_models():
    with _MODELS_LOCK:
        return [dict(row) for row in _MODELS_CACHE['models']]


def _models_fresh():
    return bool(_MODELS_CACHE['at'] and
                time.monotonic() - _MODELS_CACHE['at'] < _MODELS_CACHE.get('ttl', 1800))


def models_cached():
    # Expiry makes the picker reload on demand. Keep stale rows for offline use.
    with _MODELS_LOCK:
        return bool(_MODELS_CACHE['models'] and _models_fresh())


def list_models(refresh=False, timeout=30):
    """Ask the installed app-server for its catalog; never starts an inference turn."""
    # Do not stall unrelated picker requests while app-server starts.
    with _MODELS_REFRESH:
        with _MODELS_LOCK:
            # A failed first probe is briefly cached, but the refresh button may retry.
            if not refresh and _models_fresh():
                return [dict(row) for row in _MODELS_CACHE['models']]
        base, process, rows = find_codex(), None, []
        try:
            if not base:
                raise FileNotFoundError()
            process = common.JsonProcess(base + ['app-server', '--listen', 'stdio://'], tempfile.gettempdir(), common.isolated_environment())
            rpc = RPC(process, lambda *_: None, lambda *_: {'error': {'code': -32601, 'message': 'Discovery only'}})
            rpc.call('initialize', {'clientInfo': {'name': 'model_workbench', 'version': CLIENT_VERSION}}, timeout)
            process.send({'method': 'initialized', 'params': {}})
            cursor = None
            seen = set()
            for _ in range(10):
                result = rpc.call('model/list', {'limit': 100, 'cursor': cursor}, timeout)
                if not isinstance(result, dict) or not isinstance(result.get('data'), list):
                    raise ValueError('Codex model/list 格式无效。')
                for row in result['data']:
                    if not isinstance(row, dict) or row.get('hidden') is True:
                        continue
                    identity = row.get('model') or row.get('id')
                    if isinstance(identity, str) and cli_agy._MODEL_ID.fullmatch(identity) and identity not in seen:
                        seen.add(identity)
                        model = {'id': identity, 'label': str(row.get('displayName') or identity)[:200],
                                 'default': bool(row.get('isDefault'))}
                        declared = row.get('supportedReasoningEfforts') or []
                        levels = [e['reasoningEffort'] for e in declared if isinstance(e, dict) and e.get('reasoningEffort') in EFFORTS]
                        if levels:
                            model['supported_reasoning_efforts'] = list(dict.fromkeys(levels))
                        if row.get('defaultReasoningEffort') in levels:
                            model['default_reasoning_effort'] = row['defaultReasoningEffort']
                        rows.append(model)
                cursor = result.get('nextCursor')
                if not cursor:
                    break
            else:
                raise ValueError('Codex model/list 分页未完成。')
        except (OSError, ValueError, RuntimeError, TimeoutError):
            rows = []
        finally:
            if process:
                process.close()
        with _MODELS_LOCK:
            if not rows:
                _MODELS_CACHE.update(at=time.monotonic(), ttl=60)
                if refresh:
                    raise ValueError('Codex model/list 未返回完整有效目录，请检查本机 CLI 登录。')
                rows = _MODELS_CACHE['models']
            else:
                _MODELS_CACHE.update(at=time.monotonic(), ttl=1800, models=rows)
            return [dict(row) for row in rows]


def describe(data_dir, chat_id=''):
    command = find_codex()
    return {'cli': 'codex', 'label': LABEL, 'available': bool(command),
            'executable': command[-1] if command else '', 'schema': OPTION_SCHEMA, 'values': load_options(data_dir),
            'mode_map': {'full': '所选执行范围与审批策略', 'read': 'read-only', 'chat': 'read-only'},
            'conversation_id': load_conversation(data_dir, chat_id),
            'info': list(map(list, INFO_LABELS.items())), 'commands': COMMANDS,
            'capabilities': {'input': True, 'images': True, 'approvals': True, 'slash_native': True},
            'managed_by_cli': ['本机登录', '工具与上下文', 'MCP/skills；API 模式使用独立配置目录']}


def _native_auth(item):
    return item.get('auth', {}).get('mode') == 'cli' and not item.get('base_url')


def _project_skills(rpc, workspace, timeout=30):
    response = rpc.call('skills/list', {'cwds': [str(workspace)]}, timeout)
    entries = response.get('data')
    if not isinstance(entries, list):
        raise ValueError('Codex 未返回项目技能目录。')
    for entry in entries:
        if isinstance(entry, dict) and Path(entry.get('cwd') or '') == Path(workspace) and isinstance(entry.get('skills'), list):
            skills = [s for s in entry['skills'] if isinstance(s, dict) and s.get('enabled') is True
                      and isinstance(s.get('name'), str) and s['name'] and isinstance(s.get('path'), str) and s['path']]
            return skills, len(entry.get('errors') or [])
    raise ValueError('Codex 未返回当前项目的技能目录。')


def info(what, timeout=30, *, data_dir=None, item=None, workspace=None):
    if what not in INFO_LABELS:
        raise ValueError('不支持的 Codex 查询。')
    base = find_codex()
    if not base:
        return {'ok': False, 'text': '未找到 Codex CLI。'}
    cwd = str(workspace or tempfile.gettempdir())
    env = child_env(data_dir, item) if item is not None else common.isolated_environment()
    if what != 'skills':
        return common.info_command(base, INFO_COMMANDS[what], env=env, timeout=timeout, cwd=cwd)
    process = None
    try:
        process = common.JsonProcess(base + ['app-server', '--listen', 'stdio://'], cwd, env)
        rpc = RPC(process, lambda *_: None, lambda *_: {'error': {'code': -32601, 'message': 'Discovery only'}})
        rpc.call('initialize', {'clientInfo': {'name': 'model_workbench', 'version': CLIENT_VERSION}}, timeout)
        process.send({'method': 'initialized', 'params': {}})
        skills, errors = _project_skills(rpc, cwd, timeout)
        lines = [f"{s['name']} · {s.get('scope', '')}" for s in skills]
        if errors:
            lines.append(f'Codex 报告 {errors} 个技能加载错误。')
        return {'ok': True, 'text': '\n'.join(lines) or 'Codex 未列出已启用的技能。'}
    except (OSError, RuntimeError, ValueError, TimeoutError) as error:
        return {'ok': False, 'text': 'Codex 技能查询失败：' + cli_agy.redact(error)}
    finally:
        if process:
            process.close()


def gateway_context_window(item, model):
    """The window Codex should assume for a gateway model; 0 when MW does not know it.

    Codex only knows its own model families. Through the MW gateway (relay GPT or a
    non-OpenAI model such as grok) it needs model_context_window to compact in time.
    """
    import providers
    return providers.context_window_for(item, model) if isinstance(model, str) and model else 0


def _developer_instructions(model, workspace, mode, rules):
    existing = cli_rules.compose(LABEL, model, workspace, mode, rules)
    return '\n\n'.join(filter(None, (existing, _SUBAGENT_GUIDANCE)))


def build_command(base, item, options, mode, gateway=None, *, interactive=False, model=''):
    command = list(base)
    if not interactive:
        command += ['app-server', '--listen', 'stdio://']
    config = {'analytics.enabled': False, 'web_search': options['web_search'],
              'agents.max_concurrent_threads_per_session': MW_CODEX_SUBAGENT_CAPACITY,
              'approval_policy': options['approval'] if mode == 'full' else 'never',
              'sandbox_mode': options['sandbox'] if mode == 'full' else 'read-only',
              'sandbox_workspace_write.network_access': options['network_access'] if mode == 'full' else False,
              'sandbox_workspace_write.writable_roots': options['add_dirs'] if mode == 'full' else []}
    if gateway:
        config.update({'model_provider': 'mw_gateway', 'model_providers.mw_gateway.name': 'ModelWorkbench',
                       'model_providers.mw_gateway.base_url': gateway.url.rstrip('/') + '/v1',
                       'model_providers.mw_gateway.env_key': 'MW_CODEX_API_KEY',
                       'model_providers.mw_gateway.wire_api': 'responses',
                       'model_providers.mw_gateway.requires_openai_auth': False,
                       'model_providers.mw_gateway.supports_websockets': False})
        window = gateway_context_window(item, model)
        if window:
            config['model_context_window'] = window
    for key, value in config.items():
        command += ['-c', key + '=' + json.dumps(value, ensure_ascii=False)]
    return command


def child_env(data_dir, item, gateway=None):
    env = common.isolated_environment()
    env.pop('MW_CODEX_API_KEY', None)
    if gateway or not _native_auth(item):
        home = Path(data_dir) / 'cli-homes' / 'codex' / common.source_binding(item)[:20]
        home.mkdir(parents=True, exist_ok=True)
        env['CODEX_HOME'] = str(home)
        if gateway:
            env['MW_CODEX_API_KEY'] = gateway.token
    return env


def steer_input(notes):
    """turn/steer input: each supplement's text, then its attachment blocks (same UserInput shape as a new turn)."""
    items = []
    for note in notes:
        if note.get('text'):
            items.append({'type': 'text', 'text': note['text']})
        if note.get('blocks'):
            items.extend(user_input({'messages': [{'content': note['blocks']}]}))
    return items


def user_input(request):
    content = request['messages'][-1]['content']
    if isinstance(content, str):
        return [{'type': 'text', 'text': content}]
    blocks = []
    for part in content:
        if part.get('type') == 'text':
            blocks.append({'type': 'text', 'text': part.get('text', '')})
        elif part.get('type') == 'image' and part.get('mime') in cli_claude.IMAGE_TYPES and part.get('data'):
            blocks.append({'type': 'image', 'url': 'data:' + part['mime'] + ';base64,' + part['data']})
        elif part.get('type') == 'image_url':
            image = part.get('image_url')
            url = image.get('url') if isinstance(image, dict) else image
            if not isinstance(url, str) or not any(url.startswith('data:' + mime + ';base64,') for mime in cli_claude.IMAGE_TYPES):
                raise ValueError('Codex 图片需要工作台已接纳的内嵌图片内容。')
            blocks.append({'type': 'image', 'url': url})
        else:
            raise ValueError('Codex 无法接纳此消息附件，未静默丢弃。')
    return blocks


def _name_new_mw_thread(rpc, session, blocks, request, *, original=None):
    """Only a new, still unnamed native thread whose preview starts in a host note."""
    from turn_notes import TURN_NOTE_OPEN, TURN_NOTE_CLOSE
    text = next((b.get('text') for b in blocks if b.get('type') == 'text'), '')
    if not isinstance(text, str) or not text.startswith(TURN_NOTE_OPEN):
        return
    try:
        # Never copy history, host metadata, tools, attachments or credentials into a title.
        from session_lifecycle import automatic_title, safe
        info = rpc.call('thread/read', {'threadId':session, 'includeTurns':False}, timeout=1).get('thread') or {}
        if info.get('id') != session or info.get('name') or info.get('threadName') or info.get('archived'):
            return
        # Exclude the history/link blocks inserted before the human input, even if a note
        # contains a literal end marker. Never scan later blocks (they may be attachments).
        if original is not None:
            text = original.get('text', '') if original.get('type') == 'text' else ''
        while text.startswith(TURN_NOTE_OPEN):
            _, close, text = text.rpartition(TURN_NOTE_CLOSE)
            if not close:
                text = ''
                break
            text = text.lstrip()
        line = text.split('\n', 1)[0].strip()
        managed = bool(request.get('team_context') or request.get('delegation_depth'))
        label = ('成员任务' if managed else '会话') + ' · ' + session[-8:]
        if line and not line.startswith(('[','【','{','<')) and len(line) <= 256:
            clean = safe(line, 256)
            if clean == line:
                label = automatic_title(clean)
        rpc.call('thread/name/set', {'threadId':session, 'name':'MW · ' + label}, timeout=1)
    except (RuntimeError, TimeoutError, OSError, ValueError, TypeError, AttributeError):
        # Older services can lack thread naming. A completed turn must never be retried for metadata.
        return


class RPCError(RuntimeError):
    def __init__(self, method, error):
        self.code = error.get('code')
        self.detail = cli_agy.redact(error.get('message', ''), 300)
        super().__init__('Codex 控制请求失败：' + method + '；' + self.detail)


class WriterBusy(RuntimeError):
    """An occupied thread could not be continued without risking duplicate work."""


def _resume_or_branch(rpc, params, *, allow_branch, previous_model=None):
    """Only recover MW's own idle threads, before any turn has been submitted.

    A second app-server sees notLoaded even when the other writer is working.
    Require a completed tip, pin the fork to that turn and recheck both sides.
    Never unlock, interrupt, or retry a submission with an unknown outcome.
    """
    original = params['threadId']
    try:
        result = rpc.call('thread/resume', params)
        if result.get('thread', {}).get('id') != original:
            raise RuntimeError('Codex 续接返回的会话标识与原绑定不一致，本次未发送。')
        return result
    except RPCError as exc:
        if exc.code != -32600 or exc.detail != f'thread {original} already has an active writer':
            raise

    def check_thread(row, identity, expected_model):
        if (not isinstance(identity, str) or not common.IDENTITY.fullmatch(identity)
                or row.get('id') != identity or row.get('originator') != 'model_workbench'
                or row.get('source') != 'vscode' or row.get('threadSource') not in (None, 'user')
                or row.get('modelProvider') != params.get('modelProvider', 'openai')
                or row.get('model') != expected_model
                or any(row.get(k) for k in ('parentThreadId', 'attachedToThreadId', 'agentRole', 'archived', 'ephemeral'))
                or (row.get('status') or {}).get('type') not in ('notLoaded', 'idle')
                or not Path(row['cwd']).is_absolute() or not Path(row['cwd']).samefile(params['cwd'])):
            raise WriterBusy('无法核实原会话的来源、工作目录或状态。')

    def completed_tip(identity):
        queued = rpc.call('thread/queue/list', {'threadId': identity, 'limit': 1})
        if queued.get('data') != [] or queued.get('nextCursor'):
            raise WriterBusy('原会话还有排队消息或队列状态未知。')
        rows = rpc.call('thread/turns/list', {'threadId': identity, 'limit': 1,
                                            'sortDirection': 'desc', 'itemsView': 'notLoaded'})['data']
        if (len(rows) != 1 or rows[0].get('status') != 'completed'
                or not rows[0].get('completedAt') or not rows[0].get('id')):
            raise WriterBusy('最近一轮仍在执行、中断或尚未确认完成。')
        return rows[0]['id']

    if not allow_branch:
        raise WriterBusy('当前命令需要原会话。')
    try:
        header = rpc.call('thread/read', {'threadId': original, 'includeTurns': False})['thread']
        check_thread(header, original, previous_model or params['model'])
        tip = completed_tip(original)
        result = rpc.call('thread/fork', {**params, 'lastTurnId': tip, 'excludeTurns': True,
                                          'deferGoalContinuation': True})
        branch = result['thread']
        new_id = branch['id']
        if new_id == original or branch.get('forkedFromId') != original:
            raise WriterBusy('未能确认分支来自原会话。')
        check_thread(branch, new_id, params['model'])
        if completed_tip(new_id) != tip or completed_tip(original) != tip:
            raise WriterBusy('接续时原会话有新进展，或分支历史不一致。')
        return result
    except WriterBusy:
        raise
    except (RuntimeError, OSError, ValueError, TypeError, AttributeError, LookupError) as exc:
        raise WriterBusy('当前 Codex 无法核实或保留完整的会话上下文。') from exc


class RPC:
    def __init__(self, process, notify, approval):
        self.process, self.notify, self.approval = process, notify, approval
        self.sequence = 0
        self.responses = {}
        self.question_requests = set()

    def dispatch(self, event):
        if event is None:
            raise RuntimeError('Codex 在完成前退出。')
        if '_invalid' in event:
            raise RuntimeError('Codex 输出了无法解析的协议记录。')
        if event.get('_idle'):
            return
        if 'method' in event and 'id' in event:
            if event['method'] == 'item/tool/requestUserInput':
                if event['id'] in self.question_requests:
                    return
                self.question_requests.add(event['id'])
            response = self.approval(event['method'], event.get('params') or {})
            self.process.send({'id': event['id'], **response})
        elif 'id' in event:
            self.responses[event['id']] = event
        elif 'method' in event:
            self.notify(event['method'], event.get('params') or {})

    def call(self, method, params, timeout=30):
        self.sequence += 1
        identity = self.sequence
        self.process.send({'id': identity, 'method': method, 'params': params})
        deadline = time.monotonic() + timeout
        while identity not in self.responses:
            if time.monotonic() >= deadline:
                raise TimeoutError('Codex 控制请求超时：' + method)
            self.dispatch(self.process.receive())
        response = self.responses.pop(identity)
        if 'error' in response:
            raise RPCError(method, response['error'])
        return response.get('result', {})


class AsyncQuestions:
    """Codex async messages are notifications, not RPCs. Keep processing the turn.

    MW has one current question per run. Only a confirmed steer (or the next
    turn/start after an explicit rejection) can acknowledge a queued answer.
    """
    def __init__(self, emit, host):
        self.emit, self.host = emit, host
        self.cards = deque()
        self.sent = None
        self.seen = set()
        self.streaming = set()
        self.fallback = ''

    def receive(self, item, origin):
        key = (origin.get('agent_id'), item.get('id'))
        if key in self.seen:
            return
        self.seen.add(key)
        rows = item.get('questions')
        if isinstance(rows, list) and any(isinstance(q, dict) and q.get('isSecret') for q in rows):
            # The Markdown fallback may repeat the secret question too.
            self.emit('status', text='Codex 要求秘密输入，已跳过会保存答案的普通问答卡。')
            return
        questions = []
        for q in rows if isinstance(rows, list) else []:
            if not isinstance(q, dict) or not isinstance(q.get('title'), str) or not q['title'].strip():
                continue
            choices = q.get('options')
            questions.append(common.question_arguments(q['title'].strip(), choices, native=q, required=False))
        # item.text is the CLI's Markdown fallback, often the same list of choices.
        # Never turn a regular message containing a list into an interactive card.
        text = '\n\n'.join('\n'.join([q['question'], *('- ' + s for s in q['options'])])
                           for q in questions) or item.get('text') or ''
        if not origin:
            self.fallback = text
        if not questions or not self.host.interactive or origin:
            # The parent steer endpoint cannot answer a child turn on its behalf.
            if text:
                self.emit('text', text=text, segment={'final': False}, **origin)
            return
        for i, args in enumerate(questions, 1):
            if len(questions) > 1:
                args['question'] = f'（{i}/{len(questions)}）' + args['question']
            card = dict(name='ask_user', call_id='codex-ask-' + uuid.uuid4().hex,
                        related_call_id=item['id'], arguments=args)
            self.cards.append(card)
            if len(self.cards) == 1:
                self.show()

    def show(self):
        self.emit('tool', status='waiting', **self.cards[0])

    def take(self, note):
        if not self.cards or self.sent or note.get('question_id') != self.cards[0]['call_id']:
            return None
        self.sent = note
        args = self.cards[0]['arguments']
        if note.get('skipped') and not args['required']:
            # Notifications have no mandatory response channel. Dismiss only
            # this card without creating an empty steer or another model turn.
            self.emit('input_ack', ids=[note['id']])
            self.acknowledge([note['id']])
            return None
        question = args['question']
        # Quote the question separately so even a free-text answer is unambiguous.
        return {**note, 'text': '回答 Codex 提问：' + json.dumps(
            {'question': question, 'answer': note['text']}, ensure_ascii=False)}

    def acknowledge(self, ids):
        if self.sent and self.sent['id'] in ids:
            card = self.cards.popleft()
            receipt = ({'answered': False, 'skipped': True} if self.sent.get('skipped')
                       else {'answer': self.sent['text'], 'from': 'user'})
            self.emit('tool', status='complete', **card, result={'ok': True, 'result': receipt})
            self.sent = None
            if self.cards:
                self.show()

    def close(self):
        # Optional requests do not hold a finished turn open, or choose a default.
        while self.cards:
            card = self.cards.popleft()
            if self.sent:
                self.emit('tool', status='error', **card,
                          result={'ok': False, 'error': {'message': 'Codex 未确认收到回答。'}})
                self.sent = None
            else:
                self.emit('tool', status='complete', **card, result={'ok': True, 'result': {'answered': False}})


class Turn:
    def __init__(self, emit, host):
        self.emit, self.host = emit, host
        self.questions = AsyncQuestions(emit, host)
        self.turn_id = None
        self.done = False
        self.status = None
        self.final = []
        self.streamed = []
        self.image_paths = []
        self.error = ''
        self.reset_usage()
        self.command = ''
        self.thread_id = None
        self.children = {}
        self.finished_turns = set()
        self.output_deltas = {}
        self.tool_items = {}
        self.completed_tools = set()
        self.thought = common.ThoughtTracker(emit)  # the reasoning summary Codex shows its own user
        self.quiet_since = self.thought.clock()  # last visible output of the main thread

    def reset_usage(self):
        self.usage = {}
        self._usage_base = {}
        self._usage_counts = {}

    def update_usage(self, snapshot):
        """Convert thread counters to this turn's spend, including intermediate tool steps."""
        if not isinstance(snapshot, dict):
            return
        total, last = snapshot.get('total'), snapshot.get('last')
        counts = self._usage_counts
        for key in ('inputTokens', 'outputTokens', 'cachedInputTokens', 'cacheWriteInputTokens', 'reasoningOutputTokens'):
            current = total.get(key) if isinstance(total, dict) else None
            recent = last.get(key) if isinstance(last, dict) else None
            has_last = type(recent) is int and recent >= 0
            if type(current) is int and current >= 0:
                # The first total includes all previous turns. Anchor at total - last;
                # subsequent deltas also cover missing notifications. A steer can
                # repeat the same snapshot, and stale snapshots must not undo spend.
                if key not in self._usage_base:
                    self._usage_base[key] = current - (recent if has_last and recent <= current else 0)
                delta = current - self._usage_base[key]
                if delta > 0 or (delta == 0 and has_last and recent == 0):
                    counts[key] = max(counts.get(key, delta), delta)
            elif has_last and key not in self._usage_base:
                # Legacy last-only events lack a reliable response ID. Keep the
                # latest snapshot instead of charging notification replays.
                counts[key] = recent
        if not counts:
            return
        details = {}
        if 'cachedInputTokens' in counts:
            details['cached_tokens'] = counts['cachedInputTokens']
        if 'cacheWriteInputTokens' in counts:
            details['cache_write_tokens'] = counts['cacheWriteInputTokens']
        if 'inputTokens' in counts:
            self.usage['input_tokens'] = counts['inputTokens']
        if 'outputTokens' in counts:
            self.usage['output_tokens'] = counts['outputTokens']
        if details:
            self.usage['input_tokens_details'] = details
        if 'reasoningOutputTokens' in counts:
            self.usage['output_tokens_details'] = {'reasoning_tokens': counts['reasoningOutputTokens']}

    def tool_progress(self, thread, item_id, kind, origin, **updates):
        identity = self.call_id(thread, item_id)
        if identity in self.completed_tools:
            return
        item = {**self.tool_items.get(identity, {'id': item_id, 'type': kind}), **updates}
        self.tool_items[identity] = item
        args = {key: value for key, value in item.items() if key not in (
            'aggregatedOutput', 'result', 'output', 'contentItems', 'results', 'error', 'failure',
            'agentsStates', 'progressMessage')}
        result = dict(item)
        preview = self.output_deltas.get(identity, '')
        if preview:
            result['aggregatedOutput'] = cli_claude._clip(preview, cli_claude.TOOL_OUTPUT_LIMIT)
        if item.get('progressMessage'):
            result['text'] = item['progressMessage']
        self.emit('tool', name='codex_' + kind, call_id=identity, arguments=args,
                  status='running', result=result, **origin)

    def plan_update(self, thread, turn_id, plan, explanation, origin):
        todos = [{'content': step['step'], 'status': {'inProgress': 'in_progress'}.get(step['status'], step['status'])}
                 for step in plan if isinstance(step, dict) and isinstance(step.get('step'), str)
                 and step.get('status') in ('pending', 'inProgress', 'completed')]
        self.emit('tool', name='cli_plan', call_id=self.call_id(thread, 'plan-' + str(turn_id or 'current')),
                  arguments={'todos': todos, 'explanation': explanation if isinstance(explanation, str) else ''},
                  status='complete', result={'ok': True}, **origin)

    def answer(self):
        text = '\n\n'.join(x for x in self.final if x.strip())
        if text:
            return text
        text = ''.join(self.streamed)
        paths = [path for path in self.image_paths if path not in text]
        if paths:
            text = '\n\n'.join(filter(None, (text.strip(), 'Codex 已生成图片。\n' + '\n'.join(paths))))
        return text

    def bind_child(self, child, parent, call_id='', label=''):
        if parent != self.thread_id and parent not in self.children:
            return
        if not self.thread_id or not isinstance(child, str) or not common.IDENTITY.fullmatch(child) or child in (self.thread_id, parent):
            return
        origin = self.children.setdefault(child, {'agent_id': child})
        if call_id:
            origin.setdefault('parent_call_id', call_id)
        if isinstance(label, str) and label:
            origin['agent_label'] = label[:150]

    def call_id(self, thread, identity):
        return thread + '/' + identity if thread in self.children else identity

    def child_target(self, child):
        """The subject of a spawn/activity receipt is distinct from its caller."""
        if not isinstance(child, str) or child not in self.children:
            return {}
        target = {'target_agent_id': child}
        label = self.children[child].get('agent_label')
        if label:
            target['target_agent_label'] = label
        return target

    def approval(self, method, params):
        # A blocking RPC takes precedence. Restore the outstanding card with the
        # same identity, even if the two requests arrived in the same poll.
        if not self.questions.cards:
            return self._approval(method, params)
        asked = self.host.asked
        self.host.suspended_question = self.questions.cards[0]['call_id']
        try:
            return self._approval(method, params)
        finally:
            self.host.suspended_question = None
            if self.host.asked != asked:
                self.questions.show()

    def _approval(self, method, params):
        thread = params.get('threadId')
        if thread and thread != self.thread_id and thread not in self.children:
            return {'error': {'code': -32000, 'message': '请求来自未绑定到当前任务的线程。'}}
        if thread == self.thread_id and self.turn_id and params.get('turnId') not in (None, self.turn_id):
            return {'error': {'code': -32000, 'message': '该请求不属于活动轮次。'}}
        origin = dict(self.children.get(thread, {}))
        if isinstance(params.get('itemId'), str):
            origin['related_call_id'] = self.call_id(thread, params['itemId'])
        if method == 'item/permissions/requestApproval':
            # The protocol grants a profile, not an accept/decline decision. A grant is
            # limited to this turn and the exact profile shown on the approval card.
            requested = params.get('permissions')
            granted = {}
            if (self.host.mode == 'full' and self.host.approval != 'deny' and isinstance(requested, dict)
                    and requested and not set(requested) - {'network', 'fileSystem'}):
                detail = json.dumps(requested, ensure_ascii=False, indent=2)
                if len(detail) <= 2400:
                    reason = cli_agy.redact(params.get('reason') or '', 300)
                    cwd = cli_agy.redact(params.get('cwd') or '', 350)
                    question = f'Codex 请求本轮附加权限。\n工作目录：{cwd}\n{detail}\n原因：{reason}'
                    answer = self.host.ask(question, ['允许', '拒绝'], origin, interaction_kind='permission')
                    if answer and answer.strip().lower() in cli_claude._YES:
                        granted = requested
            return {'result': {'permissions': granted, 'scope': 'turn'}}
        if method in ('item/commandExecution/requestApproval', 'item/fileChange/requestApproval'):
            offered = params.get('availableDecisions')
            decline = 'cancel' if isinstance(offered, list) and 'decline' not in offered and 'cancel' in offered else 'decline'
            decision = decline
            if self.host.mode == 'full' and self.host.approval != 'deny' and (offered is None or 'accept' in offered):
                # Only offer a one-time decision, and only if the full action can be shown.
                fields = ('command', 'cwd', 'reason', 'kind', 'networkApprovalContext', 'additionalPermissions', 'grantRoot')
                details = json.dumps({key: params[key] for key in fields if params.get(key) is not None}, ensure_ascii=False)
                if len(details) > 3000:
                    return {'result': {'decision': decline}}
                text = 'Codex 请求批准本次操作：\n' + cli_agy.redact(details, 3000)
                answer = self.host.ask(text, ['允许', '拒绝'], origin, interaction_kind='permission')
                if answer and answer.strip().lower() in cli_claude._YES:
                    decision = 'accept'
            return {'result': {'decision': decision}}
        if method == 'item/tool/requestUserInput':
            answers = {}
            questions = params.get('questions') or []
            if not isinstance(questions, list) or not questions or any(
                    not isinstance(q, dict) or not isinstance(q.get('id'), str) or not q['id']
                    or not isinstance(q.get('question'), str) or not q['question'].strip() for q in questions):
                return {'error': {'code': -32602, 'message': 'Codex 提问缺少题号或题干。'}}
            if any(q.get('isSecret') for q in questions):
                return {'error': {'code': -32000, 'message': '此问题要求秘密输入，不能通过会保存答案的普通问答卡提交。'}}
            if len({q['id'] for q in questions}) != len(questions):
                return {'error': {'code': -32602, 'message': 'Codex 提问题号重复。'}}
            for question in questions:
                options = question.get('options')
                try:
                    answer = self.host.ask('Codex：' + question['question'], options, origin,
                                           native=question, allow_custom=question.get('isOther') is not False,
                                           required=params.get('isBlocking') is not False, structured=True)
                except ValueError as error:
                    return {'error': {'code': -32602, 'message': str(error)}}
                if answer is None:
                    return {'error': {'code': -32000, 'message': '用户回答不可用；请继续遵守既有权限。'}}
                values = list(answer.get('selections') or [])
                if answer.get('custom'):
                    values.append(answer['custom'])
                if not values and not answer.get('skipped'):
                    values = [answer['text']]
                answers[question['id']] = {'answers': values}
            return {'result': {'answers': answers}}
        return {'error': {'code': -32601, 'message': '工作台尚未实现此 Codex 宿主请求；未自动批准。'}}

    def notify(self, method, params):
        if method == 'thread/started':
            thread = params.get('thread') or {}
            self.bind_child(thread.get('id'), thread.get('parentThreadId'), label=thread.get('agentNickname'))
            return
        thread = params.get('threadId')
        origin = self.children.get(thread, {})
        if thread and self.thread_id and thread != self.thread_id and not origin:
            return
        message_turn = (params.get('turn') or {}).get('id') or params.get('turnId')
        if not origin and message_turn and (message_turn in self.finished_turns or self.turn_id and message_turn != self.turn_id):
            return
        if origin and method not in ('item/started', 'item/completed', 'item/commandExecution/outputDelta',
                                     'item/fileChange/outputDelta', 'item/fileChange/patchUpdated',
                                     'item/mcpToolCall/progress', 'turn/plan/updated'):
            return  # Never mix a child's answer, token counters or completion into its parent.
        if method == 'turn/started':
            self.turn_id = params.get('turn', {}).get('id')
            self.quiet_since = self.thought.clock()
        elif method == 'item/reasoning/summaryTextDelta':
            if isinstance(params.get('delta'), str):
                self.thought.add(params['delta'])
        elif method == 'item/reasoning/summaryPartAdded':
            if type(params.get('summaryIndex')) is int and params['summaryIndex'] > 0 and self.thought.parts:
                self.thought.add('\n\n')
        elif method == 'item/agentMessage/delta':
            if params.get('itemId') in self.questions.streaming:
                return
            self.thought.finish(since=self.quiet_since if self.thought.active else None)
            text = params.get('delta', '')
            self.streamed.append(text)
            self.emit('delta', text=text)
            self.quiet_since = self.thought.clock()
        elif method in ('item/commandExecution/outputDelta', 'item/fileChange/outputDelta'):
            item_id, delta = params.get('itemId'), params.get('delta')
            if isinstance(item_id, str) and isinstance(delta, str):
                key = self.call_id(thread, item_id)
                if key in self.completed_tools:
                    return
                previous = self.output_deltas.get(key, '')
                limit = cli_claude.TOOL_OUTPUT_LIMIT
                if len(previous) <= limit:
                    self.output_deltas[key] = (previous + delta[:limit + 1])[:limit + 1]
                    kind = 'commandExecution' if method == 'item/commandExecution/outputDelta' else 'fileChange'
                    self.tool_progress(thread, item_id, kind, origin)
        elif method == 'item/mcpToolCall/progress':
            if isinstance(params.get('itemId'), str) and isinstance(params.get('message'), str):
                self.tool_progress(thread, params['itemId'], 'mcpToolCall', origin, progressMessage=params['message'])
        elif method == 'item/fileChange/patchUpdated':
            if isinstance(params.get('itemId'), str) and isinstance(params.get('changes'), list):
                self.tool_progress(thread, params['itemId'], 'fileChange', origin, changes=params['changes'])
        elif method == 'turn/plan/updated':
            if isinstance(params.get('plan'), list):
                self.plan_update(thread, params.get('turnId') or self.turn_id, params['plan'], params.get('explanation'), origin)
        elif method in ('item/started', 'item/completed'):
            item = params.get('item') or {}
            kind, identity = item.get('type'), item.get('id', 'codex-item')
            identity = self.call_id(thread, identity)
            if kind == 'agentMessage' and (item.get('delivery') == 'async'
                    or isinstance(item.get('questions'), list) and item['questions']
                    or identity in self.questions.streaming):
                if method == 'item/started':
                    self.questions.streaming.add(identity)
                elif isinstance(item.get('id'), str):
                    if not origin:
                        self.thought.finish()
                        self.quiet_since = self.thought.clock()
                    self.questions.receive(item, origin)
                return
            if kind == 'reasoning' and origin:
                # Only the CLI's published summary, never raw content, private deltas
                # or an estimated duration from the parent's clock.
                if method == 'item/completed' and isinstance(item.get('summary'), list):
                    summary = '\n\n'.join(part for part in item['summary'] if isinstance(part, str))
                    if summary.strip():
                        self.emit('text', text=cli_claude._clip(summary, common.THOUGHT_LIMIT),
                                  segment={'final': False, 'kind': 'thought'}, **origin)
                return
            if kind == 'reasoning':
                if method == 'item/started':
                    self.thought.start()
                else:
                    summary = [part for part in item.get('summary') or [] if isinstance(part, str)]
                    # Codex announces reasoning late; the quiet stretch before it is thinking time.
                    self.thought.finish('\n\n'.join(summary), since=self.quiet_since)
                    self.quiet_since = self.thought.clock()
                return
            if not origin and kind != 'reasoning':
                self.thought.finish(since=self.quiet_since if self.thought.active else None)
                self.quiet_since = self.thought.clock()
            if kind == 'subAgentActivity':
                if item.get('kind') == 'started':
                    self.bind_child(item.get('agentThreadId'), thread, identity, item.get('agentPath'))
                if method == 'item/completed':
                    self.emit('tool', name='codex_subAgentActivity', status='complete', call_id=identity,
                              arguments={'activity':item.get('kind'),'agent':item.get('agentPath')},
                              result={'activity':item.get('kind')}, **origin,
                              **self.child_target(item.get('agentThreadId')))
            elif method == 'item/completed' and kind == 'agentMessage':
                if origin:
                    if item.get('text'):
                        label = origin.get('agent_label') or origin.get('agent_id') or '未命名'
                        self.emit('text', text='子代理 ' + label + '\n\n' + item['text'],
                                  segment={'final': False}, **origin)
                elif item.get('phase') != 'commentary':
                    self.final.append(item.get('text', ''))
                elif item.get('text'):
                    self.emit('text', text=item['text'], segment={'final': False})
            elif method == 'item/completed' and kind == 'plan' and item.get('text'):
                label = '子代理 ' + (origin.get('agent_label') or origin.get('agent_id')) + '\n\n' if origin else ''
                self.emit('text', text=label + item['text'], segment={'final': False}, **origin)
            elif not origin and method == 'item/completed' and kind == 'exitedReviewMode':
                self.final.append(item.get('review', ''))
            elif not origin and kind == 'contextCompaction' and method == 'item/completed' and self.command == 'compact':
                self.final.append('Codex 已完成当前会话的上下文整理。')
            elif kind in ('commandExecution', 'fileChange', 'mcpToolCall', 'webSearch', 'dynamicToolCall',
                          'collabAgentToolCall', 'imageView', 'imageGeneration', 'functionCallOutput'):
                if identity in self.completed_tools and method == 'item/started':
                    return
                item = {**self.tool_items.get(identity, {}), **item}
                target = {}
                if kind == 'collabAgentToolCall' and item.get('tool') == 'spawnAgent':
                    receivers = item.get('receiverThreadIds')
                    if isinstance(receivers, list):
                        for child in receivers:
                            self.bind_child(child, thread, identity)
                        if len(receivers) == 1:
                            target = self.child_target(receivers[0])
                if method == 'item/completed':
                    self.completed_tools.add(identity)
                    self.tool_items.pop(identity, None)
                else:
                    self.tool_items[identity] = item
                native_result = item.get('result')
                failed = (item.get('status') in ('failed', 'declined', 'cancelled') or item.get('success') is False
                          or bool(item.get('error') or item.get('failure'))
                          or (kind == 'commandExecution' and item.get('exitCode') not in (None, 0))
                          or (isinstance(native_result, dict) and native_result.get('isError') is True))
                status = 'running' if method == 'item/started' else ('error' if failed else 'complete')
                args = {k: v for k, v in item.items() if k not in ('aggregatedOutput', 'result', 'output', 'contentItems',
                                                                   'results', 'error', 'failure', 'agentsStates')}
                event = {'name': 'codex_' + kind, 'call_id': identity, 'arguments': args, 'status': status}
                if status != 'running':
                    event['result'] = item
                    preview = self.output_deltas.pop(identity, '')
                    if preview and not item.get('aggregatedOutput'):
                        event['result'] = {**item, 'aggregatedOutput': cli_claude._clip(preview, cli_claude.TOOL_OUTPUT_LIMIT)}
                    if failed and kind != 'imageGeneration':
                        problem = item.get('error') or item.get('failure')
                        if isinstance(problem, dict):
                            problem = problem.get('message') or problem.get('description')
                        if not problem and kind == 'commandExecution' and item.get('exitCode') is not None:
                            problem = '退出码 ' + str(item['exitCode'])
                        if not problem and isinstance(native_result, dict):
                            problem = '\n'.join(block['text'] for block in native_result.get('content') or []
                                                if isinstance(block, dict) and isinstance(block.get('text'), str))
                        event['result'] = {**event['result'], 'error_summary': cli_agy.redact(problem or str(item.get('status') or '失败'), 600)}
                    if (kind == 'imageGeneration' and item.get('status') == 'completed' and not item.get('failure')
                            and isinstance(item.get('savedPath'), str) and item['savedPath'].strip()):
                        # Codex has saved the image. Keep its path and metadata in the receipt
                        # without copying the inline image through the journal, UI and history.
                        event['result'] = {k: v for k, v in item.items() if k != 'result'}
                        if not origin and item['savedPath'] not in self.image_paths:
                            self.image_paths.append(item['savedPath'])
                self.emit('tool', **event, **origin, **target)
        elif method == 'thread/tokenUsage/updated':
            # thread/resume can replay the previous turn before turn/start replies.
            if not self.done and (self.turn_id or not message_turn):
                self.update_usage(params.get('tokenUsage'))
        elif method == 'turn/completed':
            self.thought.finish()
            turn = params.get('turn') or {}
            self.status, self.done = turn.get('status'), True
            self.error = cli_agy.redact((turn.get('error') or {}).get('message', ''))
        elif method == 'thread/compacted' and self.command == 'compact':
            self.status, self.done = 'completed', True
            if not self.final:
                self.final.append('Codex 已完成当前会话的上下文整理。')
        elif method == 'error':
            self.error = cli_agy.redact((params.get('error') or {}).get('message', ''))


def drive_turns(rpc, state, host, session, effort, timeout):
    """Follow a live turn, steering explicit immediate notes and starting queued turns on the same thread."""
    deadline = time.monotonic() + timeout if timeout else None
    pending, immediate = {}, set()
    answers, usage = [], {}
    turns, next_poll, wait_for_completion = 1, time.monotonic() + .1, False
    while True:
        if deadline and time.monotonic() >= deadline:
            if state.turn_id and not state.done:
                rpc.call('turn/interrupt', {'threadId': session, 'turnId': state.turn_id}, timeout=5)
            raise TimeoutError('Codex 超过本轮等待上限，已请求中断。')
        if not state.done:
            rpc.dispatch(rpc.process.receive())
        if state.done and state.status != 'completed':
            raise RuntimeError('Codex 未完成本轮（' + str(state.status) + '）' + (': ' + state.error if state.error else ''))
        if host.interactive and (state.done or time.monotonic() >= next_poll):
            next_poll = time.monotonic() + .1
            for note in host.inbox.take():
                kind = note.get('kind', 'note')
                if kind == 'flush':
                    immediate.add(note.get('input_id'))
                elif kind == 'note':
                    pending[note['id']] = note
                    if note.get('send_now', True):
                        immediate.add(note['id'])
                elif kind == 'answer':
                    reply = state.questions.take(note)
                    if reply:
                        pending[note['id']] = reply
                        immediate.add(note['id'])
        if state.done:
            if state.turn_id:
                state.finished_turns.add(state.turn_id)
            answers.append(state.answer())
            for key, amount in state.usage.items():
                if isinstance(amount, dict):
                    nested = usage.setdefault(key, {})
                    for name, value in amount.items():
                        nested[name] = nested.get(name, 0) + value
                else:
                    usage[key] = usage.get(key, 0) + amount
            if not pending:
                text = '\n\n'.join(answer for answer in answers if answer.strip())
                state.questions.close()
                return text or state.questions.fallback, usage, turns
            batch = list(pending.values())
            state.turn_id, state.status, state.done, state.command, state.error = None, None, False, '', ''
            state.final.clear()
            state.streamed.clear()
            state.image_paths.clear()
            state.reset_usage()
            call = {'threadId': session, 'input': steer_input(batch)}
            if effort:
                call['effort'] = effort
            response = rpc.call('turn/start', call)
            state.turn_id = (response.get('turn') or {}).get('id') or state.turn_id
            if not state.turn_id:
                raise RuntimeError('Codex 未确认补充所在的新轮次。')
            turns += 1
            wait_for_completion = False
        else:
            batch = [note for key, note in pending.items() if key in immediate]
            if not batch or not state.turn_id or wait_for_completion:
                continue
            try:
                response = rpc.call('turn/steer', {'threadId': session, 'expectedTurnId': state.turn_id, 'input': steer_input(batch)})
            except RPCError as error:
                if error.code != -32600 or error.detail != 'no active turn to steer':
                    raise
                # The server explicitly rejected the steer. Wait for its terminal event, then deliver once.
                wait_for_completion = True
                continue
            if response.get('turnId') != state.turn_id:
                raise RuntimeError('Codex 未确认补充送达指定轮次。')
        ids = [note['id'] for note in batch]
        state.emit('input_ack', ids=ids)
        state.questions.acknowledge(ids)
        for key in ids:
            pending.pop(key)
            immediate.discard(key)


def run(request, emit, item, inbox=None, rules='', awake=None, linked=None):
    base = find_codex()
    if not base:
        emit('error', code='cli_codex_missing', stage='input', text='未找到 Codex CLI。')
        return 1
    import cli_registry
    if cli_registry.unsupported_delegation(request):
        emit('error', code='cli_codex_delegation', stage='input', text='工作台子任务暂不使用 Codex 外壳。')
        return 1
    import reasoning_effort
    options = reasoning_effort.cli_options(load_options(request['data_dir']), request.get('effort', ''), 'codex')
    mode, model = request.get('mode', 'full'), request.get('model', '')
    if not isinstance(model, str) or not cli_agy._MODEL_ID.fullmatch(model):
        emit('error', code='cli_codex_model', stage='input', text='Codex 模型名无效。')
        return 1
    native_auth = _native_auth(item)
    if not native_auth and item.get('cli_api_protocol', 'responses') != 'responses':
        emit('error', code='cli_codex_protocol', stage='input', text='Codex API 来源需要 Responses 协议。')
        return 1
    command = request.get('cli_command') or {}
    if command and command.get('name') not in ('compact', 'review', 'skill'):
        emit('error', code='cli_codex_command', stage='input', text='此命令不能通过 Codex 运行接口执行。')
        return 1
    chat = request.get('chat_id', '')
    path = common.session_path(request['data_dir'], 'codex', chat)
    root = common.session_record(request['data_dir'], 'codex', chat)
    binding = common.source_binding(item)
    record = codex_history.for_source(root, binding) if options['resume'] else {}
    session = record.get('conversation_id')
    reset = not options['resume'] or (path and path.exists() and not root)
    if reset:
        root = {}
    start = request.get('source_message_id', '') if reset else root.get('start', '')
    normal = (path and request.get('source_message_id') and request.get('assistant_message_id')
              and not request.get('delegation_depth') and not request.get('team_continuation')
              and not command)
    if command.get('name') == 'compact' and not session:
        emit('error', code='cli_codex_session', stage='input', text='当前聊天尚无 Codex 会话可整理。')
        return 1
    host = cli_claude._Host(emit, inbox if request.get('cli_input') else None, mode,
                            {'approval': 'deny' if options['approval'] == 'never' else 'ask'}, awake=awake)
    state = Turn(emit, host)
    state.command = command.get('name', '')
    process = None
    try:
        history = codex_history.catch_up(request, record, start) if normal and not reset else ''
        manager = nullcontext(None) if native_auth else Gateway(item['base_url'], common.source_key(item),
            auth=item.get('auth'), headers=item.get('headers'), user_agent=item.get('user_agent'),
            service_tier=common.service_tier_resolver(item))
        with manager as gateway:
            process = common.JsonProcess(build_command(base, item, options, mode, gateway, model=model), request['workspace'],
                                         child_env(request['data_dir'], item, gateway))
            host.alive = lambda: process.process.poll() is None
            rpc = RPC(process, state.notify, state.approval)
            rpc.call('initialize', {'clientInfo': {'name': 'model_workbench', 'title': 'ModelWorkbench', 'version': CLIENT_VERSION},
                                    'capabilities': {'experimentalApi': True}})
            process.send({'method': 'initialized', 'params': {}})
            skill_input = None
            if state.command == 'skill':
                parts = (command.get('arguments') or '').strip().split(None, 1)
                if not parts:
                    raise ValueError('请输入 /skill 名称 [要求]。')
                skills, _ = _project_skills(rpc, request['workspace'])
                matches = [s for s in skills if s['name'] == parts[0]]
                if len(matches) != 1:
                    raise ValueError('当前项目没有唯一匹配的已启用技能，请用 /skills 核对名称。')
                skill_input = [{'type': 'skill', 'name': matches[0]['name'], 'path': matches[0]['path']}]
                if len(parts) == 2:
                    skill_input.append({'type': 'text', 'text': parts[1]})
            params = {'model': model, 'cwd': request['workspace'],
                      'approvalPolicy': options['approval'] if mode == 'full' else 'never',
                      'sandbox': options['sandbox'] if mode == 'full' else 'read-only',
                      'developerInstructions': _developer_instructions(model, request['workspace'], mode, rules)}
            if gateway:
                params['modelProvider'] = 'mw_gateway'
            name_candidate = bool(not session and chat and not command and not gateway)
            if not session and not request.get('chat_id'):
                params['ephemeral'] = True
            if session:
                params['threadId'] = session
                result = _resume_or_branch(rpc, params, allow_branch=not command and bool(record.get('model')),
                                           previous_model=record.get('model'))
            else:
                result = rpc.call('thread/start', params)
            branched = bool(session and result.get('thread', {}).get('id') != session)
            session = result.get('thread', {}).get('id')
            if not session:
                raise RuntimeError('Codex 未返回会话标识。')
            state.thread_id = session
            if branched and common.session_record(request['data_dir'], 'codex', chat) != root:
                raise WriterBusy('聊天绑定在接续期间已改变。')
            saved = codex_history.save(path, root, binding, session, model, start=start,
                                       through=record.get('through', ''))
            if branched:
                if not saved:
                    raise WriterBusy('无法保存接续分支。')
                emit('status', text='原 Codex 会话由其他窗口占用。已从最近完成的一轮分支续接，后续消息只进入新分支。')
            emit('status', text='已交给 Codex；使用其原生工具、上下文和审批，来源密钥保留在本机网关。' if gateway
                 else '已交给 Codex；使用 CLI 自己的登录、工具、上下文和审批。')
            if state.command == 'compact':
                rpc.call('thread/compact/start', {'threadId': session})
            elif state.command == 'review':
                instructions = str(command.get('arguments') or '').strip()
                target = {'type': 'custom', 'instructions': instructions} if instructions else {'type': 'uncommittedChanges'}
                result = rpc.call('review/start', {'threadId': session, 'target': target, 'delivery': 'inline'})
                state.turn_id = result.get('turn', {}).get('id') or state.turn_id
            else:
                inputs = skill_input or user_input(request)
                original = inputs[0] if inputs else {}
                if history:
                    inputs.insert(0, {'type': 'text', 'text': history})
                    emit('status', text='已补入同一聊天的历史正文。未复制运行中补充（含更正或撤回）、问答卡、旧附件、工具回执或登录设置。')
                if linked:
                    inputs.insert(0, {'type': 'text', 'text': cli_links.note(linked, full=cli_links.needs_full(linked, session))})
                if not inputs:
                    raise ValueError('本轮消息为空。')
                params = {'threadId': session, 'input': inputs}
                if options['effort']:
                    params['effort'] = options['effort']
                result = rpc.call('turn/start', params)
                state.turn_id = result.get('turn', {}).get('id') or state.turn_id
            text, usage, turns = drive_turns(rpc, state, host, session, options['effort'], options['timeout'])
            if not text.strip():
                raise RuntimeError('Codex 未返回可见结果。')
            if usage:
                emit('usage', raw=usage, protocol='responses', step=turns)
            if normal and saved and common.session_record(request['data_dir'], 'codex', chat) == saved:
                saved['through'] = request['assistant_message_id']
                try:
                    common.atomic_json(path, saved)
                except OSError:
                    # Never turn a completed response into a failed/retried user task.
                    emit('status', text='本轮结果已收到，但未能记录接续位置。下次可能重复补入部分历史文字。')
            emit('result', text=text, usage=usage, returned_model=model, steps=turns)
            if linked:
                cli_links.mark_sent(linked, session)
            if name_candidate and not skill_input:
                _name_new_mw_thread(rpc, session, inputs, request, original=original)
            return 0
    except WriterBusy as error:
        state.questions.close()
        emit('error', code='cli_codex_writer_busy', stage='input',
             text=f'其他 Codex 窗口正在占用原会话。{error}本次未发送。请等待原任务结束或释放会话后重试。')
        return 1
    except Exception as error:
        state.questions.close()
        emit('error', code='cli_codex_failed', stage='execution', text=cli_agy.redact(str(error), 600))
        return 1
    finally:
        if process:
            process.close()


def probe(item, model, data_dir, timeout=80, effort=''):
    # Explicit connection testing is handled by a real read-only turn, never invoked during discovery.
    events = []
    with tempfile.TemporaryDirectory(prefix='mw-codex-probe-') as temp:
        save_options(temp, {'timeout': max(1, min(int(timeout), 86400)), 'resume': False})
        code = run({'data_dir': temp, 'workspace': temp, 'model': model, 'mode': 'chat', 'effort': effort,
                    'messages': [{'role': 'user', 'content': 'Reply with exactly OK.'}]},
                   lambda kind, **value: events.append({'type': kind, **value}), item)
    final = next((e for e in reversed(events) if e['type'] in ('error', 'result')), {})
    return {'ok': code == 0, 'text': final.get('text', ''), 'usage': final.get('usage', {})}
