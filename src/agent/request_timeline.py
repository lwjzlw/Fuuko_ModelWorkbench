"""Content-free request timing records, independent of provider usage counters."""
from datetime import datetime

STAGES = {'start', 'complete', 'error', 'retry'}


def clean_event(event):
    if not isinstance(event, dict) or event.get('stage') not in STAGES:
        raise ValueError('请求时间线阶段无效。')
    clean = {'stage': event['stage']}
    for key, low, high in (('seq', 1, 50000), ('step', 1, 512),
                           ('request_seq', 1, 1024), ('attempt', 1, 100),
                           ('elapsed_ms', 0, 10**12)):
        value = event.get(key)
        if type(value) is not int or not low <= value <= high:
            raise ValueError('请求时间线计数无效。')
        clean[key] = value
    stamp = event.get('timestamp')
    if not isinstance(stamp, str) or len(stamp) > 40:
        raise ValueError('请求时间线时间无效。')
    try:
        parsed = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
        if parsed.utcoffset() is None or parsed.utcoffset().total_seconds() != 0:
            raise ValueError()
    except ValueError:
        raise ValueError('请求时间线须使用 UTC 时间。') from None
    clean['timestamp'] = parsed.isoformat()
    status = event.get('http_status')
    clean['http_status'] = status if type(status) is int and 100 <= status <= 599 else None
    # Never retain provider text or unknown codes (they may contain content).
    code = event.get('error_code')
    clean['error_code'] = code if code in SAFE_ERROR_CODES else ('unexpected_error' if code else None)
    from request_performance import clean_performance, clean_diagnostics
    for field, sanitizer in (('performance', clean_performance), ('diagnostics', clean_diagnostics)):
        value = sanitizer(event.get(field))
        if value: clean[field] = value
    return clean


SAFE_ERROR_CODES = {'timeout', 'tls', 'connection_closed', 'connection_reset', 'dns',
                    'connection_refused', 'network', 'http_error', 'redirect_refused',
                    'response_format', 'response_size', 'response_status', 'api_error',
                    'sse_error', 'sse_format', 'sse_incomplete', 'empty_response',
                    'tool_arguments', 'tool_call', 'unexpected_error'}


def summarize(records):
    if not records:
        return None
    attempts = {}
    for event in records:
        attempts[(event['request_seq'], event['attempt'])] = event
    return {'requests': len({row['request_seq'] for row in records}),
            'attempts': len(attempts),
            'elapsed_ms': sum(row['elapsed_ms'] for row in attempts.values()),
            'errors': sum(row['stage'] == 'error' for row in records),
            'last': records[-1], 'recent': records[-20:], 'events': len(records)}
