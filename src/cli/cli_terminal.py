"""Local interactive CLI sessions. Each terminal owns its child tree and source gateway."""
from collections import deque
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import uuid

import cli_adapter_common as common
import cli_registry
from cli_gateway import Gateway
from windows_job import WindowsJob

LEASE_SECONDS = 300
BUFFER_CHARS = 512 * 1024


def launch_spec(stack, item, model, data, workspace, identity, effort=''):
    import reasoning_effort
    kind, adapter = cli_registry.kind(item), cli_registry.module(item)
    import cli_agy
    pattern = adapter._MODEL if kind == 'kimi' else getattr(adapter, '_MODEL_ID', cli_agy._MODEL_ID)
    if not isinstance(model, str) or not pattern.fullmatch(model):
        raise ValueError('CLI 模型名无效。')
    command = getattr(adapter, 'find_' + kind)()
    if not command:
        raise ValueError('未找到 ' + adapter.LABEL + ' 的可执行文件。')
    if os.name == 'nt' and Path(command[0]).suffix.lower() != '.exe':
        raise ValueError('原生终端需要可直接启动的 CLI 程序。')
    options = reasoning_effort.cli_options(adapter.load_options(data), effort, kind)
    native = (item.get('auth') or {}).get('mode') == 'cli' and not item.get('base_url')
    if kind == 'qoder' and not native:
        raise ValueError('Qoder 终端仅支持本机登录。')
    gateway = None
    if kind != 'agy' and not native:
        if not item.get('base_url'):
            raise ValueError('此 CLI 来源缺少 API 地址。')
        extra = {}
        if kind == 'dsh':
            import dsh_web_gateway as web
            request = {'data_dir': str(data), 'workspace': workspace, 'mode': 'full'}
            extra = {'dsh_search': web.search_handler(request), 'dsh_fetch': web.fetch_handler(request)}
        gateway = stack.enter_context(Gateway(item['base_url'], common.source_key(item), auth=item.get('auth'),
                                              headers=item.get('headers'), user_agent=item.get('user_agent'),
                                              service_tier=common.service_tier_resolver(item), **extra))
    if kind == 'agy':
        model = adapter.resolve_model(model, effort)
        env = os.environ.copy()
        command += ['--model', model, '--mode', adapter.agy_mode('full', options)]
        command += adapter.option_flags({**options, 'print_timeout': 0}, 'full', model)
    elif kind == 'qoder':
        env = adapter.child_env()
        command = command + adapter.terminal_flags(item, model, options, effort)
    elif kind == 'codex':
        env = adapter.child_env(data, item, gateway)
        command = adapter.build_command(command, item, options, 'full', gateway, interactive=True, model=model) + ['-m', model]
        if options['effort']:
            command += ['-c', 'model_reasoning_effort=' + json.dumps(options['effort'])]
    elif kind == 'claude':
        env = adapter.child_env(data, gateway, native=native, project_scope=adapter.api_project_scope(item, workspace))
        mode = adapter.permission_mode('full', options)
        if options['approval'] == 'deny' or mode == 'plan':
            options = {**options, 'skip_permissions': False}
            if mode != 'plan':
                mode = 'dontAsk'
        command += ['--model', model, '--permission-mode', mode]
        # These controls exist only in print mode. Never silently drop a configured spending cap.
        if options.get('max_budget_usd'):
            raise ValueError('此来源设有单轮费用上限。Claude 仅在聊天的 print 模式执行该上限。')
        command += adapter.option_flags({**options, 'fallback_model': ''}, 'full')
    elif kind == 'kimi':
        if options['approval'] == 'deny':
            raise ValueError('Kimi 终端自行询问审批；当前设置只允许自动拒绝，请使用聊天入口。')
        profile_key = common.source_binding(item) + '\0' + os.path.normcase(str(Path(workspace).resolve()))
        profile = 'terminal-' + hashlib.sha256(profile_key.encode('utf-8')).hexdigest()[:24]
        env = adapter.child_env(data, item, gateway, model, profile, options)
        command += ['--model', 'workbench' if gateway else model]
        if options['full_mode'] == 'plan':
            command.append('--plan')
        elif options['full_mode'] == 'yolo':
            command.append('--yolo')
        elif options['full_mode'] == 'auto':
            command.append('--auto')
        for directory in options['add_dirs']:
            command += ['--add-dir', directory]
    elif kind == 'dsh':
        import dsh_web_gateway as web
        import cli_dsh_web
        if not gateway:
            raise ValueError('DSH 终端需要已配置的 API 来源。')
        home = cli_dsh_web.project_home(data, item, workspace, model)
        home.mkdir(parents=True, exist_ok=True)
        patch = home / ('terminal-' + identity + '.patch.yml')
        stack.callback(patch.unlink, missing_ok=True)
        patch.write_text(json.dumps(cli_dsh_web.web_patch_config(item, model, gateway.url, options, workspace, effort),
                                    ensure_ascii=False), encoding='utf-8')
        env = web.network_environment(common.isolated_environment())
        env.update(DSH_HOME=str(home), DSH_PERMISSION_MODE=options['sandbox'], DSH_TELEMETRY_DISABLED='1',
                   MW_DSH_API_KEY=gateway.token)
        command += ['--profile', 'web', '--patch', str(patch), '--no-open', '--host', '127.0.0.1', '--port', '0']
    else:
        raise ValueError('此 CLI 尚未接入原生终端。')
    env.pop('NO_COLOR', None)
    import mw_toolbox
    import cli_session
    for key in (cli_session.ENV_URL, cli_session.ENV_TOKEN):
        env.pop(key, None)
    env['PATH'] = mw_toolbox.command_path(env.get('PATH'))
    env[mw_toolbox.ENV] = mw_toolbox.context_value(
        {'mode': 'full', 'workspace': str(workspace), 'data_dir': str(data)}, options)
    env.update(TERM='xterm-256color', COLORTERM='truecolor')
    return command, env


def dimensions(body):
    cols, rows = body.get('cols', 100), body.get('rows', 30)
    if type(cols) != int or type(rows) != int or not (8 <= cols <= 500 and 2 <= rows <= 200):
        raise ValueError('终端尺寸超出范围。')
    return {'cols': cols, 'rows': rows}


class Terminal:
    def __init__(self):
        self.resources = ExitStack()
        self.ready = threading.Event()
        self.opening = threading.Lock()
        self.lock = threading.Condition()
        self.writer = threading.Lock()
        self.chunks = deque()
        self.first = self.size = 0
        self.last_seen = time.monotonic()
        self.done = False
        self.error = ''
        self.process = None
        self.exit_code = None

    def start(self, command, env, cwd, size):
        owner = WindowsJob()
        self.resources.callback(owner.close)
        python = Path(sys.executable).with_name('python.exe')
        self.process = subprocess.Popen([str(python), '-I', '-u', str(Path(__file__).with_name('cli_terminal_host.py'))],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        creationflags=subprocess.CREATE_NO_WINDOW | 0x00000004)
        try:
            owner.attach_and_resume(self.process.pid)
        except Exception:
            self.process.kill()
            self.process.wait(timeout=5)
            self.process.stdin.close()
            self.process.stdout.close()
            raise
        threading.Thread(target=self._read, daemon=True).start()
        self.write({'command': command, 'env': env, 'cwd': cwd, **size})
        if not self.ready.wait(15) or self.error:
            raise ValueError(self.error or 'CLI 原生终端启动超时。')

    def write(self, event):
        raw = json.dumps(event, ensure_ascii=True).encode() + b'\n'
        with self.writer:
            if self.done:
                raise ValueError('终端已经结束。')
            self.process.stdin.write(raw)
            self.process.stdin.flush()

    def _read(self):
        try:
            for line in self.process.stdout:
                event = json.loads(line)
                with self.lock:
                    if 'text' in event:
                        text = event['text'][-BUFFER_CHARS:]
                        self.chunks.append(text)
                        self.size += len(text)
                        while self.size > BUFFER_CHARS:
                            self.size -= len(self.chunks.popleft())
                            self.first += 1
                    if event.get('ready'):
                        self.ready.set()
                    if 'error' in event:
                        self.error = event['error']
                    if 'exit' in event:
                        self.exit_code = event['exit']
                    self.lock.notify_all()
        except (OSError, ValueError):
            self.error = '原生终端连接中断。'
        finally:
            with self.lock:
                if not self.ready.is_set() and not self.error:
                    self.error = '原生终端在初始化期间退出。'
                self.done = True
                self.ready.set()
                self.lock.notify_all()
            self.release()
            self.process.wait()
            self.process.stdout.close()
            with self.writer:
                self.process.stdin.close()

    def release(self):
        with self.lock:
            resources = self.resources.pop_all()
        resources.close()

    def close(self):
        with self.opening:
            self.release()

    def poll(self, cursor):
        if type(cursor) != int or cursor < 0:
            raise ValueError('终端读取位置无效。')
        with self.lock:
            end = self.first + len(self.chunks)
            if cursor > end:
                raise ValueError('终端读取位置超出末尾。')
            if cursor == end and not self.done:
                self.lock.wait(timeout=.8)
            return {'text': ''.join(list(self.chunks)[max(0, cursor - self.first):]),
                    'next': self.first + len(self.chunks), 'truncated': cursor < self.first,
                    'done': self.done, 'exit': self.exit_code, 'error': self.error}


class Terminals:
    def __init__(self):
        self.lock = threading.Lock()
        self.items = {}
        self.stopping = False

    def start(self, app, body):
        import providers
        if os.name != 'nt':
            raise ValueError('内置原生终端目前支持 Windows。')
        size = dimensions(body)
        item = providers.get_provider(body.get('provider'))
        model = body.get('model')
        app.provider(item['id'], model)
        cli_registry.kind(item)
        project = next((p for p in app.store.projects() if p['id'] == body.get('project_id')), None)
        if not project or not Path(project['path']).is_dir():
            raise ValueError('请选择可用的项目目录。')
        effort = body.get('effort', '')
        if effort or cli_registry.kind(item) == 'agy':
            import reasoning_effort
            cap = app.effort_capability(item['id'], model)
            reasoning_effort.check(cap, effort)
            if not effort and cap.get('executor') == 'agy' and cap.get('mode') == 'level':
                effort = cap['default']
        if cli_registry.kind(item) == 'dsh':
            from cli_dsh_web import WebSession
            term = WebSession()
        else:
            term = Terminal()
        identity = uuid.uuid4().hex
        # Kimi's relay URL is written to the profile config. DSH owns one GUI database per project.
        claim = (item['id'], os.path.normcase(str(Path(project['path']).resolve())))
        term.profile_claim = claim if cli_registry.kind(item) == 'dsh' or (
            cli_registry.kind(item) == 'kimi' and item.get('base_url')) else None
        with term.opening:
            with self.lock:
                if self.stopping:
                    raise ValueError('工作台正在关闭。')
                if len(self.items) >= 4:
                    raise ValueError('请先结束一个已打开的 CLI 终端。')
                if term.profile_claim and any(t.profile_claim == claim and not t.done for t in self.items.values()):
                    raise ValueError('此项目和来源的原生界面已经打开。')
                self.items[identity] = term
            try:
                args, env = launch_spec(term.resources, item, model, app.data_dir, project['path'], identity, effort)
                term.start(args, env, project['path'], size)
            except Exception:
                with self.lock:
                    self.items.pop(identity, None)
                term.release()
                raise
        if cli_registry.kind(item) == 'dsh':
            return {'id': identity, 'web_url': term.web_url, 'note': 'DSH 原生界面运行中 · 使用当前项目和所选 API'}
        note = '终端运行中 · 使用 CLI 自己的交互和历史'
        if cli_registry.kind(item) == 'kimi':
            note += ' · 思考强度由 Kimi 终端控制，可在模型设置中查看'
        if cli_registry.kind(item) == 'qoder':
            note += ' · 审批由 Qoder 终端处理，聊天中的自动允许不会跳过终端审批'
        return {'id': identity, 'note': note}

    def action(self, body):
        action, identity = body.get('action'), body.get('id')
        with self.lock:
            term = self.items.get(identity)
            if not term:
                raise ValueError('终端已结束，请重新打开。')
            term.last_seen = time.monotonic()
            if action == 'close':
                del self.items[identity]
        if action == 'poll':
            return term.poll(body.get('after', 0))
        if action == 'input':
            text = body.get('text')
            if not isinstance(text, str) or not 0 < len(text) <= 32768:
                raise ValueError('终端输入长度无效。')
            term.write({'text': text})
        elif action == 'resize':
            term.write(dimensions(body))
        elif action == 'close':
            term.close()
        else:
            raise ValueError('未知终端操作。')
        return {'ok': True}

    def busy(self):
        with self.lock:
            expired = [key for key, term in self.items.items() if time.monotonic() - term.last_seen > LEASE_SECONDS]
            removed = [self.items.pop(key) for key in expired]
            busy = any(not term.done for term in self.items.values())
        for term in removed:
            term.close()
        return busy

    def shutdown(self):
        with self.lock:
            self.stopping = True
            terms = list(self.items.values())
            self.items.clear()
        for term in terms:
            term.close()
