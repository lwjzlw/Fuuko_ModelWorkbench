"""Actual command launch facts survive mapped cwd, script cd and async completion."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import local_settings
from native_tools import NativeTools


@unittest.skipUnless(os.name == 'nt', 'PowerShell fixtures')
class CommandLaunchContextTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='launch-facts-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.original, self.copy = self.root / 'original', self.root / 'copy'
        self.original.mkdir(); self.copy.mkdir()
        (self.original / 'marker.txt').write_text('ORIGINAL')
        (self.copy / 'marker.txt').write_text('COPY')
        self.enterContext(patch.object(local_settings, 'tool_services_dir', return_value=self.root / 'services'))
        self.tools = NativeTools({'provider': 'fixture', 'model': 'fixture', 'mode': 'full',
            'workspace': str(self.copy), 'data_dir': str(self.root / 'data'), 'run_id': 'launch-facts',
            'project_id': 'fixture', 'messages': [], 'dev_copy': {'copy': str(self.copy),
            'origins': [str(self.original)], 'shared_root': str(self.original), 'id': 'copy-fixture'}})
        self.addCleanup(self.tools.close)

    def test_mapping_is_reported_from_selected_directory_not_arguments(self):
        result = self.tools.run_command('Get-Content marker.txt -Raw', cwd=str(self.original))
        self.assertEqual(result['stdout'].strip(), 'COPY')
        self.assertEqual(result['launch_context'], {'cwd': str(self.copy), 'workspace': str(self.copy),
            'development_copy_id': 'copy-fixture', 'semantics': 'launch_only'})

    def test_script_cd_does_not_change_the_meaning_of_launch_context(self):
        quoted = "'" + str(self.original).replace("'", "''") + "'"
        result = self.tools.run_command('Set-Location -LiteralPath ' + quoted + '\nGet-Content marker.txt -Raw')
        self.assertEqual(result['stdout'].strip(), 'ORIGINAL')
        self.assertEqual(result['launch_context']['cwd'], str(self.copy))
        self.assertEqual(result['launch_context']['semantics'], 'launch_only')

    def test_async_running_and_terminal_keep_the_same_launch_context(self):
        first = self.tools.run_command('Start-Sleep -Seconds 3\nGet-Content marker.txt -Raw', yield_seconds=1)
        self.assertTrue(first['running'])
        final = self.tools.command_session(first['session_id'], wait_seconds=10)
        self.assertFalse(final['running']); self.assertEqual(final['exit_code'], 0)
        self.assertEqual(first['launch_context'], final['launch_context'])
        self.assertEqual(final['stdout'].strip(), 'COPY')

    def test_explicit_copy_target_digest_survives_yield_and_detects_rewrites(self):
        import hashlib
        from unittest.mock import Mock
        # The regular copy fixture intentionally has no real chat binding.
        # Isolate persistence while running the real command/session path.
        tools=self.tools
        tools.chat_id='chat'
        tools.assistant_message_id='message'
        tools.store.save_tools=Mock(side_effect=lambda _,rows:rows)
        tools.store.save_command_output=Mock(return_value={'id':'output'})
        args=dict(script='Start-Sleep -Seconds 3\nGet-Content marker.txt',verify_paths=['marker.txt'],yield_seconds=1)
        first=tools.call_bound('run_command',args,'original')
        self.assertTrue(first['running'])
        final=tools.command_session(first['session_id'],wait_seconds=10)
        self.assertEqual(final['verification_files'],{'marker.txt':hashlib.sha256(b'COPY').hexdigest()})
        self.assertEqual(final['launch_context']['development_copy_id'],'copy-fixture')
        first=tools.call_bound('run_command',args,'modified')
        self.assertTrue(first['running'])
        (self.copy/'marker.txt').write_bytes(b'edited')
        final=tools.command_session(first['session_id'],wait_seconds=10)
        self.assertEqual(final['verification_files'],{'marker.txt':None})

    def test_cancel_retains_launch_context(self):
        first = self.tools.run_command('Start-Sleep -Seconds 30', yield_seconds=1)
        final = self.tools.command_session(first['session_id'], action='cancel', wait_seconds=2)
        self.assertTrue(final['cancelled'])
        self.assertEqual(first['launch_context'], final['launch_context'])

    def test_lightweight_schema_probe_without_copy_metadata_is_supported(self):
        probe = object.__new__(NativeTools)
        probe.mode, probe.delegated, probe.chat_id = 'full', False, 'fixture'
        self.assertEqual(probe.development_workspace_contract(), '')
        self.assertIn('run_command', {item['name'] for item in probe.schemas})


if __name__ == '__main__':
    unittest.main()
