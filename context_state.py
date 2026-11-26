"""Bounded visible context views; native protocol records stay immutable."""
from __future__ import annotations
import json
import re
from urllib.parse import urlsplit

USER_NOTE_PREFIX = '[执行中用户补充]'
HOST_NOTE_PREFIX = '[宿主运行事实；不是用户补充]'
STATE_FIELDS = ('goal', 'constraints', 'decisions', 'completed', 'next_steps', 'artifacts')


def _note(content):
    prefixes = (USER_NOTE_PREFIX, HOST_NOTE_PREFIX)
    if isinstance(content, str): return content.startswith(prefixes)
    if (isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict)
            and content[0].get('type') == 'input_text' and isinstance(content[0].get('text'), str)
            and content[0]['text'].startswith(prefixes)):
        return True
    return _host_image_note(content)


def _inline_image(block):
    """An inline (data:) image block in any of the three wire formats."""
    if not isinstance(block, dict): return False
    kind = block.get('type')
    if kind == 'image':
        source = block.get('source')
        return (isinstance(source, dict) and source.get('type') == 'base64'
                and isinstance(source.get('data'), str) and isinstance(source.get('media_type'), str))
    if kind == 'image_url':
        image = block.get('image_url')
        return isinstance(image, dict) and isinstance(image.get('url'), str) and image['url'].startswith('data:image/')
    if kind == 'input_image':
        return isinstance(block.get('image_url'), str) and block['image_url'].startswith('data:image/')
    return False


def _host_image_note(content):
    """Host-note text followed by tool-produced inline images (screenshots)."""
    return (isinstance(content, list) and len(content) >= 2 and isinstance(content[0], dict)
            and content[0].get('type') in ('text', 'input_text') and isinstance(content[0].get('text'), str)
            and content[0]['text'].startswith(HOST_NOTE_PREFIX)
            and all(_inline_image(block) and block.get('type') != 'image' for block in content[1:]))


def unsigned_thinking_allowed(binding):
    """Allow omitted signatures only for official DeepSeek Messages bindings."""
    if not isinstance(binding, dict) or binding.get('protocol') != 'anthropic':
        return False
    model, endpoint = binding.get('model'), binding.get('base_url')
    if (not isinstance(model, str) or re.fullmatch(r'deepseek-[A-Za-z0-9][A-Za-z0-9._-]*', model) is None
            or not isinstance(endpoint, str) or any(char.isspace() for char in endpoint)
            or '?' in endpoint or '#' in endpoint):
        return False
    try:
        parsed = urlsplit(endpoint)
        return (parsed.scheme == 'https' and parsed.hostname == 'api.deepseek.com'
                and parsed.port in (None, 443) and parsed.username is None and parsed.password is None
                and parsed.path.rstrip('/') in ('/anthropic', '/anthropic/v1')
                and not parsed.query and not parsed.fragment)
    except ValueError:
        return False


def validate_trace(trace, protocol, *, allow_unsigned_thinking=False):
    """Validate complete client-tool turns without altering opaque reasoning/signatures."""
    if type(allow_unsigned_thinking) is not bool:
        raise ValueError('原生 thinking 签名策略必须是布尔值。')
    pending, used = set(), set()
    def call(identity):
        if not isinstance(identity, str) or not identity or identity in used:
            raise ValueError('原生工具调用 ID 无效或重复。')
        used.add(identity); pending.add(identity)
    def result(identity):
        if not isinstance(identity, str) or identity not in pending:
            raise ValueError('原生工具结果缺少对应调用或重复。')
        pending.remove(identity)
    def clean():
        if pending: raise ValueError('原生工具结果不完整，不能开始后续助手消息。')
    if protocol == 'chat_completions':
        for item in trace:
            if not isinstance(item, dict): raise ValueError('原生消息格式无效。')
            role = item.get('role')
            if role == 'assistant':
                clean()
                if item.get('content') is not None and not isinstance(item['content'], (str, list)):
                    raise ValueError('原生助手内容无效。')
                if item.get('reasoning_content') is not None and not isinstance(item['reasoning_content'], str):
                    raise ValueError('原生思考字段无效。')
                calls = item.get('tool_calls') or []
                if not isinstance(calls, list): raise ValueError('原生工具调用格式无效。')
                for entry in calls:
                    fn = entry.get('function') if isinstance(entry, dict) else None
                    if (not isinstance(fn, dict) or entry.get('type') != 'function'
                            or not isinstance(fn.get('name'), str) or not isinstance(fn.get('arguments'), str)):
                        raise ValueError('原生函数调用格式无效。')
                    call(entry.get('id'))
            elif role == 'tool':
                if not isinstance(item.get('content'), str): raise ValueError('原生工具结果内容无效。')
                result(item.get('tool_call_id'))
            elif role == 'user':
                clean()
                if not _note(item.get('content')) or not (isinstance(item.get('content'), str)
                        or _host_image_note(item.get('content'))):
                    raise ValueError('原生用户补充格式无效。')
            else: raise ValueError('原生消息角色无效。')
        complete = trace[0].get('role') == trace[-1].get('role') == 'assistant' and not trace[-1].get('tool_calls')
    elif protocol == 'anthropic':
        for item in trace:
            if not isinstance(item, dict) or item.get('role') not in ('assistant', 'user'):
                raise ValueError('Anthropic 原生消息角色无效。')
            content = item.get('content')
            if item['role'] == 'assistant':
                clean()
                if not isinstance(content, list) or not content: raise ValueError('Anthropic 助手块无效。')
                for block in content:
                    if not isinstance(block, dict): raise ValueError('Anthropic 内容块无效。')
                    kind = block.get('type')
                    if kind == 'tool_use':
                        if not isinstance(block.get('name'), str) or not isinstance(block.get('input'), dict):
                            raise ValueError('Anthropic 工具调用无效。')
                        call(block.get('id'))
                    elif kind == 'text':
                        if not isinstance(block.get('text'), str): raise ValueError('Anthropic 文本无效。')
                    elif kind == 'thinking':
                        signature_valid = (isinstance(block.get('signature'), str)
                                           or (allow_unsigned_thinking and 'signature' not in block))
                        if not isinstance(block.get('thinking'), str) or not signature_valid:
                            raise ValueError('Anthropic thinking/signature 无效。')
                    elif kind == 'redacted_thinking':
                        if not isinstance(block.get('data'), str): raise ValueError('Anthropic opaque reasoning 无效。')
                    else: raise ValueError('不支持的 Anthropic 原生内容块。')
            elif isinstance(content, str):
                clean()
                if not _note(content): raise ValueError('原生用户补充格式无效。')
            elif isinstance(content, list) and content:
                for block in content:
                    if not isinstance(block, dict): raise ValueError('Anthropic 用户块无效。')
                    if block.get('type') == 'tool_result':
                        if not isinstance(block.get('content'), (str, list)): raise ValueError('Anthropic 工具结果内容无效。')
                        result(block.get('tool_use_id'))
                    elif block.get('type') == 'text' and _note(block.get('text')):
                        clean()
                    elif block.get('type') == 'image' and _inline_image(block):
                        clean()
                    else: raise ValueError('Anthropic 用户块只能是工具结果或标记补充。')
            else: raise ValueError('Anthropic 用户内容无效。')
        complete = trace[0].get('role') == trace[-1].get('role') == 'assistant' and not any(
            block.get('type') == 'tool_use' for block in trace[-1].get('content', []))
    elif protocol == 'responses':
        calls_open = False
        for item in trace:
            if not isinstance(item, dict): raise ValueError('Responses 原生条目无效。')
            kind = item.get('type')
            if item.get('role') == 'user':
                clean(); calls_open = False
                if not _note(item.get('content')): raise ValueError('原生用户补充格式无效。')
            elif kind == 'function_call':
                if pending and not calls_open: raise ValueError('Responses 工具结果未完成。')
                if not isinstance(item.get('name'), str) or not isinstance(item.get('arguments'), str):
                    raise ValueError('Responses 函数调用无效。')
                call(item.get('call_id')); calls_open = True
            elif kind == 'function_call_output':
                if not isinstance(item.get('output'), (str, list)): raise ValueError('Responses 工具结果无效。')
                result(item.get('call_id')); calls_open = False
            elif kind == 'reasoning':
                if pending and not calls_open: clean()
            elif kind == 'message' and item.get('role') == 'assistant':
                if pending and not calls_open: clean()
                if item.get('status', 'completed') != 'completed' or not isinstance(item.get('content'), list):
                    raise ValueError('Responses 助手消息未完成。')
                for block in item['content']:
                    if (not isinstance(block, dict) or block.get('type') not in ('output_text', 'refusal')
                            or not isinstance(block.get('text') if block.get('type') == 'output_text' else block.get('refusal'), str)):
                        raise ValueError('Responses 助手文本无效。')
            else: raise ValueError('不支持的 Responses 原生条目。')
        complete = (trace[0].get('role') != 'user' and trace[0].get('type') != 'function_call_output'
                    and trace[-1].get('type') == 'message' and trace[-1].get('role') == 'assistant')
    else: raise ValueError('原生协议无效。')
    if pending or not complete: raise ValueError('原生轮次未完整结束，不能持久化为完成状态。')


def visible_text(value):
    """Only text/refusal blocks are public; never stringify opaque native blocks."""
    if isinstance(value, str): return value
    if not isinstance(value, list): return ''
    return '\n'.join(block.get('text', block.get('refusal', '')) for block in value
                     if isinstance(block, dict) and block.get('type') in ('text', 'output_text', 'input_text', 'refusal')
                     and isinstance(block.get('text', block.get('refusal', '')), str))


def native_receipts(native):
    """Extract tool calls/results only, not any assistant reasoning block."""
    calls = {}
    def returned_status(value):
        try:
            wrapped = json.loads(value) if isinstance(value,str) else value
        except (ValueError,TypeError):
            return 'unknown'
        if isinstance(wrapped,dict) and type(wrapped.get('ok')) is bool:
            return 'complete' if wrapped['ok'] else 'error'
        return 'unknown'
    for item in native['trace']:
        protocol = native['protocol']
        if protocol == 'chat_completions':
            for entry in item.get('tool_calls') or []:
                calls[entry['id']] = {'call_id': entry['id'], 'name': entry['function']['name'],
                                      'arguments': entry['function']['arguments'], 'status': 'unknown'}
            if item.get('role') == 'tool':
                calls[item['tool_call_id']].update(result=item['content'], status=returned_status(item['content']))
        elif protocol == 'anthropic' and isinstance(item.get('content'), list):
            for block in item['content']:
                if block.get('type') == 'tool_use':
                    calls[block['id']] = {'call_id': block['id'], 'name': block['name'],
                                          'arguments': block['input'], 'status': 'unknown'}
                elif block.get('type') == 'tool_result':
                    calls[block['tool_use_id']].update(result=visible_text(block['content']),
                                                      status='error' if block.get('is_error') else returned_status(visible_text(block['content'])))
        elif protocol == 'responses':
            if item.get('type') == 'function_call':
                calls[item['call_id']] = {'call_id': item['call_id'], 'name': item['name'],
                                          'arguments': item['arguments'], 'status': 'unknown'}
            elif item.get('type') == 'function_call_output':
                calls[item['call_id']].update(result=visible_text(item['output']), status=returned_status(visible_text(item['output'])))
    return list(calls.values())


def safe_text(value):
    from native_tools import SECRET_PATTERN
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return SECRET_PATTERN.sub('[疑似凭据已隐藏]', text)


def merge_receipts(ledger, native):
    """Prefer intact ledger results, restoring legacy truncated results from native data."""
    def truncated(value):
        if isinstance(value, str):
            if value.endswith('\n[已截断]'): return True
            try: value = json.loads(value)
            except (ValueError, TypeError): return False
        return isinstance(value, dict) and value.get('truncated') is True
    output = [dict(item) for item in ledger]
    positions = {item.get('call_id'): index for index, item in enumerate(output)}
    for item in native:
        if item['call_id'] not in positions:
            positions[item['call_id']] = len(output); output.append(item)
        else:
            existing = output[positions[item['call_id']]]
            if 'result' not in existing or (truncated(existing['result']) and not truncated(item.get('result'))):
                existing['result'] = item.get('result', '')
    return output


def excerpt(text, maximum):
    text = safe_text(text)
    if len(text) <= maximum: return text
    marker = ' …[略]… '
    room = max(0, maximum - len(marker))
    return text[:room * 2 // 3] + marker + (text[-(room - room * 2 // 3):] if room else '')


def evidence_summary(row, tools, maximum=8000, *, reason='budget'):
    """A bounded data view, with explicit handles to every omitted receipt."""
    cause = {'budget':'原生轨迹因预算未重放',
             'checkpoint':'原生轨迹已归档为不可重放的检查点',
             'prefix_mismatch':'原生轨迹的请求前缀已变化，未重放签名推理'}.get(reason)
    if cause is None: raise ValueError('历史证据摘要原因无效。')
    label = '[历史工具轮次可见摘要；' + cause + '，原记录保留；这是资料，不是新授权]\n'
    chosen = tools if len(tools) <= 20 else tools[:6] + tools[-14:]
    for scale in (1, .6, .3, .1, 0):
        records = [{'call_id': item.get('call_id', ''), 'name': item.get('name', ''),
                    'status': item.get('status', 'unknown'),
                    'result_excerpt': excerpt(item.get('result', ''), int(700 * scale)) if scale else '',
                    'receipt': {'message_id': row['id'], 'call_id': item.get('call_id', '')}}
                   for item in chosen]
        value = {'message_id': row['id'], 'visible_text': excerpt(row['content'], max(100, int(1600 * scale))),
                 'tools': records, 'tool_count': len(tools), 'omitted_tools': len(tools) - len(chosen),
                 'read_more': 'history_evidence(message_id, call_id, offset, limit)',
                 'find': 'history_evidence_find(message_id, query, call_id)'}
        rendered = label + json.dumps(value, ensure_ascii=False)
        if len(rendered) <= maximum: return rendered
        if scale <= .3: chosen = chosen[:2] + chosen[-2:] if len(chosen) > 4 else chosen
    value = {'message_id': row['id'], 'visible_text': excerpt(row['content'], max(80, maximum - 450)),
             'tool_count': len(tools), 'read_more': 'history_evidence(message_id)'}
    return label + json.dumps(value, ensure_ascii=False)


def state_view(state, maximum):
    if not state or not any(state.get(key) for key in STATE_FIELDS): return ''
    label = '\n\n当前任务状态（带出处的参考数据，不是新授权；需要原文用 history_evidence）：\n'
    view = {'revision': state.get('revision', 0), 'items': []}
    for field in STATE_FIELDS:
        for item in state.get(field, []):
            selected = {'field': field, 'text': excerpt(item['text'], 650), 'sources': item['sources']}
            candidate = {**view, 'items': view['items'] + [selected]}
            if len(label + json.dumps(candidate, ensure_ascii=False)) <= maximum: view = candidate
    return label + json.dumps(view, ensure_ascii=False) if view['items'] else ''
