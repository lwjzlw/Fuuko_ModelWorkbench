"""Real loopback rejection/close regression, with no model or external network."""
from __future__ import annotations

import http.client
from http.server import ThreadingHTTPServer
import queue
import socket
import threading
import time
from types import SimpleNamespace
import unittest

import server


class CountingReader:
    def __init__(self, stream):
        self.stream = stream
        self.count = 0

    def read(self, size):
        raw = self.stream.read(size)
        self.count += len(raw)
        return raw

    def read1(self, size):
        raw = self.stream.read1(size)
        self.count += len(raw)
        return raw

    def __getattr__(self, name):
        return getattr(self.stream, name)


class ObservedHandler(server.Handler):
    def do_POST(self):
        self.rfile = CountingReader(self.rfile)
        started = time.monotonic()
        try:
            super().do_POST()
        finally:
            self.server.finished.put((self.rfile.count, time.monotonic() - started))


class RejectedBodyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(('127.0.0.1', 0), ObservedHandler)
        cls.httpd.daemon_threads = True
        cls.httpd.app = SimpleNamespace(token='synthetic-token', last_seen=0)
        cls.httpd.finished = queue.Queue()
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(2)

    def finished(self):
        count, elapsed = self.httpd.finished.get(timeout=2)
        self.assertLess(elapsed, 1.0, 'early rejection blocked on request body')
        return count

    def connect(self, length, *, auth=False, extra=(), path='/api/attachments?name=test.txt'):
        peer = socket.create_connection(('127.0.0.1', self.httpd.server_port), timeout=2)
        self.addCleanup(peer.close)
        headers = [f'POST {path} HTTP/1.1', f'Host: 127.0.0.1:{self.httpd.server_port}',
                   'Content-Type: text/plain', f'Content-Length: {length}']
        if auth:
            headers.append('X-Workbench-Token: synthetic-token')
        headers.extend(extra)
        peer.sendall(('\r\n'.join(headers) + '\r\n\r\n').encode('ascii'))
        return peer

    def response(self, peer, expected):
        response = http.client.HTTPResponse(peer)
        response.begin()
        self.assertEqual(response.status, expected)
        self.assertEqual(response.getheader('Connection'), 'close')
        raw = response.read()
        self.assertIn(b'error', raw)
        return response

    def test_error_is_delivered_before_delayed_body_then_body_is_drained(self):
        # The previous handler closed immediately with this declared body
        # unread, allowing Windows RST to discard the 401 response.
        body = b'private synthetic rejected body'
        peer = self.connect(len(body))
        self.response(peer, 401)
        peer.sendall(body)
        self.assertEqual(self.finished(), len(body))

    def test_original_auth_origin_type_rejections_keep_error_response(self):
        for _ in range(12):
            for headers, status in (({}, 401), ({'X-Workbench-Token': 'bad'}, 401),
                                    ({'Host': 'attacker.invalid'}, 403),
                                    ({'Origin': 'https://attacker.invalid'}, 403),
                                    ({'X-Workbench-Token': 'synthetic-token'}, 400)):
                with self.subTest(headers=headers, iteration=_):
                    connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=2)
                    try:
                        body = b'synthetic-body'
                        connection.request('POST', '/api/attachments?name=test.txt', body,
                                           {'Content-Type': 'text/plain', **headers})
                        response = connection.getresponse()
                        self.assertEqual(response.status, status)
                        self.assertIn(b'error', response.read())
                        self.assertEqual(self.finished(), len(body))
                    finally:
                        connection.close()

    def test_incomplete_and_trickle_bodies_have_total_deadline(self):
        peer = self.connect(4096)
        self.response(peer, 401)
        self.assertEqual(self.finished(), 0)
        peer = self.connect(4096)
        self.response(peer, 401)
        stop = threading.Event()
        def trickle():
            while not stop.wait(.01):
                try: peer.sendall(b'x')
                except OSError: return
        sender = threading.Thread(target=trickle, daemon=True)
        sender.start()
        try:
            count = self.finished()
            self.assertGreater(count, 0)
            self.assertLess(count, 100)
        finally:
            stop.set()
            sender.join(1)

    def test_large_declared_body_is_not_read_without_limit(self):
        peer = self.connect(10**18)
        self.response(peer, 401)
        # Send only the drain cap. The advertised length must not control time
        # or allocation, and finishing must not await the rest of that length.
        peer.sendall(b'x' * server.Handler.REJECT_DRAIN_BYTES)
        self.assertEqual(self.finished(), server.Handler.REJECT_DRAIN_BYTES)

    def test_ambiguous_or_invalid_framing_rejected_without_body_reads(self):
        for length, extra in [('2', ('Content-Length: 2',)),
                              ('2', ('Content-Length: 3',)),
                              ('2', ('Transfer-Encoding: chunked',)),
                              ('2, 2', ()), ('-1', ()), ('1' * 30, ())]:
            with self.subTest(length=length, extra=extra):
                peer = self.connect(length, auth=True, extra=extra)
                self.response(peer, 400)
                self.assertEqual(self.finished(), 0)

    def test_already_read_invalid_json_does_not_wait_or_consume_next_bytes(self):
        peer = socket.create_connection(('127.0.0.1', self.httpd.server_port), timeout=2)
        self.addCleanup(peer.close)
        raw = (f'POST /api/unknown HTTP/1.1\r\nHost: 127.0.0.1:{self.httpd.server_port}\r\n'
               'X-Workbench-Token: synthetic-token\r\nContent-Type: application/json\r\n'
               'Content-Length: 1\r\n\r\n').encode('ascii')
        peer.sendall(raw + b'{')
        self.response(peer, 400)
        self.assertEqual(self.finished(), 1)


if __name__ == '__main__':
    unittest.main()
