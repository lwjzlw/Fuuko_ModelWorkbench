"""Interactive terminal session for mw: what plain `mw` opens in a console (also `mw chat`).

Like the common AI command lines: one continuous conversation at a prompt, answers and tool
activity as they happen, slash commands to switch chat, project, model, mode and effort, and
Ctrl+C to stop the current turn. Everything goes through the same backend API as the other mw
commands; the backend may restart for an update while a turn runs (the client reconnects and the
turn continues in the new backend).
"""
from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import re
import sys
import time
import unicodedata

import mw as core
import ui_theme

EXIT = object()
HELP = [
    ('/new', '开始新对话（发出第一条消息时创建，标题取自这条消息）'),
    ('/chats [N]', '列出当前项目最近的对话（编号可用于 /resume）'),
    ('/resume 编号|ID', '接着一个已有对话；/resume 不带参数接着最近一个'),
    ('/show [N]', '显示当前对话最后 N 条消息（默认 6）'),
    ('/project [名称|ID|路径]', '查看或切换项目'),
    ('/model [来源/模型|模型]', '查看或切换模型；/models 列出全部'),
    ('/mode chat|read|full', '切换任务模式'),
    ('/effort 档位|default', '本对话的推理强度（因模型而异）'),
    ('/title 新标题', '修改当前对话标题'),
    ('/cli 命令', '在 CLI 来源的对话里执行它自己的 / 命令（如 /cli /compact）'),
    ('/status', '后台、项目和当前对话'),
    ('/theme [编号|名称|default]', '列出或切换终端主题，/theme import 路径 导入到 MW 主题库'),
    ('/clear', '清屏'),
    ('/exit', '退出（也可以 Ctrl+D 或连按两次 Ctrl+C）'),
]


class Style:
    """ANSI colours when the console supports them (NO_COLOR turns them off)."""

    def __init__(self, stream):
        self.enabled = _enable_vt(stream) and not os.environ.get('NO_COLOR')
        self.profile = {}

    def _wrap(self, code, text, role):
        if not self.enabled:
            return text
        color = self.profile.get('colors', {}).get(role)
        if color:
            rgb = ';'.join(map(str, bytes.fromhex(color[1:])))
            code = ('1;' if code == '1' else '') + '38;2;' + rgb
        return f'\x1b[{code}m{text}\x1b[0m'

    def dim(self, text):
        return self._wrap('2', text, 'muted')

    def bold(self, text):
        return self._wrap('1', text, 'foreground')

    def accent(self, text):
        return self._wrap('36', text, 'accent')

    def good(self, text):
        return self._wrap('32', text, 'success')

    def bad(self, text):
        return self._wrap('31', text, 'error')

    def warn(self, text):
        return self._wrap('33', text, 'warning')


def _enable_vt(stream):
    try:
        if not stream.isatty():
            return False
    except (AttributeError, ValueError):
        return False
    if os.name != 'nt':
        return True
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        handle = kernel32.GetStdHandle(-11 if stream is sys.stdout else -12)
        mode = wintypes.DWORD()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        return bool(mode.value & 0x0004 or kernel32.SetConsoleMode(handle, mode.value | 0x0004))
    except (OSError, AttributeError):
        return False


def _width():
    try:
        return max(40, min(120, os.get_terminal_size().columns))
    except OSError:
        return 80


def _cells(text):
    """Display width in a console: CJK and other wide characters take two cells."""
    return sum(2 if unicodedata.east_asian_width(ch) in ('W', 'F') else 1 for ch in str(text))


def _pad(text, width):
    return str(text) + ' ' * max(0, width - _cells(text))


def _local_time(stamp):
    try:
        return datetime.fromisoformat(str(stamp).replace('Z', '+00:00')).astimezone().strftime('%m-%d %H:%M')
    except ValueError:
        return str(stamp or '')[:16].replace('T', ' ')


def _one_line(text, limit):
    text = ' '.join(str(text or '').split())
    return text if len(text) <= limit else text[:limit - 1] + '…'


class Watcher(core.RunWatcher):
    """Run events rendered for a person at the prompt (stdout), with a quiet spinner while waiting."""

    SPIN = '⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏'

    def __init__(self, session, run_id, chat_id):
        super().__init__(session.client, session.out, run_id, chat_id, on_ask='prompt', stream=True)
        self.session = session
        self.style = session.style
        self.started = time.monotonic()
        self.spinning = False
        self.streamed_text = ''
        self.live = False

    def _write(self, text):
        self._clear_spinner()
        if self.live:
            sys.stdout.write('\n')
            self.live = False
        print(text, flush=True)

    def _clear_spinner(self):
        if self.spinning:
            sys.stdout.write('\r\x1b[2K')
            sys.stdout.flush()
            self.spinning = False

    def idle(self, seconds):
        if seconds < 0.8 or not self.style.enabled or self.live:
            return
        frame = self.SPIN[int(time.monotonic() * 8) % len(self.SPIN)]
        sys.stdout.write('\r\x1b[2K' + self.style.dim(f'{frame} 运行中 · {int(time.monotonic() - self.started)} 秒 · Ctrl+C 停止本轮'))
        sys.stdout.flush()
        self.spinning = True

    def _answer_prompt(self):
        self._clear_spinner()
        super()._answer_prompt()

    def _human(self, event):
        kind = event.get('type')
        style = self.style
        if kind == 'delta':
            if event.get('reset'):
                if self.live:
                    sys.stdout.write('\n')
                    self.live = False
                self.streamed_text = ''
            text = str(event.get('text', ''))
            if text:
                self._clear_spinner()
                sys.stdout.write(text)
                sys.stdout.flush()
                self.live = True
                self.streamed_text += text
            return
        if kind == 'status' and event.get('text'):
            self._write(style.dim('· ' + str(event['text'])))
        elif kind == 'error':
            self._write(style.bad('✗ ' + str(event.get('text', '出错了'))))
        elif kind == 'text':
            segment = event.get('segment')
            if isinstance(segment, dict) and segment.get('final') is False and str(event.get('text', '')).strip():
                self._write(style.dim('  ' + str(event['text']).strip().replace('\n', '\n  ')))
        elif kind == 'input':
            label = '回答已提交' if event.get('kind') == 'answer' else '补充已送出'
            self._write(style.dim('↩ ' + label + '：' + _one_line(event.get('text', ''), 120)))
        elif kind == 'tool':
            key = event.get('call_id') or id(event)
            status = str(event.get('status') or '')
            name = event.get('name', '?')
            if name in ('ask_user', 'user_followup'):
                self.tool_state[key] = status
                return
            owner = event.get('agent_label') or ('子代理 ' + event['agent_id'] if event.get('agent_id') else '')
            display = (owner + ' · ' if owner else '') + name
            if key not in self.tool_state:
                arguments = event.get('arguments') or {}
                self._write(style.accent('● ') + style.bold(display) + ' ' + style.dim(_one_line(core._short(arguments, 300), _width() - len(display) - 4)))
            if status in core.FINAL_TOOL_STATES and self.tool_state.get(key) not in core.FINAL_TOOL_STATES:
                if status in ('error', 'failed', 'denied'):
                    self._write(style.bad(f'  ✗ {display} ' + {'denied': '已拒绝'}.get(status, '失败')))
                elif status == 'cancelled':
                    self._write(style.dim(f'  · {display} 已停止'))
            self.tool_state[key] = status

    def _finish(self, status):
        self._clear_spinner()
        content = self._final_content()
        if self.live:
            sys.stdout.write('\n')
            self.live = False
        if content and content.strip() != self.streamed_text.strip():
            print(('\n' if self.streamed_text else '') + content, flush=True)
        seconds = time.monotonic() - self.started
        label = {'complete': self.style.good('完成'), 'cancelled': self.style.warn('已停止')}.get(status, self.style.bad('失败'))
        print(self.style.dim('─ ') + label + self.style.dim(f' · {seconds:.1f} 秒 · {self.session._source_name()} · {self.session.model}'), flush=True)
        return {'complete': core.EXIT_OK, 'cancelled': core.EXIT_CANCELLED}.get(status, core.EXIT_ERROR)


class Session:
    def __init__(self, client, out, args):
        self.client, self.out = client, out
        self.style = Style(sys.stdout)
        self.style.profile = ui_theme.terminal(client.data_dir)
        self.listed = []
        self.chat = None
        self.title = None
        self.project = core.resolve_project(client, args.project)
        if args.chat_id:
            self._open(client.get('/api/chat', {'id': args.chat_id, 'view': 'header'})['chat'])
        elif args.continue_:
            chats = [c for c in core._visible_chats(client, self.project['id']) if c.get('origin', 'human') == 'human']
            if chats:
                self._open(chats[0])
        selection = core.argparse.Namespace(provider=args.provider, model=args.model)
        self.provider, self.model = core._selection(client, selection, self.chat)
        self.mode = args.mode or client.bootstrap().get('default_mode') or 'full'
        self.effort = None
        self.last_interrupt = 0.0

    # ------------------------------------------------------------ helpers
    def say(self, text=''):
        print(text, flush=True)

    def note(self, text):
        print(self.style.dim(text), flush=True)

    def _open(self, chat):
        if chat.get('project_id') and chat['project_id'] != (self.project or {}).get('id'):
            project = next((p for p in self.client.bootstrap().get('projects') or [] if p.get('id') == chat['project_id']), None)
            if project:
                self.project = project
        self.chat = chat
        if chat.get('provider') and chat.get('model'):
            self.provider, self.model = chat['provider'], chat['model']

    def _source_name(self, provider=None):
        provider = provider or self.provider
        source = next((p for p in self.client.bootstrap().get('providers') or [] if p.get('id') == provider), {})
        return source.get('name') or source.get('label') or provider

    def _is_cli(self):
        source = next((p for p in self.client.bootstrap().get('providers') or [] if p.get('id') == self.provider), {})
        return (source.get('source_kind') or source.get('kind')) == 'cli'

    def banner(self):
        ping = self.client.connect()
        style = self.style
        rule = style.dim('─' * min(_width(), 72))
        self.say(rule)
        self.say(style.bold('模型工作台 · mw') + style.dim(f'  后台 {ping.get("version") or ""}'))
        self.say(style.dim('项目 ') + self.project.get('name', '') + style.dim('   来源 ') + self._source_name()
                 + style.dim(' · ') + str(self.model) + style.dim('   模式 ') + self.mode)
        self.say(style.dim('对话 ') + (self.chat.get('title') or self.chat['id'] if self.chat else '新对话（发出第一条消息时创建）'))
        self.say(style.dim('/help 查看命令 · Ctrl+C 停止本轮 · /exit 退出'))
        self.say(rule)

    # ------------------------------------------------------------ input
    def read(self):
        prompt = self.style.accent('› ') if self.style.enabled else '> '
        line = input('\n' + prompt)
        if line.strip() == '"""':
            parts = []
            while True:
                more = input(self.style.dim('… ') if self.style.enabled else '. ')
                if more.strip() == '"""':
                    break
                parts.append(more)
            return '\n'.join(parts)
        parts = [line]
        while parts[-1].endswith('\\'):
            parts[-1] = parts[-1][:-1]
            parts.append(input(self.style.dim('… ') if self.style.enabled else '. '))
        return '\n'.join(parts)

    def loop(self):
        self.banner()
        while True:
            try:
                line = self.read()
            except EOFError:
                self.say()
                return core.EXIT_OK
            except KeyboardInterrupt:
                now = time.monotonic()
                if now - self.last_interrupt < 2:
                    self.say()
                    return core.EXIT_OK
                self.last_interrupt = now
                self.say()
                self.note('（再按一次 Ctrl+C 退出；/exit 也可以）')
                continue
            text = line.strip()
            if not text:
                continue
            if text.startswith('/') and not text.startswith('//'):
                try:
                    if self.command(text) is EXIT:
                        return core.EXIT_OK
                except core.CliError as error:
                    self.say(self.style.bad('✗ ' + str(error)))
                continue
            if text.startswith('//'):
                line = line.lstrip()[1:]
            try:
                self.send(line)
            except core.CliError as error:
                self.say(self.style.bad('✗ ' + str(error)))

    # ------------------------------------------------------------ turns
    def _ensure_chat(self):
        if self.chat is None:
            body = {'project_id': self.project['id'], 'provider': self.provider, 'model': self.model,
                    'title': self.title or '新对话'}
            self.chat = self.client.post('/api/chats', body)['chat']
            self.title = None
        return self.chat

    def send(self, text, cli_command=None):
        chat = self._ensure_chat()
        body = {'chat_id': chat['id'], 'provider': self.provider, 'model': self.model, 'mode': self.mode, 'text': text}
        if self.effort is not None:
            body['effort'] = '' if self.effort == 'default' else self.effort
            self.effort = None
        if cli_command is not None:
            body['cli_command'] = cli_command
        result = self.client.post('/api/send', body)
        return self.follow(result['run_id'], chat['id'])

    def follow(self, run_id, chat_id):
        watcher = Watcher(self, run_id, chat_id)
        while True:
            try:
                return watcher.run()
            except KeyboardInterrupt:
                watcher._clear_spinner()
                if watcher.live:
                    self.say()
                    watcher.live = False
                if getattr(watcher, 'stopping', False):
                    self.note('已断开观察；本轮仍在停止中，可用 /show 查看结果。')
                    return core.EXIT_CANCELLED
                watcher.stopping = True
                self.note('正在停止本轮…（再按 Ctrl+C 不等待）')
                try:
                    self.client.post('/api/cancel', {'run_id': run_id}, timeout=15)
                except (core.CliError, OSError):
                    pass

    # ------------------------------------------------------------ commands
    def command(self, text):
        name, _, rest = text.partition(' ')
        name, rest = name.lower(), rest.strip()
        handler = {
            '/help': self.c_help, '/?': self.c_help, '/exit': lambda _: EXIT, '/quit': lambda _: EXIT, '/q': lambda _: EXIT,
            '/new': self.c_new, '/chats': self.c_chats, '/resume': self.c_resume, '/show': self.c_show,
            '/project': self.c_project, '/projects': lambda _: self.c_project(''), '/model': self.c_model,
            '/models': self.c_models, '/mode': self.c_mode, '/effort': self.c_effort, '/title': self.c_title,
            '/cli': self.c_cli, '/status': self.c_status, '/clear': self.c_clear, '/theme': self.c_theme,
        }.get(name)
        if handler is not None:
            return handler(rest)
        if self.chat is not None and self._is_cli():
            return self.c_cli(text)
        self.say(self.style.warn('未知命令 ' + name + '；/help 查看可用命令（CLI 来源的对话可用 /cli 执行它自己的命令）。'))
        return None

    def c_help(self, _):
        width = max(_cells(cmd) for cmd, _ in HELP)
        for cmd, desc in HELP:
            self.say('  ' + self.style.accent(_pad(cmd, width)) + '  ' + desc)
        self.note('  多行输入：行尾加 \\ 续行，或单独一行 """ 开始和结束；以 // 开头可发送以 / 开头的消息。')

    def c_new(self, _):
        self.chat, self.title = None, None
        self.note('已准备新对话，发出第一条消息时创建；之后可用 /title 改名。')

    def c_chats(self, rest):
        limit = int(rest) if rest.isdigit() else 10
        chats = core._visible_chats(self.client, self.project['id'])[:limit]
        self.listed = chats
        if not chats:
            self.note(f'项目「{self.project["name"]}」里还没有对话。')
            return
        for index, chat in enumerate(chats, 1):
            mark = self.style.accent('*') if self.chat and chat['id'] == self.chat['id'] else ' '
            when = _local_time(chat.get('updated_at'))
            source = self._source_name(chat.get('provider'))
            self.say(f'{mark}{index:>3}. ' + _pad(_one_line(chat.get('title') or '新对话', 36), 36) + self.style.dim(f'  {when}  {source} · {chat.get("model")}'))
        self.note('用 /resume 编号 接着其中一个对话。')

    def c_resume(self, rest):
        if not rest:
            chats = [c for c in core._visible_chats(self.client, self.project['id']) if c.get('origin', 'human') == 'human']
            if not chats:
                self.note('没有可接续的对话。')
                return
            chat = chats[0]
        elif rest.isdigit() and 1 <= int(rest) <= len(self.listed):
            chat = self.listed[int(rest) - 1]
        else:
            chat = self.client.get('/api/chat', {'id': rest, 'view': 'header'})['chat']
        self._open(chat)
        self.note(f'已切换到「{chat.get("title") or chat["id"]}」（{self._source_name()} · {self.model}）。')
        self.c_show('4')

    def c_show(self, rest):
        if self.chat is None:
            self.note('当前是新对话，还没有消息。')
            return
        limit = int(rest) if rest.isdigit() else 6
        chat = self.client.get('/api/chat', {'id': self.chat['id']}).get('chat') or {}
        for message in (chat.get('messages') or [])[-limit:]:
            role = message.get('role')
            head = self.style.accent('你') if role == 'user' else self.style.good('模型')
            status = message.get('status')
            if status and status not in ('complete', 'done'):
                head += self.style.dim(f' [{status}]')
            self.say('\n' + head)
            self.say(str(message.get('content') or ''))

    def c_project(self, rest):
        projects = [p for p in self.client.bootstrap().get('projects') or [] if p.get('kind') != 'auxiliary' and not p.get('archived')]
        if not rest:
            for project in projects:
                mark = self.style.accent('*') if project['id'] == self.project['id'] else ' '
                self.say(f'{mark} ' + project['name'] + self.style.dim('  ' + str(project.get('path') or '')))
            self.note('用 /project 名称 切换。')
            return
        self.project = core.resolve_project(self.client, rest)
        self.chat = None
        self.note(f'已切换到项目「{self.project["name"]}」；下一条消息开始新对话。')

    def c_models(self, _):
        boot = self.client.bootstrap()
        for source in boot.get('providers') or []:
            try:
                models = core._catalog(self.client, source)
            except (core.CliError, OSError):
                models = source.get('models') or []
            ids = [m.get('id') if isinstance(m, dict) else m for m in models if core._chat_option(m)]
            if not ids:
                continue
            self.say(self.style.bold(source['id']) + self.style.dim('  ' + str(source.get('name') or source.get('label') or '')))
            self.say('  ' + ', '.join(('*' + i if source['id'] == self.provider and i == self.model else i) for i in ids[:30])
                     + (self.style.dim(f' …共 {len(ids)} 个') if len(ids) > 30 else ''))

    def c_model(self, rest):
        if not rest:
            self.say(f'当前：{self._source_name()} · {self.model}' + self.style.dim(f'（{self.provider}/{self.model}）'))
            self.note('用 /model 来源/模型 或 /model 模型 切换；/models 列出全部。')
            return
        boot = self.client.bootstrap()
        sources = boot.get('providers') or []
        provider, model = self.provider, rest
        # Only a registered source prefix separates source/model. Slashes inside a
        # model ID (for example kimi-code/k3) belong to the model.
        explicit = next((p for p in sorted(sources, key=lambda p: len(p.get('id', '')), reverse=True)
                         if p.get('id') and rest.startswith(p['id'] + '/')), None)
        if explicit is not None:
            provider, model = explicit['id'], rest[len(explicit['id']) + 1:]
        source = next((p for p in boot.get('providers') or [] if p.get('id') == provider), None)
        if source is None:
            raise core.CliError(f'没有来源「{provider}」；/models 查看。')
        if not model:
            raise core.CliError('请在来源后填写模型 ID；/models 查看。')
        ids = [m.get('id') if isinstance(m, dict) else m for m in core._catalog(self.client, source) if core._chat_option(m)]
        if model not in ids:
            hits = [i for i in ids if model.lower() in str(i).lower()]
            if len(hits) != 1:
                raise core.CliError(f'来源「{provider}」里没有唯一匹配「{model}」的模型' + (f'：{", ".join(hits[:8])}' if hits else '') + '。')
            model = hits[0]
        if self.chat is not None:
            self.client.post('/api/chat/update', {'id': self.chat['id'], 'provider': provider, 'model': model})
        self.provider, self.model = provider, model
        self.note(f'已切换到 {self._source_name()} · {model}。')

    def c_mode(self, rest):
        if rest not in ('chat', 'read', 'full'):
            self.say(f'当前模式：{self.mode}（可选 chat / read / full）')
            return
        self.mode = rest
        self.note(f'任务模式：{rest}。')

    def c_effort(self, rest):
        if not rest:
            self.say('当前对话推理强度：' + str((self.chat or {}).get('effort') or '跟随来源设置'))
            self.note('用 /effort 档位（如 low / medium / high / max）或 /effort default 修改，下一条消息生效。')
            return
        if not re.fullmatch(r'[a-z]{2,10}', rest):
            raise core.CliError('推理强度档位无效。')
        self.effort = rest
        self.note(f'下一条消息的推理强度：{rest}（并保存到对话）。')

    def c_title(self, rest):
        if not rest:
            self.say('当前标题：' + str((self.chat or {}).get('title') or '（新对话）'))
            return
        if self.chat is None:
            raise core.CliError('新对话的标题取自第一条消息；发出消息后再用 /title 改名。')
        self.chat = self.client.post('/api/chat/update', {'id': self.chat['id'], 'title': rest}).get('chat') or {**self.chat, 'title': rest}
        self.note(f'标题：{rest}')

    def c_cli(self, rest):
        line = rest.strip()
        if not line.startswith('/'):
            raise core.CliError('用法：/cli /命令 参数，例如 /cli /compact。')
        chat = self._ensure_chat()
        words = line.split(None, 1)
        result = self.client.post('/api/cli/command', {'chat_id': chat['id'], 'provider': self.provider,
                                  'command': words[0], 'arguments': words[1] if len(words) > 1 else ''})
        action = result.get('action')
        if action == 'run_command':
            body = {'chat_id': chat['id'], 'provider': self.provider, 'model': self.model, 'mode': 'full',
                    'text': line, 'cli_command': result['cli_command']}
            run = self.client.post('/api/send', body)
            return self.follow(run['run_id'], chat['id'])
        if action == 'new_chat':
            self.c_new('')
            return None
        if result.get('text'):
            self.say(str(result['text']))
        elif result.get('ok') is False:
            raise core.CliError(str(result.get('error') or '命令未执行。'))
        else:
            self.note('命令已处理（' + str(action or 'ok') + '）。')
        return None

    def c_status(self, _):
        ping = self.client.connect()
        self.say(f'后台：版本 {ping.get("version")}，PID {ping.get("pid")}，' + ('有任务在跑' if ping.get('busy') else '空闲')
                 + ('，代码已过期（关窗重开后更新）' if ping.get('stale') else ''))
        self.say(f'项目：{self.project["name"]}  {self.project.get("path") or ""}')
        self.say(f'模型：{self._source_name()} · {self.model}   模式：{self.mode}')
        self.say('对话：' + (f'{self.chat.get("title") or ""}（{self.chat["id"]}）' if self.chat else '新对话'))

    def c_theme(self, arg):
        import theme_import
        root = self.client.data_dir
        try:
            if arg == 'default':
                key = ''
            elif arg == 'import' or arg.startswith('import '):
                rest = arg[6:].strip()
                choice = re.match(r'^(\d{1,2})\s+(.+)$', rest)
                path = Path((choice[2] if choice else rest).strip('"').strip("'")).expanduser()
                if not path.is_file() or path.stat().st_size > theme_import.MAX_DOCUMENT:
                    raise ValueError('请用 /theme import 文件路径 指定不超过 3 MiB 的本地文件。')
                items = theme_import.preview(path.read_text(encoding='utf-8-sig'), path.name)
                if len(items) > 1 and not choice:
                    for i, p in enumerate(items, 1):
                        self.say(f'{i:>3}. {p["name"]} · {p["source"]}')
                    self.note('请选择其中一套，输入 /theme import 编号 文件路径')
                    return
                index = int(choice[1]) if choice else 1
                if not 1 <= index <= len(items):
                    raise ValueError('文件中的主题编号无效。')
                key = ui_theme.remember(root, items[index-1])['id']
            else:
                items = ui_theme.catalog(root)
                if not arg:
                    for i, p in enumerate(items, 1):
                        mark = '*' if self.style.profile.get('id') == p['id'] else ' '
                        self.say(f'{mark}{i:>3}. {p["name"]} · {p["source"]}')
                    self.note('用 /theme 编号 切换，/theme import 路径 导入，/theme default 恢复终端默认色。')
                    return
                matches = [p for i, p in enumerate(items, 1) if arg == str(i) or arg == p['name']]
                if len(matches) != 1:
                    raise ValueError('未找到唯一的主题，请输入 /theme 查看编号。')
                key = matches[0]['id']
            self.style.profile = ui_theme.terminal(root, key)
        except (OSError, ValueError, RuntimeError) as exc:
            raise core.CliError(f'终端主题未变。{exc}') from None
        self.say(self.style.accent('终端配色 · ') + self.style.profile.get('name', '默认'))

    def c_clear(self, _):
        if self.style.enabled:
            sys.stdout.write('\x1b[2J\x1b[H')
            sys.stdout.flush()
        self.banner()


def run(client, out, args):
    if out.json:
        raise core.CliError('交互式会话不支持 --json；程序调用请用 mw send / watch。', core.EXIT_USAGE)
    try:
        import readline  # noqa: F401  (line editing and history where available; Windows consoles have their own)
    except ImportError:
        pass
    session = Session(client, out, args)
    return session.loop()
