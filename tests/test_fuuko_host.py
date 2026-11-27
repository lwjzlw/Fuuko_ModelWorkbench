"""风子工作台 (Fuuko) host protocol: runtime file, /t/<token>/ entry, wbkit health/shutdown, framing, manifest.

The end-to-end case drives the real Fuuko registry/control modules when Fuuko sits next to this project
(../Fuuko); it starts the launcher with a temporary data directory, never the user's.
"""
import http.client
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

APP = Path(__file__).resolve().parents[1]
FUUKO = APP.parent / 'Fuuko'
sys.path.insert(0, str(APP))
import mw_paths  # noqa: E402,F401  (module folders under src/)
sys.path.insert(0, str(APP / 'vendor'))
import server


class FuukoProtocolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.app = server.Workbench(Path(self.tmp.name) / 'data', worker=Path(__file__))
        self.addCleanup(self.app.shutdown)
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.daemon_threads = True; self.httpd.app = self.app; self.app.httpd = self.httpd
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.port = self.httpd.server_port
        self.base = '/t/' + self.app.token + '/'

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        try:
            payload = json.dumps(body).encode() if body is not None else None
            connection.request(method, path, payload, {'Content-Type': 'application/json', **(headers or {})})
            response = connection.getresponse()
            data = response.read()
            return response.status, dict(response.getheaders()), data
        finally:
            connection.close()

    def test_runtime_file_written_and_removed(self):
        runtime = Path(self.tmp.name) / 'fuuko' / 'runtime.json'
        self.app.attach_runtime_file(str(runtime))
        record = json.loads(runtime.read_text(encoding='utf-8'))
        self.assertEqual((record['app'], record['pid']), ('model', os.getpid()))
        self.assertEqual(record['url'], 'http://127.0.0.1:%d/t/%s/' % (self.port, self.app.token))
        self.assertGreaterEqual(len(record['control']), 20)
        self.app.remove_runtime_files()
        self.assertFalse(runtime.exists())

    def test_runtime_file_never_overwrites_another_program(self):
        foreign = Path(self.tmp.name) / 'other.json'
        foreign.write_text(json.dumps({'app': 'someone-else'}), encoding='utf-8')
        with self.assertRaises(ValueError):
            self.app.attach_runtime_file(str(foreign))
        with self.assertRaises(ValueError):
            self.app.attach_runtime_file('relative/runtime.json')
        self.assertEqual(json.loads(foreign.read_text(encoding='utf-8'))['app'], 'someone-else')

    def test_tokened_entry_serves_the_page_and_allows_hub_framing(self):
        status, headers, body = self.request('GET', self.base)
        self.assertEqual(status, 200)
        self.assertIn(b'<html', body.lower())
        self.assertIn("frame-ancestors 'self' http://127.0.0.1:17800", headers['Content-Security-Policy'])
        self.assertEqual(self.request('GET', '/t/' + 'x' * 43 + '/')[0], 404)
        status, _, body = self.request('GET', self.base + 'api/health')
        self.assertEqual((status, json.loads(body)['app'], json.loads(body)['pid']), (200, 'model', os.getpid()))
        self.assertEqual(self.request('GET', self.base, headers={'Host': 'evil.example:%d' % self.port})[0], 403)

    def test_wbkit_shutdown_rules(self):
        control = {'X-WB-Control': self.app.control}
        self.assertEqual(self.request('POST', self.base + 'api/shutdown', {'force': False})[0], 403)
        self.assertEqual(self.request('POST', self.base + 'api/shutdown', {}, {**control, 'Origin': 'http://127.0.0.1:17800'})[0], 403)
        with mock.patch.object(self.app, 'busy', return_value=True):
            status, _, body = self.request('POST', self.base + 'api/shutdown', {'force': True}, control)
        self.assertEqual(status, 409)
        self.assertTrue(json.loads(body)['busy'])
        with mock.patch.object(self.app, 'shutdown') as stop:
            status, _, body = self.request('POST', self.base + 'api/shutdown', {'force': False}, control)
        self.assertEqual((status, json.loads(body)['app']), (200, 'model'))
        stop.assert_called_once()

    def test_runtime_file_api_requires_the_session_token(self):
        runtime = str(Path(self.tmp.name) / 'later' / 'runtime.json')
        self.assertEqual(self.request('POST', '/api/runtime-file', {'path': runtime})[0], 401)
        status, _, _ = self.request('POST', '/api/runtime-file', {'path': runtime}, {'X-Workbench-Token': self.app.token})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(Path(runtime).read_text(encoding='utf-8'))['pid'], os.getpid())


@unittest.skipUnless((FUUKO / 'registry.py').is_file() and (FUUKO / 'control.py').is_file(), '风子工作台不在同级目录')
class FuukoEndToEndTests(unittest.TestCase):
    """Fuuko's own manifest validation, launch, status, URL and wbkit stop against the real launcher."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        sys.path.insert(0, str(FUUKO))
        self.addCleanup(lambda: sys.path.remove(str(FUUKO)) if str(FUUKO) in sys.path else None)
        import registry
        import control
        self.registry, self.control = registry, control

    def test_manifest_open_and_stop(self):
        raw = json.loads((APP / 'workbench.json').read_text(encoding='utf-8'))
        fuuko_data = Path(self.tmp.name) / 'fuuko-data'
        app = self.registry.validate(raw, APP / 'workbench.json', data_dir=fuuko_data)
        self.assertEqual(app['open'][0], 'tab')
        self.assertEqual(app['stop']['type'], 'wbkit')
        # Isolate the workbench data (the user's local_settings.json may point at real history).
        workbench_data = Path(self.tmp.name) / 'workbench-data'
        app['launch']['command'] = list(app['launch']['command']) + ['--data-dir', str(workbench_data)]
        self.registry.launch(app)
        status = self.registry.wait_ready(app, timeout=60)
        try:
            self.assertTrue(status['running'], status)
            url = self.registry.resolve_url(app)
            self.assertRegex(url, r'^http://127\.0\.0\.1:\d+/t/[A-Za-z0-9_-]{20,}/$')
            connection = http.client.HTTPConnection('127.0.0.1', int(url.split(':')[2].split('/')[0]), timeout=10)
            connection.request('GET', '/' + url.split('/', 3)[3])
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertIn('frame-ancestors', response.getheader('Content-Security-Policy'))
            response.read(); connection.close()
        finally:
            result = self.control.stop(app)
        self.assertTrue(result['stopped'], result)
        self.assertFalse((fuuko_data / 'runtime.json').exists(), 'runtime file removed on exit')
        self.assertTrue((workbench_data / 'session.json').exists())


if __name__ == '__main__':
    unittest.main()
