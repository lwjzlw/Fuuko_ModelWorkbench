"""Raw HTTPS text reader shared by hosts; callers own permissions and receipts."""
from __future__ import annotations

import re
import time
import urllib.error
import urllib.parse
import urllib.request

from ai_platform.contracts.tools import ToolError
from .common import SECRET_PATTERN
from .files import MAX_FILE

FETCH_RETRIES, FETCH_RETRY_INTERVAL = 2, 3
_CREDENTIAL_QUERY_KEY = re.compile(r'(?i)(?:api[_ -]?key|access[_ -]?token|password|secret|authorization)')


def _validate_url(url):
    """Check every outgoing hop without rewriting its path or query bytes."""
    if not isinstance(url, str) or not url:
        raise ToolError('url', '只允许不含凭据的 HTTPS URL。')
    try:
        target = urllib.parse.urlsplit(url)
        if (target.scheme != 'https' or not target.hostname
                or target.username is not None or target.password is not None):
            raise ValueError('invalid URL')
    except (ValueError, UnicodeError):
        raise ToolError('url', '只允许不含凭据的 HTTPS URL。') from None
    # Inspect percent-encoded equivalents, including nested URL parameters.
    # The original URL is still sent unchanged. Bound decoding work; unusually
    # deep encoding is refused rather than allowed to hide unchecked content.
    view, query = url, target.query
    for _ in range(16):
        if (SECRET_PATTERN.search(view) or any(_CREDENTIAL_QUERY_KEY.search(key)
                for key, _value in urllib.parse.parse_qsl(query))):
            raise ToolError('url_credential', 'URL 疑似包含凭据，已拒绝发送。')
        decoded = urllib.parse.unquote(view)
        if decoded == view:
            return
        view = decoded
        query = urllib.parse.unquote(query)
    raise ToolError('url', 'URL 编码层数过深，未发送请求。')


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        _validate_url(newurl)
        return super().redirect_request(request, fp, code, msg, headers, newurl)


def fetch_once(request):
    _validate_url(request.full_url)
    with urllib.request.build_opener(_SafeRedirect()).open(request, timeout=20) as response:
        kind = response.headers.get_content_type()
        if not (kind.startswith('text/') or kind in ('application/json', 'application/xml', 'application/javascript')):
            raise ToolError('content_type', 'URL 返回非文本内容。')
        raw = response.read(MAX_FILE + 1)
        return {'url': response.geturl(), 'status': response.status, 'content_type': kind,
                'text': raw[:MAX_FILE].decode(response.headers.get_content_charset() or 'utf-8', errors='replace'),
                'truncated': len(raw) > MAX_FILE}


def fetch_url(url, *, fetch_once_callback=None, retries=FETCH_RETRIES, retry_interval=FETCH_RETRY_INTERVAL):
    _validate_url(url)
    request = urllib.request.Request(url, headers={'User-Agent': 'ModelWorkbench/2.0',
                                                  'Accept': 'text/*,application/json,application/xml'})
    read = fetch_once_callback or fetch_once
    for attempt in range(retries + 1):
        try:
            return read(request)
        except urllib.error.HTTPError as error:
            status = error.code
            error.close()
            if status not in (408, 429, 500, 502, 503, 504) or attempt >= retries:
                raise ToolError('http', 'HTTP 请求失败（状态 ' + str(status) + '）'
                                + ('，已自动重试 ' + str(attempt) + ' 次' if attempt else '') + '。') from None
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt >= retries:
                raise ToolError('network', 'HTTPS 请求失败或超时'
                                + ('，已自动重试 ' + str(attempt) + ' 次' if attempt else '') + '。') from None
        time.sleep(retry_interval)


class HttpFetch:
    def fetch_url(self, url):
        return fetch_url(url, fetch_once_callback=self._fetch_once)

    def _fetch_once(self, request):
        return fetch_once(request)
