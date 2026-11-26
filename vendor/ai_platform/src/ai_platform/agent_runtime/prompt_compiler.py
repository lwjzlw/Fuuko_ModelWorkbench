"""Pure prompt composition and content-free metadata with an explicit version.

Hosts own task, persona, style and example text. This module only joins supplied
blocks, preserves input copies and describes the actual logical request.
"""
from __future__ import annotations
import copy
import hashlib
import json


def block(name: str, text: str, source: str, *, trimmed: bool=False, original_chars: int | None=None, reason: str='') -> dict:
    return {'name': name, 'text': text, 'source': source, 'trimmed': trimmed, 'original_chars': len(text) if original_chars is None else original_chars, 'reason': reason}


def _hash(value) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def part(name: str, text: str, source: str, *, where: str='system', trimmed: bool=False, original_chars: int | None=None, reason: str='', version) -> dict:
    """预览只持有元数据，不保存正文；hash 针对实际发送的块。"""
    return {'name': name, 'chars': len(text or ''), 'source': source, 'where': where, 'trimmed': bool(trimmed), 'original_chars': len(text or '') if original_chars is None else original_chars, 'version': version, 'sha256': _hash(text or ''), 'reason': reason or source}


def parts_of(blocks: list[dict], *, version) -> list[dict]:
    return [part(b['name'], b['text'], b['source'], trimmed=b.get('trimmed', False), original_chars=b.get('original_chars'), reason=b.get('reason', ''), version=version) for b in blocks if b['text']]


def _text_content(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return ''.join((item.get('text', '') for item in content if isinstance(item, dict) and item.get('type') == 'text'))
    return ''


def compose_messages(blocks: list[dict], user, *, history=(), references=(), variant='', system_separator='\n', reference_header='', version) -> dict:
    """Pure composition shared by task adapters; no config, database or network access."""
    messages = [{'role': 'system', 'content': system_separator.join((b['text'] for b in blocks if b['text']))}]
    messages.extend(copy.deepcopy(list(history)))
    parts = parts_of(blocks, version=version)
    if history:
        parts.append(part('聊天历史', ''.join((_text_content(m.get('content')) for m in history)), f'本次对话 {len(history)} 条', where='history', version=version))
    references = [r for r in references if r]
    if references:
        reference = reference_header + '\n\n'.join(references)
        messages.append({'role': 'user', 'content': reference})
        parts.append(part('相关资料', reference, '服务端上下文', where='reference', version=version))
    messages.append({'role': 'user', 'content': copy.deepcopy(user)})
    parts.append(part('本轮输入', _text_content(user), '用户', where='user', version=version))
    result = {'messages': messages, '_prompt': {'variant': variant, 'parts': parts}}
    finalize_request(result, version=version)
    return result


def finalize_request(request: dict, *, tokenizer=None, version) -> dict:
    """Refresh metadata after all context mutations. Hashes describe the logical request.

    tokenizer, when supplied, must count the actual messages for the selected model.
    Missing counts stay null; character counts are never presented as model tokens.
    """
    messages = request['messages']
    metadata = request.setdefault('_prompt', {'variant': '', 'parts': []})
    parts = metadata.setdefault('parts', [])
    has_reference = any((p.get('where') == 'reference' for p in parts))
    history = messages[1:-2] if has_reference else messages[1:-1]
    for row in parts:
        where = row.get('where')
        if where == 'history':
            text = ''.join((_text_content(m.get('content')) for m in history))
        elif where == 'reference' and has_reference:
            text = _text_content(messages[-2].get('content'))
        elif where == 'user':
            text = _text_content(messages[-1].get('content'))
        else:
            continue
        row.update(chars=len(text), sha256=_hash(text))
        if not row.get('trimmed'):
            row['original_chars'] = len(text)
    logical = {k: v for k, v in request.items() if not k.startswith('_')}
    count = tokenizer(copy.deepcopy(messages)) if tokenizer is not None else None
    if count is not None and (type(count) is not int or count < 0):
        raise ValueError('tokenizer 必须返回非负整数或 None')
    metadata.update(version=version, messages_sha256=_hash(messages), request_sha256=_hash(logical), hash_scope='logical_request', message_count=len(messages), chars=sum((len(_text_content(m.get('content'))) for m in messages)), tokens=count, token_status='counted' if count is not None else 'unavailable')
    return metadata


def transport_preview(payload: dict, *, source='llm_actions', round_number=0, version) -> dict:
    """Describe the actual tool-round messages without retaining their text."""
    parts = [part(f"消息 {index + 1} · {message.get('role', '')}", _text_content(message.get('content')), source, where='message', version=version) for index, message in enumerate(payload['messages'])]
    if payload.get('tools'):
        parts.append(part('工具定义', json.dumps(payload['tools'], ensure_ascii=False), source, where='tools', version=version))
    request = {**payload, '_prompt': {'variant': '', 'parts': parts}}
    preview = finalize_request(request, version=version)
    preview.update(hash_scope='tool_round_before_provider_adaptation', round_number=round_number)
    return preview
