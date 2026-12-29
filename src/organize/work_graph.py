"""Work graph: what is being worked on, independent of projects and chats.

Nodes form one tree that grows from work content. Assistants file each closeout and plan under a
content path such as "工作台/界面/工作地图"; missing nodes along the path are created. The user can
create, rename, move, merge and accept nodes. Projects and chats are provenance only (where a piece
of work happened), never the grouping - work often starts in the wrong project or before one exists.

Contributions without a resolvable node stay "待归入" (unfiled) until the user or a later closeout
files them. Only the user marks a node done.
"""
from __future__ import annotations

from contextlib import nullcontext
import json
from pathlib import Path
import re
import uuid

import work_review

from organization_store import OrganizationError, identity, keys, now, text
from session_closeout import CHECK_DETAILS, VersionCheck, followup_preview, pending_lines as _pending, wait_type

STATES = ('open', 'active', 'waiting', 'blocked', 'done')
STEP_STATES = ('pending', 'active', 'done', 'blocked')
PATH_SPLIT = re.compile(r'\s*[/／>›»]\s*')
FIELDS = {'title', 'note', 'state', 'next_action', 'waiting_on', 'result', 'archived'}
PIN_LIMIT = 100000  # world px; a dragged node keeps its offset from its parent within this range


def _source_filter(project_id, source, *, chat=False):
    """The project of the chat follows a move; the closeout keeps its original project.

    Classify evidence by explicit project/chat metadata, never by title, model or age.
    Apply the same predicate to previews, page totals and cursors.
    """
    if source not in (None, 'main', 'auxiliary', 'unlinked') or (source and project_id):
        raise OrganizationError('arguments', '请选择一种工作来源或单个项目。')
    project, conversation = ('c.project_id', 'c.id') if chat else ('t.project_id', 't.chat_id')
    if project_id:
        return project + '=?', [identity(project_id)]
    if not source or source == 'unlinked':
        return ('1' if not source else '0'), []
    helper = f"""({project} IN (SELECT id FROM projects WHERE kind='auxiliary')
        OR {conversation} IN (SELECT id FROM chats WHERE origin='delegation' OR subagent<>''))"""
    return ('NOT ' if source == 'main' else '') + helper, []


def title_key(value):
    return re.sub(r'\s+', ' ', value).strip().rstrip('。.!！').lower()


def split_path(value):
    if not isinstance(value, str) or not value.strip() or '\x00' in value:
        raise OrganizationError('arguments', 'work_path 须为非空文本，如“工作台/界面/工作地图”。')
    parts = [re.sub(r'\s+', ' ', part).strip() for part in PATH_SPLIT.split(value.strip())]
    parts = [part for part in parts if part]
    if not parts or any(any(ord(c) < 32 for c in part) for part in parts):
        raise OrganizationError('arguments', 'work_path 需要有效的工作名称。')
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


def _written_value(actual, expected, old_limit):
    # Older releases kept only the prefix. Recognize it during refile/writeback
    # without applying that storage limit to new records.
    return actual == expected or (len(expected) > old_limit and actual == expected[:old_limit])


def _contribution(row, chat_titles, project_names, *, details=False):
    payload = _payload(row)
    entry = {'id': row['id'], 'chat_id': row['chat_id'], 'chat_title': chat_titles.get(row['chat_id'], ''),
            'project_id': row['project_id'], 'project_name': project_names.get(row['project_id'], ''),
            'category': row['category'], 'created_at': row['created_at'], 'provider': row['provider'], 'model': row['model'],
            'summary': payload.get('summary', ''), 'pending': payload.get('pending', []), 'next_action': payload.get('next_action', ''),
            'waiting_for': payload.get('waiting_for'), 'valid_through': payload.get('valid_through'), 'limitations': payload.get('limitations', []),
            'changes': len(payload.get('changes', [])),
            'checks': [{'status': c.get('status'), 'summary': c.get('summary', '')} for c in payload.get('checks', []) if isinstance(c, dict)]}
    if details:
        entry.update(message_id=row['message_id'], run_id=row['run_id'], item_id=row['item_id'],
                     chat_project_id=row['chat_project_id'], change_list=payload.get('changes', []),
                     backups=payload.get('backups', []), activation=payload.get('activation', ''))
        entry['checks'] = [{k: c[k] for k in CHECK_DETAILS if k in c} for c in payload.get('checks', []) if isinstance(c, dict)]
    return entry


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

    @staticmethod
    def _is_active(db, node_id):
        # A removed subtree archives only its root. Its descendants are just as
        # unavailable as the root, including through an existing chat binding.
        seen = set()
        while node_id:
            if node_id in seen:
                return False
            seen.add(node_id)
            row = db.execute('SELECT parent_id,archived FROM work_nodes WHERE id=?', (node_id,)).fetchone()
            if row is None or row['archived']:
                return False
            node_id = row['parent_id']
        return True

    def _active_node(self, db, node_id):
        row = self._node(db, node_id)
        if row['archived'] or not self._is_active(db, row['parent_id']):
            raise OrganizationError('not_found', '工作节点或其上级已删除。', 404)
        return row

    def _checked(self, db, node_id, revision, *, restoring=False):
        row = self._node(db, node_id)
        if type(revision) is not int or row['revision'] != revision:
            raise OrganizationError('revision', '工作节点已变更，请刷新后重试。', 409)
        if not self._is_active(db, row['parent_id']):
            raise OrganizationError('arguments', '请先恢复已删除的上级工作。')
        if row['archived']:
            if not restoring:
                raise OrganizationError('not_found', '工作节点已删除。', 404)
            if db.execute("SELECT 1 FROM work_events WHERE node_id=? AND operation='merge'", (node_id,)).fetchone():
                raise OrganizationError('conflict', '这项工作已合并，请查看合并目标。', 409)
        return row

    @staticmethod
    def _event(db, row, operation, actor):
        db.execute('INSERT INTO work_events VALUES (?,?,?,?,?,?)', (uuid.uuid4().hex, row['id'], operation, actor,
                                                                   json.dumps(row, ensure_ascii=False), now()))

    @staticmethod
    def _touch(db, node_id):
        db.execute('UPDATE work_nodes SET revision=revision+1, updated_at=? WHERE id=?', (now(), node_id))

    def _create(self, db, parent_id, title, origin):
        title = text(title, '工作节点名称', None, False)
        if parent_id:
            self._active_node(db, parent_id)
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
            # A formally linked sibling can supply an unambiguous work path.
            # Never guess from chat titles, unrelated projects or multiple topics.
            peers = db.execute('''SELECT DISTINCT w.node_id FROM organization_chats mine
                JOIN organization_items i ON i.id=mine.item_id AND i.archived=0
                JOIN organization_chats peer ON peer.item_id=mine.item_id AND peer.chat_id!=mine.chat_id
                JOIN work_links w ON w.kind='chat' AND w.ref_id=peer.chat_id AND w.project_id=i.project_id
                WHERE mine.chat_id=? LIMIT 2''', (chat_id,)).fetchall()
            if len(peers) != 1:
                return None
            row = peers[0]
        return row['node_id'] if WorkGraph._is_active(db, row['node_id']) else None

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

    def _writeback(self, db, node, payload, previous=None):
        """Newest contribution → next step / waiting / state. Never marks done; reopens a done node."""
        pending = '；'.join(_pending(payload))
        carried = '；'.join(_pending(previous or {}))
        # Only replace a wait that came from the preceding contribution. A
        # manual block or waiting reason must survive an unrelated progress report.
        manual = (node['state'] == 'blocked' or
                  (node['waiting_on'] and not _written_value(node['waiting_on'], carried, 2000)) or
                  (node['state'] == 'waiting' and not carried))
        if manual and node['state'] != 'done':
            values = {'waiting_on': node['waiting_on'], 'state': node['state']}
        else:
            values = {'waiting_on': pending, 'state': 'waiting' if pending else 'active'}
        if (payload.get('next_action') or '').strip():
            values['next_action'] = payload['next_action'].strip()
        elif previous and _written_value(node['next_action'], (previous.get('next_action') or '').strip(), 4000):
            # Retire only a carried-over suggestion, never a different user edit.
            values['next_action'] = ''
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
        latest = self._latest_closeout(db, node_id)
        remaining = _payload(latest) if latest else {}
        if _written_value(node['waiting_on'], '；'.join(pending), 2000) and node['state'] == ('waiting' if pending else 'active'):
            if latest:
                rest = _pending(remaining)
                values.update(waiting_on='；'.join(rest), state='waiting' if rest else 'active')
            else:
                planned = db.execute('SELECT 1 FROM work_steps WHERE node_id=?', (node_id,)).fetchone()
                values.update(waiting_on='', state='active' if planned else 'open')
        wrote = (moved.get('next_action') or '').strip()
        if wrote and _written_value(node['next_action'], wrote, 4000):
            # An earlier suggestion can already have been retired by a later closeout.
            values['next_action'] = (remaining.get('next_action') or '').strip()
        values = {k: v for k, v in values.items() if node[k] != v}
        if values:
            self._event(db, node, 'refile', 'user')
            db.execute('UPDATE work_nodes SET ' + ','.join(k + '=?' for k in values) + ' WHERE id=?', (*values.values(), node_id))
            self._touch(db, node_id)

    # ------------------------------------------------------------------ assistant entry points
    def file_closeout(self, closeout_id, project_id, chat_id, payload, work_path=None, work_node=None, *, db=None, snapshot=None):
        """Attach a just-recorded closeout to a node by content; returns the node path (or None = unfiled)."""
        with (self.org.connection(True) if db is None else nullcontext(db)) as db:
            if work_node and work_path:
                raise OrganizationError('arguments', 'work_node 与 work_path 二选一。')
            if work_node:
                node, origin = self._active_node(db, work_node), 'assistant'
            elif work_path:
                node, origin = self.resolve(db, work_path), 'assistant'
            else:
                current = self.chat_node(db, chat_id)
                node, origin = (self._node(db, current), 'fallback') if current else (None, '')
            if snapshot and work_path and split_path(work_path) == snapshot['path'] and node['id'] != snapshot['id']:
                raise OrganizationError('revision', '工作节点已改名或移动，请重新查询后归入。', 409)
            if node is None:
                return None
            previous = self._latest_closeout(db, node['id'])
            self._link(db, node['id'], 'closeout', closeout_id, project_id, chat_id, origin)
            if work_node or work_path:
                self._link(db, node['id'], 'chat', chat_id, project_id, chat_id, 'assistant')
            self._writeback(db, node, payload, _payload(previous) if previous else None)
            return {'id': node['id'], 'path': self.path_of(db, node['id']), 'filed_by': origin}

    def focus_chat(self, project_id, chat_id, work_path=None, work_node=None, actor='assistant'):
        """Declare what a chat is working on (its default node for later closeouts and plans)."""
        with self.org.connection(True) as db:
            node = self._active_node(db, work_node) if work_node else self.resolve(db, work_path, origin=actor)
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
            result = self.organize_chat(db, project_id, chat_id, {'plan': steps, 'work_path': work_path, 'work_node': work_node})
            return result['work_plan']

    def organize_chat(self, db, project_id, chat_id, work, snapshot=None, message_id=None):
        """Read or update the work node inside the title/formal-item transaction."""
        path, target = work.get('work_path'), work.get('work_node')
        if 'work_revision' in work and type(work['work_revision']) is not int:
            raise OrganizationError('arguments', '工作节点版本须为整数。')
        if path and target:
            raise OrganizationError('arguments', 'work_node 与 work_path 二选一。')
        current = self.chat_node(db, chat_id)
        result = {}
        if target or path or 'plan' in work:
            if target:
                node = self._active_node(db, target)
            elif path:
                node = self.resolve(db, path)
            elif current:
                node = self._active_node(db, current)
            else:
                raise OrganizationError('arguments', '本会话还没有工作节点，首次写计划请给出 work_path。')
            if snapshot and snapshot['id'] != node['id'] and (not (path or target) or (path and split_path(path) == snapshot['path'])):
                raise OrganizationError('revision', '工作节点已移动或会话已改归属，请重新查询后更新。', 409)
            if 'plan' in work:
                revision = work.get('work_revision')
                if snapshot and snapshot['id'] == node['id']:
                    revision = work.get('work_revision', snapshot['revision'])
                if revision is not None and revision != node['revision']:
                    raise OrganizationError('revision', '工作计划已变更，请重新查询并合并已有步骤。', 409)
                self._plan(db, node, work['plan'], 'assistant')
                result['work_plan'] = {'id': node['id'], 'path': self.path_of(db, node['id']), 'steps': len(work['plan'])}
            if target or path:
                self._link(db, node['id'], 'chat', chat_id, project_id, chat_id, 'assistant')
                if not current and message_id and _closeouts_exist(db):
                    # A late path can repair the sole, still unfiled record of
                    # this very response. Never retag past rounds or mixed work.
                    rows = db.execute('''SELECT t.id,t.payload,l.id AS link FROM task_closeouts t
                        LEFT JOIN work_links l ON l.kind='closeout' AND l.ref_id=t.id
                        WHERE t.project_id=? AND t.chat_id=? AND t.message_id=? LIMIT 2''',
                        (project_id, chat_id, message_id)).fetchall()
                    if len(rows) == 1 and not rows[0]['link']:
                        record = rows[0]
                        previous = self._latest_closeout(db, node['id'])
                        self._link(db, node['id'], 'closeout', record['id'], project_id, chat_id, 'assistant')
                        if self._latest_closeout(db, node['id'])['id'] == record['id']:
                            self._writeback(db, self._node(db, node['id']), _payload(record), _payload(previous) if previous else None)
                        result['filed_closeout_id'] = record['id']
            current = node['id']
        result['work_node'] = self._summary(db, current, work.get('plan_offset', 0)) if current else None
        return result

    def known_paths(self, limit=40, *, project_id=None):
        """Suggest paths used in this project, including shared branches and their ancestors."""
        with self.org.connection() as db:
            rows = db.execute("""SELECT n.id, n.title, n.parent_id, max(n.updated_at, coalesce(max(l.created_at), '')) AS active,
                max(l.project_id=?) AS local FROM work_nodes n LEFT JOIN work_links l ON l.node_id=n.id
                WHERE n.archived=0 GROUP BY n.id ORDER BY active DESC,n.id""", (project_id,)).fetchall()
            visible = {r['id']: r for r in _under_active(rows)}
            paths = []
            remaining = 6000  # Candidate names share the response with the current item and plan.
            for row in visible.values():
                if project_id and not row['local']:
                    continue
                parts = []
                while row:
                    parts.append(row['title'])
                    row = visible.get(row['parent_id'])
                path = '/'.join(reversed(parts))
                if project_id:
                    if len(path) > remaining:
                        continue
                    remaining -= len(path)
                paths.append(path)
                if len(paths) >= limit:
                    break
            return paths

    def _summary(self, db, current, offset=0):
        node = self._node(db, current)
        result = {k: node[k] for k in ('id', 'revision', 'state', 'next_action', 'waiting_on')}
        result['path'] = self.path_of(db, current)
        result['steps'] = []
        total = done = size = 0
        for row in db.execute('SELECT title,status FROM work_steps WHERE node_id=? ORDER BY position', (current,)):
            total += 1
            done += row['status'] == 'done'
            if total <= offset:
                continue
            # A window on a complete plan keeps the plugin response within its transport budget.
            if size < 6000:
                result['steps'].append(dict(row))
                size += len(row['title']) + 40
        result['progress'] = {'done': done, 'total': total}
        if offset + len(result['steps']) < total:
            result['next_plan_offset'] = offset + len(result['steps'])
        return result

    def turn_context(self, native):
        """A small, variable reference for a linked human conversation, never a new instruction."""
        try:
            with self.org.connection() as db:
                chat = db.execute("SELECT project_id,origin FROM chats WHERE id=?", (native.chat_id,)).fetchone()
                if not chat or chat['project_id'] != native.project_id or chat['origin'] != 'human':
                    return ''
                current = self.chat_node(db, native.chat_id)
                if not current:
                    return ''
                snap = self._summary(db, current)
                assessment = self._compact(db, current).get('assessment')
                # Active steps can be far beyond the first page of a long plan.
                open_steps = [dict(row) for row in db.execute(
                    "SELECT substr(title,1,200) AS title,status FROM work_steps WHERE node_id=? AND status!='done' "
                    "ORDER BY CASE status WHEN 'blocked' THEN 0 WHEN 'active' THEN 1 ELSE 2 END, position LIMIT 3",
                    (current,))]
        except OrganizationError:
            return ''  # Optional context must not hold up sending.
        native._work_snapshot = snap
        view = {key: snap[key] for key in ('id', 'revision', 'state', 'progress')}
        view['path'] = '/'.join(snap['path'])[-600:]
        for key in ('waiting_on', 'next_action'):
            if snap[key]:
                view[key] = snap[key][:240]
        view['open_steps'] = open_steps
        if assessment:
            view = {'id': view['id'], 'revision': view['revision'], 'path': view['path'],
                    'status': assessment['label'], 'review': assessment['note'][:240]}
        return '工作树进度摘要，仅供定位。按本轮用户要求判断是否延续，完整步骤按需查询。\n' + json.dumps(view, ensure_ascii=False)

    def chat_summary(self, chat_id):
        with self.org.connection() as db:
            current = self.chat_node(db, chat_id)
            return self._summary(db, current) if current else None

    def sync_todos(self, chat_id, snapshot, todos):
        """Advance matching steps only. A private todo list never replaces the shared plan."""
        if not todos:
            return None
        with self.org.connection(True) as db:
            current = self.chat_node(db, chat_id)
            if not current or current != snapshot['id']:
                return None
            node = self._active_node(db, current)
            if node['revision'] != snapshot['revision'] or node['state'] == 'done':
                return None
            steps = [dict(s) for s in db.execute('SELECT title,status FROM work_steps WHERE node_id=? ORDER BY position', (current,))]
            if [s['title'] for s in steps] != [t['content'] for t in todos]:
                return None
            advance = {'completed': 'done', 'in_progress': 'active'}
            changed = False
            for step, todo in zip(steps, todos):
                status = advance.get(todo['status'])
                if status and step['status'] in ('pending', 'active') and status != step['status']:
                    step['status'] = status
                    changed = True
            if not changed:
                return None
            self._plan(db, node, steps, 'assistant')
            return self._summary(db, current)

    # ------------------------------------------------------------------ plan / user edits
    @staticmethod
    def _clean_steps(steps):
        if not isinstance(steps, list):
            raise OrganizationError('arguments', '计划须为步骤列表。')
        clean = []
        for step in steps:
            if not isinstance(step, dict) or set(step) - {'title', 'status'} or 'title' not in step:
                raise OrganizationError('arguments', '每一步须为 {title, status}。')
            status = step.get('status', 'pending')
            if status not in STEP_STATES:
                raise OrganizationError('arguments', '步骤状态须为 pending/active/done/blocked。')
            clean.append((text(step['title'], '步骤', None, False), status))
        return clean

    def _plan(self, db, node, steps, actor):
        clean = self._clean_steps(steps)
        existing = [tuple(s) for s in db.execute('SELECT title,status FROM work_steps WHERE node_id=? ORDER BY position', (node['id'],))]
        if existing == clean:
            return
        self._event(db, node, 'plan', actor)
        db.execute('DELETE FROM work_steps WHERE node_id=?', (node['id'],))
        stamp = now()
        for position, (title, status) in enumerate(clean):
            db.execute('INSERT INTO work_steps VALUES (?,?,?,?,?,?)', (uuid.uuid4().hex, node['id'], position, title, status, stamp))
        if clean and (node['state'] == 'open' or (node['state'] == 'done' and any(s != 'done' for _, s in clean))):
            db.execute("UPDATE work_nodes SET state='active' WHERE id=?", (node['id'],))
        self._touch(db, node['id'])

    def create(self, body):
        keys(body, {'parent_id', 'title', 'path', 'note'})
        note = text(body.get('note', ''), '备注', None)
        with self.org.connection(True) as db:
            # Resolution only writes when creating the requested node (and
            # possibly its parents). Check on this transaction's own connection.
            before = db.total_changes
            if 'path' in body:
                if 'title' in body or 'parent_id' in body:
                    raise OrganizationError('arguments', 'path 与 parent_id/title 二选一。')
                node = self.resolve(db, body['path'], origin='user')
            else:
                if 'title' not in body:
                    raise OrganizationError('arguments', '需要 title。')
                node = self._create(db, body.get('parent_id') or None, body['title'], 'user')
            created = db.total_changes != before
            if created and note:
                db.execute('UPDATE work_nodes SET note=? WHERE id=?', (note, node['id']))
                node['note'] = note
            return {'node': self._public(db, node), 'created': created}

    def update(self, body):
        keys(body, FIELDS | {'id', 'revision'}, {'id', 'revision'})
        changes = {k: v for k, v in body.items() if k in FIELDS}
        if not changes:
            raise OrganizationError('arguments', '未提供变更字段。')
        with self.org.connection(True) as db:
            row = self._checked(db, body['id'], body['revision'], restoring=changes.get('archived') is False)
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
                    values[key] = text(value, key, None, key != 'title')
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
            if values.get('state', row['state']) == 'done' and not values.get('result', row['result']).strip():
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
            if parent:
                self._active_node(db, parent)
            if parent == row['parent_id']:
                return {'node': self._public(db, row)}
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
        keys(body, {'id', 'revision', 'into', 'into_revision'}, {'id', 'revision', 'into'})
        with self.org.connection(True) as db:
            row = self._checked(db, body['id'], body['revision'])
            target = (self._checked(db, body['into'], body['into_revision']) if 'into_revision' in body
                      else self._active_node(db, body['into']))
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
        # Free the source's name first. When merging into its own parent a
        # same-named child must not mistake the outgoing source for its twin.
        db.execute('UPDATE work_nodes SET archived=1 WHERE id=?', (row['id'],))
        for child in db.execute('SELECT * FROM work_nodes WHERE parent_id=? ORDER BY position', (row['id'],)).fetchall():
            # Previously deleted children must remain restorable under the new parent.
            twin = None if child['archived'] else db.execute(
                'SELECT * FROM work_nodes WHERE parent_id=? AND title_key=? AND archived=0',
                (target['id'], child['title_key'])).fetchone()
            if twin:
                self._merge(db, dict(child), dict(twin))
            else:
                self._event(db, dict(child), 'move', 'user')
                db.execute('UPDATE work_nodes SET parent_id=? WHERE id=?', (target['id'], child['id']))
                db.execute('DELETE FROM work_layout WHERE node_id=?', (child['id'],))
                self._touch(db, child['id'])
        db.execute('UPDATE work_links SET node_id=? WHERE node_id=?', (target['id'], row['id']))
        # Append in source order, retaining the status and identity of every step.
        offset = db.execute('SELECT coalesce(max(position)+1,0) FROM work_steps WHERE node_id=?', (target['id'],)).fetchone()[0]
        added = db.execute('UPDATE work_steps SET node_id=?,position=position+? WHERE node_id=?',
                           (target['id'], offset, row['id'])).rowcount
        if added:
            db.execute("UPDATE work_nodes SET state='active' WHERE id=? AND state='open'", (target['id'],))
        if row['note'] and row['note'] != target['note']:
            note = '\n\n'.join(value for value in (target['note'], row['note']) if value)
            db.execute('UPDATE work_nodes SET note=? WHERE id=?', (note, target['id']))
        db.execute('DELETE FROM work_layout WHERE node_id=?', (row['id'],))
        self._touch(db, row['id']); self._touch(db, target['id'])
        # Newer work merged in: the target's waiting / next step / state follow it (an accepted target stays done).
        latest = self._latest_closeout(db, target['id'])
        if latest is not None and (shown is None or latest['id'] != shown['id']):
            merged = self._node(db, target['id'])
            if merged['state'] != 'done':
                self._writeback(db, merged, _payload(latest), _payload(shown) if shown else None)

    def pin(self, body):
        """Keep a dragged node (and its subtree) at an offset from its parent; {"clear": true} restores auto layout."""
        keys(body, {'id', 'dx', 'dy', 'clear'}, {'id'})
        with self.org.connection(True) as db:
            row = self._active_node(db, body['id'])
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
        keys(body, {'id', 'revision', 'keep_children', 'expected_below'}, {'id', 'revision'})
        if 'expected_below' in body and (type(body['expected_below']) is not int or body['expected_below'] < 0):
            raise OrganizationError('arguments', '下级数量无效。')
        if 'keep_children' in body and type(body['keep_children']) is not bool:
            raise OrganizationError('arguments', 'keep_children 必须是布尔值。')
        with self.org.connection(True) as db:
            row = self._checked(db, body['id'], body['revision'])
            if row['archived']:
                raise OrganizationError('arguments', '这项工作已经删除。')
            children = db.execute('SELECT * FROM work_nodes WHERE parent_id=? AND archived=0 ORDER BY position', (row['id'],)).fetchall()
            if 'expected_below' in body and body['expected_below'] != self._count_below(db, row['id']):
                raise OrganizationError('conflict', '下级已变动，请刷新后重试。', 409)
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
        children = body.get('children', [])
        if not isinstance(children, list) or any(not isinstance(c, str) for c in children) or body['id'] in children:
            raise OrganizationError('arguments', 'children 须为上移的下级节点 ID 列表。')
        with self.org.connection(True) as db:
            row = self._checked(db, body['id'], body['revision'], restoring=True)
            if not row['archived']:
                return {'node': self._public(db, row), 'moved_back': []}
            back = []
            # The client chooses which lifts to undo, but only this removal's
            # move events can authorize a restoration. Ignore unrelated siblings
            # and children moved since, even if they ended up back in this place.
            lifted = self._lifted_children(db, row, set(children)) if children else {}
            for child_id, old in lifted.items():
                child = db.execute('SELECT * FROM work_nodes WHERE id=?', (child_id,)).fetchone()
                if child is None or child['archived'] or child['parent_id'] != row['parent_id']:
                    continue
                if db.execute("SELECT 1 FROM work_nodes WHERE parent_id=? AND title_key=? AND archived=0",
                              (row['id'], child['title_key'])).fetchone():
                    continue
                self._event(db, dict(child), 'move', 'user')
                db.execute('UPDATE work_nodes SET parent_id=?,position=? WHERE id=?', (row['id'], old['position'], child['id']))
                db.execute('DELETE FROM work_layout WHERE node_id=?', (child['id'],))
                self._touch(db, child['id'])
                back.append(child['id'])
            # A lifted child can have the same title as the parent. Check for
            # remaining clashes *after* moving it back, within the same transaction.
            if db.execute("SELECT 1 FROM work_nodes WHERE coalesce(parent_id,'')=? AND title_key=? AND archived=0",
                          (row['parent_id'] or '', row['title_key'])).fetchone():
                raise OrganizationError('conflict', '原位置已有同名的工作，不能恢复；可先把那一项改名或合并。', 409)
            self._event(db, row, 'restore', 'user')
            db.execute('UPDATE work_nodes SET archived=0 WHERE id=?', (row['id'],))
            self._touch(db, row['id'])
            return {'node': self._public(db, self._node(db, row['id'])), 'moved_back': back}

    @staticmethod
    def _lifted_children(db, row, requested):
        removed = db.execute("SELECT rowid,before_json FROM work_events WHERE node_id=? AND operation='remove' "
                             "ORDER BY rowid DESC LIMIT 1", (row['id'],)).fetchone()
        if not removed or json.loads(removed['before_json'])['revision'] + 1 != row['revision']:
            return {}
        lifted = {}
        for event in db.execute("SELECT node_id,before_json FROM work_events WHERE rowid>? AND operation='move' "
                                "ORDER BY rowid", (removed['rowid'],)):
            if event['node_id'] in requested:
                old = json.loads(event['before_json'])
                if old['parent_id'] == row['id']:
                    lifted[event['node_id']] = old
                else:
                    lifted.pop(event['node_id'], None)
        return lifted

    @staticmethod
    def _count_below(db, node_id):
        return db.execute("""WITH RECURSIVE sub(id) AS (
                SELECT id FROM work_nodes WHERE parent_id=? AND archived=0
                UNION SELECT w.id FROM work_nodes w JOIN sub ON w.parent_id=sub.id WHERE w.archived=0)
            SELECT count(*) FROM sub""", (node_id,)).fetchone()[0]

    def removed(self, limit=None):
        """Nodes the user removed (archived), newest first; update(archived=false) brings one back.

        Not listed: nodes merged into another (their content lives on in the target) and nodes whose
        parent is removed too (restoring the parent brings them back with it)."""
        with self.org.connection() as db:
            rows = db.execute("""WITH RECURSIVE visible(id) AS (
                SELECT id FROM work_nodes WHERE parent_id IS NULL AND archived=0
                UNION ALL SELECT n.id FROM work_nodes n JOIN visible v ON n.parent_id=v.id WHERE n.archived=0)
                SELECT n.* FROM work_nodes n
                WHERE n.archived=1 AND (n.parent_id IS NULL OR n.parent_id IN (SELECT id FROM visible))
                AND NOT EXISTS (SELECT 1 FROM work_events e WHERE e.node_id=n.id AND e.operation='merge')
                ORDER BY n.updated_at DESC LIMIT ?""", (-1 if limit is None else limit,)).fetchall()
            nodes = []
            for row in rows:
                below = self._count_below(db, row['id'])
                nodes.append({'id': row['id'], 'title': row['title'], 'revision': row['revision'],
                              'removed_at': row['updated_at'], 'path': self.path_of(db, row['id']), 'descendants': below})
            return {'nodes': nodes}

    def unpin_all(self, body):
        """Reset the visible selection. Older callers omit ids to reset the full active graph."""
        keys(body, {'ids'})
        requested = None
        if 'ids' in body:
            if not isinstance(body['ids'], list):
                raise OrganizationError('arguments', 'ids 须为节点 ID 列表。')
            requested = {identity(node_id) for node_id in body['ids']}
            if not requested:
                return {'cleared': 0}
        with self.org.connection(True) as db:
            # Descendants of a deleted node keep their layout until it is restored.
            # Filter actual pins first, and avoid a SQL placeholder per selected node.
            pinned = {row['node_id'] for row in db.execute('SELECT node_id FROM work_layout')}
            if requested is not None:
                pinned.intersection_update(requested)
            if not pinned:
                return {'cleared': 0}
            visible = _under_active(db.execute('SELECT id,parent_id FROM work_nodes WHERE archived=0').fetchall())
            cleared = db.executemany('DELETE FROM work_layout WHERE node_id=?',
                                     ((row['id'],) for row in visible if row['id'] in pinned)).rowcount
        return {'cleared': cleared}

    def accept(self, body):
        keys(body, {'id', 'revision', 'result'}, {'id', 'revision'})
        with self.org.connection(True) as db:
            row = self._checked(db, body['id'], body['revision'])
            result = text(body.get('result', ''), '结果', None)
            if not result:
                latest = db.execute('''SELECT t.payload FROM work_links l JOIN task_closeouts t ON t.id=l.ref_id
                    WHERE l.kind='closeout' AND l.node_id=? ORDER BY t.created_at DESC LIMIT 1''', (row['id'],)).fetchone() if _closeouts_exist(db) else None
                result = (_payload(latest).get('summary') if latest else '') or '用户已验收。'
            self._event(db, row, 'accept', 'user')
            db.execute("UPDATE work_nodes SET state='done', result=?, waiting_on='' WHERE id=?", ('[用户验收] ' + result, row['id']))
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
            node = self._active_node(db, body['node_id']) if 'node_id' in body else self.resolve(db, body['path'], origin='user')
            before = db.execute("SELECT node_id FROM work_links WHERE kind='closeout' AND ref_id=?", (closeout['id'],)).fetchone()
            if before is not None and before['node_id'] == node['id']:
                return {'node': self._public(db, node)}
            source = before['node_id'] if before is not None else None
            if source:
                self._active_node(db, source)
            shown = self._latest_closeout(db, source) if source else None
            previous = self._latest_closeout(db, node['id'])
            self._link(db, node['id'], 'closeout', closeout['id'], closeout['project_id'], closeout['chat_id'], 'user')
            latest = self._latest_closeout(db, node['id'])
            if latest is not None and latest['id'] == closeout['id']:
                self._writeback(db, node, _payload(closeout), _payload(previous) if previous else None)
            if shown is not None and shown['id'] == closeout['id']:
                self._take_back(db, source, _payload(closeout))  # the old node showed this record: back to its own newest
            return {'node': self._public(db, self._node(db, node['id']))}

    def link_chat(self, body):
        keys(body, {'chat_id', 'node_id'}, {'chat_id', 'node_id'})
        with self.org.connection(True) as db:
            chat = db.execute('SELECT id,project_id FROM chats WHERE id=?', (identity(body['chat_id']),)).fetchone()
            if chat is None:
                raise OrganizationError('not_found', '会话不存在。', 404)
            node = self._active_node(db, body['node_id'])
            self._link(db, node['id'], 'chat', chat['id'], chat['project_id'], chat['id'], 'user')
            return {'node': self._public(db, node)}

    # ------------------------------------------------------------------ reads
    @staticmethod
    def _public(db, row):
        node = {k: row[k] for k in ('id', 'parent_id', 'title', 'note', 'state', 'next_action', 'waiting_on', 'result',
                                    'position', 'origin', 'revision', 'created_at', 'updated_at')}
        node['archived'] = bool(row['archived'])
        return node

    def graph(self, project_id=None, *, source=None):
        reviews = work_review.load()
        chat_scope, chat_args = _source_filter(project_id, source, chat=True)
        scope, params = _source_filter(project_id, source)
        with self.org.connection() as db:
            names = {r['id']: r['name'] for r in db.execute('SELECT id,name FROM projects')}
            titles, chat_projects, included, stamps = {}, {}, set(), {}
            for chat in db.execute(f'SELECT id,title,project_id,updated_at,{chat_scope} AS in_scope FROM chats c', chat_args):
                titles[chat['id']] = chat['title']
                stamps[chat['id']] = chat['updated_at']
                chat_projects[chat['id']] = chat['project_id']
                if chat['in_scope']:
                    included.add(chat['id'])
            rows = _under_active([dict(r) for r in db.execute('SELECT * FROM work_nodes WHERE archived=0 ORDER BY position, created_at')])
            nodes = {r['id']: self._public(db, r) for r in rows}
            for node in nodes.values():
                node.update(steps=[], contributions=0, chats=[], chat_count=0, projects=set(), latest=None, activity_at=node['updated_at'], pin=None)
            for pin in db.execute('SELECT node_id, dx, dy FROM work_layout'):
                if pin['node_id'] in nodes:
                    nodes[pin['node_id']]['pin'] = {'dx': pin['dx'], 'dy': pin['dy']}
            for step in db.execute('SELECT * FROM work_steps ORDER BY node_id, position'):
                if step['node_id'] in nodes:
                    nodes[step['node_id']]['steps'].append({'title': step['title'], 'status': step['status']})
            chats = {}
            for link in db.execute('SELECT * FROM work_links ORDER BY created_at,chat_id'):
                node = nodes.get(link['node_id'])
                if node is None:
                    continue
                node['activity_at'] = max(node['activity_at'], link['created_at'])
                chat_id = link['chat_id']
                if chat_id in chat_projects:
                    members = chats.setdefault(node['id'], {})
                    members.pop(chat_id, None)
                    members[chat_id] = chat_projects[chat_id]
                    node['projects'].add(chat_projects[chat_id])
                if link['kind'] == 'closeout':
                    node['projects'].add(link['project_id'])
            if _closeouts_exist(db):
                # Pull full payloads only for the newest contribution per node.
                for row in db.execute(f'''WITH ranked AS (
                      SELECT l.node_id,t.id,{scope} AS in_scope,
                          sum({scope}) OVER (PARTITION BY l.node_id) AS records,
                          row_number() OVER
                          (PARTITION BY l.node_id ORDER BY t.created_at DESC,t.id DESC) AS pos
                      FROM work_links l JOIN task_closeouts t ON t.id=l.ref_id WHERE l.kind='closeout')
                      SELECT t.*,r.node_id,r.records,r.in_scope FROM ranked r JOIN task_closeouts t ON t.id=r.id WHERE r.pos=1''',
                                      params * 2):
                    node = nodes.get(row['node_id'])
                    if node is not None:
                        # The shared state follows the global latest record; only the history count is filtered.
                        node['contributions'] = row['records']
                        node['latest'] = _contribution(row, titles, names)
                        if not row['in_scope']:
                            node['latest_outside_filter'] = True
                        node['activity_at'] = max(node['activity_at'], row['created_at'])
            for node_id, members in chats.items():
                node = nodes[node_id]
                relevant = [(c, p) for c, p in members.items() if c in included]
                node['chats'] = [{'id': c, 'title': titles.get(c, ''), 'project_id': p, 'project_name': names.get(p, '')} for c, p in relevant[-8:]]
                node['chat_count'] = len(relevant)
            for node in nodes.values():
                node['projects'] = sorted({names.get(p, '') for p in node['projects'] if p})
                node['progress'] = {'done': sum(s['status'] == 'done' for s in node['steps']), 'total': len(node['steps'])}
                node.update(followup_preview(node))
                node['attention'] = self._attention(node)
                if reviews:
                    work_review.apply(node, [(c, stamps[c]) for c in chats.get(node['id'], {})], reviews)
                work_review.apply_time(node, [stamps[c] for c in chats.get(node['id'], {})])
            unfiled, unfiled_total = self._unfiled(db, titles, names, project_id, source=source)
            work_review.decorate_unfiled(unfiled, reviews)
            actionable = [u for u in unfiled if u['pending']]
            if len(unfiled) < unfiled_total:
                # The inbox is independent of how many rows fit in the first card.
                # Read older pending summaries only, without full verification payloads.
                query, args = self._unfiled_source(project_id, source)
                query += """ AND (t.created_at,t.id)<(?,?) AND CASE WHEN json_valid(t.payload)
                              THEN json_array_length(t.payload,'$.pending')>0 ELSE 0 END"""
                args.extend((unfiled[-1]['created_at'], unfiled[-1]['id']))
                for row in db.execute("""SELECT t.id,t.chat_id,t.project_id,t.created_at,
                        json_extract(t.payload,'$.summary') AS summary,
                        json_extract(t.payload,'$.next_action') AS next_action,
                        json_extract(t.payload,'$.waiting_for') AS waiting_for,
                        json_extract(t.payload,'$.valid_through') AS valid_through,
                        json_extract(t.payload,'$.pending') AS pending""" + query, args):
                    actionable.append({**dict(row), 'pending': json.loads(row['pending']),
                                       'chat_title': titles.get(row['chat_id'], ''), 'project_name': names.get(row['project_id'], '')})
        work_review.decorate_unfiled(actionable, reviews)
        if project_id or source:
            if source == 'unlinked':
                # Empty grouping folders follow their descendants. Standalone manual
                # leaves, notes and plans remain discoverable without invented links.
                folders = {n['parent_id'] for n in nodes.values()}
                direct = {n['id'] for n in nodes.values() if not n['projects'] and not n['latest']
                          and (n['id'] not in folders or n['steps'] or n['state'] != 'open'
                               or any(n[k] for k in ('note','waiting_on','next_action','result')))}
            else:
                direct = {n['id'] for n in nodes.values() if n['chat_count'] or n['contributions']}
            keep = set(direct)
            for node_id in direct:
                parent = nodes[node_id]['parent_id']
                while parent and parent in nodes and parent not in keep:
                    keep.add(parent); parent = nodes[parent]['parent_id']
            nodes = {k: v for k, v in nodes.items() if k in keep}
            for node_id in keep - direct:
                nodes[node_id]['path_only'] = True
        return {'nodes': list(nodes.values()), 'unfiled': unfiled, 'unfiled_total': unfiled_total,
                'inbox': self._inbox(nodes, actionable), 'legacy': self._legacy_counts()}

    @staticmethod
    def _attention(node, *, blocked_step=False):
        """Shared projection for the map, inbox and compact chat chip."""
        if node['state'] == 'done' or node.get('archived'):
            return None
        if (node['state'] == 'blocked' or blocked_step or
                any(s['status'] == 'blocked' for s in node.get('steps', ()))):
            return 'blocked'
        latest = node['latest'] or {}
        statuses = {c.get('status') for c in latest.get('checks', ())}
        if 'failed' in statuses:
            return 'failed'
        if 'not_run' in statuses:
            return 'verify'
        # Pending in the closeout describes the past. The editable node is
        # authoritative after the user clears a wait or reopens accepted work.
        if node['waiting_on'] or (node['state'] == 'waiting' and not latest.get('pending')):
            return wait_type(node)
        progress = node['progress']
        if latest.get('pending') or progress['done'] < progress['total']:
            return None
        if latest.get('changes') or 'passed' in statuses:
            return 'review'
        return None

    @staticmethod
    def _unfiled_source(project_id, source=None):
        scope, args = _source_filter(project_id, source)
        return """ FROM task_closeouts t LEFT JOIN work_links l ON l.kind='closeout' AND l.ref_id=t.id
            WHERE l.id IS NULL AND """ + scope, args

    def _unfiled(self, db, titles, names, project_id=None, before=None, limit=60, *, source=None):
        if not _closeouts_exist(db):
            return [], 0
        query, args = self._unfiled_source(project_id, source)
        total = db.execute('SELECT count(*)' + query, args).fetchone()[0]
        if before:
            # Filing the cursor item does not change its creation date or source.
            scope, params = _source_filter(project_id, source)
            cursor = db.execute('SELECT t.created_at FROM task_closeouts t WHERE t.id=? AND ' + scope,
                                (identity(before), *params)).fetchone()
            if cursor is None:
                raise OrganizationError('conflict', '收尾记录已不在当前范围，请刷新后查看。', 409)
            query += ' AND (t.created_at,t.id)<(?,?)'
            args.extend((cursor['created_at'], before))
        rows = db.execute('SELECT t.*' + query + ' ORDER BY t.created_at DESC,t.id DESC LIMIT ?', (*args, limit)).fetchall()
        return [_contribution(r, titles, names) for r in rows], total

    def unfiled_page(self, project_id, before, *, source=None):
        with self.org.connection() as db:
            titles = dict(db.execute('SELECT id,title FROM chats'))
            names = dict(db.execute('SELECT id,name FROM projects'))
            rows, total = self._unfiled(db, titles, names, project_id, before, source=source)
            work_review.decorate_unfiled(rows, work_review.load())
            return {'unfiled': rows, 'unfiled_total': total}

    @staticmethod
    def _inbox(nodes, unfiled):
        rows = [{'kind': 'node', 'id': n['id'], 'title': n['title'], 'attention': n['attention'], 'revision': n['revision'],
                 'waiting_on': n['waiting_on'], 'next_action': n['next_action'], 'latest': n['latest'], 'activity_at': n['activity_at'],
                 'wait_origin': n['wait_origin'], 'check_counts': n['check_counts'], 'assessment': n.get('assessment'),
                 'latest_outside_filter': n.get('latest_outside_filter', False),
                 'chat_id': (None if n.get('latest_outside_filter') else (n['latest'] or {}).get('chat_id'))
                            or (n['chats'][-1]['id'] if n['chats'] else None)}
                for n in nodes.values() if n['attention'] and not n.get('path_only')]
        # Only reviewed drafts in the same chat and topic share one filing reminder.
        # The unfiled node and its history still list every revision.
        reminders = {}
        for item in unfiled:
            if item['pending'] and work_review.current_unfiled(item):
                key = (item.get('chat_id'), item['suggested_path']) if item.get('suggested_path') else item['id']
                if key not in reminders or item['created_at'] > reminders[key]['created_at']:
                    reminders[key] = item
        rows += [{'kind': 'unfiled', 'id': u['id'], 'title': u['summary'][:80] or '未命名收尾', 'attention': 'file', 'latest': u,
                  'waiting_on': '；'.join(_pending(u)), 'next_action': u['next_action'], 'activity_at': u['created_at'], 'chat_id': u['chat_id']}
                 for u in reminders.values()]
        rows.sort(key=lambda r: r['activity_at'], reverse=True)
        priority = {'blocked': 0, 'failed': 1, 'verify': 2, 'user': 3, 'external': 3, 'you': 3, 'review': 4, 'file': 5}
        rows.sort(key=lambda r: priority[r['attention']])
        return rows

    def for_chat(self, chat_id):
        """Compact summary of the node a chat is working on (for the conversation-bar chip)."""
        with self.org.connection() as db:
            node_id = self.chat_node(db, identity(chat_id))
            if not node_id:
                return {'node': None}
            return {'node': self._compact(db, node_id)}

    def _compact(self, db, node_id):
        row = self._node(db, node_id)
        node = self._public(db, row)
        node['path'] = self.path_of(db, node_id)
        steps = [s['status'] for s in db.execute('SELECT status FROM work_steps WHERE node_id=?', (node_id,))]
        node['progress'] = {'done': steps.count('done'), 'total': len(steps)}
        latest = db.execute('''SELECT t.* FROM work_links l JOIN task_closeouts t ON t.id=l.ref_id
            WHERE l.kind='closeout' AND l.node_id=? ORDER BY t.created_at DESC,t.id DESC LIMIT 1''', (node_id,)).fetchone() if _closeouts_exist(db) else None
        node['latest'] = _contribution(latest, {}, {}) if latest else None
        node.update(followup_preview(node))
        node['attention'] = self._attention(node, blocked_step='blocked' in steps)
        work_review.review_one(db, node, work_review.load())
        return node

    def history(self, node_id, kind, project_id=None, before=None, *, source=None):
        """Page all linked chats or closeouts without limiting totals to the graph preview.

        A chat follows its current project. A closeout retains the project and
        model from the time of the work, even if its chat has since moved.
        """
        if kind not in ('chats', 'contributions'):
            raise OrganizationError('arguments', '请选择会话或收尾记录。')
        if before is not None:
            identity(before)
        scope, values = _source_filter(project_id, source, chat=kind == 'chats')
        with self.org.connection() as db:
            self._active_node(db, node_id)
            args = [node_id]
            if kind == 'chats':
                # Both a focus link and multiple closeouts can point at the same chat.
                source = '''SELECT c.id,max(l.created_at) AS stamp FROM work_links l
                    JOIN chats c ON c.id=l.chat_id WHERE l.node_id=?'''
                source += ' AND ' + scope
                source += ' GROUP BY c.id'
                details = '''SELECT c.id,c.title,c.project_id,p.name AS project_name,c.provider,c.model,
                    c.archived,c.created_at,c.updated_at,page.stamp AS linked_at
                    FROM page JOIN chats c ON c.id=page.id JOIN projects p ON p.id=c.project_id'''
            else:
                if not _closeouts_exist(db):
                    return {'kind': kind, 'items': [], 'total': 0, 'next_before': None}
                source = '''SELECT t.id,t.created_at AS stamp FROM work_links l
                    JOIN task_closeouts t ON t.id=l.ref_id WHERE l.node_id=? AND l.kind='closeout' '''
                source += ' AND ' + scope
                details = '''SELECT t.*,p.name AS project_name,c.title AS chat_title,c.project_id AS chat_project_id
                    FROM page JOIN task_closeouts t ON t.id=page.id JOIN projects p ON p.id=t.project_id
                    JOIN chats c ON c.id=t.chat_id'''
            args.extend(values)
            # Resolve the cursor only within this node, type and project, on the
            # same read snapshot as the total. Fetch payloads only for this page.
            total, stamp = db.execute('SELECT count(*),max(CASE WHEN id=? THEN stamp END) FROM ('+source+')',
                                      (before, *args)).fetchone()
            page = 'SELECT id,stamp FROM ('+source+')'
            if before is not None:
                if stamp is None:
                    raise OrganizationError('conflict', '历史记录归属已变更，请刷新后查看。', 409)
                page += ' WHERE (stamp,id)<(?,?)'
                args.extend((stamp, before))
            page += ' ORDER BY stamp DESC,id DESC LIMIT ?'
            query = 'WITH page AS ('+page+') '+details+' ORDER BY page.stamp DESC,page.id DESC'
            limit = 20
            rows = db.execute(query, (*args, limit + 1)).fetchall()
            items = []
            versions = VersionCheck(self.store, db)
            for row in rows[:limit]:
                if kind == 'chats':
                    items.append({**dict(row), 'archived': bool(row['archived'])})
                else:
                    items.append(_contribution(row, {row['chat_id']: row['chat_title']},
                                               {row['project_id']: row['project_name']}, details=True))
                    versions.annotate(items[-1])
            return {'kind': kind, 'items': items, 'total': total,
                    'next_before': items[-1]['id'] if len(rows) > limit else None}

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
            node['descendants'] = self._count_below(db, node_id)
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
                node = self._create(db, parent['id'] if parent else None, item['title'], 'import')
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
                parent = self._create(db, None, stream.strip(), 'import') if stream else None
                node = self._create(db, parent['id'] if parent else None, item['title'].strip(), 'import')
                if not node['note'] and isinstance(item.get('id'), str):
                    db.execute('UPDATE work_nodes SET note=? WHERE id=?', (item['id'] + ' · ' + str(item.get('progress') or ''), node['id']))
                created += db.execute('SELECT count(*) FROM work_nodes').fetchone()[0] - before
            return {'created': created}


# Earlier goals worth carrying over: the ones someone organized (filed into a workstream or given a plan).
LEGACY_ITEMS = ("SELECT * FROM organization_items WHERE archived=0 AND (workstream<>'' "
                "OR id IN (SELECT item_id FROM organization_steps))")

GET_ROUTES = ('/api/work-graph', '/api/work-graph/unfiled', '/api/work-node', '/api/work-node/for-chat', '/api/work-node/history')
POST_ROUTES = ('/api/work-node', '/api/work-node/update', '/api/work-node/move', '/api/work-node/merge', '/api/work-node/accept',
               '/api/work-node/reopen', '/api/work-node/plan', '/api/work-node/refile', '/api/work-node/chat',
               '/api/work-graph/import', '/api/work-graph/import-status', '/api/work-node/pin', '/api/work-graph/unpin')


def _under_active(rows):
    """Active nodes whose every ancestor is active too: a removed node takes everything below it out of view
    (instead of its children floating up to the top level as loose fragments)."""
    by_id = {row['id']: row for row in rows}
    known = {None: True}

    def visible(node_id):
        seen = set()
        while node_id not in known and node_id in by_id and node_id not in seen:
            seen.add(node_id)
            node_id = by_id[node_id]['parent_id']
        active = known.get(node_id, False)
        for key in seen:
            known[key] = active
        return active
    return [row for row in rows if visible(row['id'])]


def http_get(app, path, raw_query):
    from urllib.parse import parse_qs
    q = {k: v[-1] for k, v in parse_qs(raw_query, keep_blank_values=True, max_num_fields=10).items()}
    graph = app.store.work_graph
    if path == '/api/work-graph':
        keys(q, {'project_id', 'source'})
        return graph.graph(q.get('project_id') or None, source=q.get('source'))
    if path == '/api/work-graph/unfiled':
        keys(q, {'project_id', 'source', 'before'}, {'before'})
        return graph.unfiled_page(q.get('project_id') or None, identity(q['before']), source=q.get('source'))
    if path == '/api/work-node/history':
        keys(q, {'id', 'kind', 'project_id', 'source', 'before'}, {'id', 'kind'})
        return graph.history(q['id'], q['kind'], q.get('project_id') or None, q.get('before'), source=q.get('source'))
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
