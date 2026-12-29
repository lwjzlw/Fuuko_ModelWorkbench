"""Work tree: project → workstream → goal → chats/steps, plus the "等你处理" inbox.

A goal is an existing organization item; a workstream groups goals by the item's
``workstream`` title. Assistant closeouts update the goal (next step, pending,
state); only the user marks a goal accepted (done). Project files are read
only for explicit version checks or the optional status/work_items.json import.
"""
from __future__ import annotations

from contextlib import nullcontext
import json
from pathlib import Path
import uuid

import work_review

from organization_store import OrganizationError, identity, keys, now, text
from session_closeout import CHECK_DETAILS, VersionCheck, followup_preview, pending_lines, wait_type

STEP_STATES = ('pending', 'active', 'done', 'blocked')
FLAT_GOAL_LIMIT = 8      # More substantive goals than this (or any workstream) → workstream board.
MAX_CHATS_IN_TREE = 12
ATTENTION_DAYS = 45      # Older open goals stay in the tree but leave the inbox.


def ensure_schema(db):
    db.execute('''CREATE TABLE IF NOT EXISTS organization_workstreams (
        id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
        title TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '', origin TEXT NOT NULL,
        position INTEGER NOT NULL DEFAULT 0, archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1)),
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(project_id, title))''')
    db.execute('''CREATE TABLE IF NOT EXISTS organization_steps (
        id TEXT PRIMARY KEY, item_id TEXT NOT NULL REFERENCES organization_items(id),
        position INTEGER NOT NULL, title TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('pending','active','done','blocked')), updated_at TEXT NOT NULL)''')
    db.execute('CREATE INDEX IF NOT EXISTS organization_steps_item ON organization_steps(item_id, position)')


def _closeout_rows(db, item_ids, per_item=1, *, versions=None):
    if not item_ids or db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_closeouts'").fetchone() is None:
        return {}
    result = {}
    marks = ','.join('?' for _ in item_ids)
    for row in db.execute(f'SELECT * FROM task_closeouts WHERE item_id IN ({marks}) ORDER BY created_at DESC, id DESC', tuple(item_ids)):
        bucket = result.setdefault(row['item_id'], [])
        if len(bucket) >= per_item:
            continue
        try:
            payload = json.loads(row['payload'])
        except ValueError:
            continue
        bucket.append({'id': row['id'], 'chat_id': row['chat_id'], 'category': row['category'], 'created_at': row['created_at'],
                       'provider': row['provider'], 'model': row['model'],
                       'summary': payload.get('summary', ''), 'pending': payload.get('pending', []),
                       'waiting_for': payload.get('waiting_for'), 'valid_through': payload.get('valid_through'), 'limitations': payload.get('limitations', []),
                       'next_action': payload.get('next_action', ''), 'changes': len(payload.get('changes', [])),
                       'checks': [{'status': c.get('status'), 'summary': c.get('summary', '')} for c in payload.get('checks', []) if isinstance(c, dict)],
                       'activation': payload.get('activation', '')})
        if versions is not None:
            record = bucket[-1]
            record['project_id'] = row['project_id']
            record['checks'] = [{k:c[k] for k in CHECK_DETAILS if k in c}
                                for c in payload.get('checks', []) if isinstance(c, dict)]
            versions.annotate(record)
    return result


def _steps(db, item_ids):
    result = {}
    if not item_ids:
        return result
    marks = ','.join('?' for _ in item_ids)
    for row in db.execute(f'SELECT * FROM organization_steps WHERE item_id IN ({marks}) ORDER BY item_id, position', tuple(item_ids)):
        result.setdefault(row['item_id'], []).append({'id': row['id'], 'title': row['title'], 'status': row['status']})
    return result


def _chats(db, item_ids, limit=MAX_CHATS_IN_TREE):
    result = {}
    if not item_ids:
        return result
    marks = ','.join('?' for _ in item_ids)
    for row in db.execute(f'''SELECT l.item_id, l.is_primary, c.id, c.title, c.updated_at, c.archived, c.provider, c.model
            FROM organization_chats l JOIN chats c ON c.id=l.chat_id WHERE l.item_id IN ({marks})
            ORDER BY l.is_primary DESC, c.updated_at DESC''', tuple(item_ids)):
        bucket = result.setdefault(row['item_id'], [])
        bucket.append({'id': row['id'], 'title': row['title'], 'updated_at': row['updated_at'], 'primary': bool(row['is_primary']),
                       'archived': bool(row['archived']), 'provider': row['provider'], 'model': row['model']})
    return {k: v[:limit] if limit else v for k, v in result.items()}


def _attention(goal):
    """Only a current, explicit request can identify who is expected to act."""
    if goal['state'] == 'done' or goal['archived']:
        return None
    latest = goal.get('latest')
    if goal['state'] in ('waiting', 'blocked') or goal['waiting_on']:
        return wait_type(goal)
    states = {c['status'] for c in (latest or {}).get('checks', [])}
    if 'failed' in states or 'not_run' in states:
        return 'failed' if 'failed' in states else 'verify'
    if latest and not latest['pending'] and (latest['changes'] or 'passed' in states):
        return 'review'
    return None


def _goal(row, closeouts, steps, chats):
    goal = {k: row[k] for k in ('id', 'project_id', 'title', 'state', 'workstream', 'next_action', 'waiting_on', 'result',
                                'revision', 'created_at', 'updated_at')}
    goal['archived'] = bool(row['archived'])
    goal['steps'] = steps.get(row['id'], [])
    goal['progress'] = {'done': sum(s['status'] == 'done' for s in goal['steps']), 'total': len(goal['steps'])}
    goal['chats'] = chats.get(row['id'], [])
    goal['latest'] = (closeouts.get(row['id']) or [None])[0]
    goal['activity_at'] = max([goal['updated_at']] + [c['updated_at'] for c in goal['chats']] +
                              ([goal['latest']['created_at']] if goal['latest'] else []))
    goal['substantive'] = bool(goal['workstream'] or goal['state'] != 'triage' or goal['next_action'] or goal['waiting_on']
                               or goal['steps'] or goal['latest'] or len(goal['chats']) > 1)
    goal.update(followup_preview(goal))
    goal['attention'] = _attention(goal)
    work_review.apply_time(goal)
    return goal


def _sort_goals(goals):
    rank = {'you': 0, 'user': 0, 'external': 0, 'failed': 0, 'verify': 0, 'review': 1, None: 2}
    newest = sorted(goals, key=lambda g: g['activity_at'], reverse=True)
    return sorted(newest, key=lambda g: (g['state'] == 'done', rank[g['attention']]))


class WorkTree:
    def __init__(self, store):
        self.store, self.org = store, store.organization
        with self.org.connection(True) as db:
            ensure_schema(db)

    # ------------------------------------------------------------------ reads
    def _goals(self, db, project_id=None, *, include_archived=False, item_ids=None):
        where, args = [], []
        if project_id:
            where.append('project_id=?'); args.append(project_id)
        if not include_archived:
            where.append('archived=0')
        if item_ids is not None:
            if not item_ids:
                return []
            where.append('id IN (' + ','.join('?' for _ in item_ids) + ')'); args.extend(item_ids)
        rows = db.execute('SELECT * FROM organization_items' + (' WHERE ' + ' AND '.join(where) if where else ''), tuple(args)).fetchall()
        ids = [r['id'] for r in rows]
        closeouts, steps, chats = _closeout_rows(db, ids), _steps(db, ids), _chats(db, ids)
        return [_goal(r, closeouts, steps, chats) for r in rows]

    def tree(self, project_id):
        project_id = identity(project_id)
        with self.org.connection() as db:
            project = db.execute('SELECT id,name,path FROM projects WHERE id=?', (project_id,)).fetchone()
            if project is None:
                raise OrganizationError('not_found', '项目不存在。', 404)
            goals = self._goals(db, project_id)
            streams = [dict(r) for r in db.execute('''SELECT * FROM organization_workstreams WHERE project_id=? AND archived=0
                ORDER BY position, created_at''', (project_id,))]
            import_available = (Path(project['path']) / 'status' / 'work_items.json').is_file()
        by_title = {s['title']: dict(s, archived=bool(s['archived']), goals=[], implicit=False) for s in streams}
        substantive = [g for g in goals if g['substantive']]
        loose = [g for g in goals if not g['substantive']]
        unassigned = []
        for goal in substantive:
            title = goal['workstream']
            if title and title not in by_title:
                # Set by an assistant/older UI but not yet a saved workstream: shown, can be confirmed.
                by_title[title] = {'id': None, 'project_id': project_id, 'title': title, 'summary': '', 'origin': 'implicit',
                                   'implicit': True, 'goals': [], 'position': 10_000}
            (by_title[title]['goals'] if title else unassigned).append(goal)
        workstreams = sorted(by_title.values(), key=lambda s: (s.get('position', 0), s['title']))
        for stream in workstreams:
            stream['goals'] = _sort_goals(stream['goals'])
            open_goals = [g for g in stream['goals'] if g['state'] != 'done']
            stream['counts'] = {'goals': len(stream['goals']), 'open': len(open_goals), 'done': len(stream['goals']) - len(open_goals),
                                'you': sum(g['attention'] == 'you' for g in stream['goals']),
                                **{k: sum(g['attention'] == k for g in stream['goals']) for k in ('user','external','failed','verify')},
                                'review': sum(g['attention'] == 'review' for g in stream['goals'])}
            stream['activity_at'] = max([g['activity_at'] for g in stream['goals']] or [stream.get('updated_at', '')])
        mode = 'workstreams' if workstreams or len(substantive) > FLAT_GOAL_LIMIT else 'flat'
        loose.sort(key=lambda g: g['activity_at'], reverse=True)
        return {'project': {'id': project['id'], 'name': project['name']}, 'mode': mode, 'flat_limit': FLAT_GOAL_LIMIT,
                'workstreams': workstreams, 'unassigned': _sort_goals(unassigned),
                'loose': [{k: g[k] for k in ('id', 'title', 'revision', 'activity_at', 'chats', 'state')} for g in loose[:200]],
                'loose_total': len(loose), 'import_available': import_available,
                'inbox': self._inbox_from(goals, project['name'])}

    @staticmethod
    def _inbox_from(goals, project_name=None, names=None):
        from datetime import datetime, timedelta, timezone
        cutoff = (datetime.now(timezone.utc) - timedelta(days=ATTENTION_DAYS)).isoformat()
        rows = []
        for goal in goals:
            if not goal['attention'] or not goal['substantive'] or (goal['attention'] == 'review' and goal['activity_at'] < cutoff):
                continue
            rows.append({'id': goal['id'], 'project_id': goal['project_id'],
                         'project_name': project_name or (names or {}).get(goal['project_id'], ''),
                         'title': goal['title'], 'revision': goal['revision'], 'attention': goal['attention'],
                         'state': goal['state'], 'workstream': goal['workstream'], 'next_action': goal['next_action'],
                         'wait_origin': goal['wait_origin'], 'check_counts': goal['check_counts'],
                         'waiting_on': goal['waiting_on'], 'latest': goal['latest'], 'progress': goal['progress'],
                         'chat_id': goal['chats'][0]['id'] if goal['chats'] else None, 'activity_at': goal['activity_at']})
        rows.sort(key=lambda r: r['activity_at'], reverse=True)
        rows.sort(key=lambda r: r['attention'] == 'review')
        return rows

    def inbox(self, project_id=None, limit=40):
        with self.org.connection() as db:
            if project_id:
                self.org.project(db, identity(project_id))
            names = {r['id']: r['name'] for r in db.execute('SELECT id,name FROM projects')}
            goals = self._goals(db, project_id or None)
        rows = self._inbox_from(goals, names=names)
        return {'items': rows[:limit], 'total': len(rows)}

    def goal(self, item_id, closeout_limit=12, *, versions=False):
        item_id = identity(item_id)
        with self.org.connection() as db:
            row = self.org.row(db, item_id)
            closeouts = _closeout_rows(db, [item_id], closeout_limit,
                                       versions=VersionCheck(self.store,db) if versions else None)
            goal = _goal(row, closeouts, _steps(db, [item_id]), _chats(db, [item_id], limit=0))
            goal['closeouts'] = closeouts.get(item_id, [])
            goal['project_name'] = db.execute('SELECT name FROM projects WHERE id=?', (row['project_id'],)).fetchone()[0]
            goal['workstreams'] = [r['title'] for r in db.execute(
                'SELECT title FROM organization_workstreams WHERE project_id=? AND archived=0 ORDER BY position, created_at', (row['project_id'],))]
        return {'goal': goal}

    # ------------------------------------------------------------------ writes
    def _audited(self, item_id, revision, operation, apply, actor='user', *, db=None):
        """Run apply(db, row) on one goal with revision check, revision bump and an audit event."""
        with (self.org.connection(True) if db is None else nullcontext(db)) as db:
            row = self.org.checked(db, item_id, revision) if revision is not None else self.org.row(db, item_id)
            before = self.org.snapshot(db, row['id'])
            apply(db, row)
            self.org.bump(db, row['id'])
            self.org.event(db, row['id'], operation, before, actor=actor)
            return self.org.public_item(db, self.org.row(db, row['id']))

    def save_workstream(self, body):
        if 'id' in body:
            keys(body, {'id', 'title', 'summary', 'archived', 'position'}, {'id'})
            with self.org.connection(True) as db:
                row = db.execute('SELECT * FROM organization_workstreams WHERE id=?', (identity(body['id']),)).fetchone()
                if row is None:
                    raise OrganizationError('not_found', '工作线不存在。', 404)
                values = {}
                if 'title' in body:
                    values['title'] = text(body['title'], '工作线名称', 100, False)
                if 'summary' in body:
                    values['summary'] = text(body['summary'], '工作线说明', 2000)
                if 'archived' in body:
                    if type(body['archived']) is not bool:
                        raise OrganizationError('arguments', 'archived 必须是布尔值。')
                    values['archived'] = int(body['archived'])
                if 'position' in body:
                    if type(body['position']) is not int:
                        raise OrganizationError('arguments', 'position 须为整数。')
                    values['position'] = body['position']
                if 'title' in values and values['title'] != row['title']:
                    if db.execute('SELECT 1 FROM organization_workstreams WHERE project_id=? AND title=? AND id<>?',
                                  (row['project_id'], values['title'], row['id'])).fetchone():
                        raise OrganizationError('conflict', '同名工作线已存在。', 409)
                    for goal in db.execute('SELECT id FROM organization_items WHERE project_id=? AND workstream=?',
                                           (row['project_id'], row['title'])).fetchall():
                        before = self.org.snapshot(db, goal['id'])
                        db.execute('UPDATE organization_items SET workstream=? WHERE id=?', (values['title'], goal['id']))
                        self.org.bump(db, goal['id'])
                        self.org.event(db, goal['id'], 'workstream_rename', before)
                if values.get('archived'):
                    # Archiving a line returns its goals to "未归线"; goals themselves stay.
                    for goal in db.execute('SELECT id FROM organization_items WHERE project_id=? AND workstream=?',
                                           (row['project_id'], values.get('title', row['title']))).fetchall():
                        before = self.org.snapshot(db, goal['id'])
                        db.execute("UPDATE organization_items SET workstream='' WHERE id=?", (goal['id'],))
                        self.org.bump(db, goal['id'])
                        self.org.event(db, goal['id'], 'workstream_archive', before)
                if values:
                    values['updated_at'] = now()
                    db.execute('UPDATE organization_workstreams SET ' + ','.join(k + '=?' for k in values) + ' WHERE id=?',
                               (*values.values(), row['id']))
                return {'workstream': dict(db.execute('SELECT * FROM organization_workstreams WHERE id=?', (row['id'],)).fetchone())}
        keys(body, {'project_id', 'title', 'summary', 'origin'}, {'project_id', 'title'})
        origin = body.get('origin', 'user')
        if origin not in ('user', 'assistant', 'import'):
            raise OrganizationError('arguments', '工作线来源无效。')
        with self.org.connection(True) as db:
            return {'workstream': self._create_stream(db, identity(body['project_id']), text(body['title'], '工作线名称', 100, False),
                                                      text(body.get('summary', ''), '工作线说明', 2000), origin)}

    def _create_stream(self, db, project_id, title, summary='', origin='user'):
        self.org.project(db, project_id)
        existing = db.execute('SELECT * FROM organization_workstreams WHERE project_id=? AND title=?', (project_id, title)).fetchone()
        if existing is not None:
            if existing['archived']:
                db.execute('UPDATE organization_workstreams SET archived=0,updated_at=? WHERE id=?', (now(), existing['id']))
            return dict(db.execute('SELECT * FROM organization_workstreams WHERE id=?', (existing['id'],)).fetchone())
        position = db.execute('SELECT coalesce(max(position),0)+1 FROM organization_workstreams WHERE project_id=?', (project_id,)).fetchone()[0]
        stamp = now()
        row = {'id': uuid.uuid4().hex, 'project_id': project_id, 'title': title, 'summary': summary, 'origin': origin,
               'position': position, 'archived': 0, 'created_at': stamp, 'updated_at': stamp}
        db.execute('INSERT INTO organization_workstreams (' + ','.join(row) + ') VALUES (' + ','.join('?' for _ in row) + ')', tuple(row.values()))
        return row

    def import_workstreams(self, body):
        """Create workstreams from the project's status/work_items.json groups (titles only)."""
        keys(body, {'project_id'}, {'project_id'})
        with self.org.connection(True) as db:
            project = db.execute('SELECT * FROM projects WHERE id=?', (identity(body['project_id']),)).fetchone()
            if project is None:
                raise OrganizationError('not_found', '项目不存在。', 404)
            source = Path(project['path']) / 'status' / 'work_items.json'
            try:
                data = json.loads(source.read_text(encoding='utf-8'))
                rows = data['work_items'] if isinstance(data, dict) else []
            except (OSError, ValueError, KeyError):
                raise OrganizationError('arguments', '项目没有可读取的 status/work_items.json。') from None
            groups = {}
            for item in rows if isinstance(rows, list) else []:
                if isinstance(item, dict) and isinstance(item.get('workstream'), str) and item['workstream'].strip():
                    groups.setdefault(item['workstream'].strip()[:100], []).append(
                        (str(item.get('id', '')) + ' ' + str(item.get('title', ''))).strip())
            created = [self._create_stream(db, project['id'], title, ('包含：' + '；'.join(members))[:2000], 'import')
                       for title, members in groups.items()]
            return {'created': len(created), 'workstreams': created}

    def move_goal(self, body):
        keys(body, {'id', 'revision', 'workstream'}, {'id', 'revision', 'workstream'})
        title = text(body['workstream'], '工作线', 100)

        def apply(db, row):
            if title:
                self._create_stream(db, row['project_id'], title, origin='user')
            db.execute('UPDATE organization_items SET workstream=? WHERE id=?', (title, row['id']))
            if row['state'] == 'triage':
                # Filing a goal by hand means it is real work, not an auto-created chat placeholder.
                db.execute("UPDATE organization_items SET state='active' WHERE id=?", (row['id'],))
        return {'item': self._audited(body['id'], body['revision'], 'workstream_move', apply)}

    def accept(self, body):
        keys(body, {'id', 'revision', 'result'}, {'id', 'revision'})

        def apply(db, row):
            result = text(body.get('result', ''), '结果', 16000)
            if not result:
                latest = (_closeout_rows(db, [row['id']]).get(row['id']) or [None])[0]
                result = (latest['summary'] if latest else '') or '用户已验收。'
            db.execute("UPDATE organization_items SET state='done',result=?,waiting_on='' WHERE id=?", ('[用户验收] ' + result[:15990], row['id']))
        return {'item': self._audited(body['id'], body['revision'], 'accept', apply)}

    def reopen(self, body):
        keys(body, {'id', 'revision'}, {'id', 'revision'})
        return {'item': self._audited(body['id'], body['revision'], 'reopen',
                                      lambda db, row: db.execute("UPDATE organization_items SET state='active' WHERE id=?", (row['id'],)))}

    @staticmethod
    def _plan(steps):
        if not isinstance(steps, list):
            raise OrganizationError('arguments', '计划须为步骤列表。')
        clean = []
        for step in steps:
            if not isinstance(step, dict) or set(step) - {'title', 'status'} or 'title' not in step:
                raise OrganizationError('arguments', '每一步须为 {title, status}。')
            status = step.get('status', 'pending')
            if status not in STEP_STATES:
                raise OrganizationError('arguments', '步骤状态须为 pending/active/done/blocked。')
            clean.append((text(step['title'], '步骤', 200, False), status))
        return clean

    def set_plan(self, item_id, steps, revision=None, actor='user'):
        clean = self._plan(steps)

        def apply(db, row):
            db.execute('DELETE FROM organization_steps WHERE item_id=?', (row['id'],))
            stamp = now()
            for position, (title, status) in enumerate(clean):
                db.execute('INSERT INTO organization_steps VALUES (?,?,?,?,?,?)', (uuid.uuid4().hex, row['id'], position, title, status, stamp))
            if clean and row['state'] == 'triage':
                db.execute("UPDATE organization_items SET state='active' WHERE id=?", (row['id'],))
        return self._audited(item_id, revision, 'plan', apply, actor=actor)

    def plan(self, body):
        keys(body, {'id', 'revision', 'steps'}, {'id', 'revision', 'steps'})
        return {'item': self.set_plan(body['id'], body['steps'], body['revision'])}

    def apply_closeout(self, item_id, payload, *, db=None):
        """Assistant closeout → goal next step / pending / state. Never marks a goal done."""
        def apply(db, row):
            previous = db.execute('SELECT payload FROM task_closeouts WHERE item_id=? ORDER BY created_at DESC, id DESC LIMIT 1 OFFSET 1', (item_id,)).fetchone()
            prior = json.loads(previous['payload']) if previous else {}
            carried = '；'.join(pending_lines(prior))[:2000]
            manual = (row['state'] == 'blocked' or (row['waiting_on'] and row['waiting_on'] != carried)
                      or (row['state'] == 'waiting' and not carried))
            values = {}
            if not manual:
                pending = pending_lines(payload)
                values.update(waiting_on='；'.join(pending)[:2000], state='waiting' if pending else 'active')
            if payload.get('next_action', '').strip():
                values['next_action'] = payload['next_action'].strip()[:4000]
            elif row['next_action'] and row['next_action'] == prior.get('next_action', '')[:4000]:
                values['next_action'] = ''
            if values:
                db.execute('UPDATE organization_items SET ' + ','.join(k + '=?' for k in values) + ' WHERE id=?', (*values.values(), row['id']))
        return self._audited(item_id, None, 'closeout', apply, actor='assistant', db=db)


GET_ROUTES = ('/api/work-tree', '/api/work-inbox', '/api/work-goal')
POST_ROUTES = ('/api/workstream', '/api/workstreams/import', '/api/work-goal/move', '/api/work-goal/accept',
               '/api/work-goal/reopen', '/api/work-goal/plan')


def http_get(app, path, raw_query):
    from urllib.parse import parse_qs
    q = {k: v[-1] for k, v in parse_qs(raw_query, keep_blank_values=True, max_num_fields=10).items()}
    tree = app.store.work_tree
    if path == '/api/work-tree':
        keys(q, {'project_id'}, {'project_id'})
        return tree.tree(q['project_id'])
    if path == '/api/work-inbox':
        keys(q, {'project_id'})
        return tree.inbox(q.get('project_id') or None)
    keys(q, {'id','versions'}, {'id'})
    return tree.goal(q['id'], versions=q.get('versions')=='1')


def http_post(app, path, body):
    tree = app.store.work_tree
    return {'/api/workstream': tree.save_workstream, '/api/workstreams/import': tree.import_workstreams,
            '/api/work-goal/move': tree.move_goal, '/api/work-goal/accept': tree.accept,
            '/api/work-goal/reopen': tree.reopen, '/api/work-goal/plan': tree.plan}[path](body)
