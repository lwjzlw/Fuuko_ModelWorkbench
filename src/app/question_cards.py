"""Answer validation and task-scoped file references shared by MW question cards."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat

ANSWER_KEYS = ('selections', 'custom', 'skipped')
IMAGES = {'.png', '.jpg', '.jpeg', '.jfif', '.gif', '.webp', '.bmp', '.tiff', '.tif', '.avif', '.ico'}
VIEWABLE = IMAGES | {'.md', '.markdown', '.txt', '.log', '.csv', '.tsv', '.tex', '.json', '.xml', '.yaml', '.yml',
                     '.toml', '.ini', '.py', '.js', '.ts', '.css', '.rs', '.java', '.cs', '.go', '.cpp', '.h', '.c',
                     '.html', '.htm', '.svg', '.pdf', '.docx', '.xlsx', '.pptx', '.odt', '.ods', '.odp',
                     '.wav', '.mp3', '.ogg', '.m4a', '.flac', '.mp4', '.webm', '.mov', '.zip'}


def waiting_args(run):
    item = next((t for t in reversed(run.get('tools', []))
                 if t.get('call_id') == run.get('waiting') and t.get('name') == 'ask_user'), {})
    args = item.get('arguments')
    return args if isinstance(args, dict) else {}


def answer(args, body, *, draft=False):
    """Never parse a free-form answer on commas. Labels can themselves contain commas."""
    options = args.get('options') or []
    if not any(k in body for k in ANSWER_KEYS) and not draft:
        value = body.get('text', '').strip()
        if args.get('allow_custom') is False and value not in options:
            raise ValueError('请从当前问题的选项中选择。')
        return value, {}
    if not args or args.get('interaction_kind') == 'permission':
        raise ValueError('此请求不支持结构化回答。')
    labels, custom, skip = body.get('selections', []), body.get('custom', ''), body.get('skipped', False)
    if (not isinstance(labels, list) or len(labels) > 30
            or any(not isinstance(x, str) or not x.strip() or x not in options for x in labels)
            or len(set(labels)) != len(labels)):
        raise ValueError('选项已变化或重复，请重新选择。')
    if not isinstance(custom, str) or type(skip) is not bool:
        raise ValueError('回答格式无效。')
    custom = custom.strip() if not draft else custom
    if custom and args.get('allow_custom') is False:
        raise ValueError('此题不接受自由输入。')
    if len(labels) + bool(custom) > 1 and args.get('multi_select') is not True:
        raise ValueError('此题只能选择一项。')
    text = ', '.join(labels + ([custom] if custom else []))
    if len(text) > 20000 or '\x00' in text:
        raise ValueError('回答不能超过 20000 字或包含空字符。')
    if skip and (draft or args.get('required') is not False or text):
        raise ValueError('此题不能跳过，或回答中仍有内容。')
    if not draft and not text and not skip:
        raise ValueError('请先选择或填写答案。')
    return text, {'selections': labels, 'custom': custom, 'skipped': skip}


def save_draft(folder, run, body):
    """A separate file, outside the worker's *.json inbox and the normal message draft."""
    qid = run.get('waiting')
    if (not qid or qid != body.get('question_id') or run.get('status') != 'running'
            or run.get('replaying') or run.get('cancel')
            or any(i.get('question_id') == qid for i in run['inputs'])):
        raise ValueError('此问题已更新或已回答。')
    _, detail = answer(waiting_args(run), body, draft=True)
    path = folder / 'question.draft'
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps({'question_id': qid, **detail}, ensure_ascii=False), encoding='utf-8')
    os.replace(tmp, path)


def read_draft(folder, run):
    try:
        row = json.loads((folder / 'question.draft').read_text(encoding='utf-8'))
        if isinstance(row, dict) and row.get('question_id') == run.get('waiting'):
            return row
    except (ValueError, OSError):
        pass
    return None


def _paths(text):
    if not isinstance(text, str):
        return
    # Explicit paths, Markdown destinations (including spaces), inline code and bare paths.
    yield text.strip()
    for m in re.finditer(r'\]\(\s*<?([^<>\n]+?)>?\s*\)(?=[\s，。！？、,.;)）\]]|$)|[\x60"“]([^\x60"”\r\n]+)[\x60"”]', text):
        yield m[1] or m[2]
    for part in re.split(r'[\s\x60"<>“”，；。！？、（）【】\[\]：|]+', text):
        if '.' in part and '://' not in part:
            yield part.strip("()',;")


def _attachments(obj):
    files = obj.get('attachments')
    if isinstance(files, list):
        for ref in files[:12]:
            yield ref.get('path') if isinstance(ref, dict) else ref


def _references(args):
    for path in _attachments(args):
        yield None, path
    for path in _paths(args.get('question')):
        yield None, path
    details = args.get('option_details')
    for index, label in enumerate((args.get('options') or [])[:30] if isinstance(args.get('options'), list) else []):
        item = details[index] if isinstance(details, list) and index < len(details) else {}
        item = item if isinstance(item, dict) else {}
        for ref in _attachments(item):
            yield index, ref
        for text in (label, item.get('description'), item.get('preview')):
            for ref in _paths(text):
                yield index, ref


def checked_file(root, value):
    """Do not search, resolve links, read network paths, or probe files outside the workspace."""
    if not root or not value or len(value) > 1000 or re.search(r'[\x00-\x1f<>|*?"]', value):
        return None
    base, path = Path(root), Path(value)
    if not base.is_absolute() or path.suffix.lower() not in VIEWABLE:
        return None
    if not path.is_absolute():
        if path.drive or path.root:
            return None
        path = base / path
    if '..' in path.parts or not path.is_relative_to(base) or str(path).replace('\\', '/').startswith('//'):
        return None
    if os.name == 'nt':
        import ctypes
        if not re.fullmatch('[a-zA-Z]:', path.drive) or ctypes.windll.kernel32.GetDriveTypeW(path.anchor) != 3:
            return None
    for part in path.parts[1:]:
        if (':' in part or part.endswith((' ', '.')) or part.startswith('.') or
                re.match(r'^(?:con|aux|nul|prn|com[0-9¹²³]|lpt[0-9¹²³]) *(?:\.|$)', part, re.I)):
            return None
    try:
        for part in [*reversed(path.parents), path]:
            info = part.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x1400:
                return None
        if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            return path
    except (OSError, ValueError):
        pass
    return None


def bind_files(args, root, clean):
    """Only the server can create question_files. Pin references to this workspace."""
    args = {k: v for k, v in args.items() if k not in ('question_files', 'question_scope')}
    if not root or args.get('interaction_kind') == 'permission':
        return args
    files, seen = [], set()
    for index, value in _references(args):
        if not isinstance(value, str) or not value or len(value) > 1000:
            continue
        try:
            value = clean(value)
        except ValueError:
            continue
        if (index, value) in seen:
            continue
        seen.add((index, value))
        if len(seen) > 120:
            break
        path = checked_file(root, value)
        if path:
            ref = {'path': path.relative_to(root).as_posix(), 'name': path.name, 'image': path.suffix.lower() in IMAGES}
            if index is not None:
                ref['option_index'] = index
            if ref not in files:
                files.append(ref)
            if len(files) >= 12:
                break
    if files:
        args.update(question_files=files, question_scope=scope(root))
    return args


def scope(root):
    return hashlib.sha256(os.fsencode(os.path.normcase(str(Path(root))))).hexdigest()


def resolve(app, query):
    chat_id, qid, rel = query.get('chat_id'), query.get('question_id'), query.get('path')
    if not chat_id or not qid or not rel:
        raise ValueError('请指定会话、提问和文件。')
    if query.get('run_id'):
        with app.lock:
            run = app.runs.get(query['run_id'])
            if not run or run['chat_id'] != chat_id:
                raise ValueError('提问与当前任务不匹配。')
            tools, root = list(run['tools']), run.get('question_workspace')
    else:
        chat = app.store.get_chat(chat_id)
        root = next((p['path'] for p in app.store.projects() if p['id'] == chat['project_id']), None)
        tools = [t for m in chat['messages'] for t in m.get('tools', [])]
    for tool in tools:
        if tool.get('name') != 'ask_user' or tool.get('call_id') != qid:
            continue
        args = tool.get('arguments')
        if not root or not isinstance(args, dict) or args.get('question_scope') != scope(root):
            continue
        if any(ref['path'] == rel for ref in args.get('question_files', [])):
            target = checked_file(root, rel)
            if target:
                return target
    raise ValueError('该文件不属于这道提问，或工作区文件已不可用。')
