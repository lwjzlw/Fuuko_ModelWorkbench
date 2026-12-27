"""Portable, inert session history. No dispatch, replay or native credentials.

A transfer creates a linked continuation plus an archived source. The active
copy carries its own message history so even a provider without the linked
history tools gets normal Store.build_context() behaviour on a future send.
"""
from __future__ import annotations

import base64
from contextlib import ExitStack, nullcontext
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import uuid

import attachments
import reasoning_effort
from store import Store, _id, _now, _text, _selection, _draft_settings, decode_draft, MAX_CONTENT_CHARS

MIB = 1024 * 1024
MAX_PACKAGE = 32 * MIB
MAX_FILE = 10 * MIB
MAX_FILES = 20 * MIB
SETTINGS = {'provider', 'model', 'effort', 'reviewer', 'reviewerModel', 'cli', 'mode'}
AGENT = {'agent_id', 'agent_label', 'parent_call_id'}
TOOL_FIELDS = AGENT | {'call_id', 'after_segment', 'related_call_id', 'target_agent_id', 'target_agent_label'}
FLAGS = {'ok', 'denied', 'unknown', 'review'}
TERMINAL = ('complete', 'cancelled', 'error')
TOOL_STATES = ('complete', 'completed', 'success', 'failed', 'error', 'denied', 'interrupted',
               'unknown', 'cancelled', 'skipped')


def _json(value):
    try:
        return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))
    except (TypeError, ValueError, RecursionError):
        raise ValueError('会话包包含无效数据。') from None


def _bytes(data):
    try:
        result = _json(data).encode('utf8')
    except UnicodeError:
        raise ValueError('会话包文字编码无效。') from None
    if len(result) > MAX_PACKAGE:
        raise ValueError('会话包超过 32 MiB，未截断或导入。')
    return result


def _object(obj, allowed, label='会话包'):
    if not isinstance(obj, dict) or obj.keys() - allowed:
        raise ValueError(label + '字段无效，请更新两端的 MW。')
    return obj


def _identifier(value, *, package=False):
    if not isinstance(value, str) or not re.fullmatch(
            r'[A-Za-z0-9_-]{16,128}' if package else r'[A-Za-z0-9_-]{1,128}', value):
        raise ValueError('会话包或附件标识不正确。')
    return value


def _settings(value):
    if value is None:
        return {}
    from native_tools import SECRET_PATTERN
    _object(value, SETTINGS, '模型设置')
    for s in value.values():
        if (not isinstance(s, str) or len(s) > 256 or any(ord(c) < 32 for c in s)
                or SECRET_PATTERN.search(s) or '://' in s):
            raise ValueError('模型设置只能含来源和模型选项，不能包含连接地址或凭据。')
    return value


def _references(row, key='attachments'):
    ids = row.get(key, [])
    if not isinstance(ids, list) or len(ids) > 256:
        raise ValueError('附件引用无效或超过 256 个。')
    ids = [_identifier(v) for v in ids]
    if len(ids) != len(set(ids)):
        raise ValueError('同一条记录包含重复附件。')
    return ids


def _validate_files(files, refs):
    if not isinstance(files, list) or len(files) > 256:
        raise ValueError('附件清单无效或超过 256 个。')
    total, decoded = 0, {}
    for row in files:
        _object(row, {'id', 'name', 'data', 'sha256'}, '附件')
        identity = _identifier(row.get('id'))
        if identity in decoded:
            raise ValueError('会话包内有重名附件标识。')
        name = attachments.validate_name(row.get('name'))
        data = row.get('data')
        if not isinstance(data, str) or len(data) > ((MAX_FILE+2)//3)*4:
            raise ValueError('单个附件无效或超过 10 MiB。')
        try:
            raw = base64.b64decode(data, validate=True)
        except ValueError:
            raise ValueError('附件编码错误，未导入。') from None
        total += len(raw)
        if len(raw) > MAX_FILE or total > MAX_FILES:
            raise ValueError('单个附件不能超过 10 MiB，附件总计不能超过 20 MiB。')
        if 'sha256' in row and row['sha256'] != hashlib.sha256(raw).hexdigest():
            raise ValueError('附件校验不符，未导入。')
        decoded[identity] = name, raw
    if refs != decoded.keys():
        raise ValueError('附件有缺失或未绑定到消息，未导入。')
    return decoded


class _Snapshot(Store):
    """Run existing Store methods on the same snapshot/transaction.

    Skip Store initialization and work-graph callbacks. The new archive has
    no work-tree node; this view never nests a transaction or owns a commit.
    """
    def __init__(self, store, db):
        self.data_dir = store.data_dir
        self.read_only = False
        self.db = db

    def _connection(self):
        return nullcontext(self.db)


def _local_draft(view, chat):
    row = view.db.execute('SELECT payload FROM composer_drafts WHERE project_id=? AND chat_key=?',
                          (chat['project_id'], chat['id'])).fetchone()
    return decode_draft(row[0]) if row else {'text': '', 'attachment_ids': []}


def _draft_view(view, chat):
    draft = _local_draft(view, chat)
    portable = {k: v for k, v in (draft.get('settings') or {}).items() if k in SETTINGS}
    return {'text': draft['text'], 'settings': portable or None,
            'attachments': [view.get_attachment_metadata(k) for k in draft['attachment_ids']]}


def _export_draft(view, chat, explicit):
    if explicit is None:
        draft = _local_draft(view, chat)
        if draft.get('files'):
            # Picker references are not immutable uploads. Never dereference
            # a project or arbitrary local path just because it is in a draft.
            raise ValueError('电脑草稿含工作区路径，请先把要迁移的文件改为上传附件。')
        settings = {k: v for k, v in (draft.get('settings') or {}).items() if k in SETTINGS}
    else:
        draft = _object(explicit, {'text', 'attachment_ids', 'settings'}, '草稿')
        settings = draft.get('settings')
    return {'text': _text(draft.get('text', ''), '草稿', MAX_CONTENT_CHARS, empty=True),
            'settings': _settings(settings), 'attachments': _references(draft, 'attachment_ids')}


def _export_files(view, chat, ids):
    files, total = [], 0
    if len(ids) > 256:
        raise ValueError('会话附件超过 256 个。')
    for identity in sorted(ids):
        record = view.get_attachment(identity)
        if record['project_id'] != chat['project_id']:
            raise ValueError('附件不属于该项目。')
        total += record['size']
        if record['size'] > MAX_FILE or total > MAX_FILES:
            raise ValueError('单个附件不能超过 10 MiB，附件总计不能超过 20 MiB。')
        try:
            with attachments.checked_path(view, record).open('rb') as stream:
                raw = stream.read(MAX_FILE+1)
        except (OSError, RuntimeError):
            raise ValueError('附件副本不可读，未导出。') from None
        if len(raw) != record['size']:
            raise ValueError('附件大小发生变化，未导出。')
        files.append({'id': identity, 'name': record['name'], 'data': base64.b64encode(raw).decode('ascii'),
                      'sha256': hashlib.sha256(raw).hexdigest()})
    return files


def _as_object(text):
    if isinstance(text, str) and text.lstrip().startswith(('{', '[')):
        try:
            parsed = json.loads(text)
            _json(parsed).encode('utf-8')
            return parsed
        except (ValueError, RecursionError):
            pass
    return text


def _export_tool(view, chat_id, msg, tool):
    args = tool.get('arguments', {})
    result = _as_object(tool.get('result'))
    # External receipts are addressed only by our own message/call IDs.
    # A mobile reader cannot dereference desktop paths or a preview pointer.
    child = result.get('result') if isinstance(result, dict) else None
    if isinstance(result, dict) and ('full_result_evidence' in result or
            (tool['name'] in ('run_command', 'command_session') and
             isinstance(child, dict) and 'output_evidence' in child)):
        if not tool.get('call_id'):
            raise ValueError('外置回执缺少调用编号，未导出。')
        _, original, _ = view._history_evidence_data(view.db, chat_id, msg['provider'], msg['model'],
                                                    msg['id'], tool['call_id'])
        if 'full_result_evidence' in result:
            result = _as_object(original)
        else:
            child.pop('output_evidence')
            child['output'] = original
    status = tool.get('status', 'unknown')
    ok = result.get('ok') if isinstance(result, dict) else None
    return {'role': 'tool', 'name': tool['name'],
            'args': args if isinstance(args, str) else _json(args),
            'text': result if isinstance(result, str) else _json(result) if 'result' in tool else '',
            'status': status, 'ok': ok if type(ok) is bool else status in ('complete', 'success', 'completed'),
            'summary': tool['name'], 'unknown': 'result' not in tool,
            **{k: tool[k] for k in TOOL_FIELDS if k in tool}}


def _export_items(view, chat, ids):
    extra = {r['message_id']: json.loads(r['metadata']) for r in view.db.execute(
        '''SELECT t.* FROM session_transfer_items t JOIN messages m ON m.id=t.message_id
           WHERE m.chat_id=?''', (chat['id'],))}
    items = []
    for msg in chat['messages']:
        if msg['status'] not in TERMINAL:
            raise ValueError('请先等本轮任务结束再迁移。')
        meta = extra.get(msg['id'], {})
        hints = meta.get('tools', [])
        for i, tool in enumerate(msg.get('tools', [])):
            item = _export_tool(view, chat['id'], msg, tool)
            if tool['name'] == 'user_followup' and isinstance(tool.get('arguments'), dict):
                # A delivered CLI supplement is a receipt, not a separate
                # message_attachments row. Its uploads travel as well.
                added = tool['arguments'].get('attachments', [])
                if added:
                    if not isinstance(added, list) or not all(isinstance(a, dict) for a in added):
                        raise ValueError('补充附件清单无效，未导出。')
                    item['attachments'] = [_id(a.get('id')) for a in added]
                    ids.update(item['attachments'])
            if i < len(hints):
                item.update(hints[i])
            items.append(item)
        if meta.get('tool_only'):
            continue
        role = meta.get('role', msg['role'])
        item = {'role': role, 'text': msg['content'], 'status': msg['status'],
                'time': round(datetime.fromisoformat(msg['created_at']).timestamp()*1000)}
        if role == 'children':
            item = {'role': role, 'children': json.loads(msg['content'])}
        elif role == 'assistant':
            item.update(source=meta.get('source') or ' · '.join(filter(None, (msg['provider'], msg['model']))) or 'MW',
                        provider=msg['provider'], model=msg['model'])
            if meta.get('review'):
                item['review'] = True
            if msg.get('process'):
                item['process'] = msg['process']
        if msg.get('attachments'):
            item['attachments'] = [a['id'] for a in msg['attachments']]
            ids.update(item['attachments'])
        items.append(item)
    return items


def export_session(app, body):
    _object(body, {'chat_id', 'draft'})
    chat_id = _id(body.get('chat_id'))
    with app.lock:
        if any(r['chat_id'] == chat_id and r['status'] == 'running' for r in app.runs.values()):
            raise ValueError('请先等本轮任务结束再迁移。')
    with app.store._connection() as db:
        db.execute('BEGIN')
        view = _Snapshot(app.store, db)
        chat = view.get_chat(chat_id)
        if chat['origin'] != 'human' or chat.get('subagent'):
            raise ValueError('请选择普通对话迁移。')
        draft = _export_draft(view, chat, body.get('draft'))
        ids = set(draft['attachments'])
        items = _export_items(view, chat, ids)
        settings = {k: v for k, v in chat.get('transfer', {}).get('settings', {}).items()
                    if k in ('reviewer', 'reviewerModel', 'mode')}
        settings.update({key: chat[key] for key in ('provider', 'model', 'effort')})
        if chat['provider'].endswith('_cli'):
            settings['cli'] = chat['provider'].removesuffix('_cli')
        package = {'origin': 'desktop', 'version': 1, 'title': chat['title'], 'items': items,
                   'settings': _settings(settings),
                   'draft': draft, 'files': _export_files(view, chat, ids)}
    package['id'] = hashlib.sha256(chat_id.encode() + _bytes(package)).hexdigest()
    _bytes(package)
    return {'ok': True, 'package': package}


def _timestamp(value, fallback):
    if value is None:
        return fallback
    if type(value) is not int or not 0 <= value <= 253402300799999:
        raise ValueError('会话记录的时间无效。')
    return datetime.fromtimestamp(value/1000, timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _receipt(item, position, refs):
    args = _as_object(_text(item.get('args', '{}'), '工具参数', MAX_PACKAGE, empty=True))
    text = _text(item.get('text', ''), '工具回执', MAX_PACKAGE, empty=True)
    result = _as_object(text)
    if isinstance(result, dict) and ('full_result_evidence' in result or (
            isinstance(result.get('result'), dict) and 'output_evidence' in result['result'])):
        raise ValueError('工具回执仍含设备专用引用，无法作为完整回执导入。')
    status = item.get('status') or ('interrupted' if item.get('unknown') else 'denied' if item.get('denied')
                                    else 'complete' if item.get('ok') else 'error')
    if status not in TOOL_STATES:
        raise ValueError('工具记录尚未结束或状态无效。')
    call = {'name': _text(item.get('name'), '工具名', 200, strip=True),
            'arguments': args, 'status': status, 'call_id': 'mobile-' + str(position)}
    attached = _references(item)
    if call['name'] == 'user_followup' and isinstance(args, dict):
        old = args.get('attachments', [])
        if not isinstance(old, list) or len(old) != len(attached):
            raise ValueError('补充附件缺失或未绑定。')
        if attached:
            refs.update(attached)
            call['_attachments'] = attached
    elif attached:
        raise ValueError('仅用户消息和中途补充可绑定历史上传附件。')
    if text or not item.get('unknown'):
        call['result'] = result
    for key in TOOL_FIELDS - {'after_segment'}:
        if key in item:
            call[key] = _text(item[key], '工具编号', 1024 if key != 'call_id' else 300)
    if 'after_segment' in item:
        n = item['after_segment']
        if type(n) is not int or not 0 <= n <= 2**53-1:
            raise ValueError('工具与过程顺序无效。')
        call['after_segment'] = n
    if 'approvedAt' in item:
        _timestamp(item['approvedAt'], '')
    if 'summary' in item:
        _text(item['summary'], '工具摘要', MAX_CONTENT_CHARS, empty=True)
    hints = {k: item[k] for k in {'summary', 'approvedAt', 'ok', 'denied', 'unknown', 'time'} if k in item}
    return call, hints


def _process(parts):
    if not isinstance(parts, list) or len(parts) > 50000:
        raise ValueError('公开过程记录无效或过多。')
    previous = 0
    for part in parts:
        _object(part, {'seq', 'step', 'kind', 'text', 'created_at', 'elapsed_ms'} | AGENT, '公开过程')
        seq, step = part.get('seq'), part.get('step')
        if (type(seq) is not int or not previous < seq < 2**53 or type(step) is not int or not 0 < step < 2**53
                or part.get('kind') not in ('text', 'thought')):
            raise ValueError('公开过程编号或类型无效。')
        previous = seq
        _text(part.get('text'), '过程文字', MAX_PACKAGE, empty=True)
        if 'created_at' in part:
            _text(part['created_at'], '过程时间', 64)
        if 'elapsed_ms' in part and (part['kind'] != 'thought' or type(part['elapsed_ms']) is not int
                                     or not 0 <= part['elapsed_ms'] <= 86400000):
            raise ValueError('公开过程时间无效。')
        for key in AGENT & part.keys():
            _text(part[key], '过程归属', 1024)
    return parts


def _rows(items, refs):
    """Pair the receipts preceding an answer. Never discard a tool-only turn."""
    if not isinstance(items, list) or len(items) > 50000:
        raise ValueError('会话记录无效或超过 5 万条。')
    rows, calls, hints = [], [], []
    now = _now()

    def flush(item):
        nonlocal calls, hints
        role = item.get('role', 'assistant')
        text = item.get('text', '')
        status = item.get('status', 'complete')
        if status not in TERMINAL:
            raise ValueError('只能迁移已结束的消息。')
        meta = {'role': role}
        if not item:
            meta['tool_only'] = True
            text = '（仅有历史工具记录）'
        if role == 'children':
            children = item.get('children')
            if not isinstance(children, list):
                raise ValueError('手机子代理记录无效。')
            for child in children:
                _object(child, {'name', 'status', 'steps'}, '子代理')
                _text(child.get('name'), '子代理名称', 256)
                _text(child.get('status'), '子代理状态', 256)
                if not isinstance(child.get('steps'), list) or not all(isinstance(s, str) for s in child['steps']):
                    raise ValueError('手机子代理步骤无效。')
            text = _json(children)
        _text(text, '历史消息', MAX_CONTENT_CHARS, empty=True)
        for key in ('source', 'provider', 'model'):
            if key in item:
                _text(item[key], '历史来源', 1024, empty=True)
        if item.get('source'):
            meta['source'] = item['source']
        if item.get('review'):
            meta['review'] = True
        if calls:
            if len(calls) > 10000 or len({c['call_id'] for c in calls}) != len(calls):
                raise ValueError('该消息工具过多或调用编号重复。')
            meta['tools'] = hints
        attached = _references(item)
        if item.get('attachment') and not attached:
            raise ValueError('历史附件尚未复制，不能只传路径。')
        refs.update(attached)
        rows.append({'role': 'user' if role == 'user' else 'assistant', 'content': text,
                     'status': status, 'created': _timestamp(item.get('time'), now),
                     'meta': _json(meta), 'attachments': attached, 'process': _process(item.get('process', [])),
                     'provider': item.get('provider'), 'model': item.get('model'),
                     'tools': calls})
        calls, hints = [], []

    fields = {'user': {'attachment', 'attachments'},
              'assistant': {'provider', 'model', 'source', 'review', 'process'},
              'notice': set(), 'children': {'children'},
              'tool': TOOL_FIELDS | {'args', 'name', 'summary', 'ok', 'denied', 'approvedAt', 'unknown', 'attachments'}}
    for pos, item in enumerate(items, 1):
        role = item.get('role') if isinstance(item, dict) else None
        if not isinstance(role, str) or role not in fields:
            raise ValueError('不接受系统、指令或未知角色。')
        _object(item, {'role', 'text', 'time', 'status'} | fields[role], '会话消息')
        _timestamp(item.get('time'), now)
        if any(type(item[k]) is not bool for k in FLAGS & item.keys()):
            raise ValueError('历史标记无效。')
        if role == 'tool':
            call, hint = _receipt(item, pos, refs)
            calls.append(call)
            hints.append(hint)
            continue
        if calls and role != 'assistant':
            flush({})
        flush(item)
    if calls:
        flush({})
    return rows


def _model_pair(settings):
    try:
        return _selection(settings.get('provider'), settings.get('model'))
    except ValueError:
        return _selection('mobile', (settings.get('model') or settings.get('cli') or '').strip() or 'Mobile')


def _destination(app, body, settings):
    import transport
    explicit = 'provider' in body or 'model' in body
    source = body if explicit else settings
    try:
        provider, model = _selection(source.get('provider'), source.get('model'))
        app.provider(provider, model)
        entry = next((p for p in transport.providers() if p['id'] == provider), None)
        if not entry or entry.get('configured') is False:
            raise ValueError
        if not explicit:
            available = {m.get('id') if isinstance(m, dict) else m for m in (entry.get('models') or [])}
            if model not in available:
                raise ValueError
    except ValueError:
        raise ValueError('电脑没有可直接匹配的已配置来源和模型，请选择目标项目与模型后重试。') from None
    return provider, model


def _save_rows(view, chat, rows, uploaded, settings):
    db = view.db
    for row in rows:
        mid = uuid.uuid4().hex
        provider, model = _model_pair(row if row['provider'] and row['model'] else settings)
        db.execute('''INSERT INTO messages
            (id,chat_id,role,content,provider,model,status,created_at,updated_at,origin)
            VALUES (?,?,?,?,?,?,?,?,?,'runtime')''', (mid, chat['id'], row['role'], row['content'],
            provider, model, row['status'], row['created'], row['created']))
        # Historical entries are data, not fresh human authorization, worker
        # events, task state, native sessions, model requests or live approvals.
        db.execute('INSERT INTO session_transfer_items VALUES (?,?)', (mid, row['meta']))
        for i, fid in enumerate(row['attachments']):
            db.execute('INSERT INTO message_attachments VALUES (?,?,?)', (mid, uploaded[fid]['id'], i))
        if row['tools']:
            for call in row['tools']:
                # Never trust an ID inside transferred tool arguments. Bind
                # only newly materialized project-local attachment metadata.
                if '_attachments' in call:
                    call['arguments']['attachments'] = [uploaded[f] for f in call.pop('_attachments')]
            db.execute('INSERT INTO message_tools VALUES (?,?)', (mid, _json(row['tools'])))
        for part in row['process']:
            origin = {k: part[k] for k in AGENT if k in part}
            db.execute('''INSERT INTO message_process
                (message_id,seq,step,kind,text,created_at,elapsed_ms,agent_origin) VALUES (?,?,?,?,?,?,?,?)''',
                (mid, part['seq'], part['step'], part['kind'], part['text'], part.get('created_at', row['created']),
                 part.get('elapsed_ms'), _json(origin) if origin else None))


def _discard_new_copy(path):
    # This path was created exclusively by attachments.create in this failed
    # transaction. Never unlink an arbitrary package path or an existing file.
    try:
        path.unlink()
        path.parent.rmdir()
    except OSError:
        pass


class _PendingUploads:
    """Prepare private immutable copies before acquiring the database writer.

    attachments.create calls this sink after an optional document parser exits.
    The actual Store will register and re-check each file in the import commit.
    """
    def __init__(self, store, project_id):
        self.data_dir = store.data_dir
        self.project_id = project_id

    def projects(self):
        return [{'id': self.project_id}]

    @staticmethod
    def save_attachment(record):
        return record


def _reply(view, chat, duplicate):
    return {'ok': True, 'duplicate': duplicate, 'chat': {k: chat[k] for k in
            ('id', 'project_id', 'title', 'provider', 'model', 'effort', 'archived')},
            'draft': _draft_view(view, chat)}


def _check_target(view, identity, digest, project_id):
    prior = view.db.execute('SELECT * FROM session_transfers WHERE package_id=?', (identity,)).fetchone()
    if prior:
        if prior['digest'] != digest:
            raise ValueError('同一会话包编号对应不同内容，已拒绝覆盖。')
        chat = view.chat_header(prior['chat_id'])
        if chat['project_id'] != project_id:
            raise ValueError('该会话包已导入其他项目，请在原项目中打开。')
        return _reply(view, chat, True)
    project = view._project(view.db, project_id)
    if project['archived'] or project['kind'] != 'regular':
        raise ValueError('请选择未归档的普通项目。')


def import_session(app, body):
    _object(body, {'project_id', 'provider', 'model', 'package'})
    package = _object(body.get('package'), {'origin', 'version', 'id', 'source_id', 'title', 'settings',
                                         'items', 'files', 'draft'}, '会话包')
    if (type(package.get('version')) is not int or package['version'] != 1
            or package.get('origin') not in ('mobile', 'desktop')):
        raise ValueError('会话包版本或来源无效。')
    identity = _identifier(package.get('id'), package=True)
    if 'source_id' in package:
        _identifier(package['source_id'])
    digest = hashlib.sha256(_bytes(package)).hexdigest()
    project_id = _id(body.get('project_id'))
    with app.store._connection() as db:
        db.execute('BEGIN')
        prior = _check_target(_Snapshot(app.store, db), identity, digest, project_id)
        if prior:
            return prior
    title = _text(package.get('title'), '会话标题', 200, strip=True)
    settings = _settings(package.get('settings'))
    draft = _object(package.get('draft'), {'text', 'settings', 'attachments'}, '草稿')
    source_draft = _settings(draft.get('settings'))
    text = _text(draft.get('text', ''), '草稿', MAX_CONTENT_CHARS, empty=True)
    draft_ids = _references(draft)
    refs = set(draft_ids)
    rows = _rows(package.get('items'), refs)
    files = _validate_files(package.get('files'), refs)
    meta = {'origin': package['origin'], 'settings': settings, 'draft_settings': source_draft}
    provider, model = _destination(app, body, settings)
    # All durable state (including the receipt) commits together. Only newly
    # created private attachment copies are unwound if the commit fails.
    with ExitStack() as undo:
        sink = _PendingUploads(app.store, project_id)
        pending = {}
        for fid, (name, raw) in files.items():
            record = attachments.create(sink, project_id, name, raw)
            undo.callback(_discard_new_copy, Path(record['path']))
            pending[fid] = record
        with app.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            view = _Snapshot(app.store, db)
            # Another client can finish the same transfer while the files parse.
            prior = _check_target(view, identity, digest, project_id)
            if prior:
                return prior
            uploaded = {fid: view.save_attachment(record) for fid, record in pending.items()}
            source = view.create_chat(project_id, *_model_pair(settings), title=('迁移原件 · ' + title)[:200])
            _save_rows(view, source, rows, uploaded, settings)
            chat = view.continue_chat(source['id'], provider=provider, model=model, title=title)
            _save_rows(view, chat, rows, uploaded, settings)
            db.execute('UPDATE chats SET archived=1 WHERE id=?', (source['id'],))
            effort = settings.get('effort', '')
            if not reasoning_effort.valid_value(effort) or model != settings.get('model'):
                effort = ''
            db.execute('UPDATE chats SET effort=? WHERE id=?', (effort, chat['id']))
            chat['effort'] = effort
            draft_effort = source_draft.get('effort', effort)
            if not reasoning_effort.valid_value(draft_effort) or source_draft.get('model', model) != model:
                draft_effort = effort
            choice = _draft_settings({'provider': provider, 'model': model, 'effort': draft_effort})
            if text or draft_ids:
                view._write_draft(db, project_id, chat['id'], dict(text=text, files=[],
                    attachment_ids=[uploaded[k]['id'] for k in draft_ids], settings=choice))
            db.execute('INSERT INTO session_transfers VALUES (?,?,?,?,?)',
                       (identity, digest, source['id'], chat['id'], _json(meta)))
            result = _reply(view, chat, False)
        undo.pop_all()
    return result


def staged(app, body, *, receive):
    """Local desktop only. Acknowledge strictly after a durable import."""
    from mobile_remote import inbox
    if not receive:
        _object(body, set())
        return inbox.list_staged()
    _object(body, {'id', 'project_id', 'provider', 'model'})
    identity = body.get('id')
    if not isinstance(identity, str) or not re.fullmatch('[0-9a-f]{64}', identity):
        raise ValueError('收件编号无效。')
    package = inbox.fetch_staged(identity)
    if not isinstance(package, dict) or package.get('id') != identity or package.get('origin') != 'mobile':
        raise ValueError('自建站点的会话包与所选编号不符，未导入。')
    result = import_session(app, {**{k: v for k, v in body.items() if k != 'id'}, 'package': package})
    try:
        inbox.acknowledge(identity)
    except Exception:
        result['warning'] = '已保存到电脑，但未能通知自建站点。重新领取不会重复建会话。'
    return result
