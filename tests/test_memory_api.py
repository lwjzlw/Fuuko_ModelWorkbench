"""Real loopback HTTP memory API tests; synthetic stores and fake model runner."""
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import memory_settings
import server


class MemoryAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='memory-http-synthetic-')
        self.root = Path(self.temp.name)
        self.data = self.root/'data'; self.data.mkdir()
        memory_settings.update(self.data, {'auto_enabled': False, 'semantic_enabled': False})
        self.app = server.Workbench(self.data)
        self.project_dir = self.root/'project'; self.project_dir.mkdir()
        self.project = self.app.store.add_project('synthetic', self.project_dir)['id']
        self.chat = self.app.store.create_chat(self.project, 'fixture', 'exact-model')['id']
        self.user = self.app.store.add_message(self.chat, 'user', '请长期记住：合成项目将在每周三上午汇报。', 'fixture', 'exact-model')
        self.app.store.add_message(self.chat, 'assistant', '已记录这个合成安排。', 'fixture', 'exact-model')
        self.calls = []
        self.entered = threading.Event(); self.release = threading.Event(); self.release.set()
        def runner(request):
            self.calls.append(request)
            self.entered.set()
            self.release.wait(4)
            return {'plan': {'notes': [{'id': None, 'title': '合成汇报安排', 'content': '每周三上午汇报。',
                'evidence': [{'message_id': self.user['id'], 'quote': self.user['content']}], 'merge_ids': []}]},
                    'usage': {'output_tokens': 1}}
        self.app.auto_memory.runner = runner
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.daemon_threads = True; self.httpd.app = self.app; self.app.httpd = self.httpd
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.release.set()
        self.app.auto_memory.stop()
        self.httpd.shutdown(); self.httpd.server_close(); self.thread.join(timeout=2)
        self.temp.cleanup()

    def request(self, method, path, body=None, auth=True, headers=None):
        fields = {'Content-Type': 'application/json'}
        if auth: fields['X-Workbench-Token'] = self.app.token
        fields.update(headers or {})
        raw = json.dumps(body).encode('utf-8') if body is not None else None
        conn = http.client.HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=2)
        try:
            conn.request(method, path, raw, fields)
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally: conn.close()

    def binding(self, **extra):
        return {'project_id': self.project, 'provider': 'fixture', 'model': 'exact-model', **extra}

    def note(self, title='synthetic-note'):
        return self.app.long_memory.save_note(self.project, 'fixture', 'exact-model', 'model',
            title, '合成旧内容。', '合成依据', actor='model')

    def revisions(self, identity, **extra):
        return self.request('GET', '/api/long-memory/revisions?' + urlencode(self.binding(id=identity, **extra)))

    def test_status_authenticated_and_no_background_started(self):
        self.assertEqual(self.request('GET', '/api/memory/status', auth=False)[0], 401)
        status, data = self.request('GET', '/api/memory/status')
        self.assertEqual(status, 200, data)
        self.assertFalse(data['running']); self.assertEqual(data['jobs'], [])
        self.assertEqual(data['calls_today'], 0); self.assertIsNone(self.app.auto_memory.thread)
        self.assertEqual(self.calls, [])
        self.assertNotIn(self.app.token, json.dumps(data))

    def test_settings_roundtrip_persistent(self):
        status, data = self.request('POST', '/api/memory/settings', {'auto_enabled': False,
            'semantic_enabled': False, 'idle_seconds': 75})
        self.assertEqual(status, 200, data)
        saved = memory_settings.read(self.data)
        self.assertEqual(saved['idle_seconds'], 75); self.assertNotIn('daily_calls', saved)
        self.assertEqual(data['settings'], saved)
        self.assertEqual(self.calls, [])

    def test_invalid_settings_and_unauthorized_run_do_not_mutate(self):
        before = memory_settings.read(self.data)
        for body in ({'auto_enabled': 'false'}, {'daily_calls': 12}, {'idle_seconds': True}, {'idle_seconds': -1}, {'unknown': True}):
            self.assertEqual(self.request('POST', '/api/memory/settings', body)[0], 400)
            self.assertEqual(memory_settings.read(self.data), before)
        self.assertEqual(self.request('POST', '/api/memory/run', {}, auth=False)[0], 401)
        self.assertEqual(self.request('POST', '/api/memory/run', {}, headers={'Origin': 'https://outside.invalid'})[0], 403)
        self.assertIsNone(self.app.auto_memory.thread); self.assertEqual(self.calls, [])

    def test_shared_confirmation_requires_current_revision_over_http(self):
        for invalid in (1,'true',None):
            self.assertEqual(self.request('POST','/api/memory/settings',{'confirm_shared_notes':invalid})[0],400)
        status, data=self.request('POST','/api/memory/settings',{'confirm_shared_notes':True})
        self.assertEqual(status,200,data)
        self.assertTrue(data['settings']['confirm_shared_notes'])
        memory=self.app.long_memory
        held=memory.save_note(self.project,'fixture','exact-model','project','待确认','合成项目。','测试',
                              actor='model',chat_id=self.chat,message_id=self.user['id'])
        self.assertTrue(memory.settle_note(held['id'],'model')['requires_confirmation'])
        self.app.auto_memory._settle_tick()
        state=self.request('GET','/api/memory/status')[1]
        self.assertEqual((state['pending_notes'],state['awaiting_confirmation']),(1,1))
        visible=self.request('GET','/api/long-memory?'+urlencode(self.binding(status='candidate')))[1]
        self.assertTrue(visible['items'][0]['requires_confirmation'])
        target=self.binding(id=held['id'],action='accept',expected_revision=held['revision'])
        self.assertEqual(self.request('POST','/api/long-memory/transition',{**target,'expected_revision':555})[0],400)
        status, data=self.request('POST','/api/long-memory/transition',target)
        self.assertEqual(status,200,data)
        self.assertTrue(data['item']['effective_active'])
        self.assertEqual(self.request('GET','/api/memory/status')[1]['awaiting_confirmation'],0)
        self.assertEqual(self.calls,[])

    def test_manual_run_is_asynchronous_when_auto_off_and_persists_scoped_note(self):
        self.release.clear()
        started = time.monotonic()
        try:
            status, data = self.request('POST', '/api/memory/run', {})
            self.assertEqual(status, 200, data); self.assertEqual(data['status'], 'queued')
            self.assertLess(time.monotonic()-started, 1)
            self.assertTrue(self.entered.wait(2), 'fake model runner should start off API thread')
            status, state = self.request('GET', '/api/memory/status')
            self.assertEqual(status, 200); self.assertTrue(state['running'])
            self.assertEqual(self.calls[0]['provider'], 'fixture'); self.assertEqual(self.calls[0]['model'], 'exact-model')
        finally: self.release.set()
        deadline = time.monotonic()+4
        while time.monotonic() < deadline:
            _, state = self.request('GET', '/api/memory/status')
            if state['jobs'] and state['jobs'][0]['status'] in ('complete', 'failed'): break
            time.sleep(.02)
        self.assertEqual(state['jobs'][0]['status'], 'complete', state)
        self.assertEqual(len(self.calls), 1)
        with self.app.store._connection() as db:
            notes = db.execute("SELECT * FROM recall_documents WHERE kind='note'").fetchall()
        self.assertEqual(len(notes), 1); note = notes[0]
        self.assertEqual((note['project_id'], note['provider'], note['model'], note['scope']),
                         (self.project, 'fixture', 'exact-model', 'model'))
        self.assertEqual(note['managed_by'], 'auto')

    def test_revisions_and_restore_keep_history_and_source_ownership(self):
        note = self.note()
        self.app.long_memory.save_note(self.project, 'fixture', 'exact-model', 'model', 'synthetic-note',
            '合成新内容。', '手动修改', note_id=note['id'])
        status, history = self.revisions(note['id'])
        self.assertEqual(status, 200, history)
        prior = next(row for row in history['revisions'] if row['item']['content'] == '合成旧内容。')
        status, data = self.request('POST', '/api/long-memory/restore',
            self.binding(id=note['id'], revision_id=prior['id']))
        self.assertEqual(status, 200, data)
        self.assertEqual(data['item']['content'], '合成旧内容。'); self.assertEqual(data['item']['managed_by'], 'model')
        self.assertGreater(len(self.revisions(note['id'])[1]['revisions']), len(history['revisions']))

    def test_revision_scope_and_wrong_note_id_rejected_over_http(self):
        note = self.note(); other = self.note('other-note')
        revision = self.revisions(note['id'])[1]['revisions'][0]['id']
        self.assertEqual(self.revisions(note['id'], model='foreign-model')[0], 400)
        self.assertEqual(self.revisions(note['id'], provider='foreign-provider')[0], 400)
        for body in (self.binding(id=note['id'], revision_id=revision, model='foreign-model'),
                     self.binding(id=other['id'], revision_id=revision)):
            self.assertEqual(self.request('POST', '/api/long-memory/restore', body)[0], 400)
        self.assertEqual(self.app.long_memory.get(self.project, 'fixture', 'exact-model', other['id'])['content'], '合成旧内容。')


if __name__ == '__main__': unittest.main()
