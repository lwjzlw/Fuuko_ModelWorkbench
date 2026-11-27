"""Phone file viewing (personal use, no path restrictions): resolution, types, limits and the gateway route."""
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from mobile_remote import files
from mobile_remote.gateway import Gateway, make_server


class FileRules(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-phone-files-')
        base = Path(self.temp.name)
        self.project, self.outside = base / 'project', base / 'outside'
        (self.project / 'docs').mkdir(parents=True); self.outside.mkdir()
        (self.project / 'docs' / 'note.md').write_text('# 标题\n正文', encoding='utf-8')
        (self.project / 'gbk.txt').write_bytes('中文内容'.encode('gb18030'))
        (self.project / 'pic.png').write_bytes(b'\x89PNG\r\n\x1a\n' + b'0' * 20)
        (self.project / 'blob.bin').write_bytes(b'\x00\x01')
        (self.project / '.env').write_text('KEY=1', encoding='utf-8')
        (self.project / 'report.pdf').write_bytes(b'%PDF-fixture')
        (self.outside / 'free.txt').write_text('外部文件', encoding='utf-8')

    def tearDown(self):
        self.temp.cleanup()

    def read(self, raw):
        return files.read(raw, str(self.project), [], extract_document=lambda p: ('[第 1 页]\n文字', ''))

    def test_relative_absolute_line_suffix_and_types(self):
        self.assertEqual(self.read('docs/note.md')['kind'], 'markdown')
        self.assertEqual(self.read(str(self.project / 'docs' / 'note.md') + ':12')['text'], '# 标题\n正文')
        self.assertEqual(self.read('`docs/note.md#L3-L9`')['name'], 'note.md')
        self.assertEqual(self.read('gbk.txt')['text'], '中文内容')
        self.assertTrue(self.read('pic.png')['data_url'].startswith('data:image/png;base64,'))
        doc = self.read('report.pdf'); self.assertEqual(doc['kind'], 'pdf'); self.assertIn('文字', doc['text'])

    def test_no_path_restrictions(self):
        self.assertEqual(self.read(str(self.outside / 'free.txt'))['text'], '外部文件')
        self.assertEqual(self.read('../outside/free.txt')['text'], '外部文件')
        self.assertEqual(self.read('.env')['text'], 'KEY=1')

    def test_kinds_for_rendering(self):
        (self.project / 'r.html').write_text('<h1>报告</h1>', encoding='utf-8')
        (self.project / 'song.mp3').write_bytes(b'ID3' + b'0' * 10)
        self.assertEqual(self.read('r.html')['kind'], 'html')
        self.assertEqual(self.read('song.mp3')['kind'], 'audio')
        binary = self.read('blob.bin'); self.assertEqual(binary['kind'], 'binary'); self.assertNotIn('text', binary)
        self.assertEqual(self.read('report.pdf')['kind'], 'pdf')
        self.assertTrue(self.read('r.html')['raw'])

    def test_errors(self):
        for raw, status in [('missing.md', 404), ('', 400)]:
            with self.subTest(raw=raw):
                with self.assertRaises(files.FileError) as caught: self.read(raw)
                self.assertEqual(caught.exception.status, status)
        with self.assertRaises(files.FileError) as caught: self.read('docs')
        self.assertEqual(caught.exception.status, 400)
        (self.project / 'big.log').write_bytes(b'a' * (files.MAX_TEXT + 1))
        big = self.read('big.log'); self.assertEqual(big['kind'], 'binary'); self.assertIn('2 MiB', big['warning'])

    def test_tickets_scope_and_expiry(self):
        clock = [100.0]
        tickets = files.Tickets(now=lambda: clock[0])
        (self.project / 'docs' / 'style.css').write_text('h1{}', encoding='utf-8')
        ticket = tickets.issue(self.project / 'docs' / 'note.md')
        self.assertEqual(tickets.open(ticket, 'style.css').name, 'style.css')
        for bad in ('../gbk.txt', '..\\gbk.txt', '', 'missing.css'):
            with self.subTest(bad=bad):
                with self.assertRaises(files.FileError): tickets.open(ticket, bad)
        with self.assertRaises(files.FileError): tickets.open('unknown-ticket-xxxxxxxxxxxx', 'note.md')
        clock[0] += files.TICKET_SECONDS + 1
        with self.assertRaises(files.FileError): tickets.open(ticket, 'note.md')


class Client:
    def __init__(self, project):
        self.project = project

    def connect(self):
        return {}

    def get(self, path, query=None):
        if path == '/api/chat':
            return {'chat': {'id': query['id'], 'project_id': 'p1', 'messages': []}}
        if path == '/api/bootstrap':
            return {'projects': [{'id': 'p1', 'path': str(self.project)}]}
        return {}


class FileRoute(unittest.TestCase):
    def test_gateway_route_requires_token_and_returns_file(self):
        with tempfile.TemporaryDirectory(prefix='mw-phone-route-') as folder:
            base = Path(folder); project = base / 'p'; project.mkdir()
            (project / 'a.md').write_text('内容', encoding='utf-8')
            gateway = Gateway(base / 'data', base / 'remote', client_factory=lambda: Client(project))
            remote = make_server(gateway, 0); thread = threading.Thread(target=remote.serve_forever, daemon=True); thread.start()
            try:
                def get(query, auth=True):
                    conn = HTTPConnection('127.0.0.1', remote.server_port, timeout=15)
                    headers = {'Host': '127.0.0.1:' + str(remote.server_port)}
                    if auth: headers['Authorization'] = 'Bearer ' + gateway.token
                    conn.request('GET', '/api/file?' + urlencode(query), headers=headers)
                    response = conn.getresponse(); data = json.loads(response.read()); conn.close()
                    return response.status, data
                self.assertEqual(get({'chat_id': 'c', 'path': 'a.md'}, auth=False)[0], 401)
                status, data = get({'chat_id': 'c', 'path': 'a.md'})
                self.assertEqual((status, data['kind'], data['text']), (200, 'markdown', '内容'))
                self.assertEqual(get({'chat_id': 'c', 'path': 'missing.md'})[0], 404)
                self.assertEqual(get({'chat_id': 'c', 'path': 'a.md', 'extra': '1'})[0], 404)
                self.assertEqual(get({'path': 'a.md'})[0], 400)
                (project / 'r.html').write_text('<link rel=stylesheet href="s.css"><h1>报告</h1>', encoding='utf-8')
                (project / 's.css').write_text('h1{color:red}', encoding='utf-8')
                (project / 'a.bin').write_bytes(bytes(range(256)))
                conn = HTTPConnection('127.0.0.1', remote.server_port, timeout=15)
                conn.request('GET', '/api/file/ticket?' + urlencode({'chat_id': 'c', 'path': 'r.html'}),
                             headers={'Host': '127.0.0.1:' + str(remote.server_port), 'Authorization': 'Bearer ' + gateway.token})
                ticket = json.loads(conn.getresponse().read()); conn.close()
                self.assertTrue(ticket['url'].startswith('api/file/view/') and ticket['url'].endswith('/r.html'))

                def raw(path, extra=None):
                    conn = HTTPConnection('127.0.0.1', remote.server_port, timeout=15)
                    conn.request('GET', path, headers={'Host': '127.0.0.1:' + str(remote.server_port), **(extra or {})})  # no token
                    response = conn.getresponse(); body = response.read(); conn.close()
                    return response.status, dict(response.getheaders()), body
                base = '/mw/' + ticket['url'].rsplit('/', 1)[0] + '/'
                status, headers, body = raw('/mw/' + ticket['url'])
                self.assertEqual(status, 200); self.assertIn('报告'.encode(), body)
                self.assertTrue(headers['Content-Type'].startswith('text/html'))
                self.assertIn('sandbox', headers['Content-Security-Policy'])
                status, headers, body = raw(base + 's.css'); self.assertEqual((status, body), (200, b'h1{color:red}'))
                self.assertNotIn('Content-Security-Policy', headers)
                status, headers, body = raw(base + 'a.bin', {'Range': 'bytes=10-19'})
                self.assertEqual((status, body, headers['Content-Range']), (206, bytes(range(10, 20)), 'bytes 10-19/256'))
                self.assertEqual(raw(base + '..%2Fa.md')[0], 404)
                self.assertEqual(raw('/mw/api/file/view/not-a-real-ticket-000000/a.md')[0], 404)
                self.assertEqual(raw(base + 'a.md')[0], 200)  # siblings of the opened file share the ticket
            finally:
                remote.shutdown(); remote.server_close(); thread.join(3)



class UploadRoute(unittest.TestCase):
    """Phone upload is forwarded byte-for-byte to MW's own /api/attachments under the chat's project."""
    def test_upload_forwards_to_workbench_and_send_accepts_ids(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        seen = []

        class FakeWorkbench(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_POST(self):
                body = self.rfile.read(int(self.headers['Content-Length']))
                seen.append((self.path, self.headers.get('X-Workbench-Token'), self.headers.get('Content-Type'), body))
                data = json.dumps({'attachment': {'id': 'att1', 'name': 'x.png', 'size': len(body), 'kind': 'image'}}).encode()
                self.send_response(200); self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(data))); self.end_headers(); self.wfile.write(data)

        mw_server = ThreadingHTTPServer(('127.0.0.1', 0), FakeWorkbench)
        threading.Thread(target=mw_server.serve_forever, daemon=True).start()

        class UploadClient(Client):
            session = {'port': mw_server.server_port, 'token': 'local-token'}
            posts = []
            def post(self, path, body):
                self.posts.append((path, body)); return {'run_id': 'r1'}

        with tempfile.TemporaryDirectory(prefix='mw-phone-upload-') as folder:
            base = Path(folder); client = UploadClient(base)
            gateway = Gateway(base / 'data', base / 'remote', client_factory=lambda: client)
            remote = make_server(gateway, 0); thread = threading.Thread(target=remote.serve_forever, daemon=True); thread.start()
            try:
                def call(method, path, raw=None, ctype=None, extra=None):
                    conn = HTTPConnection('127.0.0.1', remote.server_port, timeout=15)
                    headers = {'Host': '127.0.0.1:' + str(remote.server_port), 'Authorization': 'Bearer ' + gateway.token}
                    if ctype: headers['Content-Type'] = ctype
                    headers.update(extra or {})
                    conn.request(method, path, raw, headers); response = conn.getresponse(); data = json.loads(response.read()); conn.close()
                    return response.status, data
                payload = bytes([0x89]) + b'PNG fixture bytes'
                status, data = call('POST', '/api/attachments?' + urlencode({'chat_id': 'c1', 'name': '截图.png'}), payload, 'application/octet-stream')
                self.assertEqual((status, data['attachment']['id']), (200, 'att1'))
                path, token, ctype, body = seen[-1]
                self.assertTrue(path.startswith('/api/attachments?') and 'project_id=p1' in path)
                self.assertEqual((token, ctype, body), ('local-token', 'application/octet-stream', payload))
                self.assertEqual(call('POST', '/api/attachments?chat_id=c1&name=a.txt', b'x', 'application/json')[0], 415)
                self.assertEqual(call('POST', '/api/attachments?chat_id=c1&name=a.txt&evil=1', b'x', 'application/octet-stream')[0], 400)
                send = lambda ids: call('POST', '/api/send', json.dumps({'chat_id': 'c1', 'provider': 'p', 'model': 'm', 'text': 'hi', 'attachment_ids': ids}).encode(),
                                        'application/json', {'X-Request-ID': 'request-' + 'a' * 20 + str(len(client.posts)) + str(ids)[:3].replace('[', 'L').replace("'", 'q').replace(']', 'R')})
                self.assertEqual(send(['att1'])[0], 200)
                self.assertEqual(client.posts[-1][1]['attachment_ids'], ['att1'])
                self.assertEqual(send(['../x'])[0], 400)
                self.assertEqual(send('att1')[0], 400)
            finally:
                remote.shutdown(); remote.server_close(); thread.join(3); mw_server.shutdown(); mw_server.server_close()


if __name__ == '__main__':
    unittest.main()
