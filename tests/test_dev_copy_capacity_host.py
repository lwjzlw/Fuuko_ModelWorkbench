"""Copy progress/cancellation through the real host, with isolated local fixtures."""
import hashlib
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import dev_copy
import server
from store import Store


class DevCopyCapacityHostTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='devcopy-capacity-host-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / 'project'
        (self.project / 'sub').mkdir(parents=True)
        (self.project / 'sub' / 'review.txt').write_text('original review', encoding='utf-8')
        (self.project / 'other.txt').write_bytes(b'original data\n' * 2000)
        self.original = {p.relative_to(self.project).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                         for p in self.project.rglob('*') if p.is_file()}
        self.data = self.root / 'data'
        self.app = server.Workbench.__new__(server.Workbench)
        self.app.data_dir = self.data
        self.app.inbox_root = self.data / 'run-inbox'
        self.app.worker = self.root / 'must-not-start.py'
        self.app.worker_guard = None
        self.app.lock = threading.RLock()
        self.app.store = Store(self.data)
        self.app.long_memory = Mock()
        self.app.auto_memory = Mock()
        # The settlement path also records the run in the local cost ledger.
        from economy import Economy
        self.data.mkdir(exist_ok=True)
        self.app.economy = Economy(self.data)
        self.app.runs = {}
        project = self.app.store.add_project('Synthetic copy fixture', str(self.project))
        self.chat = self.app.store.create_chat(project['id'], 'fixture', 'fixture-model')['id']
        self.app.store.add_message(self.chat, 'user', 'leave review file', provider='fixture', model='fixture-model')
        reply = self.app.store.add_message(self.chat, 'assistant', '', provider='fixture', model='fixture-model', status='pending')
        self.run = {'id': uuid.uuid4().hex, 'chat_id': self.chat, 'message_id': reply['id'],
                    'status': 'running', 'cancel': False, 'text': '', 'tools': [], 'inputs': [],
                    'events': [], 'process': None, 'waiting': None,
                    'dev_copy_plan': {'source': str(self.project), 'origins': [str(self.project)],
                        'shared_root': str(self.project), 'target': str(self.project),
                        'reason': 'delegation', 'scope': ['sub/review.txt']}}
        self.app.runs[self.run['id']] = self.run
        self.request = {'provider': 'fixture', 'model': 'fixture-model', 'mode': 'full',
                        'workspace': str(self.project), 'delegation_depth': 1, 'auto_handoff_enabled': False}

    def assert_original_unchanged(self):
        actual = {p.relative_to(self.project).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in self.project.rglob('*') if p.is_file()}
        self.assertEqual(actual, self.original)

    def execute_without_worker(self):
        with patch.object(server.subprocess, 'Popen', side_effect=AssertionError('worker startup forbidden')) as start:
            self.app.execute(self.run, self.request)
        start.assert_not_called()
        self.assert_original_unchanged()
        saved = self.app.store.get_chat(self.chat)['messages'][-1]
        self.assertEqual(saved['status'], self.run['status'])
        return saved

    def test_real_copy_reports_fixed_progress_and_preserves_request_binding(self):
        self.assertTrue(self.app._open_dev_copy(self.run, self.request))
        record = dev_copy.DevCopies(self.data).get(self.run['dev_copy'])
        self.assertEqual(Path(self.request['workspace']), Path(record['copy']))
        self.assertEqual(self.request['dev_copy']['origins'], [str(self.project)])
        self.assertIn(str(record['copy']), self.request['turn_context'])
        progress = [event['dev_copy_progress'] for event in self.run['events'] if 'dev_copy_progress' in event]
        phases = [event['phase'] for event in progress]
        self.assertEqual(phases[0], 'scan')
        self.assertIn('plan', phases)
        self.assertIn('copy', phases)
        self.assertEqual(phases[-1], 'complete')
        self.assertEqual(progress[-1]['files'], 2)
        self.assertEqual(progress[-1]['bytes'], sum((self.project / path).stat().st_size for path in self.original))
        self.assertTrue(all(set(event) == {'phase', 'files', 'bytes', 'planned_files', 'planned_bytes'} for event in progress))
        self.assertEqual((Path(record['copy']) / 'sub/review.txt').read_text(encoding='utf-8'), 'original review')
        self.assert_original_unchanged()

    def test_progress_is_throttled_but_phase_changes_and_later_updates_are_visible(self):
        clock = [0.0]
        def create(copies, source, **kwargs):
            self.assertFalse(kwargs['cancelled']())
            for index in range(100):
                clock[0] = index / 100
                kwargs['progress']({'phase': 'scan', 'files': index, 'bytes': index * 1024,
                    'planned_files': None, 'planned_bytes': None, 'path': 'PRIVATE_NOT_FOR_EVENTS'})
            clock[0] = 1.1
            kwargs['progress']({'phase': 'scan', 'files': 100, 'bytes': 102400})
            for phase in ('plan', 'copy', 'complete'):
                kwargs['progress']({'phase': phase, 'files': 100, 'bytes': 102400,
                                    'planned_files': 100, 'planned_bytes': 102400})
            return {'id': 'fixture-copy', 'copy': str(self.root / 'copy'), 'files': 100, 'copy_seconds': 1.1}
        with patch.object(dev_copy.DevCopies, 'create', create), patch.object(server.time, 'monotonic', lambda: clock[0]):
            self.app._open_dev_copy(self.run, self.request)
        events = [event for event in self.run['events'] if 'dev_copy_progress' in event]
        self.assertEqual([event['dev_copy_progress']['phase'] for event in events], ['scan', 'scan', 'plan', 'copy', 'complete'])
        self.assertNotIn('PRIVATE_NOT_FOR_EVENTS', repr(self.run['events']))

    def test_real_scan_and_copy_cancellation_never_retries_scope_or_launches_worker(self):
        original_create = dev_copy.DevCopies.create
        original_emit = self.app.emit
        calls = []
        def counted(copies, source, **kwargs):
            calls.append(str(source))
            return original_create(copies, source, **kwargs)
        phase = 'scan'
        def emit(run, event):
            original_emit(run, event)
            if event.get('dev_copy_progress', {}).get('phase') == phase:
                run['cancel'] = True
        self.app.emit = emit
        for phase in ('scan', 'copy'):
            with self.subTest(phase=phase):
                # Use separate saved assistant turns while reusing only the
                # same isolated source files and stateless host adapter.
                if phase == 'copy':
                    reply = self.app.store.add_message(self.chat, 'assistant', '', provider='fixture', model='fixture-model', status='pending')
                    self.run.update(id=uuid.uuid4().hex, message_id=reply['id'], status='running', cancel=False,
                                    events=[], text='', process=None, tools=[], inputs=[])
                calls.clear()
                with patch.object(dev_copy.DevCopies, 'create', counted):
                    self.execute_without_worker()
                self.assertEqual(calls, [str(self.project)])
                self.assertEqual(self.run['status'], 'cancelled')
                self.assertEqual(self.run['termination_code'], '')
                self.assertNotIn('dev_copy_failure', self.run)
                self.assertFalse(any(event['type'] == 'error' for event in self.run['events']))
                self.assertEqual(dev_copy.DevCopies(self.data).list(), [])

    def test_explicit_cancel_exception_is_cancelled_even_before_flag_is_set(self):
        with patch.object(dev_copy.DevCopies, 'create', side_effect=dev_copy.DevCopyCancelled('synthetic cancelled')) as create:
            self.execute_without_worker()
        self.assertEqual(create.call_count, 1)
        self.assertTrue(self.run['cancel'])
        self.assertEqual(self.run['status'], 'cancelled')
        self.assertNotIn('dev_copy_failure', self.run)

    def test_cancel_flag_takes_precedence_over_capacity_or_io_failure(self):
        for failure in (dev_copy.DevCopyCapacityError('synthetic capacity'), OSError('synthetic I/O')):
            with self.subTest(error=type(failure).__name__):
                self.run.update(cancel=False, events=[])
                def create(*args, **kwargs):
                    self.run['cancel'] = True
                    raise failure
                with patch.object(dev_copy.DevCopies, 'create', side_effect=create) as calls:
                    with self.assertRaises(dev_copy.DevCopyCancelled):
                        self.app._open_dev_copy(self.run, self.request)
                self.assertEqual(calls.call_count, 1)
                self.assertNotIn('dev_copy_failure', self.run)

    def test_cancel_after_completed_copy_keeps_record_and_does_not_start_worker(self):
        original_create = dev_copy.DevCopies.create
        def create(copies, source, **kwargs):
            result = original_create(copies, source, **kwargs)
            self.run['cancel'] = True
            return result
        with patch.object(dev_copy.DevCopies, 'create', create):
            self.execute_without_worker()
        self.assertEqual(self.run['status'], 'cancelled')
        record = dev_copy.DevCopies(self.data).get(self.run['dev_copy'])
        self.assertEqual(record['status'], 'kept')
        self.assertTrue(Path(record['copy']).is_dir())
        self.assertEqual(record['base'].keys(), self.original.keys())

    def test_real_explicit_limit_retains_scope_fallback(self):
        copies = dev_copy.DevCopies(self.data, max_files=1)
        with patch.object(dev_copy, 'DevCopies', return_value=copies):
            self.app._open_dev_copy(self.run, self.request)
        self.assertEqual(self.run['dev_copy_plan']['narrowed'], 'sub')
        record = copies.get(self.run['dev_copy'])
        self.assertEqual(record['files'], 1)
        self.assertEqual(set(record['base']), {'review.txt'})
        self.assertEqual(self.request['dev_copy']['origins'], [str(self.project / 'sub')])
        self.assert_original_unchanged()

    def test_capacity_error_retains_specific_reason_without_unrelated_advice(self):
        self.run['dev_copy_plan'].pop('scope')
        reason = '磁盘可用空间不足：计划需要 4096 MiB，可用 512 MiB。'
        with patch.object(dev_copy.DevCopies, 'create', side_effect=dev_copy.DevCopyCapacityError(reason)):
            saved = self.execute_without_worker()
        self.assertEqual(self.run['status'], 'error')
        self.assertEqual(self.run['termination_code'], 'dev_copy_unavailable')
        self.assertIn(reason, saved['content'])
        self.assertIn('本任务未启动', saved['content'])
        self.assertIn('没有改为在共享目录', saved['content'])
        self.assertNotIn('可等其他', saved['content'])
        self.assertNotIn('缩小 scope', saved['content'])

    def test_retained_incomplete_copy_is_visible_without_record_or_worker(self):
        self.run['dev_copy_plan'].pop('scope')
        retained = str(self.root / 'data-devcopies' / 'incomplete-copy')
        for cancelled in (True, False):
            with self.subTest(cancelled=cancelled):
                if not cancelled:
                    reply = self.app.store.add_message(self.chat, 'assistant', '', provider='fixture', model='fixture-model', status='pending')
                    self.run.update(id=uuid.uuid4().hex, message_id=reply['id'], status='running', cancel=False,
                                    events=[], text='', process=None, tools=[], inputs=[])
                    self.run.pop('dev_copy_cleanup', None)
                failure = (dev_copy.DevCopyCancelled('synthetic stop') if cancelled
                           else dev_copy.DevCopyError('synthetic disk I/O failure'))
                failure.retained_path = retained
                failure.add_note('PRIVATE_TRACEBACK_SENTINEL')
                with patch.object(dev_copy.DevCopies, 'create', side_effect=failure):
                    saved = self.execute_without_worker()
                self.assertEqual(self.run['status'], 'cancelled' if cancelled else 'error')
                self.assertNotIn('dev_copy', self.run)
                self.assertNotIn('dev_copy', self.request)
                self.assertEqual(self.run['dev_copy_cleanup'],
                    {'status': 'incomplete', 'retained_paths': [retained]})
                self.assertTrue(any('临时副本清理未完成' in event.get('text', '')
                                    and retained in event['text'] for event in self.run['events']))
                self.assertIn('临时副本清理未完成', saved['content'])
                self.assertIn(retained, saved['content'])
                self.assertNotIn('PRIVATE_TRACEBACK_SENTINEL', saved['content'] + repr(self.run['events']))
                if not cancelled:
                    self.assertIn('synthetic disk I/O failure', saved['content'])


if __name__ == '__main__':
    unittest.main()
