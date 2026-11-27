"""Work graph: what is being worked on, independent of projects and chats.

Nodes form one tree that grows from work content. Assistants file each closeout and plan under a
content path such as "工作台/界面/工作地图"; missing nodes along the path are created. The user can
create, rename, move, merge and accept nodes. Projects and chats are provenance only (where a piece
of work happened), never the grouping - work often starts in the wrong project or before one exists.

Contributions without a resolvable node stay "待归入" (unfiled) until the user or a later closeout
files them. Only the user marks a node done.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import uuid

from organization_store import OrganizationError, identity, keys, now, text

STATES = ('open', 'active', 'waiting', 'blocked', 'done')
STEP_STATES = ('pending', 'active', 'done', 'blocked')
MAX_DEPTH, MAX_STEPS, MAX_SEGMENT = 6, 40, 100
INBOX_DAYS, UNFILED_DAYS = 45, 21
PATH_SPLIT = re.compile(r'\s*[/／>›»]\s*')
FIELDS = {'title', 'note', 'state', 'next_action', 'waiting_on', 'result', 'archived'}
LIMITS = {'title': MAX_SEGMENT, 'note': 2000, 'next_action': 4000, 'waiting_on': 2000, 'result': 16000}
PIN_LIMIT = 100000  # world px; a dragged node keeps its offset from its parent within this range


def title_key(value):
    return re.sub(r'\s+', ' ', value).strip().rstrip('。.!！').lower()


def split_path(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 600:
        raise OrganizationError('arguments', 'work_path 须为非空文本，如“工作台/界面/工作地图”。')
    parts = [re.sub(r'\s+', ' ', part).strip() for part in PATH_SPLIT.split(value.strip())]
    parts = [part for part in parts if part]
    if not parts or len(parts) > MAX_DEPTH or any(len(part) > MAX_SEGMENT or any(ord(c) < 32 for c in part) for part in parts):
        raise OrganizationError('arguments', f'work_path 最多 {MAX_DEPTH} 层，每层 1–{MAX_SEGMENT} 字。')
    return parts


def ensure_schema(db):
    db.execute('''CREATE TABLE IF NOT EXISTS work_nodes (
        id TEXT PRIMARY KEY, parent_id TEXT REFERENCES work_nodes(id),
        title TEXT NOT NULL, title_key TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
        state TEXT NOT NULL DEFAULT 'open' CHECK(state IN ('open','active','waiting','blocked','done')),
        next_action TEXT NOT NULL DEFAULT '', waiting_on TEXT NOT NULL DEFAULT '', result TEXT NOT NULL DEFAULT '',
        archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1)), position INTEGER NOT NULL DEFAULT 0,
        origin TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        CHECK(state != 'done' OR length(trim(result)) > 0))''')
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS work_nodes_name ON work_nodes(coalesce(parent_id,''), title_key) WHERE archived=0")
    db.execute('''CREATE TABLE IF NOT EXISTS work_links (
        id TEXT PRIMARY KEY, node_id TEXT NOT NULL REFERENCES work_nodes(id),
        kind TEXT NOT NULL CHECK(kind IN ('closeout','chat')), ref_id TEXT NOT NULL,
        project_id TEXT NOT NULL DEFAULT '', chat_id TEXT NOT NULL DEFAULT '',
        origin TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(kind, ref_id))''')
    db.execute('CREATE INDEX IF NOT EXISTS work_links_node ON work_links(node_id, created_at)')
    db.execute('''CREATE TABLE IF NOT EXISTS work_steps (
        id TEXT PRIMARY KEY, node_id TEXT NOT NULL REFERENCES work_nodes(id), position INTEGER NOT NULL,
        title TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('pending','active','done','blocked')), updated_at TEXT NOT NULL)''')
    db.execute('CREATE INDEX IF NOT EXISTS work_steps_node ON work_steps(node_id, position)')
    db.execute('''CREATE TABLE IF NOT EXISTS work_events (
        id TEXT PRIMARY KEY, node_id TEXT NOT NULL, operation TEXT NOT NULL, actor TEXT NOT NULL,
        before_json TEXT NOT NULL, created_at TEXT NOT NULL)''')
    # Where the user dragged a node on the map: an offset from its parent's position (world px).
    # Pure presentation: no revision bump, so it never conflicts with assistants updating the node.
    db.execute('''CREATE TABLE IF NOT EXISTS work_layout (
        node_id TEXT PRIMARY KEY REFERENCES work_nodes(id), dx REAL NOT NULL, dy REAL NOT NULL, updated_at TEXT NOT NULL)''')


def _closeouts_exist(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_closeouts'").fetchone() is not None


def _payload(row):
    try:
        return json.loads(row['payload'])
    except (ValueError, TypeError):
        return {}


def _pending(payload):
    return [p for p in payload.get('pending', []) if isinstance(p, str) and p.strip()]


def _contribution(row, chat_titles, project_names):
    payload = _payload(row)
    return {'id': row['id'], 'chat_id': row['chat_id'], 'chat_title': chat_titles.get(row['chat_id'], ''),
            'project_id': row['project_id'], 'project_name': project_names.get(row['project_id'], ''),
            'category': row['category'], 'created_at': row['created_at'], 'provider': row['provider'], 'model': row['model'],
            'summary': payload.get('summary', ''), 'pending': payload.get('pending', []), 'next_action': payload.get('next_action', ''),
            'changes': len(payload.get('changes', [])),
            'checks': [{'status': c.get('status'), 'summary': c.get('summary', '')} for c in payload.get('checks', []) if isinstance(c, dict)]}


class WorkGraph:
    def __init__(self, store):
        self.store, self.org = store, store.organization
        with self.org.connection(True) as db:
            ensure_schema(db)

    # ------------------------------------------------------------------ primitives (inside a transaction)
    @staticmethod
    def _node(db, node_id):
        row = db.execute('SELECT * FROM work_nodes WHERE id=?', (identity(node_id),)).fetchone()
        if row is None:
            raise OrganizationError('not_found', '工作节点不存在。', 404)
        return dict(row)

    def _checked(self, db, node_id, revision):
        row = self._node(db, node_id)
        if revision is not None and (type(revision) is not int or row['revision'] != revision):
            raise OrganizationError('revision', '工作节点已变更，请刷新后重试。', 409)
        return row

    @staticmethod
    def _event(db, row, operation, actor):
        db.execute('INSERT INTO work_events VALUES (?,?,?,?,?,?)', (uuid.uuid4().hex, row['id'], operation, actor,
                                                                   json.dumps(row, ensure_ascii=False), now()))

    @staticmethod
    def _touch(db, node_id):
        db.execute('UPDATE work_nodes SET revision=revision+1, updated_at=? WHERE id=?', (now(), node_id))

    def _create(self, db, parent_id, title, origin):
        title = text(title, '工作节点名称', MAX_SEGMENT, False)
        if parent_id:
            self._node(db, parent_id)
        key = title_key(title)
        existing = db.execute("SELECT * FROM work_nodes WHERE coalesce(parent_id,'')=? AND title_key=? AND archived=0",
                              (parent_id or '', key)).fetchone()
        if existing is not None:
            return dict(existing)
        position = db.execute("SELECT coalesce(max(position),0)+1 FROM work_nodes WHERE coalesce(parent_id,'')=?", (parent_id or '',)).fetchone()[0]
        stamp = now()
        row = {'id': uuid.uuid4().hex, 'parent_id': parent_id, 'title': title, 'title_key': key, 'note': '', 'state': 'open',
               'next_action': '', 'waiting_on': '', 'result': '', 'archived': 0, 'position': position, 'origin': origin,
               'revision': 1, 'created_at': stamp, 'updated_at': stamp}
        db.execute('INSERT INTO work_nodes (' + ','.join(row) + ') VALUES (' + ','.join('?' for _ in row) + ')', tuple(row.values()))
        return row

    def resolve(self, db, path, *, create=True, origin='assistant'):
        """Walk (and grow) the tree along a content path; returns the leaf node."""
        parent = None
        for part in split_path(path):
            row = db.execute("SELECT * FROM work_nodes WHERE coalesce(parent_id,'')=? AND title_key=? AND archived=0",
                             (parent['id'] if parent else '', title_key(part))).fetchone()
            if row is None:
                if not create:
                    return None
                row = self._create(db, parent['id'] if parent else None, part, origin)
            parent = dict(row)
        return parent

    @staticmethod
    def path_of(db, node_id):
        parts, seen = [], set()
        while node_id and node_id not in seen:
            seen.add(node_id)
            row = db.execute('SELECT parent_id,title FROM work_nodes WHERE id=?', (node_id,)).fetchone()
            if row is None:
                break
            parts.append(row['title'])
            node_id = row['parent_id']
        return list(reversed(parts))

    @staticmethod
    def chat_node(db, chat_id):
        """The node a chat is working on: its explicit link, else the node of its latest filed closeout."""
        row = db.execute("SELECT node_id FROM work_links WHERE kind='chat' AND ref_id=?", (chat_id,)).fetchone()
        if row is None:
            row = db.execute("SELECT node_id FROM work_links WHERE kind='closeout' AND chat_id=? ORDER BY created_at DESC LIMIT 1", (chat_id,)).fetchone()
        if row is None:
            return None
        node = db.execute('SELECT id,archived FROM work_nodes WHERE id=?', (row['node_id'],)).fetchone()
        return node['id'] if node is not None and not node['archived'] else None

    @staticmethod
    def _link(db, node_id, kind, ref_id, project_id, chat_id, origin):
        db.execute('''INSERT INTO work_links (id,node_id,kind,ref_id,project_id,chat_id,origin,created_at) VALUES (?,?,?,?,?,?,?,?)
                      ON CONFLICT(kind,ref_id) DO UPDATE SET node_id=excluded.node_id, origin=excluded.origin, created_at=excluded.created_at''',
                   (uuid.uuid4().hex, node_id, kind, ref_id, project_id or '', chat_id or '', origin, now()))

    @staticmethod
    def _latest_closeout(db, node_id):
        if not _closeouts_exist(db):
            return None
        return db.execute('''SELECT t.id, t.payload FROM work_links l JOIN task_closeouts t ON t.id=l.ref_id
            WHERE l.kind='closeout' AND l.node_id=? ORDER BY t.created_at DESC LIMIT 1''', (node_id,)).fetchone()

    def _writeback(self, db, node, payload):
        """Newest contribution → next step / waiting / state. Never marks done; reopens a done node."""
        pending = _pending(payload)
        values = {'waiting_on': '；'.join(pending)[:2000], 'state': 'waiting' if pending else 'active'}
        if (payload.get('next_action') or '').strip():
            values['next_action'] = payload['next_action'].strip()[:4000]
        if node['state'] == 'done':
            values['result'] = node['result']  # keep the accepted result as history; state reopens
        self._event(db, node, 'closeout', 'assistant')
        db.execute('UPDATE work_nodes SET ' + ','.join(k + '=?' for k in values) + ' WHERE id=?', (*values.values(), node['id']))
        self._touch(db, node['id'])

    def _take_back(self, db, node_id, moved):
        """The closeout a node showed moved to another node: the waiting / next step / state it wrote here follow the
        node's newest remaining closeout again (none left: cleared, state back to open, or active with a plan).
        Fields changed since that closeout, and done or removed nodes, stay as they are."""
        node = self._node(db, node_id)
        if node['archived'] or node['state'] == 'done':
            return
        pending, values = _pending(moved), {}
        rows = [_payload(r) for r in db.execute('''SELECT t.payload FROM work_links l JOIN task_closeouts t ON t.id=l.ref_id
            WHERE l.kind='closeout' AND l.node_id=? ORDER BY t.created_at DESC''', (node_id,))]
        if node['waiting_on'] == '；'.join(pending)[:2000] and node['state'] == ('waiting' if pending else 'active'):
            if rows:
                rest = _pending(rows[0])
                values.update(waiting_on='；'.join(rest)[:2000], state='waiting' if rest else 'active')
            else:
                planned = db.execute('SELECT 1 FROM work_steps WHERE node_id=?', (node_id,)).fetchone()
                values.update(waiting_on='', state='active' if planned else 'open')
        wrote = (moved.get('next_action') or '').strip()[:4000]
        if wrote and node['next_action'] == wrote:
            values['next_action'] = next((p['next_action'].strip()[:4000] for p in rows
                                          if isinstance(p.get('next_action'), str) and p['next_action'].strip()), '')
        values = {k: v for k, v in values.items() if node[k] != v}
        if values:
            self._event(db, node, 'refile', 'user')
            db.execute('UPDATE work_nodes SET ' + ','.join(k + '=?' for k in values) + ' WHERE id=?', (*values.values(), node_id))
            self._touch(db, node_id)

    # ------------------------------------------------------------------ assistant entry points
    def file_closeout(self, closeout_id, project_id, chat_id, payload, work_path=None, work_node=None):
        """Attach a just-recorded closeout to a node by content; returns the node path (or None = unfiled)."""
        with self.org.connection(True) as db:
            if work_node:
                node, origin = self._node(db, work_node), 'assistant'
            elif work_path:
                node, origin = self.resolve(db, work_path), 'assistant'
            else:
                current = self.chat_node(db, chat_id)
                node, origin = (self._node(db, current), 'fallback') if current else (None, '')
            if node is None:
                return None
            self._link(db, node['id'], 'closeout', closeout_id, project_id, chat_id, origin)
            if work_node or work_path:
                self._link(db, node['id'], 'chat', chat_id, project_id, chat_id, 'assistant')
            self._writeback(db, self._node(db, node['id']), payload)
            return {'id': node['id'], 'path': self.path_of(db, node['id']), 'filed_by': origin}

    def focus_chat(self, project_id, chat_id, work_path=None, work_node=None, actor='assistant'):
        """Declare what a chat is working on (its default node for later closeouts and plans)."""
        with self.org.connection(True) as db:
            node = self._node(db, work_node) if work_node else self.resolve(db, work_path, origin=actor)
            self._link(db, node['id'], 'chat', chat_id, project_id, chat_id, actor)
            return {'id': node['id'], 'path': self.path_of(db, node['id'])}

    def inherit_chat(self, source_chat_id, chat_id, project_id):
        """A continuation (接续) carries on its source chat's work: it starts on the source's node, so its chip shows at
        once and closeouts without a path file there, until its assistant names another work_path. Nothing to inherit,
        or the chat already has a node of its own: no change."""
        with self.org.connection(True) as db:
            node_id = self.chat_node(db, source_chat_id)
            if node_id is None or db.execute("SELECT 1 FROM work_links WHERE kind='chat' AND ref_id=?", (chat_id,)).fetchone():
                return None
            self._link(db, node_id, 'chat', chat_id, project_id, chat_id, 'continue')
            return {'id': node_id, 'path': self.path_of(db, node_id)}

    def set_plan_for_chat(self, project_id, chat_id, steps, work_path=None, work_node=None):
        with self.org.connection(True) as db:
            if work_node or work_path:
                node = self._node(db, work_node) if work_node else self.resolve(db, work_path)
                self._link(db, node['id'], 'chat', chat_id, project_id, chat_id, 'assistant')
            else:
                current = self.chat_node(db, chat_id)
                if not current:
                    raise OrganizationError('arguments', '计划需要 work_path（这项工作在工作树中的位置，如“工作台/界面/工作地图”）。')
                node = self._node(db, current)
            self._plan(db, node, steps, 'assistant')
            return {'id': node['id'], 'path': self.path_of(db, node['id']), 'steps': len(steps)}

    def known_paths(self, limit=40):
        """Recently active node paths, so assistants reuse names instead of growing near-duplicates."""
        with self.org.connection() as db:
            rows = db.execute('''SELECT n.id, max(n.updated_at, coalesce(max(l.created_at), '')) AS active FROM work_nodes n
                LEFT JOIN work_links l ON l.node_id=n.id WHERE n.archived=0 GROUP BY n.id ORDER BY active DESC LIMIT ?''', (limit,)).fetchall()
            return ['/'.join(self.path_of(db, r['id'])) for r in rows]

    def chat_summary(self, chat_id):
        with self.org.connection() as db:
            current = self.chat_node(db, chat_id)
            return {'id': current, 'path': self.path_of(db, current)} if current else None

    # ------------------------------------------------------------------ plan / user edits
    @staticmethod
    def _clean_steps(steps):
        if not isinstance(steps, list) or len(steps) > MAX_STEPS:
            raise OrganizationError('arguments', f'计划最多 {MAX_STEPS} 步。')
        clean = []
        for step in steps:
            if not isinstance(step, dict) or set(step) - {'title', 'status'} or 'title' not in step:
                raise OrganizationError('arguments', '每一步须为 {title, status}。')
            status = step.get('status', 'pending')
            if status not in STEP_STATES:
                raise OrganizationError('arguments', '步骤状态须为 pending/active/done/blocked。')
            clean.append((text(step['title'], '步骤', 200, False), status))
        return clean

    def _plan(self, db, node, steps, actor):
        clean = self._clean_steps(steps)
        self._event(db, node, 'plan', actor)
        db.execute('DELETE FROM work_steps WHERE node_id=?', (node['id'],))
        stamp = now()
        for position, (title, status) in enumerate(clean):
            db.execute('INSERT INTO work_steps VALUES (?,?,?,?,?,?)', (uuid.uuid4().hex, node['id'], position, title, status, stamp))
        if clean and node['state'] == 'open':
            db.execute("UPDATE work_nodes SET state='active' WHERE id=?", (node['id'],))
        self._touch(db, node['id'])

    def create(self, body):
        keys(body, {'parent_id', 'title', 'path'})
        with self.org.connection(True) as db:
            if 'path' in body:
                if 'title' in body or 'parent_id' in body:
                    raise OrganizationError('arguments', 'path 与 parent_id/title 二选一。')
                node = self.resolve(db, body['path'], origin='user')
            else:
                if 'title' not in body:
                    raise OrganizationError('arguments', '需要 title。')
                node = self._create(db, body.get('parent_id') or None, body['title'], 'user')
            return {'node': self._public(db, self._node(db, node['id']))}

    def update(self, body):
        keys(body, FIELDS | {'id', 'revision'}, {'id', 'revision'})
        changes = {k: v for k, v in body.items() if k in FIELDS}
        if not changes:
            raise OrganizationError('arguments', '未提供变更字段。')
        with self.org.connection(True) as db:
            row = self._checked(db, body['id'], body['revision'])
            values = {}
            for key, value in changes.items():
                if key == 'archived':
                    if type(value) is not bool:
                        raise OrganizationError('arguments', 'archived 必须是布尔值。')
                    values[key] = int(value)
                elif key == 'state':
                    if value not in STATES:
                        raise OrganizationError('arguments', '状态无效。')
                    values[key] = value
                else:
                    values[key] = text(value, key, LIMITS[key], key != 'title')
            if 'title' in values:
                values['title_key'] = title_key(values['title'])
                clash = db.execute("SELECT 1 FROM work_nodes WHERE coalesce(parent_id,'')=? AND title_key=? AND archived=0 AND id<>?",
                                   (row['parent_id'] or '', values['title_key'], row['id'])).fetchone()
                if clash:
                    raise OrganizationError('conflict', '同一位置已有同名节点；可用“合并到”。', 409)
            if values.get('archived') == 0 and row['archived']:
                # Bringing a removed node back: the name must still be free at its place.
                if db.execute("SELECT 1 FROM work_nodes WHERE coalesce(parent_id,'')=? AND title_key=? AND archived=0 AND id<>?",
                              (row['parent_id'] or '', values.get('title_key', row['title_key']), row['id'])).fetchone():
                    raise OrganizationError('conflict', '原位置已有同名的工作，不能恢复；可先把那一项改名或合并。', 409)
            if values.get('state') == 'done' and not (values.get('result') or row['result']).strip():
                raise OrganizationError('arguments', '完成需要填写结果；也可以用“验收通过”。')
            self._event(db, row, 'update', 'user')
            db.execute('UPDATE work_nodes SET ' + ','.join(k + '=?' for k in values) + ' WHERE id=?', (*values.values(), row['id']))
            self._touch(db, row['id'])
            return {'node': self._public(db, self._node(db, row['id']))}

    def move(self, body):
        keys(body, {'id', 'revision', 'parent_id'}, {'id', 'revision', 'parent_id'})
        with self.org.connection(True) as db:
            row = self._checked(db, body['id'], body['revision'])
            parent = body['parent_id'] or None
            cursor = parent
            while cursor:
                if cursor == row['id']:
                    raise OrganizationError('arguments', '不能移到自己或自己的下级。')
                cursor = self._node(db, cursor)['parent_id']
            if db.execute("SELECT 1 FROM work_nodes WHERE coalesce(parent_id,'')=? AND title_key=? AND archived=0 AND id<>?",
                          (parent or '', row['title_key'], row['id'])).fetchone():
                raise OrganizationError('conflict', '目标位置已有同名节点；可用“合并到”。', 409)
            self._event(db, row, 'move', 'user')
            db.execute('UPDATE work_nodes SET parent_id=? WHERE id=?', (parent, row['id']))
            db.execute('DELETE FROM work_layout WHERE node_id=?', (row['id'],))  # new parent: placed automatically
            self._touch(db, row['id'])
            return {'node': self._public(db, self._node(db, row['id']))}

    def merge(self, body):
        """Move children, contributions, chats and steps of `id` into `into`, then archive `id`."""
        keys(body, {'id', 'revision', 'into'}, {'id', 'revision', 'into'})
        with self.org.connection(True) as db:
            row = self._checked(db, body['id'], body['revision'])
            target = self._node(db, body['into'])
            cursor = target['id']
            while cursor:
                if cursor == row['id']:
                    raise OrganizationError('arguments', '不能合并到自己的下级。')
                cursor = self._node(db, cursor)['parent_id']
            self._merge(db, row, target)
            return {'node': self._public(db, self._node(db, target['id']))}

    def _merge(self, db, row, target):
        self._event(db, row, 'merge', 'user')
        shown = self._latest_closeout(db, target['id'])
        for child in db.execute('SELECT * FROM work_nodes WHERE parent_id=? AND archived=0', (row['id'],)).fetchall():
            twin = db.execute('SELECT * FROM work_nodes WHERE parent_id=? AND title_key=? AND archived=0', (target['id'], child['title_key'])).fetchone()
            if twin:
                self._merge(db, dict(child), dict(twin))  # same-named children merge too
            else:
                db.execute('UPDATE work_nodes SET parent_id=? WHERE id=?', (target['id'], child['id']))
        db.execute('UPDATE work_links SET node_id=? WHERE node_id=?', (target['id'], row['id']))
        if not db.execute('SELECT 1 FROM work_steps WHERE node_id=?', (target['id'],)).fetchone():
            db.execute('UPDATE work_steps SET node_id=? WHERE node_id=?', (target['id'], row['id']))
        db.execute('UPDATE work_nodes SET archived=1 WHERE id=?', (row['id'],))
        db.execute('DELETE FROM work_layout WHERE node_id=?', (row['id'],))
        self._touch(db, row['id']); self._touch(db, target['id'])
        # Newer work merged in: the target's waiting / next step / state follow it (an accepted target stays done).
        latest = self._latest_closeout(db, target['id'])
        if latest is not None and (shown is None or latest['id'] != shown['id']):
            merged = self._node(db, target['id'])
            if merged['state'] != 'done':
                self._writeback(db, merged, _payload(latest))

    def pin(self, body):
        """Keep a dragged node (and its subtree) at an offset from its parent; {"clear": true} restores auto layout."""
        keys(body, {'id', 'dx', 'dy', 'clear'}, {'id'})
        with self.org.connection(True) as db:
            row = self._node(db, body['id'])
            if row['archived']:
                raise OrganizationError('not_found', '工作节点不存在。', 404)
            if body.get('clear') is True:
                db.execute('DELETE FROM work_layout WHERE node_id=?', (row['id'],))
                return {'node_id': row['id'], 'pin': None}
            values = []
            for name in ('dx', 'dy'):
                value = body.get(name)
                if type(value) not in (int, float) or value != value or abs(value) > PIN_LIMIT:
                    raise OrganizationError('arguments', f'{name} 须为 ±{PIN_LIMIT} 以内的数。')
                values.append(round(float(value), 1))
            db.execute('INSERT INTO work_layout(node_id,dx,dy,updated_at) VALUES (?,?,?,?) '
                       'ON CONFLICT(node_id) DO UPDATE SET dx=excluded.dx, dy=excluded.dy, updated_at=excluded.updated_at',
                       (row['id'], values[0], values[1], now()))
            return {'node_id': row['id'], 'pin': {'dx': values[0], 'dy': values[1]}}

    def remove(self, body):
        """Delete (archive) a node. Default: it goes together with everything below it, and comes back the same way.
        keep_children: its children first move up to its parent (no fragments left at the top level), then only it goes."""
        keys(body, {'id', 'revision', 'keep_children'}, {'id', 'revision'})
        if body.get('keep_children') not in (None, True, False):
            raise OrganizationError('arguments', 'keep_children 必须是布尔值。')
        with self.org.connection(True) as db:
            row = self._checked(db, body['id'], body['revision'])
            if row['archived']:
                raise OrganizationError('arguments', '这项工作已经删除。')
            children = db.execute('SELECT * FROM work_nodes WHERE parent_id=? AND archived=0 ORDER BY position', (row['id'],)).fetchall()
            moved = []
            if body.get('keep_children') and children:
                for child in children:
                    if db.execute("SELECT 1 FROM work_nodes WHERE coalesce(parent_id,'')=? AND title_key=? AND archived=0 AND id NOT IN (?,?)",
                                  (row['parent_id'] or '', child['title_key'], child['id'], row['id'])).fetchone():
                        raise OrganizationError('conflict', '上一层已有同名的「' + child['title'] + '」，下级不能直接上移；可先改名或合并。', 409)
            self._event(db, row, 'remove', 'user')
            db.execute('UPDATE work_nodes SET archived=1 WHERE id=?', (row['id'],))
            db.execute('DELETE FROM work_layout WHERE node_id=?', (row['id'],))
            self._touch(db, row['id'])
            if body.get('keep_children'):
                position = db.execute("SELECT coalesce(max(position),0) FROM work_nodes WHERE coalesce(parent_id,'')=?",
                                      (row['parent_id'] or '',)).fetchone()[0]
                for child in children:
                    position += 1
                    self._event(db, dict(child), 'move', 'user')
                    db.execute('UPDATE work_nodes SET parent_id=?, position=? WHERE id=?', (row['parent_id'], position, child['id']))
                    db.execute('DELETE FROM work_layout WHERE node_id=?', (child['id'],))
                    self._touch(db, child['id'])
                    moved.append(child['id'])
            hidden = 0 if moved else self._count_below(db, row['id'])
            return {'node': self._public(db, self._node(db, row['id'])), 'moved_children': moved, 'removed_below': hidden}

    def restore(self, body):
        """Bring a removed node back at its place (with what was below it). ``children``: nodes that moved up when it
        was removed alone; they go back under it."""
        keys(body, {'id', 'revision', 'children'}, {'id', 'revision'})
        children = body.get('children') or []
        if not isinstance(children, list) or len(children) > 500 or any(not isinstance(c, str) for c in children):
            raise OrganizationError('arguments', 'children 须为节点 ID 列表。')
        with self.org.connection(True) as db:
            row = self._checked(db, body['id'], body['revision'])
            if not row['archived']:
                return {'node': self._public(db, row), 'moved_back': []}
            if row['parent_id'] and self._node(db, row['parent_id'])['archived']:
                raise OrganizationError('arguments', '它的上一层也已删除；请先恢复上一层。')
            if db.execute("SELECT 1 FROM work_nodes WHERE coalesce(parent_id,'')=? AND title_key=? AND archived=0 AND id<>?",
                          (row['parent_id'] or '', row['title_key'], row['id'])).fetchone():
                raise OrganizationError('conflict', '原位置已有同名的工作，不能恢复；可先把那一项改名或合并。', 409)
            self._event(db, row, 'restore', 'user')
            db.execute('UPDATE work_nodes SET archived=0 WHERE id=?', (row['id'],))
            self._touch(db, row['id'])
            back = []
            for child_id in children:
                child = db.execute('SELECT * FROM work_nodes WHERE id=?', (child_id,)).fetchone()
                # Only children still where the removal put them; anything moved since stays where it is now.
                if child is None or child['archived'] or child['parent_id'] != row['parent_id']:
                    continue
                if db.execute("SELECT 1 FROM work_nodes WHERE parent_id=? AND title_key=? AND archived=0 AND id<>?",
                              (row['id'], child['title_key'], child['id'])).fetchone():
                    continue
                self._event(db, dict(child), 'move', 'user')
                db.execute('UPDATE work_nodes SET parent_id=? WHERE id=?', (row['id'], child['id']))
                self._touch(db, child['id'])
                back.append(child['id'])
            return {'node': self._public(db, self._node(db, row['id'])), 'moved_back': back}

    @staticmethod
    def _count_below(db, node_id):
        return db.execute("""WITH RECURSIVE sub(id) AS (
                SELECT id FROM work_nodes WHERE parent_id=? AND archived=0
                UNION ALL SELECT w.id FROM work_nodes w JOIN sub ON w.parent_id=sub.id WHERE w.archived=0)
            SELECT count(*) FROM sub""", (node_id,)).fetchone()[0]

    def removed(self, limit=40):
        """Nodes the user removed (archived), newest first; update(archived=false) brings one back.

        Not listed: nodes merged into another (their content lives on in the target) and nodes whose
        parent is removed too (restoring the parent brings them back with it)."""
        with self.org.connection() as db:
            rows = db.execute("""SELECT n.* FROM work_nodes n LEFT JOIN work_nodes p ON p.id=n.parent_id
                WHERE n.archived=1 AND (n.parent_id IS NULL OR p.archived=0)
                AND NOT EXISTS (SELECT 1 FROM work_events e WHERE e.node_id=n.id AND e.operation='merge')
                ORDER BY n.updated_at DESC LIMIT ?""", (limit,)).fetchall()
            nodes = []
            for row in rows:
                below = self._count_below(db, row['id'])
                nodes.append({'id': row['id'], 'title': row['title'], 'revision': row['revision'],
                              'removed_at': row['updated_at'], 'path': self.path_of(db, row['id']), 'descendants': below})
            return {'nodes': nodes}

    def unpin_all(self, body):
        """Every dragged node goes back to automatic placement."""
        keys(body, set())
        with self.org.connection(True) as db:
            cleared = db.execute('DELETE FROM work_layout').rowcount
        return {'cleared': cleared}

    def accept(self, body):
        keys(body, {'id', 'revision', 'result'}, {'id', 'revision'})
        with self.org.connection(True) as db:
            row = self._checked(db, body['id'], body['revision'])
            result = text(body.get('result', ''), '结果', 16000)
            if not result:
                latest = db.execute('''SELECT t.payload FROM work_links l JOIN task_closeouts t ON t.id=l.ref_id
                    WHERE l.kind='closeout' AND l.node_id=? ORDER BY t.created_at DESC LIMIT 1''', (row['id'],)).fetchone() if _closeouts_exist(db) else None
                result = (_payload(latest).get('summary') if latest else '') or '用户已验收。'
            self._event(db, row, 'accept', 'user')
            db.execute("UPDATE work_nodes SET state='done', result=?, waiting_on='' WHERE id=?", ('[用户验收] ' + result[:15990], row['id']))
            self._touch(db, row['id'])
            return {'node': self._public(db, self._node(db, row['id']))}

    def reopen(self, body):
        keys(body, {'id', 'revision'}, {'id', 'revision'})
        with self.org.connection(True) as db:
            row = self._checked(db, body['id'], body['revision'])
            self._event(db, row, 'reopen', 'user')
            db.execute("UPDATE work_nodes SET state='active' WHERE id=?", (row['id'],))
            self._touch(db, row['id'])
            return {'node': self._public(db, self._node(db, row['id']))}

    def plan(self, body):
        keys(body, {'id', 'revision', 'steps'}, {'id', 'revision', 'steps'})
        with self.org.connection(True) as db:
            row = self._checked(db, body['id'], body['revision'])
            self._plan(db, row, body['steps'], 'user')
            return {'node': self._public(db, self._node(db, row['id']))}

    def refile(self, body):
        """File (or re-file) a closeout under a node chosen by the user, or a new path."""
        keys(body, {'closeout_id', 'node_id', 'path'}, {'closeout_id'})
        if ('node_id' in body) == ('path' in body):
            raise OrganizationError('arguments', 'node_id 与 path 二选一。')
        with self.org.connection(True) as db:
            if not _closeouts_exist(db):
                raise OrganizationError('not_found', '收尾记录不存在。', 404)
            closeout = db.execute('SELECT * FROM task_closeouts WHERE id=?', (identity(body['closeout_id']),)).fetchone()
            if closeout is None:
                raise OrganizationError('not_found', '收尾记录不存在。', 404)
            node = self._node(db, body['node_id']) if 'node_id' in body else self.resolve(db, body['path'], origin='user')
            before = db.execute("SELECT node_id FROM work_links WHERE kind='closeout' AND ref_id=?", (closeout['id'],)).fetchone()
            source = before['node_id'] if before is not None and before['node_id'] != node['id'] else None
            shown = self._latest_closeout(db, source) if source else None
            self._link(db, node['id'], 'closeout', closeout['id'], closeout['project_id'], closeout['chat_id'], 'user')
            latest = self._latest_closeout(db, node['id'])
            if latest is not None and latest['id'] == closeout['id']:
                self._writeback(db, self._node(db, node['id']), _payload(closeout))
            if shown is not None and shown['id'] == closeout['id']:
                self._take_back(db, source, _payload(closeout))  # the old node showed this record: back to its own newest
            return {'node': self._public(db, self._node(db, node['id']))}

    def link_chat(self, body):
        keys(body, {'chat_id', 'node_id'}, {'chat_id', 'node_id'})
        with self.org.connection(True) as db:
            chat = db.execute('SELECT id,project_id FROM chats WHERE id=?', (identity(body['chat_id']),)).fetchone()
            if chat is None:
                raise OrganizationError('not_found', '会话不存在。', 404)
            node = self._node(db, body['node_id'])
            self._link(db, node['id'], 'chat', chat['id'], chat['project_id'], chat['id'], 'user')
            return {'node': self._public(db, node)}

    # ------------------------------------------------------------------ reads
    @staticmethod
    def _public(db, row):
        node = {k: row[k] for k in ('id', 'parent_id', 'title', 'note', 'state', 'next_action', 'waiting_on', 'result',
                                    'position', 'origin', 'revision', 'created_at', 'updated_at')}
        node['archived'] = bool(row['archived'])
        return node

    def graph(self, project_id=None):
        with self.org.connection() as db:
            names = {r['id']: r['name'] for r in db.execute('SELECT id,name FROM projects')}
            titles = {r['id']: r['title'] for r in db.execute('SELECT id,title FROM chats')}
            rows = _under_active([dict(r) for r in db.execute('SELECT * FROM work_nodes WHERE archived=0 ORDER BY position, created_at')])
            nodes = {r['id']: self._public(db, r) for r in rows}
            for node in nodes.values():
                node.update(steps=[], contributions=0, chats=[], projects=[], latest=None, activity_at=node['updated_at'], pin=None)
            for pin in db.execute('SELECT node_id, dx, dy FROM work_layout'):
                if pin['node_id'] in nodes:
                    nodes[pin['node_id']]['pin'] = {'dx': pin['dx'], 'dy': pin['dy']}
            for step in db.execute('SELECT * FROM work_steps ORDER BY node_id, position'):
                if step['node_id'] in nodes:
                    nodes[step['node_id']]['steps'].append({'title': step['title'], 'status': step['status']})
            chats = {}
            for link in db.execute('SELECT * FROM work_links ORDER BY created_at'):
                node = nodes.get(link['node_id'])
                if node is None:
                    continue
                node['activity_at'] = max(node['activity_at'], link['created_at'])
                if link['chat_id']:
                    chats.setdefault(node['id'], {})[link['chat_id']] = link['project_id']
                if link['kind'] == 'closeout':
                    node['contributions'] += 1
            if _closeouts_exist(db):
                for row in db.execute('''SELECT t.*, l.node_id FROM work_links l JOIN task_closeouts t ON t.id=l.ref_id
                        WHERE l.kind='closeout' ORDER BY t.created_at'''):
                    node = nodes.get(row['node_id'])
                    if node is not None:
                        node['latest'] = _contribution(row, titles, names)
                        node['activity_at'] = max(node['activity_at'], row['created_at'])
            for node_id, members in chats.items():
                node = nodes[node_id]
                node['chats'] = [{'id': c, 'title': titles.get(c, ''), 'project_id': p, 'project_name': names.get(p, '')} for c, p in members.items()][-8:]
                node['projects'] = sorted({names.get(p, '') for p in members.values() if p})
            for node in nodes.values():
                node['progress'] = {'done': sum(s['status'] == 'done' for s in node['steps']), 'total': len(node['steps'])}
                node['attention'] = self._attention(node)
            unfiled, unfiled_total = self._unfiled(db, titles, names)
        if project_id:
            keep = {n['id'] for n in nodes.values() if project_id in {c['project_id'] for c in n['chats']}}
            for node_id in list(keep):
                parent = nodes[node_id]['parent_id']
                while parent and parent in nodes and parent not in keep:
                    keep.add(parent); parent = nodes[parent]['parent_id']
            nodes = {k: v for k, v in nodes.items() if k in keep}
            unfiled = [u for u in unfiled if u['project_id'] == project_id]
        return {'nodes': list(nodes.values()), 'unfiled': unfiled, 'unfiled_total': unfiled_total,
                'inbox': self._inbox(nodes, unfiled), 'legacy': self._legacy_counts()}

    @staticmethod
    def _attention(node):
        if node['state'] == 'done':
            return None
        latest = node['latest']
        if node['waiting_on'] or node['state'] in ('waiting', 'blocked') or (latest and latest['pending']):
            return 'you'
        if latest and (latest['changes'] or latest['checks']):
            return 'review'
        return None

    def _unfiled(self, db, titles, names, days=UNFILED_DAYS, limit=60):
        if not _closeouts_exist(db):
            return [], 0
        total = db.execute('''SELECT count(*) FROM task_closeouts t LEFT JOIN work_links l ON l.kind='closeout' AND l.ref_id=t.id
            WHERE l.id IS NULL''').fetchone()[0]
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        rows = db.execute('''SELECT t.* FROM task_closeouts t LEFT JOIN work_links l ON l.kind='closeout' AND l.ref_id=t.id
            WHERE l.id IS NULL AND t.created_at>=? ORDER BY t.created_at DESC LIMIT ?''', (cutoff, limit)).fetchall()
        return [_contribution(r, titles, names) for r in rows], total

    @staticmethod
    def _inbox(nodes, unfiled):
        cutoff = (datetime.now(timezone.utc) - timedelta(days=INBOX_DAYS)).isoformat()
        rows = [{'kind': 'node', 'id': n['id'], 'title': n['title'], 'attention': n['attention'], 'revision': n['revision'],
                 'waiting_on': n['waiting_on'], 'next_action': n['next_action'], 'latest': n['latest'], 'activity_at': n['activity_at'],
                 'chat_id': (n['latest'] or {}).get('chat_id') or (n['chats'][-1]['id'] if n['chats'] else None)}
                for n in nodes.values() if n['attention'] and n['activity_at'] >= cutoff]
        rows += [{'kind': 'unfiled', 'id': u['id'], 'title': u['summary'][:80] or '未命名收尾', 'attention': 'file', 'latest': u,
                  'waiting_on': '；'.join(u['pending']), 'next_action': u['next_action'], 'activity_at': u['created_at'], 'chat_id': u['chat_id']}
                 for u in unfiled if u['pending']]
        rows.sort(key=lambda r: r['activity_at'], reverse=True)
        rows.sort(key=lambda r: {'you': 0, 'file': 1, 'review': 2}[r['attention']])
        return rows

    def for_chat(self, chat_id):
        """Compact summary of the node a chat is working on (for the conversation-bar chip)."""
        with self.org.connection() as db:
            node_id = self.chat_node(db, identity(chat_id))
            if not node_id:
                return {'node': None}
            row = self._node(db, node_id)
            node = self._public(db, row)
            node['path'] = self.path_of(db, node_id)
            steps = [s['status'] for s in db.execute('SELECT status FROM work_steps WHERE node_id=?', (node_id,))]
            node['progress'] = {'done': steps.count('done'), 'total': len(steps)}
            latest = db.execute('''SELECT t.* FROM work_links l JOIN task_closeouts t ON t.id=l.ref_id
                WHERE l.kind='closeout' AND l.node_id=? ORDER BY t.created_at DESC LIMIT 1''', (node_id,)).fetchone() if _closeouts_exist(db) else None
            node['latest'] = _contribution(latest, {}, {}) if latest else None
            node['attention'] = self._attention(node)
            return {'node': node}

    def node(self, node_id, limit=30):
        with self.org.connection() as db:
            row = self._node(db, node_id)
            names = {r['id']: r['name'] for r in db.execute('SELECT id,name FROM projects')}
            titles = {r['id']: r['title'] for r in db.execute('SELECT id,title FROM chats')}
            node = self._public(db, row)
            node['path'] = self.path_of(db, row['id'])
            node['steps'] = [{'title': s['title'], 'status': s['status']} for s in db.execute('SELECT * FROM work_steps WHERE node_id=? ORDER BY position', (row['id'],))]
            node['contributions'] = [_contribution(r, titles, names) for r in db.execute('''SELECT t.* FROM work_links l JOIN task_closeouts t ON t.id=l.ref_id
                WHERE l.kind='closeout' AND l.node_id=? ORDER BY t.created_at DESC LIMIT ?''', (row['id'], limit))] if _closeouts_exist(db) else []
            node['children'] = [self._public(db, r) for r in db.execute('SELECT * FROM work_nodes WHERE parent_id=? AND archived=0 ORDER BY position', (row['id'],))]
            return {'node': node}

    # ------------------------------------------------------------------ one-time import of earlier per-project structure
    def _legacy_counts(self):
        with self.org.connection() as db:
            if db.execute('SELECT 1 FROM work_nodes LIMIT 1').fetchone():
                return None
            # WorkTree (created before this class in Store) owns organization_workstreams / organization_steps.
            streams = db.execute('SELECT count(DISTINCT title_key) FROM (SELECT lower(trim(title)) AS title_key FROM organization_workstreams WHERE archived=0)').fetchone()[0]
            items = db.execute(LEGACY_ITEMS.replace('SELECT *', 'SELECT count(*)')).fetchone()[0]
            if not streams and not items:
                return None
            return {'workstreams': streams, 'items': items}

    def import_legacy(self, body=None):
        """Earlier workstreams (merged by title across projects) and organized goals become nodes; their closeouts follow."""
        keys(body or {}, set())
        created = linked = 0
        with self.org.connection(True) as db:
            has_steps = True
            streams = {}
            for row in db.execute('SELECT title FROM organization_workstreams WHERE archived=0 ORDER BY position, created_at').fetchall():
                if title_key(row['title']) not in streams:
                    before = db.execute('SELECT count(*) FROM work_nodes').fetchone()[0]
                    streams[title_key(row['title'])] = self._create(db, None, row['title'], 'import')
                    created += db.execute('SELECT count(*) FROM work_nodes').fetchone()[0] - before
            items = db.execute(LEGACY_ITEMS + ' ORDER BY created_at').fetchall()
            for item in items:
                parent = None
                if item['workstream']:
                    parent = streams.get(title_key(item['workstream'])) or self._create(db, None, item['workstream'], 'import')
                    streams[title_key(item['workstream'])] = parent
                before = db.execute('SELECT count(*) FROM work_nodes').fetchone()[0]
                node = self._create(db, parent['id'] if parent else None, item['title'][:MAX_SEGMENT], 'import')
                created += db.execute('SELECT count(*) FROM work_nodes').fetchone()[0] - before
                values = {'next_action': item['next_action'], 'waiting_on': item['waiting_on']}
                if item['state'] == 'done' and item['result']:
                    values.update(state='done', result=item['result'])
                elif item['state'] in ('active', 'waiting', 'blocked'):
                    values['state'] = item['state']
                db.execute('UPDATE work_nodes SET ' + ','.join(k + '=?' for k in values) + ' WHERE id=?', (*values.values(), node['id']))
                if has_steps and not db.execute('SELECT 1 FROM work_steps WHERE node_id=?', (node['id'],)).fetchone():
                    for step in db.execute('SELECT * FROM organization_steps WHERE item_id=? ORDER BY position', (item['id'],)).fetchall():
                        db.execute('INSERT INTO work_steps VALUES (?,?,?,?,?,?)', (uuid.uuid4().hex, node['id'], step['position'], step['title'], step['status'], now()))
                for chat in db.execute('SELECT chat_id FROM organization_chats WHERE item_id=?', (item['id'],)).fetchall():
                    project = db.execute('SELECT project_id FROM chats WHERE id=?', (chat['chat_id'],)).fetchone()
                    self._link(db, node['id'], 'chat', chat['chat_id'], project['project_id'] if project else '', chat['chat_id'], 'import')
                if _closeouts_exist(db):
                    for closeout in db.execute('SELECT id,project_id,chat_id FROM task_closeouts WHERE item_id=?', (item['id'],)).fetchall():
                        self._link(db, node['id'], 'closeout', closeout['id'], closeout['project_id'], closeout['chat_id'], 'import')
                        linked += 1
        return {'created': created, 'linked': linked}

    def import_status_file(self, body):
        """A project's status/work_items.json: its workstreams and items as content nodes (ids kept in the note)."""
        keys(body, {'project_id'}, {'project_id'})
        with self.org.connection(True) as db:
            project = db.execute('SELECT * FROM projects WHERE id=?', (identity(body['project_id']),)).fetchone()
            if project is None:
                raise OrganizationError('not_found', '项目不存在。', 404)
            try:
                data = json.loads((Path(project['path']) / 'status' / 'work_items.json').read_text(encoding='utf-8'))
                rows = data['work_items'] if isinstance(data, dict) else []
            except (OSError, ValueError, KeyError):
                raise OrganizationError('arguments', '项目没有可读取的 status/work_items.json。') from None
            created = 0
            for item in rows if isinstance(rows, list) else []:
                if not isinstance(item, dict) or not isinstance(item.get('title'), str) or not item['title'].strip():
                    continue
                before = db.execute('SELECT count(*) FROM work_nodes').fetchone()[0]
                stream = item.get('workstream') if isinstance(item.get('workstream'), str) and item['workstream'].strip() else ''
                parent = self._create(db, None, stream.strip()[:MAX_SEGMENT], 'import') if stream else None
                node = self._create(db, parent['id'] if parent else None, item['title'].strip()[:MAX_SEGMENT], 'import')
                if not node['note'] and isinstance(item.get('id'), str):
                    db.execute('UPDATE work_nodes SET note=? WHERE id=?', ((item['id'] + ' · ' + str(item.get('progress') or ''))[:2000], node['id']))
                created += db.execute('SELECT count(*) FROM work_nodes').fetchone()[0] - before
            return {'created': created}


# Earlier goals worth carrying over: the ones someone organized (filed into a workstream or given a plan).
LEGACY_ITEMS = ("SELECT * FROM organization_items WHERE archived=0 AND (workstream<>'' "
                "OR id IN (SELECT item_id FROM organization_steps))")

GET_ROUTES = ('/api/work-graph', '/api/work-node', '/api/work-node/for-chat')
POST_ROUTES = ('/api/work-node', '/api/work-node/update', '/api/work-node/move', '/api/work-node/merge', '/api/work-node/accept',
               '/api/work-node/reopen', '/api/work-node/plan', '/api/work-node/refile', '/api/work-node/chat',
               '/api/work-graph/import', '/api/work-graph/import-status', '/api/work-node/pin', '/api/work-graph/unpin')


def _under_active(rows):
    """Active nodes whose every ancestor is active too: a removed node takes everything below it out of view
    (instead of its children floating up to the top level as loose fragments)."""
    by_id = {row['id']: row for row in rows}
    known = {}

    def visible(node_id, depth=0):
        if node_id not in known:
            row = by_id.get(node_id)
            known[node_id] = row is not None and (row['parent_id'] is None or depth < 64 and visible(row['parent_id'], depth + 1))
        return known[node_id]
    return [row for row in rows if visible(row['id'])]


def http_get(app, path, raw_query):
    from urllib.parse import parse_qs
    q = {k: v[-1] for k, v in parse_qs(raw_query, keep_blank_values=True, max_num_fields=10).items()}
    graph = app.store.work_graph
    if path == '/api/work-graph':
        keys(q, {'project_id'})
        return graph.graph(q.get('project_id') or None)
    if path == '/api/work-node/for-chat':
        keys(q, {'chat_id'}, {'chat_id'})
        return graph.for_chat(q['chat_id'])
    if path == '/api/work-graph/removed':
        keys(q, set())
        return graph.removed()
    keys(q, {'id'}, {'id'})
    return graph.node(q['id'])


def http_post(app, path, body):
    graph = app.store.work_graph
    return {'/api/work-node': graph.create, '/api/work-node/update': graph.update, '/api/work-node/move': graph.move,
            '/api/work-node/merge': graph.merge, '/api/work-node/accept': graph.accept, '/api/work-node/reopen': graph.reopen,
            '/api/work-node/plan': graph.plan, '/api/work-node/refile': graph.refile, '/api/work-node/chat': graph.link_chat,
            '/api/work-graph/import': graph.import_legacy, '/api/work-graph/import-status': graph.import_status_file,
            '/api/work-node/pin': graph.pin, '/api/work-graph/unpin': graph.unpin_all,
            '/api/work-node/remove': graph.remove, '/api/work-node/restore': graph.restore}[path](body)
