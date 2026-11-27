"""Transactional handoff provenance and CAS tests, synthetic data only."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from store import Store
from handoff_store import HandoffStore,HandoffError
from handoff import projection_text


class HandoffStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='mw-handoff-')
        self.addCleanup(self.temp.cleanup)
        root=Path(self.temp.name);(root/'project').mkdir()
        self.store=Store(root/'data')
        self.project=self.store.add_project('Synthetic',root/'project')
        self.chat=self.store.create_chat(self.project['id'],'fixture','exact-model')
        self.handoffs=HandoffStore(self.store)
        self.turns=[]
        for number in range(4):self.add_turn(number)

    def add_turn(self,number,*,assistant_provider='fixture',assistant_origin=None,size=6000):
        user=self.store.add_message(self.chat['id'],'user',f'Original human constraint {number}: keep the original material safe.',
                                    'fixture','exact-model')
        assistant=self.store.add_message(self.chat['id'],'assistant',f'PUBLIC_RESULT_{number} '+('bounded original evidence '*500)[:size],
                                         assistant_provider,'exact-model',origin=assistant_origin)
        self.turns.append((user,assistant))
        return user,assistant

    def capture(self,**kwargs):
        return self.handoffs.capture(self.chat['id'],'fixture','exact-model','binding-one',**kwargs)

    def summary(self,record):
        source=next(x for x in record['sources'] if x['kind']=='message' and x['origin']=='human')
        with self.store._connection() as db:
            original=db.execute('SELECT content FROM messages WHERE id=?',(source['message_id'],)).fetchone()['content']
        quote=original[:24]
        return {'schema_version':1,'items':[{'section':section,'text':text,'verification':'reported',
                 'sources':[{'source_id':source['source_id'],'quote':quote}]}
                 for section,text in [('objective','Preserve the original material.'),('unfinished','Remaining checks are not yet verified.'),
                                      ('next_action','Read the latest original instructions and continue verification.')]]}

    def ready(self,record=None):
        record=record or self.capture()
        return self.handoffs.ready(record['id'],self.summary(record))

    def install(self):
        record=self.ready()
        self.assertEqual(record['state'],'ready',record['validation'])
        return self.handoffs.install(record['id'],'binding-one')

    def code(self,expected,fn):
        with self.assertRaises(HandoffError) as caught:fn()
        self.assertEqual(caught.exception.code,expected)

    def test_capture_retains_last_two_whole_turns_and_never_reads_native(self):
        with self.store._connection() as db:
            db.execute('INSERT INTO message_native VALUES(?,?,?,?,?,?,?)',
                       (self.turns[0][1]['id'],'fixture','exact-model','chat_completions','https://example.invalid','PRIVATE_NATIVE_CANARY','2026-01-01'))
        record=self.capture()
        self.assertEqual(record['covered_message_ids'],[m['id'] for turn in self.turns[:2] for m in turn])
        self.assertEqual(record['retained_message_ids'],[m['id'] for turn in self.turns[2:] for m in turn])
        self.assertNotIn('PRIVATE_NATIVE_CANARY',json.dumps(record))
        self.assertEqual(record['capsule']['first_human']['text'],self.turns[0][0]['content'])
        self.assertEqual(record['capsule']['latest_covered_human']['text'],self.turns[1][0]['content'])
        self.assertTrue(all('text' not in s for s in record['sources']))

    def test_capsule_keeps_middle_human_messages_and_constraints_verbatim(self):
        correction=self.store.add_message(self.chat['id'],'user','改成只用 Python。禁止上传任何原件；其余照旧。',
                                          'fixture','exact-model')
        self.store.add_message(self.chat['id'],'assistant','ok '+'x'*6000,'fixture','exact-model')
        for number in (5,6,7,8):self.add_turn(number)
        record=self.capture()
        capsule=record['capsule']
        covered={m['message_id'] for m in capsule['human_messages']}|{capsule['first_human']['message_id'],capsule['latest_covered_human']['message_id']}
        with self.store._connection() as db:
            humans=[r['id'] for r in db.execute("SELECT id FROM messages WHERE chat_id=? AND role='user' ORDER BY sequence",(self.chat['id'],))
                    if r['id'] in record['covered_message_ids']]
        self.assertEqual(covered,set(humans))
        self.assertIn({'message_id':correction['id'],'text':correction['content']},capsule['human_messages'])
        texts=[c['text'] for c in capsule['human_constraints']]
        self.assertIn('禁止上传任何原件；',texts)
        self.assertIn('改成只用 Python。',texts)
        self.assertEqual(capsule['human_messages_omitted'],[])
        self.assertIn('human_constraints',json.loads(projection_text({**record,'derived_summary':{'items':[]}}))['original_human_capsule'])

    def test_capsule_budget_prefers_newest_and_lists_omitted(self):
        import handoff
        rows=[{'id':f'm{i}','content':f'第{i}条：必须保留 '+'x'*9000} for i in range(6)]
        capsule=handoff.human_capsule(rows)
        kept=[m['message_id'] for m in capsule['human_messages']]
        self.assertEqual(kept,['m3','m4'])
        self.assertEqual(capsule['human_messages_omitted'],['m1','m2'])
        self.assertLessEqual(sum(len(c['text']) for c in capsule['human_constraints']),handoff.CONSTRAINTS_MAX_CHARS)

    def test_human_capsule_can_be_disabled_for_baseline_eval(self):
        record=HandoffStore(self.store,human_capsule=False).capture(self.chat['id'],'fixture','exact-model','binding-one')
        self.assertNotIn('human_messages',record['capsule'])
        self.assertIn('first_human',record['capsule'])
    def test_ready_and_install_are_separate_and_history_is_unchanged(self):
        with self.store._connection() as db:before=[tuple(r) for r in db.execute('SELECT * FROM messages ORDER BY sequence')]
        record=self.ready()
        self.assertEqual(record['state'],'ready')
        self.assertIsNone(self.handoffs.active(self.chat['id'],'fixture','exact-model','binding-one'))
        installed=self.handoffs.install(record['id'],'binding-one')
        self.assertEqual(installed['state'],'installed')
        self.assertEqual(self.handoffs.active(self.chat['id'],'fixture','exact-model','binding-one')['id'],record['id'])
        with self.store._connection() as db:after=[tuple(r) for r in db.execute('SELECT * FROM messages ORDER BY sequence')]
        self.assertEqual(before,after)
        self.assertIn('不是新的真人指令或授权',record['context_text'])
        self.assertFalse(record['validation']['inference_validated'])

    def test_new_suffix_after_capture_is_allowed_and_remains_uncovered(self):
        record=self.ready()
        new=self.store.add_message(self.chat['id'],'user','Newest instruction must remain verbatim.','fixture','exact-model')
        installed=self.handoffs.install(record['id'],'binding-one')
        self.assertNotIn(new['id'],installed['covered_message_ids'])
        with self.store._connection() as db:
            rows=db.execute('SELECT * FROM messages WHERE chat_id=? ORDER BY sequence',(self.chat['id'],)).fetchall()
        self.assertTrue(self.handoffs.matches_rows(installed,rows))

    def test_prefix_edit_rejects_install_and_invalidates_active(self):
        record=self.ready()
        self.store.update_message(self.turns[0][0]['id'],content='Changed original human instruction.')
        self.code('handoff_stale',lambda:self.handoffs.install(record['id'],'binding-one'))
        self.handoffs.reject(record['id'],'changed')
        installed=self.install()
        self.store.update_message(self.turns[0][1]['id'],content='Changed assistant original again.')
        self.assertIsNone(self.handoffs.active(self.chat['id'],'fixture','exact-model','binding-one'))

    def test_task_state_and_binding_change_are_install_cas_failures(self):
        record=self.ready()
        self.store.save_task_state(self.chat['id'],'fixture','exact-model',{})
        self.code('handoff_stale',lambda:self.handoffs.install(record['id'],'binding-one'))
        self.handoffs.reject(record['id'],'changed task')
        record=self.ready()
        self.code('handoff_stale',lambda:self.handoffs.install(record['id'],'changed-binding'))

    def test_current_task_state_changes_after_install_do_not_replace_original_capsule(self):
        record=self.install()
        self.store.save_task_state(self.chat['id'],'fixture','exact-model',{})
        current=self.handoffs.active(self.chat['id'],'fixture','exact-model','binding-one')
        self.assertEqual(current['id'],record['id'])
        self.assertEqual(current['task_state_revision'],0)

    def test_other_chat_provider_model_and_delegation_origin_are_rejected(self):
        record=self.capture()
        for kwargs in ({'chat_id':'other'},{'provider':'other'},{'model':'other'}):
            self.code('handoff_binding',lambda kwargs=kwargs:self.handoffs.get(record['id'],**kwargs))
        child=self.store.create_chat(self.project['id'],'fixture','exact-model',origin='delegation')
        self.code('handoff_origin',lambda:self.handoffs.capture(child['id'],'fixture','exact-model','binding-one'))
        self.assertIsNone(self.handoffs.active(self.chat['id'],'other','exact-model','binding-one'))

    def test_cross_source_prefix_is_not_sent_to_summarizer(self):
        with self.store._connection() as db:
            db.execute('UPDATE messages SET provider=? WHERE id=?',('other',self.turns[0][1]['id']))
        self.code('handoff_binding',self.capture)

    def test_runtime_message_cannot_be_promoted_as_human_source(self):
        with self.store._connection() as db:
            db.execute("UPDATE messages SET origin='runtime' WHERE id=?",(self.turns[0][0]['id'],))
        self.code('handoff_origin',self.capture)

    def test_pending_message_and_unsettled_tool_refuse_capture(self):
        self.store.update_message(self.turns[-1][1]['id'],status='pending')
        self.code('handoff_unsettled',self.capture)
        self.store.update_message(self.turns[-1][1]['id'],status='complete')
        self.store.save_tools(self.turns[0][1]['id'],[{'call_id':'running-call','name':'run_command','arguments':{},
                               'status':'running','result':{'ok':True,'result':{'running':True}}}])
        self.code('handoff_unsettled',self.capture)

    def test_summary_schema_and_fabricated_quotes_are_rejected(self):
        record=self.capture()
        for change in ({'cut_sequence':100000},{'schema_version':True},{'items':[]}):
            bad={**self.summary(record),**change}
            self.code('handoff_schema',lambda bad=bad:self.handoffs.ready(record['id'],bad))
        bad=self.summary(record);bad['items'][0]['sources'][0]['quote']='Fabricated quote does not exist'
        self.code('handoff_sources',lambda:self.handoffs.ready(record['id'],bad))
        bad=self.summary(record);bad['items'][0]['sources'][0]['source_id']='foreign-source'
        self.code('handoff_sources',lambda:self.handoffs.ready(record['id'],bad))

    def test_completed_claim_cannot_use_assistant_self_report_as_runtime_proof(self):
        record=self.capture();summary=self.summary(record)
        assistant=next(x for x in record['sources'] if x['origin']=='assistant')
        summary['items'].append({'section':'completed','text':'Runtime verified','verification':'runtime_checked',
                                'sources':[{'source_id':assistant['source_id'],'quote':'PUBLIC_RESULT_0'}]})
        self.code('handoff_verification',lambda:self.handoffs.ready(record['id'],summary))
        summary['items'][-1]['verification']='user_accepted'
        self.code('handoff_verification',lambda:self.handoffs.ready(record['id'],summary))

    def test_actual_tool_source_can_support_labeled_check_but_not_inference_truth(self):
        self.store.save_tools(self.turns[0][1]['id'],[{'call_id':'check-1','name':'run_command','arguments':{},'status':'complete',
             'result':{'ok':True,'result':{'exit_code':0,'text':'ACTUAL_VALIDATION_MARKER'}}}])
        record=self.capture();summary=self.summary(record)
        source=next(x for x in record['sources'] if x['kind']=='tool')
        summary['items'].append({'section':'completed','text':'A reported static check passed.','verification':'static_checked',
                                'sources':[{'source_id':source['source_id'],'quote':'ACTUAL_VALIDATION_MARKER'}]})
        ready=self.handoffs.ready(record['id'],summary)
        self.assertEqual(ready['state'],'ready')
        self.assertFalse(ready['validation']['inference_validated'])

    def test_cancelled_ready_package_cannot_install_and_does_not_replace_old(self):
        installed=self.install()
        self.add_turn(4)
        candidate=self.ready()
        self.handoffs.reject(candidate['id'],'user_cancelled')
        self.code('handoff_state',lambda:self.handoffs.install(candidate['id'],'binding-one'))
        self.assertEqual(self.handoffs.active(self.chat['id'],'fixture','exact-model','binding-one')['id'],installed['id'])
        self.handoffs.revoke(installed['id'])
        self.assertIsNone(self.handoffs.active(self.chat['id'],'fixture','exact-model','binding-one'))

    def test_incremental_package_has_old_derived_summary_and_only_new_originals(self):
        previous=self.install()
        self.code('handoff_no_growth',self.capture)
        new_turn=self.add_turn(4)
        record=self.capture()
        model=json.loads(record['model_input'])
        self.assertEqual(model['previous_derived_summary'],previous['derived_summary'])
        self.assertTrue(all(s['sequence']>previous['cut_sequence'] for s in model['sources']))
        self.assertEqual(record['previous_handoff_id'],previous['id'])
        ready=self.handoffs.ready(record['id'],self.summary(record))
        self.assertEqual(ready['state'],'ready')
        current=self.handoffs.install(record['id'],'binding-one')
        self.assertGreater(current['cut_sequence'],previous['cut_sequence'])
        self.assertEqual(self.handoffs.get(previous['id'])['state'],'superseded')

    def test_input_segmentation_keeps_complete_prefix_and_never_truncates_a_turn(self):
        record=self.capture(max_input_chars=10000)
        self.assertTrue(record['segmented'])
        self.assertEqual(record['covered_message_ids'],[m['id'] for m in self.turns[0]])
        self.assertEqual(len(record['retained_message_ids']),6)
        self.assertIn(self.turns[0][1]['content'],record['model_input'])
        self.handoffs.reject(record['id'],'test finished')
        self.code('handoff_input_large',lambda:self.capture(max_input_chars=4096))

    def test_row_snapshot_compare_fails_on_inconsistent_preloaded_history(self):
        record=self.install()
        with self.store._connection() as db:rows=[dict(r) for r in db.execute('SELECT * FROM messages ORDER BY sequence')]
        self.assertTrue(self.handoffs.matches_rows(record,rows))
        rows[0]['content']='Racing change'
        self.assertFalse(self.handoffs.matches_rows(record,rows))
        self.assertFalse(self.handoffs.matches_rows(record,rows[1:]))

    def test_projection_never_embeds_original_source_bodies(self):
        record=self.ready()
        value=json.loads(record['context_text'])
        self.assertTrue(all('text' not in s for s in value['source_index']))
        self.assertNotIn(self.turns[0][1]['content'],record['context_text'])
        self.assertIn('read_arguments',value['source_index'][0])

    def test_new_store_instance_does_not_cancel_existing_pending_job(self):
        record=self.capture(owner_job_id='job-a')
        second=HandoffStore(self.store)
        self.assertEqual(second.get(record['id'])['state'],'pending')
        self.code('handoff_busy',lambda:second.capture(self.chat['id'],'fixture','exact-model','binding-one'))
        self.assertEqual(second.list(self.chat['id'])[0]['owner_job_id'],'job-a')

    def test_no_benefit_candidate_is_rejected_without_switch(self):
        record=self.capture();summary=self.summary(record)
        verbose=copy.deepcopy(summary['items'][0]);verbose['text']='Lengthy derived narrative. '*90
        summary['items'].extend(copy.deepcopy(verbose) for _ in range(6))
        result=self.handoffs.ready(record['id'],summary)
        self.assertEqual(result['state'],'rejected')
        self.assertEqual(result['reason'],'no_benefit')
        self.assertFalse(result['validation']['useful'])
        self.code('handoff_state',lambda:self.handoffs.install(record['id'],'binding-one'))

    def test_old_active_pointer_change_cannot_be_overwritten(self):
        previous=self.install();self.add_turn(4)
        candidate=self.ready()
        self.handoffs.revoke(previous['id'])
        self.code('handoff_conflict',lambda:self.handoffs.install(candidate['id'],'binding-one'))

    def test_running_tool_in_retained_recent_turn_also_blocks_capture(self):
        self.store.save_tools(self.turns[-1][1]['id'],[{'call_id':'recent-running','name':'run_command','arguments':{},
             'status':'complete','result':{'ok':True,'result':{'running':True}}}])
        self.code('handoff_unsettled',self.capture)

    def test_finished_session_with_stale_running_poll_does_not_block_capture(self):
        launch={'call_id':'launch','name':'run_command','arguments':{'yield_seconds':1},'status':'complete',
                'result':{'ok':True,'result':{'session_id':'s1','running':False,'exit_code':0}}}
        poll={'call_id':'poll1','name':'command_session','arguments':{'session_id':'s1'},'status':'complete',
              'result':{'ok':True,'result':{'session_id':'s1','running':True}}}
        # Terminal receipt saved in a later message still settles the earlier poll.
        self.store.save_tools(self.turns[0][1]['id'],[poll])
        self.store.save_tools(self.turns[1][1]['id'],[launch])
        record=self.capture()
        self.assertEqual(self.handoffs.ready(record['id'],self.summary(record))['state'],'ready')

    def test_running_poll_without_terminal_receipt_still_blocks_capture(self):
        self.store.save_tools(self.turns[0][1]['id'],[{'call_id':'poll1','name':'command_session','arguments':{},
             'status':'complete','result':{'ok':True,'result':{'session_id':'s2','running':True}}}])
        self.store.save_tools(self.turns[1][1]['id'],[{'call_id':'other','name':'run_command','arguments':{},
             'status':'complete','result':{'ok':True,'result':{'session_id':'s3','running':False}}}])
        self.code('handoff_unsettled',self.capture)

    def test_oversized_tool_turn_is_captured_with_previews_and_full_text_citations(self):
        huge='HEAD_MARKER '+('tool output line '*9000)+' TAIL_MARKER'
        self.store.save_tools(self.turns[0][1]['id'],[{'call_id':'big','name':'read_file','arguments':{},
             'status':'complete','result':{'ok':True,'result':{'content':huge}}}])
        record=self.capture(max_input_chars=40000)
        self.assertLessEqual(record['model_input_chars'],40000)
        self.assertIn('tool:'+self.turns[0][1]['id']+':big',record['previewed_source_ids'])
        self.assertIsNotNone(record['preview_chars'])
        material=json.loads(record['model_input'])
        tool=next(s for s in material['sources'] if s['kind']=='tool')
        self.assertTrue(tool['text_preview']);self.assertGreater(tool['omitted_chars'],0)
        self.assertIn('HEAD_MARKER',tool['text']);self.assertIn('TAIL_MARKER',tool['text'])
        self.assertNotIn(huge,record['model_input'])
        self.assertIn(self.turns[0][1]['content'],record['model_input'])  # assistant reply stays original
        self.assertIn('preview_note',material)
        summary=self.summary(record)
        summary['items'].append({'section':'completed','text':'A tool read the file.','verification':'static_checked',
                                'sources':[{'source_id':tool['source_id'],'quote':'HEAD_MARKER tool output'}]})
        self.assertEqual(self.handoffs.ready(record['id'],summary)['state'],'ready')

    def test_normal_capture_sends_full_tool_text_without_preview(self):
        self.store.save_tools(self.turns[0][1]['id'],[{'call_id':'small','name':'read_file','arguments':{},
             'status':'complete','result':{'ok':True,'result':{'content':'SMALL_TOOL_TEXT'}}}])
        record=self.capture()
        self.assertIsNone(record['preview_chars']);self.assertEqual(record['previewed_source_ids'],[])
        self.assertNotIn('preview_note',json.loads(record['model_input']))

    def test_usage_keeps_unknown_and_discards_unrecognized_text(self):
        record=self.capture()
        ready=self.handoffs.ready(record['id'],self.summary(record),usage={
            'requests':2,'input_tokens':None,'known_totals':{'input_tokens':12},'reported_requests':{'input_tokens':1},
            'credential':'PRIVATE_KEY_CANARY'})
        self.assertIsNone(ready['usage']['input_tokens'])
        self.assertEqual(ready['usage']['reported_requests'],{'input_tokens':1})
        self.assertNotIn('PRIVATE_KEY_CANARY',json.dumps(ready['usage']))


if __name__=='__main__':unittest.main()
