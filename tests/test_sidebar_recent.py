"""Global recent view: isolated SQLite and authenticated HTTP only."""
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


class RecentSidebarTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mw-recent-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.store = Store(root / 'data')
        self.projects = []
        for name in ('Alpha', 'Beta', 'Archived'):
            path = root / name
            path.mkdir()
            self.projects.append(self.store.add_project(name, path))
        self.chats = [self.store.create_chat(self.projects[i % 2]['id'], 'fixture', 'offline', 'Chat '+str(i)) for i in range(13)]
        with self.store._connection() as db:
            for i, chat in enumerate(self.chats):
                db.execute('UPDATE chats SET updated_at=? WHERE id=?', ('2026-11-09T00:00:%02dZ' % i, chat['id']))
            db.execute('UPDATE projects SET archived=1 WHERE id=?', (self.projects[2]['id'],))
        self.store.create_chat(self.projects[0]['id'], 'fixture', 'offline', 'Hidden child', origin='delegation')
        self.store.create_chat(self.projects[2]['id'], 'fixture', 'offline', 'Hidden project')
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.app = SimpleNamespace(token='synthetic-recent-token', store=self.store)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(3)

    def get(self, query='', auth=True):
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=5)
        try:
            headers = {'X-Workbench-Token': 'synthetic-recent-token'} if auth else {}
            connection.request('GET', '/api/chats/recent'+query, headers=headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_global_order_pagination_and_read_only(self):
        before = self.store.get_chat(self.chats[0]['id'])['updated_at']
        code, first = self.get('?limit=10')
        self.assertEqual(code, 200, first)
        self.assertEqual([c['id'] for c in first['chats']], [c['id'] for c in reversed(self.chats[3:])])
        self.assertEqual({c['project_name'] for c in first['chats']}, {'Alpha', 'Beta'})
        self.assertEqual(first['next_offset'], 10)
        code, second = self.get('?limit=10&offset=10')
        self.assertEqual(code, 200)
        self.assertEqual([c['id'] for c in second['chats']], [c['id'] for c in reversed(self.chats[:3])])
        self.assertIsNone(second['next_offset'])
        self.assertEqual(before, self.store.get_chat(self.chats[0]['id'])['updated_at'])

    def test_search_archived_and_restore(self):
        with self.store._connection() as db:
            db.execute('UPDATE chats SET archived=1 WHERE id=?', (self.chats[12]['id'],))
        self.assertNotIn(self.chats[12]['id'], [c['id'] for c in self.get()[1]['chats']])
        code, data = self.get('?archived=true&q=Chat%2012')
        self.assertEqual(code, 200, data)
        self.assertEqual([c['id'] for c in data['chats']], [self.chats[12]['id']])
        code, data = self.get('?q=Beta')
        self.assertEqual(code, 200)
        self.assertTrue(data['chats'])
        self.assertTrue(all(c['project_id'] == self.projects[1]['id'] for c in data['chats']))
        with self.store._connection() as db:
            db.execute('UPDATE chats SET archived=0 WHERE id=?', (self.chats[12]['id'],))
        self.assertEqual(self.get()[1]['chats'][0]['id'], self.chats[12]['id'])

    def test_validation_and_authentication(self):
        self.assertEqual(self.get(auth=False)[0], 401)
        for query in ('?limit=0', '?limit=101', '?limit=no', '?offset=-1', '?offset=1000001', '?archived=yes', '?q='+'a'*201):
            with self.subTest(query=query):
                self.assertEqual(self.get(query)[0], 400)


if __name__ == '__main__':
    unittest.main()
