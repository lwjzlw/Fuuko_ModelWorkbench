"""Count-free delegation, bounded resources; isolated synthetic worker, no API."""
import contextlib
import io
import json
import threading
import time
import unittest
from unittest.mock import patch
from test_delegation_worker import DelegationWorkerTests
import worker
from native_tools import NativeTools, ToolError

class CountFreeWorkerTests(DelegationWorkerTests):
    @staticmethod
    def calls(n):
        return [{'id':'child-'+str(i),'name':'delegate_task','arguments':
                 {'task':str(i),'mode':'full','scope':['file-'+str(i)],'max_steps':1}} for i in range(n)]

    def test_three_and_five_same_batch_are_budgeted_bounded_and_all_observed(self):
        for n in (3,5):
            active,peak=[0],[0]; lock=threading.Lock(); seen=[]; observed=[]
            rendezvous=threading.Barrier(3)
            def fake(req,emit,name,args,identity,step):
                with lock:
                    active[0]+=1;peak[0]=max(peak[0],active[0]);seen.append(identity)
                if int(identity.split('-')[-1])<3:rendezvous.wait(timeout=5)
                time.sleep(.02)
                with lock:active[0]-=1
                return {'charged_steps':1,'status':'returned','result':identity}
            calls=self.calls(n)
            class Session:
                def __init__(self,**kwargs):self.index=0
                def step(self,**kwargs):
                    self.index+=1
                    if self.index==1:return {'text':'','calls':calls}
                    observed.extend(json.loads(r['content']) for r in kwargs['tool_results'])
                    return {'text':'done','calls':[]}
            with patch('delegation_client.call',side_effect=fake),contextlib.redirect_stdout(io.StringIO()):
                worker.run({**self.request,'max_steps':30},session_factory=Session)
            self.assertEqual(peak[0],3);self.assertEqual(len(seen),n);self.assertEqual(len(observed),n)
            self.assertEqual([r['result']['result'] for r in observed],[c['id'] for c in calls])

    def test_budget_rejects_before_submission_and_keeps_parent_reserve(self):
        started=[]
        def fake(req,emit,name,args,identity,step):
            started.append(identity);return {'charged_steps':1,'status':'returned'}
        with patch('delegation_client.call',side_effect=fake):
            outputs=worker.parallel_delegations({'max_steps':7},lambda *a,**k:None,self.calls(5),{'delegate_task':{}},1,charged_steps=1)
        self.assertEqual(len(started),3)
        self.assertEqual([outputs['child-'+str(i)][1].code for i in (3,4)],['delegation_budget']*2)

    def test_unsettled_wave_never_starts_next_wave(self):
        started=[]
        def fake(req,emit,name,args,identity,step):
            started.append(identity)
            return {'charged_steps':1,'status':'interrupted','parent_must_stop':identity=='child-0'}
        with patch('delegation_client.call',side_effect=fake):
            result=worker.parallel_delegations({'max_steps':30},lambda *a,**k:None,self.calls(6),{'delegate_task':{}},1)
        self.assertEqual(len(started),3)
        self.assertTrue(all(result['child-'+str(i)][1] for i in range(3,6)))

    def test_all_five_receipts_attempted_even_first_save_fails(self):
        saved=[]; original=NativeTools.record_tool_receipt
        def save(tools,name,args,payload,identity):
            saved.append(identity)
            if identity=='child-0':raise OSError('fixture save failure')
            return original(tools,name,args,payload,identity)
        with patch('delegation_client.call',side_effect=lambda *a,**k:{'charged_steps':1,'status':'returned'}),patch.object(NativeTools,'record_tool_receipt',save):
            with self.assertRaises(OSError):
                self.run_worker({**self.request,'max_steps':30},[{'text':'','calls':self.calls(5)},{'text':'done','calls':[]}])
        self.assertEqual(saved,['child-'+str(i) for i in range(5)])

    def test_overlap_in_later_pair_not_just_first_two(self):
        calls=self.calls(4)
        calls[2]['arguments']['scope']=['src']
        calls[3]['arguments']['scope']=['src/a.py']
        self.assertEqual(worker.scope_overlap(calls),['src/a.py'])
        self.assertEqual(worker.scope_overlap([]),[])

    def test_duplicate_ids_rejected_before_any_launch(self):
        calls=self.calls(3);calls[2]['id']=calls[0]['id']
        with patch('delegation_client.call') as launch:
            with self.assertRaises(ToolError):self.run_worker({**self.request,'max_steps':30},[{'text':'','calls':calls}])
        launch.assert_not_called()

if __name__=='__main__':unittest.main()
