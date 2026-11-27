"""辅助工作 filing: model-started test chats live in an auxiliary project, out of the main/recent lists."""
import http.client
import json
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import server  # noqa: E402
from store import Store  # noqa: E402


class AuxiliaryStoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='aux-work-', dir=HERE)
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store = Store(self.root / 'data')
        (self.root / 'main').mkdir()
        (self.root / 'other').mkdir()
        self.main = self.store.add_project('主项目', self.root / 'main')
        self.other = self.store.add_project('别的项目', self.root / 'other')

    def chat(self, project, title):
        return self.store.create_chat(project['id'], 'fixture', 'fixture-model', title=title)

    def test_auxiliary_project_is_created_once_under_work_aux(self):
        aux = self.store.auxiliary_project(self.main['id'], '来源对比')
        self.assertEqual((aux['kind'], aux['parent_project_id']), ('auxiliary', self.main['id']))
        self.assertEqual(Path(aux['path']), (self.root / 'main' / 'work' / 'aux' / '来源对比').resolve())
        self.assertEqual(self.store.auxiliary_project(self.main['id'], '来源对比')['id'], aux['id'])
        # An auxiliary id is used as is (no nesting); path symbols are refused.
        self.assertEqual(self.store.auxiliary_project(aux['id'], '别的名字')['id'], aux['id'])
        for bad in ('a/b', '..', 'c:x', ''):
            with self.assertRaises(ValueError):
                self.store.auxiliary_project(self.main['id'], bad)
        # An archived one comes back instead of a duplicate.
        self.store.update_project(aux['id'], archived=True)
        self.assertEqual(self.store.auxiliary_project(self.main['id'], '来源对比')['archived'], False)

    def test_auxiliary_chats_stay_out_of_recent_search_and_work_items(self):
        # Like a sub-agent's chats: not in the recent list, not in its search, no work item of their own.
        aux = self.store.auxiliary_project(self.main['id'], '来源对比')
        kept = self.chat(self.main, '正常工作')
        filed = self.chat(aux, '分组对比测试')
        ids = [c['id'] for c in self.store.recent_chats(limit=10)['chats']]
        self.assertIn(kept['id'], ids)
        self.assertNotIn(filed['id'], ids)
        self.assertEqual(self.store.recent_chats(limit=10, query='分组对比')['chats'], [])
        self.store.add_message(kept['id'], 'user', '正常工作的第一条消息', accept_lifecycle=True)
        self.store.add_message(filed['id'], 'user', '对比测试的第一条消息', accept_lifecycle=True)
        with self.store._connection() as db:
            linked = {row[0] for row in db.execute('SELECT chat_id FROM organization_chats')}
        self.assertIn(kept['id'], linked)
        self.assertNotIn(filed['id'], linked)

    def test_move_within_the_family_only_and_keep_history(self):
        aux = self.store.auxiliary_project(self.main['id'], '来源对比')
        chat = self.chat(self.main, '误建在主项目')
        self.store.add_message(chat['id'], 'user', '测试消息')
        before = self.store.get_chat(chat['id'])
        self.store.save_draft(self.main['id'], chat['id'], text='还没发的草稿')
        moved = self.store.move_chat(chat['id'], aux['id'])
        self.assertEqual(moved['project_id'], aux['id'])
        drafts = [d for d in self.store.drafts() if d.get('chat_key') == chat['id']]
        self.assertEqual([d.get('project_id') for d in drafts], [aux['id']], 'the unsent draft follows the chat')
        after = self.store.get_chat(chat['id'])
        self.assertEqual(after['updated_at'], before['updated_at'])
        self.assertEqual([m['content'] for m in after['messages']], ['测试消息'])
        self.assertEqual(self.store.move_chat(chat['id'], self.main['id'])['project_id'], self.main['id'])
        with self.assertRaises(ValueError):
            self.store.move_chat(chat['id'], self.other['id'])
        with self.assertRaises(ValueError):
            self.store.move_chat('missing', aux['id'])

    def test_chat_with_attachments_stays_with_its_project(self):
        aux = self.store.auxiliary_project(self.main['id'], '来源对比')
        chat = self.chat(self.main, '带附件')
        message = self.store.add_message(chat['id'], 'user', '看图')
        with self.store._connection() as db:
            db.execute("INSERT INTO attachments (id,project_id,name,mime,kind,size,path,extracted_text,created_at) "
                       "VALUES ('att1',?,'a.txt','text/plain','text',1,'a.txt','x','2026-11-26T00:00:00Z')", (self.main['id'],))
            db.execute("INSERT INTO message_attachments (message_id,attachment_id,position) VALUES (?,?,0)", (message['id'], 'att1'))
        with self.assertRaises(ValueError):
            self.store.move_chat(chat['id'], aux['id'])


class AuxiliaryHttpTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='aux-http-', dir=HERE)
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / 'data').mkdir()
        (self.root / 'data' / 'providers.json').write_text(json.dumps({'schema_version': 1, 'providers': [
            {'id': 'api_fixture', 'label': 'Synthetic', 'protocol': 'anthropic', 'base_url': 'https://synthetic.invalid',
             'model': 'fixture-model', 'auth': {'mode': 'none'}, 'models': ['fixture-model']}]}), encoding='utf-8')
        self.app = server.Workbench(self.root / 'data', worker=Path(__file__))
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.daemon_threads = True
        self.httpd.app = self.app
        self.app.httpd = self.httpd
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._close)
        (self.root / 'main').mkdir()
        self.main = self.app.store.add_project('主项目', self.root / 'main')

    def _close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)

    def request(self, method, path, body=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=20)
        try:
            connection.request(method, path, json.dumps(body).encode() if body is not None else None,
                               {'Content-Type': 'application/json', 'X-Workbench-Token': self.app.token})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_api_files_model_started_chats_under_auxiliary_and_moves_strays(self):
        code, data = self.request('POST', '/api/chats', {'project_id': self.main['id'], 'provider': 'api_fixture',
                                                          'model': 'fixture-model', 'title': '分组对比', 'auxiliary': '来源对比'})
        self.assertEqual(code, 200, data)
        aux_id = data['chat']['project_id']
        self.assertNotEqual(aux_id, self.main['id'])
        code, stray = self.request('POST', '/api/chats', {'project_id': self.main['id'], 'provider': 'api_fixture',
                                                           'model': 'fixture-model', 'title': '误建'})
        code, moved = self.request('POST', '/api/chat/update', {'id': stray['chat']['id'], 'project_id': aux_id})
        self.assertEqual((code, moved['chat']['project_id']), (200, aux_id), moved)
        code, recent = self.request('GET', '/api/chats/recent?limit=10')
        self.assertEqual(recent['chats'], [], 'auxiliary chats stay out of the plain recent list')


if __name__ == '__main__':
    unittest.main()
