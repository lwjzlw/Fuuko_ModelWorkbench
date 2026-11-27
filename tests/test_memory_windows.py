"""Long-message paging, turn windows and consolidation provenance; synthetic only."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from auto_memory import AutoMemory
from long_memory import LongMemory
from store import Store
import memory_settings
import memory_worker


class MemoryWindowTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='mw-memory-windows-')
        self.addCleanup(self.temp.cleanup)
        root=Path(self.temp.name);(root/'project').mkdir()
        self.store=Store(root/'data');self.project=self.store.add_project('Synthetic',root/'project')['id']
        self.chat=self.store.create_chat(self.project,'fixture','model')['id']
        self.memory=LongMemory(self.store)
        memory_settings.update(self.store.data_dir,{'semantic_enabled':False,'idle_seconds':30})

    def add(self,text,role='user',**kwargs):
        return self.store.add_message(kwargs.pop('chat',self.chat),role,text,'fixture',kwargs.pop('model','model'),**kwargs)

    def test_whole_message_pages_reconstruct_original_from_middle_chunk(self):
        text='a'*5000+'UniqueMiddleNeedle'+'b'*12000+'终点'
        source=self.add(text);self.memory.sync()
        hit=self.memory.search(self.project,'fixture','model','UniqueMiddleNeedle')['items'][0]
        self.assertGreater(hit['source_offset'],0)
        output=[];args={'whole_message':True,'offset':0,'limit':1300}
        while True:
            page=self.memory.get(self.project,'fixture','model',hit['id'],**args)
            output.append(page['content'])
            self.assertLessEqual(len(page['content']),1300)
            if not page['has_more']:break
            args={k:v for k,v in page['read_arguments'].items() if k!='id'}
        self.assertEqual(''.join(output),text)
        self.assertEqual(page['total_chars'],len(text))
        self.assertEqual(source['id'],page['message_id'])

    def test_paging_detects_changed_source_and_keeps_scope(self):
        source=self.add('PagedSourceNeedle '+('x'*9000));self.memory.sync()
        hit=self.memory.search(self.project,'fixture','model','PagedSourceNeedle')['items'][0]
        page=self.memory.get(self.project,'fixture','model',hit['id'],whole_message=True,limit=50)
        self.store.update_message(source['id'],content='ChangedSourceNeedle '+('y'*9000))
        with self.assertRaisesRegex(ValueError,'已变化'):
            self.memory.get(self.project,'fixture','model',hit['id'],whole_message=True,offset=50,expected_sha256=page['sha256'])
        with self.assertRaises(ValueError):self.memory.get(self.project,'fixture','other',hit['id'],whole_message=True)
        for params in ({'offset':True},{'offset':-1},{'limit':0},{'limit':16001},{'whole_message':1},{'expected_sha256':'bad'}):
            with self.subTest(params=params),self.assertRaises(ValueError):
                self.memory.get(self.project,'fixture','model',hit['id'],**params)

    def test_missing_original_is_not_reported_as_complete_chunk(self):
        source=self.add('MissingOriginalNeedle');self.memory.sync()
        hit=self.memory.search(self.project,'fixture','model','MissingOriginalNeedle')['items'][0]
        self.store.update_message(source['id'],status='error')
        with self.assertRaisesRegex(ValueError,'不可用'):
            self.memory.get(self.project,'fixture','model',hit['id'],whole_message=True)

    def test_recall_deduplicates_overlapping_chunks_and_adds_bound_turn_partner(self):
        first=self.add('This is a human qualification that the following measurement is provisional.')
        second=self.add(('WindowNeedle '+('x'*500))*15,'assistant')
        self.memory.sync()
        recalled=self.memory.recall(self.project,'fixture','model','WindowNeedle',max_chars=6500)
        hits=[r for r in recalled if r['message_id']==second['id']]
        self.assertEqual(len(hits),1)
        self.assertEqual(hits[0]['turn_context'][0]['message_id'],first['id'])
        self.assertIn('provisional',hits[0]['turn_context'][0]['content'])
        self.assertLessEqual(len(json.dumps(recalled,ensure_ascii=False)),6500)
        self.assertTrue(hits[0]['read_arguments']['whole_message'])

    def test_neighbor_never_crosses_model_or_pending_reply(self):
        first=self.add('BoundNeighborNeedle human text');self.add('OTHER_MODEL_CANARY','assistant',model='other')
        self.memory.sync()
        recalled=self.memory.recall(self.project,'fixture','model','BoundNeighborNeedle')
        self.assertFalse(recalled[0].get('turn_context'))
        self.assertNotIn('OTHER_MODEL_CANARY',json.dumps(recalled))

    def test_delegation_and_runtime_messages_are_excluded_and_old_index_removed(self):
        first=self.add('OrdinaryNeedle initially indexed');self.memory.sync()
        identity='history_'+first['id']+'_0'
        with self.store._connection() as db:
            db.execute("UPDATE chats SET origin='delegation' WHERE id=?",(self.chat,))
        self.assertEqual(self.memory.search(self.project,'fixture','model','OrdinaryNeedle')['items'],[])
        with self.assertRaises(ValueError):self.memory.get(self.project,'fixture','model',identity)
        self.memory.sync()
        with self.store._connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM recall_documents WHERE message_id=?',(first['id'],)).fetchone()[0],0)
            self.assertIsNotNone(db.execute('SELECT id FROM messages WHERE id=?',(first['id'],)).fetchone())
        ordinary=self.store.create_chat(self.project,'fixture','model')['id']
        runtime=self.add('RuntimeCanary',chat=ordinary,origin='runtime')
        self.memory.sync()
        self.assertEqual(self.memory.search(self.project,'fixture','model','RuntimeCanary')['items'],[])
        with self.assertRaises(ValueError):
            self.memory.save_note(self.project,'fixture','model','model','Runtime note','RuntimeCanary','Synthetic',
                                  actor='model',chat_id=ordinary,message_id=runtime['id'])

    def test_consolidation_context_crosses_page_boundary_with_exact_source_offset(self):
        phrase='BOUNDARY_CONFIRMED_USER_PREFERENCE'
        text='x'*6985+phrase+'y'*2000
        user=self.add(text);self.add('Synthetic answer completed.','assistant')
        calls=[]
        def runner(request):
            calls.append(request);memory_worker.checked_request(request)
            note=[]
            if len(calls)==2:
                source=request['payload']['source'][0]
                self.assertNotIn(phrase,source['content'])
                self.assertIn(phrase,source['context_before']+source['content'])
                note=[{'id':None,'title':'Boundary fact','content':'Synthetic preference at the page boundary.',
                       'evidence':[{'message_id':user['id'],'quote':phrase}],'merge_ids':[]}]
            return {'plan':{'notes':note}}
        auto=AutoMemory(self.store,runner=runner);self.addCleanup(auto.stop)
        self.assertEqual(auto.run_once(force=True)['status'],'complete')
        result=auto.run_once(force=True)
        self.assertEqual(result['status'],'complete')
        item=self.memory.get(self.project,'fixture','model',result['changes'][0]['id'])
        self.assertEqual(item['source_refs'][0]['source_offset'],6985)
        pieces=[r['content'] for call in calls for r in call['payload']['source'] if r['message_id']==user['id']]
        self.assertEqual(''.join(pieces),text)

    def test_background_filter_and_recheck_reject_delegation(self):
        self.add('Synthetic genuine human preference before change.');self.add('Completed answer.','assistant')
        auto=AutoMemory(self.store,runner=lambda _:self.fail('A delegated source must not reach a model'))
        self.addCleanup(auto.stop)
        batch=auto._batch(force=True)
        with self.store._connection() as db:db.execute("UPDATE chats SET origin='delegation' WHERE id=?",(self.chat,))
        self.assertEqual(auto._claim(batch,'2026-10-27',20)[1],'source_changed')
        self.assertIsNone(auto._batch(force=True))
        with self.assertRaisesRegex(ValueError,'来源'):
            self.memory.apply_maintenance(batch,{'notes':[]},{})

    def test_failure_preserves_page_cursor_and_retry_context(self):
        self.add('x'*9000);self.add('Completed long source.','assistant')
        calls=[]
        def runner(request):
            calls.append(request)
            if len(calls)==2:raise ValueError('synthetic model failure')
            return {'plan':{'notes':[]}}
        auto=AutoMemory(self.store,runner=runner);self.addCleanup(auto.stop)
        self.assertEqual(auto.run_once(force=True)['status'],'complete')
        self.assertEqual(auto.run_once(force=True)['status'],'failed')
        self.assertEqual(auto.run_once(force=True)['status'],'complete')
        self.assertEqual(calls[1]['payload']['source'],calls[2]['payload']['source'])


if __name__=='__main__':unittest.main(verbosity=2)
