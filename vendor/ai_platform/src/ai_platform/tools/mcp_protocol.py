"""Bounded MCP JSON-RPC stdio client. Child stderr is deliberately discarded."""
from __future__ import annotations

import json
import queue
import subprocess
import threading
import time

MAX_WIRE = 1024 * 1024
VERSIONS = {'2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05'}


class MCPError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


class Client:
    def __init__(self, command, workspace, env, allowed=lambda: True, timeout=20):
        from ai_platform.tools.process import NO_WINDOW, _windows_job, kill_tree
        self.workspace = workspace
        self.allowed = allowed
        self._closed = threading.Event()
        self._io_lock = threading.Lock()
        self._request_lock = threading.Lock()
        self._queue = queue.Queue(maxsize=128)
        self._writes = queue.Queue(maxsize=32)
        self._next_id = 0
        self._job = None
        self.process = None
        try:
            self.process = subprocess.Popen(command, cwd=str(workspace), env=env,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                bufsize=0, creationflags=NO_WINDOW)
            try:
                self._job = _windows_job(self.process)
            except BaseException:
                kill_tree(self.process.pid)
                raise MCPError('process_boundary', '无法建立 MCP 子进程生命周期边界。') from None
            threading.Thread(target=self._read, daemon=True, name='mcp-stdout').start()
            threading.Thread(target=self._writer, daemon=True, name='mcp-stdin').start()
            result = self.request('initialize', {
                'protocolVersion': '2025-11-25',
                'capabilities': {'roots': {'listChanged': False}},
                'clientInfo': {'name': 'ModelWorkbench', 'version': '0.5.0'},
            }, timeout)
            if not isinstance(result, dict) or result.get('protocolVersion') not in VERSIONS:
                raise MCPError('protocol_version', '插件协商了未支持的 MCP 协议版本。')
            if not isinstance(result.get('capabilities', {}).get('tools'), dict):
                raise MCPError('protocol_tools', '此插件未声明 MCP tools 能力。')
            self.notify('notifications/initialized', {})
        except MCPError:
            self.close()
            raise
        except Exception:
            self.close()
            raise MCPError('process_start', 'MCP 子进程启动失败。') from None

    def _read(self):
        try:
            while not self._closed.is_set():
                line = self.process.stdout.readline(MAX_WIRE + 1)
                if not line:
                    raise MCPError('process_exit', 'MCP 子进程已结束。')
                if len(line) > MAX_WIRE or not line.endswith(b'\n'):
                    raise MCPError('wire_limit', 'MCP 单条响应超过 1 MiB 或缺少行结束符。')
                try:
                    item = json.loads(line.decode('utf-8'))
                except (ValueError, UnicodeError):
                    raise MCPError('protocol_json', 'MCP stdout 不是有效 JSON-RPC。') from None
                if not isinstance(item, dict) or item.get('jsonrpc') != '2.0':
                    raise MCPError('protocol_json', 'MCP stdout 不是有效 JSON-RPC。')
                self._queue.put(item, timeout=1)
        except Exception as exc:
            error = exc if isinstance(exc, MCPError) else MCPError('protocol_io', 'MCP 输出读取失败或消息过多。')
            try:
                self._queue.put_nowait(error)
            except queue.Full:
                # The request loop will detect this flag even when the queue is full.
                self._reader_error = error

    def _writer(self):
        try:
            while not self._closed.is_set():
                try:
                    raw = self._writes.get(timeout=.1)
                except queue.Empty:
                    continue
                view = memoryview(raw)
                while view and not self._closed.is_set():
                    count = self.process.stdin.write(view)
                    if not count:
                        raise OSError()
                    view = view[count:]
                self.process.stdin.flush()
        except Exception:
            self._reader_error = MCPError('protocol_io', 'MCP 请求写入失败。')

    def _write(self, payload):
        if self._closed.is_set():
            raise MCPError('cancelled', 'MCP 会话已关闭。')
        try:
            raw = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8') + b'\n'
            if len(raw) > MAX_WIRE:
                raise MCPError('wire_limit', 'MCP 请求超过 1 MiB。')
            self._writes.put_nowait(raw)
        except MCPError:
            raise
        except Exception:
            raise MCPError('protocol_io', 'MCP 请求写入失败。') from None

    def notify(self, method, params):
        self._write({'jsonrpc': '2.0', 'method': method, 'params': params})

    def _server_request(self, item):
        if item.get('method') == 'roots/list':
            response = {'result': {'roots': [{'uri': self.workspace.as_uri(), 'name': self.workspace.name}]}}
        elif item.get('method') == 'ping':
            response = {'result': {}}
        else:
            response = {'error': {'code': -32601, 'message': 'Client capability not available'}}
        self._write({'jsonrpc': '2.0', 'id': item['id'], **response})

    def request(self, method, params, timeout=25):
        if type(timeout) not in (int, float) or not 0 < timeout <= 25:
            raise MCPError('timeout', 'MCP 单次请求超时必须在 0–25 秒之间。')
        with self._request_lock:
            self._next_id += 1
            identity = self._next_id
            deadline = time.monotonic() + timeout
            try:
                if not self.allowed():
                    raise MCPError('plugin_disabled', '此 MCP 插件已关闭，未执行。')
                self._write({'jsonrpc': '2.0', 'id': identity, 'method': method, 'params': params})
                while True:
                    if self._closed.is_set():
                        raise MCPError('cancelled', 'MCP 会话已取消。')
                    if not self.allowed():
                        raise MCPError('plugin_disabled', '此 MCP 插件已关闭，本次调用已取消。')
                    if getattr(self, '_reader_error', None):
                        raise self._reader_error
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise MCPError('timeout', 'MCP 请求超时；已取消，无自动重试。')
                    try:
                        item = self._queue.get(timeout=min(remaining, .1))
                    except queue.Empty:
                        continue
                    if isinstance(item, MCPError):
                        raise item
                    if 'method' in item:
                        if 'id' in item:
                            self._server_request(item)
                        # Notifications are protocol data, never instructions/logs.
                        continue
                    if item.get('id') != identity:
                        continue
                    if 'error' in item:
                        code = item['error'].get('code') if isinstance(item['error'], dict) else None
                        suffix = f'（JSON-RPC {code}）' if type(code) is int else ''
                        raise MCPError('remote_error', 'MCP 插件返回错误' + suffix + '；原始错误内容未公开。')
                    if 'result' not in item:
                        raise MCPError('protocol_result', 'MCP 响应缺少 result。')
                    return item['result']
            except MCPError:
                try:
                    self.notify('notifications/cancelled', {'requestId': identity, 'reason': 'Client ended request'})
                except MCPError:
                    pass
                self.close()
                raise

    def close(self):
        if self._closed.is_set():
            return
        self._closed.set()
        process = self.process
        if process is None:
            return
        # On Windows FileIO.close may wait for a concurrent blocked pipe write.
        # Keep graceful EOF best-effort off the timeout/cancellation thread.
        def close_input():
            try:
                if process.stdin:
                    process.stdin.close()
            except Exception:
                pass
        threading.Thread(target=close_input, daemon=True, name='mcp-close-stdin').start()
        try:
            process.wait(timeout=.4)
        except subprocess.TimeoutExpired:
            try:
                process.terminate()
                process.wait(timeout=.4)
            except Exception:
                pass
        if self._job:
            self._job()
            self._job = None
        if process.poll() is None:
            from ai_platform.tools.process import kill_tree
            try:
                kill_tree(process.pid)
                process.wait(timeout=1)
            except Exception:
                pass
        try:
            process.stdout.close()
        except Exception:
            pass

    cancel = close
