"""Per-draft settings survive local SQLite reopen. No model or account access."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401
from store import Store


class DraftSettingsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.data = root / 'data'
        self.store = Store(self.data)
        self.project = self.store.add_project('A', root)['id']
        self.chat = self.store.create_chat(self.project, 'example', 'model-name')['id']

    def test_each_draft_owns_its_selection(self):
        model = {'provider': 'unavailable', 'model': 'family/model', 'effort': 'high',
                 'team_assist': True, 'team_assist_settings': {'mode': 'coordinate'}}
        team = {'provider': 'example', 'model': 'model-name', 'effort': '',
                'team_selection': {'mode': 'preset', 'id': 'named'}, 'team_effort': '',
                'question_id': 'ask-test'}
        self.store.save_draft(self.project, 'new', settings=model)
        self.store.save_draft(self.project, self.chat, 'answer', settings=team)
        rows = {r['chat_key']: r for r in Store(self.data).drafts()}
        self.assertEqual(rows[self.chat]['settings'], team)
        self.assertEqual(rows['new']['settings'], model)
        self.store.save_draft(self.project, 'new')
        self.assertEqual(self.store.drafts(), [rows[self.chat]])

    def test_reject_changes_outside_setting_schema(self):
        self.store.save_draft(self.project, self.chat, 'old client')
        for settings in ([], {}, {'model': 'alone'}, {'provider': 'alone'},
                         {'provider': 'example', 'model': 'name', 'api_key': 'fixture'},
                         {'effort': 1}, {'question_id': []}, {'team_assist': 'true'},
                         {'team_assist_settings': []}, {'team_selection': {'mode': 'other'}}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                self.store.save_draft(self.project, self.chat, 'new text', settings=settings)
        row, = self.store.drafts()
        self.assertEqual(row['text'], 'old client')
        self.assertIsNone(row['settings'])


if __name__ == '__main__':
    unittest.main()
