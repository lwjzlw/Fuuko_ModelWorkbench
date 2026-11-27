"""Organization invariants and HTTP contracts, using synthetic isolated databases only."""
import concurrent.futures
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from store import Store
from organization_store import OrganizationError, OrganizationStore, STATES, evidence_path


class OrganizationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-organization-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = Store(self.root / 'data')
        for name in ('alpha', 'beta'):
            directory = self.root / name
            directory.mkdir()
            setattr(self, name, self.store.add_project(name, directory))
        self.org = self.store.organization
        self.chat = self.store.create_chat(self.alpha['id'], 'synthetic', 'exact', 'Human Alpha')
        self.other = self.store.create_chat(self.beta['id'], 'synthetic', 'exact')
        self.child = self.store.create_chat(self.alpha['id'], 'synthetic', 'exact', origin='delegation')
        self.service = SimpleNamespace(list_for_chat=lambda chat_id: [])

    def create(self, **fields):
        return self.org.create({'project_id': self.alpha['id'], 'title': 'Task', **fields})

    def mutate(self, method, item, **fields):
        return getattr(self.org, method)({'id': item['id'], 'revision': item['revision'], **fields})

    def detail(self, item):
        return self.org.detail(item['id'], self.service)

    def test_defaults_no_backfill_legacy_preserved(self):
        label = self.store.set_chat_attribution(self.chat['id'], '任意旧标签', '旧备注')
        self.assertEqual(self.org.list(), {'items': [], 'next_offset': None})
        rows = self.org.unclassified(project_id=self.alpha['id'])['chats']
        self.assertEqual([r['id'] for r in rows], [self.chat['id']])
        self.assertEqual(rows[0]['legacy_attribution'], label)
        item = self.create()
        self.assertEqual(item['revision'], 1)
        self.assertEqual(item['state'], 'triage')
        self.assertEqual(item['evidence_label'], '未登记证据')
        self.assertIs(item['archived'], False)
        self.assertEqual(self.store.chat_attribution(self.chat['id']), label)
        self.assertEqual(self.store.get_chat(self.chat['id'])['attribution'], label)

    def test_for_chat_is_read_only_scoped_and_tracks_links(self):
        self.assertEqual(self.org.for_chat(self.chat['id']), {'item': None})
        self.assertEqual(self.org.for_chat(self.child['id']), {'item': None})
        with self.assertRaises(OrganizationError) as missing:
            self.org.for_chat('0' * 32)
        self.assertEqual(missing.exception.status, 404)
        item = self.create(next_action='Next', waiting_on='Review')
        item = self.mutate('chat', item, chat_id=self.chat['id'], primary=True)
        self.assertEqual(self.org.for_chat(self.chat['id']), {'item': item})
        self.assertEqual(self.org.for_chat(self.other['id']), {'item': None})
        before = self.detail(item)
        self.org.for_chat(self.chat['id'])
        self.assertEqual(self.detail(item), before)
        item = self.mutate('update', item, archived=True)
        self.assertEqual(self.org.for_chat(self.chat['id']), {'item': item})
        item = self.mutate('chat', item, chat_id=self.chat['id'], remove=True)
        self.assertEqual(self.org.for_chat(self.chat['id']), {'item': None})
        # Defensive project guard even against an inconsistent legacy/manual link.
        with self.store._connection() as db:
            db.execute('INSERT INTO organization_chats VALUES (?,?,?,?)',
                       (self.other['id'], item['id'], 0, item['updated_at']))
        self.assertEqual(self.org.for_chat(self.other['id']), {'item': None})

    def test_state_done_result_archive_restore_and_undo(self):
        item = self.create()
        with self.assertRaises(OrganizationError):
            self.mutate('update', item, state='done')
        for state in STATES:
            item = self.mutate('update', item, state=state, result='用户登记结果' if state == 'done' else '')
        self.assertEqual(item['evidence_count'], 0)
        previous = self.detail(item)['history'][0]
        item = self.mutate('update', item, archived=True)
        self.assertFalse(self.org.list()['items'])
        self.assertEqual(len(self.org.list(archived=True)['items']), 1)
        latest = self.detail(item)['history'][0]
        with self.assertRaises(OrganizationError):
            self.mutate('undo', item, event_id=previous['id'])
        item = self.mutate('undo', item, event_id=latest['id'])
        self.assertFalse(item['archived'])
        history = self.detail(item)['history']
        self.assertEqual(history[0]['undoes_event_id'], latest['id'])
        self.assertEqual(history[0]['actor'], 'user')
        self.assertTrue(history[0]['can_undo'])
        self.assertEqual(history[0]['before']['item']['archived'], 1)
        self.assertEqual(history[0]['after']['item']['archived'], 0)

    def test_chat_project_origin_exclusivity_primary_and_undo(self):
        item, second = self.create(), self.create(title='Second')
        for chat in (self.other, self.child):
            with self.assertRaises(OrganizationError):
                self.mutate('chat', item, chat_id=chat['id'])
        item = self.mutate('chat', item, chat_id=self.chat['id'], primary=True)
        self.assertEqual(item['primary_chat_id'], self.chat['id'])
        self.assertEqual(item['chat_count'], 1)
        with self.assertRaises(OrganizationError):
            self.mutate('chat', second, chat_id=self.chat['id'])
        extra = self.store.create_chat(self.alpha['id'], 'synthetic', 'exact')
        item = self.mutate('chat', item, chat_id=extra['id'], primary=True)
        self.assertEqual(item['primary_chat_id'], extra['id'])
        item = self.mutate('undo', item, event_id=self.detail(item)['history'][0]['id'])
        self.assertEqual(item['primary_chat_id'], self.chat['id'])
        linked = self.detail(item)['chats'][0]
        self.assertTrue(linked['primary'])
        self.assertEqual(linked['link'], {'project_id': self.alpha['id'], 'chat_id': self.chat['id']})
        item = self.mutate('chat', item, chat_id=self.chat['id'], remove=True)
        event = self.detail(item)['history'][0]
        self.mutate('chat', second, chat_id=self.chat['id'])
        with self.assertRaises(OrganizationError) as caught:
            self.mutate('undo', item, event_id=event['id'])
        self.assertEqual(caught.exception.code, 'chat_assigned')
        self.assertEqual(self.detail(item)['item']['revision'], item['revision'])
        with self.store._connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM chat_links').fetchone()[0], 0)

    def test_evidence_soft_delete_restore_and_no_file_access(self):
        item = self.create()
        item = self.mutate('chat', item, chat_id=self.chat['id'])
        message = self.store.add_message(self.chat['id'], 'user', 'Verbatim original')
        with patch.object(Path, 'open', side_effect=AssertionError('must not read file')):
            item = self.mutate('evidence', item, title='Report', path='work/missing/report.txt',
                               kind='run', run_id=uuid.uuid4().hex, message_id=message['id'])
        detail = self.detail(item)
        ref = detail['evidence'][0]
        self.assertEqual(ref['verification'], 'unverified')
        self.assertEqual(ref['chat_id'], self.chat['id'])
        self.assertEqual(item['evidence_count'], 1)
        self.assertEqual(item['state'], 'triage')
        item = self.mutate('evidence', item, evidence_id=ref['id'], verification='verified', note='用户登记核验')
        item = self.mutate('evidence', item, evidence_id=ref['id'], remove=True)
        self.assertEqual(item['evidence_count'], 0)
        self.assertTrue(self.detail(item)['evidence'][0]['deleted'])
        item = self.mutate('undo', item, event_id=self.detail(item)['history'][0]['id'])
        restored = self.detail(item)['evidence'][0]
        self.assertFalse(restored['deleted'])
        self.assertEqual(restored['verification'], 'verified')
        self.assertEqual(self.store.get_chat(self.chat['id'])['messages'][0]['content'], 'Verbatim original')

    def test_unsafe_paths_and_reference_scope(self):
        for path in ('/outside', r'C:\outside', 'C:relative', r'\\host\share', '../escape',
                     'a/../b', 'a//b', './b', 'a/.SSH/id', '.env', 'a/secrets/data',
                     'a/auth.json', 'a/key.pem', 'a/credentials./x', 'a/report:stream', 'a/./b'):
            with self.subTest(path=path), self.assertRaises(OrganizationError):
                evidence_path(path)
        self.assertEqual(evidence_path(r'work\batch\report.txt'), 'work/batch/report.txt')
        item = self.create()
        message = self.store.add_message(self.other['id'], 'user', 'Other project')
        with self.assertRaises(OrganizationError):
            self.mutate('evidence', item, title='x', path='ok.txt', message_id=message['id'])

    def test_strict_fields_and_revision_concurrency(self):
        item = self.create()
        for fields in ({'unknown': 1}, {'title': None}, {'archived': 1}, {'state': []}, {'result': 'x'*16001}):
            with self.assertRaises(OrganizationError):
                self.mutate('update', item, **fields)
        with self.assertRaises(OrganizationError):
            self.org.update({'id': item['id'], 'revision': True, 'title': 'x'})
        def edit(title):
            try:
                return self.mutate('update', item, title=title)
            except OrganizationError as error:
                return error
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            results = list(pool.map(edit, ('A', 'B')))
        self.assertEqual(sum(isinstance(r, dict) for r in results), 1)
        errors = [r for r in results if isinstance(r, OrganizationError)]
        self.assertEqual(errors[0].code, 'revision')
        detail = self.detail(item)
        self.assertEqual(detail['item']['revision'], 2)
        self.assertEqual(len(detail['history']), 2)
        with self.assertRaises(OrganizationError):
            self.org.undo({'id': item['id'], 'revision': 1, 'event_id': detail['history'][0]['id']})

    def test_filters_paging_summary_and_delegation_failures(self):
        self.create(title='Needle one', state='active', workstream='Backend')
        self.create(title='Needle two', state='active')
        self.create(title='Archived', archived=True)
        self.org.create({'project_id': self.beta['id'], 'title': 'Other', 'state': 'blocked'})
        page = self.org.list(project_id=self.alpha['id'], state='active', query='needle', limit=1)
        self.assertEqual(page['next_offset'], 1)
        page2 = self.org.list(project_id=self.alpha['id'], state='active', query='needle', limit=1, offset=1)
        self.assertIsNone(page2['next_offset'])
        self.assertNotEqual(page['items'][0]['id'], page2['items'][0]['id'])
        self.assertEqual(page['items'][0]['project_name'], 'alpha')
        summary = self.org.summary(self.alpha['id'], self.service)
        self.assertEqual(summary['state_counts']['active'], 2)
        self.assertEqual(summary['state_counts']['blocked'], 0)
        self.assertEqual(summary['archived_count'], 1)
        self.assertEqual(summary['unclassified_count'], 1)
        service = Mock()
        service.list_for_chat.return_value = [{'id': 'delegate', 'status': 'returned', 'delivery_state': 'pending', 'parent_acceptance': 'unreviewed', 'review': {'verdict': 'needs_revision'}}]
        projection = self.org.summary(self.alpha['id'], service)['delegations']
        self.assertTrue(projection['available'])
        self.assertEqual(projection['items'][0]['status'], 'returned')
        self.assertEqual(projection['items'][0]['delivery_state'], 'pending')
        self.assertEqual(projection['items'][0]['parent_acceptance'], 'unreviewed')
        self.assertEqual(projection['items'][0]['review']['verdict'], 'needs_revision')
        self.assertTrue(projection['items'][0]['read_only'])
        service.list_for_chat.side_effect = RuntimeError('synthetic cross-db failure')
        failed = self.org.summary(self.alpha['id'], service)['delegations']
        self.assertFalse(failed['available'])
        self.assertEqual(failed['error']['code'], 'delegations_unavailable')
        for limit, offset in ((0, 0), (101, 0), (1, -1), (True, 0), (1, 1000001)):
            with self.assertRaises(OrganizationError):
                self.org.list(limit=limit, offset=offset)
        unclassified = self.org.unclassified(limit=1)
        self.assertEqual(unclassified['next_offset'], 1)
        self.assertEqual(len(self.org.unclassified(limit=1, offset=1)['chats']), 1)

    def test_migrate_real_v8_schema_copy_preserves_every_message_and_legacy(self):
        # The untouched base Store initializer builds the actual v8 schema;
        # suppress only the new extension, not by editing user_version on v9.
        # No external snapshot or production data is required to run this test.
        old_root = self.root / 'old'
        with patch('organization_store.OrganizationStore'):
            old = Store(old_root)
        with old._connection() as db:
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='organization_items'").fetchone())
        project = old.add_project('legacy', self.root / 'alpha')
        chat = old.create_chat(project['id'], 'synthetic', 'exact')
        for role, content in (('user', '原始问题 😀'), ('assistant', '原始结果\n第二行')):
            old.add_message(chat['id'], role, content)
        old.set_chat_attribution(chat['id'], 'legacy-custom-label', 'retain verbatim')
        with old._connection() as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 8)
            before = [tuple(r) for r in db.execute('SELECT * FROM messages ORDER BY sequence')]
            chats_before = [tuple(r) for r in db.execute('SELECT * FROM chats')]
            label_before = [tuple(r) for r in db.execute('SELECT * FROM chat_attribution')]
        clone = self.root / 'old-copy'
        clone.mkdir()
        from contextlib import closing
        with closing(sqlite3.connect(old.db_path)) as source, closing(sqlite3.connect(clone / 'workbench.sqlite3')) as destination:
            source.backup(destination)
        upgraded = Store(clone)
        with upgraded._connection() as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 10)
            self.assertEqual([tuple(r) for r in db.execute('SELECT * FROM messages ORDER BY sequence')], before)
            self.assertEqual([tuple(r) for r in db.execute('SELECT * FROM chats')], chats_before)
            self.assertEqual([tuple(r) for r in db.execute('SELECT * FROM chat_attribution')], label_before)
        self.assertEqual(upgraded.organization.list()['items'], [])
        self.assertEqual(len(upgraded.get_chat(chat['id'])['messages']), 2)
        # Reopening must neither backfill nor lose organization revisions.
        item = upgraded.organization.create({'project_id': project['id'], 'title': 'Manual'})
        reopened = Store(clone)
        self.assertEqual(reopened.organization.detail(item['id'])['item']['revision'], 1)
        self.assertEqual(len(reopened.get_chat(chat['id'])['messages']), 2)


class OrganizationHTTPTests(unittest.TestCase):
    # Reuse fixture setup without duplicating the store invariant tests.
    setUp = OrganizationTests.setUp
    def test_http_contract_auth_strictness_errors_and_routes(self):
        import server
        app = SimpleNamespace(store=self.store, delegations=self.service, token='synthetic-token', last_seen=0)
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        httpd.app = app
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        def request(method, path, body=None, token=True, raw=False):
            connection = http.client.HTTPConnection('127.0.0.1', httpd.server_port, timeout=5)
            try:
                headers = {'Content-Type': 'application/json'}
                if token:
                    headers['X-Workbench-Token'] = app.token
                connection.request(method, path, json.dumps(body) if body is not None else None, headers)
                response = connection.getresponse()
                content = response.read()
                if raw:
                    return response.status, response.getheader('Content-Type'), content
                return response.status, json.loads(content)
            finally:
                connection.close()
        for resource, allowed_mimes in (('organization.js', {'text/javascript', 'application/javascript'}),
                                        ('organization.css', {'text/css'})):
            status, mime, content = request('GET', '/'+resource, token=False, raw=True)
            self.assertEqual(status, 200, resource)
            self.assertIn(mime.split(';')[0], allowed_mimes)
            self.assertIn('charset=utf-8', mime)
            self.assertEqual(content, (server.ROOT / 'static' / resource).read_bytes())
            self.assertTrue(content)
        self.assertEqual(request('GET', '/organization-missing.js')[0], 404)
        lookup = '/api/work-item/for-chat?chat_id='
        for path in ('/api/work-items', '/api/work-item?id=x', '/api/organization', '/api/work-items/unclassified',
                     lookup+self.chat['id']):
            self.assertEqual(request('GET', path, token=False)[0], 401)
        self.assertEqual(request('GET', lookup+self.chat['id']), (200, {'item': None}))
        self.assertEqual(request('GET', lookup+self.child['id']), (200, {'item': None}))
        self.assertEqual(request('GET', lookup+'0'*32)[0], 404)
        for path in ('/api/work-item/for-chat', lookup, lookup+'invalid',
                     lookup+self.chat['id']+'&unknown=x',
                     lookup+self.chat['id']+'&chat_id='+self.other['id']):
            self.assertEqual(request('GET', path)[0], 400, path)
        status, data = request('POST', '/api/work-items', {'project_id': self.alpha['id'], 'title': 'HTTP'})
        self.assertEqual(status, 200, data)
        item = data['item']
        for path in ('/api/work-items?unknown=x', '/api/work-items?limit=101', '/api/work-items?archived=no',
                     '/api/work-items?limit=1&limit=2', '/api/work-item?id='+item['id']+'&q=x',
                     '/api/work-items/unclassified?state=active', '/api/organization?unknown=x'):
            self.assertEqual(request('GET', path)[0], 400, path)
        self.assertEqual(request('GET', '/api/work-item?id='+'0'*32)[0], 404)
        for endpoint, fields in (('update', {'title': 'Updated'}), ('chat', {'chat_id': self.chat['id'], 'primary': True}),
                                 ('evidence', {'title': 'Report', 'path': 'work/report.txt'})):
            status, data = request('POST', '/api/work-item/'+endpoint, {'id': item['id'], 'revision': item['revision'], **fields})
            self.assertEqual(status, 200, data)
            item = data['item']
        self.assertEqual(request('GET', lookup+self.chat['id']), (200, {'item': item}))
        self.assertEqual(request('GET', lookup+self.other['id']), (200, {'item': None}))
        status, detail = request('GET', '/api/work-item?id='+item['id'])
        self.assertEqual(status, 200)
        self.assertEqual(set(detail), {'item', 'chats', 'evidence', 'history', 'delegations'})
        status, data = request('POST', '/api/work-item/undo', {'id': item['id'], 'revision': item['revision'], 'event_id': detail['history'][0]['id']})
        self.assertEqual(status, 200, data)
        self.assertEqual(data['item']['evidence_count'], 0)
        status, data = request('POST', '/api/work-item/update', {'id': item['id'], 'revision': 1, 'title': 'stale'})
        self.assertEqual((status, data['code']), (409, 'revision'))
        self.assertEqual(request('POST', '/api/work-item/update', {'id': item['id'], 'revision': 5, 'unknown': 1})[0], 400)
        self.assertEqual(request('POST', '/api/work-items?unknown=x', {'project_id': self.alpha['id'], 'title': 'x'})[0], 400)
        with patch.object(self.org, 'list', side_effect=OrganizationError('storage_unavailable', 'synthetic failure', 503)):
            self.assertEqual(request('GET', '/api/work-items')[0], 503)
        with patch.object(self.org, 'list', side_effect=RuntimeError('synthetic failure')):
            self.assertEqual(request('GET', '/api/work-items')[0], 500)
        self.assertEqual(request('GET', '/api/work-items?project_id='+self.alpha['id'])[1]['items'][0]['chat_count'], 1)
        self.assertEqual(request('GET', '/api/organization?project_id='+self.alpha['id'])[1]['state_counts']['triage'], 1)


if __name__ == '__main__':
    unittest.main()
