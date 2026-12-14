"""Synthetic regression tests for preview scope and image delivery boundaries."""
import base64
import copy
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import random
import struct
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
sys.path.insert(0, str(ROOT / 'tests'))
import plugin_preview
import plugin_vision
import providers
import transport
from native_tools import NativeTools, ToolError
from store import validate_native_state
from test_harness_transport import record
from test_plugin_preview import call_reply, done_reply, TOOLS, NOTE, PNG, wire_images

PROTOCOLS = ('anthropic', 'responses', 'chat_completions')


def large_png():
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)
    rng = random.Random(20261103)
    pixels = b''.join(b'\0' + rng.randbytes(1024 * 3) for _ in range(1024))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 1024, 1024, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(pixels)) + chunk(b'IEND', b''))


def receipt(identity):
    return json.dumps({'ok': True, 'result': {'note': 'Screenshot generated and attached.'},
                       'evidence': {'message_id': 'a' * 32, 'call_id': identity}})


class StaticPreviewSafetyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='mw-static-preview-')
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.project, self.outside = self.base / 'project', self.base / 'outside'
        self.project.mkdir()
        self.outside.mkdir()
        self.page = self.project / 'page.html'
        self.page.write_text('<p>PROJECT FILE</p>', encoding='utf-8')
        (self.outside / 'marker.html').write_text(
            '<body style="margin:0;background:rgb(207,61,9)">OUTSIDE PROJECT</body>', encoding='utf-8')
        self.native = SimpleNamespace(workspace=self.project, mode='read', dev_copy=None,
            elevated=False, data=self.base / 'data', _managed_workspace=None, _pending_images=[])
        self.native.path = lambda value, write=False: NativeTools.path(self.native, value, write=write)
        self.native.queue_image = lambda mime, data, label: self.native._pending_images.append(
            {'mime': mime, 'data': data, 'label': label})

    def test_server_blocks_traversal_external_proxy_tunnels_and_websocket(self):
        with plugin_preview._read_preview(self.native, self.page) as (url, flags):
            parsed = urlsplit(url)
            def request(method, path, **headers):
                conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
                try:
                    conn.request(method, path, headers=headers)
                    response = conn.getresponse()
                    return response.status, dict(response.getheaders()), response.read()
                finally:
                    conn.close()
            status, headers, body = request('GET', parsed.path)
            self.assertEqual(status, 200)
            self.assertIn(b'PROJECT FILE', body)
            self.assertIn("script-src 'none'", headers['Content-Security-Policy'])
            self.assertIn("connect-src 'none'", headers['Content-Security-Policy'])
            self.assertEqual(headers['X-DNS-Prefetch-Control'], 'off')
            for method, target, extra in (
                ('GET', '/../outside/marker.html', {}),
                ('GET', '/%2e%2e/outside/marker.html', {}),
                ('GET', '/..%5coutside%5cmarker.html', {}),
                ('GET', 'http://127.0.0.1:1/private', {'Host': '127.0.0.1:1'}),
                ('CONNECT', '127.0.0.1:1', {}),
                ('GET', parsed.path, {'Upgrade': 'websocket', 'Connection': 'Upgrade'}),
                ('GET', parsed.path, {'Host': 'different-origin.invalid'}),
            ):
                with self.subTest(method=method, target=target):
                    self.assertEqual(request(method, target, **extra)[0], 403)
            self.assertIn('--proxy-bypass-list=<-loopback>', flags)
            self.assertIn('--disable-quic', flags)
            self.assertIn('--host-resolver-rules=EXCLUDE 127.0.0.1, MAP * ~NOTFOUND', flags)

    @unittest.skipUnless(plugin_preview.find_browser() and plugin_vision.find_ffmpeg(), 'needs local browser and ffmpeg')
    def test_real_static_preview_keeps_local_css_but_blocks_files_scripts_and_network(self):
        requests = []
        class Sentinel(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                requests.append(self.path)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'SHOULD NOT BE REQUESTED')
        sentinel = ThreadingHTTPServer(('127.0.0.1', 0), Sentinel)
        thread = threading.Thread(target=sentinel.serve_forever, daemon=True)
        thread.start()
        try:
            endpoint = 'http://127.0.0.1:' + str(sentinel.server_port)
            (self.project / 'style.css').write_text('body {margin:0;background:rgb(13,177,83)}', encoding='utf-8')
            self.page.write_text(
                '<link rel="stylesheet" href="style.css"><body>'
                '<iframe style="position:absolute;left:0;top:0;width:80px;height:80px" src="'
                + (self.outside / 'marker.html').as_uri() + '"></iframe>'
                '<img src="' + endpoint + '/image"><iframe src="' + endpoint + '/frame"></iframe>'
                '<script>document.body.style.background="rgb(255,0,0)";'
                'fetch("' + endpoint + '/fetch");new WebSocket("ws://127.0.0.1:'
                + str(sentinel.server_port) + '/ws");</script></body>', encoding='utf-8')
            with self.assertRaises(ToolError):
                self.native.path(str(self.outside / 'marker.html'))
            result = plugin_preview.screenshot(self.native, {'target': 'page.html', 'width': 640, 'height': 480})
            raw = base64.b64decode(self.native._pending_images[0]['data'])
            pixels = subprocess.run([plugin_vision.find_ffmpeg(), '-v', 'error', '-i', 'pipe:0',
                '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1'], input=raw, capture_output=True,
                check=True, timeout=20, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)).stdout
            self.assertEqual(list(pixels[(240 * 640 + 320) * 3:(240 * 640 + 320) * 3 + 3]), [13, 177, 83])
            self.assertNotIn(bytes([207, 61, 9]), pixels)
            self.assertEqual(requests, [])
            self.assertEqual(result['preview_mode'], 'static_project')
            self.assertIn('脚本', result['limitations'])
        finally:
            sentinel.shutdown()
            sentinel.server_close()
            thread.join(timeout=2)


class ImageDeliverySafetyTests(unittest.TestCase):
    def session(self, protocol, replies, *, checkpoint=False):
        wires = []
        def send(item, path, payload, **kwargs):
            wires.append(copy.deepcopy(payload))
            return 'json', replies[len(wires) - 1]
        for target, name, options in (
            (providers, 'get_provider', {'return_value': record(protocol)}),
            (providers, 'get_key', {'return_value': ''}),
            (transport, '_request_with_retry', {'side_effect': send}),
        ):
            patcher = patch.object(target, name, **options)
            patcher.start()
            self.addCleanup(patcher.stop)
        session = transport.AgentSession('fixture', 'fixture-model', [{'role': 'user', 'content': 'go'}], tools=TOOLS,
            checkpoint_context=(lambda: 'state') if checkpoint else None,
            checkpoint_listener=(lambda _: None) if checkpoint else None)
        if checkpoint:
            session._services.should_consider = lambda *args: True
            session._services.worth_replacing = lambda *args: True
        return session, wires

    def test_fresh_images_survive_checkpoint_and_observed_images_can_compact(self):
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol):
                session, wires = self.session(protocol,
                    [call_reply(protocol, 1), call_reply(protocol, 2), done_reply(protocol)], checkpoint=True)
                session.step()
                session.step(tool_results=[{'id': 'call-1', 'content': receipt('call-1')}],
                    user_notes=['Preserve this genuine follow-up.'],
                    attachments={'text': NOTE, 'images': [{'mime': 'image/png', 'data': PNG}]})
                self.assertEqual(wire_images(wires[1]), 1)
                self.assertIn(PNG, json.dumps(wires[1]))
                self.assertIn('Preserve this genuine follow-up.', json.dumps(wires[1]))
                session.step(tool_results=[{'id': 'call-2', 'content': receipt('call-2')}])
                self.assertEqual(session.checkpoint_count, 2)
                self.assertEqual(wire_images(wires[2]), 0)
                native = session.export_native_state()
                validate_native_state(native)
                self.assertIn(PNG, json.dumps(native))

    def test_responses_explicit_user_message_type_keeps_fresh_image(self):
        from context_checkpoint import build_checkpoint
        from context_state import validate_trace
        trace = copy.deepcopy(call_reply('responses', 1)['output'])
        trace.extend([
            {'type': 'function_call_output', 'call_id': 'call-1', 'output': receipt('call-1')},
            {'type': 'message', 'role': 'user', 'content': [
                {'type': 'input_text', 'text': NOTE},
                {'type': 'input_image', 'image_url': 'data:image/png;base64,' + PNG}]},
        ])
        original = copy.deepcopy(trace)
        validate_trace(trace + done_reply('responses')['output'], 'responses')
        checkpoint = build_checkpoint([{'role': 'user', 'content': 'go'}], trace, 'responses')
        self.assertEqual(wire_images({'input': checkpoint}), 1)
        self.assertIn(PNG, json.dumps(checkpoint))
        self.assertIn(NOTE, json.dumps(checkpoint, ensure_ascii=False))
        self.assertEqual(trace, original)

    def test_explicit_archive_capacity_reports_delivery_failure_then_accepts_smaller_image(self):
        encoded = base64.b64encode(large_png()).decode('ascii')
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol):
                session, wires = self.session(protocol,
                    [call_reply(protocol, 1), call_reply(protocol, 2), done_reply(protocol)])
                session._services.archive_limits = lambda: (8 * 1024 * 1024, 10000)
                session.step()
                original = receipt('call-1')
                session.step(tool_results=[{'id': 'call-1', 'content': original}],
                    attachments={'text': NOTE, 'images': [{'mime': 'image/png', 'data': encoded}] * 2})
                second_wire = json.dumps(wires[1], ensure_ascii=False)
                self.assertEqual(wire_images(wires[1]), 0)
                self.assertIn('tool_image_archive_budget', second_wire)
                self.assertIn('你尚未看到本批图片', second_wire)
                self.assertNotIn(encoded, second_wire)
                session.step(tool_results=[{'id': 'call-2', 'content': receipt('call-2')}],
                    attachments={'text': NOTE, 'images': [{'mime': 'image/png', 'data': PNG}]})
                self.assertEqual(len(wires), 3)  # No automatic retries or hidden requests.
                self.assertEqual(wire_images(wires[2]), 1)
                native = session.export_native_state()
                validate_native_state(native)
                self.assertLess(len(json.dumps(native).encode('utf-8')), 8 * 1024 * 1024)
                from context_state import native_receipts
                self.assertEqual(native_receipts(native)[0]['result'], original)

    def test_existing_archive_limit_stays_fatal_when_even_text_receipts_cannot_fit(self):
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol):
                session, wires = self.session(protocol, [call_reply(protocol, 1)])
                session.step()
                prior = copy.deepcopy(session.history)
                session._services.archive_limits = lambda: (1800, 10000)
                with self.assertRaises(providers.MicuError) as caught:
                    session.step(tool_results=[{'id': 'call-1', 'content': 'x' * 5000}],
                        attachments={'text': NOTE, 'images': [{'mime': 'image/png', 'data': PNG}]})
                self.assertEqual(caught.exception.code, 'native_archive_budget')
                self.assertEqual(session.history, prior)
                self.assertEqual(len(wires), 1)

    def test_chat_retry_override_does_not_modify_provider_or_default(self):
        original = record('chat_completions')
        original['retry_count'] = 2
        original_before = copy.deepcopy(original)
        empty = {'choices': [{'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': ''}}]}
        with patch.object(providers, 'get_provider', return_value=original), \
             patch.object(providers, 'get_key', return_value=''), \
             patch.object(transport, '_request_with_retry', return_value=('json', empty)) as send:
            with self.assertRaises(providers.MicuError) as caught:
                transport.chat('fixture', 'fixture-model', [{'role': 'user', 'content': 'go'}], retry_count=0)
            self.assertEqual(caught.exception.code, 'empty_response')
            self.assertEqual(send.call_count, 1)
            self.assertEqual(send.call_args.args[0]['retry_count'], 0)
            self.assertEqual(original, original_before)


if __name__ == '__main__':
    unittest.main()
