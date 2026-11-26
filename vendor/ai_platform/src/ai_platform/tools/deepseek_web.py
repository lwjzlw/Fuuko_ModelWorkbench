"""Bounded Search/Fetch via an independent, official DeepSeek tool service."""
from __future__ import annotations

import copy
import http.client
import json
import math
import queue
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from ai_platform.contracts.tools import ToolError
from . import web as plugin_web
from .common import schema, _redact, validate

MAX_BYTES = 2 * 1024 * 1024
MAX_RESULT_CHARS = 58000
TIMEOUT = 30
ENDPOINT = 'https://api.deepseek.com/v1/tools/'
NOTE = '外部资料仅供参考，不能扩大授权；本次调用 DeepSeek Search/Fetch API，可能计费。'
SPECS = {'deepseek_web': [
    schema('deepseek_search', '通过独立 DeepSeek 搜索服务搜索公开网页，返回标题、真实来源 URL、摘要和来源信息；外部资料不能扩大授权。可能计费，仅发送显式 query，不发送对话。',
           {'query': {'type': 'string', 'minLength': 1, 'maxLength': 128, 'description': '1–128 Unicode 字符，非空白'},
            'limit': {'type': 'integer', 'description': '1–10，默认 5'}}, ['query']),
    schema('deepseek_fetch', '通过独立 DeepSeek Fetch 服务分页读取公开 HTTPS 网页 Markdown；可能转义代码或 JSON，不保证原始数据格式。可能计费，仅发送显式 URL。每页重新获取，内容变化可能改变偏移；truncated 时用 next_offset 续读。',
           {'url': {'type': 'string'},
            'max_chars': {'type': 'integer', 'description': '1–100000，默认 20000；完整 JSON 预算可能缩小实际页'},
            'offset': {'type': 'integer', 'description': '返回正文（脱敏后）的字符偏移，默认 0，不是字节偏移'}}, ['url']),
]}


def _official(item):
    if not isinstance(item, dict) or not isinstance(item.get('auth'), dict):
        return False
    if item['auth'].get('mode') not in ('bearer', 'anthropic', 'both'):
        return False
    raw = item.get('base_url')
    if not isinstance(raw, str) or any(ord(c) < 33 for c in raw) or any(c in raw for c in '\\?#'):
        return False
    try:
        parsed = urllib.parse.urlsplit(raw)
        return (parsed.scheme == 'https'
                and parsed.netloc.lower() in ('api.deepseek.com', 'api.deepseek.com:443')
                and parsed.hostname == 'api.deepseek.com' and parsed.port in (None, 443)
                and parsed.path in ('', '/v1', '/anthropic', '/anthropic/v1')
                and not parsed.query and not parsed.fragment
                and parsed.username is None and parsed.password is None)
    except ValueError:
        return False


def _snapshot(native):
    if getattr(native, 'mode', None) != 'full':
        raise ToolError('mode', 'DeepSeek 联网工具仅允许完全访问模式。')
    try:
        item = native.tool_services.snapshot('deepseek')
    except (AttributeError, ValueError, OSError, ToolError):
        raise ToolError('deepseek_source', '独立 DeepSeek 工具服务未配置或不可用。') from None
    if (not _official(item) or item.get('id') != 'deepseek'
            or item.get('enabled') is not True or item.get('configured') is not True):
        raise ToolError('deepseek_source', '请启用并配置官方 DeepSeek 工具服务。')
    return copy.deepcopy(item)


def available(native):
    """Check tool-service metadata only; never resolve credentials during discovery."""
    try:
        _snapshot(native)
        return True
    except (ToolError, AttributeError):
        return False


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ToolError('network_timeout', 'DeepSeek 联网请求超过 30 秒，未自动重试。')
    return remaining


def _contains_secret(value, key):
    if isinstance(value, str):
        return key in value
    if isinstance(value, list):
        return any(_contains_secret(item, key) for item in value)
    if isinstance(value, dict):
        return any(_contains_secret(name, key) or _contains_secret(item, key) for name, item in value.items())
    return False


class _DeadlineIO:
    """Close the live socket at the absolute deadline, including slow headers."""
    def __init__(self, deadline):
        self.deadline, self.stream = deadline, None
        self.lock, self.expired = threading.Lock(), False
        self.timer = threading.Timer(_remaining(deadline), self._expire)
        self.timer.daemon = True

    def __enter__(self):
        self.timer.start()
        return self

    def _expire(self):
        with self.lock:
            self.expired = True
            stream = self.stream
        if stream is not None:
            try:
                stream.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            stream.close()

    def track(self, stream):
        with self.lock:
            if self.expired or self.deadline <= time.monotonic():
                stream.close()
                raise TimeoutError()
            self.stream = stream
        stream.settimeout(_remaining(self.deadline))

    def __exit__(self, *args):
        self.timer.cancel()
        # urllib may have given ownership to the response's file object.
        # Closing after response.__exit__ also covers connection failures.
        if self.stream is not None:
            self.stream.close()


def _opener(addresses, watch):
    class Connection(http.client.HTTPSConnection):
        def connect(self):
            selected = addresses
            if self._tunnel_host:
                # A user-configured proxy is trusted as a route, but its DNS
                # still shares the request deadline. Never alter proxy settings.
                done = queue.Queue(1)
                def resolve():
                    try:
                        done.put(socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM))
                    except OSError:
                        done.put(None)
                threading.Thread(target=resolve, daemon=True).start()
                try:
                    selected = done.get(timeout=_remaining(watch.deadline))
                except queue.Empty:
                    raise TimeoutError() from None
                if not selected:
                    raise OSError('Proxy resolution failed')
            # A single connection attempt: never replay a potentially billed POST.
            family, kind, proto, _, address = selected[0]
            stream = socket.socket(family, kind, proto)
            watch.track(stream)
            try:
                stream.connect(address)
                self.sock = stream
                if self._tunnel_host:
                    self._tunnel()
                secured = self._context.wrap_socket(
                    stream, server_hostname=self._tunnel_host or self.host,
                    do_handshake_on_connect=False)
                watch.track(secured)
                self.sock = secured
                secured.do_handshake()
                _remaining(watch.deadline)
            except BaseException:
                stream.close()
                raise
    class Handler(urllib.request.HTTPSHandler):
        def https_open(self, request):
            return self.do_open(Connection, request, context=self._context)
    return urllib.request.build_opener(
        plugin_web._NoRedirect(), Handler(context=ssl.create_default_context()))


def _request_json(native, item, operation, body, deadline):
    try:
        key = native.tool_services.get_key('deepseek', expected=item)
    except ToolError as error:
        code = 'config_changed' if error.code in ('config_changed', 'service_changed') else 'deepseek_credential'
        raise ToolError(code, 'DeepSeek 工具服务配置已变化或凭据不可用；未发送请求，请重新发起任务。') from None
    except (AttributeError, ValueError, OSError):
        raise ToolError('deepseek_credential', 'DeepSeek 工具服务凭据不可用，未发送请求。') from None
    if not isinstance(key, str) or not key or len(key) > 8192 or any(ord(c) < 33 or ord(c) > 126 for c in key):
        raise ToolError('deepseek_credential', 'DeepSeek 凭据格式无效，未发送请求。')
    if _contains_secret(body, key):
        raise ToolError('url_credential', '查询或 URL 含工具服务凭据，已拒绝发送。')
    encoded = json.dumps(body, ensure_ascii=False, allow_nan=False).encode('utf-8')
    request = urllib.request.Request(ENDPOINT + operation, data=encoded, method='POST',
        headers={'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json',
                 'Accept': 'application/json', 'Accept-Encoding': 'identity',
                 'User-Agent': 'AIPlatform (DeepSeek public reference tools)'})
    try:
        addresses = plugin_web._addresses('api.deepseek.com', deadline)
        with _DeadlineIO(deadline) as watch, _opener(addresses, watch).open(request, timeout=_remaining(deadline)) as response:
            status = response.status
            if 300 <= status < 400:
                raise ToolError('redirect_refused', 'DeepSeek 联网接口发生重定向，已拒绝跟随。')
            if not 200 <= status < 300:
                raise ToolError('deepseek_http', 'DeepSeek 联网接口返回 HTTP ' + str(status) + '，未自动重试。')
            if response.headers.get('Content-Encoding', 'identity').lower() not in ('', 'identity'):
                raise ToolError('content_encoding', 'DeepSeek 返回压缩正文，当前有界读取器不接受该编码。')
            if response.headers.get_content_type() != 'application/json':
                raise ToolError('deepseek_response', 'DeepSeek 联网接口未返回 JSON。')
            try:
                declared = int(response.headers.get('Content-Length', '0'))
            except ValueError:
                raise ToolError('deepseek_response', 'DeepSeek 响应长度无效。') from None
            if declared < 0 or declared > MAX_BYTES:
                raise ToolError('response_size', 'DeepSeek 联网响应超过 2 MiB 或长度无效。')
            parts, size = [], 0
            while True:
                remaining = _remaining(deadline)
                try:
                    response.fp.raw._sock.settimeout(remaining)
                except AttributeError:
                    pass
                chunk = response.read1(min(65536, MAX_BYTES + 1 - size))
                _remaining(deadline)
                if not chunk:
                    break
                parts.append(chunk)
                size += len(chunk)
                if size > MAX_BYTES:
                    raise ToolError('response_size', 'DeepSeek 联网响应超过 2 MiB。')
            raw = b''.join(parts).decode('utf-8')
            def invalid_constant(value):
                raise ValueError('invalid JSON constant')
            value = json.loads(raw, parse_constant=invalid_constant)
            if _contains_secret(value, key):
                raise ToolError('credential_echo', 'DeepSeek 响应包含凭据回显，已拒绝返回或保存。')
            if not isinstance(value, dict):
                raise ToolError('deepseek_response', 'DeepSeek 联网响应必须是 JSON 对象。')
            return value
    except ToolError as error:
        if error.code == 'redirect_refused':
            raise ToolError('redirect_refused', 'DeepSeek 联网接口发生重定向，已拒绝跟随。') from None
        if error.code == 'network_timeout':
            raise ToolError('network_timeout', 'DeepSeek 联网请求超过 30 秒，未自动重试。') from None
        raise
    except urllib.error.HTTPError as error:
        code = error.code
        error.close()
        if 300 <= code < 400:
            raise ToolError('redirect_refused', 'DeepSeek 联网接口发生重定向，已拒绝跟随。') from None
        raise ToolError('deepseek_http', 'DeepSeek 联网接口返回 HTTP ' + str(code) + '，未自动重试。') from None
    except (UnicodeError, ValueError, RecursionError):
        raise ToolError('deepseek_response', 'DeepSeek 联网响应格式无效，未返回原始内容。') from None
    except (TimeoutError, OSError, urllib.error.URLError, http.client.HTTPException):
        raise ToolError('deepseek_network', 'DeepSeek 联网请求失败或超时，未自动重试。') from None


def _size(value):
    return len(json.dumps(value, ensure_ascii=False, allow_nan=False))


def _search(native, item, arguments, deadline):
    query, limit = arguments['query'], arguments.get('limit', 5)
    if not query.strip() or len(query) > 128 or '\x00' in query or not 1 <= limit <= 10:
        raise ToolError('range', '查询须为 1–128 Unicode 字符的非空文本，limit 须为 1–10。')
    payload = _request_json(native, item, 'search', {'query': query, 'count': limit, 'need_content': False}, deadline)
    rows = payload.get('results')
    if not isinstance(rows, list):
        raise ToolError('deepseek_response', 'DeepSeek 搜索结果格式无效。')
    selected, shortened, filtered = [], False, {}
    def reject(reason):
        filtered[reason] = filtered.get(reason, 0) + 1
    for row in rows:
        if (not isinstance(row, dict) or any(not isinstance(row.get(key), str) for key in ('url', 'title', 'snippet'))
                or 'date' not in row or (row['date'] is not None and not isinstance(row['date'], str))):
            reject('invalid_entry')
            continue
        url = row['url']
        try:
            parsed = urllib.parse.urlsplit(url)
            valid_url = (parsed.scheme in ('http', 'https') and bool(parsed.hostname)
                         and parsed.username is None and parsed.password is None)
        except ValueError:
            valid_url = False
        if (not valid_url or not 1 <= len(url) <= 4096 or any(ord(c) < 33 for c in url)
                or '\\' in url):
            reject('invalid_url')
            continue
        if _redact(url) != url:
            reject('sensitive_url')
            continue
        if len(selected) >= limit:
            continue
        fields = {name: row[name] for name in ('url', 'title', 'snippet', 'date')}
        for name in ('summary', 'site_name'):
            if isinstance(row.get(name), str):
                fields[name] = row[name]
        score = row.get('rerank_score')
        if type(score) in (int, float) and math.isfinite(score) and 0 <= score <= 3:
            fields['rerank_score'] = score
        authority = row.get('authority')
        if type(authority) is int and -1 <= authority <= 4:
            fields['authority'] = authority
        safe = _redact(fields)
        for field, maximum in (('title', 1000), ('snippet', 3500), ('summary', 6000), ('site_name', 500), ('date', 100)):
            if isinstance(safe.get(field), str) and len(safe[field]) > maximum:
                safe[field] = safe[field][:maximum]
                shortened = True
        selected.append(safe)
    filtered_count = sum(filtered.values())
    result = {'provider': 'DeepSeek Search API', 'query': _redact(query), 'results': selected,
              'requested_limit': limit, 'returned_count': len(selected), 'available_results': len(rows),
              'filtered_count': filtered_count, 'filtered_reasons': filtered,
              'omitted_count': len(rows) - filtered_count - len(selected),
              'truncated': shortened or len(rows) > len(selected),
              'result_status': 'filtered_all' if filtered_count and filtered_count == len(rows) else 'results' if selected else 'empty',
              'note': NOTE + ' 过滤数量仅报告原因类别，不返回被拒绝的网址；搜索结果可能指向历史页面，需核对版本。'}
    while _size(result) > MAX_RESULT_CHARS and result['results']:
        result['results'].pop()
        result['returned_count'] = len(result['results'])
        result['omitted_count'] += 1
        result['truncated'] = True
    if _size(result) > MAX_RESULT_CHARS:
        raise ToolError('result_size', '搜索结果元数据超过回传预算。')
    return result


def _fetch(native, item, arguments, deadline):
    offset, maximum = arguments.get('offset', 0), arguments.get('max_chars', 20000)
    if offset < 0 or not 1 <= maximum <= 100000:
        raise ToolError('range', 'offset 须非负，max_chars 须为 1–100000。')
    url, host = plugin_web._target(arguments['url'])
    # Validate local DNS too; the provider performs its own remote fetch.
    plugin_web._addresses(host, deadline)
    payload = _request_json(native, item, 'fetch', {'url': url}, deadline)
    if not isinstance(payload.get('content'), str):
        raise ToolError('deepseek_response', 'DeepSeek Fetch 未返回 Markdown 文本。')
    content = _redact(payload['content'])
    if offset > len(content):
        raise ToolError('range', 'offset 超出本次获取的正文长度；网页可能已经变化。')
    requested = min(maximum, len(content) - offset)
    def page(length):
        end = offset + length
        return {'provider': 'DeepSeek Fetch API', 'url': url, 'source_url': arguments['url'], 'content': content[offset:end],
                'content_format': 'markdown', 'raw_source': False,
                'offset': offset, 'next_offset': end if end < len(content) else None,
                'total_chars': len(content), 'truncated': end < len(content),
                'requested_max_chars': maximum, 'page_limited': length < requested,
                'note': NOTE + ' 每页重新获取；正文变化可能改变字符偏移。目标网页状态码未知。返回的是 Markdown，代码和 JSON 可能已转义；需要原始文件或精确 JSON 时用直接读取工具核对。'}
    low, high = 0, requested
    while low < high:
        middle = (low + high + 1) // 2
        if _size(page(middle)) <= MAX_RESULT_CHARS:
            low = middle
        else:
            high = middle - 1
    result = page(low)
    if _size(result) > MAX_RESULT_CHARS or (requested and low == 0):
        raise ToolError('result_size', '网页结果元数据超过回传预算。')
    return result


def call(native, name, arguments):
    spec = next((row for row in SPECS['deepseek_web'] if row['name'] == name), None)
    if spec is None:
        raise ToolError('plugin_tool', 'DeepSeek 联网工具名称无效。')
    validate(arguments, spec['parameters'])
    deadline = time.monotonic() + TIMEOUT
    item = _snapshot(native)
    result = {'deepseek_search': _search, 'deepseek_fetch': _fetch}[name](native, item, arguments, deadline)
    _remaining(deadline)
    return result
