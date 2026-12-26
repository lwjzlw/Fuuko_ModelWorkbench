"""DSH headless JSONL adapter using a private profile and source-bound sessions.

The MW input plugin connects an interactive worker to the installed Agent and
approval services. Other runtime layouts retain DSH's original one-shot driver.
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
SUPPORTS_INPUT = True
SUPPORTS_STEER = True
SEND_NOW_MODE = 'steer'
DSH_COMMAND = None
ROOT = Path(__file__).resolve().parents[2]
PINNED_BIN = ROOT / 'work/phase1-20261029/benchmark/dsh-runtime/node_modules/@deepseek-ai/dsh/lib/bin.js'
INPUT_PLUGIN = ROOT / 'dsh_bridge/headless-input.mjs'
API_TYPES = {'chat_completions': 'openai-completions', 'responses': 'openai-responses', 'anthropic': 'anthropic-messages'}
OPTION_SCHEMA = [
    {'key': 'sandbox', 'type': 'select', 'default': 'workspace-write', 'label': '完全访问时的执行范围',
     'choices': [['workspace-write', '工作目录可写'], ['danger-full-access', '全部文件（不提供系统沙箱）']],
     'hint': '需要额外授权的操作按下方审批设置处理。'},
    {'key': 'approval', 'type': 'select', 'default': 'deny', 'label': '需要额外授权的操作',
     'choices': [['deny', '拒绝'], ['ask', '向我询问，仅授权本次']]},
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


def interactive_available():
    command = find_dsh() or []
    if len(command) != 2 or Path(command[-1]).resolve() != PINNED_BIN.resolve() or not INPUT_PLUGIN.is_file():
        return False
    scope = PINNED_BIN.parents[2]
    try:
        return all(json.loads((scope / name / 'package.json').read_text(encoding='utf-8'))['version'] == '0.2.1-rc.2'
                   for name in ('dsh', 'dsh-headless', 'dsh-agent-loop', 'dsh-user-questions',
                                'dsh-tool-ask-user', 'dsh-llm', 'dsh-user-approval'))
    except (OSError, ValueError, KeyError):
        return False


def send_now_enabled(options=None):
    return interactive_available()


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
    interactive = interactive_available()
    return {'cli': 'dsh', 'label': LABEL, 'available': bool(command),
            'executable': command[-1] if command else '', 'schema': OPTION_SCHEMA, 'values': load_options(data_dir),
            'conversation_id': load_conversation(data_dir, chat_id),
            'mode_map': {'full': '所选执行范围与审批设置', 'read': 'read-only', 'chat': 'read-only'},
            'info': [[k, INFO_LABELS[k]] for k in INFO_COMMANDS], 'commands': COMMANDS,
            'capabilities': {'input': interactive, 'images': False, 'approvals': interactive, 'slash_native': False},
            'managed_by_cli': ['工具和上下文', 'DSH 插件安装；工作台生成独立 API profile'],
            'limitations': ['普通补充排队到下一轮，立即发送交给下一个原生步骤。' if interactive else
                            '当前 DSH 运行时使用单轮接口，需额外授权时拒绝。',
                            'headless 不接图片；终端专用斜杠命令请在原生界面执行。']}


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
    context_window = (options['context_window'] or providers.context_window_for(source, model)
                      or providers.ASSUMED_CONTEXT_WINDOW_TOKENS)
    provider = {'apiKeyEnv': 'MW_DSH_API_KEY', 'api': API_TYPES[protocol],
                'baseURL': url.rstrip('/') + '/v1', 'defaultMaxTokens': max_tokens,
                'retryPolicy': {'mode': 'normal', 'maxRetries': options['retry_count']},
                'models': [{'id': model, 'contextWindow': context_window, 'maxTokens': max_tokens}]}
    source_options = {} if effort == 'model' else (source.get('options') or {})
    override = effort
    effort = (source_options.get('reasoning_effort') or (source_options.get('reasoning') or {}).get('effort')
              or (source_options.get('output_config') or {}).get('effort'))
    thinking = source_options.get('thinking') or {}
    if not effort and thinking.get('type') in ('enabled', 'adaptive'):
        effort = 'high'
    if override and override != 'model':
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


def input_patch(options, mode):
    sandbox = options['sandbox'] if mode == 'full' else 'read-only'
    policy = 'ask' if mode == 'full' and options['approval'] == 'ask' else 'never'
    return [{'id': 'headless-startup', 'disabled': True},
            {'id': 'approval', 'config': {'policy': policy}},
            {'id': 'permission', 'config': {'presets': {'mw-run': {'sandbox': sandbox, 'approval': policy}},
                                            'defaultPreset': 'mw-run'}},
            {'insert': [{'id': 'mw-headless-input', 'name': INPUT_PLUGIN.as_uri()},
                        {'id': 'mw-ask-user', 'name': '@deepseek-ai/dsh-tool-ask-user',
                         'config': {'mode': 'legacy'}}]}]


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
        # DSH commits a step's reasoning together with its text; time it from the last visible output.
        self.thought = common.ThoughtTracker(emit)
        self.quiet_since = self.thought.clock()

    def _visible(self):
        self.quiet_since = self.thought.clock()

    def feed(self, event):
        kind = event.get('type')
        agent = event.get('agentId')
        if agent and kind not in ('tool_call', 'tool_result'):
            # Keep typed public messages out of the parent's draft, final and usage.
            # As before, the bridge's private child thinking is not displayed.
            if (kind in ('text', 'final') and isinstance(agent, str)
                    and isinstance(event.get('text'), str) and event['text'].strip()):
                text = '子代理 ' + cli_agy.redact(agent, 150) + '\n\n' + cli_agy._redact_lines(event['text'], 16000)
                self.emit('text', text=text, segment={'final': False}, agent_id=agent)
            return
        if kind == 'session':
            self.session_id = event.get('sessionId')
        elif kind == 'thinking':
            # The reasoning DSH shows its own user: a display-only thought, never reply text.
            if isinstance(event.get('text'), str) and event['text'].strip():
                self.thought.emit_segment(event['text'], round(max(0.0, self.thought.clock() - self.quiet_since) * 1000))
                self._visible()
        elif kind == 'text':
            self.emit('delta', text=event.get('text', ''))
            self._visible()
        elif kind == 'tool_call':
            identity = event.get('callId', 'dsh-tool')
            name = event.get('tool', 'dsh_tool')
            self.calls[identity] = {'name': name, 'arguments': {'source': 'dsh', 'tool': name, 'input': event.get('input', {})}}
            if event.get('agentId'):
                self.calls[identity]['agent_id'] = event['agentId']
            self.emit('tool', **self.calls[identity], call_id=identity, status='running')
            self._visible()
        elif kind == 'tool_result':
            identity = event.get('callId', 'dsh-tool')
            call = self.calls.get(identity, {'name': 'dsh_tool', 'arguments': {'source': 'dsh'}})
            if agent and not call.get('agent_id'):
                call = {**call, 'agent_id': agent}
            # The native subagent tool renders its typed activation ID as this exact receipt.
            content = event.get('result', '')
            if (call['name'] in ('subagent', 'subagent_fork') and event.get('status') == 'completed'
                    and isinstance(content, str)):
                matched = re.fullmatch(r'started subagent ([A-Za-z0-9_-]{1,128})', content)
                if matched:
                    call = {**call, 'target_agent_id': matched.group(1)}
            ok = event.get('status') == 'completed'
            self.emit('tool', **call, call_id=identity, status='complete' if ok else 'error',
                      result={'ok': ok, 'source': 'dsh', 'text': content, 'truncated': bool(event.get('truncated'))})
            self._visible()
        elif kind == 'status':
            if event.get('phase') == 'step_start':
                self._visible()
            if event.get('phase') == 'turn_end':
                reason = event.get('reason')
                self.reason = reason.get('kind') if isinstance(reason, dict) else reason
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


def _headless_input(note):
    # The pinned DSH bridge reads only item.text, including for file-only followups.
    if note.get('kind') != 'note' or not note.get('blocks'):
        return note
    wire = dict(note)
    blocks = wire.pop('blocks')
    if any(block.get('type') != 'text' for block in blocks):
        raise ValueError('DSH headless 补充仅支持文本附件，本次补充未发送。')
    parts = [wire.get('text', ''), *(block['text'] for block in blocks)]
    wire['text'] = '\n\n'.join(part for part in parts if part)
    return wire


def run(request, emit, item, inbox=None, rules='', awake=None, linked=None):
    base = find_dsh()
    if not base:
        emit('error', code='cli_dsh_missing', stage='input', text='未找到 DSH CLI。')
        return 1
    import cli_registry
    if cli_registry.unsupported_delegation(request) or request.get('cli_command'):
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
    interactive = bool(inbox is not None and getattr(inbox, 'enabled', False) and interactive_available())
    source = common.source_binding(item)
    legacy_binding = source + ':' + mode + ':' + options['sandbox']
    if interactive and mode == 'full' and options['approval'] == 'ask':
        legacy_binding += ':approval:ask'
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
    input_open = interactive
    wake_released = False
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
                     service_tier=common.service_tier_resolver(item),
                     dsh_search=dsh_web_gateway.search_handler(request) if mode == 'full' else None,
                     dsh_fetch=dsh_web_gateway.fetch_handler(request) if mode == 'full' else None) as gateway:
            # JSON is a YAML subset; never interpolate arbitrary model names into YAML syntax.
            config = patch_config(item, model, gateway.url, options, mode, request['workspace'], request.get('effort', ''))
            if interactive:
                config.extend(input_patch(options, mode))
            patch.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding='utf-8')
            env = dsh_web_gateway.network_environment(common.isolated_environment())
            env.update(DSH_HOME=str(home), DSH_PERMISSION_MODE=options['sandbox'] if mode == 'full' else 'read-only',
                       DSH_TELEMETRY_DISABLED='1', MW_DSH_API_KEY=gateway.token)
            process = common.JsonProcess(build_command(base, patch, session), request['workspace'], env)
            if interactive:
                process.send({'kind': 'start', 'prompt': prompt, 'sessionId': session})
            else:
                process.process.stdin.write(prompt.encode('utf-8'))
                process.process.stdin.close()
            emit('status', text='已交给 DSH，使用原生会话与工具。')
            deadline = time.monotonic() + options['timeout'] if options['timeout'] else None
            while True:
                if deadline and time.monotonic() >= deadline:
                    raise TimeoutError('DSH 超过本轮等待上限。')
                event = process.receive()
                if event is None:
                    break
                if '_invalid' in event:
                    raise RuntimeError('DSH 返回了无法解析的 JSON 记录。')
                if interactive and event.get('type') == 'mw_ask':
                    if request.get('delegation_depth'):
                        # Team members have no user-facing composer. Keep the
                        # native approval policy and never invent a human reply.
                        raise RuntimeError('DSH 成员需要用户答复或审批，未代答。请负责人核对已完成部分，并在主对话处理待决步骤。')
                    arguments = common.question_arguments(
                        event['question'], event.get('rows') or event['options'],
                        'permission' if event.get('permission') else 'question', native=event)
                    ownership = {'parent_call_id': event['parent']} if event.get('parent') else {}
                    if event.get('permission'):
                        ownership['interaction_kind'] = 'permission'
                        prior = mapper.calls.get(event.get('parent'))
                        if prior:
                            arguments['question'] += '\n' + json.dumps(prior, ensure_ascii=False)
                    emit('tool', name='ask_user', status='waiting', call_id=event['id'], arguments=arguments, **ownership)
                    if awake is not None and getattr(awake, 'active', False):
                        awake.release()
                        wake_released = True
                elif interactive and event.get('type') == 'mw_decided':
                    if wake_released:
                        awake.acquire()
                        wake_released = False
                    if event.get('inputId'):
                        emit('input_ack', ids=[event['inputId']])
                    result = {'ok': event['answered']}
                    if event['answered']:
                        result['result'] = {'answer': event.get('text', ''), 'from': 'user'}
                    emit('tool', name='ask_user', call_id=event['id'], status='complete' if event['answered'] else 'error',
                         result=result)
                elif interactive and event.get('type') == 'mw_ack':
                    emit('input_ack', ids=[event['id']])
                elif not event.get('_idle'):
                    mapper.feed(event)
                    if interactive and event.get('type') == 'final' and not event.get('agentId'):
                        input_open = False
                        try:
                            process.process.stdin.close()
                        except BrokenPipeError:
                            pass
                if input_open and mapper.session_id:
                    for note in inbox.take():
                        try:
                            process.send(_headless_input(note))
                        except BrokenPipeError:
                            # A finished turn may still have JSON records in stdout.
                            # The host restores inputs that DSH did not acknowledge.
                            input_open = False
                            break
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
        if wake_released:
            awake.acquire()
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
