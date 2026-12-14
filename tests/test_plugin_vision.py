import base64
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / 'tests'))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import native_tools
import plugin_preview
import plugin_vision
import worker
from store import Store

PNG = bytes.fromhex(  # 1x1 PNG
    '89504e470d0a1a0a0000000d4948445200000001000000010806000000'
    '1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082')
FFMPEG = plugin_vision.find_ffmpeg()
FFPROBE = plugin_vision.find_ffmpeg('ffprobe')


class VisionPackTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='vision-pack-', dir=ROOT / 'tests')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / 'project'; self.project.mkdir()
        (self.project / 'dot.png').write_bytes(PNG)
        (self.project / 'note.txt').write_text('not media', encoding='utf-8')
        self.store = Store(self.root / 'data')
        self.project_row = self.store.add_project('fixture', self.project)
        self.chat = self.store.create_chat(self.project_row['id'], 'fixture', 'fixture-model')

    def tools(self, mode='full'):
        user = self.store.add_message(self.chat['id'], 'user', '看看', 'fixture', 'fixture-model')
        message = self.store.add_message(self.chat['id'], 'assistant', '', 'fixture', 'fixture-model', status='pending')
        return native_tools.NativeTools(worker.checked_request({
            'provider': 'fixture', 'model': 'fixture-model', 'workspace': str(self.project),
            'data_dir': str(self.root / 'data'), 'run_id': '3' * 32, 'project_id': self.project_row['id'],
            'chat_id': self.chat['id'], 'source_message_id': user['id'], 'assistant_message_id': message['id'],
            'mode': mode, 'max_steps': 4, 'messages': [{'role': 'user', 'content': '看看'}]}))

    def test_pack_registered_behind_toolbox_and_hidden_for_text_only_models(self):
        tools = self.tools()
        for name in ('view_image', 'video_frames', 'audio_view', 'media_info', 'screen_capture'):
            self.assertIn(name, tools.plugins.bindings)
        self.assertNotIn('view_image', [item['name'] for item in tools.schemas])
        with patch.object(plugin_preview, 'image_capable', return_value=False):
            self.assertNotIn('view_image', self.tools().plugins.bindings)

    def test_png_passes_through_without_ffmpeg(self):
        tools = self.tools()
        with patch.object(plugin_vision, 'find_ffmpeg', return_value=None):
            result = plugin_vision.call(tools, 'view_image', {'path': 'dot.png'})
        self.assertFalse(result['converted'])
        images = tools.take_images()
        self.assertEqual(len(images), 1)
        self.assertEqual(images[0]['mime'], 'image/png')

    def test_invalid_arguments_and_modes_are_rejected(self):
        read_tools = self.tools(mode='read')
        cases = [('view_image', {'path': 'missing.png'}), ('view_image', {'path': 'dot.png', 'max_side': 5}),
                 ('view_image', {'path': 'page.svg'}), ('video_frames', {'path': 'dot.png', 'count': 99}),
                 ('audio_view', {'path': 'dot.png', 'mode': 'loud'}), ('screen_capture', {}),
                 ('view_image', {'path': 'dot.png', 'save_to': 'out.jpg'}), ('nope', {})]
        for name, arguments in cases:
            with self.subTest(name=name, arguments=arguments), self.assertRaises(native_tools.ToolError):
                plugin_vision.call(read_tools, name, arguments)
        self.assertEqual(read_tools.take_images(), [])

    def test_images_per_step_and_passthrough_bytes_have_no_fixed_ceiling(self):
        tools = self.tools()
        large = (self.project / 'large.png')
        large.write_bytes(PNG + b'x' * (5 * 1024 * 1024))
        with patch.object(plugin_vision, 'find_ffmpeg', return_value=None):
            for _ in range(5):
                plugin_vision.call(tools, 'view_image', {'path': 'dot.png'})
            receipt = plugin_vision.call(tools, 'view_image', {'path': 'large.png'})
        images = tools.take_images()
        self.assertEqual(len(images), 6)
        self.assertFalse(receipt['converted'])
        self.assertEqual(base64.b64decode(images[-1]['data']), large.read_bytes())

    @unittest.skipUnless(FFMPEG and FFPROBE, 'no local ffmpeg/ffprobe')
    def test_real_ffmpeg_frames_audio_and_info(self):
        video = self.project / 'clip.mp4'
        subprocess.run([FFMPEG, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc=size=320x180:rate=10:duration=3',
                        '-f', 'lavfi', '-i', 'sine=frequency=440:duration=3', '-shortest',
                        '-pix_fmt', 'yuv420p', str(video)], check=True, timeout=120,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        tools = self.tools()
        info = plugin_vision.call(tools, 'media_info', {'path': 'clip.mp4'})
        self.assertAlmostEqual(info['duration'], 3.0, delta=0.3)
        self.assertEqual({s['codec_type'] for s in info['streams']}, {'video', 'audio'})
        frames = plugin_vision.call(tools, 'video_frames', {'path': 'clip.mp4', 'count': 4, 'tile_width': 160,
                                                            'save_to': 'sheet.png'})
        self.assertEqual(len(frames['timestamps']), 4)
        self.assertTrue((self.project / 'sheet.png').is_file())
        plugin_vision.call(tools, 'audio_view', {'path': 'clip.mp4', 'width': 400})
        with self.assertRaises(native_tools.ToolError):
            plugin_vision.call(tools, 'audio_view', {'path': 'dot.png'})
        images = tools.take_images()
        self.assertEqual(len(images), 2)
        for image in images:
            raw = base64.b64decode(image['data'])
            self.assertTrue(raw.startswith(b'\x89PNG') or raw.startswith(b'\xff\xd8\xff'))


if __name__ == '__main__':
    unittest.main()
