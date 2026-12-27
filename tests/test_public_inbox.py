"""Synthetic self-hosting configuration tests. Never read a user's token or connect to a real host."""
import hashlib
import http.client
import json
from pathlib import Path
import secrets
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from mobile_remote import inbox, remote_paths, session_relay


class PublicInbox(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.config = {}
        self.open = Mock()
        for item in [patch.object(remote_paths, 'state_dir', return_value=self.folder),
                     patch.object(remote_paths.local_settings, 'load', return_value=self.config),
                     patch.object(inbox.urllib.request, 'build_opener', return_value=self.open)]:
            item.start()
            self.addCleanup(item.stop)

    def pair(self):
        token = secrets.token_urlsafe(32).encode('ascii')
        (self.folder / 'access-token.txt').write_bytes(token)
        return token

    def test_unconfigured_and_malformed_never_connect(self):
        self.pair()
        for host in ['', None, False, 'http://mw.demo.test', 'mw.demo.test/mw/', 'mw.demo.test:443',
                     'mw.demo.test#x', 'mw.demo.test?x=1', 'a' + '@' + 'mw.demo.test',
                     '127.0.0.1', 'localhost', 'appassets.androidplatform.net', 'site.example',
                     'example.invalid', 'mw.localhost', 'xn--abc.site', 'µ.demo.test',
                     '-a.site', 'a-.site', 'site.', 'x' * 64 + '.test']:
            self.config['remote_inbox_host'] = host
            with self.subTest(host=host), self.assertRaisesRegex(ValueError, 'remote_inbox_host'):
                inbox.list_staged()
        self.open.open.assert_not_called()

    def test_verifier_contains_only_the_hash(self):
        self.config['remote_inbox_host'] = 'MW.Demo.Test'
        with self.assertRaisesRegex(ValueError, '配对'):
            inbox.list_staged()
        token = self.pair()
        inbox.write_verifier()
        value = (self.folder / 'inbox-verifier.sha256').read_bytes().strip()
        self.assertEqual(value, hashlib.sha256(inbox.auth(token).encode('ascii')).hexdigest().encode('ascii'))
        self.assertNotIn(token, value)
        self.assertNotIn(inbox.auth(token).encode('ascii'), value)
        with self.assertRaisesRegex(ValueError, '已存在'):
            inbox.write_verifier()
        self.open.open.assert_not_called()

    def test_explicit_https_and_no_redirects(self):
        token = self.pair()
        self.config['remote_inbox_host'] = 'MW.Demo.Test'
        reply = Mock(status=200)
        reply.read.return_value = json.dumps({'items': []}).encode('ascii')
        self.open.open.return_value = unittest.mock.MagicMock()
        self.open.open.return_value.__enter__.return_value = reply
        self.assertEqual(inbox.list_staged(), {'ok': True, 'items': []})
        request = self.open.open.call_args.args[0]
        self.assertEqual(request.full_url, 'https://mw.demo.test/mw/inbox/list')
        self.assertEqual(request.get_header('Authorization'), 'Bearer ' + inbox.auth(token))
        self.assertNotIn(token.decode(), str(request.headers))
        handler = inbox.urllib.request.build_opener.call_args.args[0]
        self.assertIsNone(handler.redirect_request(request, None, 302, '', {}, 'https://another.test'))

    def test_missing_optional_library_is_actionable(self):
        with patch.dict(sys.modules, {'cryptography.hazmat.primitives.ciphers.aead': None}):
            with self.assertRaisesRegex(ValueError, 'requirements.txt'):
                inbox.unseal(b'fixture', '1' * 64, b'fixture')
        self.open.open.assert_not_called()

    def test_same_size_retry_and_quota(self):
        token = secrets.token_bytes(32)
        first, second = secrets.token_hex(32), secrets.token_hex(32)
        login = inbox.auth(token)
        box = session_relay.Mailbox(self.folder, hashlib.sha256(login.encode()).hexdigest(), 0)
        self.addCleanup(box.server_close)
        thread = threading.Thread(target=box.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(box.shutdown)

        def post(key, data, expected):
            client = http.client.HTTPConnection('127.0.0.1', box.server_port, timeout=3)
            try:
                client.request('POST', '/' + key, body=data, headers={
                    'Authorization': 'Bearer ' + login, 'Content-Type': 'application/octet-stream'})
                response = client.getresponse()
                response.read()
                self.assertEqual(response.status, expected)
            finally:
                client.close()

        with patch.object(session_relay, 'CAPACITY', 128):
            post(first, b'a'*64, 200)
            post(first, b'b'*64, 200)
            for size in (63, 65):
                post(first, b'c'*size, 409)
            post(second, b'd'*65, 409)
            post(second, b'd'*64, 200)
            post(first, b'e'*64, 200)
            with patch.object(session_relay, 'CAPACITY', 127):
                post(first, b'f'*64, 409)
        self.assertEqual((self.folder / first).read_bytes(), b'e'*64)
        self.assertEqual((self.folder / second).read_bytes(), b'd'*64)
