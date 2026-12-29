"""Authenticated, loopback-only desktop workbench. Python standard library."""
from __future__ import annotations

import argparse
import atexit
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import json
import hashlib
import mimetypes
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit, parse_qs
import uuid

import mw_paths  # module folders under src/ (entry scripts stay here)
import auxiliary_chats
import question_cards
import foreground

ROOT = Path(__file__).resolve().parent
import local_settings
DEFAULT_DATA = local_settings.data_dir()
VERSION = '0.7.21'
# Fuuko (风子工作台) host protocol: workbench id in runtime files and /t/<token>/api/health.
RUNTIME_APP = 'model'
# Hub origins allowed to embed the page as a tab (Fuuko host API 1 serves on port 17800).
FRAME_ANCESTORS = "'self' http://127.0.0.1:17800 http://localhost:17800"
AGENT_MAX_STEPS = 400  # per-turn agent step budget (worker allows 1-512)
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
# Backend file mtimes when this server started; the launcher restarts a server whose loaded code is outdated.
STARTUP_CODE = {p.name: p.stat().st_mtime_ns for p in [*ROOT.glob('*.py'), *ROOT.glob('src/*/*.py')]}
from ai_platform_bridge import platform_snapshot, PlatformDependencyError
# Shared dependencies are content-addressed, including their manifest. A same-size,
# same-mtime edit must not leave the launcher believing this process is current.
STARTUP_PLATFORM = platform_snapshot(ROOT)


def backend_stale():
    """True when a backend module loaded in this process changed on disk after the server started."""
    try:
        if platform_snapshot(ROOT) != STARTUP_PLATFORM:
            return True
    except PlatformDependencyError:
        return True
    for module in list(sys.modules.values()):
        name = getattr(module, '__file__', None)
        if not name:
            continue
        try:
            file = Path(name).resolve()
            if file.suffix != '.py' or file.parent != ROOT and file.parent.parent != mw_paths.SRC:
                continue
            current = file.stat().st_mtime_ns
        except OSError:
            continue
        if current != STARTUP_CODE.get(file.name, current):
            return True
    return False


def _cli_module(provider):
    """Executor module of a built-in CLI shell source (settings panel endpoints)."""
    import providers as registry
    import cli_registry
    return cli_registry.module(registry.get_provider(provider))


class DevCopyUnavailable(Exception):
    """No isolated copy could be created; the run must not start in the shared tree."""


class ReferenceChoices(ValueError):
    """Several local references need an explicit selection before opening."""
    def __init__(self, paths, *, incomplete=False):
        self.paths = paths
        self.incomplete = incomplete
        super().__init__('找到多个匹配位置，请选择要查看的文件或目录。')


class _TimedLock:
    """Context wrapper: acquire with a deadline, raise TimeoutError otherwise."""
    def __init__(self, lock, timeout, cancelled=None):
        self.lock, self.timeout, self.cancelled = lock, timeout, cancelled

    def __enter__(self):
        if self.cancelled is None:
            if not self.lock.acquire(timeout=self.timeout):
                raise TimeoutError('等待写入锁超时')
            return self
        deadline = time.monotonic() + self.timeout
        while True:
            if self.cancelled():
                raise ValueError('等待写入锁期间任务已取消')
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('等待写入锁超时')
            if self.lock.acquire(timeout=min(.1, remaining)):
                # The caller checks cancellation again under the acquired lock.
                return self

    def __exit__(self, *args):
        self.lock.release()
        return False


def followup_arguments(item):
    """Receipt arguments for a mid-run supplement: text plus attachment metadata (never file bytes)."""
    arguments = {'text': item['text']}
    if item.get('attachments'):
        arguments['attachments'] = item['attachments']
    return arguments


class RunOutcome:
    """What one worker reported, filled in while its journal is read and used when the run is settled."""
    __slots__ = ('final', 'error', 'termination_code', 'native_state', 'usage_records',
                 'auxiliary_usage_records', 'usage_steps', 'compaction_usage_steps',
                 'request_events', 'pending_meter', 'error_stage', 'error_code', 'error_http_status')

    def __init__(self):
        self.final = None
        self.error = None
        self.termination_code = ''
        self.native_state = None
        self.usage_records = []
        self.auxiliary_usage_records = []
        self.usage_steps = set()
        self.compaction_usage_steps = set()
        # Source health (2026-12-06): terminal request outcomes and the worker's
        # own error classification; content-free, used once when the run settles.
        self.request_events = []
        self.pending_meter = None
        self.error_stage = ''
        self.error_code = ''
        self.error_http_status = None


from team_runtime import TeamRuntimeMixin


class Workbench(TeamRuntimeMixin):
    RESULT_EXIT_GRACE = 30.0  # seconds a worker may keep running after its final answer

    def __init__(self, data_dir, *, worker=None):
        from store import Store
        self.data_dir = Path(data_dir).resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        import transport
        transport.configure(self.data_dir)
        self.store = Store(self.data_dir)
        from codex_desktop import DesktopCodex
        self.codex_desktop = DesktopCodex(self.data_dir, self.store.projects)
        from long_memory import LongMemory
        self.long_memory = LongMemory(self.store)
        self.long_memory.sync()
        self.token = secrets.token_urlsafe(32)
        self.instance_id = uuid.uuid4().hex  # run event cursors are local to this backend
        # Fuuko stop secret (X-WB-Control) and the runtime files this process announced itself in.
        self.control = secrets.token_urlsafe(24)
        self.runtime_files = []
        self.worker = Path(worker or ROOT / 'worker.py')
        from worker_guard import WorkerGuard
        # Self-check only the real worker; tests inject stand-in workers.
        self.worker_guard = WorkerGuard(ROOT, self.data_dir) if self.worker.resolve() == (ROOT / 'worker.py').resolve() else None
        self.runs = {}
        from cli_terminal import Terminals
        self.terminals = Terminals()
        self.lock = threading.RLock()
        self._open_lock = threading.Lock()
        self._open_recent = {}
        self._picker_lock = threading.Lock()
        self.allowed_files = set()
        self.last_seen = time.monotonic()
        self.httpd = None
        self.inbox_root = self.data_dir / 'run-inbox'
        self.handover_requested = False
        self.successor = None
        import run_journal
        # Inboxes of runs an earlier backend left running stay: adopt_runs() takes those runs over.
        self._clear_inboxes(keep={manifest['run_id'] for _, manifest in run_journal.manifests(self.data_dir)})
        from auto_memory import AutoMemory
        self.auto_memory = AutoMemory(self.store,is_busy=lambda:any(r['status']=='running' for r in list(self.runs.values()))
            or bool(getattr(self, 'handoffs', None) and self.handoffs.busy()))
        from delegation import DelegationService
        self.delegations = DelegationService(self.data_dir)
        self.delegations.recover_interrupted()
        from handoff_store import HandoffStore
        from handoff_manager import HandoffManager
        self.handoff_store = HandoffStore(self.store)
        self.handoffs = HandoffManager(self)
        from run_slots import RunSlots
        import default_model
        self.slots = RunSlots(self.lock, self._executing_count,
                              exec_limit=default_model.preferences(self.data_dir)['parallel_limit'])
        from economy import Economy
        self.economy = Economy(self.data_dir)
        self.init_project_teams()

    def _executing_count(self):
        # A parent blocked on delegate_task holds no execution slot.
        return (sum(r['status'] == 'running' and not r.get('waiting_calls') and not r.get('team_id') for r in self.runs.values())
                + self.handoffs.active_count())

    def _child_wait_begin(self, run, call_id):
        with self.lock:
            run.setdefault('waiting_calls', set()).add(call_id)

    def _open_dev_copy(self, run, request):
        """F1: point this run at a fresh development copy.

        Returns True when the run may proceed. If no copy can be made (after the
        scope-narrowing retry), the run is settled as failed with the reason and
        never continues in the shared directory concurrently with its peer. An
        explicit user choice of serial shared work is not supported yet."""
        from dev_copy import DevCopies, DevCopyError, DevCopyCancelled
        plan = run['dev_copy_plan']
        self.emit(run, {'type': 'status', 'text': '正在为本任务创建开发副本……'})
        copies = DevCopies(self.data_dir)
        observed = {'phase': None, 'at': 0.0}

        def cancelled():
            return bool(run.get('cancel'))

        def check_cancelled():
            if cancelled():
                raise DevCopyCancelled('开发副本创建已取消。')

        def progress(value):
            if not isinstance(value, dict) or value.get('phase') not in ('scan', 'plan', 'copy', 'complete'):
                return
            phase = value['phase']
            now = time.monotonic()
            if phase == observed['phase'] and now - observed['at'] < 1.0:
                return
            clean = {'phase': phase}
            for field in ('files', 'bytes', 'planned_files', 'planned_bytes'):
                number = value.get(field)
                clean[field] = number if type(number) is int and number >= 0 else None
            observed.update(phase=phase, at=now)
            size = lambda number: f'{(number or 0) / (1024 * 1024):.1f} MiB'
            if phase == 'scan':
                text = '正在统计开发副本：'+str(clean['files'] or 0)+' 个文件，'+size(clean['bytes'])+'。'
            elif phase == 'plan':
                text = ('开发副本规模：'+str(clean['planned_files'] or 0)+' 个文件，'+size(clean['planned_bytes'])
                        +'；正在核对可用磁盘空间。')
            elif phase == 'copy':
                text = ('正在复制开发副本：'+str(clean['files'] or 0)+' / '+str(clean['planned_files'] or 0)
                        +' 个文件，'+size(clean['bytes'])+' / '+size(clean['planned_bytes'])+'。')
            else:
                text = '开发副本复制完成：'+str(clean['files'] or 0)+' 个文件，'+size(clean['bytes'])+'。'
            self.emit(run, {'type': 'status', 'text': text, 'dev_copy_progress': clean})

        def create(selected):
            check_cancelled()
            observed.update(phase=None, at=0.0)
            return copies.create(selected['source'], owner_run=run['id'], reason=selected['reason'],
                                 shared_root=selected['shared_root'], target=selected['target'],
                                 cancelled=cancelled, progress=progress)

        def retained_notice(failure):
            path = getattr(failure, 'retained_path', None)
            if isinstance(path, str) and path:
                cleanup = run.setdefault('dev_copy_cleanup', {'status': 'incomplete', 'retained_paths': []})
                if path not in cleanup['retained_paths']:
                    cleanup['retained_paths'].append(path)
            return '\n'.join('临时副本清理未完成，保留于：'+path
                             for path in run.get('dev_copy_cleanup', {}).get('retained_paths', []))

        try:
            try:
                record = create(plan)
            except DevCopyCancelled:
                raise
            except DevCopyError as too_big:
                notice = retained_notice(too_big)
                if notice:
                    self.emit(run, {'type': 'status', 'text': notice})
                check_cancelled()
                # The whole tree may be a folder of many projects. A scoped child
                # can still get a copy of just the folder its scope points into.
                from dev_copy import narrowed_plan
                narrow = narrowed_plan(plan, plan.get('scope'))
                if not narrow:
                    raise
                self.emit(run, {'type': 'status', 'text': '整个工作目录无法复制（'+str(too_big)[:120]+'），'
                                '按 scope 缩小到 '+narrow['source']+' 重试。'})
                record = create(narrow)
                plan = run['dev_copy_plan'] = narrow
            # A cancellation arriving at completion still owns this copy, so
            # execute's existing settlement can retain it without launching work.
            run['dev_copy'] = record['id']
            check_cancelled()
        except DevCopyCancelled as failure:
            run['cancel'] = True
            notice = retained_notice(failure)
            if notice:
                run['text'] = (run.get('text', '') + '\n\n' + notice).strip()
            self.emit(run, {'type': 'status', 'text': '开发副本创建已取消，本任务未启动。' + ('\n' + notice if notice else '')})
            raise
        except (DevCopyError, OSError) as failure:
            notice = retained_notice(failure)
            if cancelled():
                if notice:
                    run['text'] = (run.get('text', '') + '\n\n' + notice).strip()
                self.emit(run, {'type': 'status', 'text': '开发副本创建已取消，本任务未启动。' + ('\n' + notice if notice else '')})
                raise DevCopyCancelled('开发副本创建已取消。') from None
            reason = str(failure)[:200]
            run['dev_copy_failure'] = reason
            run['termination_code'] = 'dev_copy_unavailable'
            raise DevCopyUnavailable('未能创建开发副本（'+reason+'），本任务未启动，也没有改为在共享目录中并行写入。'
                                     + ('\n' + notice if notice else ''))
        request['workspace'] = record['copy']
        request['dev_copy'] = {'id': record['id'], 'copy': record['copy'], 'origins': plan['origins'],
                               'shared_root': plan['shared_root']}
        why = ('同一项目已有另一个完全访问对话在运行' if plan['reason'] == 'same_project'
               else '这是并行的完全访问子任务')
        note = (why+'，本任务在开发副本 '+record['copy']+' 中工作（'+str(record['files'])+' 个文件）。'
                '文件工具里指向 '+plan['target']+' 的路径会自动转到副本；命令默认在副本目录运行，'
                '相对路径和副本内绝对路径始终指向副本，包括 work、node_modules 等未预复制的目录；这些新增产物会保留。'
                'run_command 不会改写脚本中的 cd/Set-Location 或绝对路径；验证修改时保留默认 cwd，'
                '或把 cwd 明确设为本开发副本，不要切回共享原目录运行源码测试，否则测到的是尚未汇入的旧代码。'
                '共享原目录是 '+plan['shared_root']+'；读取原 work 数据或使用原 .venv/node_modules 依赖时须明确使用原绝对路径，'
                '不要借此写原源码；命令不会自动共享 .git。'
                '任务正常结束后宿主按文件汇入原项目：原文件在此期间没被别人改过才会覆盖，否则保留在副本里交给用户核对。'
                + ('副本只含 scope 所在的 '+plan['narrowed']+' 子目录，相对路径以该子目录为根；'
                   '不要改这个子目录以外的文件，那些写入不经过副本、也不会汇入。' if plan.get('narrowed') else ''))
        request['turn_context'] = (request.get('turn_context', '') + '\n' + note).strip()
        run['dev_copy_context'] = note
        self.emit(run, {'type': 'status', 'text': '已创建开发副本：'+record['copy']+'（'+str(record['files'])+' 个文件，'
                        + str(record['copy_seconds'])+' 秒）', 'dev_copy': record['id']})
        return True

    def _prepare_revision_materials(self, run, request):
        """Offer a checked failed-copy snapshot, never adopt it as current code."""
        context = run.pop('_revision_materials_context', None)
        if context is None:
            return
        from revision_materials import install_recovery_snapshot
        result = install_recovery_snapshot(self, context['parent_run'], context['parent_request'],
            {'id': context['revision_id']}, run, request)
        run['revision_materials'] = result
        if result['available']:
            references = {'manifest_path': result['manifest_path'], 'manifest_sha256': result['manifest_sha256'],
                'files': [{key: item[key] for key in ('path', 'material_path', 'sha256')} for item in result['files']]}
            note = '[宿主提供的未验收修订材料]\n' + result['notice'] + '\n' + json.dumps(references, ensure_ascii=False)
            self.emit(run, {'type': 'status', 'text': '已提供旧失败尝试的候选文件供本次修订核对；尚未采用。'})
        else:
            note = result['notice']
        request['turn_context'] = (request.get('turn_context', '') + '\n' + note).strip()

    def _close_dev_copy(self, run, succeeded):
        """Merge a finished run's copy, or keep it. Returns a note for the answer."""
        from dev_copy import DevCopies, DevCopyError, summary
        copies = DevCopies(self.data_dir)
        record = None
        failure_text = ''
        try:
            record = copies.get(run['dev_copy'])
            if not succeeded or run.get('cancel'):
                # An empty tracked-file diff does not prove the copy contains no
                # unique outputs (excluded work/, unreadable paths, etc.).
                record = copies.abandon(run['dev_copy'], '任务未正常完成')
            else:
                from ai_platform_bridge import load_platform
                load_platform()
                from ai_platform.control.resources import OperationLock
                lock = _TimedLock(OperationLock(self.data_dir / '.workspace-write.lock'), 30,
                                  cancelled=lambda: bool(run.get('cancel')))
                record = copies.merge(run['dev_copy'], lock=lock, cancelled=lambda: bool(run.get('cancel')))
        except (DevCopyError, OSError, ValueError, TimeoutError) as failure:
            failure_text = str(failure)[:200]
            try:
                record = copies.abandon(run['dev_copy'], '汇入失败：'+failure_text[:120])
            except (OSError, ValueError):
                pass
        plan = run.get('dev_copy_plan') or {}
        copy = str(record.get('copy', '')) if record else ''
        presence = 'unknown'
        if copy:
            try:
                Path(copy).lstat()
                presence = 'present'
            except FileNotFoundError:
                presence = 'missing'
            except OSError:
                pass
        status = record.get('status', 'unknown') if record else 'unknown'
        target = str(record.get('target', '')) if record else str(plan.get('target', ''))
        shared_root = str(record.get('shared_root', target)) if record else str(plan.get('shared_root', target))
        merge = (record.get('merge') or {}) if record else {}
        if failure_text or (status not in ('merged', 'clean') and presence != 'present'):
            note = '开发副本未能完成汇入（'+failure_text+'）。' if failure_text else '开发副本未汇入。'
            note += ('副本路径仍存在：'+copy+'，需核对其中成果。' if presence == 'present' else
                     '副本路径已不存在，不能确认其中改动仍可恢复。' if presence == 'missing' else
                     '无法确认副本是否存在或改动是否保留，需核对副本记录。')
            if record and presence == 'present':
                note += '\n'+summary(record)
        else:
            note = summary(record)
        run['host_result'] = {'kind': 'dev_copy', 'id': run['dev_copy'], 'status': status,
            'target_workspace': target, 'next_default_workspace': shared_root,
            'copy_workspace': copy, 'copy_presence': presence,
            'effective_workspace': target if status in ('merged', 'clean') else (copy if presence == 'present' else ''),
            'code_workspace': target if status in ('merged', 'clean') else (copy if presence == 'present' else ''),
            'artifact_workspace': copy if presence == 'present' else '',
            'applied_files': len(merge.get('applied', [])), 'conflict_files': len(merge.get('conflicts', [])),
            'application_state': merge.get('application_state', 'unknown' if failure_text else 'not_applied'),
            'uncertain_files': list(merge.get('uncertain', [])),
            'settlement_persisted': record.get('settlement_persisted', True) if record else False,
            'journal_path': merge.get('journal_path', ''),
            'unsupported_files': len(merge.get('unsupported', [])),
            'retained_files': len(merge.get('retained', [])),
            'record_path': str(copies.root / run['dev_copy'] / 'devcopy.json'),
            'summary': note, 'error': failure_text}
        if note:
            self.emit(run, {'type': 'status', 'text': note.splitlines()[0], 'dev_copy': run['dev_copy']})
        return note

    def _child_wait_end(self, run, call_id):
        """Idempotent. The last finishing child makes the parent queue for a slot again."""
        from run_slots import SlotCancelled
        with self.lock:
            waiting = run.get('waiting_calls') or set()
            if call_id not in waiting:
                return
            if len(waiting) > 1 or run['cancel'] or run['status'] != 'running':
                waiting.discard(call_id)
                return
        try:
            self.slots.acquire(lambda: run['waiting_calls'].discard(call_id),
                               cancelled=lambda: run['cancel'],
                               on_queue=lambda position: self.emit(run, {'type': 'status',
                                   'text': '子任务已结束，父任务排队等待执行名额（第 '+str(position)+' 位）。'}))
        except SlotCancelled:
            with self.lock:
                run['waiting_calls'].discard(call_id)

    def _source_fingerprint(self, provider, model):
        import providers
        try:
            source = providers.effective_provider(providers.get_provider(provider), model)
        except ValueError:
            if self.worker.resolve() == (ROOT / 'worker.py').resolve():
                raise
            source = {'provider': provider, 'model': model, 'synthetic_worker': str(self.worker)}
        return hashlib.sha256(json.dumps(source, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()

    def _delegation_parent(self, run, request, step):
        return {'run_id': run['id'], 'chat_id': run['chat_id'], 'project_id': request['project_id'],
                'message_id': run['message_id'], 'provider': request['provider'], 'model': request['model'],
                'mode': request['mode'], 'depth': request.get('delegation_depth', 0),
                'max_steps': request['max_steps'], 'current_step': step,
                'endpoint_fingerprint': request['source_fingerprint']}

    def _review_evidence(self, run, call_ids, record, *, allow_failed_commands=False):
        """Resolve cited call_ids against this parent run's persisted tool ledger.

        Only receipts that actually returned (ok) in the parent's own assistant
        message count; delegation/report/ask calls and the child's own receipts
        never prove verification. A negative review may additionally cite a
        direct command that exited nonzero, never a host error or unsettled
        command. Returns small public references.
        """
        from delegation import NON_EVIDENCE_TOOLS, DelegationError
        import context_state
        with self.store._connection() as db:
            row = db.execute('SELECT payload FROM message_tools WHERE message_id=?', (run['message_id'],)).fetchone()
        try:
            ledger = json.loads(row['payload']) if row is not None else []
        except ValueError:
            ledger = []
        found = []
        for call_id in call_ids:
            matches = [item for item in ledger if isinstance(item, dict) and item.get('call_id') == call_id]
            if len(matches) != 1:
                raise DelegationError('review_evidence', '找不到本轮父任务已保存的工具回执：'+call_id[:80])
            item = matches[0]
            result = item.get('result')
            if isinstance(result, str):
                try: result = json.loads(result)
                except ValueError: result = None
            name = item.get('name')
            output = result.get('result') if isinstance(result, dict) else None
            failed_command = (allow_failed_commands is True and name in ('run_command', 'command_session')
                and isinstance(result, dict) and isinstance(output, dict)
                and item.get('status') == 'error' and result.get('ok') is False
                and 'error' not in result and result.get('evidence_saved') is not False
                and 'error' not in output and output.get('evidence_saved') is not False
                and output.get('output_archived') is not False
                and output.get('running', False) is False
                and not (output.get('timed_out') or output.get('cancelled') or output.get('isError'))
                and type(output.get('exit_code')) is int and output['exit_code'] != 0)
            if not failed_command and (name in NON_EVIDENCE_TOOLS or item.get('status') != 'complete'
                    or not isinstance(result, dict) or result.get('ok') is not True):
                raise DelegationError('review_evidence', '回执 '+call_id[:80]+' 不是已成功返回的验证工具结果。')
            if name == 'toolbox_call' and isinstance(output, dict):
                name, output = output.get('tool'), output.get('result')
            if (name in NON_EVIDENCE_TOOLS or isinstance(output, dict) and
                    (output.get('isError') or output.get('timed_out') or output.get('cancelled'))):
                raise DelegationError('review_evidence', '回执 '+call_id[:80]+' 没有可作为验证依据的成功结果。')
            if name in ('run_command', 'command_session') and (
                    not isinstance(output, dict) or output.get('running')
                    or type(output.get('exit_code')) is not int or output['exit_code'] != 0 and not failed_command):
                raise DelegationError('review_evidence', '命令回执 '+call_id[:80]+' 尚未以退出码 0 结束，不能作为成功验证。')
            digest = hashlib.sha256(context_state.safe_text(result).encode('utf-8')).hexdigest()
            found.append({'call_id': call_id, 'name': item.get('name', ''), 'message_id': run['message_id'],
                          'receipt_sha256': digest})
        return found

    def _child_command_references(self, result):
        """Bound public read links, not a substitute for reading or acceptance."""
        try:
            record = self.delegations.store.get(result['delegation_id'])
            if not record.get('child_chat_id') or not record.get('child_message_id'):
                return {'command_evidence': []}
            args = (record['child_chat_id'], record['provider'], record['model'], record['child_message_id'])
            index = self.store.get_history_evidence(*args, limit=1)
            commands = [item for item in index['tools'] if item.get('name') in ('run_command', 'command_session')
                        and item.get('status') in ('complete', 'error') and item.get('has_result')]
            references = []
            for item in commands[-3:]:
                receipt = self.store.get_history_evidence(*args, item['call_id'], limit=1)
                references.append({'name': item['name'], 'call_id': item['call_id'], 'tool_status': item['status'],
                    'read_tool': 'delegation_read',
                    'read_arguments': {'delegation_id': record['id'], 'source': 'evidence', 'call_id': item['call_id'],
                        'offset': 0, 'limit': 8000, 'sha256': receipt['source_sha256']}})
            return {'command_evidence': references, 'command_evidence_read_tool': 'delegation_read',
                    'command_evidence_partial': bool(index['tool_index_truncated'] or len(commands) > 3),
                    'command_evidence_note': '最多提供当前公开索引内的三条命令引用，不代表已回读或通过。直接调用 delegation_read(**read_arguments)，不要将子消息 ID 交给父 history_evidence。索引超出50条时，分页读取索引正文寻找 call_id，再用 delegation_read 读对应回执。'}
        except (ValueError, KeyError, TypeError, OSError, sqlite3.Error):
            # The child already settled; an optional shortcut must not discard
            # its delivery or manufacture a successful verification receipt.
            return {'command_evidence': [], 'command_evidence_unavailable': True,
                    'command_evidence_note': '命令快捷引用暂不可用；用 evidence_read_arguments 回读已保存的公开结果与工具索引。'}

    @staticmethod
    def _delegation_read_navigation(result, identity, source, call_id, limit):
        """Describe the delegation namespace without altering stored content/hash."""
        result = dict(result)
        if result.get('pending'):
            result.update(read_tool='delegation_read', next_read_arguments=None,
                          read_note='子任务尚未结算，暂没有可分页结果；这不代表已完成。')
            return result
        arguments = {'delegation_id':identity, 'source':source, 'offset':result['next_offset'],
                     'limit':limit, 'sha256':result['source_sha256'] if source == 'evidence' else result['sha256']}
        if source == 'evidence':
            arguments['call_id'] = call_id
        result.update(delegation_id=identity, read_tool='delegation_read',
            next_read_arguments=arguments if result['next_offset'] is not None else None,
            read_note='这是子任务公开证据命名空间；chat_id/message_id只标识子来源，不能用于父任务的 history_evidence。后续页使用 delegation_read 和 next_read_arguments；为 null 时已到末页。')
        return result

    def _start_child(self, parent_run, parent_request, record, package):
        if self._source_fingerprint(parent_request['provider'], parent_request['model']) != record['endpoint_fingerprint']:
            raise ValueError('模型来源配置已变化，未启动子任务。')
        from run_slots import SlotCancelled, SlotTimeout
        task_title = record['request']['task'].splitlines()[0][:80]
        try:
            return self.slots.acquire(lambda: self._commit_child(parent_run, parent_request, record, package),
                cancelled=lambda: parent_run['cancel'] or parent_run['status'] != 'running',
                deadline=time.monotonic() + record['request']['timeout_seconds'],
                on_queue=lambda position: self.emit(parent_run, {'type': 'status',
                    'text': '子任务排队等待执行名额（第 '+str(position)+' 位）：'+task_title,
                    'delegation_id': record['id']}))
        except SlotCancelled:
            raise ValueError('父任务已停止，未启动子任务。') from None
        except SlotTimeout:
            raise ValueError('等待工作台执行名额超时；子任务未启动。') from None

    def _commit_child(self, parent_run, parent_request, record, package):
        """Runs under self.lock with an execution slot granted by RunSlots."""
        with self.lock:
            if parent_run['cancel'] or parent_run['status'] != 'running':
                raise ValueError('父任务已停止，未启动子任务。')
            chat = self.store.create_chat(parent_request['project_id'], parent_request['provider'], parent_request['model'],
                                          title='子任务 · '+record['request']['task'].splitlines()[0][:60], origin='delegation')
            user = self.store.add_message(chat['id'], 'user', package, parent_request['provider'], parent_request['model'])
            assistant = self.store.add_message(chat['id'], 'assistant', '', parent_request['provider'], parent_request['model'], status='pending')
            child = {'id': record['child_run_id'], 'chat_id': chat['id'], 'message_id': assistant['id'],
                     'status': 'running', 'events': [], 'process': None, 'group': None, 'text': '', 'cancel': False,
                     'agent': record['request']['mode']!='chat', 'tools': [], 'inputs': [], 'waiting': None,
                     'parent_run_id': parent_run['id'], 'delegation_id': record['id']}
            if record['request']['mode'] == 'full':
                # F1: each full child edits its own copy of the parent's working
                # tree; the copy is merged into that tree when the child completes.
                inherited = parent_request.get('dev_copy') or {}
                child['dev_copy_plan'] = {'source': parent_request['workspace'],
                    'origins': list(inherited.get('origins') or []) + [parent_request['workspace']],
                    'shared_root': inherited.get('shared_root') or parent_request['workspace'],
                    'target': parent_request['workspace'], 'reason': 'delegation',
                    'scope': list(record['request'].get('scope') or [])}
                if record.get('revision_index') == 1:
                    # Host-only binding; never accept source paths/owners from model arguments.
                    child['_revision_materials_context'] = {'parent_run': parent_run, 'revision_id': record['id'],
                        'parent_request': {key: parent_request[key] for key in
                            ('mode', 'delegation_depth', 'project_id', 'provider', 'model',
                             'source_fingerprint', 'workspace', 'dev_copy') if key in parent_request}}
            self.runs[child['id']] = child
            request = {'kind':'agent', 'provider':parent_request['provider'], 'model':parent_request['model'],
                       'messages':[{'role':'user','content':package}], 'system':'这是有范围的子任务，只处理明确给出的材料。',
                       'max_tokens':parent_request['max_tokens'], 'max_steps':record['request']['max_steps'],
                       'timeout':record['request']['timeout_seconds'], 'workspace':parent_request['workspace'],
                       'mode':record['request']['mode'], 'data_dir':str(self.data_dir), 'run_id':child['id'],
                       'chat_id':chat['id'], 'project_id':parent_request['project_id'], 'source_message_id':user['id'],
                       'assistant_message_id':assistant['id'], 'interactive':True, 'delegation_depth':1,
                       'delegation_enabled':False, 'source_fingerprint':record['endpoint_fingerprint'],
                       'delegation_scope':list(record['request'].get('scope') or [])}
            if parent_request.get('director_assist') is True and request['mode'] == 'full':
                import team_director
                request['turn_context'] = team_director.MEMBER_REVIEW
            try:
                from economy import account_project,task_type
                child['economy_task'] = parent_run.get('economy_task') or task_type(record['request']['task'])
                self.economy.reserve(account_project(self.store,request['project_id']),child['id'],
                    request['provider'],request['model'],request.get('effort',''),child['economy_task'],
                    message_id=assistant['id'])
                (self.inbox_root / child['id']).mkdir(parents=True, exist_ok=True)
                self.emit(parent_run, {'type':'status','text':'子任务执行中：'+record['request']['task'].splitlines()[0][:80],
                                      'delegation_id':record['id'],'child_chat_id':chat['id']})
                threading.Thread(target=self.execute, args=(child,request), daemon=True).start()
            except BaseException:
                self.economy.abort(child['id'])
                child['cancel'] = True
                self.kill_group(child)
                child['status'] = 'error'
                self.store.update_message(assistant['id'], content='子任务未完成启动。', status='error')
                raise
            return {'run_id':child['id'],'chat_id':chat['id'],'message_id':assistant['id']}

    def _wait_child(self, handle, timeout=.2):
        child = self.runs[handle['run_id']]
        if child['status'] == 'running':
            time.sleep(min(.2, timeout))
            return None
        process = child.get('process')
        if child.get('tree_unsettled') or (process is not None and process.poll() is None):
            from delegation import DelegationError
            raise DelegationError('delegation_unsettled', '子进程退出尚未确认，不能交付或修订。')
        status = child['status']
        termination = child.get('termination_code', '')
        if status == 'error':
            if termination in ('step_limit', 'tree_budget'):
                status = 'budget_exhausted'
            elif termination == 'task_timeout':
                status = 'interrupted'
        host = child.get('host_result') or {}
        revision_safe = not bool(child.get('dev_copy_plan'))
        if child.get('dev_copy_plan'):
            revision_safe = (child.get('host_result_saved') is True and host.get('kind') == 'dev_copy'
                and host.get('settlement_persisted') is True and host.get('uncertain_files') == []
                and host.get('application_state') in ('applied', 'partial', 'not_applied')
                and (host.get('status') in ('merged', 'clean') or
                     host.get('status') in ('conflict', 'kept') and host.get('copy_presence') == 'present'))
        return {'status':status, 'stop_reason':termination, 'revision_safe':revision_safe,
                'text':child.get('final_content',child['text']),
                'steps':child.get('steps'), 'usage':child.get('usage')}

    def _handle_delegation_safely(self, run, request, event):
        """Thread entry: an unexpected host error must still answer the waiting worker."""
        try:
            self._handle_delegation(run, request, event)
        except BaseException:
            from delegation_client import reply_path
            call_id = event.get('call_id')
            action = event.get('action')
            self._child_wait_end(run, call_id)
            if run['cancel'] or not isinstance(call_id, str) or not 1 <= len(call_id) <= 300 or action not in ('run', 'revise'):
                return
            try:
                target = reply_path(request, call_id, action)
                target.parent.mkdir(parents=True, exist_ok=True)
                temporary = target.with_suffix('.tmp')
                temporary.write_text(json.dumps({'call_id': call_id, 'action': action, 'parent_must_stop': True,
                    'error': '子任务宿主发生本地错误；父任务停止以免并发写入。'}, ensure_ascii=False), encoding='utf-8')
                os.replace(temporary, target)
            except OSError:
                pass

    def _handle_delegation(self, run, request, event):
        from delegation import DelegationError
        from delegation_client import reply_path, error_fields, reply_fingerprint
        call_id, action = event.get('call_id'), event.get('action')
        if not isinstance(call_id,str) or not 1<=len(call_id)<=300 or action not in ('run','revise','read','review'):
            raise ValueError('委派请求格式无效。')
        parent = self._delegation_parent(run,request,event.get('step'))
        envelope = {'call_id':call_id,'action':action,
                    'request_sha256':reply_fingerprint(request, call_id, action, event.get('arguments'))}
        try:
            if not request.get('delegation_enabled') or request['mode']!='full' or request.get('delegation_depth'):
                raise ValueError('当前任务不能发起或读取委派。')
            if action in ('run', 'revise'):
                execute = self.delegations.run if action == 'run' else self.delegations.revise
                result = execute(parent,call_id,event.get('arguments'),
                    start_child=lambda record,package:self._start_child(run,request,record,package),
                    wait_child=self._wait_child, cancel_child=lambda handle:self.cancel(handle['run_id']),
                    is_cancelled=lambda:run['cancel'] or (run.get('process') is not None and run['process'].poll() is not None))
                result.update(self._child_command_references(result))
            elif action == 'review':
                from delegation import checked_review
                review_args = checked_review(event.get('arguments'))
                result = self.delegations.review(parent, review_args,
                    verify_evidence=lambda calls, record: self._review_evidence(run, calls, record,
                        allow_failed_commands=review_args['verdict'] in ('needs_revision', 'rejected')))
            else:
                args = event.get('arguments')
                if not isinstance(args,dict) or set(args)-{'delegation_id','offset','limit','sha256','source','call_id'} or 'delegation_id' not in args:
                    raise ValueError('子结果读取参数无效。')
                args = dict(args)
                source, child_call = args.pop('source','result'), args.pop('call_id','')
                if source == 'evidence':
                    # The service proves ownership before the original history
                    # interface is used with host-selected child identities.
                    self.delegations.read_result(parent,args['delegation_id'])
                    record = self.delegations.store.get(args['delegation_id'])
                    if not record.get('child_message_id'):
                        raise ValueError('子任务尚未创建可回读的消息。')
                    result = self.store.get_history_evidence(record['child_chat_id'],record['provider'],record['model'],
                        record['child_message_id'],child_call,args.get('offset',0),args.get('limit',8000),
                        expected_sha256=args.get('sha256',''))
                    result['read_arguments'] = {'delegation_id':record['id'],'source':'evidence','call_id':child_call,
                        'offset':result['next_offset'] if result['next_offset'] is not None else result['offset'],
                        'limit':args.get('limit',8000),'sha256':result['source_sha256']}
                    result = self._delegation_read_navigation(result, record['id'], source, child_call, args.get('limit',8000))
                    if not child_call:
                        result.update(self._child_command_references({'delegation_id':record['id']}))
                elif source == 'result' and not child_call:
                    result = self.delegations.read_result(parent,**args)
                    result = self._delegation_read_navigation(result, args['delegation_id'], source, '', args.get('limit',6000))
                else:
                    raise ValueError('子结果来源无效。')
            envelope['result'] = result
        except (ValueError, DelegationError) as error:
            envelope.update(error_fields(error))
            if getattr(error,'parent_must_stop',False): envelope['parent_must_stop'] = True
        if action in ('run', 'revise'):
            # Re-acquire an execution slot before the parent may continue.
            self._child_wait_end(run, call_id)
        if run['cancel']: return
        target = reply_path(request,call_id,action)
        target.parent.mkdir(parents=True,exist_ok=True)
        temporary = target.with_suffix('.tmp')
        temporary.write_text(json.dumps(envelope,ensure_ascii=False),encoding='utf-8')
        os.replace(temporary,target)
        if action in ('run', 'revise') and 'result' in envelope:
            self.delegations.mark_delivered(envelope['result']['delegation_id'],run['id'])

    def provider(self, provider, model):
        import transport
        if provider not in {p['id'] for p in transport.providers()}:
            import providers
            muted=providers.muted_sources(self.data_dir)
            if provider in muted or (muted and any(p['id']==provider and p.get('api_source_id') in muted
                                                   for p in providers._read(self.data_dir))):
                raise ValueError('该来源已静默，请选择其他来源或先解除静默。')
            raise ValueError('请先选择已配置的模型通道。')
        if not isinstance(model, str) or not model.strip() or len(model) > 256 or any(ord(c) < 32 for c in model):
            raise ValueError('请填写有效的精确模型名。')

    def effort_capability(self, provider, model):
        """Reasoning control for one exact source/model: offered levels, default and verification."""
        import providers as registry, reasoning_effort, transport
        self.provider(provider, model)
        item = next((p for p in transport.providers() if p.get('id') == provider), {'id': provider})
        executor, default, models = reasoning_effort.executor(item), '', None
        if executor in ('anthropic', 'responses', 'chat_completions', 'dsh'):
            default = reasoning_effort.source_default(item, model)
        elif executor == 'agy':
            import cli_agy
            models = item.get('models')
            if not models:
                try:
                    models = registry.models(provider)
                except Exception:
                    models = []
            if not reasoning_effort.agy_selection(item, model, models)[0]:
                # Team-only families and saved exact IDs may be outside the single-chat picker.
                models = cli_agy.cached_models() or models
        elif registry.is_cli(item):
            import cli_registry
            adapter = cli_registry.module(item)
            value = adapter.load_options(self.data_dir).get('effort', '')
            default = 'none' if value == 'off' else value if value in reasoning_effort.LEVELS else ''
            if (executor == 'qoder' or executor in ('claude', 'codex')
                    and (item.get('auth') or {}).get('mode') == 'cli' and not item.get('base_url')):
                models = adapter.list_models()
                row = next((r for r in models if r.get('id') == model), {})
                default = default or row.get('default_reasoning_effort', '')
        return reasoning_effort.capability(item, model, catalog=reasoning_effort.load_catalog(self.data_dir),
                                           default=default, models=models)

    @staticmethod
    def _is_cli_source(provider):
        """Shell-mode CLI sources keep their own context; API budgets/handoff do not apply."""
        import providers as registry
        try:
            return registry.is_cli(registry.get_provider(provider))
        except (ValueError, KeyError, OSError):
            return False

    @staticmethod
    def _accepts_cli_input(provider):
        """Claude Code CLI sources read supplements and ask_user answers from the run inbox."""
        import providers as registry
        try:
            import cli_registry
            item = registry.get_provider(provider)
            return registry.is_cli(item) and cli_registry.capabilities(item)['supports_input']
        except (ValueError, KeyError, OSError):
            return False

    @staticmethod
    def _output_budget(provider, model=''):
        """Per-source max output tokens; unknown/legacy sources use the automatic default."""
        import providers as registry
        try:
            return registry.output_budget(registry.effective_provider(registry.get_provider(provider), model))
        except (ValueError, KeyError, OSError):
            return registry.DEFAULT_MAX_OUTPUT_TOKENS

    @staticmethod
    def _context_budget(provider, model=''):
        """Character fallback only; a known token window has no character ceiling."""
        return Workbench._context_policy(provider, model)['context_chars']

    @staticmethod
    def _context_policy(provider, model='', output_tokens=None):
        import providers as registry
        try:
            item = registry.get_provider(provider)
        except (ValueError, KeyError, OSError):
            item = {}
        return registry.context_policy(item, model, output_tokens=output_tokens)

    @staticmethod
    def _context_options(provider, model=''):
        policy = Workbench._context_policy(provider, model)
        return {'limit_chars': policy['context_chars'],
                'limit_tokens': policy['available_input_tokens'] if policy['budget_mode'] == 'tokens' else None}

    def emit(self, run, event):
        with self.lock:
            event = dict(event)
            event['seq'] = len(run['events']) + 1
            run['events'].append(event)

    def _handoff_pressure(self, context, request):
        """Token pre-send pressure from native wire shape, checked again in worker.

        Schemas, prompt rules, toolbox directory and initial turn notes use the
        worker's shared builders without constructing executors. Files/settings
        can still change before launch; the worker rechecks its final payload.
        Private native state is counted locally, never passed to the summarizer.
        """
        if self._is_cli_source(request['provider']):
            raise ValueError('CLI 外壳来源不做 API 上下文预检查。')
        from worker import (Inbox, prompt_tools_preview, session_schema_parts,
                            session_system_parts, first_request_note, with_turn_note)
        current = {**request, **{key: context[key] for key in ('messages', 'system', 'native_turns', 'turn_context') if key in context}}
        probe = prompt_tools_preview(current, self.store)
        inbox = Inbox(current)
        schemas, local = session_schema_parts(current, probe, interactive=inbox.enabled)
        stable, original = session_system_parts(current, probe, local)
        import request_budget, transport
        # Build the same protocol projection without a model request, credential
        # read or executor. In particular, do not count both visible history and
        # its native replay; only the projection actually sent consumes context.
        session = transport.AgentSession(current['provider'], current['model'],
            with_turn_note(current['messages'], first_request_note(current, probe, inbox.take())),
            system=stable + '\n\n' + original, tools=schemas, cache_prefix=stable,
            max_tokens=current['max_tokens'], native_turns=current.get('native_turns', []))
        _, payload = session._payload(session._wire_history)
        measured = request_budget.measure(payload)
        policy = self._context_policy(request['provider'], request['model'], request['max_tokens'])
        return {'input_chars': measured['request_chars'],
                'input_token_estimate': measured['input_token_estimate'],
                'context_chars': policy['context_chars'],
                'input_token_limit': policy['available_input_tokens'] if policy['budget_mode'] == 'tokens' else None,
                'context_window_tokens': policy['window_tokens'], 'output_tokens': request['max_tokens'],
                'omitted_messages': context.get('omitted_uncovered_messages', context['omitted_messages'])}

    def send(self, body, *, auxiliary_parent=None):
        team_settings = None
        if 'team_assist' in body and type(body['team_assist']) is not bool:
            raise ValueError('总监建议选项须为布尔值。')
        if 'team_assist_settings' in body and (not isinstance(body['team_assist_settings'], dict)
                or not body.get('team_assist') or body.get('mode', 'full') != 'full'):
            raise ValueError('请在开启项目组建议的新聊天中使用草稿模板。')
        if body.get('mode') == 'team':
            body, team_settings = self.prepare_team_request(body)
        provider, model = body.get('provider'), body.get('model')
        self.provider(provider, model)
        mode = body.get('mode', 'full')
        team_mode = mode == 'team'
        if team_mode:
            mode = 'full'
        elevated = body.get('mode') == 'elevated'
        if mode in ('write', 'shell', 'elevated'):
            mode = 'full'
        if mode not in ('chat', 'read', 'full'):
            raise ValueError('任务模式无效。')
        import reasoning_effort
        effort_given = 'effort' in body
        effort = body.get('effort', '')
        if effort_given and (not isinstance(effort, str) or not reasoning_effort.valid_value(effort)):
            raise ValueError('推理强度无效。')
        text = body.get('text', '')
        cli_command = None
        if 'cli_command' in body:
            import providers, cli_registry
            cli_command = cli_registry.validate_run_command(providers.get_provider(provider), body['cli_command'])
        ids = body.get('attachment_ids', [])
        if not isinstance(text, str) or len(text) > 50000:
            raise ValueError('消息须少于 50000 个字符。')
        if not isinstance(ids, list) or any(not isinstance(i, str) for i in ids) or len(set(ids)) != len(ids):
            raise ValueError('附件列表无效。')
        if not text.strip() and not ids:
            raise ValueError('请填写消息或添加附件。')
        if not text.strip():
            text = '请分析这些附件。'
        from cli_context import memory_command
        reserved = memory_command(text)
        if reserved or (cli_command and cli_command['name'] == 'mw-use'):
            parts = text.strip().split(None, 1)
            if (reserved != 'mw-use' or not cli_command or cli_command['name'] != reserved or
                    len(parts) != 2 or parts[1] != cli_command['arguments'] or ids):
                raise ValueError('请在 MW 的 CLI 命令入口单独执行此记忆命令，或使用 mw command。')
        chat = self.store.chat_header(body.get('chat_id'))
        if body.get('expected_project_id',chat['project_id']) != chat['project_id']:
            raise ValueError('对话已移到其他项目，请重新打开此对话后再发送。')
        if chat.get('origin') == 'delegation':
            raise ValueError('子任务记录只供回读；请在父对话继续或新建普通对话。')
        is_cli = self._is_cli_source(provider)
        native_policy = None
        if not team_mode and not is_cli:
            # Resolve the actual selection once, before reserving the turn.
            # The same local policy is used for preflight and worker execution.
            import providers
            try:
                source = providers.get_provider(provider)
            except (ValueError, KeyError, OSError):
                source = {}
            native_policy = providers.native_harness_for(source, model)
        note, cli_text = None, text.strip()
        if cli_command and cli_command['name'] == 'mw-use':
            from cli_context import selected_note
            note, cli_text = selected_note(self.long_memory, chat['project_id'], provider, model, cli_command['arguments'])
            cli_command = None  # This is a normal turn in the CLI, not a native slash command.
        import attachments
        records = [self.store.get_attachment(identity) for identity in ids]
        if any(item['project_id'] != chat['project_id'] for item in records):
            raise ValueError('附件不属于当前项目，请重新添加。')
        for item in records:
            attachments.checked_path(self.store, item)
        if any(item['kind'] == 'image' for item in records):
            import providers
            metadata = providers.model_metadata(model)
            if not team_mode and 'text_only' in metadata['capabilities']:
                raise ValueError('所选模型不支持图片，请选择支持图片输入的模型。')
        # Reuse only the final coordinator's capability from this send, never across turns.
        effort_cap = (team_settings or {}).pop('_coordinator_capability', None) or self.effort_capability(provider, model)
        if effort_given:
            reasoning_effort.check(effort_cap, effort)
        else:
            # Older clients (phone 1.6.x, mw) keep the chat's level while it stays valid.
            effort = chat.get('effort', '') or ''
            try:
                reasoning_effort.check(effort_cap, effort)
            except ValueError:
                effort = ''
        if not team_mode and mode == 'full' and (not cli_command or 'team_assist_settings' in body):
            enabled = body['team_assist'] if 'team_assist' in body else self.team_choice(chat['id'])['team_assist']
            if enabled:
                import team_director
                team_director.prepare_members(self)
        source_fingerprint = self._source_fingerprint(provider, model)
        from economy import task_type
        from team_routes import route_id
        run_id = uuid.uuid4().hex
        with self.lock, self.economy.launch(run_id):
            # Bind the workspace under the same lock as project edits and run registration.
            if self.store.chat_header(chat['id'])['project_id'] != chat['project_id']:
                raise ValueError('对话已移动到其他项目，请重新打开后再发送。')
            project = next((p for p in self.store.projects() if p['id'] == chat['project_id']), None)
            if project is None:
                raise ValueError('项目不存在。')
            if mode != 'chat' and not Path(project['path']).is_dir():
                raise ValueError('项目目录不存在或无法访问。请在「项目设置」中重新选择工作区文件夹。')
            if self.handoffs.busy(chat['id']):
                raise ValueError('当前对话正在整理接续包，请等待完成或在接续面板停止。')
            if any(r['chat_id'] == chat['id'] and r['status'] == 'running' for r in self.runs.values()):
                raise ValueError('当前对话正在生成，请先停止或等待完成。')
            if not team_mode and not self.slots.can_send():
                if self.slots.waiting():
                    raise ValueError('已有子任务或父任务排队等待执行，请稍后再试。')
                raise ValueError(f'当前设置最多同时运行 {self.slots.exec_limit} 个普通任务，可在设置 → 常规调整。')
            if (team_mode and body.get('team_config') == {'mode': 'chat'}
                    and self.team_selection(chat['id']) != team_settings['team_config']):
                raise ValueError('本聊天配置已变化，请重新读取后再发送。')
            director_note = ''
            category = task_type(text)
            if not team_mode:
                # Older clients inherit the chat switch. Resolve the template before accepting a turn.
                assist = body['team_assist'] if 'team_assist' in body else self.team_choice(chat['id'])['team_assist']
                if assist and mode == 'full' and (not cli_command or 'team_assist_settings' in body):
                    import team_director
                    template = team_director.template(self, chat['id'], provider=provider, model=model,
                                                      draft=body.get('team_assist_settings'))
                    if not cli_command:
                        category = template['settings'].get('template') or category
                        if category == 'general':
                            category = task_type(text)
                        director_note = team_director.guidance(template, cli=is_cli, economy=self.economy,
                            project=project.get('parent_project_id') or project['id'], task=category)
            if auxiliary_parent:
                parent = next((r for r in self.runs.values() if r.get('message_id')==auxiliary_parent[1]),{})
                category = parent.get('economy_task') or category
            scope = project.get('parent_project_id') or project['id']
            settings = team_settings or self.team_routes.settings(scope)
            profile = settings.get('route_profiles',{}).get(route_id(provider,model),{})
            level = effort or (effort_cap.get('default','') if effort_cap.get('executor')=='agy'
                               and effort_cap.get('mode')=='level' and reasoning_effort.agy_model_family(model)==model else '')
            previous = self.teams.get_for_chat(chat['id']) if team_mode else None
            self.economy.reserve(scope,run_id,provider,model,level,category,route=profile,team_id=(previous or {}).get('id'),
                                 team_cap=settings.get('max_cash') if team_mode else None,
                                 currency=settings.get('cash_currency','CNY'))
            self.store.update_chat(chat['id'], provider=provider, model=model, **({'effort': effort} if effort_given and not team_mode else {}))
            # Acceptance boundary: the human message and first-session metadata
            # commit atomically. Later attachment/context/launch failure retains
            # this accepted message (marked error), not a fake successful run.
            user = self.store.add_message(chat['id'], 'user', text.strip(), provider=provider, model=model,
                                          accept_lifecycle=True)
            if team_mode:
                self._save_team_selection(chat['id'], team_settings.get('team_config', {'mode': 'auto'}))
            else:
                self.save_team_assist(chat['id'], assist)
            try:
                if ids:
                    self.store.attach_message(user['id'], ids)
                if is_cli:
                    from cli_context import current_turn
                    context = current_turn(self.store, cli_text, records, note)
                else:
                    context = self.store.build_context(chat['id'], provider, model, **self._context_options(provider, model),
                                                       director_assist=bool(director_note), handoff_fingerprint=source_fingerprint)
                if any(isinstance(message['content'], list) for message in context['messages']):
                    import transport
                    source = next((p for p in transport.providers() if p['id'] == provider), {})
                    metadata = next((m for m in source.get('models', []) if m['id'] == model), None)
                    if team_mode:
                        transport.validate_media_input(context['messages'], model, metadata, allow_unverified=True)
                    else:
                        transport.validate_media_input(context['messages'], model, metadata)
            except Exception:
                self.store.update_message(user['id'], status='error')
                raise
            assistant = self.store.add_message(chat['id'], 'assistant', '', provider=provider, model=model, status='pending',
                                               auxiliary_parent=auxiliary_parent)
            run = {'id': run_id, 'chat_id': chat['id'], 'message_id': assistant['id'], 'economy_task':category,
                   'status': 'running', 'events': [], 'process': None, 'group': None, 'text': '', 'cancel': False,
                   'agent': mode != 'chat', 'tools': [], 'inputs': [], 'waiting': None,
                   'mode': mode, 'project_id': project['id'], 'provider': provider}
            self.runs[run['id']] = run
            request = {'kind': 'chat' if mode == 'chat' else 'agent', 'provider': provider, 'model': model,
                       'messages': context['messages'], 'system': context['system'], 'max_tokens': self._output_budget(provider, model), 'max_steps': AGENT_MAX_STEPS,
                       'native_turns': context.get('native_turns', []),
                       'turn_context': context.get('turn_context', ''),
                       'workspace': project['path'], 'mode': mode,
                       'data_dir': str(self.data_dir), 'run_id': run['id'],
                       'chat_id': chat['id'], 'project_id': project['id'],
                       'source_message_id':user['id'],'assistant_message_id':assistant['id']}
            request['source_fingerprint'] = source_fingerprint
            if not team_mode and getattr(self.slots, 'exec_limit', None) is not None:
                request['delegation_parallel_limit'] = self.slots.exec_limit
            if native_policy:
                request['native_harness'] = native_policy
            if (not effort and effort_cap.get('executor') == 'agy' and effort_cap.get('mode') == 'level'
                    and reasoning_effort.agy_model_family(model) == model):
                # ACP can order its rows differently. Bind the picker's advertised default for this turn.
                request['effort'] = effort_cap['default']
            if effort:
                request['effort'] = effort
                self.emit(run, {'type': 'status', 'text': '本轮推理强度：' + reasoning_effort.label(effort)
                                + '（' + (effort_cap.get('executor_label') or '来源') + '）'})
            if cli_command is not None:
                request['cli_command'] = cli_command
            if mode == 'full':
                # Ordinary chats share the selected project. Copying its entire
                # tree is not a prerequisite for concurrent work (2026-12-01).
                # Child copies keep their separate review/merge contract.
                request['workspace_mode'] = 'shared'
                request['workspace_context'] = (
                    '本轮直接在原项目目录工作，修改即时落盘；没有为本轮创建开发副本，也不等待结束后汇入。'
                    '同项目可能有其他会话同时工作，按任务划分文件范围，写前重读并保留他人修改。'
                    '只备份实际需要修改的文件，不因并行而复制整个项目。'
                    '同一文件或共享构建输出、测试数据库、服务端口、Git索引及分支操作需要协调或串行；'
                    '测试输出尽量使用各自独立目录，依赖变化后重新验证受影响的结果。'
                    '命令、插件及外部编辑器的写入不受原生文件工具写锁统一保护，执行前确认影响范围。'
                    '失败或取消不会自动撤销已落盘的修改；恢复时先核对当前版本，只撤销本轮改动。')
                if not is_cli:
                    request['workspace_context'] += (
                        '原生 write_file/edit_file 在写锁内校验版本、备份被覆盖文件并写入：'
                        '修改已有文件必须将 read_file 返回的 file_sha256 传为 expected_sha256；'
                        '新建文件使用 write_file(create_only=true)，遇冲突重新读取再合并。')
                if director_note:
                    run['director_assist'] = request['director_assist'] = True
                    request['workspace_context'] += '\n' + director_note
                if (auxiliary_parent and not team_mode and not body.get('cli_command')
                        and auxiliary_chats.director_assignment(self.store, parent, chat['id'], assistant['id'])):
                    import team_director
                    run['director_owner'] = parent['message_id']
                    request['workspace_context'] += '\n' + team_director.MEMBER_REVIEW
                request['turn_context'] = (request['turn_context'] + '\n' + request['workspace_context']).strip()
                peers = [r for r in self.runs.values() if r is not run and r['status'] == 'running'
                         and r.get('mode') == 'full' and r.get('project_id') == project['id']
                         and not r.get('parent_run_id')]
                if peers:
                    for peer in [run, *peers]:
                        self.emit(peer, {'type': 'status', 'text': '同一项目有多个完全访问对话在运行，直接使用项目目录；'
                                         '请分开负责的文件，并协调同文件修改及共享命令输出。'})
            request['delegation_enabled'] = mode == 'full'
            request['delegation_depth'] = 0
            request['delegation_protocol_version'] = 2
            if team_mode:
                try:
                    request['team_settings'] = team_settings
                    self.bind_team_request(run, request, text.strip())
                except Exception as error:
                    run.update(status='error', final_content='项目组未能启动：' + str(error))
                    self.store.update_message(assistant['id'], content=run['final_content'], status='error')
                    if run.get('team_id'):
                        try:
                            self.team_budget.observe(run['team_id'], run['id'], status='error')
                        except Exception:
                            pass  # Preserve the original launch failure.
                    raise
            self.economy.bind(run_id,assistant['id'],run.get('team_id'))
            request['interactive'] = True
            # Tells the Claude Code shell that this backend accepts answers/supplements for it. Without the
            # flag (an older backend still running) it must not raise question cards nobody can answer.
            request['cli_input'] = self._accepts_cli_input(provider)
            if elevated: request['elevated'] = True
            from auto_handoff import get_settings
            request['auto_handoff_enabled'] = get_settings(self.data_dir)['auto_enabled'] and not is_cli
            if request['auto_handoff_enabled']:
                try:
                    request['auto_handoff_pressure'] = self._handoff_pressure(context, request)
                except Exception:
                    # A preflight estimate must not strand an already reserved
                    # user turn. WorkerGuard and hard wire checks still apply.
                    self.emit(run, {'type': 'status', 'text': '自动接续预检查暂不可用，继续按原上下文预算检查。'})
            (self.inbox_root / run['id']).mkdir(parents=True, exist_ok=True)
            if self.httpd:
                request['plugin_broker']={'port':self.httpd.server_port,'token':self.token}
            self.emit(run, {'type': 'context', 'omitted_messages': context['omitted_messages'],
                            'handoff_id': context.get('handoff_id'),
                            'handoff_covered_messages': context.get('handoff_covered_messages', 0),
                            'recalled_memories': [{k:row[k] for k in ('id','kind','title','chat_id','updated_at','revision','scope') if k in row}
                                                  for row in context.get('recalled_memories',[])]})
            threading.Thread(target=self.execute, args=(run, request), daemon=True).start()
        return {'run_id': run['id'], 'omitted_messages': context['omitted_messages']}

    def execute(self, run, request):
        outcome = RunOutcome()
        try:
            if run.get('dev_copy_plan') and not run['cancel']:
                self._open_dev_copy(run, request)
                self._prepare_revision_materials(run, request)
            if request.get('auto_handoff_enabled') and not request.get('delegation_depth'):
                # Copy preparation and queued human supplements may have changed
                # the actual prompt since send() reserved this turn.
                try:
                    initial_context = {**request, 'omitted_messages': request.get('auto_handoff_pressure', {}).get('omitted_messages', 0)}
                    request['auto_handoff_pressure'] = self._handoff_pressure(initial_context, request)
                except Exception:
                    self.emit(run, {'type': 'status', 'text': '自动接续预检查暂不可用，继续由执行器核对实际请求预算。'})
                binding = {key: request[key] for key in ('chat_id', 'provider', 'model')}
                previous_cut = 0
                applied = False
                saved_segment = False
                def handoff_event(event):
                    # Database installation does not prove it fits the request.
                    if event.get('auto_handoff', {}).get('state') != 'installed':
                        self.emit(run, event)
                segment = 0
                while True:
                    result = self.handoffs.prepare(binding, run, request, notify=handoff_event)
                    if run['cancel']:
                        return
                    if self._source_fingerprint(request['provider'], request['model']) != request['source_fingerprint']:
                        raise ValueError('模型来源在接续期间发生变化；本次未继续发送。')
                    if not result.get('installed'):
                        break
                    saved_segment = True
                    record = self.handoff_store.get(result['handoff_id'], **binding)
                    if record['cut_sequence'] <= previous_cut:
                        raise ValueError('接续历史没有向前推进；本次未重复发送。')
                    previous_cut = record['cut_sequence']
                    context = self.store.build_context(run['chat_id'], request['provider'], request['model'],
                        **self._context_options(request['provider'], request['model']),
                        director_assist=request.get('director_assist', False), handoff_fingerprint=request['source_fingerprint'])
                    for key in ('messages', 'system', 'native_turns', 'turn_context'):
                        request[key] = context.get(key, [] if key in ('messages', 'native_turns') else '')
                    if run.get('dev_copy_context'):
                        request['turn_context'] = (request.get('turn_context', '') + '\n' + run['dev_copy_context']).strip()
                        context['turn_context'] = request['turn_context']
                    elif request.get('workspace_mode') == 'shared' and request.get('workspace_context'):
                        request['turn_context'] = (request.get('turn_context', '') + '\n' + request['workspace_context']).strip()
                        context['turn_context'] = request['turn_context']
                    self.emit(run, {'type': 'context', 'omitted_messages': context['omitted_messages'],
                        'handoff_id': context.get('handoff_id'),
                        'handoff_covered_messages': context.get('handoff_covered_messages', 0)})
                    request['auto_handoff_pressure'] = self._handoff_pressure(context, request)
                    pressure = request['auto_handoff_pressure']
                    input_limit = pressure.get('input_token_limit')
                    fits = (pressure['input_token_estimate'] <= input_limit if input_limit is not None
                            else pressure['input_chars'] <= pressure['context_chars'])
                    if context.get('handoff_id') == result['handoff_id'] and fits:
                        applied = True
                        self.emit(run, {'type': 'status', 'text': '历史已自动整理，正在使用接续上下文继续任务。',
                            'auto_handoff': {'state': 'installed', 'segments': segment + 1, 'handoff_id': result['handoff_id']}})
                        break
                    if not result.get('segmented'):
                        break
                    segment += 1
                    self.emit(run, {'type': 'status', 'text': '已保存一段历史接续，正在继续整理剩余过长历史。',
                        'auto_handoff': {'state': 'generating', 'segments': segment}})
                if saved_segment and not applied:
                    self.emit(run, {'type': 'status', 'text': '已保存接续进展，但未总结的原文仍超出本次预算；本次沿用普通历史选择。',
                        'auto_handoff': {'state': 'fallback'}})
            if run['cancel']:
                return
            guard_modules = None
            if self.worker_guard is not None:
                guard_modules, notes = self.worker_guard.check()
                for note in notes:
                    self.emit(run, {'type': 'status', 'text': note})
            process = self._spawn_worker(run, request)
            with self.lock:
                run['process'] = process
                cancelled = run['cancel']
            if cancelled:
                self.kill_group(run)
            else:
                process.stdin.write(json.dumps(request, ensure_ascii=False))
                process.stdin.close()
            self._pump(run, request, process, outcome, guard_modules=guard_modules)
            if run.get('handed_over'):
                return
            code = process.wait(timeout=10)
            if not run['cancel'] and outcome.final is None and not outcome.error:
                outcome.error = f'执行器在返回结果前退出（退出码 {code}，阶段：读取执行事件）。' if code else '模型返回为空。'
                self.emit(run, {'type': 'error', 'text': outcome.error, 'stage': 'worker_exit'})
        except DevCopyUnavailable as exc:
            if not run['cancel']:
                outcome.termination_code = 'dev_copy_unavailable'
                outcome.error = str(exc)
                self.emit(run, {'type': 'error', 'text': outcome.error, 'stage': 'dev_copy', 'code': outcome.termination_code})
        except Exception as exc:
            if not run['cancel']:
                outcome.termination_code = ''
                detail = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
                outcome.error = '本机执行阶段失败：' + detail[:250]
                self.emit(run, {'type': 'error', 'text': outcome.error, 'stage': 'local_worker'})
        finally:
            if not run.get('handed_over'):
                self._settle(run, request, outcome)

    def _spawn_worker(self, run, request):
        """Start the worker with its event stream in a per-run journal file instead of a pipe.

        The journal lets the run outlive this backend: a restart for a code update hands the
        worker over and the next backend adopts it (adopt_runs). Without a manifest the run
        still works; it just cannot be adopted after a restart."""
        import run_journal
        request['native_input_boundary'] = True
        manifest_path, journal_path = run_journal.paths(self.data_dir, run['id'])
        journal_path.parent.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env['PYTHONIOENCODING'] = 'utf-8'
        auxiliary_chats.worker_environment(env, self.token, run)
        if os.name == 'nt':
            env['MW_WORKER_JOB'] = '1'
        with open(journal_path, 'wb') as sink:
            process = subprocess.Popen([sys.executable, '-u', str(self.worker)], cwd=ROOT, env=env,
                                       stdin=subprocess.PIPE, stdout=sink, stderr=subprocess.DEVNULL,
                                       text=True, encoding='utf-8', errors='replace', creationflags=NO_WINDOW)
        run['journal'] = journal_path
        run.setdefault('pump_lock', threading.Lock())
        pid = getattr(process, 'pid', None)
        if os.name == 'nt' and isinstance(pid, int) and hasattr(process, '_handle'):
            from worker_job import WorkerJob
            try:
                job = WorkerJob(run['id'])
                job.assign(process)
                run['worker_job'] = job
            except OSError:
                # A restrictive outer job can prevent nesting. Retain the
                # existing live-root fallback, and flag unconfirmed cancellation.
                run['job_unavailable'] = True
                self.emit(run, {'type':'status','text':'系统未允许跟踪执行器后代，取消时将尝试按进程树停止。'})
        try:
            run_journal.write_manifest(manifest_path, {
                'version': 1, 'run_id': run['id'], 'chat_id': run['chat_id'], 'message_id': run['message_id'],
                'pid': pid, 'started': run_journal.process_started(pid),
                'worker_job': run['worker_job'].identity if run.get('worker_job') else None,
                'server_pid': os.getpid(), 'created_at': time.time(),
                'request': run_journal.request_stub(request),
                'run': {key: run.get(key) for key in ('mode', 'project_id', 'provider', 'parent_run_id', 'delegation_id', 'director_owner')},
                'dev_copy': bool(run.get('dev_copy') or run.get('dev_copy_plan'))})
            run['manifest'] = manifest_path
        except (OSError, ValueError):
            run['manifest'] = None
        return process

    def _pump(self, run, request, process, outcome, *, replay_until=0, guard_modules=None):
        """Feed the worker's journal into the run until the worker exits or the run is handed over.

        Lines ending at or before ``replay_until`` were handled by an earlier backend: they rebuild
        the run (text, tools, usage, waiting question) without repeating delegation requests."""
        import run_journal
        tail = run_journal.Tail(run['journal'])
        lock = run.setdefault('pump_lock', threading.Lock())
        idle = .02
        answered = None
        try:
            if run.get('replaying') and not replay_until:
                self._finish_replay(run)
            while True:
                rows = tail.read()
                if not rows:
                    # A crash can leave a partial last line. Do not block the UI on a
                    # worker that is waiting for an answer before writing anything else.
                    if run.get('replaying'):
                        self._finish_replay(run)
                    if run.get('handed_over'):
                        return
                    if process.poll() is None:
                        if outcome.final is not None:
                            # Answered but not exiting: the caller's bounded wait() and settle decide.
                            answered = answered or time.monotonic()
                            if time.monotonic() - answered > self.RESULT_EXIT_GRACE:
                                return
                        time.sleep(idle)
                        idle = min(.1, idle * 1.5)
                        continue
                    rows = tail.read(final=True)
                    if not rows:
                        return
                idle = .02
                for raw, end in rows:
                    with lock:
                        if run.get('handed_over'):
                            return
                        spoke = self._run_event(run, request, raw, outcome, replay=end <= replay_until)
                        run['journal_offset'] = end
                        if run.get('replaying') and end >= replay_until:
                            self._finish_replay(run)
                    if spoke and guard_modules is not None:
                        # The worker imported and spoke: these module versions are known to start.
                        self.worker_guard.remember(guard_modules)
                        guard_modules = None
        finally:
            tail.close()

    def _finish_replay(self, run):
        """Publish only the public input ledger, after its questions and delivery receipts."""
        with self.lock:
            keys = ('id', 'kind', 'text', 'send_now', 'delivery', 'question_id', 'attachments', 'selections', 'custom', 'skipped', 'consumed', 'edit_id', 'receipt_seq')
            for item in run['inputs']:
                self.emit(run, {'type': 'input', **{key: item[key] for key in keys if key in item}})
            run['replaying'] = False

    def _run_event(self, run, request, raw, outcome, replay=False):
        """Apply one journal line (a worker event) to the run; True when the line was an event."""
        raw = raw.decode('utf-8', errors='replace')
        try:
            event = json.loads(raw)
        except ValueError:
            return False
        if not isinstance(event, dict):
            return False
        kind = event.get('type')
        if kind == 'status' and isinstance(event.get('context_checkpoint'), dict):
            try:
                self.economy.checkpoint(run['id'], event['context_checkpoint'].get('count'))
            except (ValueError, sqlite3.Error, OverflowError):
                run['economy_missing'] = True
        if kind in ('usage', 'compaction_usage', 'result'):
            self.team_usage_event(run, request, event)
            try:
                self.economy.observe(run['id'],event)
            except (ValueError, sqlite3.Error, OverflowError):
                run['economy_missing'] = True
                self.emit(run, {'type':'status','text':'费用回执未记全，请在费用与预算中核对。'})
        if kind == 'team_request':
            self.handle_team_event(run, request, event, replay=replay)
            return True
        if kind == 'delegation_request':
            if replay:
                self._recover_delegation_reply(request, event)
                return True
            if event.get('action') in ('run', 'revise'):
                # Children of one step may run concurrently; keep reading
                # parent output while each child is awaited off-loop.
                # Registered here, in event order, before any thread runs.
                if isinstance(event.get('call_id'), str):
                    self._child_wait_begin(run, event['call_id'])
                threading.Thread(target=self._handle_delegation_safely, args=(run, request, event),
                                 daemon=True, name='delegation-'+str(event.get('call_id'))[:40]).start()
            else:
                self._handle_delegation(run,request,event)
            return True
        if kind == 'native_state':
            if not run['cancel']:
                state = event.get('state')
                if not isinstance(state, dict) or state.get('provider') != request['provider'] or state.get('model') != request['model']:
                    raise ValueError('模型续接记录归属不匹配。')
                outcome.native_state = state
            # Protocol state is private to the backend: never put it in UI events.
            return True
        if kind in ('usage', 'compaction_usage'):
            from usage_stats import normalize_usage, summarize_usages
            auxiliary = kind == 'compaction_usage'
            step = event.get('sequence') if auxiliary else event.get('step')
            seen = outcome.compaction_usage_steps if auxiliary else outcome.usage_steps
            if type(step) is not int or not 1 <= step <= 2**53 - 1 or step in seen:
                return True
            seen.add(step)
            record = normalize_usage(event.get('raw'), event.get('protocol'))
            if auxiliary:
                record['purpose'] = 'runtime_compaction'
                outcome.auxiliary_usage_records.append(record)
            else:
                outcome.usage_records.append(record)
                outcome.pending_meter = None
            # Keep ordinary usage_seq offsets stable in saved records.
            combined_usage = outcome.usage_records + outcome.auxiliary_usage_records
            summary = summarize_usages(combined_usage)
            run['usage'] = summary
            try:
                self.store.save_usage(run['message_id'], combined_usage)
            except Exception:
                self.emit(run, {'type': 'status', 'text': 'Token 统计未能写入历史；当前运行期间仍可查看。'})
            # Safe accumulated snapshot, including replies received just before cancellation.
            self.emit(run, {'type': 'usage', 'usage': summary})
            return True
        if kind == 'context':
            # R04: integers-only request breakdown; the worker already persisted it.
            from store import Store
            try:
                metrics = Store._context_metrics(event.get('metrics'))
            except (ValueError, TypeError):
                return True
            if not run['cancel']:
                self.emit(run, {'type': 'context', 'metrics': metrics})
            return True
        if kind == 'delta':
            # R15: streamed preview only; never stored in run['text'] or history.
            if not run['cancel'] and (event.get('reset') is True or isinstance(event.get('text'), str)):
                self.emit(run, {'type': 'delta', 'text': str(event.get('text', ''))[:20000],
                                'reset': event.get('reset') is True})
            return True
        if kind == 'request':
            from request_timeline import clean_event
            try:
                event = clean_event(event.get('event'))
            except (ValueError, TypeError):
                return True
            if event['stage'] == 'start':
                # Only a native transport attempt can open a gap. Summary
                # receipts never close it, and pre-launch errors never open it.
                outcome.pending_meter = (event['request_seq'], event['attempt'])
            if event['stage'] in ('complete', 'error'):
                outcome.request_events.append(event)
                del outcome.request_events[:-20]
            if not run['cancel']:
                self.emit(run, {'type': 'request', 'event': event})
            return True
        if kind == 'activity':
            from activity_metrics import clean_event
            try:
                activity = clean_event(event.get('event'))
            except (ValueError, TypeError):
                return True
            if not run['cancel']:
                self.emit(run, {'type': 'activity', 'event': activity})
            return True
        if kind not in ('text', 'result', 'error', 'tool', 'status', 'memory', 'input_ack', 'input_boundary', 'input_delivery'):
            return True
        # Cancellation stops new work, but the worker can still confirm delivery
        # while saving its final receipts. An acknowledgement must survive that race.
        if run['cancel'] and kind not in ('tool', 'input_boundary', 'input_ack'):
            return True
        if kind == 'result':
            run['steps'] = event.get('steps')
            outcome.final = str(event.get('text', ''))
            if not outcome.final.strip():
                raise ValueError('模型返回为空。')
            if len(outcome.final) > 900000:
                raise ValueError('结果超过工作台限制。')
            run['text'] = outcome.final
        elif kind == 'text':
            segment = event.get('segment')
            # The worker already saved public process segments separately.
            # Only final/legacy text belongs to the answer, including on error.
            if not (isinstance(segment, dict) and segment.get('final') is False):
                run['text'] += str(event.get('text', ''))
            elif type(segment.get('seq')) is int and 0 < segment['seq'] <= 2**53 - 1:
                run['last_process_seq'] = segment['seq']
            if len(run['text']) > 900000:
                raise ValueError('结果超过工作台限制。')
        elif kind == 'error':
            outcome.error = str(event.get('text', '调用失败。'))
            code = event.get('code')
            outcome.termination_code = (code if event.get('stage') == 'execution'
                and code in ('step_limit', 'tree_budget', 'task_timeout') else '')
            outcome.error_stage = str(event.get('stage') or '')[:40]
            outcome.error_code = str(code or '')[:80]
            status = event.get('http_status')
            outcome.error_http_status = status if type(status) is int and 100 <= status <= 599 else None
        elif kind == 'tool':
            if event.get('name') == 'ask_user' and isinstance(event.get('arguments'), dict):
                args = event['arguments']
                if event.get('status') == 'waiting':
                    run['question_workspace'] = request.get('workspace')
                    event['arguments'] = question_cards.bind_files(args, run['question_workspace'], self.clean_reference)
                else:
                    # Preserve the exact card seen by the user in both history and the final event.
                    prior = next((t for t in reversed(run['tools']) if t.get('call_id') == event.get('call_id')
                                  and t.get('name') == 'ask_user' and t.get('status') == 'waiting'), None)
                    event['arguments'] = prior['arguments'] if prior else {
                        k: v for k, v in args.items() if k not in ('question_files', 'question_scope')}
            saved = {k: event[k] for k in ('name', 'arguments', 'result', 'status', 'call_id') if k in event}
            for field in ('parent_call_id', 'agent_id', 'agent_label', 'related_call_id', 'target_agent_id', 'target_agent_label'):
                value = event.get(field)
                if isinstance(value, str) and 0 < len(value) <= 1024:
                    saved[field] = value
            previous = next((item for item in run['tools'] if item.get('call_id') and item.get('call_id') == event.get('call_id')), None)
            # Anchor a receipt at its first event, even if it finishes several
            # updates later. Replaying the worker journal yields the same order.
            anchor = (previous or {}).get('after_segment', run.get('last_process_seq', 0))
            event['after_segment'] = saved['after_segment'] = anchor
            if previous is not None:
                if saved.get('status') in ('complete', 'error') and saved.get('arguments') in ({}, None) and previous.get('arguments'):
                    saved.pop('arguments', None)
                previous.update(saved)
            else:
                run['tools'].append(saved)
            with self.lock:
                if event.get('status') == 'waiting':
                    run['waiting'] = event.get('call_id')
                elif run['waiting'] and event.get('call_id') == run['waiting']:
                    run['waiting'] = None
        elif kind == 'input_boundary':
            identity = event.get('id')
            if not isinstance(identity, str) or not re.fullmatch(r'[0-9a-f]{32}', identity):
                raise ValueError('补充截止点标识无效。')
            with self.lock:
                folder = self.inbox_root / run['id'] / 'input-boundary'
                folder.mkdir(parents=True, exist_ok=True)
                target = folder / (identity + '.json')
                if target.exists():
                    decision = json.loads(target.read_text(encoding='utf-8'))
                else:
                    cancelled = run.get('cancel') is True
                    pending = any(not item['consumed'] for item in run.get('inputs', []))
                    decision = {'continue': pending and event.get('has_budget') is True and not cancelled,
                                'cancelled': cancelled}
                    temporary = target.with_suffix('.tmp')
                    temporary.write_text(json.dumps(decision), encoding='utf-8')
                    os.replace(temporary, target)
                if not decision['continue']:
                    run['input_closed'] = True
            return True
        elif kind == 'input_delivery':
            ids = set(event.get('ids') or [])
            with self.lock:
                for item in run['inputs']:
                    if item['id'] in ids and not item['consumed']:
                        item.update(state=event.get('state') if event.get('state') in ('request_pending', 'delivered') else 'delivered',
                                    request_seq=event.get('request_seq'))
            return True
        elif kind == 'input_ack':
            ids = set(event.get('ids') or [])
            receipts = []
            with self.lock:
                acknowledged = []
                for item in run['inputs']:
                    if item['id'] in ids:
                        acknowledged.append(item)
                        item['consumed'] = True
                        item['state'] = 'acknowledged'
                        if item.get('kind') == 'note':
                            identity = 'note-' + item['id']
                            if not any(t.get('call_id') == identity for t in run['tools']):
                                receipt = {'name': 'user_followup', 'call_id': identity,
                                           'after_segment': item.get('after_segment', run.get('last_process_seq', 0)),
                                           'arguments': followup_arguments(item), 'status': 'complete',
                                           'result': {'ok': True, 'result': {'delivered': True,
                                                      'send_now': item.get('send_now', False)}}}
                                run['tools'].append(receipt)
                                receipts.append(receipt)
            if request.get('team_context'):
                self._team_acknowledged_inputs(run, request, acknowledged)
            for receipt in receipts:
                self.emit(run, {'type': 'tool', **receipt})
        self.emit(run, event)
        return True

    def _recover_delegation_reply(self, request, event):
        """A journal line is not proof of completion. Never repeat an ambiguous host side effect."""
        from delegation_client import reply_path, reply_fingerprint
        call_id, action = event.get('call_id'), event.get('action')
        if not isinstance(call_id, str) or not 1 <= len(call_id) <= 300 or action not in ('run', 'revise', 'read', 'review'):
            raise ValueError('待恢复的委派请求格式无效。')
        target = reply_path(request, call_id, action)
        fingerprint = reply_fingerprint(request, call_id, action, event.get('arguments'))
        try:
            reply = json.loads(target.read_text(encoding='utf-8'))
        except FileNotFoundError:
            pass
        else:
            if (not isinstance(reply, dict) or reply.get('call_id') != call_id or reply.get('action') != action
                    or reply.get('request_sha256') != fingerprint):
                raise ValueError('后台重启后的委派回执绑定无法核验，已停止任务；未重新执行委派。')
            return
        # The old host may have executed a tool without saving its reply. A bound failure
        # releases the surviving worker from its wait, without duplicating that operation.
        target.parent.mkdir(parents=True, exist_ok=True)
        reply = {'call_id': call_id, 'action': action, 'request_sha256': fingerprint,
                 'parent_must_stop': True, 'error_code': 'delegation_unsettled',
                 'error': '后台重启时委派没有可核验的持久回执；本轮停止，请核对子任务状态后继续，未重复执行委派。'}
        temporary = target.with_suffix('.tmp')
        temporary.write_text(json.dumps(reply, ensure_ascii=False), encoding='utf-8')
        os.replace(temporary, target)

    @staticmethod
    def _confirm_cancelled_tree(run):
        if run.get('worker_job'):
            try:
                run['worker_job'].terminate()
            except OSError:
                run['tree_unsettled'] = True
        elif run.get('job_unavailable') or (os.name == 'nt' and run.get('adopted')):
            run['tree_unsettled'] = True

    def _settle(self, run, request, outcome):
        """Finish a run once its worker is gone: return undelivered supplements, save the reply."""
        with self.lock:
            if run.get('handed_over') or run.get('settling'):
                return
            run['settling'] = run['input_closed'] = True
            cancelled = run['cancel']
        final, error = outcome.final, outcome.error
        termination_code, native_state = outcome.termination_code, outcome.native_state
        process = run.get('process')
        if cancelled:
            self._confirm_cancelled_tree(run)
        if process and process.poll() is None:
            try:
                self.kill_group(run)
            except Exception:
                pass
            try:
                process.kill()
                process.wait(timeout=5)
            except (OSError, subprocess.SubprocessError):
                pass
        if run.get('tree_unsettled') or (process is not None and process.poll() is None):
            error = '执行器退出尚未确认，开发副本保留且不汇入；父任务不能继续写入。'
            termination_code = ''
            self.emit(run, {'type':'error','text':error,'stage':'worker_unsettled'})
        if process:
            for stream in (process.stdin, process.stdout):
                try:
                    if stream and not stream.closed:
                        stream.close()
                except OSError:
                    pass
        with self.lock:
            pending = [item for item in run.get('inputs', []) if not item['consumed']]
            leftover = [item['text'] for item in run.get('inputs', []) if not item['consumed'] and item['text']]
            returned_files = [a for item in run.get('inputs', []) if not item['consumed'] for a in item.get('attachments', [])]
            for item in run.get('inputs', []):
                if item['consumed'] or item.get('kind') != 'note':
                    continue
                receipt = {'name': 'user_followup', 'call_id': 'note-' + item['id'],
                           'after_segment': item.get('after_segment', run.get('last_process_seq', 0)),
                           'arguments': followup_arguments(item), 'status': 'cancelled',
                           'result': {'ok': False, 'result': {'delivered': False, 'returned': True}}}
                run['tools'].append(receipt)
                self.emit(run, {'type': 'tool', **receipt})
            run['waiting'] = None
        changes = []
        draft_committed = False
        if any(item.get('edit_id') for item in run.get('inputs', [])):
            try:
                changes = self.store.reconcile_inputs(run['chat_id'], run['id'], run['inputs'], settling=True)
                draft_committed = True
            except (ValueError, TypeError, KeyError):
                self.emit(run, {'type': 'error', 'stage': 'draft', 'text': '补充草稿未能写入本机，请核对输入框。'})
        if leftover or returned_files:
            self.emit(run, {'type': 'status', 'text': '有补充在任务结束前未送达，已放回输入框。', 'returned_inputs': leftover,
                            'returned_items': [{k: item[k] for k in ('id', 'text', 'attachments', 'question_id', 'edit_id')
                                                if k in item} for item in pending],
                            'draft_changes': changes, 'draft_committed': draft_committed,
                            **({'returned_attachments': returned_files} if returned_files else {})})
        shutil.rmtree(self.inbox_root / run['id'], ignore_errors=True)
        if run.get('dev_copy'):
            note = self._close_dev_copy(run, not run['cancel'] and not error and final is not None)
            if note:
                run['text'] = (run['text'] + '\n\n' if run['text'] else '') + note
        # Before the final status is published: observers that see a finished run
        # (and may remove a data directory) must not race this file write. Later
        # local persistence failures say nothing about the upstream source.
        self._record_source_health(request, outcome,
                                   'cancelled' if run['cancel'] else ('error' if error else 'complete'))
        with self.lock:
            # A stop may have arrived after worker exit, during draft or copy
            # settlement. Do not close the job while a stop is still in flight.
            if not cancelled and run['cancel']:
                self._confirm_cancelled_tree(run)
                if run.get('tree_unsettled'):
                    self.emit(run, {'type':'error','stage':'worker_unsettled','text':'执行器后代退出尚未确认。'})
            status = 'cancelled' if run['cancel'] else ('error' if error else 'complete')
            content = run['text']
            if status == 'error':
                content = (content + '\n\n' if content else '') + (error or '调用失败。')
            if status == 'cancelled':
                content = (content + '\n\n' if content else '') + '已停止生成。'
                if run.get('tree_unsettled'):
                    content += '执行器后代退出尚未确认，仍可能存在写入。'
            if run.get('host_result'):
                try:
                    self.store.save_host_result(run['message_id'], run['host_result'])
                    run['host_result_saved'] = True
                except Exception:
                    run['host_result_saved'] = False
                    status = 'error'
                    warning = '副本结算记录无法写入历史，本轮标记为失败；继续前需核对最终回复中的汇入结果。'
                    content += '\n\n' + warning
                    self.emit(run, {'type': 'error', 'text': warning, 'stage': 'save_host_result'})
            if status == 'complete' and native_state is not None:
                try:
                    self.store.save_native_state(run['message_id'], native_state)
                except Exception:
                    status = 'error'
                    warning = '模型续接记录无法写入本机历史，本轮标记为失败；已显示的答复仍保留。'
                    self.emit(run, {'type': 'error', 'text': warning, 'stage': 'save_native_state'})
                    content += '\n\n' + warning
            if run['tools']:
                from store import terminal_tools
                run['tools'] = terminal_tools(run['tools'], status)
                try:
                    self.store.save_tools(run['message_id'], run['tools'])
                except Exception:
                    warning = '工具明细未完整写入历史；最终答复仍单独保存。'
                    self.emit(run, {'type': 'status', 'text': warning})
                    content += '\n\n' + warning
            try:
                self.store.update_message(run['message_id'], content=content[:999000], status=status)
            except Exception:
                status = 'error'
                termination_code = ''
                self.emit(run, {'type': 'error', 'text': '结果无法写入本机历史，请检查数据目录权限或空间。'})
            finally:
                run['final_content'] = content
                run['termination_code'] = termination_code if status == 'error' else ''
                if request.get('team_context'):
                    run.update(error_code=outcome.error_code, error_stage=outcome.error_stage,
                               error_http_status=outcome.error_http_status)
                if status != 'complete' and outcome.pending_meter is not None:
                    # An interrupted request can have been billed even if
                    # earlier summaries are the only receipts we retained.
                    seq, attempt = outcome.pending_meter
                    gap = dict(type='usage', event_id=f'unreported:{seq}:{attempt}',
                               raw={}, usage_missing=True)
                    self.team_usage_event(run, request, gap)
                    try:
                        self.economy.observe(run['id'], gap)
                    except (ValueError, sqlite3.Error, OverflowError):
                        run['economy_missing'] = True
                try:
                    self.economy.finish(run['id'],status,incomplete=run.get('economy_missing',False))
                except (ValueError, sqlite3.Error, OverflowError):
                    self.emit(run, {'type':'status','text':'尚未确认费用结算，原预留保留待核。'})
                run['status'] = status
            try:
                self.long_memory.sync(run['chat_id'])
            except Exception:
                self.emit(run, {'type':'status','text':'本轮已保存；跨会话索引暂未更新，下次启动或检索时会补建。'})
            self.last_seen = time.monotonic()
            self.auto_memory.wake()
        if run.get('journal'):
            import run_journal
            run_journal.discard(self.data_dir, run['id'])
        self.team_after_settle(run, request)
        if run.get('worker_job'):
            run['worker_job'].close()
        close = getattr(run.get('process'), 'close', None)
        if close is not None:
            close()

    def _record_source_health(self, request, outcome, status):
        """At most one health event per finished turn; never changes the reply or its status."""
        try:
            import providers, source_health
            provider, model = request.get('provider'), request.get('model')
            if not isinstance(provider, str) or not isinstance(model, str) or not provider or not model:
                return
            try:
                cli = providers.is_cli(providers.get_provider(provider))
            except ValueError:
                return
            event = source_health.event_from_run(status=status, requests=list(outcome.request_events),
                error_code=outcome.error_code, error_stage=outcome.error_stage,
                http_status=outcome.error_http_status, error_text=outcome.error or '', cli=cli)
            if event is not None:
                source_health.record(self.data_dir, provider, model, ok=event['ok'], origin='actual_use',
                                     kind=event.get('kind', ''), http_status=event.get('http_status'),
                                     error=event.get('error', ''))
        except Exception:
            pass

    def record_probe_health(self, provider, model, result):
        """A connection test outcome; unclassified failures (e.g. a rejected effort) are not marked."""
        try:
            import source_health
            if not isinstance(result, dict):
                return
            if result.get('ok') is True:
                source_health.record(self.data_dir, provider, model, ok=True, origin='probe')
                return
            text = str(result.get('error') or '')
            found = re.search(r'\bHTTP (\d{3})\b', text)
            status = int(found.group(1)) if found else None
            kind = source_health.classify(http_status=status, text=text)
            if kind:
                source_health.record(self.data_dir, provider, model, ok=False, origin='probe', kind=kind,
                                     http_status=status, error=text)
        except Exception:
            pass

    def adopt_runs(self):
        """Take over runs an earlier backend left running (handover restart) or behind (crash).

        Each pending turn with a journal is rebuilt from the journal; a live worker (same PID and
        creation time) keeps being followed, a finished one is settled from what it wrote.
        Returns the assistant message ids this backend now owns, for startup recovery to skip."""
        import run_journal
        adopted = []
        for manifest_path, manifest in run_journal.manifests(self.data_dir):
            run_id = manifest['run_id']
            try:
                with self.store._connection() as db:
                    row = db.execute("SELECT m.status, m.chat_id, c.project_id FROM messages m JOIN chats c ON c.id=m.chat_id "
                                     "WHERE m.id=? AND m.role='assistant'", (manifest['message_id'],)).fetchone()
            except sqlite3.Error:
                row = None
            if (row is None or row['status'] not in ('pending', 'streaming') or row['chat_id'] != manifest['chat_id']
                    or run_id in self.runs):
                run_journal.discard(self.data_dir, run_id)
                continue
            request = dict(manifest['request'])
            info = manifest.get('run') if isinstance(manifest.get('run'), dict) else {}
            process = run_journal.attach(manifest)
            alive = process.poll() is None
            journal = run_journal.paths(self.data_dir, run_id)[1]
            replay_until = manifest.get('handover_offset')
            if type(replay_until) is not int or replay_until < 0:
                # No handover record: pre-existing delegation requests are ambiguous. Replay
                # verifies their durable replies or explicitly fails them, never redispatches.
                replay_until = run_journal.size(journal)
            # Consume the previous host's boundary before this host can handle fresh
            # events. If this host then crashes, its successor must not reuse that old
            # boundary and redispatch operations already performed by this host.
            for key in ('handover_offset', 'handover_at', 'handover_pid'):
                manifest.pop(key, None)
            run_journal.write_manifest(manifest_path, manifest)
            mode = request.get('mode') or info.get('mode') or 'full'
            run = {'id': run_id, 'chat_id': manifest['chat_id'], 'message_id': manifest['message_id'],
                   'status': 'running', 'events': [], 'process': process, 'group': None, 'text': '', 'cancel': False,
                   'agent': mode != 'chat', 'tools': [],
                   'inputs': run_journal.restore_inputs(self.inbox_root / run_id, journal, manifest.get('inputs', [])),
                   'waiting': None, 'mode': mode,
                   'project_id': request.get('project_id') or row['project_id'],
                   'provider': request.get('provider') or info.get('provider'),
                   'adopted': True, 'replaying': True, 'journal': journal, 'manifest': manifest_path,
                   'pump_lock': threading.Lock()}
            if request.get('director_assist') is True:
                run['director_assist'] = True
            if info.get('director_owner'):
                run['director_owner'] = info['director_owner']
            if manifest.get('dev_copy'):
                run['adopted_dev_copy'] = True
            if os.name == 'nt' and alive and manifest.get('worker_job'):
                from worker_job import WorkerJob
                try:
                    run['worker_job'] = WorkerJob.adopt(run_id, manifest['worker_job'], process)
                except (OSError, ValueError, TypeError):
                    run['job_unavailable'] = True
            if request.get('team_context'):
                run.update(team_context=request['team_context'], team_id=request['team_context']['team_id'], team_request=request)
            try:
                (self.inbox_root / run_id).mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
            with self.lock:
                self.runs[run_id] = run
            if alive and request.get('team_context', {}).get('task_id'):
                restored = self.teams.restore_attempt(request['team_context'])
                if restored.get('cancel_required'):
                    threading.Thread(target=self.cancel, args=(run_id,), daemon=True).start()
            adopted.append(manifest['message_id'])
            threading.Thread(target=self._resume, args=(run, request, process, replay_until, alive),
                             daemon=True, name='adopt-' + run_id[:8]).start()
        run_journal.sweep(self.data_dir, keep=[run_id for run_id, run in self.runs.items() if run.get('adopted')])
        return adopted

    def _resume(self, run, request, process, replay_until, alive):
        outcome = RunOutcome()
        try:
            self.emit(run, {'type': 'status', 'text': '工作台后台已更新；本轮任务没有中断，已由新后台接管。' if alive
                            else '工作台后台重启期间本轮已经结束，正在按执行记录保存结果。'})
            self._pump(run, request, process, outcome, replay_until=replay_until)
            if run.get('handed_over'):
                return
            code = process.wait(timeout=10)
            if not run['cancel'] and outcome.final is None and not outcome.error:
                outcome.error = (f'执行器在返回结果前退出（退出码 {code}，后台重启后接管）。' if alive
                                 else '后台重启期间执行器已退出，没有取得完整结果；已保留执行记录中的内容。')
                self.emit(run, {'type': 'error', 'text': outcome.error, 'stage': 'worker_exit'})
        except Exception as exc:
            if not run['cancel']:
                detail = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
                outcome.error = '本机执行阶段失败：' + detail[:250]
                self.emit(run, {'type': 'error', 'text': outcome.error, 'stage': 'local_worker'})
        finally:
            if not run.get('handed_over'):
                if run.get('replaying'):
                    self._finish_replay(run)
                if run.get('adopted_dev_copy') and outcome.final is not None:
                    outcome.final += '\n\n（后台重启后接管：本轮的开发副本没有自动汇入，请到副本中核对改动。）'
                    run['text'] = (run.get('text') or '') + '\n\n（后台重启后接管：本轮的开发副本没有自动汇入，请到副本中核对改动。）'
                self._settle(run, request, outcome)

    def _handover_reason(self, run):
        """Why a running run cannot be left to the next backend ('' when it can)."""
        if run.get('settling') or run.get('cancel'):
            return '正在停止或结算'
        if run.get('team_id') or run.get('team_context'):
            return '项目组正在协作；结束或暂停并结算成员后再更新后台'
        if run.get('process') is None or not run.get('manifest') or run.get('pump_lock') is None:
            return '正在准备'
        if run.get('waiting_calls'):
            return '正在等子任务'
        if run.get('dev_copy') or run.get('dev_copy_plan') or run.get('adopted_dev_copy'):
            return '在开发副本中修改'
        return ''

    def _hand_over(self, run):
        """Leave a running worker to the next backend; only plain top-level runs qualify."""
        if run.get('handed_over'):
            return True
        if run.get('parent_run_id') or self._handover_reason(run):
            return False
        lock = run['pump_lock']
        if not lock.acquire(timeout=5):
            return False
        try:
            import run_journal
            with self.lock:
                if run['status'] != 'running' or run['cancel'] or self._handover_reason(run):
                    return False
                offset = run.get('journal_offset', 0)
                inputs = json.loads(json.dumps(run.get('inputs', []), ensure_ascii=False))
                # Snapshot, durable handoff and ownership change must be atomic
                # with respect to both /cancel and /run/input.
                manifest = run_journal.read_manifest(run['manifest'])
                if manifest is None:
                    return False
                manifest.update(handover_offset=offset, handover_at=time.time(), handover_pid=os.getpid(), inputs=inputs)
                run_journal.write_manifest(run['manifest'], manifest)
                run['handed_over'] = True
            return True
        except (OSError, ValueError):
            return False
        finally:
            lock.release()

    def handover_blockers(self):
        """What a restart for a code update would still interrupt (labels for the launcher)."""
        with self.lock:
            runs = [r for r in self.runs.values() if r['status'] == 'running' and not r.get('parent_run_id')]
        labels = []
        for run in runs:
            reason = self._handover_reason(run)
            if not reason:
                continue
            try:
                title = self.store.chat_header(run['chat_id']).get('title') or '对话'
            except (ValueError, KeyError, sqlite3.Error):
                title = '对话'
            labels.append('「' + title[:30] + '」（' + reason + '）')
        if self.terminals.busy():
            labels.append('CLI 原生终端')
        if self.handoffs.busy():
            labels.append('历史接续整理')
        import mcp_plugins
        if mcp_plugins.has_active_install(self.data_dir):
            labels.append('插件安装')
        return labels

    def kill_group(self, run):
        if run.get('worker_job'):
            run['worker_job'].terminate()
            return
        process = run.get('process')
        if process and process.poll() is None:
            if os.name == 'nt' and run.get('adopted'):
                # A missing or rejected job cannot prove descendant ownership.
                # The replacement host itself may be in that tree. Only the
                # worker handle was verified by PID and creation time.
                run['tree_unsettled'] = True
                process.kill()
                return
            # Only the process we started and its descendants; no image-name/system-wide kill.
            if os.name == 'nt':
                subprocess.run(['taskkill.exe', '/PID', str(process.pid), '/T', '/F'], timeout=10,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
            else:
                process.terminate()

    def cancel(self, run_id, *, defer_stop=False):
        with self.lock:
            run = self.runs.get(run_id)
            if not run:
                raise ValueError('该任务已结束或工作台已重启。')
            if run['status'] != 'running':
                return {'status': run['status']}
            if run.get('handed_over'):
                raise ValueError('任务已由新后台接管，请刷新后重试。')
            if run.get('stop_requested'):
                return {'status': 'cancelling'}
            run['stop_requested'] = True
            run['cancel'] = True
            children = [r['id'] for r in self.runs.values() if r.get('parent_run_id') == run_id and r['status'] == 'running']
        self.delegations.cancel_parent(run_id)
        if run.get('team_context') and not run['team_context'].get('task_id') and not run.get('team_budget_stop'):
            self.teams.call(run['team_context'], 'cancel', {})
        for child_id in children:
            if not self.runs[child_id]['cancel']:
                self.cancel(child_id, defer_stop=defer_stop)
        if defer_stop:
            # A team stop holds the launch lock. Do not spend one grace interval
            # per member under it or block the worker settlement threads.
            threading.Thread(target=self._stop_worker, args=(run,), daemon=True).start()
        else:
            self._stop_worker(run)
        return {'status': 'cancelling'}

    def _stop_worker(self, run):
        try:
            # Give the command owner a short chance to persist terminal receipts.
            # Network calls may wait indefinitely; the process-tree stop remains bounded.
            inbox = self.inbox_root / run['id']
            try:
                if inbox.is_dir():
                    (inbox / 'cancel').write_text('cancel', encoding='utf-8')
                    until = time.monotonic() + 1.5
                    while time.monotonic() < until and not (inbox / 'commands-settled').exists():
                        process = run.get('process')
                        if process is None or process.poll() is not None:
                            break
                        time.sleep(0.05)
            except OSError:
                pass  # A failed grace signal must never prevent the actual stop.
            self.kill_group(run)
        except (OSError, subprocess.SubprocessError):
            run['stop_requested'] = False
            self.emit(run, {'type': 'status', 'text': '取消信号未确认；请稍候，正在结束本次执行。'})

    def _run_input_blocks(self, run, attachment_ids):
        """Validated content blocks and metadata for attachments sent with a mid-run supplement."""
        import attachments
        import providers as registry
        if (not isinstance(attachment_ids, list) or any(not isinstance(item, str) for item in attachment_ids)
                or len(set(attachment_ids)) != len(attachment_ids)):
            raise ValueError('补充附件列表无效。')
        project_id = self.store.chat_header(run['chat_id'])['project_id']
        records = [self.store.get_attachment(identity) for identity in attachment_ids]
        if any(item['project_id'] != project_id for item in records):
            raise ValueError('附件不属于当前项目，请重新添加。')
        for item in records:
            attachments.checked_path(self.store, item)
        provider = run.get('provider')
        if not self._is_cli_source(provider) and not self.native_supplement_images:
            raise ValueError('当前 API 来源的运行中补充暂不能带附件；可等本轮结束后作为新消息发送。')
        if any(item['kind'] == 'image' for item in records):
            if self._is_cli_source(provider):
                import cli_registry
                if not cli_registry.capabilities(registry.get_provider(provider)).get('supports_images'):
                    raise ValueError('当前来源的工作台接入尚未实现图片传输（不代表模型不支持），补充未发送。')
            model = run.get('model') or self.store.chat_header(run['chat_id']).get('model', '')
            if not run.get('team_id') and 'text_only' in registry.model_metadata(model)['capabilities']:
                raise ValueError('所选模型不支持图片，补充未发送。')
        blocks = [block for item in records for block in attachments.load_blocks(item)]
        return blocks, [self.store._attachment_metadata(item) for item in records]

    # Native API runs: enabled once the worker/transport can carry supplement images.
    native_supplement_images = False

    def run_input(self, body):
        text = body.get('text', '')
        submission = body.get('submission_id')
        edit_id = body.get('edit_id')
        if submission is not None or edit_id is not None:
            if (body.get('input_id') is not None or
                    not all(isinstance(x, str) and re.fullmatch('[0-9a-f]{32}', x) for x in (submission, edit_id))):
                raise ValueError('补充提交编号无效。')
        keys = ('id', 'kind', 'text', 'send_now', 'delivery', 'question_id', 'attachments', 'selections',
                'custom', 'skipped', 'edit_id', 'receipt_seq')
        attachment_ids = body.get('attachment_ids') or []
        flush_id = body.get('input_id')
        send_now = body.get('send_now', None)
        if send_now is not None and not isinstance(send_now, bool):
            raise ValueError('send_now 必须是开关值。')
        flush = send_now is True and isinstance(flush_id, str) and bool(re.fullmatch(r'[0-9a-f]{32}', flush_id))
        if flush_id is not None and not flush:
            raise ValueError('待立即发送的补充编号无效。')
        structured = any(k in body for k in question_cards.ANSWER_KEYS)
        if structured and (not body.get('expected_waiting') or flush):
            raise ValueError('请核对当前提问后作答。')
        if not flush and (not isinstance(text, str) or len(text) > 20000 or '\x00' in text
                          or not (structured or text.strip() or attachment_ids)):
            raise ValueError('补充内容须为 1 到 20000 字的文本，或带有附件。')
        if flush and (text or attachment_ids):
            raise ValueError('立即发送已有补充时不能另加正文或附件。')
        from cli_context import memory_command
        if not flush and not structured and not body.get('expected_waiting') and text.strip() and memory_command(text):
            raise ValueError('请在 CLI 命令入口执行记忆命令。使用笔记开始新一轮需等当前任务结束。')
        with self.lock:
            run = self.runs.get(body.get('run_id'))
            if not run:
                raise ValueError('该任务已结束或工作台已重启。')
            if run.get('handed_over'):
                raise ValueError('任务已由新后台接管，请刷新后重试。')
            if submission:
                previous = next((i for i in run['inputs'] if i['id'] == submission), None)
                if previous:
                    if (previous.get('edit_id') != edit_id or previous['text'] != text.strip()
                            or previous.get('question_id') != body.get('expected_waiting')
                            or [a['id'] for a in previous.get('attachments', [])] != attachment_ids):
                        raise ValueError('此提交编号已用于其他补充。')
                    return {k: previous[k] for k in keys if k in previous and k != 'text'}
            if run['status'] != 'running' or run['cancel'] or run.get('input_closed'):
                raise ValueError('任务已结束或已进入最终提交；请作为新消息发送。')
            if run.get('replaying'):
                raise ValueError('正在恢复本轮进度，请稍后再发送。')
            # Optional compare-and-set used by remote clients: an old phone screen
            # must not answer a different question that appeared in the meantime.
            if 'expected_waiting' in body:
                expected = body['expected_waiting']
                if expected is not None and not isinstance(expected, str):
                    raise ValueError('提问编号无效。')
                if run['waiting'] != expected:
                    raise ValueError('提问状态已变化，请同步后再回答。')
            if run['waiting'] and send_now is not None:
                raise ValueError('请先回答当前提问，再发送补充。')
            if run['waiting'] and any(i.get('question_id') == run['waiting'] for i in run['inputs']):
                raise ValueError('此提问已提交回答，请等待模型处理。')
            detail = {}
            if run['waiting']:
                text, detail = question_cards.answer(question_cards.waiting_args(run), body)
            if self._is_cli_source(run.get('provider')) and not self._accepts_cli_input(run.get('provider')):
                raise ValueError('外部 CLI 暂不支持运行中补充；请等本轮结束后发送新消息，或先停止本轮。')
            import cli_registry
            import providers as registry
            caps = (cli_registry.capabilities(registry.get_provider(run.get('provider')))
                    if self._is_cli_source(run.get('provider')) else {})
            immediate = bool(caps.get('supports_send_now'))
            if send_now and not immediate:
                raise ValueError('当前来源不支持 Send now。')
            if send_now is None:
                # Supplements go to the model immediately wherever the CLI can do it; queuing is opt-in only.
                send_now = caps.get('default_send_now', immediate) and not run['waiting']
            if attachment_ids and run['waiting']:
                raise ValueError('回答提问时不能带附件；请先回答，再用补充发送附件。')
            inbox = self.inbox_root / run['id']
            if not inbox.is_dir():
                raise ValueError('本任务不支持执行中补充。')
            if flush:
                item = next((row for row in run['inputs'] if row['id'] == flush_id), None)
                if not item or item['consumed'] or item['kind'] != 'note' or item.get('send_now'):
                    raise ValueError('这条补充已送达或已请求立即发送，请同步后重试。')
                control = {'id': uuid.uuid4().hex, 'kind': 'flush', 'text': '', 'send_now': True, 'input_id': flush_id}
                import run_journal
                target = run_journal.next_input_path(inbox, suffix='-flush-' + control['id'])
                temporary = target.with_suffix('.tmp')
                temporary.write_text(json.dumps(control), encoding='utf-8')
                os.replace(temporary, target)
                item.update(send_now=True, delivery='immediate')
                self.emit(run, {'type': 'input', **{key: item[key] for key in ('id', 'kind', 'text', 'send_now', 'delivery')}})
                return {key: item[key] for key in ('id', 'kind', 'send_now', 'delivery')}
            if sum(not item['consumed'] for item in run['inputs']) >= 20:
                raise ValueError('待送达的补充过多，请等模型处理后再发。')
            blocks, metadata = self._run_input_blocks(run, attachment_ids) if attachment_ids else ([], [])
            item = {'id': uuid.uuid4().hex, 'kind': 'answer' if run['waiting'] else 'note', 'text': text.strip(), 'consumed': False, 'state': 'received',
                    'after_segment': run.get('last_process_seq', 0),
                    'send_now': bool(send_now), 'delivery': 'immediate' if send_now else 'queued'}
            if submission:
                item.update(id=submission, edit_id=edit_id)
            if metadata:
                item['attachments'] = metadata
            if run['waiting']:
                item['question_id'] = run['waiting']
                item.update(detail)
            import run_journal
            target = run_journal.next_input_path(inbox)
            temporary = target.with_suffix('.tmp')
            wire = {key: item[key] for key in keys if key in item}
            if blocks:
                wire['blocks'] = blocks
            temporary.write_text(json.dumps(wire, ensure_ascii=False), encoding='utf-8')
            os.replace(temporary, target)
            run['inputs'].append(item)
            if submission:
                # The inbox is already committed. Never report a rejected send on a draft error.
                try:
                    changes = self.store.reconcile_inputs(run['chat_id'], run['id'], [item])
                    if changes:
                        item['receipt_seq'] = changes[0]['seq']
                except (ValueError, TypeError, KeyError):
                    self.emit(run, {'type': 'status', 'text': '补充已提交，草稿同步将在结算时重试。'})
            self.emit(run, {'type': 'input', **{key: item[key] for key in keys if key in item}})
        return {key: item[key] for key in keys if key in item and key != 'text'}

    def _clear_inboxes(self, keep=()):
        # Transient per-run input queues; only this workbench's 32-hex run directories are removed.
        if self.inbox_root.is_dir():
            for entry in self.inbox_root.iterdir():
                if entry.is_dir() and re.fullmatch(r'[0-9a-f]{32}', entry.name) and entry.name not in keep:
                    shutil.rmtree(entry, ignore_errors=True)

    def busy(self):
        """Work that a shutdown would interrupt: model runs, background memory, plugin installs."""
        import mcp_plugins
        return (any(r['status'] == 'running' for r in list(self.runs.values())) or self.auto_memory.work_lock.locked()
                or self.handoffs.busy() or mcp_plugins.has_active_install(self.data_dir) or self.terminals.busy())

    def runtime_record(self):
        port = self.httpd.server_port if self.httpd else 0
        return {'app': RUNTIME_APP, 'pid': os.getpid(), 'version': VERSION, 'control': self.control,
                'url': 'http://127.0.0.1:' + str(port) + '/t/' + self.token + '/'}

    def attach_runtime_file(self, path):
        """Announce this server in a Fuuko runtime file (removed again on shutdown)."""
        if not isinstance(path, str) or not path or len(path) > 1024 or '\x00' in path:
            raise ValueError('运行信息文件路径无效。')
        target = Path(path)
        if not target.is_absolute() or target.suffix.lower() != '.json':
            raise ValueError('运行信息文件须为绝对路径的 .json 文件。')
        if target.exists():
            try:
                owner = json.loads(target.read_text(encoding='utf-8')).get('app')
            except (OSError, ValueError, AttributeError):
                owner = None
            if owner != RUNTIME_APP:
                raise ValueError('该位置已有其他程序的文件，未覆盖。')
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + '.' + uuid.uuid4().hex[:8] + '.tmp')
        temporary.write_text(json.dumps(self.runtime_record(), ensure_ascii=False), encoding='utf-8')
        os.replace(temporary, target)
        if str(target) not in self.runtime_files:
            self.runtime_files.append(str(target))
        return {'path': str(target), 'url_ready': True}

    def remove_runtime_files(self):
        for name in list(self.runtime_files):
            try:
                target = Path(name)
                if json.loads(target.read_text(encoding='utf-8')).get('pid') == os.getpid():
                    target.unlink()
            except (OSError, ValueError, AttributeError):
                pass
        self.runtime_files.clear()

    def prepare_successor(self):
        """A launcher inside a managed command cannot own a long-lived server.

        Start only this application's server for this data directory. It waits
        on a private pipe until the old listener and server lock are released.
        A failed spawn must leave the current backend running.
        """
        with self.lock:
            if self.successor is not None:
                return
            if os.name != 'nt' or not backend_stale() or self.handover_requested:
                raise ValueError('未确认需要重启的后台。')
            self.successor = subprocess.Popen(
                [sys.executable, str(ROOT / 'server.py'), '--data-dir', str(self.data_dir),
                 '--from-launcher', '--handover-stdin'], cwd=ROOT, stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)

    def shutdown(self, handover=False):
        """Stop this backend. With ``handover`` (a restart for a code update) plain running turns are
        left to their workers and the next backend adopts them; everything else is stopped."""
        with self.lock:
            self._team_shutting_down = True
        if handover:
            self.handover_requested = True
        handover = self.handover_requested
        self.remove_runtime_files()
        self.terminals.shutdown()
        self.codex_desktop.close()
        self.handoffs.stop()
        self.auto_memory.stop()
        import mcp_plugins
        mcp_plugins.shutdown(self.data_dir)
        for run in list(self.runs.values()):
            if run['status'] == 'running':
                if run.get('handed_over') or (handover and self._hand_over(run)):
                    continue
                try:
                    self.cancel(run['id'])
                except Exception:
                    pass
        if self.httpd:
            threading.Thread(target=self.httpd.shutdown, daemon=True).start()

    # Source and script references open in an editor for viewing.
    EDIT_INSTEAD = {'.bat', '.cmd', '.ps1', '.psm1', '.vbs', '.vbe', '.js', '.jse', '.mjs', '.cjs', '.wsf', '.wsh', '.reg',
                    '.py', '.pyw', '.sh', '.ts', '.json', '.xml', '.yml', '.yaml', '.toml', '.ini', '.cs', '.java', '.go', '.rs'}
    # A held-down Enter or Space on an "open" button in a reply repeats the click dozens of times a
    # second. Every repeat used to launch a process and a foreground watcher, which buried the
    # desktop in windows and stole the keystrokes the user was typing into the composer.
    OPEN_REPEAT_SECONDS = 1.0   # the same path+action again within this window is one click, not two
    def _open_guard(self, key):
        """Coalesce repeated clicks on the same path and action."""
        now = time.monotonic()
        with self._open_lock:
            last = self._open_recent.get(key)
            if last is not None and now - last < self.OPEN_REPEAT_SECONDS:
                return 'repeat'
            self._open_recent = {k: t for k, t in self._open_recent.items() if now - t < 60}
            self._open_recent[key] = now
        return ''

    @staticmethod
    def _editor():
        local = os.environ.get('LOCALAPPDATA', '')
        for candidate in (Path(local) / 'Programs' / 'Microsoft VS Code' / 'Code.exe',
                          Path(os.environ.get('ProgramFiles', r'C:\Program Files')) / 'Microsoft VS Code' / 'Code.exe'):
            if candidate.is_file():
                return str(candidate)
        return 'notepad.exe'

    @staticmethod
    def clean_reference(value):
        """Normalize reply paths, including /C:/ Markdown links, file URLs and line suffixes."""
        import re, urllib.parse
        value = value.strip().strip('`').strip('"\'')
        if value.startswith('<') and value.endswith('>'):
            value = value[1:-1].strip()
        if value.lower().startswith('file:'):
            parsed = urllib.parse.urlsplit(value)
            host = parsed.netloc
            if host and host.lower() != 'localhost' and not re.fullmatch(r'[A-Za-z]:', host):
                return '\\\\' + host + urllib.parse.unquote(parsed.path).replace('/', '\\')
            value = (host if re.fullmatch(r'[A-Za-z]:', host) else '') + urllib.parse.unquote(parsed.path)
            if parsed.fragment:
                value += '#' + parsed.fragment
        elif re.search(r'%[0-9A-Fa-f]{2}', value):
            value = urllib.parse.unquote(value)
        value = re.sub(r'^/(?=[A-Za-z]:[\\/])', '', value)
        value = re.sub(r'#L\d+(?:-L?\d+)?$', '', value)
        value = re.sub(r'(?<=[^:\\/]):\d+(?::\d+)?$', '', value)
        if value not in ('.', '..'):
            value = value.rstrip('.,;，。；：、')
        if not re.fullmatch(r'[A-Za-z]:', value):
            value = value.rstrip(':')
        mounted = re.fullmatch(r'/mnt/([a-zA-Z])/(.*)', value)
        if mounted:
            value = mounted[1].upper() + ':/' + mounted[2]
        return value

    def _reference_context(self, body, root):
        """Public paths and working directories from the selected message's own tool ledger."""
        chat_id, message_id = body.get('chat_id'), body.get('message_id')
        if not message_id:
            return [], [], ''
        if not isinstance(chat_id, str) or not isinstance(message_id, str):
            return [], [], ''
        with self.store._connection() as db:
            row = db.execute('''SELECT m.content,t.payload FROM messages m JOIN chats c ON c.id=m.chat_id
                LEFT JOIN message_tools t ON t.message_id=m.id
                WHERE m.id=? AND m.chat_id=? AND c.project_id=?''',
                (message_id, chat_id, body.get('project_id'))).fetchone()
            process = db.execute('''SELECT p.text FROM message_process p
                JOIN messages m ON m.id=p.message_id JOIN chats c ON c.id=m.chat_id
                WHERE p.message_id=? AND m.chat_id=? AND c.project_id=? AND p.kind='text'
                ORDER BY p.seq''', (message_id, chat_id, body.get('project_id'))).fetchall()
        if row is None:
            return [], [], ''
        try:
            tools = json.loads(row['payload']) if row['payload'] else []
        except (TypeError, ValueError, RecursionError):
            tools = []
        if not isinstance(tools, list):
            tools = []
        path_keys = {'path', 'file_path', 'filepath', 'absolute_path', 'absolutepath', 'targetfile', 'filename',
                     'saved', 'saved_path', 'savedpath', 'output_path', 'outputpath', 'paths',
                     'image_path', 'image_paths', 'relative_path', 'target_file', 'notebook_path',
                     'directory', 'directorypath', 'searchdirectory'}
        work_keys = {'cwd', 'workdir', 'working_directory'}
        directories, references = [], []
        def collect(value, paths, working):
            pending, visited = [value], set()
            while pending:
                current = pending.pop()
                if not isinstance(current, (dict, list)) or id(current) in visited:
                    continue
                visited.add(id(current))
                if isinstance(current, list):
                    pending.extend(current)
                    continue
                for key, item in current.items():
                    key = str(key).lower()
                    target = working if key in work_keys else paths if key in path_keys else None
                    if target is not None:
                        for entry in item if isinstance(item, list) else [item]:
                            if isinstance(entry, str) and entry and '\x00' not in entry:
                                target.append(entry)
                    if isinstance(item, (dict, list)):
                        pending.append(item)

        for tool in reversed(tools):
            if not isinstance(tool, dict):
                continue
            paths, working = [], []
            arguments = tool.get('arguments')
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except ValueError:
                    arguments = {}
            collect(arguments, paths, working)
            collect(tool.get('result'), paths, working)
            directories.extend(working)
            bases = None
            for value in paths:
                try:
                    value = self.clean_reference(value)
                except ValueError:
                    continue
                if not value:
                    continue
                path = Path(value)
                if path.is_absolute():
                    references.append(path)
                elif not path.drive:
                    if bases is None:
                        bases = self._hint_dirs(working, parents=False) or ([root] if root else [])
                    references.extend(base / path for base in bases)
        content = '\n'.join([row['content'] or '', *(segment['text'] for segment in process)])
        quoted = re.findall(r'`([^`\n]+)`|\]\(<([^>\n]+)>\)|\]\(([^)\n]+)\)', content)
        plain = re.findall(r'(?<![A-Za-z0-9:])(?:/?[A-Za-z]:[\\/]|file:/+|/mnt/[A-Za-z]/|\\\\)[^\s`<>"\'|*?，。；、！？）)\]】]+', content)
        for value in [next(part for part in match if part) for match in quoted] + plain:
            path = Path(self.clean_reference(value))
            if path.is_absolute():
                references.append(path)
        requested = body.get('path')
        requested = Path(self.clean_reference(requested)) if isinstance(requested, str) else None
        wanted = [part.lower() for part in requested.parts] if requested and not requested.is_absolute() else []
        existing = []
        for path in dict.fromkeys(references):
            if wanted and '..' not in wanted and [part.lower() for part in path.parts[-len(wanted):]] != wanted:
                continue
            try:
                path = path.resolve(strict=True)
            except (OSError, RuntimeError):
                continue
            if path not in existing:
                existing.append(path)
        working = [] if wanted and '..' not in wanted and existing else self._hint_dirs(directories, parents=False)
        return working, existing, content

    def _hint_dirs(self, hints, *, parents=True):
        """Resolve explicit directories and optionally their existing ancestors, nearest first."""
        if not isinstance(hints, list):
            return []
        levels = []
        for hint in hints:
            if not isinstance(hint, str) or not hint or '\x00' in hint:
                continue
            try:
                hint = self.clean_reference(hint)
            except ValueError:
                continue
            candidate = Path(hint)
            if not candidate.is_absolute():
                continue
            for probe in (candidate, candidate.parent):
                try:
                    found = probe.resolve(strict=True)
                    break
                except (OSError, RuntimeError):
                    found = None
            if found is None:
                continue
            if not found.is_dir():
                found = found.parent
            ancestors = [found, *found.parents] if parents else [found]
            for level, directory in enumerate(ancestors):
                if level == len(levels):
                    levels.append([])
                levels[level].append(directory)
        ordered = []
        for directory in (d for level in levels for d in level):
            if directory not in ordered:
                ordered.append(directory)
        return ordered

    def _search_project(self, root, rel):
        """Search project contents, following local links once per real directory."""
        want = [part.lower() for part in rel.parts]
        if not want:
            return [], True
        found, pending, visited = [], [root], set()
        complete = True
        while pending:
            directory = pending.pop()
            try:
                real = directory.resolve(strict=True)
                if real in visited:
                    continue
                visited.add(real)
                with os.scandir(directory) as entries:
                    for entry in entries:
                        full = Path(entry.path)
                        if entry.name.lower() == want[-1] and [part.lower() for part in full.parts[-len(want):]] == want:
                            try:
                                resolved = full.resolve(strict=True)
                                if resolved not in found:
                                    found.append(resolved)
                            except (OSError, RuntimeError):
                                complete = False
                        try:
                            if entry.is_dir(follow_symlinks=True):
                                pending.append(full)
                        except OSError:
                            complete = False
            except (OSError, RuntimeError):
                complete = False
        return found, complete

    def _resolve_relative(self, value, rel, root, hints, working=(), references=()):
        """Resolve saved references, working directories and explicit hints before an automatic search."""
        def joined(base):
            try:
                return (base / rel).resolve(strict=True)
            except (OSError, RuntimeError):
                return None
        def choose(matches):
            matches = list(dict.fromkeys(matches))
            if len(matches) > 1:
                raise ReferenceChoices(matches)
            return matches[0] if matches else None
        wanted = [part.lower() for part in rel.parts]
        if '..' not in rel.parts and wanted:
            found = choose([path for path in references if [part.lower() for part in path.parts[-len(wanted):]] == wanted])
            if found:
                return found
        found = choose([path for base in working if (path := joined(base)) is not None])
        if found:
            return found
        found = joined(root) if root else None
        if found:
            return found
        groups = ([base for base in hints if base != root and base.is_relative_to(root)],
                  [base for base in hints if not base.is_relative_to(root)]) if root else (hints,)
        for group in groups:
            found = choose([path for base in group if (path := joined(base)) is not None])
            if found:
                return found
        bases = list(dict.fromkeys([*working, *([root] if root else []), *hints]))
        if not root or not rel.parts or '..' in rel.parts:
            raise ValueError('已检查给出的目录 ' + '、'.join(map(str, bases)) + '，未找到文件 ' + value)
        matches, complete = self._search_project(root, rel)
        if len(matches) > 1:
            preferred = [m for m in matches if any(m.is_relative_to(d) for d in hints)]
            if len(preferred) != 1:
                raise ReferenceChoices(preferred or matches, incomplete=not complete)
            matches = preferred
        if matches and not complete:
            raise ReferenceChoices(matches, incomplete=True)
        if matches:
            return matches[0].resolve()
        if not complete:
            raise ValueError('已检查给出的目录及项目 ' + str(root) + ' 的部分内容，尚未定位文件 ' + value)
        raise ValueError('已检查给出的目录及项目 ' + str(root) + '，未找到文件 ' + value)

    def open_path(self, body):
        action = body.get('action', 'open')
        if action not in ('open', 'folder'):
            raise ValueError('打开方式无效。')
        attachment_path = None
        if body.get('attachment_id'):
            import attachments
            record = self.store.get_attachment(body['attachment_id'])
            attachment_path = attachments.checked_path(self.store, record)
        value = str(attachment_path) if attachment_path else body.get('path')
        if not isinstance(value, str) or not value or '\x00' in value:
            raise ValueError('请提供本机文件路径。')
        if 'question_id' in body:
            value = str(question_cards.resolve(self, body))
        else:
            value = self.clean_reference(value)
        if not value:
            raise ValueError('请提供本机文件路径。')
        project = next((p for p in self.store.projects() if p['id'] == body.get('project_id')), None)
        root = Path(project['path']).resolve() if project else None
        path = Path(value)
        if os.name == 'nt' and path.root and not path.drive and not value.startswith('\\'):
            path = Path(value.lstrip('/'))
        if not path.is_absolute() and not (os.name == 'nt' and path.drive):
            try:
                working, references, _ = self._reference_context(body, root)
            except (ValueError, TypeError, RecursionError, sqlite3.Error):
                working, references = [], []
            hints = self._hint_dirs(body.get('hints'))
            if root is None and not working and not hints:
                raise ValueError('相对路径需要项目目录或文件所在目录。')
            try:
                path = self._resolve_relative(value, path, root, hints, working, references)
            except ReferenceChoices as choices:
                return {'ok': False, 'action': 'select', 'path': value, 'requested_action': action,
                        'incomplete': choices.incomplete,
                        'candidates': [{'path': str(candidate), 'label': str(candidate.relative_to(root)) if root and candidate.is_relative_to(root) else str(candidate),
                                        'kind': 'directory' if candidate.is_dir() else 'file'} for candidate in choices.paths]}
        else:
            try:
                path = path.resolve(strict=True)
            except (OSError, RuntimeError):
                raise ValueError('文件或目录不存在：' + value) from None
        if body.get('resolve_only') is True:
            return {'ok': True, 'path': str(path), 'kind': 'directory' if path.is_dir() else 'file', 'action': 'resolve'}
        suffix = path.suffix.lower()
        # Coalesce duplicate clicks only once the requested path is valid.
        guard = self._open_guard((str(path), action))
        if guard == 'repeat':
            return {'ok': True, 'path': str(path), 'action': action, 'skipped': 'repeat'}
        if action == 'folder':
            args = ['explorer.exe', str(path)] if path.is_dir() else ['explorer.exe', '/select,', str(path)]
            state = foreground.prepare()
            subprocess.Popen(args, creationflags=NO_WINDOW)
            foreground.raise_later(state, foreground.names_for(path, 'folder'))
            return {'ok': True, 'path': str(path), 'action': 'folder'}
        if path.is_file() and (suffix in self.EDIT_INSTEAD or ('question_id' in body and suffix in {'.html', '.htm', '.svg', '.css'})):
            state = foreground.prepare()
            subprocess.Popen([self._editor(), str(path)], creationflags=NO_WINDOW)
            foreground.raise_later(state, foreground.names_for(path, 'open'))
            return {'ok': True, 'path': str(path), 'action': 'editor'}
        state = foreground.prepare()
        try:
            os.startfile(str(path))
        except OSError as error:
            if getattr(error, 'winerror', None) != 1155:
                with self._open_lock:
                    self._open_recent.pop((str(path), action), None)
                raise
            try:
                subprocess.Popen(['rundll32.exe', 'shell32.dll,OpenAs_RunDLL', str(path)], creationflags=NO_WINDOW)
            except OSError:
                with self._open_lock:
                    self._open_recent.pop((str(path), action), None)
                raise
        foreground.raise_later(state, foreground.names_for(path, 'open'))
        return {'ok': True, 'path': str(path), 'action': 'open'}

    _thumbnail_slots = threading.BoundedSemaphore(2)

    def _thumbnail_path(self, body):
        """Automatic previews only inspect an explicit, ordinary local file. No search or shell."""
        import stat
        raw = body.get('path')
        if not isinstance(raw, str) or not raw or len(raw) > 4096:
            return None
        value = str(question_cards.resolve(self, body)) if 'question_id' in body else self.clean_reference(raw)
        if not value or value.replace('\\', '/').startswith('//') or '\x00' in value:
            return None
        if re.match(r'^[a-zA-Z][a-zA-Z0-9+.-]+:', value):
            return None  # file URLs have been normalized, keep drive letters
        path = Path(value)
        if not path.is_absolute():
            if path.drive or path.root or '..' in path.parts:
                return None
            project = next((p for p in self.store.projects() if p['id'] == body.get('project_id')), None)
            if project is None:
                return None
            path = Path(project['path']) / path
        if not path.is_absolute() or '..' in path.parts or path.suffix.lower() not in {
                '.png', '.jpg', '.jpeg', '.jfif', '.gif', '.webp', '.bmp', '.tif', '.tiff', '.avif', '.ico'}:
            return None
        if os.name == 'nt':
            import ctypes
            if not re.fullmatch(r'[a-zA-Z]:', path.drive) or ctypes.windll.kernel32.GetDriveTypeW(path.anchor) != 3:
                return None  # fixed local drives only, never UNC, device paths or mapped network shares
            if any(':' in part or part.endswith((' ', '.')) or
                   re.match(r'^(?:con|aux|nul|prn|com[0-9¹²³]|lpt[0-9¹²³]) *(?:\.|$)', part, re.I)
                   for part in path.parts[1:]):
                return None
        # Check each component before accessing any descendants, including cloud placeholders.
        for part in [*reversed(path.parents), path]:
            info = part.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x1400:
                return None  # FILE_ATTRIBUTE_REPARSE_POINT or FILE_ATTRIBUTE_OFFLINE
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 32 * 1024 * 1024:
            return None
        return path

    def resource_thumbnail(self, body):
        """An optional first-frame raster preview. Never fall back to serving the original."""
        import io
        with self._thumbnail_slots:
            try:
                path = self._thumbnail_path(body)
                if path is None:
                    return None
                from PIL import Image, ImageOps
                formats = ('PNG', 'JPEG', 'GIF', 'WEBP', 'BMP', 'TIFF', 'ICO', 'AVIF')
                with path.open('rb') as stream, Image.open(stream, formats=formats) as image:
                    if max(image.size) > 16384 or image.width * image.height > 24_000_000:
                        return None
                    image.thumbnail((224, 224), Image.Resampling.LANCZOS)
                    thumb = ImageOps.exif_transpose(image).convert('RGBA')
                    thumb.info.clear()  # discard EXIF, location, text chunks and colour profile
                    out = io.BytesIO()
                    thumb.save(out, format='PNG')
                    return out.getvalue()
            except Exception:
                # Missing optional decoder, unsupported/corrupt data or a file disappearing
                # while a tool edits it: retain the click-to-open link and icon.
                return None

    def resource_image(self, body):
        """Read a local image using its actual format; the browser handles image decoding."""
        result = self.open_path({**body, 'resolve_only': True})
        if not result.get('ok'):
            raise ValueError('图片有多个匹配位置，请先选择完整路径。')
        path = Path(result['path'])
        if not path.is_file():
            raise ValueError('请选择图片文件。')
        if 'question_id' in body and (path.suffix.lower() not in question_cards.IMAGES or path.stat().st_size > 32 * 1024 * 1024):
            raise ValueError('仅支持预览不超过 32 MiB 的图片。')
        with path.open('rb') as stream:
            raw = stream.read()
        signatures = ((b'\x89PNG\r\n\x1a\n', 'image/png'), (b'\xff\xd8\xff', 'image/jpeg'),
                      (b'GIF87a', 'image/gif'), (b'GIF89a', 'image/gif'), (b'BM', 'image/bmp'),
                      (b'\x00\x00\x01\x00', 'image/x-icon'), (b'\x00\x00\x02\x00', 'image/x-icon'),
                      (b'II*\x00', 'image/tiff'), (b'MM\x00*', 'image/tiff'),
                      (b'\xff\x0a', 'image/jxl'), (b'\x00\x00\x00\x0cJXL \r\n\x87\n', 'image/jxl'))
        for signature, mime in signatures:
            if raw.startswith(signature):
                return raw, mime
        if raw[:4] == b'RIFF' and raw[8:12] == b'WEBP':
            return raw, 'image/webp'
        if raw[4:8] == b'ftyp':
            size = int.from_bytes(raw[:4], 'big')
            brands = [raw[8:12], *(raw[index:index + 4] for index in range(16, min(size, len(raw)), 4))]
            if any(brand in (b'avif', b'avis') for brand in brands):
                return raw, 'image/avif'
            if any(brand in (b'heic', b'heix', b'hevc', b'hevx') for brand in brands):
                return raw, 'image/heic'
            if any(brand in (b'mif1', b'msf1') for brand in brands):
                return raw, 'image/heif'
        if raw.lstrip().startswith((b'<', b'\xef\xbb\xbf', b'\xff\xfe', b'\xfe\xff')):
            import io
            import xml.etree.ElementTree as ET
            try:
                first = next(ET.iterparse(io.BytesIO(raw), events=('start',)), None)
                if first is not None and first[1].tag.rsplit('}', 1)[-1] == 'svg':
                    return raw, 'image/svg+xml'
            except ET.ParseError:
                pass
        raise ValueError('文件内容未识别为图片，可使用打开文件查看。')

    def pick(self, kind):
        if kind not in ('file', 'folder'):
            raise ValueError('选择器类型无效。')
        picker = ROOT / 'desktop' / 'bin' / 'ModelWorkbench.Picker.exe'
        if not picker.is_file():
            raise ValueError('文件选择组件缺失，请检查 desktop/bin/ModelWorkbench.Picker.exe。')
        # One picker at a time: each call blocks a request thread for up to five minutes, so repeated
        # clicks would stack modal windows on top of each other.
        if not self._picker_lock.acquire(False):
            raise ValueError('已经有一个文件选择窗口开着，请先用它选好或把它关掉。')
        try:
            result = subprocess.run([str(picker), kind], capture_output=True, encoding='utf-8', errors='replace',
                                    timeout=300, creationflags=NO_WINDOW)
        finally:
            self._picker_lock.release()
        if result.returncode:
            raise ValueError('文件选择器未完成（退出码 ' + str(result.returncode) + '）。可直接粘贴目录路径。')
        path = result.stdout.strip().lstrip('\ufeff')
        if path and Path(path).is_absolute() and Path(path).exists():
            path = str(Path(path).resolve())
            self.allowed_files.add(path)
            return {'path': path}
        return {'path': ''}


class Handler(BaseHTTPRequestHandler):
    server_version = 'ModelWorkbench'
    REJECT_DRAIN_BYTES = 64 * 1024
    REJECT_DRAIN_SECONDS = .25
    REJECT_DRAIN_READ_SECONDS = .05

    def log_message(self, *args):
        pass

    @property
    def app(self):
        return self.server.app

    def respond(self, code, data, content_type='application/json; charset=utf-8'):
        raw = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(raw)))
        if code >= 400:
            self.close_connection = True
            self.send_header('Connection', 'close')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        if urlsplit(self.path).path == '/cli-terminal.html':
            # xterm generates font metrics and terminal colours inside this dedicated local frame.
            policy = "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self'; frame-src http://127.0.0.1:*; base-uri 'none'; frame-ancestors 'self'"
        else:
            policy = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; media-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors " + FRAME_ANCESTORS
        self.send_header('Content-Security-Policy', policy)
        self.end_headers()
        try:
            self.wfile.write(raw)
            self.wfile.flush()
        except OSError:
            pass
        finally:
            if code >= 400:
                self._discard_rejected_body()

    def _body_length(self):
        # Do not guess framing: repeated CL (even equal), CL lists and all TE
        # are unsupported. Authentication still runs before body validation.
        lengths = self.headers.get_all('Content-Length', [])
        if self.headers.get_all('Transfer-Encoding') or len(lengths) > 1:
            raise ValueError('请求体长度格式无效。')
        if not lengths:
            return 0
        if not re.fullmatch(r'[0-9]+', lengths[0].strip()):
            raise ValueError('请求体长度格式无效。')
        return int(lengths[0])

    def _read_body(self, length):
        raw = self.rfile.read(length)
        self._body_read = getattr(self, '_body_read', 0) + len(raw)
        return raw

    def _discard_rejected_body(self):
        """Flush the error before a bounded drain; unread bytes can reset TCP on Windows."""
        if self.command != 'POST':
            return
        try:
            remaining = self._body_length() - getattr(self, '_body_read', 0)
        except ValueError:
            return  # Ambiguous framing must never drive a body read.
        remaining = min(max(0, remaining), self.REJECT_DRAIN_BYTES)
        if not remaining:
            return
        deadline = time.monotonic() + self.REJECT_DRAIN_SECONDS
        previous_timeout = self.connection.gettimeout()
        try:
            while remaining:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self.connection.settimeout(min(left, self.REJECT_DRAIN_READ_SECONDS))
                # read1 performs at most one raw read, so a slow peer cannot
                # keep a read(length) alive beyond the total deadline.
                chunk = self.rfile.read1(min(remaining, 8192))
                if not chunk:
                    break
                remaining -= len(chunk)
                self._body_read = getattr(self, '_body_read', 0) + len(chunk)
        except OSError:
            pass
        finally:
            self.connection.settimeout(previous_timeout)

    def authenticate(self, api=True):
        origin = 'http://127.0.0.1:' + str(self.server.server_port)
        if self.headers.get('Host') != urlsplit(origin).netloc:
            self.respond(403, {'error': '本机访问地址无效。'})
            return False
        if self.headers.get('Origin') not in (None, origin):
            self.respond(403, {'error': '仅允许工作台本机页面访问。'})
            return False
        if api and not secrets.compare_digest(self.headers.get('X-Workbench-Token', ''), self.app.token):
            self.respond(401, {'error': '工作台连接已失效，请双击快捷方式重新打开。'})
            return False
        if api:
            self.app.last_seen = time.monotonic()
        return True

    def tokened(self, method):
        """Fuuko entry under /t/<token>/: the page, plus wbkit /api/health and /api/shutdown (X-WB-Control, no Origin)."""
        parts = urlsplit(self.path).path.split('/', 3)
        if len(parts) < 4 or not secrets.compare_digest(parts[2].encode(), self.app.token.encode()):
            return self.respond(404, {'error': '页面不存在。'})
        if self.headers.get('Host') != '127.0.0.1:' + str(self.server.server_port):
            return self.respond(403, {'error': '本机访问地址无效。'})
        rest = parts[3]
        if method == 'GET' and rest == '':
            return self.respond(200, (ROOT / 'static' / 'index.html').read_bytes(), 'text/html; charset=utf-8')
        if method == 'GET' and rest == 'api/health':
            return self.respond(200, {'ok': True, 'app': RUNTIME_APP, 'pid': os.getpid(), 'version': VERSION})
        if method == 'POST' and rest == 'api/shutdown':
            if self.headers.get('Origin') is not None or not secrets.compare_digest(
                    self.headers.get('X-WB-Control', '').encode(), self.app.control.encode()):
                return self.respond(403, {'error': '关闭请求未通过校验。'})
            try:
                length = int(self.headers.get('Content-Length', '0'))
            except ValueError:
                return self.respond(400, {'error': '请求大小无效。'})
            if not 0 <= length <= 4096:
                return self.respond(413, {'error': '请求大小无效。'})
            self.rfile.read(length)
            if self.app.busy():
                # Fuuko shows this and leaves the service running; the manifest does not allow forcing.
                return self.respond(409, {'error': '模型工作台有任务正在运行，结束或停止后再关闭。', 'busy': True})
            self.respond(200, {'ok': True, 'app': RUNTIME_APP, 'pid': os.getpid()})
            self.app.shutdown()
            return None
        return self.respond(404, {'error': '页面不存在。'})

    def _advise_director(self, run, data):
        """Annotate a completed return only to its active director, outside member content."""
        owner = run.get('director_owner')
        if owner and data['status'] == 'complete' and not run.get('replaying'):
            parent = auxiliary_chats.active_parent(self.app, self.headers.get(auxiliary_chats.HEADER))
            if parent and parent[1] == owner:
                import team_director
                data.update(review_hint=team_director.REVIEW_HINT, chat_id=run['chat_id'], message_id=run['message_id'])

    def do_GET(self):
        route = urlsplit(self.path)
        if route.path.startswith('/t/'):
            return self.tokened('GET')
        if not route.path.startswith('/api/'):
            if not self.authenticate(False):
                return
            files = {'/': 'index.html', '/index.html': 'index.html', '/app.js': 'app.js', '/attachments.js': 'attachments.js',
                     '/sidebar.js': 'sidebar.js', '/sidebar.css': 'sidebar.css', '/interactions.css': 'interactions.css',
                     '/cli-receipts.js': 'cli-receipts.js', '/codex_desktop.js': 'codex_desktop.js',
                     '/economy.js': 'economy.js', '/economy.css': 'economy.css',
                     '/project_team.js': 'project_team.js', '/project_team.css': 'project_team.css',
                     '/settings.css': 'settings.css', '/themes.js': 'themes.js', '/themes.css': 'themes.css',
                     '/pet_renderer.js': 'pet_renderer.js', '/theme_pets.js': 'theme_pets.js',
                     '/pet_expressions.js': 'pet_expressions.js',
                     '/cli-terminal.html': 'cli-terminal.html', '/cli-terminal.js': 'cli-terminal.js',
                     '/vendor/xterm/xterm.js': 'vendor/xterm/xterm.js', '/vendor/xterm/addon-fit.js': 'vendor/xterm/addon-fit.js',
                     '/vendor/xterm/xterm.css': 'vendor/xterm/xterm.css',
                     '/handoff.js': 'handoff.js', '/memory_lifecycle.js': 'memory_lifecycle.js',
                     '/organization.js': 'organization.js', '/organization.css': 'organization.css', '/work_map.js': 'work_map.js', '/work_map.css': 'work_map.css', '/shell.js': 'shell.js', '/shell.css': 'shell.css', '/ui-reset.css': 'ui-reset.css', '/cli.css': 'cli.css',
                     '/style.css': 'style.css', '/logo.png': 'logo.png'}
            if route.path == '/layout.css':
                # Saved widths as CSS variables; a render-blocking stylesheet, so the first paint is already right.
                import ui_layout
                return self.respond(200, ui_layout.stylesheet(self.app.data_dir).encode('utf-8'), 'text/css; charset=utf-8')
            # Vendored KaTeX (math rendering): fixed names only, no traversal.
            vendor = re.fullmatch(r'/vendor/katex/(katex\.min\.(?:js|css)|fonts/KaTeX_[A-Za-z0-9_-]+\.woff2)', route.path)
            if route.path not in files and not (vendor and (ROOT / 'static' / 'vendor' / 'katex' / vendor.group(1)).is_file()):
                return self.respond(404, {'error': '页面不存在。'})
            path = ROOT / 'static' / (files[route.path] if route.path in files else 'vendor/katex/' + vendor.group(1))
            mime = mimetypes.guess_type(path.name)[0] or 'text/plain'
            body = path.read_bytes()
            # Binary assets (logo, fonts) must not carry a text charset.
            return self.respond(200, body, mime if mime.startswith(('image/', 'font/')) else mime + '; charset=utf-8')
        if not self.authenticate():
            return
        q = {k: v[-1] for k, v in parse_qs(route.query).items()}
        try:
            import transport
            if route.path in ('/api/work-items', '/api/work-item', '/api/work-item/for-chat', '/api/work-items/unclassified', '/api/organization'):
                from organization_store import http_get
                data = http_get(self.app, route.path, route.query)
            elif route.path in ('/api/work-graph', '/api/work-graph/unfiled', '/api/work-node/history', '/api/work-node', '/api/work-node/for-chat', '/api/work-graph/removed'):
                import work_graph
                data = work_graph.http_get(self.app, route.path, route.query)
            elif route.path in ('/api/work-tree', '/api/work-inbox', '/api/work-goal'):
                import work_tree
                data = work_tree.http_get(self.app, route.path, route.query)
            elif route.path == '/api/attachment':
                import attachments
                record = self.app.store.get_attachment(q.get('id'))
                path = attachments.checked_path(self.app.store, record)
                mime = record['mime'] if record['kind'] == 'image' else 'application/octet-stream'
                return self.respond(200, path.read_bytes(), mime)
            elif route.path == '/api/question/file':
                data = {'path': str(question_cards.resolve(self.app, q))}
            elif route.path == '/api/resource-thumbnail':
                raw = self.app.resource_thumbnail(q)
                return self.respond(200 if raw else 204, raw or b'', 'image/png')
            elif route.path == '/api/resource':
                raw, mime = self.app.resource_image(q)
                return self.respond(200, raw, mime)
            elif route.path == '/api/bootstrap':
                import laozhang_usage
                sources = transport.providers()
                import default_model
                with self.app.lock:
                    default = default_model.effective(self.app.data_dir, sources)
                    preferences = default_model.preferences(self.app.data_dir)
                data = {'version': VERSION, 'providers': sources, 'projects': self.app.store.projects(), 'data_path': str(self.app.data_dir),
                        'project_path_edit': True,
                        'sidebar_features': True,
                        'codex_desktop': self.app.codex_desktop.available(),
                        'default_provider': default['provider'], 'default_model': default['model'],
                        'default_model_source': default['source'],
                        'default_mode': 'full', 'executor': 'native', 'run_preferences': preferences}
                if laozhang_usage.revision(self.app.data_dir) is not None:
                    data['laozhang_threshold_images'] = laozhang_usage.threshold(self.app.data_dir)
            elif route.path == '/api/effort':
                # Reasoning control for an exact source/model; reads settings and probe records only.
                data = self.app.effort_capability(q.get('provider'), q.get('model'))
            elif route.path == '/api/model-frequencies':
                data = {'entries': self.app.store.model_frequencies()}
            elif route.path == '/api/source-health':
                # Latest probe/actual-use outcome per source and model; a newer success clears a problem.
                import source_health
                data = {'health': source_health.summary(self.app.data_dir)}
            elif route.path == '/api/context-windows':
                # Window MW applies per source/model: documented, declared, or the long-context assumption.
                import providers as registry
                data = {'assumed_tokens': registry.ASSUMED_CONTEXT_WINDOW_TOKENS,
                        'providers': registry.context_windows()}
            elif route.path == '/api/ui-layout':
                import ui_layout
                data = {'layout': ui_layout.load(self.app.data_dir)}
            elif route.path == '/api/drafts':
                data = self.app.store.drafts(with_receipts=True)
            elif route.path == '/api/theme':
                import win_theme
                import ui_theme
                data = win_theme.current()
                data['preference'] = ui_theme.load(self.app.data_dir)
            elif route.path == '/api/theme/catalog':
                import ui_theme
                data = ({'profile': ui_theme.profile(self.app.data_dir, q['id'])} if 'id' in q
                        else {'items': ui_theme.catalog(self.app.data_dir)})
            elif route.path == '/api/theme/pets':
                import ui_pets
                if 'id' in q:
                    import pet_expressions
                    data = {'pet': ui_pets.get(self.app.data_dir, q['id'])}
                    try:
                        data['expressions'] = pet_expressions.catalog(self.app.data_dir, q['id'])
                    except ValueError:
                        # A missing or damaged optional collection must not disable a saved character.
                        data.update(expressions=[], expressionWarning='表情包索引异常，仍可使用基础动作。')
                else:
                    data = ui_pets.catalog(self.app.data_dir)
            elif route.path == '/api/theme/pets/expression':
                import ui_pets
                import pet_expressions
                key = q.get('id')
                if key not in {item['id'] for item in ui_pets.catalog(self.app.data_dir)['items']}:
                    raise ValueError('请先选择角色库中的角色。')
                data = {'expression': pet_expressions.get(self.app.data_dir, key, q.get('expression'))}
            elif route.path == '/api/ping':
                busy = self.app.busy()
                data = {'ok': True, 'version': VERSION, 'pid': os.getpid(), 'instance_id': self.app.instance_id,
                        'stale': backend_stale(), 'busy': busy,
                        # A restart for a code update keeps running turns (handover); these would still stop.
                        'handover': True, 'host_restart': os.name == 'nt',
                        'handover_blocked': self.app.handover_blockers() if busy else []}
            elif route.path == '/api/plugins':
                import selection_feature
                data = selection_feature.catalog(self.app.data_dir)
            elif route.path == '/api/tool-services':
                from ai_platform.tools.services import ToolServiceStore
                data = ToolServiceStore(local_settings.tool_services_dir(self.app.data_dir)).public_status()
            elif route.path == '/api/bilibili-auth':
                import bilibili_auth
                data = bilibili_auth.public_status(self.app.data_dir)
            elif route.path == '/api/quota':
                # Cached last results only; probing upstream happens on an explicit refresh.
                import quota
                quota.configure(self.app.data_dir)
                data = quota.cached()
            elif route.path == '/api/extensions':
                import mcp_plugins
                data=mcp_plugins.catalog(self.app.data_dir,q.get('q',''))
            elif route.path == '/api/extensions/job':
                import mcp_plugins
                data={'job':mcp_plugins.install_status(self.app.data_dir,q.get('id'))}
            elif route.path == '/api/memory/status':
                data=self.app.auto_memory.status()
            elif route.path == '/api/handoff':
                binding = {key: q.get(key) for key in ('chat_id','provider','model')}
                self.app.handoffs._binding(binding)
                from auto_handoff import get_settings
                data = {'items': self.app.handoff_store.list(**binding), 'jobs': self.app.handoffs.list(binding),
                        'settings': get_settings(self.app.data_dir)}
            elif route.path == '/api/handoff/item':
                binding = {key: q.get(key) for key in ('chat_id','provider','model')}
                self.app.handoffs._binding(binding)
                data = {'item': self.app.handoff_store.get(q.get('id'), **binding)}
            elif route.path == '/api/handoff/job':
                binding = {key: q.get(key) for key in ('chat_id','provider','model')}
                self.app.handoffs._binding(binding)
                data = {'job': self.app.handoffs.status(binding, q.get('id'))}
            elif route.path == '/api/long-memory/revisions':
                data={'revisions':self.app.long_memory.note_history(q.get('project_id'),q.get('provider'),q.get('model'),q.get('id'))}
            elif route.path == '/api/long-memory':
                self.app.long_memory.sync()
                if q.get('archived','false') not in ('true','false'):raise ValueError('归档筛选无效。')
                data = self.app.long_memory.search(q.get('project_id'),q.get('provider'),q.get('model'),q.get('q',''),int(q.get('limit','20')),archived=q.get('archived')=='true',status=q.get('status','active'))
            elif route.path == '/api/long-memory/item':
                data = {'item':self.app.long_memory.get(q.get('project_id'),q.get('provider'),q.get('model'),q.get('id'))}
            elif route.path == '/api/codex/threads':
                data = self.app.codex_desktop.threads(q)
            elif route.path == '/api/codex/thread':
                data = self.app.codex_desktop.thread(q)
            elif route.path == '/api/chats/recent':
                if q.get('archived', 'false') not in ('true', 'false'):
                    raise ValueError('归档筛选无效。')
                data = self.app.store.recent_chats(limit=int(q.get('limit', '10')),
                    offset=int(q.get('offset', '0')), archived=q.get('archived') == 'true',
                    query=q.get('q', ''), **({'project_id': q['project_id']} if 'project_id' in q else {}))
            elif route.path == '/api/runs/signals':
                ids = list(dict.fromkeys(q.get('ids','').split(',')))
                if not 1 <= len(ids) <= 64 or any(not re.fullmatch('[a-f0-9]{32}',i) for i in ids):
                    raise ValueError('请提供 1 至 64 个有效的运行号。')
                with self.app.lock:
                    rows = []
                    for identity in ids:
                        run = self.app.runs.get(identity) or {}
                        waiting = bool(run.get('waiting') and not run.get('replaying'))
                        rows.append(dict(run_id=identity,chat_id=run.get('chat_id'),message_id=run.get('message_id'),
                            status='waiting' if waiting else run.get('status','unavailable')))
                        self._advise_director(run, rows[-1])
                    data = {'runs':rows}
            elif route.path == '/api/runs/active':
                # Sidebar / phone "running" group and phone notifications: top-level human chats with a live run
                # (any window). A sub-agent's chats and 辅助工作 (tests, probes a model started) stay out of it.
                with self.app.lock:
                    live = [(r['chat_id'], r['id'], bool(r.get('waiting') and not r.get('replaying')))
                            for r in self.app.runs.values() if r['status'] == 'running']
                headers = {c['id']: c for c in self.app.store.chat_headers([c for c, _, _ in live])}
                auxiliary = {p['id'] for p in self.app.store.projects() if p.get('kind') == 'auxiliary'}
                data = {'runs': [dict(headers[c], run_id=i, waiting=w) for c, i, w in live if c in headers
                                 and headers[c].get('origin', 'human') != 'delegation' and headers[c].get('project_id') not in auxiliary]}
                if q.get('sidebar') == '1':
                    data['sidebar'] = self.app.store.sidebar()
            elif route.path == '/api/chats':
                # Delegated child chats live inside their parent conversation, not the sidebar.
                agents = q.get('subagents') == '1'
                data = {'chats': [c for c in self.app.store.chats(q.get('project_id'))
                                  if c.get('origin','human') != 'delegation' and bool(c.get('subagent')) == agents]}
            elif route.path == '/api/delegations':
                data = {'delegations': self.app.delegations.list_for_chat(q.get('chat_id'))}
            elif route.path == '/api/auxiliary-index':
                data = {'rows': auxiliary_chats.index(self.app, q.get('project_id'))}
            elif route.path == '/api/auxiliary-chats':
                data = {'rows': auxiliary_chats.list_for_chat(self.app.store, q.get('chat_id'))}
            elif route.path == '/api/team/economy':
                import economy
                data = economy.http(self.app, q)
            elif route.path == '/api/team/director':
                import team_director
                team_director.prepare_members(self.app)
                data = team_director.template(self.app, q.get('chat_id', ''), provider=q.get('provider'),
                                              model=q.get('model'))
            elif route.path in ('/api/team', '/api/team/settings', '/api/team/routes', '/api/team/presets', '/api/team/scores'):
                data = self.app.team_http_get(route.path, q)
            elif route.path == '/api/chat/links':
                data = {'links': self.app.store.chat_links(q.get('chat_id')),
                        'linked_from': self.app.store.linked_from(q.get('chat_id'))}
            elif route.path == '/api/chat' and q.get('view') == 'header':
                data = {'chat': self.app.store.chat_header(q.get('id'))}
                data['chat']['team'] = self.app.teams.get_for_chat(q.get('id'))
                data['chat'].update(self.app.team_choice(q.get('id')))
            elif route.path == '/api/chat':
                data = {'chat': self.app.store.get_chat(q.get('id'))}
                data['chat']['delegations'] = self.app.delegations.list_for_chat(q.get('id'))
                data['chat']['parent_delegation'] = self.app.delegations.parent_for_chat(q.get('id'))
                data['chat']['team'] = self.app.teams.get_for_chat(q.get('id'))
                data['chat'].update(self.app.team_choice(q.get('id')))
                with self.app.lock:
                    data['active_run_id'] = next((r['id'] for r in self.app.runs.values() if r['chat_id'] == q.get('id') and r['status'] == 'running'), None)
            elif route.path == '/api/memories':
                data = self.app.store.memories(q.get('project_id'), q.get('provider'), q.get('model'))
            elif route.path == '/api/models':
                import providers
                data = providers.model_catalogs(q.get('provider'), refresh=q.get('refresh') == '1')
            elif route.path == '/api/cli/conversations':
                # agy's own (terminal) sessions not yet attached to a workbench chat; read-only.
                data = {'items': _cli_module(q.get('provider')).external_conversations(self.app.data_dir)}
            elif route.path == '/api/cli/options':
                # CLI settings panel: schema + saved values; never starts the CLI.
                import providers, cli_registry
                source = providers.get_provider(q.get('provider'))
                bound_id = q.get('chat_id') or ''
                if bound_id and self.app.store.chat_header(bound_id)['provider'] != source['id']:
                    bound_id = ''
                data = cli_registry.describe(self.app.data_dir, source, bound_id)
            elif route.path == '/api/cli/catalog':
                import cli_registry
                data = cli_registry.catalog()
            elif route.path == '/api/cli/commands':
                import providers, cli_registry
                data = {'commands': cli_registry.commands(providers.get_provider(q.get('provider')))}
            elif route.path == '/api/memory/history':
                data = {'revisions': self.app.store.memory_history(q.get('project_id'), q.get('provider'), q.get('model'), q.get('scope', 'model'))}
            elif route.path == '/api/run':
                with self.app.lock:
                    run = self.app.runs.get(q.get('id'))
                    if run:
                        after = max(0, int(q.get('after', '0')))
                        replaying = bool(run.get('replaying'))
                        data = {'id': run['id'], 'status': run['status'], 'instance_id': self.app.instance_id,
                                'replaying': replaying, 'events': [] if replaying else run['events'][after:],
                                'next': after if replaying else len(run['events'])}
                        self._advise_director(run, data)
                        if not after and run.get('waiting') and not replaying:
                            draft = question_cards.read_draft(self.app.inbox_root / run['id'], run)
                            if draft:
                                data['question_draft'] = draft
                if not run:
                    return self.respond(400, {'code': 'run_missing', 'error': '任务记录不存在；请重新打开对话查看已保存内容。'})
            else:
                return self.respond(404, {'error': '接口不存在。'})
            self.respond(200, data)
        except Exception as error:
            self.safe_error(error)

    def do_POST(self):
        self._body_read = 0
        if urlsplit(self.path).path.startswith('/t/'):
            return self.tokened('POST')
        if not self.authenticate():
            return
        try:
            length = self._body_length()
            route = urlsplit(self.path)
            if route.path == '/api/attachments':
                import attachments
                if self.headers.get_content_type() != 'application/octet-stream':
                    raise ValueError('附件须使用二进制上传。')
                q = {k: v[-1] for k, v in parse_qs(route.query).items()}
                attachments.validate_name(q.get('name'))
                raw = self._read_body(length)
                if len(raw) != length:
                    raise ValueError('附件上传不完整，请重新添加。')
                data = attachments.create(self.app.store, q.get('project_id'), q.get('name'), raw)
                return self.respond(200, {'attachment': data})
            if length <= 0:
                raise ValueError('请求大小无效。')
            if route.path.startswith('/api/session/') and length > 33 * 1024**2:
                raise ValueError('会话迁移请求过大，未导入。')
            if route.path.startswith('/api/theme'):
                limit = 34 if route.path in ('/api/theme/pets', '/api/theme/pets/preview') else 4
                if length > limit * 1024 * 1024:
                    raise ValueError('主题请求过大。')
            if self.headers.get_content_type() != 'application/json':
                raise ValueError('请求格式须为 JSON。')
            body = json.loads(self._read_body(length))
            if not isinstance(body, dict):
                raise ValueError('请求格式无效。')
            path = urlsplit(self.path).path
            store = self.app.store
            if path in ('/api/session/export', '/api/session/import'):
                import session_transfer
                data = (session_transfer.export_session if path.endswith('/export')
                        else session_transfer.import_session)(self.app, body)
            elif path in ('/api/session/inbox', '/api/session/receive'):
                import session_transfer
                data = session_transfer.staged(self.app, body, receive=path.endswith('/receive'))
            elif path == '/api/team/economy':
                import economy
                data = economy.http(self.app, body, write=True)
            elif path == '/api/team/director':
                import team_director
                team_director.prepare_members(self.app)
                data = team_director.template(self.app, body.get('chat_id', ''), provider=body.get('provider'),
                                              model=body.get('model'), update=body)
            elif path in ('/api/team', '/api/team/settings', '/api/team/presets', '/api/team/selection', '/api/team/rate'):
                data = self.app.team_http_post(path, body)
            elif path == '/api/codex/queue':
                data = self.app.codex_desktop.queue(body)
            elif path == '/api/codex/open':
                data = self.app.codex_desktop.open_on_pc(body)
            elif path in ('/api/work-items', '/api/work-item/update', '/api/work-item/chat', '/api/work-item/evidence', '/api/work-item/undo'):
                from organization_store import http_post
                data = http_post(self.app, path, body, route.query)
            elif path in ('/api/work-node', '/api/work-node/update', '/api/work-node/move', '/api/work-node/merge', '/api/work-node/accept',
                          '/api/work-node/reopen', '/api/work-node/plan', '/api/work-node/refile', '/api/work-node/chat',
                          '/api/work-graph/import', '/api/work-graph/import-status', '/api/work-node/pin', '/api/work-graph/unpin',
                          '/api/work-node/remove', '/api/work-node/restore'):
                import work_graph
                data = work_graph.http_post(self.app, path, body)
            elif path in ('/api/workstream', '/api/workstreams/import', '/api/work-goal/move', '/api/work-goal/accept', '/api/work-goal/reopen', '/api/work-goal/plan'):
                import work_tree
                data = work_tree.http_post(self.app, path, body)
            elif path == '/api/ui-layout':
                import ui_layout
                data = {'layout': ui_layout.save(self.app.data_dir, body)}
            elif path == '/api/draft':
                data = {'updated_at': store.save_draft(body.get('project_id'), body.get('chat_key'), body.get('text', ''),
                                                       body.get('files', []), body.get('attachment_ids', []), body.get('settings'),
                                                       edit_id=body.get('edit_id'), receipt_seq=body.get('receipt_seq'))}
            elif path == '/api/theme':
                import ui_theme
                data = {'preference': ui_theme.save(self.app.data_dir, body)}
            elif path == '/api/theme/preview':
                import theme_import
                data = {'items': theme_import.preview(body.get('text'), body.get('filename'))}
            elif path == '/api/theme/remove':
                import ui_theme
                ui_theme.forget(self.app.data_dir, body.get('id'))
                data = {'ok': True}
            elif path == '/api/theme/pets/preview':
                import theme_pet
                data = {'pet': theme_pet.unpack(body.get('files'))}
            elif path == '/api/theme/pets':
                import ui_pets
                data = ui_pets.update(self.app.data_dir, body)
            elif path == '/api/default-model':
                import default_model
                import transport
                sources = transport.providers()
                with self.app.lock:
                    data = {'default': default_model.save(self.app.data_dir, body, sources)}
            elif path == '/api/run-preferences':
                import default_model
                import transport
                sources = transport.providers()
                with self.app.lock:
                    prefs = default_model.save_preferences(self.app.data_dir, body, sources)
                    self.app.slots.exec_limit = prefs['parallel_limit']
                    data = {'run_preferences': prefs, 'default': default_model.effective(self.app.data_dir, sources)}
            elif path == '/api/projects':
                data = {'project': store.add_project(body.get('name'), body.get('path'),
                    kind=body.get('kind', 'regular'), parent_project_id=body.get('parent_project_id'))}
            elif path == '/api/plugins':
                import selection_feature
                data = selection_feature.update(self.app.data_dir, body)
            elif path == '/api/tool-services':
                from ai_platform.tools.services import ToolServiceStore
                data = ToolServiceStore(local_settings.tool_services_dir(self.app.data_dir)).update(body)
            elif path == '/api/bilibili-auth':
                import bilibili_auth
                data = bilibili_auth.action(self.app.data_dir, body)
            elif path == '/api/quota' and body.get('action') == 'laozhang_threshold':
                import quota
                quota.configure(self.app.data_dir)
                data = quota.set_laozhang_threshold(body.get('threshold_images'))
            elif path == '/api/quota' and body.get('action') == 'collapse':
                # Page preference only: a folded card is skipped by "refresh all" and shows no errors.
                import quota
                quota.configure(self.app.data_dir)
                data = {'collapsed': quota.set_collapsed(body.get('key'), body.get('collapsed'))}
            elif path == '/api/quota':
                import quota
                quota.configure(self.app.data_dir)
                if body.get('action') != 'refresh':
                    raise ValueError('额度操作无效。')
                target = body.get('ids', body.get('id'))
                if isinstance(target, str):
                    target = [target]
                if target is not None and (not isinstance(target, list) or len(target) > 64
                                           or not all(isinstance(value, str) and value for value in target)):
                    raise ValueError('额度来源无效。')
                data = quota.refresh(target)
                self.app.economy.sync_quota(data)
            elif path == '/api/extensions':
                import mcp_plugins
                if body.get('action')=='install':data={'job':mcp_plugins.install(self.app.data_dir,body.get('id'))}
                elif body.get('action')=='enable':data={'plugin':mcp_plugins.set_enabled(self.app.data_dir,body.get('id'),body.get('enabled'))}
                else:raise ValueError('扩展操作无效。')
            elif path == '/api/memory/settings':
                import memory_settings
                memory_settings.update(self.app.data_dir,body)
                if body.get('auto_enabled') is False:
                    # Turning off automatic extraction also cancels its current
                    # request; local semantic maintenance can keep running.
                    resume = self.app.auto_memory.continuous
                    self.app.auto_memory.stop()
                    if resume:
                        self.app.auto_memory.start()
                else:
                    self.app.auto_memory.wake()
                data=self.app.auto_memory.status()
            elif path == '/api/memory/run':
                data=self.app.auto_memory.request_run()
            elif path == '/api/handoff/settings':
                from auto_handoff import update_settings
                data = {'settings': update_settings(self.app.data_dir, body)}
            elif path == '/api/handoff/start':
                data = {'job': self.app.handoffs.start(body)}
            elif path == '/api/handoff/cancel':
                binding = {key: body.get(key) for key in ('chat_id','provider','model')}
                self.app.handoffs._binding(binding)
                data = {'job': self.app.handoffs.cancel(binding, body.get('id'))}
            elif path in ('/api/handoff/install', '/api/handoff/revoke', '/api/handoff/reject'):
                binding = {key: body.get(key) for key in ('chat_id','provider','model')}
                self.app.handoffs._binding(binding)
                with self.app.lock:
                    self.app.handoff_store.get(body.get('id'), **binding)
                    if self.app.handoffs.busy(binding['chat_id']) or any(r['chat_id'] == binding['chat_id'] and r['status'] == 'running' for r in self.app.runs.values()):
                        raise ValueError('当前对话仍在执行，请等待完成或停止后再切换接续包。')
                    if path.endswith('/install'):
                        self.app.provider(binding['provider'], binding['model'])
                        fingerprint = self.app._source_fingerprint(binding['provider'], binding['model'])
                        data = {'item': self.app.handoff_store.install(body.get('id'), fingerprint)}
                    elif path.endswith('/revoke'):
                        data = {'item': self.app.handoff_store.revoke(body.get('id'))}
                    else:
                        data = {'item': self.app.handoff_store.reject(body.get('id'), 'user_rejected')}
            elif path == '/api/long-memory/transition':
                data = {'item': self.app.long_memory.transition_note(body.get('project_id'),body.get('provider'),body.get('model'),
                    body.get('id'),body.get('action'),body.get('expected_revision'),metadata=body.get('metadata'))}
            elif path == '/api/long-memory/restore':
                data={'item':self.app.long_memory.restore_note(body.get('project_id'),body.get('provider'),body.get('model'),body.get('id'),body.get('revision_id'),expected_revision=body.get('expected_revision'))}
            elif path == '/api/long-memory/note':
                data = {'item':self.app.long_memory.save_note(body.get('project_id'),body.get('provider'),body.get('model'),
                    body.get('scope','model'),body.get('title'),body.get('content'),body.get('reason','用户手动保存长期条目。'),note_id=body.get('note_id'),
                    metadata=body.get('metadata'),expected_revision=body.get('expected_revision'))}
            elif path == '/api/long-memory/archive':
                data = {'item':self.app.long_memory.archive(body.get('project_id'),body.get('provider'),body.get('model'),body.get('id'),body.get('archived'))}
            elif path == '/api/project/update':
                changes = {k: body[k] for k in ('name', 'path', 'archived', 'kind', 'parent_project_id') if k in body}
                with self.app.lock:
                    if 'path' in changes and any(r.get('project_id') == body.get('id') and r['status'] == 'running'
                                                 for r in self.app.runs.values()):
                        raise ValueError('这个项目还有任务在运行，请等任务结束后再更改工作区文件夹。')
                    data = {'project': store.update_project(body.get('id'), expected_path=body.get('expected_path'), **changes)}
            elif path == '/api/providers':
                import providers
                fields = {'id', 'label', 'vendor', 'group', 'base_url', 'protocol', 'model', 'models', 'user_agent', 'auth', 'headers', 'options', 'timeout_seconds', 'max_output_tokens', 'context_chars', 'context_window_tokens', 'model_overrides', 'harness', 'retry_count', 'retry_interval_seconds', 'prompt_cache', 'quota_estimate', 'api_source_id', 'cli_api_protocol'}
                record = providers.get_provider(body['id']) if body.get('id') else {'id': 'source_' + uuid.uuid4().hex[:12]}
                record.update({k: v for k, v in body.items() if k in fields})
                saved = providers.save_provider(record, key=body.get('key', ''))
                data = {'provider': saved, 'providers': providers.providers()}
            elif path == '/api/providers/delete':
                import providers
                if set(body) - {'id'} or not isinstance(body.get('id'), str):
                    raise ValueError('删除来源只需提供来源 ID。')
                # A source with a running task stays: the run holds its endpoint/credential snapshot.
                if any(run.get('provider') == body['id'] and run.get('status') == 'running' for run in list(self.app.runs.values())):
                    raise ValueError('这个来源还有任务在运行，结束后再删除。')
                data = {**providers.delete_provider(body['id']), 'providers': providers.providers()}
            elif path == '/api/cli/options':
                data = {'values': _cli_module(body.get('provider')).save_options(self.app.data_dir, body.get('values'))}
            elif path == '/api/cli/profile':
                import providers, cli_registry
                item = providers.get_provider(body.get('provider'))
                current = cli_registry.describe(self.app.data_dir, item)
                if body.get('apply') is True:
                    _cli_module(item['id']).save_options(self.app.data_dir, current['profile']['values'])
                data = cli_registry.describe(self.app.data_dir, item)
            elif path == '/api/cli/command':
                import cli_registry
                data = cli_registry.execute_host(self.app, body)
            elif path == '/api/cli/terminal':
                if body.get('action') == 'start':
                    data = self.app.terminals.start(self.app, body)
                else:
                    data = self.app.terminals.action(body)
            elif path == '/api/cli/info':
                import providers, cli_registry
                data = cli_registry.info(self.app, providers.get_provider(body.get('provider')), body.get('what'),
                                         body.get('chat_id'), body.get('project_id'))
            elif path == '/api/cli/import':
                module = _cli_module(body.get('provider'))
                self.app.provider(body.get('provider'), body.get('model'))
                wanted = body.get('conversation_id')
                item = next((i for i in module.external_conversations(self.app.data_dir, limit=500) if i['conversation_id'] == wanted), None)
                if item is None: raise ValueError('没有找到这个 CLI 会话，或它已经在工作台的某个对话里。')
                label = 'agy' if module.PROTOCOL == 'cli_agy' else module.LABEL
                chat = store.create_chat(body.get('project_id'), body['provider'], body['model'], title=(label + ' · ' + item['title'])[:200])
                module.save_conversation(self.app.data_dir, chat['id'], item['conversation_id'], body['model'])
                store.add_message(chat['id'], 'assistant', module.import_note(item), body['provider'], body['model'], origin='runtime')
                data = {'chat': chat}
            elif path == '/api/cli/reset-session':
                module = _cli_module(body.get('provider'))
                if not isinstance(body.get('chat_id'), str) or not body['chat_id']: raise ValueError('缺少对话编号。')
                with self.app.lock:
                    chat = store.get_chat(body['chat_id'])
                    if chat['provider'] != body.get('provider'):
                        raise ValueError('CLI 来源与当前对话不一致。')
                    if any(run.get('chat_id') == body['chat_id'] and run.get('status') == 'running'
                           for run in self.app.runs.values()):
                        raise ValueError('此对话正在运行，请结束或停止后再开新 CLI 会话。')
                    module.forget_conversation(self.app.data_dir, body['chat_id'])
                data = {'reset': True}
            elif path == '/api/model/test':
                # One tiny upstream request in a child process; no chat, usage or config is written.
                self.app.provider(body.get('provider'), body.get('model'))
                import transport, model_probe
                item = next((p for p in transport.providers() if p['id'] == body['provider']), {})
                effort = body.get('effort', '')
                if effort:
                    import reasoning_effort
                    models = None
                    if (reasoning_effort.executor(item) == 'qoder' or reasoning_effort.executor(item) in ('claude', 'codex')
                            and (item.get('auth') or {}).get('mode') == 'cli' and not item.get('base_url')):
                        import cli_registry
                        models = cli_registry.module(item).list_models()
                    if effort not in reasoning_effort.probe_levels(item, body['model'].strip(), models):
                        raise ValueError('此来源不按档位测试推理强度「' + reasoning_effort.label(str(effort)) + '」。')
                result = model_probe.run_probe(self.app.data_dir, body['provider'], body['model'].strip(),
                                               timeout=model_probe.timeout_for(item), effort=effort)
                self.app.record_probe_health(body['provider'], body['model'].strip(), result)
                data = {'result': result}
                if effort and (result.get('ok') is True or reasoning_effort.looks_rejected(result)):
                    # Only success or an explicit parameter rejection says anything about the level;
                    # timeouts, rate limits and gateway errors are not recorded.
                    reasoning_effort.record(self.app.data_dir, body['provider'], body['model'].strip(), effort, result)
                    data['capability'] = self.app.effort_capability(body['provider'], body['model'].strip())
            elif path == '/api/chats':
                self.app.provider(body.get('provider'), body.get('model'))
                project_id = body.get('project_id')
                if body.get('auxiliary'):
                    # Tests, comparisons and probes a model starts are filed under 辅助工作, not the main chat list.
                    project_id = store.auxiliary_project(project_id, body['auxiliary'])['id']
                parent = auxiliary_chats.active_parent(self.app, self.headers.get(auxiliary_chats.HEADER))
                data = {'chat': store.create_chat(project_id, body.get('provider'), body.get('model'),
                                                   title=body.get('title', '新对话'), auxiliary_parent=parent,
                                                   subagent=body.get('subagent') is True)}
            elif path in ('/api/chat/sidebar', '/api/chat/move'):
                chat_id = body.get('id')
                with self.app.lock:
                    moving = path == '/api/chat/move'
                    if moving or body.get('action') in ('file','restore'):
                        if self.app.handoffs.busy(chat_id) or any(
                                r['chat_id']==chat_id and r['status']=='running' for r in self.app.runs.values()):
                            raise ValueError('请等此对话的任务或接续整理完成后再移动。')
                    if moving:
                        import chat_transfer
                        if self.app.teams.context_for_chat(chat_id):
                            raise ValueError('此会话关联项目组任务记录。请用「接续到其他项目」保留原项目组。')
                        data = {'chat': chat_transfer.move(store, chat_id, body.get('project_id'),
                                                          body.get('expected_project_id'))}
                    else:
                        data = {'chat': store.sidebar_action(chat_id, body.get('action'), body.get('message_id'))}
            elif path == '/api/chat/link':
                data = {'links': store.link_chats(body.get('chat_id'), body.get('source_chat_id'))}
            elif path == '/api/chat/unlink':
                data = {'links': store.unlink_chats(body.get('chat_id'), body.get('source_chat_id'))}
            elif path == '/api/chat/continue':
                provider, model = body.get('provider'), body.get('model')
                if provider or model:
                    if not (provider and model):
                        raise ValueError('provider 和 model 需同时给出。')
                    self.app.provider(provider, model)
                data = {'chat': store.continue_chat(body.get('source_chat_id'), provider=provider or None,
                                                    model=model or None, title=body.get('title'),
                                                    project_id=body.get('project_id'))}
            elif path == '/api/chat/update':
                with self.app.lock:
                    existing = store.get_chat(body.get('id'))
                    changing_model = ('provider' in body or 'model' in body)
                    if 'project_id' in body and ('title_locked' in body or 'title_revision' in body or
                                                 ('title' in body and existing.get('title_locked'))):
                        raise ValueError('请分别移动对话和修改标题。')
                    if 'select_ordinary' in body and 'project_id' in body:
                        raise ValueError('请分别移动对话和选择模型。')
                    if 'team_assist' in body and (set(body) != {'id', 'team_assist'} or existing.get('origin') == 'delegation'):
                        raise ValueError('请在主对话中选择协作方式。')
                    if (changing_model or body.get('archived') or 'project_id' in body or 'team_assist' in body) and any(
                            r['chat_id'] == body.get('id') and r['status'] == 'running' for r in self.app.runs.values()):
                        raise ValueError('会话正在执行，请结束后再更换模型、归档或移动。')
                    if 'project_id' in body:
                        # Refile between a main project and its 辅助工作 only; delegation pairs stay together.
                        if (self.app.delegations.list_for_chat(body.get('id'))
                                or self.app.delegations.parent_for_chat(body.get('id'))):
                            raise ValueError('这条对话有子任务关系，未移动。')
                        moved = store.move_chat(body.get('id'), body['project_id'])
                    if changing_model:
                        self.app.provider(body.get('provider', existing['provider']), body.get('model', existing['model']))
                    fields = {k: body[k] for k in ('title', 'title_locked', 'title_revision', 'provider', 'model', 'archived', 'effort') if k in body}
                    if 'effort' in body or (changing_model and existing.get('effort')):
                        import reasoning_effort
                        cap = self.app.effort_capability(body.get('provider', existing['provider']),
                                                         body.get('model', existing['model']))
                        if 'effort' in body:
                            reasoning_effort.check(cap, body['effort'])
                        else:
                            try:
                                reasoning_effort.check(cap, existing['effort'])
                            except ValueError:
                                fields['effort'] = ''
                    ordinary = body.get('select_ordinary', False)
                    if not isinstance(ordinary, bool) or (ordinary and (
                            not changing_model or existing.get('origin') == 'delegation' or 'project_id' in body)):
                        raise ValueError('请在主聊天中选择普通模型。')
                    if 'team_assist' in body:
                        self.app.save_team_assist(existing['id'], body['team_assist'])
                        data = {'chat': existing}
                    else:
                        data = {'chat': store.update_chat(body.get('id'), select_ordinary=ordinary, **fields)}
                        if 'project_id' in body and moved.get('attachment_id_map'):
                            data['chat']['attachment_id_map'] = moved['attachment_id_map']
                    data['chat'].update(self.app.team_choice(existing['id']))
            elif path == '/api/memory':
                project, provider, model = body.get('project_id'), body.get('provider'), body.get('model')
                scope, text = body.get('scope'), body.get('text')
                if body.get('append'):
                    old = store.memories(project, provider, model)
                    if scope not in old or not isinstance(text, str):
                        raise ValueError('记忆范围或文本无效。')
                    text = (old[scope].rstrip() + '\n\n' + text).strip()
                store.save_memory(project, provider, model, scope, text)
                data = store.memories(project, provider, model)
            elif path == '/api/memory/restore':
                data = {'revision': store.restore_memory(body.get('revision_id'))}
            elif path == '/api/send':
                parent = auxiliary_chats.active_parent(self.app, self.headers.get(auxiliary_chats.HEADER))
                data = self.app.send(body, auxiliary_parent=parent) if parent else self.app.send(body)
            elif path == '/api/cancel':
                data = self.app.cancel(body.get('run_id'))
            elif path == '/api/question/draft':
                with self.app.lock:
                    run = self.app.runs.get(body.get('run_id'))
                    if not run:
                        raise ValueError('任务已结束。')
                    question_cards.save_draft(self.app.inbox_root / run['id'], run, body)
                data = {'ok': True}
            elif path == '/api/run/input':
                data = self.app.run_input(body)
            elif path == '/api/open':
                data = self.app.open_path(body)
            elif path == '/api/pick':
                data = self.app.pick(body.get('kind'))
            elif path == '/api/runtime-file':
                data = self.app.attach_runtime_file(body.get('path'))
            elif path == '/api/shutdown':
                # handover: the launcher restarts an outdated backend; running turns continue in the next one.
                if body.get('handover') is True and body.get('start_successor') is True:
                    self.app.prepare_successor()
                data = {'ok': True}
                self.app.shutdown(handover=body.get('handover') is True)
            else:
                return self.respond(404, {'error': '接口不存在。'})
            self.respond(200, data)
        except Exception as error:
            self.safe_error(error)

    def safe_error(self, error):
        from codex_desktop import DesktopError
        from transport import MicuError
        from ai_platform.contracts.tools import ToolError
        from organization_store import OrganizationError
        if isinstance(error, ValueError) and getattr(error, 'code', '') in ('revision', 'team_revision', 'team_settings_conflict', 'team_presets_conflict'):
            self.respond(409, {'error': str(error)[:1000], 'code': error.code})
        elif isinstance(error, DesktopError):
            self.respond(error.status, {'error': str(error), 'code': 'codex_desktop'})
        elif isinstance(error, OrganizationError):
            self.respond(error.status, {'error': str(error)[:1000], 'code': error.code})
        elif isinstance(error, ToolError):
            self.respond(409 if error.code in ('revision','busy','service_changed') else 400,
                         {'error': error.message[:1000], 'code': error.code})
        elif isinstance(error, MicuError):
            self.respond(400, {'error': error.message})
        elif isinstance(error, ValueError):
            # ValueErrors from our validators are safe; malformed JSON gets a fixed message.
            message = '请求格式无效。' if isinstance(error, json.JSONDecodeError) else str(error)
            self.respond(400, {'error': message[:1000]})
        else:
            self.respond(500, {'error': '本机操作未完成；请检查路径、配置或写入权限。'})


class WorkbenchHTTPServer(ThreadingHTTPServer):
    # Concurrent WebViews can fill the stdlib's five pending slots before accept
    # runs again. Buffer short loopback bursts without retrying mutations.
    request_queue_size = max(64, ThreadingHTTPServer.request_queue_size)

    # Windows SO_REUSEADDR can bind over another local listener, routing authenticated
    # requests unpredictably. The old listener must be gone before a hot restart.
    if os.name == 'nt':
        allow_reuse_address = False

    def server_bind(self):
        if os.name == 'nt':
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def read_desktop_handover(data_dir, stream):
    """Only a launcher replacing this data directory's previous process may resume its UI."""
    try:
        previous = json.loads(stream.read(1025))
        saved = json.loads((data_dir / 'session.json').read_text(encoding='utf-8'))
        if (isinstance(previous, dict) and isinstance(saved, dict)
                and type(previous.get('pid')) is int and previous['pid'] > 0
                and type(previous.get('port')) is int and 0 < previous['port'] <= 65535
                and isinstance(previous.get('token'), str) and re.fullmatch(r'[A-Za-z0-9_-]{43}', previous['token'])
                and all(saved.get(key) == previous[key] for key in ('pid', 'port', 'token'))):
            return previous
    except (OSError, ValueError):
        pass
    return None


def listen_desktop(port, previous=None):
    """Keep the WebView origin and its token together, or issue a fresh pair."""
    if previous and not port:
        try:
            return WorkbenchHTTPServer(('127.0.0.1', previous['port']), Handler), previous['token']
        except OSError:
            pass  # Never send the old credential to a new listener.
    return WorkbenchHTTPServer(('127.0.0.1', port), Handler), None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--data-dir', type=Path, default=DEFAULT_DATA)
    parser.add_argument('--port', type=int, default=0)
    parser.add_argument('--from-launcher', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--handover-stdin', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--worker', type=Path)
    parser.add_argument('--idle-seconds', type=int, default=180)
    parser.add_argument('--no-background-memory',action='store_true')
    parser.add_argument('--runtime-file', action='append', default=[],
                        help='Fuuko runtime file to announce this server in (app/pid/url/control); removed on exit')
    args = parser.parse_args()
    args.data_dir.mkdir(parents=True, exist_ok=True)
    # A successor launched by the old backend blocks here, before taking any
    # file locks. A conventional launcher already has the handover ready.
    previous = read_desktop_handover(args.data_dir, sys.stdin.buffer) if args.handover_stdin else None
    startup_lock = None
    lock_handle = (args.data_dir / 'server.lock').open('a+b')
    if os.name == 'nt':
        import msvcrt
        try:
            # Direct CLI/director starts must not win server.lock between the two
            # backends of a launcher update. Acquire locks in launcher order. When
            # contended, the caller already polls for the winning session.
            if not args.from_launcher:
                startup_lock = (args.data_dir / 'launcher.lock').open('a+b')
                startup_lock.seek(0)
                msvcrt.locking(startup_lock.fileno(), msvcrt.LK_NBLCK, 1)
            lock_handle.seek(0)
            if not lock_handle.read(1):
                lock_handle.write(b'0')
                lock_handle.flush()
            lock_handle.seek(0)
            msvcrt.locking(lock_handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            if startup_lock is not None:
                startup_lock.close()
            lock_handle.close()
            return 0
    # Reserve the listener before the potentially lengthy history and journal recovery.
    server, resumed_token = listen_desktop(args.port, previous)
    app = Workbench(args.data_dir, worker=args.worker)
    if resumed_token:
        app.token = resumed_token
    # Runs an earlier backend handed over (or left behind) continue here; only the rest are closed as interrupted.
    adopted = app.adopt_runs()
    app.store.recover_interrupted(exclude=adopted)
    app.economy.settle_abandoned(app)
    if not app.store.projects():
        from workspace_paths import default_workspace_path
        daily = default_workspace_path(args.data_dir)
        daily.mkdir(parents=True, exist_ok=True)
        app.store.add_project('日常对话', str(daily.resolve()))
    server.daemon_threads = True
    server.app = app
    app.httpd = server
    session = {'port': server.server_port, 'token': app.token, 'pid': os.getpid(), 'version': VERSION}
    session_path = args.data_dir / 'session.json'
    temp = args.data_dir / ('session-' + uuid.uuid4().hex + '.tmp')
    temp.write_text(json.dumps(session), encoding='utf-8')
    os.replace(temp, session_path)
    if startup_lock is not None:
        startup_lock.close()  # normal direct starts own launcher.lock only until publication
    for runtime_file in args.runtime_file:
        try:
            app.attach_runtime_file(str(Path(runtime_file).resolve()))
        except (OSError, ValueError):
            pass  # the host reports "not running"; the server itself stays usable
    atexit.register(app.shutdown)
    # The src/ move left one-line forwarding files here for processes started before it. The real backend
    # (configured data dir, not a test instance) removes them; the processes that needed them are gone by then.
    if args.data_dir.resolve() == Path(DEFAULT_DATA).resolve():
        cleanup = threading.Timer(20, mw_paths.remove_transition_shims)
        cleanup.daemon = True
        cleanup.start()
    if not args.worker and not args.no_background_memory:app.auto_memory.start()

    def idle():
        while True:
            time.sleep(10)
            app.terminals.busy()
            if args.idle_seconds and time.monotonic() - app.last_seen > args.idle_seconds and not app.busy():
                app.shutdown()
                return
    threading.Thread(target=idle, daemon=True).start()
    try:
        server.serve_forever(poll_interval=0.3)
    finally:
        app.shutdown()
        server.server_close()
        lock_handle.close()
        if app.successor is not None:
            with app.successor.stdin:
                app.successor.stdin.write(json.dumps({k: session[k] for k in ('pid', 'port', 'token')}).encode())
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
