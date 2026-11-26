"""Content-free protocol diagnostics; no collector or application state."""
import re

REASONS = frozenset(('context_length', 'tool_sequence', 'invalid_parameter',
    'unsupported_model', 'authentication', 'permission', 'rate_limit', 'upstream_error', 'unknown'))
PHASES = frozenset(('connection_or_headers', 'connection_or_send', 'response_headers',
                   'response_body', 'http_error_body', 'response_complete'))

def safe_request_id(value, key=''):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,100}', value): return None
    if (key and key in value) or re.search(r'(?i)(?:sk[-_]|ghp_|github_pat_|xox[baprs]-)', value): return None
    return value

def safe_param(value):
    if not isinstance(value, str) or len(value) > 160: return None
    parts = re.sub(r'\[(\d+)\]', r'.\1', value).split('.')
    allowed = {'messages', 'input', 'content', 'tools', 'tool_choice', 'model', 'max_tokens',
               'max_output_tokens', 'temperature', 'top_p', 'stream', 'thinking', 'type',
               'id', 'tool_use_id', 'call_id', 'name', 'arguments', 'function', 'parameters',
               'input_schema', 'system', 'instructions', 'output', 'response_format'}
    if not parts or parts[0] not in allowed: return None
    if all(p in allowed or (p.isascii() and p.isdigit() and len(p) <= 6) for p in parts): return value
    return None

def clean_diagnostics(value):
    if not isinstance(value, dict): return {}
    clean = {}
    for key, allowed in (('reason', REASONS), ('phase', PHASES),
                         ('response_kind', {'json', 'sse', 'unknown'})):
        if isinstance(value.get(key), str) and value[key] in allowed: clean[key] = value[key]
    for key in ('request_bytes', 'response_bytes', 'http_ms'):
        if type(value.get(key)) is int and 0 <= value[key] <= 10**12: clean[key] = value[key]
    for key, validate in (('param', safe_param), ('request_id', safe_request_id)):
        item = validate(value.get(key))
        if item is not None: clean[key] = item
    identity = value.get('gateway_request_id')
    if isinstance(identity, str) and re.fullmatch(r'[a-f0-9]{32}', identity): clean['gateway_request_id'] = identity
    return clean

def gateway_timing(headers):
    # Fixed Server-Timing metric names only; descriptions and unknown values vanish.
    names = {'route': 'gateway_route_ms', 'selection': 'gateway_selection_ms',
             'prepare': 'gateway_prepare_ms', 'upstream_headers': 'gateway_upstream_headers_ms'}
    result = {}
    raw = headers.get('Server-Timing', '')
    if not isinstance(raw, str) or len(raw) > 2048: return result
    for metric in raw.split(','):
        match = re.fullmatch(r'\s*([a-z_]+)\s*;\s*dur=(\d+(?:\.\d{1,6})?)\s*', metric)
        if match and match[1] in names:
            duration = float(match[2])
            if duration <= 10**12: result[names[match[1]]] = round(duration)
    return result
