"""CLI capability directory and local host commands. No credentials or model calls."""
from __future__ import annotations
import copy
import importlib
import re

TYPES = {
    'agy': {'label': 'Antigravity', 'protocol': 'cli_agy', 'api_protocols': [], 'native': True},
    'claude': {'label': 'Claude Code', 'protocol': 'cli_claude', 'api_protocols': ['anthropic'], 'native': True},
    'codex': {'label': 'Codex', 'protocol': 'cli_codex', 'api_protocols': ['responses'], 'native': True},
    'dsh': {'label': 'DSH', 'protocol': 'cli_dsh', 'api_protocols': ['chat_completions', 'responses', 'anthropic'], 'native': False},
    'kimi': {'label': 'Kimi Code', 'protocol': 'cli_kimi', 'api_protocols': ['chat_completions', 'responses', 'anthropic'], 'native': True},
    'qoder': {'label': 'Qoder', 'protocol': 'cli_qoder', 'api_protocols': [], 'native': True},
}


def kind(item):
    protocol = item.get('protocol', '') if isinstance(item, dict) else str(item)
    for name, spec in TYPES.items():
        if spec['protocol'] == protocol:
            return name
    raise ValueError('该来源不是受支持的 CLI。')


def module(item):
    return importlib.import_module('cli_' + kind(item))


def unsupported_delegation(request):
    """Ordinary delegate_task copies cannot run these shells.

    A shared project-team task has depth 1 in all three delivery modes.
    The live bridge routes calls to the host, which checks the current
    attempt and authorizes each action. Never turn a child into a top-level chat to satisfy an adapter.
    """
    if not request.get('delegation_depth'):
        return False
    member = request.get('team_context')
    bridge = request.get('team_bridge')
    return not (
        request.get('team_delivery_policy') in ('classic', 'wish', 'verified')
        and request.get('delegation_depth') == 1 and request.get('delegation_enabled') is False
        and request.get('mode') == 'full' and request.get('workspace_mode') == 'shared'
        and not request.get('dev_copy') and not request.get('elevated') and 'cli_command' not in request
        and isinstance(member, dict) and member.get('role') == 'member'
        and member.get('team_id') and member.get('task_id') and member.get('attempt_id')
        and all(member.get(k) and member[k] == request.get(k) for k in ('project_id', 'chat_id', 'run_id'))
        and isinstance(bridge, dict) and bridge.get('url') and bridge.get('token'))


def available(name):
    try:
        return module(TYPES[name]['protocol']).available() is True
    except (ImportError, OSError, ValueError):
        return False


def capabilities(item, data_dir=None):
    name = kind(item)
    if name in ('claude', 'agy'):
        interactive = True
        if name == 'agy':
            if data_dir is None:
                import providers
                data_dir = getattr(providers, '_DATA', None)
            if data_dir is not None:
                adapter = module(item)
                interactive = adapter.interactive_options_supported(adapter.load_options(data_dir))
        # supports_images describes MW's transport only. agy's ACP path forwards
        # original images and the selected model/upstream decides; the print
        # compatibility path has no image input yet.
        return {'supports_input': interactive, 'supports_images': name == 'claude' or interactive,
                'supports_steer': interactive, 'supports_send_now': interactive,
                'default_send_now': interactive,
                'send_now_mode': 'steer' if name == 'agy' else 'stream'}
    try:
        adapter = module(item)
        result = {'supports_input': bool(getattr(adapter, 'SUPPORTS_INPUT', False)),
                  'supports_images': bool(getattr(adapter, 'SUPPORTS_IMAGES', False)),
                  'supports_steer': bool(getattr(adapter, 'SUPPORTS_STEER', name == 'codex'))}
        if name == 'dsh' and hasattr(adapter, 'interactive_available'):
            result['supports_input'] = result['supports_steer'] = adapter.interactive_available()
        if hasattr(adapter, 'send_now_enabled'):
            # Kimi: "send now" interrupts the active turn; the saved option can switch it back to queueing.
            if data_dir is None:
                import providers
                data_dir = getattr(providers, '_DATA', None)
            try:
                options = adapter.load_options(data_dir) if data_dir is not None else None
            except (OSError, ValueError):
                options = None  # an unreadable settings file falls back to the default, never breaks the source list
            result['supports_send_now'] = bool(adapter.send_now_enabled(options))
            default = getattr(adapter, 'default_send_now', None)
            result['default_send_now'] = result['supports_send_now'] and (default is None or bool(default(options)))
            result['send_now_mode'] = getattr(adapter, 'SEND_NOW_MODE', '')
        return result
    except ImportError:
        return {'supports_input': False, 'supports_images': False}


def catalog():
    import providers
    sources = [{k: copy.deepcopy(p.get(k)) for k in ('id', 'label', 'protocol', 'model', 'models', 'configured')}
               for p in providers.providers() if p['protocol'] in providers.PROTOCOLS]
    return {'types': [dict(spec, id=name, available=available(name)) for name, spec in TYPES.items()],
            'api_sources': sources}


def command_spec(name, label, action, description='', accepts_arguments=False, mode='host', **extra):
    return dict(name=name, label=label, action=action, description=description,
                accepts_arguments=accepts_arguments, mode=mode, **extra)


def commands(item):
    rows = [
        command_spec('help', '命令帮助', 'help', '显示当前 CLI 可用的命令与执行方式。'),
        command_spec('model', '模型', 'open_models', '选择当前来源的模型；带参数可设置精确模型名。', True, usage='/model [model-id]'),
        command_spec('settings', 'CLI 设置', 'open_settings'),
        command_spec('config', 'CLI 设置', 'open_settings', '不带参数打开设置；Claude Code 支持 key=value 原生命令。', kind(item) == 'claude', native_with_arguments=kind(item) == 'claude'),
        command_spec('permissions', '权限设置', 'open_settings', '打开当前 CLI 的权限和审批设置。'),
        command_spec('status', '当前状态', 'status', '查看来源、CLI 会话绑定与运行状态。'),
        command_spec('resume', '会话恢复', 'resume', '显示当前聊天的已绑定 CLI 会话；不会接管未知外部会话。'),
        command_spec('mw-notes', '查找 MW 记忆', 'find_notes', '本机搜索有效笔记，显示摘要及版本，不启动 CLI。', True, usage='/mw-notes 关键词'),
        command_spec('mw-remember', '保存 MW 笔记', 'save_note', '按你输入的原文保存一条当前项目、来源和模型私有的有效笔记。', True, usage='/mw-remember 标题 | 正文'),
        command_spec('mw-use', '使用 MW 笔记', 'use_note', '把选定版本的笔记全文和本次任务交给当前 CLI。', True, usage='/mw-use 笔记ID@版本 任务'),
        command_spec('new', '新聊天', 'new_chat', '保留当前聊天，另建工作台聊天及 CLI 会话。'),
        command_spec('clear', '新 CLI 上下文', 'reset_session', '仅解除当前聊天的 CLI 续接绑定，保留工作台历史。'),
        command_spec('stop', '停止本轮', 'stop', '停止当前聊天正在运行的任务。'),
        command_spec('effort', '思考强度', 'effort', '查看或设置此 CLI 支持的思考强度。', True),
        command_spec('plan', '计划模式', 'plan', '将此 CLI 的完全访问模式切换为其原生计划模式；不支持时明确说明。'),
    ]
    adapter = module(item)
    for what, label in getattr(adapter, 'INFO_LABELS', {}).items():
        if what not in {r['name'] for r in rows}:
            rows.append(command_spec(what, label, 'info', '调用本机 CLI 的对应只读信息命令。', info=what))
    for spec in getattr(adapter, 'COMMANDS', []):
        spec = copy.deepcopy(spec)
        spec['name'] = spec['name'].lstrip('/')
        rows = [r for r in rows if r['name'] != spec['name']]
        rows.append(spec)
    # Interactive built-ins are not forwarded as ordinary prompts.
    if kind(item) in ('claude', 'agy'):
        for name in ('compact', 'context', 'cost', 'usage', 'review', 'init', 'memory', 'skills',
                     'agents', 'tasks', 'diff', 'rewind', 'fork', 'login', 'logout', 'doctor', 'theme', 'terminal-setup'):
            if name not in {r['name'] for r in rows}:
                rows.append(command_spec(name, '/' + name, 'terminal',
                    '此版本的交互终端命令尚无已核验的无界面映射，请在对应 CLI 终端使用。', True, 'terminal'))
    return rows


def profile(item, values):
    """Only conservative, declared preferences; never turn off approvals or sandboxes."""
    chosen = copy.deepcopy(values)
    adapter = module(item)
    schema = {s['key']: s for s in adapter.OPTION_SCHEMA}
    if 'resume' in schema:
        chosen['resume'] = True
    if kind(item) == 'agy':
        # agy catalog IDs already select an effort tier. A blanket high conflicts
        # with medium/low IDs and fixed-budget models; retain the user's model.
        chosen['effort'] = ''
    elif 'effort' in schema and 'high' in [c[0] for c in schema['effort'].get('choices', [])]:
        chosen['effort'] = 'high'
    quality = 'agy 思考强度跟随所选模型，不额外叠加 effort；可在模型列表选 high 变体。' if kind(item) == 'agy' else '支持时优先 high 思考。'
    return {'label': '按你的使用习惯', 'description': '自然简体中文和项目规则随任务加载；同一聊天续接。'+quality+'保留现有权限、审批、沙箱和工具配置。',
            'values': chosen}


def describe(data_dir, item, chat_id=''):
    adapter = module(item)
    result = copy.deepcopy(adapter.describe(data_dir, chat_id))
    if item.get('protocol') == 'cli_codex':
        result['conversation_id'] = adapter.load_conversation(data_dir, chat_id, item=item)
    result['defaults'] = adapter.default_options()
    result['commands'] = commands(item)
    result['profile'] = profile(item, result['values'])
    result.update(capabilities(item, data_dir))
    result['cli_type'] = kind(item)
    for spec in result.get('schema', []):
        spec.setdefault('group', '权限与工具' if spec['key'] in ('full_mode','approval','approval_policy','sandbox','skip_permissions','allowed_tools','disallowed_tools','add_dirs')
                        else '模型与续接' if spec['key'] in ('effort','resume','model','thinking') else '高级设置')
    return result


def checked_command(item, name, arguments=''):
    if not isinstance(name, str) or not re.fullmatch(r'/?[A-Za-z][\w-]*', name):
        raise ValueError('CLI 命令格式无效。')
    if not isinstance(arguments, str) or len(arguments) > 8000 or '\x00' in arguments:
        raise ValueError('CLI 命令参数无效。')
    spec = next((r for r in commands(item) if r['name'] == name.lstrip('/').lower()), None)
    if spec is None:
        raise ValueError('当前 CLI 未登记此命令；输入 /help 查看支持范围。未发送模型请求。')
    if arguments.strip() and not spec.get('accepts_arguments'):
        raise ValueError('此命令不接受参数。')
    return spec


def validate_run_command(item, value):
    if not isinstance(value, dict) or set(value) - {'name', 'arguments'} or 'name' not in value:
        raise ValueError('CLI 运行命令格式无效。')
    spec = checked_command(item, value['name'], value.get('arguments', ''))
    if spec['action'] == 'use_note':
        from cli_context import note_reference
        arguments = value.get('arguments', '').strip()
        note_reference(arguments)
        return {'name': spec['name'], 'arguments': arguments}
    if not (spec.get('native_with_arguments') and value.get('arguments', '').strip()) and (spec.get('mode') != 'native' or spec.get('action') != 'run_command'):
        raise ValueError('此命令不是受支持的原生 CLI 运行操作。')
    return {'name': spec['name'], 'arguments': value.get('arguments', '').strip()}


def info(app, item, what, chat_id='', project_id=''):
    adapter = module(item)
    if chat_id:
        chat = app.store.chat_header(chat_id)
        if chat['provider'] != item['id']:
            raise ValueError('CLI 来源与当前聊天不一致。')
        project_id = chat['project_id']
    if kind(item) in ('claude', 'codex'):
        project = next((row for row in app.store.projects() if row['id'] == project_id), None) if project_id else None
        if project_id and project is None:
            raise ValueError('项目不存在。')
        return adapter.info(what, data_dir=app.data_dir, item=item, workspace=project['path'] if project else None)
    return adapter.info(what)


def execute_host(app, body):
    import providers
    item = providers.get_provider(body.get('provider'))
    spec = checked_command(item, body.get('command'), body.get('arguments', ''))
    adapter = module(item)
    arguments = body.get('arguments', '').strip()
    chat_id = body.get('chat_id') or ''
    if spec['action'] == 'info':
        # Process probing must not hold the run/cancellation lock.
        return {'action': 'display', **info(app, item, spec.get('info', spec['name']), chat_id, body.get('project_id'))}
    if spec['action'] in ('find_notes', 'save_note'):
        from cli_context import find_notes
        if chat_id:
            chat = app.store.chat_header(chat_id)
            if chat['provider'] != item['id'] or chat.get('origin') == 'delegation':
                raise ValueError('请在所选 CLI 的普通聊天中管理记忆。')
            project, model = chat['project_id'], chat['model']
        else:
            project, model = body.get('project_id'), body.get('model')
        app.provider(item['id'], model)
        if spec['action'] == 'find_notes':
            return {'action': 'display', 'text': find_notes(app.long_memory, project, item['id'], model, arguments)}
        title, separator, content = arguments.partition('|')
        if not separator or not title.strip() or not content.strip():
            raise ValueError('用法：/mw-remember 标题 | 正文。此命令将原文保存到 MW 的当前模型私有笔记。')
        note = app.long_memory.save_note(project, item['id'], model, 'model', title, content,
                                         '用户通过 /mw-remember 手动保存。', chat_id=chat_id)
        return {'action': 'display', 'text': f"已保存当前模型私有笔记《{note['title']}》。\n{note['id']}@{note['revision']}"}
    with app.lock:
        chat = app.store.chat_header(chat_id) if chat_id else None
        if chat and chat['provider'] != item['id']:
            raise ValueError('CLI 来源与当前聊天不一致。')
        runs = [r for r in app.runs.values() if r.get('chat_id') == chat_id and r.get('status') == 'running'] if chat else []
        action = spec['action']
        if spec.get('mode') in ('terminal', 'unsupported'):
            return {'action': 'display', 'executed': False, 'mode': spec['mode'],
                    'text': (spec.get('description') or '此命令需要原生界面。') + '\n可从桌面 CLI 设置打开原生界面。'}
        if action == 'help':
            return {'action': 'display', 'text': '\n'.join('/'+r['name']+' · '+r['label']+' ['+r['mode']+'] '+r.get('description','') for r in commands(item))}
        if action in ('status', 'resume'):
            options = {'item': item} if item.get('protocol') == 'cli_codex' else {}
            session = adapter.load_conversation(app.data_dir, chat_id, **options)
            return {'action': 'display', 'text': item['label']+'；'+('运行中' if runs else '空闲')+'；CLI 续接：'+str(session or '未绑定')}
        if action in ('run_command', 'use_note') or (arguments and spec.get('native_with_arguments')):
            if not chat and spec['name'] in ('fork', 'compact'):
                raise ValueError('请先打开已有 CLI 会话。')
            if runs:
                raise ValueError('请等待或停止当前任务后执行此命令。')
            return {'action': 'run_command', 'cli_command': validate_run_command(item, {'name': spec['name'], 'arguments': arguments})}
        if action == 'reset_session':
            if not chat:
                raise ValueError('请先打开聊天。')
            if runs:
                raise ValueError('请等待或停止当前任务后重置 CLI 上下文。')
            adapter.forget_conversation(app.data_dir, chat_id)
            return {'action': 'display', 'session_changed': True, 'text': '已解除 CLI 续接绑定；工作台历史保留，下一轮建立新 CLI 会话。'}
        if action == 'stop':
            if not runs:
                return {'action': 'display', 'text': '当前聊天没有运行中的任务。'}
            return {'action': 'stop', 'run_id': runs[0]['id']}
        if action in ('effort', 'plan'):
            values = adapter.load_options(app.data_dir)
            field = 'effort' if action == 'effort' else 'full_mode'
            schema = next((s for s in adapter.OPTION_SCHEMA if s['key'] == field), None)
            if not schema or (action == 'plan' and not any(c[0] == 'plan' for c in schema.get('choices', []))):
                return {'action': 'display', 'text': '此 CLI 没有可映射的'+spec['label']+'设置。'}
            if not arguments and action == 'effort':
                return {'action': 'display', 'text': '当前思考强度：'+str(values.get(field) or 'CLI 默认')+'；可选：'+', '.join(c[0] or '(默认)' for c in schema.get('choices', []))}
            values[field] = arguments if action == 'effort' else 'plan'
            adapter.save_options(app.data_dir, values)
            if action == 'effort' and kind(item) == 'agy':
                return {'action': 'display', 'settings_changed': True,
                        'text': '已保存为基础模型的附加思考强度；已带档位的具体模型仍按模型名执行。要调整当前档位，请用 /model 选择对应模型变体。'}
            return {'action': 'display', 'settings_changed': True, 'text': '已保存，下一轮生效。'}
        if action == 'open_models' and arguments:
            if runs:
                raise ValueError('当前聊天正在运行，结束后再切换模型。')
            app.provider(item['id'], arguments)
            if chat:
                app.store.update_chat(chat_id, provider=item['id'], model=arguments)
            return {'action': 'open_models', 'model': arguments, 'text': '模型选择已更新；下一轮生效。'}
        if action in ('open_models', 'open_settings', 'new_chat'):
            return {'action': action}
        raise ValueError('该命令尚无宿主实现，未发送模型请求。')
