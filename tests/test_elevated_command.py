"""Offline tests for run_command(elevated=true): UAC request, decline handling, wrapper behaviour, prompts.
The real UAC dialog is never shown here: ShellExecuteExW is replaced by a plain (non-elevated) run."""
import os, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import native_tools
import worker
from native_tools import ToolError
from store import Store


def fake_elevated_launch(seen):
    """Run the generated wrapper without elevation and hand back its exit code through a fake handle."""
    def launch(file, parameters, cwd):
        seen.append({'file': file, 'parameters': parameters, 'cwd': cwd})
        env = dict(os.environ, MWB_FAKE_API_TOKEN='should-not-leak')
        done = subprocess.run('"' + file + '" ' + parameters, cwd=str(cwd), env=env, timeout=120,
                              capture_output=True, creationflags=native_tools.NO_WINDOW)
        return ('handle', done.returncode)
    return launch


@unittest.skipUnless(os.name == 'nt', 'UAC is Windows only')
class ElevatedCommandTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='elevated-test-', dir=Path(__file__).parent)
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.project = root / 'project'; self.project.mkdir()
        data = root / 'data'
        project = Store(data).add_project('Test', str(self.project))
        self.events = []
        self.tools = native_tools.NativeTools(worker.checked_request({
            'provider': 'fixture', 'model': 'model-a', 'workspace': str(self.project), 'data_dir': str(data),
            'run_id': 'elevated-run', 'project_id': project['id'], 'messages': [{'role': 'user', 'content': 'x'}],
            'system': '', 'mode': 'full'}), emit=lambda kind, **values: self.events.append((kind, values)))

    def test_schema_offers_boolean_elevated_flag(self):
        spec = next(s for s in self.tools.schemas if s['name'] == 'run_command')['parameters']
        self.assertEqual(spec['properties']['elevated']['type'], 'boolean')
        with self.assertRaises(ToolError) as caught:
            self.tools.call('run_command', {'script': 'whoami', 'elevated': 'yes'})
        self.assertEqual(caught.exception.code, 'arguments')

    def test_self_interrupt_guard_applies_before_any_uac_prompt(self):
        with mock.patch.object(native_tools, '_shell_execute_elevated') as launch:
            with self.assertRaises(ToolError) as caught:
                self.tools.call('run_command', {'script': 'Stop-Computer', 'elevated': True})
        self.assertEqual(caught.exception.code, 'self_interrupt')
        launch.assert_not_called()

    def test_declined_uac_is_reported_and_temp_files_removed(self):
        before = set(Path(tempfile.gettempdir()).glob('mwb-elevated-*'))
        declined = OSError(0, 'ShellExecuteExW', None, native_tools.ERROR_CANCELLED)
        with mock.patch.object(native_tools, '_shell_execute_elevated', side_effect=declined):
            with self.assertRaises(ToolError) as caught:
                self.tools.call('run_command', {'script': 'whoami', 'elevated': True})
        self.assertEqual(caught.exception.code, 'uac_declined')
        self.assertEqual(set(Path(tempfile.gettempdir()).glob('mwb-elevated-*')), before)
        self.assertTrue(any(kind == 'status' and values.get('uac') for kind, values in self.events))

    def test_other_launch_failures_are_not_mistaken_for_decline(self):
        with mock.patch.object(native_tools, '_shell_execute_elevated', side_effect=OSError(0, 'x', None, 2)):
            with self.assertRaises(ToolError) as caught:
                self.tools.call('run_command', {'script': 'whoami', 'elevated': True})
        self.assertEqual(caught.exception.code, 'elevation')

    def test_wrapper_runs_in_cwd_merges_streams_keeps_exit_code_and_drops_secrets(self):
        seen = []
        script = ("Write-Output ('cwd=' + (Get-Location).Path)\n"
                  "Write-Output '中文输出'\n"
                  "Write-Error 'boom' -ErrorAction Continue\n"
                  "Write-Output ('token=[' + $env:MWB_FAKE_API_TOKEN + ']')\n"
                  "exit 3\n")
        with mock.patch.object(native_tools, '_shell_execute_elevated', side_effect=fake_elevated_launch(seen)), \
             mock.patch.object(native_tools, '_wait_process_handle', side_effect=lambda handle, timeout: (handle[1], False)):
            result = self.tools.call('run_command', {'script': script, 'elevated': True, 'timeout': 60})
        self.assertTrue(result['elevated'])
        self.assertEqual(result['exit_code'], 3)
        self.assertIn('cwd=' + str(self.project), result['stdout'])
        self.assertIn('中文输出', result['stdout'])
        self.assertIn('boom', result['stdout'])
        self.assertIn('token=[]', result['stdout'])
        self.assertIn('-ExecutionPolicy Bypass -File', seen[0]['parameters'])
        self.assertFalse(Path(seen[0]['parameters'].split('-File "')[1].rstrip('"')).exists())

    def test_quoting_survives_apostrophes_in_paths(self):
        text = native_tools.elevated_wrapper(r"D:\it's here", Path(r'C:\t\task.ps1'), Path(r"C:\t\o'ut.txt"))
        self.assertIn("Set-Location -LiteralPath 'D:\\it''s here'", text)
        self.assertIn("'C:\\t\\o''ut.txt'", text)


class PromptTests(unittest.TestCase):
    def test_full_mode_prompt_explains_uac_and_narration(self):
        class Tools:
            workspace = Path('D:/x')
            def project_instructions(self): return ''
        request = {'mode': 'full', 'system': '', 'provider': 'p', 'model': 'm'}
        text = worker.system_prompt(request, Tools())
        self.assertIn('elevated=true', text)
        self.assertIn('uac_declined', text)
        self.assertIn('UAC', worker.INTERACTION_PROMPT)
        self.assertIn('report_progress', worker.INTERACTION_PROMPT)
        read = worker.system_prompt(dict(request, mode='read'), Tools())
        self.assertNotIn('elevated=true', read)


if __name__ == '__main__':
    unittest.main(verbosity=2)
