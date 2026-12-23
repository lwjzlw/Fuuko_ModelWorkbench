"""Two actual local worker processes, synthetic payloads, no provider/API IO."""
from pathlib import Path
import json
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import server


class DelegationHostTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='mw-delegation-host-')
        root=Path(self.temp.name)
        self.project_dir=root/'project'
        self.project_dir.mkdir()
        self.app=server.Workbench(root/'data',worker=ROOT/'tests'/'delegation_fake_worker.py')
        self.execute_threads=[]
        self.delegation_threads=[]
        original_execute=self.app.execute
        def tracked_execute(*args):
            self.execute_threads.append(threading.current_thread())
            return original_execute(*args)
        self.app.execute=tracked_execute
        original_delegation=self.app._handle_delegation_safely
        def tracked_delegation(*args):
            self.delegation_threads.append(threading.current_thread())
            return original_delegation(*args)
        self.app._handle_delegation_safely=tracked_delegation
        self.app.provider=lambda *args:None
        self.project=self.app.store.add_project('Synthetic',self.project_dir)
        self.chat=self.app.store.create_chat(self.project['id'],'synthetic-fixture','exact-model')
        self.app.store.save_memory(self.project['id'],'synthetic-fixture','exact-model','model','PRIVATE_MEMORY_CANARY')

    def tearDown(self):
        for run in list(self.app.runs.values()):
            if run.get('process') is not None and run['process'].poll() is None:
                run['process'].terminate()
                run['process'].wait(timeout=5)
            if run['id'].startswith('dummy-'):
                run['status']='complete'
        self.wait_for(lambda:not any(r['status']=='running' for r in self.app.runs.values()),timeout=8)
        # A published terminal status precedes the final local recall sync.
        # Wait for the actual owned thread before deleting its synthetic DB.
        for thread in list(self.execute_threads):
            thread.join(timeout=8)
            self.assertFalse(thread.is_alive())
        # The independent delegation handler can still be reading its terminal
        # record after both worker threads finish. Own it until its DB closes.
        for thread in list(self.delegation_threads):
            thread.join(timeout=8)
            self.assertFalse(thread.is_alive())
        self.app.auto_memory.stop()
        self.temp.cleanup()

    @staticmethod
    def wait_for(predicate,timeout=8):
        deadline=time.monotonic()+timeout
        while time.monotonic()<deadline:
            if predicate():return True
            time.sleep(.03)
        return bool(predicate())

    def launch(self,text='ROUND_TRIP',mode='full'):
        result=self.app.send({'chat_id':self.chat['id'],'provider':'synthetic-fixture',
                              'model':'exact-model','mode':mode,'text':text})
        return self.app.runs[result['run_id']]

    def complete(self,run):
        self.assertTrue(self.wait_for(lambda:run['status']!='running'),run)
        self.assertEqual(run['status'],'complete',run.get('final_content'))
        return json.loads(run['final_content'])

    def test_two_process_roundtrip_saved_result_and_isolated_child_context(self):
        parent=self.launch()
        result=self.complete(parent)
        self.assertEqual(result['status'],'returned')
        self.assertFalse(result['isError'])
        self.assertEqual(result['charged_steps'],3)
        child_payload=json.loads(result['result'])
        self.assertEqual(child_payload['depth'],1)
        self.assertFalse(child_payload['delegation_enabled'])
        self.assertFalse(child_payload['broker_present'])
        self.assertFalse(child_payload['elevated'])
        self.assertEqual(child_payload['native_turns'],[])
        self.assertIn('EXPLICIT_SENTINEL',child_payload['package'])
        self.assertNotIn('PRIVATE_MEMORY_CANARY',child_payload['package'])
        child=self.app.runs[result['child_run_id']]
        self.assertNotEqual(parent['process'].pid,child['process'].pid)
        self.assertIsNotNone(child['process'].poll())
        record=self.app.delegations.store.get(result['id'])
        self.assertEqual(record['delivery_state'],'delivered')
        self.assertEqual(record['parent_acceptance'],'pending')
        with self.app.store._connection() as db:
            row=db.execute('SELECT origin FROM chats WHERE id=?',(result['child_chat_id'],)).fetchone()
            self.assertEqual(row['origin'],'delegation')
            messages=db.execute('SELECT origin,status FROM messages WHERE chat_id=?',(result['child_chat_id'],)).fetchall()
            self.assertTrue(all(m['origin']=='delegation' for m in messages))
            count=db.execute('SELECT COUNT(*) FROM recall_documents WHERE chat_id=?',(result['child_chat_id'],)).fetchone()[0]
            self.assertEqual(count,0)

    def test_evidence_bridge_reads_only_owned_public_child_receipts(self):
        from delegation_client import reply_path
        parent=self.launch(); result=self.complete(parent)
        child=self.app.runs[result['child_run_id']]
        self.app.store.save_tools(child['message_id'],[{'name':'read_file','arguments':{'path':'fixture.txt'},
            'call_id':'child-read','status':'complete','result':{'ok':True,'result':{'content':'VERIFIED_CHILD_EVIDENCE'}}}])
        request={'data_dir':str(self.app.data_dir),'run_id':parent['id'],'project_id':self.project['id'],
                 'provider':'synthetic-fixture','model':'exact-model','mode':'full','max_steps':8,
                 'source_fingerprint':'fixture','delegation_enabled':True}
        args={'delegation_id':result['id'],'source':'evidence','call_id':'child-read','limit':1000}
        self.app._handle_delegation(parent,request,{'action':'read','call_id':'read-evidence','arguments':args,'step':2})
        answer=json.loads(reply_path(request,'read-evidence','read').read_text(encoding='utf-8'))['result']
        self.assertIn('VERIFIED_CHILD_EVIDENCE',answer['content'])
        self.assertEqual(answer['message_id'],child['message_id'])
        self.assertEqual(answer['read_arguments']['source'],'evidence')
        other=self.app.store.create_chat(self.project['id'],'synthetic-fixture','exact-model')
        self.app._handle_delegation(dict(parent,chat_id=other['id']),request,
            {'action':'read','call_id':'forged-evidence','arguments':args,'step':2})
        refused=json.loads(reply_path(request,'forged-evidence','read').read_text(encoding='utf-8'))
        self.assertIn('error',refused)
        self.assertNotIn('VERIFIED_CHILD_EVIDENCE',json.dumps(refused))

    def test_duplicate_wire_call_has_one_child_and_reuses_saved_result(self):
        result=self.complete(self.launch('REPLAY'))
        self.assertTrue(result['same_replay'])
        self.assertEqual(len(self.app.delegations.list_for_chat(self.chat['id'])),1)
        self.assertEqual(len(self.app.runs),2)

    def test_failed_child_returns_error_semantics_to_parent(self):
        result=self.complete(self.launch('CHILD_FAIL'))
        self.assertEqual(result['status'],'failed')
        self.assertTrue(result['isError'])
        self.assertIn('SYNTHETIC_CHILD_FAILURE',result['result'])

    def test_read_parent_cannot_launch_child(self):
        result=self.complete(self.launch(mode='read'))
        self.assertEqual(result['code'],'delegation_denied')
        self.assertEqual(self.app.delegations.list_for_chat(self.chat['id']),[])
        self.assertEqual(len(self.app.runs),1)

    def test_waiting_parent_yields_slot_so_child_runs_when_others_are_busy(self):
        self.app.slots.exec_limit=3
        # Two other runs + this parent fill all 3 execution slots. The parent
        # waiting on delegate_task gives its slot to the child instead of failing.
        for number in range(2):
            identity='dummy-'+str(number)
            self.app.runs[identity]={'id':identity,'chat_id':'another-chat-'+str(number),'status':'running','process':None}
        result=self.complete(self.launch())
        self.assertEqual(result['status'],'returned')
        self.assertEqual(len(self.app.runs),4)
        with self.app.lock:
            self.assertFalse(self.app.runs[result['child_run_id']].get('waiting_calls'))
        self.assertEqual(self.app._executing_count(),2)

    def test_child_queues_until_a_slot_frees(self):
        self.app.slots.exec_limit=3
        for number in range(3):
            identity='dummy-'+str(number)
            self.app.runs[identity]={'id':identity,'chat_id':'another-chat-'+str(number),'status':'running','process':None}
        self.app.runs['dummy-2']['waiting_calls']={'x'}  # lets send() pass: 2 executing
        parent=self.launch()
        self.app.runs['dummy-2']['waiting_calls']=set()  # now 3 executing, parent yields -> still 3
        self.assertTrue(self.wait_for(lambda:any('排队等待执行名额' in e.get('text','') for e in parent['events'])))
        self.assertFalse(any(r.get('parent_run_id')==parent['id'] for r in self.app.runs.values()))
        self.app.runs['dummy-2']['status']='complete'
        result=self.complete(parent)
        self.assertEqual(result['status'],'returned')

    def test_new_send_fails_fast_while_queue_is_nonempty(self):
        from run_slots import RunSlots
        slots=self.app.slots
        slots.exec_limit=3
        slots._tickets.append(-1)
        try:
            with self.assertRaises(ValueError) as caught:
                self.launch()
            self.assertIn('排队',str(caught.exception))
        finally:
            slots._tickets.remove(-1)

    def test_source_configuration_change_rejects_before_child_start(self):
        # Pre-send compaction also checks the binding. Change it at the actual
        # child boundary, not after an assumed number of fingerprint reads.
        def fingerprint(*args):
            return 'changed' if any(r.get('process') is not None for r in self.app.runs.values()) else 'original'
        with patch.object(self.app,'_source_fingerprint',side_effect=fingerprint):
            result=self.complete(self.launch())
        self.assertIn('来源配置已变化',result['exception'])
        self.assertEqual(len(self.app.runs),1)

    def test_parent_cancel_cascades_to_actual_child_process(self):
        parent=self.launch('CHILD_HANG')
        self.assertTrue(self.wait_for(lambda:any(r.get('parent_run_id')==parent['id'] and r.get('process') is not None
                                               for r in self.app.runs.values())))
        child=next(r for r in self.app.runs.values() if r.get('parent_run_id')==parent['id'])
        self.app.cancel(parent['id'])
        self.assertTrue(self.wait_for(lambda:parent['status']!='running' and child['status']!='running'))
        self.assertEqual(parent['status'],'cancelled')
        self.assertEqual(child['status'],'cancelled')
        self.assertIsNotNone(child['process'].poll())
        self.assertIsNotNone(parent['process'].poll())
        # The delegation thread settles the record after the child run ends;
        # wait for that bounded step instead of racing the published run status.
        records=lambda:self.app.delegations.list_for_chat(self.chat['id'])
        self.assertTrue(self.wait_for(lambda:records()[0]['status']!='stopping',timeout=5),records())
        record=records()[0]
        self.assertTrue(record['parent_cancelled'])
        self.assertEqual(record['status'],'cancelled')

    def test_persistence_failure_stops_parent_instead_of_continuing(self):
        with patch.object(self.app.delegations.store,'finish',side_effect=OSError('synthetic disk failure')):
            parent=self.launch()
            self.assertTrue(self.wait_for(lambda:parent['status']!='running'))
        self.assertEqual(parent['status'],'error')
        self.assertIn('父任务停止',parent['final_content'])
        child=next(r for r in self.app.runs.values() if r.get('parent_run_id')==parent['id'])
        self.assertIsNotNone(child['process'].poll())


class DelegationHostTeardownTests(unittest.TestCase):
    def test_cleanup_waits_for_owned_delegation_thread_with_open_database(self):
        held=threading.Event(); release=threading.Event(); join_entered=threading.Event()
        cleanup_started=threading.Event(); teardown_errors=[]
        def handler(app,*args):
            with app.delegations.store.connection() as db:
                db.execute('SELECT COUNT(*) FROM delegations').fetchone()
                held.set()
                release.wait(10)
        fixture=DelegationHostTests()
        with patch.object(server.Workbench,'_handle_delegation_safely',handler):
            fixture.setUp()
        thread=threading.Thread(target=fixture.app._handle_delegation_safely,name='delegation-cleanup-fixture')
        thread.start()
        original_join=thread.join
        original_cleanup=fixture.temp.cleanup
        def joined(timeout=None):
            join_entered.set()
            original_join(timeout)
        def cleaned():
            cleanup_started.set()
            original_cleanup()
        def teardown():
            try:
                fixture.tearDown()
            except BaseException as error:
                teardown_errors.append(error)
        cleanup_thread=threading.Thread(target=teardown,name='delegation-cleanup-test')
        try:
            self.assertTrue(held.wait(5))
            with patch.object(thread,'join',side_effect=joined), patch.object(fixture.temp,'cleanup',side_effect=cleaned):
                cleanup_thread.start()
                self.assertTrue(join_entered.wait(5),'teardown must join the actual delegation handler')
                self.assertFalse(cleanup_started.is_set(),'cleanup raced an owned database reader')
                release.set()
                cleanup_thread.join(timeout=8)
            self.assertFalse(cleanup_thread.is_alive())
            self.assertEqual(teardown_errors,[])
            self.assertTrue(cleanup_started.is_set())
        finally:
            release.set()
            original_join(8)
            if cleanup_thread.ident is not None:
                cleanup_thread.join(timeout=8)
            fixture.app.auto_memory.stop()
            if teardown_errors:
                fixture.temp._finalizer.detach()  # preserve a failed fixture


if __name__ == '__main__':
    unittest.main()
