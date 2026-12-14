"""Shared workspaces use guarded, locally backed-up writes across processes."""
import hashlib
import json
import multiprocessing
from pathlib import Path
from queue import Empty
import sys
import tempfile
from threading import BrokenBarrierError
import traceback
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401
from native_tools import NativeTools, ToolError
from ai_platform.control import resources
from store import Store


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def concurrent_writer(request, path, method, replacement, ready, contended, output):
    """Read the common baseline, then contend on the real OS-backed write lock."""
    tools = None
    stage = 'NativeTools initialization'
    try:
        tools = NativeTools(request)
        stage = 'baseline read'
        version = tools.read_file(path)['file_sha256']
        real_try_lock = resources._try_lock

        def observe_contention(handle):
            acquired = real_try_lock(handle)
            if not acquired:
                contended.set()
            return acquired

        with patch.object(resources, '_try_lock', observe_contention):
            stage = 'ready barrier'
            ready.wait(timeout=30)
            stage = method
            try:
                if method == 'write_file':
                    receipt = tools.write_file(path, replacement, expected_sha256=version)
                else:
                    receipt = tools.edit_file(path, 'alpha', replacement, expected_sha256=version)
            except ToolError as error:
                output.put({'run_id': request['run_id'], 'baseline': version,
                            'status': 'error', 'code': error.code, 'message': error.message})
            else:
                output.put({'run_id': request['run_id'], 'baseline': version,
                            'status': 'ok', 'receipt': receipt})
    except BaseException as error:
        output.put({'run_id': request['run_id'], 'status': 'unexpected',
                    'stage': stage, 'error': type(error).__name__ + ': ' + str(error),
                    'traceback': traceback.format_exc()})
        # A failed initializer cannot reach the barrier. Wake the parent and
        # sibling immediately so the initializer's actual error is reported.
        ready.abort()
    finally:
        if tools is not None:
            tools.close()


class SharedWorkspaceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='mw-shared-workspace-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.workspace = self.root / 'project'
        self.workspace.mkdir()
        self.data = self.root / 'data'
        project = Store(self.data).add_project('Synthetic shared project', str(self.workspace))
        self.request = {'workspace': str(self.workspace), 'data_dir': str(self.data),
                        'project_id': project['id'], 'provider': 'fixture', 'model': 'fixture',
                        'run_id': 'local-fixture', 'mode': 'full', 'workspace_mode': 'shared'}
        # These bytes exercise BOM, multibyte characters and mixed line endings.
        self.original = '\ufeff中文\r\nalpha\nlast\r\n'.encode('utf-8')

    def make_tools(self, **changes):
        tools = NativeTools({**self.request, **changes})
        self.addCleanup(tools.close)
        return tools

    def create_original(self, path):
        target = self.workspace / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(self.original)
        return target

    def assert_backup(self, result, path):
        receipt = result['receipt']
        backup = Path(receipt['backup'])
        self.assertEqual(backup.parent, self.data / 'backups' / result['run_id'])
        self.assertEqual(backup.read_bytes(), self.original)
        self.assertEqual(receipt['previous_sha256'], digest(self.original))
        metadata = json.loads(backup.with_name(backup.name + '.json').read_text(encoding='utf-8'))
        self.assertEqual(Path(metadata['original_path']), self.workspace / path)
        self.assertEqual(metadata['sha256'], digest(self.original))
        self.assertEqual(metadata['run_id'], result['run_id'])

    def run_contenders(self, first, second):
        context = multiprocessing.get_context('spawn')
        ready = context.Barrier(3)
        contended = [context.Event(), context.Event()]
        output = context.Queue()
        processes = []
        # Holding the production lock until both workers observe contention
        # proves that independent processes use the same coordination domain.
        lock = resources.OperationLock(self.data / '.workspace-write.lock')
        try:
            for index, (path, method, replacement) in enumerate((first, second)):
                request = {**self.request, 'run_id': 'writer-' + str(index)}
                process = context.Process(target=concurrent_writer, args=(
                    request, path, method, replacement, ready, contended[index], output))
                process.start()
                processes.append(process)
            self.assertTrue(lock.acquire(timeout=5), 'fixture must own the write lock')
            try:
                try:
                    ready.wait(timeout=30)
                except BrokenBarrierError:
                    diagnostics = []
                    for _ in processes:
                        try:
                            diagnostics.append(output.get(timeout=2))
                        except Empty:
                            break
                    self.fail('writer synchronization failed: ' + json.dumps({
                        'workers': [{'pid': process.pid, 'exitcode': process.exitcode,
                                     'alive': process.is_alive()} for process in processes],
                        'results': diagnostics}, ensure_ascii=False, indent=2))
                for event in contended:
                    self.assertTrue(event.wait(timeout=5), 'writer bypassed the shared OS lock')
            finally:
                lock.release()
            results = [output.get(timeout=30) for _ in processes]
            for process in processes:
                process.join(timeout=30)
                self.assertFalse(process.is_alive(), 'synthetic writer did not stop')
                self.assertEqual(process.exitcode, 0)
            self.assertFalse([result for result in results if result['status'] == 'unexpected'], results)
            return results
        finally:
            # Only children created by this test are eligible for cleanup.
            for process in processes:
                if process.is_alive():
                    process.terminate()
                process.join(timeout=10)
                process.close()
            output.close()
            output.join_thread()

    def test_independent_files_commit_with_only_their_own_local_backups(self):
        paths = ('frontend/notes.txt', 'backend/notes.txt')
        targets = [self.create_original(path) for path in paths]
        untouched = self.workspace / 'unrelated.dat'
        untouched.write_bytes(b'untouched synthetic input')
        results = self.run_contenders((paths[0], 'write_file', 'front result'),
                                     (paths[1], 'edit_file', 'back result'))
        self.assertEqual([result['status'] for result in results], ['ok', 'ok'])
        by_run = {result['run_id']: result for result in results}
        self.assertEqual(targets[0].read_bytes(), b'front result')
        self.assertEqual(targets[1].read_bytes(), self.original.replace(b'alpha', b'back result'))
        for index, path in enumerate(paths):
            self.assert_backup(by_run['writer-' + str(index)], path)
        self.assertEqual(untouched.read_bytes(), b'untouched synthetic input')
        backup_files = list((self.data / 'backups').rglob('*'))
        self.assertEqual(len([path for path in backup_files if path.is_file()]), 4)
        self.assertEqual(len(list(self.workspace.rglob('*'))), 5)

    def test_same_old_sha_allows_only_one_write_or_edit_to_commit(self):
        for first_method, second_method in (('write_file', 'write_file'),
                                            ('edit_file', 'edit_file'),
                                            ('write_file', 'edit_file')):
            with self.subTest(first=first_method, second=second_method):
                path = first_method + '-' + second_method + '.txt'
                target = self.create_original(path)
                results = self.run_contenders((path, first_method, 'first result'),
                                             (path, second_method, 'second result'))
                self.assertEqual({result['baseline'] for result in results}, {digest(self.original)})
                successful = [result for result in results if result['status'] == 'ok']
                failed = [result for result in results if result['status'] == 'error']
                self.assertEqual(len(successful), 1, results)
                self.assertEqual(len(failed), 1, results)
                self.assertEqual(failed[0]['code'], 'conflict')
                self.assertEqual(digest(target.read_bytes()), successful[0]['receipt']['sha256'])
                self.assert_backup(successful[0], path)
                metadata = [json.loads(item.read_text(encoding='utf-8'))
                            for item in (self.data / 'backups').rglob('*.json')]
                self.assertEqual(sum(Path(item['original_path']) == target for item in metadata), 1)

    def test_shared_mode_rejects_unversioned_overwrites_before_backup(self):
        target = self.create_original('notes.txt')
        tools = self.make_tools()
        for method, arguments in (
                ('write_file', {'content': 'blind replacement'}),
                ('edit_file', {'old_text': 'alpha', 'new_text': 'blind edit'})):
            with self.subTest(method=method):
                with self.assertRaises(ToolError) as caught:
                    getattr(tools, method)('notes.txt', **arguments)
                self.assertEqual(caught.exception.code, 'version_required')
                self.assertEqual(target.read_bytes(), self.original)
                self.assertFalse((self.data / 'backups').exists())

    def test_shared_mode_create_only_does_not_copy_existing_project_files(self):
        self.create_original('untouched.txt')
        tools = self.make_tools()
        result = tools.write_file('new.txt', 'new content', create_only=True)
        self.assertTrue(result['created'])
        self.assertIsNone(result['backup'])
        self.assertFalse((self.data / 'backups').exists())
        with self.assertRaises(ToolError) as caught:
            tools.write_file('new.txt', 'cannot overwrite', create_only=True)
        self.assertEqual(caught.exception.code, 'exists')
        self.assertEqual((self.workspace / 'new.txt').read_bytes(), b'new content')

    def test_requests_without_shared_mode_keep_legacy_file_tool_behavior(self):
        target = self.create_original('legacy.txt')
        request = dict(self.request)
        request.pop('workspace_mode')
        tools = NativeTools(request)
        self.addCleanup(tools.close)
        tools.edit_file('legacy.txt', 'alpha', 'legacy edit')
        result = tools.write_file('legacy.txt', 'legacy replacement')
        self.assertEqual(target.read_bytes(), b'legacy replacement')
        self.assertEqual(Path(result['backup']).read_bytes(), self.original.replace(b'alpha', b'legacy edit'))


if __name__ == '__main__':
    multiprocessing.freeze_support()
    unittest.main()
