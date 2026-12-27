"""Interactive agy transport: queued follow-ups and native concurrent-prompt steering.

The ACP wire transport is shared with Kimi; model selection, prompt concurrency,
questions and output ownership follow agy's protocol, not Kimi's capabilities.
"""
from __future__ import annotations

from collections import deque
import json
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
import time
import uuid

import cli_adapter_common
import cli_agy
import cli_kimi
import cli_links
import cli_rules


def prompt_blocks(request):
    """Map MW content blocks to ACP without altering image bytes or MIME type.

    A model's image support is decided by agy/upstream, not a local model-name
    guess or the optional ACP capability advertisement.
    """
    content = request.get('messages', [{}])[-1].get('content', '')
    if isinstance(content, str):
        return [{'type': 'text', 'text': content}] if content.strip() else []
    if not isinstance(content, list):
        raise ValueError('agy 消息格式无效；本次未发送。')
    blocks = []
    for block in content:
        if not isinstance(block, dict):
            raise ValueError('agy 消息块格式无效；本次未发送。')
        if block.get('type') == 'text' and isinstance(block.get('text'), str):
            if block['text'].strip(): blocks.append({'type': 'text', 'text': block['text']})
        elif block.get('type') == 'image':
            data, mime = block.get('data'), block.get('mime')
            if not isinstance(data, str) or not data or not isinstance(mime, str) or not mime:
                raise ValueError('agy 图片消息缺少原始图片数据或 MIME 类型；本次未发送。')
            blocks.append({'type': 'image', 'mimeType': mime, 'data': data})
        else:
            raise ValueError('当前 agy ACP 传输尚未实现此消息块格式；本次未发送，未静默省略附件。')
    return blocks


def note_prompt(notes):
    """Supplements for one ACP prompt: joined text, or text + original attachment blocks."""
    if not any(r.get('blocks') for r in notes):
        return '\n\n'.join(r['text'] for r in notes)
    blocks = []
    for note in notes:
        if note.get('text'):
            blocks.append({'type': 'text', 'text': note['text']})
        if note.get('blocks'):
            blocks.extend(prompt_blocks({'messages': [{'content': note['blocks']}]}))
    return blocks


class Acp(cli_kimi._Acp):
    source = 'agy'

    def __init__(self, command, cwd, emit, inbox, mode, options, awake=None):
        self.emit, self.inbox, self.mode, self.options, self.awake = emit, inbox, mode, dict(options, approval='ask'), awake
        self.messages, self.tail, self.pending = queue.Queue(maxsize=1024), deque(maxlen=24), []
        self.next_id, self.session, self.text, self.tools, self.commands, self.config = 0, None, [], {}, set(), []
        self.accept_updates, self.closed = False, False
        self.output_size, self.deadline, self.segment_start = 0, None, 0
        self.pending_questions = {}
        self.steering = {}
        self.answered_questions = set()
        self.question_calls = set()
        self.process = subprocess.Popen(command, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, env=cli_agy._popen_kwargs()['env'],
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.job = None
        try:
            from ai_platform_bridge import load_platform
            load_platform()
            from ai_platform.tools.process import _windows_job
            self.job = _windows_job(self.process)
        except BaseException:
            self.process.kill(); self.process.wait(timeout=5)
            raise
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.err_reader = threading.Thread(target=cli_agy._drain, args=(self.process.stderr, self.tail.append, 2000), daemon=True)
        self.reader.start(); self.err_reader.start()

    def _event(self, event):
        params = event.get('params') or {}
        if self.session and params.get('sessionId', self.session) != self.session:
            return
        update = params.get('update') or {}
        kind = update.get('sessionUpdate')
        if self.accept_updates and kind == 'plan':
            self._plan_event(update)
            return
        if self.accept_updates and kind == 'tool_call':
            self.segment()
        if self.accept_updates and kind in ('tool_call', 'tool_call_update'):
            native_id = update.get('toolCallId')
            if isinstance(native_id, str) and 0 < len(native_id) <= 300:
                if update.get('name') == 'ask_question':
                    self.question_calls.add(native_id)
                if native_id in self.question_calls:
                    raw = update.get('rawInput') or update.get('args') or {}
                    rows = raw.get('questions') if isinstance(raw, dict) else None
                    questions = [r for r in rows if isinstance(r, dict) and isinstance(r.get('question'), str)
                                 and r['question'].strip()] if isinstance(rows, list) else []
                    if questions and native_id not in self.answered_questions and update.get('status', 'pending') in ('pending','in_progress'):
                        # Sparse updates of the same tool refine its questions without
                        # overwriting a second ask_question in this turn.
                        self.pending_questions[native_id] = questions
                    if update.get('status') == 'failed':
                        self.pending_questions.pop(native_id, None)
                        super()._tool_event({**update, 'name':'ask_question'})
                    return
        # agent_thought_chunk (agy's "Thought for N s") becomes a display-only thought
        # segment in the common mapper; only agent_message_chunk is reply text.
        super()._event(event)

    def _permission(self, params):
        cancelled = {'outcome': {'outcome': 'cancelled'}}
        choices = [r for r in params.get('options', []) if isinstance(r, dict)
            and isinstance(r.get('optionId'), str) and isinstance(r.get('name'), str)]
        if self.mode != 'full' or not choices or not getattr(self.inbox, 'enabled', False):
            rejected = next((r for r in choices if r.get('kind') in ('reject_once', 'reject_always')), None)
            return {'outcome': {'outcome': 'selected', 'optionId': rejected['optionId']}} if rejected else cancelled
        tool = params.get('toolCall') or {}
        identity = 'agy-permission-' + uuid.uuid4().hex
        question = 'agy 请求审批：' + str(tool.get('title') or '请选择')
        if tool.get('rawInput'):
            question += '\n' + cli_agy.redact(json.dumps(tool['rawInput'], ensure_ascii=False), 1500)
        arguments, by_label = cli_adapter_common.acp_choice_card(question, choices)
        if arguments is None:
            self.emit('status', text='agy 的审批过长或选项无法区分，已取消选择。')
            return cancelled
        arguments['interaction_kind'] = 'permission'
        self._queue_notes(self._input())
        origin = tool.get('toolCallId')
        ownership = {'parent_call_id': origin} if isinstance(origin, str) and 0 < len(origin) <= 300 else {}
        self.emit('tool', name='ask_user', arguments=arguments, call_id=identity, status='waiting', **ownership)
        held = self.awake is not None and getattr(self.awake, 'active', False)
        if held: self.awake.release()
        answer = None
        try:
            while self.process.poll() is None:
                if self.deadline and time.monotonic() > self.deadline: break
                answer = self._answer_for(identity)
                if answer: break
                time.sleep(.05)
        finally:
            if held: self.awake.acquire()
        if answer is None:
            self.emit('tool', name='ask_user', arguments=arguments, call_id=identity, status='error',
                result={'ok': False, 'error': '审批未收到回答；操作未获批准。'}, **ownership)
            return cancelled
        selected = by_label.get(answer['text'].strip())
        self.emit('input_ack', ids=[answer['id']])
        self.emit('tool', name='ask_user', arguments=arguments, call_id=identity, status='complete',
            result={'ok': True, 'result': {'answer': answer['text'], 'from': 'user', 'accepted': selected is not None}}, **ownership)
        if selected is None:
            self.emit('status', text='agy 的此审批只接受列出的选项；自由文字未被当作授权。')
            return cancelled
        return {'outcome': {'outcome': 'selected', 'optionId': selected['optionId']}}

    def _prompt(self, content, notes=()):
        self.next_id += 1
        identity = self.next_id
        blocks = [{'type': 'text', 'text': content}] if isinstance(content, str) else content
        self.send({'jsonrpc': '2.0', 'id': identity, 'method': 'session/prompt',
            'params': {'sessionId': self.session, 'prompt': blocks}})
        self.steering[identity] = list(notes)
        return identity

    def _receive(self):
        if self.deadline and time.monotonic() > self.deadline:
            self.notify('session/cancel', {'sessionId': self.session})
            raise cli_kimi.KimiError('agy ACP 等待超过本轮上限。', 'cli_agy_timeout')
        try:
            event = self.messages.get(timeout=0.05)
        except queue.Empty:
            return None
        if event is None:
            raise cli_kimi.KimiError('agy ACP 在最终回执前退出。', 'cli_agy_exit')
        if isinstance(event, BaseException):
            raise event
        if not isinstance(event, dict):
            raise cli_kimi.KimiError('agy ACP 回执不是对象。')
        return event

    def prompts(self, content):
        self._prompt(content)
        turns = 0
        while self.steering:
            notes = self._input()
            if notes:
                self._queue_notes(notes)
                if any(r.get('send_now') for r in self.pending):
                    queued = self._take_followup()
                    self._prompt(note_prompt(queued), queued)
                    self.emit('status', text='正在将补充交给 agy 的当前任务；正在执行的工具会继续完成。')
                else:
                    self.emit('status', text='补充已排队；agy 当前轮次结束后会在同一会话继续处理。')
            event = self._receive()
            if event is None:
                continue
            if event.get('method'):
                self._event(event)
                continue
            identity = event.get('id')
            if identity not in self.steering:
                raise cli_kimi.KimiError('agy ACP 返回了不匹配的请求编号。')
            delivered = self.steering.pop(identity)
            if 'error' in event:
                error = event.get('error') or {}
                raise cli_kimi.KimiError('agy ACP 请求失败：' + cli_agy.redact(error.get('message', '未知错误')), 'cli_agy_rpc')
            result = event.get('result')
            if not isinstance(result, dict) or result.get('stopReason') != 'end_turn':
                raise cli_kimi.KimiError('agy 本轮未正常完成：' + str((result or {}).get('stopReason', '缺少结果')), 'cli_agy_incomplete')
            turns += 1
            if delivered:
                self.emit('input_ack', ids=[r['id'] for r in delivered], delivery='cli_confirmed')
            usage = result.get('usage') or {}
            raw = {target: usage[source] for source, target in (
                ('inputTokens', 'input_tokens'), ('outputTokens', 'output_tokens'),
                ('cachedReadTokens', 'cache_read_input_tokens'), ('cachedWriteTokens', 'cache_creation_input_tokens'))
                if type(usage.get(source)) is int and usage[source] >= 0}
            if raw:
                self.emit('usage', raw=raw, protocol='anthropic', step=turns)
            if self.steering:
                continue
            if self.pending_questions:
                self.segment()
                answers = []
                for native_id, questions in self.pending_questions.items():
                    for item in questions:
                        answers.append(self.answer_question(native_id, item))
                self.answered_questions.update(self.pending_questions)
                self.pending_questions.clear()
                # agy takes one follow-up prompt for the whole batch. Keep the
                # text of a single answer unchanged and acknowledge all IDs only
                # after the follow-up has actually completed.
                texts = ['（已跳过）' if answer.get('skipped') else answer['text'] for answer in answers]
                reply = texts[0] if len(texts) == 1 else '\n\n'.join(
                    f"{i}. {text}" for i, text in enumerate(texts, 1))
                self._prompt(reply, answers)
                continue
            self._queue_notes(self._input())
            if self.pending:
                queued, self.pending = self.pending, []
                self.segment()
                self._prompt(note_prompt(queued), queued)
        return turns

    def answer_question(self, native_id, item):
        if not getattr(self.inbox, 'enabled', False):
            raise cli_kimi.KimiError('当前运行无法接收 agy 提问的回答。', 'cli_agy_question')
        # A note entered before the question appeared must not authorize it.
        self._queue_notes(self._input())
        identity = 'agy-ask-' + uuid.uuid4().hex
        arguments = cli_adapter_common.question_arguments(item['question'], item.get('options'), native=item)
        self.emit('tool', name='ask_user', call_id=identity, arguments=arguments, status='waiting', parent_call_id=native_id)
        held = self.awake is not None and getattr(self.awake, 'active', False)
        if held: self.awake.release()
        answer = None
        try:
            while self.process.poll() is None:
                if self.deadline and time.monotonic() > self.deadline:
                    break
                answer = self._answer_for(identity)
                if answer:
                    break
                time.sleep(0.05)
        finally:
            if held: self.awake.acquire()
        if answer is None:
            self.emit('tool', name='ask_user', call_id=identity, arguments=arguments, status='error',
                result={'ok': False, 'error': 'agy 提问未收到回答；本轮结束。'},parent_call_id=native_id)
            raise cli_kimi.KimiError('agy 提问未收到回答。', 'cli_agy_question')
        receipt = ({'answered': False, 'skipped': True} if answer.get('skipped')
                   else {'answer': answer['text'], 'from': 'user'})
        self.emit('tool', name='ask_user', call_id=identity, arguments=arguments, status='complete',
            result={'ok': True, 'result': receipt},parent_call_id=native_id)
        return answer

    def close(self, *, cancel=True):
        if self.closed:
            return self.process.returncode
        self.closed, self.accept_updates = True, False
        try:
            if self.session and self.process.poll() is None:
                if cancel: self.notify('session/cancel', {'sessionId': self.session})
                self.deadline = None
                self.request('session/close', {'sessionId': self.session}, timeout=10)
        except (cli_kimi.KimiError, OSError):
            pass
        try:
            self.process.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            # agy persists the question/answer and finishes backend shutdown
            # after closing the ACP session; Kimi's 3-second grace is too short.
            self.process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.process.kill(); self.process.wait(timeout=5)
        finally:
            if self.job: self.job()
            for stream in (self.process.stdout, self.process.stderr):
                try: stream.close()
                except (OSError, ValueError): pass
            self.reader.join(timeout=1); self.err_reader.join(timeout=1)
        return self.process.returncode


def _initialize(client):
    hello = client.request('initialize', {'protocolVersion': 1, 'clientCapabilities': {
        'fs': {'readTextFile': False, 'writeTextFile': False}, 'terminal': False},
        'clientInfo': {'name': 'ModelWorkbench', 'version': '1'}})
    if hello.get('protocolVersion') != 1:
        raise ValueError('agy ACP 协议版本不匹配。')


def catalog_models(command, timeout):
    """Read the official ACP catalog without a prompt or a new user-history entry."""
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryDirectory(prefix='mw-agy-catalog-') as folder:
        # session/new writes state even without a prompt. Use a disposable store
        # and let agy use its own authentication. Never copy credentials into it.
        args = [*command, 'acp', '--gemini-dir', str(Path(folder) / 'gemini'),
                '--disable-telemetry', '--include-default-customizations=false']
        client = Acp(args, folder, lambda *a, **kw: None, None, 'chat', {})
        try:
            client.deadline = deadline
            _initialize(client)
            state = client.request('session/new', {'cwd': folder, 'mcpServers': [], 'additionalDirectories': []})
            session = state.get('sessionId')
            if not isinstance(session, str) or not cli_agy._CONVERSATION_ID.fullmatch(session):
                return []
            client.session = session
            catalog = state.get('models')
            models = catalog.get('availableModels') if isinstance(catalog, dict) else None
            if not isinstance(models, list):
                return []
            rows, seen = [], set()
            for item in models:
                identity = item.get('modelId') if isinstance(item, dict) else None
                if not isinstance(identity, str) or not cli_agy._MODEL_ID.fullmatch(identity) or identity in seen:
                    continue
                seen.add(identity)
                name = item.get('name')
                label = ' '.join(name.split()) if isinstance(name, str) else ''
                rows.append({'id': identity, 'label': (label or identity)[:200]})
        except (cli_kimi.KimiError, ValueError):
            return []
        finally:
            code = client.close(cancel=False)
        return rows if code == 0 else []


def run(request, emit, inbox, rules='', linked=None, awake=None):
    client = None
    try:
        blocks = prompt_blocks(request)
        if not blocks: raise ValueError('本轮消息为空，未调用 agy。')
        import reasoning_effort
        options = reasoning_effort.cli_options(cli_agy.load_options(request['data_dir']), request.get('effort', ''), 'agy')
        # These print-only settings have no verified ACP equivalent. Never
        # silently drop a user's project binding or permission settings.
        unsupported = [k for k in ('project', 'settings', 'disable_slash_commands') if options.get(k)]
        if unsupported:
            raise ValueError('agy 设置在启动期间变化，以下覆盖需要 print 兼容模式：' + '、'.join(unsupported) + '。配置已保留，请重新发送以按当前设置运行。')
        base = cli_agy.find_agy()
        if not base: raise ValueError('未找到 Antigravity CLI（agy）。')
        cwd = request['workspace']
        if not Path(cwd).is_dir(): raise ValueError('项目目录不存在，未调用 agy。')
        model = request.get('model', '')
        if not isinstance(model, str) or not cli_agy._MODEL_ID.fullmatch(model): raise ValueError('agy 模型名无效。')
        mode = request.get('mode', 'full')
        linked = linked or []
        directories = sorted(set(options['add_dirs'] + [str(Path(r['path']).parent) for r in linked]))
        command = list(base) + ['acp']
        for directory in directories: command += ['--add-dir', directory]
        if options['agent']: command += ['--agent', options['agent']]
        if options['sandbox']: command += ['--sandbox']
        if mode == 'full' and options['skip_permissions']: command += ['--dangerously-skip-permissions']
        started = time.monotonic()
        client = Acp(command, cwd, emit, inbox, mode, options, awake)
        client.deadline = started + options['print_timeout'] if options['print_timeout'] else None
        _initialize(client)
        session = cli_agy.load_conversation(request['data_dir'], request.get('chat_id', ''), model=model) if options['resume'] else None
        resumed = bool(session)
        if session:
            client.session = session
            try:
                state = client.request('session/resume', {'sessionId': session, 'cwd': cwd, 'mcpServers': []})
            except cli_kimi.KimiError as error:
                missing = error.rpc_code == -32602 and any(text in str(error).lower() for text in (
                    'unknown sessionid', 'unknown session id', 'session not found', 'conversation not found'))
                if not missing: raise
                # Resume is still before any prompt. Only an explicit unknown
                # session permits one fresh session; auth/network errors do not.
                emit('status', text='上次 agy 会话不存在，本轮建立新会话并重新带入工作约定；原绑定保留至新会话可用。')
                session, client.session, resumed = None, None, False
        if not session:
            state = client.request('session/new', {'cwd': cwd, 'mcpServers': [], 'additionalDirectories': directories})
            session = state.get('sessionId')
            if not isinstance(session, str) or not cli_agy._CONVERSATION_ID.fullmatch(session): raise ValueError('agy 返回了无效会话编号。')
            client.session = session
        models = state.get('models') or {}
        native_models = [r['modelId'] for r in models.get('availableModels', [])
                         if isinstance(r, dict) and isinstance(r.get('modelId'), str)]
        model = cli_agy.resolve_model(model, request.get('effort', ''), models=native_models)
        if model not in native_models:
            raise ValueError('所选模型不在 agy ACP 目录中；请刷新模型列表。')
        # ACP has confirmed an exact model ID, including fixed choices such as
        # Orchestrator. A worker's empty CLI cache must not add a global effort.
        client.request('session/set_model', {'sessionId': session, 'modelId': model})
        native_mode = cli_agy.agy_mode(mode, options)
        client.request('session/set_mode', {'sessionId': session, 'modeId': native_mode})
        cli_agy.save_conversation(request['data_dir'], request.get('chat_id', ''), session, model)
        context = cli_links.note(linked, full=cli_links.needs_full(linked, session))
        preface = cli_rules.compose(cli_agy.LABEL, model, cwd, mode, rules)
        if preface and not resumed: context = cli_agy.with_preface(preface, context)
        if context.strip(): blocks.insert(0, {'type': 'text', 'text': context})
        emit('status', text='已交给 agy ACP，模式 ' + native_mode + '；支持补充排队、Send now 与提问回答。')
        client.accept_updates = True
        turns = client.prompts(blocks)
        client.finish_thought()
        final = ''.join(client.text[client.segment_start:])
        if not final.strip(): raise ValueError('agy ACP 没有返回公开文字；未报告成功。')
        exit_code = client.close(cancel=False)
        if exit_code != 0: raise ValueError(f'agy ACP 返回结果后异常退出（退出码 {exit_code}）；未报告成功。')
        cli_links.mark_sent(linked, session)
        emit('result', text=final, returned_model=model, steps=turns, usage={}, completion_basis='cli_terminal_only')
        return 0
    except (cli_kimi.KimiError, OSError, ValueError, subprocess.SubprocessError) as error:
        if client:
            client.segment()
        emit('error', code=getattr(error, 'code', 'cli_agy_acp').replace('kimi', 'agy'), stage='execution',
            text=cli_agy.redact(str(error).replace('Kimi', 'agy')))
        return 1
    finally:
        if client: client.close()
