"""R13: per-turn material must not change the system prompt or older history."""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import worker  # noqa: E402
from store import Store  # noqa: E402


class StablePrefixTests(unittest.TestCase):
    def test_system_prompt_ignores_turn_ids(self):
        tools = SimpleNamespace(workspace=Path('synthetic'), project_instructions=lambda: '')
        base = {'mode': 'full', 'system': 'MEMORY', 'chat_id': 'c' * 32}
        with patch.object(worker, 'global_rules', return_value='RULE'):
            first = worker.system_prompt({**base, 'source_message_id': 'a' * 32, 'assistant_message_id': 'b' * 32}, tools)
            second = worker.system_prompt({**base, 'source_message_id': 'd' * 32, 'assistant_message_id': 'e' * 32}, tools)
        self.assertEqual(first, second)
        self.assertNotIn('a' * 32, first)

    def test_turn_note_only_touches_latest_user_message(self):
        request = {'chat_id': 'c' * 32, 'source_message_id': 'a' * 32, 'assistant_message_id': 'b' * 32,
                   'turn_context': 'STATE_AND_RECALL'}
        history = [{'role': 'user', 'content': 'old'}, {'role': 'assistant', 'content': 'reply'},
                   {'role': 'user', 'content': 'new question'}]
        sent = worker.with_turn_note(history, worker.turn_note(request))
        self.assertEqual(sent[:2], history[:2])
        self.assertEqual(history[2]['content'], 'new question')  # caller's list is not mutated
        self.assertTrue(sent[2]['content'].startswith(worker.TURN_NOTE_OPEN))
        self.assertTrue(sent[2]['content'].endswith('new question'))
        for marker in ('a' * 32, 'b' * 32, 'STATE_AND_RECALL'):
            self.assertIn(marker, sent[2]['content'])

    def test_turn_note_on_block_content_and_empty(self):
        blocks = [{'type': 'text', 'text': 'look'}, {'type': 'image', 'mime': 'image/png', 'data': 'AA=='}]
        sent = worker.with_turn_note([{'role': 'user', 'content': blocks}], worker.turn_note({'turn_context': 'X'}))
        self.assertEqual(sent[0]['content'][1:], blocks)
        self.assertEqual(sent[0]['content'][0]['type'], 'text')
        self.assertEqual(worker.turn_note({}), '')
        same = [{'role': 'user', 'content': 'q'}]
        self.assertIs(worker.with_turn_note(same, ''), same)

    def test_build_context_system_stable_when_task_state_changes(self):
        with tempfile.TemporaryDirectory(prefix='r13-') as folder:
            store = Store(Path(folder) / 'data')
            project_dir = Path(folder) / 'project'; project_dir.mkdir()
            project = store.add_project('p', str(project_dir))
            chat = store.create_chat(project['id'], 'fixture', 'model')['id']
            user = store.add_message(chat, 'user', 'Keep the original files intact please', 'fixture', 'model')
            store.add_message(chat, 'assistant', 'ok', 'fixture', 'model')
            store.add_message(chat, 'user', 'next', 'fixture', 'model')
            before = store.build_context(chat, 'fixture', 'model')
            store.save_task_state(chat, 'fixture', 'model', {'constraints': [{'text': 'TASK_STATE_MARK', 'sources': [
                {'message_id': user['id'], 'quote': 'Keep the original files'}]}]}, expected_revision=0)
            after = store.build_context(chat, 'fixture', 'model')
        self.assertEqual(before['system'], after['system'])
        self.assertIn('TASK_STATE_MARK', after['turn_context'])
        self.assertEqual(before['messages'], after['messages'])

    def test_checked_request_rejects_bad_turn_context(self):
        with tempfile.TemporaryDirectory() as folder:
            base = {'provider': 'fixture', 'model': 'm', 'workspace': folder, 'data_dir': folder,
                    'run_id': 'r', 'project_id': 'p', 'messages': [{'role': 'user', 'content': 'q'}]}
            self.assertEqual(worker.checked_request({**base, 'turn_context': 'ok'})['turn_context'], 'ok')
            with self.assertRaises(worker.ToolError):
                worker.checked_request({**base, 'turn_context': 5})


if __name__ == '__main__':
    unittest.main()
