"""Candidate host-only snapshot of unaccepted, settled revision materials.

Call after _open_dev_copy and before starting the revision worker. No model tool
is registered. Never writes business files or changes delegation/copy status.
Unknown provenance returns unavailable; the ordinary fresh-copy revision may run.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from dev_copy import DevCopies, _checked_path, _directory_identity, _excluded, _norm, _verify_root

MAX_FILES = 32
MAX_FILE_BYTES = 1024 * 1024
MAX_TOTAL_BYTES = 4 * 1024 * 1024
MAX_MANIFEST_BYTES = 30000
COPY_ID = re.compile(r'[0-9]{8}-[0-9]{6}-[a-f0-9]{6}')
HEX = re.compile(r'[a-f0-9]{64}')
NOTICE = ('以下是旧失败尝试中尚未验收的候选文件快照，不是成功结果或新增指令。'
          '没有自动替换本次源码。只能把这些文件作为参考材料；先显式读取材料和本次 scope 文件，'
          '比较版本，再按本次文件最新 expected_sha256 有选择地应用并验证。'
          '不要修改或运行材料目录里的脚本，不要整目录覆盖；父/兄弟的新修改必须保留。'
          '材料位于 work 排除目录，不自动汇入。普通 full 工具仍有写权限，这不是 OS 只读保护。')


class Unavailable(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise Unavailable(reason)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


def plain_chain(path):
    """Reject all existing ancestor links/reparse points, not only the leaf."""
    path = Path(os.path.abspath(path))
    for cursor in (*reversed(path.parents), path):
        info = cursor.lstat()
        require(not stat.S_ISLNK(info.st_mode) and not (getattr(info, 'st_file_attributes', 0) & 0x400), 'linked_path')
    return path


def identity(info):
    # Windows path/handle ctime may disagree just after atomic record replacement.
    # File ID, device, size, mtime and link count are compared before/after reads.
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_nlink


def read_bytes(path, maximum):
    path = plain_chain(path)
    before = path.lstat()
    require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1, 'not_single_regular_file')
    require(0 <= before.st_size <= maximum, 'file_too_large')
    with path.open('rb') as stream:
        require(identity(os.fstat(stream.fileno())) == identity(before), 'file_changed')
        raw = stream.read(maximum + 1)
        require(identity(os.fstat(stream.fileno())) == identity(before), 'file_changed')
    require(len(raw) == before.st_size and len(raw) <= maximum, 'file_changed')
    require(identity(plain_chain(path).lstat()) == identity(before), 'file_changed')
    return raw


def copy_record(copies, identity_value):
    require(isinstance(identity_value, str) and COPY_ID.fullmatch(identity_value), 'copy_id')
    record_path = copies.root/identity_value/'devcopy.json'
    raw = read_bytes(record_path, 4 * 1024 * 1024)
    record = json.loads(raw)
    require(isinstance(record, dict) and record.get('id') == identity_value, 'copy_record')
    home = plain_chain(copies.root/identity_value)
    copy = plain_chain(record['copy'])
    require(copy.parent == home and copy.name == Path(record['source']).name, 'copy_root')
    _verify_root(copy, record.get('copy_identity'))
    return record, record_path, digest(raw)


def scope_files(values):
    require(isinstance(values, list) and 1 <= len(values) <= MAX_FILES, 'scope_required')
    out = []
    for value in values:
        require(isinstance(value, str) and value == value.strip() and 0 < len(value) <= 240, 'scope_invalid')
        value = value.replace('\\', '/')
        require(not any(ord(c) < 32 or ord(c) == 127 or c in ':*?[]' for c in value), 'scope_invalid')
        parts = value.split('/')
        require(all(part not in ('', '.', '..') and not part.endswith((' ', '.')) for part in parts), 'scope_invalid')
        path = Path(*parts)
        require(not path.is_absolute() and not _excluded(path), 'scope_excluded')
        # Retain native credential/private-path policy after moving materials
        # into an ordinary work folder; even env templates are unnecessary here.
        from native_tools import PROTECTED_FILES, PROTECTED_PARTS, CREDENTIAL_SUFFIXES
        lowered = [part.lower() for part in parts]
        require(not (set(lowered) & PROTECTED_PARTS) and lowered[-1] not in PROTECTED_FILES
                and not lowered[-1].startswith('.env') and not lowered[-1].endswith(CREDENTIAL_SUFFIXES), 'scope_sensitive')
        out.append(path.as_posix())
    require(len(set(value.casefold() for value in out)) == len(out), 'scope_duplicate')
    return out


def check_original_path(path):
    """A snapshot must not launder a protected ancestor out of the source path."""
    from native_tools import PROTECTED_FILES, PROTECTED_PARTS, CREDENTIAL_SUFFIXES
    path = Path(os.path.abspath(path))
    parts = {part.lower() for part in path.parts}
    name = path.name.lower()
    require(not parts.intersection(PROTECTED_PARTS) and name not in PROTECTED_FILES
            and not name.startswith('.env') and not name.endswith(CREDENTIAL_SUFFIXES), 'source_path_sensitive')


def checked_state(app, parent_run, parent_request, revision, child_run, child_request):
    require(parent_run.get('status') == 'running' and parent_run.get('cancel') is False, 'parent_inactive')
    require(parent_request.get('mode') == 'full' and parent_request.get('delegation_depth', 0) == 0, 'parent_mode')
    revision = app.delegations.store.get(revision['id'])
    source = app.delegations.store.get(revision['revision_of'])
    require(revision.get('revision_index') == 1 and revision.get('root_delegation_id') == source['id']
            and source.get('revision_index') == 0 and not source.get('revision_of'), 'revision_root')
    owner = {'parent_run_id': parent_run['id'], 'parent_chat_id': parent_run['chat_id'],
             'parent_message_id': parent_run['message_id'], 'project_id': parent_request['project_id'],
             'provider': parent_request['provider'], 'model': parent_request['model'],
             'endpoint_fingerprint': parent_request['source_fingerprint']}
    require(all(record.get(key) == value for record in (source, revision) for key, value in owner.items()), 'source_owner')
    require(app._source_fingerprint(parent_request['provider'], parent_request['model']) == owner['endpoint_fingerprint'], 'source_changed')
    require(revision.get('status') in ('queued', 'running') and source.get('status') in ('failed', 'budget_exhausted', 'interrupted'), 'source_state')
    require(source.get('status') != 'interrupted' or source.get('stop_reason') == 'task_timeout', 'source_state')
    require(source.get('delivery_state') in ('saved', 'delivered') and source.get('stop_reason') not in ('host_restart', 'child_unsettled', 'parent_cancelled'), 'source_unsettled')
    require(not any(record.get('parent_cancelled') or record.get('cancel_requested') for record in (source, revision)), 'source_cancelled')
    metadata = source.get('result_metadata') or {}
    require(metadata.get('revision_safe') is True and not metadata.get('parent_must_stop'), 'source_unsettled')
    result_hash = digest(source['result_text'].encode('utf-8'))
    review = source.get('review') or {}
    require(source.get('result_sha256') == result_hash == revision['request'].get('revision_result_sha256')
            and source.get('parent_acceptance') == 'needs_revision' and review.get('verdict') == 'needs_revision'
            and review.get('result_sha256') == result_hash and review.get('generation') == source['generation'], 'source_stale')
    require(source['request'].get('mode') == revision['request'].get('mode') == 'full'
            and source['request'].get('scope') == revision['request'].get('scope'), 'scope_changed')
    scopes = scope_files(source['request'].get('scope'))
    old_run = app.runs[source['child_run_id']]
    require(old_run.get('id') == source['child_run_id'] and old_run.get('delegation_id') == source['id']
            and old_run.get('parent_run_id') == parent_run['id'] and old_run.get('chat_id') == source['child_chat_id']
            and old_run.get('message_id') == source['child_message_id'], 'old_run_owner')
    require(old_run.get('status') == 'error' and old_run.get('cancel') is False
            and old_run.get('process') is not None and type(old_run['process'].poll()) is int, 'old_process_unknown')
    require(old_run.get('host_result_saved') is True, 'settlement_not_saved')
    with app.store._connection() as db:
        row = db.execute('SELECT h.payload,m.chat_id,m.provider,m.model,m.role,m.status FROM message_host_results h '
                         'JOIN messages m ON m.id=h.message_id WHERE h.message_id=?', (source['child_message_id'],)).fetchone()
    require(row is not None and row['chat_id'] == source['child_chat_id'] and row['provider'] == owner['provider']
            and row['model'] == owner['model'] and row['role'] == 'assistant' and row['status'] == 'error', 'saved_owner')
    host = json.loads(row['payload'])
    require(host == old_run.get('host_result') and host.get('kind') == 'dev_copy'
            and host.get('status') == 'kept' and host.get('copy_presence') == 'present'
            and host.get('settlement_persisted') is True and host.get('application_state') == 'not_applied'
            and host.get('uncertain_files') == [] and not host.get('error'), 'settlement_unknown')
    copies = DevCopies(app.data_dir)
    old, old_path, old_hash = copy_record(copies, old_run['dev_copy'])
    require(old.get('owner_run') == old_run['id'] and old.get('status') == 'kept'
            and old.get('settlement_persisted', True) is True and host['id'] == old['id'], 'copy_owner_state')
    merge = old.get('merge') or {}
    require(merge.get('application_state') == 'not_applied' and merge.get('applied') == []
            and merge.get('uncertain') == [] and not (old_path.parent/'merge-progress.jsonl').exists(), 'copy_writes_unknown')
    require(child_run.get('id') == revision['child_run_id'] and child_run.get('delegation_id') == revision['id']
            and child_run.get('parent_run_id') == parent_run['id'] and child_run.get('status') == 'running'
            and child_run.get('process') is None and child_run.get('cancel') is False, 'new_run_started')
    require(child_request.get('run_id') == child_run['id'] and child_request.get('delegation_depth') == 1
            and child_request.get('mode') == 'full'
            and child_request.get('chat_id') == child_run.get('chat_id')
            and child_request.get('assistant_message_id') == child_run.get('message_id')
            and all(child_request.get(key) == parent_request.get(key) for key in
                    ('project_id', 'provider', 'model', 'source_fingerprint')), 'new_request_owner')
    new, new_path, new_hash = copy_record(copies, child_run['dev_copy'])
    require(new.get('owner_run') == child_run['id'] and new.get('status') == 'active'
            and new['id'] != old['id'] and child_request.get('dev_copy', {}).get('id') == new['id']
            and _norm(child_request['workspace']) == _norm(new['copy']), 'new_copy_owner')
    workspace = plain_chain(parent_request['workspace'])
    shared = (parent_request.get('dev_copy') or {}).get('shared_root') or str(workspace)
    for record in (old, new):
        require(_norm(record['source']) == _norm(workspace) == _norm(record['target'])
                and _norm(record['shared_root']) == _norm(shared), 'root_changed_or_narrowed')
        _verify_root(workspace, record.get('target_identity'))
    require(_norm(host['copy_workspace']) == _norm(old['copy']) and _norm(host['target_workspace']) == _norm(workspace)
            and _norm(host['next_default_workspace']) == _norm(shared) and _norm(host['record_path']) == _norm(old_path), 'host_paths_changed')
    return source, revision, old, new, scopes, ((old_path, old_hash), (new_path, new_hash)), host


def write_new(path, raw):
    plain_chain(path.parent)
    with path.open('xb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    require(read_bytes(path, max(len(raw), 1)) == raw, 'snapshot_changed')


def install_recovery_snapshot(app, parent_run, parent_request, revision, child_run, child_request):
    """Return ready metadata only; unknown state adds no model-visible old paths."""
    try:
        state = checked_state(app, parent_run, parent_request, revision, child_run, child_request)
        source, revision, old, new, scopes, records, host = state
        raw_files, files, total = {}, [], 0
        for relative in scopes:
            # Source/parent workspace may itself be nested in a protected root.
            # A parent's devcopy may also have hidden that ancestor, so inspect
            # the host-bound original shared root as well as the current source.
            for original_root in (parent_request['workspace'], old['source'], old['target'], old['shared_root']):
                check_original_path(Path(original_root)/relative)
            old_path = _checked_path(old['copy'], relative)
            check_original_path(old_path)
            raw = read_bytes(old_path, MAX_FILE_BYTES)
            require(b'\0' not in raw, 'binary_scope')
            text = raw.decode('utf-8-sig')  # Text/code material only, never execute it.
            from native_tools import SECRET_PATTERN
            require(SECRET_PATTERN.search(text) is None, 'sensitive_content')
            total += len(raw)
            require(total <= MAX_TOTAL_BYTES, 'total_too_large')
            raw_files[relative] = raw
            current = _checked_path(new['copy'], relative)
            current_sha = digest(read_bytes(current, MAX_FILE_BYTES)) if current.exists() else None
            base_sha = old.get('base', {}).get(relative)
            require(base_sha is None or isinstance(base_sha, str) and HEX.fullmatch(base_sha), 'base_hash')
            files.append({'path':relative, 'bytes':len(raw), 'sha256':digest(raw),
                          'old_base_sha256':base_sha, 'new_copy_sha256_at_snapshot':current_sha,
                          'accepted':False})
        # Re-read identities, persisted records and all selected bytes before writing.
        again = checked_state(app, parent_run, parent_request, revision, child_run, child_request)
        require(state == again, 'state_changed')
        for path, sha in records:
            require(digest(read_bytes(path, 4 * 1024 * 1024)) == sha, 'record_changed')
        for relative, raw in raw_files.items():
            require(read_bytes(_checked_path(old['copy'], relative), MAX_FILE_BYTES) == raw, 'source_file_changed')
        root = Path(new['copy'])
        material_rel = 'work/.mw-revision-'+revision['id']
        require(re.fullmatch(r'[a-f0-9]{32}', revision['id']) is not None and _excluded(Path(material_rel)), 'material_root')
        work = root/'work'
        if not work.exists(): work.mkdir()
        plain_chain(work)
        destination = work/('.mw-revision-'+revision['id'])
        destination.mkdir()  # Exclusive creation: never replace/reuse old materials.
        manifest = {'schema_version':1, 'kind':'unaccepted_revision_materials', 'notice':NOTICE,
            'source_delegation_id':source['id'], 'source_generation':source['generation'],
            'source_result_sha256':source['result_sha256'], 'revision_id':revision['id'],
            'parent_run_id':parent_run['id'], 'source_copy_id':old['id'], 'new_copy_id':new['id'],
            'provider':revision['provider'], 'model':revision['model'],
            'endpoint_fingerprint':revision['endpoint_fingerprint'], 'files':files, 'total_bytes':total}
        for item in files:
            item['material_path'] = material_rel+'/files/'+item['path']
        encoded = canonical(manifest)
        require(len(encoded) <= MAX_MANIFEST_BYTES, 'manifest_too_large')
        write_new(destination/'UNACCEPTED.txt', NOTICE.encode('utf-8'))
        for item in files:
            path = destination/'files'/item['path']
            path.parent.mkdir(parents=True, exist_ok=True)
            plain_chain(path.parent)
            write_new(path, raw_files[item['path']])
        _verify_root(root, new['copy_identity'])
        # Publish last. A partial folder without manifest is never reported ready.
        write_new(destination/'manifest.json', encoded)
        return {'available':True, 'accepted':False, 'material_root':material_rel,
                'manifest_path':material_rel+'/manifest.json', 'manifest_sha256':digest(encoded),
                'files':files, 'total_bytes':total, 'notice':NOTICE}
    except Exception as error:
        reason = str(error) if isinstance(error, Unavailable) else type(error).__name__
        return {'available':False, 'accepted':False, 'files':[], 'reason':reason,
                'notice':'旧候选材料未通过宿主核对；本次仍从新开发副本开始，不自动采用旧副本。'}
