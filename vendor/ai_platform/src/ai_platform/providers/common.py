"""Stateless URL, redaction and SSE framing shared by interface profiles."""
from __future__ import annotations
import urllib.parse
import urllib.request

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def normalize_base_url(value):
    """Validate a base address without rewriting its explicit API path.

    Hosts may apply additional policy (endpoint suffixes, control characters,
    restricted ports) before or after this shared HTTPS/loopback boundary.
    """
    if not isinstance(value, str) or len(value) > 2048 or '\x00' in value or not value.strip():
        raise ValueError('base_url无效。')
    value = value.rstrip('/')
    try:
        parsed = urllib.parse.urlsplit(value)
        _ = parsed.port
    except ValueError:
        raise ValueError('base_url 格式无效。') from None
    local = parsed.hostname in ('localhost', '127.0.0.1', '::1')
    if (not parsed.hostname or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment or any(c.isspace() for c in value)
            or (parsed.scheme != 'https' and not (parsed.scheme == 'http' and local))):
        raise ValueError('base_url 须为无凭据 HTTPS 地址；仅本机回环允许 HTTP。')
    return value

def endpoint_url(base_url, path):
    """A root URL defaults to /v1; any explicit path is the exact API prefix."""
    base_url = normalize_base_url(base_url)
    if not isinstance(path, str) or not path.startswith('/v1/') or any(char in path for char in ('?', '#')):
        raise ValueError('API 端点路径无效。')
    parsed = urllib.parse.urlsplit(base_url)
    prefix = base_url if parsed.path else base_url + '/v1'
    # DeepSeek documents /anthropic as its Messages base; that base contains
    # a further /v1 segment on the wire. Keep every other explicit prefix exact.
    if (parsed.scheme == 'https' and parsed.hostname == 'api.deepseek.com'
            and parsed.port in (None, 443) and parsed.path == '/anthropic'):
        prefix += '/v1'
    return prefix + path[3:]

def redact(value, key):
    if not key: return value
    if isinstance(value, str): return value.replace(key, '[REDACTED]')
    if isinstance(value, list): return [redact(item, key) for item in value]
    if isinstance(value, dict): return {redact(k, key): redact(v, key) for k, v in value.items()}
    return value

def sse_payload(lines):
    """Join only data: fields; do not parse JSON or interpret terminal events."""
    return b'\n'.join(line.rstrip(b'\r\n')[5:].lstrip(b' ')
                      for line in lines if line.startswith(b'data:'))
