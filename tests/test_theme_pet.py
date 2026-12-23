"""In-memory tests with synthetic solid-colour images and no plugin execution."""
import base64
from io import BytesIO
import json
from pathlib import Path
import stat
import struct
import sys
import unittest
from unittest.mock import patch
import zipfile
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401
import theme_pet as pet


def png(w=2, h=2):
    def chunk(kind, body):
        return struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body))
    header = struct.pack('>IIBBBBB', w, h, 8, 0, 0, 0, 0)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header)
            + chunk(b'IDAT', zlib.compress(bytes((1 + w) * h))) + chunk(b'IEND', b''))


# Solid RGB (12, 34, 56). Include real VP8, VP8L, GIF and JPEG containers
# without requiring Pillow or an installed image conversion utility.
GIF = base64.b64decode('R0lGODdhAQABAIEAAAwiOAAAAAAAAAAAACwAAAAAAQABAAAIBAABBAQAOw==')
WEBP = base64.b64decode('UklGRjAAAABXRUJQVlA4ICQAAABQAQCdASoBAAEAAUAmJQBOgC6gAP77LkvF3YjjJ4dVU9ffoAA=')
# Two translucent, solid-colour 3x3 frames in an animated VP8X container.
ANIMATED = base64.b64decode(
    'UklGRogAAABXRUJQVlA4WAoAAAASAAAAAgAAAgAAQU5JTQYAAAAAAAAAAABBTk1GKgAAAAAAAAAAAAIAAAIAAGQAAAJWUDhM'
    'EQAAAC8CgAAQB9CVVhSnWoGI6H8AAEFOTUYqAAAAAAAAAAAAAgAAAgAAZAAAAlZQOEwRAAAALwKAABAHUJDi1Kl4gYjofwAA')
V2 = base64.b64decode(
    'UklGRrgAAABXRUJQVlA4TKsAAAAv/8U7AgdQkTIUp/8BAUnS//2BEf3P+M9//vOf//znP//5z3/+85///Oc///nPf/7zn//8'
    '5z//+c9//vOf//znP//5z3/+85///Oc///nPf/7zn//85z//+c9//vOf//znP//5z3/+85///Oc///nPf/7zn//85z//+c9/'
    '/vOf//znP//5z3/+85///Oc///nPf/7zn//85z//+c9//vOf//znP//5z3/+nwYA')
JPG = base64.b64decode(
    '/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcp'
    'LDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIy'
    'MjIyMjIyMjIyMjIyMjL/wAARCAABAAEDASIAAhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAf/xAAUEAEAAAAAAAAAAAAA'
    'AAAAAAAA/8QAFAEBAAAAAAAAAAAAAAAAAAAABP/EABQRAQAAAAAAAAAAAAAAAAAAAAD/2gAMAwEAAhEDEQA/AI6AaG//2Q==')


def item(name, raw):
    return {'name': name, 'data': base64.b64encode(raw).decode('ascii')}


def archive(files):
    stream = BytesIO()
    with zipfile.ZipFile(stream, 'w', compression=zipfile.ZIP_DEFLATED) as package:
        for name, raw in files.items():
            package.writestr(name, raw)
    return item('sample.ZIP', stream.getvalue())


class ImportTests(unittest.TestCase):
    def test_static_image_roundtrip(self):
        for name, raw, mime in [('overlay.png', png(), 'png'), ('pose.jpg', JPG, 'jpeg'),
                                ('show.gif', GIF, 'gif'), ('actor.webp', WEBP, 'webp')]:
            with self.subTest(name=name):
                result = pet.unpack([item(name, raw)])
                self.assertEqual(result['kind'], 'poses')
                self.assertEqual(result['images'], {'idle': f'data:image/{mime};base64,' + item(name, raw)['data']})
                self.assertEqual(pet.normalize(result), result)

    def test_atlas_versions(self):
        for raw, name, version in [(png(1536, 1872), 'pet.png', 1), (V2, 'sheet.webp', 2)]:
            with self.subTest(version=version):
                result = pet.unpack([item(name, raw)])
                self.assertEqual(result['kind'], 'codex')
                self.assertEqual(result['version'], version)
                self.assertEqual(set(result['images']), {'sheet'})
                self.assertEqual(pet.normalize(result), result)

    def test_preserve_animated_webp(self):
        image = item('idle.webp', ANIMATED)
        result = pet.unpack([image])
        self.assertEqual(result['images']['idle'], 'data:image/webp;base64,' + image['data'])
        self.assertEqual(pet.normalize(result), result)

    def test_manifest_nested_zip_and_extraneous_files(self):
        metadata = {'displayName': '云朵', 'spriteVersionNumber': 2, 'spritesheetPath': './media/pose.webp'}
        result = pet.unpack([archive({'Sky/pet.json': json.dumps(metadata), 'Sky/media/pose.webp': V2,
                                      'Sky/icon.png': png(), 'plugin.js': 'ignored', 'docs/preview.gif': GIF})])
        self.assertEqual(result['name'], '云朵')
        self.assertEqual(result['version'], 2)
        self.assertEqual(set(result), {'name', 'kind', 'version', 'images'})
        self.assertEqual(set(result['images']), {'sheet'})

    def test_manifest_multiselect_without_version(self):
        result = pet.unpack([item('pet.json', b'{"id":"Sun"}'), item('spritesheet.webp', V2)])
        self.assertEqual((result['version'], result['name']), (2, 'Sun'))

    def test_claude_pose_sets(self):
        names = 'smile smile-closed typing notes knock confetti panic'.split()
        result = pet.unpack([item(name + '.png', png()) for name in names])
        self.assertEqual(set(result['images']), {'idle', 'thinking', 'tool', 'review', 'waiting', 'complete', 'failed'})
        numbered = pet.unpack([archive({f'maid/{i:02d}.png': png() for i in range(1, 17)})])
        self.assertEqual(set(numbered['images']),
                         {'idle', 'thinking', 'tool', 'waiting', 'complete', 'failed', 'wave', 'alt'})
        self.assertEqual(numbered['name'], 'maid')

    def test_dsh_five_gifs(self):
        result = pet.unpack([archive({f'角色/{i}.gif': GIF for i in range(1, 6)})])
        self.assertEqual(set(result['images']), {'idle', 'thinking', 'alt', 'output', 'complete'})
        self.assertEqual(pet.normalize(result), result)

    def test_dsh_named_and_agy_frame_pairs(self):
        states = 'idle-cute running waiting success celebrate failure greet'.split()
        result = pet.unpack([item('dsh-whale-state-' + key + '.webp', WEBP) for key in states])
        self.assertEqual(set(result['images']), {'idle', 'tool', 'waiting', 'complete', 'failed', 'wave'})
        result = pet.unpack([item(f'{key}_{index:02d}.png', png(index)) for key in ('idle', 'thinking', 'done')
                             for index in (1, 2)])
        self.assertEqual(set(result['images']), {'idle', 'thinking', 'complete', 'idle2', 'thinking2', 'complete2'})
        self.assertEqual(pet.normalize(result), result)
        self.assertEqual(result['images']['idle'].split(',')[1], item('idle', png(1))['data'])

    def test_dsh_success_when_celebration_missing(self):
        result = pet.unpack([item('dsh-whale-state-idle-cute.webp', WEBP),
                             item('dsh-whale-state-success.webp', ANIMATED)])
        self.assertEqual(set(result['images']), {'idle', 'complete'})


class ValidationTests(unittest.TestCase):
    def test_disallow_many_roles_at_once(self):
        for selection in ([item('idle.png', png()), item('idle.png', png())],
                          [item('smile.png', png()), item('idle.gif', GIF)],
                          [archive({'a/idle.png': png(), 'b/idle.png': png()})],
                          [archive({'a/pet.json': '{}', 'b/pet.json': '{}'})],
                          [archive({'idle.png': png()}), item('idle.png', png())]):
            with self.assertRaisesRegex(ValueError, '一套|一个'):
                pet.unpack(selection)

    def test_reject_bad_paths_for_upload_zip_and_manifest(self):
        for name in ('../idle.png', r'..\idle.png', '/idle.png', 'C:/idle.png', 'https://test.invalid/idle.png',
                     '//server/idle.png', 'A/../idle.png'):
            with self.subTest(path=name):
                for selection in ([item(name, png())], [archive({name: png()})],
                                  [item('pet.json', json.dumps({'spritesheetPath': name}).encode()),
                                   item('idle.png', png())]):
                    with self.assertRaises(ValueError):
                        pet.unpack(selection)

    def test_disallow_symlinks_broken_zip_and_large_expansion(self):
        link = zipfile.ZipInfo('idle.png')
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        with self.assertRaises(ValueError):
            pet.unpack([archive({link: b'link'})])
        with self.assertRaises(ValueError):
            pet.unpack([item('empty.zip', b'PK')])
        compressed = archive({'ignored.txt': bytes(65536), 'idle.png': png()})
        with patch.object(pet, 'MAX_BYTES', 4096), self.assertRaisesRegex(ValueError, '24 MiB'):
            pet.unpack([compressed])
        with patch.object(pet, '_MAX_FILES', 1), self.assertRaises(ValueError):
            pet.unpack([compressed])

    def test_total_sizes_apply_to_upload_and_normalize(self):
        files = [item('idle.png', png()), item('thinking.png', png())]
        result = pet.unpack(files)
        with patch.object(pet, 'MAX_BYTES', len(png()) + 1):
            with self.assertRaises(ValueError):
                pet.unpack(files)
            with self.assertRaises(ValueError):
                pet.normalize(result)

    def test_reject_invalid_mime_and_bad_containers(self):
        for name, raw in (('idle.png', WEBP), ('idle.webp', b'RIFF0000WEBP'), ('idle.jpg', b'\xff\xd8\xff\xd9'),
                          ('idle.gif', GIF[:12]), ('idle.png', png()[:-8]), ('idle.png', png(4097, 1)),
                          ('idle.svg', b'<svg/>'), ('idle.png', b'<script/>'), ('spritesheet.webp', WEBP)):
            with self.subTest(name=name), self.assertRaises(ValueError):
                pet.unpack([item(name, raw)])

    def test_bad_manifest(self):
        for data in (b'not json', b'[]', b'{"spritesheetPath":"other.webp"}', b'{"spriteVersionNumber":1}',
                     b'{"spriteVersionNumber":true}', b'{"spritesheetPath":123}'):
            with self.subTest(data=data), self.assertRaises(ValueError):
                pet.unpack([item('pet.json', data), item('spritesheet.webp', V2)])

    def test_normalizer_revalidates_untrusted_saved_values(self):
        good = pet.unpack([item('idle.png', png())])
        url = good['images']['idle']
        for images in ({}, {'idle': 'https://example.invalid'}, {'idle': 'data:image/png;base64,@@@@'},
                       {'idle': url.replace('png', 'jpeg')}, {'idle': url, 'script': url}, {'sheet': url}):
            with self.subTest(images=images), self.assertRaises(ValueError):
                pet.normalize(dict(good, images=images))
        with self.assertRaises(ValueError):
            pet.normalize(dict(good, kind='codex'))
        self.assertEqual(pet.normalize(dict(good, plugin='unused')), good)


if __name__ == '__main__':
    unittest.main()
