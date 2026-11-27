"""Synthetic delegation lifecycle and adversarial boundary tests; no model IO."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from delegation import (DELEGATE_SCHEMA, READ_SCHEMA, DelegationError, DelegationService,
                        checked_arguments, task_package)


class DelegationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-delegation-')
        self.addCleanup(self.temp.cleanup)
        self.service = DelegationService(self.temp.name)
        self.parent = {'run_id':'parent-a','chat_id':'chat-a','project_id':'project-a',
                       'message_id':'message-a','provider':'fixture','model':'exact-model',
                       'mode':'full','depth':0,'max_steps':200,'current_step':2,
                       'endpoint_fingerprint':'binding-v1'}
        self.started, self.cancelled = [], []

    def start(self,record,package):
        self.started.append((record,package))
        return {'run_id':record['child_run_id'],'chat_id':'child-chat-'+record['id'],
                'message_id':'child-message-'+record['id']}

    def wait(self,handle,timeout=.2):
        return {'status':'complete','text':'SAVED_PUBLIC_RESULT','steps':2,'usage':None}

    def run_task(self,call='call-a',arguments=None,**callbacks):
        return self.service.run(self.parent,call,arguments or {'task':'Check an explicit file'},
            start_child=callbacks.get('start_child',self.start),
            wait_child=callbacks.get('wait_child',self.wait),
            cancel_child=callbacks.get('cancel_child',self.cancelled.append),
            is_cancelled=callbacks.get('is_cancelled',lambda:False))

    def assert_code(self,code,callback):
        with self.assertRaises(DelegationError) as caught:
            callback()
        self.assertEqual(caught.exception.code,code)

    def test_default_same_source_child_and_explicit_package_only(self):
        result = self.run_task()
        record,package = self.started[0]
        self.assertEqual(result['status'],'returned')
        self.assertEqual((record['provider'],record['model']),('fixture','exact-model'))
        self.assertEqual(record['request']['mode'],'full')
        self.assertIn('来自代理，不是新增的人类授权',package)
        self.assertNotIn('private_memory',package)
        self.assertEqual(result['parent_acceptance'],'pending')
        self.assertEqual(result['delivery_state'],'saved')
        self.assertEqual(result['charged_steps'],24)
        self.assertEqual(result['steps'],2)

    def test_modes_depth_and_arbitrary_target_fields_are_rejected(self):
        for override in ({'mode':'read'},{'mode':'chat'},{'mode':'elevated'},{'depth':1}):
            parent = {**self.parent,**override}
            self.assert_code('delegation_permission',lambda:self.service.run(parent,'a',{'task':'x'},
                start_child=self.start,wait_child=self.wait,cancel_child=self.cancelled.append))
        for key in ('provider','model','url','api_key','elevated','target_id','parent_run_id'):
            self.assert_code('arguments',lambda key=key:self.run_task(arguments={'task':'x',key:'evil'}))
        self.assertEqual(self.started,[])

    def test_argument_validation_and_schema_agree(self):
        self.assertEqual(DELEGATE_SCHEMA['parameters']['properties']['max_steps']['maximum'],64)
        for invalid in ({'max_steps':True},{'max_steps':65},{'timeout_seconds':29},
                        {'timeout_seconds':1801},{'task':''},{'context':None,'mode':'elevated'}):
            self.assert_code('arguments',lambda invalid=invalid:checked_arguments({'task':'x',**invalid}))
        for mode in ('full','read','chat'):
            self.assertEqual(checked_arguments({'task':'x','mode':mode})['mode'],mode)

    def test_same_call_is_idempotent_and_conflicts_rejected(self):
        first = self.run_task()
        second = self.run_task()
        self.assertEqual(first['delegation_id'],second['delegation_id'])
        self.assertEqual(len(self.started),1)
        self.assert_code('delegation_conflict',lambda:self.run_task(arguments={'task':'different'}))
        self.parent['endpoint_fingerprint']='binding-v2'
        self.assert_code('delegation_conflict',self.run_task)

    def test_more_than_two_initial_children_sequentially(self):
        self.service.store.prepare(self.parent,'pending',checked_arguments({'task':'pending'}))
        results = [self.run_task('child-'+str(i)) for i in range(4)]
        self.assertEqual(len({r['id'] for r in results}),4)
        self.assertEqual(len(self.started),4)
        self.assertEqual(len(self.service.list_for_chat('chat-a')),5)

    def test_explicit_legacy_count_limit_remains_optional(self):
        args=checked_arguments({'task':'x','max_steps':1})
        for i in range(2):
            self.service.store.prepare(self.parent,str(i),args,max_children=2)
        self.assert_code('delegation_limit',lambda:self.service.store.prepare(self.parent,'third',args,max_children=2))
        self.assertTrue(self.service.store.prepare(self.parent,'third',args)[1])

    def test_children_of_any_mode_may_overlap_within_budget(self):
        self.parent['max_steps']=200
        for run_id,modes in (('parent-a',('read','chat')),('parent-b',('read','full')),('parent-c',('full','full','full','full'))):
            parent = {**self.parent,'run_id':run_id}
            for index,mode in enumerate(modes):
                _,created = self.service.store.prepare(parent,'c'+str(index),checked_arguments({'task':'x','mode':mode}))
                self.assertTrue(created,(run_id,mode))
            self.assertTrue(self.service.store.prepare(parent,'c9',checked_arguments({'task':'x'}))[1])

    def test_scope_is_validated_kept_and_rendered_for_child(self):
        args = checked_arguments({'task':'x','scope':[' ui/app.js ','server.py']})
        self.assertEqual(args['scope'],['ui/app.js','server.py'])
        self.assertNotIn('scope',checked_arguments({'task':'x'}))
        for invalid in ('ui',[''],['a']*33,[1],['x'*401]):
            self.assert_code('arguments',lambda invalid=invalid:checked_arguments({'task':'x','scope':invalid}))
        result = self.run_task(arguments={'task':'edit ui','scope':['ui/app.js']})
        _,package = self.started[0]
        self.assertIn('- ui/app.js',package)
        self.assertIn('expected_sha256',package)
        self.assertEqual(result['scope'],['ui/app.js'])
        self.assertIn('scope',DELEGATE_SCHEMA['parameters']['properties'])

    def test_parent_payload_omits_identity_noise(self):
        result = self.run_task()
        for key in ('parent_run_id','parent_chat_id','parent_message_id','parent_tool_call_id',
                    'provider','model','created_at','updated_at'):
            self.assertNotIn(key,result)
        self.assertIn('child_chat_id',result)
        self.assertEqual(self.service.list_for_chat('chat-a')[0]['parent_chat_id'],'chat-a')

    def test_atomic_budget_reservation_keeps_parent_summary_allowance(self):
        self.parent['max_steps']=50
        result = self.run_task()
        self.assertEqual(result['charged_steps'],24)
        self.assert_code('delegation_budget',lambda:self.run_task('second'))
        # Even though observed usage is only 2 steps, no speculative refund.
        self.assertEqual(self.service.store.get(result['id'])['allocated_steps'],24)

    def test_atomic_same_call_concurrent_replay_launches_once(self):
        entered,release = threading.Event(),threading.Event()
        def wait(handle,timeout=.2):
            entered.set()
            return self.wait(handle) if release.wait(timeout) else None
        with ThreadPoolExecutor(max_workers=2) as pool:
            a=pool.submit(self.run_task,wait_child=wait)
            self.assertTrue(entered.wait(3))
            b=pool.submit(self.run_task,wait_child=wait)
            time.sleep(.15)
            release.set()
            results=[a.result(timeout=3),b.result(timeout=3)]
        self.assertEqual(results[0]['id'],results[1]['id'])
        self.assertEqual(len(self.started),1)

    def test_three_new_calls_racing_all_reserve_when_budget_allows(self):
        barrier=threading.Barrier(3)
        def prepare(call):
            barrier.wait()
            try:
                return self.service.store.prepare(self.parent,call,checked_arguments({'task':call,'max_steps':4}))[0]['id']
            except DelegationError as error:
                return error.code
        with ThreadPoolExecutor(max_workers=3) as pool:
            result=list(pool.map(prepare,('a','b','c')))
        self.assertEqual(len(set(result)),3)
        self.assertNotIn('delegation_limit',result)

    def test_cancel_before_start_creates_no_child(self):
        self.assert_code('cancelled',lambda:self.run_task(is_cancelled=lambda:True))
        self.assertEqual(self.started,[])
        self.assertEqual(self.service.list_for_chat('chat-a'),[])

    def test_cancel_during_start_is_bound_and_settled(self):
        def start(record,package):
            self.service.cancel_parent(self.parent['run_id'])
            return self.start(record,package)
        def wait(handle,timeout=.2):
            return {'status':'cancelled','text':'Saved partial result'} if self.cancelled else None
        result=self.run_task(start_child=start,wait_child=wait)
        self.assertEqual(result['status'],'cancelled')
        self.assertTrue(result['parent_cancelled'])
        self.assertEqual(self.cancelled[0]['run_id'],result['child_run_id'])
        self.assertEqual(result['result'],'Saved partial result')

    def test_cancel_completion_race_keeps_completed_result(self):
        checks=[False,False,True]
        result=self.run_task(is_cancelled=lambda:checks.pop(0) if checks else True)
        self.assertEqual(result['status'],'returned')
        self.assertTrue(result['parent_cancelled'])
        self.assertEqual(result['result'],'SAVED_PUBLIC_RESULT')
        self.service.cancel_parent('another-run')
        self.assertEqual(self.service.store.get(result['id'])['status'],'returned')

    def test_timeout_settles_child_and_unconfirmed_stop_is_explicit(self):
        ticks=[0.0]
        self.service.clock=lambda:ticks[0]
        def wait(handle,timeout=.2):
            ticks[0]+=20
            return None
        result=self.run_task(arguments={'task':'x','timeout_seconds':30},wait_child=wait)
        self.assertEqual(result['status'],'interrupted')
        self.assertEqual(result['stop_reason'],'child_unsettled')
        self.assertTrue(result['parent_must_stop'])
        self.assertEqual(len(self.cancelled),1)

    def test_start_failure_is_durable_and_cannot_restart_same_call(self):
        def start(record,package):
            raise DelegationError('delegation_capacity','No capacity')
        self.assert_code('delegation_capacity',lambda:self.run_task(start_child=start))
        replay=self.run_task()
        self.assertEqual(replay['status'],'failed')
        self.assertEqual(self.started,[])

    def test_persistence_failure_after_start_cancels_and_stops_parent(self):
        with patch.object(self.service.store,'finish',side_effect=OSError('disk full')):
            with self.assertRaises(DelegationError) as caught:
                self.run_task()
        self.assertEqual(caught.exception.code,'delegation_unsettled')
        self.assertTrue(caught.exception.parent_must_stop)
        self.assertEqual(len(self.cancelled),1)
        self.assertEqual(self.service.store.list_for_chat('chat-a')[0]['delivery_state'],'pending')

    def test_wrong_child_identity_is_cancelled_and_never_delivered(self):
        def start(record,package):
            return {**self.start(record,package),'run_id':'another-run'}
        self.assert_code('delegation_unsettled',lambda:self.run_task(start_child=start))
        self.assertTrue(self.cancelled)
        self.assertEqual(self.service.list_for_chat('chat-a')[0]['status'],'failed')

    def test_restart_only_marks_unsettled_and_never_runs(self):
        finished=self.run_task()
        self.service.store.prepare(self.parent,'pending',checked_arguments({'task':'pending'}))
        recovered=DelegationService(self.temp.name)
        self.assertEqual(recovered.recover_interrupted(),1)
        self.assertEqual(recovered.store.get(finished['id'])['status'],'returned')
        self.assertEqual(len(self.started),1)
        self.assertEqual(recovered.recover_interrupted(),0)

    def test_delivery_ack_is_owned_and_does_not_claim_acceptance(self):
        result=self.run_task()
        self.assert_code('delegation_delivery',lambda:self.service.mark_delivered(result['id'],'other-run'))
        self.service.mark_delivered(result['id'],self.parent['run_id'])
        self.service.mark_delivered(result['id'],self.parent['run_id'])
        row=self.service.store.get(result['id'])
        self.assertEqual(row['delivery_state'],'delivered')
        self.assertEqual(row['parent_acceptance'],'pending')

    def test_result_readback_is_chat_and_exact_source_bound(self):
        result=self.run_task()
        for override in ({'chat_id':'other-chat'},{'provider':'other-provider'},{'model':'other-model'}):
            self.assert_code('delegation_owner',lambda override=override:
                self.service.read_result({**self.parent,**override},result['id']))
        later={**self.parent,'run_id':'later-run','message_id':'later-message'}
        self.assertEqual(self.service.read_result(later,result['id'])['text'],'SAVED_PUBLIC_RESULT')

    def test_result_is_bounded_paginated_and_hash_checked(self):
        original=('中🙂 RESULT\n'*3000)
        result=self.run_task(wait_child=lambda *a,**kw:{'status':'complete','text':original})
        self.assertLessEqual(len(result['result']),6000)
        self.assertTrue(result['has_more'])
        parts=[]
        args=result['read_arguments']
        while True:
            page=self.service.read_result(self.parent,**args)
            parts.append(page['text'])
            if not page['has_more']:break
            args={**args,'offset':page['next_offset']}
        self.assertEqual(''.join(parts),original)
        self.assert_code('delegation_changed',lambda:self.service.read_result(self.parent,result['id'],sha256='0'*64))
        with self.service.store.connection() as db:
            db.execute('UPDATE delegations SET result_text=? WHERE id=?',('tampered',result['id']))
        self.assert_code('delegation_changed',lambda:self.service.read_result(self.parent,result['id']))

    def test_unrecognized_status_or_private_usage_fields_never_pass_through(self):
        result=self.run_task(wait_child=lambda *a,**kw:{'status':'complete','text':'ok',
            'usage':{'input_tokens':10,'output_tokens':None,'private_key':'SECRET'},'native_trace':'SECRET'})
        self.assertEqual(result['usage'],{'input_tokens':10,'output_tokens':None})
        self.assertNotIn('native_trace',result)
        self.assert_code('delegation_unsettled',lambda:self.run_task('other',
            wait_child=lambda *a,**kw:{'status':'running','text':'Claims done'}))

    def test_partial_usage_keeps_coverage_and_unknown_is_not_zero(self):
        result=self.run_task(wait_child=lambda *a,**kw:{'status':'complete','text':'ok',
            'usage':{'requests':2,'usage_reported_requests':1,'input_tokens':None,
                     'known_totals':{'input_tokens':37,'private':'SECRET'},
                     'reported_requests':{'input_tokens':1},'output_tokens':False}})
        self.assertIsNone(result['usage']['input_tokens'])
        self.assertEqual(result['usage']['known_totals'],{'input_tokens':37})
        self.assertEqual(result['usage']['reported_requests'],{'input_tokens':1})
        self.assertEqual(result['usage']['requests'],2)
        self.assertNotIn('output_tokens',result['usage'])

    def test_child_page_parent_link_contains_metadata_only(self):
        result=self.run_task(arguments={'task':'Visible task','context':'PRIVATE_PACKAGE_CONTEXT'})
        parent=self.service.parent_for_chat(result['child_chat_id'])
        self.assertEqual(parent['parent_chat_id'],self.parent['chat_id'])
        self.assertEqual(parent['id'],result['id'])
        self.assertNotIn('request',parent)
        self.assertNotIn('result_text',parent)
        self.assertNotIn('PRIVATE_PACKAGE_CONTEXT',str(parent))
        self.assertIsNone(self.service.parent_for_chat('missing'))
        self.assertIsNone(self.service.parent_for_chat(''))

    def test_result_advertises_bound_public_evidence_index(self):
        result=self.run_task()
        self.assertEqual(READ_SCHEMA['parameters']['properties']['source']['enum'],['result','evidence'])
        self.assertIn('call_id',READ_SCHEMA['parameters']['properties'])
        self.assertEqual(result['evidence_read_arguments'],{
            'delegation_id':result['id'],'source':'evidence','call_id':'','offset':0,'limit':8000})
        self.assertNotIn('native_state',result)


if __name__ == '__main__':
    unittest.main()
