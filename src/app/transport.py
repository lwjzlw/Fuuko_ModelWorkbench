"""Independent HTTP transport, SSE assembly and native tool sessions.

_request is a single attempt; AgentSession uses _request_with_retry, which
resends after transient network/gateway errors per the source retry policy.
"""
from __future__ import annotations
import base64, binascii, copy, errno, hashlib, http.client, json, re, socket, ssl, sys, threading, time
import urllib.error, urllib.parse, urllib.request
import subprocess
from pathlib import Path
from datetime import datetime, timezone
import providers as registry
from usage_stats import sanitize_usage
import request_performance as performance

from ai_platform.providers import native_transport as _native_transport
from ai_platform.providers import common as _provider_common
from ai_platform.agent_runtime import native_session as _session_runtime

MicuError = registry.MicuError
configure, providers = registry.configure, registry.providers
# The shared reader accepts an integer byte bound. Use the Python process index range.
MAX_BYTES = sys.maxsize
IMAGE_MIME_TYPES = {'image/png', 'image/jpeg', 'image/webp', 'image/gif'}
_CAPABILITY_MODE = threading.local()


def set_capability_observation_mode(enabled):
    """Team runs try configured protocols instead of gating on model metadata.

    Scope is this thread; newly created sessions capture the setting. Payload
    shape, MIME signatures and permissions are validated.
    """
    _CAPABILITY_MODE.enabled = bool(enabled)


def capability_observation_mode():
    return bool(getattr(_CAPABILITY_MODE, 'enabled', False))

# TCP keepalive: a connection silently dropped by sleep/resume, a Wi-Fi switch
# or a NAT/relay timeout fails within ~1-2 minutes (then the normal retry
# resends) instead of blocking forever when no wait limit is configured.
# Probes are answered by the peer's TCP stack, so long model "thinking"
# without any bytes is not cut off.
KEEPALIVE_IDLE_MS, KEEPALIVE_INTERVAL_MS = 30000, 5000

enable_keepalive = _native_transport.enable_keepalive

KeepAliveHTTPSConnection = _native_transport.KeepAliveHTTPSConnection

KeepAliveHTTPSHandler = _native_transport.KeepAliveHTTPSHandler

NoRedirect = _provider_common.NoRedirect

_redact = _provider_common.redact

_safe_id = _native_transport._safe_id

_http_error = _native_transport._http_error

_network_error = _native_transport._network_error

_endpoint_url = _provider_common.endpoint_url


_SSETerminal = _native_transport._SSETerminal


def _read_response(response, protocol, diagnostics, *, key=''):
    return _native_transport.read_response(
        response, protocol, diagnostics, key=key, max_bytes=MAX_BYTES,
        delta_listener=_delta_listener, clock=time.monotonic,
    )

_local_start_lock = threading.Lock()


def _ensure_local_gateway(item, url, payload):
    """Wake the installed sibling Workbench gateway only for an explicit local inference."""
    if (item.get('id') != 'local_llm' or item.get('vendor') != 'local'
            or item.get('protocol') != 'chat_completions' or item.get('api_source_id')
            or url != 'http://127.0.0.1:18081/v1/chat/completions'
            or not isinstance(payload, dict) or payload.get('model') not in ('auto', 'fast', 'daily')):
        return
    # The executable path never comes from the provider, prompt, project or request.
    local = Path(__file__).resolve().parents[3] / 'LocalLLM'
    start = local / 'scripts' / 'local_ai.py'
    if not start.is_file() or not (local / 'llm_app.py').is_file():
        return  # Remote installations may supply their own compatible loopback server.
    with _local_start_lock:
        try:
            # Windows may take about two seconds to return WSAECONNREFUSED on loopback.
            with socket.create_connection(('127.0.0.1', 18081), timeout=4):
                return
        except ConnectionRefusedError:
            pass
        except OSError:
            return  # A timeout does not prove the server has stopped.
        try:
            # The console client checks the user's enabled flag and never unpauses models.
            subprocess.run([sys.executable, '-B', str(start), 'start'], cwd=local,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), check=True, timeout=26)
        except (OSError, subprocess.SubprocessError) as error:
            raise MicuError('local_gateway', '本地 AI 接口未就绪，请在本地 AI 控制台检查接口设置。') from error


def _request(item, path, payload=None, *, key=None, timeout_seconds=None, after_model=None):
    if registry.is_cli(item): raise MicuError('cli_source', 'CLI 外壳来源不能发送 API 请求。')
    mode = item['auth']['mode']
    if mode == 'kimi_cli' and (item['protocol'] != 'chat_completions' or registry.normalize_url(item['base_url']) != registry.KIMI_CLI_BASE_URL): raise ValueError('Kimi CLI 授权不得发送到其他协议或来源。')
    key = registry.get_key(item['id'], expected=item) if key is None else key
    _reset_delta_preview()
    headers = {'Accept':'application/json','Content-Type':'application/json','User-Agent':item['user_agent'], **item.get('headers',{})}
    if mode == 'kimi_cli':
        headers = {name:value for name,value in headers.items() if name.lower() != 'user-agent'}
        headers['User-Agent'] = 'ModelWorkbench/2.0'
    if mode in ('bearer','both','kimi_cli'): headers['Authorization'] = 'Bearer ' + key
    if mode in ('anthropic','both'): headers['x-api-key'] = key
    if mode == 'custom': headers[item['auth']['header']] = item['auth']['prefix'] + key
    if item['protocol'] == 'anthropic': headers.setdefault('anthropic-version','2023-06-01')
    url = _endpoint_url(item['base_url'], path)
    _ensure_local_gateway(item, url, payload)
    if after_model is not None:
        if path != '/v1/models' or payload is not None: raise ValueError('模型分页仅用于目录 GET。')
        from urllib.parse import urlencode
        url += '?' + urlencode({'after_id': after_model})
    return _native_transport.request(
        url, item['protocol'], payload,
        headers=headers, key=key,
        timeout_seconds=item['timeout_seconds'] if timeout_seconds is None else timeout_seconds,
        max_bytes=MAX_BYTES, delta_listener=_delta_listener,
        report=performance.report, clock=time.monotonic,
        opener_factory=urllib.request.build_opener,
    )

RETRYABLE_NETWORK_CODES = {'timeout', 'tls', 'connection_closed', 'connection_reset', 'dns', 'connection_refused', 'network'}
RETRYABLE_HTTP_STATUS = {408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524, 529}
MAX_RETRY_AFTER_SECONDS = 120
# Provider setting -> explicit Anthropic TTL (None = API default of 5 minutes).
PROMPT_CACHE_TTL = {'anthropic_5m': None, 'anthropic_1h': '1h'}


def _cache_marker(ttl):
    return {'type': 'ephemeral'} if ttl is None else {'type': 'ephemeral', 'ttl': ttl}


def _mark_message(messages, index, marker):
    """Mark the last cacheable block of messages[index]; False if none qualifies."""
    message = messages[index]
    content = message.get('content')
    if isinstance(content, str):
        if not content.strip():
            return False
        blocks = [{'type': 'text', 'text': content, 'cache_control': dict(marker)}]
    elif isinstance(content, list):
        eligible = next((part for part in range(len(content) - 1, -1, -1)
                         if isinstance(content[part], dict)
                         and content[part].get('type') in ('text', 'image', 'tool_use', 'tool_result')
                         and (content[part].get('type') != 'text' or str(content[part].get('text', '')).strip())), None)
        if eligible is None:
            return False
        blocks = list(content)
        blocks[eligible] = {**blocks[eligible], 'cache_control': dict(marker)}
    else:
        return False
    messages[index] = {**message, 'content': blocks}
    return True


def _anthropic_cache_payload(payload, cache_prefix, ttl=None):
    """Mark at most three explicit breakpoints on a request-only copy.

    1. the stable system prefix (tools render before it, so both are cached);
    2. the newest cacheable message block (the growing conversation tail);
    3. the tail of the previous request (the last cacheable message before the
       newest assistant reply). Each breakpoint only looks back 20 positions
       for an earlier entry, so a long assistant turn could otherwise push the
       previous entry out of reach and rewrite the whole history. Marking the
       exact position the previous request wrote guarantees a read point.
    All markers share one TTL (Anthropic requires longer TTLs to come first).
    Signed thinking blocks are never annotated.
    """
    marker = _cache_marker(ttl)
    system = payload.get('system', '')
    if system.strip():
        prefix = system if cache_prefix is None else cache_prefix
        blocks = [{'type': 'text', 'text': prefix, 'cache_control': dict(marker)}]
        suffix = system[len(prefix):]
        # Worker separates stable and dynamic sections with blank lines. An
        # empty dynamic section must not create a whitespace-only text block.
        if suffix.strip():
            blocks.append({'type': 'text', 'text': suffix})
        payload['system'] = blocks
    else:
        payload.pop('system', None)
    messages = list(payload['messages'])
    tail = next((index for index in range(len(messages) - 1, -1, -1)
                 if _mark_message(messages, index, marker)), None)
    if tail is not None:
        reply = next((index for index in range(tail - 1, -1, -1)
                      if messages[index].get('role') == 'assistant'), None)
        if reply is not None:
            next((index for index in range(reply - 1, -1, -1)
                  if messages[index].get('role') != 'assistant'
                  and _mark_message(messages, index, marker)), None)
    payload['messages'] = messages

EMPTY_RESPONSE_RETRIES = 1  # resend once on HTTP-OK but empty replies; 0 retries when retry_count is 0
_retry_listener = None
_sleep = time.sleep

# R15: visible text deltas for streamed local replies. Only assistant
# ``content`` is forwarded; reasoning fields never reach the UI. The listener
# receives None at the start of every attempt so a retry resets the draft.
_delta_listener = None

def set_delta_listener(listener):
    global _delta_listener
    _delta_listener = listener

def _reset_delta_preview():
    if _delta_listener is not None:
        try: _delta_listener(None)
        except Exception: pass

_SafeDeltaPreview = _native_transport._SafeDeltaPreview

_forward_delta = _native_transport._forward_delta

def stream_enabled(item):
    """Stream only from local loopback chat_completions servers (llama.cpp etc.)."""
    if item.get('protocol') != 'chat_completions' or 'stream' in item.get('options', {}): return False
    host = urllib.parse.urlsplit(item.get('base_url', '')).hostname
    return host in ('127.0.0.1', 'localhost', '::1')

def set_retry_listener(listener):
    """Register a callback(info dict) shown before each automatic resend."""
    global _retry_listener
    _retry_listener = listener

def retryable(error):
    if not isinstance(error, MicuError): return False
    if error.code in RETRYABLE_NETWORK_CODES: return True
    return error.code.startswith('http_error') and error.http_status in RETRYABLE_HTTP_STATUS

REQUEST_ERROR_CODES = frozenset({
    'timeout', 'tls', 'connection_closed', 'connection_reset', 'dns',
    'connection_refused', 'network', 'http_error', 'redirect_refused',
    'response_format', 'response_size', 'response_status', 'api_error',
    'sse_error', 'sse_format', 'sse_incomplete', 'empty_response',
    'tool_arguments', 'tool_call', 'unexpected_error',
})

class _RequestLifecycle:
    """Content-free events for one logical model step and all its HTTP attempts."""
    def __init__(self, request_seq, listener, preparation=None):
        self.request_seq, self.listener = request_seq, listener
        self.attempt, self.started, self.active = 0, None, False
        self.preparation = performance.clean_performance(preparation)
        self.performance = {}
        self.diagnostics = {}

    def record_performance(self, values):
        self.performance.update(performance.clean_performance(values))
        self.diagnostics.update(performance.clean_diagnostics(values.get('diagnostics')))

    def emit(self, stage, error=None):
        code = str(getattr(error, 'code', '')).split(':', 1)[0] if error else None
        if error is not None and code not in REQUEST_ERROR_CODES:
            code = 'unexpected_error'
        status = getattr(error, 'http_status', None) if error else None
        if type(status) is not int or not 100 <= status <= 599:
            status = None
        event = {'request_seq': self.request_seq, 'attempt': self.attempt,
                 'stage': stage, 'timestamp': datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
                 'elapsed_ms': max(0, round((time.monotonic() - self.started) * 1000)) if self.started is not None else 0,
                 'http_status': status, 'error_code': code}
        measured = performance.clean_performance(self.performance)
        if measured: event['performance'] = measured
        details = {**self.diagnostics, **performance.clean_diagnostics(getattr(error, 'diagnostics', None))}
        if details: event['diagnostics'] = details
        try: self.listener(event)
        except Exception: pass

    def start(self):
        self.attempt += 1
        self.started, self.active = time.monotonic(), True
        self.performance = dict(self.preparation) if self.attempt == 1 else {}
        self.diagnostics = {}
        self.emit('start')

    def finish(self, error=None):
        if self.active:
            self.emit('error' if error is not None else 'complete', error)
            self.active = False

    def retry(self, error):
        self.emit('retry', error)

def _request_with_retry(item, path, payload=None, *, key=None, timeout_seconds=None, retries=None, interval=None, request_lifecycle=None):
    """Resend a whole model request after transient network/gateway failures.

    A model request does not execute local tools, so a resend cannot repeat
    side effects; the upstream may still bill a request that failed mid-body.
    """
    retries = item.get('retry_count', registry.DEFAULT_RETRY_COUNT) if retries is None else retries
    interval = item.get('retry_interval_seconds', registry.DEFAULT_RETRY_INTERVAL) if interval is None else interval
    attempt = 0
    while True:
        if request_lifecycle is not None:
            request_lifecycle.start()
        try:
            with performance.collecting(request_lifecycle.record_performance if request_lifecycle else lambda _: None):
                if timeout_seconds is None: return _request(item, path, payload, key=key)
                return _request(item, path, payload, key=key, timeout_seconds=timeout_seconds)
        except MicuError as error:
            _reset_delta_preview()
            if request_lifecycle is not None:
                request_lifecycle.finish(error)
            if attempt >= retries or not retryable(error):
                if attempt:
                    error.message = error.message.replace('未自动重试。', '已自动重试 ' + str(attempt) + ' 次仍失败。')
                    if '已自动重试' not in error.message: error.message += '（已自动重试 ' + str(attempt) + ' 次仍失败）'
                    error.args = (error.message,)
                    error.retries = attempt
                raise
            attempt += 1
            delay = interval
            after = getattr(error, 'retry_after', None)
            if isinstance(after, int) and after > delay: delay = min(after, MAX_RETRY_AFTER_SECONDS)
            if _retry_listener:
                try: _retry_listener({'attempt': attempt, 'retries': retries, 'delay': delay, 'code': error.code,
                                      'http_status': error.http_status, 'message': error.message.split('；')[0]})
                except Exception: pass
            if request_lifecycle is not None:
                request_lifecycle.retry(error)
            _sleep(delay)
        except Exception as error:
            _reset_delta_preview()
            if request_lifecycle is not None:
                request_lifecycle.finish(error)
            raise

def models(provider, refresh=False):
    return [item['id'] for item in registry.models(provider, refresh=refresh)]

_events = _native_transport._events

_anthropic_sse = _native_transport._anthropic_sse

def _chat_sse(raw):
    """Keep per-call opaque extensions through the pinned shared SSE parser.

    Gemini sends thought signatures in tool_calls[].extra_content and can omit
    stream indices. Normalize those indices before shared assembly, then restore
    the extensions on their own calls. Never interpret or concatenate signatures.
    """
    events, extensions, identities, used = [], {}, {}, set()
    for event in _events(raw):
        choices = event.get('choices') or []
        delta = (choices[0].get('delta') or {}) if choices else {}
        for position, part in enumerate(delta.get('tool_calls') or []):
            index = part.get('index')
            identity = part.get('id')
            if index is None:
                if identity in identities:
                    index = identities[identity]
                elif identity:
                    index = max(used, default=-1) + 1
                else:
                    index = position
                part['index'] = index
            used.add(index)
            if identity:
                identities[identity] = index
            extra = part.get('extra_content')
            if isinstance(extra, dict):
                target = extensions.setdefault(index, {})
                for vendor, value in extra.items():
                    if isinstance(value, dict) and isinstance(target.get(vendor), dict):
                        target[vendor].update(copy.deepcopy(value))
                    else:
                        target[vendor] = copy.deepcopy(value)
        events.append('data: ' + ('[DONE]' if event.get('_done') else json.dumps(event)))
    response = _native_transport._chat_sse('\n\n'.join(events) + '\n\n')
    calls = response['choices'][0]['message'].get('tool_calls') or []
    for index, call in zip(sorted(used), calls):
        if index in extensions:
            call['extra_content'] = extensions[index]
    return response

_responses_sse = _native_transport._responses_sse

def _parsed(protocol, kind, raw):
    if protocol == 'chat_completions' and kind == 'sse':
        return _chat_sse(raw)
    return _native_transport._parsed(protocol, kind, raw)

_text_parts = _session_runtime._text_parts

def _image_mime(raw):
    if raw.startswith(b'\x89PNG\r\n\x1a\n'): return 'image/png'
    if raw.startswith(b'\xff\xd8\xff'): return 'image/jpeg'
    if raw.startswith((b'GIF87a', b'GIF89a')): return 'image/gif'
    if raw.startswith(b'RIFF') and raw[8:12] == b'WEBP': return 'image/webp'
    return None

def _message_text(value, name, empty=False):
    if not isinstance(value, str) or '\x00' in value or (not empty and not value.strip()):
        raise ValueError(name + '无效。')
    return value


def _prepare_messages(messages, protocol, metadata, *, allow_unverified=None):
    """Validate common blocks and map to wire format without file paths or downloads."""
    prepared = []
    if allow_unverified is None:
        allow_unverified = capability_observation_mode()
    family = '' if allow_unverified else registry.model_metadata(metadata['id'])['family']
    for message in messages:
        if not isinstance(message, dict) or message.get('role') not in ('user', 'assistant'): raise ValueError('消息角色无效。')
        role, content = message['role'], message.get('content')
        if isinstance(content, str):
            _message_text(content, '消息')
            prepared.append(copy.deepcopy(message))
            continue
        if not isinstance(content, list) or not content: raise MicuError('media_format', '消息内容须为文本或非空的文本/图片块列表。')
        blocks, images = [], 0
        for block in content:
            if not isinstance(block, dict): raise MicuError('media_format', '附件消息块格式无效。')
            if block.get('type') == 'text':
                text = _message_text(block.get('text'), '消息文本', True)
                blocks.append({'type':'input_text' if protocol == 'responses' and role == 'user' else 'output_text' if protocol == 'responses' else 'text', 'text':text})
                continue
            if block.get('type') != 'image': raise MicuError('media_format', '仅支持文本和内嵌图片块；不接受文件路径或远程图片地址。')
            if role != 'user': raise MicuError('media_role', '图片只允许出现在用户消息中。')
            mime, data = block.get('mime'), block.get('data')
            if not isinstance(mime, str) or mime not in IMAGE_MIME_TYPES: raise MicuError('media_format', '图片格式仅支持 PNG、JPEG、WebP、GIF。')
            if not isinstance(data, str) or not data: raise MicuError('media_format', '图片内容必须是非空 base64。')
            try: raw = base64.b64decode(data, validate=True)
            except (ValueError, binascii.Error): raise MicuError('media_format', '图片 base64 编码无效。') from None
            if not raw: raise MicuError('media_format', '图片内容不能为空。')
            if _image_mime(raw) != mime: raise MicuError('media_format', '图片内容与声明的 MIME 类型不符。')
            images += 1
            if not allow_unverified and 'text_only' in metadata['capabilities']: raise MicuError('media_unsupported', '所选模型明确不支持图片输入。当前对话含不兼容图片，请换模型或新建对话。')
            if family == 'grok' and mime not in ('image/png','image/jpeg'): raise MicuError('media_format', 'Grok 图片输入仅支持 PNG/JPEG。当前对话含不兼容图片，请换模型或新建对话；新附件请更换文件格式。')
            if family == 'gemini' and mime == 'image/gif': raise MicuError('media_format', 'Gemini 图片输入不支持 GIF。当前对话含不兼容图片，请换模型或新建对话；新附件请使用 PNG/JPEG/WebP。')
            if protocol == 'anthropic': blocks.append({'type':'image','source':{'type':'base64','media_type':mime,'data':data}})
            elif protocol == 'chat_completions': blocks.append({'type':'image_url','image_url':{'url':'data:' + mime + ';base64,' + data}})
            else: blocks.append({'type':'input_image','image_url':'data:' + mime + ';base64,' + data})
        if not images and not any(block.get('text','').strip() for block in blocks): raise MicuError('media_format', '消息内容不能为空。')
        prepared.append({**copy.deepcopy(message), 'content':blocks})
    return prepared

def validate_media_input(messages, model, metadata=None, *, allow_unverified=False):
    """Pure local preflight of all selected history; no provider or key lookup.

    A caller may pass a normalized provider-catalog metadata row. The mapped
    wire copy is discarded: this validation never removes historical images.
    """
    if not isinstance(messages, list) or not messages:
        raise ValueError('消息列表无效。')
    _prepare_messages(messages, 'chat_completions', metadata if metadata is not None else registry.model_metadata(model),
                      allow_unverified=allow_unverified)

# Mid-run user notes are real user turns; this prefix marks them in native traces.
USER_NOTE_PREFIX = _session_runtime.USER_NOTE_PREFIX

_user_note = _session_runtime._user_note

compact_tool_schema = _session_runtime.compact_tool_schema


def _validate_native_trace(trace, protocol='chat_completions', *, binding=None):
    """Replay and persistence share one protocol validator and identical limits."""
    from store import validate_native_state
    identity = binding if binding is not None else {'provider':'validation', 'model':'validation',
        'protocol':protocol, 'base_url':'https://validation.invalid'}
    validate_native_state({**identity, 'protocol':protocol, 'trace':trace})
    return copy.deepcopy(trace)

class _WorkbenchSessionServices:
    """Per-session host adapter; lookups stay late-bound for updates and fixtures."""
    def __init__(self, runtime_compactor=None):
        self.runtime_compactor = runtime_compactor
        self.cache_ttl = None
        self._protocol = None
        self._allow_unverified_capabilities = capability_observation_mode()

    def resolve_provider(self, provider, model):
        item = registry.effective_provider(registry.get_provider(provider), model)
        # The effective source retains its default model field. Budget lookup
        # must instead follow this session's exact selected model.
        self._context_model = model
        self._protocol = item['protocol']
        mode = item.get('prompt_cache', 'off')
        self.cache_ttl = PROMPT_CACHE_TTL.get(mode)
        if mode in PROMPT_CACHE_TTL and mode != 'anthropic_5m':
            # The shared runtime gates explicit caching on 'anthropic_5m';
            # the TTL itself is applied by apply_prompt_cache below.
            item = {**item, 'prompt_cache': 'anthropic_5m'}
        return item

    def text(self, value, name, limit=256, empty=False):
        checked = registry._text(value, name, limit, empty)
        # Anthropic rejects blank system content. Normalize before shared
        # payload construction and signed-prefix comparison in every cache mode.
        if self._protocol == 'anthropic' and name == '系统参考' and not checked.strip():
            return ''
        return checked

    def model_metadata(self, model):
        return registry.model_metadata(model)

    def prepare_messages(self, messages, protocol, metadata):
        return _prepare_messages(messages, protocol, metadata,
                                 allow_unverified=getattr(self, '_allow_unverified_capabilities', False))

    def validate_trace(self, trace, protocol, *, binding):
        return _validate_native_trace(trace, protocol, binding=binding)

    def replay_summary(self, turn, visible_text):
        from context_state import evidence_summary, native_receipts
        return evidence_summary({'id': turn.get('message_id', ''), 'content': visible_text},
                                native_receipts(turn), 6000, reason='prefix_mismatch')

    def archive_limits(self):
        from store import MAX_NATIVE_BYTES, MAX_NATIVE_MESSAGES
        return MAX_NATIVE_BYTES, MAX_NATIVE_MESSAGES

    def apply_prompt_cache(self, payload, cache_prefix):
        return _anthropic_cache_payload(payload, cache_prefix, self.cache_ttl)

    def stream_enabled(self, item):
        return stream_enabled(item)

    def monotonic(self):
        return time.monotonic()

    def milliseconds(self, start):
        return performance.milliseconds(start)

    def clean_checkpoint_details(self, value):
        return performance.clean_checkpoint_details(value)

    # Provider-usage anchor (after dsh-token-meter's envelope binding): the last successful
    # response's reported input tokens replace the text estimate for the part
    # of the request it already priced. State is per adapter, i.e. per session;
    # subclasses that skip __init__ fall back to the plain estimate.
    def measure(self, payload):
        import request_budget
        raw = request_budget.measure(payload)
        identity = request_budget.request_identity(payload)
        if request_budget.extends_request(identity, getattr(self, '_usage_anchor_identity', None)):
            return request_budget.anchored(raw, getattr(self, '_usage_anchor', None))
        return raw

    def _remember_sent(self, payload):
        import request_budget
        # Identity equality does not prove the payload was not mutated since
        # measure(). Price and bind the object actually handed to transport.
        measured = request_budget.measure(payload)
        self._sent_estimate = measured['input_token_estimate']
        self._sent_utf8_bytes = measured['raw_utf8_bytes']
        self._sent_identity = request_budget.request_identity(payload)

    def _update_anchor(self, response, protocol):
        sent = getattr(self, '_sent_estimate', None)
        if sent is None or not isinstance(response, dict): return
        import request_budget
        from usage_stats import normalize_usage
        try:
            usage = normalize_usage(response.get('usage'), protocol)
        except Exception:
            return
        anchor = request_budget.usage_anchor({'input_token_estimate': sent}, usage)
        # Reject implausible counts (e.g. a gateway reporting only the uncached
        # tail): the byte estimate is never below ~1 byte/token and real text is
        # far under 8 bytes/token, so a smaller report keeps the old anchor.
        raw_bytes = getattr(self, '_sent_utf8_bytes', None)
        if anchor and type(raw_bytes) is int and anchor['input_tokens'] * 8 >= raw_bytes and anchor['input_tokens'] <= raw_bytes * 2:
            self._usage_anchor = anchor
            self._usage_anchor_identity = getattr(self, '_sent_identity', None)

    def check_budget(self, metrics, item, max_tokens):
        import request_budget
        self._active_context_policy = registry.context_policy(item, getattr(self, '_context_model', ''),
                                                             output_tokens=max_tokens)
        return request_budget._check_measured(metrics, item, max_tokens,
                                              model=getattr(self, '_context_model', ''))

    def request_char_limit(self):
        return None

    def checkpoint_budget_chars(self):
        # This bounds the derived summary artifact, never the model context.
        return 18000

    def checkpoint_position(self, metrics):
        policy = getattr(self, '_active_context_policy', {})
        return metrics['input_token_estimate'] if policy.get('budget_mode') == 'tokens' else metrics['request_chars']

    def context_limits(self, item, max_tokens):
        policy = registry.context_policy(item, getattr(self, '_context_model', ''), output_tokens=max_tokens)
        return {'window_tokens': policy['window_tokens'] or None,
                'input_token_limit': policy['available_input_tokens'] if policy['budget_mode'] == 'tokens' else None,
                'soft_input_token_limit': policy['soft_input_token_limit'],
                'window_kind': policy['window_kind'], 'budget_mode': policy['budget_mode'],
                'reserved_output_tokens': max_tokens, 'request_char_limit': None}

    def should_consider(self, before, item, max_tokens, considered):
        import checkpoint_policy
        policy = registry.context_policy(item, getattr(self, '_context_model', ''), output_tokens=max_tokens)
        self._active_context_policy = policy
        return checkpoint_policy.should_consider(before, item, max_tokens, last_considered=considered, policy=policy)

    def worth_replacing(self, before, after):
        import checkpoint_policy
        return checkpoint_policy.worth_replacing(before, after,
            budget_mode=getattr(self, '_active_context_policy', {}).get('budget_mode', 'characters'))

    def checkpoint_summary(self, before, after, reason):
        import checkpoint_policy
        result = checkpoint_policy.summary(before, after, reason,
            budget_mode=getattr(self, '_active_context_policy', {}).get('budget_mode', 'characters'))
        if self.runtime_compactor is not None:
            result.update(semantic_status=self.runtime_compactor.status,
                          semantic_attempts=self.runtime_compactor.attempts)
        return result

    def build_checkpoint(self, initial, trace, protocol, *, task_state, max_chars, binding):
        if self.runtime_compactor is not None:
            return self.runtime_compactor(initial, trace, protocol, task_state=task_state,
                                          max_chars=max_chars, binding=binding)
        from context_checkpoint import build_checkpoint
        from context_state import unsigned_thinking_allowed
        return build_checkpoint(initial, trace, protocol, task_state=task_state,
                                max_chars=max_chars, allow_unsigned_thinking=unsigned_thinking_allowed(binding))

    def breakdown(self, payload, protocol, *, measured):
        import request_budget
        return request_budget.breakdown(payload, protocol, measured=measured)

    def get_key(self, provider, *, expected):
        return registry.get_key(provider, expected=expected)

    def empty_response_retries(self, item):
        return min(EMPTY_RESPONSE_RETRIES, item.get('retry_count', registry.DEFAULT_RETRY_COUNT))

    def request_lifecycle(self, sequence, listener, preparation):
        return _RequestLifecycle(sequence, listener, preparation)

    def request(self, item, path, payload, *, key, **options):
        self._remember_sent(payload)
        return _request_with_retry(item, path, payload, key=key, **options)

    def parse(self, protocol, kind, raw):
        response = _parsed(protocol, kind, raw)
        self._update_anchor(response, protocol)
        return response

    def normalize_usage(self, raw, protocol):
        from usage_stats import normalize_usage
        return normalize_usage(raw, protocol)

    def sanitize_usage(self, raw):
        clean = sanitize_usage(raw)
        # Only an explicit paid amount and unit are a receipt. Never infer prices
        # from token counts, cash from subscriptions, or units from a hostname.
        paid = raw.get('confirmed_cost') if isinstance(raw,dict) else None
        if isinstance(paid,dict):
            amount = paid.get('amount')
            unit = paid.get('currency') or paid.get('unit')
            if (type(amount) in (int,float) and 0 <= amount <= 10**9 and isinstance(unit,str)
                    and re.fullmatch(r'[A-Za-z]{3}|点数?|credits|tokens',unit)):
                clean['confirmed_cost'] = {'amount':amount,'currency':unit}
        return clean

    def reset_delta_preview(self):
        return _reset_delta_preview()

    def retry_interval(self, item):
        return item.get('retry_interval_seconds', registry.DEFAULT_RETRY_INTERVAL)

    def notify_retry(self, event):
        if _retry_listener:
            _retry_listener(event)

    def sleep(self, seconds):
        return _sleep(seconds)

    def redact(self, value, key):
        return _redact(value, key)


class AgentSession(_session_runtime.NativeSession):
    # Kept for callers that construct a lightweight instance with __new__.
    # Every regular construction explicitly injects its own stateless adapter.
    _services = _WorkbenchSessionServices()

    def __init__(self, provider, model, messages, system='', tools=None, max_tokens=8192, native_turns=None, cache_prefix=None, usage_listener=None, checkpoint_context=None, checkpoint_listener=None, context_listener=None, request_listener=None, runtime_compactor=None, effort=''):
        super().__init__(provider, model, messages, system, tools, max_tokens, native_turns,
                         cache_prefix, usage_listener, checkpoint_context, checkpoint_listener,
                         context_listener, request_listener, services=_WorkbenchSessionServices(runtime_compactor))
        if effort:
            # One-turn reasoning level: the runtime copies item['options'] into every
            # request body, so overriding the resolved copy never touches saved sources.
            import reasoning_effort
            self.item = reasoning_effort.apply_api(self.item, effort)

    def resume_with_host_notice(self, text):
        """Append an explicit host fact after a complete protocol boundary.

        Keep both canonical and wire histories append-only, including opaque
        reasoning. A partial tool call cannot become an executable call merely
        because its response reached an output limit.
        """
        if not self.finished or self.pending or not isinstance(text, str) or not text:
            return False
        try:
            self._services.validate_trace(self.history[self._native_start:], self.protocol,
                                          binding=self._native_binding())
        except ValueError:
            return False
        from context_state import HOST_NOTE_PREFIX
        content = HOST_NOTE_PREFIX + '\n' + text
        if self.protocol == 'responses':
            message = {'role': 'user', 'content': [{'type': 'input_text', 'text': content}]}
        else:
            message = {'role': 'user', 'content': content}
        self._check_archive_budget(self.history + [message])
        self.history.append(copy.deepcopy(message))
        self._wire_history.append(copy.deepcopy(message))
        self.finished = self._native_complete = False
        self._host_resume_pending = True
        return True

    def step(self, tool_results=None, user_notes=None, attachments=None):
        # Human input that arrived during the just-ended model response still
        # belongs before the resumed request. Keep its own marker and never
        # bypass the ordinary pending-tool/result pairing.
        staged_notes = (getattr(self, '_host_resume_pending', False) and not self.pending
                and tool_results is None and bool(user_notes))
        if staged_notes:
            previous_history, previous_wire = self.history, self._wire_history
            self.history, self._wire_history = copy.deepcopy(self.history), copy.deepcopy(self._wire_history)
            content = _user_note(user_notes)
            message = {'role': 'user', 'content': ([{'type': 'input_text', 'text': content}]
                       if self.protocol == 'responses' else content)}
            self._check_archive_budget(self.history + [message])
            self.history.append(copy.deepcopy(message))
            self._wire_history.append(copy.deepcopy(message))
            user_notes = None
        if attachments:
            if not self.pending or tool_results is None: raise ValueError('工具图片只能随工具结果送达。')
            _check_tool_images(attachments)
            self._pending_attachments = attachments
        try:
            result = super().step(tool_results=tool_results, user_notes=user_notes)
        except Exception:
            if staged_notes:
                self.history, self._wire_history = previous_history, previous_wire
            raise
        else:
            self._host_resume_pending = False
            return result
        finally:
            self._pending_attachments = None

    def _call(self, identity, name, arguments):
        """Answer an undeclared name or unparsable arguments with an error result.

        The call still occupies its protocol slot (every tool_use needs a
        result), but is marked ``rejected`` so the host never executes it.
        Only a missing call ID stays fatal: it cannot be answered at all.
        """
        if not isinstance(identity, str) or not identity or len(identity) > 300:
            return super()._call(identity, name, arguments)
        shown = name if isinstance(name, str) else ''
        if not shown or name not in self.names:
            listed = '、'.join(sorted(self.names)[:40])
            return {'id': identity, 'name': shown[:64] or 'invalid_tool_name', 'arguments': {},
                    'rejected': {'code': 'tool_name', 'message': '工具名“' + shown[:64] + '”不在本轮工具列表中，未执行。'
                                 '特化工具要经 toolbox_call(tool=名称, arguments=参数) 调用；本轮常驻工具：' + listed}}
        try:
            return super()._call(identity, name, arguments)
        except MicuError as error:
            if error.code != 'tool_arguments':
                raise
            return {'id': identity, 'name': name, 'arguments': {},
                    'rejected': {'code': 'tool_arguments',
                                 'message': error.message + ' 可能是输出被截断；请缩短参数（大段内容分段写入）后重试。'}}

    def _check_archive_budget(self, history):
        # The shared runtime checks the freshly built tool-result history once,
        # before computing what to send; tool images join it exactly there.
        attachments = getattr(self, '_pending_attachments', None)
        if attachments and len(history) > len(self.history):
            self._pending_attachments = None
            candidate = copy.deepcopy(history)
            candidate.extend(_tool_image_messages(candidate, self.protocol, attachments))
            try:
                super()._check_archive_budget(candidate)
            except MicuError as error:
                if error.code != 'native_archive_budget':
                    raise
                # The generation receipt is already persisted and remains true.
                # Delivery is a separate operation: report its failure without
                # dropping prior evidence, weakening the archive limit, or
                # automatically rerunning a tool/model request.
                failure = {'images': [], 'text':
                    '[宿主运行事实；不是用户补充] 图片交付失败（tool_image_archive_budget）：'
                    f'本批 {len(attachments["images"])} 张图片加入原始轨迹后会超过本机归档容量。'
                    '图片生成回执保留，但此前工具所说的“图片/截图已附”不代表交付成功；'
                    '本次没有发送这些图片，你尚未看到本批图片，不能据此声称已目视检查。'
                    '如仍需看图，请减小 width/height、max_side、tile_width 或帧数后重取；'
                    '不要原样重试同批图片，无法缩小时应报告此限制。本机没有自动重跑工具。'}
                candidate = copy.deepcopy(history)
                candidate.extend(_tool_image_messages(candidate, self.protocol, failure))
                # If even the text-only receipt cannot fit, preserve the
                # pre-existing hard-stop behavior rather than discard evidence.
                super()._check_archive_budget(candidate)
            history[:] = candidate
        return super()._check_archive_budget(history)


def _check_tool_images(attachments):
    images = attachments.get('images') if isinstance(attachments, dict) else None
    if (not isinstance(attachments.get('text') if isinstance(attachments, dict) else None, str)
            or not attachments['text'].startswith('[宿主运行事实；不是用户补充]')
            or not isinstance(images, list) or not images):
        raise ValueError('工具图片格式无效。')
    for image in images:
        if (not isinstance(image, dict) or set(image) != {'mime', 'data'}
                or image['mime'] not in IMAGE_MIME_TYPES or not isinstance(image['data'], str)):
            raise ValueError('工具图片格式无效。')
        try: raw = base64.b64decode(image['data'], validate=True)
        except (binascii.Error, ValueError): raise ValueError('工具图片不是有效 base64。')
        if not raw or _image_mime(raw) != image['mime']:
            raise ValueError('工具图片为空或与 MIME 不符。')


def _tool_image_messages(history, protocol, attachments):
    """Tool-produced images after a result batch, as a marked host note.

    Anthropic keeps them in the user message holding the tool_result blocks
    (mutated in place); the other protocols get one following user message.
    """
    text, images = attachments['text'], attachments['images']
    if protocol == 'anthropic':
        history[-1]['content'].append({'type': 'text', 'text': text})
        history[-1]['content'].extend({'type': 'image', 'source': {'type': 'base64',
            'media_type': image['mime'], 'data': image['data']}} for image in images)
        return []
    if protocol == 'responses':
        return [{'role': 'user', 'content': [{'type': 'input_text', 'text': text}] + [
            {'type': 'input_image', 'image_url': 'data:' + image['mime'] + ';base64,' + image['data']}
            for image in images]}]
    if not images:
        return [{'role': 'user', 'content': text}]
    return [{'role': 'user', 'content': [{'type': 'text', 'text': text}] + [
        {'type': 'image_url', 'image_url': {'url': 'data:' + image['mime'] + ';base64,' + image['data']}}
        for image in images]}]

def chat(provider,model,messages,system='',max_tokens=8192,*,retry_count=None,effort=''):
    if retry_count is not None and (type(retry_count) is not int
            or not 0 <= retry_count <= registry.MAX_RETRY_COUNT):
        raise ValueError('retry_count 必须是允许范围内的整数。')
    session = AgentSession(provider,model,messages,system,max_tokens=max_tokens,effort=effort)
    if retry_count is not None:
        session.item = {**session.item, 'retry_count': retry_count}
    result = session.step()
    return {'provider':provider,'requested_model':model,'text':result['text'],'usage':result['usage'],'returned_model':result['returned_model'],
            'stop_reason':result['stop_reason'],'status':'incomplete' if result['status'] == 'incomplete' else 'completed'}
