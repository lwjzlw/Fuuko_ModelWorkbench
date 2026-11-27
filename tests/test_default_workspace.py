"""Isolated legacy daily-workspace access without opening the private data tree."""
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from native_tools import NativeTools, ToolError
from store import Store
from workspace_paths import default_workspace_path


class DefaultWorkspaceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='mwb-workspace-test-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.data = self.root / 'data'
        self.workspace = self.data / 'projects' / '日常对话'
        self.workspace.mkdir(parents=True)
        self.store = Store(self.data)
        self.project = self.store.add_project('daily', str(self.workspace))
        self.request = {'workspace': str(self.workspace), 'data_dir': str(self.data),
                        'run_id': 'workspace-fixture', 'project_id': self.project['id'],
                        'provider': 'fixture', 'model': 'fixture', 'mode': 'full'}
        self.tools = self.make_tools()

    def make_tools(self, **changes):
        tools = NativeTools({**self.request, **changes})
        self.addCleanup(tools.close)
        return tools

    def assert_blocked(self, path, code='managed_data', tools=None, write=False):
        with self.assertRaises(ToolError) as caught:
            (tools or self.tools).path(str(path), write=write)
        self.assertEqual(caught.exception.code, code)

    def test_new_default_is_external_and_does_not_create_or_move_files(self):
        marker = self.workspace / 'preserved.txt'
        marker.write_text('original', encoding='utf-8')
        target = default_workspace_path(self.data)
        self.assertEqual(target, self.root / 'data-workspaces' / '日常对话')
        self.assertNotIn(self.data, target.parents)
        self.assertFalse(target.exists())
        self.assertEqual(marker.read_text(encoding='utf-8'), 'original')

    def test_registered_workspace_file_tools_work_without_elevation(self):
        self.assertFalse(self.tools.elevated)
        self.tools.call('write_file', {'path': 'notes/hello.txt', 'content': 'hello world', 'create_only': True})
        self.assertEqual(self.tools.call('read_file', {'path': 'notes/hello.txt'})['content'], 'hello world')
        self.tools.call('edit_file', {'path': 'notes/hello.txt', 'old_text': 'world', 'new_text': 'workspace'})
        self.assertEqual(self.tools.call('read_file', {'path': 'notes/hello.txt'})['content'], 'hello workspace')
        names = [item['name'] for item in self.tools.call('list_directory', {'path': 'notes'})['items']]
        self.assertEqual(names, ['hello.txt'])
        results = self.tools.call('search_text', {'path': '.', 'text': 'hello workspace'})['matches']
        self.assertEqual(len(results), 1)
        self.assertEqual(Path(results[0]['path']), self.workspace / 'notes' / 'hello.txt')

    @unittest.skipUnless(shutil.which('pwsh.exe') or shutil.which('powershell.exe'), 'PowerShell required')
    def test_default_command_uses_registered_workspace(self):
        result = self.tools.call('run_command', {'script': 'Write-Output WORKSPACE_OK\n(Get-Location).Path', 'timeout': 15})
        self.assertEqual(result['exit_code'], 0)
        self.assertIn('WORKSPACE_OK', result['stdout'])
        self.assertIn(str(self.workspace), result['stdout'])

    def test_private_data_siblings_and_parent_traversal_stay_blocked(self):
        sibling = self.data / 'projects' / 'other'
        sibling.mkdir()
        self.store.add_project('other', str(sibling))
        for path in (self.data, self.data / 'workbench.sqlite3', self.data / 'projects',
                     sibling, sibling / 'ordinary.txt', self.data / 'arbitrary' / 'ordinary.txt',
                     self.workspace / '..' / 'other' / 'ordinary.txt'):
            with self.subTest(path=path.name):
                self.assert_blocked(path)
                self.assert_blocked(path, write=True)

    def test_wrong_project_id_and_arbitrary_data_directory_get_no_exception(self):
        wrong = self.make_tools(project_id='not-a-registered-project')
        self.assert_blocked('.', tools=wrong)
        with mock.patch('native_tools.run_process') as launch:
            with self.assertRaises(ToolError) as caught:
                wrong.call('run_command', {'script': 'Write-Output SHOULD_NOT_RUN'})
        self.assertEqual(caught.exception.code, 'managed_data')
        launch.assert_not_called()
        arbitrary = self.data / 'arbitrary'
        arbitrary.mkdir()
        other = self.store.add_project('arbitrary', str(arbitrary))
        forbidden = self.make_tools(workspace=str(arbitrary), project_id=other['id'])
        self.assert_blocked('.', tools=forbidden)

    def test_registered_project_id_must_match_the_selected_workspace(self):
        other = self.data / 'projects' / 'other'
        other.mkdir()
        self.store.add_project('other', str(other))
        mismatched = self.make_tools(workspace=str(other))
        self.assert_blocked('.', tools=mismatched)

    def test_credential_names_stay_blocked_inside_workspace(self):
        for path in ('.env', 'credentials.json', '.ssh/id_rsa', 'secrets/token.txt'):
            with self.subTest(path=path):
                self.assert_blocked(path, 'credential_path')
                self.assert_blocked(path, 'credential_path', write=True)

    def test_read_mode_uses_workspace_but_still_refuses_writes(self):
        (self.workspace / 'visible.txt').write_text('public fixture', encoding='utf-8')
        reader = self.make_tools(mode='read')
        self.assertEqual(reader.call('read_file', {'path': 'visible.txt'})['content'], 'public fixture')
        self.assert_blocked('new.txt', 'mode', tools=reader, write=True)
        self.assert_blocked(self.data / 'workbench.sqlite3', tools=reader)

    def test_root_and_nested_rules_are_delivered_but_data_rules_are_not(self):
        (self.data / 'AGENTS.md').write_text('PRIVATE_DATA_RULE', encoding='utf-8')
        (self.data / 'projects' / 'AGENTS.md').write_text('PRIVATE_PROJECT_LIST_RULE', encoding='utf-8')
        (self.workspace / 'AGENTS.md').write_text('WORKSPACE_RULE', encoding='utf-8')
        nested = self.workspace / 'notes'
        nested.mkdir()
        (nested / 'AGENTS.md').write_text('NESTED_RULE', encoding='utf-8')
        prompt = self.tools.project_instructions()
        self.assertIn('WORKSPACE_RULE', prompt)
        self.assertNotIn('PRIVATE_', prompt)
        with self.assertRaises(ToolError) as caught:
            self.tools.call('write_file', {'path': 'notes/new.txt', 'content': 'safe'})
        self.assertEqual(caught.exception.code, 'rules_unseen')
        self.assertIn('NESTED_RULE', caught.exception.message)
        self.assertNotIn('PRIVATE_', caught.exception.message)
        self.assertFalse((nested / 'new.txt').exists())
        self.tools.call('write_file', {'path': 'notes/new.txt', 'content': 'safe'})

    def test_reparse_child_is_denied_including_rule_discovery(self):
        rule = self.workspace / 'AGENTS.md'
        rule.write_text('DO_NOT_DELIVER', encoding='utf-8')
        original = Path.lstat
        def reparse(path, *args, **kwargs):
            result = original(path, *args, **kwargs)
            if path == rule:
                return SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=0x400, st_nlink=1)
            return result
        with mock.patch.object(Path, 'lstat', reparse):
            self.assert_blocked(rule)
            self.assertNotIn('DO_NOT_DELIVER', self.tools.project_instructions())
            result = self.tools.call('list_directory', {'path': '.'})
            self.assertNotIn('applicable_rules', result)
            self.assertEqual(result['protected_items_skipped'], 1)

    def test_root_is_rechecked_after_initialization(self):
        original = Path.lstat
        def reparse(path, *args, **kwargs):
            result = original(path, *args, **kwargs)
            if path == self.workspace:
                return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400, st_nlink=1)
            return result
        with mock.patch.object(Path, 'lstat', reparse):
            self.assert_blocked('new.txt', write=True)
            self.assert_blocked('.')

    def test_elevation_does_not_bypass_workspace_alias_checks(self):
        elevated = self.make_tools(elevated=True)
        private = self.data / 'private-fixture.txt'
        private.write_text('PRIVATE_FIXTURE', encoding='utf-8')
        # The existing explicit read permission for private data remains read-only.
        self.assertEqual(elevated.path(str(private)), private)
        self.assert_blocked(private, tools=elevated, write=True)
        alias = self.workspace / 'alias.txt'
        alias.write_text('fixture', encoding='utf-8')
        original = Path.lstat
        def reparse(path, *args, **kwargs):
            result = original(path, *args, **kwargs)
            if path == alias:
                return SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=0x400, st_nlink=1)
            return result
        with mock.patch.object(Path, 'lstat', reparse):
            self.assert_blocked(alias, tools=elevated)

    def test_hardlink_alias_into_data_is_denied(self):
        source = self.data / 'private-fixture.txt'
        source.write_text('PRIVATE_FIXTURE', encoding='utf-8')
        target = self.workspace / 'alias.txt'
        try:
            os.link(source, target)
        except OSError as error:
            self.skipTest('Hard links unavailable: ' + type(error).__name__)
        self.assert_blocked(target)
        self.assert_blocked(target, write=True)

    def test_symlink_targets_cannot_escape_the_registered_root(self):
        outside = self.root / 'outside'
        outside.mkdir()
        (outside / 'fixture.txt').write_text('OUTSIDE_FIXTURE', encoding='utf-8')
        target = self.workspace / 'alias'
        try:
            target.symlink_to(outside, target_is_directory=True)
        except OSError as error:
            self.skipTest('Symlink privilege unavailable; reparse checks covered separately: ' + type(error).__name__)
        self.assert_blocked(target / 'fixture.txt')
        self.assert_blocked(target / 'new.txt', write=True)
        self.assert_blocked(target / '..' / 'new.txt', write=True)
        rule = self.workspace / 'AGENTS.md'
        rule.symlink_to(outside / 'fixture.txt')
        self.assertNotIn('OUTSIDE_FIXTURE', self.tools.project_instructions())

    def test_external_project_behavior_is_preserved(self):
        external = self.root / 'external'
        external.mkdir()
        project = self.store.add_project('external', str(external))
        tools = self.make_tools(workspace=str(external), project_id=project['id'])
        tools.call('write_file', {'path': 'ok.txt', 'content': 'external'})
        self.assertEqual(tools.call('read_file', {'path': 'ok.txt'})['content'], 'external')
        self.assert_blocked(self.workspace / 'ordinary.txt', tools=tools)


if __name__ == '__main__':
    unittest.main()
