"""Synthetic maintenance-pipeline tests. No paid model or credential access."""
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch, MagicMock

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from auto_memory import AutoMemory
from store import Store
import memory_settings
import memory_worker
import auto_memory as auto_module


class AutoMemoryTests(unittest.TestCase):
    def setUp(self):
        work=ROOT/'work'/'memory-auto-20261013';work.mkdir(parents=True,exist_ok=True)
        self.temp=tempfile.TemporaryDirectory(prefix='auto-memory-test-',dir=work)
        self.root=Path(self.temp.name);project=self.root/'project';project.mkdir()
        self.store=Store(self.root/'data');self.project=self.store.add_project('Synthetic',project)['id']
        (self.store.data_dir/'providers.json').write_text(json.dumps({'schema_version':1,'providers':[{'id':'fixture','timeout_seconds':0}]}),encoding='utf-8')
        self.chat=self.store.create_chat(self.project,'fixture','model')['id']
        self.calls=[]
        self.auto=AutoMemory(self.store,runner=self.empty)
        memory_settings.update(self.store.data_dir,{'semantic_enabled':False,'idle_seconds':30})
    def tearDown(self):
        self.auto.stop();self.temp.cleanup()
    def empty(self,request):
        self.calls.append(request);return {'plan':{'notes':[]},'usage':{'input_tokens':10,'output_tokens':3}}
    def pair(self,user='用户已确认每次修改前都必须保留原文件备份。',assistant='已确认并理解这个长期要求。',**kwargs):
        chat=kwargs.get('chat',self.chat);provider=kwargs.get('provider','fixture');model=kwargs.get('model','model')
        first=self.store.add_message(chat,'user',user,provider,model)
        second=self.store.add_message(chat,'assistant',assistant,provider,model,kwargs.get('status','complete'))
        return first,second
    def wait(self,predicate,seconds=4):
        end=time.monotonic()+seconds
        while not predicate() and time.monotonic()<end:time.sleep(.01)
        self.assertTrue(predicate())

    def test_success_evidence_and_cursor_increment_are_idempotent(self):
        first,second=self.pair()
        def runner(request):
            self.calls.append(request)
            return {'plan':{'notes':[{'id':None,'title':'保留原件','content':'修改前先备份原文件。',
                'evidence':[{'message_id':first['id'],'quote':'每次修改前都必须保留原文件备份'}],'merge_ids':[]}]}}
        self.auto.runner=runner
        result=self.auto.run_once(force=True)
        self.assertEqual(result['status'],'complete');self.assertEqual(len(result['changes']),1)
        self.assertEqual(self.auto.run_once(force=True)['status'],'idle');self.assertEqual(len(self.calls),1)
        item=self.auto.memory.get(self.project,'fixture','model',result['changes'][0]['id'])
        self.assertEqual(item['managed_by'],'auto')
        # Background notes take effect after the usual checks; nobody has to adopt them.
        self.assertEqual(item['status'],'active');self.assertEqual(result['changes'][0]['status'],'active')
        self.assertEqual(self.auto.memory.search(self.project,'fixture','model',kind='note')['items'][0]['id'],item['id'])
        self.assertEqual(self.auto.memory.search(self.project,'fixture','model',kind='note',status='candidate')['items'],[])
        self.assertEqual(item['source_refs'][0]['message_id'],first['id'])

    def test_unpaired_user_is_not_skipped_before_assistant_is_created(self):
        first=self.store.add_message(self.chat,'user','等待模型完成本轮回答。','fixture','model')
        self.assertIsNone(self.auto._batch(force=True))
        self.store.add_message(self.chat,'assistant','本轮回答已完成。','fixture','model')
        batch=self.auto._batch(force=True)
        self.assertEqual(batch['source'][0]['message_id'],first['id'])

    def test_pending_failed_archived_and_exact_model_pair_filtering(self):
        self.pair(status='error')
        self.assertIsNone(self.auto._batch(force=True))
        user,pending=self.pair(status='pending')
        self.assertIsNone(self.auto._batch(force=True))
        self.store.update_message(pending['id'],status='complete')
        self.assertEqual(self.auto._batch(force=True)['source'][0]['message_id'],user['id'])
        self.store.update_project(self.project,archived=True)
        self.assertIsNone(self.auto._batch(force=True))
        self.store.update_project(self.project,archived=False)
        self.store.update_chat(self.chat,archived=True)
        self.assertIsNone(self.auto._batch(force=True))

    def test_long_pair_continuation_covers_tail_without_exceeding_source_budget(self):
        text='长消息合成资料。'*3000+'TAIL_SOURCE_MARKER'
        first,second=self.pair(user=text,assistant='已完成并确认此长消息的上下文。')
        for _ in range(8):
            result=self.auto.run_once(force=True)
            if result['status']=='idle':break
            self.assertEqual(result['status'],'complete')
        pieces=[row for call in self.calls for row in call['payload']['source'] if row['message_id']==first['id']]
        self.assertGreater(len(pieces),1)
        self.assertEqual(''.join(row['content'] for row in pieces),text)
        self.assertIn('TAIL_SOURCE_MARKER',pieces[-1]['content'])
        self.assertTrue(all(sum(len(row['content']) for row in call['payload']['source'])<=14000 for call in self.calls))
        self.assertEqual([row['offset'] for row in pieces],list(range(0,len(text),7000)))
        self.assertEqual(self.auto.run_once(force=True)['status'],'idle')

    def test_failure_backoff_does_not_block_manual_retry_or_later_success(self):
        self.pair();memory_settings.update(self.store.data_dir,{'idle_seconds':0})
        def failure(request):raise ValueError('Synthetic failure sk-SYNTHETICNOTAREALKEY123456')
        self.auto.runner=failure
        result=self.auto.run_once(force=True)
        self.assertEqual(result['status'],'failed');self.assertNotIn('sk-',result['note'])
        self.assertEqual(self.auto.run_once()['status'],'idle')  # no busy retry loop
        self.assertEqual(self.auto.status()['calls_today'],1)
        self.auto.runner=self.empty
        self.assertEqual(self.auto.run_once(force=True)['status'],'complete')
        self.pair('新的用户请求')
        self.assertEqual(self.auto.run_once()['status'],'complete')
        self.assertEqual(self.auto.status()['calls_today'],3)

    def test_manual_and_automatic_batches_skip_all_builtin_cli_sources(self):
        from providers import BUILTIN_PROVIDER_IDS
        memory_settings.update(self.store.data_dir,{'idle_seconds':0})
        for provider in sorted(BUILTIN_PROVIDER_IDS):
            chat=self.store.create_chat(self.project,provider,'cli-model')['id']
            self.pair(chat=chat,provider=provider,model='cli-model')
        self.assertEqual(self.auto.run_once(force=True)['status'],'idle')
        self.assertEqual(self.auto.run_once()['status'],'idle')
        self.assertEqual(self.calls,[])

    def test_legacy_daily_cap_never_stops_normal_or_manual_batches(self):
        path=self.store.data_dir/'memory_settings.json'
        path.write_text(json.dumps(dict(memory_settings.DEFAULTS,semantic_enabled=False,
                                        idle_seconds=0,daily_calls=1)),encoding='utf8')
        before=path.read_bytes()
        self.assertNotIn('daily_calls',self.auto.status()['settings'])
        self.assertEqual(before,path.read_bytes())
        for index in range(14):
            self.pair('已确认的长期偏好 '+str(index))
            self.assertEqual(self.auto.run_once(force=index==13)['status'],'complete')
        self.assertEqual(self.auto.status()['calls_today'],14)
        self.assertEqual(len(self.calls),14)
        self.assertEqual(self.auto.run_once()['status'],'idle')
        self.assertEqual(self.auto.run_once(force=True)['status'],'idle')
        self.assertEqual(len(self.calls),14)
        memory_settings.update(self.store.data_dir,{'auto_enabled':False})
        self.assertNotIn('daily_calls',json.loads(path.read_text(encoding='utf8')))
        self.assertFalse(self.auto.status()['settings']['semantic_enabled'])

    def test_manual_queue_is_async_with_auto_disabled_and_stop_cancels(self):
        self.pair();memory_settings.update(self.store.data_dir,{'auto_enabled':False})
        entered=threading.Event()
        def runner(request):
            entered.set();self.auto.stop_event.wait(3);return {'plan':{'notes':[]}}
        self.auto.runner=runner
        start=time.monotonic();self.assertEqual(self.auto.request_run()['status'],'queued')
        self.assertLess(time.monotonic()-start,.5)
        self.assertTrue(entered.wait(2));self.assertTrue(self.auto.status()['running'])
        self.assertEqual(self.auto.stop()['status'],'stopped')
        self.assertEqual(self.auto.status()['jobs'][0]['status'],'interrupted')
        self.auto.runner=self.empty
        self.auto.request_run();self.wait(lambda:self.auto.thread is None)
        self.assertEqual(self.auto.status()['jobs'][0]['status'],'complete')

    def test_manual_queue_waits_for_foreground_and_coalesces_pending_requests(self):
        self.pair();busy=threading.Event();busy.set();self.auto.is_busy=busy.is_set
        self.auto.request_run();self.auto.request_run()
        time.sleep(.08);self.assertEqual(self.calls,[])
        busy.clear();self.auto.wake()
        self.wait(lambda:self.auto.thread is None)
        self.assertEqual(len(self.calls),1)

    def test_semantic_failure_does_not_prevent_automatic_extraction_or_spin(self):
        self.pair()
        with self.store._connection() as db:db.execute("UPDATE messages SET updated_at='2020-01-01T00:00:00Z'")
        memory_settings.update(self.store.data_dir,{'semantic_enabled':True})
        with patch('semantic_memory.SemanticMemory',side_effect=RuntimeError('synthetic unavailable')) as engine:
            self.auto.start();self.wait(lambda:len(self.calls)==1)
            time.sleep(.12)
            self.assertLessEqual(engine.call_count,2)
            self.assertEqual(len(self.calls),1)
            self.auto.stop()
        self.assertFalse(self.auto.semantic_state['available'])

    def test_same_database_concurrent_instances_do_not_duplicate_claim_or_budget(self):
        self.pair();entered=threading.Event();release=threading.Event()
        def runner(request):entered.set();release.wait(3);return self.empty(request)
        self.auto.runner=runner
        another=AutoMemory(self.store,runner=self.empty)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first=pool.submit(self.auto.run_once,True);self.assertTrue(entered.wait(2))
            second=pool.submit(another.run_once,True)
            self.assertEqual(second.result()['status'],'busy')
            release.set();self.assertEqual(first.result()['status'],'complete')
        self.assertEqual(self.auto.status()['calls_today'],1)

    def test_relevant_old_private_note_is_included_and_shared_is_excluded(self):
        old=self.auto.memory.save_note(self.project,'fixture','model','model','CalibrationNeedle','CalibrationNeedle 校准约定。','synthetic',actor='model')
        shared=self.auto.memory.save_note(self.project,'fixture','model','global','CalibrationNeedle','CalibrationNeedle shared','synthetic')
        for i in range(45):self.auto.memory.save_note(self.project,'fixture','model','model','Recent '+str(i),'其他近期条目'+str(i),'synthetic')
        self.pair(user='CalibrationNeedle 校准约定仍然是有效规则。')
        self.auto.run_once(force=True)
        existing=self.calls[0]['payload']['existing'];ids={row['id'] for row in existing}
        self.assertIn(old['id'],ids);self.assertNotIn(shared['id'],ids)
        self.assertTrue(next(row for row in existing if row['id']==old['id'])['writable'])
        self.assertTrue(any(not row['writable'] for row in existing))

    def test_settings_validation_atomic_updates_and_version_type(self):
        for values in ({'daily_calls':True},{'daily_calls':0},{'idle_seconds':-1},{'auto_enabled':1},{'extra':False}):
            with self.assertRaises(ValueError):memory_settings.update(self.store.data_dir,values)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda v:memory_settings.update(self.store.data_dir,v),[{'auto_enabled':False},{'idle_seconds':7200}]))
        settings=memory_settings.read(self.store.data_dir)
        self.assertEqual((settings['auto_enabled'],settings['idle_seconds']),(False,7200))
        path=self.store.data_dir/'memory_settings.json';path.write_text('{"version":true}')
        with self.assertRaises(ValueError):memory_settings.read(self.store.data_dir)

    def test_worker_no_tools_one_call_and_incomplete_output_rejected(self):
        self.pair();batch=self.auto._batch(force=True)
        request={'data_dir':str(self.store.data_dir),'provider':'fixture','model':'model',
                 'payload':{'source':batch['source'],'existing':[],'date':'2026-10-13'}}
        with patch.object(memory_worker.transport,'configure'),patch.object(memory_worker.transport,'chat',return_value={'status':'completed','text':'{"notes":[]}'}) as chat:
            result=memory_worker.run(request)
            self.assertTrue(result['ok']);chat.assert_called_once()
            self.assertEqual(chat.call_args.kwargs,{'max_tokens':4096})
        with patch.object(memory_worker.transport,'configure'),patch.object(memory_worker.transport,'chat',return_value={'status':'incomplete','text':'{"notes":[]}'}) as chat:
            with self.assertRaises(ValueError):memory_worker.run(request)
            chat.assert_called_once()
        with self.assertRaises(ValueError):memory_worker.checked_request({**request,'provider':'UPPER'})

    def test_real_child_stdout_uses_utf8_even_when_parent_environment_requests_gbk(self):
        helper=self.root/'helper';helper.mkdir()
        (helper/'memory_worker.py').write_text(
            'import json,sys\njson.load(sys.stdin)\nprint(json.dumps({"ok":True,"plan":{"notes":[]},"diagnostic":"中文输出已正确解码"},ensure_ascii=False))\n',encoding='utf-8')
        with patch.object(auto_module,'ROOT',helper),patch.dict(os.environ,{'PYTHONIOENCODING':'gbk'}):
            result=self.auto._model({'provider':'fixture','synthetic':'中文输入'})
        self.assertEqual(result['diagnostic'],'中文输出已正确解码')
        self.assertIsNone(self.auto.process)

    def test_stale_source_or_forged_quote_never_advances_cursor_or_saves_notes(self):
        first,second=self.pair()
        def runner(request):
            return {'plan':{'notes':[{'id':None,'title':'编造资料','content':'这不是原文事实。',
                'evidence':[{'message_id':first['id'],'quote':'完全不在来源里的编造引文'}],'merge_ids':[]}]}}
        self.auto.runner=runner
        self.assertEqual(self.auto.run_once(force=True)['status'],'failed')
        with self.store._connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM recall_documents WHERE kind='note'").fetchone()[0],0)
            self.assertIsNone(db.execute('SELECT sequence FROM memory_cursors WHERE chat_id=?',(self.chat,)).fetchone())
        def edit_source(request):
            self.store.update_message(second['id'],status='error')
            return {'plan':{'notes':[{'id':None,'title':'旧来源','content':'旧的完整结果已失效。',
                'evidence':[{'message_id':first['id'],'quote':'每次修改前都必须保留原文件备份'}],'merge_ids':[]}]}}
        self.auto.runner=edit_source
        self.assertEqual(self.auto.run_once(force=True)['status'],'failed')

    def test_partial_batch_claim_rejects_changed_continuation_snapshot(self):
        self.pair(user='合成来源'*5000)
        batch=self.auto._batch(force=True)
        self.assertEqual(self.auto.run_once(force=True)['status'],'complete')
        from datetime import datetime
        claim,reason=self.auto._claim(batch,datetime.now(auto_module.TZ).date().isoformat())
        self.assertIsNone(claim);self.assertEqual(reason,'busy')

    def test_live_foreign_owner_job_is_not_marked_interrupted(self):
        child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(15)'],
            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        try:
            from long_memory import now
            with self.store._connection() as db:
                for identity,pid in [('synthetic-live-owner',child.pid),('synthetic-dead-owner',0)]:
                    db.execute('INSERT INTO memory_jobs(id,chat_id,provider,model,source_sequence,status,day,created_at,owner_pid) VALUES(?,?,?,?,?,?,?,?,?)',
                        (identity,self.chat,'fixture','model',0,'running','2026-10-13',now(),pid))
            self.auto.request_run();self.wait(lambda:self.auto.thread is None)
            with self.store._connection() as db:
                rows={row['id']:row['status'] for row in db.execute('SELECT id,status FROM memory_jobs')}
            self.assertEqual(rows['synthetic-live-owner'],'running')
            self.assertEqual(rows['synthetic-dead-owner'],'interrupted')
        finally:child.terminate();child.wait(timeout=5)

    def test_real_cancel_kills_only_the_spawned_worker_process_tree(self):
        self.pair();self.auto.runner=self.auto._model
        helper=self.root/'tree-helper';helper.mkdir();pid_file=helper/'child.pid'
        script='''import json,sys,time,subprocess
from pathlib import Path
json.load(sys.stdin)
child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
Path(__file__).with_name('child.pid').write_text(str(child.pid))
time.sleep(60)
'''
        (helper/'memory_worker.py').write_text(script,encoding='utf-8')
        with patch.object(auto_module,'ROOT',helper),ThreadPoolExecutor(max_workers=1) as pool:
            future=pool.submit(self.auto.run_once,force=True)
            self.wait(pid_file.exists)
            child_pid=int(pid_file.read_text());parent_pid=self.auto.process.pid
            start=time.monotonic();self.auto.stop()
            self.assertEqual(future.result(timeout=5)['status'],'interrupted')
            self.assertLess(time.monotonic()-start,5)
        from mcp_plugins import _owner_alive
        self.assertFalse(_owner_alive(parent_pid));self.assertFalse(_owner_alive(child_pid))
        self.assertFalse(self.auto.active.is_set());self.assertIsNone(self.auto.process)
        self.assertTrue(self.auto.work_lock.acquire(blocking=False));self.auto.work_lock.release()

    def test_zero_or_missing_source_timeout_communicates_without_wall_clock_limit(self):
        for source in ({'id':'fixture','timeout_seconds':0},{'id':'fixture'}):
            (self.store.data_dir/'providers.json').write_text(json.dumps({'schema_version':1,'providers':[source]}))
            process=MagicMock();process.returncode=0;process.poll.return_value=0
            process.communicate.return_value=(json.dumps({'ok':True,'plan':{'notes':[]}}),None)
            with patch.object(auto_module.subprocess,'Popen',return_value=process):
                self.auto._model({'provider':'fixture'})
            self.assertIsNone(process.communicate.call_args.kwargs['timeout'])

    def test_source_600_seconds_gets_630_total_without_changing_worker_schema(self):
        (self.store.data_dir/'providers.json').write_text(json.dumps({'schema_version':1,'providers':[{'id':'fixture','timeout_seconds':600}]}))
        process=MagicMock();process.returncode=0
        process.poll.return_value=0
        process.communicate.return_value=(json.dumps({'ok':True,'plan':{'notes':[]}}),None)
        request={'provider':'fixture','data_dir':str(self.store.data_dir),'synthetic':'no API'}
        with patch.object(auto_module.subprocess,'Popen',return_value=process):
            self.auto._model(request)
        sent=process.communicate.call_args
        self.assertEqual(sent.kwargs['timeout'],630)
        self.assertEqual(json.loads(sent.args[0]),request)
        self.assertIsNone(self.auto.process)

    def test_batch_timeout_uses_own_data_dir_and_explicit_short_timeout_is_bounded(self):
        import providers
        wrong=self.root/'wrong-data';wrong.mkdir()
        (wrong/'providers.json').write_text(json.dumps({'schema_version':1,'providers':[{'id':'fixture','timeout_seconds':1}]}))
        with patch.object(providers,'_DATA',wrong):
            self.assertIsNone(self.auto._batch_timeout({'provider':'fixture'}))
        for seconds,expected in ((0,None),(1,150),(120,150),(121,151),(300,330),(600,630)):
            (self.store.data_dir/'providers.json').write_text(json.dumps({'schema_version':1,'providers':[{'id':'fixture','timeout_seconds':seconds}]}))
            self.assertEqual(self.auto._batch_timeout({'provider':'fixture'}),expected)

    def test_invalid_timeout_does_not_start_process_and_timeout_still_cleans_up(self):
        for seconds in (True,-1,0.5,601,'600',float('nan'),float('inf')):
            (self.store.data_dir/'providers.json').write_text(json.dumps({'schema_version':1,'providers':[{'id':'fixture','timeout_seconds':seconds}]}))
            with patch.object(auto_module.subprocess,'Popen') as launch:
                with self.assertRaises(ValueError):self.auto._model({'provider':'fixture'})
                launch.assert_not_called()
        (self.store.data_dir/'providers.json').write_text(json.dumps({'schema_version':1,'providers':[{'id':'fixture','timeout_seconds':1}]}))
        process=MagicMock();process.communicate.side_effect=subprocess.TimeoutExpired('synthetic',150)
        with patch.object(auto_module.subprocess,'Popen',return_value=process),patch.object(self.auto,'_kill') as kill:
            with self.assertRaises(subprocess.TimeoutExpired):self.auto._model({'provider':'fixture'})
            kill.assert_called_once_with(process)
        self.assertIsNone(self.auto.process)


if __name__=='__main__':unittest.main(verbosity=2)
