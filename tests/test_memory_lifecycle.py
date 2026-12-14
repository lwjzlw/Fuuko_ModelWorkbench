"""Lifecycle acceptance contracts; isolated databases and synthetic embeddings only."""
from concurrent.futures import ThreadPoolExecutor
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
    fingerprint='lifecycle-fixture'
    model='synthetic'
    def chunks(self,text,cancel_event=None):return [{'offset':0,'end':len(text),'text':text}]
    def embed(self,texts,cancel_event=None):return [[1.,0.] for text in texts]


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.store=Store(self.root/'data')
        self.project=self.store.add_project('Synthetic',str(self.root))['id']
        self.chat=self.store.create_chat(self.project,'fixture','exact')['id']
        self.memory=LongMemory(self.store)

    def tearDown(self):self.temp.cleanup()
    def note(self,content='target fact',**kwargs):
        return self.memory.save_note(self.project,kwargs.pop('provider','fixture'),kwargs.pop('model','exact'),
            kwargs.pop('scope','model'),'Synthetic',content,'Synthetic evidence',**kwargs)
    def get(self,identity):return self.memory.get(self.project,'fixture','exact',identity)
    def search(self,**kwargs):return self.memory.search(self.project,'fixture','exact',**kwargs)
    def ids(self,**kwargs):return {row['id'] for row in self.search(**kwargs)['items']}
    def transition(self,item,action,metadata=None):
        return self.memory.transition_note(self.project,'fixture','exact',item['id'],action,item['revision'],metadata)

    def test_manual_active_auto_candidate_and_explicit_management(self):
        manual=self.note('target manual')
        candidate=self.note('target candidate',actor='auto')
        self.assertEqual(manual['status'],'active')
        self.assertEqual(candidate['status'],'candidate')
        self.assertEqual(self.ids(query='target'),{manual['id']})
        self.assertEqual(self.ids(status='candidate'),{candidate['id']})
        accepted=self.transition(candidate,'accept')
        self.assertEqual(accepted['revision'],2)
        self.assertTrue(accepted['effective_active'])
        self.assertEqual(self.ids(query='target'),{manual['id'],candidate['id']})

    def test_auto_edit_is_new_candidate_and_does_not_override_manual(self):
        old=self.transition(self.note('old value',actor='model'),'accept')
        new=self.note('new value',actor='model',note_id=old['id'],expected_revision=old['revision'])
        self.assertNotEqual(new['id'],old['id'])
        self.assertEqual(new['supersedes'],[old['id']])
        self.assertEqual(self.get(old['id'])['content'],'old value')
        manual=self.note('human content')
        with self.assertRaises(ValueError):self.note('replace human',actor='model',note_id=manual['id'])

    def test_atomic_accept_supersedes_and_preserves_history(self):
        old=self.note('old value',metadata={'subject':'port'})
        candidate=self.note('new value',actor='model',metadata={'subject':'port','supersedes':[old['id']],
            'related_revisions':{old['id']:old['revision']}})
        result=self.transition(candidate,'accept')
        previous=self.get(old['id'])
        self.assertEqual(previous['status'],'superseded')
        self.assertTrue(previous['archived'])
        self.assertEqual(previous['revision'],2)
        self.assertEqual(result['related_revisions'][old['id']],2)
        self.assertEqual(self.ids(),{candidate['id']})
        self.assertEqual(self.ids(status='all'),{old['id'],candidate['id']})
        self.assertGreaterEqual(len(self.memory.note_history(self.project,'fixture','exact',old['id'])),3)

    def test_stale_target_revision_rolls_back_candidate_and_target(self):
        old=self.note('old value')
        candidate=self.note('new value',actor='auto',metadata={'supersedes':[old['id']],
            'related_revisions':{old['id']:old['revision']}})
        self.note('fresh user edit',note_id=old['id'],expected_revision=1)
        with self.assertRaises(ValueError):self.transition(candidate,'accept')
        self.assertEqual(self.get(candidate['id'])['status'],'candidate')
        self.assertEqual(self.get(old['id'])['content'],'fresh user edit')
        self.assertEqual(self.get(old['id'])['status'],'active')

    def test_many_relations_still_check_late_conflicts_and_duplicates(self):
        old=[self.note('old value '+str(i)) for i in range(22)]
        ids=[item['id'] for item in old]
        values={'supersedes':ids[:-1],'conflicts_with':ids,'related_revisions':dict.fromkeys(ids,1)}
        candidate=self.note('replacement',actor='auto',metadata=values)
        with self.assertRaisesRegex(ValueError,'冲突'):self.transition(candidate,'accept')
        self.assertEqual(self.get(ids[0])['status'],'active')
        with self.assertRaises(ValueError):
            self.note('invalid',actor='auto',metadata={**values,'conflicts_with':ids+ids[-1:]})
        accepted=self.transition(candidate,'accept',{'supersedes':ids})
        self.assertEqual(accepted['status'],'active')
        self.assertEqual(self.get(ids[-1])['status'],'superseded')

    def test_relation_requires_exact_scope_and_target_revision(self):
        other=self.note('foreign',model='other')
        with self.assertRaises(ValueError):self.note('target',actor='auto',metadata={'supersedes':[other['id']]})
        old=self.note('old')
        candidate=self.note('target',actor='auto',metadata={'supersedes':[old['id']]})
        with self.assertRaises(ValueError):self.transition(candidate,'accept')
        accepted=self.transition(candidate,'accept',{'related_revisions':{old['id']:1}})
        self.assertEqual(accepted['status'],'active')

    def test_conflicts_require_resolution_instead_of_last_writer_wins(self):
        old=self.note('port 80',metadata={'subject':'server port'})
        new=self.note('port 90',actor='model',metadata={'subject':'server port'})
        with self.assertRaises(ValueError):self.transition(new,'accept')
        with self.assertRaises(ValueError):self.transition(new,'accept',{'conflicts_with':[old['id']],
            'related_revisions':{old['id']:1}})
        result=self.transition(new,'accept',{'supersedes':[old['id']],'conflicts_with':[old['id']],
            'related_revisions':{old['id']:1}})
        self.assertEqual(result['status'],'active')

    def test_expiry_review_and_future_filtered_from_all_recall_paths(self):
        active=self.note('target active')
        expired=self.note('target expired',metadata={'valid_until':'2000-01-01'})
        review=self.note('target review',metadata={'review_after':'2000-01-01'})
        future=self.note('target future',metadata={'valid_from':'2999-01-01'})
        self.assertEqual(self.ids(query='target'),{active['id']})
        self.assertEqual(self.ids(status='stale'),{expired['id'],review['id']})
        self.assertEqual(self.ids(status='all'),{active['id'],expired['id'],review['id'],future['id']})
        self.assertFalse(self.get(expired['id'])['effective_active'])
        self.assertEqual([x['id'] for x in self.memory.recall(self.project,'fixture','exact','target')],[active['id']])
        with self.assertRaises(ValueError):self.transition(self.transition(active,'mark_stale'),'accept',{'valid_until':'2000-01-01'})

    def test_direct_semantic_and_cached_hybrid_recheck_lifecycle(self):
        active=self.note('target current')
        candidate=self.note('target candidate',actor='auto')
        semantic=SemanticMemory(self.store,embedder=FakeEmbedder())
        self.assertEqual(semantic.sync()['indexed'],1)
        self.assertEqual({x['id'] for x in semantic.search(self.project,'fixture','exact','target')['items']},{active['id']})
        # Expiry without touching indexed content or source stamp must still hide it.
        with self.store._connection() as db:
            db.execute("UPDATE recall_documents SET valid_until='2000-01-01T00:00:00.000000+00:00' WHERE id=?",(active['id'],))
        self.assertEqual(semantic.search(self.project,'fixture','exact','target')['items'],[])
        with patch('semantic_memory.SemanticMemory.search',return_value={'available':True,'items':[
            {'id':candidate['id'],'score':.99,'offset':0},{'id':active['id'],'score':.99,'offset':0}]}):
            self.assertEqual(self.search(query='target')['items'],[])
        self.assertEqual(semantic.sync()['removed'],1)

    def test_current_note_revision_serializes_concurrent_accepts(self):
        candidate=self.note(actor='auto')
        def accept():
            try:self.transition(candidate,'accept');return True
            except ValueError:return False
        with ThreadPoolExecutor(max_workers=2) as pool:result=list(pool.map(lambda _:accept(),range(2)))
        self.assertEqual(sorted(result),[False,True])
        self.assertEqual(self.get(candidate['id'])['revision'],2)
        with self.assertRaises(ValueError):self.note('stale edit',note_id=candidate['id'],expected_revision=1)

    def test_retract_restore_and_revision_restore_cannot_revive_superseded_fact(self):
        old=self.note('old')
        history=self.memory.note_history(self.project,'fixture','exact',old['id'])
        new=self.note('new',actor='auto',metadata={'supersedes':[old['id']],'related_revisions':{old['id']:1}})
        self.transition(new,'accept')
        with self.assertRaises(ValueError):self.memory.restore_note(self.project,'fixture','exact',old['id'],history[0]['id'])
        retracted=self.transition(self.get(old['id']),'retract')
        with self.assertRaises(ValueError):self.transition(retracted,'restore')
        with self.assertRaises(ValueError):self.note('revive',note_id=old['id'])

    def test_candidate_retraction_does_not_promote_on_restore(self):
        candidate=self.note(actor='auto')
        retracted=self.transition(candidate,'retract')
        restored=self.transition(retracted,'restore')
        self.assertEqual(restored['status'],'candidate')
        self.assertEqual(self.ids(),set())
        manual=self.note('manual active')
        restored=self.transition(self.transition(manual,'retract'),'restore')
        self.assertEqual(restored['status'],'active')

    def test_restoring_replacement_keeps_old_fact_superseded_without_reapplying(self):
        old=self.note('old')
        new=self.note('new',actor='auto',metadata={'supersedes':[old['id']],'related_revisions':{old['id']:1}})
        active=self.transition(new,'accept')
        old_after=self.get(old['id'])
        self.assertEqual(old_after['superseded_by'],new['id'])
        restored=self.transition(self.transition(active,'retract'),'restore')
        self.assertEqual(restored['status'],'active')
        self.assertEqual(self.get(old['id'])['revision'],old_after['revision'])
        revision=self.memory.note_history(self.project,'fixture','exact',new['id'])[-1]['id']
        staged=self.memory.restore_note(self.project,'fixture','exact',new['id'],revision,expected_revision=restored['revision'])
        self.assertEqual(self.transition(staged,'accept')['status'],'active')
        self.assertEqual(self.get(old['id'])['status'],'superseded')

    def test_history_restore_stages_content_and_keeps_current_relations(self):
        item=self.note('old')
        revision=self.memory.note_history(self.project,'fixture','exact',item['id'])[0]['id']
        self.note('new',note_id=item['id'],expected_revision=1)
        restored=self.memory.restore_note(self.project,'fixture','exact',item['id'],revision,expected_revision=2)
        self.assertEqual(restored['content'],'old')
        self.assertEqual(restored['status'],'candidate')
        self.assertEqual(restored['revision'],3)

    def test_forged_metadata_and_invalid_dates_rejected(self):
        for metadata in ({'status':'active'},{'revision':5},{'origin':'human'},{'memory_type':'unknown'},
                         {'valid_until':'2026-10-27T10:00:00'}, {'valid_from':'2027-01-01','valid_until':'2026-01-01'},
                         {'subject':'sk-'+'z'*32},{'supersedes':[{}]}):
            with self.subTest(metadata=metadata),self.assertRaises(ValueError):self.note(metadata=metadata)
        self.assertEqual(self.ids(status='all'),set())

    def test_delegation_runtime_and_changed_source_cannot_be_promoted(self):
        delegated=self.store.create_chat(self.project,'fixture','exact',origin='delegation')['id']
        with self.assertRaises(ValueError):self.note(actor='model',chat_id=delegated)
        source=self.store.add_message(self.chat,'user','Synthetic visible human statement','fixture','exact')
        note=self.note(actor='model',chat_id=self.chat,message_id=source['id'])
        with self.store._connection() as db:db.execute("UPDATE messages SET origin='runtime' WHERE id=?",(source['id'],))
        with self.assertRaises(ValueError):self.transition(note,'accept')
        self.assertEqual(self.ids(status='all'),{note['id']})
        self.assertFalse(self.get(note['id'])['source_valid'])
        semantic=SemanticMemory(self.store,embedder=FakeEmbedder())
        self.assertEqual(semantic.sync()['indexed'],0)

    def test_old_database_manual_note_migrates_active_without_losing_content(self):
        other=Store(self.root/'legacy')
        project=other.add_project('Legacy',str(self.root))['id']
        identity='note_'+'a'*32
        with other._connection() as db:
            db.execute('''CREATE TABLE recall_documents(id TEXT PRIMARY KEY,kind TEXT NOT NULL,scope TEXT NOT NULL,
                project_id TEXT NOT NULL,provider TEXT NOT NULL,model TEXT NOT NULL,title TEXT NOT NULL,content TEXT NOT NULL,
                chat_id TEXT NOT NULL DEFAULT '',message_id TEXT NOT NULL DEFAULT '',updated_at TEXT NOT NULL,archived INTEGER NOT NULL DEFAULT 0)''')
            db.execute('INSERT INTO recall_documents VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                (identity,'note','model',project,'fixture','exact','Legacy','target retained','','','2020-01-01T00:00:00+00:00',0))
        memory=LongMemory(other)
        item=memory.get(project,'fixture','exact',identity)
        self.assertEqual((item['status'],item['revision'],item['content']),('active',1,'target retained'))
        self.assertEqual(memory.search(project,'fixture','exact','target')['items'][0]['id'],identity)

    def test_cycles_and_partial_replacements_are_rejected_atomically(self):
        first=self.note('first',actor='auto')
        second=self.note('second',actor='auto',metadata={'supersedes':[first['id']],'related_revisions':{first['id']:1}})
        with self.assertRaises(ValueError):self.note('cycle',note_id=first['id'],metadata={
            'supersedes':[second['id']],'related_revisions':{second['id']:1}})
        manual=self.note('current')
        replacement=self.note('replacement',actor='auto',metadata={'supersedes':[manual['id'],first['id']],
            'related_revisions':{manual['id']:1,first['id']:1}})
        self.transition(first,'mark_stale')
        with self.assertRaises(ValueError):self.transition(replacement,'accept')
        self.assertEqual(self.get(manual['id'])['status'],'active')
        self.assertEqual(self.get(replacement['id'])['status'],'candidate')

    def test_maintenance_assistant_quote_cannot_be_labeled_user_reported(self):
        message=self.store.add_message(self.chat,'assistant','Assistant unverified synthetic statement','fixture','exact')
        batch={'project_id':self.project,'provider':'fixture','model':'exact','chat_id':self.chat,
            'source':[{'message_id':message['id'],'role':'assistant','content':message['content'],'time':message['updated_at']}]}
        plan={'notes':[{'id':None,'title':'Synthetic','content':'Unverified statement',
            'evidence':[{'message_id':message['id'],'quote':message['content']}],
            'metadata':{'assertion_type':'user_reported'}}]}
        with self.assertRaises(ValueError):self.memory.apply_maintenance(batch,plan,{})
        self.assertEqual(self.ids(status='all'),set())

    def test_consolidation_keeps_bound_evidence_from_multiple_human_chats(self):
        old_source=self.store.add_message(self.chat,'user','Original synthetic fact for consolidation','fixture','exact')
        old_batch={'project_id':self.project,'provider':'fixture','model':'exact','chat_id':self.chat,
            'source':[{'message_id':old_source['id'],'role':'user','content':old_source['content'],'time':old_source['updated_at']}]}
        def plan(message,identity=None):return {'notes':[{'id':identity,'title':'Synthetic','content':message['content'],
            'evidence':[{'message_id':message['id'],'quote':message['content']}]}]}
        first=self.memory.apply_maintenance(old_batch,plan(old_source),{})[0]
        accepted=self.transition(first,'accept')
        second_chat=self.store.create_chat(self.project,'fixture','exact')['id']
        source=self.store.add_message(second_chat,'user','Corrected synthetic fact for consolidation','fixture','exact')
        batch={**old_batch,'chat_id':second_chat,'source':[{'message_id':source['id'],'role':'user','content':source['content'],'time':source['updated_at']}]}
        with self.store._connection() as db:snapshot={accepted['id']:dict(db.execute('SELECT * FROM recall_documents WHERE id=?',(accepted['id'],)).fetchone())}
        candidate=self.memory.apply_maintenance(batch,plan(source,accepted['id']),snapshot)[0]
        result=self.transition(candidate,'accept')
        self.assertEqual(result['status'],'active')
        self.assertEqual({ref['chat_id'] for ref in result['source_refs']},{self.chat,second_chat})


if __name__=='__main__':unittest.main()
