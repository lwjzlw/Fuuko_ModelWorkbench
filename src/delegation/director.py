"""Local orchestration entry for assistants; the human entry remains Launch.pyw.

Only the authenticated loopback workbench is contacted. This module never reads
provider credentials and never retries a submission or changes its selected model.
"""
from __future__ import annotations
if __name__ == '__main__':  # run by path: the other module folders (see mw_paths.py) become importable
    import sys as _sys, pathlib as _pathlib; _sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
    import mw_paths  # noqa: E402,F401

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import local_settings
DATA_DIR = local_settings.data_dir()
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
TERMINAL = frozenset(('complete', 'error', 'cancelled'))


class DirectorError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        fp.close()
        raise DirectorError('redirect_refused', '本机接口返回重定向，已拒绝转发访问凭证。')


class Client:
    """A client with no configurable hostname, proxies, redirects, or retries."""

    def __init__(self, port, token, *, timeout=15):
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise DirectorError('session_invalid', '本机工作台端口无效。')
        if not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9_-]{20,512}', token):
            raise DirectorError('session_invalid', '本机访问凭证格式无效。')
        self.base_url = 'http://127.0.0.1:' + str(port)
        self._token = token
        self.timeout = timeout
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def redact(self, value):
        if isinstance(value, str):
            return value.replace(self._token, '[本机访问凭证已隐藏]')
        if isinstance(value, dict):
            return {key: self.redact(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.redact(item) for item in value]
        return value

    def request(self, path, body=None, *, query=None):
        if not isinstance(path, str) or not re.fullmatch(r'/api/[a-z_]+(?:/[a-z_]+)?', path):
            raise DirectorError('route_invalid', '仅允许调用本机工作台接口。')
        url = self.base_url + path
        if query:
            url += '?' + urllib.parse.urlencode(query)
        payload = None if body is None else json.dumps(body, ensure_ascii=False).encode('utf-8')
        request = urllib.request.Request(url, data=payload, method='GET' if body is None else 'POST',
                                         headers={'X-Workbench-Token': self._token,
                                                  'Content-Type': 'application/json; charset=utf-8'})
        if body is not None and path in ('/api/chats', '/api/send'):
            import auxiliary_chats
            for name, value in auxiliary_chats.client_headers(path).items():
                request.add_header(name, value)
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                if response.status != 200:
                    raise DirectorError('http_error', '本机接口未返回成功状态。')
                raw = response.read(MAX_RESPONSE_BYTES + 1)
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise DirectorError('response_too_large', '本机接口结果超过读取限制。')
        except urllib.error.HTTPError as error:
            status = error.code
            error.close()
            if 300 <= status < 400:
                raise DirectorError('redirect_refused', '本机接口返回重定向，已拒绝转发访问凭证。') from None
            raise DirectorError('http_error', '本机请求未完成（HTTP ' + str(status) + '）；没有自动重发。') from None
        except (urllib.error.URLError, OSError, TimeoutError):
            raise DirectorError('connection_error', '无法完成本机工作台请求；没有自动重发。') from None
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeError):
            raise DirectorError('response_invalid', '本机接口未返回有效 JSON。') from None
        if not isinstance(data, dict):
            raise DirectorError('response_invalid', '本机接口响应结构无效。')
        return data


def _session_client(data_dir):
    try:
        with (Path(data_dir) / 'session.json').open('rb') as handle:
            raw = handle.read(8193)
        if len(raw) > 8192:
            return None
        session = json.loads(raw)
        client = Client(session.get('port'), session.get('token'), timeout=2)
        ping = client.request('/api/ping')
        if ping.get('ok') is True and isinstance(ping.get('version'), str):
            client.timeout = 15
            return client
    except (OSError, ValueError, TypeError, AttributeError, DirectorError):
        return None
    return None


def connect():
    """Reuse or start only the installed workbench and its fixed data directory."""
    client = _session_client(DATA_DIR)
    if client:
        return client
    if not (ROOT / 'server.py').is_file():
        raise DirectorError('server_missing', '工作台 server.py 不存在。')
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        python = Path(sys.executable).with_name('python.exe')
        if not python.is_file():
            python = Path(sys.executable)
        subprocess.Popen([str(python), '-B', str(ROOT / 'server.py'), '--data-dir', str(DATA_DIR)],
                         cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
    except OSError:
        raise DirectorError('startup_failed', '无法启动本机工作台服务。') from None
    deadline = time.monotonic() + 20
    for _ in range(80):
        if time.monotonic() >= deadline:
            break
        time.sleep(.25)
        client = _session_client(DATA_DIR)
        if client:
            return client
    raise DirectorError('startup_failed', '本机工作台尚未就绪，请通过桌面入口检查启动状态。')


def project_path(value):
    try:
        selected = Path(value)
        if not selected.is_absolute():
            raise DirectorError('project_invalid', '--project 必须是已存在的绝对目录。')
        selected = selected.resolve(strict=True)
        if not selected.is_dir() or selected == Path(selected.anchor) or selected == Path.home().resolve():
            raise DirectorError('project_invalid', '请选择具体项目目录，不能选择盘根或用户主目录。')
        return selected
    except (OSError, RuntimeError, ValueError, TypeError):
        raise DirectorError('project_invalid', '项目目录不存在或无法访问。') from None


def read_prompt(value):
    try:
        with Path(value).open('rb') as handle:
            raw = handle.read(200001)
        if len(raw) > 200000:
            raise DirectorError('prompt_invalid', '提示文件过大，最多支持 50000 个字符。')
        text = raw.decode('utf-8-sig').strip()
    except (OSError, ValueError, UnicodeError, TypeError):
        raise DirectorError('prompt_invalid', '提示文件须为可读取的 UTF-8 文件。') from None
    if not text or len(text) > 50000:
        raise DirectorError('prompt_invalid', '提示不能为空，且最多支持 50000 个字符。')
    return text


def _path_equal(left, right):
    try:
        return os.path.normcase(str(Path(left).resolve())) == os.path.normcase(str(Path(right).resolve()))
    except (OSError, RuntimeError, TypeError, ValueError):
        return False


class Director:
    def __init__(self, client, *, poll_interval=.5, sleep=time.sleep):
        self.client = client
        self.poll_interval = poll_interval
        self.sleep = sleep
        self.result = {'chat_id': None, 'run_id': None, 'status': 'error', 'text': '', 'tool_count': 0}
        self._tool_ids = set()
        self._after = 0
        self._output = ''
        self._error_text = ''

    def _poll(self):
        data = self.client.request('/api/run', query={'id': self.result['run_id'], 'after': self._after})
        if data.get('id') != self.result['run_id'] or data.get('status') not in TERMINAL | {'running'}:
            raise DirectorError('run_invalid', '本机返回的任务记录与本次请求不一致。')
        following = data.get('next')
        if isinstance(following, bool) or not isinstance(following, int) or following < self._after:
            raise DirectorError('run_invalid', '任务事件序号无效。')
        events = data.get('events')
        if not isinstance(events, list):
            raise DirectorError('run_invalid', '任务事件格式无效。')
        for event in events:
            if not isinstance(event, dict):
                raise DirectorError('run_invalid', '任务事件格式无效。')
            kind = event.get('type')
            if kind == 'text':
                self._output += str(event.get('text', ''))
            elif kind == 'result':
                self._output = str(event.get('text', ''))
            elif kind == 'error':
                self._error_text = str(event.get('text', '调用未完成。'))
            elif kind == 'tool':
                # Current executor emits start/result twice for one call_id.
                identity = event.get('call_id') or ('event', event.get('seq', len(self._tool_ids)))
                self._tool_ids.add(str(identity))
        self._after = following
        self.result['tool_count'] = len(self._tool_ids)
        self.result['status'] = data['status']
        self.result['text'] = self._output
        if data['status'] == 'error' and self._error_text:
            self.result['text'] += ('\n\n' if self._output else '') + self._error_text
        if data['status'] == 'cancelled' and not self.result['text'].endswith('已停止生成。'):
            self.result['text'] += ('\n\n' if self._output else '') + '已停止生成。'
        return data['status']

    def _cancel(self):
        if not self.result['run_id']:
            return False
        try:
            self.client.request('/api/cancel', {'run_id': self.result['run_id']})
            self.result['cancel_requested'] = True
            return True
        except (DirectorError, KeyboardInterrupt):
            self.result['cancel_requested'] = False
            return False

    def run(self, project, prompt, *, provider=None, model=None, mode='full', chat_id=None, project_kind='auxiliary'):
        self.result = {'chat_id': None, 'run_id': None, 'status': 'error', 'text': '', 'tool_count': 0}
        self._tool_ids, self._after, self._output, self._error_text = set(), 0, '', ''
        try:
            if mode not in ('full', 'read', 'chat'):
                raise DirectorError('mode_invalid', '工作模式只能是 full、read 或 chat。')
            project = project_path(project)
            if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 50000:
                raise DirectorError('prompt_invalid', '提示不能为空，且最多支持 50000 个字符。')
            bootstrap = self.client.request('/api/bootstrap')
            sources = bootstrap.get('providers', [])
            if not isinstance(sources, list):
                raise DirectorError('configuration_invalid', '工作台模型来源配置无效。')
            selected_provider = bootstrap.get('default_provider') if provider is None else provider
            source = next((row for row in sources if isinstance(row, dict) and row.get('id') == selected_provider), None)
            if source is None or not source.get('configured'):
                raise DirectorError('provider_missing', '所选来源未配置；不会自动切换到其他来源。')
            selected_model = model if model is not None else (source.get('model') if provider is not None else bootstrap.get('default_model'))
            if not isinstance(selected_model, str) or not selected_model.strip() or '*' in selected_model:
                raise DirectorError('model_missing', '请设置或指定可调用的精确模型名。')
            self.result.update(provider=selected_provider, model=selected_model, mode=mode)
            projects = bootstrap.get('projects', [])
            selected_project = next((row for row in projects if isinstance(row, dict) and _path_equal(row.get('path'), project)), None)
            if selected_project and selected_project.get('archived'):
                raise DirectorError('project_archived', '请先在工作台恢复已归档项目。')
            if chat_id:
                if not isinstance(chat_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', chat_id):
                    raise DirectorError('chat_invalid', '对话 ID 格式无效。')
                data = self.client.request('/api/chat', query={'id': chat_id})
                chat = data.get('chat', {})
                if selected_project is None or chat.get('project_id') != selected_project.get('id'):
                    raise DirectorError('project_mismatch', '既有对话不属于所选项目，未提交任何提示。')
                if data.get('active_run_id'):
                    raise DirectorError('chat_busy', '既有对话正在运行，未提交新的任务。')
                if chat.get('archived'):
                    raise DirectorError('chat_archived', '请先在工作台恢复已归档对话。')
            else:
                if selected_project is None:
                    if project_kind not in ('regular', 'auxiliary'):
                        raise DirectorError('project_invalid', '项目类别无效。')
                    parents = []
                    if project_kind == 'auxiliary':
                        for row in projects:
                            if not isinstance(row, dict) or row.get('archived') or row.get('kind', 'regular') != 'regular':
                                continue
                            try:
                                ancestor = Path(row['path']).resolve()
                                if project != ancestor and project.is_relative_to(ancestor):
                                    parents.append((len(ancestor.parts), row['id']))
                            except (KeyError, TypeError, ValueError, OSError):
                                continue
                    body = {'name': project.name, 'path': str(project), 'kind': project_kind,
                            'parent_project_id': max(parents)[1] if parents else None}
                    data = self.client.request('/api/projects', body)
                    selected_project = data.get('project')
                if not isinstance(selected_project, dict) or not selected_project.get('id'):
                    raise DirectorError('project_invalid', '工作台未返回有效的项目记录。')
                if selected_project.get('archived'):
                    raise DirectorError('project_archived', '请先在工作台恢复已归档项目。')
                data = self.client.request('/api/chats', {'project_id': selected_project['id'],
                                                       'provider': selected_provider, 'model': selected_model,
                                                       'subagent': project_kind == 'auxiliary'})
                chat_id = data.get('chat', {}).get('id')
            if not chat_id:
                raise DirectorError('chat_invalid', '工作台未返回有效的对话记录。')
            self.result.update(project_id=selected_project['id'], chat_id=chat_id)
            sent = self.client.request('/api/send', {'chat_id': chat_id, 'provider': selected_provider,
                                                    'model': selected_model, 'text': prompt.strip(), 'mode': mode})
            run_id = sent.get('run_id')
            if not isinstance(run_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', run_id):
                raise DirectorError('submission_unknown', '未确认任务 ID；没有自动重发，请在工作台查看本对话。')
            self.result['run_id'] = run_id
            if sent.get('omitted_messages'):
                self.result['omitted_messages'] = sent['omitted_messages']
            while self._poll() == 'running':
                self.sleep(self.poll_interval)
        except KeyboardInterrupt:
            self.result['status'] = 'interrupted'
            if self._cancel():
                # Observe cancellation for a bounded interval; never claim it succeeded from POST alone.
                try:
                    for _ in range(10):
                        if self._poll() in TERMINAL:
                            break
                        self.sleep(.2)
                    else:
                        self.result['status'] = 'cancelling'
                except (KeyboardInterrupt, DirectorError):
                    self.result['status'] = 'cancelling'
            else:
                self.result['error'] = {'code': 'interrupted', 'message': '已中断；未确认取消结果。没有自动重发任务。'}
        except DirectorError as error:
            self.result['status'] = 'error'
            self.result['error'] = {'code': error.code, 'message': error.message}
            if self.result['run_id']:
                self._cancel()
        return self.client.redact(self.result)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise DirectorError('arguments_invalid', '参数无效；请使用 --help 查看项目、模型和提示文件参数。')


def main(argv=None):
    parser = Parser(description='主助手通过本机工作台统筹模型；用户界面仍使用桌面入口。')
    parser.add_argument('--project', required=True, help='已存在的具体项目绝对目录')
    parser.add_argument('--provider', help='来源 ID；默认使用工作台默认来源')
    parser.add_argument('--model', help='精确模型名称；默认使用工作台默认模型')
    parser.add_argument('--prompt-file', required=True, help='UTF-8 提示文件')
    parser.add_argument('--mode', choices=('full', 'read', 'chat'), default='full')
    parser.add_argument('--chat-id', help='继续同一项目中已有的对话')
    parser.add_argument('--project-kind', choices=('regular', 'auxiliary'), default='auxiliary',
                        help='仅新建项目时使用：默认辅助工作，归到已有上级项目；regular 为普通项目')
    client = None
    try:
        args = parser.parse_args(argv)
        project = project_path(args.project)
        prompt = read_prompt(args.prompt_file)
        client = connect()
        result = Director(client).run(project, prompt, provider=args.provider, model=args.model,
                                      mode=args.mode, chat_id=args.chat_id, project_kind=args.project_kind)
    except (DirectorError, KeyboardInterrupt) as error:
        result = {'chat_id': None, 'run_id': None, 'status': 'interrupted' if isinstance(error, KeyboardInterrupt) else 'error',
                  'text': '', 'tool_count': 0,
                  'error': {'code': getattr(error, 'code', 'interrupted'),
                            'message': getattr(error, 'message', '启动或准备阶段已中断，没有重发任务。')}}
    except Exception:
        result = {'chat_id': None, 'run_id': None, 'status': 'error', 'text': '', 'tool_count': 0,
                  'error': {'code': 'local_error', 'message': '本机统筹入口未完成操作；详细异常已隐藏，没有重发任务。'}}
    if client:
        result = client.redact(result)
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except (AttributeError, ValueError):
        pass
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result['status'] == 'complete' else 130 if result['status'] in ('interrupted', 'cancelling', 'cancelled') else 1


if __name__ == '__main__':
    raise SystemExit(main())
