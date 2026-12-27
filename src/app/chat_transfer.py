"""Move a user chat between ordinary projects without moving workspace files.

The desktop handler owns the run lock and checks live jobs and sub-agent status.
The existing Store.move_chat operation remains limited to auxiliary filing.
"""
from contextlib import ExitStack
import json
from pathlib import Path
import uuid

from attachments import checked_path
from organization_store import now
from session_lifecycle import create_item, link_item
from store import _chat_row, decode_draft


def _imported_supplements(db, chat_id):
    """Migrated mid-turn uploads live on receipts, outside message_attachments."""
    rows = db.execute('''SELECT t.message_id,t.payload FROM messages m
        JOIN session_transfer_items i ON i.message_id=m.id
        JOIN message_tools t ON t.message_id=m.id
        WHERE m.chat_id=? AND instr(t.payload,'"user_followup"')''', (chat_id,))
    for row in rows:
        tools = json.loads(row['payload'])
        files = [item for call in tools if call.get('name') == 'user_followup'
                 and isinstance(call.get('arguments'), dict)
                 for item in call['arguments'].get('attachments', [])]
        if files:
            yield row['message_id'], tools, files


def move_attachments(store, db, chat_id, source, target):
    """Move exclusive IDs. Shared uploads keep their source ID and immutable bytes."""
    if db.execute('SELECT 1 FROM composer_drafts WHERE project_id=? AND chat_key=?',
                  (target, chat_id)).fetchone():
        raise ValueError('目标项目已有同一会话的草稿，为保留双方内容，未移动。')
    row = db.execute('SELECT payload FROM composer_drafts WHERE project_id=? AND chat_key=?',
                     (source, chat_id)).fetchone()
    draft = decode_draft(row['payload']) if row else None
    ids = {r[0] for r in db.execute('''SELECT a.attachment_id FROM message_attachments a
        JOIN messages m ON m.id=a.message_id WHERE m.chat_id=?''', (chat_id,))}
    if draft:
        ids.update(draft.get('attachment_ids', []))
    # The original archive and the continued chat share the immutable
    # supplement. Keep its existing ID valid for the source when moving either.
    supplements = list(_imported_supplements(db, chat_id))
    shared = {item['id'] for _, _, files in supplements for item in files}
    ids.update(shared)
    if ids:
        # A draft-only upload here may already be attached to some other chat.
        shared.update(r[0] for r in db.execute('''SELECT DISTINCT a.attachment_id
            FROM message_attachments a JOIN messages m ON m.id=a.message_id
            JOIN attachments t ON t.id=a.attachment_id
            WHERE m.chat_id<>? AND t.project_id=?''', (chat_id, source)))
        for other in db.execute('SELECT payload FROM composer_drafts WHERE project_id=? AND chat_key<>?',
                                (source, chat_id)):
            try:
                shared.update(decode_draft(other['payload'])['attachment_ids'])
            except ValueError:
                # An unreadable, unrelated draft must not lose any existing references.
                shared.update(ids)
    remapped = {}
    for identity in ids:
        record = db.execute('SELECT path,size FROM attachments WHERE id=? AND project_id=?',
                            (identity, source)).fetchone()
        if not record:
            raise ValueError('会话附件不存在或不属于原项目，未移动。')
        try:
            checked_path(store, record)
        except (OSError, RuntimeError, ValueError):
            raise ValueError('会话附件副本缺失或发生变化，未移动。') from None
        if identity not in shared:
            db.execute('UPDATE attachments SET project_id=? WHERE id=?', (target, identity))
            continue
        # Uploads are immutable and live under the private attachments root. Each
        # project gets its own ID, so the original chat/draft can still use its copy.
        remapped[identity] = new_id = uuid.uuid4().hex
        db.execute('''INSERT INTO attachments
            (id,project_id,name,mime,kind,size,path,extracted_text,warning,created_at)
            SELECT ?,?,name,mime,kind,size,path,extracted_text,warning,created_at
            FROM attachments WHERE id=?''', (new_id, target, identity))
        db.execute('''UPDATE message_attachments SET attachment_id=? WHERE attachment_id=?
            AND message_id IN (SELECT id FROM messages WHERE chat_id=?)''', (new_id, identity, chat_id))
    for message_id, tools, files in supplements:
        for item in files:
            item['id'] = remapped[item['id']]
        db.execute('UPDATE message_tools SET payload=? WHERE message_id=?',
                   (json.dumps(tools, ensure_ascii=False, separators=(',', ':')), message_id))
    if row:
        draft['attachment_ids'] = [remapped.get(i, i) for i in draft.get('attachment_ids', [])]
        db.execute('''UPDATE composer_drafts SET project_id=?,payload=?
            WHERE project_id=? AND chat_key=?''',
                   (target, json.dumps(draft, ensure_ascii=False), source, chat_id))
    # The materialized draft already includes the returns. Do not replay
    # source-project attachment IDs in the destination after a move.
    db.execute('UPDATE composer_receipts SET payload=NULL WHERE chat_id=?', (chat_id,))
    return remapped


def _move_work(store, db, chat, target, tables):
    # Live chat attribution follows the conversation. Historical evidence, closeout
    # paths and shared goals still describe work performed in the original project.
    db.execute("UPDATE work_links SET project_id=? WHERE kind='chat' AND ref_id=?", (target, chat['id']))
    link = db.execute('SELECT item_id FROM organization_chats WHERE chat_id=?', (chat['id'],)).fetchone()
    if not link:
        return
    org, item_id = store.organization, link['item_id']
    before = org.snapshot(db, item_id)
    item = before['item']
    automatic = (item['project_id'] == chat['project_id'] and len(before['chats']) == 1
                 and not before['evidence'] and not item['workstream'] and item['state'] == 'triage'
                 and db.execute("""SELECT 1 FROM organization_events WHERE item_id=?
                                AND actor='system' AND operation='create'""", (item_id,)).fetchone()
                 and not db.execute("""SELECT 1 FROM organization_events WHERE item_id=?
                                    AND actor<>'system' AND operation<>'chat_move'""",
                                    (item_id,)).fetchone()
                 and not db.execute('SELECT 1 FROM organization_steps WHERE item_id=?', (item_id,)).fetchone()
                 and ('task_closeouts' not in tables or not db.execute(
                     'SELECT 1 FROM task_closeouts WHERE item_id=?', (item_id,)).fetchone()))
    if automatic:
        db.execute('UPDATE organization_items SET project_id=? WHERE id=?', (target, item_id))
    else:
        db.execute('DELETE FROM organization_chats WHERE chat_id=?', (chat['id'],))
        fresh = create_item(org, db, target, {'title': chat['title']}, 'system', '')
        link_item(org, db, chat, fresh, 'system', '')
    org.bump(db, item_id)
    org.event(db, item_id, 'chat_move', before)


def _restore_binding(saved, active):
    if active.exists():
        raise ValueError('CLI 绑定已由别处更新，原绑定保留在本机。')
    saved.rename(active)


def _detach_cli(store, chat_id, source, rollback):
    # Some CLI adapters resume a native session by chat ID alone. Keep the
    # original mapping beside it, outside the adapters' *.json lookup.
    from cli_adapter_common import session_path
    detached = False
    for kind in ('agy', 'claude', 'codex', 'dsh', 'kimi', 'qoder'):
        active = session_path(store.data_dir, kind, chat_id)
        try:
            active.lstat()
        except FileNotFoundError:
            continue
        if active.resolve(strict=True) != active or not active.is_file():
            raise ValueError('CLI 绑定位置异常，未移动对话。')
        if kind == 'codex':
            try:
                payload = json.loads(active.read_text(encoding='utf-8'))
            except (ValueError, RecursionError):
                raise ValueError('无法核对本机 Codex 绑定，未移动会话。') from None
            # Removing an explicit reset marker would re-enable transcript catch-up.
            if payload == {'reset': True}:
                continue
        saved = active.with_suffix('.before-move-' + source + '-' + uuid.uuid4().hex)
        active.rename(saved)
        rollback.callback(_restore_binding, saved, active)
        detached = True
    return detached


def move(store, chat_id, project_id, expected_project_id):
    """Return the new chat header plus draft ID changes and CLI detachment status."""
    with ExitStack() as rollback:
        with store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            chat = store._chat(db, chat_id)
            if chat['project_id'] != expected_project_id:
                raise ValueError('会话所属项目已变更，请刷新列表后重试。')
            source = store._project(db, expected_project_id)
            target = store._project(db, project_id)
            if (chat['origin'] != 'human' or chat['subagent']
                    or source['kind'] != 'regular' or target['kind'] != 'regular'):
                raise ValueError('只能在普通项目之间移动用户会话。')
            if source['archived'] or target['archived']:
                raise ValueError('项目已归档，请先恢复项目。')
            if expected_project_id == project_id:
                return dict(_chat_row(chat), attachment_id_map={}, cli_detached=False)
            if Path(store._project_path(target['path'])) != Path(target['path']):
                raise ValueError('目标工作区位置已变更，请先检查项目设置。')
            if db.execute("SELECT 1 FROM messages WHERE chat_id=? AND status IN ('pending','streaming') LIMIT 1",
                          (chat_id,)).fetchone():
                raise ValueError('会话还有任务在运行，请结束后再移动。')
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            remapped = move_attachments(store, db, chat_id, expected_project_id, project_id)
            _move_work(store, db, chat, project_id, tables)
            if 'recall_documents' in tables:
                # Re-scope searchable transcripts only. Project notes stay where authored.
                db.execute("""UPDATE recall_documents SET project_id=? WHERE chat_id=? AND kind='archive'
                    AND message_id IN (SELECT id FROM messages WHERE chat_id=?)""",
                           (project_id, chat_id, chat_id))
            if 'handoffs' in tables:
                # Old snapshots can contain absolute paths and attachment IDs.
                db.execute("""UPDATE handoffs SET state=CASE WHEN state='installed' THEN 'revoked' ELSE 'rejected' END,
                    reason='会话已移动到其他项目。',updated_at=?
                    WHERE chat_id=? AND state IN ('installed','pending','ready')""", (now(), chat_id))
            db.execute('UPDATE chats SET project_id=? WHERE id=?', (project_id, chat_id))
            result = _chat_row(store._chat(db, chat_id))
            try:
                detached = _detach_cli(store, chat_id, expected_project_id, rollback)
            except OSError:
                raise ValueError('未能保留原 CLI 绑定，未移动会话。') from None
        rollback.pop_all()  # SQLite commit succeeded, allow new CLI sessions in the destination.
    return dict(result, attachment_id_map=remapped, cli_detached=detached)
