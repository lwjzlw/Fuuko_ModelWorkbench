"""会话整理工具包（toolbox pack ``session``）。

- session_organize：会话开头做逻辑归属（工作项/标签）并改标题；不移动任何文件。
- temp_collect：对话结尾把明确列出的临时文件移到 ``work\\<yyyyMMdd>-<task>\\``，写批次
  MANIFEST.md 并在 ``work\\TEMP_INDEX.md`` 登记一行，方便定期清理。只移动、不删除；
  默认只预览。删除始终由用户决定（rules/20-files.md）。
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

MAX_PATHS = 200
MAX_CANDIDATES = 80
MANIFEST_MARKER = '<!-- mw-temp-collect-manifest:v1 -->'
INDEX_MARKER = '<!-- mw-temp-collect-index:v1 -->'

SPECS = {'session': [
    {'name': 'session_organize',
     'description': ('查询工作树 work_node、进度与计划 plan、已有路径 work_paths、标题版本及正式工作项。'
                     'formal_action=create/link/update 接入正式工作项；link/update 必须 item_id+revision，fields 仅 create/update。'
                     'work_item 仍是旧短标签，不是正式归属。title_editable 为 false 时保留用户固定的标题。修改已有标题必须传查询到的 title_revision，版本冲突先重查。'
                     '整批数据库变更事务提交，不移动文件，不把登记/执行完成等同验收。'),
     'parameters': {'type': 'object', 'properties': {
         'title': {'type': 'string', 'description': '新标题，最多 200 字；省略则不改'},
         'work_item': {'type': 'string', 'description': '工作项 ID（如 MW-WI-008）或自定义标签；空串清除；省略则不改'},
         'note': {'type': 'string', 'description': '可选旧短标签说明，最多 500 字'},
         'title_revision': {'type': 'integer', 'description': '读取到的标题版本；修改已有标题必须传当前版本，避免覆盖并发改名'},
         'formal_action': {'type': 'string', 'enum': ['query', 'create', 'link', 'update'], 'description': '正式工作项动作；默认 query'},
         'item_id': {'type': 'string', 'description': '正式工作项 ID，link/update 必需'},
         'revision': {'type': 'integer', 'description': '正式工作项当前 revision，link/update 必需'},
         'fields': {'type': 'object', 'properties': {
             'title': {'type': 'string'}, 'kind': {'type': 'string'}, 'workstream': {'type': 'string'},
             'state': {'type': 'string', 'enum': ['triage', 'active', 'waiting', 'blocked', 'done']},
             'next_action': {'type': 'string'}, 'waiting_on': {'type': 'string'}, 'result': {'type': 'string'},
             'archived': {'type': 'boolean'}}, 'additionalProperties': False,
             'description': '正式字段；done 必须给出结果，不等于用户验收。workstream 是所属工作线名称（大项目里把目标归到工作线）'},
         'work_path': {'type': 'string', 'description': '这项工作在工作树中的位置（按工作内容，不按项目/会话），如“工作台/界面/工作地图”；不存在的节点会自动长出。查询结果的 work_paths 列出已有路径，优先复用'},
         'work_node': {'type': 'string', 'description': '已有工作节点 ID（与 work_path 二选一）'},
         'work_revision': {'type': 'integer', 'description': '替换计划时传 work_node.revision，可防止覆盖并行更新。'},
         'plan_offset': {'type': 'integer', 'description': '长计划只读翻页，传上次的 next_plan_offset。'},
         'plan': {'type': 'array', 'items': {'type': 'object', 'properties': {
             'title': {'type': 'string'}, 'status': {'type': 'string', 'enum': ['pending', 'active', 'done', 'blocked']}},
             'required': ['title'], 'additionalProperties': False},
             'description': '这项工作的步骤清单（整体替换），写在 work_path 指向的工作节点上（未给出时用本会话当前的工作节点）；多步任务开始时写，阶段完成时更新'}},
         'required': [], 'additionalProperties': False}},
    {'name': 'session_inventory',
     'description': '安全历史盘点：仅 human 会话白名单元数据、正式归属和旧短标签。默认当前项目/未归档；all_projects/include_archived 须显式指定。可选首条真人脱敏限长摘录，不含助手正文、私有记忆或凭据。',
     'parameters': {'type': 'object', 'properties': {
         'all_projects': {'type': 'boolean'}, 'include_archived': {'type': 'boolean'},
         'include_first_human': {'type': 'boolean'}, 'query': {'type': 'string'},
         'limit': {'type': 'integer'}, 'offset': {'type': 'integer'}}, 'additionalProperties': False}},
    {'name': 'session_handoff_status',
     'description': '只读自动接续设置、原生/CLI适用原因、持久化包/任务/尝试/检查点统计与近期状态。不含摘要正文；未持久化明确 unknown，不伪装为零。不证明模型已采用。仅当前或指定同项目 human 会话。',
     'parameters': {'type': 'object', 'properties': {'chat_id': {'type': 'string'}}, 'additionalProperties': False}},
    {'name': 'session_classification_preview',
     'description': '旧会话正式归属分类的持久化预览（不应用归属）：明确 chat→item 或 new_triage、理由和该聊天真人 source_id。返回稳定 hash、完整旧值版本/目标、分组规则和 confirmation_phrase；24小时内经 ask_user 真实用户精确确认后才可 session_classification_apply。不改标题/状态/归档。',
     'parameters': {'type': 'object', 'properties': {'mappings': {'type': 'array', 'items': {
         'type': 'object', 'properties': {'chat_id': {'type': 'string'}, 'item_id': {'type': 'string'},
             'new_triage': {'type': 'object', 'properties': {'title': {'type': 'string'}}, 'required': ['title'], 'additionalProperties': False},
             'reason': {'type': 'string'}, 'source_id': {'type': 'string'}},
         'required': ['chat_id', 'reason', 'source_id'], 'additionalProperties': False}}},
         'required': ['mappings'], 'additionalProperties': False}},
    {'name': 'session_classification_apply',
     'description': '仅在用户通过 ask_user 精确确认某个完整预览后应用历史分类批次。只接受 preview_hash 和真实持久化确认回执 message/call ID；泛泛整理授权或模型 confirmed=true 无效。24小时内、同项目同聊天同来源、全批版本匹配才事务关联；不改标题/状态/归档/旧标签，重复应用幂等。',
     'parameters': {'type': 'object', 'properties': {
         'preview_hash': {'type': 'string'}, 'confirmation_message_id': {'type': 'string'},
         'confirmation_call_id': {'type': 'string'}},
         'required': ['preview_hash', 'confirmation_message_id', 'confirmation_call_id'], 'additionalProperties': False}},
    {'name': 'session_closeout',
     'description': '登记/查询分类收尾元数据与索引（不自动验收完成）：record 需要 category、summary，检查依据引用实际 message_id/call_id。',
     'parameters': {'type': 'object', 'properties': {
         'action': {'type': 'string', 'enum': ['record', 'list']},
         'category': {'type': 'string', 'enum': ['code', 'config', 'mixed', 'analysis', 'artifact']},
         'summary': {'type': 'string'}, 'changes': {'type': 'array', 'items': {'type': 'string'}},
         'checks': {'type': 'array', 'items': {'type': 'object', 'properties': {
             'status': {'type': 'string', 'enum': ['passed', 'failed', 'not_run']}, 'summary': {'type': 'string'},
             'message_id': {'type': 'string'}, 'call_id': {'type': 'string'},
             'path': {'type': 'string', 'description': '受测文件的项目相对路径。'},
             'sha256': {'type': 'string', 'description': '与 path 一起提供。仅填测试时获得的 SHA-256，不确定就省略。'},
             'test_dir': {'type': 'string', 'description': '测试目录的项目相对路径，根目录填点号。'}},
             'required': ['status', 'summary'], 'additionalProperties': False}},
         'backups': {'type': 'array', 'items': {'type': 'string'}}, 'activation': {'type': 'string'},
         'pending': {'type': 'array', 'items': {'type': 'string'}, 'description': '只写确实阻塞当前目标的事项，同时给出 waiting_for。未跑的检查用 checks 的 not_run。'},
         'valid_through': {'type':'string','description':'仅当整个工作目标有明确有效期，传最后有效的本地日 YYYY-MM-DD。过期保留历史并退出待办。普通交付期限、文件名、记录日期不填。'},
         'waiting_for': {'type': 'string', 'enum': ['user', 'external'], 'description': 'pending 等用户决定或等外部输入。'},
         'limitations': {'type': 'array', 'items': {'type': 'string'}, 'description': '非阻塞的范围限制，不触发等待。'},
         'next_action': {'type': 'string'},
         'work_path': {'type': 'string', 'description': '这次工作属于工作树中的哪一项（按内容，如“工作台/界面/工作地图”），不是项目或会话名；先用 session_organize 查看已有 work_paths 并复用'},
         'work_node': {'type': 'string', 'description': '已有工作节点 ID（与 work_path 二选一）'},
         'limit': {'type': 'integer'}}, 'required': ['action'], 'additionalProperties': False}},
    {'name': 'temp_collect',
     'description': ('对话结尾使用：把本轮产生的临时脚本、日志、核对/审计文件移到项目 work\\<yyyyMMdd>-<task>\\，'
                     '写 MANIFEST.md 并在 work\\TEMP_INDEX.md 登记，方便用户定期清理；不删除任何文件。'
                     'apply 默认 false 只预览，并列出本轮 write_file 新建的文件供参考。只移动 paths 中明确列出的项目内文件；'
                     '正式成果、源码、测试、配置和 git 已跟踪文件不要列入（已跟踪的会被跳过）。已在 work\\ 下的文件原地登记不移动。'),
     'parameters': {'type': 'object', 'properties': {
         'task': {'type': 'string', 'description': '批次名，简短英文或中文，如 session-tools'},
         'paths': {'type': 'array', 'items': {'type': 'string'}, 'description': '要归集的文件（项目内相对或绝对路径）'},
         'apply': {'type': 'boolean', 'description': '默认 false 预览；true 执行移动'},
         'reason': {'type': 'string', 'description': '可选说明，写入清单'}},
         'required': ['task'], 'additionalProperties': False}},
]}


def available(native):
    return bool(getattr(native, 'chat_id', '')) and not getattr(native, 'delegated', False)


def call(native, name, arguments):
    from native_tools import ToolError
    try:
        if name == 'session_organize':
            return organize(native, arguments)
        if name == 'session_closeout':
            import session_closeout
            return session_closeout.call(native, arguments)
        if name in ('session_inventory', 'session_handoff_status', 'session_classification_preview', 'session_classification_apply'):
            import session_lifecycle
            method = {'session_inventory': 'inventory', 'session_handoff_status': 'handoff_status',
                      'session_classification_preview': 'classification_preview',
                      'session_classification_apply': 'classification_apply'}[name]
            return getattr(session_lifecycle, method)(native, arguments)
        if name == 'temp_collect':
            return collect(native, arguments)
    except ValueError as error:
        raise ToolError('validation', str(error)) from None
    raise ToolError('plugin_tool', '未知会话整理工具。')


# ---------------------------------------------------------------- organize

def work_items(workspace):
    path = Path(workspace) / 'status' / 'work_items.json'
    if not path.is_file() or path.stat().st_size > 4 * 1024 * 1024:
        return None
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (ValueError, UnicodeError, OSError):
        return None
    rows = data.get('work_items') if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return None
    return [{'id': row['id'], 'title': str(row.get('title') or '')} for row in rows
            if isinstance(row, dict) and isinstance(row.get('id'), str) and row.get('retired') is not True]


def _chat_row(store, chat_id):
    with store._connection() as db:
        return dict(store._chat(db, chat_id))


def organize(native, arguments):
    store, chat_id = native.store, native.chat_id
    from session_lifecycle import organize as lifecycle_organize
    plan = arguments.get('plan') if isinstance(arguments, dict) else None
    fields = {'plan', 'work_path', 'work_node', 'work_revision', 'plan_offset'}
    work = {k: v for k, v in arguments.items() if k in fields} if isinstance(arguments, dict) else {}
    if work:
        arguments = {k: v for k, v in arguments.items() if k not in fields}
        if 'plan_offset' in work and (len(work) > 1 or type(work['plan_offset']) is not int or work['plan_offset'] < 0):
            raise ValueError('plan_offset 须为非负整数，限查询计划时使用。')
        if 'work_revision' in work and ('plan' not in work or type(work['work_revision']) is not int or work['work_revision'] < 1):
            raise ValueError('work_revision 需要 plan 和有效的工作节点版本。')
        if any(not isinstance(work[k], str) or not work[k].strip() for k in ('work_path', 'work_node') if k in work):
            raise ValueError('工作路径和节点 ID 不能为空。')
        if work.keys() - {'plan_offset'} and not getattr(native, 'assistant_message_id', ''):
            raise ValueError('更新工作计划需要当前助手消息来源。')
    graph = getattr(store, 'work_graph', None)
    result = lifecycle_organize(native, arguments, work=work if graph is not None else None)
    if graph is not None:
        native._work_snapshot = result['work_node']
        result['work_paths'] = graph.known_paths(project_id=native.project_id)
        plan = None
    if plan is not None:
        item = (result.get('formal_item') or {}).get('id')
        if not item:
            current = store.organization.for_chat(chat_id)['item']
            item = current['id'] if current else None
        if not item:
            raise ValueError('当前会话还没有正式工作项，无法保存计划；先用 formal_action=create 建立。')
        saved = store.work_tree.set_plan(item, plan, actor='assistant')
        result['plan'] = {'item_id': item, 'steps': len(plan), 'revision': saved['revision']}
        result.setdefault('changed', []).append('plan')
    changed, attribution = result['changed'], result['attribution']
    candidates = work_items(native.workspace)
    if candidates is None:
        result['work_items'] = None
        result['note'] = '项目没有 status/work_items.json；work_item 可用自定义短标签（如子项目名）。'
    else:
        ids = {row['id'] for row in candidates}
        if attribution:
            result['known_work_item'] = attribution['work_item'] in ids
        if not changed:
            result['work_items'] = candidates[:MAX_CANDIDATES]
            result['work_items_total'] = len(candidates)
    if changed:
        result['ui'] = ('标题更新已提交；界面收到工具回执后刷新。' if 'title' in changed
                        else '会话归属更新已提交。')
    return result


# ---------------------------------------------------------------- collect

def _slug(task):
    if not isinstance(task, str):
        raise ValueError('task 必须是文本。')
    slug = re.sub(r'[^\w\-]+', '-', task.strip(), flags=re.UNICODE).strip('-_')[:40]
    if not slug:
        raise ValueError('task 不能为空。')
    return slug


def _inside(path, root):
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _git_tracked(root, relatives):
    if not relatives:
        return set()
    # Git projects may be opened below their repository root; worktrees use a
    # .git file rather than a directory. A failed query is not an empty index.
    marker = any(os.path.lexists(parent / '.git') for parent in (root, *root.parents))
    executable = shutil.which('git')
    if not executable:
        if marker:
            raise ValueError('无法核对 git 跟踪状态（未找到 git）；未移动文件。')
        return set()
    environment = {**os.environ, 'LC_ALL': 'C', 'LANG': 'C', 'GIT_OPTIONAL_LOCKS': '0'}
    try:
        located = subprocess.run([executable, '-C', str(root), 'rev-parse', '--is-inside-work-tree'],
                                 capture_output=True, timeout=20, check=False, env=environment)
        if located.returncode != 0:
            if not marker and b'not a git repository' in located.stderr.lower():
                return set()
            raise ValueError('无法确定项目的 git 仓库；未移动文件。')
        if located.stdout.strip() != b'true':
            raise ValueError('项目不是 git 工作树；未移动文件。')
        done = subprocess.run([executable, '--literal-pathspecs', '-C', str(root), 'ls-files', '-z', '--', *relatives],
                              capture_output=True, timeout=20, check=False, env=environment)
    except (OSError, subprocess.SubprocessError):
        raise ValueError('无法核对 git 跟踪状态；未移动文件。') from None
    if done.returncode != 0:
        raise ValueError('git 跟踪状态查询失败；未移动文件。')
    try:
        return {os.path.normcase(item.replace('\\', '/')) for item in done.stdout.decode('utf-8').split('\0') if item}
    except UnicodeError:
        raise ValueError('git 跟踪文件列表无法解码；未移动文件。') from None


def _sha(path):
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for block in iter(lambda: handle.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def _free(target, reserved=()):
    unavailable = lambda path: os.path.lexists(path) or any(
        path.resolve() == item.resolve() for item in reserved)
    if not unavailable(target):
        return target
    for index in range(1, 1000):
        candidate = target.with_name(target.stem + '-' + str(index) + target.suffix)
        if not unavailable(candidate):
            return candidate
    raise ValueError('批次目录中同名文件过多：' + target.name)


def _rel(path, root):
    return path.relative_to(root).as_posix()


def _record_path(directory, filename, marker):
    """Reuse only our tagged ledger; never append to an unrelated artifact."""
    base = directory / filename
    for index in range(1000):
        path = base if not index else base.with_name(base.stem + '-' + str(index) + base.suffix)
        if not os.path.lexists(path):
            return path
        if path.is_file() and not path.is_symlink():
            try:
                with path.open('r', encoding='utf-8') as handle:
                    if handle.readline(200).rstrip('\r\n') == marker:
                        return path
            except (OSError, UnicodeError):
                pass
    raise ValueError('归集记录的同名文件过多；未移动文件。')


def collect(native, arguments):
    root = Path(str(native.workspace)).resolve()
    work = root / 'work'
    slug = _slug(arguments['task'])
    stamp = datetime.now().astimezone()
    batch = work / (stamp.strftime('%Y%m%d') + '-' + slug)
    if not _inside(batch.resolve(), root):
        raise ValueError('归集目标解析后不在项目目录内；未移动文件。')
    manifest_path = _record_path(batch, 'MANIFEST.md', MANIFEST_MARKER)
    index_path = _record_path(work, 'TEMP_INDEX.md', INDEX_MARKER)
    reserved = (manifest_path, index_path)
    paths = arguments.get('paths') or []
    if len(paths) > MAX_PATHS:
        raise ValueError('一次最多归集 ' + str(MAX_PATHS) + ' 个文件。')
    apply = arguments.get('apply') is True

    created = []
    for raw in getattr(native, 'created_files', []) or []:
        path = Path(raw)
        if path.is_file() and _inside(path.resolve(), root):
            created.append({'path': str(path), 'in_work': _inside(path.resolve(), work)})

    items, seen, relatives = [], set(), []
    for raw in paths:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError('paths 中每项都必须是非空文本。')
        path = Path(raw)
        path = (path if path.is_absolute() else root / path).resolve()
        key = os.path.normcase(str(path))
        if key in seen:
            continue
        seen.add(key)
        item = {'path': str(path)}
        if not _inside(path, root):
            item['status'] = 'skipped'; item['why'] = '不在项目目录内'
        elif '.git' in (part.lower() for part in path.relative_to(root).parts):
            item['status'] = 'skipped'; item['why'] = '仓库元数据'
        elif any(path == record.resolve() for record in reserved):
            item['status'] = 'skipped'; item['why'] = '归集工具的记录文件'
        elif not path.exists():
            item['status'] = 'skipped'; item['why'] = '文件不存在'
        elif not path.is_file():
            item['status'] = 'skipped'; item['why'] = '不是文件（目录请逐个列出，或本就放在 work 下）'
        elif _inside(path, work):
            item['status'] = 'in_place'; item['rel'] = _rel(path, root)
        else:
            item['status'] = 'move'; item['rel'] = _rel(path, root)
            relatives.append(item['rel'])
        items.append(item)

    tracked = _git_tracked(root, relatives)
    for item in items:
        if item['status'] == 'move' and os.path.normcase(item['rel']) in tracked:
            item['status'] = 'skipped'; item['why'] = 'git 已跟踪，不是临时文件'
        if item['status'] == 'move':
            item['target'] = str(_free(batch / item['rel'], reserved))

    result = {'batch_dir': str(batch), 'apply': apply, 'items': items,
              'counts': {s: sum(1 for i in items if i['status'] == s) for s in ('move', 'in_place', 'skipped')},
              'created_this_run': created[:MAX_PATHS]}
    if not apply:
        result['note'] = ('预览：未移动任何文件。核对 items 后用相同参数加 apply=true 执行；'
                          'created_this_run 仅供参考，正式成果不要列入。')
        return result

    rows = []
    for item in items:
        if item['status'] == 'skipped':
            continue
        source = Path(item['path'])
        try:
            size, digest = source.stat().st_size, _sha(source)
            if item['status'] == 'move':
                target = _free(Path(item['target']), reserved)
                if not _inside(target.resolve(), root):
                    raise OSError('归集目标解析后不在项目目录内。')
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(source), str(target))
                item['target'], item['status'] = str(target), 'moved'
                item['sha256_before'], item['sha256_after'] = digest, _sha(target)
                if item['sha256_after'] != digest:
                    item['status'] = 'failed'
                    item['why'] = '文件已移动但前后 SHA256 不一致；目标保留，请核对并勿重复移动。'
                    rows.append((item['rel'], _rel(target, root), size, digest, '已移动，校验失败'))
                    continue
                rows.append((item['rel'], _rel(target, root), size, digest, '已移动'))
            else:
                rows.append((item['rel'], item['rel'], size, digest, '原在 work，未移动'))
        except OSError as error:
            item['status'] = 'failed'
            item['why'] = (error.strerror or type(error).__name__)
    result['counts'] = {s: sum(1 for i in items if i['status'] == s)
                        for s in ('moved', 'in_place', 'skipped', 'failed')}
    if rows:
        title = _chat_row(native.store, native.chat_id)['title']
        _write_manifest(manifest_path, stamp, title, native.chat_id, arguments.get('reason', ''), rows)
        _write_index(index_path, root, batch, manifest_path, stamp, title, native.chat_id, result['counts'])
        result['manifest'] = str(manifest_path)
        result['index'] = str(index_path)
    result['note'] = '只移动和登记，未删除任何文件；是否删除由用户决定。'
    return result


def _cell(text):
    return str(text).replace('|', '\\|').replace('\r', ' ').replace('\n', ' ')


def _write_manifest(path, stamp, title, chat_id, reason, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [] if path.exists() else [MANIFEST_MARKER, '# 临时文件批次清单', '',
                                      '本目录由 temp_collect 归集；文件只移动未删除，删除由用户决定。', '']
    lines += ['## ' + stamp.isoformat(timespec='seconds') + ' · 「' + _cell(title) + '」(' + chat_id + ')', '']
    if reason:
        lines += ['说明：' + _cell(reason), '']
    lines += ['| 原路径 | 现路径 | 字节 | SHA256 | 状态 |', '|---|---|---:|---|---|']
    lines += ['| ' + ' | '.join([_cell(a), _cell(b), str(size), digest, state]) + ' |'
              for a, b, size, digest, state in rows]
    with path.open('a', encoding='utf-8', newline='\n') as handle:
        handle.write('\n'.join(lines) + '\n\n')


def _write_index(path, root, batch, manifest_path, stamp, title, chat_id, counts):
    path.parent.mkdir(parents=True, exist_ok=True)
    head = '' if path.exists() else (INDEX_MARKER + '\n# work 临时文件索引\n\n由 temp_collect 追加；每行一个批次。清理前看链接中的批次清单，'
                                     '删除由用户决定。\n\n| 时间 | 批次目录 | 移动/原位 | 对话 |\n|---|---|---|---|\n')
    line = ('| ' + stamp.strftime('%Y-%m-%d %H:%M') + ' | ' + _rel(batch, root)
            + ' ([清单](' + _rel(manifest_path, path.parent) + ')) | '
            + str(counts.get('moved', 0)) + '/' + str(counts.get('in_place', 0)) + ' | '
            + _cell(title) + ' (' + chat_id[:8] + ') |\n')
    with path.open('a', encoding='utf-8', newline='\n') as handle:
        handle.write(head + line)
