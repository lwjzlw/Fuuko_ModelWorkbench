"""Offline gateway and mailbox integration. Only synthetic packages and loopback sockets."""
import json
import os
from pathlib import Path
import secrets
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import urllib.request
import urllib.error
try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except ModuleNotFoundError:
    AESGCM = None
from mobile_remote import gateway, inbox, session_relay


class RelayTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.token = secrets.token_bytes(32)
        self.key = secrets.token_hex(32)
        self.packet = {'id': self.key, 'origin': 'mobile', 'version': 1, 'title': '测试',
                       'draft': {'text': 'draft sensitive'}, 'items': []}
        with patch.object(inbox, '_secret', return_value=self.token):
            box = session_relay.Mailbox(self.root, inbox.verifier(), 0)
        self.base = f'http://127.0.0.1:{box.server_port}/'
        self.addCleanup(box.server_close)
        threading.Thread(target=box.serve_forever, kwargs={'poll_interval': .01}, daemon=True).start()
        self.addCleanup(box.shutdown)
        for key, value in [('_base', lambda: self.base), ('_secret', lambda: self.token)]:
            mocked = patch.object(inbox, key, value)
            mocked.start()
            self.addCleanup(mocked.stop)
        if self._testMethodName == 'test_gateway_does_not_record_or_execute_transfer':
            return
        if AESGCM is None:
            self.skipTest('Install mobile_remote/requirements.txt')
        iv = secrets.token_bytes(12)
        self.data = iv + AESGCM(inbox.derive(self.token, b'content')).encrypt(
            iv, json.dumps(self.packet).encode(), self.key.encode())

    def upload(self, token=None, key=None):
        req = urllib.request.Request(self.base + (key or self.key), data=self.data, headers={
            'Authorization': 'Bearer ' + (token or inbox.auth(self.token)),
            'Content-Type': 'application/octet-stream'})
        with urllib.request.urlopen(req, timeout=3) as r:
            self.assertIn('no-store', r.headers['Cache-Control'])
            return json.load(r)

    def test_receive_and_retry(self):
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.upload('wrong')
        self.assertEqual(err.exception.code, 401)
        err.exception.close()
        self.assertEqual(self.upload(), self.upload())
        self.assertEqual(len(inbox.list_staged()['items']), 1)
        self.assertNotIn(b'draft sensitive', (self.root / self.key).read_bytes())
        self.assertEqual(inbox.fetch_staged(self.key), self.packet)
        self.assertEqual(inbox.fetch_staged(self.key), self.packet)
        inbox.acknowledge(self.key)
        inbox.acknowledge(self.key)
        self.assertFalse(inbox.list_staged()['items'])

    def test_corrupt_relabel_expiry_and_bounds(self):
        self.upload()
        for key, data in [(self.key,self.data[:-1]+bytes([self.data[-1]^1])), ('0'*64,self.data),
                          ('../anything',self.data)]:
            with self.assertRaises(ValueError):
                inbox.unseal(self.token, key, data)
        os.utime(self.root / self.key, (1,1))
        self.assertEqual(inbox.list_staged()['items'], [])
        self.assertFalse((self.root / self.key).exists())
        with patch.object(session_relay, 'LIMIT', 40), self.assertRaises(urllib.error.HTTPError) as exc:
            self.upload()
        exc.exception.close()

    def test_gateway_does_not_record_or_execute_transfer(self):
        client = Mock()
        client.post.return_value = {'ok': True}
        gate = gateway.Gateway(self.root / 'data', self.root / 'gate', client_factory=lambda:client)
        for endpoint, body in [('export', {'chat_id':'demo'}), ('import', {'package':self.packet})]:
            path = '/api/session/' + endpoint
            self.assertEqual(gate.mutate(path, body, self.key), (200, {'ok':True}))
            client.post.assert_called_with(path, body)
            for opts in [{'send_now':True}, {'text':'extra'}]:
                with self.assertRaises(gateway.RemoteError):
                    gate.mutate(path, {**body,**opts}, self.key)
        for endpoint in ['inbox','receive']:
            with self.assertRaises(gateway.RemoteError):
                gate.mutate('/api/session/'+endpoint, {}, self.key)
        self.assertEqual(client.post.call_count,2)
        with gate.database() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM requests').fetchone()[0], 0)
