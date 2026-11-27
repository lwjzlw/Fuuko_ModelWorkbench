"""Rule visibility follows model delivery, including batched calls/checkpoints."""
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
sys.path.insert(0, str(Path(__file__).resolve().parent))
import native_tools
import worker
from test_harness_parallel_reads import SyntheticReadFixture


class RuleDeliveryTests(SyntheticReadFixture):
    def run_case(self, *, first_read=True, checkpoint=False):
        self.request['mode'] = 'full'
        sub = self.workspace / 'sub'
        sub.mkdir()
        (sub / 'AGENTS.md').write_text('RULE_SENTINEL: preserve originals', encoding='utf-8')
        (sub / 'source.txt').write_text('source', encoding='utf-8')
        seen, test = [], self
        def write(identity):
            return {'id': identity, 'name': 'write_file',
                    'arguments': {'path': 'sub/' + identity + '.txt', 'content': 'safe fixture'}}
        class Session:
            def __init__(self, **kwargs):
                self.position = 0
                self.checkpoint = kwargs['checkpoint_listener']
            def step(self, tool_results=None):
                self.position += 1
                if tool_results is not None:
                    seen.append([json.loads(row['content']) for row in tool_results])
                if self.position == 1:
                    first = {'id': 'read-0', 'name': 'read_file',
                             'arguments': {'path': 'sub/source.txt'}} if first_read else write('first')
                    return {'calls': [first, write('second')]}
                if self.position == 2:
                    test.assertFalse((sub / 'second.txt').exists())
                    if not first_read:
                        test.assertFalse((sub / 'first.txt').exists())
                    if checkpoint:
                        self.checkpoint({'count': 1})
                    return {'calls': [write('after-delivery')]}
                if self.position == 3 and checkpoint:
                    test.assertFalse((sub / 'after-delivery.txt').exists())
                    return {'calls': [write('after-reload')]}
                return {'text': 'done', 'calls': []}
        with patch.object(worker, 'emit'), patch.object(worker.transport, 'configure'):
            self.assertEqual(worker.run(self.request, session_factory=Session), 0)
        return sub, seen

    def test_read_and_write_in_same_model_response_cannot_skip_rules(self):
        sub, seen = self.run_case()
        self.assertTrue(seen[0][0]['ok'])
        self.assertIn('RULE_SENTINEL', json.dumps(seen[0][0]))
        self.assertEqual(seen[0][1]['error']['code'], 'rules_unseen')
        self.assertTrue(seen[1][0]['ok'])
        self.assertTrue((sub / 'after-delivery.txt').is_file())

    def test_repeated_writes_in_same_response_both_wait_for_rule_delivery(self):
        sub, seen = self.run_case(first_read=False)
        self.assertEqual([row['error']['code'] for row in seen[0]], ['rules_unseen', 'rules_unseen'])
        self.assertTrue((sub / 'after-delivery.txt').is_file())

    def test_checkpoint_does_not_commit_discarded_batch_rules(self):
        sub, seen = self.run_case(checkpoint=True)
        self.assertEqual(seen[1][0]['error']['code'], 'rules_unseen')
        self.assertIn('RULE_SENTINEL', json.dumps(seen[1][0]))
        self.assertTrue(seen[2][0]['ok'])
        self.assertTrue((sub / 'after-reload.txt').is_file())

    def test_wire_preview_invalidates_previously_visible_tool_rules(self):
        tools = self.tools(mode='full')
        sub = self.workspace / 'sub'
        sub.mkdir()
        (sub / 'AGENTS.md').write_text('RULE_SENTINEL', encoding='utf-8')
        (sub / 'source.txt').write_text('source', encoding='utf-8')
        result = tools.call('read_file', {'path': 'sub/source.txt'})
        payload = {'ok': True, 'result': {'padding': 'x' * 160000, **copy.deepcopy(result)}}
        rendered = worker.render_tool_payload(payload, on_truncate=tools.invalidate_rule_visibility)
        self.assertTrue(json.loads(rendered)['truncated'])
        self.assertNotIn('RULE_SENTINEL', rendered)
        with self.assertRaises(native_tools.ToolError) as caught:
            tools.call('write_file', {'path': 'sub/new.txt', 'content': 'fixture'})
        self.assertEqual(caught.exception.code, 'rules_unseen')
        self.assertFalse((sub / 'new.txt').exists())


if __name__ == '__main__':
    unittest.main()
