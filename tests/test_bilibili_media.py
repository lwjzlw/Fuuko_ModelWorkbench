"""Offline media bridge tests with generated MP4 and bounded fake network replies."""
import copy
from email.message import Message
import hashlib
import io
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: F401
import bilibili_media as media
import plugin_bilibili as bili
import plugin_vision
from native_tools import ToolError
from ai_platform.tools import web, deepseek_web

BV = 'BV1xx411c7mD'
CDN = 'https://upos-sz-mirrorcos.bilivideo.com/upgcxcode/fixture.mp4?deadline=999&token=synthetic-private-url'
INFO = {'bvid': BV, 'aid': 1, 'pages': [{'page': 1, 'cid': 10, 'duration': 2}, {'page': 2, 'cid': 20, 'duration': 2}]}
PLAY = {'dash': {'duration': 2, 'video': [
    {'id': 16, 'baseUrl': CDN, 'codecs': 'avc1.64001f', 'width': 640, 'height': 360, 'bandwidth': 400000},
    {'id': 32, 'baseUrl': CDN, 'codecs': 'avc1.64001f', 'width': 854, 'height': 480, 'bandwidth': 500000},
    {'id': 64, 'baseUrl': CDN, 'codecs': 'avc1.64001f', 'width': 1280, 'height': 720, 'bandwidth': 900000}],
    'audio': [{'id': 30216, 'base_url': CDN, 'codecs': 'mp4a.40.2', 'bandwidth': 64000}]}}


class Response(io.BytesIO):
    def __init__(self, raw, mime='video/mp4', length=None, status=200):
        super().__init__(raw)
        self.status = status
        self.headers = Message()
        self.headers['Content-Type'] = mime
        self.headers['Content-Length'] = str(len(raw) if length is None else length)


class MediaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixtures = tempfile.TemporaryDirectory(prefix='mw-bili-media-fixture-')
        ffmpeg = plugin_vision.find_ffmpeg()
        if not ffmpeg:
            raise unittest.SkipTest('ffmpeg unavailable')
        folder = Path(cls.fixtures.name)
        video, audio = folder / 'video.mp4', folder / 'audio.mp4'
        for command in (
            [ffmpeg, '-v', 'error', '-nostdin', '-f', 'lavfi', '-i', 'color=c=blue:s=160x90:r=10', '-t', '2', '-an', '-c:v', 'libx264', str(video)],
            [ffmpeg, '-v', 'error', '-nostdin', '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=16000', '-t', '2', '-vn', '-c:a', 'aac', str(audio)]):
            subprocess.run(command, check=True, capture_output=True, timeout=30, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        cls.video, cls.audio = video.read_bytes(), audio.read_bytes()

    @classmethod
    def tearDownClass(cls):
        cls.fixtures.cleanup()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-bili-media-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        def checked_path(value, write=False):
            path = Path(value)
            return path if path.is_absolute() else self.root / path
        self.native = SimpleNamespace(mode='full', data=self.root / 'data', workspace=self.root, path=checked_path)
        self.enterContext(patch('bilibili_auth.get_cookie', return_value='SESSDATA=synthetic-secret'))
        self.enterContext(patch.object(bili, '_video', return_value=(copy.deepcopy(INFO), 1)))
        self.api = self.enterContext(patch.object(bili, '_api', return_value=copy.deepcopy(PLAY)))
        self.download = self.enterContext(patch.object(media, '_network', side_effect=lambda url, stream, source: stream.write(self.video)))

    def fetch(self, **kwargs):
        return media.fetch(self.native, {'video': BV, **kwargs})

    def test_download_and_verified_cache_no_second_network(self):
        first = self.fetch()
        self.assertFalse(first['cache_hit'])
        self.assertEqual(first['actual_quality'], 480)
        self.assertEqual(first['cid'], 10)
        self.assertEqual(first['duration'], 2)
        path = Path(first['path'])
        self.assertEqual(first['sha256'], hashlib.sha256(self.video).hexdigest())
        self.assertEqual(plugin_vision._probe(path)['streams'][0]['codec_type'], 'video')
        second = self.fetch()
        self.assertTrue(second['cache_hit'])
        self.assertEqual(second['path'], first['path'])
        self.assertEqual(self.download.call_count, 1)
        self.assertEqual(self.api.call_count, 1)
        for value in (json.dumps(first), *[p.read_text() for p in path.parent.glob('*.json')]):
            self.assertNotIn('synthetic-private-url', value)
            self.assertNotIn('synthetic-secret', value)

    def test_part_mapping_audio_and_actual_local_stream(self):
        self.download.side_effect = lambda url, stream, source: stream.write(self.audio)
        result = self.fetch(kind='audio', part=2)
        self.assertEqual((result['part'], result['cid'], result['kind']), (2, 20, 'audio'))
        self.assertIsNone(result['actual_quality'])
        self.assertEqual(plugin_vision._probe(Path(result['path']))['streams'][0]['codec_type'], 'audio')
        self.assertEqual(self.api.call_args.args[1]['cid'], 20)

    def test_corrupt_cache_preserved_and_redownloaded_without_overwrite(self):
        first = self.fetch()
        path = Path(first['path'])
        path.write_bytes(b'user modified cache')
        second = self.fetch()
        self.assertFalse(second['cache_hit'])
        self.assertNotEqual(first['path'], second['path'])
        self.assertEqual(path.read_bytes(), b'user modified cache')

    def test_tampered_manifest_cannot_leak_url_or_escape(self):
        first = self.fetch()
        manifest = Path(first['path']).with_suffix('.json')
        record = json.loads(manifest.read_text())
        record['source_url'] = CDN
        record['filename'] = '../../outside.mp4'
        manifest.write_text(json.dumps(record))
        second = self.fetch()
        self.assertFalse(second['cache_hit'])
        self.assertNotIn('synthetic-private-url', json.dumps(second))
        self.assertEqual(json.loads(manifest.read_text())['source_url'], CDN)

    def test_limits_modes_parts_and_quality(self):
        for args in ({'kind': 'all'}, {'quality': True}, {'quality': 1080}, {'part': 3}):
            with self.assertRaises(ToolError):
                self.fetch(**args)
        self.native.mode = 'read'
        with self.assertRaises(ToolError):
            self.fetch()
        self.download.assert_not_called()

    def test_unavailable_preview_and_duration_mismatch(self):
        for changes in ({'is_preview': True}, {'dash': {'duration': 30, 'video': PLAY['dash']['video']}}, {'dash': {}}, {'dash': {'duration': 0, 'video': PLAY['dash']['video']}}):
            self.api.return_value = {**copy.deepcopy(PLAY), **changes}
            with self.assertRaises(ToolError):
                self.fetch()
        self.download.assert_not_called()

    def test_quality_never_silently_upgrades_and_rejects_unknown_codec(self):
        data = copy.deepcopy(PLAY)
        data['dash']['video'] = [data['dash']['video'][-1]]
        with self.assertRaises(ToolError):
            media._select(data, 'video', 480)
        data['dash']['video'][0]['codecs'] = 'av01.0.08M.08'
        with self.assertRaises(ToolError):
            media._select(data, 'video', 720)

    def test_failure_cleans_own_partial_and_preserves_others(self):
        folder = self.root / 'work/bilibili-media'
        folder.mkdir(parents=True)
        untouched = folder / 'user-video.mp4'
        untouched.write_bytes(b'original')
        def failure(url, stream, source):
            stream.write(b'partial')
            raise ToolError('bilibili_media_network', 'fixture')
        self.download.side_effect = failure
        with self.assertRaises(ToolError):
            self.fetch()
        self.assertEqual(untouched.read_bytes(), b'original')
        self.assertEqual(list(folder.glob('*.partial')), [])
        self.assertEqual(list(folder.glob('mw-bilibili-*.mp4')), [])

    def test_mp4_validator_rejects_html_playlist_and_truncated_boxes(self):
        path = self.root / 'candidate.mp4'
        for raw in (b'<html>not a video</html>' * 5, b'#EXTM3U\nhttps://local/' * 10, self.video[:-10]):
            path.write_bytes(raw)
            with self.assertRaises(ToolError):
                media._mp4(path)

    def test_cdn_url_boundary(self):
        media._cdn_url(CDN)
        for url in ('https://bilivideo.com.evil.test/a', 'https://127.0.0.1/a', 'http://upos.bilivideo.com/a',
                    # Synthetic URL user-info, split so privacy scans do not mistake it for an email address.
                    'https://user' + chr(64) + 'upos.bilivideo.com/a',
                    'https://upos.bilivideo.com:8443/a', 'https://api.bilibili.com/a'):
            with self.assertRaises(ToolError):
                media._cdn_url(url)

    def test_real_network_adapter_no_cookie_and_bounded_response(self):
        # Restore the function hidden by this test's normal download fixture.
        function = self._network_function
        captured = []
        def opener(req, **kwargs):
            captured.append(req)
            return Response(self.video)
        with patch.object(web, '_addresses', return_value=[]), patch.object(deepseek_web, '_opener', return_value=SimpleNamespace(open=opener)):
            output = io.BytesIO()
            function(CDN, output, 'https://www.bilibili.com/video/' + BV)
        self.assertEqual(output.getvalue(), self.video)
        self.assertIsNone(captured[0].get_header('Cookie'))
        self.assertEqual(captured[0].get_header('Accept-encoding'), 'identity')
        for response in (Response(self.video, mime='text/html'), Response(self.video, length=media.MAX_BYTES + 1), Response(self.video, length=len(self.video)+1), Response(self.video, status=206)):
            with patch.object(web, '_addresses', return_value=[]), patch.object(deepseek_web, '_opener', return_value=SimpleNamespace(open=lambda *a, **k: response)):
                with self.assertRaises(ToolError):
                    function(CDN, io.BytesIO(), 'https://www.bilibili.com/')
        unbounded = Response(self.video)
        del unbounded.headers['Content-Length']
        with patch.object(media, 'MAX_BYTES', len(self.video) - 1), patch.object(web, '_addresses', return_value=[]), patch.object(deepseek_web, '_opener', return_value=SimpleNamespace(open=lambda *a, **k: unbounded)):
            with self.assertRaises(ToolError) as caught:
                function(CDN, io.BytesIO(), 'https://www.bilibili.com/')
            self.assertEqual(caught.exception.code, 'bilibili_media_size')
        with patch.object(media, 'TIMEOUT', 0), patch.object(web, '_addresses', return_value=[]):
            with self.assertRaises(ToolError):
                function(CDN, io.BytesIO(), 'https://www.bilibili.com/')

    def test_private_address_rejected_before_connection_and_redirect_closed(self):
        function = self._network_function
        with patch.object(socket, 'getaddrinfo', return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('127.0.0.1', 443))]), patch.object(deepseek_web, '_opener') as opener:
            with self.assertRaises(ToolError):
                function(CDN, io.BytesIO(), 'https://www.bilibili.com/')
            opener.assert_not_called()
        stream = io.BytesIO(b'no leak')
        error = urllib.error.HTTPError(CDN, 302, 'redirect', {}, stream)
        with patch.object(web, '_addresses', return_value=[]), patch.object(deepseek_web, '_opener', return_value=SimpleNamespace(open=lambda *a, **k: (_ for _ in ()).throw(error))):
            with self.assertRaises(ToolError) as caught:
                function(CDN, io.BytesIO(), 'https://www.bilibili.com/')
        self.assertTrue(stream.closed)
        self.assertNotIn('synthetic-private-url', str(caught.exception))

    _network_function = staticmethod(media._network)


if __name__ == '__main__':
    unittest.main()
