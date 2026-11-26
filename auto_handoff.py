"""Host-owned automatic handoff settings and bounded context-pressure policy.

Counts are local conservative estimates, never provider token measurements.
This module never calls a model or reads credentials.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import threading
import uuid

THRESHOLD_RATIO = 0.85
_SETTINGS_LOCK = threading.RLock()


def get_settings(data_dir):
    path = Path(data_dir) / 'auto_handoff_settings.json'
    with _SETTINGS_LOCK:
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            data = {}
    enabled = data.get('auto_enabled') if isinstance(data, dict) else None
    return {'auto_enabled': enabled if type(enabled) is bool else True,
            'threshold_ratio': THRESHOLD_RATIO}


def update_settings(data_dir, body):
    if not isinstance(body, dict) or set(body) != {'auto_enabled'} or type(body['auto_enabled']) is not bool:
        raise ValueError('自动接续设置仅接受 auto_enabled 布尔值。')
    directory = Path(data_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / 'auto_handoff_settings.json'
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    with _SETTINGS_LOCK:
        try:
            with temporary.open('x', encoding='utf-8', newline='\n') as handle:
                json.dump(body, handle, ensure_ascii=False)
                handle.write('\n')
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            if temporary.exists():
                temporary.unlink()
        return get_settings(data_dir)


def decide(*, input_chars, context_chars=None, input_token_estimate=None,
           context_window_tokens=0, output_tokens=0, input_token_limit=None, omitted_messages=0,
           threshold=THRESHOLD_RATIO, enabled=True):
    """Trigger before truncation, or at 85% of the available input budget.

    Callers include system text, current turn, memory and tool schemas in
    input counts. The token ratio reserves the configured output budget;
    a missing token estimate stays unknown rather than being treated as zero.
    omitted_messages excludes history already covered by an installed handoff.
    """
    values = (input_chars, context_window_tokens, output_tokens, omitted_messages)
    if any(type(value) is not int or value < 0 for value in values):
        raise ValueError('自动接续预算无效。')
    if context_chars is not None and (type(context_chars) is not int or context_chars < 1):
        raise ValueError('自动接续字符后备预算无效。')
    if input_token_limit is not None and (type(input_token_limit) is not int or input_token_limit < 0):
        raise ValueError('自动接续输入 token 预算无效。')
    if input_token_estimate is not None and (type(input_token_estimate) is not int or input_token_estimate < 0):
        raise ValueError('自动接续输入估算无效。')
    if type(enabled) is not bool or isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not 0 < threshold < 1:
        raise ValueError('自动接续阈值无效。')
    token_mode = input_token_limit is not None or bool(context_window_tokens)
    if not token_mode and context_chars is None:
        raise ValueError('未知模型缺少上下文预算。')
    char_ratio = None if token_mode else input_chars / context_chars
    token_ratio = None
    if token_mode and input_token_estimate is not None:
        available = input_token_limit if input_token_limit is not None else max(0, context_window_tokens - output_tokens)
        token_ratio = input_token_estimate / available if available > 0 else 1.0
    ratio = token_ratio if token_mode else char_ratio
    reason = ('disabled' if not enabled else 'history_omitted' if omitted_messages
              else 'estimate_unknown' if ratio is None else 'threshold' if ratio >= threshold else 'below_threshold')
    return {'needed': enabled and (omitted_messages > 0 or ratio is not None and ratio >= threshold),
            'reason': reason, 'ratio': ratio, 'char_ratio': char_ratio,
            'token_ratio': token_ratio, 'threshold_ratio': threshold,
            'budget_mode': 'tokens' if token_mode else 'characters'}
