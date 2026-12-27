"""Open the same SQLite database through independent connections, as workers do."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths
import memory_lifecycle
from long_memory import LongMemory
from store import Store


class MigrationTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.store = Store(root.name)

    def parallel(self, start):
        barrier = Barrier(8)

        def open_one(_):
            barrier.wait(timeout=10)
            start()

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(open_one, range(8)))

    def test_recall_first_open_serializes_schema_and_fts(self):
        self.parallel(lambda: LongMemory(self.store))
        with self.store._connection() as db:
            columns = {row['name'] for row in db.execute('PRAGMA table_info(recall_documents)')}
            self.assertTrue({'managed_by', 'source_refs', *memory_lifecycle.COLUMNS} <= columns)
            db.execute("INSERT INTO recall_fts(recall_fts,rank) VALUES('integrity-check',1)")

    def test_failed_migration_leaves_old_note_intact_and_retryable(self):
        with self.store._connection() as db:
            db.execute('''CREATE TABLE recall_documents(
                id TEXT PRIMARY KEY, kind TEXT, scope TEXT, project_id TEXT, provider TEXT,
                model TEXT, title TEXT, content TEXT, chat_id TEXT, message_id TEXT,
                updated_at TEXT, archived INTEGER)''')
            db.execute("""INSERT INTO recall_documents VALUES(
                'n','note','global','','','','title','legacy searchable body','','','time',0)""")
        with patch.object(memory_lifecycle,'ensure_schema',side_effect=RuntimeError('interrupted')):
            with self.assertRaisesRegex(RuntimeError,'interrupted'):
                LongMemory(self.store)
        with self.store._connection() as db:
            self.assertEqual(db.execute('SELECT content FROM recall_documents').fetchone()[0],
                             'legacy searchable body')
            self.assertNotIn('managed_by',{r['name'] for r in db.execute('PRAGMA table_info(recall_documents)')})
            self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='recall_fts'").fetchone())
        LongMemory(self.store)
        with self.store._connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM recall_fts WHERE recall_fts MATCH 'searchable'").fetchone()[0],1)
            self.assertEqual(db.execute('SELECT managed_by FROM recall_documents').fetchone()[0],'user')

    def test_concurrent_old_store_upgrade_preserves_content_and_schema_version(self):
        with self.store._connection() as db:
            db.execute("INSERT INTO projects(id,name,path,created_at) VALUES('p','old','synthetic','time')")
            db.execute('ALTER TABLE projects DROP COLUMN archived')
            db.execute('ALTER TABLE organization_events DROP COLUMN source_message_id')
        self.parallel(lambda: Store(self.store.data_dir))
        with self.store._connection() as db:
            self.assertEqual(tuple(db.execute("SELECT name,archived FROM projects WHERE id='p'").fetchone()), ('old',0))
            self.assertIn('source_message_id',{r['name'] for r in db.execute('PRAGMA table_info(organization_events)')})
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],10)
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')

    def test_base_initialization_does_not_reset_an_upgraded_version(self):
        with patch('organization_store.OrganizationStore'):
            Store(self.store.data_dir)
        with self.store._connection() as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],10)


if __name__ == '__main__':
    unittest.main()
