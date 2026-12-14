"""Server-persisted composer drafts: store rules and loopback HTTP. Synthetic data only; no model calls."""
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
import uuid

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import mw_paths  # noqa: E402,F401  (module folders under src/)
sys.path.insert(0, str(APP / 'vendor'))
import server
from store import Store

PNG = bytes.fromhex('89504e470d0a1a0a0000000d4948445200000001000000010806000000'
                    '1f15c4890000000d49444154789c63f8cfc0f01f0005000201a5f1cd8a0000000049454e44ae426082')


class DraftStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        (root / 'p').mkdir(); (root / 'q').mkdir()
        self.store = Store(root / 'data')
        self.project = self.store.add_project('P', root / 'p')
        self.other = self.store.add_project('Q', root / 'q')
        self.chat = self.store.create_chat(self.project['id'], 'fixture', 'm')

    def test_roundtrip_survives_new_store_instance(self):
        self.store.save_draft(self.project['id'], self.chat['id'], '写到一半的话', ['D:\\notes.md'])
        self.store.save_draft(self.project['id'], 'new', '新对话草稿')
        reopened = Store(Path(self.tmp.name) / 'data')
        rows = {r['chat_key']: r for r in reopened.drafts()}
        self.assertEqual(rows[self.chat['id']]['text'], '写到一半的话')
        self.assertEqual(rows[self.chat['id']]['files'], ['D:\\notes.md'])
        self.assertEqual(rows['new']['text'], '新对话草稿')

    def test_empty_draft_deletes_row(self):
        self.store.save_draft(self.project['id'], self.chat['id'], 'x')
        self.assertIsNone(self.store.save_draft(self.project['id'], self.chat['id'], '   '))
        self.assertEqual(self.store.drafts(), [])

    def test_large_draft_and_many_long_file_references_roundtrip(self):
        text = '完整草稿' * 50001 + 'EXACT_TAIL'
        files = ['D:/synthetic/' + ('segment/' * 140) + str(index) + '.txt' for index in range(33)]
        self.store.save_draft(self.project['id'], self.chat['id'], text, files)
        reopened = Store(Path(self.tmp.name) / 'data')
        row = reopened.drafts()[0]
        self.assertEqual(row['text'], text)
        self.assertEqual(row['files'], files)
        for invalid in ([None], [''], ['bad\x00path']):
            with self.subTest(files=invalid), self.assertRaises(ValueError):
                self.store.save_draft(self.project['id'], self.chat['id'], 'draft', invalid)

    def test_attachment_must_belong_to_project_and_metadata_is_returned(self):
        import attachments
        mine = attachments.create(self.store, self.project['id'], 'a.png', PNG)
        theirs = attachments.create(self.store, self.other['id'], 'b.png', PNG)
        with self.assertRaises(ValueError):
            self.store.save_draft(self.project['id'], self.chat['id'], '', [], [theirs['id']])
        self.store.save_draft(self.project['id'], self.chat['id'], '', [], [mine['id']])
        row = self.store.drafts()[0]
        self.assertEqual([a['id'] for a in row['attachments']], [mine['id']])
        self.assertNotIn('path', row['attachments'][0])

    def test_attachment_storage_draft_and_message_have_no_local_count_or_byte_caps(self):
        identities = []
        text = 'WHOLE_TEXT_' * 3000 + 'EXACT_TAIL'
        for index, size in enumerate([10 * 1024 * 1024 + 1] * 2 + [0] * 7):
            identity = uuid.uuid4().hex
            folder = self.store.data_dir / 'attachments' / identity
            folder.mkdir(parents=True)
            path = folder / 'fixture.dat'
            with path.open('wb') as stream:
                stream.truncate(size)
            self.store.save_attachment({'id': identity, 'project_id': self.project['id'],
                'name': path.name, 'path': str(path), 'mime': 'application/octet-stream',
                'kind': 'text', 'size': size, 'extracted_text': text if index == 0 else ''})
            identities.append(identity)
        self.store.save_draft(self.project['id'], self.chat['id'], '', [], identities)
        self.assertEqual(len(self.store.drafts()[0]['attachments']), 9)
        user = self.store.add_message(self.chat['id'], 'user', 'Read all saved attachments.')
        self.assertEqual(len(self.store.attach_message(user['id'], identities)), 9)
        self.assertEqual(self.store.get_attachment(identities[0])['extracted_text'], text)
        self.assertEqual(self.store.get_attachment(identities[-1])['size'], 0)

    def test_image_history_has_no_local_sixty_four_image_ceiling(self):
        import attachments
        picture = attachments.create(self.store, self.project['id'], 'a.png', PNG)
        for _ in range(65):
            user = self.store.add_message(self.chat['id'], 'user', 'Synthetic picture')
            self.store.attach_message(user['id'], [picture['id']])
        context = self.store.build_context(self.chat['id'], 'fixture', 'm', limit_tokens=2000000)
        self.assertEqual(len(context['messages']), 65)

    def test_chat_must_belong_to_project(self):
        with self.assertRaises(ValueError):
            self.store.save_draft(self.other['id'], self.chat['id'], 'x')
        with self.assertRaises(ValueError):
            self.store.save_draft(self.project['id'], 'not-a-chat', 'x')

    def test_archived_chat_draft_is_hidden(self):
        self.store.save_draft(self.project['id'], self.chat['id'], 'x')
        self.store.update_chat(self.chat['id'], archived=True)
        self.assertEqual(self.store.drafts(), [])


class DraftHttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name); (root / 'p').mkdir()
        self.app = server.Workbench(root / 'data', worker=Path(__file__))
        self.addCleanup(self.app.shutdown)
        self.project = self.app.store.add_project('P', root / 'p')
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.daemon_threads = True; self.httpd.app = self.app; self.app.httpd = self.httpd
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close); self.addCleanup(self.httpd.shutdown)

    def request(self, method, path, body=None, auth=True):
        headers = {'Content-Type': 'application/json'}
        if auth: headers['X-Workbench-Token'] = self.app.token
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=10)
        try:
            connection.request(method, path, json.dumps(body).encode() if body is not None else None, headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_save_list_clear(self):
        status, data = self.request('POST', '/api/draft', {'project_id': self.project['id'], 'chat_key': 'new', 'text': '草稿'})
        self.assertEqual(status, 200); self.assertTrue(data['updated_at'])
        status, data = self.request('GET', '/api/drafts')
        self.assertEqual([d['text'] for d in data['drafts']], ['草稿'])
        self.request('POST', '/api/draft', {'project_id': self.project['id'], 'chat_key': 'new', 'text': ''})
        self.assertEqual(self.request('GET', '/api/drafts')[1]['drafts'], [])

    def test_requires_token(self):
        status, _ = self.request('GET', '/api/drafts', auth=False)
        self.assertNotEqual(status, 200)


if __name__ == '__main__':
    unittest.main()
