"""Real SQLite/service revision checks with synthetic child callbacks; no model IO."""
from concurrent.futures import ThreadPoolExecutor
import copy
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from delegation import (DelegationError, DelegationService, REVISE_SCHEMA,
                        NON_EVIDENCE_TOOLS, checked_revision, task_package)
from delegation_store import DelegationStore


class RevisionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-revision-')
        self.addCleanup(self.temp.cleanup)
        self.service = DelegationService(self.temp.name)
        self.parent = {'run_id':'parent','chat_id':'chat','project_id':'project','message_id':'message',
                       'provider':'fixture','model':'exact','mode':'full','depth':0,'max_steps':200,
                       'current_step':2,'endpoint_fingerprint':'endpoint'}
        self.started,self.cancelled = [],[]

    def start(self,record,package):
        self.started.append((copy.deepcopy(record),package))
        return {'run_id':record['child_run_id'],'chat_id':'chat-'+record['id'],'message_id':'msg-'+record['id']}

    def wait(self,handle,timeout=.2):
        return {'status':'complete','text':'public result','steps':1,'revision_safe':True}

    def callbacks(self,**overrides):
        return {'start_child':self.start,'wait_child':self.wait,'cancel_child':self.cancelled.append,**overrides}

    def original(self,call='original',**arguments):
        return self.service.run(self.parent,call,{'task':'Original task','context':'Explicit context',
            'scope':['src/a.py'],'mode':'full','max_steps':24,**arguments},**self.callbacks())

    def review(self,result,verdict='needs_revision'):
        return self.service.review(self.parent,{'delegation_id':result['id'],'result_sha256':result['sha256'],
            'verdict':verdict,'note':'Test failed; fix this case'},verify_evidence=lambda *a:[])

    def revision_args(self,result,**changes):
        return {'delegation_id':result['id'],'result_sha256':result['sha256'],
                'feedback':'Fix edge case and rerun tests',**changes}

    def revise(self,result,call='revise',arguments=None,**callbacks):
        return self.service.revise(self.parent,call,arguments or self.revision_args(result),**self.callbacks(**callbacks))

    def assert_code(self,code,fn):
        with self.assertRaises(DelegationError) as caught:
            fn()
        self.assertEqual(caught.exception.code,code)

    def ready(self):
        result=self.original()
        self.review(result)
        return result

    def test_new_attempt_preserves_old_result_review_and_explicit_material(self):
        old=self.ready()
        before=self.service.store.get(old['id'])
        new=self.revise(old)
        self.assertEqual(before,self.service.store.get(old['id']))
        self.assertNotEqual(new['id'],old['id'])
        self.assertNotEqual(new['child_run_id'],old['child_run_id'])
        self.assertNotEqual(new['child_chat_id'],old['child_chat_id'])
        self.assertEqual((new['revision_of'],new['root_delegation_id'],new['revision_index']),
                         (old['id'],old['id'],1))
        self.assertEqual(new['charged_steps'],12)
        self.assertEqual(new['parent_acceptance'],'pending')
        record,package=self.started[-1]
        for key in ('task','context','mode','scope'):
            self.assertEqual(record['request'][key],before['request'][key])
        for text in ('Original task','Explicit context','Fix edge case','旧失败副本不自动采用',old['sha256']):
            self.assertIn(text,package)
        self.assertNotIn('private_history',record['request'])
        self.assertIn('delegation_revise',NON_EVIDENCE_TOOLS)

    def test_requires_current_review_and_exact_digest(self):
        old=self.original()
        self.assert_code('delegation_revision_review',lambda:self.revise(old))
        self.review(old,'rejected')
        self.assert_code('delegation_revision_review',lambda:self.revise(old))
        self.review(old)
        self.assert_code('delegation_changed',lambda:self.revise(old,arguments=self.revision_args(old,result_sha256='0'*64)))
        with self.service.store.connection() as db:
            db.execute("UPDATE delegations SET result_text='changed' WHERE id=?",(old['id'],))
        self.assert_code('delegation_changed',lambda:self.revise(old))
        self.assertEqual(len(self.started),1)

    def test_owner_parent_run_source_project_and_permission_cannot_change(self):
        old=self.ready()
        for field in ('run_id','chat_id','message_id','provider','model','endpoint_fingerprint','project_id'):
            changed={**self.parent,field:'other'}
            self.assert_code('delegation_owner',lambda changed=changed:self.service.revise(changed,'revise',
                             self.revision_args(old),**self.callbacks()))
        for change in ({'mode':'read'},{'mode':'chat'},{'depth':1}):
            self.assert_code('delegation_permission',lambda change=change:self.service.revise(
                {**self.parent,**change},'revise',self.revision_args(old),**self.callbacks()))
        self.assertEqual(len(self.started),1)

    def test_argument_limits_no_scope_mode_or_source_override(self):
        base={'delegation_id':'d','result_sha256':'a'*64,'feedback':'Fix test'}
        self.assertEqual(checked_revision(base)['max_steps'],12)
        self.assertEqual(checked_revision(base)['timeout_seconds'],300)
        for value in ({'feedback':''},{'feedback':' '},{'feedback':'x'*6001},{'feedback':'a\0b'},
                      {'max_steps':True},{'max_steps':65},{'timeout_seconds':29},{'timeout_seconds':1801},
                      {'result_sha256':'A'*64},{'mode':'full'},{'scope':['a']},{'provider':'evil'},{'task':'new'}):
            self.assert_code('arguments',lambda value=value:checked_revision({**base,**value}))
        self.assertEqual(REVISE_SCHEMA['parameters']['properties']['feedback']['maxLength'],6000)

    def test_summary_is_bounded_explicitly_truncated_and_sha_bound(self):
        text='字'*6500
        old=self.service.run(self.parent,'original',{'task':'x','max_steps':1},
            **self.callbacks(wait_child=lambda *a,**k:{'status':'complete','text':text,'revision_safe':True}))
        self.review(old)
        self.revise(old)
        record,package=self.started[-1]
        self.assertEqual(len(record['request']['revision_result_excerpt']),6000)
        self.assertEqual(record['request']['revision_result_chars'],6500)
        self.assertIn('6000/6500',package)
        self.assertIn('已截断',package)
        self.assertIn(hashlib.sha256(text.encode()).hexdigest(),package)

    def test_once_per_root_without_initial_count_cap(self):
        first=self.ready()
        revision=self.revise(first)
        second=self.original('second')
        self.review(second)
        self.revise(second,'second-revise')
        self.assert_code('delegation_revision_limit',lambda:self.revise(first,'again'))
        self.review(revision)
        self.assert_code('delegation_revision_limit',lambda:self.revise(revision,'chain'))
        third=self.original('third')
        self.review(third)
        self.revise(third,'third-revise')
        self.assert_code('delegation_revision_limit',lambda:self.revise(third,'third-again'))
        self.assertEqual(len(self.started),6)

    def test_all_allocations_are_charged_without_refund_and_parent_reserve(self):
        first=self.ready()
        self.parent['max_steps']=39  # 2 parent + 24 first + 12 revision + 2 reserve = 40.
        self.assert_code('delegation_budget',lambda:self.revise(first))
        self.parent['max_steps']=40
        revised=self.revise(first)
        self.assertEqual(revised['charged_steps'],12)
        self.parent['max_steps']=65  # all attempts 36 + new root24 + parent2 + reserve2 = 64.
        self.original('second')
        self.assertEqual(sum(r['allocated_steps'] for r in self.service.store.list_for_chat('chat')),60)

    def test_same_call_is_idempotent_changed_payload_and_cross_action_conflict(self):
        old=self.ready()
        new=self.revise(old)
        self.assertEqual(new['id'],self.revise(old)['id'])
        self.assertEqual(len(self.started),2)
        self.assert_code('delegation_conflict',lambda:self.revise(old,arguments=self.revision_args(old,feedback='Different')))
        self.assert_code('delegation_conflict',lambda:self.original('revise'))
        self.assert_code('delegation_conflict',lambda:self.revise(old,'original'))

    def test_concurrent_same_call_waits_and_starts_one_attempt(self):
        old=self.ready()
        entered,release=threading.Event(),threading.Event()
        def wait(handle,timeout=.2):
            entered.set()
            return self.wait(handle) if release.wait(timeout) else None
        with ThreadPoolExecutor(max_workers=2) as pool:
            a=pool.submit(self.revise,old,wait_child=wait)
            self.assertTrue(entered.wait(3))
            b=pool.submit(self.revise,old,wait_child=wait)
            time.sleep(.05)
            release.set()
            left,right=a.result(3),b.result(3)
        self.assertEqual(left['id'],right['id'])
        self.assertEqual(len(self.started),2)

    def test_concurrent_different_calls_only_one_new_attempt(self):
        old=self.ready()
        barrier=threading.Barrier(2)
        def revise(call):
            barrier.wait()
            try:
                return self.revise(old,call)['revision_index']
            except DelegationError as error:
                return error.code
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes=list(pool.map(revise,('a','b')))
        self.assertCountEqual(outcomes,[1,'delegation_revision_limit'])
        self.assertEqual(len(self.started),2)

    def test_cancelled_parent_and_terminal_child_are_not_revised(self):
        old=self.ready()
        self.service.cancel_parent(self.parent['run_id'])
        self.assert_code('cancelled',lambda:self.revise(old))
        self.assertEqual(len(self.started),1)

    def test_unsettled_restarted_cancelled_and_pending_states_rejected(self):
        old=self.ready()
        before=self.service.store.get(old['id'])
        cases=[('cancelled','cancelled',{},'cancelled'),('returned','returned',{'parent_must_stop':True},'delegation_revision_state'),
               ('interrupted','host_restart',{},'delegation_revision_state'),
               ('interrupted','child_unsettled',{},'delegation_revision_state'),
               ('running','',{},'delegation_revision_state')]
        for status,reason,metadata,code in cases:
            with self.service.store.connection() as db:
                db.execute('UPDATE delegations SET status=?,stop_reason=?,result_metadata=? WHERE id=?',
                           (status,reason,json.dumps(metadata),old['id']))
            self.assert_code(code,lambda:self.revise(old))
        with self.service.store.connection() as db:
            db.execute("UPDATE delegations SET status='returned',stop_reason='returned',result_metadata='{}',delivery_state='pending' WHERE id=?",(old['id'],))
        self.assert_code('delegation_revision_state',lambda:self.revise(old))
        self.assertEqual(len(self.started),1)

    def test_reliable_failure_is_new_attempt_not_reuse_of_failed_child(self):
        old=self.service.run(self.parent,'original',{'task':'x','max_steps':1},
            **self.callbacks(wait_child=lambda *a,**k:{'status':'error','text':'Failed candidate in old copy','revision_safe':True}))
        self.review(old)
        revised=self.revise(old)
        self.assertNotEqual(revised['child_run_id'],old['child_run_id'])
        self.assertEqual(self.service.store.get(old['id'])['status'],'failed')
        self.assertNotIn('dev_copy',self.started[-1][0]['request'])

    def test_cancel_between_reservation_and_start_consumes_once_without_launch(self):
        old=self.ready()
        calls=[False,True]
        result=self.revise(old,is_cancelled=lambda:calls.pop(0) if calls else True)
        self.assertEqual(result['status'],'cancelled')
        self.assertEqual(result['charged_steps'],12)
        self.assertEqual(len(self.started),1)
        self.assert_code('delegation_revision_limit',lambda:self.revise(old,'again'))

    def test_cancel_during_start_settles_new_child(self):
        old=self.ready()
        def start(record,package):
            self.service.cancel_parent(self.parent['run_id'])
            return self.start(record,package)
        def wait(handle,timeout=.2):
            return {'status':'cancelled','text':'Saved partial'} if self.cancelled else None
        result=self.revise(old,start_child=start,wait_child=wait)
        self.assertEqual(result['status'],'cancelled')
        self.assertTrue(result['parent_cancelled'])
        self.assertEqual(len(self.cancelled),1)

    def test_start_failure_still_returns_charge_and_consumes_revision(self):
        old=self.ready()
        def fail(*a):
            raise DelegationError('capacity','No slot')
        result=self.revise(old,start_child=fail)
        self.assertEqual(result['status'],'failed')
        self.assertEqual(result['charged_steps'],12)
        self.assertEqual(result['id'],self.revise(old)['id'])
        self.assert_code('delegation_revision_limit',lambda:self.revise(old,'again'))
        self.assertEqual(len(self.started),1)

    def test_unsettled_new_attempt_stops_parent_and_never_refunds(self):
        old=self.ready()
        ticks=[0.0]
        self.service.clock=lambda:ticks[0]
        def wait(*a,**k):
            ticks[0]+=20
            return None
        result=self.revise(old,arguments=self.revision_args(old,timeout_seconds=30),wait_child=wait)
        self.assertTrue(result['parent_must_stop'])
        self.assertEqual(result['charged_steps'],12)
        self.assertEqual(result['stop_reason'],'child_unsettled')

    def test_migration_keeps_legacy_rows_results_and_reviews(self):
        old=self.ready()
        before=self.service.store.get(old['id'])
        with self.service.store.connection() as db:
            db.execute('DROP INDEX delegation_one_revision')
            for field in ('revision_of','root_delegation_id','revision_index'):
                db.execute('ALTER TABLE delegations DROP COLUMN '+field)
        migrated=DelegationStore(self.temp.name)
        after=migrated.get(old['id'])
        self.assertEqual(after,before)
        self.assertEqual(DelegationStore(self.temp.name).get(old['id']),after)

    def test_full_requires_explicit_host_true_legacy_unknown_false_or_coerced_refused(self):
        old=self.ready()
        for metadata in ({},{'revision_safe':False},{'revision_safe':1},{'revision_safe':'true'}):
            with self.service.store.connection() as db:
                db.execute('UPDATE delegations SET result_metadata=? WHERE id=?',(json.dumps(metadata),old['id']))
            self.assert_code('delegation_revision_state',lambda:self.revise(old))
        self.assertEqual(len(self.started),1)

    def test_metadata_filters_revision_safe_to_actual_host_boolean(self):
        from delegation import _public_metadata
        for value in (0,1,None,'true',{},[]):
            self.assertNotIn('revision_safe',_public_metadata({'revision_safe':value}))
        for value in (True,False):
            self.assertIs(_public_metadata({'revision_safe':value})['revision_safe'],value)

    def test_read_child_has_no_workspace_gate_but_keeps_original_mode(self):
        old=self.service.run(self.parent,'original',{'task':'read x','mode':'read','max_steps':1},
            **self.callbacks(wait_child=lambda *a,**k:{'status':'complete','text':'read result'}))
        self.review(old)
        self.assertEqual(self.revise(old)['mode'],'read')

    def test_cancel_persisted_after_reservation_prevents_launch(self):
        old=self.ready()
        prepare=self.service.store.prepare_revision
        def cancel_after_prepare(*args,**kwargs):
            answer=prepare(*args,**kwargs)
            self.service.cancel_parent(self.parent['run_id'])
            return answer
        with patch.object(self.service.store,'prepare_revision',side_effect=cancel_after_prepare):
            result=self.revise(old)
        self.assertEqual(result['status'],'cancelled')
        self.assertTrue(result['parent_cancelled'])
        self.assertEqual(result['charged_steps'],12)
        self.assertEqual(len(self.started),1)

    def test_revision_and_second_root_cannot_overreserve_in_race(self):
        old=self.ready()
        self.parent['max_steps']=52
        barrier=threading.Barrier(2)
        def reserve(kind):
            barrier.wait()
            try:
                return (self.revise(old) if kind == 'revision' else self.original('second'))['charged_steps']
            except DelegationError as error:
                return error.code
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes=list(pool.map(reserve,('revision','root')))
        self.assertEqual(outcomes.count('delegation_budget'),1)
        self.assertEqual(len(self.service.store.list_for_chat('chat')),2)
        allocated=sum(r['allocated_steps'] for r in self.service.store.list_for_chat('chat'))
        self.assertLessEqual(allocated+self.parent['current_step']+2,self.parent['max_steps'])

    def test_persistence_failure_after_revision_launch_cancels_and_stops_parent(self):
        old=self.ready()
        with patch.object(self.service.store,'finish',side_effect=OSError('disk full')):
            with self.assertRaises(DelegationError) as caught:
                self.revise(old)
        self.assertEqual(caught.exception.code,'delegation_unsettled')
        self.assertTrue(caught.exception.parent_must_stop)
        self.assertEqual(len(self.cancelled),1)
        self.assertEqual(sum(r['allocated_steps'] for r in self.service.store.list_for_chat('chat')),36)

    def test_launch_failure_plus_unreadable_reservation_stops_parent(self):
        old=self.ready()
        def fail(*a):
            raise DelegationError('capacity','No slot')
        get=self.service.store.get
        calls=[0]
        def fail_after_first(*args):
            calls[0]+=1
            if calls[0] > 1:
                raise OSError('storage unavailable')
            return get(*args)
        with patch.object(self.service.store,'get',side_effect=fail_after_first):
            with self.assertRaises(DelegationError) as caught:
                self.revise(old,start_child=fail)
        self.assertEqual(caught.exception.code,'delegation_unsettled')
        self.assertTrue(caught.exception.parent_must_stop)
        self.assertEqual(len(self.started),1)

    def test_old_result_cannot_be_accepted_once_revision_reserved_or_failed(self):
        old=self.ready()
        before=self.service.store.get(old['id'])
        new,_=self.service.store.prepare_revision(self.parent,'revise',checked_revision(self.revision_args(old)))
        def accept_old():
            return self.service.store.review(old['id'],self.parent,'accepted','Old result looks good',
                                             old['sha256'],[{'call_id':'verified'}])
        self.assert_code('review_state',accept_old)
        self.service.store.attach(new['id'],new['generation'],self.start(new,task_package(new)))
        self.assert_code('review_state',accept_old)
        self.service.store.finish(new['id'],new['generation'],'failed','new failed',{},stop_reason='failed')
        self.assert_code('review_state',accept_old)
        self.assertEqual(self.service.store.get(old['id']),before)

    def test_new_result_acceptance_uses_its_own_hash_and_keeps_old_review(self):
        old=self.ready()
        before=self.service.store.get(old['id'])
        new=self.revise(old,wait_child=lambda *a,**k:{'status':'complete','text':'Fixed new result','revision_safe':True})
        self.assertNotEqual(old['sha256'],new['sha256'])
        self.assert_code('delegation_changed',lambda:self.service.store.review(new['id'],self.parent,
            'accepted','checked',old['sha256'],[{'call_id':'verified'}]))
        reviewed=self.service.store.review(new['id'],self.parent,'accepted','checked',new['sha256'],
                                            [{'call_id':'verified'}])
        self.assertEqual(reviewed['parent_acceptance'],'accepted')
        self.assertEqual(self.service.store.get(old['id']),before)


if __name__ == '__main__':
    unittest.main()
