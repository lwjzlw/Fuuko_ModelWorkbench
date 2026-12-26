"""Read-only, temporary file viewing for the phone (personal use: no path restrictions).

Relative paths resolve against the conversation's project folder; absolute paths
are opened as given. ``read`` returns a JSON-friendly preview (text, extracted
document text, small images). ``Tickets`` hands out short-lived same-origin URLs
that stream the raw file, so the phone can render HTML/PDF, play media or pass the
file to another app. Nothing is written or cached on the computer.
"""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import mimetypes
from pathlib import Path
import re
import secrets
import shutil
import tempfile
import threading
import time

DOC_EXT = {'.pdf', '.docx'}
IMAGE_EXT = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.gif': 'image/gif', '.webp': 'image/webp'}
HTML_EXT = {'.html', '.htm', '.xhtml', '.svg'}
MEDIA_EXT = {'.mp3': 'audio/mpeg', '.wav': 'audio/wav', '.ogg': 'audio/ogg', '.oga': 'audio/ogg', '.flac': 'audio/flac',
             '.m4a': 'audio/mp4', '.aac': 'audio/aac', '.opus': 'audio/ogg', '.mp4': 'video/mp4', '.m4v': 'video/mp4',
             '.webm': 'video/webm', '.mov': 'video/quicktime', '.mkv': 'video/x-matroska'}
MAX_TEXT = 2 * 1024 * 1024
MAX_DOC = 20 * 1024 * 1024
MAX_IMAGE = 4 * 1024 * 1024
MAX_RAW = 200 * 1024 * 1024
MAX_CHARS = 200_000
TICKET_SECONDS = 15 * 60


class FileError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


def clean(raw):
    """Message reference → bare path: strip file://, quotes, line suffixes (:12, :12:3, #L4-L9)."""
    value = str(raw or '').strip().strip('`"\'')
    value = re.sub(r'^file:/*', '', value, flags=re.I)
    value = re.sub(r'(:\d+(:\d+)?|#L\d+(-L?\d+)?)$', '', value)
    return value.replace('/', '\\') if re.match(r'^[A-Za-z]:[\\/]', value) else value


def resolve(raw, project_root, messages=None):
    value = clean(raw)
    if not value or len(value) > 1000 or '\0' in value:
        raise FileError(400, '文件路径无效。')
    candidate = Path(value)
    if not candidate.is_absolute():
        if not project_root:
            raise FileError(400, '这个会话没有项目目录，请使用完整路径。')
        candidate = Path(project_root) / candidate
    try:
        target = candidate.resolve(strict=True)
    except (OSError, RuntimeError):
        raise FileError(404, '电脑上找不到这个文件。') from None
    if not target.is_file():
        raise FileError(400, '这不是一个文件。')
    return target


def mime_of(path):
    ext = Path(path).suffix.lower()
    if ext in IMAGE_EXT: return IMAGE_EXT[ext]
    if ext in MEDIA_EXT: return MEDIA_EXT[ext]
    if ext in {'.html', '.htm'}: return 'text/html; charset=utf-8'
    if ext == '.xhtml': return 'application/xhtml+xml'
    if ext == '.svg': return 'image/svg+xml'
    if ext == '.pdf': return 'application/pdf'
    guessed = mimetypes.guess_type(str(path))[0]
    if guessed and (guessed.startswith('text/') or guessed in {'application/json', 'application/javascript', 'application/xml'}):
        return 'text/plain; charset=utf-8'  # source files are shown, never executed
    return guessed or 'application/octet-stream'


def _decode(raw):
    for encoding in ('utf-8-sig', 'gb18030'):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        return None
    if any(ord(c) < 32 and c not in '\t\r\n\f' for c in text[:20000]):
        return None
    return text.replace('\r\n', '\n').replace('\r', '\n')


def read(raw, project_root, messages=None, extract_document=None):
    target = raw if isinstance(raw, Path) else resolve(raw, project_root, messages)
    ext, stat = target.suffix.lower(), target.stat()
    info = {'name': target.name, 'path': str(target), 'size': stat.st_size, 'mime': mime_of(target),
            'modified': datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(), 'truncated': False, 'warning': '',
            'raw': stat.st_size <= MAX_RAW}
    if ext in IMAGE_EXT and stat.st_size <= MAX_IMAGE:
        data = base64.b64encode(target.read_bytes()).decode('ascii')
        return {**info, 'kind': 'image', 'data_url': 'data:' + IMAGE_EXT[ext] + ';base64,' + data}
    if ext in MEDIA_EXT:
        return {**info, 'kind': 'video' if MEDIA_EXT[ext].startswith('video/') else 'audio'}
    if ext in DOC_EXT:
        if stat.st_size > MAX_DOC:
            return {**info, 'kind': 'pdf' if ext == '.pdf' else 'binary', 'text': '', 'warning': '文档超过 20 MiB，未提取文字。'}
        if extract_document is None:
            import attachments
            extract_document = attachments.extract_document
        # The isolated parser reads a private copy, never the live file.
        with tempfile.TemporaryDirectory(prefix='mw-remote-view-') as folder:
            copy = Path(folder) / ('view' + ext)
            shutil.copyfile(target, copy)
            try:
                text, warning = extract_document(copy)
            except ValueError as error:
                text, warning = '', str(error)
        return {**info, 'kind': 'pdf' if ext == '.pdf' else 'document', 'text': text, 'warning': warning or ''}
    if stat.st_size > MAX_TEXT:
        return {**info, 'kind': 'html' if ext in HTML_EXT else 'binary', 'text': '', 'warning': '文件超过 2 MiB，不显示文字内容。'}
    text = _decode(target.read_bytes())
    if text is None:
        return {**info, 'kind': 'binary'}
    info['truncated'] = len(text) > MAX_CHARS
    kind = 'html' if ext in HTML_EXT else 'markdown' if ext in {'.md', '.markdown'} else 'text'
    return {**info, 'kind': kind, 'text': text[:MAX_CHARS]}


class Tickets:
    """Short-lived capability URLs: /api/file/view/<ticket>/<path relative to the file's folder>.

    The ticket alone authorizes reads under the opened file's folder (so an HTML
    report's sibling CSS/images load) until it expires.
    """

    def __init__(self, now=time.monotonic):
        self.now, self.items, self.lock = now, {}, threading.Lock()

    def issue(self, target, *, single=False):
        target = Path(target)
        if target.stat().st_size > MAX_RAW:
            raise FileError(413, '文件超过 200 MiB，请在电脑上查看。')
        ticket = secrets.token_urlsafe(24)
        with self.lock:
            moment = self.now()
            self.items = {k: v for k, v in self.items.items() if v[1] > moment}
            while len(self.items) >= 500:
                self.items.pop(next(iter(self.items)))
            self.items[ticket] = (target.parent, moment + TICKET_SECONDS, target if single else None)
        return ticket

    def open(self, ticket, relative):
        with self.lock:
            entry = self.items.get(ticket)
        if not entry or entry[1] <= self.now():
            raise FileError(404, '链接已过期，请重新打开文件。')
        root = entry[0]
        parts = [p for p in str(relative).replace('\\', '/').split('/') if p not in ('', '.')]
        if not parts or '..' in parts:
            raise FileError(404, '文件不存在。')
        try:
            target = root.joinpath(*parts).resolve(strict=True)
        except (OSError, RuntimeError):
            raise FileError(404, '文件不存在。') from None
        if entry[2] is not None and target != entry[2]:
            raise FileError(404, '此链接只允许查看所选文件。')
        if not target.is_relative_to(root) or not target.is_file() or target.stat().st_size > MAX_RAW:
            raise FileError(404, '文件不存在。')
        return target
