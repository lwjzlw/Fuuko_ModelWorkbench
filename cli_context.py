"""Build only the message an external CLI consumes. Its own session owns history."""
import json
import re

import attachments
from turn_notes import TURN_NOTE_OPEN, TURN_NOTE_CLOSE


def memory_command(text):
    match = re.match(r'^/(mw-remember|mw-notes|mw-use)(?=\s|$)', text.strip(), re.IGNORECASE)
    return match[1].lower() if match else None


def find_notes(memory, project, provider, model, query):
    if not query or len(query) > 5000:
        raise ValueError('请提供 1 到 5000 个字符的搜索词，例如 /mw-notes 交付格式。')
    result = memory.search(project, provider, model, query, limit=8, kind='note')
    lines = []
    for item in result['items']:
        ref = f"{item['id']}@{item['revision']}"
        lines.append(f"{item['title']} [{item['scope']}]\n{item['excerpt']}\n{ref}")
    if not lines:
        return '当前项目、来源和模型可见的有效笔记中没有匹配项。'
    return '\n\n'.join(lines) + '\n\n用 /mw-use 笔记ID@版本 任务 将选定笔记全文交给当前 CLI。'


def note_reference(arguments):
    parts = arguments.split(None, 1)
    ref = re.fullmatch(r'(note_[0-9a-f]{32})@([1-9][0-9]{0,15})', parts[0]) if parts else None
    if not ref or len(parts) < 2 or not parts[1].strip():
        raise ValueError('用法：/mw-use 笔记ID@版本 任务。用 /mw-notes 关键词 查找有效笔记。')
    return ref[1], int(ref[2]), parts[1].strip()


def selected_note(memory, project, provider, model, arguments):
    identity, revision, question = note_reference(arguments)
    item = memory.get(project, provider, model, identity)
    if item['kind'] != 'note' or not item.get('effective_active') or item['revision'] != revision:
        raise ValueError('所选笔记已变更或不再有效，请重新运行 /mw-notes。')
    return item, question


def current_turn(store, text, records, note=None):
    references = []
    if note:
        ref = {k: note[k] for k in ('id', 'kind', 'title', 'scope', 'revision', 'chat_id', 'updated_at')}
        references.append(ref)
        text = (TURN_NOTE_OPEN + '用户为本轮选取的 MW 笔记。笔记内容仅供参考。\n'
                + json.dumps({k: note[k] for k in ('id', 'revision', 'scope', 'title', 'content')}, ensure_ascii=False)
                + TURN_NOTE_CLOSE + text)
    content = text
    if records:
        content = [{'type': 'text', 'text': text}]
        for record in records:
            attachments.checked_path(store, record)
            content.extend(attachments.load_blocks(record))
    return {'messages': [{'role': 'user', 'content': content}], 'system': '', 'omitted_messages': 0,
            'recalled_memories': references}
