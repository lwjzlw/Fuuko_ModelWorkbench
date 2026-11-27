"""Managed write lock: version check + replace are one critical section across runs."""
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import native_tools
from native_tools import NativeTools, ToolError
from store import Store


class ManagedWriteLockTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='mwb-write-lock-')
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.project = root / 'project'
        self.project.mkdir()
        self.data = root / 'data'
        store = Store(self.data)
        self.project_row = store.add_project('fixture', str(self.project))
        self.target = self.project / 'shared.txt'
        self.target.write_text('base\n', encoding='utf-8')
        self.base_sha = hashlib.sha256(self.target.read_bytes()).hexdigest()

    def tools(self, run_id, **extra):
        tools = NativeTools({'workspace': str(self.project), 'data_dir': str(self.data), 'run_id': run_id,
                             'project_id': self.project_row['id'], 'provider': 'fixture', 'model': 'fixture',
                             'mode': 'full', **extra})
        self.addCleanup(tools.close)
        return tools

    def test_two_writers_with_same_stale_hash_only_one_succeeds(self):
        # Widen the window between the final hash check and os.replace. Without
        # the managed lock both writers pass the check and both "succeed".
        original = os.replace
        def slow_replace(src, dst):
            time.sleep(0.25)
            return original(src, dst)
        a, b = self.tools('writer-a'), self.tools('writer-b')
        results = {}
        def write(name, tools):
            try:
                results[name] = tools.write_file('shared.txt', name + '\n', expected_sha256=self.base_sha)
            except ToolError as error:
                results[name] = error
        import ai_platform.tools.files as shared_files
        with mock.patch.object(shared_files.os, 'replace', side_effect=slow_replace):
            threads = [threading.Thread(target=write, args=(n, t)) for n, t in (('A', a), ('B', b))]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(10)
        errors = [r for r in results.values() if isinstance(r, ToolError)]
        self.assertEqual(len(errors), 1, results)
        self.assertEqual(errors[0].code, 'conflict')
        self.assertIn('不要用旧内容整体覆盖', errors[0].message)
        winner = next(name for name, r in results.items() if not isinstance(r, ToolError))
        self.assertEqual(self.target.read_text(encoding='utf-8'), winner + '\n')

    def test_busy_after_bounded_wait_when_lock_is_held(self):
        from ai_platform.control.resources import OperationLock
        holder = OperationLock(self.data / '.workspace-write.lock')
        self.assertTrue(holder.acquire(timeout=2))
        try:
            with mock.patch.object(native_tools, 'WRITE_LOCK_WAIT', 0.3):
                started = time.monotonic()
                with self.assertRaises(ToolError) as caught:
                    self.tools('writer-c').write_file('shared.txt', 'x', expected_sha256=self.base_sha)
                self.assertGreaterEqual(time.monotonic() - started, 0.25)
            self.assertEqual(caught.exception.code, 'busy')
        finally:
            holder.release()
        self.assertEqual(self.target.read_text(encoding='utf-8'), 'base\n')
        result = self.tools('writer-d').edit_file('shared.txt', 'base', 'next', expected_sha256=self.base_sha)
        self.assertEqual(result['previous_sha256'], self.base_sha)

    def test_child_scope_note_only_for_out_of_scope_writes(self):
        (self.project / 'ui').mkdir()
        child = self.tools('writer-e', delegation_depth=1, delegation_scope=['ui'])
        inside = child.write_file('ui/app.js', 'x', create_only=True)
        self.assertNotIn('scope_note', inside)
        outside = child.write_file('server.py', 'x', create_only=True)
        self.assertIn('scope_note', outside)
        plain = self.tools('writer-f').write_file('other.txt', 'x', create_only=True)
        self.assertNotIn('scope_note', plain)


if __name__ == '__main__':
    unittest.main()
