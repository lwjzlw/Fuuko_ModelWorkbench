"""Exercise model discovery and paid request boundaries with synthetic credentials and images."""
import base64
from contextlib import closing, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.error
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: F401
import cli_rules
import local_settings
import mw
import mw_toolbox
from native_tools import NativeTools, ToolError
import plugin_laozhang_image as plugin
import work_plugins


def tiny_png():
    def chunk(tag, payload):
        return struct.pack('>I', len(payload)) + tag + payload + struct.pack('>I', zlib.crc32(tag + payload))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(b'\x00\x12\x34\x56')) + chunk(b'IEND', b''))


class ImageSetupTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(folder)
        self.enterContext(patch.object(local_settings, 'tool_services_dir', return_value=self.root))
        self.enterContext(patch.object(mw, '_setup_streams'))
        self.enterContext(patch.dict(os.environ, {'MW_TOOL_CONTEXT': ''}))
        self.enterContext(patch('urllib.request.OpenerDirector.open', side_effect=AssertionError('unexpected network')))
        self.output = io.StringIO()
        self.enterContext(redirect_stdout(self.output))
        self.enterContext(patch('sys.stderr', self.output))

    @unittest.skipUnless(sys.platform == 'win32', 'DPAPI')
    def test_interactive_encrypted_setup_and_explicit_replacement(self):
        with patch.object(mw, 'interactive_terminal', return_value=True), \
                patch('getpass.getpass', side_effect=['dummy-one', 'dummy-two']) as prompt:
            args = ['--data-dir', str(self.root), 'image-key']
            self.assertEqual(mw.main(args), 0)
            self.assertTrue(plugin.configured(self.root))
            path = plugin._credential_path(self.root)
            self.assertNotIn(b'dummy-one', path.read_bytes())
            self.assertEqual(plugin._key(self.root), 'dummy-one')
            self.assertNotEqual(mw.main(args), 0)
            self.assertEqual(prompt.call_count, 1)
            self.assertEqual(plugin._key(self.root), 'dummy-one')
            self.assertEqual(mw.main(args + ['--replace']), 0)
            self.assertEqual(plugin._key(self.root), 'dummy-two')
            self.assertNotIn('dummy-', self.output.getvalue())
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_refuses_redirected_input_managed_context_and_invalid_key(self):
        with patch.object(mw, 'interactive_terminal', return_value=False) as tty, patch('getpass.getpass') as prompt:
            self.assertEqual(mw.main(['image-key']), mw.EXIT_USAGE)
            tty.return_value = True
            with patch.dict(os.environ, {'MW_TOOL_CONTEXT': '{}'}):
                self.assertEqual(mw.main(['image-key']), mw.EXIT_USAGE)
            self.assertEqual(mw.main(['image-key', '--json']), mw.EXIT_USAGE)
            prompt.assert_not_called()
            prompt.return_value = 'bad key'
            self.assertNotEqual(mw.main(['image-key']), 0)
            self.assertNotIn('bad key', self.output.getvalue())
            self.assertFalse(plugin.configured(self.root))


class ImageToolTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.project = root / 'project'
        self.project.mkdir()
        self.data = root / 'data'
        self.service = root / 'tool-services'
        scope = {'mode': 'full', 'data_dir': str(self.data), 'workspace': str(self.project)}
        self.enterContext(patch.dict(os.environ, {mw_toolbox.ENV: json.dumps(scope)}))
        self.enterContext(patch.object(local_settings, 'tool_services_dir', return_value=self.service))
        self.cred = plugin._credential_path(self.data)
        self.cred.parent.mkdir(parents=True)
        self.cred.write_bytes(b'encrypted test blob')
        self.secret = 'private-synthetic-bearer'
        self.crypt = self.enterContext(patch.object(plugin.services, '_crypt', return_value=self.secret.encode()))
        self.native = self.enterContext(closing(self.runtime()))
        self.raw = tiny_png()
        self.open = self.enterContext(patch('urllib.request.OpenerDirector.open'))

    def runtime(self, mode='full'):
        return NativeTools({'workspace': str(self.project), 'data_dir': str(self.data), 'project_id': '',
                            'provider': 'test', 'model': 'toolbox', 'run_id': 'fake',
                            'mode': mode, 'messages': []}, toolbox_only=True)

    def generate(self, **args):
        return self.native.call('toolbox_call', {'tool': 'laozhang_generate_image',
                                                'arguments': {'prompt': '合成样例', **args}})['result']

    def response(self, item):
        return io.BytesIO(json.dumps({'data': [item]}).encode())

    def test_routes_visible_to_full_native_and_codex(self):
        matches = self.native.call('toolbox', {'action': 'search', 'query': '生图'})['matches']
        self.assertIn('laozhang_generate_image', [m['tool'] for m in matches])
        self.assertIn('画画/生成图片', self.native.toolbox.directory())
        self.assertIn('mw tool search 生图', cli_rules.conventions('Codex CLI', 'test', self.project, 'full'))
        doctor = self.native.call('toolbox', {'action': 'doctor', 'pack': 'laozhang_image'})['packs'][0]
        self.assertTrue(doctor['local_ready'] and doctor['needs_network'])
        self.assertFalse(doctor['online_verified'])
        with closing(self.runtime('read')) as reader:
            self.assertNotIn('laozhang_generate_image', reader.callable_names())
        self.open.assert_not_called()
        self.crypt.assert_not_called()

    def test_request_response_artifact_and_receipt(self):
        encoded = base64.b64encode(self.raw).decode().rstrip('=')
        self.open.return_value = self.response({'b64_json': 'data:image/png;base64,\n' + encoded})
        receipt = self.generate(quality='high', size='1536x1024', transparent=True)
        request, = self.open.call_args.args
        self.assertEqual(request.full_url, plugin.ENDPOINT)
        self.assertEqual(request.get_header('Authorization'), 'Bearer ' + self.secret)
        self.assertEqual(self.open.call_args.kwargs, {'timeout': 300})
        self.assertEqual(json.loads(request.data), {'model': 'gpt-image-2.6-flare', 'prompt': '合成样例',
                         'quality': 'high', 'size': '1536x1024', 'output_format': 'png', 'n': 1,
                         'background': 'transparent'})
        self.crypt.assert_called_once_with(b'encrypted test blob', False)
        path = Path(receipt['saved'])
        self.assertEqual(path.parent, self.project / 'generated-images')
        self.assertEqual(path.read_bytes(), self.raw)
        self.assertEqual((receipt['width'], receipt['height'], receipt['sha256']),
                         (1, 1, hashlib.sha256(self.raw).hexdigest()))
        self.assertNotIn(self.secret, json.dumps(receipt))
        self.assertNotIn(encoded, json.dumps(receipt))

    def test_actual_mw_command_with_a_mock_image_server(self):
        self.open.return_value = self.response({'b64_json': base64.b64encode(self.raw).decode()})
        output = io.StringIO()
        argv = ['tool', 'call', 'laozhang_generate_image', '--json', '--no-start',
                '--args', json.dumps({'prompt': '测试 CLI 生图', 'save_to': 'cli.png'})]
        with redirect_stdout(output), patch.object(mw, '_setup_streams'):
            self.assertEqual(mw.main(argv), 0, output.getvalue())
        reply = json.loads(output.getvalue())
        self.assertEqual(reply['pack'], 'laozhang_image')
        self.assertEqual(reply['result']['saved'], str(self.project / 'cli.png'))
        self.assertEqual((self.project / 'cli.png').read_bytes(), self.raw)
        self.assertNotIn(self.secret, output.getvalue())

    def test_cdn_download_omits_authentication_and_native_preview_reuses_saved_bytes(self):
        self.open.side_effect = [self.response({'url': 'https://cdn.example.org/art.png'}), io.BytesIO(self.raw)]
        self.native.toolbox_only = False
        with patch.object(plugin.web, '_addresses', return_value=[]), patch.object(plugin.plugin_preview, 'image_capable', return_value=True):
            result = self.generate(save_to='new.png', model='gpt-image-2.6-sunburst')
        post, download = [call.args[0] for call in self.open.call_args_list]
        self.assertEqual(json.loads(post.data)['model'], 'gpt-image-2.6-sunburst')
        self.assertEqual(download.full_url, 'https://cdn.example.org/art.png')
        self.assertNotIn('Authorization', download.headers)
        self.assertEqual(base64.b64decode(self.native.take_images()[0]['data']), Path(result['saved']).read_bytes())

    def test_generated_large_image_is_queued_after_four_earlier_images(self):
        text = b'Comment\x00' + b'x' * (5 * 1024 * 1024)
        chunk = struct.pack('>I', len(text)) + b'tEXt' + text + struct.pack('>I', zlib.crc32(b'tEXt' + text))
        raw = self.raw[:-12] + chunk + self.raw[-12:]
        self.open.return_value = self.response({'b64_json': base64.b64encode(raw).decode('ascii')})
        self.native.toolbox_only = False
        for _ in range(4):
            self.native.queue_image('image/png', base64.b64encode(self.raw).decode('ascii'), 'earlier')
        with patch.object(plugin.plugin_preview, 'image_capable', return_value=True):
            receipt = self.generate(save_to='large.png')
        images = self.native.take_images()
        self.assertEqual(len(images), 5)
        self.assertEqual(base64.b64decode(images[-1]['data']), raw)
        self.assertEqual(Path(receipt['saved']).read_bytes(), raw)

    def test_paid_post_never_replays_and_provider_error_is_sanitized(self):
        self.open.side_effect = urllib.error.HTTPError(plugin.ENDPOINT, 401, self.secret, {}, io.BytesIO(self.secret.encode()))
        with self.assertRaises(ToolError) as caught:
            self.generate(save_to='failed.png')
        self.assertIn('401', str(caught.exception))
        self.assertNotIn(self.secret, str(caught.exception))
        self.open.assert_called_once()
        self.assertEqual(list(self.project.iterdir()), [])

    def test_invalid_png_and_local_download_do_not_publish(self):
        cases = ({'b64_json': base64.b64encode(self.raw[:-1]).decode()},
                 {'url': 'https://127.0.0.1/secret'})
        for case in cases:
            with self.subTest(item=list(case)):
                self.open.reset_mock()
                self.open.return_value = self.response(case)
                with self.assertRaises(ToolError):
                    self.generate(save_to='output.png')
                self.open.assert_called_once()
                self.assertEqual(list(self.project.iterdir()), [])

    def test_refuses_invalid_args_and_existing_files_before_request(self):
        target = self.project / 'existing.png'
        target.write_bytes(b'original')
        for invalid in ({'size': '1023x1024'}, {'size': '3840x3840'}, {'size': 'bad'}, {'prompt': '   '},
                        {'save_to': '../outside.png'}, {'save_to': 'existing.png'}, {'model': 'retired-model'}):
            with self.subTest(arguments=invalid), self.assertRaises(ToolError):
                self.generate(**invalid)
        self.assertEqual(target.read_bytes(), b'original')
        self.open.assert_not_called()

    def test_does_not_clobber_concurrent_file_and_preserves_paid_output(self):
        target = self.project / 'race.png'
        def other_job(*args, **kwargs):
            target.write_bytes(b'other job')
            return self.response({'b64_json': base64.b64encode(self.raw).decode()})
        self.open.side_effect = other_job
        result = self.generate(save_to=target.name)
        self.assertEqual(target.read_bytes(), b'other job')
        self.assertEqual(Path(result['saved']).read_bytes(), self.raw)
        self.assertEqual(len(list(self.project.iterdir())), 2)

    def test_missing_credential_and_disabling_plugin(self):
        self.cred.unlink()
        self.assertNotIn('mw tool search 生图', cli_rules.conventions('Codex CLI', 'test', self.project, 'full'))
        with closing(self.runtime()) as missing:
            self.assertNotIn('laozhang_generate_image', missing.callable_names())
        with self.assertRaises(ToolError):
            self.generate()
        self.cred.write_bytes(b'example')
        work_plugins.set_enabled(self.data, 'laozhang_image', False)
        self.assertNotIn('mw tool search 生图', cli_rules.conventions('Codex CLI', 'test', self.project, 'full'))
        with self.assertRaises(ToolError):
            self.generate()
        self.open.assert_not_called()


if __name__ == '__main__':
    unittest.main()
