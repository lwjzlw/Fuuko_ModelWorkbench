"""SelectionAI plugin HTTP contract. Isolated data and mocked Windows control only."""
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: F401
import local_settings
import selection_feature as feature
import server
import work_plugins


def reply(enabled=True, running=True):
    data = {'ok': True, 'enabled': enabled, 'running': running}
    return subprocess.CompletedProcess([], 0, json.dumps(data).encode('utf-8') + b'\n')


class SelectionFeatureTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='mw-selection-test-')))
        self.data = root / 'profile'
        self.data.mkdir()
        self.host = root / 'SelectionAI.exe'
        self.host.touch()
        self.enterContext(patch.object(feature, '_WINDOWS', True))
        self.enterContext(patch.object(feature, '_HOST', self.host))
        self.enterContext(patch.object(local_settings, 'data_dir', return_value=self.data))
        self.enterContext(patch.object(local_settings, 'tool_services_dir', return_value=root / 'tools'))
        process = self.enterContext(patch.object(feature, 'subprocess', wraps=subprocess))
        process.DEVNULL, process.PIPE = subprocess.DEVNULL, subprocess.PIPE
        process.TimeoutExpired, process.SubprocessError = subprocess.TimeoutExpired, subprocess.SubprocessError
        process.CREATE_NO_WINDOW = 0x08000000
        self.run = process.run
        self.run.return_value = reply()
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.app = SimpleNamespace(token='test-selection', data_dir=self.data, store=None)
        thread = threading.Thread(target=self.httpd.serve_forever, args=(.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def request(self, body=None, **headers):
        conn = http.client.HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=5)
        try:
            fields = {'X-Workbench-Token': 'test-selection', 'Content-Type': 'application/json', **headers}
            conn.request('GET' if body is None else 'POST', '/api/plugins',
                         None if body is None else json.dumps(body), fields)
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def switch(self, enabled, identity='selection_ai'):
        return self.request({'id': identity, 'enabled': enabled})

    def test_fixed_host_and_query_only_first_two_rows(self):
        self.assertEqual(feature._MW_ROOT, ROOT)
        self.run.return_value = reply(False, True)
        status, result = self.request()
        self.assertEqual(status, 200)
        row = result['plugins'][0]
        self.assertEqual((row['id'], row['name'], row['modes'], row['tools']), ('selection_ai', '划词 AI', [], []))
        self.assertFalse(row['enabled'])
        self.assertTrue(row['running'])
        self.assertIn('仍在运行', row['status'])
        snip = result['plugins'][1]
        self.assertEqual((snip['id'], snip['name'], snip['modes'], snip['tools']), ('snip_ai', '截图 AI', [], []))
        self.assertEqual(snip['description'], '按 Win+Shift+S，在截图栏旁选择 AI 操作后框选。普通截图不弹窗。')
        self.assertEqual([p['id'] for p in result['plugins'] if p.get('category') == 'service'],
                         ['selection_ai', 'snip_ai'])
        self.assertTrue({'selection_ai', 'snip_ai'}.isdisjoint(p['id'] for p in work_plugins.catalog(self.data)['plugins']))
        self.assertCountEqual([c.args[0] for c in self.run.call_args_list],
                              [[str(self.host), '--mw-status'], [str(self.host), '--snip-status']])
        opts = self.run.call_args.kwargs
        self.assertLessEqual(opts['timeout'], 2)
        self.assertEqual(opts['creationflags'], 0x08000000)
        self.assertFalse(opts.get('shell', False))
        self.assertFalse((self.data / 'plugins.json').exists())

    def test_switches_do_not_change_tool_settings(self):
        switches = {'mw': False, 'snip': False}

        def host(args, **kwargs):
            prefix, op = args[1][2:].split('-')
            if op != 'status':
                switches[prefix] = op == 'enable'
            return reply(switches[prefix], any(switches.values()))

        self.run.side_effect = host
        for identity, enabled, expected in [('snip_ai', True, [False, True]), ('selection_ai', True, [True, True]),
                                            ('snip_ai', False, [True, False]), ('selection_ai', False, [False, False])]:
            status, result = self.switch(enabled, identity)
            self.assertEqual(status, 200)
            self.assertEqual([p.get('category') for p in result['plugins'][:2]], ['service', 'service'])
            self.assertEqual([p['enabled'] for p in result['plugins'][:2]], expected)
            self.assertEqual([p['running'] for p in result['plugins'][:2]], [any(expected)] * 2)
        self.assertEqual([c.args[0][1] for c in self.run.call_args_list],
                         ['--snip-enable', '--mw-status', '--mw-enable', '--snip-status',
                          '--snip-disable', '--mw-status', '--mw-disable', '--snip-status'])
        self.assertFalse((self.data / 'plugins.json').exists())

    def test_sibling_still_works_during_timeout(self):
        def host(args, **kwargs):
            if args[1].startswith('--snip-'):
                raise subprocess.TimeoutExpired('private-command', 2)
            return reply(args[1] != '--mw-disable', True)

        self.run.side_effect = host
        for code, result in (self.request(), self.switch(False)):
            self.assertEqual(code, 200)
            first, second = result['plugins'][:2]
            self.assertTrue(first['available'])
            self.assertFalse(second['available'])
            self.assertIn('截图 AI 响应超时', second['status'])
        self.assertEqual(self.switch(True, 'snip_ai')[0], 400)

    def test_queries_do_not_wait_for_each_other(self):
        barrier = threading.Barrier(2, timeout=2)

        def read(args, **kwargs):
            barrier.wait()
            return reply(args[1] == '--snip-status')

        self.run.side_effect = read
        status, data = self.request()
        self.assertEqual(status, 200)
        self.assertEqual([p['enabled'] for p in data['plugins'][:2]], [False, True])

    def test_concurrent_write_rejected_without_waiting(self):
        with feature._LOCK:
            self.assertEqual(self.switch(True, 'snip_ai')[0], 400)
        self.run.assert_not_called()

    def test_other_switches_work_during_feature_failure(self):
        self.run.side_effect = subprocess.TimeoutExpired('private-command', 6)
        status, result = self.request({'id': 'web', 'enabled': False})
        self.assertEqual(status, 200)
        self.assertFalse(result['plugins'][0]['available'])
        self.assertIsNone(result['plugins'][0]['running'])
        self.assertIn('超时', result['plugins'][0]['status'])
        self.assertNotIn('private-command', str(result))
        self.assertFalse(next(p for p in result['plugins'] if p['id'] == 'web')['enabled'])
        self.assertEqual(json.loads((self.data / 'plugins.json').read_text())['enabled'], {'web': False})
        self.assertEqual(self.switch(True)[0], 400)

    def test_malformed_and_unsuccessful_status(self):
        for result in (subprocess.CompletedProcess([], 0, b'invalid-private-data'), reply(1, False),
                       reply(True, None), subprocess.CompletedProcess([], 1, b'{}')):
            with self.subTest(result=result):
                self.run.return_value = result
                status, data = self.request()
                self.assertEqual(status, 200)
                self.assertFalse(data['plugins'][0]['available'])
                self.assertNotIn('invalid-private-data', str(data))
        self.run.return_value = reply(False, False)
        self.assertEqual(self.switch(True)[0], 400)
        message = '请先保存当前工作。'
        self.run.return_value = subprocess.CompletedProcess([], 1, json.dumps(
            {'ok': False, 'error': message}, ensure_ascii=False).encode('utf-8'))
        self.assertEqual(self.switch(False), (400, {'error': message}))

    def test_no_access_from_other_profiles_or_unsupported_systems(self):
        for obj, key, value in ((self.httpd.app, 'data_dir', self.data.parent / 'other'),
                                (feature, '_WINDOWS', False), (feature, '_HOST', self.host.parent / 'missing.exe')):
            with self.subTest(key=key), patch.object(obj, key, value):
                status, data = self.request()
                self.assertEqual(status, 200)
                for identity in ('selection_ai', 'snip_ai'):
                    self.assertNotIn(identity, {row['id'] for row in data['plugins']})
                    self.assertEqual(self.switch(True, identity)[0], 400)
        self.run.assert_not_called()

    def test_rejects_invalid_and_untrusted_requests(self):
        for identity in ('selection_ai', 'snip_ai'):
            for value in [1, 'true', None, '--mw-enable', '--snip-enable', []]:
                self.assertEqual(self.switch(value, identity)[0], 400)
        body = {'id': 'selection_ai', 'enabled': True}
        self.assertEqual(self.request({**body, 'path': 'other.exe'})[0], 400)
        self.assertEqual(self.request(body, **{'X-Workbench-Token': 'invalid'})[0], 401)
        self.assertEqual(self.request(body, Origin='https://example.invalid')[0], 403)
        self.run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
