"""Real FFmpeg loopback boundary test. No external hosts or account access."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: F401
import bilibili_media
from native_tools import ToolError
import plugin_vision


@unittest.skipUnless(plugin_vision.find_ffmpeg() and plugin_vision.find_ffmpeg('ffprobe'), 'local FFmpeg required')
class ReadingNetworkBoundaryTests(unittest.TestCase):
    def test_real_hls_positive_control_and_denied_vision_requests(self):
        hits = []
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append(self.path)
                self.send_response(404)
                self.end_headers()
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory(prefix='mw-bili-reading-boundary-') as folder:
                root = Path(folder)
                playlist = root / 'remote-reference.m3u8'
                playlist.write_text('#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:2\n'
                    '#EXT-X-MEDIA-SEQUENCE:0\n#EXTINF:2.0,\n'
                    f'http://127.0.0.1:{server.server_port}/fixture.ts\n#EXT-X-ENDLIST\n', encoding='utf-8')
                # A positive control proves the local server and manifest can cause HTTP.
                # Current FFmpeg also has an implicit local-playlist whitelist; the
                # product boundary is explicit and must survive changes to defaults.
                control = subprocess.run([plugin_vision.find_ffmpeg('ffprobe'), '-v', 'error',
                    '-protocol_whitelist', 'file,http,tcp', str(playlist)], capture_output=True,
                    timeout=10, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                self.assertNotEqual(control.returncode, 0)  # loopback endpoint returns 404
                self.assertGreater(len(hits), 0)
                hits.clear()
                for operation in (lambda: plugin_vision._probe(playlist),
                                  lambda: plugin_vision._render(['-i', str(playlist)], '', 'fixture')):
                    with self.assertRaises(ValueError):
                        operation()
                    self.assertEqual(hits, [])
                attached = []
                native = SimpleNamespace(path=lambda value, **kwargs: Path(value),
                                         queue_image=lambda *args: attached.append(args))
                with self.assertRaises(ValueError):
                    plugin_vision.video_frames(native, {'path': str(playlist), 'timestamps': [0]})
                self.assertEqual(attached, [])
                # Changing the suffix cannot make this playlist a validated MP4.
                renamed = root / 'pretend.mp4'
                renamed.write_bytes(playlist.read_bytes())
                with self.assertRaises(ToolError):
                    bilibili_media._mp4(renamed)
                self.assertEqual(hits, [])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == '__main__':
    unittest.main()
