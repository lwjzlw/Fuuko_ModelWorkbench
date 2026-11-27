"""Protocol-aware token accounting; missing upstream measurements stay unknown.

``normalize_usage`` consumes one response's usage object. ``summarize_usages``
consumes those normalized records, including an empty record for a response
without usage. ``known_totals`` only sums reported values; a top-level total is
available only when every request reported that field. This module never prices
tokens, estimates cache savings, or retains arbitrary upstream strings.
"""
from __future__ import annotations

import math


SCHEMA_VERSION = 1
FIELDS = ('input_tokens', 'output_tokens', 'cache_read_tokens',
          'cache_write_tokens', 'uncached_input_tokens')
MAX_SAFE_INTEGER = 2 ** 53 - 1
MAX_RAW_DEPTH = 4
MAX_RAW_ENTRIES = 128
PROTOCOLS = frozenset(('anthropic', 'chat_completions', 'responses'))
SEMANTICS = frozenset(('anthropic', 'openai', 'deepseek'))
_METADATA_VALUES = frozenset((*PROTOCOLS, *SEMANTICS, 'claude_messages'))
_METADATA_KEYS = ('usage_semantic', 'usage_source', 'semantic', 'source')
_NUMERIC_KEYS = (
    'input_tokens', 'output_tokens', 'prompt_tokens', 'completion_tokens',
    'total_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens',
    'cache_read_tokens', 'cache_write_tokens', 'cached_tokens',
    'cached_creation_tokens', 'cache_creation_tokens',
    'prompt_cache_hit_tokens', 'prompt_cache_miss_tokens',
    'claude_cache_creation_5_m_tokens', 'claude_cache_creation_1_h_tokens',
    'ephemeral_5m_input_tokens', 'ephemeral_1h_input_tokens',
    'text_tokens', 'audio_tokens', 'image_tokens', 'reasoning_tokens',
    'accepted_prediction_tokens', 'rejected_prediction_tokens',
)
_CONTAINER_KEYS = (
    'billing_usage', 'claude_usage', 'prompt_tokens_details',
    'input_tokens_details', 'completion_tokens_details',
    'output_tokens_details', 'cache_creation',
)


def _count(value):
    # bool is an int subclass; strings/fractions/non-finite numbers are not counts.
    if type(value) is int:
        return value if 0 <= value <= MAX_SAFE_INTEGER else None
    if type(value) is float and math.isfinite(value) and value.is_integer():
        return int(value) if 0 <= value <= MAX_SAFE_INTEGER else None
    return None


def sanitize_usage(raw):
    """Keep bounded, recognized token counts and fixed semantic enums only.

    Invalid measurements, unknown keys, arrays, model names, URLs, request IDs,
    and free-form metadata are discarded. Integral numeric values keep their
    value. Depth/entry bounds also handle cyclic or unusually nested inputs.
    """
    remaining = [MAX_RAW_ENTRIES]

    def clean(node, depth):
        if not isinstance(node, dict) or depth > MAX_RAW_DEPTH:
            return {}
        result = {}
        for key in _NUMERIC_KEYS:
            value = _count(node.get(key))
            if value is not None and remaining[0] > 0:
                result[key] = value
                remaining[0] -= 1
        for key in _METADATA_KEYS:
            value = node.get(key)
            if type(value) is str and value in _METADATA_VALUES and remaining[0] > 0:
                result[key] = value
                remaining[0] -= 1
        for key in _CONTAINER_KEYS:
            if remaining[0] <= 0:
                break
            if isinstance(node.get(key), dict) and depth < MAX_RAW_DEPTH:
                remaining[0] -= 1
                child = clean(node[key], depth + 1)
                if child:
                    result[key] = child
        return result

    return clean(raw, 0)


def _first(*values):
    return next((value for value in values if value is not None), None)


def _sum_known(*values):
    if any(value is None for value in values):
        return None
    return _count(sum(values))


def _difference(total, *parts):
    if total is None or any(part is None for part in parts):
        return None
    return _count(total - sum(parts))


def _empty():
    return dict.fromkeys(FIELDS)


def _cache_write(raw, details):
    return _first(
        details.get('cache_write_tokens'), details.get('cached_creation_tokens'),
        details.get('cache_creation_tokens'), raw.get('cache_write_tokens'),
        raw.get('cache_creation_input_tokens'),
        _sum_known(raw.get('claude_cache_creation_5_m_tokens'),
                   raw.get('claude_cache_creation_1_h_tokens')),
    )


def _anthropic(raw):
    values = _empty()
    creation = raw.get('cache_creation', {})
    values.update(
        uncached_input_tokens=raw.get('input_tokens'),
        output_tokens=raw.get('output_tokens'),
        cache_read_tokens=raw.get('cache_read_input_tokens'),
        cache_write_tokens=_first(
            raw.get('cache_creation_input_tokens'),
            _sum_known(creation.get('ephemeral_5m_input_tokens'),
                       creation.get('ephemeral_1h_input_tokens')),
            _sum_known(raw.get('claude_cache_creation_5_m_tokens'),
                       raw.get('claude_cache_creation_1_h_tokens')),
        ),
    )
    values['input_tokens'] = _sum_known(values['uncached_input_tokens'],
                                       values['cache_read_tokens'], values['cache_write_tokens'])
    return values


def _openai(raw, protocol, deepseek=False):
    values = _empty()
    responses = protocol == 'responses'
    details = raw.get('input_tokens_details' if responses else 'prompt_tokens_details', {})
    values['input_tokens'] = raw.get('input_tokens' if responses else 'prompt_tokens')
    values['output_tokens'] = raw.get('output_tokens' if responses else 'completion_tokens')
    values['cache_write_tokens'] = _cache_write(raw, details)
    if deepseek:
        values['cache_read_tokens'] = _first(raw.get('prompt_cache_hit_tokens'),
                                             details.get('cached_tokens'))
        values['uncached_input_tokens'] = raw.get('prompt_cache_miss_tokens')
        values['input_tokens'] = _first(values['input_tokens'],
            _sum_known(values['cache_read_tokens'], values['uncached_input_tokens']))
    else:
        values['cache_read_tokens'] = _first(details.get('cached_tokens'),
                                             details.get('cache_read_tokens'),
                                             raw.get('cache_read_tokens'))
    if values['uncached_input_tokens'] is None:
        values['uncached_input_tokens'] = _difference(values['input_tokens'],
            values['cache_read_tokens'], values['cache_write_tokens'])
    return values


def _outer(raw, protocol):
    semantic = raw.get('usage_semantic', raw.get('semantic'))
    if semantic == 'anthropic' or (semantic not in SEMANTICS and protocol == 'anthropic'):
        return _anthropic(raw), 'anthropic'
    if semantic == 'deepseek' or any(key in raw for key in ('prompt_cache_hit_tokens', 'prompt_cache_miss_tokens')):
        return _openai(raw, protocol, deepseek=True), 'deepseek'
    if semantic == 'openai' or protocol in ('chat_completions', 'responses'):
        # The protocol disambiguates Chat's completion_tokens from providers'
        # occasionally conflicting output_tokens compatibility aliases.
        chosen = protocol if protocol in ('chat_completions', 'responses') else (
            'chat_completions' if 'prompt_tokens' in raw else 'responses')
        return _openai(raw, chosen), 'openai'
    return _empty(), 'unknown'


def normalize_usage(raw, protocol):
    """Normalize one request, preferring explicitly nested Anthropic billing.

    input_tokens always means the full input. Anthropic input_tokens is the
    uncached portion, so the full total needs both cache fields. Missing cache
    measurements are never silently replaced with zero. Raw alias fields stay
    separate in the sanitized audit object and are never added to one another.
    """
    clean = sanitize_usage(raw)
    protocol = protocol if type(protocol) is str and protocol in PROTOCOLS else 'unknown'
    values, semantic = _outer(clean, protocol)
    source = 'usage'
    billing = clean.get('billing_usage', {}).get('claude_usage', {})
    if any(key in billing for key in ('input_tokens', 'output_tokens',
                                      'cache_read_input_tokens', 'cache_creation_input_tokens',
                                      'cache_creation')):
        authoritative = _anthropic(billing)
        # An explicitly semantic billing layer wins. Fill only missing fields
        # from the outer protocol, never add duplicate counts from two layers.
        values = {key: _first(authoritative[key], values[key]) for key in FIELDS}
        semantic, source = 'anthropic', 'billing_usage.claude_usage'
        values['input_tokens'] = _first(values['input_tokens'],
            _sum_known(values['uncached_input_tokens'], values['cache_read_tokens'], values['cache_write_tokens']))
        values['uncached_input_tokens'] = _first(values['uncached_input_tokens'],
            _difference(values['input_tokens'], values['cache_read_tokens'], values['cache_write_tokens']))
    return {'schema_version': SCHEMA_VERSION, 'protocol': protocol,
            'semantic': semantic, 'source': source, **values, 'raw': clean}


def summarize_usages(records):
    """Aggregate normalized request records with per-field coverage.

    Include a record even when that request supplied no usage. Non-dict records
    count as unknown requests. No records means all totals are None. For partial
    coverage consult known_totals plus reported_requests, not a complete total.
    """
    totals = dict.fromkeys(FIELDS, 0)
    coverage = dict.fromkeys(FIELDS, 0)
    requests = usage_reported = cache_reported = 0
    for record in records:
        requests += 1
        values = {key: _count(record.get(key)) if isinstance(record, dict) else None for key in FIELDS}
        usage_reported += any(value is not None for value in values.values())
        cache_reported += any(values[key] is not None for key in ('cache_read_tokens', 'cache_write_tokens'))
        for key, value in values.items():
            if value is not None:
                coverage[key] += 1
                totals[key] += value
    known = {key: _count(totals[key]) if coverage[key] else None for key in FIELDS}
    complete = {key: known[key] if requests and coverage[key] == requests else None for key in FIELDS}
    return {'schema_version': SCHEMA_VERSION, 'requests': requests,
            'usage_reported_requests': usage_reported, 'cache_reported_requests': cache_reported,
            **complete, 'known_totals': known, 'reported_requests': coverage,
            'overflow_fields': [key for key in FIELDS if coverage[key] and known[key] is None]}
