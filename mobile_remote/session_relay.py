"""Self-hosted mailbox, loopback only. Opaque AES-GCM packets, no MW/PC credentials or plaintext."""
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import re
import time

LIMIT = 32 * 1024**2 + 28
TTL = 72 * 3600
CAPACITY = 128 * 1024**2


class Mailbox(HTTPServer):
    def __init__(self, folder, verifier, port=18769):
        if not re.fullmatch('[0-9a-f]{64}', verifier):
            raise ValueError('Invalid verifier')
        self.folder = folder
        self.verifier = verifier
        super().__init__(('127.0.0.1', port), Handler)
        self.next_clean = 0

    def service_actions(self):
        if time.time() >= self.next_clean:
            self.items()
            self.next_clean = time.time() + 60

    def items(self):
        items = []
        for p in self.folder.iterdir():
            if not re.fullmatch(r'[0-9a-f]{64}(\.tmp)?', p.name):
                continue
            s = p.stat()
            if s.st_mtime + TTL <= time.time() or p.suffix == '.tmp':
                p.unlink()
            else:
                items.append(dict(id=p.name, created=int(s.st_mtime), size=s.st_size))
        return sorted(items, key=lambda i: -i['created'])


class Handler(BaseHTTPRequestHandler):
    timeout = 45

    def log_message(self, *args):
        pass

    def reply(self, status, body):
        binary = isinstance(body, bytes)
        if not binary:
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/octet-stream' if binary else 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        if status >= 400 and self.command == 'POST' and not getattr(self, 'body_read', False):
            length = self.headers.get('Content-Length', '')
            if re.fullmatch('[0-9]{1,5}', length) and 0 < int(length) <= 8192:
                self.connection.settimeout(0.2)
                try:
                    self.rfile.read(int(length))
                except OSError:
                    pass

    def handle_mail(self):
        auth = self.headers.get('Authorization', '')
        if not auth.startswith('Bearer ') or not hmac.compare_digest(
                hashlib.sha256(auth[7:].encode()).hexdigest(), self.server.verifier):
            return self.reply(401, {'error':'配对无效'})
        items = self.server.items()
        if self.path == '/list' and self.command == 'GET':
            return self.reply(200, {'items':items})
        if not re.fullmatch('/[0-9a-f]{64}', self.path):
            return self.reply(404, {})
        target = self.server.folder / self.path[1:]
        if self.command == 'GET':
            return self.reply(200, target.read_bytes()) if target.exists() else self.reply(404, {})
        if self.command == 'DELETE':
            target.unlink(missing_ok=True)
            return self.reply(200, {'ok':True})
        length = self.headers.get('Content-Length', '')
        if (not re.fullmatch('[0-9]{1,9}', length) or self.headers.get('Transfer-Encoding')
                or not 28 < int(length) <= LIMIT or self.headers.get_content_type() != 'application/octet-stream'):
            return self.reply(413, {'error':'暂存包无效或过大'})
        size = int(length)
        data = self.rfile.read(size)
        self.body_read = True
        if len(data) != size:
            return self.reply(400, {'error':'上传中断'})
        # Android seals a retry with a fresh IV. The same packet has the same length.
        other = [i for i in items if i['id'] != target.name]
        if target.exists() and target.stat().st_size != size:
            return self.reply(409, {'error':'会话编号相同但大小不同，请先核对原暂存包'})
        if len(other) >= 16 or sum(i['size'] for i in other) + size > CAPACITY:
            return self.reply(409, {'error':'暂存空间已满，请先在电脑领取'})
        if not target.exists() or not hmac.compare_digest(data, target.read_bytes()):
            temp = target.with_suffix('.tmp')
            with temp.open('xb') as f:
                f.write(data)
            temp.replace(target)
        self.reply(200, {'ok':True, 'expires':int(target.stat().st_mtime) + TTL})

    do_GET = do_POST = do_DELETE = handle_mail


if __name__ == '__main__':
    import argparse
    import os
    parser = argparse.ArgumentParser(description='Run one loopback-only MW session mailbox.')
    parser.add_argument('--folder', type=Path, required=True, help='Dedicated private storage directory')
    parser.add_argument('--verifier-file', type=Path, required=True, help='One verifier outside the storage directory')
    args = parser.parse_args()
    os.umask(0o077)
    if not args.folder.is_dir() or args.verifier_file.resolve().is_relative_to(args.folder.resolve()):
        parser.error('Create a dedicated storage directory and keep the verifier outside it.')
    verifier = args.verifier_file.read_text(encoding='ascii').strip()
    with Mailbox(args.folder, verifier) as server:
        server.serve_forever()
