"""Loopback-only desktop update tests, without credentials or model requests."""
import importlib.util
from importlib.machinery import SourceFileLoader
import io
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import server


class DesktopHandoverTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='mw-desktop-handover-')
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name) / 'data'
        self.data.mkdir()
        loader = SourceFileLoader('desktop_test_launcher', str(ROOT / 'Launch.pyw'))
        self.launcher = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(self.launcher)
        self.launcher.DATA = self.data

    def test_only_current_session_of_this_directory_can_be_resumed(self):
        previous = dict(pid=21, port=3333, token=secrets.token_urlsafe(32))
        (self.data / 'session.json').write_text(json.dumps(previous), encoding='utf-8')

        def read(data):
            return server.read_desktop_handover(self.data, io.BytesIO(json.dumps(data).encode()))

        self.assertTrue(read(previous) == previous)
        for invalid in (None, {}, dict(previous, pid=22), dict(previous, port=3334),
                        dict(previous, token=secrets.token_urlsafe(32))):
            self.assertIsNone(read(invalid))
        (self.data / 'session.json').write_text('invalid', encoding='utf-8')
        self.assertIsNone(read(previous))

    def test_loopback_listener_accepts_two_webview_bursts_without_retry(self):
        # Keep accept paused until two six-connection browser pools have connected.
        # No backend or credentials, and each synthetic byte is sent exactly once.
        from contextlib import ExitStack
        listener, token = server.listen_desktop(0)
        with listener, ExitStack() as clients:
            self.assertEqual(listener.server_address[0], '127.0.0.1')
            self.assertIsNone(token)
            self.assertGreaterEqual(listener.request_queue_size, 12)
            listener.socket.settimeout(3)
            for i in range(12):
                sock = clients.enter_context(socket.create_connection(listener.server_address, timeout=3))
                sock.sendall(bytes([i]))
            received = []
            for _ in range(12):
                sock, _ = listener.get_request()
                with sock:
                    sock.settimeout(3)
                    received.append(sock.recv(1))
            self.assertCountEqual(received, [bytes([i]) for i in range(12)])

    def test_reserved_port_falls_back_to_fresh_origin_and_credentials(self):
        with server.WorkbenchHTTPServer(('127.0.0.1', 0), server.Handler) as holder:
            if os.name == 'nt':
                self.assertTrue(holder.socket.getsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE))
            old = dict(port=holder.server_port, token=secrets.token_urlsafe(32))
            replacement, token = server.listen_desktop(0, old)
            with replacement:
                self.assertNotEqual(replacement.server_port, holder.server_port)
                self.assertIsNone(token)

    def test_launcher_skips_displaced_port_during_startup(self):
        old = dict(pid=77, port=3333, token=secrets.token_urlsafe(32))
        new = dict(pid=78, port=3334, token=secrets.token_urlsafe(32))
        launcher = self.launcher
        with patch.object(launcher.subprocess, 'Popen') as spawn, patch.object(launcher.time, 'sleep'), \
                patch.object(launcher, 'read_session', side_effect=[old, old, new]), \
                patch.object(launcher, 'server_status', return_value={'ok': True}) as ping:
            self.assertIs(launcher.start_server(handover=old), new)
            ping.assert_called_once_with(new)
            self.assertNotIn(old['token'], str(spawn.call_args))
            self.assertEqual(spawn.call_args.kwargs['stdin'], subprocess.PIPE)
            self.assertTrue(json.loads(spawn.return_value.stdin.write.call_args.args[0]) == old)

    def test_run_cursor_and_input_ledger_are_published_after_replay(self):
        app = server.Workbench(self.data, worker=Path(__file__))
        run = {'id': 'test', 'status': 'running', 'replaying': True,
               'events': [{'type': 'tool', 'status': 'waiting', 'call_id': 'old-question'},
                          {'type': 'tool', 'status': 'complete', 'call_id': 'old-question'}],
               'inputs': [dict(id='one', kind='answer', question_id='old-question', text='yes',
                               consumed=True, blocks=['private payload'], state='acknowledged'),
                          dict(id='two', kind='note', consumed=False, text='queued', delivery='queued')]}
        app.runs['test'] = run
        with server.WorkbenchHTTPServer(('127.0.0.1', 0), server.Handler) as httpd:
            httpd.app = app
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                session = {'port': httpd.server_port, 'token': app.token}
                read = self.launcher._call
                with self.assertRaises(HTTPError) as missing:
                    read(session, '/api/run?id=gone')
                with missing.exception as error:
                    self.assertEqual((error.code, json.load(error)['code']), (400, 'run_missing'))
                partial = read(session, '/api/run?id=test&after=1')
                self.assertEqual((partial['replaying'], partial['events'], partial['next']), (True, [], 1))
                app._finish_replay(run)
                data = read(session, '/api/run?id=test&after=0')
                self.assertEqual(data['instance_id'], read(session, '/api/ping')['instance_id'])
                self.assertFalse(data['replaying'])
                self.assertEqual(data['next'], 4)
                entries = data['events'][2:]
                self.assertEqual([(e['type'], e['id'], e['consumed']) for e in entries],
                                 [('input', 'one', True), ('input', 'two', False)])
                self.assertEqual(entries[0]['question_id'], 'old-question')
                self.assertNotIn('blocks', entries[0])
                self.assertNotIn('state', entries[0])
            finally:
                httpd.shutdown()
                thread.join(timeout=3)

    def test_cli_rewinds_during_a_handover_between_polls(self):
        import mw
        client = Mock(reconnects=0)
        watcher = mw.RunWatcher(client, mw.Output(), 'run')
        delta = {'type': 'delta', 'text': 'same'}
        note = {'type': 'input', 'id': 'note', 'kind': 'note', 'text': 'user input'}
        client.get.side_effect = [
            {'instance_id': 'first', 'next': 2, 'events': [delta, note]},
            {'instance_id': 'second', 'next': 3, 'events': [delta]},
            {'instance_id': 'second', 'next': 3, 'events': [delta, dict(note, consumed=True), delta]},
            {'instance_id': 'second', 'next': 3, 'events': []},
        ]
        first = watcher._poll()
        watcher.after = first['next']
        self.assertTrue(all(watcher._fresh(event) for event in first['events']))
        second = watcher._poll()
        watcher.after = second['next']
        self.assertEqual([watcher._fresh(event) for event in second['events']], [False, False, True])
        self.assertEqual(watcher._poll()['events'], [])
        self.assertEqual([call.args[1]['after'] for call in client.get.call_args_list], [0, 2, 0, 3])

    def test_cli_resolves_a_run_settled_just_before_handover(self):
        import mw
        client = Mock(reconnects=0)
        watcher = mw.RunWatcher(client, Mock(), 'run', chat_id='chat')
        watcher.instance_id = 'first'
        client.get.side_effect = [mw.ApiError('missing', 400)]
        client._rejoin.side_effect = lambda: setattr(client, 'reconnects', 1)
        with patch.object(watcher, '_saved_outcome', return_value='complete') as check, \
                patch.object(watcher, '_finish', return_value=0) as finish:
            self.assertEqual(watcher.run(), 0)
            check.assert_called_once()
            finish.assert_called_once_with('complete')

    @unittest.skipUnless(os.name == 'nt', 'Windows desktop launcher')
    def test_direct_autostart_yields_during_the_actual_shutdown_gap(self):
        from concurrent.futures import ThreadPoolExecutor
        import director
        import mw

        launcher = self.launcher
        started = []
        rivals_ready = threading.Event()
        popen = subprocess.Popen

        def track(*args, **kwargs):
            child = popen(*args, **kwargs)
            started.append(child)
            if len(started) == 3:  # original, mw, director
                rivals_ready.set()
            return child

        try:
            with launcher.launcher_lock(), patch.object(subprocess, 'Popen', side_effect=track):
                original = launcher.start_server()
                self.assertIsNotNone(original)
                before = launcher.server_status(original)
                launcher.replace_outdated(original, dict(before, stale=True))
                self.assertEqual(started[0].wait(timeout=5), 0)
                # Force both automatic starters to run inside the actual shutdown gap.
                with patch.object(director, 'DATA_DIR', self.data), ThreadPoolExecutor(max_workers=2) as pool:
                    cli = pool.submit(mw.Client(self.data).connect)
                    orchestration = pool.submit(director.connect)
                    self.assertTrue(rivals_ready.wait(timeout=10))
                    for rival in started[1:]:
                        self.assertEqual(rival.wait(timeout=8), 0)
                    self.assertTrue(launcher.read_session() == original)
                    renewed = launcher.start_server(handover=original)
                    self.assertIsNotNone(renewed)
                    self.assertTrue(renewed['token'] == original['token'])
                    self.assertEqual(renewed['port'], original['port'])
                    current = launcher._call(original, '/api/ping')['instance_id']
                    self.assertNotEqual(current, before['instance_id'])
                    self.assertEqual(cli.result(timeout=10)['instance_id'], current)
                    self.assertEqual(orchestration.result(timeout=10).request('/api/ping')['instance_id'], current)
        finally:
            session = launcher.active_session()
            if session:
                launcher._call(session, '/api/shutdown', {}, timeout=5)
            for child in started:
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.terminate()
                    child.wait(timeout=5)

    @unittest.skipUnless(os.name == 'nt', 'Windows desktop launcher')
    def test_two_launchers_share_one_update_then_cold_start_rotates_credentials(self):
        # Make the first instance stale without touching files used by a real server.
        launcher = self.launcher
        options = dict(cwd=ROOT, stdin=subprocess.DEVNULL, creationflags=launcher.NO_WINDOW)
        first = subprocess.Popen([sys.executable, '-B', '-c',
                                  "import server; server.STARTUP_CODE['server.py']=-1; server.main()",
                                  '--data-dir', str(self.data), '--no-background-memory'], **options)

        def stop():
            session = launcher.active_session()
            if session:
                launcher._call(session, '/api/shutdown', {}, timeout=5)
                self.assertTrue(launcher.wait_exit(session['pid'], 15))

        def launch():
            return subprocess.Popen([sys.executable, '-B', '-c',
                                     "import runpy; runpy.run_path('Launch.pyw')['main']()",
                                     '--serve', '--data-dir', str(self.data)], **options)

        try:
            deadline = time.monotonic() + 15
            while not launcher.active_session() and first.poll() is None and time.monotonic() < deadline:
                time.sleep(.1)
            original = launcher.active_session()
            self.assertIsNotNone(original)
            before = launcher.server_status(original)
            self.assertTrue(before['stale'])
            starters = [launch(), launch()]
            for process in starters:
                self.assertEqual(process.wait(timeout=40), 0)
            self.assertEqual(first.wait(timeout=3), 0)
            replacement = launcher.active_session()
            self.assertNotEqual(original['pid'], replacement['pid'])
            self.assertEqual(original['port'], replacement['port'])
            self.assertTrue(original['token'] == replacement['token'])
            after = launcher._call(original, '/api/ping')  # same request an open page makes
            self.assertFalse(after['stale'])
            self.assertNotEqual(before['instance_id'], after['instance_id'])
            stop()
            self.assertEqual(launch().wait(timeout=30), 0)
            fresh = launcher.active_session()
            self.assertTrue(fresh['token'] != replacement['token'])
        finally:
            stop()
            if first.poll() is None:
                first.terminate()
                first.wait(timeout=5)


if __name__ == '__main__':
    unittest.main()
