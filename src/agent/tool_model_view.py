"""Small model-facing receipts; canonical ledger/UI records stay unchanged.

Only known bookkeeping fields are omitted. Paths, versions, pagination,
command state, failures, rules and recoverable evidence remain explicit.
"""
from __future__ import annotations

VIEW_TOOLS = frozenset(('read_file', 'write_file', 'edit_file',
                        'run_command', 'command_session'))
_CAPTURE_ENCODING = 'UTF-8；无效或被上限截断的字节序列以替换字符表示'
_ARCHIVED_NOTICE = '已保存本次可见 stdout/stderr；需要细节时用 history_evidence/find 按引用回读。'
_COMMAND_KEYS = frozenset(('stdout', 'stderr', 'exit_code', 'timed_out', 'truncated',
    'cancelled', 'running', 'session_id', 'elapsed_seconds', 'launch_context', 'launch',
    'output_capture', 'output_archived', 'output_notice', 'output_evidence'))


def _successful_command(result):
    # Unknown result shapes and nonterminal states are deliberately not compacted.
    return (not (result.keys() - _COMMAND_KEYS)
            and all(isinstance(result.get(key, ''), str) for key in ('stdout', 'stderr'))
            and type(result.get('exit_code')) is int and result['exit_code'] == 0
            and all(result.get(key, False) is False for key in ('running', 'timed_out', 'cancelled'))
            and type(result.get('truncated', False)) is bool)


def _complete_archive(result):
    """Recognise only the current, fully captured and addressable archive shape."""
    capture, evidence = result.get('output_capture'), result.get('output_evidence')
    if result.get('output_archived') is not True or not isinstance(capture, dict) or not isinstance(evidence, dict):
        return False
    if (set(capture) != {'complete', 'streams', 'encoding', 'limit_bytes_per_stream'}
            or capture['complete'] is not True or capture['encoding'] != _CAPTURE_ENCODING
            or type(capture['limit_bytes_per_stream']) is not int
            or capture['limit_bytes_per_stream'] != 4194304):
        return False
    streams = capture['streams']
    if not isinstance(streams, dict) or set(streams) != {'stdout', 'stderr'}:
        return False
    for row in streams.values():
        if (not isinstance(row, dict)
                or set(row) != {'total_bytes', 'captured_bytes', 'eof', 'read_error', 'limit_reached'}
                or row['eof'] is not True or row['read_error'] is not False or row['limit_reached'] is not False
                or type(row['total_bytes']) is not int or type(row['captured_bytes']) is not int
                or not 0 <= row['total_bytes'] == row['captured_bytes'] <= capture['limit_bytes_per_stream']):
            return False
    if set(evidence) != {'kind', 'message_id', 'call_id', 'source_sha256', 'total_chars', 'stored_bytes', 'read_arguments'}:
        return False
    args = evidence['read_arguments']
    if (evidence['kind'] != 'command_output' or not isinstance(args, dict)
            or set(args) != {'message_id', 'call_id', 'offset', 'limit', 'expected_sha256'}):
        return False
    for key, arg_key in (('message_id', 'message_id'), ('call_id', 'call_id'), ('source_sha256', 'expected_sha256')):
        if not isinstance(evidence[key], str) or not evidence[key] or evidence[key] != args[arg_key]:
            return False
    digest = evidence['source_sha256']
    return (len(digest) == 64 and all(ch in '0123456789abcdef' for ch in digest)
            and type(args['offset']) is int and args['offset'] == 0
            and type(args['limit']) is int and 1 <= args['limit'] <= 16000
            and all(type(evidence[k]) is int and evidence[k] >= 0 for k in ('total_chars', 'stored_bytes')))


def result_view(name, result):
    if name not in VIEW_TOOLS or not isinstance(result, dict):
        return result
    view = dict(result)
    if name == 'read_file':
        if (view.get('replacement_characters', 0) != 0 or view.get('page_limited', False) is not False
                or any(key in view for key in ('error', 'warning'))):
            return result
        for key in ('requested_max_bytes', 'bytes_read'):
            view.pop(key, None)
        if view.get('replacement_characters') == 0:
            view.pop('replacement_characters', None)
        if view.get('page_limited') is False:
            view.pop('page_limited', None)
    elif name in ('write_file', 'edit_file'):
        # Failed syntax checks explicitly point to the backup for recovery.
        syntax = view.get('syntax_check')
        syntax_ok = syntax.get('ok') is True if isinstance(syntax, dict) else syntax != 'failed'
        if not view.get('warning') and syntax_ok:
            for key in ('previous_sha256', 'backup'):
                view.pop(key, None)
    else:
        if not _successful_command(result):
            return result
        # A capture/archive in an abnormal or unknown shape is never hidden,
        # including by the older empty/default-field pruning below.
        archived = _complete_archive(result)
        if any(key in result for key in ('output_capture', 'output_archived', 'output_evidence')) and not archived:
            return result
        if archived:
            view['output_capture'] = {key: value for key, value in result['output_capture'].items() if key != 'streams'}
            # Previews explicitly refer to output_notice: keep that explanation.
            if result.get('truncated') is False and result.get('output_notice') == _ARCHIVED_NOTICE:
                view.pop('output_notice')
        for key in ('stdout', 'stderr'):
            if view.get(key) == '':
                view.pop(key, None)
        for key in ('timed_out', 'truncated', 'cancelled'):
            if view.get(key) is False:
                view.pop(key, None)
    return view


def model_view(name, payload):
    """Return a new view without changing canonical payload or nested content."""
    if (not isinstance(payload, dict) or payload.get('ok') is not True
            or not isinstance(payload.get('result'), dict)):
        return payload
    result = result_view(name, payload['result'])
    if result == payload['result']:
        return payload
    return {**payload, 'result': result}
