"""Reuse a settled project member's conversation, never its run or authority."""
from __future__ import annotations

import json
import os
from pathlib import Path

from project_team import digest, encoded
from team_routes import normalize_role


_CURRENT = (
    '【续聊边界】历史任务、工具回执和身份仅作背景。以这次宿主绑定的任务、岗位、'
    'write_scope 和资源为准，旧范围不再授权。提交验证须使用本次实际执行的回执。\n'
)


def _binding(app, team, route, workspace, fingerprint):
    # Effort, role, and assigned work may change. Credentials, execution mode,
    # project directory, and the actual upstream must stay bound to this route.
    identity = {k: route.get(k) for k in ('route_id', 'provider', 'model', 'protocol',
                'account_pool', 'account_id', 'operator', 'upstream', 'service_origin')}
    options = None
    if str(route.get('protocol')).startswith('cli_'):
        import cli_registry
        options = cli_registry.module(route).load_options(app.data_dir)
    return digest([team['id'], team['project_id'], os.path.normcase(str(Path(workspace).resolve())),
                   identity, fingerprint, 'full', 'shared', options])


def _cli_session(app, route, chat_id):
    """Hash the local adapter's actual saved binding without exposing it to the model."""
    import cli_adapter_common
    import cli_registry
    adapter = cli_registry.module(route)
    if not adapter.load_options(app.data_dir).get('resume', True):
        return ''
    kind = cli_registry.kind(route)
    kwargs = {'model': route['model']} if kind == 'agy' else {}
    session = adapter.load_conversation(app.data_dir, chat_id, **kwargs)
    record = cli_adapter_common.session_record(app.data_dir, kind, chat_id)
    # Antigravity resolves a family to a concrete model with an effort suffix.
    # Its adapter checks the family above, other shells use an exact model ID.
    if (not session or session != record.get('conversation_id') or not record.get('model')
            or kind != 'agy' and record['model'] != route['model']):
        return ''
    return digest(record)


def record_cli_session(app, run):
    """Called before the successful attempt becomes visible as returned."""
    route = run.get('team_route') or {}
    context = run.get('team_context') or {}
    if not context.get('attempt_id') or not str(route.get('protocol')).startswith('cli_'):
        return
    try:
        stamp = _cli_session(app, route, run['chat_id'])
    except (ValueError, TypeError, OSError, ImportError):
        return  # Cannot attest to this native session. A later task will start fresh.
    if not stamp:
        return
    with app.teams._db(True) as db:
        row = db.execute("""SELECT details,handle FROM team_attempts WHERE id=? AND team_id=?
                            AND task_id=? AND status='running'""",
                         (context['attempt_id'], context['team_id'], context['task_id'])).fetchone()
        if not row or json.loads(row['handle']).get('run_id') != run['id']:
            return
        details = json.loads(row['details'])
        details.setdefault('member_cli_session', stamp)
        db.execute('UPDATE team_attempts SET details=? WHERE id=?', (encoded(details), context['attempt_id']))


def _history(app, chat_id, route, package, last_note):
    """Reserve room for the new assignment before modifying the old transcript."""
    provider, model = route['provider'], route['model']
    options = app._context_options(provider, model)
    if options.get('limit_tokens') is not None:
        from token_estimation import estimate_text
        options['limit_tokens'] -= estimate_text(encoded({'role': 'user', 'content': package + last_note}), model)
    else:
        options['limit_chars'] -= len(package) + len(last_note)
    prior = app.store.build_context(chat_id, provider, model, **options)
    # Do not inherit the old system/turn context. Trace indexes still refer to
    # their original messages since the new user package is appended last.
    messages = prior['messages']
    if len(messages) < 2 or messages[-2]['role'] != 'user' or messages[-1]['role'] != 'assistant':
        raise ValueError('没有可供接续的已完成成员轮次。')
    # build_context normally runs *after* adding the new user message. Here
    # it omits the last settled turn's private wire note, so restore it once.
    if last_note:
        from turn_notes import with_turn_note
        messages[-2] = with_turn_note([messages[-2]], last_note)[0]
    return {key: prior[key] for key in ('messages', 'native_turns')}


def prepare_member_chat(app, team, task, route, workspace, fingerprint, package):
    """Called under ProjectTeam's dispatch lock, from reservation through binding."""
    try:
        binding = _binding(app, team, route, workspace, fingerprint)
    except (ValueError, TypeError, OSError, ImportError):
        binding = ''
    retry = task.get('attempt_number', 1) > 1
    source = task['id'] if retry else task.get('continue_from', '')
    continuity = {'reused': False, 'from_task_id': source, 'from_attempt_id': ''}

    def fresh(reason):
        return None, package, {}, binding, {**continuity, 'reason': reason}

    if normalize_role(task.get('role', '')) == 'reviewer':
        return fresh('审查任务使用独立对话。')
    if task.get('fresh_context'):
        return fresh('计划要求新开对话。')
    if not binding:
        return fresh('当前来源或执行环境无法核对，未沿用旧对话。')
    if not source:
        return fresh('首次派发，未指定承接任务。')
    with app.teams._db() as db:
        row = db.execute("""SELECT a.id,a.status,a.route,a.details,a.handle,a.result,t.status AS task_status
                            FROM team_attempts a JOIN team_tasks t ON t.id=a.task_id AND t.team_id=a.team_id
                            WHERE a.team_id=? AND a.task_id=? AND a.id<>?
                            ORDER BY a.number DESC LIMIT 1""", (team['id'], source, task['attempt_id'])).fetchone()
    if not row:
        return fresh('本项目组没有可接续的任务尝试。')
    continuity['from_attempt_id'] = row['id']
    result = json.loads(row['result'])
    if (row['status'] != 'returned' or result.get('status') not in ('complete', 'completed', 'returned')
            or result.get('unknown_effect') or result.get('error')
            or not retry and row['task_status'] not in ('returned', 'needs_review', 'accepted')):
        return fresh('前次任务在途、未正常结束或已不可接续。')
    details, previous, handle = (json.loads(row[key]) for key in ('details', 'route', 'handle'))
    if normalize_role(details.get('role', '')) == 'reviewer':
        return fresh('不沿用审查成员的独立对话。')
    if (any(previous.get(k) != route.get(k) for k in ('route_id', 'provider', 'model', 'protocol'))
            or details.get('permission') != 'full' or details.get('member_binding') != binding):
        return fresh('路线、来源、项目目录或授权绑定不一致，或旧记录缺少绑定。')
    if not all(handle.get(k) for k in ('chat_id', 'run_id', 'message_id')):
        return fresh('前次对话身份不完整。')
    chat_id = handle['chat_id']
    owner = app.teams.context_for_chat(chat_id)
    if not owner or any(owner.get(k) != v for k, v in {
            'team_id': team['id'], 'project_id': team['project_id'], 'task_id': source,
            'attempt_id': row['id'], 'run_id': handle['run_id'], 'role': 'member'}.items()):
        return fresh('该对话已由其他任务承接或身份不符。')
    with app.lock:
        if any(r.get('chat_id') == chat_id and (r['status'] == 'running' or r.get('team_calls')
               or r.get('process') and r['process'].poll() is None) for r in app.runs.values()):
            return fresh('对话仍有在途执行或未完成的协作调用。')
    with app.store._connection() as db:
        chat = db.execute('SELECT * FROM chats WHERE id=?', (chat_id,)).fetchone()
        tail = db.execute("""SELECT m.id,m.role,t.note FROM messages m
                            LEFT JOIN message_turn_notes t ON t.message_id=m.id
                            WHERE m.chat_id=? ORDER BY m.sequence DESC LIMIT 1""", (chat_id,)).fetchone()
        invalid = db.execute("""SELECT 1 FROM messages WHERE chat_id=? AND
                                (origin!='delegation' OR status!='complete' OR provider!=? OR model!=?) LIMIT 1""",
                             (chat_id, route['provider'], route['model'])).fetchone()
    if (not chat or chat['archived'] or chat['origin'] != 'delegation' or chat['project_id'] != team['project_id']
            or chat['provider'] != route['provider'] or chat['model'] != route['model'] or invalid or not tail
            or tail['role'] != 'assistant' or tail['id'] != handle['message_id']):
        return fresh('对话已归档、归属变化或最新消息与已结算尝试不符。')
    history = {}
    try:
        if str(route.get('protocol')).startswith('cli_'):
            if not details.get('member_cli_session') or _cli_session(app, route, chat_id) != details['member_cli_session']:
                return fresh('CLI 续聊已关闭，或原生会话缺失、绑定已变化。')
        else:
            history = _history(app, chat_id, route, _CURRENT + package, tail['note'] or '')
    except (ValueError, TypeError, OSError, ImportError):
        return fresh('历史或原生会话不可恢复，或当前预算不足以容纳前次完整对话。')
    continuity.update(reused=True, reason='同任务返工，接续已结束的对话。' if retry else '按计划承接已结束的成员对话。')
    return dict(chat), _CURRENT + package, history, binding, continuity
