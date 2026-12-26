"""Exercise model discovery and paid request boundaries with synthetic credentials and images."""
import base64
from contextlib import closing, redirect_stdout
from email import policy
from email.parser import BytesParser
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
        self.assertEqual(request.get_header('Content-type'), 'application/json')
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

    def official_source(self, **overrides):
        identity = 'source_fakeofficial'
        self.enterContext(patch.object(local_settings, 'openai_image_source', return_value=identity))
        row = {'id': identity, 'label': 'OpenAI 官方', 'protocol': 'responses',
               'base_url': 'https://api.openai.com/v1', **overrides}
        directory = self.data / 'credentials'
        directory.mkdir(exist_ok=True, parents=True)
        (directory / (identity + '.dpapi')).write_bytes(b'official encrypted fixture')
        (self.data / 'providers.json').write_text(json.dumps({'schema_version': 1, 'providers': [row]}), encoding='utf8')
        return self.enterContext(patch.object(plugin.providers, '_dpapi', return_value=b'synthetic-official'))

    def test_default_and_explicit_laozhang_never_use_official_key(self):
        decrypt = self.official_source()
        for kwargs in ({}, {'provider': 'laozhang'}):
            self.open.return_value = self.response({'b64_json': base64.b64encode(self.raw).decode()})
            receipt = self.generate(**kwargs)
            request, = self.open.call_args.args
            self.assertEqual(request.full_url, plugin.ENDPOINT)
            self.assertEqual(request.get_header('Authorization'), 'Bearer ' + self.secret)
            self.assertNotIn('provider', json.loads(request.data))
            self.assertEqual(receipt['model'], 'gpt-image-2.6-flare')
        decrypt.assert_not_called()

    def test_official_generation_scoped_key_and_no_automatic_fallback(self):
        decrypt = self.official_source()
        registry = plugin.providers._DATA
        self.cred.unlink()
        with closing(self.runtime()) as native:
            self.assertIn('laozhang_generate_image', native.callable_names())
        self.assertFalse(plugin.configured(self.data))
        decrypt.assert_not_called()
        with self.assertRaises(ToolError):
            self.generate()
        self.open.assert_not_called()
        self.open.return_value = self.response({'b64_json': base64.b64encode(self.raw).decode()})
        result = self.generate(provider='openai', transparent=True)
        decrypt.assert_called_once_with(b'official encrypted fixture')
        self.assertEqual(plugin.providers._DATA, registry)
        self.open.assert_called_once()
        request, = self.open.call_args.args
        self.assertEqual(request.full_url, 'https://api.openai.com/v1/images/generations')
        self.assertEqual(request.get_method(), 'POST')
        self.assertEqual(request.get_header('Authorization'), 'Bearer synthetic-official')
        self.assertEqual(json.loads(request.data), {'model': 'gpt-image-2.6-flare', 'prompt': '合成样例',
                         'quality': 'medium', 'size': '1024x1024', 'output_format': 'png', 'n': 1,
                         'background': 'transparent'})
        self.assertEqual(result['provider'], 'openai')
        self.assertEqual(Path(result['saved']).read_bytes(), self.raw)
        self.assertNotIn('synthetic-official', json.dumps(result))
        self.crypt.assert_not_called()

    def test_official_multipart_with_and_without_mask(self):
        self.official_source()
        ref, mask = self.mask_inputs()
        for kwargs in ({}, {'mask': mask.name}):
            self.open.return_value = self.response({'b64_json': base64.b64encode(self.raw).decode()})
            receipt = self.generate(provider='openai', model='gpt-image-2.5-flare', size='1536x1024',
                                    quality='high', transparent=True, reference_images=[ref.name], **kwargs)
            files, fields = self.uploaded_parts('https://api.openai.com/v1/images/edits')
            self.assertEqual(self.open.call_args.args[0].get_header('Authorization'), 'Bearer synthetic-official')
            self.assertEqual(fields, {'model': 'gpt-image-2.5-flare', 'prompt': '合成样例', 'quality': 'high',
                                      'size': '1536x1024', 'n': '1', 'output_format': 'png', 'background': 'transparent'})
            expected = [('image[]', 'reference-1.png', 'image/png', ref.read_bytes())]
            if kwargs:
                expected.append(('mask', 'mask.png', 'image/png', mask.read_bytes()))
            self.assertEqual(files, expected)
            self.assertEqual(receipt['provider'], 'openai')
            self.assertEqual(receipt['sha256'], hashlib.sha256(self.raw).hexdigest())
        self.crypt.assert_not_called()

    def test_provider_and_catalog_rejected_before_auth(self):
        decrypt = self.official_source()
        for kwargs in ({'provider': 'other'}, {'model': 'gpt-image-2'}, {'provider': 'openai', 'model': 'unknown'},
                       {'provider': 'laozhang', 'model': 'gpt-image-2.5-flare'}, {'provider': 'openai', 'mask': 'x'}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ToolError):
                self.generate(**kwargs)
        self.open.assert_not_called()
        self.crypt.assert_not_called()
        decrypt.assert_not_called()

    def test_official_refuses_missing_or_changed_binding_before_decrypt(self):
        with self.assertRaises(ToolError):
            self.generate(provider='openai')
        for overrides in ({'base_url': 'https://api.openai.com.example.org/v1'}, {'auth': {'mode': 'none'}},
                          {'id': 'another_source'}, {'headers': {'OpenAI-Project': 'other'}}):
            decrypt = self.official_source(**overrides)
            with self.subTest(overrides=overrides), self.assertRaises(ToolError):
                self.generate(provider='openai')
            decrypt.assert_not_called()
        self.open.assert_not_called()
        self.crypt.assert_not_called()

    def test_official_http_errors_never_echo_or_retry(self):
        self.official_source()
        for status, reason, expected in [(403, 'Your organization must be verified', '组织验证'),
                                          (429, 'insufficient_quota', 'insufficient_quota'),
                                          (401, 'invalid_api_key', '密钥')]:
            self.open.reset_mock()
            detail = json.dumps({'error': {'message': reason + ' synthetic-official private'}}).encode()
            self.open.side_effect = urllib.error.HTTPError(plugin.OPENAI_ENDPOINT, status, 'private', {}, io.BytesIO(detail))
            with self.assertRaisesRegex(ToolError, expected) as caught:
                self.generate(provider='openai', save_to='error.png')
            self.assertNotIn('synthetic-official', str(caught.exception))
            self.assertNotIn('private', str(caught.exception))
            self.open.assert_called_once()
            self.assertEqual(list(self.project.iterdir()), [])
        self.crypt.assert_not_called()

    @staticmethod
    def gif(delays=(100, 100, 100)):
        from PIL import Image
        frames = []
        for index in range(len(delays)):
            frame = Image.new('RGB', (64, 48), 'white')
            frame.putpixel((index + 3, 8), (10, 20, 30))
            frames.append(frame)
        output = io.BytesIO()
        frames[0].save(output, 'GIF', save_all=True, append_images=frames[1:], optimize=True,
                       duration=list(delays), loop=0)
        return output.getvalue()

    def test_gif_generation_both_sources_default_timing_and_path(self):
        self.official_source()
        gif = self.gif((200,) * 9)
        for provider, url in [('laozhang', plugin.ENDPOINT), ('openai', plugin.OPENAI_ENDPOINT)]:
            self.open.return_value = self.response({'b64_json': 'data:image/gif;base64,' + base64.b64encode(gif).decode()})
            result = self.generate(provider=provider, output_format='gif')
            req = self.open.call_args.args[0]
            self.assertEqual(req.full_url, url)
            self.assertEqual(json.loads(req.data), {'model': 'gpt-image-2.6-flare', 'prompt': '合成样例',
                'output_format': 'gif', 'frame_count': 9, 'frame_duration_ms': 200, 'n': 1,
                'quality': 'medium', 'size': 'auto'})
            self.assertEqual(result['mime'], 'image/gif')
            self.assertEqual(Path(result['saved']).suffix, '.gif')
            self.assertEqual(Path(result['saved']).read_bytes(), gif)
            self.assertEqual((result['width'], result['height'], result['frame_count']), (64, 48, 9))
            self.assertEqual((result['total_duration_ms'], result['frame_duration_ms']), (1800, 200))
            self.assertEqual(result['frame_durations_ms'], [200] * 9)
            self.assertNotIn('warning', result)

    def test_gif_edits_both_sources_multipart_and_canvas(self):
        self.official_source()
        gif = self.gif((100,) * 12)
        (self.project / 'first.png').write_bytes(self.raw)
        (self.project / 'last.png').write_bytes(self.raw)
        for provider, url in [('openai', plugin.OPENAI_EDIT_ENDPOINT), ('laozhang', plugin.EDIT_ENDPOINT)]:
            self.open.return_value = self.response({'b64_json': base64.b64encode(gif).decode()})
            receipt = self.generate(provider=provider, model='gpt-image-2.6-sunburst', output_format='gif',
                                    reference_images=['first.png', 'last.png'], size='64x48', frame_count=12,
                                    frame_duration_ms=100, save_to=provider + '.gif')
            files, fields = self.uploaded_parts(url)
            self.assertEqual([part[0] for part in files], ['image[]', 'image[]'])
            self.assertEqual(fields, {'model': 'gpt-image-2.6-sunburst', 'prompt': '合成样例', 'size': '64x48',
                'quality': 'medium', 'output_format': 'gif', 'n': '1', 'frame_count': '12', 'frame_duration_ms': '100'})
            self.assertEqual(receipt['total_duration_ms'], 1200)
            self.assertEqual(receipt['sha256'], hashlib.sha256(gif).hexdigest())

    def test_gif_variable_delays_preserve_service_result(self):
        gif = self.gif((30, 100, 220))
        self.open.return_value = self.response({'b64_json': base64.b64encode(gif).decode()})
        self.native.toolbox_only = False
        with patch.object(plugin.plugin_preview, 'image_capable', return_value=True):
            result = self.generate(output_format='gif', frame_count=5, frame_duration_ms=100)
        self.assertEqual(self.native.take_images(), [])
        self.assertEqual(result['frame_durations_ms'], [30, 100, 220])
        self.assertIsNone(result['frame_duration_ms'])
        self.assertEqual(result['total_duration_ms'], 350)
        self.assertEqual(result['frame_count'], 3)
        self.assertIn('warning', result)
        self.assertEqual(Path(result['saved']).read_bytes(), gif)

    def test_gif_invalid_settings_before_decrypt(self):
        for invalid in ({'frame_count': 1}, {'frame_count': 17}, {'frame_count': True},
                        {'frame_duration_ms': 19}, {'frame_duration_ms': 2001}, {'frame_duration_ms': 50.5},
                        {'mask': 'unused.png'}, {'transparent': True}, {'size': '63x48'}, {'size': '0x32'},
                        {'provider': 'openai', 'model': 'gpt-image-2.5-flare'}, {'save_to': 'wrong.png'},
                        {'save_to': '../outside.gif'}, {'stream': True}, {'partial_images': 1}):
            with self.subTest(args=invalid), self.assertRaises(ToolError):
                self.generate(output_format='gif', **invalid)
        for invalid in ({'frame_count': 12}, {'frame_duration_ms': 100}, {'save_to': 'wrong.gif'}):
            with self.assertRaises(ToolError):
                self.generate(**invalid)
        self.open.assert_not_called()
        self.crypt.assert_not_called()

    def test_gif_wrong_or_truncated_file_does_not_publish(self):
        for raw in (self.raw, self.gif()[:-1], self.gif((100,)), b'GIF89abad;'):
            self.open.return_value = self.response({'b64_json': base64.b64encode(raw).decode()})
            with self.assertRaisesRegex(ToolError, 'GIF'):
                self.generate(output_format='gif', save_to='broken.gif')
            self.assertEqual(list(self.project.iterdir()), [])

    def test_gif_denied_no_retry_or_key_echo(self):
        self.official_source()
        for provider, message, expected in [('openai', 'GIF preview access required', '预览权限'),
                                            ('laozhang', 'unsupported output_format gif', '拒绝 GIF')]:
            self.open.reset_mock()
            self.open.side_effect = urllib.error.HTTPError(plugin.ENDPOINT, 403, self.secret, {},
                io.BytesIO(json.dumps({'error': message + self.secret}).encode()))
            with self.assertRaisesRegex(ToolError, expected) as caught:
                self.generate(output_format='gif', provider=provider, save_to='denied.gif')
            self.assertNotIn(self.secret, str(caught.exception))
            self.open.assert_called_once()
            self.assertFalse(list(self.project.iterdir()))

    def test_gif_cdn_download_without_auth(self):
        gif = self.gif((20, 20))
        self.open.side_effect = [self.response({'url': 'https://cdn.example.org/result.gif'}), io.BytesIO(gif)]
        with patch.object(plugin.web, '_addresses', return_value=[]):
            result = self.generate(output_format='gif', frame_count=2, frame_duration_ms=20)
        req = self.open.call_args.args[0]
        self.assertEqual(req.get_header('Accept'), 'image/gif')
        self.assertIsNone(req.get_header('Authorization'))
        self.assertEqual(result['total_duration_ms'], 40)

    def test_empty_references_keep_the_generation_json(self):
        self.open.return_value = self.response({'b64_json': base64.b64encode(self.raw).decode()})
        self.generate(reference_images=[])
        request, = self.open.call_args.args
        self.assertEqual(request.full_url, 'https://api.laozhang.ai/v1/images/generations')
        self.assertEqual(request.get_header('Content-type'), 'application/json')
        self.assertEqual(json.loads(request.data), {'model': plugin.MODELS[0], 'prompt': '合成样例',
                         'quality': 'medium', 'size': '1024x1024', 'output_format': 'png', 'n': 1})

    def test_edit_multipart_preserves_order_bytes_and_detects_types_by_header(self):
        files = [('私有文件.jpg', 'image/png', self.raw),
                 ('private.png', 'image/jpeg', b'\xff\xd8\xff\xe0\x00\x10JFIF\x00\r\n\xff\xd9'),
                 ('no-extension', 'image/webp', b'RIFF\x0c\x00\x00\x00WEBPVP8L\x00\x00\x00\x00')]
        for name, _, raw in files:
            (self.project / name).write_bytes(raw)
        self.open.return_value = self.response({'b64_json': base64.b64encode(self.raw).decode()})
        receipt = self.generate(reference_images=[name for name, _, _ in files], model=plugin.MODELS[1],
                                size='1536x1024', quality='high', transparent=True, save_to='edit.png')
        self.open.assert_called_once()
        request, = self.open.call_args.args
        self.assertEqual(request.full_url, 'https://api.laozhang.ai/v1/images/edits')
        self.assertEqual(request.get_method(), 'POST')
        self.assertEqual(request.get_header('Authorization'), 'Bearer ' + self.secret)
        header = 'Content-Type: ' + request.get_header('Content-type') + '\r\n\r\n'
        form = BytesParser(policy=policy.default).parsebytes(header.encode('ascii') + request.data)
        self.assertEqual(form.get_content_type(), 'multipart/form-data')
        self.assertFalse(form.defects)
        fields, uploads = {}, []
        for part in form.iter_parts():
            name = part.get_param('name', header='content-disposition')
            raw = part.get_payload(decode=True)
            if part.get_filename():
                self.assertEqual(name, 'image[]')
                uploads.append((part.get_content_type(), raw))
            else:
                self.assertNotIn(name, fields)
                fields[name] = raw.decode('utf-8')
        self.assertEqual(fields, {'model': plugin.MODELS[1], 'prompt': '合成样例', 'quality': 'high',
                                  'size': '1536x1024', 'n': '1', 'background': 'transparent', 'output_format': 'png'})
        self.assertEqual(uploads, [(mime, raw) for _, mime, raw in files])
        for value in [self.secret, str(self.project), *(name for name, _, _ in files)]:
            self.assertNotIn(value.encode(), request.data)
        self.assertEqual(Path(receipt['saved']).read_bytes(), self.raw)
        self.assertEqual((receipt['width'], receipt['height'], receipt['sha256']),
                         (1, 1, hashlib.sha256(self.raw).hexdigest()))

    def mask_inputs(self, size=(4, 3), mode='RGBA', opaque=False):
        from PIL import Image
        ref = self.project / 'private-original.png'
        mask = self.project / 'private-mask.dat'
        Image.new('RGB', size, 'white').save(ref)
        image = Image.new(mode, size, 'white')
        if not opaque and 'A' in image.getbands():
            alpha = Image.new('L', size, 255)
            alpha.putpixel((1, 1), 0)
            image.putalpha(alpha)
        image.save(mask, 'PNG')
        return ref, mask

    def uploaded_parts(self, endpoint=plugin.EDIT_ENDPOINT):
        request, = self.open.call_args.args
        self.assertEqual((request.full_url, request.get_method()), (endpoint, 'POST'))
        header = 'Content-Type: ' + request.get_header('Content-type') + '\r\n\r\n'
        form = BytesParser(policy=policy.default).parsebytes(header.encode('ascii') + request.data)
        self.assertEqual(form.get_content_type(), 'multipart/form-data')
        files, text = [], {}
        for part in form.iter_parts():
            field = part.get_param('name', header='content-disposition')
            raw = part.get_payload(decode=True)
            if part.get_filename():
                files.append((field, part.get_filename(), part.get_content_type(), raw))
            else:
                text[field] = raw.decode()
        return files, text

    def test_mask_cli_sends_one_mask_after_ordered_images_and_preserves_raw_result(self):
        ref, mask = self.mask_inputs()
        (self.project / 'style.png').write_bytes(self.raw)
        self.open.return_value = self.response({'b64_json': base64.b64encode(self.raw).decode()})
        args = {'prompt': '只编辑透明区域', 'reference_images': [ref.name, 'style.png'], 'mask': str(mask),
                'size': '1232x1520', 'transparent': True, 'save_to': 'out.png'}
        output = io.StringIO()
        with redirect_stdout(output), patch.object(mw, '_setup_streams'):
            self.assertEqual(mw.main(['tool', 'call', 'laozhang_generate_image', '--json', '--no-start',
                                     '--args', json.dumps(args)]), 0, output.getvalue())
        self.open.assert_called_once()
        files, text = self.uploaded_parts()
        self.assertEqual(files, [('image[]', 'reference-1.png', 'image/png', ref.read_bytes()),
                                 ('image[]', 'reference-2.png', 'image/png', self.raw),
                                 ('mask', 'mask.png', 'image/png', mask.read_bytes())])
        self.assertEqual(text, {'model': plugin.MODELS[0], 'prompt': args['prompt'], 'size': args['size'],
                                'quality': 'medium', 'output_format': 'png', 'n': '1', 'background': 'transparent'})
        self.assertNotIn(b'private-', self.open.call_args.args[0].data)
        self.assertEqual(Path(json.loads(output.getvalue())['result']['saved']).read_bytes(), self.raw)

    def test_mask_requires_reference_even_for_empty_list(self):
        _, mask = self.mask_inputs()
        for kwargs in ({}, {'reference_images': []}):
            with self.assertRaisesRegex(ToolError, 'reference_images'):
                self.generate(mask=mask.name, **kwargs)
        self.crypt.assert_not_called()
        self.open.assert_not_called()

    def test_mask_validates_first_dimensions_not_output_or_second_image(self):
        ref, mask = self.mask_inputs()
        (self.project / 'first.png').write_bytes(self.raw)
        with self.assertRaisesRegex(ToolError, '4×3.*第一张参考图.*1×1'):
            self.generate(reference_images=['first.png', ref.name], mask=mask.name)
        self.crypt.assert_not_called()
        self.open.assert_not_called()

    def test_mask_rejects_missing_alpha_and_no_hole_before_http(self):
        for mode, reason in [('RGB', '透明通道'), ('RGBA', '完全透明')]:
            ref, mask = self.mask_inputs(mode=mode, opaque=True)
            with self.assertRaisesRegex(ToolError, reason):
                self.generate(reference_images=[ref.name], mask=mask.name)
        self.crypt.assert_not_called()
        self.open.assert_not_called()

    def test_mask_path_header_size_and_corrupt_png_before_http(self):
        ref, mask = self.mask_inputs()
        outside = self.project.parent / 'outside.png'
        outside.write_bytes(mask.read_bytes())
        (self.project / 'fake.png').write_bytes(b'\xff\xd8\xff')
        (self.project / 'broken.png').write_bytes(mask.read_bytes()[:-3])
        with (self.project / 'large.png').open('wb') as stream:
            stream.truncate(plugin.MAX_REFERENCE_BYTES + 1)
        for name, code in [('../outside.png', 'path'), (str(outside), 'path'), ('missing', 'path'),
                           ('fake.png', 'image_type'), ('broken.png', 'image_type'), ('large.png', 'image_size')]:
            with self.subTest(name=name), self.assertRaises(ToolError) as caught:
                self.generate(reference_images=[ref.name], mask=name, save_to='out/result.png')
            self.assertEqual(caught.exception.code, code)
        self.assertFalse((self.project / 'out').exists())
        self.crypt.assert_not_called()
        self.open.assert_not_called()

    def test_mask_defaults_to_supported_first_size_or_auto(self):
        for size, output in [((1024, 768), '1024x768'), ((462, 570), 'auto')]:
            ref, mask = self.mask_inputs(size=size, mode='LA')
            self.open.return_value = self.response({'b64_json': base64.b64encode(self.raw).decode()})
            self.generate(reference_images=[ref.name], mask=mask.name)
            files, text = self.uploaded_parts()
            self.assertEqual(text['size'], output)
            self.assertNotIn('background', text)
            self.assertEqual(files[-1][-1], mask.read_bytes())

    def test_mask_png_normalization_and_wire_limit_preserve_alpha(self):
        from PIL import Image
        ref, mask = self.mask_inputs()
        Image.new('RGB', (4, 3), 'red').save(ref, 'JPEG')
        original = ref.read_bytes()
        text = b'Comment\x00' + b'x' * plugin.MASK_WIRE_LIMIT
        chunk = struct.pack('>I', len(text)) + b'tEXt' + text + struct.pack('>I', zlib.crc32(b'tEXt' + text))
        raw = mask.read_bytes()
        mask.write_bytes(raw[:-12] + chunk + raw[-12:])
        self.open.return_value = self.response({'b64_json': base64.b64encode(self.raw).decode()})
        self.generate(reference_images=[ref.name], mask=mask.name, size='auto')
        files, _ = self.uploaded_parts()
        self.assertEqual(ref.read_bytes(), original)
        self.assertTrue(plugin.plugin_preview.valid_png(files[0][-1]))
        self.assertLess(len(files[1][-1]), plugin.MASK_WIRE_LIMIT)
        with Image.open(io.BytesIO(files[1][-1])) as compact, Image.open(mask) as before:
            self.assertEqual(compact.getchannel('A').tobytes(), before.getchannel('A').tobytes())

    def test_mask_service_error_has_no_retry_no_fallback_no_secret(self):
        ref, mask = self.mask_inputs()
        detail = io.BytesIO(('invalid mask ' + self.secret).encode())
        self.open.side_effect = urllib.error.HTTPError(plugin.EDIT_ENDPOINT, 400, 'bad input', {}, detail)
        with self.assertRaisesRegex(ToolError, 'HTTP 400.*遮罩') as caught:
            self.generate(reference_images=[ref.name], mask=mask.name, save_to='failed.png')
        self.assertNotIn(self.secret, str(caught.exception))
        self.open.assert_called_once()
        self.assertFalse((self.project / 'failed.png').exists())

    def test_invalid_references_rejected_before_decryption_or_network(self):
        (self.project.parent / 'outside.png').write_bytes(self.raw)
        (self.project / 'inside.png').write_bytes(self.raw)
        (self.project / 'fake.png').write_bytes(b'not an image')
        (self.project / 'bad.gif').write_bytes(b'GIF89a')
        with (self.project / 'large.png').open('wb') as stream:
            stream.write(self.raw)
            stream.truncate(plugin.MAX_REFERENCE_BYTES + 1)
        cases = [(['../outside.png'], 'path'), ([str(self.project.parent / 'outside.png')], 'path'),
                 (['inside.png', 'fake.png'], 'image_type'), (['bad.gif'], 'image_type'),
                 (['large.png'], 'image_size'), (['inside.png'] * (plugin.MAX_REFERENCES + 1), 'arguments'),
                 (['missing.png'], 'path'), (['.'], 'path'), ([''], 'path'), ([1], 'path'), ('inside.png', 'arguments')]
        for paths, code in cases:
            with self.subTest(paths=paths), self.assertRaises(ToolError) as caught:
                self.generate(reference_images=paths, save_to='out/result.png')
            self.assertEqual(caught.exception.code, code)
        self.assertFalse((self.project / 'out').exists())
        self.crypt.assert_not_called()
        self.open.assert_not_called()

    def test_edit_error_classes_never_echo_credentials_or_fall_back_to_generations(self):
        (self.project / 'ref.png').write_bytes(self.raw)
        cases = [(400, 'model does not support image edits', 'image_edit_unsupported'),
                 (400, 'unsupported file format for /v1/images/edits', 'image_http'),
                 (400, '/v1/images/edits: unsupported parameter size', 'image_http'),
                 (422, 'image_edit_not_supported', 'image_edit_unsupported'),
                 (405, '', 'image_edit_unsupported'), (404, '', 'image_edit_unavailable'),
                 (404, 'model_not_found', 'image_http'), (415, 'unsupported file format', 'image_http'),
                 (401, 'bad key', 'image_http'), (429, 'rate limit', 'image_http'), (502, '', 'image_http'),
                 (200, '该模型不支持图生图', 'image_edit_unsupported'), (0, 'timeout', 'image_network')]
        for status, detail, code in cases:
            with self.subTest(status=status, detail=detail):
                self.open.reset_mock()
                body = io.BytesIO(json.dumps({'error': {'message': detail + self.secret}}).encode())
                if status == 200:
                    self.open.side_effect = None
                    self.open.return_value = body
                elif status:
                    self.open.side_effect = urllib.error.HTTPError(plugin.EDIT_ENDPOINT, status, self.secret, {}, body)
                else:
                    self.open.side_effect = urllib.error.URLError(self.secret)
                with self.assertRaises(ToolError) as caught:
                    self.generate(reference_images=['ref.png'], save_to='failed.png')
                self.assertEqual(caught.exception.code, code)
                self.assertNotIn(self.secret, str(caught.exception))
                if status:
                    self.assertIn(f'HTTP {status}', str(caught.exception))
                self.open.assert_called_once()
                self.assertEqual(self.open.call_args.args[0].full_url, plugin.EDIT_ENDPOINT)
                self.assertEqual(list(self.project.iterdir()), [self.project / 'ref.png'])

    def test_actual_cli_edit_with_one_reference_and_mock_http(self):
        (self.project / 'ref.png').write_bytes(self.raw)
        self.open.return_value = self.response({'b64_json': base64.b64encode(self.raw).decode()})
        output = io.StringIO()
        args = {'prompt': '测试编辑', 'reference_images': ['ref.png'], 'save_to': 'out.png'}
        with redirect_stdout(output), patch.object(mw, '_setup_streams'):
            self.assertEqual(mw.main(['tool', 'call', 'laozhang_generate_image', '--json', '--no-start',
                                      '--args', json.dumps(args)]), 0, output.getvalue())
        self.open.assert_called_once()
        request, = self.open.call_args.args
        self.assertEqual(request.full_url, plugin.EDIT_ENDPOINT)
        self.assertEqual(request.data.count(b'name="image[]"'), 1)
        self.assertNotIn(b'name="background"', request.data)
        self.assertEqual(json.loads(output.getvalue())['result']['saved'], str(self.project / 'out.png'))
        self.assertNotIn(self.secret, output.getvalue())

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
