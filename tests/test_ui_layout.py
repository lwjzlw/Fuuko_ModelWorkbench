"""Server-side layout preferences (sidebar/dock widths) and the /layout.css first-paint stylesheet."""
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import mw_paths  # noqa: E402,F401  (module folders under src/)
sys.path.insert(0, str(APP / 'vendor'))
import server
import ui_layout


class LayoutTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name)

    def test_defaults_partial_update_and_clamping(self):
        self.assertEqual(ui_layout.load(self.data), ui_layout.DEFAULT)
        saved = ui_layout.save(self.data, {'dock_width': 9999})
        self.assertEqual(saved['dock_width'], ui_layout.LIMITS['dock_width'][1])
        self.assertEqual(saved['sidebar_width'], ui_layout.DEFAULT['sidebar_width'], 'partial update keeps other keys')
        saved = ui_layout.save(self.data, {'sidebar_width': 50, 'sidebar_collapsed': True})
        self.assertEqual((saved['sidebar_width'], saved['dock_width'], saved['sidebar_collapsed']), (200, 1200, True))
        self.assertEqual(ui_layout.load(self.data), saved)

    def test_rejects_bad_values_and_survives_damaged_file(self):
        for bad in ({'sidebar_width': '300'}, {'sidebar_width': 300.5}, {'sidebar_collapsed': 1}, {'theme': 'x'}, []):
            with self.assertRaises(ValueError):
                ui_layout.save(self.data, bad)
        (self.data / ui_layout.FILE_NAME).write_text('{broken', encoding='utf-8')
        self.assertEqual(ui_layout.load(self.data), ui_layout.DEFAULT)

    def test_stylesheet_carries_saved_widths(self):
        ui_layout.save(self.data, {'sidebar_width': 333, 'dock_width': 555})
        self.assertEqual(ui_layout.stylesheet(self.data), ':root{--sidebar-width:333px;--dock-width:555px;--sidebar-view:projects}\n')
        ui_layout.save(self.data, {'sidebar_view': 'recent'})
        self.assertIn('--sidebar-view:recent', ui_layout.stylesheet(self.data))
        with self.assertRaises(ValueError):
            ui_layout.save(self.data, {'sidebar_view': 'grid'})


class LayoutHttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.app = server.Workbench(Path(self.tmp.name) / 'data', worker=Path(__file__)); self.addCleanup(self.app.shutdown)
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.daemon_threads = True; self.httpd.app = self.app; self.app.httpd = self.httpd
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close); self.addCleanup(self.httpd.shutdown)

    def request(self, method, path, body=None, auth=True):
        headers = {'Content-Type': 'application/json'}
        if auth: headers['X-Workbench-Token'] = self.app.token
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=10)
        try:
            connection.request(method, path, json.dumps(body).encode() if body is not None else None, headers)
            response = connection.getresponse()
            return response.status, response.getheader('Content-Type', ''), response.read()
        finally:
            connection.close()

    def test_roundtrip_and_first_paint_stylesheet(self):
        status, _, raw = self.request('POST', '/api/ui-layout', {'sidebar_width': 300, 'dock_width': 640})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)['layout']['dock_width'], 640)
        status, kind, raw = self.request('GET', '/layout.css', auth=False)
        self.assertEqual((status, kind.split(';')[0]), (200, 'text/css'))
        self.assertIn(b'--sidebar-width:300px', raw)
        self.assertIn(b'--dock-width:640px', raw)
        self.assertNotEqual(self.request('GET', '/api/ui-layout', auth=False)[0], 200)

    def test_index_loads_layout_after_other_stylesheets(self):
        html = (APP / 'static' / 'index.html').read_text(encoding='utf-8')
        order = [html.index(name) for name in ('/style.css', '/ui-reset.css', '/shell.css', '/settings.css', '/layout.css')]
        self.assertEqual(order, sorted(order))
        for name in ('/work_map.js', '/shell.js', '/work_map.css', '/shell.css', '/settings.css'):
            status, _, _ = self.request('GET', name, auth=False)
            self.assertEqual(status, 200, name)


if __name__ == '__main__':
    unittest.main()
