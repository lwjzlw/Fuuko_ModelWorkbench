"""Real host HTTP binding checks with synthetic persisted handoffs; no model call."""
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import memory_settings
import providers
import server


class HandoffHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-handoff-http-')
        root = Path(self.temp.name)
        project = root / 'project'
        project.mkdir()
        data = root / 'data'
        memory_settings.update(data, {'auto_enabled': False, 'semantic_enabled': False})
        self.app = server.Workbench(data)
        providers.save_provider({'id': 'fixture', 'label': 'Synthetic fixture', 'protocol': 'chat_completions',
            'base_url': 'http://127.0.0.1:9', 'model': 'exact-fixture', 'models': ['exact-fixture'],
            'auth': {'mode': 'none'}, 'retry_count': 0})
        project_id = self.app.store.add_project('Synthetic HTTP boundary', project)['id']
        chat_id = self.app.store.create_chat(project_id, 'fixture', 'exact-fixture')['id']
        self.binding = {'chat_id': chat_id, 'provider': 'fixture', 'model': 'exact-fixture'}
        for index in range(4):
            self.app.store.add_message(chat_id, 'user', 'Synthetic human constraint ' + str(index) + ': preserve originals.', 'fixture', 'exact-fixture')
            self.app.store.add_message(chat_id, 'assistant', 'BOUND_HANDOFF_PRIVATE_SENTINEL ' + 'Public progress report. ' * 300, 'fixture', 'exact-fixture')
        self.record = self.app.handoff_store.capture(**self.binding,
            source_fingerprint=self.app._source_fingerprint('fixture', 'exact-fixture'))
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.app = self.app
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.app.handoffs.stop()
        self.app.auto_memory.stop()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)
        self.temp.cleanup()

    def request(self, method, endpoint, fields, *, auth=True):
        headers = {'Content-Type': 'application/json'}
        if auth:
            headers['X-Workbench-Token'] = self.app.token
        path = endpoint + ('?' + urlencode(fields) if method == 'GET' else '')
        body = json.dumps(fields).encode('utf-8') if method == 'POST' else None
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=5)
        try:
            connection.request(method, path, body, headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_get_item_requires_complete_binding_and_exact_matching_scope(self):
        own = {**self.binding, 'id': self.record['id']}
        code, data = self.request('GET', '/api/handoff/item', own)
        self.assertEqual(code, 200)
        self.assertEqual(data['item']['id'], self.record['id'])
        for key in self.binding:
            invalid = {name: value for name, value in own.items() if name != key}
            with self.subTest(missing=key):
                code, data = self.request('GET', '/api/handoff/item', invalid)
                self.assertEqual(code, 400, data)
                self.assertNotIn('BOUND_HANDOFF_PRIVATE_SENTINEL', json.dumps(data))
        for key, value in (('chat_id', 'f' * 32), ('provider', 'other-source'), ('model', 'other-model')):
            with self.subTest(wrong=key):
                code, data = self.request('GET', '/api/handoff/item', {**own, key: value})
                self.assertEqual(code, 400, data)
                self.assertNotIn('BOUND_HANDOFF_PRIVATE_SENTINEL', json.dumps(data))
        self.assertEqual(self.request('GET', '/api/handoff/item', own, auth=False)[0], 401)

    def test_list_rejects_missing_binding_and_does_not_mix_exact_models(self):
        self.assertEqual(self.request('GET', '/api/handoff', self.binding)[0], 200)
        for key in self.binding:
            invalid = {name: value for name, value in self.binding.items() if name != key}
            with self.subTest(missing=key):
                code, data = self.request('GET', '/api/handoff', invalid)
                self.assertEqual(code, 400, data)
                self.assertNotIn(self.record['id'], json.dumps(data))
        code, data = self.request('GET', '/api/handoff', {**self.binding, 'model': 'other-model'})
        self.assertEqual(code, 200, data)
        self.assertEqual(data, {'items': [], 'jobs': [],
            'settings': {'auto_enabled': True, 'threshold_ratio': 0.85}})

    def test_mutations_reject_incomplete_or_wrong_binding_without_changing_candidate(self):
        own = {**self.binding, 'id': self.record['id']}
        for endpoint in ('/api/handoff/reject', '/api/handoff/revoke', '/api/handoff/install'):
            for fields in ({'id': self.record['id']}, {**own, 'model': 'other-model'}):
                with self.subTest(endpoint=endpoint, fields=fields):
                    code, data = self.request('POST', endpoint, fields)
                    self.assertEqual(code, 400, data)
                    self.assertEqual(self.app.handoff_store.get(self.record['id'])['state'], 'pending')
        code, data = self.request('POST', '/api/handoff/reject', own)
        self.assertEqual(code, 200, data)
        self.assertEqual(data['item']['state'], 'rejected')


if __name__ == '__main__':
    unittest.main()
