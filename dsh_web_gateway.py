"""DSH networking: credentials stay in the registered service plugin."""
from types import SimpleNamespace
import urllib.parse
import urllib.request

LOOPBACK_BYPASS = ('localhost', '127.0.0.1', '::1', '[::1]')


def network_environment(env, proxies=None):
    """Child-only explicit local system proxy; no OS changes, no PAC guessing."""
    result = dict(env)
    if proxies is None:
        try:
            proxies = getattr(urllib.request, 'getproxies_registry', lambda: {})()
        except OSError:
            proxies = {}
    for scheme in ('http', 'https'):
        raw = proxies.get(scheme, '')
        try:
            p = urllib.parse.urlsplit(raw)
            valid = (p.scheme in ('http', 'https') and p.hostname in LOOPBACK_BYPASS
                     and p.username is None and p.password is None and p.port is not None
                     and 1 <= p.port <= 65535 and p.path in ('', '/') and not p.query and not p.fragment
                     and not any(ord(c) <= 32 for c in raw))
        except (ValueError, TypeError):
            valid = False
        if valid:
            result[scheme + '_proxy'] = result[scheme.upper() + '_PROXY'] = raw
    bypass = []
    for value in (result.get('no_proxy', ''), result.get('NO_PROXY', ''), ','.join(LOOPBACK_BYPASS)):
        for host in value.split(','):
            if host.strip() and host.strip() not in bypass:
                bypass.append(host.strip())
    result['no_proxy'] = result['NO_PROXY'] = ','.join(bypass)
    return result


def search_handler(request):
    """Lazy full-mode adapter; only the shared plugin resolves and uses auth."""
    def search(body):
        if request.get('mode', 'full') != 'full':
            raise ValueError('DSH network tools require full mode')
        if not isinstance(body, dict) or set(body) - {'query', 'count', 'need_content'}:
            raise ValueError('Invalid search request')
        query, count = body.get('query'), body.get('count', 5)
        if (not isinstance(query, str) or not query.strip() or len(query) > 128 or '\x00' in query
                or type(count) is not int or not 1 <= count <= 10 or body.get('need_content', False) is not False):
            raise ValueError('Invalid search bounds')
        import local_settings
        import plugin_deepseek_web
        from ai_platform.tools.services import ToolServiceStore
        native = SimpleNamespace(mode='full', tool_services=ToolServiceStore(
            local_settings.tool_services_dir(request['data_dir'])))
        result = plugin_deepseek_web.call(native, 'deepseek_search', {'query': query, 'limit': count})
        return {'results': result['results']}
    return search


def fetch_handler(request):
    """Fixed registered Fetch service; local/private URLs remain rejected."""
    def fetch(body):
        if request.get('mode', 'full') != 'full':
            raise ValueError('DSH network tools require full mode')
        if not isinstance(body, dict) or set(body) != {'url'}:
            raise ValueError('Invalid fetch request')
        import local_settings
        import plugin_deepseek_web
        from ai_platform.tools import web
        from ai_platform.tools.services import ToolServiceStore
        # The existing reader rejects credentials, non-HTTPS, nonstandard ports,
        # local names and nonpublic IP literals before any billed request.
        url, _ = web._target(body['url'])
        native = SimpleNamespace(mode='full', tool_services=ToolServiceStore(
            local_settings.tool_services_dir(request['data_dir'])))
        result = plugin_deepseek_web.call(native, 'deepseek_fetch', {'url': url, 'max_chars': 40000})
        content = result['content']
        if result.get('truncated'):
            content += '\n\n[MW: source content truncated; use a narrower page URL for more detail.]'
        # DSH's remote provider uses statusCode=200 for API success. Explicitly
        # retain the shared service's distinction from the unknown target status.
        return {'content': '[External reference; target HTTP status unknown; Markdown, not raw source.]\n\n' + content}
    return fetch
