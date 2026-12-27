"""No subprocess/model/network: exercise execute -> _wait_child -> delegation.

By default uses current server.py. Set WORKER_UNSETTLED_SERVER to a frozen
server.py to run the identical execute/_wait_child methods from that source.
The old source already kept copies when wait raised; the regression is delivery
of a terminal run whose actual process has not exited, not successful merging.
"""
import ast
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
ROOT = next(path for path in HERE.parents if (path/'server.py').is_file())
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import server
from delegation import DelegationError, DelegationService
from dev_copy import DevCopies

SOURCE = Path(os.environ.get('WORKER_UNSETTLED_SERVER', str(ROOT/'server.py')))


def source_method(name):
    tree = ast.parse(SOURCE.read_text(encoding='utf-8-sig'))
    owner = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'Workbench')
    method = next(node for node in owner.body if isinstance(node, ast.FunctionDef) and node.name == name)
    namespace = dict(vars(server))
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(SOURCE), 'exec'), namespace)
    return namespace[name]


class SyntheticProcess:
    def __init__(self, failure=None):
        self.failure = failure
        self.stdin = io.StringIO()
        self.stdout = io.StringIO(json.dumps({'type':'result','text':'synthetic result','steps':1})+'\n')
        self.waits = []
        self.kill_calls = 0
        self.returncode = None

    def wait(self, timeout):
        self.waits.append(timeout)
        if self.failure:
            raise subprocess.TimeoutExpired('synthetic-worker', timeout)
        self.returncode = 0
        return 0

    def poll(self):
        return self.returncode

    def kill(self):
        self.kill_calls += 1
        if self.failure == 'kill_error':
            raise OSError('synthetic kill failure')
        # kill may return before exit. The subsequent wait also times out.


class WorkerUnsettledTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='worker-unsettled-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.project = self.root/'project'; self.project.mkdir()
        (self.project/'source.txt').write_text('original', encoding='utf-8')
        self.data = self.root/'data'
        self.copies = DevCopies(self.data)
        self.app = server.Workbench.__new__(server.Workbench)
        self.app.data_dir = self.data
        self.app.inbox_root = self.data/'run-inbox'
        self.app.worker = self.root/'does-not-exist.py'
        self.app.worker_guard = None
        self.app.token = 'fixture-only'
        self.app.lock = threading.RLock()
        self.app.store = Mock()
        self.app.long_memory = Mock()
        self.app.auto_memory = Mock()
        # The settlement path also records the run in the local cost ledger.
        from economy import Economy
        self.data.mkdir(exist_ok=True)
        self.app.economy = Economy(self.data)
        self.app.runs = {}
        self.events = []
        self.app.emit = lambda run, event: self.events.append(dict(event))
        self.app._open_dev_copy = Mock()  # Copy is explicitly prepared below.
        self.app.kill_group = Mock(side_effect=subprocess.TimeoutExpired('synthetic-kill-tree', 1))
        self.app.execute = types.MethodType(source_method('execute'), self.app)
        self.app._wait_child = types.MethodType(source_method('_wait_child'), self.app)
        self.closed = Mock(wraps=self.app._close_dev_copy)
        self.app._close_dev_copy = self.closed

    def execute_case(self, failure=None, identity='child-run'):
        record = self.copies.create(self.project, owner_run=identity, reason='test')
        (Path(record['copy'])/'source.txt').write_text('child change', encoding='utf-8')
        run = {'id':identity, 'chat_id':'child-chat', 'message_id':'child-message',
               'cancel':False, 'status':'running', 'text':'', 'tools':[], 'waiting':None, 'inputs':[],
               'dev_copy':record['id'], 'dev_copy_plan':{'target':str(self.project),'shared_root':str(self.project)}}
        self.app.runs[identity] = run
        process = SyntheticProcess(failure)
        request = {'provider':'fixture','model':'exact','delegation_depth':1,
                   'workspace':record['copy'], 'mode':'full'}
        def launch(*args, **kwargs):
            # The worker's event stream goes to the run journal (stdout is a file, not a pipe).
            sink = kwargs.get('stdout')
            sink.write(process.stdout.getvalue().encode('utf-8'))
            sink.flush()
            return process
        self.app.RESULT_EXIT_GRACE = 0.05  # SyntheticProcess only "exits" inside wait()
        with patch.object(server.subprocess, 'Popen', side_effect=launch) as start:
            self.app.execute(run, request)
        start.assert_called_once()
        self.assertEqual(run['text'].split('\n', 1)[0], 'synthetic result')
        self.assertTrue(process.stdin.closed)
        self.assertTrue(process.stdout.closed)
        self.app.store.update_message.assert_called()
        return run, process, self.copies.get(record['id'])

    def test_result_then_wait_and_kill_failure_keeps_copy_and_run_error(self):
        for failure in ('wait_timeout','kill_error'):
            with self.subTest(failure=failure):
                self.events.clear()
                run, process, copy = self.execute_case(failure, failure)
                self.closed.assert_called_with(run, False)
                self.assertEqual(run['status'], 'error')
                self.assertIsNone(process.poll())
                self.assertEqual(process.waits, [10, 5] if failure == 'wait_timeout' else [10])
                self.assertEqual(process.kill_calls, 1)
                self.assertEqual(copy['status'], 'kept')
                self.assertTrue(Path(copy['copy']).is_dir())
                self.assertEqual((self.project/'source.txt').read_text(encoding='utf-8'), 'original')
                self.assertEqual(run['host_result']['application_state'], 'not_applied')
                self.assertTrue(any(event.get('stage') == 'local_worker' for event in self.events))
                # Kept-copy behavior above was already correct before the patch.

    def test_unsettled_process_has_explicit_diagnostic_after_failed_cleanup(self):
        run, process, _ = self.execute_case('wait_timeout')
        self.assertIsNone(process.poll())
        self.assertTrue(any(event.get('stage') == 'worker_unsettled' for event in self.events))
        self.assertIn('退出尚未确认', run['final_content'])

    def test_exited_process_control_completes_and_merges(self):
        run, process, copy = self.execute_case()
        self.closed.assert_called_once_with(run, True)
        self.assertEqual(run['status'], 'complete')
        self.assertEqual(process.poll(), 0)
        self.assertEqual(process.waits, [10])
        self.assertEqual(process.kill_calls, 0)
        self.app.kill_group.assert_not_called()
        self.assertEqual(copy['status'], 'merged')
        self.assertEqual((self.project/'source.txt').read_text(encoding='utf-8'), 'child change')
        self.assertEqual(self.app._wait_child({'run_id':run['id']})['status'], 'complete')

    def delivery(self, failure=None):
        service = DelegationService(self.data)
        parent = dict(run_id='parent-run',chat_id='parent-chat',project_id='project',
            message_id='parent-message',provider='fixture',model='exact',mode='full',depth=0,
            endpoint_fingerprint='fixture-endpoint',max_steps=40,current_step=1)
        captured = {}
        def start_child(record, package):
            captured['id'] = record['id']
            run, process, _ = self.execute_case(failure, record['child_run_id'])
            captured['run'], captured['process'] = run, process
            return {'run_id':run['id'],'chat_id':run['chat_id'],'message_id':run['message_id']}
        cancel = Mock()
        try:
            return service.run(parent, 'delegate-call',
                {'task':'synthetic only','mode':'full','max_steps':2,'timeout_seconds':30},
                start_child=start_child, wait_child=self.app._wait_child, cancel_child=cancel)
        finally:
            self.delivery_service = service
            self.delivery_capture = captured
            self.delivery_cancel = cancel

    def test_terminal_run_with_live_process_cannot_be_delivered_and_parent_must_stop(self):
        caught = None
        try:
            self.delivery('wait_timeout')
        except DelegationError as error:
            caught = error
        if caught is None:
            saved = self.delivery_service.store.get(self.delivery_capture['id'])
            self.fail('live process was delivered without fatal error: '+json.dumps({
                'status':saved['status'],
                'parent_must_stop':saved['result_metadata'].get('parent_must_stop',False),
                'process_poll':self.delivery_capture['process'].poll()}))
        self.assertEqual(caught.code, 'delegation_unsettled')
        self.assertTrue(caught.parent_must_stop)
        run = self.delivery_capture['run']
        self.assertEqual(run['status'], 'error')
        self.assertIsNone(self.delivery_capture['process'].poll())
        self.delivery_cancel.assert_called_once()
        saved = self.delivery_service.store.get(self.delivery_capture['id'])
        self.assertEqual(saved['status'], 'failed')
        self.assertTrue(saved['result_metadata']['parent_must_stop'])
        self.assertNotEqual(saved['delivery_state'], 'delivered')

    def test_exited_child_delivery_control_returns_without_stop(self):
        result = self.delivery()
        self.assertEqual(result['status'], 'returned')
        self.assertFalse(result['parent_must_stop'])
        self.delivery_cancel.assert_not_called()


if __name__ == '__main__':
    unittest.main()
