"""Sidebar "running" group: /api/runs/active over isolated SQLite and authenticated HTTP."""
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
import server
from store import Store


class ActiveRunsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mw-active-runs-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.store = Store(root / 'data')
        (root / 'p').mkdir()
        project = self.store.add_project('Alpha', root / 'p')
        self.running = self.store.create_chat(project['id'], 'fixture', 'offline', 'Running chat')
        self.waiting = self.store.create_chat(project['id'], 'fixture', 'offline', 'Waiting chat')
        self.done = self.store.create_chat(project['id'], 'fixture', 'offline', 'Finished chat')
        self.child = self.store.create_chat(project['id'], 'fixture', 'offline', 'Child', origin='delegation')
        runs = {
            'r1': {'id': 'r1', 'chat_id': self.running['id'], 'status': 'running', 'waiting': None},
            'r2': {'id': 'r2', 'chat_id': self.waiting['id'], 'status': 'running', 'waiting': 'call-1'},
            'r3': {'id': 'r3', 'chat_id': self.done['id'], 'status': 'complete', 'waiting': None},
            'r4': {'id': 'r4', 'chat_id': self.child['id'], 'status': 'running', 'waiting': None},
            'r5': {'id': 'r5', 'chat_id': 'missing-chat', 'status': 'running'},
        }
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.app = SimpleNamespace(token='synthetic-active-token', store=self.store, runs=runs, lock=threading.Lock())
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(3)

    def get(self, path, auth=True):
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=5)
        try:
            headers = {'X-Workbench-Token': 'synthetic-active-token'} if auth else {}
            connection.request('GET', path, headers=headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_lists_only_live_human_runs_with_titles(self):
        code, data = self.get('/api/runs/active')
        self.assertEqual(code, 200, data)
        rows = {r['id']: r for r in data['runs']}
        self.assertEqual(set(rows), {self.running['id'], self.waiting['id']})
        self.assertEqual(rows[self.running['id']]['title'], 'Running chat')
        self.assertEqual(rows[self.running['id']]['project_name'], 'Alpha')
        self.assertEqual(rows[self.running['id']]['run_id'], 'r1')
        self.assertFalse(rows[self.running['id']]['waiting'])
        self.assertTrue(rows[self.waiting['id']]['waiting'])
        self.assertNotIn('messages', rows[self.running['id']])

    def test_requires_token(self):
        code, _ = self.get('/api/runs/active', auth=False)
        self.assertNotEqual(code, 200)

    def test_chat_headers_is_bounded_and_skips_unknown(self):
        self.assertEqual(self.store.chat_headers([]), [])
        rows = self.store.chat_headers([self.running['id'], self.running['id'], 'nope', None, self.child['id']])
        self.assertEqual([r['id'] for r in rows], [self.running['id']])


if __name__ == '__main__':
    unittest.main()
