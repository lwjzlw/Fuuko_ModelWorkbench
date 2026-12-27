"""CLI conventions: shell-mode CLI models receive the workbench habits and the user's rules."""
from functools import partial
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import cli_agy  # noqa: E402
import cli_rules  # noqa: E402
from test_cli_agy import AgyTestBase  # noqa: E402


class ComposeTests(unittest.TestCase):
    def test_adapter_then_rules(self):
        text = cli_rules.compose('agy', 'm1', r'D:\p', 'full', '【10-project-work.md】\n规则甲')
        self.assertIn('工作台通用约定（CLI 版）', text)
        for needle in ('STATUS.md', 'status_tool.py check', 'memory_note_write', cli_rules.BACKUP_ROOT, '收尾回复', 'm1', r'D:\p'):
            self.assertIn(needle, text)
        self.assertLess(text.index('工作台通用约定'), text.index('规则甲'))
        self.assertNotIn('不修改任何文件', text)

    def test_read_mode_forbids_writes_and_chat_or_empty_adds_nothing(self):
        self.assertIn('不修改任何文件', cli_rules.compose('agy', 'm', 'w', 'read', '规则'))
        self.assertEqual(cli_rules.compose('agy', 'm', 'w', 'chat', '规则'), '')
        self.assertEqual(cli_rules.compose('agy', 'm', 'w', 'full', '  '), '')

    def test_classified_closeout_without_native_claims(self):
        text = cli_rules.compose('agy', 'm', 'w', 'full', 'r')
        self.assertIn('code/config/mixed/analysis/artifact', text)
        self.assertIn('不伪称调用或已登记索引', text)
        self.assertIn('简单只读不强制空模板', text)
        self.assertIn('备份与回退写入项目报告', text)
        self.assertIn('不重复创建', text)
        self.assertIn('高影响操作', text)

    def test_ask_variant(self):
        self.assertIn('不能中途向用户提问', cli_rules.compose('agy', 'm', 'w', 'full', 'r', ask=cli_rules.ASK_NONE))


class AgyPrefaceTests(AgyTestBase):
    def prompt_of(self, argv):
        return argv[argv.index('-p') + 1]

    def run_agy(self, fixture=None, rules='', **extra):
        import os
        if fixture:
            os.environ['FAKE_AGY_FIXTURE'] = str(ROOT / 'tests' / 'fixtures' / 'agy' / fixture)
        events = []
        code = cli_agy.run(self.request(**extra), lambda kind, **values: events.append({'type': kind, **values}),
                           rules=rules)
        return code, events

    def test_new_conversation_carries_conventions_resume_does_not(self):
        code, events = self.run_agy('out3.jsonl', rules='规则甲', mode='full')
        self.assertEqual(code, 0)
        first = self.prompt_of(self.argv()[-1])
        self.assertTrue(first.startswith('工作台通用约定'))
        self.assertIn('规则甲', first)
        self.assertTrue(first.endswith('本轮问题'))
        self.assertTrue(any('附上工作台约定' in e.get('text', '') for e in events if e['type'] == 'status'))
        cli_agy.save_conversation(str(self.data), 'chat_1', 'conv-1', 'gemini-3.8-flash-low')
        self.run_agy('out3.jsonl', rules='规则甲', mode='full')
        argv = self.argv()[-1]
        self.assertIn('--conversation', argv)
        self.assertEqual(self.prompt_of(argv), '本轮问题')

    def test_no_rules_keeps_prompt_verbatim(self):
        self.run_agy('out3.jsonl')
        self.assertEqual(self.prompt_of(self.argv()[-1]), '本轮问题')

    def test_long_rules_and_prompt_are_preserved_on_stdin(self):
        with mock.patch.object(cli_agy, 'WINDOWS_COMMAND_LIMIT', 600), \
                mock.patch.object(cli_agy, '_check_command_length',
                                  partial(cli_agy._check_command_length, windows=True)):
            code, events = self.run_agy('out3.jsonl', rules='规则' * 400, mode='full')
        self.assertEqual(code, 0)
        self.assertIn('--input-format', self.argv()[-1])
        prompt = Path(str(self.log) + '.stdin').read_text(encoding='utf-8')
        self.assertIn('规则' * 400, prompt)
        self.assertIn('本轮问题', prompt)


if __name__ == '__main__':
    unittest.main()
