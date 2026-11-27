"""User-created chat links: storage, continuation, linked readback and turn notes."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import native_tools
import worker
from store import Store
from turn_notes import linked_chats_note, TURN_NOTE_OPEN


class ChatLinkTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='chat-links-', dir=ROOT / 'tests')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project_dir = self.root / 'project'
        self.project_dir.mkdir()
        self.store = Store(self.root / 'data')
        self.project = self.store.add_project('Synthetic', str(self.project_dir))
        # Source chat belongs to another source/model (e.g. a GPT or Kimi chat).
        self.source = self.store.create_chat(self.project['id'], 'other', 'gpt-x', '旧对话')
        self.source_user = self.store.add_message(self.source['id'], 'user', '请整理 LINKED_USER_MARK 的需求')
        self.source_reply = self.store.add_message(self.source['id'], 'assistant', '已完成 LINKED_REPLY_MARK',
                                                   provider='other', model='gpt-x')
        self.store.save_tools(self.source_reply['id'], [{
            'call_id': 'src-call-1', 'name': 'read_file', 'arguments': {'path': 'a.txt'}, 'status': 'complete',
            'result': {'ok': True, 'result': {'content': 'LINKED_TOOL_RESULT_MARK'}}}])
        self.target = self.store.create_chat(self.project['id'], 'fixture', 'model', '新对话')

    def tools_for(self, chat, mode='full'):
        user = self.store.add_message(chat['id'], 'user', '继续')
        message = self.store.add_message(chat['id'], 'assistant', '', provider='fixture', model='model', status='pending')
        request = worker.checked_request({
            'provider': 'fixture', 'model': 'model', 'workspace': str(self.project_dir),
            'data_dir': str(self.root / 'data'), 'project_id': self.project['id'], 'chat_id': chat['id'],
            'source_message_id': user['id'], 'assistant_message_id': message['id'],
            'run_id': 'synthetic-links', 'mode': mode,
            'messages': [{'role': 'user', 'content': user['content']}], 'max_steps': 4})
        tools = native_tools.NativeTools(request)
        self.addCleanup(tools.close)
        return tools

    # ---- storage ----
    def test_link_idempotent_unlink_relink(self):
        first = self.store.link_chats(self.target['id'], self.source['id'])
        again = self.store.link_chats(self.target['id'], self.source['id'])
        self.assertEqual(len(first), 1)
        self.assertEqual(first, again)
        link = first[0]
        self.assertEqual(link['source_chat_id'], self.source['id'])
        self.assertEqual((link['title'], link['provider'], link['model'], link['message_count']), ('旧对话', 'other', 'gpt-x', 2))
        for key in ('project_id', 'last_message_at', 'created_at'):
            self.assertIn(key, link)
        self.assertTrue(self.store.is_linked(self.target['id'], self.source['id']))
        self.assertFalse(self.store.is_linked(self.source['id'], self.target['id']))
        self.assertEqual(self.store.linked_from(self.source['id'])[0]['target_chat_id'], self.target['id'])
        chat = self.store.get_chat(self.target['id'])
        self.assertEqual(chat['links'][0]['source_chat_id'], self.source['id'])
        self.assertEqual(self.store.get_chat(self.source['id'])['linked_from'][0]['target_chat_id'], self.target['id'])
        self.assertEqual(self.store.unlink_chats(self.target['id'], self.source['id']), [])
        self.assertFalse(self.store.is_linked(self.target['id'], self.source['id']))
        self.assertEqual(self.store.get_chat(self.target['id'])['links'], [])
        self.assertEqual(len(self.store.link_chats(self.target['id'], self.source['id'])), 1)

    def test_rejects_self_link_and_missing_chats(self):
        with self.assertRaisesRegex(ValueError, '自身'):
            self.store.link_chats(self.target['id'], self.target['id'])
        with self.assertRaisesRegex(ValueError, '对话不存在'):
            self.store.link_chats(self.target['id'], 'f' * 32)
        with self.assertRaisesRegex(ValueError, '对话不存在'):
            self.store.link_chats('e' * 32, self.source['id'])

    def test_table_survives_reopen(self):
        self.store.link_chats(self.target['id'], self.source['id'])
        reopened = Store(self.root / 'data')
        self.assertTrue(reopened.is_linked(self.target['id'], self.source['id']))

    def test_continue_chat(self):
        chat = self.store.continue_chat(self.source['id'])
        self.assertEqual((chat['project_id'], chat['provider'], chat['model']), (self.project['id'], 'other', 'gpt-x'))
        self.assertEqual(chat['title'], '接续：旧对话')
        self.assertEqual(chat['title_source'], 'placeholder', 'continuation titles are provisional')
        self.assertTrue(self.store.is_linked(chat['id'], self.source['id']))
        other = self.store.continue_chat(self.source['id'], provider='fixture', model='model', title='自定')
        self.assertEqual((other['provider'], other['model'], other['title']), ('fixture', 'model', '自定'))
        self.assertEqual(other['title_source'], 'manual')
        self.store.update_chat(self.source['id'], title='长' * 200)
        self.assertEqual(len(self.store.continue_chat(self.source['id'])['title']), 200)
        with self.assertRaises(ValueError):
            self.store.continue_chat('f' * 32)

    def test_continue_into_another_project_preserves_source_and_linked_evidence(self):
        other_dir = self.root / 'other-project'; other_dir.mkdir()
        project = self.store.add_project('Other', other_dir)
        before = self.store.get_chat(self.source['id'])
        chat = self.store.continue_chat(self.source['id'], project_id=project['id'])
        self.assertEqual(chat['project_id'], project['id'])
        self.assertEqual((chat['provider'], chat['model']), ('other', 'gpt-x'))
        self.assertEqual(self.store.get_chat(chat['id'])['messages'], [])
        after = self.store.get_chat(self.source['id'])
        self.assertEqual(after['messages'], before['messages'])
        self.assertEqual((after['title'], after['project_id']), (before['title'], before['project_id']))
        self.assertEqual(self.store.chat_links(chat['id'])[0]['project_id'], self.project['id'])
        self.assertEqual(after['linked_from'][0]['project_id'], project['id'])
        self.assertIn('LINKED_REPLY_MARK', self.store.linked_chat_overview(chat['id'], self.source['id'])['messages'][1]['preview'])
        import cli_links
        exported = cli_links.prepare(self.store, self.root / 'data', chat['id'])
        self.assertIn('LINKED_USER_MARK', Path(exported[0]['path']).read_text(encoding='utf-8'))
        self.assertEqual([c['id'] for c in self.store.chats(project['id'])], [chat['id']])

    def test_continue_invalid_or_archived_project_creates_nothing(self):
        before = self.store.chats(self.project['id'])
        for invalid in ('f' * 32, '', [], 5):
            with self.subTest(project_id=invalid), self.assertRaises(ValueError):
                self.store.continue_chat(self.source['id'], project_id=invalid)
        self.assertEqual(self.store.chats(self.project['id']), before)
        self.store.update_project(self.project['id'], archived=True)
        with self.assertRaisesRegex(ValueError, '已归档'):
            self.store.continue_chat(self.source['id'], project_id=self.project['id'])
        self.assertEqual(self.store.chats(self.project['id']), before)
        self.assertEqual(self.store.linked_from(self.source['id']), [])

    # ---- tools ----
    def test_unlinked_tools_reject_and_keep_old_schema(self):
        tools = self.tools_for(self.target)
        self.assertNotIn('linked_chat_overview', tools._allowed_names())
        wire = {item['name']: item for item in tools.schemas}
        self.assertNotIn('source_chat_id', json.dumps(wire['history_evidence'], ensure_ascii=False))
        self.assertNotIn('source_chat_id', json.dumps(wire['history_evidence_find'], ensure_ascii=False))
        with self.assertRaisesRegex(ValueError, '该对话未与当前对话关联'):
            tools.history_evidence(self.source_reply['id'], source_chat_id=self.source['id'])
        with self.assertRaisesRegex(ValueError, '该对话未与当前对话关联'):
            tools.history_evidence_find(self.source_reply['id'], 'MARK', source_chat_id=self.source['id'])
        with self.assertRaisesRegex(ValueError, '该对话未与当前对话关联'):
            self.store.linked_chat_overview(self.target['id'], self.source['id'])
        # Without source_chat_id the old same-chat scope still applies.
        with self.assertRaises(ValueError):
            tools.history_evidence(self.source_reply['id'])

    def test_old_behaviour_without_source_chat_id(self):
        self.store.link_chats(self.target['id'], self.source['id'])
        tools = self.tools_for(self.target)
        own = self.store.get_chat(self.target['id'])['messages'][0]
        page = tools.history_evidence(own['id'])
        self.assertNotIn('linked_source_chat_id', page)
        self.assertEqual(page, self.store.get_history_evidence(self.target['id'], 'fixture', 'model', own['id']))
        with self.assertRaises(ValueError):
            tools.history_evidence(self.source_reply['id'], 'src-call-1')

    def test_linked_cross_model_readback_then_revoked(self):
        self.store.link_chats(self.target['id'], self.source['id'])
        tools = self.tools_for(self.target, mode='read')
        self.assertIn('linked_chat_overview', tools._allowed_names())
        wire = {item['name']: item for item in tools.schemas}
        self.assertIn('source_chat_id', wire['history_evidence']['parameters']['properties'])
        overview = tools.call('linked_chat_overview', {'source_chat_id': self.source['id']})
        self.assertEqual(overview['linked_source_chat_id'], self.source['id'])
        self.assertEqual(overview['message_count'], 2)
        self.assertEqual([m['tool_count'] for m in overview['messages']], [0, 1])
        self.assertIn('LINKED_USER_MARK', overview['messages'][0]['preview'])
        with self.assertRaises(ValueError):
            self.store.linked_chat_overview(self.target['id'], self.source['id'], limit=51)
        page = tools.history_evidence(self.source_reply['id'], source_chat_id=self.source['id'])
        self.assertEqual(page['linked_source_chat_id'], self.source['id'])
        self.assertIn('LINKED_REPLY_MARK', page['content'])
        receipt = tools.history_evidence(self.source_reply['id'], 'src-call-1', source_chat_id=self.source['id'])
        self.assertIn('LINKED_TOOL_RESULT_MARK', receipt['content'])
        found = tools.history_evidence_find(self.source_reply['id'], 'LINKED_TOOL_RESULT_MARK', 'src-call-1',
                                            source_chat_id=self.source['id'])
        self.assertEqual(found['linked_source_chat_id'], self.source['id'])
        again = tools.history_evidence(**found['matches'][0]['read_arguments'])
        self.assertIn('LINKED_TOOL_RESULT_MARK', again['content'])
        self.store.unlink_chats(self.target['id'], self.source['id'])
        with self.assertRaisesRegex(ValueError, '该对话未与当前对话关联'):
            tools.history_evidence(self.source_reply['id'], source_chat_id=self.source['id'])
        with self.assertRaisesRegex(ValueError, '该对话未与当前对话关联'):
            tools.linked_chat_overview(self.source['id'])

    def test_linked_handoff_requires_link_and_source_binding(self):
        tools = self.tools_for(self.target)
        args = dict(handoff_id='c' * 32, source_id='m:x', source_chat_id=self.source['id'])
        with self.assertRaisesRegex(ValueError, '该对话未与当前对话关联'):
            tools.history_evidence(self.source_reply['id'], **args)
        self.store.link_chats(self.target['id'], self.source['id'])
        tools = self.tools_for(self.target)
        with self.assertRaisesRegex(ValueError, '找不到接续包'):
            tools.history_evidence(self.source_reply['id'], **args)
        overview = tools.linked_chat_overview(self.source['id'])
        self.assertEqual(overview['handoffs'], [])

    # ---- turn note ----
    def test_turn_note_empty_without_links(self):
        self.assertEqual(worker.linked_turn_note(self.store, self.target['id']), '')
        self.assertEqual(linked_chats_note([]), '')
        tools = self.tools_for(self.target)
        self.assertEqual(tools.linked_sources, [])

    def test_turn_note_with_links_is_bounded(self):
        self.store.link_chats(self.target['id'], self.source['id'])
        note = worker.linked_turn_note(self.store, self.target['id'])
        self.assertTrue(note.startswith(TURN_NOTE_OPEN))
        self.assertIn(self.source['id'], note)
        self.assertIn('LINKED_USER_MARK', note)
        self.assertIn('linked_chat_overview', note)
        many = [{'source_chat_id': 'a' * 32, 'title': 't' * 200, 'provider': 'p', 'model': 'm', 'message_count': 3,
                 'last_user_message': 'u' * 200, 'handoff_id': 'b' * 32, 'handoff_summary': 's' * 800}] * 10
        self.assertLessEqual(len(linked_chats_note(many)), 4000)
        self.assertIn('未展开', linked_chats_note(many))


class ChatLinkApiTests(unittest.TestCase):
    def setUp(self):
        from http.server import ThreadingHTTPServer
        import threading
        import server
        self.temporary = tempfile.TemporaryDirectory(prefix='mw-chat-links-api-')
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        project_dir = root / 'project'; project_dir.mkdir()
        self.app = server.Workbench(root / 'data', worker=Path(__file__))
        self.project = self.app.store.add_project('Synthetic', project_dir)
        self.source = self.app.store.create_chat(self.project['id'], 'other', 'gpt-x', title='旧对话')
        self.target = self.app.store.create_chat(self.project['id'], 'fixture', 'model', title='新对话')
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.daemon_threads = True; self.httpd.app = self.app; self.app.httpd = self.httpd
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True); self.thread.start()
        self.addCleanup(lambda: (self.httpd.shutdown(), self.httpd.server_close(), self.thread.join(timeout=3)))

    def request(self, method, path, body=None):
        import http.client
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=10)
        try:
            payload = json.dumps(body).encode() if body is not None else None
            headers = {'X-Workbench-Token': self.app.token}
            if payload is not None:
                headers['Content-Type'] = 'application/json'
            connection.request(method, path, body=payload, headers=headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_link_unlink_continue_contract(self):
        ids = {'chat_id': self.target['id'], 'source_chat_id': self.source['id']}
        code, data = self.request('POST', '/api/chat/link', ids)
        self.assertEqual(code, 200, data)
        self.assertEqual(data['links'][0]['source_chat_id'], self.source['id'])
        code, data = self.request('GET', '/api/chat/links?chat_id=' + self.target['id'])
        self.assertEqual(code, 200, data)
        self.assertEqual((len(data['links']), data['linked_from']), (1, []))
        code, data = self.request('GET', '/api/chat/links?chat_id=' + self.source['id'])
        self.assertEqual(data['linked_from'][0]['target_chat_id'], self.target['id'])
        code, data = self.request('POST', '/api/chat/unlink', ids)
        self.assertEqual((code, data['links']), (200, []))
        code, data = self.request('POST', '/api/chat/link', {'chat_id': self.target['id'], 'source_chat_id': self.target['id']})
        self.assertNotEqual(code, 200)
        code, data = self.request('POST', '/api/chat/continue', {'source_chat_id': self.source['id']})
        self.assertEqual(code, 200, data)
        self.assertEqual(data['chat']['title'], '接续：旧对话')
        self.assertTrue(self.app.store.is_linked(data['chat']['id'], self.source['id']))
        code, data = self.request('GET', '/api/chat?id=' + data['chat']['id'])
        self.assertEqual(data['chat']['links'][0]['source_chat_id'], self.source['id'])
        code, data = self.request('POST', '/api/chat/continue', {'source_chat_id': self.source['id'],
                                                                 'provider': 'no-such-provider', 'model': 'x'})
        self.assertNotEqual(code, 200)

    def test_continue_cross_project_api_and_reject_invalid_target(self):
        destination = Path(self.temporary.name) / 'destination'; destination.mkdir()
        project = self.app.store.add_project('Destination', destination)
        code, data = self.request('POST', '/api/chat/continue', {
            'source_chat_id': self.source['id'], 'project_id': project['id']})
        self.assertEqual(code, 200, data)
        self.assertEqual(data['chat']['project_id'], project['id'])
        self.assertEqual(data['chat']['provider'], self.source['provider'])
        self.assertTrue(self.app.store.is_linked(data['chat']['id'], self.source['id']))
        for invalid in ('f' * 32, '', [], 5):
            code, data = self.request('POST', '/api/chat/continue', {
                'source_chat_id': self.source['id'], 'project_id': invalid})
            self.assertEqual(code, 400, data)
        self.app.store.update_project(project['id'], archived=True)
        code, data = self.request('POST', '/api/chat/continue', {
            'source_chat_id': self.source['id'], 'project_id': project['id']})
        self.assertEqual(code, 400, data)
        self.assertIn('已归档', data['error'])
        self.assertEqual(len(self.app.store.chats(project['id'])), 1)

    def test_cross_project_next_turn_uses_destination_workspace(self):
        import threading
        import transport
        from unittest.mock import patch
        destination = Path(self.temporary.name) / 'destination'; destination.mkdir()
        project = self.app.store.add_project('Destination', destination)
        chat = self.app.store.continue_chat(self.source['id'], project_id=project['id'])
        started, requests = threading.Event(), []
        def capture(run, request):
            requests.append(request)
            run['status'] = 'complete'
            started.set()
        with patch.object(transport, 'providers', return_value=[{'id': 'claude'}]), patch.object(self.app, 'execute', capture):
            code, data = self.request('POST', '/api/send', {
                'chat_id': chat['id'], 'provider': 'claude', 'model': 'exact-test', 'text': '继续', 'mode': 'full'})
            self.assertEqual(code, 200, data)
            self.assertTrue(started.wait(3))
        self.assertEqual(requests[0]['project_id'], project['id'])
        self.assertEqual(Path(requests[0]['workspace']).resolve(), destination.resolve())
        self.assertNotEqual(requests[0]['project_id'], self.project['id'])


if __name__ == '__main__':
    unittest.main()
