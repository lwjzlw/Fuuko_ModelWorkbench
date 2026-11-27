"""Isolated HTTP settings and non-DeepSeek tool visibility; no provider requests."""
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import server
from native_tools import NativeTools, ToolError
import plugin_deepseek_web
from ai_platform.tools.services import ToolServiceStore


KEY = 'SyntheticToolServiceCredential_OnlyForOfflineTests'


class ToolServiceApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='tool-service-http-')
        self.root = Path(self.temp.name)
        self.service_root = self.root / 'isolated-services'
        # Override even an explicit machine-level path, before creating any consumer.
        self.enterContext(patch('local_settings.tool_services_dir', return_value=self.service_root))
        self.enterContext(patch('foreground.raise_later'))
        self.app = server.Workbench(self.root / 'data', worker=Path(__file__))
        self.project = self.app.store.add_project('Offline fixture', str(self.root))
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.daemon_threads = True
        self.httpd.app = self.app
        self.app.httpd = self.httpd
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.runtimes = []
        self.opener = self.enterContext(patch.object(plugin_deepseek_web, '_opener',
            side_effect=AssertionError('External tool request forbidden in HTTP tests')))

    def tearDown(self):
        for runtime in self.runtimes:
            runtime.close()
        self.app.shutdown()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)
        self.temp.cleanup()

    def request(self, method='GET', body=None, *, auth=True):
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=5)
        headers = {'Content-Type': 'application/json'}
        if auth:
            headers['X-Workbench-Token'] = self.app.token
        raw = None if body is None else json.dumps(body)
        try:
            if not auth and method == 'POST':
                # Authentication must reject headers without reading any body.
                connection.putrequest(method, '/api/tool-services')
                for name, value in headers.items():
                    connection.putheader(name, value)
                connection.putheader('Content-Length', len(raw.encode('utf-8')))
                connection.endheaders()
            else:
                connection.request(method, '/api/tool-services', body=raw, headers=headers)
            response = connection.getresponse()
            payload = json.loads(response.read())
            self.assertNotIn(KEY, json.dumps(payload))
            self.assertNotIn('api_key', json.dumps(payload))
            return response.status, payload
        finally:
            connection.close()

    def save(self, revision=0, enabled=True, key=KEY):
        return self.request('POST', {'id': 'deepseek', 'enabled': enabled,
            'api_key': key, 'expected_revision': revision})

    def runtime(self, mode='full'):
        runtime = NativeTools({'data_dir': str(self.app.data_dir),
            'project_id': self.project['id'], 'provider': 'unrelated-openai-fixture',
            'model': 'ordinary-chat-model', 'workspace': str(self.root),
            'run_id': 'fixture-run', 'mode': mode, 'messages': []})
        self.runtimes.append(runtime)
        return runtime

    def test_get_post_only_public_status_and_encrypted_key(self):
        code, before = self.request()
        self.assertEqual(code, 200)
        self.assertEqual(before['revision'], 0)
        self.assertFalse(before['services'][0]['configured'])
        code, saved = self.save()
        self.assertEqual(code, 200)
        self.assertTrue(saved['services'][0]['configured'])
        self.assertTrue(saved['services'][0]['enabled'])
        self.assertEqual(set(saved['services'][0]),
            {'id', 'name', 'enabled', 'configured', 'endpoint', 'status'})
        self.assertEqual(self.request(), (200, saved))
        store = ToolServiceStore(self.service_root)
        snapshot = store.snapshot()
        self.assertEqual(store.get_key(expected=snapshot), KEY)
        for path in self.service_root.rglob('*'):
            if path.is_file():
                self.assertNotIn(KEY.encode(), path.read_bytes())

    def test_missing_auth_rejected_before_read_and_no_files(self):
        self.assertEqual(self.request(auth=False)[0], 401)
        self.assertEqual(self.request('POST', {'expected_revision': 0}, auth=False)[0], 401)
        self.assertFalse(self.service_root.exists())

    def test_revision_conflict_rejected_without_modifying_saved_config(self):
        self.assertEqual(self.save()[0], 200)
        before = (self.service_root / 'services.json').read_bytes()
        code, conflict = self.save(revision=0, enabled=False, key='')
        self.assertEqual(code, 409)
        self.assertIn('刷新', conflict['error'])
        self.assertEqual((self.service_root / 'services.json').read_bytes(), before)
        self.assertEqual(self.request()[1]['revision'], 1)

    def test_non_deepseek_chat_source_gains_tools_and_disable_blocks_existing_runtime(self):
        runtime = self.runtime()
        self.assertNotIn('deepseek_search', set(runtime.toolbox.entries))
        self.assertEqual(self.save()[0], 200)
        # A model turn has a fixed tool list; enabling applies to the next turn.
        self.assertNotIn('deepseek_search', set(runtime.toolbox.entries))
        runtime = self.runtime()
        self.assertTrue({'deepseek_search', 'deepseek_fetch'} <=
            set(runtime.toolbox.entries))
        self.assertEqual(self.save(revision=1, enabled=False, key='')[0], 200)
        self.assertNotIn('deepseek_search', set(self.runtime().toolbox.entries))
        for name, arguments in [('deepseek_search', {'query': 'synthetic'}),
                                 ('deepseek_fetch', {'url': 'https://example.org/'})]:
            with self.assertRaises(ToolError):
                runtime.call(name, arguments)
        self.opener.assert_not_called()
        self.assertTrue(self.request()[1]['services'][0]['configured'])

    def test_saved_service_does_not_expand_chat_or_read_permissions(self):
        self.assertEqual(self.save()[0], 200)
        for mode in ('chat', 'read'):
            runtime = self.runtime(mode)
            self.assertNotIn('deepseek_search', set(runtime.toolbox.entries))
            with self.assertRaises(ToolError):
                runtime.call('deepseek_search', {'query': 'synthetic'})
        self.opener.assert_not_called()


if __name__ == '__main__':
    unittest.main()
