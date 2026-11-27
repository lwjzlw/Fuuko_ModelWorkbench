"""DSH headless JSONL adapter using a private profile and source-bound sessions.

DSH 0.2.1-rc.2's headless runner has no stdin approval/steering protocol. Commands
that need a human answer fail closed; settings expose this limit rather than
claiming the terminal slash palette is available in prompt mode.
"""
from __future__ import annotations
import json
import hashlib
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
import uuid

import cli_agy
import cli_links
import dsh_web_gateway
import cli_rules
import cli_adapter_common as common
from cli_gateway import Gateway

PROTOCOL = 'cli_dsh'
LABEL = 'DeepSeek Harness (DSH)'
SUPPORTS_INPUT = False
DSH_COMMAND = None
ROOT = Path(__file__).resolve().parents[2]
PINNED_BIN = ROOT / 'work/phase1-20261029/benchmark/dsh-runtime/node_modules/@deepseek-ai/dsh/lib/bin.js'
API_TYPES = {'chat_completions': 'openai-completions', 'responses': 'openai-responses', 'anthropic': 'anthropic-messages'}
OPTION_SCHEMA = [
    {'key': 'sandbox', 'type': 'select', 'default': 'workspace-write', 'label': '完全访问时的执行范围',
     'choices': [['workspace-write', '工作目录可写'], ['danger-full-access', '全部文件（不提供系统沙箱）']],
     'hint': 'headless 无审批回答器：需要升级权限的操作拒绝；不会自动批准。'},
    {'key': 'resume', 'type': 'bool', 'default': True, 'label': '同一对话续接 DSH 会话'},
    {'key': 'session_history', 'type': 'bool', 'default': False, 'label': '允许模型检索本项目的 DSH 历史',
     'hint': '启用 DSH 原生只读历史工具。搜索限于同一资料目录、API 来源、精确模型和工作目录的 DSH 会话。'},
    {'key': 'skill_dirs', 'type': 'lines', 'default': [], 'label': '附加技能目录',
     'hint': '每行填写一个包含技能的目录。DSH 的 skill-filesystem 同时保留项目和用户的默认技能目录。'},
    {'key': 'max_tokens', 'type': 'int', 'default': 0, 'min': 0, 'max': 131072, 'label': '单次输出上限（token，0 继承来源）'},
    {'key': 'context_window', 'type': 'int', 'default': 0, 'min': 0, 'max': 10000000, 'label': '模型总窗口（token，0 继承来源/能力表）'},
    {'key': 'retry_count', 'type': 'int', 'default': 0, 'min': 0, 'max': 10, 'label': '模型请求重试次数'},
    {'key': 'timeout', 'type': 'int', 'default': 0, 'min': 0, 'max': 86400, 'label': '整轮等待上限（秒，0 不限）'},
]
INFO_COMMANDS = {'version': ['--version'], 'help': ['--help'], 'headless-help': ['--profile', 'headless', '--help']}
INFO_LABELS = {'version': '版本', 'help': 'CLI 帮助', 'headless-help': '当前执行接口的原生帮助'}
COMMANDS = [
    {'name': name, 'label': label, 'description': '此命令属于 DSH 交互界面；当前 headless 接口未提供，未当普通消息发送。',
     'mode': 'unsupported', 'action': 'unsupported', 'accepts_arguments': False}
    for name, label in [('compact', '整理上下文'), ('fork', '分叉会话'), ('mcp', '管理插件')]]


def find_dsh():
    if DSH_COMMAND is not None:
        return list(DSH_COMMAND)
    found = shutil.which('dsh.exe') or shutil.which('dsh')
    if found:
        return [found]
    node = shutil.which('node.exe') or shutil.which('node')
    return [node, str(PINNED_BIN)] if node and PINNED_BIN.is_file() else None


def available(): return find_dsh() is not None
def default_options(): return cli_agy.validate_options({}, OPTION_SCHEMA, 'DSH')
def validate_options(values): return cli_agy.validate_options(values, OPTION_SCHEMA, 'DSH')
def load_options(data_dir): return common.options(data_dir, 'dsh', OPTION_SCHEMA)
def save_options(data_dir, values): return common.options(data_dir, 'dsh', OPTION_SCHEMA, values)
def load_conversation(data_dir, chat_id): return common.session_record(data_dir, 'dsh', chat_id).get('conversation_id')
def save_conversation(data_dir, chat_id, conversation_id, model='', binding='', rules_hash=''): return common.save_session(data_dir, 'dsh', chat_id, conversation_id, model, binding, rules_hash)
def forget_conversation(data_dir, chat_id): return common.forget_session(data_dir, 'dsh', chat_id)
def external_conversations(data_dir, limit=100, include_bound=False): return []
def cached_models(): return []
def models_cached(): return False
def list_models(refresh=False, timeout=30): return []


def describe(data_dir, chat_id=''):
    command = find_dsh()
    return {'cli': 'dsh', 'label': LABEL, 'available': bool(command),
            'executable': command[-1] if command else '', 'schema': OPTION_SCHEMA, 'values': load_options(data_dir),
            'conversation_id': load_conversation(data_dir, chat_id),
            'mode_map': {'full': '所选执行范围；需审批操作拒绝', 'read': 'read-only', 'chat': 'read-only'},
            'info': [[k, INFO_LABELS[k]] for k in INFO_COMMANDS], 'commands': COMMANDS,
            'capabilities': {'input': False, 'images': False, 'approvals': False, 'slash_native': False},
            'managed_by_cli': ['工具和上下文', 'DSH 插件安装；工作台生成独立 API profile'],
            'limitations': ['headless 不接运行中补充、审批回答或图片；交互专用命令不直接发送给模型。']}


def info(what, timeout=30):
    if what not in INFO_COMMANDS:
        raise ValueError('不支持的 DSH 查询。')
    if what == 'headless-help':
        with tempfile.TemporaryDirectory(prefix='mw-dsh-help-') as home:
            env = common.isolated_environment()
            env.update(DSH_HOME=home, DSH_TELEMETRY_DISABLED='1')
            return common.info_command(find_dsh(), INFO_COMMANDS[what], env=env, timeout=timeout)
    return common.info_command(find_dsh(), INFO_COMMANDS[what], timeout=timeout)


def patch_config(item, model, url, options, mode, workspace, effort=''):
    import providers
    source = providers.effective_provider(item, model)
    protocol = item.get('cli_api_protocol', 'chat_completions')
    if protocol not in API_TYPES:
        raise ValueError('DSH 来源协议不受支持。')
    max_tokens = options['max_tokens'] or providers.output_budget(source)
    context_window = options['context_window'] or providers.context_window_for(source, model) or 131072
    provider = {'apiKeyEnv': 'MW_DSH_API_KEY', 'api': API_TYPES[protocol],
                'baseURL': url.rstrip('/') + '/v1', 'defaultMaxTokens': max_tokens,
                'retryPolicy': {'mode': 'normal', 'maxRetries': options['retry_count']},
                'models': [{'id': model, 'contextWindow': context_window, 'maxTokens': max_tokens}]}
    source_options = source.get('options') or {}
    override = effort
    effort = (source_options.get('reasoning_effort') or (source_options.get('reasoning') or {}).get('effort')
              or (source_options.get('output_config') or {}).get('effort'))
    thinking = source_options.get('thinking') or {}
    if not effort and thinking.get('type') in ('enabled', 'adaptive'):
        effort = 'high'
    if override:
        # One-turn reasoning level chosen in the workbench wins over the source setting.
        effort = override
    selected = {'provider': 'mw-api', 'model': model}
    if effort in ('minimal', 'low', 'medium', 'high', 'xhigh', 'max'):
        provider['models'][0]['reasoningEfforts'] = {'off': None, effort: effort}
        provider['reasoning'] = effort
        selected['reasoningEffort'] = effort
        if type(thinking.get('budget_tokens')) is int and effort in ('minimal', 'low', 'medium', 'high'):
            provider['thinkingBudgets'] = {effort: thinking['budget_tokens']}
    elif effort in ('none', 'off') or thinking.get('type') == 'disabled':
        provider['models'][0]['reasoningEfforts'] = False
    if protocol == 'chat_completions':
        provider['compat'] = {'supportsDeveloperRole': False, 'supportsUsageInStreaming': True,
                              'maxTokensField': 'max_tokens'}
        if model.lower().startswith('deepseek'):
            provider['compat'].update(thinkingFormat='deepseek', requiresReasoningContentOnAssistantMessages=True)
    skill_options = []
    if options.get('skill_dirs'):
        skill_options.append({'id': 'skill-filesystem', 'config': {'customSkillDirs': options['skill_dirs']}})
    history_options = []
    if options.get('session_history'):
        # The FTS index is derived from the private DSH_HOME journals. An in-memory index
        # avoids a shared SQLite writer/lock when several conversations run concurrently.
        history_options = [{'insert': [{
            'id': 'mw-session-search', 'name': 'cordis:group', 'group': True,
            'isolate': {'sessionQuery': True},
            'config': [
                {'id': 'mw-session-query-index', 'name': '@deepseek-ai/dsh-session-query-sqlite',
                 'config': {'openAt': 'first-search', 'path': ':memory:'}},
                {'id': 'mw-tool-session-query', 'name': '@deepseek-ai/dsh-tool-session-query'},
            ],
        }]}]
    return [
        {'id': 'agent-default-model', 'config': selected},
        {'id': 'session-title-llm', 'disabled': True},
        {'id': 'sandbox-policy', 'config': {'mode': options['sandbox'] if mode == 'full' else 'read-only',
                                            'workspaceRoot': str(workspace)}},
        {'id': 'approval', 'config': {'policy': 'never'}},
        # Native Search API protocol, but credentials stay inside MW's plugin.
        {'id': 'web', 'config': {'searchProvider': 'deepseek-search-api', 'fetchProvider': 'deepseek-fetch-api'}},
        {'id': 'web-search-deepseek', 'disabled': True},
        {'id': 'web-deepseek-api', 'config': {'baseURL': url.rstrip('/') + '/mw/dsh',
                                            'apiKeyEnv': 'MW_DSH_API_KEY', 'count': 8,
                                            'sendOriginalQuestion': False}},
        {'id': 'tool-web', 'config': {'search': mode == 'full', 'fetch': mode == 'full'}},
        *skill_options,
        *history_options,
        {'id': 'llm-pi-ai', 'config': {'providers': {'mw-api': provider}}},
    ]


def build_command(base, patch, session=None):
    command = list(base) + ['--profile', 'headless', '--patch', str(patch), '--json']
    if session:
        command += ['--session-id', session]
    return command + ['-']


class Mapper:
    def __init__(self, emit):
        self.emit = emit
        self.session_id = None
        self.final = None
        self.reason = None
        self.calls = {}
        self.steps = 0
        self.usage = {'input_tokens': 0, 'output_tokens': 0}
        self.usage_seen = False

    def feed(self, event):
        kind = event.get('type')
        if kind == 'session':
            self.session_id = event.get('sessionId')
        elif kind == 'text':
            self.emit('delta', text=event.get('text', ''))
        elif kind == 'tool_call':
            identity = event.get('callId', 'dsh-tool')
            self.calls[identity] = {'name': event.get('tool', 'dsh_tool'), 'arguments': event.get('input', {})}
            self.emit('tool', **self.calls[identity], call_id=identity, status='running')
        elif kind == 'tool_result':
            identity = event.get('callId', 'dsh-tool')
            call = self.calls.get(identity, {'name': 'dsh_tool', 'arguments': {}})
            # The native subagent tool renders its typed activation ID as this exact receipt.
            content = event.get('result', '')
            if (call['name'] in ('subagent', 'subagent_fork') and event.get('status') == 'completed'
                    and isinstance(content, str)):
                matched = re.fullmatch(r'started subagent ([A-Za-z0-9_-]{1,128})', content)
                if matched:
                    call = {**call, 'target_agent_id': matched.group(1)}
            self.emit('tool', **call,
                      call_id=identity, status='error' if event.get('status') == 'error' else 'complete',
                      result={'text': event.get('result', ''), 'truncated': bool(event.get('truncated'))})
        elif kind == 'status':
            if event.get('phase') == 'turn_end':
                self.reason = event.get('reason')
            if event.get('phase') == 'step_end':
                self.steps += 1
                usage = event.get('usage')
                if isinstance(usage, dict) and all(type(usage.get(key)) is int and usage[key] >= 0
                                                  for key in ('inputTokens', 'outputTokens')):
                    self.usage_seen = True
                    # DSH's pi-ai inputTokens excludes cached reads and writes;
                    # the Workbench's chat_completions prompt_tokens includes both.
                    raw = {'completion_tokens': usage['outputTokens']}
                    cache = {dest: usage[src] for src, dest in (
                        ('cacheReadTokens', 'cached_tokens'), ('cacheWriteTokens', 'cache_write_tokens'))
                        if type(usage.get(src)) is int and usage[src] >= 0}
                    total_input = usage['inputTokens'] + sum(cache.values())
                    total = usage.get('totalTokens')
                    if type(total) is int and total >= total_input + usage['outputTokens']:
                        total_input = total - usage['outputTokens']
                    raw['prompt_tokens'] = total_input
                    if cache:
                        raw['prompt_tokens_details'] = cache
                    self.usage['input_tokens'] += total_input
                    self.usage['output_tokens'] += usage['outputTokens']
                    self.emit('usage', raw=raw, protocol='chat_completions', step=self.steps)
        elif kind == 'final':
            self.final = event.get('text')


def run(request, emit, item, inbox=None, rules='', awake=None, linked=None):
    base = find_dsh()
    if not base:
        emit('error', code='cli_dsh_missing', stage='input', text='未找到 DSH CLI。')
        return 1
    if request.get('delegation_depth') or request.get('cli_command'):
        emit('error', code='cli_dsh_command', stage='input', text='DSH headless 不支持此原生命令或工作台子委派。')
        return 1
    if not item.get('base_url'):
        emit('error', code='cli_dsh_source', stage='input', text='请为 DSH 选择已登记的 API 来源或填写 API 设置。')
        return 1
    model = request.get('model', '')
    if not isinstance(model, str) or not cli_agy._MODEL_ID.fullmatch(model):
        emit('error', code='cli_dsh_model', stage='input', text='DSH 模型名无效。')
        return 1
    # Reject image-bearing input rather than silently dropping it.
    if any(isinstance(m.get('content'), list) and any(p.get('type') in ('image', 'image_url', 'input_image')
           for p in m['content'] if isinstance(p, dict)) for m in request.get('messages', [])[-1:]):
        emit('error', code='cli_dsh_image', stage='input', text='DSH headless 本接入尚不支持图片，请选择支持图片的执行器。')
        return 1
    options = load_options(request['data_dir'])
    mode = request.get('mode', 'full')
    source = common.source_binding(item)
    legacy_binding = source + ':' + mode + ':' + options['sandbox']
    model_partition = hashlib.sha256(model.encode()).hexdigest()[:20]
    binding = legacy_binding + ':model:' + model_partition
    record = common.session_record(request['data_dir'], 'dsh', request.get('chat_id', ''))
    home = Path(request['data_dir']) / 'cli-homes' / 'dsh' / source[:20]
    # Older homes may contain several models. Resume a matching prior record there
    # only with search off; all new sessions start in a model-specific journal.
    if (options['resume'] and record.get('binding') == legacy_binding
            and record.get('model') == model and not options['session_history']):
        binding = legacy_binding
    else:
        home = home / 'models' / model_partition
    session = (record.get('conversation_id') if options['resume'] and record.get('binding') == binding
               and record.get('model') == model else None)
    home.mkdir(parents=True, exist_ok=True)
    patch = home / ('run-' + uuid.uuid4().hex + '.patch.yml')
    process = None
    mapper = Mapper(emit)
    try:
        prompt = cli_agy.prompt_from(request, name='DSH')
        conventions = cli_rules.compose(LABEL, model, request['workspace'], mode, rules)
        rules_hash = hashlib.sha256(conventions.encode()).hexdigest()
        if not session or record.get('rules_hash') != rules_hash:
            prompt = conventions + '\n\n' + prompt
        if linked:
            prompt = cli_links.with_note(prompt, cli_links.note(linked, full=cli_links.needs_full(linked, session)))
        with Gateway(item['base_url'], common.source_key(item), auth=item.get('auth'),
                     headers=item.get('headers'), user_agent=item.get('user_agent'),
                     dsh_search=dsh_web_gateway.search_handler(request) if mode == 'full' else None,
                     dsh_fetch=dsh_web_gateway.fetch_handler(request) if mode == 'full' else None) as gateway:
            # JSON is a YAML subset; never interpolate arbitrary model names into YAML syntax.
            patch.write_text(json.dumps(patch_config(item, model, gateway.url, options, mode, request['workspace'],
                                                     request.get('effort', '')),
                                        ensure_ascii=False, indent=2), encoding='utf-8')
            env = dsh_web_gateway.network_environment(common.isolated_environment())
            env.update(DSH_HOME=str(home), DSH_PERMISSION_MODE=options['sandbox'] if mode == 'full' else 'read-only',
                       DSH_TELEMETRY_DISABLED='1', MW_DSH_API_KEY=gateway.token)
            process = common.JsonProcess(build_command(base, patch, session), request['workspace'], env)
            process.process.stdin.write(prompt.encode('utf-8'))
            process.process.stdin.close()
            emit('status', text='已交给 DSH headless；续接自己的会话，需额外审批的操作拒绝。运行中补充请留到下一轮。')
            deadline = time.monotonic() + options['timeout'] if options['timeout'] else None
            while True:
                if deadline and time.monotonic() >= deadline:
                    raise TimeoutError('DSH 超过本轮等待上限。')
                event = process.receive()
                if event is None:
                    break
                if '_invalid' in event:
                    raise RuntimeError('DSH 返回了无法解析的 JSON 记录。')
                if not event.get('_idle'):
                    mapper.feed(event)
            code = process.process.wait(timeout=5)
            if mapper.session_id:
                save_conversation(request['data_dir'], request.get('chat_id', ''), mapper.session_id, model, binding, rules_hash)
            if code != 0 or mapper.reason in ('error', 'aborted') or not isinstance(mapper.final, str) or not mapper.final.strip():
                raise RuntimeError(f'DSH 未成功完成本轮（退出码 {code}，终态 {mapper.reason or "未知"}）。')
            emit('result', text=mapper.final, usage=mapper.usage if mapper.usage_seen else {},
                 returned_model=model, steps=mapper.steps or 1)
            if linked:
                cli_links.mark_sent(linked, mapper.session_id)
            return 0
    except Exception as error:
        emit('error', code='cli_dsh_failed', stage='execution', text=cli_agy.redact(str(error), 600))
        return 1
    finally:
        if process:
            process.close()
        patch.unlink(missing_ok=True)


def probe(item, model, data_dir, timeout=80, effort=''):
    events = []
    with tempfile.TemporaryDirectory(prefix='mw-dsh-probe-') as temp:
        save_options(temp, {'timeout': max(1, min(int(timeout), 86400)), 'resume': False})
        code = run({'data_dir': temp, 'workspace': temp, 'model': model, 'mode': 'chat', 'effort': effort,
                    'messages': [{'role': 'user', 'content': 'Reply with exactly OK.'}]},
                   lambda kind, **value: events.append({'type': kind, **value}), item)
    return {'ok': code == 0, 'text': next((e['text'] for e in reversed(events) if e['type'] in ('error', 'result')), '')}
