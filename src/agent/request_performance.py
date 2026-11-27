"""Content-free numeric telemetry and a per-attempt transport collector."""
from contextlib import contextmanager
from contextvars import ContextVar
import re
import time

from ai_platform_bridge import load_platform
load_platform()
from ai_platform.providers.diagnostics import (
    REASONS, PHASES, safe_request_id, safe_param, clean_diagnostics, gateway_timing,
)

NUMERIC_FIELDS = frozenset(('prepare_ms', 'pack_ms', 'measure_ms', 'checkpoint_ms',
    'serialize_ms', 'headers_ms', 'first_byte_ms', 'first_body_ms', 'response_text_available_ms', 'http_ms', 'parse_ms',
    'request_bytes', 'response_bytes', 'usage_seq', 'gateway_prepare_ms',
    'gateway_route_ms', 'gateway_selection_ms', 'gateway_upstream_headers_ms'))
TOKEN_FIELDS = frozenset(('input_tokens', 'output_tokens', 'cache_read_tokens',
                         'cache_write_tokens', 'uncached_input_tokens'))
_current = ContextVar('request_performance_collector', default=None)


def milliseconds(start):
    return max(0, round((time.monotonic() - start) * 1000))


def clean_performance(value):
    if not isinstance(value, dict): return {}
    clean = {key: item for key, item in value.items()
             if key in NUMERIC_FIELDS and type(item) is int and 0 <= item <= 10**12}
    usage = value.get('usage')
    if isinstance(usage, dict):
        tokens = {key: item for key, item in usage.items()
                  if key in TOKEN_FIELDS and type(item) is int and 0 <= item <= 2**53-1}
        if tokens: clean['usage'] = tokens
    return clean


def clean_checkpoint_details(value):
    if not isinstance(value, dict): return {}
    fields = {'count', 'request_chars_before', 'request_chars_after', 'gain_chars',
              'input_tokens_before', 'input_tokens_after', 'gain_tokens',
              'gain_percent', 'receipt_count', 'indexed_receipts', 'omitted_result_chars'}
    clean = {k: v for k, v in value.items() if k in fields and type(v) is int
             and 0 <= v <= (100 if k == 'gain_percent' else 10**12)}
    if value.get('reason') in ('soft_budget', 'hard_budget'): clean['reason'] = value['reason']
    if value.get('trigger') == 'provider_overflow': clean['trigger'] = 'provider_overflow'
    return clean










@contextmanager
def collecting(callback):
    token = _current.set(callback)
    try: yield
    finally: _current.reset(token)


def report(value):
    callback = _current.get()
    if callback is not None:
        try: callback({**clean_performance(value), 'diagnostics': clean_diagnostics(value.get('diagnostics'))})
        except Exception: pass
