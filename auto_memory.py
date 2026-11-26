"""Idle, incremental, budgeted memory consolidation. Only the desktop server starts it."""
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import uuid

import memory_lifecycle
import memory_settings
from long_memory import LongMemory,now,human_chat_clause,human_message_clause

ROOT=Path(__file__).resolve().parent
BUILTIN_CLI_SOURCES={'agy_cli','claude_cli','codex_cli','kimi_cli'}  # providers.BUILTIN_PROVIDER_IDS
SETTLE_INTERVAL=600
TZ=timezone(timedelta(hours=8))
_LOCKS={}
_LOCKS_GUARD=threading.Lock()


class AutoMemory:
    def __init__(self,store,is_busy=lambda:False,runner=None):
        self.store=store;self.memory=LongMemory(store);self.is_busy=is_busy;self.runner=runner or self._model
        self.stop_event=threading.Event();self.wake_event=threading.Event();self.process=None;self.thread=None
        self.lifecycle_lock=threading.RLock();self.active=threading.Event();self.continuous=False;self.manual_pending=False
        with _LOCKS_GUARD:self.work_lock=_LOCKS.setdefault(str(store.db_path.resolve()),threading.Lock())
        self.last_result={'status':'idle'}
        self.semantic_state={'available':False,'reason':'正在检查本机语义模型。'}
        self.last_settle=0.0;self.settle_state={}
        with store._connection() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS memory_pair_parts(chat_id TEXT NOT NULL,provider TEXT NOT NULL,model TEXT NOT NULL,
                assistant_id TEXT NOT NULL,user_offset INTEGER NOT NULL,assistant_offset INTEGER NOT NULL,
                user_stamp TEXT NOT NULL,assistant_stamp TEXT NOT NULL,PRIMARY KEY(chat_id,provider,model))''')
            db.executescript('''CREATE TABLE IF NOT EXISTS memory_cursors(chat_id TEXT NOT NULL,provider TEXT NOT NULL,model TEXT NOT NULL,
                sequence INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(chat_id,provider,model));
                CREATE TABLE IF NOT EXISTS memory_jobs(id TEXT PRIMARY KEY,chat_id TEXT NOT NULL,provider TEXT NOT NULL,model TEXT NOT NULL,
                source_sequence INTEGER NOT NULL,status TEXT NOT NULL,day TEXT NOT NULL,created_at TEXT NOT NULL,finished_at TEXT,
                note TEXT NOT NULL DEFAULT '',changes TEXT NOT NULL DEFAULT '[]',usage TEXT NOT NULL DEFAULT '{}',owner_pid INTEGER NOT NULL DEFAULT 0);''')
            if 'owner_pid' not in {row['name'] for row in db.execute('PRAGMA table_info(memory_jobs)')}:
                db.execute('ALTER TABLE memory_jobs ADD COLUMN owner_pid INTEGER NOT NULL DEFAULT 0')

    def _ensure_thread(self):
        if self.thread and self.thread.is_alive():return
        self.stop_event.clear()
        self.thread=threading.Thread(target=self._loop,name='workbench-memory',daemon=True)
        self.thread.start()

    def start(self):
        with self.lifecycle_lock:
            if self.stop_event.is_set() and self.thread and self.thread.is_alive():return {'status':'stopping'}
            self.continuous=True;self._ensure_thread();self.wake_event.set()
        return {'status':'started'}

    def request_run(self):
        """Queue one manual batch even if auto mode is disabled; never load a model on the API thread."""
        with self.lifecycle_lock:
            if self.stop_event.is_set() and self.thread and self.thread.is_alive():return {'status':'stopping'}
            self.manual_pending=True;self._ensure_thread();self.wake_event.set()
        return {'status':'queued'}

    @staticmethod
    def _kill(process):
        if process is not None and process.poll() is None:
            from native_tools import kill_tree
            kill_tree(process.pid)

    def stop(self):
        with self.lifecycle_lock:
            self.continuous=False;self.manual_pending=False
            self.stop_event.set();self.wake_event.set();process=self.process;thread=self.thread
        self._kill(process)
        if thread and threading.current_thread()!=thread:thread.join(timeout=5)
        return {'status':'stopping' if thread and thread.is_alive() else 'stopped'}

    def wake(self):self.wake_event.set()

    def _settle_tick(self):
        if time.time()-self.last_settle<SETTLE_INTERVAL or self.stop_event.is_set():return
        self.last_settle=time.time()
        try:self.settle_state=memory_lifecycle.settle_backlog(self.memory)
        except Exception:self.settle_state={'failed':True}

    def _semantic_tick(self):
        try:
            from semantic_memory import SemanticMemory
            engine=SemanticMemory(self.store)
            result=engine.sync(cancel_event=self.stop_event,max_documents=200)
            self.semantic_state={**result,**(engine.status() if result.get('available') and not result.get('cancelled') else {})}
        except Exception:
            self.semantic_state={'available':False,'reason':'本地语义维护暂未完成；后台文字提炼仍可继续。'}

    def _loop(self):
        try:
            with self.store._connection() as db:
                from mcp_plugins import _owner_alive
                for row in db.execute("SELECT id,owner_pid FROM memory_jobs WHERE status='running'").fetchall():
                    if not _owner_alive(row['owner_pid']):
                        db.execute("UPDATE memory_jobs SET status='interrupted',finished_at=?,note='上次后台整理被中断；原文保留。' WHERE id=? AND status='running'",(now(),row['id']))
            while not self.stop_event.is_set():
                self.wake_event.clear()
                with self.lifecycle_lock:
                    manual=self.manual_pending;self.manual_pending=False;continuous=self.continuous
                try:
                    if manual:
                        self.last_result=self.run_once(force=True)
                        if self.last_result.get('status')=='busy' and not self.stop_event.is_set():
                            with self.lifecycle_lock:self.manual_pending=True
                    elif continuous:
                        settings=memory_settings.read(self.store.data_dir)
                        if not self.is_busy():
                            if settings['semantic_enabled']:self._semantic_tick()
                            self._settle_tick()
                            if settings['auto_enabled'] and not self.stop_event.is_set():self.last_result=self.run_once()
                except Exception:
                    self.last_result={'status':'failed','note':'后台维护暂未完成，历史原文保留。'}
                with self.lifecycle_lock:
                    pending=self.manual_pending;continuous=self.continuous
                if not continuous and not pending:break
                if pending and self.last_result.get('status')!='busy':continue
                self.wake_event.wait(1 if pending else 15)
        finally:
            with self.lifecycle_lock:
                if self.thread is threading.current_thread():self.thread=None
                if self.manual_pending and not self.stop_event.is_set():self._ensure_thread()

    def status(self):
        settings=memory_settings.read(self.store.data_dir);day=datetime.now(TZ).date().isoformat()
        with self.store._connection() as db:
            jobs=[dict(row) for row in db.execute('SELECT id,chat_id,provider,model,status,created_at,finished_at,note,changes FROM memory_jobs ORDER BY created_at DESC LIMIT 12')]
            used=db.execute('SELECT count(*) FROM memory_jobs WHERE day=?',(day,)).fetchone()[0]
            pending=memory_lifecycle.pending_count(db)
        for job in jobs:
            try:job['changes']=json.loads(job['changes'])
            except (ValueError,TypeError):job['changes']=[]
        return {'settings':settings,'jobs':jobs,'calls_today':used,'semantic':self.semantic_state,
                'pending_notes':pending,'settle':dict(self.settle_state),'settle_hours':memory_lifecycle.AUTO_SETTLE_HOURS,
                'running':self.active.is_set(),'queued':self.manual_pending,'last_result':dict(self.last_result),
                'note':'工作台运行且会话空闲后自动整理，沿用该对话模型并计入其API用量；整理出的条目通过校验即生效，不需要逐条确认。本机语义检索不调用模型API。'}

    @staticmethod
    def _safe_text(row):
        from native_tools import SECRET_PATTERN
        return SECRET_PATTERN.sub('[疑似凭据已隐藏]',row['content'])

    def _cli_sources(self):
        """Source ids that run an external CLI (own login, or a stored API through the local gateway)."""
        found=set(BUILTIN_CLI_SOURCES)
        try:
            path=self.store.data_dir/'providers.json'
            if path.stat().st_size>2*1024*1024:return found
            config=json.loads(path.read_text(encoding='utf-8-sig'))
            found|={row['id'] for row in config.get('providers',[]) if isinstance(row,dict) and isinstance(row.get('id'),str)
                    and str(row.get('protocol','')).startswith('cli_')}
        except (OSError,ValueError,TypeError,AttributeError):
            pass
        return found

    def _batch(self,force=False):
        settings=memory_settings.read(self.store.data_dir);cutoff=time.time()-(0 if force else settings['idle_seconds'])
        cli_sources=self._cli_sources()
        with self.store._connection() as db:
            groups=db.execute('''SELECT c.id AS chat_id,c.project_id,m.provider,m.model,max(m.updated_at) AS latest,max(m.sequence) AS seq,
                COALESCE(s.sequence,0) AS cursor FROM messages m JOIN chats c ON c.id=m.chat_id JOIN projects p ON p.id=c.project_id
                LEFT JOIN memory_cursors s ON s.chat_id=c.id AND s.provider=m.provider AND s.model=m.model
                WHERE c.archived=0 AND p.archived=0 AND m.provider!='' AND m.model!='' '''+human_chat_clause(db)+human_message_clause(db)+'''
                GROUP BY c.id,m.provider,m.model HAVING max(m.sequence)>COALESCE(s.sequence,0) ORDER BY latest''').fetchall()
            for group in groups:
                if self.stop_event.is_set():return None
                if group['provider'] in cli_sources:continue
                try:latest=datetime.fromisoformat(group['latest'].replace('Z','+00:00')).timestamp()
                except ValueError:continue
                if latest>cutoff:continue
                if db.execute("SELECT 1 FROM messages WHERE chat_id=? AND status IN ('pending','streaming')",(group['chat_id'],)).fetchone():continue
                failed=db.execute("SELECT created_at FROM memory_jobs WHERE chat_id=? AND provider=? AND model=? AND status IN ('failed','interrupted') ORDER BY created_at DESC LIMIT 1",(group['chat_id'],group['provider'],group['model'])).fetchone()
                if failed and not force and time.time()-datetime.fromisoformat(failed[0]).timestamp()<3600:continue
                rows=db.execute('SELECT * FROM messages WHERE chat_id=? AND sequence>? AND sequence<=? ORDER BY sequence',(group['chat_id'],group['cursor'],group['seq'])).fetchall()
                part=db.execute('SELECT * FROM memory_pair_parts WHERE chat_id=? AND provider=? AND model=?',(group['chat_id'],group['provider'],group['model'])).fetchone()
                source=[];size=0;sequence=group['cursor'];previous=None;continuation=None
                for row in rows:
                    if previous is not None and previous['role']=='user' and row['role']=='assistant' and all(
                            r['status']=='complete' and r['provider']==group['provider'] and r['model']==group['model']
                            and ('origin' not in r.keys() or r['origin']==('human' if r['role']=='user' else 'assistant')) for r in (previous,row)):
                        user_text,assistant_text=self._safe_text(previous),self._safe_text(row)
                        offsets=(0,0)
                        if part and part['assistant_id']==row['id'] and part['user_stamp']==previous['updated_at'] and part['assistant_stamp']==row['updated_at']:
                            offsets=(part['user_offset'],part['assistant_offset'])
                        long_pair=max(len(user_text),len(assistant_text))>8000 or len(user_text)+len(assistant_text)>14000
                        if source and (long_pair or size+len(user_text)+len(assistant_text)>14000):break
                        next_offsets=[]
                        for item,text,offset in zip((previous,row),(user_text,assistant_text),offsets):
                            piece=text[offset:offset+7000] if long_pair else text
                            end=offset+len(piece)
                            source.append({'message_id':item['id'],'role':item['role'],'content':piece,'time':item['updated_at'],
                                           'offset':offset,'truncated':end<len(text),'total_chars':len(text),
                                           'context_before':text[max(0,offset-256):offset] if piece else ''})
                            size+=len(piece);next_offsets.append(end)
                        finished=next_offsets==[len(user_text),len(assistant_text)]
                        if finished:sequence=row['sequence']
                        else:
                            continuation={'assistant_id':row['id'],'user_offset':next_offsets[0],'assistant_offset':next_offsets[1],
                                          'user_stamp':previous['updated_at'],'assistant_stamp':row['updated_at']}
                        if not finished or size>=14000 or len(source)>=12:break
                    previous=row
                if source:return {**dict(group),'sequence':sequence,'source':source,'continuation':continuation,
                                  'part_snapshot':dict(part) if part else None}
                # Retain an unpaired user row: the assistant may not exist yet.
                safe_sequence=group['seq']
                if rows and rows[-1]['role']=='user' and rows[-1]['status']=='complete':
                    safe_sequence=rows[-1]['sequence']-1
                if safe_sequence>group['cursor']:
                    db.execute('INSERT INTO memory_cursors VALUES(?,?,?,?) ON CONFLICT(chat_id,provider,model) DO UPDATE SET sequence=max(memory_cursors.sequence,excluded.sequence)',
                               (group['chat_id'],group['provider'],group['model'],safe_sequence))
        return None

    def _claim(self,batch,day,daily_limit):
        with self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute("SELECT c.id FROM chats c WHERE c.id=? AND c.archived=0"+human_chat_clause(db),(batch['chat_id'],)).fetchone() is None:
                return None,'source_changed'
            if db.execute('SELECT count(*) FROM memory_jobs WHERE day=?',(day,)).fetchone()[0]>=daily_limit:return None,'daily_limit'
            if db.execute("SELECT 1 FROM memory_jobs WHERE chat_id=? AND provider=? AND model=? AND status='running'",(batch['chat_id'],batch['provider'],batch['model'])).fetchone():return None,'busy'
            cursor=db.execute('SELECT sequence FROM memory_cursors WHERE chat_id=? AND provider=? AND model=?',(batch['chat_id'],batch['provider'],batch['model'])).fetchone()
            if (cursor[0] if cursor else 0)!=batch['cursor']:return None,'busy'
            part=db.execute('SELECT * FROM memory_pair_parts WHERE chat_id=? AND provider=? AND model=?',(batch['chat_id'],batch['provider'],batch['model'])).fetchone()
            if (dict(part) if part else None)!=batch.get('part_snapshot'):return None,'busy'
            identity=uuid.uuid4().hex
            db.execute('INSERT INTO memory_jobs(id,chat_id,provider,model,source_sequence,status,day,created_at,owner_pid) VALUES(?,?,?,?,?,?,?,?,?)',
                       (identity,batch['chat_id'],batch['provider'],batch['model'],batch['sequence'],'running',day,now(),os.getpid()))
        return identity,None

    def run_once(self,force=False):
        if type(force) is not bool:raise ValueError('force必须为布尔值。')
        if not self.work_lock.acquire(blocking=False):return {'status':'busy'}
        self.active.set()
        try:
            settings=memory_settings.read(self.store.data_dir)
            if self.stop_event.is_set() or (not force and not settings['auto_enabled']):return {'status':'idle'}
            if self.is_busy():return {'status':'busy'}
            day=datetime.now(TZ).date().isoformat()
            with self.store._connection() as db:
                if db.execute('SELECT count(*) FROM memory_jobs WHERE day=?',(day,)).fetchone()[0]>=settings['daily_calls']:
                    return {'status':'daily_limit'}
            batch=self._batch(force)
            if batch is None:return {'status':'idle'}
            relevant=[]
            try:
                query='\n'.join(item['content'] for item in batch['source'])[:1000]
                relevant=[item['id'] for item in self.memory.search(batch['project_id'],batch['provider'],batch['model'],query,limit=50,kind='note',status='all')['items']]
            except Exception:
                # Retrieval is optional assistance for consolidation, never a
                # reason to lose the completed source batch or skip extraction.
                pass
            with self.store._connection() as db:
                private="kind='note' AND scope='model' AND project_id=? AND provider=? AND model=? AND archived=0 AND lifecycle_status IN ('active','candidate')"
                scope=(batch['project_id'],batch['provider'],batch['model'])
                related={}
                if relevant:
                    related={row['id']:dict(row) for row in db.execute('SELECT * FROM recall_documents WHERE '+private+' AND id IN ('+','.join('?' for _ in relevant)+')',(*scope,*relevant))}
                existing=[related[identity] for identity in relevant if identity in related][:20]
                seen={row['id'] for row in existing}
                existing.extend(dict(row) for row in db.execute('SELECT * FROM recall_documents WHERE '+private+' ORDER BY updated_at DESC LIMIT 20',scope) if row['id'] not in seen)
            # Source snapshots are optimistic concurrency guards, not hidden model context.
            visible=[];snapshot={};used=0
            from native_tools import SECRET_PATTERN
            for row in existing:
                text=SECRET_PATTERN.sub('[疑似凭据已隐藏]',row['content'])[:6000]
                if used+len(text)>14000:continue
                used+=len(text);snapshot[row['id']]=row
                writable=row.get('managed_by') in ('model','auto') and len(row['content'])<=6000
                if not writable:snapshot[row['id']]={**row,'managed_by':'user'}
                visible.append({'id':row['id'],'title':SECRET_PATTERN.sub('[疑似凭据已隐藏]',row['title']),'content':text,'writable':writable})
            request={'data_dir':str(self.store.data_dir),'provider':batch['provider'],'model':batch['model'],
                     'payload':{'source':batch['source'],'existing':visible,'date':day}}
            identity,blocked=self._claim(batch,day,settings['daily_calls'])
            if blocked:return {'status':blocked}
            try:
                if self.stop_event.is_set():raise ValueError('后台整理已停止。')
                answer=self.runner(request)
                if self.stop_event.is_set() or (not force and not memory_settings.read(self.store.data_dir)['auto_enabled']):raise ValueError('后台整理已停止。')
                if not isinstance(answer,dict) or not isinstance(answer.get('plan'),dict):raise ValueError('后台整理结果格式无效。')
                changes=self.memory.apply_maintenance(batch,answer['plan'],snapshot)
                for change in changes:
                    settled=memory_lifecycle.settle(self.memory,change['id'],'auto')
                    change['status']=settled['status']
                    if settled['pending_reason']:change['pending_reason']=settled['pending_reason'][:200]
                waiting=sum(change['status']=='candidate' for change in changes)
                note='已整理 '+str(len(changes))+' 条重点'+('，其中 '+str(waiting)+' 条与已有条目冲突，暂缓生效。' if waiting else '，均已生效。' if changes else '。')
                with self.store._connection() as db:
                    db.execute("UPDATE memory_jobs SET status='complete',finished_at=?,note=?,changes=?,usage=? WHERE id=?",(now(),note,json.dumps(changes,ensure_ascii=False),json.dumps(answer.get('usage',{})),identity))
                    db.execute('INSERT INTO memory_cursors VALUES(?,?,?,?) ON CONFLICT(chat_id,provider,model) DO UPDATE SET sequence=max(memory_cursors.sequence,excluded.sequence)',
                        (batch['chat_id'],batch['provider'],batch['model'],batch['sequence']))
                    continuation=batch['continuation']
                    if continuation:
                        db.execute('INSERT INTO memory_pair_parts VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(chat_id,provider,model) DO UPDATE SET assistant_id=excluded.assistant_id,user_offset=excluded.user_offset,assistant_offset=excluded.assistant_offset,user_stamp=excluded.user_stamp,assistant_stamp=excluded.assistant_stamp',
                            (batch['chat_id'],batch['provider'],batch['model'],continuation['assistant_id'],continuation['user_offset'],continuation['assistant_offset'],continuation['user_stamp'],continuation['assistant_stamp']))
                    else:db.execute('DELETE FROM memory_pair_parts WHERE chat_id=? AND provider=? AND model=?',(batch['chat_id'],batch['provider'],batch['model']))
                return {'status':'complete','changes':changes,'job_id':identity,'more_source':bool(continuation)}
            except Exception as exc:
                note=str(exc)[:180] if isinstance(exc,ValueError) else '后台整理未完成，原始记录保留；稍后再处理。'
                from native_tools import SECRET_PATTERN
                note=SECRET_PATTERN.sub('[疑似凭据已隐藏]',note)
                with self.store._connection() as db:db.execute("UPDATE memory_jobs SET status=?,finished_at=?,note=? WHERE id=?",('interrupted' if self.stop_event.is_set() else 'failed',now(),note,identity))
                return {'status':'interrupted' if self.stop_event.is_set() else 'failed','job_id':identity,'note':note}
        finally:
            self.active.clear();self.work_lock.release()

    def _batch_timeout(self,request):
        # Read only this Store's non-secret source metadata; registry._DATA is
        # process-global and may refer to a different synthetic/local instance.
        try:
            path=self.store.data_dir/'providers.json'
            if path.stat().st_size>2*1024*1024:raise ValueError()
            config=json.loads(path.read_text(encoding='utf-8-sig'))
            if not isinstance(config,dict) or config.get('schema_version')!=1 or not isinstance(config.get('providers'),list):raise ValueError()
            matches=[row for row in config['providers'] if isinstance(row,dict) and row.get('id')==request.get('provider')]
            if len(matches)!=1:raise ValueError()
            seconds=matches[0].get('timeout_seconds',0)
            if isinstance(seconds,bool) or not isinstance(seconds,(int,float)) or not(seconds==0 or 1<=seconds<=600):raise ValueError()
            if seconds==0:return None
            return max(150,seconds+30)
        except (OSError,ValueError,TypeError):
            raise ValueError('当前工作台来源等待时间无效，后台整理未启动。') from None

    def _model(self,request):
        timeout=self._batch_timeout(request)
        env=os.environ.copy();env['PYTHONIOENCODING']='utf-8';env['PYTHONUTF8']='1'
        process=subprocess.Popen([sys.executable,'-B',str(ROOT/'memory_worker.py')],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
            text=True,encoding='utf-8',env=env,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        with self.lifecycle_lock:self.process=process
        try:
            if self.stop_event.is_set():raise ValueError('后台整理已停止。')
            stdout,_=process.communicate(json.dumps(request,ensure_ascii=False),timeout=timeout)
            if self.stop_event.is_set():raise ValueError('后台整理已停止。')
            if len(stdout)>100000:raise ValueError('后台整理结果过长。')
            result=json.loads(stdout)
            if process.returncode or not isinstance(result,dict) or not result.get('ok'):raise ValueError('后台记忆模型调用或解析未完成；不会切换模型。')
            return result
        finally:
            self._kill(process)
            try:process.wait(timeout=5)
            except subprocess.TimeoutExpired:pass
            with self.lifecycle_lock:
                if self.process is process:self.process=None
