"""Native-agent HTTP profile and lossless SSE aggregation.

Callers own credentials, provider selection, retry policy and agent state.
Every request here is one attempt. Raw protocol fields are preserved internally;
public preview redaction is separate from native response aggregation.
"""
from __future__ import annotations
import copy
import errno
import http.client
import json
import re
import socket
import ssl
import time
import urllib.error
import urllib.request

from ai_platform.contracts.inference import MicuError
from ai_platform.providers.common import NoRedirect, redact as _redact, sse_payload, normalize_base_url
from ai_platform.providers import diagnostics as safe_metrics

MAX_BYTES = 8 * 1024 * 1024
KEEPALIVE_IDLE_MS, KEEPALIVE_INTERVAL_MS = 30000, 5000

def _milliseconds(start, clock):
    return max(0, round((clock() - start) * 1000))

def enable_keepalive(sock):
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        if hasattr(socket, 'SIO_KEEPALIVE_VALS'):
            sock.ioctl(socket.SIO_KEEPALIVE_VALS, (1, KEEPALIVE_IDLE_MS, KEEPALIVE_INTERVAL_MS))
        else:
            for name, value in (('TCP_KEEPIDLE', KEEPALIVE_IDLE_MS//1000), ('TCP_KEEPINTVL', KEEPALIVE_INTERVAL_MS//1000), ('TCP_KEEPCNT', 10)):
                if hasattr(socket, name): sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, name), value)
        return True
    except (OSError, ValueError, AttributeError):
        return False

class KeepAliveHTTPSConnection(http.client.HTTPSConnection):
    def connect(self):
        super().connect()
        enable_keepalive(self.sock)

class KeepAliveHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(KeepAliveHTTPSConnection, req, context=self._context)

def _safe_id(value, key=''):
    return value if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_.:-]{1,100}', value) and (not key or key not in value) else None

def _http_error(status, headers, key, raw=b''):
    label = {400:'请求参数或模型协议不匹配',401:'密钥验证失败',403:'来源拒绝访问，请检查分组、权限及请求头',404:'接口或精确模型名不存在',408:'服务端超时',429:'来源限速、额度或余额不足'}.get(status, '来源返回 HTTP 错误')
    code = 'redirect_refused' if 300 <= status < 400 else 'http_error'
    if 300 <= status < 400: label = '为保护凭据，已拒绝跟随重定向'
    reason, param = 'unknown', None
    try:
        payload = _redact(json.loads(raw), key)
        remote = payload.get('error', {}) if isinstance(payload, dict) else {}
        remote_code = _safe_id(remote.get('code') or remote.get('type'), key) if isinstance(remote, dict) else None
        if remote_code not in {'invalid_request_error', 'context_length_exceeded', 'prompt_too_long',
                'model_not_found', 'unsupported_model', 'invalid_api_key', 'authentication_error',
                'permission_error', 'permission_denied', 'rate_limit_error', 'overloaded_error', 'api_error'}:
            remote_code = None
        if remote_code: code += ':' + remote_code
        if isinstance(remote, dict):
            param = safe_metrics.safe_param(remote.get('param'))
            # Only fixed categories leave this scope. Never retain arbitrary
            # upstream text: it can echo request contents or credentials.
            message = remote.get('message')
            message = message.lower() if isinstance(message, str) else ''
            kind = str(remote_code or '').lower()
            if kind in ('context_length_exceeded', 'prompt_too_long') or any(p in message for p in ('prompt is too long', 'maximum context length', 'context window', 'too many input tokens')):
                reason = 'context_length'
            elif any(p in message for p in ('tool_use', 'tool_result', 'tool_call_id', 'function_call_output')):
                reason = 'tool_sequence'
            elif kind in ('model_not_found', 'unsupported_model'):
                reason = 'unsupported_model'
            elif param is not None:
                reason = 'invalid_parameter'
    except (ValueError, UnicodeError): pass
    request_id = next((safe_metrics.safe_request_id(headers.get(name), key) for name in ('request-id','x-request-id','x-correlation-id') if safe_metrics.safe_request_id(headers.get(name), key)), None)
    if status in (401, 403, 429): reason = {401:'authentication',403:'permission',429:'rate_limit'}[status]
    elif status >= 500 and reason == 'unknown': reason = 'upstream_error'
    message = 'HTTP ' + str(status) + '：' + label + '；未自动重试。'
    if request_id: message += ' Request ID: ' + request_id
    if reason != 'unknown':
        message += ' 原因类别：' + reason + ('；参数：' + param if param else '') + '。'
    safe = MicuError(code, message, status, request_id)
    safe.diagnostics = safe_metrics.clean_diagnostics({'reason': reason, 'param': param, 'request_id': request_id})
    try:
        after = int(str(headers.get('Retry-After') or '').strip())
        safe.retry_after = after if 0 <= after <= 3600 else None
    except (ValueError, AttributeError): safe.retry_after = None
    return safe

def _network_error(error, key=''):
    """Expose diagnostic types/numbers only, never exception messages, URLs or keys."""
    reason = error.reason if isinstance(error, urllib.error.URLError) else error
    chain = [error] if reason is error else [error, reason]
    details = []
    numbers = set()
    for prefix, item in zip(('exception', 'reason'), chain):
        name = type(item).__name__
        if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,79}', name) and (not key or key not in name): details.append(prefix + '=' + name)
        if isinstance(item, BaseException):
            for field in ('errno', 'winerror'):
                value = getattr(item, field, None)
                if type(value) is int:
                    numbers.add(value)
                    details.append(prefix + '.' + field + '=' + str(value))
            ssl_reason = getattr(item, 'reason', None) if isinstance(item, ssl.SSLError) else None
            if isinstance(ssl_reason, str) and re.fullmatch(r'[A-Z][A-Z0-9_]{0,79}', ssl_reason) and (not key or key not in ssl_reason): details.append('ssl_reason=' + ssl_reason)
    if any(isinstance(item, (TimeoutError, socket.timeout)) for item in chain) or numbers & {errno.ETIMEDOUT, 10060}: code, label = 'timeout', '连接或读取超时'
    # An EOF inside the TLS layer means the peer/proxy dropped the connection
    # (e.g. mid-upload); it is not a certificate problem, so report it as a
    # closed connection. Only real verification failures mention certificates.
    elif any(isinstance(item, (ssl.SSLEOFError, ssl.SSLZeroReturnError))
             or (isinstance(item, ssl.SSLError) and getattr(item, 'reason', None) == 'UNEXPECTED_EOF_WHILE_READING')
             for item in chain): code, label = 'connection_closed', '连接在传输中被断开（TLS 层收到意外 EOF，通常是代理或网络链路中断，不是证书问题）'
    elif any(isinstance(item, ssl.SSLCertVerificationError) for item in chain): code, label = 'tls', 'TLS 证书校验失败，校验保持启用'
    elif any(isinstance(item, ssl.SSLError) for item in chain): code, label = 'tls', 'TLS 握手或加密层失败，证书校验保持启用'
    elif any(isinstance(item, http.client.RemoteDisconnected) for item in chain): code, label = 'connection_closed', '远端关闭连接'
    elif any(isinstance(item, ConnectionResetError) for item in chain) or numbers & {errno.ECONNRESET, 10054}: code, label = 'connection_reset', '连接被重置'
    elif any(isinstance(item, socket.gaierror) for item in chain): code, label = 'dns', '域名解析失败'
    elif numbers & {errno.ECONNREFUSED, 10061}: code, label = 'connection_refused', '连接被拒绝'
    else: code, label = 'network', '网络或代理连接失败'
    return MicuError(code, label + '；未自动重试。' + (' [' + ', '.join(details) + ']' if details else ''))

class _SSETerminal:
    """Recognize complete SSE terminal events without waiting for HTTP EOF.

    Completion semantics are still checked by the protocol parser. In
    particular, a chat finish_reason is not used here: the following usage
    event and [DONE] marker must remain available.
    """
    def __init__(self, protocol, delta_forwarder=None):
        self.protocol = protocol
        self.delta_forwarder = delta_forwarder
        self.pending = b''
        self.lines = []
        self.first_line = True

    def _event(self):
        data = sse_payload(self.lines)
        self.lines = []
        if not data:
            return False
        if data.strip() == b'[DONE]':
            return True
        try:
            event = json.loads(data.decode('utf-8'))
        except (ValueError, UnicodeError):
            raise MicuError('sse_format', 'SSE 事件无法解析。') from None
        if not isinstance(event, dict):
            raise MicuError('sse_format', 'SSE 事件格式无效。')
        if self.protocol == 'chat_completions' and self.delta_forwarder is not None:
            _forward_delta(event, self.delta_forwarder)
        if event.get('error') or event.get('type') == 'error':
            return True
        terminal = {'anthropic': {'message_stop'},
                    'responses': {'response.completed', 'response.incomplete', 'response.failed'},
                    'chat_completions': set()}[self.protocol]
        return event.get('type') in terminal

    def feed(self, chunk):
        self.pending += chunk
        while True:
            # Accept LF, CRLF and CR, including CRLF split between reads.
            marker = re.search(rb'[\r\n]', self.pending)
            if marker is None:
                return False
            index = marker.start()
            if self.pending[index:] == b'\r':
                if index == 0 and self.lines and self._event():
                    return True
                return False
            width = 2 if self.pending[index:index+2] == b'\r\n' else 1
            line, self.pending = self.pending[:index], self.pending[index+width:]
            if self.first_line:
                line = line.removeprefix(b'\xef\xbb\xbf')
                self.first_line = False
            if line:
                self.lines.append(line)
            elif self._event():
                return True

class _SafeDeltaPreview:
    """Redact the request credential before any preview leaves the transport.

    Retain a possible credential prefix across SSE events. Each response owns
    its buffer; a failed attempt discards it instead of joining it to a retry.
    """
    def __init__(self, key, listener):
        self.key, self.listener, self.pending = key or '', listener, ''

    def _emit(self, text):
        if self.listener is not None and (text is None or text):
            try: self.listener(text)
            except Exception: pass

    def reset(self):
        self.pending = ''
        self._emit(None)

    def feed(self, text):
        if not self.key:
            self._emit(text)
            return
        self.pending += text
        while self.key in self.pending:
            before, self.pending = self.pending.split(self.key, 1)
            self._emit(before + '[REDACTED]')
        held = min(len(self.pending), len(self.key) - 1)
        while held and not self.key.startswith(self.pending[-held:]):
            held -= 1
        if held:
            safe, self.pending = self.pending[:-held], self.pending[-held:]
        else:
            safe, self.pending = self.pending, ''
        self._emit(safe)

    def finish(self):
        self._emit(self.pending)
        self.pending = ''

def _forward_delta(event, forwarder):
    choices = event.get('choices')
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict): return
    delta = choices[0].get('delta')
    piece = delta.get('content') if isinstance(delta, dict) else None
    if isinstance(piece, str) and piece:
        forwarder(piece)

def _events(raw):
    for block in raw.replace('\r\n','\n').replace('\r','\n').split('\n\n'):
        data = '\n'.join(line[5:].lstrip(' ') for line in block.splitlines() if line.startswith('data:'))
        if not data: continue
        if data.strip() == '[DONE]': yield {'_done':True}; continue
        try: event = json.loads(data)
        except ValueError: raise MicuError('sse_format','SSE 事件无法解析。') from None
        if not isinstance(event,dict): raise MicuError('sse_format','SSE 事件格式无效。')
        if event.get('error') or event.get('type') in ('error','response.failed'): raise MicuError('sse_error','SSE 响应报告错误，未执行工具。')
        yield event

def _anthropic_sse(raw):
    result, blocks, fragments, terminal = {'content':[],'usage':{}}, {}, {}, False
    for event in _events(raw):
        kind, index = event.get('type'), event.get('index',0)
        if kind == 'message_start': result.update(copy.deepcopy(event.get('message',{})))
        elif kind == 'content_block_start': blocks[index] = copy.deepcopy(event.get('content_block',{}))
        elif kind == 'content_block_delta':
            delta, block = event.get('delta',{}), blocks.setdefault(index,{})
            field = {'text_delta':'text','thinking_delta':'thinking','signature_delta':'signature'}.get(delta.get('type'))
            if field: block[field] = block.get(field,'') + delta.get(field,'')
            elif delta.get('type') == 'input_json_delta': fragments[index] = fragments.get(index,'') + delta.get('partial_json','')
        elif kind == 'message_delta':
            result.update(event.get('delta',{}))
            result.setdefault('usage',{}).update(event.get('usage',{}))
        elif kind == 'message_stop': terminal = True
    if not terminal: raise MicuError('sse_incomplete','SSE 未收到消息完成事件，不能继续工具回合。')
    for index, fragment in fragments.items():
        try: blocks[index]['input'] = json.loads(fragment)
        except ValueError:
            if result.get('stop_reason') == 'max_tokens': blocks[index]['input'] = {}; continue
            raise MicuError('tool_arguments','流式工具参数不是完整 JSON，未执行工具。') from None
    result['content'] = [blocks[index] for index in sorted(blocks)]
    return result

def _chat_sse(raw):
    message, calls, usage, model, finish, terminal = {'role':'assistant','content':''}, {}, {}, None, None, False
    for event in _events(raw):
        if event.get('_done'): terminal = True; continue
        if event.get('model'): model = event['model']
        if isinstance(event.get('usage'),dict): usage.update(event['usage'])
        choices = event.get('choices',[])
        if not choices: continue
        choice, delta = choices[0], choices[0].get('delta',{})
        for key, value in delta.items():
            if key == 'tool_calls':
                for part in (value or []):
                    target = calls.setdefault(part.get('index',0),{'id':'','type':'function','function':{'name':'','arguments':''}})
                    if part.get('id'): target['id'] = part['id']
                    for field, content in part.get('function',{}).items(): target['function'][field] = target['function'].get(field,'') + content
            elif key == 'reasoning_details' and isinstance(value,list):
                details = message.setdefault(key,[])
                for position, part in enumerate(value):
                    index = part.get('index',position)
                    while len(details) <= index: details.append({})
                    for field, content in part.items():
                        if isinstance(content,str) and field not in ('type','id','format'):
                            details[index][field] = details[index].get(field,'') + content
                        else: details[index][field] = copy.deepcopy(content)
            elif key == 'role': message[key] = value
            elif isinstance(value,str): message[key] = message.get(key,'') + value
            elif value is not None: message[key] = copy.deepcopy(value)
        if choice.get('finish_reason') is not None: finish, terminal = choice['finish_reason'], True
    if not terminal: raise MicuError('sse_incomplete','SSE 未收到完成事件，不能继续工具回合。')
    if calls: message['tool_calls'] = [calls[index] for index in sorted(calls)]
    return {'model':model,'usage':usage,'choices':[{'message':message,'finish_reason':finish}]}

def _responses_sse(raw):
    result, items, terminal = {}, {}, False
    for event in _events(raw):
        kind, index = event.get('type'), event.get('output_index',0)
        if isinstance(event.get('response'),dict): result.update(copy.deepcopy(event['response']))
        if kind in ('response.output_item.added','response.output_item.done'): items[index] = copy.deepcopy(event.get('item',{}))
        elif kind in ('response.content_part.added','response.content_part.done'):
            content = items.setdefault(index,{'type':'message','role':'assistant'}).setdefault('content',[])
            ci = event.get('content_index',0)
            while len(content) <= ci: content.append({})
            content[ci] = copy.deepcopy(event.get('part',{}))
        elif kind == 'response.output_text.delta':
            content = items.setdefault(index,{'type':'message','role':'assistant'}).setdefault('content',[])
            ci = event.get('content_index',0)
            while len(content) <= ci: content.append({'type':'output_text','text':'','annotations':[]})
            content[ci]['text'] = content[ci].get('text','') + event.get('delta','')
        elif kind == 'response.function_call_arguments.delta':
            item = items.setdefault(index,{'type':'function_call'})
            item['arguments'] = item.get('arguments','') + event.get('delta','')
        elif kind == 'response.function_call_arguments.done': items.setdefault(index,{})['arguments'] = event.get('arguments','')
        if kind in ('response.completed','response.incomplete'):
            terminal = True
            result.setdefault('status','incomplete' if kind == 'response.incomplete' else 'completed')
    if not terminal: raise MicuError('sse_incomplete','Responses SSE 未收到终止事件。')
    if not result.get('output'): result['output'] = [items[index] for index in sorted(items)]
    return result

def _parsed(protocol, kind, value):
    try:
        result = {'anthropic':_anthropic_sse,'chat_completions':_chat_sse,'responses':_responses_sse}[protocol](value) if kind == 'sse' else value
        if not isinstance(result,dict) or result.get('error'): raise MicuError('api_error','来源响应格式无效或报告错误。')
        return result
    except MicuError: raise
    except Exception: raise MicuError('response_format','模型响应结构无效；原始内容已隐藏。') from None

def read_response(response, protocol, diagnostics, *, key='', delta_listener=None, max_bytes=MAX_BYTES, clock=None):
    clock = time.monotonic if clock is None else clock
    content_type = response.headers.get('Content-Type', '')
    listener = delta_listener
    def public_delta(text):
        listener(text)
        # Measure the first safe public delta handed to the host, after the
        # credential-prefix buffer. Comments/thinking/tool data never qualify.
        if isinstance(text, str) and text.strip() and '_started' in diagnostics and 'first_body_ms' not in diagnostics:
            diagnostics['first_body_ms'] = _milliseconds(diagnostics['_started'], clock)
    preview = _SafeDeltaPreview(key, public_delta if listener is not None else None)
    tracker = _SSETerminal(protocol, preview.feed)
    preview.reset()
    streaming = 'text/event-stream' in content_type.lower()
    diagnostics['response_kind'] = 'sse' if streaming else ('json' if 'json' in content_type.lower() else 'unknown')
    chunks = []
    sniff = b''
    read = getattr(response, 'read1', response.read)
    try:
        while True:
            chunk = read(min(65536, max_bytes + 1 - diagnostics['response_bytes']))
            if not chunk:
                break
            if not isinstance(chunk, bytes):
                raise MicuError('response_format', '来源响应不是有效字节流。')
            if 'first_byte_ms' not in diagnostics and '_started' in diagnostics:
                diagnostics['first_byte_ms'] = _milliseconds(diagnostics['_started'], clock)
            chunks.append(chunk)
            diagnostics['response_bytes'] += len(chunk)
            if diagnostics['response_bytes'] > max_bytes:
                raise MicuError('response_size', '来源响应超过 8 MiB 本地限制。')
            if not streaming:
                # Some gateways return SSE despite stream:false and a JSON header.
                if len(sniff) < 16:
                    sniff += chunk
                    prefix = sniff.lstrip(b'\xef\xbb\xbf \t\r\n')
                    if prefix.startswith((b'data:', b'event:', b':')):
                        streaming = True
                        diagnostics['response_kind'] = 'sse'
                        if tracker.feed(b''.join(chunks)):
                            break
                continue
            diagnostics['response_kind'] = 'sse'
            if tracker.feed(chunk):
                break
    except Exception:
        preview.reset()
        raise
    preview.finish()
    return b''.join(chunks), content_type

def request(url, protocol, payload=None, *, headers, key='', timeout_seconds=0,
            max_bytes=MAX_BYTES, delta_listener=None, report=None, clock=None,
            opener_factory=None):
    """Execute exactly one HTTP attempt using explicit selection and auth inputs."""
    url = normalize_base_url(url)
    if protocol not in ('chat_completions', 'anthropic', 'responses'):
        raise ValueError('API protocol is not supported.')
    if type(max_bytes) is not int or max_bytes < 1:
        raise ValueError('max_bytes must be a positive integer.')
    clock = time.monotonic if clock is None else clock
    opener_factory = urllib.request.build_opener if opener_factory is None else opener_factory
    serialized = clock()
    data = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8') if payload is not None else None
    serialize_ms = _milliseconds(serialized, clock)
    request = urllib.request.Request(url, data=data, headers=headers, method='POST' if data is not None else 'GET')
    opener = opener_factory(NoRedirect(), KeepAliveHTTPSHandler(context=ssl.create_default_context()))
    started = clock()
    effective_timeout = timeout_seconds
    diagnostics = {'phase': 'connection_or_headers', 'response_bytes': 0,
                   'request_bytes': len(data) if data is not None else 0,
                   'timeout_seconds': effective_timeout, 'unlimited_wait': effective_timeout == 0,
                   'response_kind': 'unknown'}
    diagnostics['_started'] = started
    timing = {'serialize_ms': serialize_ms, 'request_bytes': diagnostics['request_bytes']}
    try:
        with opener.open(request, timeout=None if effective_timeout == 0 else effective_timeout) as response:
            timing['headers_ms'] = _milliseconds(started, clock)
            timing.update(safe_metrics.gateway_timing(response.headers))
            timing['diagnostics'] = safe_metrics.clean_diagnostics({'gateway_request_id': response.headers.get('X-LocalLLM-Request-Id')})
            diagnostics['phase'] = 'response_body'
            raw, content_type = read_response(response, protocol, diagnostics, key=key, delta_listener=delta_listener, max_bytes=max_bytes, clock=clock)
    except urllib.error.HTTPError as error:
        try:
            timing['headers_ms'] = _milliseconds(started, clock)
            timing.update(safe_metrics.gateway_timing(error.headers))
            timing['diagnostics'] = safe_metrics.clean_diagnostics({'gateway_request_id': error.headers.get('X-LocalLLM-Request-Id')})
            diagnostics['phase'] = 'http_error_body'
            try: raw = error.read(65536)
            except Exception: raw = b''
            diagnostics['response_bytes'] = len(raw)
            if raw: diagnostics['first_byte_ms'] = _milliseconds(started, clock)
            safe = _http_error(error.code, error.headers, key, raw)
            safe.diagnostics.update(safe_metrics.clean_diagnostics({**diagnostics, 'http_ms': _milliseconds(started, clock)}))
            safe.message += ' API阶段：HTTP错误响应；请求 ' + str(diagnostics['request_bytes']) + ' 字节，已收到 ' + str(len(raw)) + ' 字节。'
            safe.args = (safe.message,)
        finally: error.close()
        raise safe from None
    except (urllib.error.URLError,OSError,http.client.HTTPException) as error:
        safe = _network_error(error, key)
        if diagnostics['phase'] == 'connection_or_headers':
            # Python's do_open wraps connection/request OSErrors in URLError;
            # getresponse() timeouts propagate directly after request sending.
            diagnostics['phase'] = 'connection_or_send' if isinstance(error, urllib.error.URLError) else 'response_headers'
        diagnostics['elapsed_seconds'] = round(max(0, clock()-started), 1)
        stage = {'connection_or_send': '建立连接或发送请求', 'response_headers': '等待响应头',
                 'response_body': '读取响应正文'}[diagnostics['phase']]
        wait_limit = '未设置固定等待时限' if diagnostics['unlimited_wait'] else '单次阻塞读写超时 ' + str(diagnostics['timeout_seconds']) + ' 秒'
        detail = (' API阶段：' + stage + '；本次已等待 ' + str(diagnostics['elapsed_seconds']) +
                  ' 秒，' + wait_limit + '；请求 ' +
                  str(diagnostics['request_bytes']) + ' 字节，已收到 ' + str(diagnostics['response_bytes']) +
                  ' 字节（' + diagnostics['response_kind'] + '）。')
        safe.message += detail
        safe.args = (safe.message,)
        safe.diagnostics = {k: v for k, v in diagnostics.items() if not k.startswith('_')}
        raise safe from None
    finally:
        timing.update(http_ms=_milliseconds(started, clock), response_bytes=diagnostics['response_bytes'])
        for name in ('first_byte_ms', 'first_body_ms'):
            if name in diagnostics: timing[name] = diagnostics[name]
        if report is not None:
            try: report(timing)
            except Exception: pass
    try:
        text = raw.decode('utf-8-sig')
        if 'text/event-stream' in content_type.lower() or text.lstrip().startswith(('data:','event:',':')): return 'sse', text
        result = json.loads(text)
    except (ValueError,UnicodeError): raise MicuError('response_format','来源未返回有效 JSON/SSE，原始正文已隐藏。') from None
    if isinstance(result,dict) and result.get('error'): raise MicuError('api_error','来源在响应中报告错误；原始正文已隐藏。')
    return 'json', result
