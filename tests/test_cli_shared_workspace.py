"""Shared-workspace notes reach each CLI turn without changing saved user input."""
import copy
from contextlib import ExitStack, nullcontext
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401
import cli_agy
import cli_agy_acp
import cli_claude
import cli_codex
import cli_kimi
import worker
from turn_notes import TURN_NOTE_OPEN
from tests.test_cli_agy import AgyTestBase


CONTEXT = '共享项目目录；只备份待修改文件，并保留其他会话的改动。'


def request(**extra):
    return {'provider': 'fixture', 'model': 'fixture-model', 'mode': 'full',
            'workspace': str(ROOT), 'data_dir': 'unused-test-data',
            'workspace_mode': 'shared', 'workspace_context': CONTEXT,
            'turn_context': 'PRIVATE_OLD_COPY_SETTLEMENT_NOT_FOR_CLI',
            'messages': [{'role': 'user', 'content': '本轮修改指定文件。'}], **extra}


class SharedWorkspaceDispatchTests(unittest.TestCase):
    def dispatch(self, original, protocol):
        delivered = []
        def adapter(incoming, emit, *args, **kwargs):
            delivered.append(incoming)
            return 0
        with ExitStack() as stack:
            for target, value in (
                ('worker.cli_source', {'protocol': protocol}),
                ('worker.cli_linked', []),
                ('worker.global_rules', ''),
                ('worker.Inbox', object()),
                ('cli_registry.module', SimpleNamespace(run=adapter, load_options=lambda _: {})),
                ('cli_process.ProcessRecorder', lambda *args, **kwargs: None),
                ('mw_toolbox.task_environment', nullcontext()),
                ('cli_session.session', nullcontext('')),
            ):
                stack.enter_context(patch(target, return_value=value))
            self.assertEqual(worker.run(original), 0)
        self.assertEqual(len(delivered), 1)
        return delivered[0]

    def test_every_cli_dispatch_adds_current_note_without_forwarding_native_history(self):
        for protocol in ('cli_agy', 'cli_claude', 'cli_codex', 'cli_kimi', 'cli_dsh'):
            with self.subTest(protocol=protocol):
                original = request()
                before = copy.deepcopy(original)
                sent = self.dispatch(original, protocol)
                content = sent['messages'][-1]['content']
                self.assertTrue(content.startswith(TURN_NOTE_OPEN))
                self.assertIn(CONTEXT, content)
                self.assertTrue(content.endswith(before['messages'][-1]['content']))
                self.assertNotIn(before['turn_context'], content)
                self.assertIsNot(sent, original)
                self.assertIsNot(sent['messages'], original['messages'])
                self.assertEqual(original, before)

    def test_shared_note_is_opt_in_and_never_relabels_legacy_or_child_copies(self):
        for change in ({'workspace_mode': ''}, {'workspace_context': ''}, {'workspace_context': None},
                       {'mode': 'read'}, {'mode': 'chat'}, {'delegation_depth': 1},
                       {'dev_copy': {'id': 'legacy-copy'}}):
            with self.subTest(change=change):
                original = request(**change)
                self.assertIs(worker.cli_workspace_request(original), original)

    def test_native_command_dispatch_keeps_slash_and_rpc_inputs_unchanged(self):
        for protocol in ('cli_agy', 'cli_claude', 'cli_codex', 'cli_kimi', 'cli_dsh'):
            for name in ('skill', 'compact', 'review'):
                with self.subTest(protocol=protocol, command=name):
                    original = request(cli_command={'name': name, 'arguments': 'demo task'},
                                       messages=[{'role': 'user', 'content': '/' + name + ' demo task'}])
                    before = copy.deepcopy(original)
                    sent = self.dispatch(original, protocol)
                    self.assertIs(sent, original)
                    self.assertEqual(sent, before)

    def test_media_only_turn_keeps_original_image_bytes_in_all_image_adapters(self):
        picture = {'type': 'image', 'mime': 'image/png', 'data': 'aGVsbG8='}
        original = request(messages=[{'role': 'user', 'content': [picture]}])
        before = copy.deepcopy(original)
        sent = self.dispatch(original, 'cli_agy')
        for convert in (cli_agy_acp.prompt_blocks, cli_kimi._blocks,
                        cli_claude.user_content, cli_codex.user_input):
            with self.subTest(adapter=convert.__module__):
                blocks = convert(sent)
                self.assertIn(CONTEXT, blocks[0]['text'])
                self.assertEqual(len(blocks), 2)
                image = blocks[1]
                self.assertEqual(image['type'], 'image')
                if 'url' in image:
                    self.assertEqual(image['url'], 'data:image/png;base64,' + picture['data'])
                elif 'source' in image:
                    self.assertEqual(image['source']['data'], picture['data'])
                    self.assertEqual(image['source']['media_type'], picture['mime'])
                else:
                    self.assertEqual(image['data'], picture['data'])
                    self.assertEqual(image['mimeType'], picture['mime'])
        self.assertEqual(original, before)


class ResumedAgyWorkspaceTests(AgyTestBase):
    def test_resumed_print_session_receives_current_workspace_note_without_rule_preface(self):
        import os
        os.environ['FAKE_AGY_FIXTURE'] = str(ROOT / 'tests' / 'fixtures' / 'agy' / 'out3.jsonl')
        cli_agy.save_conversation(str(self.data), 'chat_1', 'conv-1', 'gemini-3.8-flash-low')
        original = self.request(mode='full', workspace_mode='shared', workspace_context=CONTEXT)
        before = copy.deepcopy(original)
        sent = worker.cli_workspace_request(original)
        events = []
        self.assertEqual(cli_agy.run(sent, lambda kind, **values: events.append(values),
                                    rules='SHOULD_NOT_REPEAT_FULL_RULE_PREFACE'), 0)
        argv = self.argv()[-1]
        self.assertIn('--conversation', argv)
        prompt = argv[argv.index('-p') + 1]
        self.assertIn(CONTEXT, prompt)
        self.assertNotIn('SHOULD_NOT_REPEAT_FULL_RULE_PREFACE', prompt)
        self.assertTrue(prompt.endswith('本轮问题'))
        self.assertEqual(original, before)


if __name__ == '__main__':
    unittest.main()
