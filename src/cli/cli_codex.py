"""Codex app-server adapter. RPC approvals, steering and native maintenance commands.

Native sign-in is owned by Codex. API mode uses a source-isolated CODEX_HOME and
a per-run loopback token, never the upstream key in CLI arguments or config files.
Child tools and permission responses checked against codex-cli 0.171.0-alpha.13.
"""
from __future__ import annotations
from contextlib import nullcontext
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time

import cli_agy
import cli_claude
import cli_links
import cli_rules
import cli_adapter_common as common
from cli_gateway import Gateway

PROTOCOL = 'cli_codex'
LABEL = 'Codex CLI'
SUPPORTS_INPUT = True
SUPPORTS_IMAGES = True
CODEX_COMMAND = None
_MODELS_LOCK = threading.Lock()
_MODELS_CACHE = {'at': 0, 'models': []}
_DESKTOP_LOCK = threading.Lock()
_DESKTOP_CACHE = {'at': 0, 'command': None}
EFFORTS = ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra')
INFO_COMMANDS = {'version': ['--version'], 'help': ['--help'], 'mcp': ['mcp', 'list']}
INFO_LABELS = {'version': '版本', 'help': 'CLI 帮助', 'mcp': 'MCP 服务', 'skills': '当前项目可用技能'}
OPTION_SCHEMA = [
    {'key': 'sandbox', 'type': 'select', 'default': 'workspace-write', 'label': '完全访问时的执行范围',
     'choices': [['workspace-write', '工作目录可写'], ['danger-full-access', '全部文件（不提供系统沙箱）']],
     'hint': '沿用普通项目工作；需要扩大范围时仍由审批策略处理。不会申请管理员权限。'},
    {'key': 'approval', 'type': 'select', 'default': 'on-request', 'label': '审批方式',
     'choices': [['on-request', '需要时在工作台询问'], ['untrusted', '仅信任预先允许的命令'], ['never', '不询问，拒绝超出范围的操作']]},
    {'key': 'effort', 'type': 'select', 'default': 'high', 'label': '思考强度',
     'choices': [[v, v or 'CLI 默认'] for v in ('', *EFFORTS)]},
    {'key': 'web_search', 'type': 'select', 'default': 'cached', 'label': '网页搜索',
     'choices': [['cached', '缓存搜索'], ['live', '实时搜索'], ['disabled', '关闭']]},
    {'key': 'network_access', 'type': 'bool', 'default': False, 'label': '工作目录沙箱允许联网',
     'hint': '关闭时，命令需要网络可通过审批提出请求。搜索工具单独设置。'},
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
def default_options(): return cli_agy.validate_options({}, OPTION_SCHEMA, 'Codex')
def validate_options(values): return cli_agy.validate_options(values, OPTION_SCHEMA, 'Codex')
def load_options(data_dir): return common.options(data_dir, 'codex', OPTION_SCHEMA)
def save_options(data_dir, values): return common.options(data_dir, 'codex', OPTION_SCHEMA, values)
def load_conversation(data_dir, chat_id): return common.session_record(data_dir, 'codex', chat_id).get('conversation_id')
def save_conversation(data_dir, chat_id, conversation_id, model='', binding=''): return common.save_session(data_dir, 'codex', chat_id, conversation_id, model, binding)
def forget_conversation(data_dir, chat_id): return common.forget_session(data_dir, 'codex', chat_id)
def external_conversations(data_dir, limit=100, include_bound=False): return []
def cached_models():
    with _MODELS_LOCK:
        return [dict(row) for row in _MODELS_CACHE['models']]


def models_cached(): return bool(cached_models())


def list_models(refresh=False, timeout=30):
    """Ask the installed app-server for its catalog; never starts an inference turn."""
    with _MODELS_LOCK:
        if not refresh and _MODELS_CACHE['at'] and time.monotonic() - _MODELS_CACHE['at'] < _MODELS_CACHE.get('ttl', 1800):
            return [dict(row) for row in _MODELS_CACHE['models']]
        base, process, rows = find_codex(), None, []
        try:
            if not base:
                raise FileNotFoundError()
            process = common.JsonProcess(base + ['app-server', '--listen', 'stdio://'], tempfile.gettempdir(), common.isolated_environment())
            rpc = RPC(process, lambda *_: None, lambda *_: {'error': {'code': -32601, 'message': 'Discovery only'}})
            rpc.call('initialize', {'clientInfo': {'name': 'model_workbench', 'version': '0.6'}}, timeout)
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
        rpc.call('initialize', {'clientInfo': {'name': 'model_workbench', 'version': '0.6'}}, timeout)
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


def build_command(base, item, options, mode, gateway=None, *, interactive=False):
    command = list(base)
    if not interactive:
        command += ['app-server', '--listen', 'stdio://']
    config = {'analytics.enabled': False, 'web_search': options['web_search'],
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


class RPC:
    def __init__(self, process, notify, approval):
        self.process, self.notify, self.approval = process, notify, approval
        self.sequence = 0
        self.responses = {}

    def dispatch(self, event):
        if event is None:
            raise RuntimeError('Codex 在完成前退出。')
        if '_invalid' in event:
            raise RuntimeError('Codex 输出了无法解析的协议记录。')
        if event.get('_idle'):
            return
        if 'method' in event and 'id' in event:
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
            raise RuntimeError('Codex 控制请求失败：' + method + '；' + cli_agy.redact(response['error'].get('message', ''), 300))
        return response.get('result', {})


class Turn:
    def __init__(self, emit, host):
        self.emit, self.host = emit, host
        self.turn_id = None
        self.done = False
        self.status = None
        self.final = []
        self.streamed = []
        self.error = ''
        self.usage = {}
        self.command = ''
        self.thread_id = None
        self.children = {}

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

    def approval(self, method, params):
        thread = params.get('threadId')
        if thread and thread != self.thread_id and thread not in self.children:
            return {'error': {'code': -32000, 'message': '请求来自未绑定到当前任务的线程。'}}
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
                    answer = self.host.ask(question, ['允许', '拒绝'], origin)
                    if answer and answer.strip().lower() in cli_claude._YES:
                        granted = requested
            return {'result': {'permissions': granted, 'scope': 'turn'}}
        if method in ('item/commandExecution/requestApproval', 'item/fileChange/requestApproval'):
            if self.host.mode != 'full' or self.host.approval == 'deny':
                decision = 'decline'
            elif self.host.approval == 'allow':
                decision = 'accept'
            else:
                text = 'Codex 请求批准：\n' + cli_agy.redact(json.dumps(params, ensure_ascii=False), 1800)
                answer = self.host.ask(text, ['允许', '拒绝'], origin)
                decision = 'accept' if answer and answer.strip().lower() in cli_claude._YES else 'decline'
            return {'result': {'decision': decision}}
        if method == 'item/tool/requestUserInput':
            answers = {}
            for question in params.get('questions', [])[:8]:
                choices = [x.get('label', '') for x in question.get('options') or []]
                answer = self.host.ask('Codex：' + str(question.get('question', '')), choices, origin)
                if answer is None:
                    return {'error': {'code': -32000, 'message': '用户回答不可用；请继续遵守既有权限。'}}
                answers[question['id']] = {'answers': [answer]}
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
        if origin and method not in ('item/started', 'item/completed'):
            return  # Never mix a child's answer, token counters or completion into its parent.
        if method == 'turn/started':
            self.turn_id = params.get('turn', {}).get('id')
        elif method == 'item/agentMessage/delta':
            text = params.get('delta', '')
            self.streamed.append(text)
            self.emit('delta', text=text)
        elif method in ('item/started', 'item/completed'):
            item = params.get('item') or {}
            kind, identity = item.get('type'), item.get('id', 'codex-item')
            identity = self.call_id(thread, identity)
            if kind == 'collabAgentToolCall' and item.get('tool') == 'spawnAgent':
                for child in item.get('receiverThreadIds') or []:
                    self.bind_child(child, thread, identity)
            if kind == 'subAgentActivity':
                if item.get('kind') == 'started':
                    self.bind_child(item.get('agentThreadId'), thread, identity, item.get('agentPath'))
                if method == 'item/completed':
                    self.emit('tool', name='codex_subAgentActivity', status='complete', call_id=identity,
                              arguments={'activity':item.get('kind'),'agent':item.get('agentPath')},
                              result={'activity':item.get('kind')}, **origin)
            elif not origin and method == 'item/completed' and kind == 'agentMessage':
                if item.get('phase') != 'commentary':
                    self.final.append(item.get('text', ''))
                elif item.get('text'):
                    self.emit('text', text=item['text'], segment={'final': False})
            elif not origin and method == 'item/completed' and kind == 'exitedReviewMode':
                self.final.append(item.get('review', ''))
            elif not origin and kind == 'contextCompaction' and method == 'item/completed' and self.command == 'compact':
                self.final.append('Codex 已完成当前会话的上下文整理。')
            elif kind in ('commandExecution', 'fileChange', 'mcpToolCall', 'webSearch', 'dynamicToolCall',
                          'collabAgentToolCall', 'imageView', 'imageGeneration'):
                failed = item.get('status') in ('failed', 'declined') or item.get('success') is False
                status = 'running' if method == 'item/started' else ('error' if failed else 'complete')
                args = {k: v for k, v in item.items() if k not in ('aggregatedOutput', 'result')}
                event = {'name': 'codex_' + kind, 'call_id': identity, 'arguments': args, 'status': status}
                if status != 'running':
                    event['result'] = item
                self.emit('tool', **event, **origin)
        elif method == 'thread/tokenUsage/updated':
            usage = (params.get('tokenUsage') or {}).get('last') or {}
            self.usage = {'input_tokens': usage.get('inputTokens', 0), 'output_tokens': usage.get('outputTokens', 0),
                          'input_tokens_details': {'cached_tokens': usage.get('cachedInputTokens', 0)}}
            if type(usage.get('reasoningOutputTokens')) is int:
                self.usage['output_tokens_details'] = {'reasoning_tokens': usage['reasoningOutputTokens']}
        elif method == 'turn/completed':
            turn = params.get('turn') or {}
            self.status, self.done = turn.get('status'), True
            self.error = cli_agy.redact((turn.get('error') or {}).get('message', ''))
        elif method == 'thread/compacted' and self.command == 'compact':
            self.status, self.done = 'completed', True
            if not self.final:
                self.final.append('Codex 已完成当前会话的上下文整理。')
        elif method == 'error':
            self.error = cli_agy.redact((params.get('error') or {}).get('message', ''))


def run(request, emit, item, inbox=None, rules='', awake=None, linked=None):
    base = find_codex()
    if not base:
        emit('error', code='cli_codex_missing', stage='input', text='未找到 Codex CLI。')
        return 1
    if request.get('delegation_depth'):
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
    record = common.session_record(request['data_dir'], 'codex', request.get('chat_id', ''))
    binding = common.source_binding(item)
    matches_model = not record.get('model') or record['model'] == model
    session = record.get('conversation_id') if options['resume'] and record.get('binding') == binding and matches_model else None
    if command.get('name') == 'compact' and not session:
        emit('error', code='cli_codex_session', stage='input', text='当前聊天尚无 Codex 会话可整理。')
        return 1
    host = cli_claude._Host(emit, inbox if request.get('cli_input') else None, mode,
                            {'approval': 'deny' if options['approval'] == 'never' else 'ask'}, awake=awake)
    state = Turn(emit, host)
    state.command = command.get('name', '')
    process = None
    try:
        manager = nullcontext(None) if native_auth else Gateway(item['base_url'], common.source_key(item),
            auth=item.get('auth'), headers=item.get('headers'), user_agent=item.get('user_agent'))
        with manager as gateway:
            process = common.JsonProcess(build_command(base, item, options, mode, gateway), request['workspace'],
                                         child_env(request['data_dir'], item, gateway))
            host.alive = lambda: process.process.poll() is None
            rpc = RPC(process, state.notify, state.approval)
            rpc.call('initialize', {'clientInfo': {'name': 'model_workbench', 'title': 'ModelWorkbench', 'version': '0.6'},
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
                      'developerInstructions': cli_rules.compose(LABEL, model, request['workspace'], mode, rules)}
            if gateway:
                params['modelProvider'] = 'mw_gateway'
            if not session and not request.get('chat_id'):
                params['ephemeral'] = True
            if session:
                params['threadId'] = session
                result = rpc.call('thread/resume', params)
            else:
                result = rpc.call('thread/start', params)
            session = result.get('thread', {}).get('id')
            if not session:
                raise RuntimeError('Codex 未返回会话标识。')
            state.thread_id = session
            save_conversation(request['data_dir'], request.get('chat_id', ''), session, model, binding)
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
                if linked:
                    inputs.insert(0, {'type': 'text', 'text': cli_links.note(linked, full=cli_links.needs_full(linked, session))})
                if not inputs:
                    raise ValueError('本轮消息为空。')
                params = {'threadId': session, 'input': inputs}
                if options['effort']:
                    params['effort'] = options['effort']
                result = rpc.call('turn/start', params)
                state.turn_id = result.get('turn', {}).get('id') or state.turn_id
            deadline = time.monotonic() + options['timeout'] if options['timeout'] else None
            while not state.done:
                if deadline and time.monotonic() >= deadline:
                    if state.turn_id:
                        rpc.call('turn/interrupt', {'threadId': session, 'turnId': state.turn_id}, timeout=5)
                    raise TimeoutError('Codex 超过本轮等待上限，已请求中断。')
                event = process.receive()
                rpc.dispatch(event)
                if event and event.get('_idle') and host.interactive and state.turn_id and not state.done:
                    notes = host.inbox.take()
                    if notes:
                        try:
                            rpc.call('turn/steer', {'threadId': session, 'expectedTurnId': state.turn_id,
                                'input': steer_input(notes)})
                        except Exception:
                            host.inbox.queue = notes + list(getattr(host.inbox, 'queue', []))
                            raise
                        emit('input_ack', ids=[note['id'] for note in notes])
            if state.status != 'completed':
                raise RuntimeError('Codex 未完成本轮（' + str(state.status) + '）' + (': ' + state.error if state.error else ''))
            text = '\n\n'.join(x for x in state.final if x.strip()) or ''.join(state.streamed)
            if not text.strip():
                raise RuntimeError('Codex 未返回可见结果。')
            if state.usage:
                emit('usage', raw=state.usage, protocol='responses', step=1)
            emit('result', text=text, usage=state.usage, returned_model=model, steps=1)
            if linked:
                cli_links.mark_sent(linked, session)
            return 0
    except Exception as error:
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
