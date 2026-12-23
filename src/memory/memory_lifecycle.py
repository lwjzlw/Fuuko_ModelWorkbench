"""Note lifecycle rules. All state changes are host-owned and transactional."""
import hashlib
import json
import re
import uuid
from datetime import datetime, timedelta, timezone

import memory_settings

STATUSES = {'candidate', 'active', 'superseded', 'stale', 'retracted'}
FIELDS = {'memory_type', 'subject', 'assertion_type', 'valid_from', 'valid_until',
          'review_after', 'supersedes', 'conflicts_with', 'related_revisions'}
COLUMNS = {
    'memory_type': "TEXT NOT NULL DEFAULT 'fact'",
    'subject': "TEXT NOT NULL DEFAULT ''",
    'assertion_type': "TEXT NOT NULL DEFAULT 'user_reported'",
    'valid_from': "TEXT NOT NULL DEFAULT ''", 'valid_until': "TEXT NOT NULL DEFAULT ''",
    'review_after': "TEXT NOT NULL DEFAULT ''",
    'lifecycle_status': "TEXT NOT NULL DEFAULT 'active'",
    'previous_status': "TEXT NOT NULL DEFAULT 'active'",
    'superseded_by': "TEXT NOT NULL DEFAULT ''",
    'revision': 'INTEGER NOT NULL DEFAULT 1',
    'supersedes': "TEXT NOT NULL DEFAULT '[]'", 'conflicts_with': "TEXT NOT NULL DEFAULT '[]'",
    'related_revisions': "TEXT NOT NULL DEFAULT '{}'",
}


def now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def ensure_schema(db):
    columns = {row['name'] for row in db.execute('PRAGMA table_info(recall_documents)')}
    for name, definition in COLUMNS.items():
        if name not in columns:
            db.execute('ALTER TABLE recall_documents ADD COLUMN '+name+' '+definition)
    if 'lifecycle_status' not in columns:
        db.execute("UPDATE recall_documents SET lifecycle_status='retracted' WHERE kind='note' AND archived=1")
    db.execute('CREATE INDEX IF NOT EXISTS recall_lifecycle ON recall_documents(lifecycle_status,archived,valid_until)')


def active_sql(alias='d'):
    return ("("+alias+".kind!='note' OR ("+alias+".lifecycle_status='active' AND "
            +alias+".archived=0 AND ("+alias+".valid_from='' OR julianday("+alias+".valid_from)<=julianday('now'))"
            +" AND ("+alias+".valid_until='' OR julianday("+alias+".valid_until)>julianday('now'))"
            +" AND ("+alias+".review_after='' OR julianday("+alias+".review_after)>julianday('now'))))")


def stale_sql(alias='d'):
    return ("("+alias+".lifecycle_status='stale' OR ("+alias+".lifecycle_status='active' AND ("
            +"("+alias+".valid_until!='' AND julianday("+alias+".valid_until)<=julianday('now')) OR "
            +"("+alias+".review_after!='' AND julianday("+alias+".review_after)<=julianday('now')))))")


def source_sql(db, alias='d'):
    if 'managed_by' not in {row['name'] for row in db.execute('PRAGMA table_info(recall_documents)')}:
        return '1=1'  # Pre-note-provenance databases contain legacy manual notes.
    register_source_checks(db)
    return ("("+alias+".kind!='note' OR recall_note_source_valid("+
            ','.join(alias+'.'+key for key in SOURCE_FIELDS)+")=1)")


SOURCE_FIELDS = ('managed_by', 'scope', 'project_id', 'provider', 'model', 'chat_id', 'message_id', 'source_refs')


def source_hash(content):
    return hashlib.sha256(content.encode('utf-8')).hexdigest()


def source_valid(db, row):
    try:
        validate_origin(db, row)
        return True
    except (ValueError, TypeError, KeyError):
        return False


def register_source_checks(db):
    # SQLite callbacks use separate read cursors on this same connection, so
    # every referenced message is checked in the query's current snapshot.
    # Register on every connection that executes a previously built predicate.
    db.create_function('recall_note_source_valid', len(SOURCE_FIELDS),
        lambda *values: int(source_valid(db, dict(zip(SOURCE_FIELDS, values)))))


def public_fields(row):
    row = dict(row)
    result = {key: row.get(key, '' if key in ('subject', 'valid_from', 'valid_until', 'review_after')
                             else 'user_reported' if key == 'assertion_type' else 'fact')
              for key in ('memory_type', 'subject', 'assertion_type', 'valid_from', 'valid_until', 'review_after')}
    result.update(status=row.get('lifecycle_status', 'retracted' if row.get('archived') else 'active'),
                  revision=row.get('revision', 1),superseded_by=row.get('superseded_by',''))
    for key, default in (('supersedes', []), ('conflicts_with', []), ('related_revisions', {})):
        value = row.get(key)
        result[key] = json.loads(value) if isinstance(value, str) else value if value is not None else default
    stamp = now()
    result['effective_active'] = (result['status'] == 'active' and not row.get('archived')
        and (not result['valid_from'] or result['valid_from'] <= stamp)
        and all(not result[key] or result[key] > stamp for key in ('valid_until', 'review_after')))
    return result


def _date(value):
    if value == '': return ''
    if not isinstance(value, str) or len(value) > 40: raise ValueError('记忆日期无效。')
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if len(value) == 10: parsed = parsed.replace(tzinfo=timezone.utc)
        if parsed.tzinfo is None: raise ValueError()
        return parsed.astimezone(timezone.utc).isoformat(timespec='microseconds')
    except (ValueError, OverflowError): raise ValueError('记忆日期需要 ISO 日期或带时区的时间。') from None


def metadata(value=None, base=None):
    from native_tools import SECRET_PATTERN
    if value is None: value = {}
    if not isinstance(value, dict) or set(value)-FIELDS: raise ValueError('记忆元数据字段无效；状态和版本由管理操作维护。')
    result = {key: item for key, item in public_fields(base or {}).items() if key in FIELDS}
    result.update(value)
    if not isinstance(result['memory_type'],str) or result['memory_type'] not in ('fact', 'preference', 'episode', 'procedure'):
        raise ValueError('记忆类型无效。')
    if not isinstance(result['assertion_type'],str) or result['assertion_type'] not in ('user_reported', 'observed', 'derived'):
        raise ValueError('记忆断言来源类型无效。')
    if not isinstance(result['subject'], str) or len(result['subject']) > 200 or SECRET_PATTERN.search(result['subject']):
        raise ValueError('记忆主题无效或疑似包含凭据。')
    result['subject'] = result['subject'].strip()
    for key in ('valid_from', 'valid_until', 'review_after'): result[key] = _date(result[key])
    if result['valid_from'] and result['valid_until'] and result['valid_from'] >= result['valid_until']:
        raise ValueError('记忆有效期结束必须晚于开始。')
    for key in ('supersedes', 'conflicts_with'):
        items = result[key]
        if (not isinstance(items, list) or len(set(x for x in items if isinstance(x, str))) != len(items)
                or any(not isinstance(x, str) or not re.fullmatch(r'note_[a-f0-9]{32}', x) for x in items)):
            raise ValueError('记忆关系标识无效。')
    revisions = result['related_revisions']
    if (not isinstance(revisions, dict)
            or any(not isinstance(key, str) or not re.fullmatch(r'note_[a-f0-9]{32}', key)
                   or type(rev) is not int or rev < 1 for key, rev in revisions.items())):
        raise ValueError('关联记忆版本无效。')
    if set(revisions)-set(result['supersedes']+result['conflicts_with']):
        raise ValueError('关联版本必须对应显式记忆关系。')
    return result


def write_metadata(db, identity, values):
    values = dict(values)
    for key in ('supersedes', 'conflicts_with', 'related_revisions'): values[key] = json.dumps(values[key], ensure_ascii=False)
    db.execute('UPDATE recall_documents SET '+','.join(key+'=?' for key in values)+' WHERE id=?', [*values.values(), identity])


def snapshot(db, row, reason, actor='user'):
    db.execute('INSERT INTO recall_revisions VALUES(?,?,?,?,?,?,?)',
               (uuid.uuid4().hex, row['id'], json.dumps(dict(row), ensure_ascii=False), reason, actor, row['chat_id'], now()))


def check_revision(row, expected, required=True):
    if expected is None and not required: return
    if type(expected) is not int or expected < 1 or row['revision'] != expected:
        raise ValueError('记忆版本已变更，请重新读取后操作。')


def same_scope(left, right):
    return all(left[key] == right[key] for key in ('scope', 'project_id', 'provider', 'model'))


def relations(db, row, values, accepting=False, versions=True):
    targets = {}
    for identity in set(values['supersedes']+values['conflicts_with']):
        target = db.execute("SELECT * FROM recall_documents WHERE id=? AND kind='note'", (identity,)).fetchone()
        if identity == row['id'] or target is None or not same_scope(row, target):
            raise ValueError('记忆关系必须绑定同一范围中的其他条目。')
        expected = values['related_revisions'].get(identity)
        # Withdrawing never depends on whether a related note changed since; only adopting does.
        if versions and (accepting or expected is not None): check_revision(target, expected)
        targets[identity] = target
    # A supersedes graph must remain acyclic, even for candidate edges.
    pending = list(values['supersedes']); seen = set()
    while pending:
        identity = pending.pop()
        if identity == row['id']: raise ValueError('记忆替代关系不能形成循环。')
        if identity in seen: continue
        seen.add(identity)
        current = targets.get(identity) or db.execute('SELECT supersedes FROM recall_documents WHERE id=?', (identity,)).fetchone()
        if current: pending.extend(json.loads(current['supersedes']))
    return targets


def validate_origin(db, row):
    from long_memory import human_chat_clause, human_message_clause
    from native_tools import SECRET_PATTERN
    # User-managed notes may be independent of a conversation. Automated ones
    # must retain their actual origin and cannot promote a delegated source.
    row = dict(row)
    if row.get('managed_by', 'user') == 'user': return
    if row.get('managed_by') not in ('auto', 'model'): raise ValueError('记忆来源类型无效。')
    refs = json.loads(row.get('source_refs', '[]'))
    if not isinstance(refs, list) or any(not isinstance(ref, dict) for ref in refs):
        raise ValueError('自动记忆来源格式无效。')
    if row['chat_id']:
        chat = db.execute('SELECT c.* FROM chats c WHERE c.id=?'+human_chat_clause(db), (row['chat_id'],)).fetchone()
        if chat is None or chat['archived']: raise ValueError('自动记忆来源不可用或不是人工对话。')
    if row['message_id'] and not any(ref.get('message_id') == row['message_id'] for ref in refs):
        refs = [*refs, {'message_id': row['message_id']}]
    # Several quotes can point at one long message. Check every quote but fetch,
    # hash and redact the underlying message only once, without retaining all bodies.
    grouped = {}
    for ref in refs:
        message_id = ref.get('message_id')
        if not isinstance(message_id, str): raise ValueError('自动记忆来源格式无效。')
        grouped.setdefault(message_id, []).append(ref)
    human_filter = human_chat_clause(db)+human_message_clause(db) if grouped else ''
    for message_id, group in grouped.items():
        source = db.execute('SELECT m.*,c.project_id FROM messages m JOIN chats c ON c.id=m.chat_id '
            'WHERE m.id=? AND c.archived=0'+human_filter, (message_id,)).fetchone()
        if (source is None or source['status'] != 'complete'
                or (row['scope'] == 'model' and any(source[key] != row[key] for key in ('project_id','provider','model')))):
            raise ValueError('自动记忆来源已变化，不能直接接受。')
        digest = source_hash(source['content']) if any(ref.get('sha256') for ref in group) else None
        visible = SECRET_PATTERN.sub('[疑似凭据已隐藏]', source['content']) if any(ref.get('quote') for ref in group) else ''
        for ref in group:
            if (source['chat_id'] != ref.get('chat_id',row['chat_id'])
                    or (ref.get('time') and source['updated_at'] != ref['time'])
                    or (ref.get('sha256') and digest != ref['sha256'])
                    or (ref.get('quote') and ref['quote'] not in visible)):
                raise ValueError('自动记忆来源已变化，不能直接接受。')


def activation_checks(db, row, values):
    targets = relations(db, row, values, accepting=True)
    stamp = now()
    if any(values[key] and values[key] <= stamp for key in ('valid_until', 'review_after')):
        raise ValueError('记忆已过有效期或复核时间，请先纠正元数据。')
    validate_origin(db, row)
    supersedes = set(values['supersedes'])
    for identity in values['supersedes']:
        if (targets[identity]['lifecycle_status'] in ('superseded', 'retracted')
                and targets[identity]['superseded_by'] != row['id']):
            raise ValueError('拟替代条目已失效，请重新核对关系。')
    for identity in values['conflicts_with']:
        if identity not in supersedes and targets[identity]['lifecycle_status'] == 'active' and not targets[identity]['archived']:
            raise ValueError('存在未解决的活动记忆冲突。')
    for other in db.execute("SELECT * FROM recall_documents WHERE kind='note' AND id!=?", (row['id'],)):
        if not same_scope(row, other): continue
        if row['id'] in json.loads(other['supersedes']) and other['lifecycle_status'] != 'retracted':
            raise ValueError('此条目已有替代者，不能恢复旧事实。')
        if (values['subject'] and other['subject'] == values['subject'] and other['lifecycle_status'] == 'active'
                and not other['archived'] and other['content'] != row['content'] and other['id'] not in supersedes):
            raise ValueError('同主题已有不同的活动条目，请明确替代或核对冲突。')
    return targets


def _apply(db, row, action, data, actor='user', label='管理操作', note=''):
    """Validate, then apply one lifecycle change inside the caller's transaction; returns the new row.
    Every check runs before the first write, so a ValueError leaves the note untouched."""
    identity, state = row['id'], row['lifecycle_status']
    targets = {}
    if action in ('accept', 'restore'):
        if action == 'accept' and state not in ('candidate', 'stale'): raise ValueError('只能接受候选或待复核记忆。')
        if action == 'restore':
            if state == 'superseded':
                # Undo a replacement (automatic or manual) once the replacing note has been withdrawn.
                by = db.execute('SELECT lifecycle_status FROM recall_documents WHERE id=?', (row['superseded_by'],)).fetchone()
                if by is not None and by['lifecycle_status'] != 'retracted':
                    raise ValueError('替代它的条目仍在使用；先撤回那一条，再恢复这一条。')
            elif state != 'retracted' or row['previous_status'] == 'superseded':
                raise ValueError('此条目不能直接恢复。')
        target_state = 'candidate' if action == 'restore' and row['previous_status'] == 'candidate' else 'active'
        if target_state == 'active': targets = activation_checks(db, row, data)
        else: relations(db, row, data)
    elif action == 'mark_stale':
        if state not in ('active', 'candidate'): raise ValueError('此状态不能标记待复核。')
        target_state = 'stale'; relations(db, row, data)
    else:
        if state == 'retracted': raise ValueError('条目已撤回。')
        target_state = 'retracted'; relations(db, row, data, versions=False)
    snapshot(db, row, label+'前：'+action, actor)
    for old_id in data['supersedes'] if target_state == 'active' else []:
        old = targets[old_id]
        # Restoring this replacement preserves its existing historical
        # edges; it must not reapply a prior substitution or bump its target.
        if old['superseded_by']==identity and old['lifecycle_status'] in ('superseded','retracted'):continue
        snapshot(db, old, '被替代：'+identity, actor)
        db.execute("UPDATE recall_documents SET lifecycle_status='superseded',previous_status=?,superseded_by=?,archived=1,revision=revision+1,updated_at=? WHERE id=?",
                   (old['lifecycle_status'],identity,now(),old_id))
        data['related_revisions'][old_id]=old['revision']+1
        snapshot(db, db.execute('SELECT * FROM recall_documents WHERE id=?',(old_id,)).fetchone(), '替代完成：'+identity, actor)
    write_metadata(db, identity, data)
    db.execute('UPDATE recall_documents SET lifecycle_status=?,previous_status=?,archived=?,revision=revision+1,updated_at=?'
               +(",superseded_by=''" if state == 'superseded' else '')+' WHERE id=?',
               (target_state,state,int(target_state=='retracted'),now(),identity))
    final_row=db.execute('SELECT * FROM recall_documents WHERE id=?',(identity,)).fetchone()
    snapshot(db, final_row, label+'完成：'+action+('；'+note if note else ''), actor)
    return final_row


def transition(memory, project_id, provider, model, identity, action, expected_revision, values=None, actor='user'):
    if not isinstance(action,str) or action not in ('accept', 'retract', 'mark_stale', 'restore'): raise ValueError('记忆管理操作无效。')
    memory._context(project_id, provider, model)
    where, args = memory._scope(project_id, provider, model)
    with memory.store._connection() as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute("SELECT d.* FROM recall_documents d WHERE d.id=? AND d.kind='note' AND "+where, [identity,*args]).fetchone()
        if row is None: raise ValueError('未找到当前范围内的记忆。')
        check_revision(row, expected_revision)
        final_row = _apply(db, row, action, metadata(values, row), actor)
        result=memory._public(final_row,True,db=db)
    return result


# Unless shared notes require confirmation, notes written by a model or the background job
# take effect without a user click:
# settle() runs the same checks as the panel's 「采用」. A note that fails them (e.g. it conflicts with
# another active note on the same subject) stays a candidate; after AUTO_SETTLE_HOURS settle_backlog()
# adopts it if the checks pass by then and otherwise withdraws it. Every step is a revision with
# actor 'auto'/'model'; withdrawn notes are restorable, and a replaced note can be restored once its
# replacement is withdrawn.
AUTOMATED = ('auto', 'model')
AUTO_SETTLE_HOURS = 72
CONFIRM_REASON = '等待用户在「跨会话记忆 → 暂缓生效」中采用或撤回。'


def requires_confirmation(memory, row):
    """Use the current policy, including for notes already pending when the switch changed."""
    return (row['scope'] in ('global', 'project')
            and memory_settings.read(memory.store.data_dir)['confirm_shared_notes'])


def _automated_candidate(db, identity):
    row = db.execute("SELECT * FROM recall_documents WHERE id=? AND kind='note'", (identity,)).fetchone()
    managed = row['managed_by'] if row is not None and 'managed_by' in row.keys() else 'user'
    return row, row is not None and row['lifecycle_status'] == 'candidate' and managed in AUTOMATED


def settle(memory, identity, actor='auto'):
    """Adopt one automated candidate if the usual checks pass. Returns {'id','status','pending_reason'}."""
    try:
        with memory.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row, eligible = _automated_candidate(db, identity)
            if not eligible:
                return {'id': identity, 'status': row['lifecycle_status'] if row is not None else '', 'pending_reason': ''}
            if requires_confirmation(memory, row):
                return {'id': identity, 'status': 'candidate', 'pending_reason': CONFIRM_REASON,
                        'requires_confirmation': True}
            final_row = _apply(db, row, 'accept', metadata(None, row), actor, '自动生效')
            return {'id': identity, 'status': final_row['lifecycle_status'], 'pending_reason': ''}
    except ValueError as exc:
        return {'id': identity, 'status': 'candidate', 'pending_reason': str(exc)}


def _withdraw(memory, identity, reason):
    try:
        with memory.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row, eligible = _automated_candidate(db, identity)
            if not eligible or requires_confirmation(memory, row): return False
            _apply(db, row, 'retract', metadata(None, row), 'auto', '自动撤回',
                   '超过'+str(AUTO_SETTLE_HOURS)+'小时仍未能生效：'+reason[:160])
            return True
    except ValueError:
        return False


def settle_backlog(memory, older_than_hours=AUTO_SETTLE_HOURS, limit=200):
    """Try every automated candidate: adopt it when the checks pass now (this also clears candidates saved
    before automatic settling existed); withdraw one that still fails after the grace period. Newest
    first, so between two clashing notes the newer one wins."""
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=older_than_hours)).isoformat(timespec='microseconds')
    with memory.store._connection() as db:
        if 'managed_by' not in {row['name'] for row in db.execute('PRAGMA table_info(recall_documents)')}:
            return {'adopted': 0, 'withdrawn': 0, 'pending': 0}
        # Held notes must not fill the batch and starve older private candidates.
        confirm = memory_settings.read(memory.store.data_dir)['confirm_shared_notes']
        held = pending_count(db, shared_only=True) if confirm else 0
        rows = db.execute("SELECT id,updated_at FROM recall_documents WHERE kind='note' AND lifecycle_status='candidate'"
                          " AND managed_by IN ('auto','model') AND (?=0 OR scope='model')"
                          " ORDER BY updated_at DESC LIMIT ?", (confirm, limit)).fetchall()
    result = {'adopted': 0, 'withdrawn': 0, 'pending': held}
    for row in rows:
        settled = settle(memory, row['id'])
        if settled['status'] == 'active':
            result['adopted'] += 1
        elif settled['status'] == 'candidate' and settled['pending_reason']:
            if (not settled.get('requires_confirmation') and row['updated_at'] <= cutoff
                    and _withdraw(memory, row['id'], settled['pending_reason'])):
                result['withdrawn'] += 1
            else:
                result['pending'] += 1
    return result


def pending_count(db, *, shared_only=False):
    """Automated candidates waiting for validation or manual confirmation, across all projects."""
    if 'managed_by' not in {row['name'] for row in db.execute('PRAGMA table_info(recall_documents)')}: return 0
    return db.execute("SELECT count(*) FROM recall_documents WHERE kind='note' AND lifecycle_status='candidate'"
                      " AND managed_by IN ('auto','model') AND (?=0 OR scope IN ('project','global'))",
                      (shared_only,)).fetchone()[0]
