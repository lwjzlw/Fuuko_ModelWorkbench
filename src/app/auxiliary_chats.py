"""Turn-scoped display links for auxiliary chats. No transcript or context sharing."""
from datetime import datetime
from functools import lru_cache
import hmac
import json
import os
import re

ENV = 'MW_AUXILIARY_PARENT'
HEADER = 'X-MW-Auxiliary-Parent'
_STAMP = re.compile(r'([0-9a-f]{32})\.([0-9a-f]{64})')


def worker_environment(env, token, run):
    # A backend restarted from inside a worker can itself inherit the old stamp.
    env.pop(ENV, None)
    if run.get('mode') == 'full' and not run.get('parent_run_id'):
        env[ENV] = _stamp(token, run['id'])


def _stamp(token, run_id):
    # A public run ID alone is not evidence of invocation. The per-run marker
    # survives a launcher handover without persisting the server token in a journal.
    signature = hmac.digest(token.encode(), ('mw-auxiliary-v1/' + run_id).encode(), 'sha256')
    return run_id + '.' + signature.hex()


def client_headers(path):
    value = os.environ.get(ENV, '')
    return {HEADER: value} if path in ('/api/chats', '/api/send', '/api/run', '/api/runs/signals') and _STAMP.fullmatch(value) else {}


def active_parent(app, value):
    match = _STAMP.fullmatch(value or '')
    if not match or not hmac.compare_digest(value, _stamp(app.token, match[1])):
        return None
    with app.lock:
        run = app.runs.get(match[1])
        if (not run or run.get('status') != 'running' or run.get('cancel') or run.get('handed_over')
                or run.get('mode') != 'full' or run.get('parent_run_id')):
            return None
        return run['chat_id'], run['message_id']


def director_assignment(store, parent, child_chat_id, child_message_id):
    """Only attach advice to the exact member turn the host accepted for this director."""
    if (parent.get('director_assist') is not True or parent.get('status') != 'running'
            or parent.get('cancel') or parent.get('handed_over')):
        return False
    try:
        with store._connection() as db:
            return db.execute("""SELECT 1 FROM auxiliary_invocations
                WHERE parent_message_id=? AND child_chat_id=? AND child_message_id=?""",
                (parent['message_id'], child_chat_id, child_message_id)).fetchone() is not None
    except ValueError:
        return False  # Optional advice must not block an already accepted turn.


def link(db, parent, child_chat_id, child_message_id, now):
    """Bind in the create/send transaction. Ignore stale, unrelated and ordinary calls."""
    chat_id, message_id = parent
    changed = db.execute("""
        INSERT INTO auxiliary_invocations (parent_message_id, child_chat_id, child_message_id, created_at)
        SELECT m.id, c.id, ?, ?
          FROM messages m JOIN chats owner ON owner.id=m.chat_id JOIN projects p ON p.id=owner.project_id
          JOIN chats c ON c.id=? JOIN projects a ON a.id=c.project_id
         WHERE m.id=? AND m.chat_id=? AND m.role='assistant' AND m.status IN ('pending','streaming')
           AND owner.origin='human' AND c.origin='human' AND c.id<>owner.id
           AND ((a.kind='auxiliary' AND a.parent_project_id=coalesce(p.parent_project_id,p.id))
                OR (a.id=p.id AND a.kind='regular' AND c.subagent IN ('external','worker')))
        ON CONFLICT(parent_message_id,child_chat_id) DO UPDATE SET child_message_id=excluded.child_message_id
        WHERE excluded.child_message_id IS NOT NULL
    """, (child_message_id, now, child_chat_id, message_id, chat_id))
    if changed.rowcount:
        db.execute("UPDATE chats SET subagent='worker' WHERE id=? AND subagent='external'", (child_chat_id,))


# Legacy Codex receipts are useful only when the command actually created the
# auxiliary chat. A chat ID in a prompt, patch, search result or send is insufficient.
_NEW_AUX = re.compile(r'''(?i)(?<![\w.-])mw(?:\.py|\.cmd)?["']?\s+(?:--[\w-]+\s+)*new\s+[^;\r\n|]*?--aux(?:\s|=)''')
_ID_LINE = re.compile(r'[a-f0-9]{32}')


def _created_chats(payload):
    try:
        tools = json.loads(payload)
    except (ValueError, TypeError, RecursionError):
        return
    for tool in tools if isinstance(tools, list) else ():
        if (not isinstance(tool, dict) or tool.get('name') != 'codex_commandExecution'
                or tool.get('status') != 'complete'):
            continue
        result = tool.get('result')
        if (not isinstance(result, dict) or result.get('type') != 'commandExecution'
                or result.get('exitCode') != 0 or result.get('status') != 'completed'):
            continue
        command, output = result.get('command'), result.get('aggregatedOutput')
        start, end = result.get('startedAtMs'), result.get('completedAtMs')
        if (type(start) is not int or type(end) is not int or not isinstance(command, str)
                or not isinstance(output, str) or not _NEW_AUX.search(command)):
            continue
        for line in output.splitlines():
            identity = line.strip()
            if _ID_LINE.fullmatch(identity) and identity not in command:
                yield identity, start, end


@lru_cache(maxsize=256)
def _historical_links(store, message_id, revision):
    """Cache only IDs and command times. A new turn does not reparse old receipts."""
    with store._connection() as db:
        row = db.execute("SELECT payload FROM message_tools WHERE message_id=? AND instr(payload,'--aux')>0",
                         (message_id,)).fetchone()
        return tuple(_created_chats(row['payload'])) if row else ()


def _legacy_candidates(store, db, chat_id, children):
    """Only examine turns within which an auxiliary chat was actually created."""
    from bisect import bisect_left
    dates = sorted(c['created_at'] for c in children.values())
    for row in db.execute("""
        SELECT m.id,m.created_at,m.updated_at FROM messages m JOIN message_tools t ON t.message_id=m.id
        WHERE m.chat_id=? AND m.role='assistant' AND m.status NOT IN ('pending','streaming')
    """, (chat_id,)):
        i = bisect_left(dates, row['created_at'])
        if i == len(dates) or dates[i] > row['updated_at']:
            continue
        for child_id, start, end in _historical_links(store, row['id'], row['updated_at']):
            child = children.get(child_id)
            if child is None or not row['created_at'] <= child['created_at'] <= row['updated_at']:
                continue
            try:
                created = datetime.fromisoformat(child['created_at'].replace('Z', '+00:00')).timestamp() * 1000
            except (ValueError, OSError, OverflowError):
                continue
            if start <= created < end + 1:
                yield row['id'], child_id, row['updated_at']


def list_for_chat(store, chat_id):
    """Only explicit invocations or verified creation receipts from the requested chat."""
    with store._connection() as db:
        owner = store._chat(db, chat_id)
        if owner['origin'] != 'human':
            return []
        project = store._project(db, owner['project_id'])
        family = project['parent_project_id'] or project['id']
        children = {row['id']: row for row in db.execute("""
            SELECT c.id,c.title,c.model,c.provider,c.created_at,c.updated_at,c.archived
              FROM projects p JOIN chats c ON c.project_id=p.id
             WHERE p.kind='auxiliary' AND p.parent_project_id=? AND c.origin='human' AND c.id<>?
        """, (family, chat_id))}
        # Receipt inference remains scoped to the original auxiliary project
        # family. Explicit turn links follow their parent when it is moved.
        legacy = _legacy_candidates(store, db, chat_id, children.copy()) if children else ()
        links = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='auxiliary_invocations'").fetchone():
            for row in db.execute("""
                SELECT a.*,c.id,c.title,c.model,c.provider,c.archived
                  FROM messages m JOIN auxiliary_invocations a ON a.parent_message_id=m.id
                  JOIN chats c ON c.id=a.child_chat_id JOIN projects p ON p.id=c.project_id
                 WHERE m.chat_id=? AND m.role='assistant' AND c.origin='human'
                   AND (p.kind='auxiliary' OR c.subagent='worker')
            """, (chat_id,)):
                children.setdefault(row['child_chat_id'], row)
                links[row['parent_message_id'], row['child_chat_id']] = (
                    row['child_message_id'], row['created_at'], None)
        for parent_id, child_id, cutoff in legacy:
            links.setdefault((parent_id, child_id), (None, children[child_id]['created_at'], cutoff))
        rows = []
        for (parent_id, child_id), (message_id, created, cutoff) in links.items():
            child = children[child_id]
            # A create alone cannot claim any future calls. For legacy links,
            # never show activity from a later turn under the creation receipt.
            message = None
            if message_id:
                message = db.execute("""
                    SELECT id,model,provider,updated_at,status FROM messages
                    WHERE id=? AND chat_id=? AND role='assistant'
                """, (message_id, child_id)).fetchone()
            elif cutoff:
                message = db.execute("""
                    SELECT id,model,provider,updated_at,status FROM messages
                    WHERE chat_id=? AND role='assistant' AND created_at BETWEEN ? AND ?
                    ORDER BY sequence DESC LIMIT 1
                """, (child_id, created, cutoff)).fetchone()
            info = message or child
            status = message['status'] if message else 'created'
            rows.append(dict(parent_chat_id=chat_id, parent_message_id=parent_id, child_chat_id=child_id,
                             child_message_id=message['id'] if message else None, title=child['title'],
                             model=info['model'], provider=info['provider'], archived=bool(child['archived']),
                             status='running' if status in ('pending', 'streaming') else status,
                             created_at=created, updated_at=message['updated_at'] if message else created,
                             source='receipt' if cutoff else 'worker'))
        return sorted(rows, key=lambda row: (row['created_at'], row['child_chat_id']))
