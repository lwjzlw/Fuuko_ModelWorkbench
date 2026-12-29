"""Persistent manual and automatic handoff jobs owned by this desktop host."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
import uuid

from usage_stats import normalize_usage, summarize_usages
from handoff_worker import safe_diagnostics, summary_input_token_limit, MAX_STDIN_BYTES

ROOT = Path(__file__).resolve().parents[2]
MAX_STDOUT_BYTES = 256 * 1024
TERMINAL = frozenset(('complete', 'rejected', 'failed', 'cancelled', 'interrupted', 'timed_out'))


def _now():
    return datetime.now(timezone.utc).isoformat()


def _unknown_usage():
    return summarize_usages([])


class HandoffManager:
    def __init__(self, app, *, worker=None, timeout_seconds=300):
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) or not 0 < timeout_seconds <= 300:
            raise ValueError('接续任务时间上限无效。')
        from handoff_store import HandoffStore
        self.app, self.store = app, app.store
        self.handoffs = getattr(app, 'handoff_store', None) or HandoffStore(self.store)
        self.worker = Path(worker or Path(__file__).resolve().with_name('handoff_worker.py')).resolve()
        self.timeout_seconds = timeout_seconds
        self.owned = {}
        self.stopped = False
        with self.store._connection() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS handoff_jobs (
                id TEXT PRIMARY KEY, handoff_id TEXT NOT NULL, chat_id TEXT NOT NULL,
                provider TEXT NOT NULL, model TEXT NOT NULL, source_fingerprint TEXT NOT NULL,
                owner_pid INTEGER NOT NULL, status TEXT NOT NULL, usage TEXT NOT NULL,
                usage_state TEXT NOT NULL DEFAULT 'unknown', error TEXT NOT NULL DEFAULT '',
                error_type TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, finished_at TEXT,
                diagnostics TEXT NOT NULL DEFAULT '{}')''')
            if 'diagnostics' not in {row['name'] for row in db.execute('PRAGMA table_info(handoff_jobs)')}:
                db.execute("ALTER TABLE handoff_jobs ADD COLUMN diagnostics TEXT NOT NULL DEFAULT '{}'")
            columns = {row['name'] for row in db.execute('PRAGMA table_info(handoff_jobs)')}
            if 'owner_run_id' not in columns:
                db.execute("ALTER TABLE handoff_jobs ADD COLUMN owner_run_id TEXT NOT NULL DEFAULT ''")
            if 'trigger' not in columns:
                db.execute("ALTER TABLE handoff_jobs ADD COLUMN trigger TEXT NOT NULL DEFAULT 'manual'")
            db.execute('''CREATE TABLE IF NOT EXISTS handoff_auto_attempts (
                signature TEXT PRIMARY KEY,chat_id TEXT NOT NULL,provider TEXT NOT NULL,model TEXT NOT NULL,
                status TEXT NOT NULL,job_id TEXT NOT NULL DEFAULT '',created_at TEXT NOT NULL,updated_at TEXT NOT NULL)''')
        self._recover()

    def _recover(self):
        from mcp_plugins import _owner_alive
        with self.store._connection() as db:
            stale = [dict(row) for row in db.execute("SELECT * FROM handoff_jobs WHERE status IN ('running','cancelling')")
                     if not _owner_alive(row['owner_pid'])]
        for row in stale:
            self.handoffs.reject(row['handoff_id'], 'owner_interrupted')
            self._finish(row['id'], 'interrupted', error='上次接续任务已中断；原历史保留。')

    @staticmethod
    def _binding(binding):
        from store import _id, _selection
        if not isinstance(binding, dict) or not all(key in binding for key in ('chat_id', 'provider', 'model')):
            raise ValueError('接续任务绑定无效。')
        _id(binding['chat_id'])
        _selection(binding['provider'], binding['model'])
        return tuple(binding[key] for key in ('chat_id', 'provider', 'model'))

    @staticmethod
    def _public(row):
        result = dict(row)
        result['usage'] = json.loads(result['usage'])
        result['diagnostics'] = safe_diagnostics(json.loads(result['diagnostics']))
        result.pop('owner_pid', None)
        return result

    def status(self, binding, job_id):
        from store import _id
        values = self._binding(binding)
        _id(job_id)
        with self.store._connection() as db:
            row = db.execute('SELECT * FROM handoff_jobs WHERE id=? AND chat_id=? AND provider=? AND model=?', (job_id, *values)).fetchone()
        if row is None:
            raise ValueError('接续任务不存在或不属于当前选择。')
        return self._public(row)

    def list(self, binding):
        values = self._binding(binding)
        with self.store._connection() as db:
            return [self._public(row) for row in db.execute('SELECT * FROM handoff_jobs WHERE chat_id=? AND provider=? AND model=? ORDER BY created_at DESC LIMIT 100', values)]

    def active_count(self):
        with self.app.lock, self.store._connection() as db:
            # An automatic preflight uses its already-reserved foreground run
            # slot; it does not consume a second global concurrency slot.
            rows = db.execute("SELECT owner_run_id FROM handoff_jobs WHERE status IN ('running','cancelling')").fetchall()
            return sum(not (row['owner_run_id'] and self.app.runs.get(row['owner_run_id'], {}).get('status') == 'running')
                       for row in rows)

    def busy(self, chat_id=None):
        with self.app.lock, self.store._connection() as db:
            query, args = "SELECT 1 FROM handoff_jobs WHERE status IN ('running','cancelling')", ()
            if chat_id is not None:
                query += ' AND chat_id=?'
                args = (chat_id,)
            return db.execute(query + ' LIMIT 1', args).fetchone() is not None

    def start(self, body):
        return self._start(body)

    def _owner_active(self, owner_run):
        return (isinstance(owner_run, dict) and bool(owner_run.get('id'))
                and self.app.runs.get(owner_run['id']) is owner_run
                and owner_run.get('status') == 'running' and not owner_run.get('cancel'))

    def start_automatic(self, binding, owner_run, request):
        """Internal preflight only; HTTP callers cannot supply an owner run."""
        return self._start(binding, owner_run=owner_run, request=request)

    def _start(self, body, *, owner_run=None, request=None):
        values = self._binding(body)
        if set(body) != {'chat_id', 'provider', 'model'}:
            raise ValueError('接续任务参数无效。')
        chat_id, provider, model = values
        with self.app.lock:
            if self.stopped:
                raise ValueError('接续服务正在停止。')
            self.app.provider(provider, model)
            chat = self.store.get_chat(chat_id)
            if chat.get('origin', 'human') != 'human' or chat.get('archived'):
                raise ValueError('只有未归档的普通聊天可以整理接续。')
            running = [row for row in self.app.runs.values() if row.get('status') == 'running']
            automatic = owner_run is not None
            if automatic and (not self._owner_active(owner_run) or owner_run.get('chat_id') != chat_id
                    or not isinstance(request, dict) or request.get('assistant_message_id') != owner_run.get('message_id')
                    or request.get('provider') != provider or request.get('model') != model
                    or request.get('chat_id') != chat_id or request.get('run_id') != owner_run.get('id')):
                raise ValueError('自动接续父任务绑定无效。')
            if any(row.get('chat_id') == chat_id and row is not owner_run for row in running) or self.busy(chat_id):
                raise ValueError('当前聊天仍有任务运行，请完成或取消后再整理。')
            # Automatic handoffs reuse their parent's slot. Manual ones join ordinary sends.
            if not automatic and not self.app.slots.can_send():
                raise ValueError('普通任务执行名额已满或已有任务排队，请稍后再整理。')
            auto = getattr(self.app, 'auto_memory', None)
            if auto is not None and auto.active.is_set():
                raise ValueError('长期记忆正在整理，请稍后再生成接续包。')
            fingerprint = self.app._source_fingerprint(provider, model)
            if automatic and request.get('source_fingerprint') != fingerprint:
                raise ValueError('自动接续来源绑定已变化。')
            identity = uuid.uuid4().hex
            capture_options = {'pending_turn': {'source_message_id': request['source_message_id'],
                'assistant_message_id': request['assistant_message_id']}} if automatic else {}
            import providers
            item = providers.effective_provider(providers.get_provider(provider), model)
            token_limit = summary_input_token_limit(item, model)
            if token_limit is not None and token_limit <= 0:
                raise ValueError('当前模型窗口不足以安全整理完整历史轮次。')
            record = self.handoffs.capture(chat_id, provider, model, fingerprint,
                                           max_input_chars=120000 if token_limit is None else None,
                                           max_input_tokens=token_limit, owner_job_id=identity, **capture_options)
            request = {'data_dir': str(self.store.data_dir), 'provider': provider, 'model': model,
                       'source_fingerprint': fingerprint, 'model_input': record['model_input']}
            try:
                encoded = json.dumps(request, ensure_ascii=False, allow_nan=False).encode('utf-8')
                if len(encoded) > MAX_STDIN_BYTES:
                    raise ValueError('接续输入超过传输上限。')
                with self.store._connection() as db:
                    db.execute('INSERT INTO handoff_jobs(id,handoff_id,chat_id,provider,model,source_fingerprint,owner_pid,status,usage,created_at,owner_run_id,trigger) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                               (identity, record['id'], chat_id, provider, model, fingerprint, os.getpid(), 'running', json.dumps(_unknown_usage()), _now(),
                                owner_run['id'] if automatic else '', 'automatic' if automatic else 'manual'))
                owned = {'cancel': threading.Event(), 'process': None, 'thread': None,
                         'owner_run_id': owner_run['id'] if automatic else '', 'handoff_id': record['id']}
                self.owned[identity] = owned
                if automatic:
                    # Retain the owned handle even if the status read after
                    # Thread.start() fails before prepare receives a job row.
                    owner_run['handoff_job_id'] = identity
                thread = threading.Thread(target=self._execute, args=(identity, request, encoded), name='workbench-handoff-' + identity[:8], daemon=True)
                owned['thread'] = thread
                thread.start()
            except Exception:
                self.owned.pop(identity, None)
                self.handoffs.reject(record['id'], 'start_failed')
                self._finish(identity, 'failed', error='接续任务未能启动；原历史保留。')
                raise ValueError('接续任务未能启动；原历史保留。') from None
            return self.status(body, identity)

    def _automatic_signature(self, binding, request):
        """Fingerprint only compressible public history, not the new prompt.

        A failed prefix is not retried on every send. A new completed turn,
        source change, task-state revision or user resolving a ready candidate
        changes the key. Private model-native state is never read here.
        """
        chat_id, provider, model = self._binding(binding)
        with self.store._connection() as db:
            rows = [dict(row) for row in db.execute(
                'SELECT id,sequence,role,origin,content,status,provider,model,updated_at FROM messages WHERE chat_id=? ORDER BY sequence', (chat_id,))]
            if len(rows) < 2 or [row['id'] for row in rows[-2:]] != [request.get('source_message_id'), request.get('assistant_message_id')]:
                raise ValueError('自动接续当前轮次绑定无效。')
            history = rows[:-2]
            turns = self.handoffs._turns(history) if history else []
            prefix = [row for turn in turns[:-2] for row in turn]
            cut = prefix[-1]['sequence'] if prefix else 0
            material = {'binding': binding, 'source_fingerprint': request.get('source_fingerprint'), 'prefix': prefix,
                        'task': self.handoffs._task(db, chat_id, provider, model)}
            material['handoffs'] = [dict(row) for row in db.execute(
                "SELECT id,generation,state FROM handoffs WHERE chat_id=? AND provider=? AND model=? AND state IN ('installed','ready','pending') ORDER BY id",
                (chat_id, provider, model))]
            for name, query in (
                ('tools', 'SELECT t.message_id,t.payload FROM message_tools t JOIN messages m ON m.id=t.message_id WHERE m.chat_id=? AND m.sequence<=? ORDER BY m.sequence'),
                ('process', 'SELECT p.message_id,p.seq,p.step,p.kind,p.text FROM message_process p JOIN messages m ON m.id=p.message_id WHERE m.chat_id=? AND m.sequence<=? ORDER BY m.sequence,p.seq'),
                ('notes', 'SELECT t.message_id,t.source_message_id,t.note FROM message_turn_notes t JOIN messages m ON m.id=t.message_id WHERE m.chat_id=? AND m.sequence<=? ORDER BY m.sequence,t.source_message_id'),
                ('attachments', 'SELECT ma.message_id,a.id,a.kind,a.size,a.extracted_text,ma.position FROM message_attachments ma JOIN attachments a ON a.id=ma.attachment_id JOIN messages m ON m.id=ma.message_id WHERE m.chat_id=? AND m.sequence<=? ORDER BY m.sequence,ma.position')):
                material[name] = [dict(row) for row in db.execute(query, (chat_id, cut))]
        return hashlib.sha256(json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()

    def _abort_automatic_owned(self, owner_run):
        """Stop exceptional preflight work before allowing normal inference.

        This is not the public cancel action: a verified, successfully cleaned
        up failure may fall back without cancelling the user's foreground run.
        Handle ownership is independent of SQLite being readable or writable.
        """
        with self.app.lock:
            records = [(identity, owned) for identity, owned in self.owned.items()
                       if owned.get('owner_run_id') == owner_run.get('id')]
            for _, owned in records:
                owned['cancel'].set()
        stopped = True
        deadline = time.monotonic() + 8
        for identity, owned in records:
            process, thread = owned.get('process'), owned.get('thread')
            try:
                self._kill(process)
                if thread is not None and thread is not threading.current_thread():
                    thread.join(timeout=max(0, deadline - time.monotonic()))
                # Re-read the handle after join: a worker may have been just
                # entering Popen when cancellation was requested.
                process = owned.get('process')
                settled = (thread is None or not thread.is_alive()) and (process is None or process.poll() is not None)
            except Exception:
                settled = False
            if not settled:
                stopped = False
                continue
            # Best effort persistence follows confirmed process termination;
            # storage trouble must never leave an untracked model running.
            try:
                self.handoffs.reject(owned['handoff_id'], 'automatic_preflight_failed')
                self._finish(identity, 'cancelled', error='自动接续准备失败，摘要进程已结束；原历史保留。')
            except Exception:
                pass
        if not stopped:
            owner_run['cancel'] = True
        return stopped

    def prepare(self, binding, owner_run, request, *, notify=None):
        """One automatic preflight, called by the foreground execution thread.

        Never hold the application lock while waiting. Every model call is a
        normal persisted handoff job. Failures preserve ordinary history and
        cannot retry the same public prefix automatically, even after restart.
        """
        from auto_handoff import decide, get_settings
        def event(text, state, **extra):
            if notify is not None:
                try:
                    notify({'type': 'status', 'text': text,
                            'auto_handoff': {'state': state, **extra}})
                except Exception:
                    pass
        settings = get_settings(self.store.data_dir)
        if not settings['auto_enabled']:
            return {'status': 'disabled', 'installed': False}
        pressure = request.get('auto_handoff_pressure')
        if not isinstance(pressure, dict):
            return {'status': 'no_pressure', 'installed': False}
        try:
            decision = decide(**pressure, enabled=True, threshold=settings['threshold_ratio'])
        except (TypeError, ValueError):
            return {'status': 'invalid_pressure', 'installed': False}
        result = {'status': decision['reason'], 'installed': False, 'decision': decision}
        if not decision['needed']:
            return result
        signature = None
        attempt_reserved = False
        job = None
        started = time.monotonic()
        try:
            with self.app.lock:
                if self.stopped or not self._owner_active(owner_run):
                    return {**result, 'status': 'cancelled'}
                signature = self._automatic_signature(binding, request)
                with self.store._connection() as db:
                    if db.execute('SELECT 1 FROM handoff_auto_attempts WHERE signature=?', (signature,)).fetchone():
                        event('本段历史已尝试自动接续，继续使用可用上下文；可在接续面板手动重试。', 'cooldown')
                        return {**result, 'status': 'cooldown'}
                    stamp = _now()
                    db.execute('INSERT INTO handoff_auto_attempts(signature,chat_id,provider,model,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',
                        (signature, *self._binding(binding), 'preparing', stamp, stamp))
                    attempt_reserved = True
                job = self.start_automatic(binding, owner_run, request)
                owner_run['handoff_job_id'] = job['id']
                with self.store._connection() as db:
                    db.execute('UPDATE handoff_auto_attempts SET job_id=?,updated_at=? WHERE signature=?', (job['id'], _now(), signature))
            event('上下文接近上限，正在整理历史接续；完成后自动继续。', 'generating', job_id=job['id'])
            owned = self.owned[job['id']]
            deadline = time.monotonic() + self.timeout_seconds + 15
            cancel_sent = False
            while owned['thread'].is_alive():
                if (owner_run.get('cancel') or self.stopped) and not cancel_sent:
                    self.cancel(binding, job['id'])
                    cancel_sent = True
                if time.monotonic() > deadline:
                    # A broken cleanup must not overlap the foreground model.
                    owner_run['cancel'] = True
                    self.cancel(binding, job['id'])
                    owned['thread'].join(timeout=6)
                    break
                owned['thread'].join(timeout=0.1)
            job = self.status(binding, job['id'])
            result.update(job_id=job['id'], handoff_id=job['handoff_id'], status=job['status'])
            with self.app.lock:
                if not self._owner_active(owner_run) or self.stopped or owned['cancel'].is_set():
                    if job['status'] == 'complete':
                        self.handoffs.reject(job['handoff_id'], 'automatic_parent_cancelled')
                    result['status'] = 'cancelled'
                elif job['status'] == 'complete':
                    fingerprint = self.app._source_fingerprint(binding['provider'], binding['model'])
                    if fingerprint != request['source_fingerprint']:
                        raise ValueError('automatic_source_changed')
                    record = self.handoffs.install(job['handoff_id'], fingerprint)
                    result.update(status='installed', installed=True, handoff_id=record['id'], segmented=record.get('segmented', False))
            if result['installed']:
                text = ('一段历史接续已整理并采用，其余历史按原规则选择，继续当前任务。' if result.get('segmented')
                        else '历史接续已整理并采用，继续当前任务。')
                event(text, 'installed', job_id=job['id'], handoff_id=job['handoff_id'], segmented=result.get('segmented', False))
            elif result['status'] != 'cancelled':
                event('自动接续未完成，继续使用原有历史选择；可在接续面板查看结果。', 'fallback', job_id=job['id'])
        except Exception:
            # start_automatic may have started a thread but failed before
            # returning its job. Recover ownership without depending on DB.
            stopped = self._abort_automatic_owned(owner_run)
            result['status'] = 'cancelled' if owner_run.get('cancel') else 'unavailable'
            if not stopped:
                event('接续进程尚未确认结束，当前任务已停止，避免重复发送。', 'cancelled')
            if job is not None:
                result.update(job_id=job['id'], handoff_id=job['handoff_id'])
                try:
                    if self.handoffs.get(job['handoff_id'])['state'] == 'ready':
                        self.handoffs.reject(job['handoff_id'], 'automatic_install_failed')
                except Exception:
                    pass
            if result['status'] != 'cancelled':
                event('当前历史暂不适合自动接续，继续使用原有历史选择。', 'unavailable')
        finally:
            if attempt_reserved:
                # Job identity is separate from business request sequence numbers
                # and from runtime compaction. Never charge manual handoffs here.
                identity = owner_run.get('handoff_job_id')
                handle = self.owned.get(identity, {})
                if handle.get('owner_run_id') == owner_run['id'] and handle.get('process') is not None:
                    observed = dict(type='compaction_usage', stage='preflight',
                                    event_id='preflight:' + identity, installed=result['installed'],
                                    elapsed_ms=int((time.monotonic() - started) * 1000),
                                    raw=handle.get('usage_raw', {}), protocol=handle.get('protocol'))
                    if handle.get('confirmed_cost') is not None:
                        observed['confirmed_cost'] = handle['confirmed_cost']
                    elif not observed['raw']:
                        observed['usage_missing'] = True
                    if getattr(self.app, 'economy', None) is not None:
                        try:
                            self.app.economy.observe(owner_run['id'], observed)
                        except Exception:
                            owner_run['economy_missing'] = True
                            event('接续摘要未能计入成本，完整费用未知。', 'usage_unavailable')
                    if request.get('team_context'):
                        try:
                            self.app.team_usage_event(owner_run, request, observed)
                        except Exception:
                            event('接续摘要未能计入项目组用量。', 'usage_unavailable')
            if signature is not None and attempt_reserved:
                with self.store._connection() as db:
                    db.execute('UPDATE handoff_auto_attempts SET status=?,updated_at=? WHERE signature=?',
                               (result['status'], _now(), signature))
        return result

    def _finish(self, identity, status, *, usage=None, usage_state='unknown', error='', error_type='', diagnostics=None):
        with self.store._connection() as db:
            db.execute("UPDATE handoff_jobs SET status=?,usage=?,usage_state=?,error=?,error_type=?,diagnostics=?,finished_at=? WHERE id=? AND status IN ('running','cancelling')",
                       (status, json.dumps(usage if usage is not None else _unknown_usage()), usage_state, error, error_type,
                        json.dumps(safe_diagnostics(diagnostics)), _now(), identity))

    @staticmethod
    def _kill(process):
        if process is not None and process.poll() is None:
            try:
                if os.name == 'nt':
                    subprocess.run(['taskkill.exe', '/PID', str(process.pid), '/T', '/F'],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        timeout=3, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                else:
                    import signal
                    os.killpg(process.pid, signal.SIGKILL)
            except (OSError, subprocess.SubprocessError):
                # The worker cannot execute tools. Its own process remains an
                # explicit owned handle if a process-tree stop was unavailable.
                try:
                    process.kill()
                except OSError:
                    pass

    def _execute(self, identity, request, encoded):
        owned = self.owned[identity]
        process = None
        usage, usage_state = _unknown_usage(), 'unknown'
        diagnostics = safe_diagnostics()
        status, error, error_type = 'failed', '接续模型调用或结果校验未完成；原历史保留。', ''
        binding = {key: request[key] for key in ('provider', 'model')}
        with self.store._connection() as db:
            row = dict(db.execute('SELECT * FROM handoff_jobs WHERE id=?', (identity,)).fetchone())
        try:
            with self.app.lock:
                if owned['cancel'].is_set():
                    raise InterruptedError()
                if self.app._source_fingerprint(**binding) != request['source_fingerprint']:
                    raise ValueError('source_changed')
                env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
                process = subprocess.Popen([sys.executable, '-B', '-X', 'utf8', str(self.worker)], cwd=ROOT, env=env,
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), start_new_session=os.name != 'nt')
                owned['process'] = process
            stdout, _ = process.communicate(encoded, timeout=self.timeout_seconds)
            if len(stdout) > MAX_STDOUT_BYTES:
                raise ValueError('output_limit')
            answer = json.loads(stdout.decode('utf-8'))
            if not isinstance(answer, dict):
                raise ValueError('output_invalid')
            normalized = normalize_usage(answer.get('usage'), answer.get('protocol'))
            from transport import _WorkbenchSessionServices
            paid = _WorkbenchSessionServices().sanitize_usage(answer.get('usage')).get('confirmed_cost')
            owned.update(usage_raw=normalized['raw'], protocol=normalized['protocol'], confirmed_cost=paid)
            usage = summarize_usages([normalized])
            usage_state = 'reported' if usage['usage_reported_requests'] else 'unknown'
            diagnostics = safe_diagnostics(answer.get('diagnostics'))
            with self.app.lock:
                if owned['cancel'].is_set():
                    raise InterruptedError()
                if self.app._source_fingerprint(**binding) != request['source_fingerprint']:
                    raise ValueError('source_changed')
                if process.returncode or answer.get('ok') is not True:
                    kind = answer.get('error_type')
                    error_type = kind if isinstance(kind, str) and re.fullmatch('[A-Za-z_][A-Za-z0-9_]{0,79}', kind) else ''
                    if diagnostics['status'] == 'incomplete' and diagnostics['stop_reason'] in ('length', 'max_tokens', 'incomplete'):
                        error = '本次输出额度耗尽，接续包未生成；原历史保留。'
                    raise ValueError('worker_failed')
                record = self.handoffs.ready(row['handoff_id'], answer.get('derived_summary'), usage=usage)
                status = 'complete' if record['state'] == 'ready' else 'rejected'
                error = '' if status == 'complete' else '接续候选未通过校验或没有足够缩短收益；原历史保留。'
                # Persisted ready precedes terminal job status; no automatic install.
                self._finish(identity, status, usage=usage, usage_state=usage_state, error=error, diagnostics=diagnostics)
        except subprocess.TimeoutExpired:
            status, error = 'timed_out', '接续任务超过时间上限；原历史保留。'
        except Exception as exc:
            if owned['cancel'].is_set():
                status, error = 'cancelled', '接续任务已取消；原历史保留。'
            error_type = error_type or type(exc).__name__[:80]
        finally:
            try:
                self._kill(process)
                if process is not None:
                    process.wait(timeout=5)
                    for stream in (process.stdin, process.stdout):
                        if stream is not None:
                            stream.close()
            finally:
                with self.app.lock:
                    if status not in ('complete', 'rejected'):
                        self.handoffs.reject(row['handoff_id'], status)
                    self._finish(identity, status, usage=usage, usage_state=usage_state, error=error, error_type=error_type,
                                 diagnostics=diagnostics)

    def cancel(self, binding, job_id):
        with self.app.lock:
            row = self.status(binding, job_id)
            if row['status'] in TERMINAL:
                return row
            owned = self.owned.get(job_id)
            if owned is None:
                raise ValueError('该接续任务属于其他仍运行的宿主，不能从这里结束。')
            if row.get('owner_run_id'):
                parent = self.app.runs.get(row['owner_run_id'])
                if parent is not None and parent.get('status') == 'running':
                    parent['cancel'] = True
            owned['cancel'].set()
            with self.store._connection() as db:
                db.execute("UPDATE handoff_jobs SET status='cancelling' WHERE id=? AND status='running'", (job_id,))
            process = owned['process']
        self._kill(process)
        return self.status(binding, job_id)

    def stop(self):
        with self.app.lock:
            self.stopped = True
            owned = list(self.owned.values())
            for record in owned:
                record['cancel'].set()
        for record in owned:
            self._kill(record['process'])
        for record in owned:
            thread = record['thread']
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=5)
        return {'status': 'stopping' if any(row['thread'] and row['thread'].is_alive() for row in owned) else 'stopped'}
