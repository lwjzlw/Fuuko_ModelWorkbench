"""Interactive providers with visible Chat-shaped messages and streams.

Configuration, credential lookup and selection freshness belong to the host.
This profile does not preserve native provider-private continuation state.
"""
from __future__ import annotations
import copy
from contextlib import contextmanager
import http.client
import io
import json
import re
import select
import socket
import ssl
import threading
import time
from urllib.parse import urlsplit

from ai_platform.contracts.inference import InferenceCancelled, ProviderError
from ai_platform.providers.common import normalize_base_url, sse_payload

_MAX_BYTES = 16 * 1024 * 1024

def normalize_url(value):
    """Interactive endpoint policy, enforced before any credential lookup."""
    if (not isinstance(value, str) or not value.strip() or len(value) > 2048
            or any(ord(c) < 32 for c in value)):
        raise ValueError('接口地址无效。')
    value = value.strip().rstrip('/')
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ValueError('接口地址格式无效。') from None
    try:
        value = normalize_base_url(value)
        if '\\' in value or (port is not None and not 1 <= port <= 65535):
            raise ValueError()
    except ValueError:
        raise ValueError('接口地址须为 HTTPS；仅本机回环允许 HTTP，不能包含凭据、查询或片段。') from None
    if parsed.path.endswith(('/chat/completions', '/responses', '/messages')):
        raise ValueError('请填写接口基础地址，例如 https://example.com/v1。')
    return value

def validate_capabilities(selection, *, image=False, tools=False):
    if image and not selection['capabilities']['images']:
        raise ValueError('该接口未启用图片输入能力，请切换来源或移除图片。')
    if tools and not selection['capabilities']['tools']:
        raise ValueError('该接口未启用工具调用能力，请切换来源或关闭文件工具。')



class _RequestGuard:
    def __init__(self, connection, cancel, seconds):
        self.connection, self.cancel = connection, cancel
        self.socket = None
        self.deadline = time.monotonic() + seconds
        self.done = threading.Event()
        self.expired = threading.Event()
        self.thread = threading.Thread(target=self._watch, daemon=True)
        self.thread.start()

    def _close(self):
        sock = self.socket or self.connection.sock
        if sock is not None:
            try: sock.shutdown(socket.SHUT_RDWR)
            except OSError: pass
        self.connection.close()

    def check(self):
        if self.cancel is not None and self.cancel.is_set():
            self._close(); raise InferenceCancelled('已取消。')
        if self.expired.is_set() or time.monotonic() >= self.deadline:
            self.expired.set(); self._close()
            raise ProviderError('timeout', '接口请求超过总超时，已停止等待；未自动重试。')

    def _watch(self):
        while not self.done.wait(.025):
            if time.monotonic() >= self.deadline:
                self.expired.set(); self._close(); return
            if self.cancel is not None and self.cancel.is_set():
                self._close(); return

    def close(self):
        self.done.set(); self._close()


class _GuardReader(io.RawIOBase):
    """Poll cancellation even on Windows when shutdown does not wake a read."""
    def __init__(self, raw, sock, guard):
        super().__init__()
        self.raw, self.sock, self.guard = raw, sock, guard

    def readable(self): return True

    def readinto(self, buffer):
        while True:
            self.guard.check()
            # TLS may already hold decrypted bytes when the OS socket is not readable.
            pending = isinstance(self.sock, ssl.SSLSocket) and self.sock.pending() > 0
            ready = pending or bool(select.select([self.sock], [], [], .05)[0])
            if ready:
                self.guard.check()
                return self.raw.readinto(buffer)

    def close(self):
        self.raw.close(); super().close()


class _GuardSocket:
    def __init__(self, sock, guard): self.sock, self.guard = sock, guard
    def __getattr__(self, name): return getattr(self.sock, name)
    def makefile(self, mode, buffering=None):
        return io.BufferedReader(_GuardReader(self.sock.makefile(mode, buffering=0), self.sock, self.guard))


def _safe_http(status):
    if status in (401, 403): code, message = 'authentication', '接口鉴权失败，请检查 API key 和权限。'
    elif status == 429: code, message = 'rate_limit', '接口达到请求或额度限制。'
    elif 300 <= status < 400: code, message = 'redirect', '接口返回重定向，已拒绝转发凭据；请核对基础地址。'
    elif status >= 500: code, message = 'server', '接口服务暂时不可用。'
    else: code, message = 'invalid_request', '接口拒绝此请求，请核对模型、能力和参数。'
    return ProviderError(code, message + f'（HTTP {status}；未自动重试）', status)


class OpenAICompatibleClient:
    PATH = '/chat/completions'

    def __init__(self, selection, *, key_resolver, selection_validator, response_metadata,
                 cancel_event=None, guard_factory=None, user_agent='AIPlatform/0.2'):
        self.selection, self.cancel_event = copy.deepcopy(selection), cancel_event
        self.selection['base_url'] = normalize_url(self.selection['base_url'])
        for callback in (key_resolver, selection_validator, response_metadata):
            if not callable(callback):
                raise TypeError('Provider host callbacks must be callable.')
        self._key_resolver = key_resolver
        self._selection_validator = selection_validator
        self._response_metadata = response_metadata
        self._guard_factory = guard_factory
        self._user_agent = user_agent

    def _auth_headers(self, key):
        return {'Authorization': 'Bearer ' + key} if key else {}

    @property
    def base_url(self):
        return self.selection['base_url']

    def _validate(self, messages, model, options):
        """Common OpenAI-shaped validation shared by every wire protocol."""
        if model not in (None, self.selection['model']):
            raise ValueError('本轮模型与绑定接口不一致。')
        options = {k: copy.deepcopy(v) for k, v in options.items() if not k.startswith('_') and k not in
                   {'local_options', 'chat_template_kwargs', 'reasoning_budget_tokens', 'cache_prompt',
                    'top_k', 'min_p', 'repeat_penalty', 'timings_per_token'}}
        allowed = {'max_tokens', 'temperature', 'top_p', 'seed', 'stop', 'tools', 'tool_choice', 'response_format',
                   'frequency_penalty', 'presence_penalty'}
        if set(options) - allowed:
            raise ValueError('接口请求包含不支持的参数。')
        if not isinstance(messages, list) or not messages:
            raise ValueError('接口消息必须是非空列表。')
        cleaned, has_image, has_tools = [], False, bool(options.get('tools'))
        for row in messages:
            if not isinstance(row, dict) or row.get('role') not in ('system', 'user', 'assistant', 'tool'):
                raise ValueError('接口消息角色无效。')
            # Vendor-private reasoning/signatures never cross provider boundaries.
            item = {k: copy.deepcopy(v) for k, v in row.items() if k in
                    {'role', 'content', 'tool_calls', 'tool_call_id', 'name'}}
            content = item.get('content')
            if content is not None and not isinstance(content, (str, list)):
                raise ValueError('接口消息内容无效。')
            if isinstance(content, list):
                for part in content:
                    if not isinstance(part, dict) or part.get('type') not in ('text', 'image_url'):
                        raise ValueError('接口仅接受文字和内嵌图片内容。')
                    if part['type'] == 'image_url':
                        image = part.get('image_url')
                        if not isinstance(image, dict): raise ValueError('图片内容无效。')
                        url = image.get('url', '')
                        if not isinstance(url, str) or not re.fullmatch(r'data:image/(?:png|jpeg|webp);base64,[A-Za-z0-9+/]*={0,2}', url):
                            raise ValueError('图片必须是本轮明确附上的内嵌 PNG/JPEG/WebP。')
                        has_image = True
                    elif not isinstance(part.get('text'), str):
                        raise ValueError('文字内容无效。')
            has_tools = has_tools or bool(item.get('tool_calls')) or row['role'] == 'tool'
            cleaned.append(item)
        validate_capabilities(self.selection, image=has_image, tools=has_tools)
        budget = options.setdefault('max_tokens', 4096)
        if type(budget) is not int or not 1 <= budget <= 32768:
            raise ValueError('接口输出上限无效。')
        for key, low, high in [('temperature', 0, 2), ('top_p', 0, 1), ('frequency_penalty', -2, 2), ('presence_penalty', -2, 2)]:
            if key in options and (type(options[key]) not in (int, float) or not low <= options[key] <= high):
                raise ValueError('接口采样参数无效。')
        if 'tools' in options and (not isinstance(options['tools'], list) or len(options['tools']) > 128):
            raise ValueError('工具列表无效。')
        for tool in options.get('tools', []):
            function = tool.get('function') if isinstance(tool, dict) else None
            if (not isinstance(tool, dict) or tool.get('type') != 'function' or not isinstance(function, dict)
                    or not isinstance(function.get('name'), str)
                    or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', function['name'])
                    or not isinstance(function.get('parameters', {}), dict)):
                raise ValueError('工具定义无效。')
        if 'seed' in options and type(options['seed']) is not int:
            raise ValueError('采样种子须为整数。')
        if 'tool_choice' in options:
            choice = options['tool_choice']
            valid = choice in ('none', 'auto', 'required') if isinstance(choice, str) else False
            if isinstance(choice, dict):
                function = choice.get('function')
                valid = (choice.get('type') == 'function' and isinstance(function, dict)
                         and function.get('name') in [x['function']['name'] for x in options.get('tools', [])])
            if not valid:
                raise ValueError('工具选择参数无效。')
            if choice != 'none' and not options.get('tools'):
                raise ValueError('工具选择须同时提供工具列表。')
        if 'stop' in options:
            stops = [options['stop']] if isinstance(options['stop'], str) else options['stop']
            if not isinstance(stops, list) or not 1 <= len(stops) <= 4 or any(not isinstance(x, str) or not x or len(x) > 256 for x in stops):
                raise ValueError('停止词须为至多四个短字符串。')
        if 'response_format' in options and (not isinstance(options['response_format'], dict)
                or options['response_format'].get('type') not in ('text', 'json_object', 'json_schema')):
            raise ValueError('结构化输出参数无效。')
        return cleaned, options

    def _wire(self, cleaned, options, stream):
        return {**options, 'model': self.selection['model'], 'messages': cleaned, 'stream': stream}

    def _payload(self, messages, model, options, stream):
        payload = self._wire(*self._validate(messages, model, options), stream)
        try:
            data = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8')
            if len(data) > 4 * 1024 * 1024: raise ValueError()
        except (ValueError, TypeError, RecursionError):
            raise ValueError('接口请求过大或不是有效 JSON。') from None
        return data

    @contextmanager
    def _exchange(self, body, cancel, on_response):
        parsed = urlsplit(self.base_url)
        cls = http.client.HTTPSConnection if parsed.scheme == 'https' else http.client.HTTPConnection
        args = {'timeout': min(10, self.selection['timeout_seconds'])}
        if parsed.scheme == 'https': args['context'] = ssl.create_default_context()
        conn = cls(parsed.hostname, parsed.port, **args)
        guard = (self._guard_factory or _RequestGuard)(conn, cancel, self.selection['timeout_seconds'])
        response = None
        try:
            guard.check()
            key = self._key_resolver(self.selection)
            # DNS/TLS may block in OS code: a daemon connector keeps caller cancellation bounded.
            ready, failures = threading.Event(), []
            def connect():
                try:
                    conn.connect(); guard.socket = conn.sock; guard.check()
                except BaseException as exc:
                    failures.append(exc)
                finally: ready.set()
            threading.Thread(target=connect, daemon=True).start()
            while not ready.wait(.025): guard.check()
            guard.check()
            if failures: raise failures[0]
            conn.sock.settimeout(max(.1, guard.deadline - time.monotonic()))
            conn.sock = _GuardSocket(conn.sock, guard)
            self._selection_validator(self.selection)
            headers = {'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream',
                       'Connection': 'close', 'User-Agent': self._user_agent, **self._auth_headers(key)}
            path = parsed.path.rstrip('/') + self.PATH
            conn.request('POST', path, body=body, headers=headers)
            guard.check()
            response = conn.getresponse()
            guard.check()
            if response.status < 200 or response.status >= 300: raise _safe_http(response.status)
            if on_response:
                on_response({'status': response.status, 'mode': self.selection['model'],
                             'reason': self.selection['label'], 'provider': self._response_metadata(self.selection)})
            yield response, guard
            guard.check()
        except (InferenceCancelled, ProviderError):
            raise
        except (OSError, http.client.HTTPException, ValueError, UnicodeError):
            guard.check()
            raise ProviderError('network', '接口连接或响应格式异常；未自动重试，原始响应已隐藏。') from None
        finally:
            guard.close()
            if response is not None: response.close()

    def complete(self, messages, *, model=None, cancel_event=None, on_response=None, **options):
        body = self._payload(messages, model, options, False)
        cancel = cancel_event if cancel_event is not None else self.cancel_event
        with self._exchange(body, cancel, on_response) as (response, guard):
            raw = response.read(_MAX_BYTES + 1); guard.check()
            if len(raw) > _MAX_BYTES: raise ProviderError('protocol', '接口响应超过上限。')
            try: value = json.loads(raw)
            except (ValueError, UnicodeError): raise ProviderError('protocol', '接口未返回有效 JSON，原始响应已隐藏。') from None
            try:
                return self._from_json(value)
            except (KeyError, TypeError, AttributeError, ValueError):
                raise ProviderError('protocol', '接口返回无效或错误响应，原始响应已隐藏。') from None

    def stream(self, messages, *, model=None, cancel_event=None, on_response=None, **options):
        body = self._payload(messages, model, options, True)
        cancel = cancel_event if cancel_event is not None else self.cancel_event
        with self._exchange(body, cancel, on_response) as (response, guard):
            if response.getheader('Content-Type', '').split(';')[0].strip().lower() != 'text/event-stream':
                raise ProviderError('protocol', '接口未返回 SSE 流，请核对兼容性。')
            try:
                yield from self._events(_sse_data(response, guard))
            except (KeyError, TypeError, AttributeError):
                raise ProviderError('protocol', '接口流格式无效，原始响应已隐藏。') from None

    def _from_json(self, value):
        if not isinstance(value, dict) or 'error' in value or not isinstance(value.get('choices'), list):
            raise ProviderError('protocol', '接口返回无效或错误响应，原始响应已隐藏。')
        return value

    def _events(self, datas):
        finished = False
        for data in datas:
            if data == b'[DONE]':
                if not finished: raise ProviderError('protocol', '接口流缺少完成状态。')
                return
            event = _json_event(data)
            if 'error' in event or not isinstance(event.get('choices'), list):
                raise ProviderError('protocol', '接口流报告错误或格式无效，原始响应已隐藏。')
            if any(not isinstance(x, dict) or not isinstance(x.get('delta', {}), dict)
                   or (x.get('finish_reason') is not None and not isinstance(x['finish_reason'], str))
                   for x in event['choices']):
                raise ProviderError('protocol', '接口流候选格式无效，原始响应已隐藏。')
            finished = finished or any(isinstance(x, dict) and x.get('finish_reason') is not None for x in event['choices'])
            yield event
        raise ProviderError('protocol', '接口在流完成前断开；未自动重试。')


def _sse_data(response, guard):
    """Yield each SSE event's joined data payload; returns at EOF (caller decides if complete)."""
    parts, size, total = [], 0, 0
    while True:
        guard.check()
        line = response.readline(_MAX_BYTES + 1); guard.check()
        if not line:
            return
        size += len(line); total += len(line)
        if size > _MAX_BYTES or total > _MAX_BYTES:
            raise ProviderError('protocol', '接口响应超过上限。')
        if line.strip(b'\r\n'):
            if line.startswith(b'data:'): parts.append(line)
            continue
        data = sse_payload(parts); parts, size = [], 0
        if data:
            yield data


def _json_event(data):
    try: event = json.loads(data)
    except (ValueError, UnicodeError): raise ProviderError('protocol', '接口流不是有效 JSON，原始响应已隐藏。') from None
    if not isinstance(event, dict):
        raise ProviderError('protocol', '接口流格式无效，原始响应已隐藏。')
    return event


def _chunk(delta=None, finish=None, usage=None):
    """One OpenAI chat.completion.chunk-shaped event: the only stream shape callers consume."""
    event = {'choices': [{'index': 0, 'delta': delta or {}, 'finish_reason': finish}]}
    if usage:
        event['usage'] = usage
    return event


def _content_text(content):
    if isinstance(content, str):
        return content
    return ''.join(p['text'] for p in content or [] if p.get('type') == 'text')


def _split_image(url):
    media, data = re.fullmatch(r'data:(image/(?:png|jpeg|webp));base64,([A-Za-z0-9+/]*={0,2})', url).groups()
    return media, data


def _tool_call_parts(call):
    function = call.get('function') if isinstance(call, dict) else None
    if (not isinstance(function, dict) or not isinstance(call.get('id'), str) or not call['id']
            or not isinstance(function.get('name'), str) or not function['name']):
        raise ValueError('历史工具调用格式无效。')
    arguments = function.get('arguments') or '{}'
    if not isinstance(arguments, str):
        raise ValueError('历史工具调用参数无效。')
    return call['id'], function['name'], arguments


def _function_tools(options):
    return [tool['function'] for tool in options.get('tools', [])]


class AnthropicMessagesClient(OpenAICompatibleClient):
    """Anthropic Messages wire format behind the same OpenAI-shaped contract.

    System text goes to the top-level ``system`` field, tool results become user
    ``tool_result`` blocks, and the SSE stream is re-emitted as chat.completion chunks.
    """
    PATH = '/messages'
    _STOP = {'end_turn': 'stop', 'stop_sequence': 'stop', 'max_tokens': 'length', 'tool_use': 'tool_calls',
             'pause_turn': 'length', 'refusal': 'content_filter', 'model_context_window_exceeded': 'length'}

    def _auth_headers(self, key):
        headers = {'anthropic-version': '2023-06-01'}
        if key:
            if self.selection['auth'] == 'bearer': headers['Authorization'] = 'Bearer ' + key
            else: headers['x-api-key'] = key
        return headers

    def _wire(self, cleaned, options, stream):
        system, out = [], []

        def push(role, blocks):
            if out and out[-1]['role'] == role: out[-1]['content'].extend(blocks)
            else: out.append({'role': role, 'content': blocks})

        for row in cleaned:
            role, content = row['role'], row.get('content')
            if role == 'system':
                text = _content_text(content)
                if text: system.append(text)
                continue
            if role == 'tool':
                if not isinstance(row.get('tool_call_id'), str) or not row['tool_call_id']:
                    raise ValueError('工具结果缺少调用标识。')
                push('user', [{'type': 'tool_result', 'tool_use_id': row['tool_call_id'],
                               'content': _content_text(content) or '（无输出）'}])
                continue
            blocks = []
            if isinstance(content, str):
                if content: blocks.append({'type': 'text', 'text': content})
            else:
                for part in content or []:
                    if part['type'] == 'text':
                        if part['text']: blocks.append({'type': 'text', 'text': part['text']})
                    else:
                        media, data = _split_image(part['image_url']['url'])
                        blocks.append({'type': 'image', 'source': {'type': 'base64', 'media_type': media, 'data': data}})
            if role == 'assistant':
                for call in row.get('tool_calls') or []:
                    call_id, name, arguments = _tool_call_parts(call)
                    try: args = json.loads(arguments)
                    except ValueError: raise ValueError('历史工具调用参数不是有效 JSON。') from None
                    if not isinstance(args, dict): raise ValueError('历史工具调用参数须为对象。')
                    blocks.append({'type': 'tool_use', 'id': call_id, 'name': name, 'input': args})
            if blocks:
                push(role, blocks)
        if not out:
            raise ValueError('接口消息缺少用户内容。')
        if out[0]['role'] != 'user':
            # Messages API conversations start with a user turn; an assistant opener keeps its text.
            out.insert(0, {'role': 'user', 'content': [{'type': 'text', 'text': '（对话由助手开场。）'}]})
        payload = {'model': self.selection['model'], 'messages': out, 'max_tokens': options['max_tokens'],
                   'stream': stream}
        if system: payload['system'] = '\n\n'.join(system)
        # Recent Claude models reject temperature and top_p together; temperature wins.
        if 'temperature' in options: payload['temperature'] = min(1, options['temperature'])
        elif 'top_p' in options: payload['top_p'] = options['top_p']
        if 'stop' in options:
            payload['stop_sequences'] = [options['stop']] if isinstance(options['stop'], str) else options['stop']
        if options.get('response_format', {}).get('type', 'text') != 'text':
            raise ValueError('Anthropic Messages 接口不支持此结构化输出参数。')
        tools = _function_tools(options)
        if tools:
            payload['tools'] = [{'name': f['name'], 'description': f.get('description', '') or '',
                                 'input_schema': f.get('parameters') or {'type': 'object', 'properties': {}}}
                                for f in tools]
            choice = options.get('tool_choice', 'auto')
            payload['tool_choice'] = ({'type': 'tool', 'name': choice['function']['name']} if isinstance(choice, dict)
                                      else {'type': {'auto': 'auto', 'required': 'any', 'none': 'none'}[choice]})
        return payload

    @staticmethod
    def _usage(raw):
        raw = raw if isinstance(raw, dict) else {}
        usage = {k: v for k, v in raw.items() if type(v) is int}
        prompt = sum(usage.get(k, 0) for k in ('input_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens'))
        if 'input_tokens' in usage: usage['prompt_tokens'] = prompt
        if 'output_tokens' in usage: usage['completion_tokens'] = usage['output_tokens']
        return usage

    def _from_json(self, value):
        if (not isinstance(value, dict) or value.get('type') == 'error' or 'error' in value
                or not isinstance(value.get('content'), list)):
            raise ProviderError('protocol', '接口返回无效或错误响应，原始响应已隐藏。')
        text, calls = [], []
        for block in value['content']:
            if block.get('type') == 'text' and isinstance(block.get('text'), str):
                text.append(block['text'])
            elif block.get('type') == 'tool_use':
                if not isinstance(block.get('id'), str) or not isinstance(block.get('name'), str):
                    raise ProviderError('protocol', '接口工具调用格式无效。')
                calls.append({'id': block['id'], 'type': 'function', 'function': {
                    'name': block['name'], 'arguments': json.dumps(block.get('input') or {}, ensure_ascii=False)}})
        message = {'role': 'assistant', 'content': ''.join(text) or (None if calls else '')}
        if calls: message['tool_calls'] = calls
        reason = value.get('stop_reason')
        return {'id': value.get('id'), 'model': value.get('model'), 'usage': self._usage(value.get('usage')),
                'choices': [{'index': 0, 'message': message,
                             'finish_reason': self._STOP.get(reason, 'stop') if reason else None}]}

    def _events(self, datas):
        tools, args_seen, usage, finish = {}, {}, {}, None
        for data in datas:
            event = _json_event(data)
            kind = event.get('type')
            if kind == 'error' or 'error' in event:
                raise ProviderError('protocol', '接口流报告错误，原始响应已隐藏；未自动重试。')
            if kind == 'message_start':
                usage.update((event.get('message') or {}).get('usage') or {})
            elif kind == 'content_block_start':
                block, index = event['content_block'], event['index']
                if block.get('type') == 'tool_use':
                    if not isinstance(block.get('id'), str) or not isinstance(block.get('name'), str):
                        raise ProviderError('protocol', '接口工具调用格式无效。')
                    tools[index] = len(tools); args_seen[index] = False
                    yield _chunk({'tool_calls': [{'index': tools[index], 'id': block['id'], 'type': 'function',
                                                  'function': {'name': block['name'], 'arguments': ''}}]})
                elif block.get('type') == 'text' and block.get('text'):
                    yield _chunk({'content': block['text']})
            elif kind == 'content_block_delta':
                delta, index = event['delta'], event['index']
                if delta.get('type') == 'text_delta' and isinstance(delta.get('text'), str):
                    yield _chunk({'content': delta['text']})
                elif delta.get('type') == 'thinking_delta' and isinstance(delta.get('thinking'), str):
                    yield _chunk({'reasoning_content': delta['thinking']})
                elif delta.get('type') == 'input_json_delta':
                    if index not in tools or not isinstance(delta.get('partial_json'), str):
                        raise ProviderError('protocol', '接口工具参数流格式无效。')
                    if delta['partial_json']:
                        args_seen[index] = True
                        yield _chunk({'tool_calls': [{'index': tools[index], 'function': {'arguments': delta['partial_json']}}]})
            elif kind == 'content_block_stop':
                index = event.get('index')
                if index in tools and not args_seen[index]:
                    args_seen[index] = True  # a tool without arguments streams no JSON at all
                    yield _chunk({'tool_calls': [{'index': tools[index], 'function': {'arguments': '{}'}}]})
            elif kind == 'message_delta':
                usage.update(event.get('usage') or {})
                reason = (event.get('delta') or {}).get('stop_reason')
                if reason: finish = self._STOP.get(reason, 'stop')
            elif kind == 'message_stop':
                if finish is None: raise ProviderError('protocol', '接口流缺少完成状态。')
                yield _chunk(finish=finish, usage=self._usage(usage))
                return
        raise ProviderError('protocol', '接口在流完成前断开；未自动重试。')


class OpenAIResponsesClient(OpenAICompatibleClient):
    """OpenAI Responses API (``/responses``) with stateless input; ``store`` is off."""
    PATH = '/responses'

    def _wire(self, cleaned, options, stream):
        instructions, items = [], []
        for row in cleaned:
            role, content = row['role'], row.get('content')
            if role == 'system':
                text = _content_text(content)
                if text: instructions.append(text)
            elif role == 'tool':
                if not isinstance(row.get('tool_call_id'), str) or not row['tool_call_id']:
                    raise ValueError('工具结果缺少调用标识。')
                items.append({'type': 'function_call_output', 'call_id': row['tool_call_id'],
                              'output': _content_text(content) or '（无输出）'})
            elif role == 'assistant':
                text = _content_text(content)
                if text: items.append({'role': 'assistant', 'content': text})
                for call in row.get('tool_calls') or []:
                    call_id, name, arguments = _tool_call_parts(call)
                    items.append({'type': 'function_call', 'call_id': call_id, 'name': name, 'arguments': arguments})
            elif isinstance(content, str):
                items.append({'role': 'user', 'content': content})
            else:
                parts = [{'type': 'input_text', 'text': p['text']} if p['type'] == 'text'
                         else {'type': 'input_image', 'image_url': p['image_url']['url']} for p in content or []]
                items.append({'role': 'user', 'content': parts})
        payload = {'model': self.selection['model'], 'input': items, 'max_output_tokens': options['max_tokens'],
                   'stream': stream, 'store': False}
        if instructions: payload['instructions'] = '\n\n'.join(instructions)
        for key in ('temperature', 'top_p'):
            if key in options: payload[key] = options[key]
        # Responses has no stop sequences; seed/penalties are Chat-only and are dropped.
        fmt = options.get('response_format')
        if fmt and fmt.get('type') != 'text':
            payload['text'] = {'format': {'type': 'json_object'} if fmt['type'] == 'json_object'
                               else {'type': 'json_schema', **(fmt.get('json_schema') or {})}}
        tools = _function_tools(options)
        if tools:
            payload['tools'] = [{'type': 'function', 'name': f['name'], 'description': f.get('description', '') or '',
                                 'parameters': f.get('parameters') or {'type': 'object', 'properties': {}}}
                                for f in tools]
            choice = options.get('tool_choice', 'auto')
            payload['tool_choice'] = ({'type': 'function', 'name': choice['function']['name']}
                                      if isinstance(choice, dict) else choice)
        return payload

    @staticmethod
    def _usage(raw):
        raw = raw if isinstance(raw, dict) else {}
        usage = {k: v for k, v in raw.items() if type(v) is int}
        details = raw.get('input_tokens_details') if isinstance(raw.get('input_tokens_details'), dict) else {}
        if 'input_tokens' in usage: usage['prompt_tokens'] = usage['input_tokens']
        if 'output_tokens' in usage: usage['completion_tokens'] = usage['output_tokens']
        if type(details.get('cached_tokens')) is int:
            usage['prompt_tokens_details'] = {'cached_tokens': details['cached_tokens']}
        return usage

    @staticmethod
    def _finish(response, has_calls):
        status = response.get('status')
        if status == 'completed':
            return 'tool_calls' if has_calls else 'stop'
        if status == 'incomplete':
            reason = (response.get('incomplete_details') or {}).get('reason')
            return 'content_filter' if reason == 'content_filter' else 'length'
        raise ProviderError('protocol', '接口报告响应未完成或失败，原始响应已隐藏；未自动重试。')

    def _from_json(self, value):
        if not isinstance(value, dict) or value.get('error') or not isinstance(value.get('output'), list):
            raise ProviderError('protocol', '接口返回无效或错误响应，原始响应已隐藏。')
        text, calls = [], []
        for item in value['output']:
            if item.get('type') == 'message':
                text.extend(p['text'] for p in item.get('content') or []
                            if p.get('type') == 'output_text' and isinstance(p.get('text'), str))
            elif item.get('type') == 'function_call':
                if not all(isinstance(item.get(k), str) for k in ('call_id', 'name', 'arguments')):
                    raise ProviderError('protocol', '接口工具调用格式无效。')
                calls.append({'id': item['call_id'], 'type': 'function',
                              'function': {'name': item['name'], 'arguments': item['arguments']}})
        message = {'role': 'assistant', 'content': ''.join(text) or (None if calls else '')}
        if calls: message['tool_calls'] = calls
        return {'id': value.get('id'), 'model': value.get('model'), 'usage': self._usage(value.get('usage')),
                'choices': [{'index': 0, 'message': message, 'finish_reason': self._finish(value, bool(calls))}]}

    def _events(self, datas):
        tools, args_seen = {}, {}
        for data in datas:
            event = _json_event(data)
            kind = event.get('type')
            if kind in ('error', 'response.failed') or event.get('error'):
                raise ProviderError('protocol', '接口流报告错误，原始响应已隐藏；未自动重试。')
            if kind == 'response.output_item.added' and (event.get('item') or {}).get('type') == 'function_call':
                item, index = event['item'], event['output_index']
                if not isinstance(item.get('call_id'), str) or not isinstance(item.get('name'), str):
                    raise ProviderError('protocol', '接口工具调用格式无效。')
                tools[index] = len(tools); args_seen[index] = False
                yield _chunk({'tool_calls': [{'index': tools[index], 'id': item['call_id'], 'type': 'function',
                                              'function': {'name': item['name'], 'arguments': ''}}]})
            elif kind == 'response.output_text.delta' and isinstance(event.get('delta'), str):
                yield _chunk({'content': event['delta']})
            elif kind in ('response.reasoning_summary_text.delta', 'response.reasoning_text.delta') \
                    and isinstance(event.get('delta'), str):
                yield _chunk({'reasoning_content': event['delta']})
            elif kind == 'response.function_call_arguments.delta':
                index = event.get('output_index')
                if index not in tools or not isinstance(event.get('delta'), str):
                    raise ProviderError('protocol', '接口工具参数流格式无效。')
                if event['delta']:
                    args_seen[index] = True
                    yield _chunk({'tool_calls': [{'index': tools[index], 'function': {'arguments': event['delta']}}]})
            elif kind == 'response.function_call_arguments.done':
                index = event.get('output_index')
                if index in tools and not args_seen[index]:
                    args_seen[index] = True
                    arguments = event.get('arguments') if isinstance(event.get('arguments'), str) else ''
                    yield _chunk({'tool_calls': [{'index': tools[index], 'function': {'arguments': arguments or '{}'}}]})
            elif kind in ('response.completed', 'response.incomplete'):
                response = event.get('response') or {}
                yield _chunk(finish=self._finish(response, bool(tools)), usage=self._usage(response.get('usage')))
                return
        raise ProviderError('protocol', '接口在流完成前断开；未自动重试。')
