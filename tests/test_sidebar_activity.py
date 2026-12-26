"""Durable sidebar state and auxiliary chat classification, without model calls."""
import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401
import auxiliary_chats as aux
import providers
import server
from store import Store
import transport


class SidebarActivityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='mw-sidebar-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.data = self.root / 'data'
        self.store = Store(self.data)
        self.project = self.store.add_project('Main', self.root)['id']
        self.chat = self.create()

    def create(self, project=None, **kwargs):
        return self.store.create_chat(project or self.project, 'fixture', 'test-model', **kwargs)['id']

    def finish(self, chat, status='complete', **kwargs):
        msg = self.store.add_message(chat, 'assistant', '', status='pending', **kwargs)
        self.store.update_message(msg['id'], content='fixture result', status=status)
        return msg['id']

    def test_upgrade_does_not_mark_history_unread(self):
        for status in ('complete', 'error', 'cancelled'):
            self.finish(self.create(), status)
        pending = self.store.add_message(self.chat, 'assistant', '', status='pending')
        # Simulate the pre-upgrade schema with several completed chats and one live turn.
        with self.store._connection() as db:
            for field in ('subagent', 'pinned_at', 'unread_message_id'):
                db.execute('ALTER TABLE chats DROP COLUMN ' + field)
        reopened = Store(self.data)
        self.assertEqual(reopened.sidebar()['items'], [])
        reopened.update_message(pending['id'], 'ready', 'complete')
        self.assertEqual([r['id'] for r in reopened.sidebar()['items']], [self.chat])

    def test_only_unseen_results_survive_restart_and_stale_acknowledgements(self):
        self.store.add_message(self.chat, 'assistant', 'imported history')
        self.finish(self.chat, 'cancelled')
        pending = self.store.add_message(self.chat, 'assistant', '', status='pending')
        self.store.update_message(pending['id'], 'progress', 'streaming')
        self.assertFalse(self.store.sidebar()['items'])
        self.store.update_message(pending['id'], 'success', 'complete')
        other_window = Store(self.data)
        first, = other_window.sidebar()['items']
        self.assertEqual((first['id'], first['unread_message_id'], first['result_status']),
                         (self.chat, pending['id'], 'complete'))
        self.assertNotIn('messages', first)
        second = self.finish(self.chat, 'error')
        other_window.sidebar_action(self.chat, 'seen', first['unread_message_id'])
        latest, = Store(self.data).sidebar()['items']
        self.assertEqual((latest['unread_message_id'], latest['result_status']), (second, 'error'))
        other_window.sidebar_action(self.chat, 'seen', second)
        # Refreshing a completed row or replaying its receipt cannot resurrect the dot.
        self.store.update_message(second, 'correction', 'error')
        other_window.sidebar_action(self.chat, 'seen', second)
        self.assertEqual(Store(self.data).sidebar()['items'], [])

    def test_manual_pin_and_attention_are_independent_and_preserve_recency(self):
        mid = self.finish(self.chat)
        before = self.store.chat_header(self.chat)['updated_at']
        self.store.sidebar_action(self.chat, 'pin')
        self.store.sidebar_action(self.chat, 'seen', mid)
        pinned, = Store(self.data).sidebar()['items']
        self.assertTrue(pinned['pinned_at'])
        self.assertFalse(pinned['unread_message_id'])
        self.store.sidebar_action(self.chat, 'unpin')
        self.assertFalse(self.store.sidebar()['items'])
        self.assertEqual(self.store.chat_header(self.chat)['updated_at'], before)
        again = self.finish(self.chat)
        self.store.sidebar_action(self.chat, 'pin')
        self.store.sidebar_action(self.chat, 'unpin')
        self.assertEqual(self.store.sidebar()['items'][0]['unread_message_id'], again)

    def test_archives_delegations_and_auxiliary_projects_stay_out_of_attention(self):
        aux_project = self.store.auxiliary_project(self.project, 'review')['id']
        aux_chat = self.create(aux_project)
        delegated = self.create(origin='delegation')
        external = self.create(subagent=True)
        self.store.update_chat(self.chat, archived=True)
        for target in (self.chat, aux_chat, delegated, external):
            with self.subTest(chat=target):
                self.finish(target)
                with self.assertRaises(ValueError):
                    self.store.sidebar_action(target, 'pin')
                self.assertFalse(self.store.chat_header(target)['unread_message_id'])
        self.assertEqual(self.store.sidebar()['items'], [])
        self.assertEqual(self.store.recent_chats()['chats'], [])
        self.store.update_chat(self.chat, archived=False)
        self.store.sidebar_action(self.chat, 'pin')
        self.store.update_project(self.project, archived=True)
        self.finish(self.chat)
        self.assertFalse(self.store.chat_header(self.chat)['unread_message_id'])
        self.assertEqual(self.store.sidebar()['items'], [])

    def test_explicit_filing_not_title_matching_and_reversible(self):
        chat = self.create(title='受本人授权的示例')
        self.finish(chat)
        self.store.sidebar_action(chat, 'pin')
        before = self.store.get_chat(chat)
        self.assertEqual(self.store.recent_chats(query='受本人授权')['chats'][0]['id'], chat)
        self.store.sidebar_action(chat, 'file')
        self.assertFalse(self.store.sidebar()['items'])
        self.assertEqual(self.store.sidebar()['subagents'][self.project], 1)
        self.assertFalse(self.store.recent_chats(query='受本人授权')['chats'])
        self.assertEqual(aux.list_for_chat(self.store, self.chat), [])
        self.store.sidebar_action(chat, 'restore')
        after = self.store.get_chat(chat)
        for key in ('messages', 'project_id', 'updated_at', 'origin', 'title'):
            self.assertEqual(after[key], before[key])
        self.assertFalse(after['subagent'])
        self.assertFalse(self.store.sidebar()['items'])

    def start_http(self):
        self.addCleanup(setattr, providers, '_DATA', providers._DATA)
        self.app = server.Workbench(self.data, worker=Path(__file__))
        self.store = self.app.store
        httpd = server.WorkbenchHTTPServer(('127.0.0.1', 0), server.Handler)
        httpd.app = self.app
        self.app.httpd = httpd
        self.addCleanup(httpd.server_close)
        thread = threading.Thread(target=httpd.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(httpd.shutdown)

    def api(self, route, body=None, *, stamp=None, auth=True, expected=200):
        headers = {'Content-Type': 'application/json'}
        if auth:
            headers['X-Workbench-Token'] = self.app.token
        if stamp:
            headers[aux.HEADER] = stamp
        conn = http.client.HTTPConnection('127.0.0.1', self.app.httpd.server_port, timeout=5)
        try:
            payload = json.dumps(body).encode() if body is not None else None
            conn.request('POST' if body is not None else 'GET', route, payload, headers)
            response = conn.getresponse()
            data = json.loads(response.read())
            self.assertEqual(response.status, expected, data)
            return data
        finally:
            conn.close()

    def test_sidebar_http_is_opt_in_and_authenticated(self):
        self.start_http()
        active = '/api/runs/active?sidebar=1'
        self.api(active, auth=False, expected=401)
        self.assertNotIn('sidebar', self.api('/api/runs/active'))
        mid = self.finish(self.chat)
        self.api('/api/chat/sidebar', {'id': self.chat, 'action': 'pin'})
        result, = self.api(active)['sidebar']['items']
        self.assertTrue(result['pinned_at'])
        self.assertEqual(result['unread_message_id'], mid)
        self.api('/api/chat/sidebar', {'id': self.chat, 'action': 'seen'}, expected=400)
        self.api('/api/chat/sidebar', {'id': self.chat, 'action': 'seen', 'message_id': mid})
        self.api('/api/chat/sidebar', {'id': self.chat, 'action': 'unpin'})
        self.assertFalse(self.api(active)['sidebar']['items'])

    def test_same_project_worker_uses_live_parent_but_external_has_no_parent(self):
        self.start_http()
        turn = self.store.add_message(self.chat, 'assistant', '', status='pending')
        parent = dict(id=uuid.uuid4().hex, mode='full', status='running', chat_id=self.chat,
                      message_id=turn['id'], project_id=self.project)
        self.app.runs[parent['id']] = parent
        env = {}
        aux.worker_environment(env, self.app.token, parent)
        body = dict(project_id=self.project, provider='fixture', model='test-model', subagent=True)
        with patch.object(transport, 'providers', return_value=[{'id': 'fixture'}]):
            external = self.api('/api/chats', body)['chat']
            self.assertFalse(aux.list_for_chat(self.store, self.chat))
            child = self.api('/api/chats', body, stamp=env[aux.ENV])['chat']
        self.assertEqual((external['subagent'], child['subagent']), ('external', 'worker'))
        query = '/api/chats?project_id=' + self.project
        self.assertEqual([r['id'] for r in self.api(query)['chats']], [self.chat])
        self.assertEqual({r['id'] for r in self.api(query + '&subagents=1')['chats']},
                         {external['id'], child['id']})
        for candidate in (external, child):
            rid = uuid.uuid4().hex
            self.app.runs[rid] = dict(id=rid, chat_id=candidate['id'], status='running')
        active = self.api('/api/runs/active?sidebar=1')
        self.assertEqual([r['id'] for r in active['runs']], [self.chat])
        self.assertEqual(active['sidebar']['subagents'][self.project], 2)
        self.api('/api/chat/sidebar', {'id': external['id'], 'action': 'restore'}, expected=400)
        self.app.runs.clear()
        mid = self.finish(child['id'], auxiliary_parent=(self.chat, turn['id']))
        self.finish(external['id'])
        self.assertFalse(self.store.sidebar()['items'])
        self.store.update_message(turn['id'], 'done', 'complete')
        links = aux.list_for_chat(Store(self.data), self.chat)
        self.assertEqual([(r['parent_message_id'], r['child_chat_id'], r['child_message_id']) for r in links],
                         [(turn['id'], child['id'], mid)])
        self.assertEqual([r['id'] for r in self.store.sidebar()['items']], [self.chat])
        self.api('/api/chat/sidebar', {'id': child['id'], 'action': 'restore'}, expected=400)
        dest = self.root / 'destination'
        dest.mkdir()
        target = self.store.add_project('Destination',dest)
        self.api('/api/chat/move', {'id': self.chat, 'project_id': target['id'],
                                    'expected_project_id': self.project})
        self.assertEqual(aux.list_for_chat(self.store,self.chat),links)

    def test_worker_marker_cannot_link_an_unrelated_project_or_stale_turn(self):
        self.start_http()
        other = self.root / 'other'
        other.mkdir()
        other_id = self.store.add_project('Other', other)['id']
        msg = self.store.add_message(self.chat, 'assistant', '', status='streaming')
        parent = dict(id=uuid.uuid4().hex, mode='full', status='running', chat_id=self.chat,
                      message_id=msg['id'], project_id=self.project)
        self.app.runs[parent['id']] = parent
        env = {}
        aux.worker_environment(env, self.app.token, parent)
        body = dict(provider='fixture', model='test-model', subagent=True)
        with patch.object(transport, 'providers', return_value=[{'id': 'fixture'}]):
            foreign = self.api('/api/chats', dict(body, project_id=other_id), stamp=env[aux.ENV])['chat']
            parent['status'] = 'complete'
            stale = self.api('/api/chats', dict(body, project_id=self.project), stamp=env[aux.ENV])['chat']
        self.assertEqual((foreign['subagent'], stale['subagent']), ('external', 'external'))
        self.assertFalse(aux.list_for_chat(self.store, self.chat))
        with self.store._connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM auxiliary_invocations').fetchone()[0], 0)
