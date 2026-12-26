"""Offline transfer tests. Only temporary projects, uploads and stub CLI bindings."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401
import attachments
import chat_transfer
import cli_adapter_common
from handoff_store import HandoffStore
from long_memory import LongMemory
from store import Store


class ChatTransferTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='mw-chat-transfer-')
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.store = Store(root / 'data')
        for name in ('source', '目标 文件夹'):
            (root / name).mkdir()
        self.source = self.store.add_project('原项目', root / 'source')['id']
        self.target = self.store.add_project('目标', root / '目标 文件夹')['id']
        self.chat = self.store.create_chat(self.source, 'fixture', 'model')['id']

    def move(self):
        return chat_transfer.move(self.store, self.chat, self.target, self.source)

    def upload(self, content):
        return attachments.create(self.store, self.source, 'note.txt', content.encode())['id']

    def test_history_draft_organization_and_search(self):
        self.store.add_message(self.chat, 'user', 'transcript fixture', 'fixture', 'model', accept_lifecycle=True)
        self.store.add_message(self.chat, 'assistant', 'transcript answer', 'fixture', 'model')
        before = self.store.get_chat(self.chat)
        self.store.save_draft(self.source, self.chat, 'draft', files=['user-provided path'])
        self.store.save_draft(self.source, 'new', 'unrelated draft')
        item = self.store.organization.for_chat(self.chat)['item']
        node = self.store.work_graph.focus_chat(self.source, self.chat, work_path='Work/Sample')
        memory = LongMemory(self.store)
        memory.sync(self.chat)
        memory.save_note(self.source, 'fixture', 'model', 'project', 'Keep', 'original note', 'test')
        self.store.save_memory(self.source, 'fixture', 'model', 'project', 'original memory')
        result = self.move()
        self.assertEqual(result['project_id'], self.target)
        self.assertEqual(self.store.get_chat(self.chat), {**before, 'project_id': self.target})
        self.assertEqual(self.store.chats(self.source), [])
        self.assertEqual(self.store.chats(self.target), [self.store.chat_header(self.chat)])
        drafts = {d['chat_key']: d for d in self.store.drafts()}
        self.assertEqual(drafts[self.chat]['project_id'], self.target)
        self.assertEqual(drafts[self.chat]['files'], ['user-provided path'])
        self.assertEqual(drafts['new']['project_id'], self.source)
        self.assertEqual(self.store.organization.for_chat(self.chat)['item']['id'], item['id'])
        with self.store._connection() as db:
            linked = db.execute("SELECT node_id,project_id FROM work_links WHERE kind='chat' AND ref_id=?",
                                (self.chat,)).fetchone()
            self.assertEqual(tuple(linked), (node['id'], self.target))
        for project, archives, notes in [(self.source, 0, 1), (self.target, 2, 0)]:
            counts = memory.search(project, 'fixture', 'model')['counts']
            self.assertEqual((counts['archive_messages'], counts['notes']), (archives, notes))
        self.assertEqual(self.store.memories(self.source, 'fixture', 'model')['project'], 'original memory')
        self.assertFalse(self.store.memories(self.target, 'fixture', 'model')['project'])
        chat_transfer.move(self.store, self.chat, self.source, self.target)
        self.assertEqual(self.store.get_chat(self.chat), before)
        self.assertEqual(self.store.organization.for_chat(self.chat)['item']['id'], item['id'])

    def test_shared_work_item_and_evidence_stay_in_source(self):
        other = self.store.create_chat(self.source, 'fixture', 'model')['id']
        org = self.store.organization
        item = org.create({'project_id': self.source, 'title': 'Shared'})
        for chat in (other, self.chat):
            item = org.chat({'id': item['id'], 'revision': item['revision'], 'chat_id': chat})
        org.evidence({'id': item['id'], 'revision': item['revision'], 'title': 'Local evidence',
                      'path': 'original/result.txt', 'chat_id': self.chat})
        self.move()
        kept = org.for_chat(other)['item']
        self.assertEqual((kept['id'], kept['chat_count'], kept['evidence_count']), (item['id'], 1, 1))
        fresh = org.for_chat(self.chat)['item']
        self.assertEqual((fresh['project_id'], fresh['chat_count'], fresh['evidence_count']), (self.target, 1, 0))

    def test_notifications_pin_and_explicit_links_follow_chat_without_granting_others(self):
        linked = self.store.create_chat(self.source, 'fixture', 'model')['id']
        unrelated = self.store.create_chat(self.target, 'fixture', 'model')['id']
        self.store.link_chats(self.chat, linked)
        reply = self.store.add_message(self.chat, 'assistant', '', status='pending')
        self.store.update_message(reply['id'], content='result', status='complete')
        pinned = self.store.sidebar_action(self.chat, 'pin')['pinned_at']
        self.move()
        item, = self.store.sidebar()['items']
        self.assertEqual((item['id'], item['project_id']), (self.chat, self.target))
        self.assertEqual((item['pinned_at'], item['unread_message_id']), (pinned, reply['id']))
        self.assertTrue(self.store.is_linked(self.chat, linked))
        self.assertFalse(self.store.is_linked(self.chat, unrelated))
        self.assertFalse(self.store.is_linked(unrelated, self.chat))

    def test_old_handoff_records_remain_but_do_not_reactivate_in_new_project(self):
        handoffs = HandoffStore(self.store)
        for n in range(4):
            self.store.add_message(self.chat, 'user', f'Preserve original measurements {n}.', 'fixture', 'model')
            self.store.add_message(self.chat, 'assistant', 'evidence ' * 800, 'fixture', 'model')
        binding = (self.chat, 'fixture', 'model', 'fixture-binding')
        record = handoffs.capture(*binding)
        source = record['sources'][0]['source_id']
        summary = {'schema_version': 1, 'items': [
            {'section': section, 'text': text, 'verification': 'reported',
             'sources': [{'source_id': source, 'quote': 'Preserve original measurements'}]}
            for section, text in [('objective', 'Preserve original measurements.'),
                                  ('unfinished', 'Additional checks are pending.'),
                                  ('next_action', 'Review the latest original instructions.')]]}
        self.assertEqual(handoffs.ready(record['id'], summary)['state'], 'ready')
        handoffs.install(record['id'], binding[-1])
        self.assertTrue(handoffs.active(*binding))
        self.move()
        self.assertIsNone(handoffs.active(*binding))
        saved = handoffs.get(record['id'])
        self.assertEqual((saved['state'], saved['project_id']), ('revoked', self.source))
        self.assertEqual(saved['covered_message_ids'], record['covered_message_ids'])

    def test_shared_attachments_follow_messages_and_drafts_without_cross_project_ids(self):
        other = self.store.create_chat(self.source, 'fixture', 'model')['id']
        first = self.store.add_message(self.chat, 'user', 'first')['id']
        second = self.store.add_message(other, 'user', 'second')['id']
        only, shared, draft, also_draft = [self.upload(s) for s in ('alone', 'shared', 'draft', 'also')]
        self.store.attach_message(first, [only, shared, also_draft])
        self.store.attach_message(second, [shared, draft])
        self.store.save_draft(self.source, self.chat, 'moving', attachment_ids=[shared, draft])
        self.store.save_draft(self.source, 'new', 'staying', attachment_ids=[also_draft])
        mapping = self.move()['attachment_id_map']
        self.assertEqual(set(mapping), {shared, draft, also_draft})
        self.assertEqual(self.store.get_attachment(only)['project_id'], self.target)
        for old, new in mapping.items():
            original = self.store.get_attachment(old)
            moved = self.store.get_attachment(new)
            self.assertEqual(original['project_id'], self.source)
            self.assertEqual(moved, {**original, 'id': new, 'project_id': self.target})
            self.assertEqual(attachments.checked_path(self.store, moved).read_text(), original['extracted_text'])
        for chat, expected in [(self.chat, [only, mapping[shared], mapping[also_draft]]), (other, [shared, draft])]:
            files = self.store.get_chat(chat)['messages'][0]['attachments']
            self.assertEqual([a['id'] for a in files], expected)
        drafts = {d['chat_key']: [a['id'] for a in d['attachments']] for d in self.store.drafts()}
        self.assertEqual(drafts, {self.chat: [mapping[shared], mapping[draft]], 'new': [also_draft]})
        with self.assertRaises(ValueError):
            self.store.save_draft(self.source, 'new', 'wrong', attachment_ids=[only])
        with self.assertRaises(ValueError):
            self.store.save_draft(self.target, self.chat, 'wrong', attachment_ids=[shared])

    def test_failed_transfer_never_overwrites_drafts_or_missing_files(self):
        identity = self.upload('data')
        self.store.save_draft(self.source, self.chat, 'retained', attachment_ids=[identity])
        path = Path(self.store.get_attachment(identity)['path'])
        path.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, '附件'):
            self.move()
        self.assertEqual(self.store.drafts()[0]['project_id'], self.source)
        self.assertEqual(self.store.chat_header(self.chat)['project_id'], self.source)
        path.write_bytes(b'data')
        with self.store._connection() as db:
            db.execute('INSERT INTO composer_drafts VALUES (?,?,?,?)', (self.target, self.chat, '{}', 'old'))
        with self.assertRaisesRegex(ValueError, '草稿'):
            self.move()
        self.assertEqual(self.store.get_attachment(identity)['project_id'], self.source)

    def test_detach_cli_on_commit_and_restore_on_failure(self):
        data = self.store.data_dir
        for kind in ('agy', 'claude', 'codex'):
            cli_adapter_common.save_session(data, kind, self.chat, 'original-' + kind)
        paths = [cli_adapter_common.session_path(data, kind, self.chat) for kind in ('agy', 'claude', 'codex')]
        paths[-1].write_text(json.dumps({'reset': True}), encoding='utf8')
        before = [p.read_bytes() for p in paths]
        msg = self.store.add_message(self.chat, 'user', 'original text', accept_lifecycle=True)
        item = self.store.organization.for_chat(self.chat)['item']
        upload = self.upload('original')
        self.store.attach_message(msg['id'], [upload])
        self.store.save_draft(self.source, self.chat, 'original draft')
        rename = Path.rename

        def blocked(path, dest):
            if path == paths[1]:
                raise PermissionError('simulated lock')
            return rename(path, dest)

        with patch.object(Path, 'rename', blocked), self.assertRaisesRegex(ValueError, 'CLI'):
            self.move()
        self.assertEqual([p.read_bytes() for p in paths], before)
        self.assertEqual(self.store.chat_header(self.chat)['project_id'], self.source)
        self.assertEqual(self.store.get_attachment(upload)['project_id'], self.source)
        self.assertEqual(self.store.drafts()[0]['project_id'], self.source)
        self.assertEqual(self.store.organization.for_chat(self.chat)['item'], item)
        self.assertTrue(self.move()['cli_detached'])
        for i, path in enumerate(paths[:2]):
            self.assertFalse(path.exists())
            self.assertEqual(next(path.parent.glob('*.before-move-*')).read_bytes(), before[i])
        self.assertEqual(paths[-1].read_bytes(), before[-1])

    def test_http_handler_rechecks_busy_state_and_preserves_legacy_boundary(self):
        import http.client
        import threading
        import server
        app = server.Workbench(self.store.data_dir, worker=Path(__file__))
        httpd = server.WorkbenchHTTPServer(('127.0.0.1', 0), server.Handler)
        self.addCleanup(httpd.server_close)
        httpd.app = app
        app.httpd = httpd
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(httpd.shutdown)
        body = {'id': self.chat, 'project_id': self.target, 'expected_project_id': self.source}

        def post(path='/api/chat/move', **overrides):
            client = http.client.HTTPConnection('127.0.0.1', httpd.server_port, timeout=5)
            try:
                client.request('POST', path, body=json.dumps({**body, **overrides}),
                               headers={'X-Workbench-Token': app.token, 'Content-Type': 'application/json'})
                response = client.getresponse()
                return response.status, json.loads(response.read())
            finally:
                client.close()

        app.runs['test'] = {'chat_id': self.chat, 'status': 'running'}
        self.assertEqual(post()[0], 400)
        app.runs.clear()
        with patch.object(app.handoffs, 'busy', return_value=True):
            self.assertEqual(post()[0], 400)
        managed = self.store.create_chat(self.source, 'fixture', 'model')['id']
        app.teams.ensure(managed, self.source)
        self.assertEqual(post(id=managed)[0], 400)
        self.assertEqual(self.store.chat_header(managed)['project_id'], self.source)
        self.assertEqual(app.teams.context_for_chat(managed)['project_id'], self.source)
        self.assertEqual(post('/api/chat/update')[0], 400)
        self.assertEqual(post(expected_project_id=None)[0], 400)
        self.assertEqual(self.store.chat_header(self.chat)['project_id'], self.source)
        app.save_team_assist(self.chat, True)
        code, data = post()
        self.assertEqual(code, 200, data)
        self.assertEqual(data['chat']['project_id'], self.target)
        self.assertEqual(self.store.chat_header(self.chat)['project_id'], self.target)
        self.assertTrue(app.team_choice(self.chat)['team_assist'])
        # A second window must not silently run a prompt against the new folder.
        with patch.object(app, 'provider', return_value=None):
            with self.assertRaisesRegex(ValueError, '已移到其他项目'):
                app.send(dict(chat_id=self.chat, provider='fixture', model='model', mode='chat',
                              text='stale tab', expected_project_id=self.source))

    def test_stale_busy_archived_auxiliary_or_invalid_destinations(self):
        with self.assertRaisesRegex(ValueError, '变更'):
            chat_transfer.move(self.store, self.chat, self.target, self.target)
        aux = self.store.auxiliary_project(self.source, 'review')['id']
        with self.assertRaises(ValueError):
            chat_transfer.move(self.store, self.chat, aux, self.source)
        for source, origin in [(aux, 'human'), (self.source, 'delegation')]:
            chat = self.store.create_chat(source, 'fixture', 'model', origin=origin)['id']
            with self.assertRaises(ValueError):
                chat_transfer.move(self.store, chat, self.target, source)
        subagent = self.store.create_chat(self.source, 'fixture', 'model', subagent=True)
        with self.assertRaises(ValueError):
            chat_transfer.move(self.store, subagent['id'], self.target, self.source)
        self.store.update_project(self.target, archived=True)
        with self.assertRaisesRegex(ValueError, '归档'):
            self.move()
        self.store.update_project(self.target, archived=False)
        pending = self.store.add_message(self.chat, 'assistant', '', status='pending')
        with self.assertRaisesRegex(ValueError, '运行'):
            self.move()
        self.store.update_message(pending['id'], 'ok', 'complete')
        self.assertFalse(chat_transfer.move(self.store, self.chat, self.source, self.source)['cli_detached'])
        target = next(p for p in self.store.projects() if p['id'] == self.target)
        Path(target['path']).rename(Path(target['path']).with_name('renamed'))
        with self.assertRaises(ValueError):
            self.move()
        self.assertEqual(self.store.chat_header(self.chat)['project_id'], self.source)


if __name__ == '__main__':
    unittest.main()
