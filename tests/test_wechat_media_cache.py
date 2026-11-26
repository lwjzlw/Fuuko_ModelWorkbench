import datetime
import hashlib
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from wechat_media_cache import copy_media, find_attachment, find_card_thumbnail, find_image, find_image_with_status, image_file_id


class WeChatMediaCacheTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.account = self.root / "account"
        self.stamp = int(datetime.datetime(2026, 11, 4, 12).timestamp())
        self.msg = {"local_id": 42, "time": self.stamp, "text": ""}
        chat_hash = hashlib.md5(b"group").hexdigest()
        self.cache = self.account / "cache" / "2026-11" / "Message" / chat_hash
        self.attach = self.account / "msg" / "attach" / chat_hash / "2026-11" / "Img"
        self.files = self.account / "msg" / "file" / "2026-11"

    def put(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_real_format_and_message_identity(self):
        thumb = self.put(self.cache / "Thumb" / f"42_{self.stamp}_thumb.jpg", b"\x89PNG\r\n\x1a\n" + bytes(30))
        image = find_image(self.account, "group", self.msg)
        self.assertEqual((thumb, "thumbnail", ".png"), (image.path, image.kind, image.suffix))
        self.assertIsNone(find_image(self.account, "other", self.msg))
        for field in ("local_id", "time"):
            with self.subTest(field=field):
                self.assertIsNone(find_image(self.account, "group", {**self.msg, field: self.msg[field] + 1}))
        self.put(self.cache / "ImageTemp" / f"42_{self.stamp}_hd_temp_convert", b"wxgf" + bytes(12))
        mid = self.put(self.cache / "ImageTemp" / f"42_{self.stamp}_mid_temp_convert", b"\xff\xd8\xff" + bytes(12))
        image = find_image(self.account, "group", self.msg)
        self.assertEqual((mid, "image", ".jpg"), (image.path, image.kind, image.suffix))

    def test_digest_uses_exact_filename_and_recognizable_magic(self):
        digest = "abc01234" * 4
        self.msg["text"] = f'other:\n<msg><img md5="{digest}"/></msg>'
        self.put(self.attach / f"{digest}.dat", b"opaque")
        self.put(self.attach / f"{digest}suffix.jpg", b"GIF89a")
        self.assertIsNone(find_image(self.account, "group", self.msg))
        img = self.put(self.attach / f"{digest}_h.dat", b"RIFF\x00\x00\x00\x00WEBP")
        image = find_image(self.account, "group", self.msg)
        self.assertEqual((img, ".webp"), (image.path, image.suffix))

    def test_packed_image_id_is_scoped_to_the_image_filename_field(self):
        identifier = b"a1b2" * 8
        other = b"0" * 32
        record = b"\x22\x20" + identifier
        nested = b"\x08\xae\x05\x10\xd4\x07" + record
        packed = b"\x08\x03\x10\x59\x1a" + bytes([len(nested)]) + nested
        self.assertEqual(image_file_id(packed), identifier.decode())
        self.assertEqual(image_file_id(b"\x08\x59\x10\x03\x1a\x22" + record + b"\x58\x00"), identifier.decode())
        for broken in (None, packed[:-1], packed + b"\x80", record, b"\x22\x22" + record,
                       b"\x1a\x22\x2a\x20" + identifier, b"\x1a\x44" + record + b"\x22\x20" + other):
            with self.subTest(broken=broken):
                self.assertIsNone(image_file_id(broken))

    def test_packed_image_filenames_and_unreadable_format(self):
        identifier = "a1b2" * 8
        msg = {**self.msg, "image_file_id": identifier, "text": '<msg><img md5="' + "0"*32 + '"/></msg>'}
        carrier = self.put(self.attach / (identifier + ".dat"), b"\x07\x08V2\x08\x07" + bytes(32))
        self.assertEqual(find_image_with_status(self.account, "group", msg), (None, "V2"))
        self.assertEqual(find_image_with_status(self.account, "group", self.msg), (None, None))
        self.assertEqual(find_image_with_status(self.account, "other", msg), (None, None))
        bubble = self.put(self.cache / "Bubble" / (identifier + "_b.dat"), b"\x89PNG\r\n\x1a\n" + bytes(30))
        hit, diagnostic = find_image_with_status(self.account, "group", msg)
        self.assertEqual((hit.path, hit.kind, diagnostic), (bubble, "thumbnail", None))
        carrier.write_bytes(b"\xff\xd8\xff" + bytes(12))
        hit, diagnostic = find_image_with_status(self.account, "group", msg)
        self.assertEqual((hit.path, hit.kind, diagnostic), (carrier, "image", None))

    def test_card_preview_uses_only_exact_thumb_or_bubble(self):
        digest = "abc01234" * 4
        card = {**self.msg, "type": 49, "subtype": 51, "text": f'<img md5="{digest}"/>'}
        self.put(self.cache / "ImageTemp" / f"42_{self.stamp}_hd_temp_convert", b"GIF89a")
        self.put(self.cache / "Bubble" / f"{digest}_b.dat", b"GIF89a")
        self.put(self.attach / f"{digest}.dat", b"GIF89a")
        self.put(self.cache / "Thumb" / f"42_{self.stamp}_thumb.jpg", b"opaque")
        self.assertIsNone(find_card_thumbnail(self.account, "group", card))
        bubble = self.put(self.cache / "Bubble" / f"42_{self.stamp}_b.dat", b"\x89PNG\r\n\x1a\n")
        preview = find_card_thumbnail(self.account, "group", card)
        self.assertEqual((bubble, "thumbnail", ".png"), (preview.path, preview.kind, preview.suffix))
        thumb = self.put(self.cache / "Thumb" / f"42_{self.stamp}_thumb.jpg", b"\xff\xd8\xff")
        self.assertEqual(find_card_thumbnail(self.account, "group", card).path, thumb)
        for wrong in ({"local_id": 41}, {"time": self.stamp + 1}, {"type": 3}):
            self.assertIsNone(find_card_thumbnail(self.account, "group", {**card, **wrong}))
        self.assertIsNone(find_card_thumbnail(self.account, "other", card))
        self.assertIsNone(find_image(self.account, "group", card))

    def test_file_metadata_and_ambiguous_name(self):
        file = self.put(self.files / "附件[1].txt", b"real")
        self.put(self.files.parent / "2026-10" / "outside.txt", b"real")
        find = lambda name, **kw: find_attachment(self.account, self.stamp, name, **kw)
        self.assertEqual(find(file.name, size="4").path, file)
        self.assertIsNone(find("outside.txt", size=4))
        self.assertIsNone(find(file.name, size=100))
        self.assertIsNone(find(file.name))
        numbered = self.put(self.files / "附件[1] (2).txt", b"mock")
        self.assertIsNone(find(file.name, size=4))
        self.assertIsNone(find(file.name, size=4, md5=hashlib.md5(b"missing").hexdigest()))
        self.assertEqual(find(file.name, size=4, md5=hashlib.md5(b"mock").hexdigest()).path, numbered)
        self.assertEqual(find(file.name, md5=hashlib.md5(b"real").hexdigest()).path, file)
        for unsafe in ("../附件[1].txt", "CON.txt", "附件[1].txt:stream", "*.txt", "C:\\a.txt"):
            with self.subTest(unsafe=unsafe):
                self.assertIsNone(find(unsafe, size=4))

    def test_copy_preserves_sources_existing_files_and_concurrent_results(self):
        file = self.put(self.files / "报告.txt", b"part 1")
        media = find_attachment(self.account, self.stamp, file.name, size=6)
        out = self.root / "out"
        with ThreadPoolExecutor(2) as workers:
            targets = list(workers.map(lambda item: copy_media(media, out), range(2)))
        self.assertEqual(targets[0], targets[1])
        target = targets[0]
        self.assertEqual(target.read_bytes(), file.read_bytes())
        with self.assertRaises(ValueError):
            copy_media(media, self.account / "exports")
        target.write_bytes(b"user edited")
        with self.assertRaises(FileExistsError):
            copy_media(media, out)
        self.assertEqual(target.read_bytes(), b"user edited")
        self.assertEqual(list(out.iterdir()), [target])
        self.assertEqual(file.read_bytes(), b"part 1")
        file.write_bytes(b"the local cache changed")
        with self.assertRaises(OSError):
            copy_media(media, out)
        self.assertEqual(list(out.iterdir()), [target])

    def test_reject_redirected_files(self):
        outside = self.put(self.root / "other" / "attached.txt", b"data")
        self.files.parent.mkdir(parents=True)
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(outside.parent), str(self.files))
        else:
            self.files.symlink_to(outside.parent, target_is_directory=True)
        self.assertIsNone(find_attachment(self.account, self.stamp, outside.name, size=4))
