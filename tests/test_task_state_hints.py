"""task_state_update failure hints: location, call_id choices, quote divergence. Offline only."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from context_state import STATE_FIELDS
from store import Store
import memory_settings


class TaskStateHintTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-task-state-')
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name); project = root / 'project'; project.mkdir()
        self.store = Store(root / 'data')
        self.project = self.store.add_project('Synthetic hints', project)
        self.chat = self.store.create_chat(self.project['id'], 'fixture', 'model')['id']
        memory_settings.update(self.store.data_dir, {'auto_enabled': False, 'semantic_enabled': False})
        recall = patch('long_memory.LongMemory.recall', return_value=[])
        recall.start(); self.addCleanup(recall.stop)
        self.user = self.store.add_message(self.chat, 'user', 'Keep the original report untouched please',
                                           provider='fixture', model='model')
        self.answer = self.store.add_message(self.chat, 'assistant', 'done', provider='fixture', model='model')
        self.store.save_tools(self.answer['id'], [
            {'name': 'read_file', 'arguments': {}, 'call_id': 'call_read', 'status': 'complete',
             'result': {'ok': True, 'result': 'alpha beta gamma delta epsilon'}},
            {'name': 'run_command', 'arguments': {}, 'call_id': 'call_run', 'status': 'complete',
             'result': {'ok': True, 'stdout': 'tests passed'}}])

    def save(self, source, field='completed'):
        state = {key: [] for key in STATE_FIELDS}
        state['goal'] = [{'text': 'goal', 'sources': [
            {'message_id': self.user['id'], 'quote': 'Keep the original report'}]}]
        state[field] = state.get(field, []) + [{'text': 'item', 'sources': [source]}]
        return self.store.save_task_state(self.chat, 'fixture', 'model', state)

    def error(self, source, field='completed'):
        with self.assertRaises(ValueError) as caught:
            self.save(source, field)
        return str(caught.exception)

    def test_valid_sources_still_save(self):
        saved = self.save({'message_id': self.answer['id'], 'call_id': 'call_read', 'quote': 'beta gamma delta'})
        self.assertEqual(saved['revision'], 1)

    def test_wrong_call_id_lists_choices_and_location(self):
        message = self.error({'message_id': self.answer['id'], 'call_id': 'call_typo', 'quote': 'beta gamma delta'})
        self.assertIn('completed[0].sources[0]', message)
        self.assertIn('call_read(read_file)', message)
        self.assertIn('call_run(run_command)', message)

    def test_assistant_without_call_id_suggests_call_ids(self):
        message = self.error({'message_id': self.answer['id'], 'quote': 'done done done'})
        self.assertIn('补上 call_id', message)
        self.assertIn('call_read', message)

    def test_quote_divergence_points_at_mismatch(self):
        message = self.error({'message_id': self.answer['id'], 'call_id': 'call_read',
                              'quote': 'alpha beta gamma OMEGA'})
        self.assertIn('前 17 字能匹配', message)
        self.assertIn('delta', message)

    def test_whitespace_only_difference_is_named(self):
        message = self.error({'message_id': self.user['id'], 'quote': 'Keep  the original\nreport'}, 'constraints')
        self.assertIn('constraints[0].sources[0]', message)
        self.assertIn('去掉空白后能匹配', message)

    def test_unknown_message_id_explains_which_id(self):
        message = self.error({'message_id': 'f' * 32, 'quote': 'Keep the original report'})
        self.assertIn('当前用户消息 message_id', message)

    def test_hint_excerpt_is_bounded(self):
        message = self.error({'message_id': self.answer['id'], 'call_id': 'call_read',
                              'quote': 'alpha beta XXXXXXXX'})
        self.assertLess(len(message), 400)


if __name__ == '__main__':
    unittest.main()
