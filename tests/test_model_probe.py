import json, os, signal, subprocess, sys, tempfile, textwrap, time, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import model_probe


class ModelProbeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='mwb-probe-')
        self.addCleanup(temporary.cleanup)
        self.dir = temporary.name

    def request(self, **extra):
        return {'data_dir': self.dir, 'provider': 'src', 'model': 'claude-opus-5-5', **extra}

    def test_probe_success_reports_reply_latency_and_model(self):
        seen = {}
        def chat(provider, model, messages, system, max_tokens, retry_count):
            seen.update(provider=provider, model=model, messages=messages, max_tokens=max_tokens, retry_count=retry_count)
            return {'text': ' OK \n', 'returned_model': 'claude-opus-5-5-20261001', 'status': 'completed',
                    'stop_reason': 'end_turn', 'usage': {'input_tokens': 9}}
        result = model_probe.probe(self.request(), chat=chat)
        self.assertTrue(result['ok'])
        self.assertEqual(result['reply'], 'OK')
        self.assertEqual(result['returned_model'], 'claude-opus-5-5-20261001')
        self.assertEqual(seen['max_tokens'], model_probe.MAX_TOKENS)
        self.assertEqual(seen['retry_count'], 0)
        self.assertEqual(len(seen['messages']), 1)
        self.assertGreaterEqual(result['latency_ms'], 0)

    def test_incomplete_still_counts_as_connected(self):
        result = model_probe.probe(self.request(), chat=lambda *a, **k: {'text': '', 'status': 'incomplete'})
        self.assertTrue(result['ok']); self.assertEqual(result['status'], 'incomplete')

    def test_rejects_bad_input(self):
        with self.assertRaises(ValueError): model_probe.checked({'provider': 'x'})
        with self.assertRaises(ValueError): model_probe.checked(self.request(extra=1))
        with self.assertRaises(ValueError): model_probe.checked({'data_dir': 'relative', 'provider': 'src', 'model': 'm'})

    def test_clean_error_redacts_secrets(self):
        text = model_probe.clean_error('401 Bearer abcdefSECRET123 key: sk-SYNTHETICABCDEFGH bad')
        self.assertNotIn('abcdefSECRET123', text); self.assertNotIn('SYNTHETICABCDEFGH', text)
        self.assertIn('401', text)

    def test_timeout_for(self):
        self.assertEqual(model_probe.timeout_for({}), model_probe.DEFAULT_TIMEOUT)
        self.assertEqual(model_probe.timeout_for({'timeout_seconds': 30}), 45)
        self.assertEqual(model_probe.timeout_for({'timeout_seconds': 10000}), model_probe.MAX_TIMEOUT)
        self.assertEqual(model_probe.timeout_for({'timeout_seconds': True}), model_probe.DEFAULT_TIMEOUT)

    def test_cli_adapter_probe_variants_keep_reply_and_error_diagnostics(self):
        import providers, cli_registry
        cases = [({'ok': True, 'text': ' OK \n'}, True, 'OK', '', 'completed'),
                 ({'ok': False, 'text': 'CLI stopped: Bearer private-token-value'}, False, '', 'CLI stopped: Bearer ***', 'failed'),
                 ({'ok': False, 'detail': 'Missing session'}, False, '', 'Missing session', 'failed'),
                 ({'ok': True, 'reply': 'Short', 'status': 'incomplete', 'latency_ms': 7}, True, 'Short', '', 'incomplete')]
        for raw, ok, reply, error, status in cases:
            with self.subTest(raw=raw), patch.object(providers, 'configure'), \
                    patch.object(providers, 'get_provider', return_value={'id': 'src', 'protocol': 'cli_codex'}), \
                    patch.object(cli_registry, 'module', return_value=SimpleNamespace(probe=lambda *args: raw)):
                result = model_probe.probe(self.request())
                self.assertEqual((result['ok'], result['reply'], result['error'], result['status']), (ok, reply, error, status))
                self.assertEqual((result['provider'], result['model']), ('src', 'claude-opus-5-5'))
                self.assertGreaterEqual(result['latency_ms'], 0)
                self.assertNotIn('text', result)
                if 'latency_ms' in raw:
                    self.assertEqual(result['latency_ms'], raw['latency_ms'])

    def _script(self, body):
        path = Path(self.dir) / 'fake_probe.py'
        path.write_text(textwrap.dedent(body), encoding='utf-8')
        return path

    def test_run_probe_child_result_and_failure(self):
        ok = self._script('''
            import sys, json
            req = json.loads(sys.stdin.read())
            print(json.dumps({"ok": True, "reply": "OK", "model": req["model"], "latency_ms": 5}))
        ''')
        result = model_probe.run_probe(self.dir, 'src', 'm1', timeout=30, script=ok)
        self.assertTrue(result['ok']); self.assertEqual(result['model'], 'm1')
        bad = self._script('print("not json")')
        result = model_probe.run_probe(self.dir, 'src', 'm1', timeout=30, script=bad)
        self.assertFalse(result['ok']); self.assertEqual(result['error_type'], 'ProbeOutput')

    def test_run_probe_timeout(self):
        slow = self._script('import time; time.sleep(30)')
        result = model_probe.run_probe(self.dir, 'src', 'm1', timeout=1, script=slow)
        self.assertFalse(result['ok']); self.assertEqual(result['error_type'], 'Timeout')

    def test_timeout_stops_cli_child_and_tool_grandchild(self):
        pids = Path(self.dir) / 'descendants.json'
        cli = Path(self.dir) / 'fake_cli.py'
        cli.write_text('import json,os,pathlib,subprocess,sys,time\n'
                       'tool=subprocess.Popen([sys.executable,"-c","import time; time.sleep(30)"])\n'
                       f'pathlib.Path({str(pids)!r}).write_text(json.dumps([os.getpid(),tool.pid]))\n'
                       'time.sleep(30)\n', encoding='utf-8')
        probe = self._script(f'''
            import subprocess,sys,time
            subprocess.Popen([sys.executable,{str(cli)!r}])
            time.sleep(30)
        ''')
        def alive(pid):
            if os.name == 'nt':
                import ctypes
                from ctypes import wintypes
                kernel = ctypes.WinDLL('kernel32', use_last_error=True)
                kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
                kernel.OpenProcess.restype = wintypes.HANDLE
                kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
                kernel.CloseHandle.argtypes = [wintypes.HANDLE]
                handle = kernel.OpenProcess(0x1000, False, pid)
                if not handle:
                    return False
                try:
                    code = wintypes.DWORD()
                    return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
                finally:
                    kernel.CloseHandle(handle)
            # An orphan may briefly remain as a zombie; it cannot perform work.
            stat = Path('/proc') / str(pid) / 'stat'
            if stat.exists() and stat.read_text().rsplit(')', 1)[-1].split()[0] == 'Z':
                return False
            try:
                os.kill(pid, 0)
                return True
            except ProcessLookupError:
                return False
        descendants = []
        try:
            result = model_probe.run_probe(self.dir, 'src', 'm1', timeout=2, script=probe)
            self.assertEqual(result['error_type'], 'Timeout')
            self.assertTrue(pids.exists(), 'Synthetic CLI did not start in time')
            descendants = json.loads(pids.read_text())
            deadline = time.monotonic() + 3
            while any(alive(pid) for pid in descendants) and time.monotonic() < deadline:
                time.sleep(.05)
            self.assertFalse(any(alive(pid) for pid in descendants), 'Timed-out probe left a CLI or tool running')
        finally:
            # If the regression fails, leave no synthetic work behind.
            if not descendants and pids.exists():
                descendants = json.loads(pids.read_text())
            for pid in descendants:
                if alive(pid):
                    if os.name == 'nt':
                        subprocess.run(['taskkill.exe', '/PID', str(pid), '/T', '/F'], timeout=10,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                    else:
                        os.kill(pid, signal.SIGKILL)

    def test_real_child_reports_upstream_error_without_crash(self):
        # Real model_probe.py child against an empty data dir: no such source, so it
        # must come back as a structured failure rather than hang or raise.
        result = model_probe.run_probe(self.dir, 'no_such_source', 'm1', timeout=60)
        self.assertFalse(result['ok']); self.assertTrue(result['error'])

    def test_server_route_registered(self):
        text = (ROOT / 'server.py').read_text(encoding='utf-8')
        self.assertIn("path == '/api/model/test'", text)
        self.assertIn('model_probe.run_probe', text)


if __name__ == '__main__':
    unittest.main()
