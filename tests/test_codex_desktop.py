"""Native Desktop boundary and at-most-once delivery, without the user's Codex home."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from http.server import ThreadingHTTPServer
from pathlib import Path
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths
from codex_desktop import DesktopCodex, DesktopError
from mobile_remote.gateway import Gateway
from tests.test_mobile_remote import HttpHelper
import server
import transport


class Synthetic:
    def __init__(self, folder):
        self.rows = [self.row(folder)]
        self.queue = []
        self.lose_response = False
        self.mutations = 0

    @staticmethod
    def row(folder, **kw):
        return dict(dict(id=str(uuid.uuid4()), source='vscode', originator='Codex Desktop',
                         cwd=str(folder), model='test', modelProvider='openai', name='Native',
                         createdAt=100, updatedAt=200, preview='private', path='hidden'), **kw)

    def connection(self):
        return nullcontext(self.call)

    def available(self): return True
    def close(self): pass

    def call(self, method, **params):
        if method == 'thread/list':
            assert params['currentAccountOnly'] and not params['archived'] and params['sourceKinds']==['vscode']
            if 'includedThreadIds' in params:
                return {'data':[r for r in self.rows if r['id'] in params['includedThreadIds']]}
            start = int(params.get('cursor') or 0)
            return {'data':self.rows[start:start+2], 'nextCursor':str(start+2) if len(self.rows)>start+2 else None}
        if method == 'thread/turns/list': return {'data':[]}
        if method == 'thread/queue/list': return {'data':list(self.queue)}
        if method == 'thread/queue/add':
            self.mutations += 1
            row = dict(params, id=str(uuid.uuid4()), secret='never return')
            self.queue.append(row)
            if self.lose_response:
                raise TimeoutError('lost response')
            return {'queuedSubmission':row}
        raise AssertionError(method)


class NativeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.projects = [dict(id='first', name='Project', path=str(self.root)),
                         dict(id='sub', name='Nested', path=str(self.root/'sub')),
                         dict(id='archived', path=str(self.root/'archived'), archived=True),
                         dict(id='aux', path=str(self.root/'aux'), kind='auxiliary')]
        self.api = Synthetic(self.root)
        self.desktop = DesktopCodex(self.root, lambda:self.projects, self.api)
        self.chat_id = 'codex:' + self.api.rows[0]['id']
        self.body = dict(chat_id=self.chat_id, text='测试消息', request_id=uuid.uuid4().hex)

    def test_discovery_and_direct_access_use_same_filter(self):
        hidden = [self.api.row(self.root, **kw) for kw in (
            dict(source='exec'), dict(originator='model_workbench'), dict(parentThreadId='p'),
            dict(attachedToThreadId='a'),dict(threadSource='automation'),dict(ephemeral=True),
            dict(archived=True), dict(modelProvider='mw_gateway'),dict(id='../../data'))]
        hidden += [self.api.row(self.root / n) for n in ('archived','aux')]
        self.api.rows = hidden + self.api.rows + [self.api.row(self.root/'sub'/'x', name='第二条')]
        first = self.desktop.threads({'limit':'1'})
        self.assertEqual(first['chats'][0]['id'], self.chat_id)
        self.assertEqual(first['next_offset'], 1)
        second = self.desktop.threads({'offset':'1'})
        self.assertEqual(second['chats'][0]['project_id'], 'sub')
        self.assertEqual(self.desktop.threads({'q':'nested', 'project_id':'sub'}), second)
        self.assertNotIn('private', str(first))
        self.assertNotIn(str(self.root), str(first))
        for row in hidden:
            identity = 'codex:' + row['id']
            with self.assertRaises(DesktopError): self.desktop.thread({'id':identity})
            with self.assertRaises(DesktopError): self.desktop.queue(dict(self.body,chat_id=identity))
        self.assertFalse(self.api.queue)

    def test_recheck_pending_no_second_send(self):
        self.api.lose_response = True
        with self.assertRaises(TimeoutError): self.desktop.queue(self.body)
        new = DesktopCodex(self.root, lambda:self.projects, self.api)
        receipt = new.queue(dict(self.body,check_only=True))
        self.assertEqual(receipt['client_id'],self.api.queue[0]['clientUserMessageId'])
        self.assertEqual(receipt,new.queue(self.body))
        self.assertEqual(self.api.mutations, 1)
        with self.assertRaises(DesktopError): new.queue(dict(self.body,text='changed'))
        self.assertNotIn('测试消息'.encode(), new.path.read_bytes())

    def test_missing_never_retries(self):
        with self.assertRaises(DesktopError): self.desktop.queue(dict(self.body,check_only=True))
        self.api.lose_response = True
        with self.assertRaises(TimeoutError): self.desktop.queue(self.body)
        self.api.queue.clear()
        with self.assertRaises(DesktopError): self.desktop.queue(self.body)
        self.assertEqual(self.api.mutations, 1)

    def test_validation_and_concurrency(self):
        for kw in (dict(chat_id='1234'),dict(text=' '),dict(text='x'*64001),dict(request_id='1'),dict(model='y'),
                   dict(check_only='false'),dict(cwd='path')):
            with self.assertRaises(DesktopError): self.desktop.queue(dict(self.body,**kw))
        for q in ({'limit':101},{'limit':'1.5'},{'offset':-1},{'sourceKinds':'exec'}):
            with self.assertRaises(DesktopError): self.desktop.threads(q)
        with ThreadPoolExecutor(6) as pool:
            receipts = list(pool.map(self.desktop.queue, [self.body]*6))
        self.assertEqual(self.api.mutations, 1)
        self.assertTrue(all(x == receipts[0] for x in receipts))
        self.api.rows.clear()
        with self.assertRaises(DesktopError): self.desktop.queue(self.body)

    def test_fixed_link_no_caller_url(self):
        with patch.object(os,'startfile',create=True) as launch:
            self.desktop.open_on_pc({'chat_id':self.chat_id})
            with self.assertRaises(DesktopError): self.desktop.open_on_pc({'chat_id':self.chat_id+'?prompt=xyz'})
            with self.assertRaises(DesktopError): self.desktop.open_on_pc({'chat_id':self.chat_id,'url':'file:///test'})
            self.api.rows.clear()
            with self.assertRaises(DesktopError): self.desktop.open_on_pc({'chat_id':self.chat_id})
            launch.assert_called_once_with('codex://threads/' + self.chat_id[6:])
        self.assertEqual(self.api.mutations,0)


class NativeGatewayTests(HttpHelper, unittest.TestCase):
    """Exercise both HTTP layers; only the CLI boundary uses a fake."""
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        data = self.root/'data'
        self.app = server.Workbench(data,worker=Path(__file__))
        self.addCleanup(self.app.shutdown)
        self.fake = Synthetic(self.root)
        self.app.codex_desktop = DesktopCodex(data,self.app.store.projects,self.fake)
        backend = ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
        self.addCleanup(backend.server_close)
        self.addCleanup(backend.shutdown)
        self.app.httpd = backend
        backend.app = self.app
        threading.Thread(target=backend.serve_forever, daemon=True).start()
        (data/'session.json').write_text(json.dumps(dict(port=backend.server_port,token=self.app.token)),encoding='utf-8')
        self.gateway = Gateway(data,self.root/'remote',autostart=False)
        self.start_remote()
        self.addCleanup(self.stop_remote)

    def test_both_servers(self):
        with patch.object(transport,'providers',return_value=[]):
            status,_,boot = self.request(path='/api/bootstrap')
        self.assertEqual(status,200)
        self.assertTrue(boot['codex_desktop'])
        self.assertEqual(self.request(path='/api/codex/threads',auth=False)[0],401)
        self.assertEqual(self.request(path='/api/codex/threads?archived=true')[0],404)
        status,_,data = self.request(path='/api/codex/threads')
        self.assertEqual(status,200)
        identity = data['chats'][0]['id']
        body = dict(chat_id=identity,text='only once')
        path = '/api/codex/queue'
        self.assertEqual(self.request('POST',path,dict(body,request_id='injected'))[0],400)
        self.assertEqual(self.request('POST',path,body,auth=False)[0],401)
        self.assertEqual(self.request('POST',path,body,headers={'X-MW-Check-Only':'1'})[0],409)
        self.assertEqual(self.fake.mutations,0)
        headers = {'X-Request-ID':uuid.uuid4().hex}
        self.fake.lose_response = True
        self.assertEqual(self.request('POST',path,body,headers=headers)[0],502)
        status,_,receipt = self.request('POST',path,body,headers=headers)
        self.assertEqual(status,200)
        self.assertTrue(receipt['queued'])
        self.assertEqual(self.request('POST',path,body,headers=headers)[2],receipt)
        self.assertEqual(self.request('POST',path,dict(body,text='changed'),headers=headers)[0],409)
        status,_,detail = self.request(path='/api/codex/thread?id='+identity)
        self.assertEqual(status,200)
        self.assertEqual(detail['chat']['queue_count'],1)
        self.assertEqual(detail['chat']['messages'][0]['client_id'],receipt['client_id'])
        self.assertNotIn('never return',str(detail))
        self.assertNotIn('hidden',str(detail))
        with patch.object(os,'startfile',create=True) as launch:
            self.assertEqual(self.request('POST','/api/codex/open',{'chat_id':identity})[0],200)
            launch.assert_called_once()
        self.assertEqual(self.fake.mutations,1)
