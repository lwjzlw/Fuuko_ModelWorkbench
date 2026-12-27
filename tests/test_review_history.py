"""Data-only regressions for older-history excerpts and project-scoped drafts."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths
import attachments
import store


class HistoryTests(unittest.TestCase):
    def test_excerpt_preserves_old_wire_format_without_reencoding_the_whole_list_per_turn(self):
        rows = [dict(id=f'{i:032x}', role='assistant' if i%2 else 'user',
                     status='cancelled' if i%6==3 else 'complete',
                     content=('片段"\\\n'+str(i)+'🌱') * (1+i%16)) for i in range(1000)]
        dumps = json.dumps
        whole_lists = []

        def counted(value, **options):
            if isinstance(value, list):
                whole_lists.append(len(value))
            return dumps(value, **options)

        with patch.object(store.json, 'dumps', counted):
            digest = store._digest(rows, 12000)
        self.assertEqual(hashlib.sha256(digest.encode()).hexdigest(),
                         '161dfb7d6c034a7c23c9d61730ce0bd2e097bddf04604c78c7ad7917d2886e46')
        self.assertLess(len(whole_lists), 20)

    def test_excerpt_exact_budget_and_escaped_text(self):
        rows = [dict(id=f'{i:032x}', role='assistant' if i != 1 else 'user',
                     status='error' if i==2 else 'complete', content='\t"\\\n' * 400) for i in range(12)]
        for budget in (299,300,301,1024,3000,16000):
            with self.subTest(budget=budget):
                text = store._digest(rows, budget)
                if budget < 300:
                    self.assertEqual(text, '')
                    continue
                body = text.removeprefix(store.DIGEST_LABEL)
                self.assertLessEqual(len(body), budget)
                ids = [v['message_id'] for v in json.loads(body) if 'message_id' in v]
                self.assertIn(rows[1]['id'], ids)
                self.assertEqual(ids, sorted(set(ids)))


class DraftTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / 'main').mkdir()
        self.store = store.Store(root / 'data')
        self.pid = self.store.add_project('main', root / 'main')['id']
        self.chat = self.store.create_chat(self.pid, 'fixture', 'fixture')['id']
        self.aux = self.store.auxiliary_project(self.pid, 'other')['id']

    def upload(self):
        return attachments.create(self.store, self.pid, 'sample.txt', b'fixture')['id']

    def test_unreadable_draft_does_not_block_healthy_drafts_or_rewrite_data(self):
        self.store.save_draft(self.pid, 'new', 'keep me')
        self.store.save_draft(self.pid, self.chat, 'old')
        for bad in ('[', 'null', '[]', '{"attachment_ids":null}', '{"attachment_ids":[{}]}',
                    '{"text":[]}', '{"files":{}}', '{"settings":42}', '['*1100+']'*1100):
            with self.subTest(payload=bad[:50]):
                with self.store._connection() as db:
                    db.execute('UPDATE composer_drafts SET payload=? WHERE chat_key=?', (bad,self.chat))
                self.assertEqual([r['text'] for r in self.store.drafts()], ['keep me'])
                with self.store._connection() as db:
                    self.assertEqual(db.execute('SELECT payload FROM composer_drafts WHERE chat_key=?',
                                                (self.chat,)).fetchone()[0], bad)

    def test_shared_and_exclusive_draft_attachments_survive_auxiliary_move(self):
        first, shared = self.upload(), self.upload()
        self.store.save_draft(self.pid, 'new', 'still here', [], [shared])
        settings = {'provider':'fixture','model':'old','effort':'high'}
        self.store.save_draft(self.pid, self.chat, 'draft', ['local.txt'], [first,shared], settings)
        self.store.move_chat(self.chat, self.aux)
        saved = {d['chat_key']:d for d in store.Store(self.store.data_dir).drafts()}
        moved = saved[self.chat]
        self.assertEqual((moved['project_id'],moved['settings'],moved['files']), (self.aux,settings,['local.txt']))
        self.assertEqual(saved['new']['attachments'][0]['id'],shared)
        ids = [item['id'] for item in moved['attachments']]
        self.assertEqual(len(ids),2)
        self.assertEqual(ids[0],first)
        self.assertNotEqual(ids[1],shared)
        self.assertEqual(self.store.get_attachment(shared)['project_id'],self.pid)
        for identity in ids:
            self.assertEqual(self.store.get_attachment(identity)['project_id'],self.aux)
        self.store.save_draft(self.aux, self.chat, 'edited', [], ids)

    def test_missing_draft_attachment_rolls_back_move(self):
        identity = self.upload()
        self.store.save_draft(self.pid, self.chat, 'draft', [], [identity])
        Path(self.store.get_attachment(identity)['path']).unlink()
        with self.assertRaisesRegex(ValueError,'附件'):
            self.store.move_chat(self.chat, self.aux)
        self.assertEqual(self.store.chat_header(self.chat)['project_id'],self.pid)
        self.assertEqual(self.store.drafts()[0]['text'],'draft')


if __name__ == '__main__':
    unittest.main()
