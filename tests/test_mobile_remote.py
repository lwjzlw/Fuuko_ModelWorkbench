"""Phone boundary regression tests; temporary stores and a synthetic worker only."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlencode
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from mobile_remote.gateway import Gateway, Handler, RemoteError, make_server
import mw
import server
import transport


class FakeClient:
    def __init__(self):
        self.ping = {'version': '0.6.37'}
        self.calls = []
        self.reads = []
        self.offline = False
        self.failure = None
        self.events = []

    def connect(self):
        if self.offline:
            raise mw.CliError('synthetic offline')
        return self.ping

    def get(self, path, query=None):
        self.reads.append((path, query))
        if path == '/api/run':
            return {'id': 'run', 'status': 'running', 'events': self.events, 'next': len(self.events)}
        return {'ok': True, 'version': '0.6.37', 'pid': 123, 'busy': False}

    def post(self, path, body):
        self.calls.append((path, dict(body)))
        if self.failure:
            raise self.failure
        return {'run_id': 'fixture-run', 'accepted': len(self.calls)}


class HttpHelper:
    def request(self, method='GET', path='/api/ping', body=None, *, auth=True, headers=None, raw=None):
        hdr = {'Host': '127.0.0.1:' + str(self.remote.server_port)}
        if auth:
            hdr['Authorization'] = 'Bearer ' + self.gateway.token
        if body is not None:
            raw = json.dumps(body).encode()
            hdr['Content-Type'] = 'application/json'
            hdr['X-Request-ID'] = uuid.uuid4().hex
        hdr.update(headers or {})
        conn = HTTPConnection('127.0.0.1', self.remote.server_port, timeout=15)
        try:
            conn.request(method, path, raw, hdr)
            response = conn.getresponse()
            data = response.read()
            return response.status, dict(response.getheaders()), json.loads(data)
        finally:
            conn.close()

    def start_remote(self):
        self.remote = make_server(self.gateway, 0)
        self.remote_thread = threading.Thread(target=self.remote.serve_forever, daemon=True)
        self.remote_thread.start()

    def stop_remote(self):
        self.remote.shutdown()
        self.remote.server_close()
        self.remote_thread.join(3)


class GatewayBoundaryTests(HttpHelper, unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-phone-boundary-')
        self.root = Path(self.temp.name)
        self.client = FakeClient()
        self.gateway = Gateway(self.root / 'data', self.root / 'remote', client_factory=lambda: self.client)
        self.start_remote()

    def tearDown(self):
        self.stop_remote()
        self.temp.cleanup()

    def test_cancelled_poll_can_disconnect_during_headers_or_body(self):
        for failed in ('end_headers', 'write'):
            handler = Mock()
            operation = handler.end_headers if failed == 'end_headers' else handler.wfile.write
            operation.side_effect = ConnectionAbortedError(10053, 'aborted')
            Handler.respond(handler, 200, {'ok': True})
            self.assertTrue(handler.close_connection)
            operation.assert_called_once()
            if failed == 'end_headers':
                handler.wfile.write.assert_not_called()

    def test_auth_host_origin_and_no_store(self):
        self.assertEqual(self.request(auth=False)[0], 401)
        self.assertEqual(self.request(headers={'Authorization': 'Bearer wrong'})[0], 401)
        self.assertEqual(self.request(headers={'Host': 'attacker.example'})[0], 403)
        self.assertEqual(self.request(headers={'Origin': 'https://attacker.example'})[0], 403)
        self.assertEqual(self.request(headers={'Origin': 'null'})[0], 403)
        status, headers, result = self.request(headers={'Host': 'remote.example.invalid', 'Origin': 'https://remote.example.invalid'})
        self.assertEqual(status, 200)
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertNotIn('pid', result)
        self.assertNotIn('Access-Control-Allow-Origin', headers)
        self.assertEqual(self.request(path='/mw/api/ping')[0], 200)

    def test_attachment_upload_forwards_empty_and_large_complete_files(self):
        for raw in (b'', b'x' * (10 * 1024 * 1024 + 1)):
            with self.subTest(size=len(raw)), patch.object(self.gateway, 'upload', return_value={'ok': True}) as upload:
                status, _, result = self.request('POST', '/api/attachments?chat_id=chat&name=note.txt', raw=raw,
                                                 headers={'Content-Type': 'application/octet-stream'})
                self.assertEqual(status, 200, result)
                upload.assert_called_once_with('chat', 'note.txt', raw)

    def test_attachment_upload_rejects_incomplete_body_and_invalid_length(self):
        import socket
        with patch.object(self.gateway, 'upload') as upload:
            connection = HTTPConnection('127.0.0.1', self.remote.server_port, timeout=5)
            try:
                connection.request('POST', '/api/attachments?chat_id=chat&name=note.txt', b'partial', {
                    'Authorization': 'Bearer ' + self.gateway.token,
                    'Content-Type': 'application/octet-stream', 'Content-Length': '20',
                })
                connection.sock.shutdown(socket.SHUT_WR)
                response = connection.getresponse()
                self.assertEqual(response.status, 400)
                self.assertIn('上传不完整', json.loads(response.read())['error'])
            finally:
                connection.close()
            upload.assert_not_called()
        status, _, _ = self.request('POST', '/api/attachments?chat_id=chat&name=note.txt', raw=b'',
                                    headers={'Content-Type': 'application/octet-stream', 'Content-Length': '-1'})
        self.assertEqual(status, 400)

    def test_auth_bruteforce_is_limited(self):
        for _ in range(20):
            self.assertEqual(self.request(auth=False, headers={'X-Real-IP': 'fixture-peer'})[0], 401)
        self.assertEqual(self.request(auth=False, headers={'X-Real-IP': 'fixture-peer'})[0], 429)
        self.assertEqual(self.request()[0], 200)

    def test_read_route_query_and_path_allowlist(self):
        for path in ('/api/providers', '/api/shutdown', '/api/attachment?id=a', '/api/ping?refresh=1',
                     '/api/models?provider=a&url=x', '/api/team/settings', '/api/open?path=x', '/../local_settings.json'):
            self.assertEqual(self.request(path=path)[0], 404, path)
        self.assertEqual(self.request(path='/api/chat?id=a&id=b')[0], 400)
        self.assertEqual(self.request(path='/api/chats/recent?q=' + 'a' * 4001)[0], 400)
        for path in ('/api/models?refresh=1', '/api/models?provider=a&refresh=invalid'):
            self.assertEqual(self.request(path=path)[0], 400)
        self.assertEqual(self.client.reads, [])

    def test_recent_search_forwards_the_selected_project_and_cursor(self):
        query = {'project_id': 'selected-project', 'q': 'needle phrase', 'offset': '40', 'limit': '40', 'archived': 'false'}
        status, _, result = self.request(path='/mw/api/chats/recent?' + urlencode(query))
        self.assertEqual(status, 200, result)
        self.assertEqual(self.client.reads, [('/api/chats/recent', query)])

    def test_mutation_fields_mode_ids_and_framing(self):
        cases = [('/api/shutdown', {}, 404), ('/api/send', {'text': 'ok', 'mode': 'elevated'}, 400),
                 ('/api/send', {'text': 'ok', 'files': []}, 400), ('/api/send', {'text': ['invalid']}, 400)]
        for path, body, expected in cases:
            self.assertEqual(self.request('POST', path, body)[0], expected)
        self.assertEqual(self.request('POST', '/api/send', {'text': 'ok'}, headers={'X-Request-ID': ''})[0], 400)
        self.assertEqual(self.request('POST', '/api/send', {'text': 'ok'}, headers={'Content-Type': 'text/plain'})[0], 415)
        self.assertEqual(self.request('POST', '/api/send?x=1', {'text': 'ok'})[0], 400)
        self.assertEqual(self.request('POST', '/api/send', {'text': 'ok'}, headers={'Content-Length': '256001'})[0], 413)
        self.assertEqual(self.request('POST', '/api/send', raw=b'not json', headers={'Content-Type': 'application/json'})[0], 400)
        self.assertEqual(self.client.calls, [])

    def test_bootstrap_projects_and_models_do_not_export_config(self):
        original = {'version': 'fixture', 'data_path': 'private-data', 'default_provider': 'p',
                    'default_model': 'm', 'default_mode': 'full',
                    'providers': [{'id': 'p', 'name': 'P', 'kind': 'api', 'configured': True,
                                   'base_url': 'secret-url', 'auth': {'token': 'secret-auth'},
                                   'headers': {'Authorization': 'secret-header'}, 'options': {'key': 'secret-option'},
                                   'models': [{'id': 'm', 'capabilities': ['text'], 'key': 'secret-model'}]}],
                    'projects': [{'id': 'project', 'name': 'Project', 'path': 'private-project'}]}
        result = Gateway.filtered('/api/bootstrap', original)
        encoded = json.dumps(result)
        self.assertNotIn('secret', encoded)
        self.assertNotIn('private', encoded)
        self.assertTrue(result['providers'][0]['supports_input'])
        self.assertEqual(result['projects'], [{'id': 'project', 'name': 'Project'}])
        self.assertEqual(Gateway.filtered('/api/models', {'models': [{'id': 'm', 'auth': 'private'}]}), {'models': [{'id': 'm'}]})

    def test_picker_keeps_shared_catalog_owner_and_all_rows_on_load_and_refresh(self):
        rows = [{'id': f'm{i}', 'default': i == 3, 'selectable': i > 0, 'tier': 'balanced',
                 'capability_source': 'configured', 'auth': 'private'} for i in range(14)]
        source = {'id': 'bound', 'kind': 'cli_api', 'api_source_id': 'owner', 'models_loaded': False, 'models': rows}
        boot = Gateway.filtered('/api/bootstrap', {'providers': [source]})['providers'][0]
        self.assertEqual((boot['kind'], boot['api_source_id'], boot['models_loaded']), ('cli_api', 'owner', False))
        with patch.object(self.client, 'get', return_value={'models': rows, 'options': 'private'}) as get:
            for query in ({'provider': 'owner'}, {'provider': 'owner', 'refresh': '1'}):
                status, _, result = self.request(path='/api/models?' + urlencode(query))
                self.assertEqual((status, result), (200, {'models': boot['models']}))
                get.assert_called_with('/api/models', query)
        self.assertEqual(boot['models'], [{k: v for k, v in row.items() if k != 'auth'} for row in rows])

    def test_team_send_forwards_only_selection_and_preserves_normal_mode_contract(self):
        choices = [{'mode': 'auto'}, {'mode': 'chat'}, {'mode': 'preset', 'id': 'saved'}, {'mode': 'history', 'id': 'used'}]
        for choice in choices:
            send = {'mode': 'team', 'chat_id': 'chat', 'text': 'text', 'team_config': choice}
            self.assertEqual(self.request('POST', '/api/send', send)[0], 200)
            self.assertEqual(self.client.calls[-1], ('/api/send', send))
        for choice in ({'mode': 'auto', 'settings': {}}, {'mode': 'chat', 'settings': {'strategy':'time'}}, {'mode': 'history'}, {'mode': 'preset', 'id': []}, []):
            self.assertEqual(self.request('POST', '/api/team/selection', {'chat_id': 'chat', 'selection': choice})[0], 400)
            self.assertEqual(self.request('POST', '/api/send', {'mode': 'team', 'team_config': choice})[0], 400)
        self.assertEqual(self.request('POST', '/api/send', {'mode': 'full', 'team_config': choices[0]})[0], 400)
        self.assertEqual(self.request('POST', '/api/team/presets', {'action': 'save'})[0], 404)

    def test_bootstrap_keeps_auxiliary_owner_and_followup_delivery(self):
        original = {'providers': [{'id': 'k', 'kind': 'cli', 'name': 'K', 'supports_send_now': True, 'send_now_mode': 'interrupt',
                                   'default_send_now': False, 'supports_steer': False, 'supports_images': True,
                                   'options': {'key': 'secret-option'}},
                                  {'id': 'd', 'kind': 'cli', 'supports_send_now': True, 'default_send_now': True}],
                    'projects': [{'id': 'p', 'name': 'P', 'kind': 'regular', 'path': 'private-main'},
                                 {'id': 'a', 'name': 'A', 'kind': 'auxiliary', 'parent_project_id': 'p', 'path': 'private-aux'}]}
        result = Gateway.filtered('/api/bootstrap', original)
        encoded = json.dumps(result)
        self.assertNotIn('secret', encoded)
        self.assertNotIn('private', encoded)
        self.assertEqual(result['projects'][1], {'id': 'a', 'name': 'A', 'kind': 'auxiliary', 'parent_project_id': 'p'})
        source = result['providers'][0]
        self.assertEqual((source['supports_send_now'], source['send_now_mode'], source['supports_steer'], source['supports_images']),
                         (True, 'interrupt', False, True))
        self.assertIs(source['default_send_now'], False)
        self.assertIs(result['providers'][1]['default_send_now'], True)

    def test_history_and_poll_keep_native_receipts_process_and_child_ownership(self):
        old = {'call_id': 'old', 'name': 'pwsh', 'status': 'complete', 'arguments': {'command': 'echo old'},
               'result': {'text': 'old result', 'truncated': False}}
        current = {'call_id': 'new', 'name': 'kimi·ReadFile', 'status': 'error', 'agent_id': 'child',
                   'parent_call_id': 'spawn', 'arguments': {'source': 'kimi', 'tool': 'ReadFile',
                   'input': {'path': 'fixture.txt'}, 'locations': [{'path': 'fixture.txt'}]},
                   'result': {'ok': False, 'error': 'missing', 'output': {'message': 'fixture detail'}}}
        process = [{'type': 'draft', 'text': 'progress before final'}]
        chat = {'id': 'c', 'messages': [{'role': 'assistant', 'tools': [old, current], 'process': process}]}
        with patch.object(self.client, 'get', return_value={'chat': {**chat, 'native_state': 'private',
                          'native_turns': ['private']}, 'active_run_id': 'r'}):
            status, _, result = self.request(path='/api/chat?id=c')
            self.assertEqual((status, result), (200, {'chat': chat, 'active_run_id': 'r'}))
        events = [{'type': 'tool', **current}, *process, {'type': 'input_ack', 'ids': ['n1']}]
        self.client.events = events
        status, _, result = self.request(path='/api/run?id=r&after=2')
        self.assertEqual((status, result['events']), (200, events))
        self.assertEqual(self.client.reads[-1], ('/api/run', {'id': 'r', 'after': '2'}))

    def test_post_identity_survives_restart_and_rejects_different_body(self):
        identity = uuid.uuid4().hex
        body = {'chat_id': 'c', 'text': 'one', 'mode': 'full'}
        first = self.gateway.mutate('/api/send', body, identity)
        second = self.gateway.mutate('/api/send', body, identity)
        self.assertEqual(first, second)
        restarted = Gateway(self.root / 'data', self.root / 'remote', client_factory=lambda: self.client)
        self.assertEqual(restarted.token, self.gateway.token)
        self.assertEqual(restarted.mutate('/api/send', body, identity), first)
        self.assertEqual(len(self.client.calls), 1)
        with self.assertRaises(RemoteError) as cm:
            restarted.mutate('/api/send', {**body, 'text': 'two'}, identity)
        self.assertEqual((cm.exception.status, cm.exception.code), (409, 'request_conflict'))

    def test_concurrent_same_request_is_forwarded_once(self):
        identity = uuid.uuid4().hex
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: self.gateway.mutate('/api/send', {'text': 'one'}, identity), range(8)))
        self.assertEqual(len(self.client.calls), 1)
        self.assertTrue(all(item == results[0] for item in results))

    def test_lost_upstream_response_is_never_replayed(self):
        identity = uuid.uuid4().hex
        self.client.failure = ConnectionResetError('response lost after acceptance')
        with self.assertRaises(RemoteError) as cm:
            self.gateway.mutate('/api/send', {'text': 'one'}, identity)
        self.assertEqual(cm.exception.code, 'ambiguous')
        restarted = Gateway(self.root / 'data', self.root / 'remote', client_factory=lambda: self.client)
        self.client.failure = None
        with self.assertRaises(RemoteError) as cm:
            restarted.mutate('/api/send', {'text': 'one'}, identity)
        self.assertEqual(cm.exception.code, 'ambiguous')
        self.assertEqual(len(self.client.calls), 1)

    def test_upstream_rejection_is_saved_and_never_reforwarded(self):
        identity = uuid.uuid4().hex
        self.client.failure = mw.ApiError('rejected after accepted message', 400)
        first = self.gateway.mutate('/api/send', {'text': 'one'}, identity)
        self.assertEqual(first[0], 400)
        self.client.failure = None
        self.assertEqual(self.gateway.mutate('/api/send', {'text': 'one'}, identity), first)
        self.assertEqual(len(self.client.calls), 1)

    def test_offline_preflight_does_not_consume_request(self):
        identity = uuid.uuid4().hex
        self.client.offline = True
        with self.assertRaises(mw.CliError):
            self.gateway.mutate('/api/send', {'text': 'one'}, identity)
        self.assertEqual(self.request()[0], 503)
        self.client.offline = False
        self.assertEqual(self.gateway.mutate('/api/send', {'text': 'one'}, identity)[0], 200)
        self.assertEqual(len(self.client.calls), 1)

    def test_run_reply_preflight_and_atomic_condition_forwarding(self):
        self.client.events = [{'type': 'tool', 'status': 'waiting', 'call_id': 'question-a'}]
        with self.assertRaises(RemoteError) as cm:
            self.gateway.mutate('/api/run/input', {'run_id': 'r', 'text': 'old', 'call_id': 'question-b'}, uuid.uuid4().hex)
        self.assertEqual(cm.exception.code, 'question_changed')
        with self.assertRaises(RemoteError):
            self.gateway.mutate('/api/run/input', {'run_id': 'r', 'text': 'note'}, uuid.uuid4().hex)
        body = {'run_id': 'r', 'text': 'answer', 'call_id': 'question-a'}
        self.gateway.mutate('/api/run/input', body, uuid.uuid4().hex)
        self.assertEqual(self.client.calls[-1][1], {'run_id': 'r', 'text': 'answer', 'expected_waiting': 'question-a'})
        self.client.events.append({'type': 'tool', 'status': 'complete', 'call_id': 'question-a'})
        self.gateway.mutate('/api/run/input', {'run_id': 'r', 'text': 'note'}, uuid.uuid4().hex)
        self.assertIsNone(self.client.calls[-1][1]['expected_waiting'])

    def test_running_followup_may_carry_validated_attachments(self):
        for ids in ('one', [''], ['bad/id'], ['a'] * 9):
            with self.assertRaises(RemoteError) as cm:
                self.gateway.mutate('/api/run/input', {'run_id': 'r', 'text': 'note', 'attachment_ids': ids}, uuid.uuid4().hex)
            self.assertEqual(cm.exception.status, 400)
        self.assertEqual(self.client.calls, [])
        self.gateway.mutate('/api/run/input', {'run_id': 'r', 'text': 'see image', 'attachment_ids': ['att_1']}, uuid.uuid4().hex)
        self.assertEqual(self.client.calls[-1][1], {'run_id': 'r', 'text': 'see image', 'attachment_ids': ['att_1'], 'expected_waiting': None})

    def test_manual_delivery_and_targeted_flush_forward_only_selected_input(self):
        queued = uuid.uuid4().hex
        valid = [{'text': 'respect source default'}, {'text': 'queue', 'send_now': False},
                 {'text': 'send now', 'send_now': True}, {'send_now': True, 'input_id': queued}]
        for fields in valid:
            body = {'run_id': 'r', **fields}
            status, _, result = self.request('POST', '/api/run/input', body)
            self.assertEqual(status, 200, result)
            self.assertEqual(self.client.calls[-1], ('/api/run/input', {**body, 'expected_waiting': None}))
        self.assertEqual(len(self.client.calls), len(valid))

    def test_bad_delivery_or_target_is_rejected_before_forwarding(self):
        queued = uuid.uuid4().hex
        invalid = [{'text': 'bad type', 'send_now': v} for v in (1, 0, 'false', None)]
        invalid.extend([{'input_id': queued}, {'input_id': queued, 'send_now': False},
                        {'input_id': uuid.uuid4().hex + '/more', 'send_now': True},
                        {'input_id': 13, 'send_now': True},
                        {'input_id': queued, 'send_now': True, 'text': 'new text'},
                        {'input_id': queued, 'send_now': True, 'attachment_ids': ['extra']}])
        for fields in invalid:
            with self.subTest(fields=fields):
                self.assertEqual(self.request('POST', '/api/run/input', {'run_id': 'r', **fields})[0], 400)
        self.assertEqual(self.client.calls, [])
        self.assertEqual(self.client.reads, [])

    def test_old_backend_rejects_remote_answers(self):
        self.client.ping['version'] = '0.6.36'
        with self.assertRaises(RemoteError) as cm:
            self.gateway.mutate('/api/run/input', {'run_id': 'r', 'text': 'answer'}, uuid.uuid4().hex)
        self.assertEqual(cm.exception.code, 'backend_update_required')
        self.assertEqual(self.client.calls, [])


class GatewayEndToEndTests(HttpHelper, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='mw-phone-e2e-')
        cls.root = Path(cls.temp.name)
        cls.data = cls.root / 'data'
        cls.project_dir = cls.root / 'project'
        cls.project_dir.mkdir()
        cls.patches = [patch.object(transport, 'providers', return_value=[
            {'id': 'fixture', 'name': 'Fixture', 'kind': 'api', 'configured': True, 'models': [{'id': 'fixture-model'}]}]),
            patch.dict(os.environ, {'MW_CLI_FAKE_WORKER': '1'})]
        for item in cls.patches:
            item.start()
        cls.app = server.Workbench(cls.data, worker=ROOT / 'tests' / 'test_mw_cli.py')
        cls.project = cls.app.store.add_project('Remote synthetic test', str(cls.project_dir))
        cls.backend = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        cls.backend.daemon_threads = True
        cls.backend.app = cls.app
        cls.app.httpd = cls.backend
        cls.backend_thread = threading.Thread(target=cls.backend.serve_forever, daemon=True)
        cls.backend_thread.start()
        (cls.data / 'session.json').write_text(json.dumps({'port': cls.backend.server_port,
            'token': cls.app.token, 'pid': os.getpid(), 'version': server.VERSION}), encoding='utf-8')

    @classmethod
    def tearDownClass(cls):
        for run in list(cls.app.runs.values()):
            if run['status'] == 'running':
                cls.app.cancel(run['id'])
        deadline = time.monotonic() + 10
        while any(r['status'] == 'running' for r in cls.app.runs.values()) and time.monotonic() < deadline:
            time.sleep(.05)
        cls.backend.shutdown()
        cls.backend.server_close()
        cls.backend_thread.join(3)
        cls.app.shutdown()
        for item in reversed(cls.patches):
            item.stop()
        cls.temp.cleanup()

    def setUp(self):
        self.gateway = Gateway(self.data, self.root / ('remote-' + uuid.uuid4().hex), autostart=False)
        self.start_remote()

    def tearDown(self):
        self.stop_remote()

    def post(self, path, body, identity=None):
        status, _, data = self.request('POST', path, body, headers={'X-Request-ID': identity or uuid.uuid4().hex})
        self.assertEqual(status, 200, data)
        return data

    def get(self, path):
        status, _, data = self.request(path=path)
        self.assertEqual(status, 200, data)
        return data

    def new_chat(self):
        return self.post('/api/chats', {'project_id': self.project['id'], 'provider': 'fixture',
                         'model': 'fixture-model', 'title': '手机测试'})['chat']

    def test_phone_preset_history_and_ordinary_selection_roundtrip(self):
        chat = self.new_chat()
        project = self.project['id']
        settings = self.app.team_routes.settings(project)
        preset = self.app.team_presets.save('手机预设', settings, self.app.team_presets.listing(project)['revision'])['preset']
        history = self.app.team_presets.record_history(settings, {'provider': 'fixture', 'model': 'fixture-model'}, project)
        available = self.get('/api/team/presets?' + urlencode({'project_id': project}))
        self.assertIn(preset['id'], [p['id'] for p in available['presets']])
        self.assertIn(history['id'], [p['id'] for p in available['history']])
        self.assertNotIn('settings', available['presets'][0])
        for choice in ({'mode': 'auto'}, {'mode': 'preset', 'id': preset['id']},
                       {'mode': 'history', 'id': history['id']}, None):
            saved = self.post('/api/team/selection', {'chat_id': chat['id'], 'selection': choice})['selection']
            self.assertEqual({key: saved[key] for key in choice} if choice else saved, choice)
            self.assertEqual(self.get('/api/chat?id=' + chat['id'])['chat']['team_selection'], saved)
            self.assertEqual(self.app.team_selection(chat['id']), saved)
        edited = self.post('/api/chat/update', {'id': chat['id'], 'provider': 'fixture', 'model': 'custom-exact'})
        self.assertEqual(edited['chat']['model'], 'custom-exact')
        self.assertEqual(self.get('/api/chat?id=' + chat['id'])['chat']['model'], 'custom-exact')
        self.assertEqual(self.get('/api/model-frequencies'), {'entries': self.app.store.model_frequencies()})

    def test_phone_reuses_desktop_chat_configuration_without_editing_it(self):
        chat = self.new_chat()
        config = {'mode': 'chat', 'settings': {'strategy': 'time', 'coordinator': {'route_id': 'fixture::fixture-model'}}}
        selected = self.app.team_http_post('/api/team/selection', {'chat_id': chat['id'], 'selection': config})
        self.assertEqual(selected['selection']['mode'], 'chat')
        remote = self.get('/api/chat?id=' + chat['id'])['chat']['team_selection']
        self.assertEqual(remote, {'mode': 'chat', 'name': '本聊天配置'})
        with patch('providers.providers', return_value=transport.providers()):
            sent = self.post('/api/send', {'chat_id': chat['id'], 'mode': 'team', 'team_config': {'mode': 'chat'},
                                         'provider': 'fixture', 'model': 'ordinary-model', 'text': 'resume saved choice'})
            self.assertEqual(self.wait_run(sent['run_id'])['status'], 'complete')
        self.assertEqual(self.app.team_selection(chat['id'])['settings']['strategy'], 'time')
        self.assertEqual(self.app.runs[sent['run_id']]['team_request']['model'], 'fixture-model')

    def test_team_send_uses_saved_coordinator_through_both_servers(self):
        chat = self.new_chat()
        project = self.project['id']
        settings = {**self.app.team_routes.settings(project), 'coordinator': {'route_id': 'fixture::fixture-model'}}
        preset = self.app.team_presets.save('负责人', settings, self.app.team_presets.listing(project)['revision'])['preset']
        choice = {'mode': 'preset', 'id': preset['id']}
        self.post('/api/team/selection', {'chat_id': chat['id'], 'selection': choice})
        with patch('providers.providers', return_value=transport.providers()):
            sent = self.post('/api/send', {'chat_id': chat['id'], 'provider': 'fixture', 'model': 'ordinary-model',
                                          'text': 'hello team', 'mode': 'team', 'team_config': choice})
            self.assertEqual(self.wait_run(sent['run_id'])['status'], 'complete')
        self.assertEqual(self.app.runs[sent['run_id']]['team_request']['model'], 'fixture-model')
        reopened = self.get('/api/chat?id=' + chat['id'])['chat']
        self.assertEqual(reopened['team_selection']['id'], choice['id'])
        self.assertEqual(reopened['messages'][-1]['model'], 'fixture-model')

    def send(self, chat, text, identity=None):
        return self.post('/api/send', {'chat_id': chat['id'], 'provider': 'fixture',
                         'model': 'fixture-model', 'mode': 'full', 'text': text}, identity)

    def wait_run(self, run_id, *, waiting=False):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            run = self.get('/api/run?id=' + run_id)
            if waiting and any(e.get('status') == 'waiting' for e in run['events']):
                return run
            if not waiting and run['status'] != 'running':
                return run
            time.sleep(.05)
        self.fail('synthetic run did not reach expected state')

    def test_phone_create_send_reopen_reply_and_desktop_share_one_store(self):
        bootstrap = self.get('/api/bootstrap')
        self.assertEqual(bootstrap['projects'][0]['id'], self.project['id'])
        chat = self.new_chat()
        self.assertEqual(self.app.store.get_chat(chat['id'])['title'], '手机测试')
        identity = uuid.uuid4().hex
        sent = self.send(chat, 'hello phone', identity)
        self.assertEqual(self.send(chat, 'hello phone', identity), sent)
        self.assertEqual(self.wait_run(sent['run_id'])['status'], 'complete')
        reopened = self.get('/api/chat?id=' + chat['id'])
        self.assertEqual([m['content'] for m in reopened['chat']['messages']], ['hello phone', '答复：hello phone'])
        self.assertIsNone(reopened['active_run_id'])
        self.assertEqual(self.app.store.get_chat(chat['id'])['messages'][-1]['content'], '答复：hello phone')
        second = self.send(chat, 'phone followup')
        self.wait_run(second['run_id'])
        self.assertEqual(len(self.get('/api/chat?id=' + chat['id'])['chat']['messages']), 4)
        recent = self.get('/api/chats/recent?limit=40')
        self.assertIn(chat['id'], [c['id'] for c in recent['chats']])

    def test_project_search_filters_before_pagination_through_the_gateway(self):
        marker = 'search-' + uuid.uuid4().hex
        wanted_dir, other_dir = self.root / ('wanted-' + marker), self.root / ('other-' + marker)
        wanted_dir.mkdir(); other_dir.mkdir()
        wanted = self.app.store.add_project('Selected search project', str(wanted_dir))
        other = self.app.store.add_project('Other search project', str(other_dir))
        expected = set()
        for i in range(45):
            chat = self.app.store.create_chat(wanted['id'], 'fixture', 'fixture-model', title=f'{marker} wanted {i}')
            expected.add(chat['id'])
        # Newer matching chats from another project fill the first global page.
        for i in range(40):
            self.app.store.create_chat(other['id'], 'fixture', 'fixture-model', title=f'{marker} other {i}')
        query = {'project_id': wanted['id'], 'q': marker, 'limit': '40', 'offset': '0', 'archived': 'false'}
        first = self.get('/mw/api/chats/recent?' + urlencode(query))
        self.assertEqual(len(first['chats']), 40)
        self.assertEqual(first['next_offset'], 40)
        second = self.get('/mw/api/chats/recent?' + urlencode({**query, 'offset': '40'}))
        self.assertEqual(len(second['chats']), 5)
        self.assertIsNone(second['next_offset'])
        found = first['chats'] + second['chats']
        self.assertEqual({chat['id'] for chat in found}, expected)
        self.assertEqual({chat['project_id'] for chat in found}, {wanted['id']})

    def test_question_answer_roundtrip_and_stale_question_refusal(self):
        chat = self.new_chat()
        run_id = self.send(chat, 'ask')['run_id']
        self.wait_run(run_id, waiting=True)
        wrong = {'run_id': run_id, 'text': '旧问题答案', 'call_id': 'wrong-question'}
        self.assertEqual(self.request('POST', '/api/run/input', wrong)[0], 409)
        self.assertEqual(len(self.app.runs[run_id]['inputs']), 0)
        # The actual backend rejects an obsolete CAS even without sidecar preflight.
        client = mw.Client(self.data, autostart=False)
        with self.assertRaises(mw.ApiError):
            client.post('/api/run/input', {'run_id': run_id, 'text': 'bad', 'expected_waiting': None})
        answered = self.post('/api/run/input', {'run_id': run_id, 'text': '蓝', 'call_id': 'ask1'})
        self.assertEqual(answered['kind'], 'answer')
        self.assertEqual(self.wait_run(run_id)['status'], 'complete')
        self.assertEqual(self.get('/api/chat?id=' + chat['id'])['chat']['messages'][-1]['content'], '收到：蓝')

    def test_stopping_run_does_not_delete_messages(self):
        chat = self.new_chat()
        run_id = self.send(chat, 'slow')['run_id']
        self.assertEqual(self.get('/api/chat?id=' + chat['id'])['active_run_id'], run_id)
        self.assertIn(run_id, [r['run_id'] for r in self.get('/api/runs/active')['runs']])
        self.post('/api/cancel', {'run_id': run_id})
        self.assertEqual(self.wait_run(run_id)['status'], 'cancelled')
        saved = self.get('/api/chat?id=' + chat['id'])['chat']['messages']
        self.assertEqual(saved[0]['content'], 'slow')
        self.assertEqual(saved[-1]['status'], 'cancelled')

    def test_backend_question_compare_and_set_rejects_duplicate_answer(self):
        # A controlled run fixture isolates the exact backend critical section;
        # no worker can race consumption before the second request is examined.
        run_id = uuid.uuid4().hex
        (self.app.inbox_root / run_id).mkdir(parents=True)
        fixture = {'id': run_id, 'status': 'running', 'cancel': False, 'provider': 'fixture',
                   'waiting': 'q1', 'inputs': [], 'events': []}
        self.app.runs[run_id] = fixture
        try:
            first = self.app.run_input({'run_id': run_id, 'text': 'one', 'expected_waiting': 'q1'})
            self.assertEqual(first['kind'], 'answer')
            fixture['inputs'][0]['consumed'] = True
            with self.assertRaisesRegex(ValueError, '已提交回答'):
                self.app.run_input({'run_id': run_id, 'text': 'two', 'expected_waiting': 'q1'})
            fixture['waiting'] = 'q2'
            with self.assertRaisesRegex(ValueError, '状态已变化'):
                self.app.run_input({'run_id': run_id, 'text': 'old', 'expected_waiting': 'q1'})
            self.assertEqual(len(fixture['inputs']), 1)
        finally:
            self.app.runs.pop(run_id)


if __name__ == '__main__':
    unittest.main()
