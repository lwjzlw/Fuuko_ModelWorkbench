"""Explicit user metadata only; no project file reads or model read authorization."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import PureWindowsPath
import re
import sqlite3
import uuid

STATES = ('triage', 'active', 'waiting', 'blocked', 'done')
FIELDS = {'title', 'kind', 'workstream', 'state', 'next_action', 'waiting_on', 'result', 'archived'}
TEXT_LIMITS = {'title': 200, 'kind': 80, 'workstream': 100, 'next_action': 4000, 'waiting_on': 2000, 'result': 16000}


class OrganizationError(ValueError):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.status = code, status


def now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')


def identity(value):
    if not isinstance(value, str) or re.fullmatch('[0-9a-f]{32}', value) is None:
        raise OrganizationError('arguments', '记录 ID 无效。')
    return value


def text(value, name, maximum, empty=True):
    if not isinstance(value, str) or (maximum is not None and len(value) > maximum) or '\x00' in value or (not empty and not value.strip()):
        raise OrganizationError('arguments', name + '类型或长度无效。')
    return value.strip()


def keys(body, allowed, required=()):
    if not isinstance(body, dict) or set(body) - set(allowed) or set(required) - set(body):
        raise OrganizationError('arguments', '请求字段未知或缺少必填字段。')


def boolean(value, name):
    if type(value) is not bool:
        raise OrganizationError('arguments', name + '必须是布尔值。')
    return value


def pagination(limit, offset):
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or not 0 <= offset <= 1000000:
        raise OrganizationError('arguments', '分页参数无效（limit 1–100，offset 0–1000000）。')


def evidence_path(value):
    value = text(value, '证据路径', 2000, False).replace('\\', '/')
    parts = value.split('/')
    forbidden = {'.ssh', '.aws', '.azure', '.kube', '.gnupg', '.private', 'credentials', 'secrets', 'gcloud', '.codex', '.kimi', '.kimi-code'}
    files = {'auth.json', 'credentials.json', 'credentials.toml', '.npmrc', '.pypirc', 'id_rsa', 'id_ed25519', 'id_ecdsa'}
    if (PureWindowsPath(value).drive or value.startswith('/') or ':' in value
            or any(p in ('', '.', '..') or p != p.rstrip(' .') for p in parts)
            or any(ord(c) < 32 for c in value) or any(c in value for c in '*?<>|')
            or any(p.lower() in forbidden or p.lower() in files or p.lower().startswith('.env')
                   or p.lower().endswith(('.dpapi', '.pem', '.key', '.pfx', '.p12', '.kdbx')) for p in parts)):
        raise OrganizationError('arguments', '证据须为项目相对路径，不能越界或指向凭据。')
    return value


class OrganizationStore:
    def __init__(self, store):
        self.store = store
        with self.connection() as db:
            # executescript ends the connection's implicit transaction. Hold the
            # new write lock through the column inspection and ALTER below.
            db.executescript('''
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS organization_items (
                    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
                    title TEXT NOT NULL, kind TEXT NOT NULL, workstream TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('triage','active','waiting','blocked','done')),
                    next_action TEXT NOT NULL, waiting_on TEXT NOT NULL, result TEXT NOT NULL,
                    archived INTEGER NOT NULL CHECK(archived IN (0,1)), revision INTEGER NOT NULL,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    CHECK(state != 'done' OR length(trim(result)) > 0));
                CREATE INDEX IF NOT EXISTS organization_project_state ON organization_items(project_id,archived,state,updated_at);
                CREATE TABLE IF NOT EXISTS organization_chats (
                    chat_id TEXT PRIMARY KEY REFERENCES chats(id), item_id TEXT NOT NULL REFERENCES organization_items(id),
                    is_primary INTEGER NOT NULL CHECK(is_primary IN (0,1)), linked_at TEXT NOT NULL);
                CREATE UNIQUE INDEX IF NOT EXISTS organization_primary ON organization_chats(item_id) WHERE is_primary=1;
                CREATE TABLE IF NOT EXISTS organization_evidence (
                    id TEXT PRIMARY KEY, item_id TEXT NOT NULL REFERENCES organization_items(id),
                    title TEXT NOT NULL, path TEXT NOT NULL, kind TEXT NOT NULL, verification TEXT NOT NULL, note TEXT NOT NULL,
                    chat_id TEXT NOT NULL, message_id TEXT NOT NULL, run_id TEXT NOT NULL,
                    deleted INTEGER NOT NULL CHECK(deleted IN (0,1)), created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS organization_events (
                    id TEXT PRIMARY KEY, item_id TEXT NOT NULL REFERENCES organization_items(id), operation TEXT NOT NULL,
                    actor TEXT NOT NULL, before_json TEXT NOT NULL, after_json TEXT NOT NULL, revision INTEGER NOT NULL,
                    undoes_event_id TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(item_id,revision));
            ''')
            if db.execute('PRAGMA user_version').fetchone()[0] < 10:
                db.execute('PRAGMA user_version=10')
            if 'source_message_id' not in {r['name'] for r in db.execute('PRAGMA table_info(organization_events)')}:
                db.execute("ALTER TABLE organization_events ADD COLUMN source_message_id TEXT NOT NULL DEFAULT ''")

    @contextmanager
    def connection(self, write=False):
        db = None
        try:
            db = sqlite3.connect(self.store.db_path, timeout=10)
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('PRAGMA busy_timeout=10000')
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            with db:
                yield db
        except sqlite3.Error as error:
            raise OrganizationError('storage_unavailable', '整理数据操作失败，未报告为成功。', 503) from error
        finally:
            if db is not None:
                db.close()

    @staticmethod
    def project(db, project_id):
        if db.execute('SELECT 1 FROM projects WHERE id=?', (identity(project_id),)).fetchone() is None:
            raise OrganizationError('not_found', '项目不存在。', 404)

    @staticmethod
    def row(db, item_id):
        row = db.execute('SELECT * FROM organization_items WHERE id=?', (identity(item_id),)).fetchone()
        if row is None:
            raise OrganizationError('not_found', '工作项不存在。', 404)
        return dict(row)

    def checked(self, db, item_id, revision):
        row = self.row(db, item_id)
        if type(revision) is not int or revision < 1:
            raise OrganizationError('arguments', 'revision 须为正整数。')
        if row['revision'] != revision:
            raise OrganizationError('revision', '工作项已变更，请刷新后重试。', 409)
        return row

    @staticmethod
    def validate_fields(fields, previous=None):
        keys(fields, FIELDS)
        result = dict(previous or {})
        for key, value in fields.items():
            if key in TEXT_LIMITS:
                value = text(value, key, TEXT_LIMITS[key], key != 'title')
            elif key == 'archived':
                value = boolean(value, key)
            elif key == 'state' and (not isinstance(value, str) or value not in STATES):
                raise OrganizationError('arguments', '工作项状态无效。')
            result[key] = value
        if result.get('state') == 'done' and not result.get('result', '').strip():
            raise OrganizationError('arguments', '完成工作项必须填写结果；执行完成不等于验收。')
        return result

    def snapshot(self, db, item_id):
        return {'item': self.row(db, item_id),
                'chats': [dict(r) for r in db.execute('SELECT * FROM organization_chats WHERE item_id=? ORDER BY chat_id', (item_id,))],
                'evidence': [dict(r) for r in db.execute('SELECT * FROM organization_evidence WHERE item_id=? ORDER BY id', (item_id,))]}

    def event(self, db, item_id, operation, before, undoes='', *, actor='user', source_message_id=''):
        if actor not in ('user', 'assistant', 'system'):
            raise OrganizationError('arguments', '审计 actor 无效。')
        if source_message_id:
            identity(source_message_id)
        after = self.snapshot(db, item_id)
        db.execute('''INSERT INTO organization_events
                   (id,item_id,operation,actor,before_json,after_json,revision,undoes_event_id,created_at,source_message_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?)''',
                   (uuid.uuid4().hex, item_id, operation, actor, json.dumps(before, ensure_ascii=False),
                    json.dumps(after, ensure_ascii=False), after['item']['revision'], undoes, now(), source_message_id))

    @staticmethod
    def bump(db, item_id):
        db.execute('UPDATE organization_items SET revision=revision+1,updated_at=? WHERE id=?', (now(), item_id))

    @staticmethod
    def public_item(db, row):
        item = dict(row)
        item['archived'] = bool(item['archived'])
        item['project_name'] = db.execute('SELECT name FROM projects WHERE id=?', (item['project_id'],)).fetchone()[0]
        item['chat_count'] = db.execute('SELECT count(*) FROM organization_chats WHERE item_id=?', (item['id'],)).fetchone()[0]
        item['evidence_count'] = db.execute('SELECT count(*) FROM organization_evidence WHERE item_id=? AND deleted=0', (item['id'],)).fetchone()[0]
        primary = db.execute('SELECT chat_id FROM organization_chats WHERE item_id=? AND is_primary=1', (item['id'],)).fetchone()
        item['primary_chat_id'] = primary[0] if primary else None
        item['evidence_status'] = 'registered' if item['evidence_count'] else 'not_registered'
        item['evidence_label'] = '已登记证据（不等于验收）' if item['evidence_count'] else '未登记证据'
        return item

    def create(self, body):
        keys(body, FIELDS | {'project_id'}, {'project_id', 'title'})
        fields = self.validate_fields({k: v for k, v in body.items() if k in FIELDS},
            {'kind': 'task', 'workstream': '', 'state': 'triage', 'next_action': '', 'waiting_on': '', 'result': '', 'archived': False})
        with self.connection(True) as db:
            self.project(db, body['project_id'])
            item_id, stamp = uuid.uuid4().hex, now()
            item = {'id': item_id, 'project_id': body['project_id'], **fields, 'revision': 1, 'created_at': stamp, 'updated_at': stamp}
            db.execute('INSERT INTO organization_items (' + ','.join(item) + ') VALUES (' + ','.join('?' for _ in item) + ')', tuple(item.values()))
            self.event(db, item_id, 'create', None)
            return self.public_item(db, item)

    def update(self, body):
        keys(body, FIELDS | {'id', 'revision'}, {'id', 'revision'})
        changes = {k: v for k, v in body.items() if k in FIELDS}
        if not changes:
            raise OrganizationError('arguments', '未提供变更字段。')
        with self.connection(True) as db:
            old = self.checked(db, body['id'], body['revision'])
            values = self.validate_fields(changes, old)
            before = self.snapshot(db, old['id'])
            db.execute('UPDATE organization_items SET ' + ','.join(k+'=?' for k in changes) + ' WHERE id=?', (*[values[k] for k in changes], old['id']))
            self.bump(db, old['id'])
            self.event(db, old['id'], 'update', before)
            return self.public_item(db, self.row(db, old['id']))

    def chat(self, body):
        keys(body, {'id', 'revision', 'chat_id', 'primary', 'remove'}, {'id', 'revision', 'chat_id'})
        primary, remove = boolean(body.get('primary', False), 'primary'), boolean(body.get('remove', False), 'remove')
        if remove and primary:
            raise OrganizationError('arguments', '移除不能同时指定主会话。')
        with self.connection(True) as db:
            item = self.checked(db, body['id'], body['revision'])
            chat_id = identity(body['chat_id'])
            chat = db.execute('SELECT * FROM chats WHERE id=?', (chat_id,)).fetchone()
            if chat is None or chat['origin'] != 'human' or chat['project_id'] != item['project_id']:
                raise OrganizationError('arguments', '只能关联同项目 human 会话。')
            existing = db.execute('SELECT * FROM organization_chats WHERE chat_id=?', (chat_id,)).fetchone()
            if existing and existing['item_id'] != item['id']:
                raise OrganizationError('chat_assigned', '该会话已归属其他工作项，请先从原工作项移除。', 409)
            if remove and not existing:
                raise OrganizationError('arguments', '该会话尚未关联。')
            before = self.snapshot(db, item['id'])
            if remove:
                db.execute('DELETE FROM organization_chats WHERE chat_id=?', (chat_id,))
            else:
                if primary:
                    db.execute('UPDATE organization_chats SET is_primary=0 WHERE item_id=?', (item['id'],))
                if existing:
                    if 'primary' in body:
                        db.execute('UPDATE organization_chats SET is_primary=? WHERE chat_id=?', (int(primary), chat_id))
                else:
                    db.execute('INSERT INTO organization_chats VALUES (?,?,?,?)', (chat_id, item['id'], int(primary), now()))
            self.bump(db, item['id'])
            self.event(db, item['id'], 'chat_remove' if remove else 'chat_link', before)
            return self.public_item(db, self.row(db, item['id']))

    def evidence(self, body):
        fields = {'title', 'path', 'kind', 'verification', 'note', 'chat_id', 'message_id', 'run_id'}
        keys(body, fields | {'id', 'revision', 'evidence_id', 'remove'}, {'id', 'revision'})
        remove = boolean(body.get('remove', False), 'remove')
        with self.connection(True) as db:
            item = self.checked(db, body['id'], body['revision'])
            previous = None
            if 'evidence_id' in body:
                previous = db.execute('SELECT * FROM organization_evidence WHERE id=? AND item_id=? AND deleted=0', (identity(body['evidence_id']), item['id'])).fetchone()
                if previous is None:
                    raise OrganizationError('not_found', '证据引用不存在。', 404)
            if remove and (previous is None or set(body) & fields):
                raise OrganizationError('arguments', '删除引用须提供 evidence_id，且不能同时改字段。')
            values = dict(previous) if previous else {'id': uuid.uuid4().hex, 'item_id': item['id'], 'kind': 'evidence', 'verification': 'unverified', 'note': '', 'chat_id': '', 'message_id': '', 'run_id': '', 'deleted': 0, 'created_at': now()}
            values.update({k: v for k, v in body.items() if k in fields})
            if not remove:
                values['title'] = text(values.get('title'), '证据标题', 200, False)
                values['path'] = evidence_path(values.get('path'))
                if not isinstance(values['kind'], str) or values['kind'] not in ('evidence', 'artifact', 'run') or not isinstance(values['verification'], str) or values['verification'] not in ('unverified', 'verified', 'failed'):
                    raise OrganizationError('arguments', '证据类型或验证状态无效。')
                values['note'] = text(values['note'], '证据备注', 4000)
                for key in ('chat_id', 'message_id', 'run_id'):
                    if not isinstance(values[key], str):
                        raise OrganizationError('arguments', key + '须为 ID 或空字符串。')
                    if values[key]:
                        identity(values[key])
                if values['chat_id'] and not db.execute('SELECT 1 FROM organization_chats WHERE chat_id=? AND item_id=?', (values['chat_id'], item['id'])).fetchone():
                    raise OrganizationError('arguments', '证据会话须关联到当前工作项。')
                if values['message_id']:
                    message = db.execute('SELECT m.chat_id FROM messages m JOIN organization_chats c ON c.chat_id=m.chat_id WHERE m.id=? AND c.item_id=?', (values['message_id'], item['id'])).fetchone()
                    if message is None or (values['chat_id'] and values['chat_id'] != message['chat_id']):
                        raise OrganizationError('arguments', '证据消息须属于当前工作项的关联会话。')
                    values['chat_id'] = message['chat_id']
            before = self.snapshot(db, item['id'])
            values.update(deleted=int(remove), updated_at=now())
            if previous:
                update = {k: v for k, v in values.items() if k not in ('id', 'item_id', 'created_at')}
                db.execute('UPDATE organization_evidence SET '+','.join(k+'=?' for k in update)+' WHERE id=?', (*update.values(), values['id']))
            else:
                db.execute('INSERT INTO organization_evidence ('+','.join(values)+') VALUES ('+','.join('?' for _ in values)+')', tuple(values.values()))
            self.bump(db, item['id'])
            self.event(db, item['id'], 'evidence_remove' if remove else 'evidence_save', before)
            return self.public_item(db, self.row(db, item['id']))

    def undo(self, body):
        keys(body, {'id', 'revision', 'event_id'}, {'id', 'revision', 'event_id'})
        with self.connection(True) as db:
            item = self.checked(db, body['id'], body['revision'])
            event = db.execute('SELECT * FROM organization_events WHERE id=? AND item_id=?', (identity(body['event_id']), item['id'])).fetchone()
            if event is None:
                raise OrganizationError('not_found', '审计事件不存在。', 404)
            if event['revision'] != item['revision'] or event['operation'] == 'create':
                raise OrganizationError('revision', '只能撤销当前最新变更，不能覆盖后续变更或撤销创建。', 409)
            target = json.loads(event['before_json'])
            for chat in target['chats']:
                current = db.execute('SELECT item_id FROM organization_chats WHERE chat_id=?', (chat['chat_id'],)).fetchone()
                if current and current['item_id'] != item['id']:
                    raise OrganizationError('chat_assigned', '原会话已归属其他工作项，不能覆盖其后续归属。', 409)
            before = self.snapshot(db, item['id'])
            fields = {k: target['item'][k] for k in FIELDS}
            fields['archived'] = bool(fields['archived'])
            self.validate_fields(fields)
            db.execute('UPDATE organization_items SET '+','.join(k+'=?' for k in fields)+' WHERE id=?', (*fields.values(), item['id']))
            db.execute('DELETE FROM organization_chats WHERE item_id=?', (item['id'],))
            for chat in target['chats']:
                db.execute('INSERT INTO organization_chats VALUES (?,?,?,?)', tuple(chat[k] for k in ('chat_id', 'item_id', 'is_primary', 'linked_at')))
            db.execute('UPDATE organization_evidence SET deleted=1,updated_at=? WHERE item_id=?', (now(), item['id']))
            for reference in target['evidence']:
                values = {k: v for k, v in reference.items() if k != 'id'}
                db.execute('UPDATE organization_evidence SET '+','.join(k+'=?' for k in values)+' WHERE id=?', (*values.values(), reference['id']))
            self.bump(db, item['id'])
            self.event(db, item['id'], 'undo', before, event['id'])
            return self.public_item(db, self.row(db, item['id']))

    def for_chat(self, chat_id):
        """Read metadata for this human chat only; never follow delegation links."""
        with self.connection() as db:
            chat = db.execute('SELECT project_id,origin FROM chats WHERE id=?', (identity(chat_id),)).fetchone()
            if chat is None:
                raise OrganizationError('not_found', '会话不存在。', 404)
            if chat['origin'] != 'human':
                return {'item': None}
            row = db.execute('''SELECT i.* FROM organization_items i
                JOIN organization_chats l ON l.item_id=i.id
                WHERE l.chat_id=? AND i.project_id=?''', (chat_id, chat['project_id'])).fetchone()
            return {'item': self.public_item(db, row) if row is not None else None}

    def list(self, *, project_id=None, state=None, archived=False, query='', limit=50, offset=0):
        pagination(limit, offset)
        boolean(archived, 'archived')
        if state is not None and (not isinstance(state, str) or state not in STATES):
            raise OrganizationError('arguments', '状态筛选无效。')
        query = text(query, '搜索', 200).lower()
        with self.connection() as db:
            if project_id is not None:
                self.project(db, project_id)
            where, args = ['i.archived=?'], [int(archived)]
            for key, value in (('project_id', project_id), ('state', state)):
                if value is not None:
                    where.append('i.'+key+'=?'); args.append(value)
            if query:
                where.append("instr(lower(i.title||' '||i.kind||' '||i.workstream||' '||i.next_action||' '||i.waiting_on||' '||i.result||' '||p.name),?)>0")
                args.append(query)
            rows = db.execute('SELECT i.* FROM organization_items i JOIN projects p ON p.id=i.project_id WHERE '+ ' AND '.join(where)+' ORDER BY i.updated_at DESC,i.id LIMIT ? OFFSET ?', (*args, limit+1, offset)).fetchall()
            return {'items': [self.public_item(db, row) for row in rows[:limit]], 'next_offset': offset+limit if len(rows)>limit else None}

    def unclassified(self, *, project_id=None, query='', limit=50, offset=0):
        pagination(limit, offset)
        query = text(query, '搜索', 200).lower()
        with self.connection() as db:
            if project_id is not None:
                self.project(db, project_id)
            rows = db.execute('''SELECT c.*,p.name AS project_name FROM chats c JOIN projects p ON p.id=c.project_id
                LEFT JOIN organization_chats l ON l.chat_id=c.id WHERE c.origin='human' AND l.chat_id IS NULL
                AND (? IS NULL OR c.project_id=?) AND (?='' OR instr(lower(c.title||' '||p.name),?)>0)
                ORDER BY c.updated_at DESC,c.id LIMIT ? OFFSET ?''', (project_id, project_id, query, query, limit+1, offset)).fetchall()
            chats = []
            for row in rows[:limit]:
                chat = dict(row); chat['archived'] = bool(chat['archived'])
                chat['legacy_attribution'] = self.store._attribution(db, chat['id'])
                chat['link'] = {'project_id': chat['project_id'], 'chat_id': chat['id']}
                chats.append(chat)
            return {'chats': chats, 'next_offset': offset+limit if len(rows)>limit else None}

    @staticmethod
    def delegation_projection(service, chats, *, max_chats=100, max_items=200):
        if service is None:
            return {'available': False, 'items': [], 'error': {'code': 'delegations_unavailable', 'message': '委派服务不可用。'}, 'truncated': False}
        items, seen = [], set()
        try:
            truncated = len(chats) > max_chats
            for chat in chats[:max_chats]:
                for record in service.list_for_chat(chat['id']):
                    if record['id'] in seen:
                        continue
                    seen.add(record['id'])
                    if len(items) >= max_items:
                        truncated = True
                        continue
                    items.append({**record, 'organization_chat_id': chat['id'], 'work_item_id': chat.get('work_item_id'), 'read_only': True})
            return {'available': True, 'items': items, 'error': None, 'truncated': truncated}
        except Exception:
            return {'available': False, 'items': [], 'error': {'code': 'delegations_unavailable', 'message': '委派查询失败，未将失败伪装为空记录。'}, 'truncated': False}

    def detail(self, item_id, delegations=None):
        with self.connection() as db:
            item = self.public_item(db, self.row(db, item_id))
            chats = []
            for row in db.execute('''SELECT c.*,l.is_primary,l.linked_at FROM organization_chats l JOIN chats c ON c.id=l.chat_id
                    WHERE l.item_id=? ORDER BY l.is_primary DESC,l.linked_at,c.id''', (item_id,)):
                chat = dict(row)
                chat['archived'], chat['primary'] = bool(chat['archived']), bool(chat.pop('is_primary'))
                chat['chat_id'], chat['work_item_id'] = chat['id'], item_id
                chat['legacy_attribution'] = self.store._attribution(db, chat['id'])
                chat['link'] = {'project_id': chat['project_id'], 'chat_id': chat['id']}
                chats.append(chat)
            evidence = [{**dict(r), 'deleted': bool(r['deleted'])} for r in db.execute('SELECT * FROM organization_evidence WHERE item_id=? ORDER BY created_at,id', (item_id,))]
            history = []
            for row in db.execute('SELECT * FROM organization_events WHERE item_id=? ORDER BY revision DESC', (item_id,)):
                event = dict(row)
                event['before'], event['after'] = json.loads(event.pop('before_json')), json.loads(event.pop('after_json'))
                event['can_undo'] = event['revision'] == item['revision'] and event['operation'] != 'create'
                history.append(event)
        return {'item': item, 'chats': chats, 'evidence': evidence, 'history': history, 'delegations': self.delegation_projection(delegations, chats)}

    def summary(self, project_id=None, delegations=None):
        with self.connection() as db:
            if project_id is not None:
                self.project(db, project_id)
            projects, totals = [], {state: 0 for state in STATES}
            archived_count, unclassified_count = 0, 0
            for row in db.execute('SELECT * FROM projects WHERE (? IS NULL OR id=?) ORDER BY created_at,id', (project_id, project_id)):
                project = dict(row); project['archived'] = bool(project['archived'])
                counts = {state: 0 for state in STATES}
                for group in db.execute('SELECT state,count(*) AS n FROM organization_items WHERE project_id=? AND archived=0 GROUP BY state', (project['id'],)):
                    counts[group['state']] = group['n']; totals[group['state']] += group['n']
                archived = db.execute('SELECT count(*) FROM organization_items WHERE project_id=? AND archived=1', (project['id'],)).fetchone()[0]
                unclassified = db.execute("SELECT count(*) FROM chats c LEFT JOIN organization_chats l ON l.chat_id=c.id WHERE c.project_id=? AND c.origin='human' AND l.chat_id IS NULL", (project['id'],)).fetchone()[0]
                project.update(state_counts=counts, archived_count=archived, unclassified_count=unclassified)
                archived_count += archived; unclassified_count += unclassified
                projects.append(project)
            chats = [dict(r) for r in db.execute("""SELECT c.id,l.item_id AS work_item_id FROM chats c LEFT JOIN organization_chats l ON l.chat_id=c.id
                WHERE c.origin='human' AND (? IS NULL OR c.project_id=?) ORDER BY c.updated_at DESC,c.id LIMIT 101""", (project_id, project_id))]
        return {'project_id': project_id, 'projects': projects, 'state_counts': totals, 'archived_count': archived_count,
                'unclassified_count': unclassified_count, 'recent': self.list(project_id=project_id, limit=20),
                'unclassified': self.unclassified(project_id=project_id, limit=20),
                'delegations': self.delegation_projection(delegations, chats),
                'saved_views': {'storage': 'frontend_local', 'server_supported': False}}


def http_get(app, path, raw_query):
    from urllib.parse import parse_qs
    q = parse_qs(raw_query, keep_blank_values=True, max_num_fields=20)
    if any(len(values) != 1 for values in q.values()):
        raise OrganizationError('arguments', '查询参数不能重复。')
    q = {key: values[0] for key, values in q.items()}
    organization = app.store.organization
    if path == '/api/work-item/for-chat':
        keys(q, {'chat_id'}, {'chat_id'})
        return organization.for_chat(q['chat_id'])
    if path == '/api/work-item':
        keys(q, {'id'}, {'id'})
        return organization.detail(q['id'], app.delegations)
    if path == '/api/organization':
        keys(q, {'project_id'})
        return organization.summary(q.get('project_id') or None, app.delegations)
    allowed = {'project_id', 'q', 'limit', 'offset'}
    if path == '/api/work-items':
        allowed |= {'state', 'archived'}
    keys(q, allowed)
    try:
        limit, offset = int(q.get('limit', '50')), int(q.get('offset', '0'))
    except ValueError:
        raise OrganizationError('arguments', '分页参数须为整数。') from None
    args = dict(project_id=q.get('project_id') or None, query=q.get('q', ''), limit=limit, offset=offset)
    if path == '/api/work-items/unclassified':
        return organization.unclassified(**args)
    if q.get('archived', 'false') not in ('true', 'false'):
        raise OrganizationError('arguments', 'archived 须为 true 或 false。')
    return organization.list(**args, state=q.get('state') or None, archived=q.get('archived') == 'true')


def http_post(app, path, body, raw_query=''):
    if raw_query:
        raise OrganizationError('arguments', '此写入接口不接受查询参数。')
    method = {'/api/work-items': 'create', '/api/work-item/update': 'update', '/api/work-item/chat': 'chat',
              '/api/work-item/evidence': 'evidence', '/api/work-item/undo': 'undo'}[path]
    return {'item': getattr(app.store.organization, method)(body)}
