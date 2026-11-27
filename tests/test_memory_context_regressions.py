"""Cross-layer recall regressions, using only synthetic temporary SQLite data."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from long_memory import LongMemory
from store import Store


class MemoryContextRegressions(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='memory-context-synthetic-',dir=ROOT/'work')
        self.addCleanup(self.temp.cleanup)
        root=Path(self.temp.name);directory=root/'project';directory.mkdir()
        self.store=Store(root/'data');self.project=self.store.add_project('Synthetic context',directory)
        self.chat=self.store.create_chat(self.project['id'],'fixture','model')
        self.memory=LongMemory(self.store)
    def message(self,content,role='user'):
        return self.store.add_message(self.chat['id'],role,content,provider='fixture',model='model')
    def test_legal_long_message_is_preserved_and_auto_query_is_bounded(self):
        content='Long legitimate request '+('x'*7000)+' TailSpecificKeyword'
        note=self.memory.save_note(self.project['id'],'fixture','model','model','TailSpecificKeyword',
            'Synthetic previously confirmed context for TailSpecificKeyword.','synthetic test')
        self.message(content)
        context=self.store.build_context(self.chat['id'],'fixture','model')
        self.assertEqual(context['messages'],[{'role':'user','content':content}])
        self.assertIn(note['id'],{row['id'] for row in context['recalled_memories']})
    def test_optional_recall_cannot_displace_current_message_budget(self):
        self.store.save_memory(self.project['id'],'fixture','model','model','resident '+('r'*55000))
        content='TriggerWord '+('x'*3900)
        self.message(content)
        baseline=self.store.build_context(self.chat['id'],'fixture','model')
        self.assertEqual(baseline['messages'][-1]['content'],content)
        for index in range(6):
            self.memory.save_note(self.project['id'],'fixture','model','model','TriggerWord '+str(index),
                'TriggerWord '+('n'*11000),'synthetic test')
        context=self.store.build_context(self.chat['id'],'fixture','model')
        self.assertEqual(context['messages'][-1]['content'],content)
        self.assertLessEqual(len(context['system'])+sum(len(row['content']) for row in context['messages']),60000)
    def test_concurrent_sync_is_idempotent_and_scope_stays_bound(self):
        for index in range(60):self.message('ConcurrentUniqueNeedle '+str(index),'user' if index%2==0 else 'assistant')
        with ThreadPoolExecutor(max_workers=4) as pool:
            counts=list(pool.map(lambda _:self.memory.sync(),range(4)))
        self.assertTrue(all(type(count) is int for count in counts))
        self.assertEqual(self.memory.sync(),0)
        with self.store._connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM recall_documents WHERE kind='archive'").fetchone()[0],60)
            self.assertEqual(db.execute('SELECT count(*) FROM recall_sources').fetchone()[0],60)
        self.assertEqual(self.memory.search(self.project['id'],'fixture','model','ConcurrentUniqueNeedle')['counts']['archive_messages'],60)
        self.assertEqual(self.memory.search(self.project['id'],'other','model','ConcurrentUniqueNeedle')['items'],[])


if __name__=='__main__':unittest.main(verbosity=2)
