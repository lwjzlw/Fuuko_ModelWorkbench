"""Read-only public conversation view for an already authorized Codex thread."""
from __future__ import annotations

from datetime import datetime, timezone


def _pages(call, method, thread_id, *, limit=None, **params):
    """Follow opaque cursors. Never treat a broken read as an empty queue."""
    seen = set()
    while True:
        page = call(method, threadId=thread_id, limit=min(limit or 64, 64), **params)
        if not isinstance(page, dict) or not isinstance(page.get('data'), list):
            raise ValueError('Codex 未返回有效的分页记录。')
        rows = page['data']
        cursor = page.get('nextCursor')
        if limit is not None and len(rows) >= limit:
            yield rows[:limit], bool(cursor) or len(rows) > limit
            return
        yield rows, bool(cursor)
        if not cursor:
            return
        if not isinstance(cursor, str) or cursor in seen:
            raise ValueError('Codex 返回了无效的分页位置。')
        seen.add(cursor)
        params['cursor'] = cursor
        if limit is not None:
            limit -= len(rows)


def _entries(call, thread_id, turn_id):
    # Deferring large command/MCP results is supported only with a turn filter.
    for rows, _ in _pages(call, 'thread/items/list', thread_id, turnId=turn_id,
                          sortDirection='asc', deferImages=True,
                          deferOutput={'commandExecution': True, 'mcpToolCall': True}):
        for entry in rows:
            if entry.get('turnId') == turn_id:
                yield entry


def _recent(call, thread_id, limit, *, legacy=False):
    turns = []
    for rows, more in _pages(call, 'thread/turns/list', thread_id, limit=limit, sortDirection='desc',
                             itemsView='summary' if legacy else 'notLoaded', deferImages=True):
        turns.extend(rows)
    records = []
    for turn in reversed(turns):
        if legacy:
            entries = ({'item': item} for item in turn['items'])
        else:
            entries = _entries(call, thread_id, turn['id'])
        try:
            records.extend((turn, e) for e in entries if e['item'].get('type') in ('userMessage', 'agentMessage'))
        except RuntimeError as error:
            # Legacy histories support turn summaries but no per-item reads.
            # Retry only this specific capability error, never a failed read.
            if legacy or 'thread/items/list is not supported' not in str(error):
                raise
            return _recent(call, thread_id, limit, legacy=True)
    return records, more


def _queue(call, thread_id):
    for rows, _ in _pages(call, 'thread/queue/list', thread_id):
        yield from rows


def _client_id(item):
    # A QueuedSubmission becomes a userMessage on delivery. Its submission id
    # disappears, while the caller's id survives as clientId in item history.
    value = item.get('clientId') or item.get('clientUserMessageId')
    return value if isinstance(value, str) else ''


def contains_client_id(call, thread_id, client_id):
    """Positive evidence of delivery only. Absence does not authorize a retry."""
    if not isinstance(client_id, str) or not client_id:
        return False
    if any(_client_id(q) == client_id for q in _queue(call, thread_id)):
        return True
    records, _ = _recent(call, thread_id, 12)
    return any(e['item']['type'] == 'userMessage' and _client_id(e['item']) == client_id
               for _, e in records)


def _created_at(entry, turn):
    item = entry['item']
    for source, field, scale in ((entry, 'startedAtMs', 1000), (item, 'startedAtMs', 1000),
                                 (entry, 'completedAtMs', 1000), (turn, 'startedAt', 1)):
        value = source.get(field)
        if type(value) in (int, float):
            try:
                return datetime.fromtimestamp(value / scale, timezone.utc).isoformat()
            except (OSError, ValueError, OverflowError):
                continue
    return ''


def _user_text(blocks):
    if not isinstance(blocks, list):
        return ''
    return '\n'.join(block['text'] for block in blocks
                     if isinstance(block, dict) and block.get('type') == 'text'
                     and isinstance(block.get('text'), str))


def _message(item, identity, created_at, *, queued=False):
    """Allowlist public text. Do not copy metadata, raw items or tool output."""
    if queued or item.get('type') == 'userMessage':
        role, phase = 'user', 'user'
        text = _user_text(item.get('input' if queued else 'content'))
    elif item.get('type') == 'agentMessage':
        role, phase = 'assistant', item.get('phase')
        if phase not in (None, 'commentary', 'partial_answer', 'final_answer'):
            return None
        moderation = item.get('moderation') or {}
        display = moderation.get('display') or {}
        if moderation.get('moderated') or display.get('mode', 'show') != 'show':
            return None
        text = item.get('text')
    else:
        return None
    if not isinstance(text, str) or not text.strip():
        return None
    result = {'id': identity, 'role': role, 'content': text, 'created_at': created_at,
              'status': 'queued' if queued else 'complete', 'phase': phase or ''}
    if role == 'user' and _client_id(item):
        result['client_id'] = _client_id(item)
    return result


def history(call, thread_id, limit=12):
    """Return recent turns oldest first, followed by any still queued text."""
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError('请指定 1 至 100 轮对话。')
    # A queued message may enter the history during this read. Check the queue
    # first, then let the recorded userMessage supersede its queued copy.
    queued = list(_queue(call, thread_id))
    records, more = _recent(call, thread_id, limit)
    messages, seen, delivered = [], set(), set()
    for turn, entry in records:
        item = entry['item']
        identity = f"{turn['id']}:{item['id']}"
        msg = _message(item, identity, _created_at(entry, turn))
        if msg and identity not in seen:
            messages.append(msg)
            seen.add(identity)
            if msg.get('client_id'):
                delivered.add(msg['client_id'])
    count = 0
    for submission in queued:
        identity = 'queued:' + submission['id']
        if identity in seen or _client_id(submission) in delivered:
            continue
        seen.add(identity)
        count += 1
        msg = _message(submission, identity, '', queued=True)
        if msg:
            messages.append(msg)
    return {'messages': messages, 'has_more': more, 'queue_count': count}
