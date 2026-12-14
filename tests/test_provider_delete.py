"""Deleting a source: entry and key removed, CLI references and built-ins refused, HTTP guard for running tasks."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers


def api_source(identity, label):
    return {'id': identity, 'label': label, 'protocol': 'anthropic', 'base_url': 'https://synthetic.invalid',
            'model': 'fixture-model', 'auth': {'mode': 'bearer'}}


class DeleteProviderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-provider-delete-')
        self.data = Path(self.temp.name)
        self.patches = [patch.object(providers, '_DATA', self.data),
                        patch.object(providers, '_builtin_cli', return_value=None),
                        patch.object(providers, '_dpapi', side_effect=lambda raw, encrypt=False: raw)]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    def saved_ids(self):
        return [p['id'] for p in json.loads((self.data / 'providers.json').read_text(encoding='utf-8'))['providers']]

    def test_delete_removes_entry_and_key_and_keeps_a_secretless_record(self):
        providers.save_provider(api_source('source_a', 'A'), key='sk-synthetic-key-aaaaaaaa')
        providers.save_provider(api_source('source_b', 'B'), key='sk-synthetic-key-bbbbbbbb')
        self.assertTrue((self.data / 'credentials' / 'source_a.dpapi').is_file())
        result = providers.delete_provider('source_a')
        self.assertEqual(result, {'deleted': 'source_a', 'label': 'A'})
        self.assertEqual(self.saved_ids(), ['source_b'])
        self.assertFalse((self.data / 'credentials' / 'source_a.dpapi').exists())
        self.assertTrue((self.data / 'credentials' / 'source_b.dpapi').is_file())
        removed = (self.data / providers.REMOVED_FILE).read_text(encoding='utf-8')
        self.assertIn('source_a', removed)
        self.assertNotIn('sk-synthetic', removed)
        with self.assertRaises(ValueError):
            providers.get_provider('source_a')
        with self.assertRaises(ValueError):
            providers.delete_provider('source_a')

    def test_source_reused_by_a_cli_source_is_refused(self):
        providers.save_provider(api_source('source_api', 'API'), key='sk-synthetic-key-cccccccc')
        providers.save_provider({'id': 'source_cli', 'label': 'CLI 引用', 'protocol': 'cli_claude',
                                 'base_url': 'https://synthetic.invalid', 'api_source_id': 'source_api'})
        with self.assertRaises(ValueError) as cm:
            providers.delete_provider('source_api')
        self.assertIn('CLI 引用', str(cm.exception))
        self.assertIn('source_api', self.saved_ids())
        providers.delete_provider('source_cli')
        providers.delete_provider('source_api')
        self.assertEqual(self.saved_ids(), [])

    def test_builtin_cli_shells_cannot_be_deleted(self):
        with self.assertRaises(ValueError) as cm:
            providers.delete_provider('codex_cli')
        self.assertIn('内置', str(cm.exception))


class DeleteProviderHttpTests(unittest.TestCase):
    """Real HTTP route on an in-process server with a temp data dir (same setup as test_auxiliary_work)."""
    def setUp(self):
        import http.client, threading
        from http.server import ThreadingHTTPServer
        import server
        self.http_client = http.client
        self.temporary = tempfile.TemporaryDirectory(prefix='provider-delete-http-', dir=Path(__file__).resolve().parent)
        self.addCleanup(self.temporary.cleanup)
        data = Path(self.temporary.name) / 'data'
        data.mkdir()
        (data / 'providers.json').write_text(json.dumps({'schema_version': 1, 'providers': [
            {**api_source('api_keep', 'Keep'), 'auth': {'mode': 'none'}},
            {**api_source('api_drop', 'Drop'), 'auth': {'mode': 'none'}}]}), encoding='utf-8')
        self.app = server.Workbench(data, worker=Path(__file__))
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.daemon_threads = True
        self.httpd.app = self.app
        self.app.httpd = self.httpd
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._close)

    def _close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)

    def request(self, body):
        connection = self.http_client.HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=20)
        try:
            connection.request('POST', '/api/providers/delete', json.dumps(body).encode(),
                               {'Content-Type': 'application/json', 'X-Workbench-Token': self.app.token})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_route_deletes_refuses_running_and_rejects_extra_fields(self):
        self.app.runs['r1'] = {'id': 'r1', 'chat_id': 'c', 'provider': 'api_drop', 'status': 'running'}
        code, data = self.request({'id': 'api_drop'})
        self.assertNotEqual(code, 200, data)
        self.assertIn('运行', json.dumps(data, ensure_ascii=False))
        self.app.runs.clear()
        self.assertNotEqual(self.request({'id': 'api_drop', 'extra': 1})[0], 200)
        code, data = self.request({'id': 'api_drop'})
        self.assertEqual(code, 200, data)
        self.assertEqual(data['deleted'], 'api_drop')
        self.assertEqual([p['id'] for p in data['providers'] if p['id'].startswith('api_')], ['api_keep'])


if __name__ == '__main__':
    unittest.main()
