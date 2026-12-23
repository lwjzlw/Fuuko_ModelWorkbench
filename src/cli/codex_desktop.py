"""Local Codex Desktop threads, separate from MW-owned CLI conversations.

Only list/read and append to the native queue. A second app-server cannot infer
whether the Desktop writer is idle or interrupt it. Never resume, fork, mirror
into MW chats, or open a listener on the network.
"""
from __future__ import annotations

from contextlib import contextmanager, closing
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import time
import uuid

import cli_adapter_common as common
import cli_codex
import codex_desktop_history as history

_ID = re.compile(r'codex:([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})')
_REQUEST = re.compile(r'[a-zA-Z0-9_-]{16,100}')
_FILTER = dict(currentAccountOnly=True, archived=False, sourceKinds=['vscode'], useStateDbOnly=True)
_ORIGINS = ('Codex Desktop', 'codex_work_desktop')
_READ = {'thread/list', 'thread/queue/list', 'thread/turns/list', 'thread/items/list', 'thread/read'}


class DesktopError(ValueError):
    """Public message only. Neither upstream errors nor thread paths cross the bridge."""
    def __init__(self, message, status=400):
        self.status = status
        super().__init__(message)


def _thread(value):
    match = isinstance(value, str) and _ID.fullmatch(value)
    if not match:
        raise DesktopError('请选择本机 Codex 会话。')
    return match[1]


def _integer(value, low, high):
    if not re.fullmatch('[0-9]{1,9}', str(value)) or not low <= int(value) <= high:
        raise DesktopError('分页参数无效。')
    return int(value)


def _is_desktop(row):
    return (row.get('originator') in _ORIGINS and row.get('source') == 'vscode'
            and row.get('modelProvider') == 'openai'
            and row.get('threadSource') in (None, 'user')
            and not any(row.get(k) for k in ('parentThreadId','attachedToThreadId','agentRole','archived','ephemeral'))
            and _ID.fullmatch('codex:' + str(row.get('id', ''))))


def _directory(raw):
    # Windows sometimes returns the extended-length spelling for the same cwd.
    name = str(raw or '').removeprefix('\\\\?\\')
    if name.startswith('UNC\\'):
        name = '\\\\' + name[4:]
    return os.path.normcase(os.path.normpath(name)) if os.path.isabs(name) else ''


def _project_roots(projects):
    roots = [(_directory(p.get('path')), p) for p in projects if p.get('path')]
    return sorted(((d, p) for d, p in roots if d), key=lambda pair: -len(pair[0]))


def _header(row, roots):
    directory = _directory(row.get('cwd'))
    project = next((p for root, p in roots if directory == root or directory.startswith(root.rstrip(os.sep) + os.sep)), {})
    if project.get('archived') or project.get('kind') == 'auxiliary':
        return None
    title = row.get('name') or row.get('preview') or ''
    if not isinstance(title, str) or title.lstrip().startswith(('# AGENTS.md', '<environment_context>', '<INSTRUCTIONS>')):
        title = ''
    updated = row.get('updatedAt') or row.get('createdAt') or 0
    return dict(id='codex:' + row['id'], native_codex=True, provider='codex_desktop',
                title=' '.join(title.split())[:200] or 'Codex 会话',
                model=row.get('model') or 'Codex', project_id=project.get('id') or '',
                project_name=project.get('name') or os.path.basename(str(row.get('cwd') or '').rstrip('/\\')) or '本机 Codex',
                updated_at=datetime.fromtimestamp(updated, timezone.utc).isoformat())


class NativeSession:
    """One serialized stdio session, opened on demand and retired on idle or account change."""
    def __init__(self):
        self.process = self.rpc = self.timer = None
        self.lock = threading.RLock()
        self.last_use = 0
        self.signature = None

    @staticmethod
    def available():
        return bool(cli_codex.find_codex())

    def _start(self):
        cmd = cli_codex.find_codex()
        if not cmd:
            raise DesktopError('未找到本机 Codex，请安装或打开桌面版。', 503)
        env = {k:v for k,v in common.isolated_environment().items()
               if k.upper() == 'CODEX_HOME' or not k.upper().startswith(('CODEX_', 'CHATGPT_', 'MW_'))}
        env.update(GIT_ALLOW_PROTOCOL='file', GIT_TERMINAL_PROMPT='0')
        cmd += ['app-server','--listen','stdio://','-c','analytics.enabled=false','--disable','plugins','--disable','apps']
        self.process = common.JsonProcess(cmd, tempfile.gettempdir(), env)
        self.rpc = cli_codex.RPC(self.process, lambda *_: None, lambda *_: {
            'error': {'code': -32601, 'message': 'Only thread history and queue are available'}})
        self.rpc.call('initialize', {'clientInfo': {'name':'model_workbench','version':cli_codex.CLIENT_VERSION},
                                     'capabilities': {'experimentalApi': True}}, 10)
        self.process.send({'method':'initialized', 'params':{}})

    def _retire(self):
        with self.lock:
            self.timer = None
            if time.monotonic() - self.last_use >= 55:
                self.close()
            else:
                self._schedule()

    def _schedule(self):
        if self.timer is None:
            self.timer = threading.Timer(60, self._retire)
            self.timer.daemon = True
            self.timer.start()

    def close(self):
        with self.lock:
            if self.timer:
                self.timer.cancel()
                self.timer = None
            if self.process:
                process, self.process, self.rpc = self.process, None, None
                process.close()

    @contextmanager
    def connection(self):
        with self.lock:
            try:
                auth = Path(os.getenv('CODEX_HOME') or Path.home()/'.codex')/'auth.json'
                stamp = auth.stat().st_mtime_ns if auth.is_file() else None
                if self.process and (self.signature != stamp or self.process.process.poll() is not None):
                    self.close()
                if not self.process:
                    self.signature = stamp
                    self._start()
                self.last_use = time.monotonic()
                self._schedule()
                account = self.rpc.call('account/read', {'refreshToken': False}, 6).get('account') or {}
                if account.get('type') != 'chatgpt':
                    raise DesktopError('请先用 ChatGPT 账号登录本机 Codex。', 403)

                def call(method, **params):
                    if method not in _READ and method != 'thread/queue/add':
                        raise DesktopError('不支持此 Codex 操作。')
                    remaining = self.last_use + 22 - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError
                    return self.rpc.call(method, params, min(10, remaining))

                yield call
            except DesktopError:
                raise
            except (RuntimeError, OSError, ValueError, KeyError, TypeError, OverflowError, AttributeError):
                self.close()
                raise DesktopError('本机 Codex 未能读取会话，请确认已登录并更新桌面端。', 503) from None


class DesktopCodex:
    def __init__(self, data_dir, projects, session=None):
        self.path = Path(data_dir)/'codex-desktop-requests.sqlite3'
        self.projects = projects
        self.session = session or NativeSession()
        self.write_lock = threading.Lock()

    def close(self):
        self.session.close()

    def available(self):
        return self.session.available()

    def threads(self, query):
        if set(query) - {'offset', 'limit', 'project_id', 'q'}:
            raise DesktopError('查询字段无效。')
        limit = _integer(query.get('limit', 30), 1, 100)
        offset = _integer(query.get('offset', 0), 0, 1000000)
        project = query.get('project_id')
        search = query.get('q','').strip().casefold()
        roots = _project_roots(self.projects())
        rows, seen = [], set()
        with self.session.connection() as call:
            cursor = None
            while len(rows) <= offset + limit:
                page = call('thread/list', **_FILTER, limit=100, cursor=cursor, sortKey='updated_at', sortDirection='desc')
                for raw in page['data']:
                    if not _is_desktop(raw):
                        continue
                    item = _header(raw, roots)
                    if not item or (project and item['project_id'] != project):
                        continue
                    if search and search not in (item['title'] + ' ' + item['project_name'] + ' ' + item['model']).casefold():
                        continue
                    rows.append(item)
                cursor = page.get('nextCursor')
                if not cursor or cursor in seen:
                    break
                seen.add(cursor)
        end = offset + limit
        return {'chats':rows[offset:end], 'next_offset': end if len(rows) > end else None}

    def _resolve(self, call, identity):
        page = call('thread/list', **_FILTER, includedThreadIds=[identity])
        roots = _project_roots(self.projects())
        for row in page['data']:
            if row.get('id') == identity and _is_desktop(row):
                header = _header(row, roots)
                if header:
                    return header
        raise DesktopError('会话已归档、不可用或不属于当前桌面账号。', 404)

    def thread(self, query):
        if set(query) - {'id','limit'}:
            raise DesktopError('查询字段无效。')
        identity = _thread(query.get('id'))
        limit = _integer(query.get('limit', 12), 1, 100)
        with self.session.connection() as call:
            item = self._resolve(call, identity)
            item.update(history.history(call, identity, limit=limit))
            item['can_open'] = hasattr(os, 'startfile')
        return {'chat':item}

    def open_on_pc(self, body):
        if set(body) != {'chat_id'} or not hasattr(os, 'startfile'):
            raise DesktopError('此电脑不支持打开 Codex 桌面会话。')
        identity = _thread(body['chat_id'])
        with self.session.connection() as call:
            self._resolve(call, identity)
            # Only a validated UUID goes into this fixed, prompt-free app link.
            try:
                os.startfile('codex://threads/' + identity)
            except OSError:
                raise DesktopError('无法打开会话，请检查电脑上的 Codex 桌面版。') from None
        return {'opened':True}

    def queue(self, body):
        if set(body) - {'chat_id','text','request_id','check_only'} or type(body.get('check_only',False)) is not bool:
            raise DesktopError('请求字段无效。')
        identity = _thread(body.get('chat_id'))
        text, request = body.get('text'), body.get('request_id')
        if not isinstance(text, str) or not text.strip() or len(text) > 64000 or '\x00' in text:
            raise DesktopError('请输入 1 至 64000 字的文字。')
        if not isinstance(request, str) or not _REQUEST.fullmatch(request):
            raise DesktopError('请求编号无效。')
        fingerprint = hashlib.sha256((identity + '\n' + text).encode('utf-8')).hexdigest()
        with self.write_lock, self.session.connection() as call:
            self._resolve(call, identity)
            with closing(sqlite3.connect(self.path, timeout=5)) as db:
                with db:
                    db.execute('CREATE TABLE IF NOT EXISTS submissions (request TEXT PRIMARY KEY, '
                               'fingerprint TEXT NOT NULL, client_id TEXT NOT NULL, sent INTEGER NOT NULL)')
                    old = db.execute('SELECT fingerprint,client_id,sent FROM submissions WHERE request=?',
                                     (request,)).fetchone()
                    if old:
                        if old[0] != fingerprint:
                            raise DesktopError('此请求编号已用于另一条消息。', 409)
                        client_id = old[1]
                    else:
                        if body.get('check_only'):
                            raise DesktopError('未找到本次发送回执，请先同步核对。', 409)
                        client_id = str(uuid.uuid4())
                        db.execute('INSERT INTO submissions VALUES (?,?,?,0)', (request, fingerprint, client_id))
                # Persist pending BEFORE submitting. Even the same clientUserMessageId
                # is not idempotent in Codex. Lost responses may only be reconciled.
                if old:
                    confirmed = old[2] or history.contains_client_id(call, identity, client_id)
                else:
                    result = call('thread/queue/add', threadId=identity, clientUserMessageId=client_id,
                                  input=[{'type':'text','text':text}])
                    confirmed = (result.get('queuedSubmission') or {}).get('clientUserMessageId') == client_id
                if not confirmed:
                    raise DesktopError('尚未确认排队结果，请同步后核对，不要重复发送。', 409)
                if not old or not old[2]:
                    with db:
                        db.execute('UPDATE submissions SET sent=1 WHERE request=?', (request,))
        return {'queued':True, 'client_id':client_id}
