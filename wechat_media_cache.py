"""Find directly usable media within a single Windows WeChat account."""

from __future__ import annotations

import datetime
import hashlib
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree


@dataclass(frozen=True)
class CachedMedia:
    account: Path
    path: Path
    kind: str
    suffix: str
    identity: tuple


def _identity(stat):
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)


def _month(timestamp):
    if type(timestamp) is not int or timestamp <= 0:
        return None
    try:
        return datetime.datetime.fromtimestamp(timestamp).strftime("%Y-%m")
    except (OSError, OverflowError, ValueError):
        return None


def _regular(account, candidate):
    # All templates are literal paths. Reject junctions/symlinks that redirect
    # either an account subfolder or the selected filename to another location.
    try:
        return (candidate.is_relative_to(account) and candidate.is_file()
                and candidate.resolve(strict=True) == candidate)
    except (OSError, RuntimeError):
        return False


def _image_suffix(head):
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return ".webp"
    return None


def _image_digests(text):
    # Group messages sometimes prefix the XML with the sender and a newline.
    if not isinstance(text, str) or "<img" not in text:
        return []
    try:
        xml = ElementTree.fromstring(text[text.index("<"):])
    except (ElementTree.ParseError, ValueError):
        return []
    img = next(xml.iter("img"), None)
    if img is None:
        return []
    digests = []
    for attr in ("originsourcemd5", "hdmd5", "md5"):
        value = img.get(attr, "").lower()
        if re.fullmatch(r"[0-9a-f]{32}", value) and value not in digests:
            digests.append(value)
    return digests


def _proto_fields(blob):
    """Read length-delimited metadata, skipping scalar fields without interpreting them."""
    pos = 0

    def number():
        nonlocal pos
        value = 0
        for shift in range(0, 70, 7):
            if pos >= len(blob):
                break
            byte = blob[pos]
            pos += 1
            value |= (byte & 127) << shift
            if byte < 128:
                return value
        raise ValueError("invalid varint")

    while pos < len(blob):
        key = number()
        field, wire = divmod(key, 8)
        if not 0 < field <= 0x1fffffff or wire not in (0, 1, 2, 5):
            raise ValueError("invalid metadata field")
        if wire == 0:
            number()
            continue
        size = number() if wire == 2 else {1: 8, 5: 4}[wire]
        end = pos + size
        if end > len(blob):
            raise ValueError("truncated metadata field")
        if wire == 2:
            yield field, blob[pos:end]
        pos = end


def image_file_id(packed):
    """Filename ID in Msg_*.packed_info_data, nested image metadata field 3.4."""
    if not isinstance(packed, bytes) or not 0 < len(packed) <= 65536:
        return None
    try:
        values = {value.lower() for field, nested in _proto_fields(packed) if field == 3
                  for inner, value in _proto_fields(nested) if inner == 4}
    except ValueError:
        return None
    if len(values) == 1:
        value = values.pop()
        if re.fullmatch(rb"[0-9a-f]{32}", value):
            return value.decode("ascii")
    return None


def find_image(account, chat, msg):
    """Resolve the message's exact ID/time or declared digest; inspect file magic."""
    return find_image_with_status(account, chat, msg)[0]


def find_image_with_status(account, chat, msg):
    """Return a standard image, or the known format of an exact but unreadable cache."""
    if msg.get("type", 3) != 3:
        return None, None
    formats = set()
    found = _find_image_cache(account, chat, msg, card=False, formats=formats)
    return found, None if found or not formats else ", ".join(sorted(formats))


def find_card_thumbnail(account, chat, msg):
    """Read an application card's exact local preview, including numbered bubbles."""
    if msg.get("type") != 49:
        return None
    return _find_image_cache(account, chat, msg, card=True)


def _first_image(account, paths, kind, formats=None):
    for path in paths:
        if _regular(account, path):
            try:
                with path.open("rb") as source:
                    identity = _identity(os.fstat(source.fileno()))
                    head = source.read(16)
                    suffix = _image_suffix(head)
            except OSError:
                continue
            if suffix:
                return CachedMedia(account, path, kind, suffix, identity)
            if formats is not None:
                for magic, label in ((b"\x07\x08V2\x08\x07", "V2"), (b"\x07\x08V1\x08\x07", "V1"), (b"wxgf", "wxgf")):
                    if head.startswith(magic):
                        formats.add(label)
    return None


def _find_image_cache(account, chat, msg, *, card, formats=None):
    account = Path(account).resolve()
    stamp = msg.get("time")
    month = _month(stamp)
    if not month or not isinstance(chat, str) or not chat:
        return None
    group = hashlib.md5(chat.encode("utf-8")).hexdigest()
    cache = account / "cache" / month / "Message" / group
    local_id = msg.get("local_id")
    pair = f"{local_id}_{stamp}" if type(local_id) is int and local_id > 0 else None
    thumbs = []
    if pair:
        thumbs.extend((cache / "Thumb" / f"{pair}_thumb.jpg", cache / "Bubble" / f"{pair}_b.dat"))
    if card:
        return _first_image(account, thumbs, "thumbnail")

    attach = account / "msg" / "attach" / group / month / "Img"
    candidates = []
    if pair:
        for quality in ("hd", "mid"):
            candidates.append(cache / "ImageTemp" / f"{pair}_{quality}_temp_convert")
    ids = _image_digests(msg.get("text"))
    file_id = msg.get("image_file_id")
    if isinstance(file_id, str) and re.fullmatch(r"[a-f0-9]{32}", file_id) and file_id not in ids:
        ids.insert(0, file_id)
    for digest in ids:
        for extension in (".dat", ".jpg", ".png", ".gif", ".webp"):
            candidates.extend((attach / f"{digest}_h{extension}", attach / f"{digest}{extension}"))
            thumbs.append(attach / f"{digest}_t{extension}")
        thumbs.append(cache / "Bubble" / f"{digest}_b.dat")
    return _first_image(account, candidates, "image", formats) or _first_image(account, thumbs, "thumbnail", formats)


_INVALID_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³]) *(?:\.|$)", re.I)


def _matching_file(account, path, size, md5):
    if not _regular(account, path):
        return None
    initial = path.stat()
    if size is not None and initial.st_size != size:
        return None
    if md5:
        with path.open("rb") as source:
            if hashlib.file_digest(source, "md5").hexdigest() != md5.lower():
                return None
    return CachedMedia(account, path, "file", path.suffix, _identity(initial))


def find_attachment(account, ts, title, *, size=None, md5=None):
    """Match an exact month/title and check any available message size and digest."""
    month = _month(ts)
    if (not month or not isinstance(title, str) or not title or len(title) > 255
            or _INVALID_FILENAME.search(title) or title.endswith((".", " ")) or _DEVICE.match(title)):
        return None
    if size not in (None, ""):
        if not re.fullmatch(r"[0-9]{1,20}", str(size)):
            return None
        size = int(size)
    else:
        size = None
    if size is None and not md5:
        return None
    if md5 and not (isinstance(md5, str) and re.fullmatch(r"[0-9a-fA-F]{32}", md5)):
        return None
    account = Path(account).resolve()
    path = account / "msg" / "file" / month / title
    try:
        if not path.parent.is_dir() or path.parent.resolve(strict=True) != path.parent:
            return None
        primary = _matching_file(account, path, size, md5)
        if md5 and primary:
            return primary
        if not md5 and not primary:
            return None
        # Numbered downloads live in the same monthly directory. A digest
        # identifies a renamed copy; size alone cannot settle a name collision.
        duplicate = re.compile(re.escape(path.stem) + r"\s*\(\d+\)" + re.escape(path.suffix), re.I)
        for other in path.parent.iterdir():
            if duplicate.fullmatch(other.name):
                match = _matching_file(account, other, size, md5)
                if match:
                    return match if md5 else None
        return primary
    except OSError:
        return None


def copy_media(media, directory):
    """Publish a complete copy without overwriting an existing export or the cache."""
    directory = Path(directory).resolve()
    if directory.is_relative_to(media.account) or not _regular(media.account, media.path):
        raise ValueError("媒体复制路径无效，或目标位于微信账号目录。")
    directory.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    stream = tempfile.NamedTemporaryFile(dir=directory, prefix=".wechat-", suffix=".tmp", delete=False)
    staged = Path(stream.name)
    try:
        with stream, media.path.open("rb") as source:
            if _identity(os.fstat(source.fileno())) != media.identity:
                raise OSError("媒体缓存已变更，请重新读取消息。")
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                stream.write(chunk)
                digest.update(chunk)
            if _identity(os.fstat(source.fileno())) != media.identity:
                raise OSError("复制期间媒体缓存已变更，请重试。")
        # Keep the name under Windows' per-component limit even for long Unicode input.
        stem = media.path.stem.encode("utf-16-le")[:320].decode("utf-16-le", errors="ignore")
        suffix = media.suffix if len(media.suffix.encode("utf-16-le")) <= 100 else ""
        target = directory / f"{stem}-{digest.hexdigest()[:16]}{suffix}"
        try:
            if os.name == "nt":
                staged.rename(target)   # On Windows rename refuses an existing destination.
            else:
                os.link(staged, target)
        except FileExistsError:
            if not _regular(directory, target):
                raise
            with target.open("rb") as existing:
                if hashlib.file_digest(existing, "sha256").digest() != digest.digest():
                    raise
        return target
    finally:
        staged.unlink(missing_ok=True)
