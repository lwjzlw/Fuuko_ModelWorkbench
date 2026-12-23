"""Local-only auxiliary ownership tests with a real CLI and a synthetic worker."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths
import auxiliary_chats as aux
import director
import mw
import server
import transport
from store import Store


def fake_worker():
    request = json.load(sys.stdin)
    task = request['messages'][-1]['content']
    data = Path(request['data_dir'])
    if task == 'parent':
        command = [sys.executable, '-B', str(ROOT / 'mw.py'), '--no-start', '--data-dir', str(data)]
        child = subprocess.check_output(command + ['new', '-p', request['project_id'], '--aux', 'review',
                                                  '--provider', 'fixture', '-m', 'fixture-model'],
                                        timeout=15, text=True).strip()
        subprocess.check_output(command + ['send', '-c', child, '--mode', 'chat', 'child'],
                                timeout=20, text=True)
        answer = child
    else:
        if task == 'child':
            (data / 'child-started').touch()
            deadline = time.monotonic() + 15
            while not (data / 'release').exists() and time.monotonic() < deadline:
                time.sleep(.03)
        answer = 'answer' if aux.ENV not in os.environ else 'inherited stale parent'
    print(json.dumps({'type': 'result', 'text': answer}), flush=True)


class AuxiliaryChatTests(unittest.TestCase):
    def setUp(self):
        worker_env = patch.dict(os.environ, {'MW_AUXILIARY_TEST_WORKER': '1'})
        worker_env.start()
        self.addCleanup(worker_env.stop)
        temp = tempfile.TemporaryDirectory(prefix='auxiliary-links-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.data = self.root / 'data'
        self.app = server.Workbench(self.data, worker=Path(__file__))
        self.store = self.app.store
        self.main = self.store.add_project('Main', self.root)
        self.child_project = self.store.auxiliary_project(self.main['id'], 'review')
        self.selection = dict(provider='fixture', model='fixture-model')
        self.owner = self.store.create_chat(self.main['id'], **self.selection)
        self.sibling = self.store.create_chat(self.main['id'], **self.selection)
        self.httpd = server.WorkbenchHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.app = self.app
        self.app.httpd = self.httpd
        thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.addCleanup(self._release)
        (self.data / 'session.json').write_text(json.dumps({'port': self.httpd.server_port, 'token': self.app.token,
                                                          'pid': os.getpid()}), encoding='utf-8')
        self.cli = mw.Client(self.data, autostart=False)
        self.director = director.Client(self.httpd.server_port, self.app.token)
        providers = patch.object(transport, 'providers', return_value=[
            {'id': 'fixture', 'name': 'fixture', 'configured': True, 'models': [{'id': 'fixture-model'}]}])
        providers.start()
        self.addCleanup(providers.stop)

    def _release(self):
        (self.data / 'release').touch()
        deadline = time.monotonic() + 20
        while any('process' in r and r['status'] == 'running' for r in list(self.app.runs.values())):
            if time.monotonic() > deadline:
                self.fail('synthetic worker did not exit')
            time.sleep(.03)

    def rows(self, chat=None):
        return self.cli.get('/api/auxiliary-chats', {'chat_id': (chat or self.owner)['id']})['rows']

    def parent(self, owner=None):
        chat_id = (owner or self.owner)['id']
        message = self.store.add_message(chat_id, 'assistant', '', status='pending')
        run = dict(id=uuid.uuid4().hex, chat_id=chat_id, message_id=message['id'], mode='full',
                   status='running', cancel=False)
        self.app.runs[run['id']] = run
        env = {}
        aux.worker_environment(env, self.app.token, run)
        return run, env

    def test_full_worker_starts_mw_new_and_send_with_live_and_persistent_results(self):
        sent = self.app.send(dict(self.selection, text='parent', mode='full', chat_id=self.owner['id']))
        run = self.app.runs[sent['run_id']]
        deadline = time.monotonic() + 20
        while run['status'] == 'running' and not (self.data / 'child-started').exists() and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertTrue((self.data / 'child-started').exists(), run.get('text'))
        row, = self.rows()
        self.assertEqual((row['source'], row['status'], row['parent_message_id']),
                         ('worker', 'running', run['message_id']))
        self.assertNotIn('text', row)
        self.assertEqual(self.rows(self.sibling), [])
        self._release()
        self.assertEqual(run['status'], 'complete')
        saved, = aux.list_for_chat(Store(self.data), self.owner['id'])
        self.assertEqual((saved['status'], saved['child_chat_id']), ('complete', run['text']))
        self.assertEqual(self.store.get_chat(saved['child_chat_id'])['messages'][-1]['content'], 'answer')
        self.assertEqual(self.cli.get('/api/runs/active')['runs'], [])

    def test_director_reuses_a_child_without_overwriting_an_earlier_parent_turn(self):
        first, env = self.parent()
        with patch.dict(os.environ, env):
            child = self.director.request('/api/chats', dict(self.selection, project_id=self.child_project['id']))['chat']
            self.assertEqual(self.rows()[0]['status'], 'created')
            body = dict(self.selection, chat_id=child['id'], mode='chat', text='one')
            self.director.request('/api/send', body)
            self._release()
        first['status'] = 'complete'
        self.store.update_message(first['message_id'], content='done', status='complete')
        second, other = self.parent()
        with patch.dict(os.environ, other):
            self.director.request('/api/send', dict(body, text='two'))
            self._release()
        rows = self.rows()
        self.assertEqual([row['parent_message_id'] for row in rows], [first['message_id'], second['message_id']])
        self.assertNotEqual(rows[0]['child_message_id'], rows[1]['child_message_id'])
        self.assertTrue(all(row['status'] == 'complete' for row in rows))
        self.store.move_chat(child['id'], self.main['id'])
        self.assertEqual(self.rows(), [])

    def test_normal_foreign_forged_and_expired_calls_do_not_create_links(self):
        parent, env = self.parent()
        foreign = self.root / 'other'
        foreign.mkdir()
        other = self.store.add_project('unrelated', foreign)
        body = dict(self.selection, project_id=self.main['id'])
        with patch.dict(os.environ, env):
            self.cli.post('/api/chats', body)
            self.cli.post('/api/chats', dict(body, project_id=other['id'], auxiliary='review'))
            self.assertFalse(aux.client_headers('/api/chat'))
        with patch.dict(os.environ, {aux.ENV: parent['id'] + '.' + '0' * 64}):
            self.cli.post('/api/chats', dict(body, auxiliary='review'))
        parent['status'] = 'complete'
        with patch.dict(os.environ, env):
            self.cli.post('/api/chats', dict(body, auxiliary='review'))
        self.assertEqual(self.rows(), [])

    def test_a_create_alone_never_claims_another_turn_and_client_marker_expires(self):
        parent, env = self.parent()
        body = dict(self.selection, project_id=self.child_project['id'])
        with patch.dict(os.environ, env):
            child = self.cli.post('/api/chats', body)['chat']
        self.store.update_message(parent['message_id'], content='done', status='complete')
        parent['status'] = 'complete'
        next_parent, next_env = self.parent(self.sibling)
        with patch.dict(os.environ, next_env):
            self.cli.post('/api/send', dict(self.selection, chat_id=child['id'], text='unrelated', mode='chat'))
        self._release()
        first, = self.rows()
        self.assertEqual((first['status'], first['child_message_id']), ('created', None))
        self.assertEqual(self.rows(self.sibling)[0]['status'], 'complete')
        replacement = server.Workbench(self.data, worker=Path(__file__))
        replacement.runs[next_parent['id']] = next_parent
        self.assertIsNone(aux.active_parent(replacement, next_env[aux.ENV]))
        replacement.token = self.app.token
        self.assertEqual(aux.active_parent(replacement, next_env[aux.ENV]),
                         (self.sibling['id'], next_parent['message_id']))
        next_parent['cancel'] = True
        self.assertIsNone(aux.active_parent(replacement, next_env[aux.ENV]))

    def test_history_needs_a_successful_explicit_creation_receipt_with_matching_time(self):
        parent, _ = self.parent()
        false, _ = self.parent(self.sibling)
        chat = self.store.create_chat(self.child_project['id'], **self.selection)
        answer = self.store.add_message(chat['id'], 'assistant', 'first', **self.selection)
        from datetime import datetime
        started = int(datetime.fromisoformat(chat['created_at'].replace('Z', '+00:00')).timestamp() * 1000)
        result = dict(type='commandExecution', status='completed', exitCode=0, command='python mw.py --no-start new --aux qa',
                      startedAtMs=started-100, completedAtMs=started+100, aggregatedOutput=chat['id']+'\n')
        def tool(**changes):
            return dict(name='codex_commandExecution', status='complete', arguments={}, result=dict(result, **changes))
        self.store.save_tools(parent['message_id'], [tool()])
        self.store.update_message(parent['message_id'], content='done', status='complete')
        self.store.save_tools(false['message_id'], [tool(command='mw send --chat '+chat['id']),
                                                   tool(aggregatedOutput='mentioned '+chat['id']),
                                                   tool(command='mw new --aux qa; echo '+chat['id']),
                                                   tool(exitCode=1), tool(completedAtMs=started-50)])
        self.store.update_message(false['message_id'], content='done', status='complete')
        self.store.add_message(chat['id'], 'assistant', 'later unrelated', status='error', **self.selection)
        self.assertEqual(self.rows(self.sibling), [])
        before = aux._historical_links.cache_info()
        evidence, = self.rows()
        self.assertEqual((evidence['source'], evidence['child_chat_id']), ('receipt', chat['id']))
        self.assertEqual((evidence['child_message_id'], evidence['status']), (answer['id'], 'complete'))
        self.assertEqual(self.rows(), [evidence])
        self.assertGreater(aux._historical_links.cache_info().hits, before.hits)
        with self.store._connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM auxiliary_invocations').fetchone()[0], 0)


if __name__ == '__main__':
    if os.environ.get('MW_AUXILIARY_TEST_WORKER'):
        fake_worker()
    else:
        unittest.main()
