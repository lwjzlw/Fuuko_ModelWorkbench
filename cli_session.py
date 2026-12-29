"""Run-bound metadata bridge for CLI agents; no database or general API access.

CLI usage: python cli_session.py organize [--input arguments.json]
           python cli_session.py closeout --input arguments.json
The worker owns a short-lived loopback listener and inherits its capability into
its CLI child. Neither credentials nor the listener address enter the prompt.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import sys
import threading
from types import SimpleNamespace
import urllib.request
import uuid

import mw_paths  # noqa: E402,F401  (module folders under src/)

ENV_URL = 'MW_SESSION_BRIDGE_URL'
ENV_TOKEN = 'MW_SESSION_BRIDGE_TOKEN'
MAX_BYTES = 65536
TOOLS = {'organize': 'session_organize', 'closeout': 'session_closeout'}
ORGANIZE_ALIASES = {'formal_item_id': 'item_id', 'formal_revision': 'revision',
                    'formal_item_revision': 'revision'}
ORGANIZE_FIELDS = {'title', 'title_revision', 'work_item', 'note', 'formal_action',
                   'item_id', 'revision', 'fields', 'plan', 'work_path', 'work_node', 'work_revision', 'plan_offset'}


def organize_arguments(arguments):
    """Accept unambiguous CLI aliases without weakening the canonical CAS checks."""
    normalized = dict(arguments)
    aliases = {}
    for alias, canonical in ORGANIZE_ALIASES.items():
        if alias not in normalized:
            continue
        value = normalized.pop(alias)
        if canonical in normalized and (type(value) is not type(normalized[canonical]) or
                                         value != normalized[canonical]):
            raise ValueError(alias + ' 与 ' + canonical + ' 冲突；请重新查询后只传 ' + canonical + '。')
        normalized[canonical] = value
        aliases[alias] = canonical
    unknown = set(normalized) - ORGANIZE_FIELDS
    if unknown:
        raise ValueError('organize 不接受字段 ' + '、'.join(sorted(unknown)) +
                         '；改标题用 title/title_revision，更新正式工作项用 '
                         'formal_action=update、item_id=formal_item.id、revision=formal_item.revision、fields。')
    return normalized, aliases


def enabled(request):
    return (request.get('mode') == 'full' and not request.get('delegation_depth') and
            all(isinstance(request.get(k), str) and request[k]
                for k in ('project_id', 'chat_id', 'assistant_message_id', 'provider', 'model', 'run_id', 'data_dir')))


class Bridge:
    def __init__(self, request, emit):
        if not enabled(request):
            raise ValueError('仅供 full 模式当前真人会话使用。')
        from store import Store
        self.native = SimpleNamespace(**{k: request.get(k, '') for k in
            ('mode', 'project_id', 'chat_id', 'assistant_message_id', 'provider', 'model', 'run_id', 'workspace')},
            delegated=False, cli_session_bound=True, request=request, store=Store(request['data_dir']))
        self.emit = emit
        self.token = secrets.token_urlsafe(32)
        self.lock = threading.Lock()
        self.closed = False
        self._check_context()
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def respond(self, status, value):
                raw = json.dumps(value, ensure_ascii=False).encode('utf-8')
                self.send_response(status)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(raw)))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                self.connection.settimeout(10)
                expected = '127.0.0.1:' + str(self.server.server_port)
                if (self.headers.get('Host') != expected or self.headers.get('Origin') is not None or
                        not secrets.compare_digest(self.headers.get('Authorization', ''), 'Bearer ' + bridge.token)):
                    return self.respond(403, {'error': '会话桥鉴权失败。'})
                if self.path != '/session':
                    return self.respond(404, {'error': '未知接口。'})
                try:
                    length = int(self.headers.get('Content-Length', '0'))
                    if not 0 < length <= MAX_BYTES or self.headers.get('Transfer-Encoding'):
                        raise ValueError('请求大小无效。')
                    if self.headers.get_content_type() != 'application/json':
                        raise ValueError('请求须为 JSON。')
                    body = json.loads(self.rfile.read(length))
                    if (not isinstance(body, dict) or set(body) != {'tool', 'arguments'} or
                            body['tool'] not in TOOLS or not isinstance(body['arguments'], dict)):
                        raise ValueError('只接受 organize/closeout 及其参数。')
                    result = bridge.call(body['tool'], body['arguments'])
                    self.respond(200, {'ok': True, 'result': result})
                except (ValueError, TypeError, KeyError) as error:
                    self.respond(400, {'error': str(error)})
                except Exception:
                    self.respond(500, {'error': '会话元数据操作未完成，请核对当前任务状态。'})

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.url = 'http://127.0.0.1:' + str(self.server.server_port) + '/session'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True, name='mw-cli-session')
        self.thread.start()

    def _check_context(self):
        if self.closed:
            raise ValueError('本轮会话桥已关闭。')
        import session_closeout
        with self.native.store._connection() as db:
            session_closeout.context(self.native, db)

    def call(self, command, arguments):
        with self.lock:
            self._check_context()
            call_id = 'cli-session-' + uuid.uuid4().hex
            name = TOOLS[command]
            self.emit('tool', name=name, arguments=arguments, status='running', call_id=call_id)
            try:
                if command == 'organize':
                    import plugin_session
                    normalized, aliases = organize_arguments(arguments)
                    result = plugin_session.organize(self.native, normalized)
                    if aliases:
                        result['argument_aliases'] = aliases
                else:
                    import session_closeout
                    result = session_closeout.call(self.native, arguments)
            except Exception as error:
                self.emit('tool', name=name, status='error', call_id=call_id,
                          result={'ok': False, 'error': str(error)})
                raise
            self.emit('tool', name=name, status='complete', call_id=call_id,
                      result={'ok': True, 'result': result})
            return result

    def close(self):
        with self.lock:
            self.closed = True
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)


def instructions():
    script = str(Path(__file__).resolve())
    return (f'\n本轮已有受宿主绑定的会话元数据入口：`python "{script}" organize` 查询标题来源、title_revision 与正式工作项。'
            '有实质任务先查询；把参数写到项目 work 下的 UTF-8 JSON 文件，再用同一命令加 `--input <文件>` 修改。'
            '精炼标题传 title 和刚查到的 title_revision；title_editable 为 false 时保留用户固定的标题，版本冲突先重查。'
            '正式归属已初建，不重复创建；更新参数为 formal_action=update、item_id（查询结果 formal_item.id）、'
            'revision（查询结果 formal_item.revision）及 fields；title_revision 只用于标题，不是工作项版本。'
            'organize 查 work_node 的已有步骤、进度与待办。按新要求接续，沿用同一节点。新主题参考 work_paths 并指定 work_path（如“工作台/界面/工作地图”）。'
            '多步任务写 plan（[{title,status}]），阶段完成时更新，已有计划传 work_revision=work_node.revision。长计划按 next_plan_offset 传 plan_offset 继续读。closeout 默认沿用当前节点。'
            f'收尾用 `python "{script}" closeout --input <文件>`，action=record，category=code/config/mixed/analysis/artifact，summary及必要changes/checks/backups/activation/pending。'
            '只把阻塞项写入 pending 数组并给 waiting_for=user/external，局限写 limitations 数组，建议写 next_action。仅整项过期即失效时用 valid_through 指定最后有效日 YYYY-MM-DD。'
            'checks 填 status=passed/failed/not_run、summary，可附项目相对 path、测试当时的 sha256 和相对 test_dir。'
            'checks 无原始回执关联时只作为声明，不能把登记等同验收。两个命令不需要或接受数据库路径、会话ID、口令。'
            '仅本轮有效；不能枚举环境或打印桥凭据。若调用失败如实记录，不伪称已改标题或已登记。')


@contextmanager
def session(request, emit, *, work_notes=None):
    previous = {key: os.environ.get(key) for key in (ENV_URL, ENV_TOKEN)}
    if not enabled(request):
        # A nested read/chat/delegated worker must not inherit a parent full
        # task's capability, even when this worker does not create a bridge.
        for key in previous:
            os.environ.pop(key, None)
        try:
            yield ''
        finally:
            for key, value in previous.items():
                if value is not None:
                    os.environ[key] = value
        return
    bridge = Bridge(request, emit)
    os.environ.update({ENV_URL: bridge.url, ENV_TOKEN: bridge.token})
    try:
        if work_notes is not None and not request.get('cli_command'):
            work = bridge.native.store.work_graph.turn_context(bridge.native)
            if work:
                work_notes.append(work)
        yield instructions()
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        bridge.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=TOOLS)
    parser.add_argument('--input', type=Path)
    args = parser.parse_args(argv)
    try:
        url, token = os.environ.get(ENV_URL, ''), os.environ.get(ENV_TOKEN, '')
        from urllib.parse import urlsplit
        address = urlsplit(url)
        if (address.scheme != 'http' or address.hostname != '127.0.0.1' or not address.port or
                address.path != '/session' or address.query or address.fragment or address.username or not token):
            raise ValueError('没有可用的当前 MW 会话桥；须由 full 模式 CLI 任务调用。')
        if args.input and args.input.stat().st_size > MAX_BYTES:
            raise ValueError('参数文件过大。')
        raw = args.input.read_bytes() if args.input else b'{}'
        if len(raw) > MAX_BYTES:
            raise ValueError('参数文件过大。')
        arguments = json.loads(raw.decode('utf-8-sig'))
        if not isinstance(arguments, dict):
            raise ValueError('参数须为 JSON 对象。')
        from mw import _NoRedirect
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        body = json.dumps({'tool': args.command, 'arguments': arguments}, ensure_ascii=False).encode('utf-8')
        request = urllib.request.Request(url, data=body,
            headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
        try:
            with opener.open(request, timeout=30) as response:
                result = json.load(response)
        except urllib.error.HTTPError as error:
            with error:
                result = json.load(error)
            raise ValueError(result.get('error', '会话操作失败。')) from None
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (ValueError, OSError) as error:
        print(json.dumps({'ok': False, 'error': str(error)}, ensure_ascii=False))
        return 1


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    sys.exit(main())
