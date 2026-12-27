"""mw — terminal interface to the Model Workbench backend.

Session commands use the launcher's authenticated local HTTP API. The tool
command runs the shared toolbox inside the calling shell's environment.

Output contract (made for agents calling it as a command):
  * progress goes to stderr, the final answer to stdout;
  * --json switches stdout to JSON Lines (events, then one {"type": "final"} line).

Exit codes:
  0   ok / run complete            1   run failed or API error
  2   usage error                   3   run is waiting for an answer (ask_user)
  4   backend unavailable           124 --timeout reached (run keeps going)
  130 cancelled / interrupted
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parent
import mw_paths  # noqa: E402,F401  (module folders under src/)
if __name__ == '__main__':
    # mw_interactive imports this module as "mw": share one module object (and its exception classes).
    sys.modules.setdefault('mw', sys.modules[__name__])

EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_WAITING, EXIT_BACKEND = 0, 1, 2, 3, 4
EXIT_TIMEOUT, EXIT_CANCELLED = 124, 130
FINAL_TOOL_STATES = {'complete', 'completed', 'ok', 'done', 'success', 'error', 'failed', 'cancelled', 'denied'}
# Low-level events most callers do not need; --all-events keeps them in --json output.
NOISY_EVENTS = {'delta', 'usage', 'activity', 'native_state', 'request', 'context', 'compaction_usage'}


class CliError(Exception):
    def __init__(self, message, code=EXIT_ERROR):
        super().__init__(message)
        self.code = code


class ApiError(CliError):
    def __init__(self, message, status=None):
        super().__init__(message, EXIT_ERROR)
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def default_data_dir():
    configured = os.environ.get('MW_DATA_DIR')
    if configured:
        return Path(configured)
    sys.path.insert(0, str(ROOT))
    import local_settings
    return Path(local_settings.data_dir())


class Client:
    """Authenticated loopback calls; proxies and redirects are refused like the launcher."""

    def __init__(self, data_dir, *, autostart=True, log=None):
        self.data_dir = Path(data_dir)
        self.autostart = autostart
        self.log = log or (lambda text: None)
        self.session = None
        self.ping = None
        self._bootstrap = None
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        # A restart for a code update replaces the backend while runs continue
        # in the new one; requests wait for it instead of failing. 0 turns this off.
        self.reconnect_seconds = 90
        self.reconnects = 0

    def _read_session(self):
        try:
            data = json.loads((self.data_dir / 'session.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None
        port = data.get('port') if isinstance(data, dict) else None
        if not isinstance(port, int) or not 1 <= port <= 65535 or not isinstance(data.get('token'), str):
            return None
        return data

    def _raw(self, session, method, path, body=None, timeout=30):
        url = 'http://127.0.0.1:' + str(session['port']) + path
        headers = {'X-Workbench-Token': session['token']}
        endpoint = path.partition('?')[0]
        if ((method == 'POST' and endpoint in ('/api/chats', '/api/send'))
                or (method == 'GET' and endpoint in ('/api/run', '/api/runs/signals'))):
            import auxiliary_chats
            headers.update(auxiliary_chats.client_headers(endpoint))
            # Only new CLI-created chats. Never reclassify a human conversation when an
            # assistant replies to it, and never take this display hint as a parent stamp.
            if path == '/api/chats' and getattr(self, 'agent_caller', False):
                body = {**body, 'subagent': True}
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self._opener.open(request, timeout=timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as error:
            try:
                detail = json.loads(error.read() or b'{}').get('error')
            except ValueError:
                detail = None
            finally:
                error.close()
            raise ApiError(detail or f'HTTP {error.code}', error.code) from None
        try:
            return json.loads(raw) if raw else {}
        except ValueError:
            raise ApiError('后台返回的不是 JSON。') from None

    def _probe(self):
        session = self._read_session()
        if not session:
            return None, None
        try:
            ping = self._raw(session, 'GET', '/api/ping', timeout=3)
        except (ApiError, OSError):
            return session, None
        return (session, ping) if ping.get('ok') else (session, None)

    def connect(self, *, start=None):
        if self.session:
            return self.ping
        session, ping = self._probe()
        if not ping and (self.autostart if start is None else start):
            self.log('工作台后台没有运行，正在后台启动（无窗口，空闲约 3 分钟后自动退出）…')
            self._start_backend()
            deadline = time.monotonic() + 25
            while time.monotonic() < deadline and not ping:
                time.sleep(.25)
                session, ping = self._probe()
        if not ping:
            raise CliError('连不上工作台后台（数据目录 ' + str(self.data_dir) + '）。'
                           '先打开工作台，或去掉 --no-start 让 mw 自动启动后台。', EXIT_BACKEND)
        self.session, self.ping = session, ping
        return ping

    def _start_backend(self):
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        subprocess.Popen([sys.executable, str(ROOT / 'server.py'), '--data-dir', str(self.data_dir)], cwd=str(ROOT),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=flags)

    def get(self, path, query=None, timeout=30):
        if query:
            path += '?' + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
        return self._call('GET', path, timeout=timeout)

    def post(self, path, body, timeout=120):
        return self._call('POST', path, body=body, timeout=timeout)

    def _call(self, method, path, body=None, timeout=30):
        self.connect()
        waiting_since = None
        while True:
            try:
                return self._raw(self.session, method, path, body=body, timeout=timeout)
            except ApiError as error:
                # A new backend on the same port rejects the old token: pick up its session file once.
                if error.status not in (401, 403) or waiting_since is not None or not self._rejoin():
                    raise
                waiting_since = time.monotonic()
            except OSError as error:
                reason = getattr(error, 'reason', error)
                # GETs are repeatable; anything else only when the connection was refused (nothing was sent).
                if not self.reconnect_seconds or (method != 'GET' and not isinstance(reason, ConnectionRefusedError)):
                    raise
                if waiting_since is None:
                    waiting_since = time.monotonic()
                    self.log('与工作台后台的连接中断（可能正在更新重启），正在等待重新连接…')
                elif time.monotonic() - waiting_since > self.reconnect_seconds:
                    raise CliError(f'工作台后台在 {self.reconnect_seconds} 秒内没有恢复连接。', EXIT_BACKEND) from None
                time.sleep(1)
                self._rejoin()

    def _rejoin(self):
        """Switch to the backend named in session.json now; True when it answers."""
        session, ping = self._probe()
        if not ping or not session:
            return False
        changed = session != self.session
        self.session, self.ping, self._bootstrap = session, ping, None
        if changed:
            self.reconnects += 1
            self.log('已重新连接工作台后台' + (f'（版本 {ping.get("version")}）' if ping.get('version') else '') + '。')
        return True

    def bootstrap(self):
        if self._bootstrap is None:
            self._bootstrap = self.get('/api/bootstrap')
        return self._bootstrap


# ---------------------------------------------------------------- output

class Output:
    def __init__(self, as_json=False, quiet=False):
        self.json = as_json
        self.quiet = quiet

    def info(self, text):
        # --json keeps stderr empty: Windows PowerShell 5.1 turns native stderr
        # into error records under 2>&1, and every event is already on stdout.
        if not self.quiet and not self.json:
            print(text, file=sys.stderr, flush=True)

    def line(self, obj):
        print(json.dumps(obj, ensure_ascii=False), flush=True)

    def text(self, text):
        print(text, flush=True)


def _setup_streams():
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            # Pipes get UTF-8 (agents decode UTF-8); real consoles keep their own writer.
            if stream.isatty():
                stream.reconfigure(errors='replace')
            else:
                stream.reconfigure(encoding='utf-8', errors='replace')
        except (AttributeError, ValueError, OSError):
            pass


def _short(value, limit=160):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = ' '.join(str(text).split())
    return text if len(text) <= limit else text[:limit - 1] + '…'


# ---------------------------------------------------------------- resolution

def _same_path(a, b):
    try:
        return os.path.normcase(str(Path(a).resolve())) == os.path.normcase(str(Path(b).resolve()))
    except OSError:
        return False


def resolve_project(client, value):
    projects = client.bootstrap().get('projects') or []
    if not projects:
        raise CliError('工作台里还没有项目。用 mw project-add 名称 路径 先建一个。')
    if value:
        for key in ('id', 'name'):
            hit = [p for p in projects if p.get(key) == value]
            if len(hit) == 1:
                return hit[0]
            if len(hit) > 1:
                raise CliError(f'有 {len(hit)} 个项目叫「{value}」，请改用项目 ID（mw projects 查看）。')
        hit = [p for p in projects if p.get('path') and _same_path(p['path'], value)]
        if hit:
            return hit[0]
        raise CliError(f'找不到项目「{value}」。用 mw projects 查看 ID、名称和路径。')
    cwd = os.path.normcase(str(Path.cwd().resolve()))
    best, length = None, -1
    for project in projects:
        try:
            base = os.path.normcase(str(Path(project.get('path') or '').resolve()))
        except OSError:
            continue
        if project.get('path') and (cwd == base or cwd.startswith(base.rstrip('\\/') + os.sep)) and len(base) > length:
            best, length = project, len(base)
    if best:
        return best
    return next((p for p in projects if p.get('name') == '日常对话'), projects[0])


def _visible_chats(client, project_id, include_archived=False):
    chats = client.get('/api/chats', {'project_id': project_id}).get('chats') or []
    return [c for c in chats if include_archived or not c.get('archived')]


def _catalog(client, source, *, refresh=False, cache=None):
    if source.get('picker_unavailable'):
        return []
    if not refresh and source.get('models_loaded') is not False:
        return source.get('models') or []
    owner = source.get('api_source_id') or source['id']
    if cache is None or owner not in cache:
        query = {'provider': owner}
        if refresh:
            query['refresh'] = '1'
        response = client.get('/api/models', query, timeout=90)
        if not isinstance(response.get('models'), list):
            raise ApiError('后台返回的模型目录格式无效。')
        if cache is not None:
            cache[owner] = response
    else:
        response = cache[owner]
    return response.get('source_catalogs', {}).get(source['id'], response['models'])


def _chat_option(row):
    identity = row.get('id') if isinstance(row, dict) else row
    return (isinstance(identity, str) and bool(identity) and '*' not in identity
            and not (isinstance(row, dict) and row.get('selectable') is False))


def _selection(client, args, chat=None):
    boot = client.bootstrap()
    provider = args.provider or (chat or {}).get('provider') or boot.get('default_provider')
    model = args.model or (chat or {}).get('model') or boot.get('default_model')
    if args.provider and not args.model and not chat:
        source = next((p for p in boot.get('providers') or [] if p.get('id') == args.provider), None)
        models = _catalog(client, source) if source else []
        options = [r for r in models if _chat_option(r)]
        ids = [r['id'] if isinstance(r, dict) else r for r in options]
        marked = next((r['id'] for r in options if isinstance(r, dict) and r.get('default')), None)
        configured = (source or {}).get('model')
        model = (marked if (source or {}).get('kind') == 'cli' and marked else
                 configured if configured in ids else marked or next(iter(ids), None))
    if not provider or not model:
        raise CliError('没有可用的默认模型；请用 --provider 和 --model 指定（mw models 查看）。')
    return provider, model


# ---------------------------------------------------------------- run watching

class RunWatcher:
    def __init__(self, client, out, run_id, chat_id=None, *, on_ask='auto', timeout=None,
                 stream=False, all_events=False, after=0):
        self.client, self.out = client, out
        self.run_id, self.chat_id = run_id, chat_id
        interactive = sys.stdin.isatty() and not out.json
        self.on_ask = ('prompt' if interactive else 'exit') if on_ask == 'auto' else on_ask
        self.timeout = timeout
        self.stream = stream
        self.all_events = all_events
        self.after = after
        self.instance_id = None
        self.review = {}
        self.tool_state = {}
        self.waiting = None
        self.announced = set()
        self.collected = []
        self.streamed = False
        self.inputs = {}
        self.tool_details = {}
        # After a backend restart the adopted run's event list is rebuilt from the worker journal and read
        # again from the start: as many copies of an event as were already handled are skipped (counted, so
        # two identical stream chunks in a row are never mistaken for one replayed chunk).
        self.seen = Counter()
        self.replay_remaining = None

    # -- event rendering
    def handle(self, event):
        kind = event.get('type')
        if kind == 'input':
            self.inputs[event.get('id')] = event
        elif kind == 'tool':
            previous = self.tool_details.setdefault(event.get('call_id'), {})
            update = dict(event)
            if not update.get('arguments') and previous.get('arguments'):
                update.pop('arguments', None)
            previous.update(update)
            event = previous
        if self.out.json:
            if self.all_events or kind not in NOISY_EVENTS:
                self.out.line({**event, 'run_id': self.run_id})
        else:
            self._human(event)
        if kind == 'tool' and event.get('name') == 'ask_user':
            if event.get('status') == 'waiting':
                args = event.get('arguments') or {}
                self.waiting = {'call_id': event.get('call_id'), 'question': args.get('question') or '',
                                'options': args.get('options') or [],
                                **{k:args[k] for k in ('multi_select','required','allow_custom','question_files','option_details') if k in args}}
            elif self.waiting and event.get('call_id') == self.waiting['call_id']:
                self.waiting = None
        elif kind in ('text', 'result'):
            segment = event.get('segment')
            if not (isinstance(segment, dict) and segment.get('final') is False) and event.get('text'):
                self.collected.append(str(event['text']))

    def _human(self, event):
        kind = event.get('type')
        if self.out.quiet:
            return
        if kind == 'delta' and self.stream:
            sys.stderr.write(str(event.get('text', '')))
            sys.stderr.flush()
            self.streamed = True
            return
        if self.streamed and kind != 'delta':
            sys.stderr.write('\n')
            self.streamed = False
        if kind == 'status' and event.get('text'):
            self.out.info('· ' + str(event['text']))
        elif kind == 'error':
            self.out.info('✗ ' + str(event.get('text', '出错了')))
        elif kind == 'text' and not self.stream:
            segment = event.get('segment')
            if isinstance(segment, dict) and segment.get('final') is False and str(event.get('text', '')).strip():
                self.out.info('  ' + str(event['text']).strip().replace('\n', '\n  '))
        elif kind == 'input':
            label = '回答已提交' if event.get('kind') == 'answer' else '正在立即发送补充' if event.get('send_now') else '补充已排队'
            self.out.info('↩ ' + label + '：' + str(event.get('text', '')).replace('\n', '\n  '))
        elif kind == 'input_ack':
            rows = [self.inputs.get(identity, {}) for identity in event.get('ids', [])]
            if any(row.get('kind') == 'answer' for row in rows):
                self.out.info('✓ 模型已收到你的回答')
            elif rows:
                self.out.info('✓ 模型已收到你的补充')
        elif kind == 'tool':
            key = event.get('call_id') or id(event)
            status = str(event.get('status') or '')
            name = event.get('name', '?')
            if name == 'ask_user':
                if status in FINAL_TOOL_STATES and self.tool_state.get(key) not in FINAL_TOOL_STATES:
                    result = event.get('result') or {}
                    answer = (result.get('result') or result).get('answer') if isinstance(result, dict) else None
                    self.out.info('✓ 你的回答：' + answer if isinstance(answer, str) else '· 提问已结束，未收到回答')
                self.tool_state[key] = status
                return  # The interactive/waiting handler prints the question and options.
            if name == 'user_followup':
                if status == 'cancelled':
                    self.out.info('↩ 补充未送达：' + str((event.get('arguments') or {}).get('text', '')))
                return
            owner = event.get('agent_label') or ('子代理 ' + event['agent_id'] if event.get('agent_id') else '')
            display = (owner + ' · ' if owner else '') + name
            if key not in self.tool_state:
                self.out.info(f'→ {display} {_short(event.get("arguments") or {}, 140)}')
            if status in FINAL_TOOL_STATES and self.tool_state.get(key) not in FINAL_TOOL_STATES:
                mark = '✗' if status in ('error', 'failed', 'denied') else '✓'
                label = {'complete': '已完成', 'completed': '已完成', 'error': '失败', 'failed': '失败', 'denied': '已拒绝', 'cancelled': '已停止'}.get(status, status)
                self.out.info(f'  {mark} {display} {label}')
            self.tool_state[key] = status

    # -- ask_user
    def _answer_prompt(self):
        ask = self.waiting
        self.out.info('\n? 模型在问：' + ask['question'])
        for index, option in enumerate(ask['options'], 1):
            self.out.info(f'  {index}. {option}')
        if ask.get('multi_select'):
            self.out.info('可多选，输入多个编号并用逗号分隔。')
        if ask.get('required') is False:
            self.out.info('输入 /skip 跳过此题。')
        try:
            reply = input('回答> ').strip()
        except EOFError:
            reply = ''
        detail = {}
        if reply == '/skip' and ask.get('required') is False:
            reply, detail = '', {'skipped': True}
        elif ask.get('multi_select') and re.fullmatch(r'[0-9]+(?:\s*[,，]\s*[0-9]+)+', reply):
            indices = [int(i) for i in re.split('[,，]', reply)]
            if not all(1 <= i <= len(ask['options']) for i in indices):
                self.out.info('请检查选项编号。')
                return
            labels = [ask['options'][i-1] for i in dict.fromkeys(indices)]
            reply, detail = ', '.join(labels), {'selections': labels}
        elif reply.isdigit() and 1 <= int(reply) <= len(ask['options']):
            reply = str(ask['options'][int(reply) - 1])
        if not reply and not detail:
            self.out.info('（没有输入回答；模型会继续等待，按 Ctrl+C 可停止本轮）')
            return
        self.client.post('/api/run/input', {'run_id': self.run_id, 'text': reply, 'expected_waiting': ask['call_id'], **detail})

    def _report_waiting(self):
        ask = self.waiting
        if self.out.json:
            self.out.line({'type': 'waiting', 'run_id': self.run_id, 'chat_id': self.chat_id, **ask,
                           'answer_with': f'mw input {self.run_id} "<回答>"', 'then': f'mw watch {self.run_id}'})
        else:
            self.out.info('\n? 模型在等回答：' + ask['question'])
            for index, option in enumerate(ask['options'], 1):
                self.out.info(f'  {index}. {option}')
            self.out.info(f'用 mw input {self.run_id} "回答" 回复，再用 mw watch {self.run_id}'
                          + (f' --chat {self.chat_id}' if self.chat_id else '') + ' 接着看。')

    def _fresh(self, event):
        key = {k: v for k, v in event.items() if k != 'seq'}
        if event.get('type') == 'input':
            key.pop('consumed', None)  # restored ledger metadata; input_ack tracks delivery
        digest = hashlib.sha1(json.dumps(key, sort_keys=True, ensure_ascii=False, default=str).encode('utf-8')).hexdigest()
        if self.replay_remaining is not None and self.replay_remaining[digest] > 0:
            self.replay_remaining[digest] -= 1
            return False
        self.seen[digest] += 1
        return True

    def idle(self, seconds):
        """Called between polls that brought no events (the interactive view shows a spinner)."""

    def _poll(self):
        before = self.client.reconnects
        data = self.client.get('/api/run', {'id': self.run_id, 'after': self.after})
        # A desktop handover can finish between polls on the same origin, without a
        # network failure. The cursor still belongs to the old process's event list.
        instance = data.get('instance_id')
        replaced = instance and instance != self.instance_id and (self.instance_id or self.seen)
        if (self.client.reconnects != before or replaced) and self.after:
            # Another backend now owns the run: its event list starts over.
            self.after = 0
            # Freeze the replay allowance here: newly received chunks must not add to it.
            self.replay_remaining = self.seen.copy()
            data = self.client.get('/api/run', {'id': self.run_id, 'after': 0})
        self.instance_id = data.get('instance_id')
        return data

    def _saved_outcome(self):
        """After a restart the run is unknown to the new backend: report what the chat saved."""
        chat = self.client.get('/api/chat', {'id': self.chat_id}).get('chat') or {}
        last = next((m for m in reversed(chat.get('messages') or []) if m.get('role') == 'assistant'), None)
        status = (last or {}).get('status')
        return {'complete': 'complete', 'cancelled': 'cancelled'}.get(status, 'error' if status != 'pending' else 'running')

    # -- main loop
    def run(self):
        deadline = time.monotonic() + self.timeout if self.timeout else None
        delay = .3
        status = 'running'
        quiet_since = time.monotonic()
        while True:
            try:
                data = self._poll()
            except ApiError as error:
                if self.instance_id and self.chat_id and error.status == 400 and not self.client.reconnects:
                    # The run may have settled just before the update; verify a backend
                    # change before falling back to the saved outcome.
                    self.client._rejoin()
                if self.client.reconnects and self.chat_id and error.status == 400:
                    status = self._saved_outcome()
                    if status != 'running':
                        self.out.info('· 工作台后台已重启，这一轮没有被新后台接管；以下是已保存的内容。')
                        break
                hint = f'；用 mw show {self.chat_id} 查看已保存内容' if self.chat_id else ''
                raise CliError(str(error) + hint) from None
            events = data.get('events') or []
            for event in events:
                if self._fresh(event):
                    self.handle(event)
            self.after = data.get('next', self.after)
            if events:
                quiet_since = time.monotonic()
            else:
                self.idle(time.monotonic() - quiet_since)
            status = data.get('status', 'running')
            if status != 'running':
                if status == 'complete' and data.get('review_hint') and data.get('message_id'):
                    self.chat_id = data.get('chat_id') or self.chat_id
                    self.review = {'review_hint': data['review_hint'], 'message_id': data['message_id']}
                break
            if self.waiting and self.waiting['call_id'] not in self.announced:
                self.announced.add(self.waiting['call_id'])
                if self.on_ask == 'prompt':
                    self._answer_prompt()
                    delay = .3
                    continue
                if self.on_ask == 'exit':
                    self._report_waiting()
                    return EXIT_WAITING
                self._report_waiting()
            if deadline and time.monotonic() >= deadline:
                self.out.info(f'\n已到 --timeout，任务仍在运行：mw watch {self.run_id}'
                              + (f' --chat {self.chat_id}' if self.chat_id else '') + f'；停止用 mw cancel {self.run_id}')
                if self.out.json:
                    self.out.line({'type': 'timeout', 'run_id': self.run_id, 'chat_id': self.chat_id, 'after': self.after})
                return EXIT_TIMEOUT
            time.sleep(delay)
            delay = .3 if events else min(1.0, delay + .1)
        if self.streamed:
            sys.stderr.write('\n')
        return self._finish(status)

    def _final_content(self):
        if self.chat_id:
            try:
                chat = self.client.get('/api/chat', {'id': self.chat_id}).get('chat') or {}
                # The same member chat may already hold a later revision.
                target = self.review.get('message_id')
                last = next((m for m in reversed(chat.get('messages') or []) if m.get('role') == 'assistant'
                             and (not target or m.get('id') == target)), None)
                if last is not None:
                    return str(last.get('content') or '')
            except ApiError:
                pass
        return ''.join(self.collected)

    def _finish(self, status):
        content = self._final_content()
        code = {'complete': EXIT_OK, 'cancelled': EXIT_CANCELLED}.get(status, EXIT_ERROR)
        if self.out.json:
            self.out.line({'type': 'final', 'status': status, 'run_id': self.run_id, 'chat_id': self.chat_id,
                           'content': content, 'exit_code': code, **self.review})
        else:
            if content:
                self.out.text(content)
            label = {'complete': '完成', 'cancelled': '已停止'}.get(status, '失败')
            self.out.info(f'[{label}] run {self.run_id}' + (f' · chat {self.chat_id}' if self.chat_id else ''))
            if self.review:
                self.out.info(self.review['review_hint'])
        return code


# ---------------------------------------------------------------- commands

def cmd_status(client, out, args):
    try:
        ping = client.connect(start=args.start)
    except CliError:
        if out.json:
            out.line({'running': False, 'data_dir': str(client.data_dir)})
        else:
            out.text('后台未运行（数据目录 ' + str(client.data_dir) + '）')
        return EXIT_BACKEND
    info = {'running': True, 'version': ping.get('version'), 'pid': ping.get('pid'), 'port': client.session['port'],
            'busy': ping.get('busy'), 'stale': ping.get('stale'), 'data_dir': str(client.data_dir)}
    if out.json:
        out.line(info)
    else:
        out.text(f"后台运行中：版本 {info['version']}，PID {info['pid']}，端口 {info['port']}，"
                 f"{'有任务在跑' if info['busy'] else '空闲'}{'，代码已过期（需关窗重开）' if info['stale'] else ''}")
    return EXIT_OK


def cmd_models(client, out, args):
    boot = client.bootstrap()
    rows = []
    catalogs, failures = {}, {}
    sources = boot.get('providers') or []
    try:
        # Older backends lack this route; the listing then simply has no window marks.
        windows = client.get('/api/context-windows').get('providers') or {}
    except (CliError, OSError, AttributeError):
        windows = {}
    for source in sources:
        if args.provider and source['id'] != args.provider:
            continue
        owner = source.get('api_source_id') or source['id']
        if source.get('picker_unavailable'):
            continue
        if owner in failures:
            models = source.get('models') or []
        else:
            try:
                models = _catalog(client, source, refresh=args.refresh and source.get('configured') is not False,
                                  cache=catalogs)
            except (CliError, OSError) as error:
                failures[owner] = str(error)
                models = source.get('models') or []
        for model in models:
            model_id = model.get('id') if isinstance(model, dict) else model
            window = (windows.get(source.get('id')) or {}).get(model_id) if isinstance(model_id, str) else None
            rows.append({'provider': source.get('id'), 'provider_name': source.get('picker_label') or source.get('name') or source.get('label'),
                         'model': model_id, 'name': (model.get('label') or model.get('name')) if isinstance(model, dict) else None,
                         'selectable': _chat_option(model),
                         **({'context_window': window} if isinstance(window, dict) else {}),
                         **({'catalog_status': 'cached_after_error'} if owner in failures else {}),
                         'default': source.get('id') == boot.get('default_provider') and model_id == boot.get('default_model'),
                         '_aliases': list((model.get('effort_variants') or {}).values()) if isinstance(model, dict) else [],
                         '_rank': model.get('picker_rank', sys.maxsize) if isinstance(model, dict) else sys.maxsize})
    if any(source.get('picker_filtered') for source in sources):
        try:
            counts = {(p, m): n for p, m, n in client.get('/api/model-frequencies').get('entries', [])}
        except (CliError, OSError):
            counts = {}
        def order(row):
            ids = set([row['model'], *row['_aliases']])
            frequency = sum(counts.get((row['provider'], model_id), 0) for model_id in ids)
            return -frequency, row['_rank'], row['name'] or row['model'], row['provider']
        rows.sort(key=order)
    for row in rows:
        del row['_aliases'], row['_rank']
    if out.json:
        for row in rows:
            out.line(row)
    else:
        current = None
        for row in rows:
            if row['provider'] != current:
                current = row['provider']
                out.text(current + (f"  ({row['provider_name']})" if row['provider_name'] else ''))
            window = row.get('context_window') or {}
            out.text(('* ' if row['default'] else '  ') + str(row['model']) + (f"  {row['name']}" if row['name'] and row['name'] != row['model'] else '')
                     + ('' if row['selectable'] else '  [对话不可选]')
                     + (f"  [窗口未登记·按{window.get('tokens', 0) // 1000}K]"
                        if row['selectable'] and window.get('source') == 'assumed' else ''))
        if not rows:
            out.info('没有可用模型。')
    for owner, message in failures.items():
        if out.json:
            out.line({'type': 'error', 'provider': owner, 'error': message, 'exit_code': EXIT_ERROR})
        else:
            print(f'{owner} 的模型目录读取失败，已保留已有条目：{message}', file=sys.stderr)
    return EXIT_ERROR if failures else EXIT_OK


def cmd_costs(client, out, args):
    """The default is an account index. Detail is opt-in to keep prompts small."""
    project=resolve_project(client,args.project)
    data=client.get('/api/team/economy',{'project_id':project['id']})
    routes=data.get('routes',[])
    wallets={a:w for w in data.get('wallets',[]) for a in w['aliases']}
    profiles={(p['provider'],p['model'],p.get('effort') or ''):p for p in data.get('profiles',[])}
    selected=set()
    accounts={}
    for r in routes:
        pid,mid=r['provider'],r['model']
        if args.provider and pid!=args.provider or args.model and mid!=args.model:
            continue
        selected.add((pid,mid))
        w=wallets.get(pid,{})
        owner=w.get('provider',pid)
        a=accounts.setdefault(owner,dict(provider=owner,channels={},kind=w.get('kind'),unit=w.get('unit'),
              face=w.get('face'),gift=w.get('gift'),remaining=w.get('remaining') if not w.get('stale') else None,
              used=w.get('used'),used_at=w.get('used_at'),balance_at=w.get('balance_at'),stale=w.get('stale'),
              list_price=w.get('list_price'),paid=w.get('paid'),cash_unit=w.get('cash_unit'),
              credit_first=w.get('credit_first'),balance_calibrated=w.get('balance_calibrated'),credit_available=w.get('credit_available'),
              cash_overage=w.get('cash_overage'),credit_unknown=w.get('credit_unknown'),
              conditional_credit=w.get('conditional_credit'),cash_rate=w.get('cash_rate') if not w.get('conditional_credit') else None))
        a['channels'][pid]=r.get('provider_label') or pid
    # An authenticated wallet may currently have no runnable model. Keep the
    # account visible without treating it as an available dispatch route.
    if not args.model:
        for w in data.get('wallets',[]):
            if w['provider'] in accounts or (args.provider and args.provider not in w['aliases']):
                continue
            accounts[w['provider']]=dict(provider=w['provider'],channels={},kind=w.get('kind'),
                unit=w['unit'],paid=w.get('paid'),cash_unit=w.get('cash_unit'),
                remaining=w.get('remaining') if not w.get('stale') else None,stale=w.get('stale'),available=False)
    if not selected and not accounts and (args.provider or args.model):
        raise CliError('未找到匹配的来源与模型，请用 mw costs 查看来源 ID。')
    def emit(row):
        row={k:v for k,v in row.items() if v is not None}
        if out.json:
            out.line(row)
        else:
            out.text(json.dumps(row,ensure_ascii=False))
    emit(dict(type='budget',totals=data.get('totals',[]),note='按原单位。缺值未知。paid 为本批购入，项目消耗另列。sample_price 按当前时段单次 10 万输入、1 万输出、无缓存，同单位升序。'))
    for a in accounts.values():
        emit(dict(type='account',**a))
    if not (args.provider or args.model or args.all):
        return EXIT_OK
    observations=set()
    for row in data.get('account_usage',[]):
        if '密钥' not in row['source'] or not any(pid==row['provider'] for pid,_ in selected):
            continue
        key=(row['provider'],row['source'],row['unit'])
        if key not in observations:
            observations.add(key)
            emit(dict(type='key_usage',**row))
    priced=set()
    def price_order(entry):
        (pid,mid,level),info=entry
        value=info.get('sample_price')
        return (value is None,info.get('unit') or '',value or 0,mid,pid,level)
    for (pid,mid,effort),p in sorted(profiles.items(),key=price_order):
        if not (pid,mid) in selected:
            continue
        priced.add((pid,mid))
        emit(dict(type='price',**{k:v for k,v in p.items() if k not in ('source','details')},
                  basis=p.get('source') if args.basis else None,details=p.get('details') if args.basis else None))
    for pid,mid in sorted(selected-priced):
        emit(dict(type='price',provider=pid,model=mid,kind=wallets.get(pid,{}).get('kind'),rate_unknown=True))
    for r in data.get('stats',[]):
        if (r['provider'],r['model']) in selected:
            emit(dict(type='performance',**r))
    return EXIT_OK


def cmd_projects(client, out, args):
    projects = client.bootstrap().get('projects') or []
    for project in projects:
        row = {k: project.get(k) for k in ('id', 'name', 'path', 'kind')}
        out.line(row) if out.json else out.text(f"{row['id']}  {row['name']}  {row['path']}")
    return EXIT_OK


def cmd_project_add(client, out, args):
    project = client.post('/api/projects', {'name': args.name, 'path': str(Path(args.path).resolve())})['project']
    out.line(project) if out.json else out.text(project['id'])
    return EXIT_OK


def cmd_chats(client, out, args):
    project = resolve_project(client, args.project)
    chats = _visible_chats(client, project['id'], args.all)[:args.limit]
    for chat in chats:
        row = {k: chat.get(k) for k in ('id', 'title', 'provider', 'model', 'updated_at', 'archived')}
        if out.json:
            out.line({**row, 'project_id': project['id']})
        else:
            out.text(f"{row['id']}  {str(row['updated_at'] or '')[:16]}  {row['provider']}/{row['model']}  {row['title']}")
    if not chats and not out.json:
        out.info(f"项目「{project['name']}」里还没有对话。")
    return EXIT_OK


def cmd_show(client, out, args):
    chat = client.get('/api/chat', {'id': args.chat}).get('chat') or {}
    messages = chat.get('messages') or []
    if args.last:
        messages = messages[-args.last:]
    if out.json:
        data = {k: v for k, v in chat.items() if k != 'messages'}
        if not args.tools:
            messages = [{k: v for k, v in m.items() if k != 'tools'} for m in messages]
        out.line({**data, 'messages': messages})
        return EXIT_OK
    out.text(f"# {chat.get('title')}  ({chat.get('provider')}/{chat.get('model')})")
    for message in messages:
        status = message.get('status')
        out.text(f"\n## {message.get('role')}" + (f'  [{status}]' if status and status not in ('complete', 'done') else ''))
        if args.tools:
            for tool in message.get('tools') or []:
                out.text(f"  → {tool.get('name')} {_short(tool.get('arguments') or {}, 120)}  [{tool.get('status')}]")
        out.text(str(message.get('content') or ''))
    return EXIT_OK


def cmd_new(client, out, args):
    project = resolve_project(client, args.project)
    provider, model = _selection(client, args)
    body = {'project_id': project['id'], 'provider': provider, 'model': model, 'title': args.title or '新对话'}
    if getattr(args, 'aux', None):
        # Model-started tests/probes: filed under the project's 辅助工作, out of the main chat list.
        body['auxiliary'] = args.aux
    if getattr(args, 'subagent', False):
        body['subagent'] = True
    chat = client.post('/api/chats', body)['chat']
    out.line(chat) if out.json else out.text(chat['id'])
    return EXIT_OK


def _message_text(args):
    if args.file:
        return Path(args.file).read_text(encoding='utf-8-sig')
    words = args.text or []
    if not words:
        raise UsageHelp('缺少消息内容（写在参数里、用 --file 文件，或用 - 从标准输入读取）。')
    if words == ['-']:
        text = sys.stdin.buffer.read().decode('utf-8-sig', errors='replace')
        if not text.strip():
            raise UsageHelp('标准输入是空的。')
        return text
    return ' '.join(words)


def _dispatch_text(args):
    """Only include the two explicitly supplied texts, never a parent transcript."""
    if not (args.chat or '').strip() or args.continue_:
        raise CliError('--goal-file 需要用 -c 指定已有对话，不能与 -C 同用。', EXIT_USAGE)
    if args.file is not None and args.text:
        raise CliError('任务书请只用一种输入方式（-f 文件、正文或 -）。', EXIT_USAGE)

    limit = 50000  # /api/send counts the whole message, including headings.
    too_long = '目标摘要与任务书合并后超过 50000 个字符，未发送。'

    def read_utf8(path, label):
        # Retain original line endings and bound reads even for an accidental large file.
        cap = 4 * limit + 4  # 4 bytes per code point, optional BOM, one extra byte
        try:
            if path is None:
                raw = sys.stdin.buffer.read(cap)
            else:
                with Path(path).open('rb') as source:
                    raw = source.read(cap)
            if len(raw) == cap:
                raise CliError(too_long, EXIT_USAGE)
            return raw.decode('utf-8-sig')
        except UnicodeDecodeError as error:
            raise CliError(f'{label}需要使用 UTF-8 编码，未发送。', EXIT_USAGE) from error
        except (OSError, ValueError) as error:
            raise CliError(f'无法读取{label}，未发送。{error}', EXIT_USAGE) from error

    goal = read_utf8(args.goal_file, '目标摘要')
    if not goal.strip():
        raise CliError('目标摘要为空，未发送。', EXIT_USAGE)
    task = (read_utf8(args.file, '任务书') if args.file is not None or args.text == ['-']
            else _message_text(args))
    if not task.strip() or '\x00' in goal or '\x00' in task:
        raise CliError('任务书须有正文，摘要和任务书均不能含空字符。', EXIT_USAGE)
    # The closing line preserves the brief's trailing whitespace through the host's strip().
    text = f'【总监提供的目标与边界，不构成新增授权】\n{goal}\n\n【本次任务书】\n{task}\n【任务书结束】'
    if len(text) > limit:
        raise CliError(too_long, EXIT_USAGE)
    return text


def cmd_send(client, out, args):
    dispatch = getattr(args, 'goal_file', None) is not None
    text = _dispatch_text(args) if dispatch else _message_text(args)
    if not text.strip():
        raise CliError('消息为空。', EXIT_USAGE)
    chat = None
    if dispatch:
        data = client.get('/api/chat', {'id': args.chat, 'view': 'header'})
        chat = data.get('chat') if isinstance(data, dict) else None
        if not isinstance(chat, dict) or chat.get('id') != args.chat:
            raise CliError('无法确认指定对话，未创建新对话或发送任务。')
    elif args.chat:
        chat = client.get('/api/chat', {'id': args.chat}).get('chat')
    elif args.continue_:
        project = resolve_project(client, args.project)
        chats = [c for c in _visible_chats(client, project['id']) if c.get('origin', 'human') == 'human']
        chat = chats[0] if chats else None
        if chat is None:
            out.info(f"项目「{project['name']}」里没有可接续的对话，改为新建。")
    provider, model = _selection(client, args, chat)
    if chat is None:
        project = resolve_project(client, args.project)
        chat = client.post('/api/chats', {'project_id': project['id'], 'provider': provider, 'model': model,
                                          'title': args.title or '新对话'})['chat']
        out.info(f"新对话 {chat['id']}（项目「{project['name']}」，{provider}/{model}）")
    mode = args.mode or client.bootstrap().get('default_mode') or 'full'
    effort = getattr(args, 'effort', None)
    extra = {} if effort is None else {'effort': '' if effort == 'default' else effort}
    result = client.post('/api/send', {'chat_id': chat['id'], 'provider': provider, 'model': model,
                                       'mode': mode, 'text': text, **extra})
    return _follow_sent(client, out, args, chat, result, mode, effort)


def _follow_sent(client, out, args, chat, result, mode, effort=None):
    run_id = result['run_id']
    out.info(f'run {run_id} · {mode} 模式' + (f' · 推理强度 {effort}' if effort else ''))
    if args.detach:
        if out.json:
            out.line({'type': 'started', 'run_id': run_id, 'chat_id': chat['id'], 'mode': mode})
        else:
            out.text(run_id)
        return EXIT_OK
    watcher = RunWatcher(client, out, run_id, chat['id'], on_ask=args.on_ask, timeout=args.timeout,
                         stream=args.stream, all_events=args.all_events)
    try:
        return watcher.run()
    except KeyboardInterrupt:
        if args.keep_running:
            out.info(f'\n已断开，任务继续：mw watch {run_id} --chat {chat["id"]}')
            return EXIT_CANCELLED
        out.info('\n正在停止本轮…')
        try:
            client.post('/api/cancel', {'run_id': run_id}, timeout=15)
        except (ApiError, OSError):
            pass
        return EXIT_CANCELLED


def cmd_command(client, out, args):
    chat = client.get('/api/chat', {'id': args.chat, 'view': 'header'})['chat']
    line = ' '.join(args.words).strip()
    words = line.split(None, 1)
    if not words or '\n' in line or '\r' in line:
        raise UsageHelp('请提供单行 CLI 命令，例如 /skills。')
    source = chat['provider']
    result = client.post('/api/cli/command', {'chat_id': chat['id'], 'provider': source,
                         'command': words[0], 'arguments': words[1] if len(words) > 1 else ''})
    action = result['action']
    if action == 'run_command':
        run = client.post('/api/send', {'chat_id': chat['id'], 'provider': source, 'model': chat['model'],
                          'mode': 'full', 'text': line, 'cli_command': result['cli_command']})
        return _follow_sent(client, out, args, chat, run, 'full')
    if action == 'new_chat':
        result = client.post('/api/chats', {'project_id': chat['project_id'], 'provider': source, 'model': chat['model']})
    elif action == 'stop':
        result = client.post('/api/cancel', {'run_id': result['run_id']})
    elif action == 'open_settings':
        result = client.get('/api/cli/options', {'provider': source, 'chat_id': chat['id']})
    elif action == 'open_models' and not result.get('model'):
        result = client.get('/api/models', {'provider': source})
    if out.json:
        out.line(result)
    else:
        out.text(result.get('text') or json.dumps(result, ensure_ascii=False, indent=2))
    return EXIT_ERROR if result.get('ok') is False or result.get('executed') is False else EXIT_OK


def cmd_watch(client, out, args):
    watcher = RunWatcher(client, out, args.run, args.chat, on_ask=args.on_ask, timeout=args.timeout,
                         stream=args.stream, all_events=args.all_events, after=args.after)
    try:
        return watcher.run()
    except KeyboardInterrupt:
        out.info(f'\n已断开，任务继续；停止用 mw cancel {args.run}')
        return EXIT_CANCELLED


def cmd_wait_any(client, out, args):
    # Watch the whole batch with one request. Do not read process logs, answer or cancel.
    ids = list(dict.fromkeys(args.run))
    if not 1 <= len(ids) <= 64 or any(not re.fullmatch('[0-9a-f]{32}',r) for r in ids):
        raise CliError('需要 1 至 64 个有效运行号。', EXIT_USAGE)
    if not 0 <= args.timeout <= 86400:
        raise CliError('等待时间为 0 至 86400 秒。', EXIT_USAGE)
    end = time.monotonic()+args.timeout
    while True:
        rows = client.get('/api/runs/signals', {'ids':','.join(ids)})['runs']
        ready = [r for r in rows if r['status'] != 'running']
        left = end - time.monotonic()
        if ready or left <= 0:
            pending = [r['run_id'] for r in rows if r['status']=='running']
            if out.json:
                out.line({'ready':ready,'pending':pending})
            else:
                for row in ready:
                    out.text(f"{row['status']}  {row['run_id']}  chat={row['chat_id'] or '-'}")
                if pending:
                    out.text('仍在执行：'+' '.join(pending))
                returned = [row for row in ready if row.get('review_hint')]
                if returned:
                    out.info('待评价的运行 ' + ' '.join(r['run_id'] for r in returned))
                    out.info(returned[0]['review_hint'])
            return EXIT_OK if ready else EXIT_TIMEOUT
        time.sleep(min(1,left))


def cmd_input(client, out, args):
    if args.input_id:
        if not args.send_now or args.text or args.file:
            raise CliError('--input-id 须配合 --send-now，且不再附加正文或文件。', EXIT_USAGE)
        body = {'run_id': args.run, 'input_id': args.input_id, 'send_now': True}
    else:
        body = {'run_id': args.run, 'text': _message_text(args)}
        if args.send_now is not None:
            body['send_now'] = args.send_now
    data = client.post('/api/run/input', body)
    out.line(data) if out.json else out.info(('回答已提交' if data.get('kind') == 'answer' else '正在立即发送补充' if data.get('send_now') else '补充已排队') + f"（{data.get('id')}）")
    return EXIT_OK


def cmd_cancel(client, out, args):
    data = client.post('/api/cancel', {'run_id': args.run}, timeout=15)
    out.line(data or {'ok': True}) if out.json else out.info('已请求停止。')
    return EXIT_OK


def cmd_laozhang_import(client, out, args):
    import laozhang_usage
    if laozhang_usage.revision(client.data_dir) is not None:
        raise CliError('已有老张用量凭据，未覆盖。')
    try:
        laozhang_usage.import_file(client.data_dir, args.file)
    except Exception:
        raise CliError('导入失败，请检查文件格式、当前 Windows 用户及工具服务目录。') from None
    out.line({'imported': True}) if out.json else out.text('已导入')
    return EXIT_OK


def cmd_laozhang_balance(client, out, args):
    import quota
    result = quota.laozhang_balance(client.data_dir)
    out.line(result) if out.json else out.text(json.dumps(result, ensure_ascii=False, indent=2))
    return EXIT_OK if result['status'] == 'ok' else EXIT_ERROR


def cmd_image_key(client, out, args):
    """Keep the paid tool credential out of argv, redirects, chat and the HTTP client."""
    import getpass
    import warnings
    if args.json or not interactive_terminal() or os.environ.get('MW_TOOL_CONTEXT'):
        raise CliError('请在独立交互终端运行 mw image-key，密钥只能在隐藏提示中输入。', EXIT_USAGE)
    import plugin_laozhang_image as image
    if image.configured(client.data_dir) and not args.replace:
        raise CliError('已有生图凭据。如需更换，请运行 mw image-key --replace。')
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', getpass.GetPassWarning)
            secret = getpass.getpass('老张 API 生图密钥（输入隐藏） ')
        image.save_key(client.data_dir, secret, replace=args.replace)
    except (getpass.GetPassWarning, EOFError):
        raise CliError('未能安全读取输入，未保存。') from None
    except (image.ToolError, OSError):
        raise CliError('未能保存生图凭据，请核对 Windows 用户和工具服务目录权限。') from None
    out.text('生图凭据已在本机加密保存。未发起网络请求，未验证可用性。')
    return EXIT_OK


def cmd_tool(client, out, args):
    import mw_toolbox
    import sqlite3
    from native_tools import ToolError
    if args.action in ('search', 'describe', 'call') and not args.name:
        raise UsageHelp('此操作需要关键词或工具名。')
    if args.action != 'call' and any(value is not None for value in (args.args, args.input, args.seen_rule)):
        raise UsageHelp('--args、--input 和 --seen-rule 仅用于 call。')
    try:
        result = mw_toolbox.execute(args, client.data_dir)
    except ToolError as exc:
        if out.json:
            out.line({'type': 'error', 'code': exc.code, 'error': str(exc), 'exit_code': EXIT_ERROR})
            return EXIT_ERROR
        raise CliError(str(exc), EXIT_ERROR) from None
    except sqlite3.Error as exc:
        raise CliError(f'无法访问工作台工具所需的本地数据库：{exc}', EXIT_ERROR) from None
    out.line(result) if out.json else out.text(json.dumps(result, ensure_ascii=False, indent=2))
    return EXIT_ERROR if result.get('isError') or result.get('timed_out') or result.get('exit_code') else EXIT_OK


def cmd_chat(client, out, args):
    import mw_interactive
    return mw_interactive.run(client, out, args)


def interactive_terminal():
    """A person at a console (not an agent or a pipe): plain `mw` opens the interactive session."""
    try:
        return sys.stdin.isatty() and sys.stdout.isatty() and os.environ.get('MW_NO_INTERACTIVE') != '1'
    except (AttributeError, ValueError):
        return False


def cmd_api(client, out, args):
    path = args.path if args.path.startswith('/') else '/' + args.path
    if not path.startswith('/api/'):
        raise CliError('只能访问 /api/ 下的接口。', EXIT_USAGE)
    if urllib.parse.urlsplit(path).path == '/api/shutdown':
        raise CliError('mw 不提供关闭后台；请关掉工作台窗口，后台会在空闲后自行退出。', EXIT_USAGE)
    if args.method == 'GET':
        data = client.get(path)
    else:
        body = json.loads(args.body) if args.body else {}
        data = client.post(path, body)
    out.line(data) if out.json else out.text(json.dumps(data, ensure_ascii=False, indent=2))
    return EXIT_OK


# ---------------------------------------------------------------- parser

class HelpOnError(argparse.ArgumentParser):
    """Missing or wrong arguments print this command's full help (stdout) instead of a bare usage line."""

    def error(self, message):
        self.print_help(sys.stdout)
        sys.stdout.flush()
        print(f'\n{self.prog}: {message}', file=sys.stderr, flush=True)
        raise SystemExit(EXIT_USAGE)


class UsageHelp(CliError):
    """Raised when a command got no usable input; main() prints that command's help."""

    def __init__(self, message):
        super().__init__(message, EXIT_USAGE)


def _common(defaults=True):
    # Sub-commands repeat the global options with SUPPRESS defaults so that
    # "mw --json send …" and "mw send … --json" both work without one overwriting the other.
    common = argparse.ArgumentParser(add_help=False)
    kw = {} if defaults else {'default': argparse.SUPPRESS}
    common.add_argument('--json', action='store_true', help='stdout 输出 JSON Lines，便于程序解析', **kw)
    common.add_argument('-q', '--quiet', action='store_true', help='不在 stderr 输出进度', **kw)
    common.add_argument('--data-dir', help='工作台数据目录（默认取本机设置或环境变量 MW_DATA_DIR）', **kw)
    common.add_argument('--no-start', action='store_true', help='后台没运行时直接报错，不自动启动', **kw)
    return common


def build_parser():
    common = _common(False)
    parser = HelpOnError(prog='mw', parents=[_common()], description=(
        '模型工作台命令行。进度写 stderr，结果写 stdout。退出码：0 完成，1 失败，2 用法错误，'
        '3 等待回答，4 后台不可用，124 超时，130 已停止。在终端里不带参数运行进入交互式会话（同 mw chat），'
        '被程序调用或参数不全时显示帮助；mw help <命令> 查看某个命令的用法。'))
    sub = parser.add_subparsers(dest='command', metavar='命令')

    def add(name, func, helptext, aliases=()):
        p = sub.add_parser(name, parents=[common], help=helptext, description=helptext, aliases=list(aliases))
        p.set_defaults(func=func, _parser=p)
        return p

    p = add('chat', cmd_chat, '交互式会话：像常见 AI CLI 一样连续对话、/ 命令切换对话和模型（终端里直接运行 mw 也会进入）',
            aliases=['i'])
    p.add_argument('-p', '--project', help='项目 ID、名称或路径；默认按当前目录匹配')
    p.add_argument('--provider')
    p.add_argument('-m', '--model')
    p.add_argument('--mode', choices=['chat', 'read', 'full'], help='任务模式，默认跟工作台一致（full）')
    p.add_argument('-c', '--chat', dest='chat_id', help='接着这个对话')
    p.add_argument('-C', '--continue', dest='continue_', action='store_true', help='接着项目里最近的对话')

    p = add('status', cmd_status, '后台是否运行、版本、是否有任务在跑')
    p.add_argument('--start', action='store_true', help='没运行就启动')

    add('start', lambda c, o, a: cmd_status(c, o, argparse.Namespace(start=True)), '确保后台在运行')

    p = add('laozhang-import', cmd_laozhang_import, '从本地文件首次导入老张用量凭据，保留原件，不联网')
    p.add_argument('--file', required=True, help='只传文件路径，切勿填写令牌内容')
    add('laozhang-balance', cmd_laozhang_balance, '只读查询老张账户余额、累计已用、预计生图张数与低余额提醒，无需后台')

    p = add('image-key', cmd_image_key, '在独立终端隐藏输入老张 API 生图密钥，在本机加密保存')
    p.description += '。请勿将密钥作为命令参数。本命令不接受管道或 --json，不启动后台。'
    p.add_argument('--replace', action='store_true', help='允许更换已保存的生图密钥')

    import mw_toolbox
    p = add('tool', cmd_tool, '直接搜索、查看和调用工作台专用工具（本机执行，无需模型或后台）')
    mw_toolbox.configure(p)

    p = add('models', cmd_models, '列出来源和模型（* 为默认）')
    p.add_argument('--provider', help='只看这个来源')
    p.add_argument('--refresh', action='store_true', help='向来源重新拉取模型列表')

    add('projects', cmd_projects, '列出项目')
    p = add('project-add', cmd_project_add, '新建项目')
    p.add_argument('name')
    p.add_argument('path')

    p = add('chats', cmd_chats, '列出项目里的对话（新的在前）')
    p.add_argument('-p', '--project', help='项目 ID、名称或路径；默认按当前目录匹配')
    p.add_argument('-n', '--limit', type=int, default=20)
    p.add_argument('--all', action='store_true', help='包含已归档')

    p = add('show', cmd_show, '显示对话内容')
    p.add_argument('chat', help='对话 ID')
    p.add_argument('-n', '--last', type=int, default=0, help='只显示最后 N 条')
    p.add_argument('--tools', action='store_true', help='同时显示工具调用')

    p = add('new', cmd_new, '新建对话，输出对话 ID')
    p.add_argument('--subagent', action='store_true', help='在原工作区新建子代理会话，不占主列表')
    p.add_argument('-p', '--project')
    p.add_argument('--provider')
    p.add_argument('-m', '--model')
    p.add_argument('-t', '--title')
    p.add_argument('--aux', metavar='名称',
                   help='建在该项目的辅助工作里（测试、对比、探测等由模型发起的对话用这个，不占主项目会话列表）')

    def watch_options(p):
        p.add_argument('--timeout', type=float, help='最多等待秒数；到时退出码 124，任务继续')
        p.add_argument('--on-ask', choices=['auto', 'prompt', 'exit', 'wait'], default='auto',
                       help='模型提问时：prompt 在终端回答；exit 退出码 3 交给调用方；wait 一直等别处回答；'
                            'auto=终端交互时 prompt，否则 exit')
        p.add_argument('--stream', action='store_true', help='把流式文字实时写到 stderr')
        p.add_argument('--all-events', action='store_true', help='--json 时连底层事件（delta/usage 等）一起输出')

    p = add('send', cmd_send, '发消息并等待结果（默认新建对话）', aliases=['ask'])
    p.add_argument('text', nargs='*', help='消息内容；写 - 时从标准输入读取；省略则显示本帮助')
    p.add_argument('-f', '--file', help='从 UTF-8 文件读取消息')
    p.add_argument('--goal-file', metavar='摘要文件', help='仅配合 -c，在任务书前附上指定的 UTF-8 目标和边界摘要，不读取主对话')
    p.add_argument('-c', '--chat', help='发到这个对话')
    p.add_argument('-C', '--continue', dest='continue_', action='store_true', help='发到项目里最近的对话')
    p.add_argument('-p', '--project', help='项目 ID、名称或路径；默认按当前目录匹配')
    p.add_argument('--provider')
    p.add_argument('-m', '--model')
    p.add_argument('--mode', choices=['chat', 'read', 'full'], help='任务模式，默认跟工作台一致（full）')
    p.add_argument('--effort', choices=['default', 'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra'],
                   help='本轮推理强度并保存到对话；default 跟随来源设置；省略则沿用对话已选强度。可用档位因模型而异')
    p.add_argument('-t', '--title', help='新对话的标题')
    p.add_argument('-d', '--detach', action='store_true', help='只启动，立即输出 run ID')
    p.add_argument('--keep-running', action='store_true', help='Ctrl+C 只断开，不停止任务')
    watch_options(p)

    p = add('command', cmd_command, '在已有对话执行其 CLI 的 / 命令')
    p.add_argument('-c', '--chat', required=True, help='目标 CLI 对话 ID')
    p.add_argument('words', nargs='+', help='例如 /help、/skills 或 /skill 名称 要求')
    p.add_argument('-d', '--detach', action='store_true', help='原生运行开始后立即返回')
    p.add_argument('--keep-running', action='store_true', help='Ctrl+C 只断开，不停止任务')
    watch_options(p)

    p = add('watch', cmd_watch, '接着看一个运行中的任务，直到结束')
    p.add_argument('run', help='run ID')
    p.add_argument('-c', '--chat', help='对话 ID（用于取最终答复）')
    p.add_argument('--after', type=int, default=0, help='从第几个事件之后开始')
    watch_options(p)

    p = add('costs',cmd_costs,'项目预算与来源索引，指定来源或型号查看各档单价和表现')
    p.add_argument('--project',help='项目 ID、名称或目录，默认按当前目录解析')
    p.add_argument('--provider',help='精确来源 ID')
    p.add_argument('--model',help='精确型号')
    p.add_argument('--basis',action='store_true',help='列出价格依据与适用条件，包含本地填写的文本')
    p.add_argument('--all',action='store_true',help='展开全部模型、费率档位及任务统计')
    p = add('wait-any', cmd_wait_any, '任一成员完成、提问或出错即返回，不读取过程正文')
    p.add_argument('run', nargs='+')
    p.add_argument('--timeout', type=int, default=300, help='最长等待秒数；0 只查一次')

    p = add('input', cmd_input, '给运行中的任务送回答或补充')
    p.add_argument('run')
    p.add_argument('text', nargs='*', help='回答或补充；写 - 时从标准输入读取')
    p.add_argument('-f', '--file')
    delivery = p.add_mutually_exclusive_group()
    delivery.add_argument('--send-now', action='store_true', default=None, help='立即发送补充；支持此功能的 CLI 默认立即发送')
    delivery.add_argument('--queue', dest='send_now', action='store_false', default=None, help='将补充留到当前轮次结束后发送')
    p.add_argument('--input-id', help='配合 --send-now，立即发送指定的排队补充')

    p = add('cancel', cmd_cancel, '停止运行中的任务')
    p.add_argument('run')

    p = add('api', cmd_api, '直接调用后台 HTTP 接口（高级）')
    p.add_argument('method', choices=['GET', 'POST'], type=str.upper)
    p.add_argument('path', help='如 /api/quota 或 "/api/chat?id=…"')
    p.add_argument('body', nargs='?', help='POST 的 JSON')

    p = sub.add_parser('help', help='显示帮助：mw help [命令]', description='显示帮助：mw help [命令]')
    p.add_argument('topic', nargs='?', help='命令名')
    p.set_defaults(func=None, _help=True)
    parser._commands = sub.choices
    return parser


def _fail(out, message, code):
    if out.json:
        out.line({'type': 'error', 'error': message, 'exit_code': code})
    else:
        print('mw: ' + message, file=sys.stderr, flush=True)
    return code


def main(argv=None):
    _setup_streams()
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, '_help', False):
        target = parser._commands.get(args.topic) if args.topic else parser
        if target is None:
            parser.error(f'没有命令「{args.topic}」')
        target.print_help()
        return EXIT_OK
    if not getattr(args, 'func', None):
        if interactive_terminal() and not args.json:
            args = parser.parse_args([*(sys.argv[1:] if argv is None else argv), 'chat'])
        else:
            parser.print_help()
            return EXIT_OK
    out = Output(as_json=args.json, quiet=args.quiet)
    data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
    client = Client(data_dir, autostart=not args.no_start, log=out.info)
    client.agent_caller = __name__ == '__main__' and args.func in (cmd_new, cmd_send) and bool(
        os.environ.get('MW_AUXILIARY_PARENT')
        or (os.environ.get('CODEX_THREAD_ID') and os.environ.get('CODEX_TOOL_CALL_ID'))
        or os.environ.get('CLAUDECODE') == '1' or os.environ.get('GEMINI_CLI') == '1')
    try:
        return args.func(client, out, args)
    except UsageHelp as error:
        args._parser.print_help()
        print(f'\n{args._parser.prog}: {error}', file=sys.stderr, flush=True)
        return error.code
    except CliError as error:
        return _fail(out, str(error), error.code)
    except (OSError, ValueError) as error:
        return _fail(out, str(error) or type(error).__name__, EXIT_ERROR)
    except KeyboardInterrupt:
        return EXIT_CANCELLED


if __name__ == '__main__':
    sys.exit(main())
