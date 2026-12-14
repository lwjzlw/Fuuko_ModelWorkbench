"""Merge accounting regression; all execution data lives in owned temporary trees."""
from __future__ import annotations
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

CANDIDATE = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(CANDIDATE))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import dev_copy
from dev_copy import DevCopies, DevCopyError
import server


class MergeAccountingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mwb-merge-accounting-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.assertEqual(self.root.resolve().parent, Path(tempfile.gettempdir()).resolve())
        self.project = self.root / 'project'
        self.project.mkdir()
        for name in ('a.txt', 'b.txt'):
            (self.project / name).write_text('base-'+name, encoding='utf-8')
        self.copies = DevCopies(self.root / 'data')
        self.record = self.copies.create(self.project, owner_run='synthetic', reason='candidate test')
        self.copy = Path(self.record['copy'])
        for name in ('a.txt', 'b.txt'):
            (self.copy / name).write_text('candidate-'+name, encoding='utf-8')
        self.app = server.Workbench.__new__(server.Workbench)
        self.app.data_dir = self.copies.data
        self.app.emit = lambda *a, **kw: None
        self.run = {'dev_copy': self.record['id'], 'cancel': False,
                    'dev_copy_plan': {'target': str(self.project), 'shared_root': str(self.project)}}

    def assert_preserved(self, applied):
        self.assertTrue(self.copy.is_dir())
        for name in applied:
            self.assertEqual((self.project / name).read_text(encoding='utf-8'), 'candidate-'+name)
            self.assertEqual((self.copies.root / self.record['id'] / 'before' / name).read_text(encoding='utf-8'), 'base-'+name)

    def test_one_terminal_save_failure_preserves_all_applied_paths(self):
        save = DevCopies._save
        calls = []
        def flaky(copies, record):
            calls.append(record['status'])
            if len(calls) == 1:
                raise OSError('one terminal save failure')
            return save(copies, record)
        with patch.object(DevCopies, '_save', flaky):
            note = self.app._close_dev_copy(self.run, True)
        self.assertEqual(self.run['host_result']['applied_files'], 2)
        self.assertEqual(self.run['host_result']['application_state'], 'partial')
        self.assertIn('2 个文件汇入', note)
        saved = self.copies.get(self.record['id'])
        self.assertEqual([item['path'] for item in saved['merge']['applied']], ['a.txt', 'b.txt'])
        self.assert_preserved(['a.txt', 'b.txt'])

    def test_cancel_then_save_failure_reports_one_applied_path(self):
        save, replace = DevCopies._save, dev_copy.os.replace
        calls = []
        def flaky(copies, record):
            calls.append(record['status'])
            if len(calls) == 1:
                raise OSError('one terminal save failure')
            return save(copies, record)
        def cancel_after_write(source, destination):
            result = replace(source, destination)
            if Path(destination).parent == self.project:
                self.run['cancel'] = True
            return result
        with patch.object(DevCopies, '_save', flaky), patch.object(dev_copy.os, 'replace', cancel_after_write):
            self.app._close_dev_copy(self.run, True)
        self.assertEqual(self.run['host_result']['applied_files'], 1)
        self.assertEqual(self.run['host_result']['application_state'], 'partial')
        self.assert_preserved(['a.txt'])
        self.assertEqual((self.project / 'b.txt').read_text(encoding='utf-8'), 'base-b.txt')

    def test_persistent_terminal_save_failure_keeps_independent_ledger(self):
        with patch.object(DevCopies, '_save', side_effect=OSError('persistent manifest failure')):
            note = self.app._close_dev_copy(self.run, True)
        self.assertEqual(self.run['host_result']['applied_files'], 2)
        self.assertFalse(self.run['host_result']['settlement_persisted'])
        self.assertIn('结算记录未落盘', note)
        self.assertEqual(self.copies.get(self.record['id'])['status'], 'active')
        recovered = self.copies.abandon(self.record['id'], 'explicit recovery after restart')
        self.assertEqual(len(recovered['merge']['applied']), 2)
        self.assert_preserved(['a.txt', 'b.txt'])

    def test_intent_save_failure_prevents_any_target_write(self):
        with patch.object(DevCopies, '_save_progress', side_effect=dev_copy.MergeProgressError('intent save failed')):
            self.app._close_dev_copy(self.run, True)
        self.assertEqual(self.run['host_result']['applied_files'], 0)
        self.assertEqual(self.run['host_result']['application_state'], 'not_applied')
        self.assertEqual((self.project / 'a.txt').read_text(encoding='utf-8'), 'base-a.txt')
        self.assertTrue(self.copy.is_dir())

    def test_applied_journal_save_failure_reports_unknown_and_stops_further_writes(self):
        save = DevCopies._save_progress
        def fail_after_write(copies, record, progress):
            if progress['inflight'] is None:
                raise dev_copy.MergeProgressError('applied event not saved')
            return save(copies, record, progress)
        with patch.object(DevCopies, '_save_progress', fail_after_write):
            note = self.app._close_dev_copy(self.run, True)
        self.assertEqual(self.run['host_result']['application_state'], 'unknown')
        self.assertEqual(self.run['host_result']['uncertain_files'], ['a.txt'])
        self.assertIn('汇入状态未确认', note)
        self.assert_preserved(['a.txt'])
        self.assertEqual((self.project / 'b.txt').read_text(encoding='utf-8'), 'base-b.txt')

    def test_real_process_crash_leaves_unknown_intent_and_refuses_replay(self):
        script = '''import os,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import mw_paths
import dev_copy
c=dev_copy.DevCopies(sys.argv[2]); r=c.get(sys.argv[3]); target=Path(r['target'])
replace=dev_copy.os.replace
def crash(source,destination):
    result=replace(source,destination)
    if Path(destination).parent==target: os._exit(42)
    return result
dev_copy.os.replace=crash
c.merge(r['id'])
'''
        result = subprocess.run([sys.executable, '-X', 'utf8', '-B', '-c', script,
                                 str(CANDIDATE), str(self.copies.data), self.record['id']],
                                capture_output=True, timeout=10,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.assertEqual(result.returncode, 42, result.stderr)
        with self.assertRaisesRegex(DevCopyError, '未确认'):
            self.copies.merge(self.record['id'])
        recovered = self.copies.abandon(self.record['id'], 'explicit recovery after process crash')
        self.assertEqual(recovered['merge']['application_state'], 'unknown')
        self.assertEqual(recovered['merge']['uncertain'], ['a.txt'])
        self.assert_preserved(['a.txt'])
        self.assertEqual((self.project / 'b.txt').read_text(encoding='utf-8'), 'base-b.txt')

    def test_torn_ledger_is_unknown_and_retained(self):
        ledger = self.copies.root / self.record['id'] / dev_copy.MERGE_PROGRESS
        ledger.write_text('{"version":1', encoding='utf-8')
        recovered = self.copies.abandon(self.record['id'], 'read failure')
        self.assertEqual(recovered['merge']['application_state'], 'unknown')
        self.assertTrue(recovered['merge']['uncertain'])
        self.assertTrue(self.copy.is_dir())

    def test_success_records_compact_intent_and_applied_events(self):
        merged = self.copies.merge(self.record['id'])
        ledger = self.copies.root / self.record['id'] / dev_copy.MERGE_PROGRESS
        events = [json.loads(line) for line in ledger.read_text(encoding='utf-8').splitlines()]
        self.assertEqual([event['state'] for event in events], ['intent', 'applied', 'intent', 'applied'])
        self.assertEqual(merged['merge']['application_state'], 'applied')
        self.assertEqual(len(self.copies._read_progress(merged)['applied']), 2)

    def test_host_context_preserves_unknown_and_unsaved_when_paths_are_omitted(self):
        from store import _host_result_context
        row = {'id': 'synthetic-message', 'payload': json.dumps({
            'id': 'synthetic-copy', 'status': 'kept', 'copy_presence': 'present',
            'code_workspace': 'x'*8000, 'application_state': 'unknown',
            'applied_files': 0, 'uncertain_files': ['a.txt'], 'settlement_persisted': False})}
        full = _host_result_context([row], 1, 12000)
        compact = _host_result_context([row], 1, 600)
        for text in (full, compact):
            self.assertIn('"application_state":"unknown"', text)
            self.assertIn('"settlement_persisted":false', text)


if __name__ == '__main__':
    unittest.main()
