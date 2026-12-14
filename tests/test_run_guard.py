"""Offline tests for run protection: stay-awake, TCP keepalive, self-interrupt guard, worker self-repair."""
import os, socket, sys, tempfile, threading, unittest
from pathlib import Path
from unittest import mock

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import native_tools
import transport
import worker
import worker_guard
from native_tools import ToolError
from store import Store


class StayAwakeTests(unittest.TestCase):
    @unittest.skipUnless(os.name == 'nt', 'Windows power request')
    def test_power_request_acquire_and_release(self):
        awake = worker.StayAwake()
        self.assertTrue(awake.handle)
        self.assertTrue(awake.acquire())
        self.assertTrue(awake.acquire())  # idempotent
        awake.release()
        self.assertFalse(awake.active)

    def test_ask_user_lets_machine_sleep_while_waiting(self):
        seen = []
        class Fake:
            active = True
            def release(self): self.active = False; seen.append('release')
            def acquire(self): self.active = True; seen.append('acquire')
        class Inbox:
            def wait(self, call_id):
                seen.append('wait:' + str(fake.active))
                return {'id': 'a1', 'kind': 'answer', 'question_id': call_id, 'text': 'yes'}
        fake = Fake()
        with mock.patch.object(worker, 'STAY_AWAKE', fake), mock.patch.object(worker, 'emit'):
            result = worker.ask_user(Inbox(), 'call-1', {'question': 'ok?'})
        self.assertEqual(result['answer'], 'yes')
        self.assertEqual(seen, ['release', 'wait:False', 'acquire'])


class KeepAliveTests(unittest.TestCase):
    def test_enable_keepalive_on_connected_socket(self):
        server = socket.socket(); server.bind(('127.0.0.1', 0)); server.listen(1)
        self.addCleanup(server.close)
        client = socket.create_connection(server.getsockname(), timeout=5)
        self.addCleanup(client.close)
        self.assertTrue(transport.enable_keepalive(client))
        self.assertEqual(client.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE), 1)

    def test_enable_keepalive_never_raises(self):
        class Broken:
            def setsockopt(self, *a): raise OSError('nope')
        self.assertFalse(transport.enable_keepalive(Broken()))

    def test_model_requests_use_keepalive_handler(self):
        item = {'id': 'p', 'protocol': 'chat_completions', 'base_url': 'https://example.invalid', 'auth': {'mode': 'bearer'},
                'user_agent': 'x', 'timeout_seconds': 0}
        with mock.patch.object(transport.urllib.request, 'build_opener') as factory:
            factory.return_value.open.side_effect = OSError('stop')
            with self.assertRaises(transport.MicuError):
                transport._request(item, '/v1/chat/completions', {'a': 1}, key='k')
        self.assertTrue(any(isinstance(arg, transport.KeepAliveHTTPSHandler) for arg in factory.call_args.args))


class ToolGuardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='guard-test-', dir=Path(__file__).parent)
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.project = root / 'project'; self.project.mkdir()
        data = root / 'data'
        project = Store(data).add_project('Test', str(self.project))
        self.tools = native_tools.NativeTools(worker.checked_request({
            'provider': 'fixture', 'model': 'model-a', 'workspace': str(self.project), 'data_dir': str(data),
            'run_id': 'guard-run', 'project_id': project['id'], 'messages': [{'role': 'user', 'content': 'x'}],
            'system': '', 'mode': 'full'}))

    def test_self_interrupting_commands_are_refused(self):
        for script in ('Stop-Process -Name python -Force', 'kill -Name pythonw', 'taskkill /F /IM python.exe',
                       'Get-Process python | Stop-Process', 'gps pythonw* | kill', 'Stop-Computer', 'Restart-Computer -Force',
                       'shutdown /s /t 0', 'shutdown.exe -h', 'rundll32.exe powrprof.dll,SetSuspendState 0,1,0'):
            with self.subTest(script=script), self.assertRaises(ToolError) as caught:
                self.tools.run_command(script)
            self.assertEqual(caught.exception.code, 'self_interrupt')

    def test_ordinary_commands_are_not_flagged(self):
        for script in ('Stop-Process -Id 1234', 'python -m unittest', 'Get-Process python | Select-Object Id',
                       'shutdown /a', 'self.httpd.shutdown()', 'taskkill /PID 1234 /T /F', 'Write-Output kill_tree'):
            with self.subTest(script=script):
                self.assertFalse(any(p.search(script) for p in native_tools.SELF_INTERRUPT_PATTERNS))

    def test_python_writes_report_syntax(self):
        good = self.tools.write_file('ok.py', 'x = 1\n')
        self.assertEqual(good['syntax_check']['ok'], True)
        bad = self.tools.write_file('bad.py', 'def f(:\n    pass\n')
        self.assertEqual(bad['syntax_check']['ok'], False)
        self.assertIn('第 1 行', bad['warning'])
        self.assertTrue((self.project / 'bad.py').exists())  # reported, not blocked
        fixed = self.tools.edit_file('bad.py', 'def f(:', 'def f():')
        self.assertEqual(fixed['syntax_check']['ok'], True)
        self.assertNotIn('syntax_check', self.tools.write_file('notes.txt', 'def f(:'))


class WorkerGuardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='wguard-test-', dir=Path(__file__).parent)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'app'; self.root.mkdir()
        self.data = Path(self.temp.name) / 'data'
        (self.root / 'worker.py').write_text('import helper\nfrom pathlib import Path\n', encoding='utf-8')
        (self.root / 'helper.py').write_text('def lazy():\n    import deep\n', encoding='utf-8')
        (self.root / 'deep.py').write_text('X = 1\n', encoding='utf-8')
        (self.root / 'unrelated.py').write_text('def broken(:\n', encoding='utf-8')
        self.guard = worker_guard.WorkerGuard(self.root, self.data)

    def test_collects_transitive_local_imports_only(self):
        modules, broken = worker_guard.local_modules(self.root)
        self.assertEqual(set(modules), {'worker.py', 'helper.py', 'deep.py'})
        self.assertEqual(broken, [])

    def test_broken_module_is_restored_from_last_good(self):
        modules, notes = self.guard.check()
        self.assertEqual(notes, [])
        self.guard.remember(modules)
        (self.root / 'deep.py').write_text('X = (\n', encoding='utf-8')
        modules, notes = self.guard.check()
        self.assertEqual((self.root / 'deep.py').read_text(encoding='utf-8'), 'X = 1\n')
        self.assertEqual(len(notes), 1)
        self.assertIn('deep.py', notes[0])
        kept = list((self.data / 'backups' / 'worker-broken').iterdir())
        self.assertEqual([p.read_text(encoding='utf-8') for p in kept], ['X = (\n'])

    def test_broken_module_without_snapshot_fails_clearly(self):
        (self.root / 'helper.py').write_text('def lazy(:\n', encoding='utf-8')
        with self.assertRaises(worker_guard.WorkerGuardError) as caught:
            self.guard.check()
        self.assertIn('helper.py', str(caught.exception))
        self.assertTrue(isinstance(caught.exception, ValueError))

    def test_real_worker_modules_parse(self):
        modules, broken = worker_guard.local_modules(APP)
        self.assertEqual(broken, [])
        self.assertIn('transport.py', modules)
        self.assertIn('native_tools.py', modules)


if __name__ == '__main__':
    unittest.main(verbosity=2)
