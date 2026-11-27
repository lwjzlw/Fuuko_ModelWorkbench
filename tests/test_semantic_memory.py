"""Synthetic local vector-index tests and real, offline multilingual inference."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from store import Store
from long_memory import LongMemory
import semantic_memory as semantic

import local_settings
MODEL_DIR=local_settings.data_dir()/'models'/semantic.MODEL_FOLDER
WORK_DIR=ROOT/'work'/'memory-auto-20261013'


class FakeEmbedder:
    dimension=4
    model='synthetic-offline'
    fingerprint='synthetic-v1'
    def __init__(self):
        self.calls=[]
        self.hook=None
        self.bad=None
    def chunks(self,text,cancel_event=None):
        return [{'offset':start,'end':min(len(text),start+100),'text':text[start:start+100]}
                for start in range(0,len(text),80)]
    def embed(self,texts,cancel_event=None):
        self.calls.extend(texts)
        if self.hook:self.hook()
        if self.bad is not None:return [self.bad for text in texts]
        return [[1.0 if token in text.lower() else 0.01 for token in ('target','other','fruit','space')]
                for text in texts]


class SemanticMemoryTests(unittest.TestCase):
    def setUp(self):
        WORK_DIR.mkdir(parents=True,exist_ok=True)
        self.temp=tempfile.TemporaryDirectory(prefix='semantic-test-',dir=WORK_DIR)
        self.root=Path(self.temp.name)
        self.store=Store(self.root/'data')
        self.projects=[]
        for number in range(2):
            path=self.root/f'project-{number}';path.mkdir()
            self.projects.append(self.store.add_project('Synthetic',path)['id'])
        self.project=self.projects[0]
        self.provider,self.model='source-a','model-a'
        self.memory=LongMemory(self.store)
        self.fake=FakeEmbedder()
        self.semantic=semantic.SemanticMemory(self.store,embedder=self.fake)
        self.chat=self.store.create_chat(self.project,self.provider,self.model)['id']
    def tearDown(self):self.temp.cleanup()
    def note(self,text='target fact',**kwargs):
        return self.memory.save_note(kwargs.pop('project',self.project),kwargs.pop('provider',self.provider),
            kwargs.pop('model',self.model),kwargs.pop('scope','model'),'Synthetic',text,'Synthetic confirmed fact',**kwargs)
    def search(self,query='target',**kwargs):
        return self.semantic.search(kwargs.pop('project',self.project),kwargs.pop('provider',self.provider),
            kwargs.pop('model',self.model),query,**kwargs)
    def ids(self,**kwargs):return {row['id'] for row in self.search(**kwargs)['items']}

    def test_private_exact_source_model_project_and_shared_scope(self):
        own=self.note()
        same_project=self.note('target project',scope='project')
        global_note=self.note('target global',scope='global')
        foreign=self.note('target foreign',project=self.projects[1])
        self.note('target other-model',model='Model-a')
        self.note('target other-source',provider='source-b')
        self.assertEqual(self.semantic.sync()['indexed'],6)
        self.assertEqual(self.ids(),{own['id'],same_project['id'],global_note['id']})
        self.assertEqual(self.ids(provider='source-c'),{same_project['id'],global_note['id']})
        self.assertEqual(self.ids(model='unknown'),{same_project['id'],global_note['id']})
        self.assertEqual(self.ids(project=self.projects[1]),{foreign['id'],global_note['id']})

    def test_archive_delete_restore_and_stale_content_excluded_immediately(self):
        item=self.note()
        self.semantic.sync()
        self.memory.archive(self.project,self.provider,self.model,item['id'],True)
        self.assertFalse(self.ids())
        self.assertEqual(self.semantic.sync()['removed'],1)
        self.memory.archive(self.project,self.provider,self.model,item['id'],False)
        self.assertEqual(self.semantic.sync()['indexed'],1)
        self.note('other changed content',note_id=item['id'])
        self.assertFalse(self.ids())
        self.assertEqual(self.semantic.sync()['indexed'],1)
        self.assertEqual(self.ids(),{item['id']})
        with self.store._connection() as db:db.execute('DELETE FROM recall_documents WHERE id=?',(item['id'],))
        self.assertFalse(self.ids())
        self.assertEqual(self.semantic.sync()['removed'],1)
        with self.store._connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM semantic_vectors').fetchone()[0],0)

    def test_incremental_hash_same_text_stamp_and_fingerprint_rebuild(self):
        item=self.note()
        self.assertEqual(self.semantic.sync()['indexed'],1)
        count=len(self.fake.calls)
        self.assertEqual(self.semantic.sync()['indexed'],0)
        self.assertEqual(len(self.fake.calls),count)
        self.note('target fact',note_id=item['id'])
        self.assertEqual(self.semantic.sync()['indexed'],0)
        self.assertEqual(self.ids(),{item['id']})
        self.fake.fingerprint='synthetic-v2'
        self.assertFalse(self.ids())
        self.assertEqual(self.semantic.sync()['indexed'],1)
        self.assertEqual(self.ids(),{item['id']})

    def test_search_never_indexes_implicitly_and_sync_limit_is_incremental(self):
        for index in range(3):self.note('target '+str(index))
        self.assertFalse(self.ids())
        self.assertEqual(self.fake.calls,[])
        first=self.semantic.sync(max_documents=1)
        self.assertEqual((first['indexed'],first['pending']),(1,2))
        second=self.semantic.sync(max_documents=1)
        self.assertEqual((second['indexed'],second['pending']),(1,1))
        self.assertEqual(self.semantic.sync()['indexed'],1)
        self.assertEqual(len(self.ids()),3)

    def test_long_document_tail_offsets_and_result_only_contains_identifiers(self):
        item=self.note('other '*900+' TARGET important tail')
        self.semantic.sync()
        found=self.search()['items'][0]
        self.assertEqual(found['id'],item['id'])
        self.assertGreater(found['offset'],5000)
        self.assertIn('TARGET',item['content'][found['offset']:found['end_offset']])
        self.assertEqual(set(found),{'id','score','offset','end_offset'})

    def test_cancel_before_start_and_mid_document_has_no_partial_commit(self):
        item=self.note('target '*100)
        stop=threading.Event();stop.set()
        first=self.semantic.sync(cancel_event=stop)
        self.assertTrue(first['cancelled']);self.assertEqual(self.fake.calls,[])
        stop.clear();self.fake.hook=stop.set
        second=self.semantic.sync(cancel_event=stop)
        self.assertTrue(second['cancelled']);self.assertEqual(second['indexed'],0)
        with self.store._connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM semantic_documents').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM semantic_vectors').fetchone()[0],0)
        stop.clear();self.fake.hook=None
        self.assertEqual(self.semantic.sync()['indexed'],1)
        stop.set();self.assertTrue(self.search(cancel_event=stop)['cancelled'])

    def test_changed_source_during_inference_never_commits_stale_vector(self):
        item=self.note()
        def changed():
            self.fake.hook=None
            self.note('other changed while encoding',note_id=item['id'])
        self.fake.hook=changed
        result=self.semantic.sync()
        self.assertEqual((result['indexed'],result['pending']),(0,1))
        self.assertFalse(self.ids())
        self.assertEqual(self.semantic.sync()['indexed'],1)

    def test_bad_model_vectors_rejected_and_bad_persisted_vectors_skipped(self):
        item=self.note()
        for value in ([1,2], [0,0,0,0], [float('nan'),0,0,1], [float('inf'),0,0,1]):
            with self.subTest(value=value):
                self.fake.bad=value
                result=self.semantic.sync()
                self.assertFalse(result['available']);self.assertEqual(result['indexed'],0)
        self.fake.bad=None;self.semantic.sync()
        with self.store._connection() as db:
            db.execute('UPDATE semantic_vectors SET vector=? WHERE document_id=?',
                       (struct.pack('<4f',float('nan'),1,2,3),item['id']))
        result=self.search()
        self.assertEqual(result['items'],[]);self.assertGreater(result['corrupt_vectors_skipped'],0)

    def test_invalid_query_embedding_count_never_becomes_a_fake_result(self):
        self.note();self.semantic.sync()
        with patch.object(self.fake,'embed',return_value=[]):
            result=self.search()
        self.assertFalse(result['available']);self.assertEqual(result['code'],'vector_count')
        self.assertEqual(result['items'],[])

    def test_current_chat_and_kind_filters_and_cross_project_exclusion_rejected(self):
        message=self.store.add_message(self.chat,'assistant','target history',self.provider,self.model)
        self.memory.sync()
        note=self.note('target note')
        self.semantic.sync()
        self.assertEqual(self.ids(exclude_chat_id=self.chat),{note['id']})
        self.assertEqual(self.ids(kind='note'),{note['id']})
        self.assertTrue(all(row['id'].startswith('history_') for row in self.search(kind='archive')['items']))
        other=self.store.create_chat(self.projects[1],self.provider,self.model)['id']
        with self.assertRaises(ValueError):self.search(exclude_chat_id=other)

    def test_defense_redacts_old_index_secrets_before_local_embedding(self):
        item=self.note()
        secret='sk-SYNTHETICNOTREALPRIVATEKEY12345'
        with self.store._connection() as db:
            db.execute('UPDATE recall_documents SET title=?,content=? WHERE id=?',('target '+secret,'target '+secret,item['id']))
        self.semantic.sync()
        self.search(query='target '+secret)
        self.assertNotIn(secret,json.dumps(self.fake.calls))

    def test_missing_model_and_bad_assets_are_explicitly_unavailable_offline(self):
        absent=semantic.SemanticMemory(self.store,model_dir=self.root/'missing-model')
        with patch('socket.create_connection',side_effect=AssertionError('network forbidden')):
            self.assertEqual(absent.status()['code'],'model_missing')
            self.assertFalse(absent.sync()['available'])
            self.assertFalse(absent.search(self.project,self.provider,self.model,'target')['available'])
        bad=self.root/'bad-model';bad.mkdir()
        for name in ('model.onnx','tokenizer.json','manifest.json'):(bad/name).write_text('{}')
        wrong=semantic.SemanticMemory(self.store,model_dir=bad)
        self.assertEqual(wrong.status()['code'],'model_integrity')
        (bad/'manifest.json').write_text('[]')
        self.assertEqual(wrong.status()['code'],'model_integrity')

    def test_validation_and_concurrent_sync_are_bounded(self):
        for fields in ({'limit':True},{'limit':0},{'limit':51},{'query':''},{'query':'x'*5001},{'kind':'invalid'}):
            with self.subTest(fields=fields):
                with self.assertRaises(ValueError):self.search(**fields)
        for limit in (False,0,-1,10001):
            with self.assertRaises(ValueError):self.semantic.sync(max_documents=limit)
        for index in range(5):self.note('target concurrent '+str(index))
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _:semantic.SemanticMemory(self.store,embedder=self.fake).sync(),range(2)))
        self.assertTrue(all(result['available'] for result in results))
        self.assertEqual(len(self.ids()),5)
        with self.store._connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM semantic_documents').fetchone()[0],5)


@unittest.skipUnless((MODEL_DIR/'manifest.json').is_file(),'public local embedding model not installed')
class RealLocalEmbeddingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        WORK_DIR.mkdir(parents=True,exist_ok=True)
        start=time.perf_counter()
        with patch('socket.create_connection',side_effect=AssertionError('inference must be offline')):
            cls.engine=semantic._backend(MODEL_DIR)
        cls.load_seconds=time.perf_counter()-start

    def test_real_multilingual_paraphrase_ranking_and_cache(self):
        with tempfile.TemporaryDirectory(prefix='semantic-real-',dir=WORK_DIR) as folder:
            root=Path(folder);project=root/'project';project.mkdir()
            store=Store(root/'data');pid=store.add_project('Synthetic',project)['id']
            memory=LongMemory(store)
            documents=[
                '用户希望回答使用简体中文，并且简短直接。',
                '修改原文件前必须先复制一份，方便出错时还原。',
                '按月订阅可以在账户设置页面关闭自动续费。',
                '项目的数据库使用SQLite，备份文件保存在本地磁盘。',
                '晚餐准备番茄鸡蛋面，加少量盐。',
                'GPU驱动更新后需要重新启动计算机。']
            ids=[]
            for text in documents:
                ids.append(memory.save_note(pid,'fixture','model','model','Synthetic',text,'Synthetic fixture')['id'])
            index=semantic.SemanticMemory(store,model_dir=MODEL_DIR)
            with patch('socket.create_connection',side_effect=AssertionError('inference must be offline')):
                start=time.perf_counter();result=index.sync();sync_seconds=time.perf_counter()-start
                self.assertTrue(result['available']);self.assertEqual(result['indexed'],6)
                cases=[('他不喜欢长篇大论，回复最好讲汉语。',0),
                       ('怎样阻止会员下个月继续扣钱？',2),
                       ('How should we preserve the original before making changes?',1)]
                for query,expected in cases:
                    with self.subTest(query=query):
                        start=time.perf_counter();found=index.search(pid,'fixture','model',query)
                        elapsed=time.perf_counter()-start
                        self.assertEqual(found['items'][0]['id'],ids[expected])
                        self.assertLess(elapsed,5)
                self.assertIs(index._embedder(),self.engine)
            self.assertLess(sync_seconds,15)

    def test_real_long_chinese_token_offsets_and_inference_cancellation(self):
        text='这是一段合成无关说明。'*450+'特殊决定：用户现在只吃素食，不吃任何肉类。'
        parts=self.engine.chunks(text)
        self.assertGreater(len(parts),1)
        self.assertIn('特殊决定',parts[-1]['text'])
        self.assertEqual(parts[-1]['text'],text[parts[-1]['offset']:parts[-1]['end']])
        stop=threading.Event()
        timer=threading.Timer(0.01,stop.set)
        timer.start();start=time.perf_counter()
        try:
            with self.assertRaises(semantic.SemanticCancelled):
                self.engine.embed(['合成任务取消测试。'*80]*16,cancel_event=stop)
        finally:timer.cancel()
        self.assertLess(time.perf_counter()-start,3)
        self.assertEqual(len(self.engine.embed(['取消后本地推理仍然可用。'])[0]),384)

    def test_real_semantic_match_reaches_long_note_tail(self):
        with tempfile.TemporaryDirectory(prefix='semantic-tail-',dir=WORK_DIR) as folder:
            root=Path(folder);project=root/'project';project.mkdir()
            store=Store(root/'data');pid=store.add_project('Synthetic',project)['id']
            memory=LongMemory(store)
            content='这是一段合成无关说明。'*450+'特殊决定：用户现在只吃素食，不吃任何肉类。'
            note=memory.save_note(pid,'fixture','model','model','Synthetic',content,'Synthetic fixture')
            index=semantic.SemanticMemory(store,model_dir=MODEL_DIR)
            self.assertTrue(index.sync()['available'])
            found=index.search(pid,'fixture','model','他最近改变了饮食习惯，还能给他点牛排吗？')['items'][0]
            self.assertEqual(found['id'],note['id'])
            self.assertGreater(found['offset'],4000)
            self.assertIn('素食',content[found['offset']:found['end_offset']])


if __name__=='__main__':unittest.main(verbosity=2)
