"""Authenticated, allowlisted loopback sidecar. MW remains the only conversation writer.

Expose through an HTTPS reverse proxy + SSH tunnel, never bind MW itself publicly.
Mutations have a durable at-most-once forwarding journal: an uncertain outcome must
be inspected, not retried with a fresh identity behind the user's back.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import gzip
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import mw

VERSION = '1.12.0'
QUOTA_PARALLEL = 6
GET_ROUTES = {
    '/api/bootstrap': set(), '/api/ping': set(),
    '/api/chats': {'project_id', 'archived'},
    '/api/chats/recent': {'limit', 'offset', 'q', 'archived', 'project_id'},
    '/api/chat': {'id'}, '/api/runs/active': set(), '/api/tool': {'ref'},
    '/api/codex/threads': {'limit', 'offset', 'q', 'project_id'},
    '/api/codex/thread': {'id', 'limit'},
    '/api/run': {'id', 'after'}, '/api/models': {'provider', 'refresh'},
    '/api/model-frequencies': set(), '/api/team/presets': {'project_id'},
    '/api/team/director': {'chat_id', 'provider', 'model'},
    '/api/quota': set(), '/api/remote/status': set(),
    '/api/file': {'chat_id', 'path', 'question_id', 'run_id'},
    '/api/file/ticket': {'chat_id', 'path', 'question_id', 'run_id'},
    '/api/effort': {'provider', 'model'},
}
POST_ROUTES = {
    '/api/session/export': {'chat_id', 'draft'},
    '/api/session/import': {'project_id', 'provider', 'model', 'package'},
    '/api/codex/queue': {'chat_id', 'text'},
    '/api/codex/open': {'chat_id'},
    '/api/chats': {'project_id', 'provider', 'model', 'title'},
    '/api/send': {'chat_id', 'provider', 'model', 'text', 'mode', 'effort', 'attachment_ids', 'team_config',
                  'team_assist', 'team_assist_settings'},
    '/api/team/selection': {'chat_id', 'selection'},
    '/api/team/director': {'chat_id', 'provider', 'model', 'scope', 'revision', 'settings'},
    '/api/run/input': {'run_id', 'text', 'call_id', 'attachment_ids', 'send_now', 'input_id', 'selections', 'custom', 'skipped'},
    '/api/question/draft': {'run_id', 'question_id', 'selections', 'custom'},
    '/api/cancel': {'run_id'},
    '/api/quota': {'action', 'ids', 'key', 'collapsed'},
    '/api/chat/update': {'id', 'title', 'provider', 'model', 'archived', 'effort', 'team_assist'},
}
STATIC_FILES = {'index.html', 'app.js', 'cli-receipts.js', 'style.css', 'manifest.webmanifest', 'sw.js',
                'icon.svg', 'icon-192.png', 'icon-512.png', 'markdown.js', 'release.json', 'markdown.css'}
PROVIDER_KEYS = {'id', 'name', 'label', 'vendor', 'group', 'kind', 'source_kind',
                 'configured', 'model', 'models', 'models_loaded', 'api_source_id', 'capabilities', 'supports_input',
                 'picker_filtered', 'picker_unavailable', 'picker_label', 'picker_source_label', 'picker_group_label',
                 # How a follow-up reaches a running CLI (Kimi interrupts and resends at once, others queue).
                 'supports_images', 'supports_send_now', 'default_send_now', 'send_now_mode', 'supports_steer'}
EFFORT_KEYS = {'provider', 'model', 'executor', 'executor_label', 'default', 'default_label', 'mode', 'current', 'note'}
EFFORT_OPTION_KEYS = {'value', 'label', 'status', 'model'}
MODEL_KEYS = {'id', 'name', 'label', 'capabilities', 'available', 'selectable',
              'recommended', 'verified', 'default', 'family', 'tier', 'capability_source',
              'reason', 'supported', 'disabled', 'picker_brand', 'picker_rank', 'effort_variants', 'default_reasoning_effort'}


class RemoteError(Exception):
    def __init__(self, status, message, code='remote_error'):
        self.status, self.message, self.code = status, message, code


def _wire(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode()


def _receipt_preview(tool, prefix):
    # The source of truth stays on the desktop. An index alone can silently
    # point to another tool after a history edit; also check the content.
    # Question notes read arguments.question and result.answer directly. Their
    # history UI has no lazy details button to recover a clipped interaction.
    if not isinstance(tool, dict) or tool.get('status') == 'waiting' or tool.get('name') == 'ask_user':
        return tool
    data = _wire(tool)
    if len(data) < 1024:
        return tool
    row = dict(tool)
    for key in ('arguments', 'result'):
        value = row.get(key)
        if len(_wire(value)) <= 420:
            continue
        if isinstance(value, dict):
            # Preserve identity, error state and short command captions for collapsed rows.
            row[key] = {k: v[:90] + '…' if isinstance(v, str) and len(v) > 90 else v
                        for k, v in value.items() if k in {
                            'source', 'tool', 'command', 'path', 'file_path', 'description', 'title',
                            'ok', 'success', 'isError', 'exitCode', 'exit_code', 'status', 'error',
                        } and isinstance(v, (str, int, float, bool))}
            row[key]['preview'] = '…'
        else:
            row[key] = (value[:110] if isinstance(value, str) else '') + '…'
    return {**row, 'remote_detail': prefix + '.' + hashlib.sha256(data).hexdigest()[:32]}


def _run_rows(events):
    # A CLI may emit thousands of successive snapshots of the same call.
    # Only coalesce those snapshots. Never skip a question or a non-tool event.
    last, keep = {}, {}
    for index, event in enumerate(events):
        if event.get('type') == 'tool' and event.get('call_id'):
            key = event['call_id']
            previous = last.pop(key, None)
            if event.get('status') != 'waiting':
                if previous is not None:
                    prior = keep.pop(previous)
                    if not event.get('arguments') and prior.get('arguments') and event.get('status') in ('complete', 'error'):
                        event = {**event, 'arguments': prior['arguments']}
                    event = {**prior, **event}
                if event.get('status') == 'running':
                    last[key] = index
        keep[index] = event
    return keep


def mobile_preview(path, query, result, revision=''):
    source = query.get('id', '')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', source):
        return result
    if path == '/api/chat' and isinstance(result.get('chat'), dict):
        chat = result['chat']
        version = hashlib.sha256(_wire(chat)).hexdigest()
        if version == revision:
            return {**{k:v for k,v in result.items() if k != 'chat'}, 'unchanged': True}
        messages = [
            {**m, 'tools': [_receipt_preview(t, f'c.{source}.{i}.{j}') for j,t in enumerate(m['tools'])]}
            if isinstance(m.get('tools'), list) else m for i,m in enumerate(chat.get('messages') or [])
        ]
        return {**result, 'chat': {**chat, 'messages': messages, 'remote_revision': version}}
    if path == '/api/run' and isinstance(result.get('events'), list):
        after = query.get('after', '0')
        if not re.fullmatch(r'[0-9]{1,12}', str(after)):
            return result
        rows = _run_rows(result['events'])
        return {**result, 'events': [
            _receipt_preview(e, f'r.{source}.{after}.{i}') if e.get('type') == 'tool' else e
            for i,e in rows.items()]}
    return result


def clean_models(items):
    return [{k: v for k, v in item.items() if k in MODEL_KEYS} if isinstance(item, dict) else item
            for item in items if isinstance(item, (dict, str))]


def check_team_choice(choice):
    if isinstance(choice, dict):
        if choice == {'mode': 'auto'}:
            return
        if set(choice) == {'mode', 'id'} and choice['mode'] in ('preset', 'history'):
            identity = choice['id']
            if isinstance(identity, str) and 0 < len(identity) <= 100 and identity.isprintable() and identity.strip() == identity:
                return
    raise RemoteError(400, '请选择自动配置、命名预设或历史配置。')


def require_director(client):
    # Earlier MW versions may acknowledge a send/update while ignoring these fields.
    version = str((client.ping or {}).get('version', ''))
    if tuple(int(n) for n in version.split('.') if n.isdigit()) < (0, 6, 74):
        raise RemoteError(409, '电脑后台需更新至 0.6.74 才能使用总监设置。', 'backend_update_required')


def check_director_settings(value):
    # Restrict the payload shape here. MW validates the selected route IDs,
    # reasoning levels and revision against the current catalog and saved state.
    required = {'mode', 'budget', 'note', 'members'}
    if (not isinstance(value, dict) or not required <= set(value) <= required | {'template', 'subagents'}
            or value['mode'] not in ('coordinate', 'participate')
            or value['budget'] not in ('quality', 'balanced', 'save')
            or value.get('template', 'general') not in ('general', 'development', 'research', 'creative')
            or value.get('subagents', 'auto') not in ('auto', 'allow', 'external')
            or not isinstance(value['note'], str) or len(value['note']) > 500
            or not isinstance(value['members'], list)):
        raise RemoteError(400, '总监设置格式无效。')
    seen = set()
    for member in value['members']:
        if (not isinstance(member, dict) or set(member) != {'route_id', 'effort', 'enabled'}
                or not isinstance(member['route_id'], str) or not member['route_id'].strip()
                or member['route_id'] in seen or not isinstance(member['effort'], str)
                or type(member['enabled']) is not bool):
            raise RemoteError(400, '请检查成员、档位和开关。')
        seen.add(member['route_id'])


def public_director(data):
    """Never expose raw model profiles, provider options or team settings."""
    def fields(record, keys):
        return {k: record[k] for k in keys if type(record.get(k)) in (str, bool, int)}

    result = fields(data, ('revision', 'scope', 'name', 'description', 'guide'))
    result['agent_policy'] = fields(data['agent_policy'], ('prefer_external', 'reason'))
    result['tools'] = [entry for entry in data['tools'] if isinstance(entry, str)]
    result['templates'] = [fields(t, ('id', 'name', 'description', 'guide')) for t in data['templates']]
    result['routes'] = [
        {**fields(row, ('route_id', 'label', 'model', 'provider', 'provider_label', 'available')),
         'efforts': [level for level in row['efforts'] if isinstance(level, str)]}
        for row in data['routes']
    ]
    for key in ('settings', 'global_settings', 'defaults'):
        setting = data[key]
        result[key] = {**fields(setting, ('template', 'mode', 'budget', 'subagents', 'note')),
                       'members': [fields(m, ('route_id', 'effort', 'enabled')) for m in setting['members']]}
    return result


class Gateway:
    def __init__(self, data_dir, state_dir, *, autostart=True, client_factory=None, status_client_factory=None):
        self.version, self.started = VERSION, time.monotonic()
        self.data_dir, self.state_dir = Path(data_dir), Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        token_path = self.state_dir / 'access-token.txt'
        if not token_path.exists():
            # Exclusive creation prevents concurrent starts from replacing a paired key.
            try:
                with token_path.open('x', encoding='ascii') as f:
                    f.write(secrets.token_urlsafe(32))
                if os.name != 'nt':
                    token_path.chmod(0o600)
            except FileExistsError:
                pass
        self.token = token_path.read_text(encoding='ascii').strip()
        if len(self.token) < 32:
            raise ValueError('Remote access token must have at least 32 characters.')
        self.client_factory = client_factory or (lambda: mw.Client(self.data_dir, autostart=autostart))
        self.status_client_factory = status_client_factory or (lambda: mw.Client(self.data_dir, autostart=False))
        self.connect_lock = threading.Lock()
        self.write_lock = threading.Lock()
        # Cards refresh independently (MW claims each source once); a small cap keeps a
        # misbehaving page from tying up every gateway thread with slow upstream probes.
        self.quota_slots = threading.BoundedSemaphore(QUOTA_PARALLEL)
        self.auth_lock = threading.Lock()
        self.auth_failures = {}
        self.db_path = self.state_dir / 'requests.sqlite3'
        with self.database() as db:
            db.execute('CREATE TABLE IF NOT EXISTS requests (id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, '
                       'state TEXT NOT NULL, status INTEGER, response TEXT, created REAL NOT NULL)')

    @contextmanager
    def database(self):
        db = sqlite3.connect(self.db_path, timeout=15)
        try:
            with db:
                yield db
        finally:
            db.close()

    def authenticate(self, value, peer):
        now = time.monotonic()
        with self.auth_lock:
            # Bound untrusted address cardinality; trusted proxy overwrites this header.
            self.auth_failures = {k: v for k, v in self.auth_failures.items() if now - v[0] < 60}
            failure = self.auth_failures.get(peer, (now, 0))
            if failure[1] >= 20:
                raise RemoteError(429, '连接口令尝试过多，请稍后再试。', 'rate_limited')
            if not secrets.compare_digest(value.encode(), ('Bearer ' + self.token).encode()):
                if len(self.auth_failures) < 2000 or peer in self.auth_failures:
                    self.auth_failures[peer] = (failure[0], failure[1] + 1)
                raise RemoteError(401, '请输入有效的连接口令。', 'unauthorized')
            self.auth_failures.pop(peer, None)

    def client(self):
        # One connection probe per request discovers MW's rotating local token/port.
        client = self.client_factory()
        with self.connect_lock:
            client.connect()
        return client

    @staticmethod
    def filtered(path, data):
        if path == '/api/bootstrap':
            sources = []
            for original in data.get('providers', []):
                source = {k: v for k, v in original.items() if k in PROVIDER_KEYS}
                source['models'] = clean_models(source.get('models', []))
                if source.get('id') in (data.get('run_preferences') or {}).get('exclude_auto_sources', []):
                    source['exclude_auto'] = True
                # Capabilities are computed locally, no provider keys/URLs/options leave MW.
                try:
                    import cli_registry, providers
                    source['supports_input'] = (cli_registry.capabilities(original)['supports_input']
                                                if providers.is_cli(original) else True)
                except (ImportError, KeyError, ValueError):
                    source['supports_input'] = original.get('kind', 'api') == 'api'
                sources.append(source)
            return {**{k: data[k] for k in ('version', 'default_provider', 'default_model', 'default_mode', 'codex_desktop') if k in data},
                    'remote_version': VERSION, 'providers': sources,
                    'projects': [{k: v for k, v in p.items() if k in {'id', 'name', 'kind', 'archived', 'parent_project_id'}}
                                 for p in data.get('projects', [])]}
        if path == '/api/models':
            result = {'models': clean_models(data.get('models', []))}
            if isinstance(data.get('source_catalogs'), dict):
                result['source_catalogs'] = {source: clean_models(rows) for source, rows in data['source_catalogs'].items()
                                            if isinstance(source, str) and isinstance(rows, list)}
            return result
        if path == '/api/model-frequencies':
            return {'entries': [row for row in data.get('entries', [])
                                if isinstance(row, list) and len(row) == 3 and
                                isinstance(row[0], str) and isinstance(row[1], str) and type(row[2]) is int]}
        if path == '/api/team/presets':
            fields = {'id', 'name', 'created_at', 'updated_at'}
            return {group: [{k: v for k, v in entry.items() if k in fields}
                            for entry in data.get(group, []) if isinstance(entry, dict)]
                    for group in ('presets', 'history')}
        if path == '/api/team/director':
            return public_director(data)
        if path == '/api/effort':
            # Level names and verification status only; no source options or probe errors.
            return {**{k: data[k] for k in EFFORT_KEYS if k in data},
                    'options': [{k: v for k, v in o.items() if k in EFFORT_OPTION_KEYS}
                                for o in data.get('options', []) if isinstance(o, dict)]}
        if path == '/api/ping':
            return {k: data[k] for k in ('ok', 'version', 'busy') if k in data}
        if path == '/api/quota':
            # Share the desktop's account grouping without exporting raw upstream
            # endpoints, internal account fingerprints or provider credentials.
            accounts = []
            for account in data.get('accounts', []):
                item = {k: v for k, v in account.items() if k in {'ids', 'probe_ids', 'members', 'host', 'adapter', 'stale'}}
                item['members'] = [{k: v for k, v in m.items() if k in {'id', 'label', 'kind', 'reference', 'probe_id', 'alias', 'owner_id'}} for m in account.get('members', [])]
                raw = account.get('result')
                allowed = {'adapter', 'balance', 'checked_at', 'error', 'estimate', 'extra', 'host', 'id', 'kind',
                           'link', 'note', 'scope', 'site', 'status', 'title', 'total', 'used', 'used_label', 'windows', 'stale', 'cache_age_seconds'}
                item['result'] = {k: v for k, v in raw.items() if k in allowed} if isinstance(raw, dict) else None
                if item['result'] and item['result'].get('link'):
                    link = urlsplit(item['result']['link'])
                    if link.scheme != 'https' or link.username or link.password:
                        item['result'].pop('link', None)
                accounts.append(item)
            # revision orders overlapping answers; refreshing lists sources still in flight; collapsed are folded card keys.
            extra = {k: data[k] for k in ('updated_at', 'busy', 'stale') if k in data}
            if isinstance(data.get('revision'), int):
                extra['revision'] = data['revision']
            for key in ('refreshing', 'collapsed'):
                if isinstance(data.get(key), list):
                    extra[key] = [value for value in data[key] if isinstance(value, str) and len(value) <= 300]
            return {'accounts': accounts, **extra}
        if path == '/api/chat':
            # Native provider turn state is not needed by a remote display.
            chat = {k: v for k, v in data['chat'].items() if k not in {'native_turns', 'native_state'}}
            selection = chat.get('team_selection')
            if isinstance(selection, dict) and selection.get('mode') == 'chat':
                chat['team_selection'] = {'mode': 'chat', 'name': '本聊天配置'}
            return {**data, 'chat': chat}
        if path in ('/api/codex/threads', '/api/codex/thread'):
            keys = ('id','title','model','project_id','project_name','updated_at','native_codex','provider')
            def header(row):
                return {k:row[k] for k in keys if k in row}
            if path == '/api/codex/threads':
                return {'chats':[header(row) for row in data['chats']], 'next_offset':data.get('next_offset')}
            row = data['chat']
            fields = ('id','role','content','status','phase','created_at','client_id')
            return {'chat':{**header(row),'has_more':bool(row.get('has_more')), 'queue_count':row.get('queue_count',0),
                            'can_open':row.get('can_open') is True,
                            'messages':[{k:m[k] for k in fields if k in m} for m in row['messages']
                                        if m.get('role') in ('user','assistant')]}}
        return data

    def read(self, path, query):
        if path not in GET_ROUTES or set(query) - GET_ROUTES[path]:
            raise RemoteError(404, '手机端不提供此接口。')
        if len(urlencode(query)) > 4000:
            raise RemoteError(400, '查询内容过长。')
        if path == '/api/tool':
            match = re.fullmatch(r'([cr])\.([A-Za-z0-9_-]{1,128})\.([0-9]{1,12})\.([0-9]{1,12})\.([0-9a-f]{32})', query.get('ref', ''))
            if not match:
                raise RemoteError(400, '无效的工具引用。')
            kind, source, first, second, signature = match.groups()
            i, j = int(first), int(second)
            tool = None
            if kind == 'c':
                messages = self.read('/api/chat', {'id': source})['chat'].get('messages') or []
                tools = messages[i].get('tools') if i < len(messages) else None
                if isinstance(tools, list) and j < len(tools):
                    tool = tools[j]
            else:
                events = self.read('/api/run', {'id': source, 'after': first}).get('events') or []
                if j < len(events) and events[j].get('type') == 'tool':
                    tool = _run_rows(events[:j+1])[j]
            if not isinstance(tool, dict) or hashlib.sha256(_wire(tool)).hexdigest()[:32] != signature:
                raise RemoteError(410, '工具记录已变化，请刷新会话。')
            return {'tool': tool}
        if path == '/api/models' and 'refresh' in query and (query['refresh'] != '1' or not query.get('provider')):
            raise RemoteError(400, '请指定要刷新的模型来源。')
        if path == '/api/team/director':
            if query.get('chat_id', '').startswith('codex:') or ('provider' in query) != ('model' in query):
                raise RemoteError(400, '请在工作台聊天中选择总监来源和模型。')
            client = self.client()
            require_director(client)
            return self.filtered(path, client.get(path, query))
        if path == '/api/remote/status':
            from mobile_remote.status import snapshot
            return snapshot(self)
        if path in ('/api/file', '/api/file/ticket') and ('question_id' in query or 'run_id' in query):
            from mobile_remote import files
            # The desktop resolves against its own question ledger, never a path supplied in isolation.
            target = Path(self.client().get('/api/question/file', query)['path'])
            try:
                if path == '/api/file':
                    return files.read(target, None)
                if not hasattr(self, 'tickets'):
                    self.tickets = files.Tickets()
                ticket = self.tickets.issue(target, single=True)
                return {'url': 'api/file/view/' + ticket + '/' + quote(target.name), 'name': target.name,
                        'mime': files.mime_of(target), 'size': target.stat().st_size, 'expires_in': files.TICKET_SECONDS}
            except (OSError, files.FileError):
                raise RemoteError(404, '此提问文件已不可用。', 'file_error') from None
        if path == '/api/file':
            return self.view_file(query.get('chat_id', ''), query.get('path', ''))
        if path == '/api/file/ticket':
            return self.file_ticket(query.get('chat_id', ''), query.get('path', ''))
        if path == '/api/chats':
            archived = query.get('archived', 'false')
            if archived not in {'true', 'false'}:
                raise RemoteError(400, '归档筛选无效。')
            value = self.client().get(path, {'project_id': query.get('project_id')})
            return {'chats': [c for c in value.get('chats', []) if bool(c.get('archived')) == (archived == 'true')]}
        return self.filtered(path, self.client().get(path, query))

    def view_file(self, chat_id, raw_path):
        # Read-only and scoped to one conversation: its project folder, or paths
        # its own messages mention. See mobile_remote/files.py for the limits.
        from mobile_remote import files
        if not chat_id or not raw_path:
            raise RemoteError(400, '需要会话和文件路径。')
        client = self.client()
        chat = client.get('/api/chat', {'id': chat_id}).get('chat') or {}
        projects = client.get('/api/bootstrap').get('projects', [])
        root = next((p.get('path') for p in projects if p.get('id') == chat.get('project_id')), None)
        try:
            return files.read(raw_path, root, chat.get('messages') or [])
        except files.FileError as error:
            raise RemoteError(error.status, error.message, 'file_denied' if error.status == 403 else 'file_error') from None
        except OSError:
            raise RemoteError(409, '电脑上暂时无法读取这个文件（可能被占用或没有权限）。', 'file_error') from None

    def file_ticket(self, chat_id, raw_path):
        from mobile_remote import files
        if not chat_id or not raw_path:
            raise RemoteError(400, '需要会话和文件路径。')
        client = self.client()
        chat = client.get('/api/chat', {'id': chat_id}).get('chat') or {}
        projects = client.get('/api/bootstrap').get('projects', [])
        root = next((p.get('path') for p in projects if p.get('id') == chat.get('project_id')), None)
        if not hasattr(self, 'tickets'):
            self.tickets = files.Tickets()
        try:
            target = files.resolve(raw_path, root)
            ticket = self.tickets.issue(target)
        except files.FileError as error:
            raise RemoteError(error.status, error.message, 'file_error') from None
        return {'url': 'api/file/view/' + ticket + '/' + quote(target.name), 'name': target.name,
                'mime': files.mime_of(target), 'size': target.stat().st_size, 'expires_in': files.TICKET_SECONDS}

    def upload(self, chat_id, name, raw):
        # Same store as the desktop composer: MW's /api/attachments saves it
        # under the conversation's project; the phone then sends its id with the message.
        if not chat_id or not name or len(name) > 200:
            raise RemoteError(400, '需要会话和文件名。')
        client = self.client()
        chat = client.get('/api/chat', {'id': chat_id}).get('chat') or {}
        if not chat.get('project_id'):
            raise RemoteError(404, '会话不存在或没有项目。')
        session = client.session
        url = ('http://127.0.0.1:' + str(session['port']) + '/api/attachments?' +
               urlencode({'project_id': chat['project_id'], 'name': name}))
        request = urllib.request.Request(url, data=raw, method='POST', headers={
            'X-Workbench-Token': session['token'], 'Content-Type': 'application/octet-stream'})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=60) as response:
                return json.loads(response.read() or b'{}')
        except urllib.error.HTTPError as error:
            try:
                detail = json.loads(error.read() or b'{}').get('error')
            except ValueError:
                detail = None
            raise RemoteError(400 if 400 <= error.code < 500 else 502, detail or '附件未保存成功。', 'upload_error') from None

    def mutate(self, path, body, request_id, *, lookup=False):
        if path not in POST_ROUTES:
            raise RemoteError(404, '手机端不提供此接口。')
        if not isinstance(body, dict) or set(body) - POST_ROUTES[path]:
            raise RemoteError(400, '请求字段无效。')
        if not re.fullmatch(r'[A-Za-z0-9_-]{16,100}', request_id):
            raise RemoteError(400, '缺少有效的请求编号。')
        if path in ('/api/session/export', '/api/session/import'):
            # The store deduplicates imports transactionally. Keep transcripts out of the request journal.
            if lookup or (path.endswith('/import') and not isinstance(body.get('package'), dict)):
                raise RemoteError(400, '请重新选择完整会话包。')
            if path.endswith('/export') and not isinstance(body.get('chat_id'), str):
                raise RemoteError(400, '请选择电脑会话。')
            return 200, self.client().post(path, body)
        if path == '/api/question/draft':
            if (lookup or not isinstance(body.get('run_id'), str) or not isinstance(body.get('question_id'), str)
                    or not isinstance(body.get('custom', ''), str) or not isinstance(body.get('selections', []), list)):
                raise RemoteError(400, '答题草稿格式无效。')
            return 200, self.client().post(path, body)
        if path == '/api/quota':
            if body.get('action') == 'collapse':
                # Page preference shared with the desktop: a folded card skips "全部刷新" and hides its errors.
                key, folded = body.get('key'), body.get('collapsed')
                if (set(body) != {'action', 'key', 'collapsed'} or type(folded) is not bool or not isinstance(key, str)
                        or not 0 < len(key) <= 300 or key.split('|', 1)[0] not in {'host', 'account'} or '|' not in key
                        or any(ord(c) < 32 for c in key)):
                    raise RemoteError(400, '额度卡片参数无效。')
                result = self.client().post(path, body)
                return 200, {'collapsed': [k for k in result.get('collapsed', []) if isinstance(k, str)]}
            ids = body.get('ids')
            if body.get('action') != 'refresh' or set(body) - {'action', 'ids'} or (ids is not None and
                (not isinstance(ids, list) or not 1 <= len(ids) <= 64 or any(not isinstance(i, str) or not i or len(i) > 200 for i in ids))):
                raise RemoteError(400, '额度刷新参数无效。')
            # A read-only upstream query must not hold the chat mutation lock.
            if not self.quota_slots.acquire(blocking=False):
                # Not forwarded: the page says so instead of implying another query covers these sources.
                return 200, {**self.read('/api/quota', {}), 'busy': True, 'limited': True}
            try:
                return 200, self.filtered(path, self.client().post(path, body))
            finally:
                self.quota_slots.release()
        if path in ('/api/send', '/api/run/input') and 'attachment_ids' in body:
            ids = body['attachment_ids']
            if not isinstance(ids, list) or len(ids) > 8 or any(not isinstance(i, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', i) for i in ids):
                raise RemoteError(400, '附件编号无效。')
        if path == '/api/run/input':
            if any(k in body for k in ('selections', 'custom', 'skipped')):
                choices = body.get('selections', [])
                if (not body.get('call_id') or not isinstance(choices, list) or len(choices) > 30
                        or any(not isinstance(x, str) or not 1 <= len(x) <= 2000 for x in choices)
                        or type(body.get('skipped', False)) is not bool):
                    raise RemoteError(400, '提问编号或选项格式无效。')
            if 'send_now' in body and type(body['send_now']) is not bool:
                raise RemoteError(400, 'send_now 必须是开关值。')
            if 'input_id' in body and (body.get('send_now') is not True or not isinstance(body['input_id'], str)
                                       or not re.fullmatch(r'[0-9a-f]{32}', body['input_id'])
                                       or body.get('text') or body.get('attachment_ids')):
                raise RemoteError(400, '请指定要立即发送的排队补充。')
        if path == '/api/team/selection':
            if not body.get('chat_id') or 'selection' not in body:
                raise RemoteError(400, '请选择聊天和模型配置。')
            if body['selection'] is not None:
                check_team_choice(body['selection'])
        if path == '/api/send' and 'team_config' in body:
            if body.get('mode') != 'team':
                raise RemoteError(400, '请在项目组模式下选择项目组配置。')
            # A chat-local configuration may only be reused by reference.
            if body['team_config'] != {'mode': 'chat'}:
                check_team_choice(body['team_config'])
        director = path == '/api/team/director' or 'team_assist' in body or 'team_assist_settings' in body
        if path == '/api/team/director':
            if (body.get('scope') not in ('global', 'chat') or 'settings' not in body
                    or type(body.get('revision')) is not int or body['revision'] < 0
                    or (body['scope'] == 'chat' and not body.get('chat_id'))
                    or ('provider' in body) != ('model' in body)):
                raise RemoteError(400, '请检查总监设置的范围和版本。')
            if body['settings'] is not None:
                check_director_settings(body['settings'])
        elif director:
            if (type(body.get('team_assist')) is not bool or body.get('mode') == 'team'
                    or (path == '/api/chat/update' and set(body) != {'id', 'team_assist'})):
                raise RemoteError(400, '请在普通模型下单独切换项目组开关。')
            if 'team_assist_settings' in body:
                if not body['team_assist'] or body.get('mode', 'full') != 'full':
                    raise RemoteError(400, '请在完整工具模式开启项目组后发送草稿模板。')
                check_director_settings(body['team_assist_settings'])
        string_fields = {k: v for k, v in body.items() if not (path == '/api/chat/update' and k == 'archived')
                         and k not in ('attachment_ids', 'selection', 'team_config', 'send_now', 'selections', 'skipped',
                                       'team_assist', 'team_assist_settings', 'revision', 'settings')}
        if any(not isinstance(v, str) for v in string_fields.values()):
            raise RemoteError(400, '请求字段必须为文本。')
        if director:
            chat_id = body.get('id' if path == '/api/chat/update' else 'chat_id', '')
            if chat_id.startswith('codex:') or (not chat_id and path != '/api/team/director'):
                raise RemoteError(400, '总监设置仅用于工作台聊天。')
        if path == '/api/chat/update':
            if 'archived' in body and type(body['archived']) is not bool:
                raise RemoteError(400, '归档状态无效。')
            if ('provider' in body) != ('model' in body):
                raise RemoteError(400, '来源与模型需同时指定。')
        if path == '/api/send' and body.get('mode', 'full') not in ('full', 'read', 'chat', 'team'):
            raise RemoteError(400, '任务模式无效。')
        fingerprint = hashlib.sha256((path + '\n' + json.dumps(body, sort_keys=True, ensure_ascii=False)).encode()).hexdigest()
        if path == '/api/codex/queue' and (set(body) != {'text','chat_id'} or not body['text'].strip()
                                           or len(body['text']) > 64000 or not body['chat_id'].startswith('codex:')):
            raise RemoteError(400, '请选择本机 Codex 对话并输入 1 至 64000 字的文字。')
        with self.write_lock:
            check_only = path == '/api/codex/queue' and lookup
            with self.database() as db:
                old = db.execute('SELECT fingerprint,state,status,response FROM requests WHERE id=?', (request_id,)).fetchone()
            if old:
                if old[0] != fingerprint:
                    raise RemoteError(409, '请求编号已用于其他内容，请刷新后核对。', 'request_conflict')
                if path == '/api/codex/queue' and (old[1] != 'done' or old[2] != 200):
                    # The backend can check the native queue/history even when our
                    # receipt was lost. A lookup must never create another submission.
                    check_only = True
                elif old[1] != 'done':
                    raise RemoteError(409, '上次操作结果未确认，请先同步会话核对，避免重复发送。', 'ambiguous')
                else:
                    return old[2], json.loads(old[3])
            client = self.client()  # Offline preflight does not consume the request identity.
            if director:
                require_director(client)
            if path == '/api/chat/update' and ('model' in body or body.get('archived') or 'team_assist' in body):
                chat = client.get('/api/chat', {'id': body.get('id')})
                if chat.get('active_run_id'):
                    raise RemoteError(409, '会话正在执行，请结束后再调整模型、项目组或归档。', 'chat_running')
            if path == '/api/run/input':
                version = str((client.ping or {}).get('version', '0'))
                numbers = tuple(int(n) for n in version.split('.') if n.isdigit())
                if any(k in body for k in ('selections', 'custom', 'skipped')) and numbers < (0, 7, 3):
                    raise RemoteError(409, '请先将桌面后台更新到 0.7.3，再提交选项。', 'backend_update_required')
                if numbers < (0, 6, 37):
                    raise RemoteError(409, '电脑后台需在空闲时更新至 0.6.37 后才能远端回答。', 'backend_update_required')
                run = client.get('/api/run', {'id': body.get('run_id'), 'after': 0})
                waiting = None
                for event in run.get('events', []):
                    if event.get('type') == 'tool':
                        if event.get('status') == 'waiting':
                            waiting = event.get('call_id')
                        elif event.get('call_id') == waiting:
                            waiting = None
                if body.get('call_id') != waiting:
                    raise RemoteError(409, '提问状态已变化，请同步后再回答。', 'question_changed')
            # Commit BEFORE forwarding. A process/power/network failure can never silently replay.
            if not check_only:
                with self.database() as db:
                    db.execute('INSERT INTO requests VALUES (?,?,?,?,?,?)',
                               (request_id, fingerprint, 'pending', None, None, time.time()))
            try:
                forwarded = {k: v for k, v in body.items() if k != 'call_id'}
                if path == '/api/run/input':
                    forwarded['expected_waiting'] = body.get('call_id')
                if path == '/api/codex/queue':
                    forwarded.update(request_id=request_id, check_only=check_only)
                result, status = client.post(path, forwarded), 200
                if path == '/api/codex/queue':
                    result = {'queued': result.get('queued') is True, 'client_id':result.get('client_id')}
                elif path == '/api/team/director':
                    result = self.filtered(path, result)
                elif path == '/api/chat/update' and isinstance(result.get('chat'), dict):
                    result = self.filtered('/api/chat', result)
                    if 'team_assist' in body:
                        # An on/off receipt must not persist the entire conversation.
                        chat = result['chat']
                        result = {'chat': {k: chat[k] for k in ('id', 'team_assist', 'team_selection') if k in chat}}
            except mw.ApiError as error:
                # /send can commit a human message before later validation fails.
                # Store even rejection responses, so retries with the same ID never re-forward.
                status = error.status if error.status and 400 <= error.status < 500 else 502
                result = {'error': str(error), 'code': 'upstream_error'}
            except (OSError, mw.CliError, ValueError):
                raise RemoteError(409, '网络中断，操作结果待确认；请先同步会话，勿重复发送。', 'ambiguous') from None
            with self.database() as db:
                db.execute('UPDATE requests SET state=?,status=?,response=? WHERE id=?',
                           ('done', status, json.dumps(result, ensure_ascii=False), request_id))
            return status, result


class Handler(BaseHTTPRequestHandler):
    server_version = 'MWRemote/' + VERSION
    protocol_version = 'HTTP/1.1'

    def setup(self):
        super().setup()
        self.connection.settimeout(35)

    def log_message(self, *args):
        pass  # URLs, bodies, tokens, and conversation content must not enter access logs.

    def respond(self, status, value, mime='application/json; charset=utf-8', *, compress=False):
        content = value if isinstance(value, bytes) else _wire(value)
        zipped = compress and len(content) >= 4096 and 'gzip' in {
            token.strip().lower() for token in self.headers.get('Accept-Encoding', '').split(',')}
        if zipped:
            content = gzip.compress(content, compresslevel=3)
        self.send_response(status)
        if zipped:
            self.send_header('Content-Encoding', 'gzip')
            self.send_header('Vary', 'Accept-Encoding')
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(content)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'")
        self.send_header('Connection', 'close')
        self.close_connection = True
        try:
            self.end_headers()
            self.wfile.write(content)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass  # Reloading the app can cancel a poll before even its headers reach the phone.

    def send_file(self, target, mime):
        # Range support lets audio/video seek; HTML/SVG run sandboxed (opaque origin, no access to the app's token).
        size = target.stat().st_size
        start, end, status = 0, size - 1, 200
        match = re.fullmatch(r'bytes=(\d*)-(\d*)', self.headers.get('Range', '') or '')
        if match and size and (match[1] or match[2]):
            if match[1]:
                start, end = int(match[1]), min(int(match[2]) if match[2] else size - 1, size - 1)
            else:
                start, end = max(0, size - int(match[2])), size - 1
            if start > end:
                self.send_response(416); self.send_header('Content-Range', f'bytes */{size}'); self.send_header('Content-Length', '0')
                self.send_header('Connection', 'close'); self.close_connection = True; self.end_headers(); return
            status = 206
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(end - start + 1 if size else 0))
        self.send_header('Accept-Ranges', 'bytes')
        if status == 206:
            self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
        self.send_header('Content-Disposition', "inline; filename*=UTF-8''" + quote(target.name))
        self.send_header('Cache-Control', 'private, max-age=600')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        if mime.startswith(('text/html', 'application/xhtml', 'image/svg')):
            self.send_header('Content-Security-Policy', "sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox allow-forms allow-modals; "
                             "default-src * data: blob: 'unsafe-inline' 'unsafe-eval'")
        self.send_header('Connection', 'close')
        self.close_connection = True
        self.end_headers()
        if not size:
            return
        try:
            with open(target, 'rb') as handle:
                handle.seek(start)
                remaining = end - start + 1
                while remaining > 0:
                    chunk = handle.read(min(256 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def handle_request(self, method):
        try:
            expected_local = '127.0.0.1:' + str(self.server.server_port)
            host = self.headers.get('Host', '')
            allowed_hosts = {expected_local, urlsplit(self.server.public_origin).netloc}
            if host not in allowed_hosts:
                raise RemoteError(403, '访问地址无效。')
            origin = self.headers.get('Origin')
            if origin is not None and origin not in {self.server.public_origin, 'http://' + expected_local}:
                raise RemoteError(403, '请求来源无效。')
            route = urlsplit(self.path)
            path = route.path
            if path.startswith('/mw/'):
                path = path[3:]
            if method == 'GET' and not path.startswith('/api/'):
                filename = 'index.html' if path == '/' else path.removeprefix('/')
                vendor = re.fullmatch(r'vendor/katex/(katex\.min\.(?:js|css)|fonts/KaTeX_[A-Za-z0-9_-]+\.woff2)', filename)
                if filename not in STATIC_FILES and not vendor:
                    raise RemoteError(404, '页面不存在。')
                target = Path(__file__).parent / 'web' / filename
                if not target.is_file():
                    raise RemoteError(404, '页面不存在。')
                return self.respond(200, target.read_bytes(), (mimetypes.guess_type(filename)[0] or 'application/octet-stream'))
            if method == 'GET' and path.startswith('/api/file/view/'):
                # The unguessable, short-lived ticket in the path is the credential (iframes/media/other apps cannot send headers).
                from mobile_remote import files
                ticket, _, relative = path[len('/api/file/view/'):].partition('/')
                tickets = getattr(self.server.gateway, 'tickets', None)
                if tickets is None or not re.fullmatch(r'[A-Za-z0-9_-]{20,64}', ticket):
                    raise RemoteError(404, '链接已过期，请重新打开文件。')
                try:
                    target = tickets.open(ticket, unquote(relative))
                except files.FileError as error:
                    raise RemoteError(error.status, error.message, 'file_error') from None
                return self.send_file(target, files.mime_of(target))
            self.server.gateway.authenticate(self.headers.get('Authorization', ''), self.headers.get('X-Real-IP', self.client_address[0]))
            if method == 'POST' and path == '/api/attachments':
                query = parse_qs(route.query, keep_blank_values=True)
                if set(query) - {'chat_id', 'name'} or any(len(v) != 1 for v in query.values()):
                    raise RemoteError(400, '上传参数无效。')
                if self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length', [])) != 1:
                    raise RemoteError(400, '请求格式无效。')
                content_length = self.headers.get('Content-Length', '').strip()
                if not re.fullmatch(r'[0-9]+', content_length):
                    raise RemoteError(400, '请求体长度格式无效。')
                length = int(content_length)
                if self.headers.get_content_type() != 'application/octet-stream':
                    raise RemoteError(415, '附件须使用二进制上传。')
                raw = self.rfile.read(length)
                if len(raw) != length:
                    raise RemoteError(400, '附件上传不完整，请重试。')
                return self.respond(200, self.server.gateway.upload(query.get('chat_id', [''])[0], query.get('name', [''])[0], raw))
            if method == 'GET':
                query = parse_qs(route.query, keep_blank_values=True)
                if any(len(v) != 1 for v in query.values()):
                    raise RemoteError(400, '查询字段重复。')
                params = {k: v[0] for k, v in query.items()}
                result = self.server.gateway.read(path, params)
                if path in ('/api/chat', '/api/run') and self.headers.get('X-MW-Tool-Preview') == '1':
                    result = mobile_preview(path, params, result, self.headers.get('X-MW-Chat-Revision', ''))
                return self.respond(200, result, compress=path in ('/api/chat', '/api/run', '/api/tool'))
            if route.query or self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length', [])) != 1:
                raise RemoteError(400, '请求格式无效。')
            try:
                length = int(self.headers.get('Content-Length', '-1'))
            except ValueError:
                length = -1
            if not 0 <= length <= (33 * 1024**2 if path == '/api/session/import' else 256000):
                raise RemoteError(413, '请求内容过大。')
            if self.headers.get_content_type() != 'application/json':
                raise RemoteError(415, '请求须为 JSON。')
            body = json.loads(self.rfile.read(length))
            status, result = self.server.gateway.mutate(path, body, self.headers.get('X-Request-ID', ''),
                                                        lookup=self.headers.get('X-MW-Check-Only') == '1')
            self.respond(status, result)
        except RemoteError as error:
            self.respond(error.status, {'error': error.message, 'code': error.code})
        except mw.ApiError as error:
            self.respond(error.status or 502, {'error': str(error), 'code': 'upstream_error'})
        except (mw.CliError, OSError):
            self.respond(503, {'error': '电脑上的 MW 暂时无法连接，草稿仍保留。', 'code': 'offline'})
        except (ValueError, TypeError, KeyError):
            self.respond(400, {'error': '请求格式无效。', 'code': 'invalid_request'})
        except Exception:
            self.respond(500, {'error': '遥控服务暂时异常，请稍后同步。', 'code': 'internal_error'})

    def do_GET(self):
        self.handle_request('GET')

    def do_POST(self):
        self.handle_request('POST')


def make_server(gateway, port=18767, public_origin='https://remote.example.invalid'):
    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    server.daemon_threads = True
    server.gateway, server.public_origin = gateway, public_origin
    return server


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--data-dir', type=Path, default=mw.default_data_dir())
    parser.add_argument('--state-dir', type=Path, default=mw.default_data_dir().parent / 'ModelWorkbenchRemote')
    parser.add_argument('--port', type=int, default=18767)
    parser.add_argument('--public-origin', default='https://remote.example.invalid')
    parser.add_argument('--no-start', action='store_true')
    args = parser.parse_args()
    gateway = Gateway(args.data_dir, args.state_dir, autostart=not args.no_start)
    server = make_server(gateway, args.port, args.public_origin)
    print('MW Remote ' + VERSION + ' listening on loopback:' + str(server.server_port), flush=True)
    try:
        server.serve_forever(poll_interval=.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
