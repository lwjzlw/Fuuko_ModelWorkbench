"""One bounded, tools-free handoff request; no retry, history replay or execution."""
from __future__ import annotations
if __name__ == '__main__':  # run by path: the other module folders (see mw_paths.py) become importable
    import sys as _sys, pathlib as _pathlib; _sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
    import mw_paths  # noqa: E402,F401

import hashlib
import json
from pathlib import Path
import re
import sys

import providers
import transport
from usage_stats import normalize_usage, summarize_usages
from token_estimation import estimate_text

MAX_INPUT_CHARS = 120000
# IPC resource protection, independent of any model context window. Match the
# main worker's envelope allowance; do not reintroduce a 1 MB summary ceiling.
MAX_STDIN_BYTES = 40 * 1024 * 1024
MAX_OUTPUT_CHARS = 30000
MAX_OUTPUT_TOKENS = 32768
_STOP_REASONS = frozenset(('unknown', 'stop', 'length', 'max_tokens', 'incomplete', 'completed',
    'end_turn', 'stop_sequence', 'tool_calls', 'function_call', 'tool_use', 'pause_turn',
    'content_filter', 'refusal', 'insufficient_system_resource', 'aborted'))


def summary_input_token_limit(item, model):
    """Public material allowance after the actual summary system/output.

    The body is counted as a JSON string by capture/material_for. A separate
    2048-token allowance covers protocol framing/options; the runtime checks
    the complete real wire payload again before sending. Unknown windows use
    the long-context assumption; only a source configured with legacy
    context_chars (no window) returns None here.
    """
    from handoff import SUMMARY_SYSTEM, serialize
    output = min(MAX_OUTPUT_TOKENS, providers.output_budget(item))
    policy = providers.context_policy(item, model, output_tokens=output)
    if not policy['window_tokens']:
        return None
    return max(0, policy['available_input_tokens']
               - estimate_text(serialize(SUMMARY_SYSTEM), model) - 2048)


def safe_diagnostics(value=None):
    """Fixed enums and counts only; never persist upstream text or thinking."""
    value = value if isinstance(value, dict) else {}
    status, stop = value.get('status'), value.get('stop_reason')
    def count(name, maximum):
        number = value.get(name)
        return number if type(number) is int and 0 <= number <= maximum else None
    return {'status': status if type(status) is str and status in ('complete', 'incomplete') else 'unknown',
            'stop_reason': stop if type(stop) is str and stop in _STOP_REASONS else 'unknown',
            'visible_text_chars': count('visible_text_chars', 8 * 1024 * 1024),
            'output_budget': count('output_budget', MAX_OUTPUT_TOKENS)}


def source_fingerprint(provider, model):
    item = providers.effective_provider(providers.get_provider(provider), model)
    return hashlib.sha256(json.dumps(item, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()


def checked_request(value):
    from store import _selection
    if not isinstance(value, dict) or set(value) != {'data_dir', 'provider', 'model', 'source_fingerprint', 'model_input'}:
        raise ValueError('接续输入格式无效。')
    _selection(value['provider'], value['model'])
    if '*' in value['model']:
        raise ValueError('接续需要精确模型名。')
    directory = value['data_dir']
    if not isinstance(directory, str) or len(directory) > 4096 or '\x00' in directory or not Path(directory).is_absolute():
        raise ValueError('接续数据目录无效。')
    if not isinstance(value['source_fingerprint'], str) or not re.fullmatch('[0-9a-f]{64}', value['source_fingerprint']):
        raise ValueError('接续来源绑定无效。')
    if not isinstance(value['model_input'], str) or not value['model_input'].strip():
        raise ValueError('接续输入为空或无效。')
    if len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8')) > MAX_STDIN_BYTES:
        raise ValueError('接续输入超过传输预算。')
    return value


class _SingleRequestServices(transport._WorkbenchSessionServices):
    def __init__(self, binding):
        self.binding = binding
        self.requests = 0

    def _check_binding(self):
        value = self.binding
        if source_fingerprint(value['provider'], value['model']) != value['source_fingerprint']:
            raise ValueError('接续来源已变化。')

    def resolve_provider(self, provider, model):
        self._check_binding()
        return super().resolve_provider(provider, model)

    def get_key(self, provider, *, expected):
        self._check_binding()
        return super().get_key(provider, expected=expected)

    def empty_response_retries(self, item):
        return 0

    def request(self, item, path, payload, *, key, **options):
        self._check_binding()
        if self.requests or any(name in payload for name in ('tools', 'functions', 'previous_response_id', 'conversation')):
            raise ValueError('接续请求不允许工具、历史重放或再次发送。')
        if payload.get('model') != self.binding['model']:
            raise ValueError('接续模型绑定无效。')
        self.requests += 1
        # NativeSession performs request_budget on the exact wire payload first.
        # The transport primitive performs precisely one HTTP request.
        timeout = item.get('timeout_seconds', 0)
        return transport._request(item, path, payload, key=key,
                                  timeout_seconds=min(timeout, 300) if timeout else 300)


def run(request):
    request = checked_request(request)
    transport.configure(request['data_dir'])
    from handoff import SUMMARY_SYSTEM
    services = _SingleRequestServices(request)
    usage_records, raw_usage = [], []

    def metering(raw, protocol):
        # The token-only sanitizer discards explicit paid amounts. Use the
        # same amount/unit allowlist as a normal native request over IPC.
        raw_usage.append(services.sanitize_usage(raw))
        usage_records.append(normalize_usage(raw, protocol))

    protocol = 'unknown'
    diagnostics = safe_diagnostics()
    try:
        services._check_binding()
        item = providers.effective_provider(providers.get_provider(request['provider']), request['model'])
        if summary_input_token_limit(item, request['model']) is None and len(request['model_input']) > MAX_INPUT_CHARS:
            raise ValueError('未知模型的接续输入超过字符备用预算。')
        protocol = item['protocol']
        output_budget = min(MAX_OUTPUT_TOKENS, providers.output_budget(item))
        diagnostics['output_budget'] = output_budget
        session = transport._session_runtime.NativeSession(request['provider'], request['model'],
            [{'role': 'user', 'content': request['model_input']}], SUMMARY_SYSTEM,
            tools=[], max_tokens=output_budget, usage_listener=metering, services=services)
        result = session.step()
        text = result.get('text')
        diagnostics = safe_diagnostics({'status': result.get('status'), 'stop_reason': result.get('stop_reason'),
            'visible_text_chars': len(text) if isinstance(text, str) else None, 'output_budget': output_budget})
        services._check_binding()
        if result.get('status') != 'complete' or result.get('calls') or not isinstance(text, str) or not text.strip() or len(text) > MAX_OUTPUT_CHARS:
            raise ValueError('接续模型输出未完整完成。')
        summary = json.loads(text)
        if not isinstance(summary, dict) or set(summary) != {'schema_version', 'items'} or summary['schema_version'] != 1:
            raise ValueError('接续摘要格式无效。')
        # Exact quotes, allowed sections and usefulness are validated by HandoffStore.ready.
        answer = {'ok': True, 'derived_summary': summary}
    except Exception as exc:
        answer = {'ok': False, 'error': '接续模型调用或结果校验未完成；原历史保留。',
                  'error_type': type(exc).__name__[:80]}
    answer.update(protocol=protocol, diagnostics=diagnostics, usage=raw_usage[-1] if raw_usage else {},
                  usage_summary=summarize_usages(usage_records),
                  usage_state='reported' if any(any(row.get(k) is not None for k in ('input_tokens', 'output_tokens')) for row in usage_records) else 'unknown')
    return answer


def main():
    try:
        raw = sys.stdin.buffer.read(MAX_STDIN_BYTES + 1)
        if len(raw) > MAX_STDIN_BYTES:
            raise ValueError('接续输入过长。')
        answer = run(json.loads(raw.decode('utf-8')))
    except Exception as exc:
        answer = {'ok': False, 'error': '接续输入或调用未完成；原历史保留。',
                  'error_type': type(exc).__name__[:80], 'usage': {}, 'usage_state': 'unknown',
                  'diagnostics': safe_diagnostics()}
    # stdin/stdout form a UTF-8 JSON protocol even on a legacy Windows console.
    sys.stdout.buffer.write((json.dumps(answer, ensure_ascii=False, allow_nan=False) + '\n').encode('utf-8'))
    sys.stdout.buffer.flush()
    return 0 if answer['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
