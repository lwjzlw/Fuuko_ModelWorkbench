"""Claude Code tool cards: readable structured input and subagent labels. Synthetic stream-json only."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import cli_claude


class ClaudeToolDisplayTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.mapper = cli_claude._Mapper(lambda kind, **values: self.events.append({'type': kind, **values}))

    def tool_use(self, name, tool_id, raw, **extra):
        self.mapper.feed(json.dumps({'type': 'assistant', **extra, 'message': {'content': [
            {'type': 'tool_use', 'name': name, 'id': tool_id, 'input': raw}]}}))
        return self.events[-1]

    def test_bash_command_is_a_real_field_and_secrets_are_redacted(self):
        event = self.tool_use('Bash', 'b1', {'command': 'curl -H "Authorization: Bearer abcdefghijklmnop" x\nls',
                                              'description': 'List files'})
        self.assertEqual(event['arguments']['tool'], 'Bash')
        command = event['arguments']['input']['command']
        self.assertIn('\nls', command, 'newlines kept')
        self.assertNotIn('abcdefghijklmnop', command)
        self.assertEqual(event['arguments']['input']['description'], 'List files')

    def test_edit_bodies_are_clipped_with_line_counts(self):
        event = self.tool_use('Edit', 'e1', {'file_path': 'D:/p/a.py', 'old_string': 'a\nb', 'new_string': 'x' * 5000})
        self.assertEqual(event['arguments']['input']['file_path'], 'D:/p/a.py')
        self.assertEqual(event['arguments']['lines'], {'old_string': 2, 'new_string': 1})
        self.assertLess(len(event['arguments']['input']['new_string']), 1300)

    def test_todo_list_stays_structured(self):
        todos = [{'content': '读代码', 'status': 'completed', 'activeForm': '读代码中'}, {'content': '改测试', 'status': 'in_progress'}]
        event = self.tool_use('TodoWrite', 't1', {'todos': todos})
        self.assertEqual(event['arguments']['input']['todos'][1]['status'], 'in_progress')

    def test_subagent_tools_carry_the_agent_label(self):
        agent = self.tool_use('Agent', 'a1', {'description': 'Map tool display', 'prompt': 'long brief', 'subagent_type': 'Explore'})
        self.assertEqual(agent['target_agent_label'], 'Explore · Map tool display')
        child = self.tool_use('Grep', 'g1', {'pattern': 'toolPreview'}, parent_tool_use_id='a1', agent_id='agent-7')
        self.assertEqual((child['parent_call_id'], child['agent_id'], child['agent_label']),
                         ('cc-a1', 'agent-7', 'Explore · Map tool display'))
        self.mapper.feed(json.dumps({'type': 'user', 'parent_tool_use_id': 'a1', 'message': {'content': [
            {'type': 'tool_result', 'tool_use_id': 'g1', 'content': 'app.js:552\napp.js:559'}]}}))
        done = self.events[-1]
        self.assertEqual(done['agent_label'], 'Explore · Map tool display')
        self.assertEqual(done['result']['result']['output'], 'app.js:552\napp.js:559', 'multi-line output kept')


if __name__ == '__main__':
    unittest.main()
