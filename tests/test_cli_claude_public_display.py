"""Claude public display events. Synthetic protocol samples, no model or account access."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401
import cli_claude
from cli_process import ProcessRecorder


class ClaudePublicDisplayTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.mapper = cli_claude._Mapper(self.emit)

    def emit(self, kind, **values):
        self.events.append({'type': kind, **values})

    def feed(self, value):
        return self.mapper.feed(json.dumps(value))

    def test_complete_main_text_is_displayed_without_partial_stream_events(self):
        event = {'type': 'assistant', 'message': {'id': 'main', 'model': 'claude-main', 'content': [
            {'type': 'text', 'text': 'Reading the project.'},
            {'type': 'tool_use', 'id': 'read', 'name': 'Read', 'input': {'file_path': 'README.md'}},
        ]}}
        self.feed(event)
        self.feed(event)
        self.assertEqual([event['text'] for event in self.events if event['type'] == 'delta'], ['Reading the project.'])
        self.assertEqual(''.join(self.mapper.text), 'Reading the project.')
        self.assertEqual(self.mapper.model, 'claude-main')

    def test_complete_main_text_after_stream_does_not_duplicate_the_draft(self):
        for event in [
            {'type': 'message_start', 'message': {'id': 'main', 'model': 'claude-main'}},
            {'type': 'content_block_start', 'content_block': {'type': 'text'}},
            {'type': 'content_block_delta', 'delta': {'type': 'text_delta', 'text': 'Public text'}},
        ]:
            self.feed({'type': 'stream_event', 'event': event})
        self.feed({'type': 'assistant', 'uuid': 'wrapped', 'message': {'id': 'main', 'content': [
            {'type': 'text', 'text': 'Public text'}]}})
        self.assertEqual([event['text'] for event in self.events if event['type'] == 'delta'], ['Public text'])
        self.feed({'type': 'assistant', 'message': {'id': 'second', 'content': [
            {'type': 'text', 'text': 'Second message'}]}})
        self.assertEqual(''.join(self.mapper.text), 'Public text\n\nSecond message')

    def test_child_public_text_has_origin_and_keeps_main_answer_fields_separate(self):
        self.feed({'type': 'assistant', 'message': {'content': [
            {'type': 'tool_use', 'id': 'agent', 'name': 'Agent',
             'input': {'description': 'Check UI', 'subagent_type': 'Explore'}}]}})
        self.events.clear()
        event = {'type': 'assistant', 'parent_tool_use_id': 'agent', 'agent_id': 'reader',
                 'message': {'id': 'child', 'model': 'claude-child', 'content': [
                     {'type': 'thinking', 'thinking': 'PRIVATE_MARKER'},
                     {'type': 'text', 'text': 'Child found a display issue.'}]}}
        self.feed(event)
        self.feed(event)
        self.assertEqual(len(self.events), 1)
        progress = self.events[0]
        self.assertEqual((progress['type'], progress['segment']['final']), ('text', False))
        self.assertEqual((progress['parent_call_id'], progress['agent_id'], progress['agent_label']),
                         ('cc-agent', 'reader', 'Explore · Check UI'))
        self.assertIn('Child found a display issue.', progress['text'])
        self.assertNotIn('PRIVATE_MARKER', json.dumps(self.events))
        self.assertEqual(self.mapper.text, [])
        self.assertEqual(self.mapper.model, '')
        self.assertEqual(self.mapper.finals, [])
        self.assertEqual(self.mapper.usage, {})

    def test_partial_stream_is_completed_from_the_public_assistant_block(self):
        self.feed({'type': 'stream_event', 'event': {'type': 'message_start', 'message': {'id': 'main'}}})
        self.feed({'type': 'stream_event', 'event': {'type': 'content_block_start', 'index': 0,
                                                   'content_block': {'type': 'text'}}})
        self.feed({'type': 'stream_event', 'event': {'type': 'content_block_delta', 'index': 0,
                                                   'delta': {'type': 'text_delta', 'text': 'Public'}}})
        self.feed({'type': 'assistant', 'message': {'id': 'main', 'content': [
            {'type': 'text', 'text': 'Public full message'}, {'type': 'text', 'text': 'Second block'}]}})
        self.assertEqual(''.join(self.mapper.text), 'Public full message\n\nSecond block')
        self.assertEqual([event['text'] for event in self.events if event['type'] == 'delta'],
                         ['Public', ' full message', '\n\nSecond block'])

    def test_background_status_is_public_bounded_and_does_not_finish_the_run(self):
        event = {'type': 'system', 'subtype': 'background_tasks_changed', 'tasks': [{'task_id': 'bg'}]}
        self.assertEqual(self.feed(event), event)
        self.feed(event)
        self.feed({'type': 'system', 'subtype': 'task_notification', 'task_id': 'bg',
                   'status': 'failed', 'summary': 'x' * 1000 + ' token=abcdefghijklmnop'})
        self.assertEqual(len(self.events), 2)
        self.assertTrue(all(event['type'] == 'status' for event in self.events))
        self.assertIn('1 项后台任务运行中', self.events[0]['text'])
        self.assertIn('失败', self.events[1]['text'])
        self.assertLess(len(self.events[1]['text']), 250)
        self.assertIsNone(self.mapper.result)
        self.assertEqual(self.mapper.text, [])

    def test_nonstreamed_main_note_reaches_the_existing_process_recorder(self):
        recorder = ProcessRecorder({}, self.emit)
        mapper = cli_claude._Mapper(recorder)
        mapper.feed(json.dumps({'type': 'assistant', 'message': {'content': [
            {'type': 'text', 'text': 'Reading project files.'},
            {'type': 'tool_use', 'id': 'read', 'name': 'Read', 'input': {'file_path': 'README.md'}}]}}))
        progress = [event for event in self.events if event['type'] == 'text']
        self.assertEqual(len(progress), 1)
        self.assertEqual(progress[0]['text'], 'Reading project files.')
        self.assertFalse(progress[0]['segment']['final'])


if __name__ == '__main__':
    unittest.main()
