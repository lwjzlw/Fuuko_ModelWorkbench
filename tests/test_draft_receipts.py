"""Desktop submit and settlement use the same durable input identities."""
from pathlib import Path
import sys
import tempfile
import unittest
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: F401
from store import Store


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root/'data')
        self.project = self.store.add_project('test', self.root)['id']
        self.chat = self.store.create_chat(self.project, 'fixture', 'model')['id']
        self.run = uuid.uuid4().hex
        self.edit = uuid.uuid4().hex
        self.store.save_draft(self.project, self.chat, 'same', edit_id=self.edit, receipt_seq=0)

    def item(self, **kwargs):
        return dict(dict(id=uuid.uuid4().hex, text='same', consumed=False, edit_id=self.edit), **kwargs)

    def test_same_text_with_two_ids_and_edited_draft_survives_replay(self):
        one, two = self.item(), self.item(edit_id=uuid.uuid4().hex)
        first, = self.store.reconcile_inputs(self.chat, self.run, [one])
        self.assertEqual(self.store.drafts(), [])
        with self.assertRaisesRegex(ValueError, '同步'):
            self.store.save_draft(self.project, self.chat, 'stale', receipt_seq=0)
        self.store.save_draft(self.project, self.chat, 'same', edit_id=uuid.uuid4().hex, receipt_seq=first['seq'])
        changes = self.store.reconcile_inputs(self.chat, self.run, [one,two], settling=True)
        self.assertEqual([c['action'] for c in changes], ['accept','return','return'])
        reopened = Store(self.root/'data')
        self.assertEqual(reopened.drafts()[0]['text'], 'same\n\nsame\n\nsame')
        self.assertEqual(reopened.reconcile_inputs(self.chat,self.run,[one,two],settling=True), [])
        reopened.save_draft(self.project, self.chat, receipt_seq=changes[-1]['seq'])
        self.assertEqual(reopened.reconcile_inputs(self.chat,self.run,[one,two],settling=True), [])
        self.assertEqual(reopened.drafts(), [])
        self.assertNotIn('text', reopened.drafts(with_receipts=True)['receipts'][0])

    def test_consumed_input_does_not_reappear_after_reopen(self):
        self.store.reconcile_inputs(self.chat, self.run, [self.item(consumed=True)], settling=True)
        self.assertEqual(Store(self.root/'data').drafts(), [])

    def test_unconsumed_answer_keeps_its_question_binding(self):
        answer = self.item(question_id='original')
        self.store.reconcile_inputs(self.chat, self.run, [answer], settling=True)
        row = self.store.drafts()[0]
        self.assertEqual(row['settings']['question_id'], 'original')
        self.assertEqual(row['text'], 'same')
