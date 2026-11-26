"""Loopback gateway client with injected credentials and no application state."""
from __future__ import annotations
import http.client
import io
import json
import select
import socket
import threading
import time

from ai_platform.contracts.inference import InferenceError, InferenceCancelled
from ai_platform.providers.common import sse_payload

class _CancelReader(io.RawIOBase):
    def __init__(self, raw, sock, event):
        super().__init__()
        self.raw, self.sock, self.event = raw, sock, event

    def readable(self):
        return True

    def readinto(self, buffer):
        timeout = self.sock.gettimeout()
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            if self.event.is_set():
                raise InferenceCancelled('已取消。')
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                raise socket.timeout('timed out')
            readable, _, _ = select.select([self.sock], [], [], .1 if remaining is None else min(.1, remaining))
            if readable:
                if self.event.is_set():
                    raise InferenceCancelled('已取消。')
                return self.raw.readinto(buffer)

    def close(self):
        self.raw.close()
        super().close()


class _CancelSocket:
    def __init__(self, sock, event):
        self.sock, self.event = sock, event

    def __getattr__(self, name):
        return getattr(self.sock, name)

    def makefile(self, mode, buffering=None):
        # Keep the native SocketIO reference alive when HTTPConnection detaches
        # a Connection: close socket, while polling cancellation before reads.
        raw = self.sock.makefile(mode, buffering=0)
        return io.BufferedReader(_CancelReader(raw, self.sock, self.event))


class _CancelGuard:
    """Shutdown the captured socket even while getresponse/readline is blocked."""
    def __init__(self, connection, event):
        self.connection, self.event = connection, event
        self.socket = None
        self.done = threading.Event()
        self.thread = threading.Thread(target=self._watch, daemon=True)
        self.thread.start()

    def check(self):
        if self.event.is_set():
            self._close()
            raise InferenceCancelled('已取消。')

    def _close(self):
        sock = self.socket or self.connection.sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self.connection.close()

    def _watch(self):
        while not self.done.wait(.05):
            if self.event.is_set():
                self._close()

    def stop(self):
        self.done.set()


def _finish(connection, response=None):
    guard = getattr(connection, '_local_cancel_guard', None)
    if isinstance(guard, _CancelGuard):
        guard.stop()
    if response is not None:
        response.close()
    connection.close()


class LocalGatewayClient:
    def __init__(self, port, key_resolver, *, cancel_event=None):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError('Gateway port must be between 1 and 65535.')
        if not callable(key_resolver):
            raise TypeError('Gateway key resolver must be callable.')
        self.port, self._key_resolver, self.cancel_event = port, key_resolver, cancel_event

    @property
    def base_url(self):
        return f'http://127.0.0.1:{self.port}/v1'

    def _open(self, method, path, body=None, *, read_timeout=None, cancel_event=None, on_response=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        cancel = cancel_event if cancel_event is not None else self.cancel_event
        guard = _CancelGuard(connection, cancel) if cancel is not None else None
        response = None
        if guard:
            connection._local_cancel_guard = guard
        try:
            if guard:
                guard.check()
            token = self._key_resolver()
            connection.connect()
            if guard:
                guard.socket = connection.sock
                guard.check()
                connection.sock = _CancelSocket(connection.sock, cancel)
            connection.sock.settimeout(read_timeout)
            connection.request(method, path,
                               body=None if body is None else json.dumps(body, ensure_ascii=False).encode('utf-8'),
                               headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json',
                                        'Connection': 'close'})
            response = connection.getresponse()
            if guard:
                guard.check()
            if on_response:
                on_response({'status': response.status,
                             'mode': response.getheader('X-LocalLLM-Mode', ''),
                             'reason': response.getheader('X-LocalLLM-Reason', '')})
            if response.status >= 400:
                try:
                    value = json.loads(response.read(65537))
                    message = value.get('error', {}).get('message')
                except (ValueError, AttributeError):
                    message = None
                response.close()
                raise InferenceError(message or f'本地 API 返回 HTTP {response.status}。')
            return connection, response
        except (OSError, http.client.HTTPException) as exc:
            _finish(connection, response)
            if cancel is not None and cancel.is_set():
                raise InferenceCancelled('已取消。') from exc
            raise InferenceError('无法连接本地 API；请先打开本地 AI 控制台。') from exc
        except BaseException:
            _finish(connection, response)
            raise

    def models(self):
        connection, response = self._open('GET', '/v1/models', read_timeout=5)
        try:
            return json.loads(response.read())['data']
        finally:
            _finish(connection, response)

    def complete(self, messages, *, model='direct', **options):
        options.setdefault('max_tokens', 4096)
        connection, response = self._open('POST', '/v1/chat/completions',
                                           {**options, 'model': model, 'messages': messages, 'stream': False})
        try:
            return json.loads(response.read())
        finally:
            _finish(connection, response)

    def stream(self, messages, *, model='direct', cancel_event=None, on_response=None, **options):
        """逐条返回完整 SSE JSON，保留 tool_calls、reasoning_content 和 usage。close 可取消。"""
        options.setdefault('max_tokens', 4096)
        connection, response = self._open('POST', '/v1/chat/completions',
                                           {**options, 'model': model, 'messages': messages, 'stream': True},
                                           cancel_event=cancel_event, on_response=on_response)
        cancel = cancel_event if cancel_event is not None else self.cancel_event
        try:
            if response.getheader('Content-Type', '').split(';', 1)[0].strip().lower() != 'text/event-stream':
                raise InferenceError('本地 API 未返回 SSE 流。')
            data_lines = []
            event_size = 0
            while True:
                if cancel is not None and cancel.is_set():
                    raise InferenceCancelled('已取消。')
                line = response.readline(16 * 1024 * 1024 + 1)
                if cancel is not None and cancel.is_set():
                    raise InferenceCancelled('已取消。')
                if not line:
                    raise InferenceError('本地 API 在完成前断开连接。')
                event_size += len(line)
                if event_size > 16 * 1024 * 1024:
                    raise InferenceError('本地 API 单条事件超过上限。')
                if line.strip(b'\r\n'):
                    if line.startswith(b'data:'):
                        data_lines.append(line)
                    continue
                data = sse_payload(data_lines)
                data_lines, event_size = [], 0
                if not data:
                    continue
                if data == b'[DONE]':
                    return
                event = json.loads(data)
                if 'error' in event:
                    raise InferenceError(event['error']['message'])
                yield event
        except (OSError, http.client.HTTPException, ValueError) as exc:
            if cancel is not None and cancel.is_set():
                raise InferenceCancelled('已取消。') from exc
            raise InferenceError('本地 API 流中断或格式无效。') from exc
        finally:
            _finish(connection, response)

