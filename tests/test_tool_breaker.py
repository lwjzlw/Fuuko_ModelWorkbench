"""Tests for the failing-tool circuit breaker and run_command exit codes (real PowerShell, offline)."""
import contextlib, io, json, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import native_tools
import worker
from store import Store


class BreakerTests(unittest.TestCase):
    def test_identical_failing_call_stops_on_third(self):
        state = {}
        self.assertIsNone(worker.track_failure(state, 'run_command', {'script': 'x'}, True))
        self.assertIsNone(worker.track_failure(state, 'run_command', {'script': 'x'}, True))
        self.assertIn('同样的参数', worker.track_failure(state, 'run_command', {'script': 'x'}, True))

    def test_other_tool_success_starts_over(self):
        state = {}
        for _ in range(4):
            self.assertIsNone(worker.track_failure(state, 'run_command', {'script': 'test'}, True))
            self.assertIsNone(worker.track_failure(state, 'run_command', {'script': 'test'}, True))
            self.assertIsNone(worker.track_failure(state, 'edit_file', {'path': 'a.py'}, False))

    def test_progress_and_questions_do_not_reset(self):
        state = {}
        worker.track_failure(state, 'read_file', {'path': 'a'}, True)
        worker.track_failure(state, 'report_progress', {'summary': 's'}, False)
        worker.track_failure(state, 'read_file', {'path': 'a'}, True)
        self.assertIsNotNone(worker.track_failure(state, 'read_file', {'path': 'a'}, True))

    def test_varied_arguments_stop_after_five_without_progress(self):
        state = {}
        for index in range(4):
            self.assertIsNone(worker.track_failure(state, 'read_file', {'path': str(index)}, True))
        self.assertIn('连续失败 5 次', worker.track_failure(state, 'read_file', {'path': '4'}, True))

    def test_debug_cycle_never_trips(self):
        """run fails twice, edit succeeds, repeat: normal debugging must not trip the breaker."""
        state = {}
        for _ in range(5):
            self.assertIsNone(worker.track_failure(state, 'run_command', {'script': 'tests'}, True))
            self.assertIsNone(worker.track_failure(state, 'run_command', {'script': 'tests'}, True))
            self.assertIsNone(worker.track_failure(state, 'edit_file', {'path': 'a.py'}, False))

    def test_parallel_guesses_in_one_batch_count_once(self):
        """Five different missing paths in one step (the long-task failure) must not stop the task."""
        state = {}
        worker.begin_failure_batch(state)
        for name in ('02_pricing.md', '03_aggregation.md', '04_audit.md', '05_edge_cases.md', '06_audit_trail.md'):
            self.assertIsNone(worker.track_failure(state, 'read_file', {'path': name}, True))
        self.assertEqual(state['tools']['read_file'], 1)

    def test_batches_of_guesses_still_stop_after_five_batches(self):
        state = {}
        for batch in range(4):
            worker.begin_failure_batch(state)
            for index in range(3):
                self.assertIsNone(worker.track_failure(state, 'read_file', {'path': f'{batch}-{index}'}, True))
        worker.begin_failure_batch(state)
        self.assertIn('连续失败 5 次', worker.track_failure(state, 'read_file', {'path': 'last'}, True))

    def test_identical_call_inside_one_batch_still_stops_on_third(self):
        state = {}
        worker.begin_failure_batch(state)
        self.assertIsNone(worker.track_failure(state, 'run_command', {'script': 'x'}, True))
        self.assertIsNone(worker.track_failure(state, 'run_command', {'script': 'x'}, True))
        self.assertIn('同样的参数', worker.track_failure(state, 'run_command', {'script': 'x'}, True))

    def test_success_inside_batch_resets_batch_dedupe(self):
        state = {}
        worker.begin_failure_batch(state)
        worker.track_failure(state, 'read_file', {'path': 'a'}, True)
        worker.track_failure(state, 'list_directory', {'path': '.'}, False)
        worker.track_failure(state, 'read_file', {'path': 'b'}, True)
        self.assertEqual(state['tools']['read_file'], 1)


class NotFoundMessageTests(unittest.TestCase):
    def test_missing_file_reports_not_found_with_hint(self):
        with tempfile.TemporaryDirectory(prefix='notfound-test-', dir=Path(__file__).parent) as temp:
            root = Path(temp)
            project = root / 'project'; project.mkdir()
            store = Store(root / 'data')
            added = store.add_project('Test', str(project))
            tools = native_tools.NativeTools(worker.checked_request(
                {'provider': 'fixture', 'model': 'model-a', 'workspace': str(project), 'data_dir': str(root / 'data'),
                 'run_id': 'notfound-run', 'project_id': added['id'], 'messages': [{'role': 'user', 'content': 'x'}],
                 'system': '', 'mode': 'full'}))
            with self.assertRaises(native_tools.ToolError) as caught:
                tools.call('read_file', {'path': 'docs/02_pricing.md'})
            self.assertEqual(caught.exception.code, 'not_found')
            self.assertIn('docs/02_pricing.md', caught.exception.message)
            self.assertIn('list_directory', caught.exception.message)
            (project / 'locked.txt').write_text('x', encoding='utf-8')
            with self.assertRaises(native_tools.ToolError) as other:
                tools.call('read_file', {'path': 'locked.txt', 'encoding': 'no-such-codec'})
            self.assertNotEqual(other.exception.code, 'not_found')


class RunCommandExitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='breaker-test-', dir=Path(__file__).parent)
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        project = root / 'project'; project.mkdir()
        store = Store(root / 'data')
        added = store.add_project('Test', str(project))
        self.tools = native_tools.NativeTools(worker.checked_request(
            {'provider': 'fixture', 'model': 'model-a', 'workspace': str(project), 'data_dir': str(root / 'data'),
             'run_id': 'breaker-run', 'project_id': added['id'], 'messages': [{'role': 'user', 'content': 'x'}],
             'system': '', 'mode': 'full'}))
        self.python = sys.executable

    def run_ps(self, script):
        return self.tools.run_command(script, timeout=120)

    def test_native_stderr_with_success_is_not_a_failure(self):
        result = self.run_ps('& "' + self.python + '" -c "import sys; sys.stderr.write(\'OK\\n\')" 2>&1')
        self.assertEqual(result['exit_code'], 0)

    def test_native_exit_code_is_kept(self):
        self.assertEqual(self.run_ps('& "' + self.python + '" -c "import sys; sys.exit(3)"')['exit_code'], 3)

    def test_powershell_error_still_fails(self):
        self.assertNotEqual(self.run_ps('Get-Item "' + str(Path(self.temp.name) / 'absent') + '"')['exit_code'], 0)
        self.assertNotEqual(self.run_ps("throw 'x'")['exit_code'], 0)

    def test_stop_preference_stops_the_script(self):
        result = self.run_ps("$ErrorActionPreference='Stop'\nGet-Item 'Z:\\nope'\nWrite-Output 'NOT-REACHED'")
        self.assertNotEqual(result['exit_code'], 0)
        self.assertNotIn('NOT-REACHED', result['stdout'])

    def test_here_string_trailing_block_and_chinese(self):
        script = "$t = @'\n第一行\n第二行\n'@\nif ($true) {\n  Write-Output ('LINES=' + ($t -split \"`n\").Count)\n  Write-Output $t\n}"
        result = self.run_ps(script)
        self.assertEqual(result['exit_code'], 0)
        self.assertIn('LINES=2', result['stdout'])
        self.assertIn('第二行', result['stdout'])

    def test_explicit_exit_wins(self):
        self.assertEqual(self.run_ps("Write-Output a\nexit 7")['exit_code'], 7)

    def test_temporary_script_is_removed(self):
        before = set(Path(tempfile.gettempdir()).glob('mwb-cmd-*'))
        self.run_ps('Write-Output ok')
        self.assertEqual(set(Path(tempfile.gettempdir()).glob('mwb-cmd-*')) - before, set())


if __name__ == '__main__':
    unittest.main()
