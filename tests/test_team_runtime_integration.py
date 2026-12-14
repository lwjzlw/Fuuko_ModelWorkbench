"""Real worker subprocesses + loopback HTTP; synthetic providers, no model requests."""
from __future__ import annotations
import json
import os
from pathlib import Path
import subprocess
import sys
import time

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import mw_paths  # noqa: E402,F401


def fake_worker():
    from types import SimpleNamespace
    import plugin_team
    request = json.load(sys.stdin)
    workspace = Path(request['workspace'])
    sequence = 0

    def emit(kind, **values):
        print(json.dumps({'type': kind, **values}, ensure_ascii=False), flush=True)

    def call(action, args=None):
        nonlocal sequence
        sequence += 1
        identity = 'fixture-team-' + str(sequence)
        arguments = {'action': action, 'args': args or {}}
        emit('tool', name='project_team', arguments=arguments, status='running', call_id=identity)
        native = SimpleNamespace(request=request, mode=request['mode'], emit=emit, _tool_call_id=identity)
        try:
            value = plugin_team.call(native, 'project_team', arguments)
        except Exception as error:
            emit('tool', name='project_team', status='error', call_id=identity, result={'ok': False, 'error': str(error)})
            raise
        emit('tool', name='project_team', status='complete', call_id=identity, result={'ok': True, 'result': value})
        return value

    def command(identity, code):
        args = {'command': 'synthetic Python verification'}
        emit('tool', name='run_command', arguments=args, status='running', call_id=identity)
        result = subprocess.run([sys.executable, '-c', code], cwd=workspace, capture_output=True, text=True,
                                timeout=15, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        payload = {'exit_code': result.returncode, 'stdout': result.stdout, 'stderr': result.stderr}
        emit('tool', name='run_command', status='complete' if result.returncode == 0 else 'error',
             call_id=identity, result={'ok': result.returncode == 0, 'result': payload})
        if result.returncode:
            raise RuntimeError(result.stderr)
        return {'message_id': request['assistant_message_id'], 'call_id': identity}

    text = request['messages'][-1]['content']
    if not request.get('team_context'):
        if text == 'ORDINARY_HOLD':
            emit('status', text='holding ordinary synthetic worker')
            while not (workspace / 'ordinary-release').exists():
                time.sleep(.04)
        emit('result', text='ordinary finished')
        return
    context = request['team_context']
    if context.get('task_id'):
        identity = context['task_id']
        if identity.startswith('hold-'):
            (workspace / (identity + '.started')).write_text('started', encoding='utf-8')
            emit('status', text='holding synthetic member')
            while not (workspace / 'member-release').exists():
                time.sleep(.04)
            emit('result', text='member finished')
            return
        index = int(identity.rsplit('-', 1)[1])
        (workspace / (identity + '.started')).write_text(request['provider'], encoding='utf-8')
        deadline = time.monotonic() + 15
        while len(list(workspace.glob('member-*.started'))) < 4:
            if time.monotonic() > deadline:
                raise RuntimeError('four members did not start concurrently')
            time.sleep(.04)
        (workspace / (identity + '.json')).write_text(json.dumps({'index': index, 'value': index * index,
            'provider': request['provider']}), encoding='utf-8')
        evidence = command('verify-' + identity,
            "import json; from pathlib import Path; d=json.loads(Path(" + repr(identity + '.json') +
            ").read_text()); assert d['value']==d['index']**2; print('verified',d['index'])")
        call('message', {'to_task_id': 'member-' + str((index + 1) % 4),
                         'text': identity + ' has written and checked its own artifact'})
        call('publish', {'summary': identity + ' checked', 'artifacts': [{'path': identity + '.json'}],
                         'evidence': [evidence]})
        emit('result', text=identity + ' returned', steps=3, usage={'output_tokens': 10})
        return
    if text == 'TEAM_IDLE':
        emit('status', text='synthetic coordinator ready')
        while not (workspace / 'coordinator-release').exists():
            time.sleep(.04)
        emit('result', text='coordinator idle finished')
        return
    snapshot = call('overview')
    tasks = [{'id': 'member-' + str(i), 'title': 'Member ' + str(i), 'goal': 'Write and verify square ' + str(i),
              'write_scope': ['member-' + str(i) + '.json', 'member-' + str(i) + '.started'],
              'route_id': ('team_a' if i % 2 == 0 else 'team_b') + '::fixture-model',
              'criteria': [{'id': 'square', 'description': 'square value is correct', 'kind': 'objective'}]}
             for i in range(4)]
    call('plan', {'expected_revision': snapshot['revision'], 'tasks': tasks,
                  'criteria': [{'id': 'all', 'description': 'all four squares are correct', 'kind': 'objective'}]})
    dispatched = call('dispatch')
    if dispatched.get('started_count') != 4:
        raise RuntimeError('not all four independent members started: ' + json.dumps(dispatched))
    deadline = time.monotonic() + 30
    while True:
        snapshot = call('overview', {'section': 'tasks'})
        if all(t['status'] == 'returned' for t in snapshot['tasks']):
            break
        if any(t['status'] in ('failed', 'interrupted') for t in snapshot['tasks']) or time.monotonic() > deadline:
            raise RuntimeError('member execution failed: ' + json.dumps(snapshot))
        call('wait', {'after_event': snapshot['last_event'], 'timeout_seconds': 2})
    for task in snapshot['tasks']:
        attempt = call('overview', {'section': 'attempts', 'task_id': task['id']})['attempts'][0]
        ref = {'message_id': attempt['handle']['message_id'], 'call_id': 'verify-' + task['id']}
        call('evidence', ref)
        current = call('overview')
        call('review', {'task_id': task['id'], 'expected_revision': current['revision'], 'verdict': 'accepted',
            'manifest_sha256': task['publication']['manifest_sha256'], 'note': 'checked actual command receipt',
            'criteria': [{'id': 'square', 'status': 'passed', 'reason': 'actual assertion passed', 'evidence': [ref]}]})
    evidence = command('verify-project',
        "import json; from pathlib import Path; rows=[json.loads(Path(f'member-{i}.json').read_text()) for i in range(4)]; "
        "assert [r['value'] for r in rows]==[0,1,4,9]; assert {r['provider'] for r in rows}=={'team_a','team_b'}; print('all verified')")
    publication = call('publish', {'summary': 'all four artifacts checked',
        'artifacts': [{'path': 'member-' + str(i) + '.json'} for i in range(4)], 'evidence': [evidence]})
    current = call('overview')
    manifest = publication['target_publication']['manifest_sha256']
    reviewed = call('review', {'expected_revision': current['revision'], 'verdict': 'accepted',
        'manifest_sha256': manifest, 'note': 'checked assembled artifacts',
        'criteria': [{'id': 'all', 'status': 'passed', 'reason': 'integration assertion passed', 'evidence': [evidence]}]})
    call('complete', {'expected_revision': reviewed['revision']})
    emit('result', text='TEAM_VERIFIED_COMPLETE', steps=9, usage={'output_tokens': 30})


if os.environ.get('MW_TEAM_RUNTIME_FIXTURE') == '1' and __name__ == '__main__':
    try:
        fake_worker()
    except Exception:
        import traceback
        traceback.print_exc(file=sys.stderr)
        raise
    raise SystemExit(0)

import http.client
from http.server import ThreadingHTTPServer
import tempfile
import threading
import unittest
from unittest.mock import patch
import server
import transport
from ai_platform.contracts.inference import MicuError

FIXTURE_MODELS = [{'id': 'fixture-model', 'capabilities': ['text', 'tools']}]
if '--serve-ui' in sys.argv:
    # The model picker lists reviewed ids only (since 2026-12-07); the browser fixture
    # needs one ordinary choice per source to leave team mode. Python tests keep one model.
    FIXTURE_MODELS.append({'id': 'gpt-6.2-astra', 'capabilities': ['text', 'tools']})


class TeamRuntimeIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='team-runtime-', dir=APP / 'tests')
        self.root = Path(self.temp.name)
        self.data = self.root / 'data'
        self.data.mkdir()
        self.workspace = self.root / 'project'
        self.workspace.mkdir()
        (self.data / 'providers.json').write_text(json.dumps({'schema_version': 1, 'providers': [
            {'id': name, 'label': name, 'protocol': 'chat_completions', 'base_url': 'https://synthetic.invalid/v1',
             'model': 'fixture-model', 'models': FIXTURE_MODELS,
             'auth': {'mode': 'none'}} for name in ('team_a', 'team_b')]}), encoding='utf-8')
        (self.data / 'memory_settings.json').write_text(json.dumps({'version': 1, 'auto_enabled': False,
            'semantic_enabled': False}), encoding='utf-8')
        self.env = patch.dict(os.environ, {'MW_TEAM_RUNTIME_FIXTURE': '1', 'PYTHONIOENCODING': 'utf-8'})
        self.env.start()
        self.app = server.Workbench(self.data, worker=Path(__file__))
        self.project = self.app.store.add_project('Synthetic team', self.workspace)
        self.chat = self.app.store.create_chat(self.project['id'], 'team_a', 'fixture-model')
        settings = self.app.team_routes.settings(self.project['id'])
        self.app.team_routes.save_settings({'revision': settings['revision'],
            'allowed_routes': ['team_a::fixture-model', 'team_b::fixture-model']}, self.project['id'])
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.daemon_threads = True
        self.httpd.app = self.app
        self.app.httpd = self.httpd
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        for run in list(self.app.runs.values()):
            if run['status'] == 'running':
                self.app.cancel(run['id'])
        deadline = time.monotonic() + 8
        while any(r['status'] == 'running' for r in self.app.runs.values()) and time.monotonic() < deadline:
            time.sleep(.02)
        for run in self.app.runs.values():
            process = run.get('process')
            if process and process.poll() is None:
                process.terminate()
                process.wait(timeout=5)
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)
        self.env.stop()
        with self.app.lock:
            pass
        self.temp.cleanup()

    def request(self, method, path, body=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=10)
        try:
            connection.request(method, path, None if body is None else json.dumps(body).encode(),
                               {'X-Workbench-Token': self.app.token, 'Content-Type': 'application/json'})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def send(self, text, mode='team', chat=None):
        code, result = self.request('POST', '/api/send', {'chat_id': (chat or self.chat)['id'],
            'provider': 'team_a', 'model': 'fixture-model', 'mode': mode, 'text': text})
        self.assertEqual(code, 200, result)
        return self.app.runs[result['run_id']]

    def wait(self, predicate, timeout=35):
        deadline = time.monotonic() + timeout
        while not predicate() and time.monotonic() < deadline:
            time.sleep(.03)
        self.assertTrue(predicate(), 'condition timed out')

    def test_cross_route_workers_communicate_publish_review_and_complete(self):
        run = self.send('TEAM_FULL')
        self.wait(lambda: run['status'] != 'running')
        self.assertEqual(run['status'], 'complete', run.get('final_content', run['events']))
        self.assertIn('TEAM_VERIFIED_COMPLETE', run.get('final_content', run['text']))
        code, response = self.request('GET', '/api/team?chat_id=' + self.chat['id'])
        self.assertEqual(code, 200, response)
        team = response['team']
        self.assertEqual(team['status'], 'completed')
        self.assertEqual(len(team['tasks']), 4)
        self.assertEqual({t['status'] for t in team['tasks']}, {'accepted'})
        self.assertEqual({a['route']['provider'] for t in team['tasks'] for a in t['attempts']}, {'team_a', 'team_b'})
        self.assertGreaterEqual(len(team['messages']), 5)
        self.assertEqual(len(team['publication']['artifacts']), 4)
        self.assertTrue(team['review']['current'])
        self.assertEqual(team['review']['verdict'], 'accepted')
        self.assertFalse(team.get('user_confirmed', False))
        self.assertEqual(self.app._executing_count(), 0)
        self.assertEqual(self.app.slots.exec_limit, server.EXEC_SLOTS)
        self.assertEqual(self.request('GET', '/api/chat?id=' + self.chat['id'])[1]['chat']['team']['id'], team['id'])

    def test_pause_resume_cancel_and_ordinary_capacity(self):
        coordinator = self.send('TEAM_IDLE')
        self.wait(lambda: coordinator.get('process') is not None)
        context = self.app.teams.context_for_chat(self.chat['id'], coordinator['id'])
        team = self.app.teams.get_for_chat(self.chat['id'])
        self.app.teams.call(context, 'plan', {'expected_revision': team['revision'], 'tasks': [
            {'id': 'hold-' + str(i), 'goal': 'Hold member', 'write_scope': ['hold-' + str(i) + '.started'],
             'criteria': [{'id': 'done', 'description': 'work is done', 'kind': 'judgment'}]} for i in range(4)]})
        self.assertEqual(self.request('POST', '/api/team', {'chat_id': self.chat['id'], 'action': 'pause'})[0], 200)
        with self.assertRaises(ValueError):
            self.app.teams.call(context, 'dispatch', {})
        self.assertEqual(self.request('POST', '/api/team', {'chat_id': self.chat['id'], 'action': 'resume'})[0], 200)
        result = self.app.teams.call(context, 'dispatch', {})
        self.assertEqual(result['started_count'], 4)
        self.wait(lambda: len(list(self.workspace.glob('hold-*.started'))) == 4)
        self.assertEqual(self.app._executing_count(), 0, 'team workers bypass fixed ordinary slots')
        ordinary = []
        for i in range(server.EXEC_SLOTS):
            chat = self.app.store.create_chat(self.project['id'], 'team_a', 'fixture-model')
            ordinary.append(self.send('ORDINARY_HOLD', mode='chat', chat=chat))
        extra = self.app.store.create_chat(self.project['id'], 'team_a', 'fixture-model')
        code, result = self.request('POST', '/api/send', {'chat_id': extra['id'], 'provider': 'team_a',
            'model': 'fixture-model', 'mode': 'chat', 'text': 'extra'})
        self.assertEqual(code, 400, result)
        self.assertIn('最多同时运行', result['error'])
        code, result = self.request('POST', '/api/team', {'chat_id': self.chat['id'], 'action': 'cancel'})
        self.assertEqual(code, 200, result)
        self.wait(lambda: all(self.app.runs[a['handle']['run_id']]['status'] != 'running'
            for t in self.app.teams.get_for_chat(self.chat['id'])['tasks'] for a in t['attempts']))
        team = self.app.teams.tick(team['id'])
        self.assertEqual(team['status'], 'cancelled')
        self.assertEqual(len(list(self.workspace.glob('hold-*.started'))), 4, 'cancel retains existing results')
        (self.workspace / 'ordinary-release').write_text('release')
        (self.workspace / 'coordinator-release').write_text('release')
        self.wait(lambda: all(r['status'] != 'running' for r in [coordinator, *ordinary]))

    def test_team_media_validation_does_not_use_declared_capability_gate(self):
        messages = [{'role': 'user', 'content': [{'type': 'image', 'mime': 'image/png',
            'data': 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a4ZkAAAAASUVORK5CYII='}]}]
        metadata = {'id': 'unknown-alias', 'image_input': False, 'capabilities': ['text_only']}
        transport.validate_media_input(messages, 'unknown-alias', metadata, allow_unverified=True)
        with self.assertRaises(MicuError):
            transport.validate_media_input(messages, 'unknown-alias', metadata)


if __name__ == '__main__':
    if '--serve-ui' in sys.argv:
        fixture = TeamRuntimeIntegrationTests('test_cross_route_workers_communicate_publish_review_and_complete')
        fixture.setUp()
        try:
            print(json.dumps({'port': fixture.httpd.server_port, 'token': fixture.app.token,
                'chat_id': fixture.chat['id'], 'project_id': fixture.project['id']}), flush=True)
            sys.stdin.readline()
        finally:
            fixture.tearDown()
    else:
        unittest.main()
