"""Synthetic real-file capacity/streaming tests; no production/model access."""
import hashlib
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import dev_copy


class DevCopyCapacityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mwb-devcopy-capacity-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / 'project'
        self.project.mkdir()
        self.copies = dev_copy.DevCopies(self.root / 'data')

    def create(self, **kwargs):
        return self.copies.create(self.project, owner_run='synthetic', reason='capacity regression', **kwargs)

    def file(self, name='input.bin', data=b'original'):
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def no_homes(self):
        self.assertEqual(list(self.copies.root.iterdir()) if self.copies.root.exists() else [], [])

    def test_default_has_no_file_count_cap(self):
        # A real directory of 20,001 files proves both planning and copying.
        for i in range(20001):
            (self.project / ('f'+str(i))).touch()
        record = self.create()
        self.assertEqual(record['files'], 20001)
        self.assertEqual(len(record['base']), 20001)
        self.assertTrue((Path(record['copy']) / 'f20000').exists())
        self.assertIsNone(record['budget']['max_files'])

    def test_large_file_over_both_old_byte_limits_streams_and_merges(self):
        original = self.file(data=b'original header')
        size = 201 * 1024 * 1024 + 17
        with original.open('r+b') as stream:
            stream.truncate(size)
            stream.seek(size - 4)
            stream.write(b'LAST')
        original_digest = dev_copy._file_digest(original)
        # Whole-file reads/writes are forbidden for create, changes, merge,
        # before images, and cleanup verification in this real 201 MiB case.
        with mock.patch.object(Path, 'read_bytes', side_effect=AssertionError('whole-file read')), \
             mock.patch.object(Path, 'write_bytes', side_effect=AssertionError('whole-file write')):
            record = self.create()
            candidate = Path(record['copy']) / original.name
            self.assertEqual(record['bytes'], size)
            self.assertEqual(record['skipped'], [])
            self.assertEqual(record['base'][original.name], original_digest)
            self.assertEqual(dev_copy._file_digest(candidate), original_digest)
            with candidate.open('r+b') as stream:
                stream.seek(0)
                stream.write(b'candidate data!')
            candidate_digest = dev_copy._file_digest(candidate)
            self.assertEqual(dev_copy._file_digest(original), original_digest)
            merged = self.copies.merge(record['id'])
            self.assertEqual(merged['status'], 'merged')
            self.assertEqual(dev_copy._file_digest(original), candidate_digest)
            self.assertEqual(dev_copy._file_digest(Path(merged['merge']['before_dir']) / original.name), original_digest)
            self.assertTrue(merged['copy_removed'])

    def test_explicit_limits_still_refuse_before_home_creation(self):
        self.file(data=b'12345')
        for kwargs in ({'max_files': 0}, {'max_bytes': 4}):
            with self.subTest(kwargs=kwargs):
                self.copies = dev_copy.DevCopies(self.root / 'data', **kwargs)
                with self.assertRaises(dev_copy.DevCopyCapacityError):
                    self.create()
                self.no_homes()

    def test_disk_budget_uses_existing_ancestor_and_refuses_before_home(self):
        self.file(data=b'12345')
        self.copies = dev_copy.DevCopies(self.root / 'not-yet/there/data')
        calls = []
        def disk(path):
            calls.append(Path(path))
            return shutil._ntuple_diskusage(100, 99, dev_copy.DISK_RESERVE_BYTES + 9)
        with mock.patch.object(dev_copy.shutil, 'disk_usage', side_effect=disk):
            with self.assertRaises(dev_copy.DevCopyCapacityError):
                self.create()
        self.assertEqual(calls, [self.root])
        self.no_homes()

    def test_disk_formula_deducts_copy_already_written(self):
        reserve = dev_copy.DISK_RESERVE_BYTES
        with mock.patch.object(dev_copy, '_disk_free', side_effect=[reserve+200, reserve+150, reserve+100]):
            budget = dev_copy._CopySpace(self.root, 100)
            self.assertEqual(budget.check(100, 50, refresh=True), reserve+150)
            self.assertEqual(budget.check(100, 100, refresh=True), reserve+100)

    def test_plan_is_after_budget_and_before_mkdir_and_is_cancellable(self):
        self.file()
        state, events = {'cancel': False}, []
        def progress(event):
            events.append(event)
            if event['phase'] == 'plan':
                self.assertFalse(self.copies.root.exists())
                state['cancel'] = True
        with self.assertRaises(dev_copy.DevCopyCancelled):
            self.create(cancelled=lambda: state['cancel'], progress=progress)
        self.assertEqual([event['phase'] for event in events], ['scan', 'plan'])
        self.no_homes()
        events.clear()
        with mock.patch.object(dev_copy, '_disk_free', return_value=0):
            with self.assertRaises(dev_copy.DevCopyCapacityError):
                self.create(progress=events.append)
        self.assertNotIn('plan', [event['phase'] for event in events])

    def test_scanning_is_cancellable_and_progress_is_throttled(self):
        for i in range(20):
            self.file(str(i))
        state = {'cancel': False}
        def progress(event):
            if event['phase'] == 'scan' and event['files'] >= 2:
                state['cancel'] = True
        with mock.patch.object(dev_copy, 'PROGRESS_INTERVAL', 0):
            with self.assertRaises(dev_copy.DevCopyCancelled):
                self.create(cancelled=lambda: state['cancel'], progress=progress)
        self.no_homes()
        events = []
        with mock.patch.object(dev_copy, 'PROGRESS_INTERVAL', 10000):
            record = self.create(progress=events.append)
        self.assertEqual([event['phase'] for event in events], ['scan', 'plan', 'copy', 'complete'])
        for event in events:
            self.assertEqual(set(event), {'phase', 'files', 'bytes', 'planned_files', 'planned_bytes'})
        self.assertEqual(events[-1]['files'], record['files'])
        self.assertEqual(events[-1]['bytes'], record['bytes'])

    def test_copy_cancel_cleans_only_own_half_home(self):
        original = self.file(data=b'A' * (3 * dev_copy.COPY_CHUNK_BYTES))
        other = self.create()
        state = {'cancel': False}
        def progress(event):
            if event['phase'] == 'copy' and event['bytes']:
                state['cancel'] = True
        with mock.patch.object(dev_copy, 'PROGRESS_INTERVAL', 0):
            with self.assertRaises(dev_copy.DevCopyCancelled):
                self.create(cancelled=lambda: state['cancel'], progress=progress)
        self.assertEqual([p.name for p in self.copies.root.iterdir()], [other['id']])
        self.assertEqual(dev_copy._file_digest(original), other['base'][original.name])

    def test_source_growth_is_counted_and_bound_to_actual_copied_bytes(self):
        origin = self.file(data=b'base')
        def grow(event):
            if event['phase'] == 'plan':
                with origin.open('ab') as stream:
                    stream.write(b' grew')
        record = self.create(progress=grow)
        self.assertEqual(record['planned_bytes'], 4)
        self.assertEqual(record['bytes'], 9)
        self.assertEqual(record['base'][origin.name], hashlib.sha256(b'base grew').hexdigest())
        self.assertEqual((Path(record['copy']) / origin.name).read_bytes(), b'base grew')

    def test_source_growth_cannot_bypass_explicit_or_disk_budget(self):
        origin = self.file(data=b'base')
        def grow(event):
            if event['phase'] == 'plan':
                with origin.open('ab') as stream:
                    stream.write(b' grew far beyond the plan')
        self.copies = dev_copy.DevCopies(self.root / 'data', max_bytes=8)
        with self.assertRaises(dev_copy.DevCopyCapacityError):
            self.create(progress=grow)
        self.no_homes()
        origin.write_bytes(b'base')
        self.copies = dev_copy.DevCopies(self.root / 'data')
        with mock.patch.object(dev_copy, '_disk_free', return_value=dev_copy.DISK_RESERVE_BYTES+8):
            with self.assertRaises(dev_copy.DevCopyCapacityError):
                self.create(progress=grow)
        self.no_homes()

    def test_io_and_record_failures_clean_half_copy(self):
        origin = self.file()
        for operation in ('_stream_copy', '_save'):
            with self.subTest(operation=operation):
                target = dev_copy if operation == '_stream_copy' else self.copies
                with mock.patch.object(target, operation, side_effect=OSError('injected')):
                    with self.assertRaises(dev_copy.DevCopyError):
                        self.create()
                self.no_homes()
                self.assertEqual(origin.read_bytes(), b'original')

    def test_replaced_half_home_is_never_removed(self):
        self.file()
        retained = []
        def replace(event):
            if event['phase'] == 'copy':
                home = next(self.copies.root.iterdir())
                moved = self.root / 'moved-half-home'
                home.rename(moved)
                home.mkdir()
                (home / 'other-owner.txt').write_text('keep', encoding='utf-8')
                retained.extend([home, moved])
                raise dev_copy.DevCopyError('injected root replacement')
        with self.assertRaises(dev_copy.DevCopyError):
            self.create(progress=replace)
        self.assertEqual((retained[0] / 'other-owner.txt').read_text(encoding='utf-8'), 'keep')
        self.assertTrue(retained[1].exists())

    def test_cleanup_failure_exposes_only_own_retained_home_for_io_and_cancel(self):
        self.file()
        for error_type in (OSError, dev_copy.DevCopyCancelled):
            with self.subTest(error_type=error_type):
                def fail(event):
                    if event['phase'] == 'copy':
                        raise error_type('injected creation failure')
                expected = dev_copy.DevCopyCancelled if error_type is dev_copy.DevCopyCancelled else dev_copy.DevCopyError
                with mock.patch.object(self.copies, '_remove_incomplete', side_effect=OSError('cleanup unavailable')):
                    with self.assertRaises(expected) as caught:
                        self.create(progress=fail)
                retained = Path(caught.exception.retained_path)
                self.assertEqual(retained.parent, self.copies.root)
                self.assertTrue(retained.is_dir())
                self.assertIn('半成品未清理', str(caught.exception))
                self.assertIn(str(retained), str(caught.exception))

    def test_candidate_change_during_staging_is_not_applied(self):
        original = self.file()
        record = self.create()
        candidate = Path(record['copy']) / original.name
        candidate.write_bytes(b'first candidate')
        stream_copy = dev_copy._stream_copy
        def changed(origin, destination, **kwargs):
            if Path(origin) == candidate:
                candidate.write_bytes(b'late candidate')
            return stream_copy(origin, destination, **kwargs)
        with mock.patch.object(dev_copy, '_stream_copy', side_effect=changed):
            merged = self.copies.merge(record['id'])
        self.assertEqual(merged['merge']['conflicts'][0]['reason'], 'copy_changed')
        self.assertEqual(original.read_bytes(), b'original')
        self.assertEqual(candidate.read_bytes(), b'late candidate')
        self.assertEqual(list(self.project.glob('*.devcopy-*')), [])
        self.assertFalse((self.copies.root / record['id'] / dev_copy.MERGE_PROGRESS).exists())

    def test_target_change_during_candidate_staging_is_not_overwritten(self):
        original = self.file()
        record = self.create()
        candidate = Path(record['copy']) / original.name
        candidate.write_bytes(b'candidate')
        stream_copy = dev_copy._stream_copy
        def changed(origin, destination, **kwargs):
            result = stream_copy(origin, destination, **kwargs)
            if Path(origin) == candidate:
                original.write_bytes(b'external edit during staging')
            return result
        with mock.patch.object(dev_copy, '_stream_copy', side_effect=changed):
            merged = self.copies.merge(record['id'])
        self.assertEqual(merged['merge']['conflicts'][0]['reason'], 'target_changed')
        self.assertEqual(original.read_bytes(), b'external edit during staging')
        self.assertEqual(list(self.project.glob('*.devcopy-*')), [])

    def test_staging_failure_removes_only_exclusive_partial_file(self):
        source = self.file(data=b'abcdefgh')
        destination = self.root / 'stage'
        def fail(size):
            raise OSError('injected write guard')
        with self.assertRaises(OSError):
            dev_copy._stream_copy(source, destination, before_write=fail)
        self.assertFalse(destination.exists())
        destination.write_bytes(b'preexisting')
        with self.assertRaises(FileExistsError):
            dev_copy._stream_copy(source, destination)
        self.assertEqual(destination.read_bytes(), b'preexisting')

    def test_changed_or_replaced_staging_file_is_never_installed(self):
        for replace in (False, True):
            with self.subTest(replace=replace):
                original = self.file(data=b'original')
                record = self.create()
                candidate = Path(record['copy']) / original.name
                candidate.write_bytes(b'correct candidate')
                stream_copy = dev_copy._stream_copy
                replaced = []
                def tamper(origin, destination, **kwargs):
                    result = stream_copy(origin, destination, **kwargs)
                    if Path(origin) == candidate:
                        destination = Path(destination)
                        if replace:
                            moved = destination.with_name(destination.name + '.moved')
                            destination.rename(moved)
                            replaced.append(moved)
                        destination.write_bytes(b'wrong staged bytes')
                    return result
                with mock.patch.object(dev_copy, '_stream_copy', side_effect=tamper):
                    merged = self.copies.merge(record['id'])
                self.assertEqual(merged['merge']['applied'], [])
                self.assertEqual(original.read_bytes(), b'original')
                self.assertEqual(candidate.read_bytes(), b'correct candidate')
                self.assertTrue(merged['merge']['conflicts'])
                if replace:
                    self.assertEqual(replaced[0].read_bytes(), b'correct candidate')
                    # The unrecognized replacement is not our cleanup target.
                    self.assertTrue(replaced[0].with_name(replaced[0].name.removesuffix('.moved')).exists())

    def test_cancel_after_before_stream_keeps_original_and_no_intent(self):
        original = self.file()
        record = self.create()
        candidate = Path(record['copy']) / original.name
        candidate.write_bytes(b'candidate')
        stream_copy = dev_copy._stream_copy
        state = {'cancel': False}
        def cancel_after_backup(origin, destination, **kwargs):
            result = stream_copy(origin, destination, **kwargs)
            if Path(origin) == original:
                state['cancel'] = True
            return result
        with mock.patch.object(dev_copy, '_stream_copy', side_effect=cancel_after_backup):
            merged = self.copies.merge(record['id'], cancelled=lambda: state['cancel'])
        self.assertEqual(merged['status'], 'kept')
        self.assertEqual(merged['merge']['applied'], [])
        self.assertEqual(original.read_bytes(), b'original')
        self.assertEqual(list(self.project.glob('*.devcopy-*')), [])
        before = Path(merged['merge']['before_dir'])
        self.assertEqual(list(before.glob('*.devcopy-*')), [])
        self.assertFalse((before / original.name).exists())
        self.assertFalse((self.copies.root / record['id'] / dev_copy.MERGE_PROGRESS).exists())

    def test_before_stream_io_failure_never_creates_final_preimage(self):
        original = self.file(data=b'original' * 1024)
        record = self.create()
        candidate = Path(record['copy']) / original.name
        candidate.write_bytes(b'candidate')
        stream_copy = dev_copy._stream_copy
        def fail_backup(origin, destination, **kwargs):
            if Path(origin) == original:
                def fail(size):
                    raise OSError('injected preimage failure')
                kwargs['after_write'] = fail
            return stream_copy(origin, destination, **kwargs)
        with mock.patch.object(dev_copy, '_stream_copy', side_effect=fail_backup):
            merged = self.copies.merge(record['id'])
        self.assertEqual(merged['merge']['applied'], [])
        self.assertEqual(original.read_bytes(), b'original' * 1024)
        self.assertFalse((Path(merged['merge']['before_dir']) / original.name).exists())
        self.assertEqual(list(Path(merged['merge']['before_dir']).glob('*.devcopy-*')), [])


if __name__ == '__main__':
    unittest.main()
