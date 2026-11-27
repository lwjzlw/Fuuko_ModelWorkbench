"""F1 failure-path regression tests; all data lives in owned system temp trees."""
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import dev_copy
from dev_copy import DevCopies, DevCopyError, summary


class DevCopySafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mwb-devcopy-safety-')
        self.root = Path(self.temp.name)
        self.assertEqual(self.root.resolve().parent, Path(tempfile.gettempdir()).resolve())
        self.project = self.root / 'project'
        (self.project / 'src').mkdir(parents=True)
        (self.project / 'src/a.py').write_bytes(b'original-a\n')
        (self.project / 'keep.txt').write_bytes(b'original-keep\n')
        self.copies = DevCopies(self.root / 'data')
        self.record = self.copies.create(self.project, owner_run='fixture', reason='safety regression')
        self.copy = Path(self.record['copy'])
        self.junctions = []

    def tearDown(self):
        for path in self.junctions:
            if os.path.isjunction(path):
                os.rmdir(path)  # only the owned link entry, never its destination
        self.assertEqual(self.root.resolve().parent, Path(tempfile.gettempdir()).resolve())
        self.temp.cleanup()

    @contextmanager
    def unreadable(self, path):
        scandir = os.scandir
        def checked(value):
            if os.path.normcase(os.path.abspath(value)) == os.path.normcase(str(path)):
                raise PermissionError('injected unreadable directory')
            return scandir(value)
        with mock.patch.object(dev_copy.os, 'scandir', side_effect=checked):
            yield

    def junction(self, path, destination):
        import _winapi
        _winapi.CreateJunction(str(destination), str(path))
        self.junctions.append(path)

    def artifact(self):
        path = self.copy / 'work' / 'result.csv'
        path.parent.mkdir()
        path.write_bytes(b'unique,result\n')
        return path

    def test_unreadable_copy_subtree_cannot_delete_original(self):
        with self.unreadable(self.copy / 'src'):
            merged = self.copies.merge(self.record['id'])
        self.assertEqual(merged['status'], 'conflict')
        self.assertEqual(merged['merge']['unsupported'], ['src'])
        self.assertEqual(merged['merge']['applied'], [])
        self.assertEqual((self.project / 'src/a.py').read_bytes(), b'original-a\n')
        self.assertTrue(self.copy.exists())

    def test_unreadable_copy_root_cannot_delete_any_original(self):
        with self.unreadable(self.copy):
            merged = self.copies.merge(self.record['id'])
        self.assertEqual(merged['merge']['unsupported'], ['.'])
        self.assertEqual(merged['merge']['applied'], [])
        self.assertTrue((self.project / 'src/a.py').is_file())
        self.assertTrue((self.project / 'keep.txt').is_file())

    def test_source_scan_failure_refuses_incomplete_copy(self):
        with self.unreadable(self.project / 'src'):
            with self.assertRaises(DevCopyError):
                self.copies.create(self.project, owner_run='other', reason='unreadable fixture')
        self.assertEqual(len(self.copies.list()), 1)

    def test_missing_copy_root_is_not_delete_all(self):
        saved = self.copy.with_name('saved-copy')
        self.copy.rename(saved)
        with self.assertRaises(DevCopyError):
            self.copies.merge(self.record['id'])
        self.assertTrue((self.project / 'src/a.py').is_file())
        self.assertTrue(saved.is_dir())
        self.assertEqual(self.copies.get(self.record['id'])['status'], 'active')

    def test_replaced_copy_root_identity_is_rejected(self):
        self.copy.rename(self.copy.with_name('saved-copy'))
        self.copy.mkdir()
        with self.assertRaises(DevCopyError):
            self.copies.merge(self.record['id'])
        self.assertTrue((self.project / 'src/a.py').is_file())

    def test_replaced_target_root_identity_is_rejected(self):
        (self.copy / 'keep.txt').write_bytes(b'new')
        self.project.rename(self.root / 'original-project')
        self.project.mkdir()
        with self.assertRaises(DevCopyError):
            self.copies.merge(self.record['id'])
        self.assertEqual(list(self.project.iterdir()), [])
        self.assertEqual((self.root / 'original-project/keep.txt').read_bytes(), b'original-keep\n')

    def test_legacy_record_without_root_identity_is_preserved(self):
        self.record.pop('target_identity')
        self.copies._save(self.record)
        with self.assertRaises(DevCopyError):
            self.copies.merge(self.record['id'])
        self.assertTrue(self.copy.is_dir())

    @unittest.skipUnless(os.name == 'nt', 'Windows junction regression')
    def test_copy_link_subtree_never_generates_descendant_deletes(self):
        (self.copy / 'src/a.py').unlink()
        (self.copy / 'src').rmdir()
        outside = self.root / 'outside'
        outside.mkdir()
        (outside / 'marker').write_bytes(b'untouched')
        self.junction(self.copy / 'src', outside)
        merged = self.copies.merge(self.record['id'])
        self.assertEqual(merged['merge']['unsupported'], ['src'])
        self.assertEqual(merged['merge']['applied'], [])
        self.assertTrue((self.project / 'src/a.py').is_file())
        self.assertEqual((outside / 'marker').read_bytes(), b'untouched')

    @unittest.skipUnless(os.name == 'nt', 'Windows junction regression')
    def test_new_target_parent_junction_cannot_receive_candidate(self):
        (self.copy / 'generated').mkdir()
        (self.copy / 'generated/new.txt').write_bytes(b'candidate')
        outside = self.root / 'outside'
        outside.mkdir()
        self.junction(self.project / 'generated', outside)
        merged = self.copies.merge(self.record['id'])
        self.assertEqual(merged['status'], 'conflict')
        self.assertFalse((outside / 'new.txt').exists())
        self.assertTrue((self.copy / 'generated/new.txt').is_file())

    @unittest.skipUnless(os.name == 'nt', 'Windows junction regression')
    def test_target_root_changed_to_junction_is_rejected(self):
        old = self.root / 'original-project'
        self.project.rename(old)
        self.junction(self.project, old)
        with self.assertRaises(DevCopyError):
            self.copies.merge(self.record['id'])
        self.assertTrue((old / 'src/a.py').is_file())

    def test_first_manifest_save_failure_keeps_recovery_copy(self):
        (self.copy / 'keep.txt').write_bytes(b'new')
        with mock.patch.object(self.copies, '_save', side_effect=OSError('injected save failure')):
            with self.assertRaises(OSError):
                self.copies.merge(self.record['id'])
        self.assertTrue(self.copy.exists())
        self.assertEqual(self.copies.get(self.record['id'])['status'], 'active')
        merged = self.copies.merge(self.record['id'])
        self.assertEqual(merged['merge']['already'], ['keep.txt'])
        self.assertEqual((self.project / 'keep.txt').read_bytes(), b'new')
        before = Path(merged['merge']['before_dir']) / 'keep.txt'
        self.assertEqual(before.read_bytes(), b'original-keep\n')

    def test_cleanup_occurs_only_after_durable_terminal_state(self):
        remove = shutil.rmtree
        observations = []
        def checked(path, *args, **kwargs):
            if Path(path) == self.copy:
                observations.append(self.copies.get(self.record['id'])['status'])
            return remove(path, *args, **kwargs)
        with mock.patch.object(dev_copy.shutil, 'rmtree', side_effect=checked):
            self.copies.merge(self.record['id'])
        self.assertEqual(observations, ['clean'])

    def test_cleanup_status_save_failure_cannot_enable_second_merge(self):
        save = self.copies._save
        calls = []
        def failing_second(record):
            calls.append(record['status'])
            if len(calls) == 2:
                raise OSError('injected cleanup status failure')
            save(record)
        with mock.patch.object(self.copies, '_save', side_effect=failing_second):
            merged = self.copies.merge(self.record['id'])
        self.assertEqual(self.copies.get(self.record['id'])['status'], 'clean')
        self.assertTrue(merged['copy_removed'])
        with self.assertRaises(DevCopyError):
            self.copies.merge(self.record['id'])
        self.assertTrue((self.project / 'src/a.py').is_file())

    def test_excluded_output_is_retained_and_reported_when_clean(self):
        artifact = self.artifact()
        merged = self.copies.merge(self.record['id'])
        self.assertEqual(artifact.read_bytes(), b'unique,result\n')
        self.assertFalse(merged['copy_removed'])
        self.assertIn('work', merged['merge']['retained'])
        self.assertIn(str(self.copy / 'work'), summary(merged))

    def test_excluded_output_survives_ordinary_successful_merge(self):
        artifact = self.artifact()
        (self.copy / 'keep.txt').write_bytes(b'new')
        merged = self.copies.merge(self.record['id'])
        self.assertEqual(merged['status'], 'merged')
        self.assertEqual((self.project / 'keep.txt').read_bytes(), b'new')
        self.assertTrue(artifact.is_file())

    def test_abandon_preserves_excluded_output(self):
        artifact = self.artifact()
        self.copies.abandon(self.record['id'], 'failed fixture')
        self.assertTrue(artifact.is_file())

    def test_cancel_after_lock_acquisition_does_not_write_or_cleanup(self):
        (self.copy / 'keep.txt').write_bytes(b'new')
        artifact = self.artifact()
        state = {'cancelled': False}
        @contextmanager
        def lock():
            state['cancelled'] = True
            yield
        merged = self.copies.merge(self.record['id'], lock=lock(), cancelled=lambda: state['cancelled'])
        self.assertEqual(merged['status'], 'kept')
        self.assertEqual(merged['merge']['applied'], [])
        self.assertEqual((self.project / 'keep.txt').read_bytes(), b'original-keep\n')
        self.assertTrue(artifact.is_file())

    def test_cancellation_between_writes_preserves_partial_result(self):
        (self.copy / 'keep.txt').write_bytes(b'new-keep')
        (self.copy / 'src/a.py').write_bytes(b'new-a')
        def cancelled():
            progress = self.copies._read_progress(self.record)
            return bool(progress and progress['applied'])
        merged = self.copies.merge(self.record['id'], cancelled=cancelled)
        self.assertEqual(merged['status'], 'kept')
        self.assertEqual(merged['merge']['applied'], [{'path': 'keep.txt', 'op': 'modify'}])
        self.assertEqual((self.project / 'src/a.py').read_bytes(), b'original-a\n')
        self.assertEqual((self.copy / 'src/a.py').read_bytes(), b'new-a')
        self.assertIn('1 个文件汇入', summary(merged))

    def test_candidate_changed_while_waiting_for_lock_is_not_applied(self):
        (self.copy / 'keep.txt').write_bytes(b'first')
        @contextmanager
        def lock():
            (self.copy / 'keep.txt').write_bytes(b'late edit')
            yield
        merged = self.copies.merge(self.record['id'], lock=lock())
        self.assertEqual(merged['status'], 'conflict')
        self.assertEqual(merged['merge']['conflicts'][0]['reason'], 'copy_changed')
        self.assertEqual((self.project / 'keep.txt').read_bytes(), b'original-keep\n')
        self.assertEqual((self.copy / 'keep.txt').read_bytes(), b'late edit')

    def test_deleted_candidate_recreated_while_waiting_for_lock_is_not_deleted(self):
        (self.copy / 'keep.txt').unlink()
        @contextmanager
        def lock():
            (self.copy / 'keep.txt').write_bytes(b'restored while waiting')
            yield
        merged = self.copies.merge(self.record['id'], lock=lock())
        self.assertEqual(merged['status'], 'conflict')
        self.assertEqual(merged['merge']['conflicts'][0]['reason'], 'copy_changed')
        self.assertEqual((self.project / 'keep.txt').read_bytes(), b'original-keep\n')
        self.assertEqual((self.copy / 'keep.txt').read_bytes(), b'restored while waiting')

    @unittest.skipUnless(os.name == 'nt', 'Windows junction regression')
    def test_deleted_candidate_parent_becomes_link_while_waiting_for_lock(self):
        (self.copy / 'src/a.py').unlink()
        (self.copy / 'src').rmdir()
        outside = self.root / 'outside'
        outside.mkdir()
        @contextmanager
        def lock():
            self.junction(self.copy / 'src', outside)
            yield
        merged = self.copies.merge(self.record['id'], lock=lock())
        self.assertEqual(merged['status'], 'conflict')
        self.assertEqual(merged['merge']['applied'], [])
        self.assertEqual((self.project / 'src/a.py').read_bytes(), b'original-a\n')

    def test_post_merge_scan_failure_preserves_copy(self):
        entries = dev_copy._plain_entries
        def checked(root, *, report_excluded=False):
            if report_excluded:
                yield Path('.'), 'unreadable'
            else:
                yield from entries(root)
        with mock.patch.object(dev_copy, '_plain_entries', side_effect=checked):
            merged = self.copies.merge(self.record['id'])
        self.assertFalse(merged['copy_removed'])
        self.assertTrue(self.copy.exists())
        self.assertIn('.', merged['merge']['retained'])

    def test_late_artifact_during_terminal_save_is_preserved_and_reported(self):
        save = self.copies._save
        artifacts = []
        def late_output(record):
            save(record)
            if not artifacts:
                artifacts.append(self.artifact())
        with mock.patch.object(self.copies, '_save', side_effect=late_output):
            merged = self.copies.merge(self.record['id'])
        self.assertTrue(artifacts[0].is_file())
        self.assertIn('work', merged['merge']['retained'])
        self.assertIn(str(self.copy / 'work'), summary(merged))


if __name__ == '__main__':
    unittest.main()
