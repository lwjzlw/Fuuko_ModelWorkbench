"""Atomic consolidation, restoration and hybrid recall with synthetic data only."""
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


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.store=Store(self.root/'data');self.project=self.store.add_project('Fixture',str(self.root))['id']
        self.chat=self.store.create_chat(self.project,'fixture','model')['id'];self.memory=LongMemory(self.store)
        self.message=self.store.add_message(self.chat,'user','请长期记住：本项目汇报时间调整为每周星期三上午。','fixture','model')
        self.batch={'project_id':self.project,'provider':'fixture','model':'model','chat_id':self.chat,
            'source':[{'message_id':self.message['id'],'content':self.message['content'],'time':self.message['updated_at']}]}

    def tearDown(self):self.temp.cleanup()
    def note(self,title='旧时间',actor='model',model='model'):
        item=self.memory.save_note(self.project,'fixture',model,'model',title,'每周星期二汇报。','已确认',actor=actor)
        return self.memory.transition_note(self.project,'fixture',model,item['id'],'accept',item['revision']) if item['status']=='candidate' else item
    def snapshot(self):
        with self.store._connection() as db:return {r['id']:dict(r) for r in db.execute("SELECT * FROM recall_documents WHERE kind='note'")}
    def plan(self,identity=None,merges=None):
        return {'notes':[{'id':identity,'title':'汇报时间','content':'每周星期三上午汇报。',
            'evidence':[{'message_id':self.message['id'],'quote':self.message['content']}],'merge_ids':merges or []}]}
    def get(self,identity):return self.memory.get(self.project,'fixture','model',identity)

    def test_create_merge_keeps_evidence_revisions_and_restore(self):
        old=self.note();duplicate=self.note('重复时间')
        changes=self.memory.apply_maintenance(self.batch,self.plan(old['id'],[duplicate['id']]),self.snapshot())
        result=self.get(changes[0]['id']);self.assertEqual(result['managed_by'],'auto');self.assertEqual(len(result['source_refs']),1)
        self.assertEqual(result['status'],'candidate');self.assertEqual(self.get(old['id'])['content'],'每周星期二汇报。')
        self.assertFalse(self.get(duplicate['id'])['archived'])
        self.memory.transition_note(self.project,'fixture','model',result['id'],'accept',result['revision'])
        self.assertEqual(self.get(old['id'])['status'],'superseded')
        self.assertTrue(self.get(duplicate['id'])['archived'])
        history=self.memory.note_history(self.project,'fixture','model',old['id'])
        prior=next(r for r in history if r['item']['content']=='每周星期二汇报。')
        with self.assertRaises(ValueError):self.memory.restore_note(self.project,'fixture','model',old['id'],prior['id'])
        self.assertEqual(prior['item']['content'],'每周星期二汇报。')
        with self.assertRaises(ValueError):self.memory.apply_maintenance(self.batch,self.plan(old['id']),self.snapshot())

    def test_manual_foreign_scope_and_concurrent_edit_protected(self):
        for old in (self.note(actor='user'),self.note(model='another-model')):
            with self.assertRaises(ValueError):self.memory.apply_maintenance(self.batch,self.plan(old['id']),self.snapshot())
        old=self.note(title='race');snapshot=self.snapshot()
        self.memory.save_note(self.project,'fixture','model','model','race','用户最新手动内容','手动',note_id=old['id'])
        with self.assertRaises(ValueError):self.memory.apply_maintenance(self.batch,self.plan(old['id']),snapshot)
        self.assertEqual(self.get(old['id'])['content'],'用户最新手动内容')

    def test_invalid_second_note_rolls_back_entire_plan(self):
        plan=self.plan();bad=self.plan()['notes'][0];bad['evidence'][0]['quote']='这段内容不存在于任何来源';plan['notes'].append(bad)
        with self.assertRaises(ValueError):self.memory.apply_maintenance(self.batch,plan,{})
        self.assertEqual(self.memory.search(self.project,'fixture','model')['counts']['notes'],0)

    def test_source_changed_during_llm_never_saved(self):
        self.store.update_message(self.message['id'],status='error')
        with self.assertRaises(ValueError):self.memory.apply_maintenance(self.batch,self.plan(),{})
        self.assertEqual(self.memory.search(self.project,'fixture','model')['counts']['notes'],0)

    def test_secrets_duplicate_and_bad_identifiers(self):
        plan=self.plan();plan['notes'][0]['content']='sk-'+'z'*32
        with self.assertRaises(ValueError):self.memory.apply_maintenance(self.batch,plan,{})
        plan=self.plan();plan['notes'][0]['id']=[]
        with self.assertRaises(ValueError):self.memory.apply_maintenance(self.batch,plan,{})
        first=self.memory.apply_maintenance(self.batch,self.plan(),{})
        self.assertEqual(len(first),1);self.assertEqual(self.memory.apply_maintenance(self.batch,self.plan(),{}),[])

    def test_history_restore_cannot_cross_scope(self):
        note=self.note();history=self.memory.note_history(self.project,'fixture','model',note['id'])
        with self.assertRaises(ValueError):self.memory.restore_note(self.project,'fixture','other',note['id'],history[0]['id'])
        other=self.note('other');revision=self.memory.note_history(self.project,'fixture','model',other['id'])[0]['id']
        with self.assertRaises(ValueError):self.memory.restore_note(self.project,'fixture','model',note['id'],revision)

    def test_hybrid_validates_scope_and_preserves_semantic_offset(self):
        own=self.memory.save_note(self.project,'fixture','model','model','用餐','资料 '*900+'只能吃蔬菜，不吃牛羊肉。','依据')
        hidden=self.note(model='hidden')
        with patch('semantic_memory.SemanticMemory.search',return_value={'available':True,'items':[
                {'id':hidden['id'],'score':0.99,'offset':0},{'id':own['id'],'score':0.7,'offset':2700}]}):
            result=self.memory.search(self.project,'fixture','model','可以点牛排吗')
            self.assertEqual(result['retrieval'],'hybrid');self.assertEqual([i['id'] for i in result['items']],[own['id']])
            recalled=self.memory.recall(self.project,'fixture','model','可以点牛排吗')
            self.assertIn('只能吃蔬菜',recalled[0]['content'])

    def test_semantic_failure_keeps_keywords(self):
        note=self.note()
        with patch('semantic_memory.SemanticMemory.search',side_effect=RuntimeError('synthetic')):
            result=self.memory.search(self.project,'fixture','model','星期二')
        self.assertEqual(result['retrieval'],'keyword');self.assertIn(note['id'],[i['id'] for i in result['items']])

if __name__=='__main__':unittest.main()
