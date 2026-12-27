"""Read-only balance/quota probes for the sources this workbench already knows.

The page cares about one number per account: what is left. Each API source is
asked for its account balance (DeepSeek /user/balance; relays through the
OpenAI-style billing pair, which New API answers with the account wallet when
the panel does not report per-token figures). Sources that share one account
are merged only with explicit source bindings or identical credentials; matching
balances do not prove account identity. CLI
subscriptions report rolling windows instead of money: Kimi Code through the
same /usages endpoint ``kimi /usage`` reads, agy through ``agy -p /usage``,
and Codex through its read-only ``account/rateLimits/read`` RPC.

OpenAI's own platform answers two different questions: the legacy
``/v1/dashboard/billing/credit_grants`` document carries the account wallet,
while ``/v1/organization/costs`` (organization Admin keys only) carries spend.
A project key can see neither, and the card says so instead of inventing a
number.

Keys come from the workbench provider store at call time and are never
returned to the page, written to disk, logged, or echoed inside error
messages. Only GET requests are issued; a redirect is reported instead of
followed so a key cannot be forwarded to another host.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import providers
import laozhang_usage

MAX_BYTES = 262144
DEFAULT_TIMEOUT = 15
CACHE_STALE_SECONDS = 1800
IDENTITY_VERSION = 2
MAX_MESSAGE = 240
# Last probe results survive a backend restart so reopening the page shows the
# previous figures instead of probing every source again.
CACHE_FILE = 'quota-cache.json'
CACHE_VERSION = 1
# New API reports wallet values in "quota" units; the panel setting
# quota_per_unit is how many units make one USD (500000 by default).
DEFAULT_QUOTA_PER_UNIT = 500000
DEFAULT_AGENT = 'ModelWorkbench/2.0'
LOOPBACK_HOSTS = frozenset(('127.0.0.1', 'localhost', '::1'))
# Azure OpenAI lives under *.openai.azure.com and keeps the relay adapters.
OPENAI_HOSTS = frozenset(('openai.com', 'api.openai.com'))


def _headers(item, key=None):
    """Request headers for one probe.

    Relay edges such as Cloudflare answer ``Python-urllib`` with 403; the
    workbench's own agent string is what the model transport already sends.
    """
    agent = (item or {}).get('user_agent') or DEFAULT_AGENT
    if not isinstance(agent, str) or not agent:
        agent = DEFAULT_AGENT
    headers = {'Accept': 'application/json', 'User-Agent': agent}
    if key:
        headers['Authorization'] = 'Bearer ' + key
    return headers

# Per refresh call. Calls for different sources run side by side; a source that is
# already being probed by another call is never probed twice at once.
MAX_PARALLEL = 8
# Collapsed cards are a page preference: they are skipped by "refresh all" and show no errors.
PREFS_FILE = 'quota-prefs.json'
PREFS_VERSION = 1
MAX_COLLAPSED = 200
MAX_CARD_KEY = 300
ADJUSTMENTS_FILE = 'quota-adjustments.json'
ADJUSTMENTS_VERSION = 1
MAX_ADJUSTMENTS = 200

_LOCK = threading.RLock()
_SAVE_LOCK = threading.Lock()
_INFLIGHT = set()   # owner ids being probed right now (guarded by _LOCK)
_REVISION = 0       # bumps on every cached result change, so clients can drop older snapshots
_CACHE = {}
_CACHE_AT = 0.0
_DATA = None
_CODEX_DISCOVERY_LOCK = threading.Lock()
_CODEX_DISCOVERY = {'at': 0.0, 'signature': None, 'command': None, 'logged_in': False}


class ProbeError(Exception):
    """One source could not be probed; the message is safe to show."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class NoEndpoint(ProbeError):
    """The site answers but exposes no balance interface to an API key: unsupported, not failed."""


def configure(data_dir):
    """Bind the runtime data directory and read the on-disk snapshot once.

    The server calls this on every API request; re-reading the file each time
    would undo a newer in-memory cache, so only a changed directory reloads.
    """
    global _DATA, _CACHE_AT, _REVISION
    with _LOCK:
        providers.configure(data_dir)
        resolved = Path(data_dir).resolve()
        if _DATA == resolved:
            return _DATA
        _DATA = resolved
        _CACHE.clear()
        _CACHE_AT = 0.0
        _REVISION += 1
        _load_cache()
    return _DATA


# --------------------------------------------------------------------------
# HTTP


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _endpoint_base(item):
    """Validated scheme://host[:port]/path for a source record."""
    try:
        base = providers.normalize_url(item.get('base_url') or '')
    except ValueError:
        raise ProbeError('来源地址无效或不是 HTTPS。') from None
    parts = urllib.parse.urlsplit(base)
    host = (parts.hostname or '').lower()
    if not host:
        raise ProbeError('来源地址无效。')
    if parts.scheme != 'https' and host not in LOOPBACK_HOSTS:
        raise ProbeError('余额查询只连接 https 来源。')
    return base.rstrip('/'), parts


def _origin(item):
    _, parts = _endpoint_base(item)
    return parts.scheme + '://' + parts.netloc


def _response_body(response):
    raw = response.read(MAX_BYTES + 1)
    if len(raw) <= MAX_BYTES and (response.headers or {}).get('Content-Encoding', '').lower() == 'gzip':
        import gzip
        import io
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
            raw = stream.read(MAX_BYTES + 1)
    return raw


def _request_json(url, headers, timeout):
    """GET one JSON document. Returns (status, document, text)."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != 'https' and (parts.hostname or '').lower() not in LOOPBACK_HOSTS:
        raise ProbeError('余额查询只连接 https 来源。')
    request = urllib.request.Request(url, headers=headers, method='GET')
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=timeout) as response:
            status = response.status
            raw = _response_body(response)
    except urllib.error.HTTPError as error:
        status = error.code
        try:
            raw = _response_body(error)
        except Exception:
            raw = b''
        finally:
            error.close()
        if not raw and error.headers and error.headers.get('Location'):
            raise ProbeError('接口要求跳转，已停止以避免把密钥发给其他主机。', status) from None
    except urllib.error.URLError as error:
        reason = getattr(error, 'reason', error)
        if isinstance(reason, (socket.timeout, TimeoutError)) or 'timed out' in str(reason).lower():
            raise ProbeError('连接超时（{0} 秒）。'.format(timeout)) from None
        raise ProbeError('网络错误：' + str(reason)[:120]) from None
    except (socket.timeout, TimeoutError):
        raise ProbeError('连接超时（{0} 秒）。'.format(timeout)) from None
    except OSError as error:
        raise ProbeError('网络错误：' + str(error)[:120]) from None
    if len(raw) > MAX_BYTES:
        raise ProbeError('接口返回内容过大，已停止读取。', status)
    text = raw.decode('utf-8', 'replace')
    try:
        document = json.loads(text) if text.strip() else None
    except ValueError:
        document = None
    return status, document if isinstance(document, (dict, list)) else None, text


def _message(document, text, key):
    """A short, redacted upstream message; never the body itself."""
    if isinstance(document, dict):
        for field in ('message', 'error', 'msg', 'detail'):
            value = document.get(field)
            if isinstance(value, dict):
                value = value.get('message') or value.get('msg') or value.get('type')
            if isinstance(value, str) and value.strip():
                return _redact(value, key)
    return _redact(text, key)


def _redact(text, key):
    value = str(text or '')
    if key and len(key) >= 6:
        value = value.replace(key, '***')
    value = ''.join(character for character in value if character >= ' ' or character in '\t')
    value = ' '.join(value.split())
    if len(value) > MAX_MESSAGE:
        value = value[:MAX_MESSAGE] + '…'
    return value


# --------------------------------------------------------------------------
# Adapters


def adapter_for(item):
    """Select a balance adapter from the source record alone."""
    if item.get('quota_only') and item.get('id') == laozhang_usage.SOURCE_ID:
        return 'laozhang_image'
    if providers.is_cli(item):
        protocol = item.get('protocol')
        # A CLI backed by a saved API key uses that API's account wallet.
        # Native CLI logins must never be sent through relay balance adapters.
        if not (providers.is_cli_api(item) and item.get('base_url')):
            return {'cli_agy': 'agy', 'cli_codex': 'codex', 'cli_kimi': 'kimi_code',
                    'cli_qoder': 'qoder'}.get(protocol, 'cli')
    auth = item.get('auth') or {}
    host = (urllib.parse.urlsplit(item.get('base_url') or '').hostname or '').lower()
    if auth.get('mode') == 'kimi_cli':
        return 'kimi_code'
    if host in LOOPBACK_HOSTS:
        return 'local'
    if host == 'deepseek.com' or host.endswith('.deepseek.com'):
        return 'deepseek'
    if host in OPENAI_HOSTS or host.endswith('.openai.com'):
        return 'openai'
    # DashScope / Model Studio exposes no balance endpoint to an API key.
    if host == 'aliyuncs.com' or host.endswith('.aliyuncs.com'):
        return 'bailian'
    return 'relay'


def _source_binding(item):
    fields = {k: item.get(k) for k in ('id', 'base_url', 'protocol', 'auth', 'api_source_id', 'builtin')}
    # Detect normal credential replacement without decrypting or reading the key
    # merely to display cached results. Provider writes replace this file atomically.
    identity = item.get('api_source_id') or item.get('id') or ''
    if item.get('quota_only') and identity == laozhang_usage.SOURCE_ID:
        fields['credential_revision'] = laozhang_usage.revision(_DATA)
    elif _DATA is not None and isinstance(identity, str) and identity.replace('_', '').replace('-', '').isalnum():
        try:
            stat = (_DATA / 'credentials' / (identity + '.dpapi')).stat()
            fields['credential_revision'] = [stat.st_mtime_ns, stat.st_size, stat.st_ino]
        except OSError:
            fields['credential_revision'] = None
    return hashlib.sha256(json.dumps(fields, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _credential_account(item, adapter, key):
    # Equality of balances is not proof of account identity. Identical credentials
    # at the same origin are; the digest stays private in the local cache.
    origin = _origin(item)
    digest = hashlib.sha256((origin + '\0' + key).encode()).hexdigest()
    return adapter + '|credential|' + digest


def _number(value):
    """Finite non-negative number from an upstream field, else None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return None
    else:
        return None
    if number != number or number in (float('inf'), float('-inf')):
        return None
    return number


def _money(amount, unit):
    return None if amount is None else {'amount': round(amount, 4), 'unit': unit or ''}


def _base_result(item, adapter):
    source_id = item.get('id') if isinstance(item, dict) else None
    host = ''
    if isinstance(item, dict):
        host = (urllib.parse.urlsplit(item.get('base_url') or '').netloc or '').lower()
    title = ''
    if isinstance(item, dict):
        title = item.get('label') or item.get('name') or source_id or ''
    return {'id': source_id, 'title': title, 'host': host, 'adapter': adapter,
            'status': 'error', 'kind': None, 'balance': None, 'used': None, 'total': None,
            'windows': [], 'extra': [], 'note': '', 'error': '', 'account_key': None,
            'checked_at': _now(), '_binding': _source_binding(item), 'identity_version': IDENTITY_VERSION}


# LaoZhang account APIs use a personal credential, never the paid model key.
# https://docs.laozhang.ai/en/api-capabilities/{balance-query,log-query}
def _laozhang_data(token, timeout, *, usage=False):
    path = '/api/log/self?type=2&p=0' if usage else '/api/user/self'
    scope = 'usage:read' if usage else 'profile:read'
    headers = {'Authorization': token, 'Accept': 'application/json', 'Accept-Encoding': 'gzip',
               'User-Agent': DEFAULT_AGENT}
    try:
        status, doc, _ = _request_json(laozhang_usage.ORIGIN + path, headers, timeout)
    except ProbeError as exc:
        if exc.status and 300 <= exc.status < 400:
            raise ProbeError('接口要求跳转，已停止。') from None
        raise ProbeError('接口超时或网络异常，请稍后刷新。') from None
    except Exception:
        raise ProbeError('接口响应无法读取。') from None
    # A profile can include access_token. Neither the body, messages nor exception
    # strings are safe to expose, even on an HTTP 200 application-level failure.
    if not isinstance(doc, dict):
        doc = {}
    if status == 200 and doc.get('success') is True and 'data' in doc:
        return doc['data']
    code = doc.get('code')
    if code == 'ACCESS_TOKEN_SCOPE_DENIED' or (status == 403 and not code):
        raise ProbeError('请检查 ' + scope + ' 权限。', 403)
    if code == 'ACCESS_TOKEN_IP_INVALID':
        raise ProbeError('当前 IP 不在允许范围内。', 403)
    if code == 'ACCESS_TOKEN_EXPIRED':
        raise ProbeError('个人访问令牌已过期。', 401)
    if status == 401 or code in ('ACCESS_TOKEN_INVALID', 'AUTH_REQUIRED', 'ACCESS_TOKEN_LEGACY_RETIRED'):
        raise ProbeError('个人访问令牌无效或已撤销。', 401)
    if status == 429:
        raise ProbeError('查询过于频繁，请稍后刷新。', status)
    if 300 <= status < 400:
        raise ProbeError('接口要求跳转，已停止。', status)
    raise ProbeError('查询失败或响应格式异常（HTTP %d）。' % status, status)


def _laozhang_sample(rows):
    """Latest usage page only. MW sends n=1, prefer explicit output counts."""
    if rows is None:
        rows = []
    if not isinstance(rows, list):
        raise ProbeError('用量记录格式异常。')
    from plugin_laozhang_image import MODELS
    spent = images = 0
    for row in rows[:10]:
        if (not isinstance(row, dict) or row.get('type') != 2 or row.get('model_name') not in MODELS
                or type(row.get('quota')) is not int or row['quota'] <= 0):
            continue
        other = row.get('other')
        if isinstance(other, str):
            try:
                other = json.loads(other)
            except ValueError:
                other = None
        fields = (row, other) if isinstance(other, dict) else (row,)
        count = next((obj[key] for key in ('output_image_count', 'image_count', 'n')
                      for obj in fields if key in obj), 1)
        if type(count) is not int or not 1 <= count <= 1000:
            continue
        spent += row['quota']
        images += count
    if not images:
        raise ProbeError('最近 10 笔消费中没有可用的生图记录。')
    return spent, images


def _laozhang_alert(value, threshold):
    value['threshold_images'] = threshold
    remaining = value.get('remaining_images')
    balance = value.get('balance_usd')
    value['low_balance'] = remaining < threshold if remaining is not None else None
    if balance is not None and balance <= 0:
        value['low_balance'] = True


def laozhang_balance(data_dir, timeout=DEFAULT_TIMEOUT):
    """One read-only lookup shared by MW cards and standalone CLI. No cache writes."""
    value = dict(status='error', balance_usd=None, used_usd=None, remaining_images=None,
                 sample_images=0, avg_usd_per_image=None, note='', error='')
    try:
        try:
            token = laozhang_usage.read_token(data_dir)
        except Exception:
            raise ProbeError('老张用量凭据未导入或当前用户无法读取。') from None
        account = _laozhang_data(token, timeout)
        if (not isinstance(account, dict) or type(account.get('quota')) is not int
                or type(account.get('used_quota')) is not int or account['used_quota'] < 0):
            raise ProbeError('账户余额或已用额度字段无效。')
        balance = account['quota']
        value.update(status='ok', balance_usd=balance / DEFAULT_QUOTA_PER_UNIT,
                     used_usd=account['used_quota'] / DEFAULT_QUOTA_PER_UNIT)
        try:
            spent, images = _laozhang_sample(_laozhang_data(token, timeout, usage=True))
            value.update(sample_images=images, avg_usd_per_image=spent / (images * DEFAULT_QUOTA_PER_UNIT),
                         remaining_images=max(0, balance) * images // spent)
        except ProbeError as exc:
            value['note'] = '无法估算张数。' + str(exc)
        except Exception:
            value['note'] = '用量记录无法解析，暂不估算张数。'
    except ProbeError as exc:
        value.update(status='unauthorized' if exc.status in (401, 403) else 'error', error=str(exc))
    except Exception:
        value.update(status='error', error='账户额度无法解析。')
    _laozhang_alert(value, laozhang_usage.threshold(data_dir))
    value['checked_at'] = _now()
    return value


def _laozhang_card(result, timeout):
    value = laozhang_balance(_DATA, timeout)
    result.update(value)
    if value['status'] == 'ok':
        result.update(kind='balance', scope='account', balance={'amount': value['balance_usd'], 'unit': 'USD'},
                      used={'amount': value['used_usd'], 'unit': 'USD'})
        if value['sample_images']:
            result['extra'] = [f"约还能生成 {value['remaining_images']} 张",
                               f"近期 {value['sample_images']} 张，平均 ${value['avg_usd_per_image']:.4f}/张"]


def _deepseek(item, key, timeout, result):
    url = _origin(item) + '/user/balance'
    status, document, text = _request_json(url, _headers(item, key), timeout)
    if status in (401, 403):
        raise ProbeError('密钥被拒绝（HTTP {0}）：{1}'.format(
            status, _message(document, text, key)), status)
    if status != 200 or not isinstance(document, dict):
        raise ProbeError('DeepSeek 余额接口不可用（HTTP {0}）：{1}'.format(
            status, _message(document, text, key)), status)
    infos = document.get('balance_infos')
    if not isinstance(infos, list):
        raise ProbeError('DeepSeek 返回格式无法识别：' + _message(document, '', key))
    # One account can hold several currencies; the first one with a total is
    # the headline, the rest are listed as extra lines.
    for info in infos:
        if not isinstance(info, dict):
            continue
        currency = info.get('currency') if isinstance(info.get('currency'), str) else ''
        total = _number(info.get('total_balance'))
        if total is None:
            continue
        if result['balance'] is None:
            result['balance'] = _money(total, currency)
            parts = []
            topped = _number(info.get('topped_up_balance'))
            granted = _number(info.get('granted_balance'))
            if topped is not None:
                parts.append('充值 ' + _plain(topped, currency))
            if granted is not None and granted > 0:
                parts.append('赠送 ' + _plain(granted, currency))
            if parts:
                result['extra'].append('其中 ' + '，'.join(parts))
        else:
            result['extra'].append('另有 ' + _plain(total, currency))
    if result['balance'] is None:
        raise ProbeError('DeepSeek 没有返回余额字段。')
    if document.get('is_available') is False:
        result['extra'].append('账户当前不可调用。')
    result.update(status='ok', kind='balance', endpoint='/user/balance',
                  account_key=_credential_account(item, 'deepseek', key))


def _plain(amount, unit):
    symbol = {'CNY': '¥', 'USD': '$'}.get(unit or '')
    return (symbol + '{0:.2f}'.format(amount)) if symbol else '{0:.2f} {1}'.format(amount, unit).strip()


def _wallet_unit(settings):
    """Unit of the billing figures: quota / quota_per_unit, never multiplied by the rate.

    That reads as yuan only when the panel shows CNY at a 1:1 rate (as micuapi
    does); with any other rate the figure is still dollars.
    """
    rate = settings['rate']
    if settings['currency_type'].upper() == 'CNY' and (rate is None or abs(rate - 1) < 1e-9):
        return 'CNY'
    return 'USD'

# New API returns this instead of a real limit when the key is an unlimited
# token and the panel reports per-token figures (DisplayTokenStatEnabled).
UNLIMITED_SENTINEL = 99999999.0


def _billing(item, key, timeout):
    """OpenAI-compatible billing pair -> (limit, used) in display units, or None."""
    subscription_url, usage_url = _billing_paths(item)
    headers = _headers(item, key)
    status, document, text = _request_json(subscription_url, headers, timeout)
    if status in (401, 403):
        raise ProbeError('密钥被拒绝（HTTP {0}）：{1}'.format(
            status, _message(document, text, key)), status)
    if status != 200 or not isinstance(document, dict):
        return None
    limit = _number(document.get('hard_limit_usd'))
    if limit is None:
        limit = _number(document.get('system_hard_limit_usd'))
    if limit is None:
        return None
    end = datetime.now(timezone.utc).date() + timedelta(days=1)
    # New API ignores the range and reports lifetime use; OpenAI style hosts
    # honour it, so ask for a wide window instead of the last 30 days.
    start = end - timedelta(days=365 * 5)
    query = urllib.parse.urlencode({'start_date': start.isoformat(), 'end_date': end.isoformat()})
    usage_status, usage, _ = _request_json(usage_url + '?' + query, headers, timeout)
    used = None
    if usage_status == 200 and isinstance(usage, dict):
        cents = _number(usage.get('total_usage'))
        if cents is not None:
            used = cents / 100.0
    return limit, used


def _token_usage(item, key, timeout):
    """New API /api/usage/token/ data dict, or None when the site lacks it."""
    status, usage, text = _request_json(_origin(item) + '/api/usage/token/', _headers(item, key), timeout)
    if status in (401, 403):
        raise ProbeError('密钥被拒绝（HTTP {0}）：{1}'.format(
            status, _message(usage, text, key)), status)
    data = usage.get('data') if status == 200 and isinstance(usage, dict) else None
    return data if isinstance(data, dict) else None


def _relay(item, key, timeout, result):
    """Account balance first; token-level figures only when that is all the key can see."""
    origin = _origin(item)
    settings = _wallet_settings({})
    try:
        status, document, _ = _request_json(origin + '/api/status', _headers(item), timeout)
        if status == 200 and isinstance(document, dict):
            settings = _wallet_settings(document)
    except ProbeError:
        pass
    if settings['system_name']:
        result['site'] = settings['system_name']
    unit = _wallet_unit(settings) if settings['known'] else 'USD'
    billing = _billing(item, key, timeout)
    token = _token_usage(item, key, timeout) if settings['known'] else None
    token_unlimited = bool(token) and token.get('unlimited_quota') is True
    token_used = None
    if token:
        value = _number(token.get('total_used'))
        if value is not None:
            token_used = value / settings['per_unit']
    result['endpoint'] = '/v1/dashboard/billing/subscription'
    if billing and billing[0] < UNLIMITED_SENTINEL:
        limit, used = billing
        scope = 'account'
        if token and not token_unlimited and used is not None:
            total = _number(token.get('total_granted'))
            total = total / settings['per_unit'] if total is not None else None
            if (token_used is not None and abs(token_used - used) < 0.005
                    and total is not None and abs(total - limit) < 0.005):
                scope = 'token'
        result.update(status='ok', kind='balance', scope=scope,
                      total=_money(limit, unit),
                      used=_money(used, unit) if used is not None else None,
                      balance=_money(max(0.0, limit - used), unit) if used is not None else None)
        if used is None:
            result['extra'].append('已用量未知。')
        if scope == 'account':
            result['account_key'] = _credential_account(item, 'relay', key)
        else:
            result['extra'].append('令牌自身额度。')
        result['note'] = _unit_note(settings) if settings['known'] else ''
        return
    if billing or token:
        # Unlimited token on a per-token panel: the wallet is not visible to an API key.
        used = billing[1] if billing and billing[1] is not None else token_used
        result.update(status='ok', kind='token_only', scope='token',
                      used=_money(used, unit) if used is not None else None)
        if token and not token_unlimited:
            remain = _number(token.get('total_available'))
            if remain is not None:
                result['kind'] = 'balance'
                result['balance'] = _money(remain / settings['per_unit'], unit)
                result['extra'].append('令牌自身额度。')
        if result['kind'] == 'token_only':
            result['note'] = '仅开放令牌用量，余额看站点。'
            if not billing:
                result['endpoint'] = '/api/usage/token/'
        return
    if _sub2api_usage(item, key, timeout, result):
        return
    raise NoEndpoint('没有可查询的余额接口。')


def _usage_field(document, *names):
    """First numeric value among top-level, ``quota``, or ``data`` fields of a /v1/usage answer."""
    for holder in (document, document.get('quota'), document.get('data')):
        if isinstance(holder, dict):
            for name in names:
                value = _number(holder.get(name))
                if value is not None:
                    return value
    return None


def _sub2api_usage(item, key, timeout, result):
    """Sub2API-style ``GET /v1/usage`` (Bearer key).

    A wallet answer (``planName`` names the wallet) is account money shared by
    every key of that account; the usage counters beside it are per key, so they
    are not reported as the wallet's used amount. Other answers stay token-scoped.
    """
    status, document, text = _request_json(_origin(item) + '/v1/usage', _headers(item, key), timeout)
    if status in (401, 403):
        raise ProbeError('密钥被拒绝（HTTP {0}）：{1}'.format(status, _message(document, text, key)), status)
    if status != 200 or not isinstance(document, dict):
        return False
    plan = document.get('planName')
    wallet = isinstance(plan, str) and any(word in plan.lower() for word in ('钱包', 'wallet'))
    remaining = _usage_field(document, 'remaining', 'balance', 'remain_quota', 'available')
    used = _usage_field(document, 'used', 'quota_used', 'total_used', 'used_quota')
    limit = _usage_field(document, 'limit', 'quota_limit', 'total', 'total_quota')
    if remaining is None and limit is not None and used is not None:
        remaining = max(0.0, limit - used)
    if remaining is None and used is None:
        return False
    unit = next((str(holder.get('unit')) for holder in (document, document.get('quota'), document.get('data'))
                 if isinstance(holder, dict) and isinstance(holder.get('unit'), str) and holder.get('unit')), 'USD')
    if wallet and remaining is not None:
        # Keep per-key statistics separate from the shared account balance.
        result.update(status='ok', kind='balance', scope='account',
                      balance=_money(remaining, unit), endpoint='/v1/usage')
        result['extra'].append('钱包余额，各密钥共用。')
        report=document.get('usage')
        total=report.get('total') if isinstance(report,dict) else None
        if isinstance(total,dict):
            # Provider totals describe this key only. They must not be added to
            # the shared account balance or to project invoices.
            for field in ('cost','actual_cost'):
                value=_number(total.get(field))
                if value is not None and value>=0:
                    result['key_'+field]=dict(amount=round(value,9),unit=unit)
        models=[]
        if isinstance(document.get('model_stats'),list):
            for row in document['model_stats'][:80]:
                if not isinstance(row,dict):
                    continue
                model=row.get('model')
                if (not isinstance(model,str) or (key and key in model) or model.lower().startswith(('sk-','key-'))
                        or not re.fullmatch(r'[A-Za-z0-9_.:/-]{1,100}',model)):
                    continue
                stats={'model':model}
                for name in ('requests','input_tokens','output_tokens','cache_read_tokens','cache_creation_tokens','cost','actual_cost'):
                    value=_number(row.get(name))
                    if value is not None and value>=0:
                        stats[name]=value
                models.append(stats)
        result['key_models']=models
    else:
        result.update(status='ok', kind='balance' if remaining is not None else 'token_only', scope='token',
                      balance=_money(remaining, unit) if remaining is not None else None,
                      used=_money(used, unit) if used is not None else None,
                      total=_money(limit, unit) if limit is not None else None, endpoint='/v1/usage')
        result['extra'].append('令牌自身额度（/v1/usage）。')
    active = document.get('is_active', document.get('isValid'))
    if active is False:
        result['extra'].append('该密钥已停用。')
    return True


def _unit_note(settings):
    if settings['currency_type'].upper() == 'CNY':
        rate = settings['rate'] or 1
        if abs(rate - 1) < 1e-9:
            return '人民币计价。'
        return '人民币计价（汇率 {0}）。'.format(rate)
    return '美元计价。'




def _wallet_settings(document):
    """New API panel settings that decide how quota units read as currency."""
    data = document.get('data') if isinstance(document, dict) else None
    settings = data if isinstance(data, dict) else {}
    per_unit = _number(settings.get('quota_per_unit')) or DEFAULT_QUOTA_PER_UNIT
    display = settings.get('display_in_currency')
    currency_type = settings.get('quota_display_type')
    rate = _number(settings.get('usd_exchange_rate'))
    symbol = settings.get('custom_currency_symbol')
    system = settings.get('system_name') if isinstance(settings.get('system_name'), str) else ''
    known = bool(settings) and ('quota_per_unit' in settings or 'setup' in settings
                                or system or 'quota_display_type' in settings)
    return {'per_unit': per_unit, 'display_in_currency': display is True,
            'currency_type': currency_type if isinstance(currency_type, str) else '',
            'rate': rate, 'symbol': symbol if isinstance(symbol, str) else '',
            'system_name': system.strip(), 'known': known}


def _billing_paths(item):
    base, parts = _endpoint_base(item)
    path = parts.path.rstrip('/')
    if path.endswith('/v1'):
        return base + '/dashboard/billing/subscription', base + '/dashboard/billing/usage'
    if path:
        return base + '/v1/dashboard/billing/subscription', base + '/v1/dashboard/billing/usage'
    return base + '/v1/dashboard/billing/subscription', base + '/v1/dashboard/billing/usage'


# --------------------------------------------------------------------------
# OpenAI platform: wallet (legacy credits) and spend (Admin API)

OPENAI_SPEND_DAYS = 30
OPENAI_ADMIN_NOTE = 'Admin 密钥只能看花费。'
OPENAI_BILLING_URL = 'https://platform.openai.com/settings/organization/billing/overview'
OPENAI_KEY_NOTE = '普通密钥不能查余额。'


def _openai_paths(item):
    origin = _origin(item)
    return origin + '/v1/dashboard/billing/credit_grants', origin + '/v1/organization/costs'


def parse_openai_credits(document):
    """Legacy credit_grants payload -> (available, used, granted) in USD, or None."""
    if not isinstance(document, dict):
        return None
    granted = _number(document.get('total_granted'))
    used = _number(document.get('total_used'))
    available = _number(document.get('total_available'))
    if available is None and granted is not None and used is not None:
        available = max(0.0, granted - used)
    if available is None:
        return None
    return available, used, granted


def parse_openai_spend(document):
    """Admin /organization/costs payload -> (spent, currency) over the requested window."""
    if not isinstance(document, dict):
        return None
    total, currency, seen = 0.0, 'USD', False
    for bucket in document.get('data') or []:
        rows = bucket.get('results') if isinstance(bucket, dict) else None
        for row in rows or []:
            amount = row.get('amount') if isinstance(row, dict) else None
            value = _number(amount.get('value')) if isinstance(amount, dict) else _number(amount)
            if value is None:
                continue
            seen = True
            total += value
            unit = amount.get('currency') if isinstance(amount, dict) else None
            if isinstance(unit, str) and unit.strip():
                currency = unit.strip().upper()
    return (total, currency) if seen else None


def _openai(item, key, timeout, result):
    """Wallet first, then Admin spend, then an explanation instead of a guess."""
    credits_url, costs_url = _openai_paths(item)
    headers = _headers(item, key)
    status, document, text = _request_json(credits_url, headers, timeout)
    denial = None
    if status in (401, 403):
        denial = (status, _message(document, text, key))
    elif status == 200:
        credits = parse_openai_credits(document)
        if credits is not None:
            available, used, granted = credits
            result.update(status='ok', kind='balance', scope='account',
                          endpoint='/v1/dashboard/billing/credit_grants',
                          balance=_money(available, 'USD'),
                          used=_money(used, 'USD') if used is not None else None,
                          total=_money(granted, 'USD') if granted is not None else None,
                          used_label='已用')
            if used is None:
                result['extra'].append('接口没有返回已用额度')
            if granted is not None and used is not None and abs(granted - used - available) >= 0.01:
                result['extra'].append('与总额减已用有历史累计差额，以账单为准。')
            result['account_key'] = _credential_account(item, 'openai', key)
            return
    # A project key cannot read the organization wallet; an Admin key can read spend.
    start = int(datetime.now(timezone.utc).timestamp()) - OPENAI_SPEND_DAYS * 86400
    query = urllib.parse.urlencode({'start_time': start, 'bucket_width': '1d', 'limit': 31})
    spend_status, spend_document, spend_text = _request_json(costs_url + '?' + query, headers, timeout)
    if spend_status == 200:
        spend = parse_openai_spend(spend_document)
        if spend is not None:
            amount, currency = spend
            result.update(status='ok', kind='spend', scope='account',
                          endpoint='/v1/organization/costs',
                          used=_money(amount, currency),
                          used_label='近 {0} 天已用'.format(OPENAI_SPEND_DAYS),
                          note=OPENAI_ADMIN_NOTE, link=OPENAI_BILLING_URL)
            return
    if denial or spend_status in (401, 403):
        code, message = denial or (spend_status, _message(spend_document, spend_text, key))
        spend_message = _message(spend_document, spend_text, key) if spend_status == 403 else ''
        if code == 403 and spend_status == 403 and (
                'session key' in message.lower() or 'api.usage.read' in spend_message
                or 'insufficient permissions' in spend_message.lower()):
            # A normal secret/project key: valid for models, just not for billing.
            result.update(status='unsupported', kind='web_only', scope='account',
                          note=OPENAI_KEY_NOTE, link=OPENAI_BILLING_URL)
            return
        raise ProbeError('密钥被拒绝（HTTP {0}）：{1}。官方余额与花费仅向组织 Admin 密钥或账户所有者开放。'.format(
            code, message), code)
    raise ProbeError('GPT 官方没有返回余额（HTTP {0}）：{1}'.format(
        spend_status, _message(spend_document, spend_text, key)), spend_status)


# --------------------------------------------------------------------------
# Local estimate for a monthly grant (e.g. OpenAI Pro API credit): the grant
# minus what this workbench itself has spent since the last reset day, priced
# from the official per-1M-token list. Spend from other programs is not seen.

# model -> (input, cached input, output) USD per 1M tokens; cache writes bill
# at 1.25x input. Requests over 272K input tokens bill 2x input, 1.5x output.
OPENAI_PRICES = {
    # Standard short-context pricing per official model pages, checked 2026-12-15.
    'gpt-6.3-astra': (8.00, 0.40, 40.00), 'gpt-6.2-astra': (8.00, 0.40, 40.00),
    'gpt-6.2-sol': (2.00, 0.10, 10.00),
    'gpt-6.1-sol': (2.00, 0.10, 10.00), 'gpt-6.1-terra': (1.00, 0.05, 5.00),
    'gpt-6-sol': (2.00, 0.20, 10.00), 'gpt-6-luna': (0.10, 0.01, 0.50),
    'gpt-6-astra': (10.00, 1.00, 50.00),
    'gpt-5.6-sol': (4.00, 0.40, 20.00), 'gpt-5.6-terra': (2.00, 0.20, 12.00),
    'gpt-5.6-luna': (0.20, 0.02, 1.20),
    'gpt-5.5': (5.00, 0.50, 30.00), 'gpt-5.4': (2.50, 0.25, 15.00),
    'gpt-5.4-mini': (0.75, 0.075, 4.50), 'gpt-5.4-nano': (0.20, 0.02, 1.25),
}
OPENAI_PRICES_CHECKED = '2026-11-04'
LONG_PROMPT_TOKENS = 272000
CACHE_WRITE_FACTOR = 1.25
ESTIMATE_NOTE = '按官方标价估算，仅含本工作台请求；以官方账单为准。'


def price_for(model):
    """Exact list price for a model id, allowing a dated snapshot suffix."""
    if not isinstance(model, str):
        return None
    name = model.strip().lower()
    if name in OPENAI_PRICES:
        return OPENAI_PRICES[name]
    import re
    base = re.sub(r'-(\d{4}-\d{2}-\d{2}|\d{8})$', '', name)
    return OPENAI_PRICES.get(base)


def request_cost(record, price):
    """USD for one normalized usage record; None when counters are missing."""
    def count(name):
        value = record.get(name) if isinstance(record, dict) else None
        return value if type(value) is int and value >= 0 else 0
    total_in = count('input_tokens')
    output = count('output_tokens')
    if not total_in and not output:
        return 0.0
    cached = min(count('cache_read_tokens'), total_in)
    written = min(count('cache_write_tokens'), total_in - cached)
    plain = total_in - cached - written
    rate_in, rate_cached, rate_out = price
    if total_in > LONG_PROMPT_TOKENS:
        rate_in, rate_cached, rate_out = rate_in * 2, rate_cached * 2, rate_out * 1.5
    return (plain * rate_in + cached * rate_cached + written * rate_in * CACHE_WRITE_FACTOR
            + output * rate_out) / 1e6


def estimate_period(reset_day, now=None):
    """(start, next_reset) local datetimes around ``now`` for a monthly reset day."""
    now = now or datetime.now().astimezone()
    def at(year, month):
        return now.replace(year=year, month=month, day=reset_day, hour=0, minute=0,
                           second=0, microsecond=0)
    this = at(now.year, now.month)
    if now >= this:
        start = this
        nxt = at(now.year + (now.month == 12), now.month % 12 + 1)
    else:
        start = at(now.year - (now.month == 1), (now.month - 2) % 12 + 1)
        nxt = this
    return start, nxt


def local_spend(source_id, since, db_path=None):
    """Sum this workbench's recorded usage for one source since ``since``."""
    import sqlite3
    path = Path(db_path) if db_path else (_DATA / 'workbench.sqlite3' if _DATA else None)
    spent, requests, unpriced = 0.0, 0, {}
    if path is None or not path.is_file():
        return spent, requests, unpriced
    stamp = since.astimezone(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
    db = sqlite3.connect('file:{0}?mode=ro'.format(path.as_posix()), uri=True, timeout=5)
    try:
        rows = db.execute('SELECT m.model, u.payload FROM messages m JOIN message_usage u '
                          'ON u.message_id=m.id WHERE m.provider=? AND m.created_at>=?',
                          (source_id, stamp)).fetchall()
    finally:
        db.close()
    for model, payload in rows:
        try:
            records = json.loads(payload)
        except (TypeError, ValueError):
            continue
        price = price_for(model)
        for record in records if isinstance(records, list) else []:
            if not isinstance(record, dict):
                continue
            requests += 1
            if price is None:
                unpriced[model or '未知模型'] = unpriced.get(model or '未知模型', 0) + 1
                continue
            spent += request_cost(record, price)
    return spent, requests, unpriced


GRANT_ESTIMATE_NOTE = '按官方标价估算，仅含本工作台请求；额度以账单为准。'


def _estimate_value(item, grant, start, requests, unpriced, note, period, reset_at=None):
    value = {'balance': _money(max(0.0, grant - 0.0), 'USD'), 'used': _money(0.0, 'USD'),
             'total': _money(grant, 'USD'), 'since': start.isoformat(timespec='seconds'),
             'requests': requests, 'note': note, 'period': period}
    if reset_at is not None:
        value['reset_at'] = reset_at.isoformat(timespec='seconds')
    if unpriced:
        value['unpriced'] = ['{0}（{1} 次）'.format(name, count) for name, count in sorted(unpriced.items())]
    return value


def estimate(item, now=None, db_path=None, adjustment=None):
    """Estimated remaining grant for a source with ``quota_estimate`` set.

    A monthly grant resets on ``reset_day``; a one-time credit counts spend from
    ``grant_date`` and never resets.
    """
    setting = item.get('quota_estimate') if isinstance(item, dict) else None
    if not isinstance(setting, dict):
        return None
    now = now or datetime.now().astimezone()
    if setting.get('grant_usd'):
        grant = float(setting['grant_usd'])
        try:
            start = datetime.fromisoformat(str(setting.get('grant_date'))).replace(tzinfo=now.tzinfo)
        except (TypeError, ValueError):
            return None
        spent, requests, unpriced = local_spend(item['id'], start, db_path)
        value = _estimate_value(item, grant, start, requests, unpriced, GRANT_ESTIMATE_NOTE, 'grant')
        value['balance'] = _money(max(0.0, grant - spent), 'USD')
        value['used'] = _money(spent, 'USD')
        return value
    if not setting.get('monthly_usd'):
        return None
    grant = float(setting['monthly_usd'])
    start, nxt = estimate_period(int(setting.get('reset_day') or 1), now)
    spent, requests, unpriced = local_spend(item['id'], start, db_path)
    adj = adjustment
    if adj is None and _DATA is not None and (db_path is None or Path(db_path).resolve().parent == _DATA):
        adj = period_adjustments().get(item['id'])
    if isinstance(adj, dict) and adj.get('period_start') == start.date().isoformat():
        delta = _number(adj.get('delta_usd'))
        if delta is not None and -100000 <= delta <= 100000 and abs(delta) >= 1e-9:
            signed = ('-' if delta < 0 else '+') + '${0:.2f}'.format(abs(delta))
            note = '含本期一次性月初修正 {0}；按官方标价估算，仅含本工作台请求。'.format(signed)
            value = _estimate_value(item, grant, start, requests, unpriced, note, 'monthly', nxt)
            value['balance'] = _money(max(0.0, grant + delta - spent), 'USD')
            value['used'] = _money(spent, 'USD')
            value['adjustment'] = {'period_start': adj['period_start'], 'delta_usd': round(delta, 4)}
            return value
    value = _estimate_value(item, grant, start, requests, unpriced, ESTIMATE_NOTE, 'monthly', nxt)
    value['balance'] = _money(max(0.0, grant - spent), 'USD')
    value['used'] = _money(spent, 'USD')
    return value


# --------------------------------------------------------------------------
# CLI subscription windows (Kimi Code /usages, agy /usage)

KIMI_USAGE_URL = 'https://api.kimi.com/coding/v1/usages'
KIMI_WINDOW_NAMES = {'limit_5h': '5 小时', 'limit_week': '每周', 'limit_month_total': '本月总量',
                     'limit_month_code': '本月 Code'}
AGY_TIMEOUT = 60


def _window(group, name, remaining, reset):
    remaining = max(0.0, min(1.0, remaining))
    return {'group': group or '', 'name': name or '', 'remaining': round(remaining, 4),
            'reset_at': reset if isinstance(reset, str) and reset else None}


def _kimi_label(entry, index):
    window = entry.get('window') if isinstance(entry.get('window'), dict) else {}
    duration = _number(window.get('duration'))
    unit = str(window.get('timeUnit') or '')
    if duration:
        duration = int(duration)
        if 'MINUTE' in unit:
            return '{0} 小时'.format(duration // 60) if duration % 60 == 0 else '{0} 分钟'.format(duration)
        if 'HOUR' in unit:
            return '{0} 小时'.format(duration)
        if 'DAY' in unit:
            return '{0} 天'.format(duration)
    return '限额 {0}'.format(index + 1)


def parse_kimi_usages(document):
    """Kimi Code /usages payload -> remaining-fraction windows (same data as kimi /usage)."""
    windows = []
    if not isinstance(document, dict):
        return windows
    usages = document.get('usages')
    if isinstance(usages, dict):
        for key, value in usages.items():
            if not isinstance(value, dict):
                continue
            ratio = _number(value.get('used_ratio'))
            if ratio is None:
                continue
            windows.append(_window('', KIMI_WINDOW_NAMES.get(key, key), 1 - ratio,
                                   value.get('reset_time') or value.get('resetTime')))
    if not windows:
        # Older payloads only carry usage/limits with limit/used|remaining.
        rows = []
        if isinstance(document.get('usage'), dict):
            rows.append(('每周', document['usage']))
        for index, entry in enumerate(document.get('limits') or []):
            if isinstance(entry, dict):
                detail = entry.get('detail') if isinstance(entry.get('detail'), dict) else entry
                rows.append((_kimi_label(entry, index), detail))
        for label, detail in rows:
            limit = _number(detail.get('limit'))
            used = _number(detail.get('used'))
            if used is None and limit is not None and _number(detail.get('remaining')) is not None:
                used = limit - _number(detail.get('remaining'))
            if not limit or used is None:
                continue
            windows.append(_window('', label, (limit - used) / limit,
                                   detail.get('resetTime') or detail.get('reset_time')))
    return windows


def _kimi_code(item, timeout, result):
    import kimi_auth
    try:
        token = kimi_auth.get_token()
    except Exception:  # noqa: BLE001 - broker failures carry no secret but may be noisy
        raise ProbeError('Kimi CLI 未登录或登录已过期，请在 Kimi CLI 里重新 /login。') from None
    status, document, text = _request_json(
        KIMI_USAGE_URL, {'Accept': 'application/json', 'User-Agent': DEFAULT_AGENT,
                         'Authorization': 'Bearer ' + token}, timeout)
    if status in (401, 403):
        raise ProbeError('Kimi 登录被拒绝（HTTP {0}），请在 Kimi CLI 里重新 /login。'.format(status), status)
    if status != 200:
        raise ProbeError('Kimi /usages 不可用（HTTP {0}）：{1}'.format(
            status, _message(document, text, token)), status)
    windows = parse_kimi_usages(document)
    if not windows:
        raise ProbeError('Kimi /usages 没有返回额度数据。')
    result.update(status='ok', kind='windows', windows=windows, endpoint='/coding/v1/usages',
                  note='同 Kimi CLI /usage。', account_key='kimi_code')


def parse_agy_usage(document):
    """``agy -p /usage --output-format json`` -> remaining-fraction windows."""
    command = document.get('command') if isinstance(document, dict) else None
    data = command.get('data') if isinstance(command, dict) else None
    windows = []
    for group in (data or {}).get('groups') or []:
        if not isinstance(group, dict):
            continue
        for bucket in group.get('buckets') or []:
            if not isinstance(bucket, dict):
                continue
            remaining = _number(bucket.get('remaining_fraction'))
            if remaining is None:
                continue
            name = {'weekly': '每周', '5h': '5 小时'}.get(bucket.get('window'), bucket.get('name') or '')
            windows.append(_window(group.get('name'), name, remaining, bucket.get('reset_time')))
    return windows


def _agy(item, timeout, result):
    import subprocess
    import tempfile
    import cli_agy
    command = cli_agy.find_agy()
    if command is None:
        raise ProbeError('没有找到 agy 命令。')
    try:
        # /usage is a slash command: agy answers it locally without a model turn.
        done = subprocess.run(
            command + ['-p', '/usage', '--output-format', 'json', '--mode', 'plan',
                       '--print-timeout', '{0}s'.format(int(timeout))],
            cwd=tempfile.gettempdir(), timeout=timeout + 15, **cli_agy._popen_kwargs())
    except subprocess.TimeoutExpired:
        raise ProbeError('agy /usage 超时（{0} 秒）。'.format(timeout)) from None
    except OSError:
        raise ProbeError('无法启动 agy。') from None
    text = done.stdout.decode('utf-8', 'replace')[-MAX_BYTES:]
    try:
        document = json.loads(text.strip().splitlines()[-1]) if text.strip() else None
    except ValueError:
        document = None
    windows = parse_agy_usage(document)
    if done.returncode != 0 or not windows:
        diagnostic = done.stderr.decode('utf-8', 'replace').lower()
        if cli_agy.location_error(diagnostic):
            raise ProbeError('Antigravity 的地区资格检查未通过，无法读取额度。普通聊天可单独通过 ACP 验证。')
        if any(marker in diagnostic for marker in ('authentication required', 'not logged', 'unauthorized', 'log in', 'login')):
            raise ProbeError('本机 agy 尚未登录或登录已失效，请在电脑端登录后刷新。', 401)
        # CLI diagnostics can contain OAuth URLs, client IDs, state and account
        # identifiers. They are never useful as public quota-card output.
        raise ProbeError('agy /usage 没有返回额度，请检查本机登录或网络后再刷新。')
    result.update(status='ok', kind='windows', windows=windows, endpoint='agy -p /usage',
                  note='agy 订阅额度，显示剩余比例。', account_key='agy')


def parse_codex_limits(document):
    """Official account/rateLimits/read; missing percentages remain unknown."""
    if not isinstance(document, dict):
        return []
    buckets = document.get('rateLimitsByLimitId')
    if not isinstance(buckets, dict) or not buckets:
        value = document.get('rateLimits')
        buckets = {'codex': value} if isinstance(value, dict) else {}
    windows = []
    for identity, bucket in buckets.items():
        if not isinstance(bucket, dict):
            continue
        group = str(bucket.get('limitName') or bucket.get('limitId') or identity)
        for slot in ('primary', 'secondary'):
            row = bucket.get(slot)
            if not isinstance(row, dict):
                continue
            used, duration, reset = (_number(row.get(k)) for k in ('usedPercent', 'windowDurationMins', 'resetsAt'))
            if used is None or not 0 <= used <= 100:
                continue
            name = ('每周' if duration == 10080 else
                    str(int(duration / 60)) + ' 小时' if duration and duration % 60 == 0 else
                    str(int(duration)) + ' 分钟' if duration else ('主窗口' if slot == 'primary' else '次窗口'))
            try:
                reset_at = datetime.fromtimestamp(reset, timezone.utc).isoformat() if reset is not None else None
            except (ValueError, OSError, OverflowError):
                reset_at = None
            windows.append(_window(group, name, 1 - used / 100, reset_at))
    return windows


def _discover_codex_command():
    """Use the same terminal or desktop executable as MW's chat adapter."""
    import cli_codex
    return cli_codex.find_codex()


def _verify_local_codex_login(command):
    """CLI's local login-status command, never an inference or login attempt."""
    import subprocess
    import tempfile
    import cli_adapter_common as common
    try:
        done = subprocess.run(command + ['login', 'status'], cwd=tempfile.gettempdir(),
                              env=common.isolated_environment(), stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=8,
                              creationflags=common.NO_WINDOW)
        text = (done.stdout + done.stderr).decode('utf-8', 'replace').lower()
        return done.returncode == 0 and 'chatgpt' in text
    except (OSError, subprocess.TimeoutExpired):
        return False


def _local_codex_discovery():
    signature = (os.environ.get('PATH', ''), os.environ.get('CODEX_HOME', ''))
    with _CODEX_DISCOVERY_LOCK:
        if _CODEX_DISCOVERY['signature'] != signature or time.monotonic() - _CODEX_DISCOVERY['at'] > 300:
            command = _discover_codex_command()
            logged_in = bool(command and _verify_local_codex_login(command))
            _CODEX_DISCOVERY.update(at=time.monotonic(), signature=signature, command=command, logged_in=logged_in)
        return dict(_CODEX_DISCOVERY)


def _quota_records():
    records = providers.providers()
    if laozhang_usage.revision(_DATA) is not None and not any(p.get('id') == laozhang_usage.SOURCE_ID for p in records):
        records = records + [{'id': laozhang_usage.SOURCE_ID, 'label': '老张 API（生图）',
                              'protocol': 'laozhang_usage', 'base_url': laozhang_usage.ORIGIN,
                              'builtin': True, 'configured': True, 'quota_only': True}]
    # The provider registry itself remains unchanged. This optional account is
    # quota-only when the backend cannot discover native Codex via its own PATH.
    if not any(p.get('protocol') == 'cli_codex' and p.get('builtin') for p in records):
        local = _local_codex_discovery()
        if local['logged_in']:
            records = records + [{'id': 'codex_local_quota', 'label': 'Codex · 本机登录',
                                  'protocol': 'cli_codex', 'base_url': '', 'auth': {'mode': 'cli'},
                                  'builtin': True, 'configured': True, 'kind': 'cli', 'quota_only': True}]
    return records


def _codex(item, timeout, result):
    import tempfile
    import cli_codex
    import cli_adapter_common as common
    base = cli_codex.find_codex() or _local_codex_discovery()['command']
    if not base:
        raise ProbeError('没有找到 Codex 命令。')
    process = None
    try:
        process = common.JsonProcess(base + ['app-server', '--listen', 'stdio://'],
                                     tempfile.gettempdir(), common.isolated_environment())
        rpc = cli_codex.RPC(process, lambda *_: None,
                           lambda *_: {'error': {'code': -32601, 'message': 'Read-only quota query'}})
        rpc.call('initialize', {'clientInfo': {'name': 'model_workbench_quota', 'version': '0.1'}}, timeout)
        process.send({'method': 'initialized', 'params': {}})
        document = rpc.call('account/rateLimits/read', {}, timeout)
    except (OSError, RuntimeError, TimeoutError, ValueError):
        raise ProbeError('Codex 额度查询未完成，请检查本机 CLI 登录与网络后重试。') from None
    finally:
        if process:
            process.close()
    windows = parse_codex_limits(document)
    if not windows:
        result.update(status='unsupported', kind='web_only',
                      note='本机 Codex 未返回订阅窗口。',
                      link='https://chatgpt.com/codex/settings/usage')
        return
    result.update(status='ok', kind='windows', windows=windows, endpoint='account/rateLimits/read',
                  note='Codex 本机登录的订阅窗口。', account_key='codex')


def check(item, key=None, timeout=DEFAULT_TIMEOUT, adapter=None):
    """Probe one source record. Never raises; returns a stable result record.

    ``adapter`` overrides detection; it exists so tests can point a vendor
    adapter at a loopback stub that would otherwise read as a local source.
    """
    adapter = adapter or (adapter_for(item) if isinstance(item, dict) else 'unsupported')
    result = _base_result(item if isinstance(item, dict) else {}, adapter)
    if adapter in ('agy', 'kimi_code', 'codex', 'qoder'):
        result['account_key'] = adapter
    try:
        if not isinstance(item, dict) or not item.get('id'):
            raise ProbeError('来源记录无效。')
        if adapter == 'laozhang_image':
            _laozhang_card(result, timeout)
            return result
        if adapter == 'agy':
            _agy(item, AGY_TIMEOUT, result)
            return result
        if adapter == 'kimi_code':
            _kimi_code(item, timeout, result)
            return result
        if adapter == 'codex':
            _codex(item, timeout, result)
            return result
        if adapter == 'cli':
            result.update(status='unsupported', note='无独立额度接口，请查看原生 /usage。')
            if item.get('protocol') == 'cli_claude':
                result.update(kind='web_only', link='https://claude.ai/settings/usage')
            return result
        if adapter == 'qoder':
            result.update(status='unsupported', kind='web_only',
                          note='按 Credits 计费；/usage 仅在交互终端，每轮消耗显示在对话里。',
                          link='https://qoder.cn/pricing')
            return result
        if adapter == 'bailian':
            result['link'] = 'https://bailian.console.aliyun.com/'
            raise NoEndpoint('百炼无余额接口，请在控制台「费用用量」查看。')
        if adapter == 'local':
            result.update(status='unsupported', note='本机来源没有账户余额。')
            return result
        if key is None:
            key = providers.get_key(item['id'], expected=item)
        if not isinstance(key, str) or not key:
            raise ProbeError('该来源没有保存密钥。')
        if adapter == 'deepseek':
            _deepseek(item, key, timeout, result)
        elif adapter == 'openai':
            _openai(item, key, timeout, result)
        else:
            _relay(item, key, timeout, result)
        _attach_estimate(item, result)
        return result
    except NoEndpoint as error:
        # Not a failure: the account simply cannot be read with an API key.
        result.update(status='unsupported', note=_redact(str(error), key if isinstance(key, str) else ''))
        _attach_estimate(item, result)
        return result
    except ProbeError as error:
        result.update(status='unauthorized' if error.status in (401, 403) else 'error',
                      error=_redact(str(error), key if isinstance(key, str) else ''))
        if isinstance(key, str) and key and adapter in ('relay', 'deepseek', 'openai'):
            try:
                result['account_key'] = _credential_account(item, adapter, key)
            except ProbeError:
                pass
        _attach_estimate(item, result)
        return result
    except Exception as error:  # noqa: BLE001 - one bad source must not break the rest
        result.update(status='error', error='查询失败：' + _redact(type(error).__name__, ''))
        return result


def _attach_estimate(item, result):
    """Add the local monthly-grant estimate; a broken history read never fails the card."""
    try:
        value = estimate(item)
    except Exception as error:  # noqa: BLE001
        value = {'error': '本机用量读取失败：' + type(error).__name__} if isinstance(
            item, dict) and item.get('quota_estimate') else None
    if value:
        result['estimate'] = value


def _now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')


# --------------------------------------------------------------------------
# Sources and cache


def sources(records=None):
    """Owner and reference membership without reading credentials or probing."""
    items = [p for p in (records if records is not None else _quota_records()) if isinstance(p, dict) and p.get('id')]
    by_id = {p['id']: p for p in items}
    kimi_owner = next((p for p in items if not p.get('api_source_id')
                       and adapter_for(p) == 'kimi_code' and not providers.is_cli(p)), None)
    records = []
    for item in items:
        owner, seen = item, set()
        while owner.get('api_source_id') and owner['id'] not in seen:
            seen.add(owner['id'])
            linked = by_id.get(owner['api_source_id'])
            if linked is None:
                break
            owner = linked
        if owner.get('api_source_id'):
            continue  # broken/cyclic bindings do not create an invented account
        if kimi_owner and adapter_for(owner) == 'kimi_code':
            owner = kimi_owner
        adapter = adapter_for(owner)
        if adapter == 'local':
            continue
        parsed = urllib.parse.urlsplit(owner.get('base_url') or '')
        records.append({
            'id': item['id'],
            'label': item.get('label') or item.get('name') or item['id'],
            'host': (parsed.netloc or '').lower(),
            'protocol': owner.get('protocol') or '', 'cli': bool(providers.is_cli(item)),
            'adapter': adapter, 'owner_id': owner['id'], '_binding': _source_binding(owner),
        })
    return records


def _cache_path():
    return (_DATA / CACHE_FILE) if _DATA is not None else None


def _load_cache():
    """Read the previous run's snapshot; a missing or broken file is simply empty."""
    global _CACHE_AT
    path = _cache_path()
    if path is None or not path.is_file():
        return
    try:
        document = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return
    if not isinstance(document, dict) or document.get('version') != CACHE_VERSION:
        return
    results = document.get('results')
    if not isinstance(results, dict) or len(results) > 1000:
        return
    loaded = {}
    for identity, value in results.items():
        # Only our own record shape; anything else is treated as absent.
        if (isinstance(identity, str) and isinstance(value, dict)
                and value.get('id') == identity and isinstance(value.get('status'), str)):
            loaded[identity] = value
    updated_at = document.get('updated_at')
    with _LOCK:
        _CACHE.update(loaded)
        if isinstance(updated_at, str) and updated_at and not _CACHE_AT:
            _CACHE_AT = updated_at


def _save_cache():
    """Best-effort snapshot beside the workbench data; never fails a probe.

    Saves are serialized and the payload is taken inside the save lock, so the
    last writer always carries the newest results even when refreshes overlap.
    """
    path = _cache_path()
    if path is None:
        return
    with _SAVE_LOCK:
        with _LOCK:
            payload = {'version': CACHE_VERSION, 'updated_at': _CACHE_AT or None,
                       'results': {identity: dict(result) for identity, result in _CACHE.items()
                                   if isinstance(identity, str) and isinstance(result, dict)}}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(path.name + '.' + os.urandom(6).hex() + '.tmp')
            try:
                temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
        except (OSError, TypeError, ValueError):
            # A cache that cannot be written only costs one extra probe next launch.
            pass


def _store_result(result):
    global _CACHE_AT, _REVISION
    with _LOCK:
        if result.get('id'):
            _CACHE[result['id']] = result
        _CACHE_AT = _now()
        _REVISION += 1


def refresh(ids=None, timeout=DEFAULT_TIMEOUT):
    """Probe every source (or just ``ids``) and update the cache as each one answers.

    Sources are claimed per owner: a second call for other sources runs at the
    same time, while a source another call is already probing is not probed
    twice (that call's answer lands in the shared cache). Each finished source
    is visible to ``cached()`` immediately, so a slow one never hides the rest.
    """
    records = _quota_records()
    listed_before = sources()
    wanted = None if ids is None else {value for value in ids if isinstance(value, str)}
    owners = {row['owner_id'] for row in listed_before if wanted is None or row['id'] in wanted}
    with _LOCK:
        elsewhere = owners & _INFLIGHT
        claimed = owners - _INFLIGHT
        _INFLIGHT.update(claimed)
    targets = [item for item in records if isinstance(item, dict) and item.get('id') in claimed]
    try:
        if targets:
            from concurrent.futures import ThreadPoolExecutor, as_completed
            with ThreadPoolExecutor(max_workers=min(MAX_PARALLEL, len(targets))) as pool:
                futures = {pool.submit(check, item, None, timeout): item['id'] for item in targets}
                for future in as_completed(futures):
                    owner = futures[future]
                    try:
                        result = future.result()
                    except Exception as error:  # noqa: BLE001 - check() never raises; stay defensive
                        result = dict(_base_result(next(i for i in targets if i['id'] == owner), adapter_for(
                            next(i for i in targets if i['id'] == owner))), error='查询失败：' + type(error).__name__)
                    _store_result(result)
                    with _LOCK:
                        _INFLIGHT.discard(owner)
    finally:
        with _LOCK:
            _INFLIGHT.difference_update(claimed)
    if targets:
        _save_cache()
    records = _quota_records()
    listed = sources(records)
    owners = {item['id']: item for item in records if isinstance(item, dict) and item.get('id')}
    with _LOCK:
        snapshot = _snapshot_locked(listed, owners)
    # Some requested sources were already being probed by another refresh.
    snapshot['busy'] = bool(elsewhere)
    return snapshot


def _group_key(result):
    if result.get('identity_version') == IDENTITY_VERSION and result.get('account_key'):
        return result['account_key']
    return 'source|' + str(result.get('id'))


def _checked_timestamp(value):
    try:
        return datetime.fromisoformat(value).timestamp()
    except (ValueError, TypeError, OSError):
        return 0.0


def _public_result(result):
    result = {k: v for k, v in result.items() if k not in ('account_key', '_binding', 'identity_version')}
    if result.get('adapter') == 'laozhang_image':
        _laozhang_alert(result, laozhang_usage.threshold(_DATA))
    if _DATA and result.get('adapter')=='relay' and result.get('endpoint')=='/v1/usage':
        # Keep the wire-format cache intact. Only apply a user's exact host
        # override to wallet units, never globally convert USD or assume FX.
        try:
            policy=json.loads((Path(_DATA)/'quota-units.json').read_bytes())
        except (OSError,ValueError):
            policy={}
        if isinstance(policy,dict) and policy.get(result.get('host'))=='CNY':
            for field in ('balance','total','used','key_cost','key_actual_cost'):
                value=result.get(field)
                if isinstance(value,dict) and value.get('unit') in ('USD','$'):
                    result[field]=dict(value,reported_unit=value['unit'],unit='CNY')
            result['extra']=[*(result.get('extra') or []),'本机校准：此站 $ 面额按人民币原数记账。']
    # Existing snapshots may predate the CLI diagnostic redaction above.
    if result.get('adapter') == 'agy' and result.get('error'):
        diagnostic = result['error'].lower()
        if any(marker in diagnostic for marker in ('authentication required', 'oauth', 'not logged', 'unauthorized', 'log in', 'login')):
            result.update(status='unauthorized', error='本机 agy 尚未登录或登录已失效，请在电脑端登录后刷新。')
        elif 'https://' in diagnostic or 'http://' in diagnostic:
            result['error'] = 'agy /usage 没有返回额度，请检查本机登录或网络后再刷新。'
    timestamp = _checked_timestamp(result.get('checked_at'))
    age = max(0, int(datetime.now(timezone.utc).timestamp() - timestamp)) if timestamp else None
    reset_passed = any(_checked_timestamp(w.get('reset_at')) and
                       _checked_timestamp(w.get('reset_at')) < datetime.now(timezone.utc).timestamp()
                       for w in result.get('windows', []) if isinstance(w, dict))
    result['cache_age_seconds'] = age
    result['stale'] = age is None or age > CACHE_STALE_SECONDS or reset_passed
    return result


def _snapshot_locked(listed, owners=None):
    """One card per verified credential/account; references remain visible members."""
    known = {item['owner_id']: item for item in listed}
    # Deleted sources must not linger as stale cards.
    for stale in [key for key in _CACHE if key not in known]:
        del _CACHE[stale]
    accounts, index = [], {}
    for item in listed:
        result = _CACHE.get(item['owner_id'])
        if result and ((result.get('_binding') and result['_binding'] != item['_binding']) or
                       (result.get('adapter') and result['adapter'] != item['adapter'])):
            result = None
        member = {'id': item['id'], 'label': item['label'], 'owner_id': item['owner_id'],
                  'alias': item['id'] != item['owner_id']}
        group = _group_key(result) if result else 'source|' + item['owner_id']
        if group in index:
            account = accounts[index[group]]
            account['ids'].append(item['id'])
            account['members'].append(member)
            if item['owner_id'] not in account['probe_ids']:
                account['probe_ids'].append(item['owner_id'])
            if result and _checked_timestamp(result.get('checked_at')) > _checked_timestamp((account['result'] or {}).get('checked_at')):
                account['result'] = result
            continue
        index[group] = len(accounts)
        accounts.append({'ids': [item['id']], 'members': [member], 'result': result,
                         'probe_ids': [item['owner_id']],
                         'host': item['host'], 'adapter': item['adapter']})
    for account in accounts:
        result = account['result']
        if result is not None:
            public = _public_result(result)
            owner = (owners or {}).get(result.get('id'))
            if isinstance(owner, dict):
                if owner.get('quota_estimate'):
                    _attach_estimate(owner, public)
                else:
                    public.pop('estimate', None)
            account['result'] = public
    return {'accounts': accounts, 'updated_at': _CACHE_AT or None, 'revision': _REVISION,
            'refreshing': sorted(_INFLIGHT), 'collapsed': collapsed_cards()}


def cached():
    """Last known results grouped by account, without probing."""
    records = _quota_records()
    listed = sources(records)
    owners = {item['id']: item for item in records if isinstance(item, dict) and item.get('id')}
    with _LOCK:
        return _snapshot_locked(listed, owners)


# --------------------------------------------------------------------------
# Page preferences (collapsed cards)


def set_laozhang_threshold(value):
    global _REVISION
    with _LOCK:
        laozhang_usage.save_threshold(_DATA, value)
        _REVISION += 1
    return {'threshold_images': value}


def _prefs_path():
    return (_DATA / PREFS_FILE) if _DATA is not None else None


def collapsed_cards():
    """Card keys the user folded away; a missing or foreign file means none."""
    path = _prefs_path()
    if path is None or not path.is_file():
        return []
    try:
        document = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []
    keys = document.get('collapsed') if isinstance(document, dict) and document.get('version') == PREFS_VERSION else None
    if not isinstance(keys, list):
        return []
    return [key for key in keys[:MAX_COLLAPSED] if _valid_card_key(key)]


def _valid_card_key(key):
    return (isinstance(key, str) and 0 < len(key) <= MAX_CARD_KEY and key.split('|', 1)[0] in ('host', 'account')
            and '|' in key and not any(ord(c) < 32 for c in key))


def set_collapsed(key, value):
    """Fold or unfold one card (page-level key such as ``host|mdkj.lol``); returns the new list."""
    if not _valid_card_key(key):
        raise ValueError('额度卡片无效。')
    if not isinstance(value, bool):
        raise ValueError('收起状态无效。')
    path = _prefs_path()
    if path is None:
        raise ValueError('额度页尚未就绪。')
    with _SAVE_LOCK:
        keys = [k for k in collapsed_cards() if k != key]
        if value:
            keys.append(key)
        if len(keys) > MAX_COLLAPSED:
            raise ValueError('收起的卡片过多。')
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + '.' + os.urandom(6).hex() + '.tmp')
        try:
            temporary.write_text(json.dumps({'version': PREFS_VERSION, 'collapsed': keys}, ensure_ascii=False),
                                 encoding='utf-8')
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    return keys


# --------------------------------------------------------------------------
# One-time cycle-scoped adjustments for local estimates


def _adjustments_path():
    return (_DATA / ADJUSTMENTS_FILE) if _DATA is not None else None


def _valid_iso_date(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
        return False
    try:
        date.fromisoformat(value)
        return True
    except ValueError:
        return False


def period_adjustments(path=None):
    """One-time cycle-scoped USD adjustments keyed by source id; missing or foreign files read empty."""
    target = Path(path) if path is not None else _adjustments_path()
    if target is None or not target.is_file():
        return {}
    try:
        document = json.loads(target.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    if not isinstance(document, dict) or document.get('version') != ADJUSTMENTS_VERSION:
        return {}
    raw = document.get('adjustments')
    if not isinstance(raw, dict):
        return {}
    entries = {}
    for source_id, item in list(raw.items())[:MAX_ADJUSTMENTS]:
        if not isinstance(source_id, str) or not source_id or not isinstance(item, dict):
            continue
        period_start = item.get('period_start')
        delta = _number(item.get('delta_usd'))
        if not _valid_iso_date(period_start) or delta is None or not -100000 <= delta <= 100000 or abs(delta) < 1e-9:
            continue
        entries[source_id] = {'period_start': period_start, 'delta_usd': round(delta, 4)}
    return entries


def set_period_adjustment(source_id, period_start, delta_usd):
    """Persist or clear one source's beginning-of-month adjustment for a single reset cycle."""
    providers._id(source_id)
    path = _adjustments_path()
    if path is None:
        raise ValueError('额度页尚未就绪。')
    with _SAVE_LOCK:
        entries = period_adjustments(path)
        if delta_usd is None:
            entries.pop(source_id, None)
        else:
            delta = _number(delta_usd)
            if delta is None or not -100000 <= delta <= 100000:
                raise ValueError('月初修正须为 -100000 到 100000 美元。')
            if abs(delta) < 1e-9:
                entries.pop(source_id, None)
            else:
                if not _valid_iso_date(period_start):
                    raise ValueError('周期起始日期须为 YYYY-MM-DD。')
                entries[source_id] = {'period_start': period_start, 'delta_usd': round(delta, 4)}
        if len(entries) > MAX_ADJUSTMENTS:
            raise ValueError('月初修正项过多。')
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + '.' + os.urandom(6).hex() + '.tmp')
        try:
            temporary.write_text(json.dumps({'version': ADJUSTMENTS_VERSION, 'adjustments': entries},
                                            ensure_ascii=False, indent=2), encoding='utf-8')
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    return entries
