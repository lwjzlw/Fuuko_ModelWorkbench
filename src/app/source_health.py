"""Health marks for API sources/models: recent success vs upstream problems.

Pure logic + JSON persistence. A newer outcome always overrides an older one,
so a fresh success clears a previous upstream-problem mark.

Written by Qoder (Qwen4-Max) from work/20261206-loop-fix/qoder-spec.md and
reviewed in the host session (2026-12-06). The server records one event per
finished turn (origin actual_use) and per connection test (origin probe);
GET /api/source-health returns summary() for the model picker.
"""

import copy
import json
import os
import re
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

FILE_NAME = 'source_health.json'
HEALTHY_HOURS = 24
PROBLEM_DAYS = 7
MAX_PROVIDERS = 500
MAX_MODELS_PER_PROVIDER = 1000
ERROR_TEXT_LIMIT = 200
KIND_LABELS = {'auth': '认证/权限', 'billing': '余额/额度', 'rate_limit': '限流',
               'model_unavailable': '模型不可用', 'upstream_error': '上游错误',
               'network': '网络/连接', 'timeout': '超时', 'bad_response': '响应异常'}

_LOCK = threading.Lock()
_CONTROL = re.compile(r'[\x00-\x1f\x7f-\x9f]')
_SECRET = re.compile(r'(?i)(bearer\s+)\S+|\b(sk|key|token)[-_][A-Za-z0-9_\-]{8,}')

_CONTEXT_TEXT = re.compile(r'(?i)context length|context_length|maximum context|too long|上下文超限|上下文过长')
_GENERIC_429_LABEL = re.compile(r'来源限速、额度或余额不足')
_BILLING_TEXT = re.compile(r'(?i)insufficient balance|insufficient_quota|insufficient quota|quota exceeded|'
                           r'exceeded your current quota|payment required|billing|余额不足|额度不足|欠费|额度已用完')
_MODEL_TEXT = re.compile(r'(?i)model not found|model_not_found|unsupported model|unsupported_model|'
                         r'no available channel|无可用渠道|模型不存在|不支持该模型|does not exist')
_TEXT_AUTH = re.compile(r'(?i)\b(401|403)\b|unauthori[sz]ed|forbidden|invalid api key|invalid_api_key|'
                        r'no permission|permission denied|无权|密钥被拒绝|认证失败')
_TEXT_RATE = re.compile(r'(?i)\b429\b|rate.?limit|too many requests|限流|请求过于频繁')
_TEXT_UPSTREAM = re.compile(r'(?i)\b(500|502|503|504|520|521|522|523|524|529)\b|overloaded|bad gateway|'
                            r'service unavailable|gateway timeout|上游错误|网关错误')
_TEXT_NETWORK = re.compile(r'(?i)ssl|tls|eof occurred|connection (reset|refused|closed|aborted)|getaddrinfo|'
                           r'name resolution|network is unreachable|连接在传输中被断开|网络错误')
_TEXT_TIMEOUT = re.compile(r'(?i)timed? ?out|timeout|超时|没有返回')

# Failures caused by this machine or by model behavior, not by the source.
_LOCAL_CODES = frozenset({'tool_call', 'tool_arguments', 'context_budget', 'native_archive_budget',
                          'readback_loop', 'readback_repeat', 'cancelled', 'validation', 'step_limit',
                          'tree_budget', 'task_timeout', 'local_failure'})
_NETWORK_CODES = frozenset({'tls', 'connection_closed', 'connection_reset', 'dns', 'connection_refused',
                            'network', 'redirect_refused'})
_BAD_RESPONSE_CODES = frozenset({'empty_response', 'sse_incomplete', 'sse_format', 'sse_error',
                                 'response_format', 'response_status', 'response_size', 'api_error'})


def classify(*, code='', http_status=None, reason='', text=''):
    """Map one failure to an upstream problem kind, or None when it is not a source issue."""
    base = str(code or '').split(':', 1)[0]
    text = str(text or '')
    if reason == 'context_length' or _CONTEXT_TEXT.search(text):
        return None
    if base in _LOCAL_CODES:
        return None
    billing_text = _GENERIC_429_LABEL.sub('', text)
    if http_status == 402 or _BILLING_TEXT.search(billing_text):
        return 'billing'
    if reason == 'unsupported_model' or http_status == 404 or _MODEL_TEXT.search(text):
        return 'model_unavailable'
    if http_status in (401, 403):
        return 'auth'
    if http_status == 429:
        return 'rate_limit'
    if isinstance(http_status, int) and 500 <= http_status <= 599:
        return 'upstream_error'
    if base in _NETWORK_CODES:
        return 'network'
    if base == 'timeout':
        return 'timeout'
    if base in _BAD_RESPONSE_CODES:
        return 'bad_response'
    if base == 'http_error' and http_status is None:
        return 'upstream_error'
    if http_status is not None:
        return None
    for kind, pattern in (('auth', _TEXT_AUTH), ('rate_limit', _TEXT_RATE),
                          ('upstream_error', _TEXT_UPSTREAM), ('network', _TEXT_NETWORK),
                          ('timeout', _TEXT_TIMEOUT)):
        if pattern.search(text):
            return kind
    return None


def _utc(now):
    if now is None:
        return datetime.now(timezone.utc)
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError('now 必须是带时区的 datetime。')
    return now.astimezone(timezone.utc)


def _parse_at(at):
    if at is None:
        return datetime.now(timezone.utc)
    if isinstance(at, str):
        at = datetime.fromisoformat(at)
    if not isinstance(at, datetime) or at.tzinfo is None or at.utcoffset() is None:
        raise ValueError('at 必须是带时区的 datetime 或 ISO 8601 字符串。')
    return at.astimezone(timezone.utc)


def _iso(moment):
    return moment.astimezone(timezone.utc).isoformat(timespec='seconds')


def _parse_ts(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed


def _clean_error(text):
    text = _SECRET.sub(lambda m: (m.group(1) or '') + '***', str(text or ''))
    return ' '.join(text.split())[:ERROR_TEXT_LIMIT]


def _clean_name(value, label):
    if not isinstance(value, str) or not value or len(value) > 256 or _CONTROL.search(value):
        raise ValueError(f'{label}无效。')
    return value


@contextmanager
def _catalog_file_lock(path):
    """Serialize read-modify-write across worker processes, not only threads."""
    lock_path = path.with_name(path.name + '.lock')
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open('a+b') as stream:
        locked = False
        try:
            if os.name == 'nt':
                import msvcrt
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            locked = True
            yield
        finally:
            if locked:
                stream.seek(0)
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _read_entries(path):
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    entries = data.get('entries') if isinstance(data, dict) else None
    if not isinstance(entries, dict):
        return {}
    clean = {}
    for provider, models in entries.items():
        if isinstance(provider, str) and isinstance(models, dict):
            rows = {model: row for model, row in models.items()
                    if isinstance(model, str) and isinstance(row, dict)}
            if rows:
                clean[provider] = rows
    return clean


def load(data_dir):
    """Deep copy of all stored entries; missing or corrupt files yield {}."""
    return copy.deepcopy(_read_entries(Path(data_dir) / FILE_NAME))


def _evict(entries):
    for models in entries.values():
        while len(models) > MAX_MODELS_PER_PROVIDER:
            oldest = min(models, key=lambda name: models[name].get('updated_at') or '')
            del models[oldest]
    while len(entries) > MAX_PROVIDERS:
        oldest = min(entries, key=lambda name: max(
            (row.get('updated_at') or '' for row in entries[name].values()), default=''))
        del entries[oldest]


def record(data_dir, provider, model, *, ok, origin, kind='', http_status=None, error='', at=None):
    """Store one probe or actual-use outcome; the newest event wins when reading status."""
    provider = _clean_name(provider, 'provider')
    model = _clean_name(model, 'model')
    if not isinstance(ok, bool):
        raise ValueError('ok 必须是布尔值。')
    if origin not in ('probe', 'actual_use'):
        raise ValueError('origin 无效。')
    if not ok and kind not in KIND_LABELS:
        raise ValueError('kind 无效。')
    moment = _parse_at(at)
    stamp = _iso(moment)
    status_code = http_status if isinstance(http_status, int) and 100 <= http_status <= 599 else None
    path = Path(data_dir) / FILE_NAME
    with _LOCK, _catalog_file_lock(path):
        entries = _read_entries(path)
        entry = entries.setdefault(provider, {}).setdefault(model, {})
        entry['updated_at'] = stamp
        if ok:
            entry['last_ok_at'] = stamp
            entry['last_ok_origin'] = origin
            entry['error_streak'] = 0
        else:
            entry['last_error_at'] = stamp
            entry['last_error_origin'] = origin
            entry['last_error_kind'] = kind
            entry['last_error_http_status'] = status_code
            entry['last_error'] = _clean_error(error)
            streak = entry.get('error_streak')
            entry['error_streak'] = (streak if isinstance(streak, int) else 0) + 1
        _evict(entries)
        temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
        try:
            temporary.write_text(json.dumps({'version': 1, 'entries': entries}, ensure_ascii=False, indent=1),
                                 encoding='utf-8')
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    return copy.deepcopy(entry)


def _latest_event(entry):
    ok_at = _parse_ts(entry.get('last_ok_at'))
    err_at = _parse_ts(entry.get('last_error_at'))
    if ok_at is None and err_at is None:
        return None
    if err_at is None or (ok_at is not None and ok_at >= err_at):
        return ok_at, True
    return err_at, False


def status(entry, *, now=None):
    """Health mark for one model entry; the newer of last ok/error wins, ties favor ok."""
    if not isinstance(entry, dict) or not entry:
        return {'state': 'unknown'}
    latest = _latest_event(entry)
    if latest is None:
        return {'state': 'unknown'}
    moment, is_ok = latest
    now = _utc(now)
    age = max(0, int((now - moment).total_seconds()))
    result = {'at': _iso(moment), 'age_seconds': age}
    if is_ok:
        result['origin'] = entry.get('last_ok_origin') or ''
        if age <= HEALTHY_HOURS * 3600:
            result.update(state='healthy', label='最近正常')
        else:
            result.update(state='stale', label='较久未用')
        return result
    result['origin'] = entry.get('last_error_origin') or ''
    kind = entry.get('last_error_kind') or ''
    error_text = entry.get('last_error') or ''
    if (kind == 'billing' and entry.get('last_error_http_status') == 429
            and _GENERIC_429_LABEL.search(error_text)
            and not _BILLING_TEXT.search(_GENERIC_429_LABEL.sub('', error_text))):
        kind = 'rate_limit'
    if age <= PROBLEM_DAYS * 86400:
        label = '上游异常 · ' + KIND_LABELS.get(kind, '上游错误')
        state = 'problem'
    else:
        label = '曾异常'
        state = 'stale'
    result.update(state=state, label=label, kind=kind,
                  http_status=entry.get('last_error_http_status'),
                  detail=entry.get('last_error') or '', streak=entry.get('error_streak') or 0)
    return result


def summary(data_dir, *, now=None):
    """Per-provider rollup: the provider mark follows its most recent model event."""
    now = _utc(now)
    entries = _read_entries(Path(data_dir) / FILE_NAME)
    providers = {}
    for provider, models in entries.items():
        newest = None
        newest_key = None
        for row in models.values():
            latest = _latest_event(row)
            if latest is None:
                continue
            key = (latest[0], latest[1])
            if newest_key is None or key > newest_key:
                newest_key = key
                newest = row
        providers[provider] = dict(status(newest, now=now) if newest is not None else {'state': 'unknown'},
                                   models={model: status(row, now=now) for model, row in models.items()})
    return {'version': 1, 'generated_at': _iso(now), 'providers': providers}


def _event_reason(event):
    diagnostics = event.get('diagnostics')
    return diagnostics.get('reason') or '' if isinstance(diagnostics, dict) else ''


def _fail(kind, http_status, error_text):
    return {'ok': False, 'kind': kind, 'http_status': http_status, 'error': error_text}


def event_from_run(*, status, requests=(), error_code='', error_stage='', http_status=None,
                   error_text='', cli=False):
    """Fold one finished run into at most one health event, or None when not recordable."""
    events = [event for event in (requests or ()) if isinstance(event, dict)]
    terminal = [event for event in events if event.get('stage') in ('complete', 'error')]
    if error_stage == 'model':
        reason = ''
        for event in events:
            if event.get('stage') == 'error':
                reason = _event_reason(event)
        kind = classify(code=error_code, http_status=http_status, reason=reason, text=error_text)
        return _fail(kind, http_status, error_text) if kind else None
    if status == 'complete':
        # The upstream produced the final answer; earlier retried errors were recovered.
        return {'ok': True}
    if terminal and terminal[-1].get('stage') == 'error':
        last = terminal[-1]
        kind = classify(code=last.get('error_code') or '', http_status=last.get('http_status'),
                        reason=_event_reason(last), text=error_text)
        return _fail(kind, last.get('http_status'), error_text) if kind else None
    if any(event.get('stage') == 'complete' for event in terminal):
        return {'ok': True}
    if not terminal:
        if status == 'complete':
            return {'ok': True}
        if status == 'error' and cli:
            kind = classify(code=error_code, http_status=http_status, text=error_text)
            return _fail(kind, http_status, error_text) if kind else None
    return None