"""Exercise the local reaction reader using tiny in-memory test media."""
import base64
import hashlib
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401
import pet_expressions as expressions


PET = 'a' * 32
ACTION = 'b' * 16
GIF = base64.b64decode('R0lGODdhAQABAIEAAAwiOAAAAAAAAAAAACwAAAAAAQABAAAIBAABBAQAOw==')
WEBP = base64.b64decode('UklGRjAAAABXRUJQVlA4ICQAAABQAQCdASoBAAEAAUAmJQBOgC6gAP77LkvF3YjjJ4dVU9ffoAA=')


def png(gray):
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    ihdr = struct.pack('>IIBBBBB', 1, 1, 8, 0, 0, 0, 0)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr)
            + chunk(b'IDAT', zlib.compress(bytes([0, gray]))) + chunk(b'IEND', b''))


def ebml(fields=b'\x42\x82\x84webm'):
    """A header and a Segment with a Void element, for container checks only."""
    return b'\x1a\x45\xdf\xa3' + bytes([128 + len(fields)]) + fields + b'\x18\x53\x80\x67\x82\xec\x80'


def row(*files, key=ACTION):
    return {'id': key, 'name': '问好', 'group': '互动', 'duration': 1600, 'files': list(files)}


class ExpressionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.base = self.root / 'community'
        self.base.mkdir()
        self.index = self.base / 'expressions.json'

    def save(self, *entries):
        self.index.write_text(json.dumps({'version': 1, 'pets': {PET: list(entries)}}), encoding='utf8')

    def asset(self, path='samples/招呼 (1).gif', data=GIF):
        file = self.base / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)
        return {'path': path, 'sha256': hashlib.sha256(data).hexdigest(), 'size': len(data)}

    def selected(self):
        return expressions.get(self.root, PET, ACTION)

    def test_no_catalog_or_no_pet(self):
        self.assertEqual(expressions.catalog(self.root, PET), [])
        self.save(row(self.asset()))
        self.assertEqual(expressions.catalog(self.root, 'c' * 32), [])
        with self.assertRaisesRegex(ValueError, '没有找到'):
            expressions.get(self.root, 'c' * 32, ACTION)
        with self.assertRaisesRegex(ValueError, '没有找到'):
            expressions.get(self.root, PET, 'd' * 16)

    def test_catalog_reads_metadata_only_and_get_reads_only_one_action(self):
        ok = self.asset()
        missing = self.asset('missing.png', png(20))
        self.save(dict(row(ok), trigger='wave', path='private', extra='not returned'),
                  row(missing, key='1' * 16))
        (self.base / missing['path']).unlink()
        with patch.object(expressions, '_read', wraps=expressions._read) as read:
            catalog = expressions.catalog(self.root, PET)
            self.assertEqual(read.call_count, 1)
            self.assertEqual(read.call_args.args[1], ('expressions.json',))
        self.assertEqual([r['id'] for r in catalog], [ACTION, '1' * 16])
        self.assertEqual(catalog[0], {'name': '问好', 'group': '互动', 'duration': 1600,
                                      'trigger': 'wave', 'kind': 'image', 'id': ACTION})
        self.assertNotIn('trigger', catalog[1])
        loaded = self.selected()
        self.assertEqual(loaded.pop('images'), ['data:image/gif;base64,' + base64.b64encode(GIF).decode()])
        self.assertEqual(loaded, catalog[0])
        with self.assertRaises(ValueError) as failure:
            expressions.get(self.root, PET, '1' * 16)
        self.assertNotIn('missing.png', str(failure.exception))

    def test_two_pngs_in_order(self):
        values = [png(0), png(255)]
        self.save(row(*(self.asset(f'frames/{n}.png', raw) for n, raw in enumerate(values))))
        loaded = self.selected()
        self.assertEqual(loaded['kind'], 'pair')
        self.assertEqual([base64.b64decode(url.split(',')[1]) for url in loaded['images']], values)

    def test_webp_and_webm(self):
        for suffix, data, kind, mime in (('WEBP', WEBP, 'image', 'image/webp'),
                                          ('webm', ebml(), 'video', 'video/webm'),
                                          ('webm', ebml()[:-3] + b'\xff\xec\x80', 'video', 'video/webm')):
            with self.subTest(suffix=suffix):
                self.save(row(self.asset('local.' + suffix, data)))
                loaded = self.selected()
                self.assertEqual(loaded['kind'], kind)
                self.assertEqual(loaded['images'], ['data:' + mime + ';base64,' + base64.b64encode(data).decode()])

    def test_wrong_media_headers(self):
        for suffix, value in (('webp', GIF), ('png', b'<svg/>'), ('gif', png(32)),
                              ('webm', b'webm'), ('webm', b'\x1a\x45\xdf\xa3'),
                              ('webm', ebml(b'\x42\x82\x88matroska')),
                              ('webm', ebml(b'\x42\x81\x84webm')),
                              ('webm', ebml(b'\x42\x82\x84webm' * 2)),
                              ('webm', ebml(b'\x42\x82\x86webm')), ('webm', ebml(b'\x00')),
                              ('webm', ebml()[:12]), ('webm', ebml()[:-3]),
                              ('webm', ebml()[:-1]), ('webm', ebml()[:-2])):
            with self.subTest(suffix=suffix, value=value), self.assertRaises(ValueError):
                self.save(row(self.asset('sample.' + suffix, value)))
                self.selected()

    def test_file_changed_even_when_length_matches(self):
        info = self.asset()
        self.save(row(info))
        for replacement in (GIF[:-1], GIF + b'x', GIF.replace(b'87a', b'89a')):
            with self.subTest(length=len(replacement)), self.assertRaises(ValueError):
                (self.base / info['path']).write_bytes(replacement)
                self.selected()

    def test_reject_injected_paths(self):
        info = self.asset()
        for path in ('../test.gif', 'samples/../test.gif', 'p/./q.gif', '/full.gif', r'\\server\file.gif',
                     r'folder\name.gif', 'C:/images/x.gif', 'https://example.invalid/p.gif', 'C:name.gif',
                     'x.gif:stream.gif', 'AUX.gif', 'con .gif', 'nul/file.gif', 'LPT1.png',
                     'a./b.gif', 'abc\x00.gif', 'folder//x.gif', '%2e%2e/p.gif'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.save(row(dict(info, path=path)))
                self.selected()

    def test_directory_links(self):
        info = self.asset('actual/original.gif')
        target, link = self.base / 'actual', self.base / 'sub'
        if os.name == 'nt':
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
            self.addCleanup(link.rmdir)
        else:
            link.symlink_to(target, target_is_directory=True)
        self.save(row(dict(info, path='sub/original.gif')))
        with self.assertRaises(ValueError):
            self.selected()

    def test_file_links(self):
        # Simulate link attributes on hosts without symlink creation rights.
        import stat
        from types import SimpleNamespace
        info = self.asset('original.gif')
        self.save(row(info))
        original_stat = Path.lstat
        for path in (self.index, self.base / 'original.gif'):
            def symlink_stat(candidate):
                if candidate == path:
                    return SimpleNamespace(st_mode=stat.S_IFLNK)
                return original_stat(candidate)
            with self.subTest(name=path.name), patch.object(Path, 'lstat', symlink_stat), self.assertRaises(ValueError):
                self.selected()

    def test_hard_links(self):
        info = self.asset()
        try:
            os.link(self.base / info['path'], self.root / 'alias.gif')
        except OSError:
            self.skipTest('本机不允许创建硬链接。')
        self.save(row(info))
        with self.assertRaises(ValueError):
            self.selected()

    def test_different_file_opened_after_path_check(self):
        self.save(row(self.asset()))
        with patch.object(os.path, 'samestat', side_effect=[True, False]), self.assertRaises(ValueError):
            self.selected()

    def test_reject_unknown_ids_and_duplicate_action_id(self):
        for pet_id, action_id in ((None, ACTION), (PET, []), ('../', ACTION), (PET, '0' * 17)):
            with self.subTest(pet=pet_id, action=action_id), self.assertRaises(ValueError):
                expressions.get(self.root, pet_id, action_id)
        entry = row(self.asset())
        self.save(entry, entry)
        with self.assertRaises(ValueError):
            self.selected()

    def test_invalid_metadata_and_unsupported_combinations(self):
        info = self.asset()
        image = self.asset('item.png', png(42))
        for update in ({'duration': 0}, {'duration': 120001}, {'duration': True}, {'name': 10},
                       {'group': ' '}, {'trigger': 'execute'}, {'id': 'bad'}, {'files': []},
                       {'files': [None]}, {'files': [info, image]}, {'files': [image] * 3},
                       {'files': [dict(info, path='s.jpg')]}, {'files': [dict(info, sha256='x')]},
                       {'files': [dict(info, size=True)]}):
            with self.subTest(update=update), self.assertRaises(ValueError):
                self.save(dict(row(info), **update))
                expressions.catalog(self.root, PET)

    def test_size_budgets(self):
        asset = self.asset('1.png', png(1))
        self.save(row(asset, self.asset('2.png', png(2))))
        with patch.object(expressions, '_MAX_MEDIA', asset['size'] + 1), self.assertRaises(ValueError):
            self.selected()
        with patch.object(expressions, '_MAX_INDEX', 8), self.assertRaises(ValueError):
            expressions.catalog(self.root, PET)

    def test_broken_index(self):
        for content in ('{', '[]', '{"version":1,"pets":[]}', '{"version":true,"pets":{}}',
                        '{"version":2,"pets":{}}', '{"version":1,"pets":{"' + PET + '":42}}'):
            with self.subTest(content=content), self.assertRaises(ValueError):
                self.index.write_text(content, encoding='utf8')
                expressions.catalog(self.root, PET)


if __name__ == '__main__':
    unittest.main()
