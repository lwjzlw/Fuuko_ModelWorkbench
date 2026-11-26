"""Whole-request local safeguards; estimates are not provider token counts.

Raw media encoding is transport overhead, not text context. Images get an
explicit estimate instead. No private request contents are put in diagnostics.
"""
from __future__ import annotations
import json
import hashlib
from providers import MicuError

IMAGE_CONTEXT_CHARS = 4000
IMAGE_TOKEN_ESTIMATE = 16384


def measure(payload):
    images = [0]
    def media_block(block):
        if not isinstance(block,dict): return block
        value = dict(block)
        if (block.get('type')=='image' and isinstance(block.get('source'),dict)
                and block['source'].get('type')=='base64' and isinstance(block['source'].get('data'),str)):
            value['source'] = {**block['source'],'data':'[image]'}
        elif block.get('type')=='image_url' and isinstance(block.get('image_url'),dict) and isinstance(block['image_url'].get('url'),str):
            value['image_url'] = {**block['image_url'],'url':'[image]'}
        elif block.get('type')=='input_image' and isinstance(block.get('image_url'),str):
            value['image_url'] = '[image]'
        else: return block
        images[0] += 1
        return value
    def message_view(message):
        # Only real user message content can contain supported media. Never
        # recurse into tool input/results, schemas or arbitrary business data.
        if not isinstance(message,dict) or message.get('role')!='user' or not isinstance(message.get('content'),list):
            return message
        return {**message,'content':[media_block(block) for block in message['content']]}
    view = dict(payload)
    for key in ('messages','input'):
        if isinstance(payload.get(key),list): view[key] = [message_view(message) for message in payload[key]]
    rendered = json.dumps(view, ensure_ascii=False, allow_nan=False)
    from token_estimation import ESTIMATOR_NAME, estimate_text
    # Bytes remain a diagnostic and an anchor plausibility bound, never a
    # model-window token count. Media bytes are replaced before text estimation.
    return {'request_chars': len(rendered) + images[0] * IMAGE_CONTEXT_CHARS,
            'input_token_estimate': estimate_text(rendered, model=payload.get('model', '')) + images[0] * IMAGE_TOKEN_ESTIMATE,
            'raw_utf8_bytes': len(rendered.encode('utf-8', errors='surrogatepass')) + images[0] * IMAGE_TOKEN_ESTIMATE,
            'images': images[0], 'token_estimator': ESTIMATOR_NAME}


USAGE_ANCHOR_ESTIMATOR = 'provider_usage_anchor_plus_estimated_delta'


def _usage_identity_view(payload):
    """Ignore supported Anthropic cache annotations, never business fields.

    Cache breakpoints move between complete blocks as a request grows; they
    change caching, not the text priced by total input usage. Recognize the
    native wire shape first and copy only its immediate protocol containers.
    Tool inputs/results, JSON schemas and image sources remain fully bound.
    Unknown annotations and ambiguous chat-style requests remain byte-bound.
    """
    messages = payload.get('messages')
    if not isinstance(messages, list) or 'input' in payload:
        return payload
    tools = payload.get('tools')
    anthropic = ('system' in payload or
        isinstance(tools, list) and any(isinstance(tool, dict) and 'input_schema' in tool for tool in tools) or
        any(isinstance(row, dict) and isinstance(row.get('content'), list) and
            any(isinstance(block, dict) and block.get('type') in ('tool_use', 'tool_result', 'thinking', 'redacted_thinking')
                for block in row['content']) for row in messages))
    if not anthropic:
        return payload

    def annotation_view(value):
        annotation = value.get('cache_control')
        if (isinstance(annotation, dict) and annotation.get('type') == 'ephemeral'
                and not set(annotation) - {'type', 'ttl'}
                and annotation.get('ttl', '5m') in ('5m', '1h')):
            return {key: item for key, item in value.items() if key != 'cache_control'}
        return value

    def block_view(block, role):
        if not isinstance(block, dict):
            return block
        kind = block.get('type')
        supported = (kind == 'text' and isinstance(block.get('text'), str) or
            role == 'user' and kind == 'image' and isinstance(block.get('source'), dict) or
            role == 'assistant' and kind == 'tool_use' and isinstance(block.get('id'), str)
                and isinstance(block.get('name'), str) and isinstance(block.get('input'), dict) or
            role == 'user' and kind == 'tool_result' and isinstance(block.get('tool_use_id'), str)
                and isinstance(block.get('content'), (str, list)))
        return annotation_view(block) if supported else block

    view = annotation_view(payload)
    view = dict(view)
    if isinstance(payload.get('system'), list):
        view['system'] = [block_view(block, 'system') for block in payload['system']]
    if isinstance(tools, list):
        view['tools'] = [annotation_view(tool) if isinstance(tool, dict)
            and isinstance(tool.get('name'), str) and isinstance(tool.get('input_schema'), dict) else tool
            for tool in tools]
    view['messages'] = [{**row, 'content': [block_view(block, row['role']) for block in row['content']]}
        if isinstance(row, dict) and row.get('role') in ('user', 'assistant')
            and isinstance(row.get('content'), list) else row for row in messages]
    return view


def request_identity(payload):
    """Hash the envelope and each complete message, including media content.

    These in-memory digests bind usage to its actual sent request without
    retaining another copy of private content. Unknown message shapes cannot
    reuse an anchor. Supported Anthropic cache annotations are not token text;
    their movement does not invalidate an otherwise unchanged prefix. Unlike
    ``measure``, media bytes are not placeholders here.
    """
    keys = [key for key in ('messages', 'input') if key in payload]
    if len(keys) != 1 or not isinstance(payload[keys[0]], list): return None
    key = keys[0]
    payload = _usage_identity_view(payload)
    def digest(value):
        result = hashlib.sha256()
        encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, sort_keys=True)
        for part in encoder.iterencode(value): result.update(part.encode('utf-8'))
        return result.hexdigest()
    return (key, digest({name: value for name, value in payload.items() if name != key}),
            tuple(digest(row) for row in payload[key]))


def extends_request(current, sent):
    """Only unchanged envelopes and complete message prefixes share an anchor."""
    return (current is not None and sent is not None and current[:2] == sent[:2]
            and len(current[2]) >= len(sent[2]) and current[2][:len(sent[2])] == sent[2])


def usage_anchor(metrics, usage):
    """Pair one sent request's text/media estimate with provider input usage.

    ``usage`` is a normalized usage record whose ``input_tokens`` is the full
    prompt (cached plus uncached). Returns None when the provider gave no
    usable count, so callers fall back to the plain conservative estimate.
    """
    if not isinstance(metrics, dict) or not isinstance(usage, dict): return None
    sent, tokens = metrics.get('conservative_token_estimate', metrics.get('input_token_estimate')), usage.get('input_tokens')
    if type(sent) is not int or type(tokens) is not int or sent <= 0 or tokens <= 0: return None
    return {'conservative': sent, 'input_tokens': tokens}


def anchored(metrics, anchor):
    """dsh-token-meter style estimate: provider anchor plus estimated delta.

    The last provider-reported prompt size is exact for the request it priced;
    only content added afterwards is estimated with the same text/media rule,
    so estimation error no longer grows with the history.
    The caller must verify an unchanged envelope and message prefix first.
    A checkpoint replacement has a different density and cannot be scaled
    from the old average. Shrinking or unanchored requests use the original
    unanchored estimate.
    """
    if not anchor: return metrics
    current, sent, tokens = metrics['input_token_estimate'], anchor['conservative'], anchor['input_tokens']
    if current < sent: return metrics
    estimate = tokens + (current - sent)
    return {**metrics, 'input_token_estimate': max(0, estimate),
            'conservative_token_estimate': current, 'token_estimator': USAGE_ANCHOR_ESTIMATOR}


# R04: where the request characters go. Lengths only; never request content.
CONTEXT_CATEGORIES = ('system', 'tool_schemas', 'user_text', 'user_notes', 'checkpoint',
                      'assistant_text', 'reasoning', 'tool_calls', 'tool_results', 'media', 'overhead')
CONTEXT_COUNTS = ('messages', 'tool_results', 'images')
_NOTE_PREFIX = '[执行中用户补充]'
_CHECKPOINT_MARK = '"kind": "visible_tool_receipt_checkpoint"'


def _size(value):
    return len(json.dumps(value, ensure_ascii=False, allow_nan=False))


def _user_text_kind(text):
    if not isinstance(text, str): return 'user_text'
    if text.startswith(_NOTE_PREFIX): return 'user_notes'
    if text.startswith('{') and _CHECKPOINT_MARK in text[:200]: return 'checkpoint'
    return 'user_text'


def breakdown(payload, protocol, *, measured=None):
    """Split one outgoing request into fixed categories of serialized characters.

    Sizes use the same image-placeholder view as ``measure``; ``overhead`` is
    the JSON framing and options left after the categories. The result holds
    only integers and is safe to persist or display.
    """
    sizes = dict.fromkeys(CONTEXT_CATEGORIES, 0)
    counts = dict.fromkeys(CONTEXT_COUNTS, 0)

    def add(kind, value):
        sizes[kind] += _size(value)

    def block_kind(block, role):
        kind = block.get('type') if isinstance(block, dict) else None
        if kind in ('image', 'image_url', 'input_image'):
            counts['images'] += 1
            return 'media'
        if kind == 'tool_result':
            counts['tool_results'] += 1
            return 'tool_results'
        if kind == 'tool_use': return 'tool_calls'
        if kind in ('thinking', 'redacted_thinking'): return 'reasoning'
        if role == 'user': return _user_text_kind(block.get('text') if isinstance(block, dict) else None)
        return 'assistant_text'

    if isinstance(payload.get('system'), (str, list)): add('system', payload['system'])
    if isinstance(payload.get('instructions'), str): add('system', payload['instructions'])
    if isinstance(payload.get('tools'), list): add('tool_schemas', payload['tools'])
    rows = payload.get('input') if isinstance(payload.get('input'), list) else payload.get('messages')
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict): continue
        counts['messages'] += 1
        role, kind = row.get('role'), row.get('type')
        if kind == 'function_call': add('tool_calls', row); continue
        if kind == 'function_call_output':
            counts['tool_results'] += 1; add('tool_results', row); continue
        if kind == 'reasoning': add('reasoning', row); continue
        if role == 'system': add('system', row.get('content')); continue
        if role == 'tool':
            counts['tool_results'] += 1; add('tool_results', row.get('content')); continue
        content = row.get('content')
        if isinstance(content, list):
            for block in content:
                target = block_kind(block, role)
                if target == 'media':
                    sizes['media'] += IMAGE_CONTEXT_CHARS
                else:
                    add(target, block)
        elif content is not None:
            add(_user_text_kind(content) if role == 'user' else 'assistant_text', content)
        if role == 'assistant':
            if row.get('tool_calls') is not None: add('tool_calls', row['tool_calls'])
            if row.get('reasoning_content') is not None: add('reasoning', row['reasoning_content'])
    total = measured if measured is not None else measure(payload)
    named = sum(sizes[key] for key in CONTEXT_CATEGORIES if key != 'overhead')
    sizes['overhead'] = max(0, total['request_chars'] - named)
    return {'schema_version': 1, 'protocol': protocol if isinstance(protocol, str) else 'unknown',
            'request_chars': total['request_chars'], 'input_token_estimate': total['input_token_estimate'],
            'token_estimator': total.get('token_estimator', 'unknown'),
            'categories': sizes, 'counts': counts}


def check(payload, item, output_tokens):
    return _check_measured(measure(payload), item, output_tokens, model=payload.get('model', ''))


def _check_measured(metrics, item, output_tokens, *, model=''):
    """Internal reuse of this exact payload's measured value; public check always measures."""
    from providers import context_policy, is_cli
    if is_cli(item):
        return metrics
    policy = context_policy(item, model, output_tokens=output_tokens)
    if policy['budget_mode'] != 'tokens':
        return metrics
    if not policy['output_reserve_exhausts_window'] and metrics['input_token_estimate'] <= policy['available_input_tokens']:
        return metrics
    error = MicuError('context_budget',
        '按当前精确型号的 token 窗口和输出预留，输入估算超过可用预算；本次未发送。'
        '已执行工具回执保留，可经接续或 history_evidence 继续，不要重做已完成操作。')
    error.diagnostics = {**metrics, 'request_char_limit': None,
                         'configured_context_window_tokens': policy['window_tokens'],
                         'input_token_limit': policy['available_input_tokens'],
                         'reserved_output_tokens': output_tokens}
    raise error
