"""Synthetic HTTP only: these tests never start the production server or call a model."""
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock
from urllib.parse import urlsplit, parse_qs

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import director

TOKEN = 'synthetic_director_session_token_0123456789'


class Fixture:
    def __init__(self):
        self.projects, self.chats, self.runs, self.requests = [], {}, {}, []
        self.sends, self.cancels, self.redirect_hits = 0, [], 0
        self.send_error, self.running, self.interrupted = False, False, False
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def write(self, data, status=200):
                raw = json.dumps(data).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def route(self):
                parsed = urlsplit(self.path)
                path, query = parsed.path, {k: v[0] for k, v in parse_qs(parsed.query).items()}
                fixture.requests.append((self.command, path, self.headers.get('X-Workbench-Token')))
                if self.headers.get('X-Workbench-Token') != TOKEN:
                    return self.write({'error': 'missing token'}, 401)
                if path == '/api/redirect':
                    self.send_response(302)
                    self.send_header('Location', fixture.base_url + '/api/redirect_target')
                    self.end_headers()
                    return
                if path == '/api/redirect_target':
                    fixture.redirect_hits += 1
                    return self.write({'unexpected': True})
                body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', '0'))) or b'{}')
                if path == '/api/ping':
                    return self.write({'ok': True, 'version': 'fixture'})
                if path == '/api/bootstrap':
                    return self.write({'providers': [{'id': 'primary', 'model': 'fable-fixture', 'configured': True},
                                                     {'id': 'alternate', 'model': 'alternate-fixture', 'configured': True}],
                                       'default_provider': 'primary', 'default_model': 'fable-fixture',
                                       'projects': fixture.projects})
                if path == '/api/projects':
                    project = {'id': 'project_' + str(len(fixture.projects) + 1), **body}
                    fixture.projects.append(project)
                    return self.write({'project': project})
                if path == '/api/chats':
                    identity = 'chat_' + str(len(fixture.chats) + 1)
                    chat = {'id': identity, **body, 'messages': []}
                    fixture.chats[identity] = chat
                    return self.write({'chat': chat})
                if path == '/api/chat':
                    chat = fixture.chats.get(query.get('id'))
                    return self.write({'chat': chat, 'active_run_id': None})
                if path == '/api/send':
                    fixture.sends += 1
                    if fixture.send_error:
                        return self.write({'error': 'untrusted detail ' + TOKEN}, 503)
                    identity = 'run_' + str(fixture.sends)
                    chat = fixture.chats[body['chat_id']]
                    chat['provider'], chat['model'] = body['provider'], body['model']
                    chat['messages'].append({'role': 'user', 'content': body['text']})
                    answer = 'synthetic reply ' + str(len(chat['messages'])) + ': ' + body['text']
                    chat['messages'].append({'role': 'assistant', 'content': answer})
                    fixture.runs[identity] = {'id': identity, 'body': body, 'status': 'running' if fixture.running else 'complete',
                        'events': [{'seq': 1, 'type': 'tool', 'call_id': 'tool_1', 'name': 'read_file', 'status': 'running'},
                                   {'seq': 2, 'type': 'tool', 'call_id': 'tool_1', 'name': 'read_file', 'status': 'complete', 'result': {'exitcode': 0}},
                                   {'seq': 3, 'type': 'result', 'text': answer}]}
                    return self.write({'run_id': identity, 'omitted_messages': 0})
                if path == '/api/run':
                    run = fixture.runs[query['id']]
                    events = run['events'][int(query.get('after', 0)):]
                    return self.write({'id': run['id'], 'status': run['status'], 'events': events, 'next': len(run['events'])})
                if path == '/api/cancel':
                    fixture.cancels.append(body['run_id'])
                    fixture.runs[body['run_id']]['status'] = 'cancelled'
                    return self.write({'status': 'cancelling'})
                return self.write({'error': 'unknown'}, 404)

            do_GET = route
            do_POST = route

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.base_url = 'http://127.0.0.1:' + str(self.server.server_port)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .05}, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


class DirectorTests(unittest.TestCase):
    def setUp(self):
        (ROOT / 'work').mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='director-synthetic-', dir=ROOT / 'work')
        self.project = Path(self.temp.name) / 'project'
        self.project.mkdir()
        self.fixture = Fixture()
        self.client = director.Client(self.fixture.server.server_port, TOKEN)

    def tearDown(self):
        self.fixture.close()
        self.temp.cleanup()

    def test_proxy_is_ignored_token_header_and_fixed_host(self):
        with mock.patch.dict(os.environ, {'HTTP_PROXY': 'http://127.0.0.1:1', 'HTTPS_PROXY': 'http://127.0.0.1:1',
                                          'ALL_PROXY': 'http://127.0.0.1:1', 'NO_PROXY': ''}):
            client = director.Client(self.fixture.server.server_port, TOKEN)
            self.assertTrue(client.request('/api/ping')['ok'])
        self.assertEqual(self.fixture.requests[-1][2], TOKEN)
        self.assertTrue(client.base_url.startswith('http://127.0.0.1:'))
        with self.assertRaises(director.DirectorError):
            client.request('https://external.invalid/api/ping')
        with self.assertRaises(director.DirectorError):
            director.Client('localhost', TOKEN)

    def test_redirect_never_forwards_token(self):
        with self.assertRaises(director.DirectorError) as failure:
            self.client.request('/api/redirect')
        self.assertEqual(failure.exception.code, 'redirect_refused')
        self.assertEqual(self.fixture.redirect_hits, 0)

    def test_create_reuse_project_continue_history_and_tool_count(self):
        controller = director.Director(self.client, poll_interval=0)
        first = controller.run(self.project, 'first')
        self.assertEqual(first['status'], 'complete')
        self.assertEqual((first['provider'], first['model'], first['mode']), ('primary', 'fable-fixture', 'full'))
        self.assertEqual(first['tool_count'], 1)
        second = controller.run(self.project, 'second', chat_id=first['chat_id'], mode='read')
        self.assertEqual(second['chat_id'], first['chat_id'])
        self.assertEqual(len(self.fixture.projects), 1)
        self.assertEqual(len(self.fixture.chats), 1)
        self.assertEqual([m['content'] for m in self.fixture.chats[first['chat_id']]['messages'] if m['role'] == 'user'], ['first', 'second'])
        self.assertEqual(self.fixture.runs[second['run_id']]['body']['mode'], 'read')
        self.assertIn('synthetic reply 3', second['text'])

    def test_explicit_provider_uses_its_default_without_fallback(self):
        result = director.Director(self.client).run(self.project, 'hello', provider='alternate')
        self.assertEqual((result['provider'], result['model']), ('alternate', 'alternate-fixture'))
        rejected = director.Director(self.client).run(self.project, 'bad', provider='missing')
        self.assertEqual(rejected['status'], 'error')
        empty = director.Director(self.client).run(self.project, 'bad', model='')
        self.assertEqual(empty['error']['code'], 'model_missing')
        self.assertEqual(self.fixture.sends, 1)

    def test_mismatched_project_never_submits_or_creates(self):
        first = director.Director(self.client).run(self.project, 'first')
        another = Path(self.temp.name) / 'different'
        another.mkdir()
        result = director.Director(self.client).run(another, 'wrong project', chat_id=first['chat_id'])
        self.assertEqual(result['error']['code'], 'project_mismatch')
        self.assertEqual(self.fixture.sends, 1)
        self.assertEqual(len(self.fixture.projects), 1)

    def test_failed_submission_is_not_retried_or_leaked(self):
        self.fixture.send_error = True
        result = director.Director(self.client).run(self.project, 'do not retry')
        self.assertEqual(result['status'], 'error')
        self.assertEqual(self.fixture.sends, 1)
        self.assertNotIn(TOKEN, json.dumps(result))
        self.assertEqual(self.fixture.cancels, [])

    def test_interrupt_cancels_only_own_run_and_observes_terminal(self):
        self.fixture.running = True
        def interrupt(_):
            raise KeyboardInterrupt()
        result = director.Director(self.client, sleep=interrupt).run(self.project, 'stop')
        self.assertEqual(result['status'], 'cancelled')
        self.assertEqual(self.fixture.cancels, [result['run_id']])
        self.assertTrue(result['cancel_requested'])

    def test_main_emits_one_json_and_redacts_local_token(self):
        prompt = Path(self.temp.name) / 'prompt.txt'
        prompt.write_text('synthetic echo ' + TOKEN, encoding='utf-8-sig')
        stream = io.StringIO()
        with mock.patch.object(director, 'connect', return_value=self.client), redirect_stdout(stream):
            code = director.main(['--project', str(self.project), '--prompt-file', str(prompt), '--mode', 'chat'])
        self.assertEqual(code, 0)
        self.assertEqual(len(stream.getvalue().splitlines()), 1)
        result = json.loads(stream.getvalue())
        self.assertEqual(result['status'], 'complete')
        self.assertNotIn(TOKEN, stream.getvalue())

    def test_session_reuse_and_hidden_fixed_directory_start(self):
        data = Path(self.temp.name)
        (data / 'session.json').write_text(json.dumps({'port': self.fixture.server.server_port, 'token': TOKEN}), encoding='utf-8')
        self.assertIsInstance(director._session_client(data), director.Client)
        with mock.patch.object(director, 'DATA_DIR', data), mock.patch.object(director, '_session_client', side_effect=[None, self.client]), \
             mock.patch.object(director.subprocess, 'Popen') as spawn, mock.patch.object(director.time, 'sleep'):
            self.assertIs(director.connect(), self.client)
        args, kwargs = spawn.call_args
        self.assertEqual(args[0][-2:], ['--data-dir', str(data)])
        self.assertEqual(kwargs['creationflags'], director.NO_WINDOW)
        self.assertEqual(kwargs['stdout'], director.subprocess.DEVNULL)
        self.assertEqual(kwargs['stderr'], director.subprocess.DEVNULL)

    def test_prompt_validation_is_local_and_empty_is_rejected(self):
        file = Path(self.temp.name) / 'bad.txt'
        file.write_bytes(b'\xff\xff')
        with self.assertRaises(director.DirectorError):
            director.read_prompt(file)
        with self.assertRaises(director.DirectorError):
            director.project_path('relative/project')
        self.assertEqual(self.fixture.requests, [])


if __name__ == '__main__':
    unittest.main()
