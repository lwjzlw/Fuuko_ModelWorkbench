"""Synthetic long-conversation context: digest, first request, footprints. Live-chain continuation is covered by test_harness_continuation."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers as registry
import transport
from store import DIGEST_LABEL, MAX_DIGEST_CHARS, Store


def record(**extra):
    return {'id': 'custom', 'label': 'Synthetic', 'vendor': 'synthetic', 'protocol': 'anthropic',
            'base_url': 'https://synthetic.invalid', 'model': 'exact-model', 'auth': {'mode': 'both'},
            'models': [{'id': 'exact-model', 'verified': True, 'default': True, 'capabilities': ['tools']}], **extra}


class ContextCarryoverTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='context-carryover-', dir=ROOT/'tests')
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        project = root/'project'; project.mkdir()
        self.store = Store(root/'data')
        self.project = self.store.add_project('Synthetic carryover', str(project))
        self.chat = self.store.create_chat(self.project['id'], 'fixture', 'model-a')
        self.recall = patch('long_memory.LongMemory.recall', return_value=[])
        self.recall.start(); self.addCleanup(self.recall.stop)

    def message(self, role, content, status='complete'):
        return self.store.add_message(self.chat['id'], role, content,
            provider='fixture', model='model-a', status=status)

    def context(self, limit_chars=60000):
        return self.store.build_context(self.chat['id'], 'fixture', 'model-a', limit_chars=limit_chars)

    def long_chat(self, turns=40, size=3000):
        self.message('user', 'FIRST-REQUEST：五项需求原文 ' + '甲' * 200)
        for n in range(turns):
            self.message('assistant', f'ANSWER-{n} ' + '乙' * size)
            self.message('user', f'QUESTION-{n + 1}')

    def digest(self, context):
        self.assertIn(DIGEST_LABEL, context['system'])
        return json.loads(context['system'].split(DIGEST_LABEL, 1)[1])

    def test_overflow_keeps_first_request_in_chronological_digest(self):
        self.long_chat(turns=120)
        context = self.context()
        sent = json.dumps(context['messages'], ensure_ascii=False)
        self.assertNotIn('FIRST-REQUEST', sent)
        self.assertEqual(context['messages'][-1], {'role': 'user', 'content': 'QUESTION-120'})
        self.assertEqual(context['messages'][0]['role'], 'user')
        digest = self.digest(context)
        self.assertIn('FIRST-REQUEST', digest[0]['text'])
        self.assertTrue(any('omitted' in item for item in digest))
        self.assertGreater(context['digest_chars'], 0)
        self.assertLessEqual(context['digest_chars'], MAX_DIGEST_CHARS + len(DIGEST_LABEL))
        total = len(context['system']) + sum(len(row['content']) for row in context['messages'])
        self.assertLessEqual(total, 60000)

    def test_short_chat_has_no_digest(self):
        self.message('user', 'only task')
        context = self.context()
        self.assertNotIn(DIGEST_LABEL, context['system'])
        self.assertEqual(context['digest_chars'], 0)

    def test_larger_budget_carries_more_history(self):
        self.long_chat()
        small, large = self.context(60000), self.context(150000)
        self.assertGreater(len(large['messages']), len(small['messages']))

    def test_followed_up_failure_shrinks_to_one_line_latest_stays_full(self):
        self.message('user', 'task')
        old = self.message('assistant', '丙' * 5000 + ' OLD-PARTIAL', 'error')
        self.store.save_tools(old['id'], [{'name': 'edit_file', 'arguments': {'path': 'D:\\x\\a.py'},
            'call_id': 'c1', 'status': 'complete', 'result': {'ok': True, 'result': 'x' * 3000}}])
        self.message('user', 'retry')
        self.message('assistant', 'done after retry')
        self.message('user', 'next task')
        latest = self.message('assistant', 'LATEST-PARTIAL', 'error')
        self.store.save_tools(latest['id'], [{'name': 'run_command', 'arguments': {'script': 'dir'},
            'call_id': 'c2', 'status': 'complete', 'result': {'ok': True}}])
        self.message('user', '继续')
        contents = [row['content'] for row in self.context()['messages']]
        brief = next(text for text in contents if 'OLD-PARTIAL' in text)
        self.assertTrue(brief.startswith('[较早的未完成执行轮次'))
        self.assertIn('D:\\x\\a.py', brief)
        self.assertLess(len(brief), 1500)
        self.assertTrue(any(text.startswith('[未完成执行的历史记录；不是成功答复]') and 'LATEST-PARTIAL' in text
                            for text in contents))

    def test_completed_turn_carries_file_footprint(self):
        self.message('user', 'edit things')
        done = self.message('assistant', 'edited')
        self.store.save_tools(done['id'], [
            {'name': 'read_file', 'arguments': {'path': 'D:\\p\\read.py'}, 'call_id': 'a', 'status': 'complete'},
            {'name': 'edit_file', 'arguments': {'path': 'D:\\p\\written.py'}, 'call_id': 'b', 'status': 'complete'},
            {'name': 'write_file', 'arguments': {'path': 'D:\\p\\failed.py'}, 'call_id': 'c', 'status': 'error'}])
        self.message('user', 'next')
        answer = next(row['content'] for row in self.context()['messages'] if row['role'] == 'assistant')
        self.assertTrue(answer.startswith('edited'))
        self.assertIn('D:\\p\\written.py', answer)
        self.assertIn('D:\\p\\read.py', answer)
        self.assertNotIn('failed.py', answer)

    def test_damaged_tool_ledger_never_blocks_completed_reply(self):
        self.message('user', 'task')
        done = self.message('assistant', 'fine')
        with self.store._connection() as db:
            db.execute('INSERT INTO message_tools(message_id,payload) VALUES(?,?)', (done['id'], '{broken'))
        self.message('user', 'next')
        self.assertIn({'role': 'assistant', 'content': 'fine'}, self.context()['messages'])


class ContextBudgetSettingTests(unittest.TestCase):
    def test_default_and_bounds(self):
        # Unset: the long-context token assumption, no character budget (2026-12-06).
        self.assertIsNone(registry.context_budget(registry.normalize(record())))
        self.assertEqual(registry.context_budget(registry.normalize(record(context_chars=300000))), 300000)
        for bad in (19999, 1000001, True, 1.5, '50000', -1):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                registry.normalize(record(context_chars=bad))


if __name__ == '__main__':
    unittest.main()
