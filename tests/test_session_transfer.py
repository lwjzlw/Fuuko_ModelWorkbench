"""Session migration over authenticated loopback HTTP, with no model, cloud, phone or live profile."""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import sys
import tempfile
import threading
from unittest.mock import patch
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402
import attachments
from mobile_remote import inbox
import server
import session_transfer as transfer
from store import Store
import transport


def file(identity, name, raw):
    return dict(id=identity, name=name, data=base64.b64encode(raw).decode(), sha256=hashlib.sha256(raw).hexdigest())


def packet():
    settings = dict(provider='手机来源', model='fixture-model', reviewer='二审', reviewerModel='评阅模型',
                    mode='full', effort='high', cli='')
    return dict(version=1, id='f'*64, source_id='1'*32, origin='mobile', title='QQ 清理记录',
        items=[dict(role='user', text='首轮保留', time=1755500000000, attachments=['f0']),
               dict(role='tool', name='qq_scan', args='{"path":"cache"}', ok=True, approvedAt=1755500000001,
                    text='{"ok":true,"bytes":76}', summary='缓存'),
               dict(role='assistant', text='等待清单确认', source='手机来源 · fixture-model'),
               dict(role='assistant', review=True, text='保留原件', source='二审'),
               dict(role='notice', text='2 次模型响应'),
               dict(role='user', text='第二轮要求'),
               dict(role='children', children=[dict(name='子代理 1', status='完成', steps=['检查文件'])]),
               dict(role='tool', name='phone_control', args='{}', unknown=True, text='尚无回执。')],
        files=[file('f0','证据.txt',b'original bytes'),file('f1','证据.txt',b'draft bytes')],
        settings=settings, draft=dict(text='暂不发送', attachments=['f1', 'f0'], settings=settings))


class SessionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='mw-session-transfer-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root/'project').mkdir()
        self.app = server.Workbench(root/'data', worker=Path(__file__))
        self.store = self.app.store
        self.project = self.store.add_project('P', root/'project')['id']
        self.target = dict(project_id=self.project, provider='fixture', model='fixture-model')
        self.http = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.http.app = self.app
        self.app.httpd = self.http
        self.thread = threading.Thread(target=self.http.serve_forever, args=(0.02,), daemon=True)
        self.thread.start()
        self.addCleanup(self.shutdown)
        provider = patch.object(transport, 'providers',
            return_value=[dict(id='fixture', configured=True, models=[dict(id='fixture-model')])])
        provider.start()
        self.addCleanup(provider.stop)
        execute = patch.object(self.app, 'execute', side_effect=AssertionError('unexpected model request'))
        self.execute = execute.start()
        self.addCleanup(execute.stop)

    def shutdown(self):
        self.http.shutdown()
        self.http.server_close()
        self.thread.join(3)
        self.assertEqual(self.app.runs, {})
        self.execute.assert_not_called()

    def post(self, action, body, expected=200, auth=True):
        headers = {'Content-Type': 'application/json'}
        if auth:
            headers['X-Workbench-Token'] = self.app.token
        conn = http.client.HTTPConnection('127.0.0.1', self.http.server_port, timeout=20)
        try:
            conn.request('POST', '/api/session/' + action, json.dumps(body, ensure_ascii=False).encode(), headers)
            reply = conn.getresponse()
            data = json.loads(reply.read())
            self.assertEqual(reply.status, expected, str(data)[:500])
            return data
        finally:
            conn.close()

    def test_complete_history_and_draft_survive_reopen_and_context(self):
        result = self.post('import', dict(self.target, package=packet()))
        self.assertTrue(result['ok'])
        self.assertFalse(result['duplicate'])
        chat = result['chat']
        self.assertEqual((chat['model'], chat['effort']), ('fixture-model', 'high'))
        loaded = Store(self.store.data_dir)
        new = loaded.get_chat(chat['id'])
        source = loaded.get_chat(new['links'][0]['source_chat_id'])
        self.assertTrue(source['archived'])
        self.assertEqual(new['transfer']['settings'], packet()['settings'])
        self.assertEqual(len(new['messages']), len(source['messages']))
        self.assertNotEqual(new['messages'][0]['id'], source['messages'][0]['id'])
        self.assertEqual(new['messages'][1]['tools'][0]['arguments'], {'path': 'cache'})
        self.assertEqual(new['messages'][1]['tools'][0]['result'], {'ok': True, 'bytes': 76})
        self.assertTrue(new['messages'][2]['transfer']['review'])
        self.assertEqual(new['messages'][3]['transfer']['role'], 'notice')
        self.assertEqual(new['messages'][-1]['tools'][0]['status'], 'interrupted')
        self.assertEqual(new['messages'][0]['attachments'][0]['name'], '证据.txt')
        context = loaded.build_context(chat['id'], 'fixture', 'fixture-model')
        self.assertIn('跨设备迁入', context['system'])
        history = json.dumps(context['messages'], ensure_ascii=False)
        for label in ['首轮保留', 'original bytes', '等待清单确认', '第二轮要求']:
            self.assertIn(label, history)
        self.assertNotIn('暂不发送', history)
        self.assertNotIn('draft bytes', history)
        self.assertNotIn('2 次模型响应', history)
        self.assertNotIn('子代理 1', history)
        self.assertIn('[复核意见] 保留原件', history)
        import cli_links
        linked, = cli_links.prepare(loaded, loaded.data_dir, chat['id'])
        self.assertEqual(linked['source_chat_id'],source['id'])
        reference=Path(linked['path']).read_text(encoding='utf-8')
        self.assertIn('等待清单确认',reference)
        self.assertNotIn('暂不发送',reference)
        mid = source['messages'][1]['id']
        route = loaded.linked_message_selection(chat['id'],source['id'],mid)
        evidence = loaded.get_history_evidence(source['id'],*route,mid,'mobile-2')
        self.assertIn('76', str(evidence))
        draft = loaded.drafts()[0]
        self.assertEqual(draft['text'], '暂不发送')
        self.assertEqual(draft['settings'], dict(provider='fixture', model='fixture-model', effort='high'))
        self.assertEqual(draft['attachments'], result['draft']['attachments'])
        self.assertNotIn('path', result['draft']['attachments'][0])
        self.assertNotEqual(draft['attachments'][0]['id'], draft['attachments'][1]['id'])
        back = self.post('export', {'chat_id': chat['id']})['package']
        self.assertEqual(back, self.post('export', {'chat_id': chat['id']})['package'])
        self.assertEqual([i['role'] for i in back['items']], [i['role'] for i in packet()['items']])
        self.assertEqual(back['items'][1]['approvedAt'], packet()['items'][1]['approvedAt'])
        self.assertEqual(back['items'][6]['children'], packet()['items'][6]['children'])
        self.assertEqual(back['items'][3]['review'], True)
        self.assertEqual(back['origin'], 'desktop')
        self.assertEqual(back['settings']['reviewerModel'], '评阅模型')
        self.assertEqual({f['sha256'] for f in back['files']}, {f['sha256'] for f in packet()['files']})
        self.assertEqual(back['draft']['text'], draft['text'])
        self.assertEqual(back['draft']['attachments'], [a['id'] for a in draft['attachments']])

    def test_retry_and_conflict_do_not_replay_or_overwrite_edits(self):
        body = dict(self.target, package=packet())
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.post('import', body), range(4)))
        self.assertEqual(sum(not r['duplicate'] for r in results), 1)
        identity = results[0]['chat']['id']
        self.assertEqual({r['chat']['id'] for r in results}, {identity})
        self.store.save_draft(self.project, identity, '本地正在修改')
        again = self.post('import', body)
        self.assertTrue(again['duplicate'])
        self.assertEqual(again['draft']['text'], '本地正在修改')
        self.store.save_draft(self.project, identity)
        self.assertEqual(self.post('import', body)['draft']['text'], '')
        body['package']['items'][0]['text'] = '被替换'
        self.post('import', body, 400)
        self.assertEqual(self.store.get_chat(identity)['messages'][0]['content'], '首轮保留')
        with self.store._connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM chats').fetchone()[0], 2)
            self.assertEqual(db.execute('SELECT count(*) FROM attachments').fetchone()[0], 2)
            for table in ('message_native', 'message_requests', 'task_states', 'composer_receipts'):
                self.assertEqual(db.execute('SELECT count(*) FROM '+table).fetchone()[0], 0)
        self.assertEqual(len(list((self.store.data_dir/'attachments').iterdir())), 2)

    def test_parser_does_not_lock_other_chats_and_archive_during_parse_cancels_commit(self):
        def parse(_):
            with self.store._connection() as db:
                db.execute('PRAGMA busy_timeout=100')
                db.execute('BEGIN IMMEDIATE')
                db.execute('UPDATE projects SET archived=1 WHERE id=?', (self.project,))
            return 'parsed text', ''
        p = packet()
        p['files'][0]['name'] = 'note.pdf'
        with patch.object(attachments, 'extract_document', side_effect=parse):
            error = self.post('import', dict(self.target, package=p), 400)
        self.assertIn('归档', error['error'])
        self.assertFalse(self.store.chats(self.project))
        self.assertFalse(list((self.store.data_dir/'attachments').iterdir()))

    def test_provider_matching_requires_exact_pair_or_manual_choice(self):
        p = packet()
        body = dict(project_id=self.project, package=p)
        self.assertIn('模型', self.post('import', body, 400)['error'])
        p['settings']['provider'] = 'fixture'
        p['settings']['model'] = 'ambiguous'
        self.post('import', body, 400)
        p['settings']['model'] = self.target['model']
        result = self.post('import', body)
        self.assertEqual(result['chat']['provider'], 'fixture')
        self.assertEqual(result['chat']['model'], 'fixture-model')

    def test_invalid_input_cannot_create_state(self):
        cases = [
            lambda p: p.update(version=2),
            lambda p: p.update(version=True),
            lambda p: p.update(id='../bad'),
            lambda p: p['items'][0].update(role='system'),
            lambda p: p['items'][0].update(attachments=['missing']),
            lambda p: p['items'][0].update(attachments=['f0','f0']),
            lambda p: p['items'][1].update(status='running'),
            lambda p: p['items'][2].update(status='pending'),
            lambda p: p['items'][1].update(text='{"full_result_evidence":{}}'),
            lambda p: p['settings'].update(api_key='not-a-key'),
            lambda p: p['settings'].update(provider='https://synthetic.invalid'),
            lambda p: p['draft'].update(question_id='q'),
            lambda p: p.update(pending=True),
            lambda p: p['files'][0].update(name='../overwrite'),
            lambda p: p['files'][0].update(name='CON.txt'),
            lambda p: p['files'][0].update(data='!!'),
            lambda p: p['files'][0].update(sha256='1'*64),
            lambda p: p['files'].append(p['files'][0]),
            lambda p: p['files'].append(file('f2','unused',b'x')),
        ]
        for n, corrupt in enumerate(cases):
            with self.subTest(case=n):
                p = packet()
                corrupt(p)
                self.post('import', dict(self.target, package=p), 400)
        self.post('import', dict(self.target, package=packet()), 401, auth=False)
        with patch.object(transfer, 'MAX_FILE', 2):
            self.post('import', dict(self.target, package=packet()), 400)
        with patch.object(transfer, 'MAX_FILES', 15):
            self.post('import', dict(self.target, package=packet()), 400)
        with patch.object(transfer, 'MAX_PACKAGE', 128):
            self.post('import', dict(self.target, package=packet()), 400)
        self.store.update_project(self.project, archived=True)
        self.post('import', dict(self.target, package=packet()), 400)
        self.assertFalse(self.store.chats(self.project))
        self.assertFalse((self.store.data_dir/'attachments').exists())

    def test_failed_commit_unwinds_only_new_attachment_copies(self):
        keep = attachments.create(self.store,self.project,'keep.txt',b'keep')
        with patch.object(transfer._Snapshot, 'continue_chat', side_effect=ValueError('mock failure')):
            self.post('import', dict(self.target, package=packet()), 400)
        self.assertFalse(self.store.chats(self.project))
        self.assertEqual([f.name for f in (self.store.data_dir/'attachments').iterdir()], [keep['id']])
        self.assertEqual(attachments.checked_path(self.store, self.store.get_attachment(keep['id'])).read_bytes(), b'keep')
        self.assertFalse(self.post('import', dict(self.target, package=packet()))['duplicate'])

    def test_desktop_export_uses_ledger_process_attachments_not_transport_state(self):
        chat = self.store.create_chat(self.project,'fixture','fixture-model', title='工作中')
        first = self.store.add_message(chat['id'], 'user', '开始'+'a'*50000+'末尾')
        f = attachments.create(self.store,self.project,'note.txt',b'same body')
        self.store.attach_message(first['id'],[f['id']])
        msg = self.store.add_message(chat['id'], 'assistant','',provider='fixture',model='fixture-model',status='pending')
        self.post('export', {'chat_id':chat['id']}, 400)
        self.store.save_process_segment(msg['id'],1,1,'可见步骤')
        self.store.save_tools(msg['id'],[dict(name='scan',call_id='call1',arguments={'x':4},
                                        result=dict(ok=True, matched=3),status='complete',after_segment=1)])
        self.store.update_message(msg['id'], '完成', 'complete')
        self.store.save_draft(self.project, chat['id'], 'Desktop 草稿')
        with self.store._connection() as db:
            db.execute('INSERT INTO message_native VALUES (?,?,?,?,?,?,?)',
                       (msg['id'],'fixture','fixture-model','test','private endpoint','hidden vendor state','date'))
        p = self.post('export', {'chat_id':chat['id']})['package']
        self.assertEqual(p['items'][0]['text'],first['content'])
        self.assertEqual(p['items'][1]['call_id'],'call1')
        self.assertEqual(json.loads(p['items'][1]['text']),dict(ok=True,matched=3))
        self.assertEqual(p['items'][2]['process'][0]['text'],'可见步骤')
        self.assertNotIn('private endpoint',str(p))
        self.assertNotIn('hidden vendor state',str(p))
        self.assertEqual(p['draft']['text'], 'Desktop 草稿')
        override = {'text':'Workstation 草稿','attachment_ids':[f['id']]}
        q = self.post('export', {'chat_id':chat['id'],'draft':override})['package']
        self.assertEqual(q['draft']['text'],override['text'])
        self.assertEqual(self.store.drafts()[0]['text'],'Desktop 草稿')
        self.assertNotEqual(p['id'],q['id'])
        q['id'] = 'a'*64
        q['origin'] = 'mobile'
        imported = self.post('import', dict(self.target, package=q))
        again = self.store.get_chat(imported['chat']['id'])
        self.assertEqual(again['messages'][1]['process'][0]['text'],'可见步骤')
        self.assertEqual(again['messages'][1]['tools'][0]['call_id'],'call1')
        self.assertEqual(again['messages'][1]['tools'][0]['after_segment'],1)
        self.assertEqual(again['messages'][1]['tools'][0]['result'],dict(ok=True,matched=3))

    def test_cross_project_draft_and_volatile_paths_fail_closed(self):
        project = self.store.data_dir/'other'
        project.mkdir()
        other = self.store.add_project('other',project)
        foreign = attachments.create(self.store,other['id'],'other.txt',b'other')
        chat = self.store.create_chat(self.project,'fixture','fixture-model')
        self.post('export',dict(chat_id=chat['id'],draft={'text':'', 'attachment_ids':[foreign['id']]}),400)
        self.store.save_draft(self.project,chat['id'],'draft',files=['volatile.txt'])
        self.post('export',dict(chat_id=chat['id']),400)

    def test_followup_files_and_external_tool_receipts_roundtrip(self):
        from tool_output_store import save_text
        chat = self.store.create_chat(self.project,'fixture','fixture-model')
        self.store.add_message(chat['id'],'user','查看')
        reply = self.store.add_message(chat['id'],'assistant','完成',provider='fixture',model='fixture-model')
        attachment = attachments.create(self.store, self.project, 'supplement.txt', b'added later')
        original = '原始回执' * 83000
        ref = save_text(self.store.data_dir,reply['id'],'run1',original)
        self.store.save_tools(reply['id'], [
            dict(name='user_followup', status='complete', call_id='note-'+'f'*32,
                 arguments=dict(text='补充',attachments=[attachment]),result=dict(ok=True,result=dict(delivered=True))),
            dict(name='run_command',status='complete',call_id='run1',arguments=dict(command='echo'),
                 result=dict(ok=True,result=dict(output='preview',output_evidence=ref,running=False)))])
        p = self.post('export',dict(chat_id=chat['id']))['package']
        self.assertEqual(p['items'][1]['attachments'], [attachment['id']])
        self.assertEqual(base64.b64decode(p['files'][0]['data']),b'added later')
        self.assertEqual(json.loads(p['items'][2]['text'])['result']['output'],original)
        self.assertNotIn('output_evidence',p['items'][2]['text'])
        p['items'][1]['attachments']=['f1']
        p['files'][0]['id']='f1'
        p['origin']='mobile'
        response = self.post('import',dict(self.target,package=p))
        self.assertEqual(self.store.sidebar()['last_transfer'], response['chat']['id'])
        new = self.store.get_chat(response['chat']['id'])
        receipts = new['messages'][1]['tools']
        remapped = receipts[0]['arguments']['attachments'][0]['id']
        self.assertNotEqual(remapped,attachment['id'])
        self.assertEqual(self.store.get_attachment(remapped)['extracted_text'],'added later')
        self.assertEqual(receipts[1]['result']['result']['output'],original)
        self.assertEqual(self.post('export',dict(chat_id=new['id']))['package']['items'][1]['attachments'],[remapped])
        import chat_transfer
        target_dir = self.store.data_dir.parent/'second'
        target_dir.mkdir()
        destination = self.store.add_project('Second',target_dir)
        chat_transfer.move(self.store,new['id'],destination['id'],self.project)
        moved = self.post('export',dict(chat_id=new['id']))['package']
        archived = self.post('export',dict(chat_id=new['links'][0]['source_chat_id']))['package']
        self.assertEqual(archived['items'][1]['attachments'],[remapped])
        self.assertNotEqual(moved['items'][1]['attachments'],[remapped])
        self.assertEqual(moved['files'][0]['sha256'],archived['files'][0]['sha256'])

    def test_pending_and_deleted_attachment_never_export_partial_packages(self):
        chat = self.store.create_chat(self.project,'fixture','fixture-model')
        self.app.runs['mock'] = dict(chat_id=chat['id'],status='running')
        try:
            self.post('export',dict(chat_id=chat['id']),400)
        finally:
            self.app.runs.clear()
        attachment = attachments.create(self.store, self.project, 'missing.txt', b'lost')
        self.store.save_draft(self.project,chat['id'],'',attachment_ids=[attachment['id']])
        attachments.checked_path(self.store,self.store.get_attachment(attachment['id'])).unlink()
        self.post('export',dict(chat_id=chat['id']),400)

    def test_unchanged_source_content_different_chats_get_distinct_ids(self):
        a,b = [self.store.create_chat(self.project,'fixture','fixture-model') for _ in range(2)]
        x,y = [self.post('export',dict(chat_id=r['id']))['package']['id'] for r in (a,b)]
        self.assertNotEqual(x,y)

    def test_staged_import_only_acknowledges_after_commit(self):
        p = packet()
        key = p['id']
        body = dict(self.target, id=key)
        with patch.object(inbox,'list_staged',return_value={'ok':True,'items':[{'id':key}]}):
            self.assertEqual(self.post('inbox',{})['items'][0]['id'],key)
        with patch.object(inbox,'fetch_staged',return_value=p), patch.object(inbox,'acknowledge') as ack:
            self.post('receive', dict(body,id='a'*64), 400)
            self.post('receive', dict(body,provider='unavailable'), 400)
            ack.assert_not_called()
            def fail_once(_):
                with self.store._connection() as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM session_transfers').fetchone()[0], 1)
                raise ValueError('offline')
            ack.side_effect = fail_once
            result = self.post('receive',body)
            self.assertTrue(result['ok'])
            self.assertIn('warning',result)
            ack.side_effect = None
            again = self.post('receive',body)
            self.assertTrue(again['duplicate'])
            self.assertEqual(again['chat'], result['chat'])
            self.assertEqual(ack.call_count,2)
            self.assertNotIn('warning',again)

    def test_isolated_gateway_and_encrypted_mailbox_to_real_store(self):
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        except ModuleNotFoundError:
            self.skipTest('Install mobile_remote/requirements.txt')
        from mobile_remote import gateway, session_relay
        root = self.store.data_dir.parent
        (self.store.data_dir/'session.json').write_text(
            json.dumps(dict(port=self.http.server_port, token=self.app.token)), encoding='utf-8')
        gate = gateway.Gateway(self.store.data_dir, root/'gateway', autostart=False)
        remote = gateway.make_server(gate, port=0)
        token = gate.token.encode()
        (root/'mail').mkdir()
        with patch.object(inbox,'_secret',return_value=token):
            mailbox = session_relay.Mailbox(root/'mail', inbox.verifier(), port=0)
        for srv in (mailbox,remote):
            thread = threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True)
            thread.start()
            self.addCleanup(thread.join, 3)
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)

        def send(srv, path, body, auth, expected=200):
            connection = http.client.HTTPConnection('127.0.0.1', srv.server_port, timeout=20)
            try:
                binary = isinstance(body,bytes)
                connection.request('POST',path,body if binary else json.dumps(body,ensure_ascii=False).encode(),
                    {'Content-Type': 'application/octet-stream' if binary else 'application/json',
                     'Authorization':'Bearer '+auth, 'X-Request-ID':secrets.token_hex(16)})
                response = connection.getresponse()
                result = json.loads(response.read())
                self.assertEqual(response.status,expected,str(result)[:160])
                return result
            finally:
                connection.close()

        path = '/mw/api/session/'
        p = packet()
        # Cross the ordinary 256000-byte request boundary using a real upload.
        p['files'][0] = file('f0','large.txt',b'x'*270000)
        delivered = send(remote,path+'import',dict(self.target,package=p),gate.token)
        self.assertFalse(delivered['duplicate'])
        back = send(remote,path+'export',{'chat_id':delivered['chat']['id']},gate.token)['package']
        self.assertEqual({f['sha256'] for f in back['files']},{f['sha256'] for f in p['files']})
        send(remote,path+'inbox',{},gate.token,404)
        with gate.database() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM requests').fetchone()[0],0)
        p['id'] = key = secrets.token_hex(32)
        iv = secrets.token_bytes(12)
        encrypted = iv + AESGCM(inbox.derive(token,b'content')).encrypt(
            iv, json.dumps(p,ensure_ascii=False).encode(),key.encode())
        send(mailbox,'/'+key,encrypted,inbox.auth(token))
        with patch.object(inbox,'_base',return_value=f'http://127.0.0.1:{mailbox.server_port}/'), \
                patch.object(inbox,'_secret',return_value=token):
            self.assertEqual(self.post('inbox',{})['items'][0]['id'],key)
            self.post('receive',dict(self.target,id=key,model=''),400)
            self.assertTrue((root/'mail'/key).exists())
            received = self.post('receive',dict(self.target,id=key))
            self.assertNotIn('warning',received)
            self.assertEqual(self.post('inbox',{})['items'],[])
            self.assertEqual(received['draft']['text'],p['draft']['text'])
            self.assertEqual(self.store.get_chat(received['chat']['id'])['messages'][0]['content'],'首轮保留')


if __name__ == '__main__':
    unittest.main()
