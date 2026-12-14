"""Per-run loopback gateway: the source key stays here, the CLI gets a one-run local token.

Same-protocol forwarding only. A real CLI talks to 127.0.0.1 with the throwaway
token; the gateway swaps that for the stored key and relays request and streamed
response bytes unchanged. It never invents client identity: every header the CLI
sent (User-Agent, anthropic-beta, ...) passes through, only auth and hop-by-hop
headers change. Nothing is logged, and the upstream host is fixed per gateway.
"""
from __future__ import annotations

import gzip
import hmac
import json
import secrets
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
try:
    from compression import zstd as _zstd
except ImportError:
    _zstd = None

MAX_BODY = 64 * 1024 * 1024
UPSTREAM_TIMEOUT = 900
CHUNK = 65536
HOP_BY_HOP = {'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization', 'proxy-connection',
              'te', 'trailer', 'transfer-encoding', 'upgrade'}
DROP_REQUEST = HOP_BY_HOP | {'host', 'content-length', 'authorization', 'x-api-key'}
DROP_RESPONSE = HOP_BY_HOP


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        # A redirect must not carry the key to another host; the CLI sees the 3xx.
        return None


def _error_body(kind, message):
    return json.dumps({'type': 'error', 'error': {'type': kind, 'message': message}},
                      ensure_ascii=False).encode('utf-8')


def _inject_service_tier(path, body, headers, resolver):
    """Inject source-configured service_tier into OpenAI JSON requests when configured."""
    if resolver is None or not body or path.split('?', 1)[0] not in ('/v1/responses', '/v1/chat/completions'):
        return body, headers
    encoding = ''
    for name, value in headers.items():
        if name.lower() == 'content-encoding':
            encoding = value.strip().lower()
            break
    if encoding in ('', 'identity'):
        raw = body
    elif encoding == 'gzip':
        try:
            raw = gzip.decompress(body)
        except (OSError, EOFError, ValueError):
            return body, headers
    elif encoding == 'zstd' and _zstd is not None:
        try:
            raw = _zstd.decompress(body)
        except (OSError, ValueError):
            return body, headers
    else:
        return body, headers
    try:
        payload = json.loads(raw.decode('utf-8'))
    except (UnicodeError, ValueError, RecursionError):
        return body, headers
    if not isinstance(payload, dict):
        return body, headers
    model = payload.get('model') if isinstance(payload.get('model'), str) else ''
    tier = resolver(model) if callable(resolver) else resolver
    if not isinstance(tier, str) or not tier:
        return body, headers
    payload['service_tier'] = tier
    updated = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    cleaned_headers = {name: value for name, value in headers.items() if name.lower() != 'content-encoding'}
    return updated, cleaned_headers


class _Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'ModelWorkbenchGateway'
    sys_version = ''

    def log_message(self, *args):
        pass

    def _reply(self, status, kind, message):
        body = _error_body(kind, message)
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self):
        header = self.headers.get('Authorization', '')
        supplied = header[7:] if header[:7].lower() == 'bearer ' else self.headers.get('x-api-key', '')
        return hmac.compare_digest(supplied.strip().encode('utf-8', 'replace'), self.server.token.encode('ascii'))

    def _read_body(self, maximum=MAX_BODY):
        if self.headers.get('Transfer-Encoding'):
            self.close_connection = True
            self._reply(411, 'invalid_request_error', '本机网关只接受带 Content-Length 的请求。')
            return None
        try:
            size = int(self.headers.get('Content-Length') or 0)
        except ValueError:
            size = -1
        if size < 0 or size > maximum:
            self.close_connection = True
            self._reply(413, 'request_too_large', '请求体过大。')
            return None
        return self.rfile.read(size) if size else b''

    def _forward(self):
        body = self._read_body(16384 if self.path.startswith('/mw/dsh') else MAX_BODY)
        if body is None:
            return
        if not self._authorized():
            return self._reply(401, 'authentication_error', '本机网关令牌无效。')
        if self.path.startswith('/mw/dsh'):
            return self._dsh_search(body)
        if not self.path.startswith('/v1/') or '\\' in self.path or '/../' in self.path:
            return self._reply(404, 'not_found_error', '本机网关只转发 /v1/ 接口。')
        blocked = DROP_REQUEST | {self.server.auth.get('header', '').lower()}
        headers = {name: value for name, value in self.headers.items() if name.lower() not in blocked}
        headers.update(self.server.extra_headers)
        if self.server.user_agent:
            headers['User-Agent'] = self.server.user_agent
        mode = self.server.auth.get('mode', 'bearer')
        if mode in ('bearer', 'both', 'kimi_cli'):
            headers['Authorization'] = 'Bearer ' + self.server.key
        if mode in ('anthropic', 'both'):
            headers['x-api-key'] = self.server.key
        if mode == 'custom':
            headers[self.server.auth['header']] = self.server.auth.get('prefix', '') + self.server.key
        if self.command == 'POST' and self.server.service_tier is not None:
            body, headers = _inject_service_tier(self.path, body, headers, self.server.service_tier)
        request = urllib.request.Request(self.server.upstream + self.path, data=body if self.command != 'GET' else None,
                                         headers=headers, method=self.command)
        try:
            response = self.server.opener.open(request, timeout=UPSTREAM_TIMEOUT)
        except urllib.error.HTTPError as error:
            response = error
        except (urllib.error.URLError, OSError, ValueError) as error:
            reason = getattr(error, 'reason', error)
            return self._reply(502, 'api_error', '本机网关连不上上游：' + type(reason).__name__)
        try:
            self._relay(response)
        finally:
            response.close()

    def _dsh_search(self, body):
        # Exact endpoint, fixed callback, no arbitrary upstream URL or headers.
        callback = {'/mw/dsh/search': self.server.dsh_search,
                    '/mw/dsh/fetch': self.server.dsh_fetch}.get(self.path)
        if callback is None:
            return self._reply(404, 'not_found_error', 'DSH web route unavailable.')
        if self.command != 'POST':
            return self._reply(405, 'invalid_request_error', 'POST required.')
        try:
            value = json.loads(body)
            if not isinstance(value, dict):
                raise ValueError()
        except (ValueError, UnicodeError, RecursionError):
            return self._reply(400, 'invalid_request_error', 'Invalid search JSON.')
        try:
            result = callback(value)
            encoded = json.dumps(result, ensure_ascii=False, allow_nan=False).encode('utf-8')
            if len(encoded) > 256 * 1024:
                raise RuntimeError()
        except ValueError:
            return self._reply(400, 'invalid_request_error', 'Invalid search arguments.')
        except Exception:
            # Never leak internal exception text or credential-bearing context.
            return self._reply(502, 'search_service_error', 'Registered search service unavailable; check MW tool-service settings.')
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _relay(self, response):
        status = getattr(response, 'status', None) or response.code
        self.send_response(status)
        sized = False
        for name, value in response.headers.items():
            lowered = name.lower()
            if lowered in DROP_RESPONSE:
                continue
            sized = sized or lowered == 'content-length'
            self.send_header(name, value)
        if not sized:
            self.send_header('Transfer-Encoding', 'chunked')
        self.end_headers()
        read = getattr(response, 'read1', response.read)
        while True:
            chunk = read(CHUNK)
            if not chunk:
                break
            if sized:
                self.wfile.write(chunk)
            else:
                self.wfile.write(b'%x\r\n' % len(chunk) + chunk + b'\r\n')
            self.wfile.flush()
        if not sized:
            self.wfile.write(b'0\r\n\r\n')
            self.wfile.flush()

    def _safely(self):
        try:
            self._forward()
        except (BrokenPipeError, ConnectionError, TimeoutError):
            self.close_connection = True

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _safely


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def handle_error(self, request, client_address):
        pass  # A traceback could quote request context; failures reach the CLI as HTTP errors.


class Gateway:
    """Context manager exposing ``url`` and ``token`` for one CLI run."""

    def __init__(self, base_url, key, *, opener=None, auth=None, headers=None, user_agent=None, dsh_search=None, dsh_fetch=None, service_tier=None):
        upstream = str(base_url).rstrip('/')
        self._server = _Server(('127.0.0.1', 0), _Handler)
        self._server.upstream = upstream[:-3] if upstream.endswith('/v1') else upstream
        self._server.key = key
        self._server.dsh_search = dsh_search
        self._server.dsh_fetch = dsh_fetch
        self._server.service_tier = service_tier
        self._server.auth = dict(auth or {'mode': 'bearer'})
        self._server.extra_headers = dict(headers or {})
        # Preserve the genuine CLI's identity unless the source explicitly overrides it.
        self._server.user_agent = user_agent if user_agent and user_agent != 'ModelWorkbench/2.0' else None
        self._server.token = 'mwb-' + secrets.token_urlsafe(32)
        self._server.opener = opener or urllib.request.build_opener(_NoRedirect)
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={'poll_interval': 0.1}, daemon=True)

    @property
    def url(self):
        return 'http://127.0.0.1:%d' % self._server.server_address[1]

    @property
    def token(self):
        return self._server.token

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def close(self):
        if self._thread.is_alive():
            self._server.shutdown()
            self._thread.join(timeout=5)
        self._server.server_close()
        self._server.key = ''
        self._server.dsh_search = None
        self._server.dsh_fetch = None
