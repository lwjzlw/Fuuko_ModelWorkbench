"""Settings API integration; synthetic accounts/process state, no model requests."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import uuid

import test_mobile_remote as remote
from mobile_remote.gateway import Gateway, RemoteError
from mobile_remote.status import process_alive


class SettingsClient(remote.FakeClient):
    def __init__(self):
        super().__init__()
        self.ping = {'ok': True, 'version': '0.6.38', 'pid': os.getpid(), 'busy': False, 'stale': False}
        self.accounts = {'accounts': [{'ids': ['source', 'alias'], 'probe_ids': ['source'], 'members': [
            {'id': 'source', 'label': '账户', 'secret': 'hidden'}], 'adapter': 'balance', 'host': 'example.org',
            'account_key': 'hidden', 'stale': True,
            'result': {'status': 'ok', 'balance': {'amount': 12.4, 'unit': 'USD'}, 'checked_at': '2026-11-16T01:00:00Z',
                       'endpoint': 'https://example.org/private', 'account_key': 'hidden'}}], 'updated_at': '2026-11-16T01:00:00Z'}
        self.active = False

    def get(self, path, query=None):
        self.reads.append((path, query))
        if path == '/api/quota':
            return self.accounts
        if path == '/api/runs/active':
            return {'runs': [{'id': 'chat', 'run_id': 'running', 'title': '测试任务', 'waiting': False}]} if self.active else {'runs': []}
        if path == '/api/chat':
            return {'chat': {'id': 'chat'}, 'active_run_id': 'running' if self.active else None}
        if path == '/api/chats':
            return {'chats': [{'id': 'normal', 'archived': 0}, {'id': 'archived', 'archived': 1}]}
        return super().get(path, query)

    def post(self, path, body):
        if path == '/api/quota':
            self.calls.append((path, body))
            return self.accounts
        return super().post(path, body)


class SettingsBoundaryTests(remote.HttpHelper, unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-settings-')
        self.root = Path(self.temp.name)
        self.client = SettingsClient()
        self.gateway = Gateway(self.root / 'data', self.root / 'remote', client_factory=lambda: self.client,
                               status_client_factory=lambda: self.client)
        self.start_remote()

    def tearDown(self):
        self.stop_remote()
        self.temp.cleanup()

    def test_all_settings_require_auth_and_forbid_process_control(self):
        for path in ('/api/remote/status', '/api/quota'):
            self.assertEqual(self.request(path=path, auth=False)[0], 401)
        for path in ('/api/process/kill', '/api/shutdown', '/api/remote/restart'):
            self.assertEqual(self.request('POST', path, {})[0], 404)

    def test_quota_reads_cache_and_explicit_refresh_only(self):
        status, _, data = self.request(path='/api/quota')
        self.assertEqual(status, 200)
        self.assertEqual(self.client.calls, [])
        self.assertEqual(data['accounts'][0]['probe_ids'], ['source'])
        self.assertTrue(data['accounts'][0]['stale'])
        self.assertNotIn('hidden', json.dumps(data))
        self.assertNotIn('endpoint', data['accounts'][0]['result'])
        self.assertEqual(self.request('POST', '/api/quota', {'action': 'refresh', 'ids': ['source']})[0], 200)
        self.assertEqual(self.client.calls, [('/api/quota', {'action': 'refresh', 'ids': ['source']})])

    def test_quota_rejects_unbounded_or_wrong_parameters(self):
        for body in ({'action': 'delete'}, {'action': 'refresh', 'ids': []}, {'action': 'refresh', 'ids': 'source'},
                     {'action': 'refresh', 'ids': [False]}, {'action': 'refresh', 'ids': ['a'] * 65},
                     {'action': 'refresh', 'url': 'http://elsewhere'}):
            self.assertEqual(self.request('POST', '/api/quota', body)[0], 400)
        self.assertEqual(self.client.calls, [])

    def test_slow_quota_query_does_not_block_chat_or_other_cards(self):
        entered, release = threading.Event(), threading.Event()
        original = self.client.post
        def blocking(path, body):
            if path == '/api/quota' and body.get('ids') == ['slow']:
                entered.set(); release.wait(5)
            return original(path, body)
        self.client.post = blocking
        with ThreadPoolExecutor(2) as executor:
            quota = executor.submit(self.gateway.mutate, '/api/quota', {'action': 'refresh', 'ids': ['slow']}, uuid.uuid4().hex)
            self.assertTrue(entered.wait(2))
            try:
                chat = executor.submit(self.gateway.mutate, '/api/send', {'chat_id': 'c', 'text': 'hello'}, uuid.uuid4().hex)
                self.assertEqual(chat.result(timeout=2)[0], 200)
                # Another card refreshes alongside the slow one instead of being told "busy".
                other = self.gateway.mutate('/api/quota', {'action': 'refresh', 'ids': ['source']}, uuid.uuid4().hex)[1]
                self.assertFalse(other.get('busy'))
            finally:
                release.set()
            self.assertEqual(quota.result(timeout=2)[0], 200)
        self.assertEqual([c[1]['ids'] for c in self.client.calls if c[0] == '/api/quota'], [['source'], ['slow']])

    def test_parallel_quota_refreshes_are_capped(self):
        from mobile_remote import gateway as module
        entered, release = threading.Semaphore(0), threading.Event()
        original = self.client.post
        def blocking(path, body):
            if path == '/api/quota':
                entered.release(); release.wait(5)
            return original(path, body)
        self.client.post = blocking
        with ThreadPoolExecutor(module.QUOTA_PARALLEL) as executor:
            futures = [executor.submit(self.gateway.mutate, '/api/quota', {'action': 'refresh', 'ids': ['s%d' % i]}, uuid.uuid4().hex)
                       for i in range(module.QUOTA_PARALLEL)]
            try:
                for _ in futures:
                    self.assertTrue(entered.acquire(timeout=2))
                over = self.gateway.mutate('/api/quota', {'action': 'refresh', 'ids': ['extra']}, uuid.uuid4().hex)[1]
                self.assertTrue(over['busy'] and over['limited'])
            finally:
                release.set()
            for future in futures:
                self.assertEqual(future.result(timeout=2)[0], 200)
        self.assertEqual(len([c for c in self.client.calls if c[0] == '/api/quota']), module.QUOTA_PARALLEL)

    def test_quota_collapse_is_forwarded_and_validated(self):
        def post(path, body):
            self.client.calls.append((path, body))
            return {'collapsed': [body['key']] if body.get('collapsed') else [], 'secret': 'hidden'}
        self.client.post = post
        status, _, data = self.request('POST', '/api/quota', {'action': 'collapse', 'key': 'host|example.org', 'collapsed': True})
        self.assertEqual((status, data), (200, {'collapsed': ['host|example.org']}))
        for body in ({'action': 'collapse', 'key': 'host|example.org', 'collapsed': 'yes'},
                     {'action': 'collapse', 'key': 'other|x', 'collapsed': True},
                     {'action': 'collapse', 'key': 'host', 'collapsed': True},
                     {'action': 'collapse', 'key': 'host|' + 'x' * 400, 'collapsed': True},
                     {'action': 'collapse', 'key': 'host|a\nb', 'collapsed': True},
                     {'action': 'collapse', 'key': 'host|a', 'collapsed': True, 'ids': ['a']},
                     {'action': 'refresh', 'key': 'host|a'}):
            self.assertEqual(self.request('POST', '/api/quota', body)[0], 400, body)
        self.assertEqual(len(self.client.calls), 1)

    def test_quota_snapshot_keeps_revision_refreshing_and_folds(self):
        self.client.accounts = {**self.client.accounts, 'revision': 7, 'refreshing': ['source', 3],
                                'collapsed': ['host|example.org'], 'secret_field': 'hidden'}
        data = self.request(path='/api/quota')[2]
        self.assertEqual((data['revision'], data['refreshing'], data['collapsed']), (7, ['source'], ['host|example.org']))
        self.assertNotIn('secret_field', data)

    def test_status_reports_verified_pid_and_stale_heartbeat(self):
        self.assertTrue(process_alive(os.getpid()))
        self.assertFalse(process_alive(-1))
        self.client.active = True
        status, _, data = self.request(path='/api/remote/status')
        self.assertEqual(status, 200)
        self.assertTrue(data['workbench']['connected'])
        self.assertTrue(data['bridge']['stale'])
        self.assertIsNone(data['bridge']['tunnel']['running'])
        self.assertEqual(data['runs'][0]['run_id'], 'running')
        state = {'updated': time.time(), 'supervisor_pid': os.getpid(),
                 'children': {'gateway': {'pid': os.getpid()}, 'tunnel': {'pid': os.getpid()}}}
        (self.gateway.state_dir / 'supervisor-status.json').write_text(json.dumps(state))
        data = self.request(path='/api/remote/status')[2]
        self.assertFalse(data['bridge']['stale'])
        self.assertTrue(data['bridge']['tunnel']['running'])

    def test_status_offline_does_not_use_autostart_client(self):
        self.client.offline = True
        self.gateway.client_factory = lambda: self.fail('Status must not start MW')
        data = self.request(path='/api/remote/status')[2]
        self.assertFalse(data['workbench']['connected'])
        self.assertEqual(data['runs'], [])

    def test_archive_filter_and_typed_mutation(self):
        for flag, identity in [('false', 'normal'), ('true', 'archived')]:
            self.assertEqual(self.request(path='/api/chats?project_id=p&archived=' + flag)[2]['chats'][0]['id'], identity)
        self.assertEqual(self.request(path='/api/chats?project_id=p&archived=bad')[0], 400)
        self.assertEqual(self.request('POST', '/api/chat/update', {'id': 'c', 'archived': True})[0], 200)
        self.assertEqual(self.request('POST', '/api/chat/update', {'id': 'c', 'archived': 'true'})[0], 400)
        self.assertEqual(self.request('POST', '/api/chat/update', {'id': 'c', 'provider': 'p'})[0], 400)

    def test_running_model_change_and_archive_are_refused(self):
        self.client.active = True
        for body in ({'id': 'c', 'provider': 'p', 'model': 'm'}, {'id': 'c', 'archived': True}):
            self.assertEqual(self.request('POST', '/api/chat/update', body)[0], 409)
        self.assertEqual(self.request('POST', '/api/chat/update', {'id': 'c', 'title': 'New title'})[0], 200)


class DesktopChatGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        remote.GatewayEndToEndTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        remote.GatewayEndToEndTests.tearDownClass.__func__(cls)

    def test_model_validation_and_running_guard_are_atomic_in_backend(self):
        chat = self.app.store.create_chat(self.project['id'], 'fixture', 'fixture-model')
        run_id = uuid.uuid4().hex
        self.app.runs[run_id] = {'id': run_id, 'chat_id': chat['id'], 'status': 'running'}
        client = remote.mw.Client(self.data, autostart=False)
        try:
            for body in ({'id': chat['id'], 'provider': 'fixture', 'model': 'fixture-model'},
                         {'id': chat['id'], 'archived': True}):
                with self.assertRaises(remote.mw.ApiError):
                    client.post('/api/chat/update', body)
            client.post('/api/chat/update', {'id': chat['id'], 'title': 'Still running'})
        finally:
            self.app.runs.pop(run_id)
        with self.assertRaises(remote.mw.ApiError):
            client.post('/api/chat/update', {'id': chat['id'], 'provider': 'missing', 'model': 'unknown'})
        client.post('/api/chat/update', {'id': chat['id'], 'archived': True})
        self.assertEqual(self.app.store.get_chat(chat['id'])['archived'], 1)
