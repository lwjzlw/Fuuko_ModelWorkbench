"""Durable, host-owned records for one-level synchronous delegation.

This database contains public task packages/results only. It never stores native
model traces, credentials, or a workbench API token. Reservations are deliberately
not refunded: unavailable usage must not appear to cost zero model steps.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import uuid


ACTIVE = frozenset({'queued', 'running', 'stopping'})
TERMINAL = frozenset({'returned', 'failed', 'cancelled', 'budget_exhausted',
                      'interrupted', 'needs_input'})
REVIEW_VERDICTS = frozenset({'accepted', 'rejected', 'needs_revision'})


class DelegationError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


class DelegationStore:
    def __init__(self, data_dir):
        self.path = Path(data_dir).resolve() / 'delegations.sqlite3'
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS delegations (
                    id TEXT PRIMARY KEY,
                    parent_run_id TEXT NOT NULL, parent_chat_id TEXT NOT NULL,
                    parent_message_id TEXT NOT NULL, parent_tool_call_id TEXT NOT NULL,
                    project_id TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL,
                    endpoint_fingerprint TEXT NOT NULL, generation TEXT NOT NULL,
                    child_run_id TEXT NOT NULL UNIQUE, child_chat_id TEXT NOT NULL DEFAULT '',
                    child_message_id TEXT NOT NULL DEFAULT '',
                    request_hash TEXT NOT NULL, request_json TEXT NOT NULL,
                    allocated_steps INTEGER NOT NULL, status TEXT NOT NULL,
                    cancel_requested INTEGER NOT NULL DEFAULT 0,
                    parent_cancelled INTEGER NOT NULL DEFAULT 0,
                    stop_reason TEXT NOT NULL DEFAULT '', result_text TEXT NOT NULL DEFAULT '',
                    result_sha256 TEXT NOT NULL DEFAULT '', result_metadata TEXT NOT NULL DEFAULT '{}',
                    delivery_state TEXT NOT NULL DEFAULT 'pending',
                    parent_acceptance TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    UNIQUE(parent_run_id, parent_tool_call_id)
                );
                CREATE INDEX IF NOT EXISTS delegation_parent_chat ON delegations(parent_chat_id, created_at);
                CREATE INDEX IF NOT EXISTS delegation_child_chat ON delegations(child_chat_id);
            ''')
            # Additive migration: older databases keep their rows; a missing
            # review simply reads as pending with no evidence.
            columns = {row['name'] for row in db.execute('PRAGMA table_info(delegations)')}
            if 'review_json' not in columns:
                db.execute("ALTER TABLE delegations ADD COLUMN review_json TEXT NOT NULL DEFAULT '{}'")
            for name, declaration in (('revision_of', "TEXT NOT NULL DEFAULT ''"),
                                      ('root_delegation_id', "TEXT NOT NULL DEFAULT ''"),
                                      ('revision_index', 'INTEGER NOT NULL DEFAULT 0')):
                if name not in columns:
                    db.execute('ALTER TABLE delegations ADD COLUMN '+name+' '+declaration)
            db.execute("UPDATE delegations SET root_delegation_id=id WHERE root_delegation_id=''")
            db.execute('CREATE UNIQUE INDEX IF NOT EXISTS delegation_one_revision '
                       'ON delegations(root_delegation_id) WHERE revision_index=1')

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def decode(row):
        if row is None:
            raise DelegationError('delegation_missing', '找不到该子任务记录。')
        value = dict(row)
        value['request'] = json.loads(value.pop('request_json'))
        value['result_metadata'] = json.loads(value['result_metadata'])
        value['cancel_requested'] = bool(value['cancel_requested'])
        value['parent_cancelled'] = bool(value['parent_cancelled'])
        try:
            value['review'] = json.loads(value.pop('review_json', None) or '{}')
        except ValueError:
            value['review'] = {}
        return value

    def review(self, identity, reviewer, verdict, note, result_sha256, evidence):
        """Record the parent's acceptance of one settled result (compare-and-set).

        reviewer comes from the host (never model arguments). evidence is a list
        of receipts the host has already verified. Execution status, delivery
        and review stay separate columns; review never rewrites the result.
        Later turns of the same parent chat may review with fresh own receipts,
        but source endpoint, exact model and project must remain the same.
        """
        if verdict not in REVIEW_VERDICTS:
            raise DelegationError('review_verdict', '审阅结论须为 accepted、rejected 或 needs_revision。')
        if reviewer.get('mode') != 'full' or reviewer.get('depth', 0) != 0:
            raise DelegationError('delegation_permission', '只有顶层完全访问父任务可以审阅。')
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self.decode(db.execute('SELECT * FROM delegations WHERE id=?', (identity,)).fetchone())
            if any(row[field] != reviewer.get(key) for field, key in
                   (('parent_chat_id','chat_id'),('provider','provider'),('model','model'),('project_id','project_id'),
                    ('endpoint_fingerprint','endpoint_fingerprint'))):
                raise DelegationError('delegation_owner', '只有发起该子任务的父对话（同一来源端点、精确模型和项目）可以审阅。')
            if reviewer.get('chat_id') == row['child_chat_id'] or reviewer.get('run_id') == row['child_run_id']:
                raise DelegationError('delegation_owner', '子任务不能审阅自己的结果。')
            if row['status'] not in TERMINAL or row['delivery_state'] not in ('saved','delivered'):
                raise DelegationError('review_state', '子任务尚未结算并保存结果，不能审阅。')
            if result_sha256 != row['result_sha256']:
                raise DelegationError('delegation_changed', '结果指纹与当前保存的子结果不符；请先重新回读。')
            if verdict == 'accepted':
                if db.execute('SELECT 1 FROM delegations WHERE revision_of=? LIMIT 1',(identity,)).fetchone():
                    raise DelegationError('review_state', '该旧结果已有修订尝试，不能再记为当前已验收；请审阅新尝试自己的结果。')
                if row['status'] != 'returned' or row['result_metadata'].get('parent_must_stop'):
                    raise DelegationError('review_state', '失败、取消、中断或未可靠结算的子任务不能记为 accepted。')
                if not evidence:
                    raise DelegationError('review_evidence', 'accepted 须引用至少一条宿主可核对的父任务验证回执。')
            stamp = now()
            history = list(row['review'].get('history') or [])[-19:]
            entry = {'verdict':verdict,'note':note,'result_sha256':row['result_sha256'],
                     'generation':row['generation'],'child_status':row['status'],
                     'reviewer_run_id':reviewer.get('run_id',''),'reviewer_message_id':reviewer.get('message_id',''),
                     'evidence':evidence,'reviewed_at':stamp}
            history.append(entry)
            changed = db.execute('''UPDATE delegations SET parent_acceptance=?,review_json=?,updated_at=?
                WHERE id=? AND generation=? AND result_sha256=? AND status=?''',
                (verdict,_json({**entry,'history':history}),stamp,identity,row['generation'],
                 row['result_sha256'],row['status'])).rowcount
            if not changed:
                raise DelegationError('delegation_changed', '子任务记录已改变，审阅未保存。')
        return self.get(identity)

    def get(self, identity):
        with self.connection() as db:
            return self.decode(db.execute('SELECT * FROM delegations WHERE id=?', (identity,)).fetchone())

    def prepare(self, parent, call_id, arguments, *, max_children=None, parent_reserve=2):
        """Atomically reserve identity, count, and conservative tree model steps."""
        request_hash = hashlib.sha256(_json(arguments).encode('utf-8')).hexdigest()
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT * FROM delegations WHERE parent_run_id=? AND parent_tool_call_id=?',
                             (parent['run_id'], call_id)).fetchone()
            if old is not None:
                value = self.decode(old)
                if (value['request_hash'] != request_hash
                        or value['parent_chat_id'] != parent['chat_id']
                        or value['parent_message_id'] != parent['message_id']
                        or value['provider'] != parent['provider'] or value['model'] != parent['model']
                        or value['endpoint_fingerprint'] != parent['endpoint_fingerprint']
                        or value['project_id'] != parent['project_id'] or value['revision_index'] != 0):
                    raise DelegationError('delegation_conflict', '同一调用的任务或来源已改变，不能重复启动。')
                return value, False
            siblings = db.execute('SELECT allocated_steps,status,revision_index,parent_cancelled FROM delegations WHERE parent_run_id=?',
                                  (parent['run_id'],)).fetchall()
            if any(row['parent_cancelled'] for row in siblings):
                raise DelegationError('cancelled', '父任务已停止，不再启动子任务。')
            if max_children is not None and sum(row['revision_index'] == 0 for row in siblings) >= max_children:
                raise DelegationError('delegation_limit', '本轮初始子任务已达到显式数量上限。')
            # No default count cap: budget bounds reservations. Sibling write
            # separation is a declared tendency (scope), not a hard partition:
            # the managed write lock and version checks catch actual collisions.
            allocated = sum(row['allocated_steps'] for row in siblings)
            if parent['current_step'] + allocated + arguments['max_steps'] + parent_reserve > parent['max_steps']:
                raise DelegationError('delegation_budget', '剩余步骤不足；须为父任务保留收尾步骤。')
            identity, child_id, generation, stamp = uuid.uuid4().hex, uuid.uuid4().hex, uuid.uuid4().hex, now()
            db.execute('''INSERT INTO delegations
                (id,parent_run_id,parent_chat_id,parent_message_id,parent_tool_call_id,project_id,
                 provider,model,endpoint_fingerprint,generation,child_run_id,request_hash,request_json,
                 allocated_steps,status,created_at,updated_at,root_delegation_id)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (identity,parent['run_id'],parent['chat_id'],parent['message_id'],call_id,parent['project_id'],
                 parent['provider'],parent['model'],parent['endpoint_fingerprint'],generation,child_id,
                 request_hash,_json(arguments),arguments['max_steps'],'queued',stamp,stamp,identity))
            return self.decode(db.execute('SELECT * FROM delegations WHERE id=?', (identity,)).fetchone()), True

    def prepare_revision(self, parent, call_id, arguments, *, parent_reserve=2):
        """Reserve one new attempt without rewriting or refunding its root.

        The host supplies checked arguments/identity. Same-run ownership keeps
        the original budget pool; BEGIN IMMEDIATE linearizes review, cancel,
        competing revision calls and step reservations.
        """
        request_hash = hashlib.sha256(_json({'action':'revise',**arguments}).encode('utf-8')).hexdigest()
        ownership = (('parent_run_id','run_id'),('parent_chat_id','chat_id'),
                     ('parent_message_id','message_id'),('project_id','project_id'),
                     ('provider','provider'),('model','model'),('endpoint_fingerprint','endpoint_fingerprint'))
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT * FROM delegations WHERE parent_run_id=? AND parent_tool_call_id=?',
                             (parent['run_id'],call_id)).fetchone()
            if old is not None:
                replay = self.decode(old)
                if (replay['request_hash'] != request_hash or replay['revision_index'] != 1
                        or any(replay[field] != parent.get(key) for field,key in ownership)):
                    raise DelegationError('delegation_conflict', '同一调用的修订、反馈或来源已改变，不能重复启动。')
                return replay, False
            source = self.decode(db.execute('SELECT * FROM delegations WHERE id=?',
                                           (arguments['delegation_id'],)).fetchone())
            if any(source[field] != parent.get(key) for field,key in ownership):
                raise DelegationError('delegation_owner', '修订仅限同一父运行、对话、来源端点、精确模型和项目。')
            if source['revision_index'] != 0 or source['revision_of']:
                raise DelegationError('delegation_revision_limit', '每个初始子任务最多修订一次，不能继续修订修订结果。')
            if db.execute('SELECT 1 FROM delegations WHERE root_delegation_id=? AND revision_index=1',
                          (source['id'],)).fetchone():
                raise DelegationError('delegation_revision_limit', '该子任务已有一次修订尝试；旧结果和新尝试均保留。')
            siblings = db.execute('SELECT allocated_steps,parent_cancelled FROM delegations WHERE parent_run_id=?',
                                  (parent['run_id'],)).fetchall()
            if (source['parent_cancelled'] or source['cancel_requested'] or source['status'] == 'cancelled'
                    or source['stop_reason'] == 'parent_cancelled' or any(row['parent_cancelled'] for row in siblings)):
                raise DelegationError('cancelled', '已取消的父任务或子任务不能修订。')
            if (source['status'] not in TERMINAL or source['delivery_state'] not in ('saved','delivered')
                    or source['result_metadata'].get('parent_must_stop')
                    or source['stop_reason'] in ('host_restart','child_unsettled')
                    or source['status'] == 'interrupted' and source['stop_reason'] != 'task_timeout'):
                raise DelegationError('delegation_revision_state', '子任务尚未可靠结算保存，不能开始修订。')
            if source['request']['mode'] == 'full' and source['result_metadata'].get('revision_safe') is not True:
                raise DelegationError('delegation_revision_state',
                                      '旧 full 子任务的工作区结算尚未由宿主确认，不能修订；请重新核对，'
                                      '必要时发起新任务，不能自动采用旧副本。')
            digest = hashlib.sha256(source['result_text'].encode('utf-8')).hexdigest()
            review = source['review']
            if arguments['result_sha256'] != source['result_sha256'] or digest != source['result_sha256']:
                raise DelegationError('delegation_changed', '结果指纹与当前保存的子结果不符；请先重新回读。')
            if (source['parent_acceptance'] != 'needs_revision' or review.get('verdict') != 'needs_revision'
                    or review.get('result_sha256') != digest or review.get('generation') != source['generation']):
                raise DelegationError('delegation_revision_review', '须先对当前结果记录 needs_revision 审阅。')
            allocated = sum(row['allocated_steps'] for row in siblings)
            if parent['current_step'] + allocated + arguments['max_steps'] + parent_reserve > parent['max_steps']:
                raise DelegationError('delegation_budget', '剩余步骤不足；修订不退还旧预算，并须保留父任务收尾步骤。')
            request = {key:source['request'][key] for key in ('task','context','mode')}
            if 'scope' in source['request']:
                request['scope'] = source['request']['scope']
            request.update(max_steps=arguments['max_steps'],timeout_seconds=arguments['timeout_seconds'],
                           revision_feedback=arguments['feedback'],revision_result_sha256=digest,
                           revision_result_excerpt=source['result_text'][:6000],
                           revision_result_chars=len(source['result_text']))
            identity,child_id,generation,stamp = uuid.uuid4().hex,uuid.uuid4().hex,uuid.uuid4().hex,now()
            db.execute('''INSERT INTO delegations
                (id,parent_run_id,parent_chat_id,parent_message_id,parent_tool_call_id,project_id,
                 provider,model,endpoint_fingerprint,generation,child_run_id,request_hash,request_json,
                 allocated_steps,status,created_at,updated_at,revision_of,root_delegation_id,revision_index)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (identity,parent['run_id'],parent['chat_id'],parent['message_id'],call_id,parent['project_id'],
                 parent['provider'],parent['model'],parent['endpoint_fingerprint'],generation,child_id,
                 request_hash,_json(request),arguments['max_steps'],'queued',stamp,stamp,source['id'],source['id'],1))
            return self.decode(db.execute('SELECT * FROM delegations WHERE id=?',(identity,)).fetchone()), True

    def attach(self, identity, generation, handle):
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self.decode(db.execute('SELECT * FROM delegations WHERE id=?', (identity,)).fetchone())
            if row['generation'] != generation or handle['run_id'] != row['child_run_id']:
                raise DelegationError('delegation_owner', '子运行身份与预留记录不符。')
            if row['status'] not in ACTIVE:
                raise DelegationError('delegation_state', '子任务已结算，不能附加新运行。')
            db.execute('UPDATE delegations SET child_chat_id=?,child_message_id=?,status=?,updated_at=? WHERE id=?',
                       (handle['chat_id'],handle['message_id'],'stopping' if row['cancel_requested'] else 'running',now(),identity))
        return self.get(identity)

    def finish(self, identity, generation, status, text, metadata, *, stop_reason=''):
        if status not in TERMINAL:
            raise DelegationError('delegation_state', '无效的子任务终态。')
        if not isinstance(text, str) or len(text) > 999000:
            raise DelegationError('delegation_result', '子任务公开结果超过限制。')
        digest = hashlib.sha256(text.encode('utf-8')).hexdigest()
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self.decode(db.execute('SELECT * FROM delegations WHERE id=?', (identity,)).fetchone())
            if row['generation'] != generation:
                raise DelegationError('delegation_owner', '子运行代次已改变。')
            if row['status'] in TERMINAL:
                return row
            db.execute('''UPDATE delegations SET status=?,stop_reason=?,result_text=?,result_sha256=?,
                       result_metadata=?,delivery_state='saved',updated_at=? WHERE id=?''',
                       (status,stop_reason,text,digest,_json(metadata),now(),identity))
        return self.get(identity)

    def cancel_parent(self, parent_run_id):
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('UPDATE delegations SET parent_cancelled=1,updated_at=? WHERE parent_run_id=?',
                       (now(),parent_run_id))
            db.execute("UPDATE delegations SET cancel_requested=1,status='stopping',updated_at=? "
                       "WHERE parent_run_id=? AND status IN ('queued','running','stopping')",(now(),parent_run_id))
            return [self.decode(row) for row in db.execute('SELECT * FROM delegations WHERE parent_run_id=?',
                                                          (parent_run_id,))]

    def mark_delivered(self, identity, parent_run_id):
        with self.connection() as db:
            changed = db.execute("UPDATE delegations SET delivery_state='delivered',updated_at=? "
                                 "WHERE id=? AND parent_run_id=? AND delivery_state IN ('saved','delivered')",
                                 (now(),identity,parent_run_id)).rowcount
            if not changed:
                raise DelegationError('delegation_delivery', '结果尚未保存或不属于此父运行。')

    def recover_interrupted(self):
        """Call once during host startup, before accepting any runs; never replay."""
        text = '工作台上次运行中断；子任务原文和已保存回执保留，不自动重跑。'
        digest = hashlib.sha256(text.encode('utf-8')).hexdigest()
        with self.connection() as db:
            return db.execute("UPDATE delegations SET status='interrupted',stop_reason='host_restart',"
                              "result_text=?,result_sha256=?,delivery_state='saved',updated_at=? "
                              "WHERE status IN ('queued','running','stopping')",(text,digest,now())).rowcount

    def list_for_chat(self, chat_id, *, provider=None, model=None):
        query, args = 'SELECT * FROM delegations WHERE parent_chat_id=?', [chat_id]
        if provider is not None:
            query += ' AND provider=?'
            args.append(provider)
        if model is not None:
            query += ' AND model=?'
            args.append(model)
        with self.connection() as db:
            return [self.decode(row) for row in db.execute(query+' ORDER BY created_at,id',args)]

    def parent_for_chat(self, child_chat_id):
        if not isinstance(child_chat_id,str) or not child_chat_id:
            return None
        with self.connection() as db:
            row=db.execute('SELECT * FROM delegations WHERE child_chat_id=? ORDER BY created_at DESC LIMIT 1',
                           (child_chat_id,)).fetchone()
            return self.decode(row) if row is not None else None
