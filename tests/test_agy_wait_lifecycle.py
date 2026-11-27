"""Synthetic process waits and terminal history; no agy/model/Word launch."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import cli_agy
from store import Store, terminal_tools


class AgyWaitTests(unittest.TestCase):
    def test_background_wait_is_visible_before_process_exits_and_does_not_leak_stderr(self):
        with tempfile.TemporaryDirectory(prefix='agy-wait-') as tmp:
            root = Path(tmp)
            acknowledgement = root / 'seen'
            script = root / 'fake.py'
            script.write_text("""import pathlib,sys,time
print('secret-do-not-echo root agent idle; waiting for 1 background task(s) to finish', file=sys.stderr, flush=True)
until=time.monotonic()+2
while not pathlib.Path(sys.argv[1]).exists() and time.monotonic()<until: time.sleep(.01)
sys.exit(0 if pathlib.Path(sys.argv[1]).exists() else 3)
""", encoding='utf-8')
            events = []
            def emit(kind, **data):
                events.append({'type': kind, **data})
                if kind == 'status' and '后台任务' in data.get('text', ''):
                    acknowledgement.write_text('seen', encoding='utf-8')
            result = cli_agy._execute([sys.executable, '-u', str(script), str(acknowledgement)], tmp,
                                      cli_agy._Mapper(emit))
            self.assertEqual(result[0], 0)
            self.assertEqual(len(events), 1)
            self.assertIn('1 个后台任务', events[0]['text'])
            self.assertNotIn('secret-do-not-echo', json.dumps(events))

    def test_explicit_timeout_enforced_when_cli_never_returns(self):
        with tempfile.TemporaryDirectory(prefix='agy-timeout-') as tmp:
            script = Path(tmp) / 'fake.py'
            script.write_text("import json,time\nprint(json.dumps({'event':'step_update','step_update':{'step_type':'agent_response','text_delta':'partial'}}),flush=True)\ntime.sleep(20)\n", encoding='utf-8')
            events = []
            mapper = cli_agy._Mapper(lambda kind, **data: events.append({'type': kind, **data}))
            started = time.monotonic()
            with patch.object(cli_agy, 'TIMEOUT_EXIT_GRACE', 0):
                result = cli_agy._execute([sys.executable, '-u', str(script)], tmp, mapper, timeout_seconds=.2)
            self.assertEqual(result[0], 124)
            self.assertIn('用户设置', result[1])
            self.assertLess(time.monotonic() - started, 4)
            self.assertEqual(mapper.text, ['partial'])
            self.assertFalse(any(e['type'] == 'result' for e in events))

    def test_background_count_decrease_is_not_hidden(self):
        with tempfile.TemporaryDirectory(prefix='agy-wait-count-') as tmp:
            events = []
            script = "import sys\nfor count in (1,1,2,1): print(f'root agent idle; waiting for {count} background task(s) to finish',file=sys.stderr,flush=True)"
            result = cli_agy._execute([sys.executable, '-c', script], tmp,
                cli_agy._Mapper(lambda kind, **data: events.append({'type': kind, **data})))
            self.assertEqual(result[0], 0)
            self.assertEqual(len(events), 3)
            self.assertTrue(all(f'{n} 个后台任务' in e['text'] for n, e in zip((1,2,1), events)))

    def test_zero_timeout_does_not_add_a_limit(self):
        with tempfile.TemporaryDirectory(prefix='agy-no-limit-') as tmp:
            mapper = cli_agy._Mapper(lambda *a, **kw: None)
            with patch.object(cli_agy, 'TIMEOUT_EXIT_GRACE', 0):
                code, _ = cli_agy._execute([sys.executable, '-c', 'import time; time.sleep(.2)'], tmp, mapper)
            self.assertEqual(code, 0)

    @unittest.skipUnless(os.name == 'nt', 'Production process tree ownership uses Windows taskkill.')
    def test_explicit_timeout_stops_owned_child_but_not_unrelated_process(self):
        import ctypes
        from ctypes import wintypes
        api = ctypes.WinDLL('kernel32', use_last_error=True)
        api.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        api.OpenProcess.restype = wintypes.HANDLE
        api.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        api.CloseHandle.argtypes = (wintypes.HANDLE,)
        def alive(pid):
            handle = api.OpenProcess(0x1000, False, pid)
            if not handle:
                return False
            try:
                code = wintypes.DWORD()
                return bool(api.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
            finally:
                api.CloseHandle(handle)
        kwargs = {'stdin': subprocess.DEVNULL, 'stdout': subprocess.DEVNULL, 'stderr': subprocess.DEVNULL,
                  'creationflags': subprocess.CREATE_NO_WINDOW}
        unrelated = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'], **kwargs)
        try:
            with tempfile.TemporaryDirectory(prefix='agy-tree-') as tmp:
                script = Path(tmp) / 'parent.py'
                pid_file = Path(tmp) / 'child.pid'
                script.write_text("import subprocess,sys,pathlib,time\nchild=subprocess.Popen([sys.executable,'-c','import time; time.sleep(20)'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)\npathlib.Path(sys.argv[1]).write_text(str(child.pid))\ntime.sleep(20)\n", encoding='utf-8')
                with patch.object(cli_agy, 'TIMEOUT_EXIT_GRACE', 0):
                    result = cli_agy._execute([sys.executable, '-u', str(script), str(pid_file)], tmp,
                                              cli_agy._Mapper(lambda *a, **kw: None), timeout_seconds=.5)
                self.assertEqual(result[0], 124)
                self.assertFalse(alive(int(pid_file.read_text())))
                self.assertIsNone(unrelated.poll())
        finally:
            unrelated.terminate()
            unrelated.wait(timeout=3)


class TerminalToolTests(unittest.TestCase):
    def test_terminal_projection_keeps_receipts_and_original_input(self):
        rows = [{'name': 'pending', 'arguments': {}, 'status': 'running'},
                {'name': 'done', 'arguments': {}, 'status': 'complete', 'result': {'ok': True}},
                {'name': 'failed', 'arguments': {}, 'status': 'error', 'result': {'ok': False}},
                {'name': 'partial', 'arguments': {}, 'status': 'waiting', 'result': {'partial': 'evidence'}}]
        before = copy.deepcopy(rows)
        for status in ('complete', 'cancelled', 'error'):
            result = terminal_tools(rows, status)
            self.assertEqual(result[0]['status'], 'interrupted')
            self.assertEqual(result[0]['result']['error']['code'], 'tool_result_unknown')
            self.assertEqual(result[1:3], rows[1:3])
            self.assertEqual(result[3]['result'], rows[3]['result'])
        self.assertEqual(rows, before)
        self.assertIs(terminal_tools(rows, 'pending'), rows)

    def test_old_terminal_history_is_read_without_rewriting_ledger(self):
        with tempfile.TemporaryDirectory(prefix='agy-ledger-') as tmp:
            store = Store(tmp)
            project = store.add_project('synthetic', tmp)
            chat = store.create_chat(project['id'], 'agy_cli', 'synthetic')
            message = store.add_message(chat['id'], 'assistant', 'stopped', 'agy_cli', 'synthetic', status='cancelled')
            rows = [{'name': 'agy·run_command', 'arguments': {}, 'call_id': 'one', 'status': 'running'}]
            store.save_tools(message['id'], rows)
            with store._connection() as db:
                before = db.execute('SELECT payload FROM message_tools WHERE message_id=?', (message['id'],)).fetchone()[0]
            self.assertEqual(store.get_chat(chat['id'])['messages'][0]['tools'][0]['status'], 'interrupted')
            with store._connection() as db:
                after = db.execute('SELECT payload FROM message_tools WHERE message_id=?', (message['id'],)).fetchone()[0]
            self.assertEqual(before, after)
            self.assertEqual(json.loads(after), rows)


if __name__ == '__main__':
    unittest.main()
