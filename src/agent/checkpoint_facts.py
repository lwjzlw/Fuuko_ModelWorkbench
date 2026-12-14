"""Strict, typed key facts copied from already validated native tool receipts.

Only direct native tools with a known result shape are inspected, and only the
top-level envelope plus its immediate ``result`` object. No nested ``result``,
plugin or toolbox wrapper is trusted. Facts describe one observation only:
an exit code of 0 is not business acceptance, and a file hash does not claim
that the file is still unchanged. Missing or ill-typed fields stay unknown.
"""
from __future__ import annotations

import hashlib
import json
import re

COMMAND_TOOLS = ('run_command', 'command_session')
READ_TOOLS = ('read_file',)
WRITE_TOOLS = ('write_file', 'edit_file')
KNOWN_TOOLS = COMMAND_TOOLS + READ_TOOLS + WRITE_TOOLS
MAX_PATH_WIRE_CHARS = 1024          # JSON-escaped length; longer paths stay unknown
_HASH = re.compile(r'[0-9a-f]{64}')
_SESSION = re.compile(r'[0-9a-f]{1,32}')
_ERROR_CODE = re.compile(r'[a-z][a-z0-9_]{0,47}')
_ENCODING = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,31}')
_CORE = {'command': ('ok', 'exit_code'), 'read': ('ok', 'path', 'file_sha256', 'offset', 'truncated'),
         'write': ('ok', 'path', 'sha256')}


def _int(value, *, signed=False):
    if type(value) is not int: return None          # excludes bool
    if not signed and value < 0: return None
    return value


def _bool(value):
    return value if type(value) is bool else None


def _hash(value):
    return value if isinstance(value, str) and _HASH.fullmatch(value) else None


def question_context(arguments, redact):
    """Public question and ordered choices only, never permission or plan decisions.

    Chat Completions and Responses retain JSON argument strings. Anthropic
    and the host ledger normally supply a dict. Redact before re-encoding.
    """
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except (ValueError, RecursionError):
            return None
    if (not isinstance(arguments, dict) or set(arguments) - {'question', 'options', 'interaction_kind'}
            or arguments.get('interaction_kind', 'question') != 'question'):
        return None
    question = arguments.get('question')
    options = arguments.get('options', [])
    if (not isinstance(question, str) or not question.strip() or '\x00' in question or len(question) > 4000
            or not isinstance(options, list) or len(options) > 6
            or any(not isinstance(s, str) or not s.strip() or '\x00' in s or len(s) > 200 for s in options)):
        return None
    return {'question': redact(question), 'options': [redact(s) for s in options]}


def clarification(item, payload, redact):
    """Recognize only a completed direct ask_user with an already checked receipt ID.

    An archived preview has no reliable answer text. Keep its question and
    require readback instead of reconstructing a decision from the preview.
    """
    if (item['name'] != 'ask_user' or item['status'] != 'complete' or payload.get('ok') is not True
            or payload.get('evidence_saved', True) is not True or 'error' in payload):
        return None
    fields = question_context(item.get('arguments'), redact)
    if not fields:
        return None
    if payload.get('truncated') is True:
        ref = payload.get('full_result_evidence')
        if (isinstance(ref, dict) and ref.get('kind') == 'command_output'
                and ref.get('message_id') == payload['evidence']['message_id']
                and ref.get('call_id') == item['call_id'] and _hash(ref.get('source_sha256'))):
            return {**fields, 'answer_archived': True}
        return None
    result = payload.get('result')
    if (not isinstance(result, dict) or set(result) != {'answer', 'from'} or result['from'] != 'user'
            or not isinstance(result['answer'], str) or not result['answer'].strip() or '\x00' in result['answer']):
        return None
    return {**fields, 'answer': redact(result['answer'])}


def _path(value, redact):
    if not isinstance(value, str) or not value or any(ord(ch) < 32 for ch in value):
        return None
    if len(json.dumps(value, ensure_ascii=False)) > MAX_PATH_WIRE_CHARS:
        return None
    # A path changed by redaction cannot be shown faithfully or compared safely.
    return value if redact(value) == value else None


READ_DEFAULTS = {'encoding': 'utf-8-sig', 'offset': 0, 'max_bytes': 262144}   # native read_file contract


def _read_request(raw_arguments):
    """Normalized read_file request semantics, or None when not provably known.

    Omitted parameters take the real native defaults; unknown keys, ill-typed
    or unparsable arguments are never treated as defaults.
    """
    if isinstance(raw_arguments, str):
        try: arguments = json.loads(raw_arguments)
        except ValueError: return None
    else: arguments = raw_arguments
    if not isinstance(arguments, dict) or set(arguments) - {'path', *READ_DEFAULTS}:
        return None
    if not isinstance(arguments.get('path'), str): return None
    request = dict(READ_DEFAULTS)
    for key in ('offset', 'max_bytes'):
        if key in arguments:
            if _int(arguments[key]) is None: return None
            request[key] = arguments[key]
    if 'encoding' in arguments:
        if not isinstance(arguments['encoding'], str) or not _ENCODING.fullmatch(arguments['encoding']):
            return None
        request['encoding'] = arguments['encoding']
    return request


def extract(name, payload, raw_arguments, redact):
    """Return {'kind', 'facts', 'missing', 'merge_key'} or None.

    ``payload`` must be the envelope already validated by the checkpoint
    (``ok`` bool, matching evidence). ``redact`` is the public redaction
    function; values it would alter are never copied.
    """
    if name not in KNOWN_TOOLS or not isinstance(payload, dict):
        return None
    result = payload.get('result')
    result = result if isinstance(result, dict) else {}
    facts = {'ok': payload['ok']} if type(payload.get('ok')) is bool else {}
    saved = _bool(payload.get('evidence_saved'))
    if saved is not None: facts['evidence_saved'] = saved
    error = payload.get('error')
    if (isinstance(error, dict) and isinstance(error.get('code'), str)
            and _ERROR_CODE.fullmatch(error['code']) and redact(error['code']) == error['code']):
        facts['error_code'] = error['code']
    if name in COMMAND_TOOLS:
        kind = 'command'
        code = _int(result.get('exit_code'), signed=True)
        if code is not None: facts['exit_code'] = code
        for key in ('running', 'timed_out', 'cancelled', 'output_archived'):
            value = _bool(result.get(key))
            if value is not None: facts[key] = value
        capture = result.get('output_capture')
        if isinstance(capture, dict) and _bool(capture.get('complete')) is not None:
            facts['output_capture_complete'] = capture['complete']
        session = result.get('session_id')
        if isinstance(session, str) and _SESSION.fullmatch(session): facts['session_id'] = session
    elif name in READ_TOOLS:
        kind = 'read'
        path = _path(result.get('path'), redact)
        if path is not None: facts['path'] = path
        digest = _hash(result.get('file_sha256'))
        if digest is not None: facts['file_sha256'] = digest
        for key in ('offset', 'bytes_read', 'file_size', 'replacement_characters', 'requested_max_bytes'):
            value = _int(result.get(key))
            if value is not None: facts[key] = value
        limited = _bool(result.get('page_limited'))
        if limited is not None: facts['page_limited'] = limited
        truncated = _bool(result.get('truncated'))
        if truncated is not None:
            facts['truncated'] = truncated
            following = result.get('next_offset')
            if following is None and 'next_offset' in result and not truncated:
                facts['next_offset'] = None
            elif _int(following) is not None:
                facts['next_offset'] = following
        request = _read_request(raw_arguments)
        if request is not None and redact(request['encoding']) == request['encoding']:
            facts['encoding'] = request['encoding']
    else:
        kind = 'write'
        path = _path(result.get('path'), redact)
        if path is not None: facts['path'] = path
        for key in ('sha256', 'previous_sha256'):
            digest = _hash(result.get(key))
            if digest is not None: facts[key] = digest
        if result.get('created') is True: facts['created'] = True
        written = _int(result.get('bytes_written'))
        if written is not None: facts['bytes_written'] = written
    # A known tool always yields an entry: absent/ill-typed core fields are
    # listed as missing instead of silently dropping the observation.
    missing = [key for key in _CORE[kind] if key not in facts]
    if kind == 'command' and facts.get('running') is True and 'exit_code' in missing:
        missing.remove('exit_code')                  # still running: no exit code yet
    merge_key = None
    text = raw_arguments if isinstance(raw_arguments, str) else json.dumps(
        raw_arguments, ensure_ascii=False, sort_keys=True)
    # Arguments altered by redaction might hide different originals: never merge.
    public = isinstance(text, str) and redact(text) == text
    if not missing and facts.get('ok') is True and 'error_code' not in facts and public:
        identity = {'tool': name, 'facts': facts}
        if kind == 'command':
            # Identical facts and command text only; this says nothing about
            # output or business equivalence.
            identity['arguments_sha256'] = hashlib.sha256(text.encode('utf-8')).hexdigest()
        elif kind == 'read':
            request = _read_request(raw_arguments)
            if request is None or 'bytes_read' not in facts or 'next_offset' not in facts:
                identity = None
            else: identity['request'] = request
        if identity is not None:
            merge_key = json.dumps(identity, ensure_ascii=False, sort_keys=True)
    return {'kind': kind, 'facts': facts, 'missing': missing, 'merge_key': merge_key}


_PRIORITY = {'command': 0, 'write': 1, 'read': 2}


def group(observations):
    """Group provably equivalent observations; newest command facts first.

    ``observations`` is a list of (index, name, evidence, extracted) in call
    order. Unmergeable observations each form their own group.
    """
    groups, by_key = [], {}
    for index, name, evidence, extracted in observations:
        key = extracted['merge_key']
        if key is not None and key in by_key:
            target = by_key[key]
            target['count'] += 1
            target['latest_evidence'] = evidence
            target['_latest'] = index
            continue
        entry = {'tool': name, 'facts': extracted['facts'], 'count': 1, 'latest_evidence': evidence,
                 '_latest': index, '_kind': extracted['kind']}
        if extracted['missing']: entry['missing'] = extracted['missing']
        groups.append(entry)
        if key is not None: by_key[key] = entry
    groups.sort(key=lambda item: (_PRIORITY[item['_kind']], -item['_latest']))
    for item in groups:
        del item['_latest'], item['_kind']
    return groups


NOTICE = ('key_facts 复制回执里实际存在且类型正确的白名单字段；encoding 来自有效读取参数或原生默认值。'
          '这些是历史观察，不代表文件现在未变，'
          'exit_code=0 不等于任务验收。missing 列出的字段未知。count>1 表示完整路径/版本/偏移/读取语义'
          '或命令文本完全相同的观察次数，其余调用仍由 receipts/receipt_indexes 覆盖。'
          'shown_groups<total_groups 时其余事实未内联，不是全部状态，按回执引用回读。')
