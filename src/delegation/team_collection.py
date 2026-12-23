"""Propose a publication from one settled member's public response and receipts.

The caller owns the attempt binding, rechecks all proposed files and evidence,
and commits only if this is still the latest attempt with no manual publication.
Nothing here writes, accepts a task, or grants independent reviewer coverage.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
from pathlib import Path, PureWindowsPath
import re

from delegation import NON_EVIDENCE_TOOLS


_ATTACH = 8  # Only the publication preview. All receipts remain in the message ledger.
_WRITES = {'write', 'edit', 'multiedit', 'notebookedit', 'writefile', 'strreplacefile',
           'write_file', 'edit_file', 'write_to_file', 'replace_file_content', 'multi_replace_file_content'}
_COMMANDS = {'bash', 'shell', 'powershell', 'pwsh', 'execute_command', 'run_command',
             'command_session', 'exec_command', 'codex_commandexecution'}
_READS = {'read', 'readfile', 'read_file', 'view_file', 'grep', 'glob', 'grep_search', 'find_by_name',
          'search_text', 'search_files', 'git_diff', 'git_status', 'document_read', 'table_read',
          'office_inspect', 'table_info', 'fetch_url', 'web_read', 'websearch', 'webfetch'}
_CLI_PREFIXES = ('cc·', 'agy·', 'kimi·', 'dsh·', 'qoder·')
_COORDINATION = NON_EVIDENCE_TOOLS | {
    'project_team', 'user_followup', 'cli_plan', 'todowrite', 'settodolist', 'askuserquestion',
    'agent', 'task', 'subagent', 'subagent_fork', 'codex_collabagenttoolcall',
    'taskcreate', 'tasklist', 'taskget', 'taskupdate', 'taskoutput', 'taskstop',
    'enterplanmode', 'exitplanmode', 'sendmessage',
}
# Match an invocation, not arbitrary output, file contents or search terms. CLI
# adapters may record argv, a PowerShell/bash launcher or just the inner script.
_TEAM_COMMAND = re.compile(
    r'''(?i)(?:^|[;&|(\r\n\\/]|(?:^|\s)(?:-(?:command|c|lc)|/c|python(?:3|\.exe)?)(?=\s))'''
    r'''\s*["']?mw(?:\.(?:cmd|exe|bat|ps1|py))?["']?\s+tool\s+(?:call|describe)\s+["']?project_team(?![\w.-])''')
_SENSITIVE = re.compile(
    r'''(?i)(?<![\w-])(?:(?:access|auth|refresh|id)[- _]?)?(?:token|authorization|cookie|password|passwd|secret|api[- _]?key)["']?\s*[:=]\s*[^,\r\n]+|'''
    r'(?i:Bearer\s+\S+|-----BEGIN [^-\n]*PRIVATE KEY-----[\s\S]*)')


def _failed(data):
    if not isinstance(data, dict):
        return False
    if (any(data.get(key) for key in ('isError', 'is_error', 'error', 'failure', 'running', 'timed_out', 'cancelled'))
            or any(data.get(key) is False for key in ('ok', 'success', 'evidence_saved', 'output_archived'))
            or data.get('status') in ('error', 'failed', 'declined', 'cancelled', 'running', 'pending', 'interrupted')):
        return True
    return any(key in data and (type(data[key]) is not int or data[key] != 0)
               for key in ('exit_code', 'exitCode'))


def successful_tool_receipt(name, payload, output):
    """Shared by explicit host verification and automatic candidate selection.

    The caller checks the ledger status and resolves bound archives first.
    Codex app-server emits native items without the MW ok/result wrapper.
    """
    if not isinstance(name, str) or not name or not isinstance(payload, dict) or _failed(payload) or _failed(output):
        return False
    if payload.get('truncated') and not payload.get('full_result_evidence'):
        return False
    if name in ('codex_commandExecution', 'codex_fileChange'):
        if payload.get('type') != name[6:] or payload.get('status') != 'completed':
            return False
        if name == 'codex_commandExecution':
            return type(payload.get('exitCode')) is int and payload['exitCode'] == 0
        changes = payload.get('changes')
        return isinstance(changes, list) and bool(changes) and all(
            isinstance(c, dict) and isinstance(c.get('path'), str) and c['path'].strip() and not _failed(c)
            for c in changes)
    if payload.get('ok') is not True:
        return False
    if name in ('run_command', 'command_session'):
        return isinstance(output, dict) and type(output.get('exit_code')) is int and output['exit_code'] == 0
    return not (isinstance(output, dict) and _failed(output.get('output')))


def _object(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return {}
    return value if isinstance(value, dict) else {}


def is_coordination_receipt(row, ledger=()):
    """Exclude delegation, progress and planning in both explicit and host-selected evidence."""
    if any(row.get(key) for key in ('agent_id', 'parent_call_id', 'target_agent_id', 'target_agent_label')):
        return True
    args = _object(row.get('arguments'))
    payload = _object(row.get('result'))
    result = _object(payload.get('result'))
    names = [row.get('name'), args.get('tool')]
    if row.get('name') == 'toolbox_call':
        names.append(result.get('tool'))
    if result.get('source') == 'agy' and result.get('subagents'):
        return True
    tools = {name.split('·', 1)[1].lower() if name.startswith(_CLI_PREFIXES) else name.lower()
             for name in names if isinstance(name, str)}
    if tools & _COORDINATION:
        return True
    if not tools & _COMMANDS:
        return False
    # A poll has a session ID instead of a script. Store checks the output's
    # same-message launch binding. Apply the launch tool's exclusions as well.
    if row.get('name') == 'command_session':
        launch = _object(result.get('output_evidence')).get('call_id') or _object(result.get('launch')).get('call_id')
        if launch and any(is_coordination_receipt(item) for item in ledger if isinstance(item, dict)
                          and item.get('name') == 'run_command' and item.get('call_id') == launch):
            return True
    for source in (args, args.get('input'), args.get('arguments'), args.get('parameters'), payload):
        fields = _object(source)
        for key in ('command', 'CommandLine', 'cmd', 'script', 'argv'):
            command = fields.get(key)
            if isinstance(command, list) and all(isinstance(part, str) for part in command):
                command = ' '.join(command)
            if isinstance(command, str) and _TEAM_COMMAND.search(command):
                return True
    return False


def _public_receipt(store, db, message, row, ledger):
    """Read an archived receipt only through Store's message/call-bound verifier."""
    payload = _object(row.get('result'))
    if 'full_result_evidence' in payload or 'output_evidence' in _object(payload.get('result')):
        _, text, _ = store._history_evidence_data(db, message['chat_id'], message['provider'],
                                                  message['model'], message['id'], row['call_id'])
        if 'full_result_evidence' in payload:
            payload = _object(text)
    name, output = row.get('name'), payload.get('result')
    if name == 'toolbox_call' and isinstance(output, dict):
        name, output = output.get('tool'), output.get('result')
    if (not isinstance(name, str) or is_coordination_receipt({**row, 'result': payload}, ledger)
            or not successful_tool_receipt(name, payload, output)):
        return None
    tool = name.split('·', 1)[1] if name.startswith(_CLI_PREFIXES) else name
    return tool.lower(), payload, _object(output)


def _written(row, tool, payload, output):
    """Only structured, terminal writes. No shell parsing, text scraping or directory walk."""
    if tool == 'codex_filechange':
        for change in payload['changes']:
            kind = change.get('kind')
            action = kind.get('type') if isinstance(kind, dict) else kind
            if action in ('add', 'update'):
                yield _object(kind).get('move_path') or _object(kind).get('movePath') or change['path'], None
        return
    if tool not in _WRITES:
        return
    args = _object(row.get('arguments'))
    if output.get('scope_note'):
        return
    if row['name'] in ('write_file', 'edit_file') and args.get('source') != 'dsh':
        if output.get('path'):
            yield output['path'], output.get('sha256') or output.get('file_sha256')
    elif row['name'].startswith(_CLI_PREFIXES) or args.get('source') == 'dsh':
        fields = _object(args.get('input'))
        for key in ('file_path', 'path', 'Path', 'TargetFile', 'AbsolutePath', 'FilePath', 'notebook_path'):
            if fields.get(key):
                yield fields[key], None
                break


def _allowed(relative, root, scope):
    for item in scope:
        if not isinstance(item, str) or not item.strip():
            continue
        if item in ('*', '**', '.'):
            return True
        pattern = Path(item)
        if pattern.is_absolute() and pattern.is_relative_to(root):
            pattern = pattern.relative_to(root)
        if relative.is_relative_to(pattern):
            return True
        if hasattr(relative, 'full_match') and relative.full_match(pattern):
            return True
    return False


def _project_path(root, value, *, scope=None):
    """Check lexical containment before touching disk, then reject links and private files."""
    from native_tools import PROTECTED_FILES, PROTECTED_PARTS, CREDENTIAL_SUFFIXES, SECRET_PATTERN

    if (not isinstance(value, str) or not value or '\0' in value or value.startswith(('\\\\', '//'))
            or SECRET_PATTERN.search(value) or _SENSITIVE.search(value) or '…' in value):
        return None
    path = Path(value)
    if path.is_absolute():
        if not path.is_relative_to(root):
            return None
        path = path.relative_to(root)
    if (not path.parts or PureWindowsPath(path).anchor or '..' in path.parts
            or any(c in '<>:"|?*' or ord(c) < 32 for c in str(path))
            or any(part.endswith((' ', '.')) for part in path.parts)):
        return None
    parts = {part.lower() for part in path.parts}
    if (parts & (PROTECTED_PARTS | PROTECTED_FILES | {'.git', '.claude', '.config', 'local_settings.json'})
            or any(p.startswith('.env') or p.endswith(CREDENTIAL_SUFFIXES) for p in parts)):
        return None
    if scope is not None and (not _allowed(path, root, scope)
            or parts & {'__pycache__', '.pytest_cache', 'node_modules', '.venv', 'tmp', 'temp', 'backups'}
            or path.name.startswith(('~$', '.#')) or path.suffix.lower() in ('.tmp', '.pyc', '.bak', '.lock')):
        return None
    current = root
    for part in path.parts:
        current /= part
        if current.is_symlink() or (hasattr(current, 'is_junction') and current.is_junction()):
            return None
    return path


def _matches(path, expected):
    if not path.is_file():
        return False
    if expected is None:
        return True
    if not isinstance(expected, str) or not re.fullmatch('[0-9a-f]{64}', expected):
        return False
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest() == expected


def collect_member_delivery(store, handle, task, workspace):
    """Return publish arguments for the bound assistant message, or None if unsafe."""
    from context_state import excerpt
    from native_tools import SECRET_PATTERN

    if not workspace or not all(isinstance(handle.get(k), str) and handle[k] for k in ('chat_id', 'message_id', 'run_id')):
        return None
    root = Path(workspace)
    if not root.is_absolute() or str(root).startswith(('\\\\', '//')):
        return None
    if task.get('attempts') and task['attempts'][-1].get('handle') != handle:
        return None
    candidates, references = {}, []
    with store._connection() as db:
        message = db.execute("""SELECT m.id,m.chat_id,m.provider,m.model,m.content,t.payload,p.path
            FROM messages m JOIN chats c ON c.id=m.chat_id JOIN projects p ON c.project_id=p.id
            LEFT JOIN message_tools t ON t.message_id=m.id
            WHERE m.id=? AND m.chat_id=? AND c.origin='delegation'
            AND m.role='assistant' AND m.status='complete'""", (handle['message_id'], handle['chat_id'])).fetchone()
        if not message or Path(message['path']) != root:
            return None
        try:
            rows = json.loads(message['payload'] or '[]')
        except (TypeError, ValueError, RecursionError):
            rows = []
        rows = [r for r in rows if isinstance(r, dict) and isinstance(r.get('call_id'), str)] if isinstance(rows, list) else []
        counts = Counter(r['call_id'] for r in rows)
        for row in rows:
            call_id = row['call_id']
            if (row.get('status') != 'complete'
                    or not call_id.strip() or len(call_id) > 300 or counts[call_id] != 1
                    or SECRET_PATTERN.search(call_id) or _SENSITIVE.search(call_id)):
                continue
            try:
                checked = _public_receipt(store, db, message, row, rows)
                if not checked:
                    continue
                tool, payload, output = checked
                # Allowlisted names only. A tool title, child output, note, agent
                # report or orchestration receipt is not validation evidence.
                if tool in _COMMANDS:
                    rank = 0
                elif tool in _WRITES or tool == 'codex_filechange':
                    rank = 1
                elif tool in _READS:
                    rank = 2
                else:
                    continue
                references.append((rank, call_id))
                for value, expected in _written(row, tool, payload, output):
                    path = _project_path(root, value, scope=task.get('write_scope', ['*']))
                    if path:
                        candidates[path] = expected
            except (OSError, ValueError, TypeError, RecursionError):
                continue  # A missing archive or malformed receipt cannot invalidate peer receipts.

    artifacts = {}
    for value in task.get('required_artifacts', []):
        path = _project_path(root, value)
        if not path:
            return None
        artifacts[path] = {'path': path.as_posix()}  # Missing files must fail host verification.
    for path, expected in candidates.items():
        try:
            if _matches(root / path, expected):
                artifacts[path] = {'path': path.as_posix()}
        except OSError:
            continue
    evidence = [{'message_id': message['id'], 'call_id': identity}
                for _, identity in sorted(reversed(references), key=lambda r: r[0])[:_ATTACH]]
    text = _SENSITIVE.sub('[疑似凭据已隐藏]', message['content'] or '').strip()
    if not (text or evidence):
        return None
    summary = excerpt(text, 4000) if text else '成员未提供文字摘要，已汇集本轮公开记录。'
    if len(references) > len(evidence):
        summary += f'\n已附 {len(evidence)} 条成功回执，共 {len(references)} 条候选。其余可在本次尝试中查阅。'
    return {'summary': summary, 'artifacts': list(artifacts.values()), 'evidence': evidence}
