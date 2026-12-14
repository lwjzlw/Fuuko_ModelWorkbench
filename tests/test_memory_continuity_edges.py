"""Synthetic regression cases for note edits and continuing source validity."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from store import Store
from long_memory import LongMemory
from semantic_memory import SemanticMemory


class FakeEmbedder:
    dimension=2
    fingerprint='continuity-memory-fixture'
    model='synthetic'
    on_embed=None
    def chunks(self,text,cancel_event=None):return [{'offset':0,'end':len(text),'text':text}]
    def embed(self,texts,cancel_event=None):
        if self.on_embed:
            callback,self.on_embed=self.on_embed,None
            callback()
        return [[1.,0.] for _ in texts]


class ContinuityMemoryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.store=Store(self.root/'data')
        self.project=self.store.add_project('Synthetic',str(self.root))['id']
        self.chat=self.store.create_chat(self.project,'fixture','exact')['id']
        self.memory=LongMemory(self.store)

    def tearDown(self):self.temp.cleanup()
    def note(self,content='target fact',**kwargs):
        return self.memory.save_note(self.project,'fixture','exact','model','Synthetic',content,'Synthetic evidence',**kwargs)
    def get(self,item):return self.memory.get(self.project,'fixture','exact',item['id'])
    def transition(self,item,action):
        return self.memory.transition_note(self.project,'fixture','exact',item['id'],action,item['revision'])
    def ids(self,**kwargs):
        return {x['id'] for x in self.memory.search(self.project,'fixture','exact',kind='note',**kwargs)['items']}
    def message(self,text):return self.store.add_message(self.chat,'user',text,'fixture','exact')

    def accepted_with_two_sources(self):
        first=self.message('Synthetic target first source statement; original detail one.')
        second=self.message('Synthetic target second source statement; original detail two.')
        batch={'project_id':self.project,'provider':'fixture','model':'exact','chat_id':self.chat,
               'source':[{'message_id':m['id'],'role':'user','content':m['content'],'time':m['updated_at']} for m in (first,second)]}
        plan={'notes':[{'id':None,'title':'Target','content':'Synthetic target merged evidence',
                       'evidence':[{'message_id':m['id'],'quote':m['content'].split(';')[0]} for m in (first,second)]}]}
        candidate=self.memory.apply_maintenance(batch,plan,{})[0]
        accepted=self.transition(candidate,'accept')
        semantic=SemanticMemory(self.store,embedder=FakeEmbedder())
        self.assertEqual(semantic.sync()['indexed'],1)
        return accepted,first,second,semantic

    def assert_excluded_but_manageable(self,item,semantic):
        self.assertNotIn(item['id'],self.ids())
        self.assertNotIn(item['id'],self.ids(query='target'))
        self.assertNotIn(item['id'],{x['id'] for x in self.memory.recall(self.project,'fixture','exact','target')})
        self.assertNotIn(item['id'],{x['id'] for x in semantic.search(self.project,'fixture','exact','target')['items']})
        with patch('memory_settings.read',return_value={'semantic_enabled':True}),patch(
                'semantic_memory.SemanticMemory.search',return_value={'available':True,'items':[{'id':item['id'],'score':.99,'offset':0}]}):
            self.assertNotIn(item['id'],self.ids(query='target'))
        self.assertIn(item['id'],self.ids(status='all'))
        current=self.get(item)
        self.assertEqual(current['status'],'active')
        self.assertFalse(current['source_valid'])
        self.assertFalse(current['effective_active'])
        self.assertEqual(current['content'],item['content'])
        self.assertTrue(self.memory.note_history(self.project,'fixture','exact',item['id']))

    def test_manual_candidate_edit_requires_accept_and_keeps_provenance(self):
        old=self.note('target old fact')
        source=self.message('Synthetic target corrected fact')
        candidate=self.note('target corrected fact',actor='model',chat_id=self.chat,message_id=source['id'],
                            metadata={'supersedes':[old['id']],'related_revisions':{old['id']:old['revision']}})
        edited=self.note('target corrected wording',note_id=candidate['id'],expected_revision=1)
        self.assertEqual((edited['status'],edited['managed_by']),('candidate','model'))
        self.assertEqual(self.ids(),{old['id']})
        accepted=self.transition(edited,'accept')
        self.assertEqual(self.get(old)['status'],'superseded')
        self.assertEqual(self.ids(),{accepted['id']})

    def test_editing_stale_note_does_not_accept_or_launder_changed_source(self):
        source=self.message('Synthetic target source statement')
        candidate=self.note(actor='model',chat_id=self.chat,message_id=source['id'])
        stale=self.transition(self.transition(candidate,'accept'),'mark_stale')
        self.store.update_message(source['id'],content='Synthetic target retracted statement')
        edited=self.note('target revised wording',note_id=stale['id'],expected_revision=stale['revision'])
        self.assertEqual((edited['status'],edited['managed_by']),('stale','model'))
        self.assertFalse(edited['source_valid'])
        with self.assertRaises(ValueError):self.transition(edited,'accept')

    def test_restore_revision_preserves_auto_origin_checks(self):
        item,first,second,semantic=self.accepted_with_two_sources()
        history=self.memory.note_history(self.project,'fixture','exact',item['id'])
        self.store.update_message(second['id'],content='Synthetic target correction')
        restored=self.memory.restore_note(self.project,'fixture','exact',item['id'],history[-1]['id'],expected_revision=item['revision'])
        self.assertEqual((restored['status'],restored['managed_by']),('candidate','auto'))
        self.assertFalse(restored['source_valid'])
        with self.assertRaises(ValueError):self.transition(restored,'accept')

    def test_active_manual_edits_and_legacy_manual_provenance_stay_compatible(self):
        source=self.message('Synthetic target source')
        manual=self.note('target human fact',chat_id=self.chat,message_id=source['id'])
        self.store.update_message(source['id'],content='Synthetic changed source',status='cancelled')
        edited=self.note('target human updated fact',note_id=manual['id'],expected_revision=1)
        self.assertEqual((edited['status'],edited['managed_by']),('active','user'))
        self.assertTrue(edited['source_valid'])
        self.assertTrue(edited['effective_active'])
        self.assertEqual(self.ids(),{manual['id']})

    def test_active_manual_new_replacement_relation_stages_candidate(self):
        old=self.note('target old')
        manual=self.note('target new')
        staged=self.note('target replacement',note_id=manual['id'],expected_revision=1,
                         metadata={'supersedes':[old['id']],'related_revisions':{old['id']:1}})
        self.assertEqual(staged['status'],'candidate')
        self.assertEqual(self.ids(),{old['id']})

    def test_secondary_source_content_change_while_complete_is_filtered_everywhere(self):
        item,first,second,semantic=self.accepted_with_two_sources()
        self.store.update_message(second['id'],content='Synthetic target replacement source text')
        self.assert_excluded_but_manageable(item,semantic)

    def test_hash_catches_changed_body_even_with_preserved_time_and_quote(self):
        item,first,second,semantic=self.accepted_with_two_sources()
        for ref,source in zip(item['source_refs'],(first,second)):
            self.assertEqual(ref['sha256'],hashlib.sha256(source['content'].encode()).hexdigest())
        with self.store._connection() as db:
            db.execute('UPDATE messages SET content=? WHERE id=?',(second['content']+' Changed surrounding details.',second['id']))
        self.assert_excluded_but_manageable(item,semantic)

    def test_model_note_captures_hash_and_cannot_edit_away_its_source(self):
        source=self.message('Synthetic target original source')
        other=self.message('Synthetic target other source')
        candidate=self.note(actor='model',chat_id=self.chat,message_id=source['id'])
        self.assertEqual(candidate['source_refs'][0]['sha256'],hashlib.sha256(source['content'].encode()).hexdigest())
        self.store.update_message(source['id'],content='Synthetic target changed')
        edited=self.note('target human edit',note_id=candidate['id'],chat_id=self.chat,message_id=other['id'])
        self.assertEqual(edited['message_id'],source['id'])
        self.assertFalse(edited['source_valid'])
        with self.assertRaises(ValueError):self.transition(edited,'accept')

    def test_secondary_source_status_archive_origin_and_scope_changes_are_filtered(self):
        mutations=[('status',"UPDATE messages SET status='cancelled' WHERE id=?"),
                   ('origin',"UPDATE messages SET origin='runtime' WHERE id=?"),
                   ('scope',"UPDATE messages SET model='foreign' WHERE id=?")]
        for name,sql in mutations:
            with self.subTest(name=name):
                item,first,second,semantic=self.accepted_with_two_sources()
                with self.store._connection() as db:db.execute(sql,(second['id'],))
                self.assert_excluded_but_manageable(item,semantic)
        item,first,second,semantic=self.accepted_with_two_sources()
        with self.store._connection() as db:db.execute('UPDATE chats SET archived=1 WHERE id=?',(self.chat,))
        self.assert_excluded_but_manageable(item,semantic)

    def test_legacy_auto_refs_keep_time_quote_validation_without_invented_hash(self):
        item,first,second,semantic=self.accepted_with_two_sources()
        refs=item['source_refs']
        for ref in refs:ref.pop('sha256')
        with self.store._connection() as db:
            db.execute('UPDATE recall_documents SET source_refs=? WHERE id=?',(json.dumps(refs),item['id']))
        self.assertIn(item['id'],self.ids())
        self.store.update_message(second['id'],content='Synthetic corrected legacy source')
        self.assert_excluded_but_manageable(item,semantic)

    def test_direct_semantic_rechecks_after_query_embedding(self):
        item,first,second,semantic=self.accepted_with_two_sources()
        semantic._injected.on_embed=lambda:self.store.update_message(second['id'],content='Synthetic target source changed during embedding')
        self.assertEqual(semantic.search(self.project,'fixture','exact','target')['items'],[])

    def test_automatic_recall_rechecks_after_initial_search(self):
        item,first,second,semantic=self.accepted_with_two_sources()
        original_search=self.memory.search
        def changed_after_search(*args,**kwargs):
            result=original_search(*args,**kwargs)
            self.store.update_message(second['id'],content='Synthetic target source changed after search')
            return result
        with patch.object(self.memory,'search',side_effect=changed_after_search):
            self.assertEqual(self.memory.recall(self.project,'fixture','exact','target'),[])

    def test_consolidation_preserves_all_evidence_past_thirty_sources(self):
        old=self.note('target prior collection',actor='auto')
        sources=[self.message('Synthetic target original evidence number '+str(i)) for i in range(30)]
        refs=[{'chat_id':self.chat,'message_id':m['id'],'quote':m['content'],'time':m['updated_at'],
               'sha256':hashlib.sha256(m['content'].encode()).hexdigest()} for m in sources]
        with self.store._connection() as db:
            db.execute('UPDATE recall_documents SET source_refs=? WHERE id=?',(json.dumps(refs),old['id']))
        accepted=self.transition(old,'accept')
        source=self.message('Synthetic target next consolidation source')
        batch={'project_id':self.project,'provider':'fixture','model':'exact','chat_id':self.chat,
               'source':[{'message_id':source['id'],'role':'user','content':source['content'],'time':source['updated_at']}]}
        plan={'notes':[{'id':accepted['id'],'title':'Target','content':'Synthetic target combined collection',
                       'evidence':[{'message_id':source['id'],'quote':source['content']}]}]}
        with self.store._connection() as db:
            snapshot={accepted['id']:dict(db.execute('SELECT * FROM recall_documents WHERE id=?',(accepted['id'],)).fetchone())}
        candidate=self.memory.apply_maintenance(batch,plan,snapshot)[0]
        self.assertEqual(self.get(accepted)['source_refs'],refs)
        combined=self.get(candidate)['source_refs']
        self.assertEqual(len(combined),31)
        for ref in refs:self.assertIn(ref,combined)
        self.assertTrue(any(ref['message_id']==source['id'] and ref['quote']==source['content'] for ref in combined))
        updated=self.transition(candidate,'accept')
        self.assertEqual(self.get(updated)['source_refs'],combined)
        self.assertEqual(self.ids(),{updated['id']})

    def test_reusing_same_source_deduplicates_after_hash_binding(self):
        source=self.message('Synthetic target repeated consolidation evidence')
        batch={'project_id':self.project,'provider':'fixture','model':'exact','chat_id':self.chat,
               'source':[{'message_id':source['id'],'role':'user','content':source['content'],'time':source['updated_at']}]}
        proposal={'id':None,'title':'Target','content':'Synthetic target fact',
                  'evidence':[{'message_id':source['id'],'quote':source['content']}]}
        first=self.transition(self.memory.apply_maintenance(batch,{'notes':[proposal]}, {})[0],'accept')
        with self.store._connection() as db:
            snapshot={first['id']:dict(db.execute('SELECT * FROM recall_documents WHERE id=?',(first['id'],)).fetchone())}
        candidate=self.memory.apply_maintenance(batch,{'notes':[{**proposal,'id':first['id'],'content':'Synthetic target revised wording'}]},snapshot)[0]
        self.assertEqual(len(self.get(candidate)['source_refs']),1)

    def test_model_revision_keeps_old_and_new_correction_sources(self):
        for actor in ('model','auto'):
            with self.subTest(actor=actor):
                original=self.message('Synthetic target first user report '+actor)
                old=self.transition(self.note('target old '+actor,actor=actor,chat_id=self.chat,message_id=original['id']),'accept')
                new_chat=self.store.create_chat(self.project,'fixture','exact')['id']
                correction=self.store.add_message(new_chat,'user','Synthetic target new user correction '+actor,'fixture','exact')
                candidate=self.note('target corrected fact '+actor,actor=actor,note_id=old['id'],expected_revision=old['revision'],
                                    chat_id=new_chat,message_id=correction['id'])
                self.assertNotEqual(candidate['id'],old['id'])
                self.assertEqual((candidate['chat_id'],candidate['message_id']),(new_chat,correction['id']))
                self.assertEqual({ref['message_id']:ref['sha256'] for ref in candidate['source_refs']},
                                 {source['id']:hashlib.sha256(source['content'].encode()).hexdigest() for source in (original,correction)})
                accepted=self.transition(candidate,'accept')
                self.assertEqual(accepted['status'],'active')
                self.store.update_message(correction['id'],content='Synthetic correction changed again')
                self.assertFalse(self.get(accepted)['source_valid'])
                self.assertNotIn(accepted['id'],self.ids(query='target'))


if __name__=='__main__':unittest.main()
