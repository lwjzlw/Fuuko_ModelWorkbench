"""Bilibili QR login contracts: synthetic replies, isolated credentials, loopback API."""
import base64
import http.client
import io
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: F401
import bilibili_auth as auth
import server

COOKIES = {'SESSDATA': 'SyntheticSession_123', 'bili_jct': 'SyntheticCsrf_456', 'DedeUserID': '12345'}
HEADERS = [key + '=' + value + '; Domain=.bilibili.com; Path=/; Secure; HttpOnly' for key, value in COOKIES.items()]


class AuthTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-bili-auth-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.enterContext(patch('local_settings.tool_services_dir', return_value=self.root / 'services'))
        self.data = self.root / 'data'
        with auth._LOCK:
            auth._SESSIONS.clear()

    def start(self):
        with patch.object(auth, '_request', return_value=({'url': 'https://passport.bilibili.com/h5-app/passport/login/scan?key=fixture', 'qrcode_key': 'fixture_qr_key'}, [])):
            result = auth.start(self.data)
        self.assertNotIn('qrcode_key', result)
        self.assertTrue(base64.b64decode(result['qr_image'].split(',')[1]).startswith(b'\x89PNG'))
        return result['session_id']

    def login(self, sid=None):
        sid = sid or self.start()
        with patch.object(auth, '_request', return_value=({'code': 0, 'url': 'https://evil.invalid/?SESSDATA=ignore'}, HEADERS)):
            result = auth.poll(self.data, sid)
        self.assertEqual(result['state'], 'complete')
        self.assertFalse(result['verified'])
        self.assertNotIn(COOKIES['SESSDATA'], json.dumps(result))
        return result

    def test_unconfigured_status_does_not_decrypt_or_network(self):
        with patch.object(auth, '_crypt', side_effect=AssertionError), patch.object(auth, '_request', side_effect=AssertionError):
            self.assertEqual(auth.get_cookie(self.data), '')
            self.assertFalse(auth.public_status(self.data)['configured'])

    def test_set_cookie_credentials_encrypted_and_internal_reader(self):
        self.login()
        payload = auth._path(self.data).read_bytes()
        for value in COOKIES.values():
            self.assertNotIn(value.encode(), payload)
            self.assertIn(value, auth.get_cookie(self.data))
            self.assertNotIn(value, json.dumps(auth.public_status(self.data)))

    def test_success_without_headers_does_not_overwrite_old_credentials(self):
        self.login()
        before = auth._path(self.data).read_bytes()
        sid = self.start()
        with patch.object(auth, '_request', return_value=({'code': 0, 'url': 'https://passport.bilibili.com/?SESSDATA=evil'}, [])):
            with self.assertRaisesRegex(ValueError, '完整登录凭据'):
                auth.poll(self.data, sid)
        self.assertEqual(before, auth._path(self.data).read_bytes())

    def test_cancel_and_expiry_keep_old_credentials(self):
        self.login()
        before = auth._path(self.data).read_bytes()
        sid = self.start()
        auth.cancel(self.data, sid)
        with self.assertRaises(ValueError):
            auth.poll(self.data, sid)
        sid = self.start()
        auth._SESSIONS[sid]['expires'] = time.monotonic() - 1
        self.assertEqual(auth.poll(self.data, sid)['state'], 'expired')
        self.assertEqual(before, auth._path(self.data).read_bytes())

    def test_server_expiry_and_scanned_are_not_login(self):
        sid = self.start()
        with patch.object(auth, '_request', return_value=({'code': 86090}, [])):
            self.assertEqual(auth.poll(self.data, sid)['state'], 'scanned')
        auth._SESSIONS[sid]['last_poll'] = 0
        with patch.object(auth, '_request', return_value=({'code': 86038}, [])):
            self.assertEqual(auth.poll(self.data, sid)['state'], 'expired')
        self.assertFalse(auth.public_status(self.data)['configured'])

    def test_rate_limit_does_not_replay_poll(self):
        sid = self.start()
        with patch.object(auth, '_request', return_value=({'code': 86101}, [])) as request:
            auth.poll(self.data, sid)
            auth.poll(self.data, sid)
        self.assertEqual(request.call_count, 1)

    def test_cancel_during_network_cannot_commit_credentials(self):
        sid = self.start()
        def response(*args):
            auth.cancel(self.data, sid)
            return {'code': 0}, HEADERS
        with patch.object(auth, '_request', side_effect=response):
            with self.assertRaisesRegex(ValueError, '已取消'):
                auth.poll(self.data, sid)
        self.assertFalse(auth.public_status(self.data)['configured'])

    def test_stale_login_cannot_overwrite_newer_login(self):
        first, second = self.start(), self.start()
        self.login(second)
        before = auth._path(self.data).read_bytes()
        with patch.object(auth, '_request', return_value=({'code': 0}, HEADERS)):
            with self.assertRaisesRegex(ValueError, '另一处更改'):
                auth.poll(self.data, first)
        self.assertEqual(before, auth._path(self.data).read_bytes())

    def test_logout_cancels_all_sessions_and_removes_only_credential(self):
        self.login()
        sid = self.start()
        unrelated = auth._path(self.data).parent / 'unrelated.dpapi'
        unrelated.write_bytes(b'unchanged')
        self.assertFalse(auth.logout(self.data)['configured'])
        self.assertEqual(auth.get_cookie(self.data), '')
        self.assertEqual(unrelated.read_bytes(), b'unchanged')
        self.assertNotIn(sid, auth._SESSIONS)

    def test_check_distinguishes_invalid_login_and_network_failure(self):
        self.login()
        for valid in (True, False):
            with patch.object(auth, '_request', return_value=({'isLogin': valid}, [])):
                result = auth.check(self.data)
            self.assertEqual(result['logged_in'], valid)
            self.assertTrue(result['verified'])
        with patch.object(auth, '_request', side_effect=ValueError('fixture')):
            result = auth.check(self.data)
        self.assertFalse(result['verified'])
        self.assertTrue(result['configured'])
        for invalid in ({}, {'isLogin': 'true'}, {'isLogin': 1}):
            with patch.object(auth, '_request', return_value=(invalid, [])):
                result = auth.check(self.data)
            self.assertFalse(result['verified'])
            self.assertNotIn('logged_in', result)

    def test_untrusted_url_and_cookie_injection_rejected(self):
        with patch.object(auth, '_request', return_value=({'url': 'https://account.bilibili.com/h5/account-h5/auth/scan-web?key=fixture', 'qrcode_key': 'fixture_qr_key'}, [])):
            current = auth.start(self.data)
        self.assertEqual(current['state'], 'waiting')
        auth.cancel(self.data, current['session_id'])
        for url in ('http://passport.bilibili.com/', 'https://passport.bilibili.com.evil.invalid/', 'https://127.0.0.1/'):
            with self.assertRaises(ValueError):
                auth._request(url)
        with self.assertRaises(ValueError):
            auth._NoRedirect().redirect_request(None, None, None, None, None, None)
        with self.assertRaises(ValueError):
            auth._valid_cookies({**COOKIES, 'SESSDATA': 'injected\r\nheader'})
        with self.assertRaises(ValueError):
            auth.action(self.data, {'action': 'start', 'cookie': 'not-accepted'})
        stream = io.BytesIO(b'error details must never be exposed')
        failure = urllib.error.HTTPError(auth._GENERATE, 412, 'fixture', {}, stream)
        with patch.object(auth.urllib.request.OpenerDirector, 'open', side_effect=failure):
            with self.assertRaisesRegex(ValueError, '请求失败'):
                auth._request(auth._GENERATE)
        self.assertTrue(stream.closed)


class AuthHttpTests(unittest.TestCase):
    def setUp(self):
        AuthTests.setUp(self)
        self.enterContext(patch('foreground.raise_later'))
        self.app = server.Workbench(self.data, worker=Path(__file__))
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.daemon_threads = True
        self.httpd.app = self.app
        self.app.httpd = self.httpd
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)

    def close_server(self):
        self.app.shutdown()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    def request(self, body=None, headers=None, authenticated=True):
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=5)
        fields = {'Content-Type': 'application/json'}
        if authenticated:
            fields['X-Workbench-Token'] = self.app.token
        fields.update(headers or {})
        try:
            connection.request('POST' if body else 'GET', '/api/bilibili-auth', json.dumps(body) if body else None, fields)
            response = connection.getresponse()
            result = json.loads(response.read())
            self.assertNotIn(COOKIES['SESSDATA'], json.dumps(result))
            return response.status, result
        finally:
            connection.close()

    def test_http_auth_and_origin_rejected_before_upstream(self):
        with patch.object(auth, '_request', side_effect=AssertionError('no network')):
            self.assertEqual(self.request(authenticated=False)[0], 401)
            self.assertEqual(self.request({'action': 'start'}, {'Origin': 'https://evil.invalid'})[0], 403)
            self.assertEqual(self.request({'action': 'start'}, {'Host': 'evil.invalid'})[0], 403)

    def test_http_status_and_qr_lifecycle(self):
        self.assertFalse(self.request()[1]['configured'])
        with patch.object(auth, '_request', return_value=({'url': 'https://passport.bilibili.com/scan?key=fixture', 'qrcode_key': 'fixture_qr_key'}, [])):
            code, result = self.request({'action': 'start'})
        self.assertEqual(code, 200)
        self.assertEqual(set(result), {'session_id', 'qr_image', 'expires_in', 'state', 'status'})
        with patch.object(auth, '_request', return_value=({'code': 0}, HEADERS)):
            self.assertEqual(self.request({'action': 'poll', 'session_id': result['session_id']})[1]['state'], 'complete')
        self.assertTrue(self.request()[1]['configured'])
        self.assertFalse(self.request({'action': 'logout'})[1]['configured'])


if __name__ == '__main__':
    unittest.main()
