"""Bounded model previews; full, redacted receipts remain addressable on disk."""
import json

PREVIEW_THRESHOLD = 20000
MAX_PREVIEW_CHARS = 16000
READBACK_TOOLS = {'history_evidence', 'history_evidence_find', 'memory_get', 'delegation_read'}


def project(tools, name, payload, call_id):
    # read_file has its own bounded, contiguous pages and real byte cursors.
    # Directory/search results only have count limits, so still need projection.
    if name in READBACK_TOOLS or name in ('read_file', 'run_command', 'command_session'):
        return payload
    from work_plugins import _redact
    from context_state import safe_text
    redacted = _redact(payload)
    text = safe_text(json.dumps(redacted, ensure_ascii=False, allow_nan=False))
    if len(text) <= PREVIEW_THRESHOLD:
        return payload
    reference = tools.store.save_command_output(tools.chat_id, tools.provider, tools.model,
                                                   tools.assistant_message_id, call_id, payload)
    # The immutable storage is shared with command output; this host-owned field
    # distinguishes a full result envelope from command stdout/stderr data.
    view = {'ok': payload['ok'], 'truncated': True, 'full_result_evidence': reference,
            'total_chars': len(text), 'preview': '',
            'read_arguments': reference['read_arguments'],
            'note': '完整脱敏回执已保存。预览不代表全文；无需重跑原工具。'}
    if 'evidence' in payload:
        view['evidence'] = {'message_id': tools.assistant_message_id, 'call_id': call_id}
    error = redacted.get('error')
    if isinstance(error, dict):
        view['error'] = {key: error[key][:1000 if key == 'message' else 80]
                         for key in ('code', 'message') if isinstance(error.get(key), str)}
    result = redacted.get('result')
    if isinstance(result, dict):
        metadata = {key: result[key] for key in ('path', 'size', 'encoding', 'offset', 'next_offset',
            'has_more', 'source_sha256', 'file_version', 'exit_code', 'timed_out', 'isError', 'tool', 'pack') if key in result}
        if len(json.dumps(metadata, ensure_ascii=False)) < 3000: view['result_metadata'] = metadata
    # Bound the entire serialized envelope, including escaped error messages,
    # metadata, references and preview. A second truncation by the ledger must
    # never remove the only pointer to the original result.
    size = lambda: len(json.dumps(view, ensure_ascii=False, allow_nan=False))
    if size() > MAX_PREVIEW_CHARS:
        view.pop('result_metadata', None)
    if size() > MAX_PREVIEW_CHARS and 'error' in view:
        view['error']['message'] = '详细错误已保存，请按 read_arguments 回读。'
    if size() > MAX_PREVIEW_CHARS:
        raise ValueError('工具回执引用超过预览预算，未截断证据引用。')
    low, high = 0, 4000
    def preview(count):
        if not count:
            return ''
        head = (count * 3) // 4
        tail = count - head
        return text[:head] + '\n[中段省略；用 read_arguments 回读]\n' + text[-tail:]
    while low < high:
        middle = (low + high + 1) // 2
        view['preview'] = preview(middle)
        if size() <= MAX_PREVIEW_CHARS:
            low = middle
        else:
            high = middle - 1
    view['preview'] = preview(low)
    tools.invalidate_rule_visibility()
    return view
