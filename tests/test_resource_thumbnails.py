"""Automatic image previews are small local derivatives, never the original."""
import io
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server

try:
    from PIL import Image
except ImportError:
    Image = None


class ResourceThumbnailTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=os.environ.get('WORKBENCH_UI_OUTPUT_DIR'))
        self.addCleanup(directory.cleanup)
        self.project = Path(directory.name).resolve()
        self.app = object.__new__(server.Workbench)
        self.app.store = SimpleNamespace(projects=lambda: [{'id': 'test', 'path': str(self.project)}])
        self.app.open_path = self.fail  # previews must never search projects or open files via the shell

    def thumb(self, path):
        return self.app.resource_thumbnail({'project_id': 'test', 'path': str(path)})

    @unittest.skipIf(Image is None, 'Pillow not installed')
    def test_small_first_frame_and_no_metadata(self):
        path = self.project / '原 图.png'
        exif = Image.Exif()
        exif[270] = 'not in the thumbnail'
        Image.new('RGBA', (1200, 600), (50, 60, 128, 80)).save(path, exif=exif)
        before = path.read_bytes()
        for name in [path, path.name, path.as_uri()]:
            result = self.thumb(name)
            self.assertNotIn(b'not in the thumbnail', result)
            with Image.open(io.BytesIO(result)) as thumb:
                self.assertEqual(thumb.size, (224, 112))
                self.assertEqual(thumb.format, 'PNG')
                self.assertEqual(thumb.getpixel((30, 30))[3], 80)
        self.assertEqual(before, path.read_bytes())
        self.assertIsNone(self.app.resource_thumbnail({'path': path.name}))
        animated = self.project / 'animated.gif'
        Image.new('RGB', (10, 10), 'red').save(animated, save_all=True,
            append_images=[Image.new('RGB', (10, 10), 'blue')])
        with Image.open(io.BytesIO(self.thumb(animated))) as thumb:
            self.assertEqual(thumb.getpixel((0, 0))[:3], (255, 0, 0))

    def test_no_external_or_ambiguous_path_probes(self):
        with patch.object(Path, 'lstat') as probe:
            for name in ['https://example.invalid/a.png', '//example.invalid/p/a.png',
                         r'\\example.invalid\p\a.png', 'file://example.invalid/share/img.png',
                         '../parent/a.png', 'data:image/foo', 'untrusted.svg']:
                with self.subTest(name=name):
                    self.assertIsNone(self.thumb(name))
            probe.assert_not_called()

    def test_unsupported_broken_or_oversized_files_remain_links(self):
        for name, data in [('bad.png', b'bad'), ('not-an-image.png', b'<svg/>'), ('empty.jpg', b'')]:
            path = self.project / name
            path.write_bytes(data)
            self.assertIsNone(self.thumb(path))
        with path.open('wb') as out:
            out.truncate(32 * 1024 * 1024 + 1)
        self.assertIsNone(self.app._thumbnail_path({'path': str(path)}))
        if Image:
            Image.new('RGB', (17000, 1)).save(path)
            self.assertIsNone(self.thumb(path))
            Image.new('RGB', (2, 2)).save(path)
            self.assertIsNotNone(self.thumb(path))
            with patch.dict(sys.modules, {'PIL': None}):
                self.assertIsNone(self.thumb(path))

    def test_reparse_point_or_cloud_placeholder_is_not_opened(self):
        path = self.project / 'pixel.png'
        path.write_bytes(b'pixel')
        lstat = Path.lstat
        for attr in (0x400, 0x1000):
            def attributes(p):
                if p == self.project:
                    return SimpleNamespace(st_mode=lstat(p).st_mode, st_file_attributes=attr)
                self.assertNotEqual(path, p)
                return lstat(p)
            with patch.object(Path, 'lstat', attributes):
                self.assertIsNone(self.app._thumbnail_path({'path': str(path)}))


if __name__ == '__main__':
    unittest.main()
