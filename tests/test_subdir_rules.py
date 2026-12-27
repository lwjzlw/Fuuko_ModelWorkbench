"""R06: subdirectory AGENTS.md becomes visible before the first write there."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)

from native_tools import NativeTools, ToolError  # noqa: E402
from store import Store  # noqa: E402


class SubdirRulesTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.workspace = base / 'project'
        self.sub = self.workspace / 'sub'
        self.sub.mkdir(parents=True)
        self.data = base / 'data'
        store = Store(self.data)
        project = store.add_project('rules', str(self.workspace))
        self.request = {'workspace': str(self.workspace), 'data_dir': str(self.data), 'run_id': 'r06',
                        'project_id': project['id'], 'provider': 'fixture', 'model': 'model', 'mode': 'full'}
        (self.workspace / 'AGENTS.md').write_text('# root rule', encoding='utf-8')
        (self.sub / 'AGENTS.md').write_text('# sub rule: 中文注释', encoding='utf-8')
        (self.sub / 'a.txt').write_text('alpha', encoding='utf-8')

    def tearDown(self):
        self.tools.close()
        self.temp.cleanup()

    def make(self, mode='full'):
        self.tools = NativeTools(dict(self.request, mode=mode))
        prompt = self.tools.project_instructions()
        return prompt

    def test_prompt_rules_not_repeated_but_subdir_rule_attached_once(self):
        prompt = self.make()
        self.assertIn('# root rule', prompt)
        self.assertNotIn('# sub rule', prompt)
        top = self.tools.call('read_file', {'path': 'AGENTS.md'})
        self.assertNotIn('applicable_rules', top)
        first = self.tools.call('read_file', {'path': 'sub/a.txt'})
        rules = first['applicable_rules']
        self.assertEqual([Path(r['path']).name for r in rules], ['AGENTS.md'])
        self.assertEqual(Path(rules[0]['path']).parent, self.sub.resolve())
        self.assertIn('中文注释', rules[0]['content'])
        again = self.tools.call('list_directory', {'path': 'sub'})
        self.assertNotIn('applicable_rules', again)

    def test_first_write_refused_until_rule_seen(self):
        self.make()
        with self.assertRaises(ToolError) as caught:
            self.tools.call('write_file', {'path': 'sub/new.txt', 'content': 'x', 'create_only': True})
        self.assertEqual(caught.exception.code, 'rules_unseen')
        self.assertIn('# sub rule', caught.exception.message)
        self.assertFalse((self.sub / 'new.txt').exists())
        done = self.tools.call('write_file', {'path': 'sub/new.txt', 'content': 'x', 'create_only': True})
        self.assertNotIn('applicable_rules', done)
        self.assertEqual((self.sub / 'new.txt').read_text(encoding='utf-8'), 'x')

    def test_read_first_then_write_not_refused(self):
        self.make()
        self.tools.call('read_file', {'path': 'sub/a.txt'})
        self.tools.call('edit_file', {'path': 'sub/a.txt', 'old_text': 'alpha', 'new_text': 'ALPHA'})
        self.assertEqual((self.sub / 'a.txt').read_text(encoding='utf-8'), 'ALPHA')

    def test_rule_change_midrun_is_shown_again(self):
        self.make()
        self.tools.call('read_file', {'path': 'sub/a.txt'})
        (self.sub / 'AGENTS.md').write_text('# sub rule v2', encoding='utf-8')
        with self.assertRaises(ToolError) as caught:
            self.tools.call('edit_file', {'path': 'sub/a.txt', 'old_text': 'alpha', 'new_text': 'B'})
        self.assertIn('v2', caught.exception.message)
        self.assertIn('中途改变', caught.exception.message)
        self.assertEqual((self.sub / 'a.txt').read_text(encoding='utf-8'), 'alpha')

    def test_root_rule_change_detected_after_prompt(self):
        self.make()
        (self.workspace / 'AGENTS.md').write_text('# root rule v2', encoding='utf-8')
        result = self.tools.call('read_file', {'path': 'sub/a.txt'})
        texts = [r['content'] for r in result['applicable_rules']]
        self.assertEqual(texts, ['# root rule v2', '# sub rule: 中文注释'])   # outermost first

    def test_reading_the_rule_file_itself_counts_as_seen(self):
        self.make()
        result = self.tools.call('read_file', {'path': 'sub/AGENTS.md'})
        self.assertNotIn('applicable_rules', result)
        self.tools.call('write_file', {'path': 'sub/b.txt', 'content': 'y', 'create_only': True})

    def test_own_rule_edit_is_not_reflagged(self):
        self.make()
        self.tools.call('read_file', {'path': 'sub/AGENTS.md'})
        self.tools.call('edit_file', {'path': 'sub/AGENTS.md', 'old_text': 'sub rule', 'new_text': 'sub rule!'})
        self.tools.call('write_file', {'path': 'sub/c.txt', 'content': 'z', 'create_only': True})

    def test_new_nested_folder_uses_nearest_existing_rule(self):
        self.make()
        with self.assertRaises(ToolError) as caught:
            self.tools.call('write_file', {'path': 'sub/deep/x/new.txt', 'content': 'x'})
        self.assertEqual(caught.exception.code, 'rules_unseen')

    def test_folder_without_rules_and_read_mode(self):
        (self.workspace / 'plain').mkdir()
        self.make(mode='read')
        self.assertNotIn('applicable_rules', self.tools.call('list_directory', {'path': 'plain'}))
        self.assertIn('applicable_rules', self.tools.call('search_text', {'path': 'sub', 'text': 'alpha'}))

    def test_parallel_read_path_attaches_rules(self):
        self.make()
        result = self.tools.call_readonly('search_text', {'path': 'sub', 'text': 'alpha'})
        self.assertIn('applicable_rules', result)
        self.assertNotIn('applicable_rules', self.tools.call_readonly('search_text', {'path': 'sub', 'text': 'x'}))

    def assert_write_blocked(self, path='sub/new.txt'):
        with self.assertRaises(ToolError) as caught:
            self.tools.call('write_file', {'path': path, 'content': 'x', 'create_only': True})
        self.assertEqual(caught.exception.code, 'rules_unseen')
        self.assertFalse((self.workspace / path).exists())
        return caught.exception

    def test_failed_and_partial_rule_reads_do_not_acknowledge_whole_rule(self):
        self.make()
        with self.assertRaises(ToolError):
            self.tools.call('read_file', {'path': 'sub/AGENTS.md', 'encoding': 'no-such-codec'})
        self.assertNotIn(str(self.sub / 'AGENTS.md'), self.tools._rules_seen)
        read = self.tools.call('read_file', {'path': 'sub/AGENTS.md', 'max_bytes': 4})
        self.assertTrue(read['truncated'])
        self.assert_write_blocked()

    def test_large_rule_requires_complete_same_version_pages(self):
        rule = self.sub / 'AGENTS.md'
        # Exercise the Windows-size fixture on every platform (18,000 characters).
        rule.write_text('规则正文\n' * 3000, encoding='utf-8', newline='\r\n')
        self.make()
        self.assert_write_blocked()
        self.assert_write_blocked()
        offset, reads = 0, 0
        while True:
            page = self.tools.call('read_file', {'path': 'sub/AGENTS.md', 'offset': offset, 'max_bytes': 301})
            reads += 1
            if not page['truncated']: break
            self.assertNotIn(str(rule), self.tools._rules_seen)
            offset = page['next_offset']
        self.assertGreater(reads, 2)
        self.tools.call('write_file', {'path': 'sub/new.txt', 'content': 'x', 'create_only': True})

    def test_changed_rule_cannot_reuse_previous_page_coverage(self):
        rule = self.sub / 'AGENTS.md'
        rule.write_text('first half\nsecond half\n', encoding='utf-8')
        self.make()
        first = self.tools.call('read_file', {'path': 'sub/AGENTS.md', 'max_bytes': 11})
        rule.write_text('FIRST half\nsecond half\n', encoding='utf-8')
        self.tools.call('read_file', {'path': 'sub/AGENTS.md', 'offset': first['next_offset']})
        self.assert_write_blocked()

    def test_wrong_encoding_does_not_claim_utf8_rule_visibility(self):
        self.make()
        self.tools.call('read_file', {'path': 'sub/AGENTS.md', 'encoding': 'latin1'})
        self.assert_write_blocked()

    def test_root_and_ancestor_rules_created_after_prompt_are_discovered(self):
        root = self.workspace / 'AGENTS.md'
        root.unlink()
        self.make()
        root.write_text('new root constraint', encoding='utf-8')
        self.assert_write_blocked('root.txt')
        ancestor = self.workspace.parent / 'AGENTS.md'
        ancestor.write_text('new ancestor constraint', encoding='utf-8')
        self.assert_write_blocked('another.txt')

    def test_checkpoint_invalidates_tool_rules_and_partial_page_coverage(self):
        self.make()
        self.tools.call('read_file', {'path': 'sub/a.txt'})
        self.tools.invalidate_rule_visibility()
        self.assertEqual(self.tools._rules_seen, self.tools._rules_system_seen)
        self.assertIn(str(self.workspace / 'AGENTS.md'), self.tools._rules_seen)
        self.assert_write_blocked()
        self.tools.invalidate_rule_visibility()
        page = self.tools.call('read_file', {'path': 'sub/AGENTS.md', 'max_bytes': 4})
        self.tools.invalidate_rule_visibility()
        self.tools.call('read_file', {'path': 'sub/AGENTS.md', 'offset': page['next_offset']})
        self.assertNotIn(str(self.sub / 'AGENTS.md'), self.tools._rules_seen)

    def test_same_batch_read_or_refusal_does_not_enable_later_write(self):
        self.make()
        self.tools.begin_rule_batch()
        self.tools.call('read_file', {'path': 'sub/a.txt'})
        self.assert_write_blocked()
        self.assert_write_blocked()
        self.tools.complete_rule_batch()
        self.tools.call('write_file', {'path': 'sub/new.txt', 'content': 'x', 'create_only': True})

    def test_checkpoint_before_model_reply_discards_staged_visibility(self):
        self.make()
        self.tools.begin_rule_batch()
        self.tools.call('read_file', {'path': 'sub/a.txt'})
        self.tools.invalidate_rule_visibility()
        self.assertTrue(self.tools._rules_batch)
        self.tools.complete_rule_batch()
        self.assert_write_blocked()

    def test_bounded_large_file_page_delivers_complete_appended_rules(self):
        (self.sub / 'AGENTS.md').write_text('sub rule ' * 700, encoding='utf-8')
        self.make()
        (self.sub / 'large.txt').write_text('x' * 180000, encoding='utf-8')
        result = self.tools.call('read_file', {'path': 'sub/large.txt'})
        self.assertTrue(result['truncated'])
        self.assertEqual(result['applicable_rules'][0]['content'], 'sub rule ' * 700)
        self.assertFalse(result['applicable_rules'][0]['truncated'])
        self.assertIn(str(self.sub / 'AGENTS.md'), self.tools._rules_seen)
        self.tools.call('write_file', {'path': 'sub/new.txt', 'content': 'x', 'create_only': True})

    def test_oversized_result_cannot_acknowledge_undelivered_rules(self):
        (self.sub / 'AGENTS.md').write_text('sub rule ' * 700, encoding='utf-8')
        self.make()
        with patch.object(self.tools, '_call_native', return_value={'items': ['x' * 140000]}):
            result = self.tools.call('list_directory', {'path': 'sub'})
        self.assertNotIn('applicable_rules', result)
        self.assertNotIn(str(self.sub / 'AGENTS.md'), self.tools._rules_seen)
        self.assert_write_blocked()

    def test_prompt_budget_acknowledges_only_complete_rule_bodies(self):
        base = self.workspace.parent
        deep = self.workspace / 'deep'
        deep.mkdir()
        for folder in (base, self.workspace, deep):
            (folder / 'AGENTS.md').write_text('x' * 60000, encoding='utf-8')
        self.tools = NativeTools(dict(self.request, workspace=str(deep)))
        prompt = self.tools.project_instructions()
        self.assertEqual(len(prompt), 131072)
        self.assertIn(str(self.workspace / 'AGENTS.md'), self.tools._rules_seen)
        self.assertNotIn(str(deep / 'AGENTS.md'), self.tools._rules_seen)
        self.tools.invalidate_rule_visibility()
        self.assertNotIn(str(deep / 'AGENTS.md'), self.tools._rules_seen)

    def test_partial_edit_does_not_inherit_unseen_previous_rule(self):
        self.make()
        # Bypass the write gate in isolation to test edit inheritance itself.
        with patch.object(self.tools, '_pending_rules', return_value=[]):
            self.tools.call('edit_file', {'path': 'sub/AGENTS.md', 'old_text': 'sub rule', 'new_text': 'new rule'})
        self.assertNotIn(str(self.sub / 'AGENTS.md'), self.tools._rules_seen)
        self.assert_write_blocked()


if __name__ == '__main__':
    unittest.main()
