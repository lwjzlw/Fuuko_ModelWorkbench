"""Synthetic H3 jobs, with all HTTP and DNS replaced, including the CLI entry point."""
import base64
from contextlib import closing, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: F401
import local_settings
import mw
import mw_toolbox
from native_tools import NativeTools, ToolError
import plugin_video_generation as video
import work_plugins

ID = '1792835118519344847'
USAGE = {'total_seconds': 4, 'input_seconds': 0, 'output_seconds': 4, 'input_image_count': 2}
URL = 'https://media.example.org/videos/demo.mp4?signed=hidden'
MP4 = b'\x00\x00\x00\x20ftypisom' + bytes(30)


def response(data):
    raw = data if isinstance(data, bytes) else json.dumps(data).encode()
    result = io.BytesIO(raw)
    result.headers = {'Content-Length': str(len(raw))}
    return result


def task(status='succeeded', **extras):
    return response({'task': {'id': ID, 'model': video.MODEL, 'status': status, 'resolution': '768P',
                     'duration': 4, 'ratio': '16:9', 'usage': USAGE, 'content': {'url': URL}, **extras}})


class VideoTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.project, self.data = root / 'project', root / 'data'
        self.project.mkdir()
        self.enterContext(patch.object(local_settings, 'tool_services_dir', return_value=root / 'services'))
        self.cred = video.image._credential_path(self.data)
        self.cred.parent.mkdir(parents=True)
        self.cred.write_bytes(b'fixture')
        self.secret = 'private-test-credential'
        self.crypt = self.enterContext(patch.object(video.image.services, '_crypt', return_value=self.secret.encode()))
        self.open = self.enterContext(patch('urllib.request.OpenerDirector.open'))
        self.resolve = self.enterContext(patch.object(video.web, '_addresses', return_value=[]))
        self.sleep = self.enterContext(patch.object(video.time, 'sleep'))
        self.scope = {'workspace': str(self.project), 'data_dir': str(self.data), 'mode': 'full',
                      'project_id': '', 'provider': 'test', 'model': 'toolbox', 'run_id': 'fake', 'messages': []}
        self.enterContext(patch.dict(os.environ, {mw_toolbox.ENV: json.dumps(self.scope)}))
        self.native = self.enterContext(closing(NativeTools(self.scope, toolbox_only=True)))
        self.ffmpeg = video.plugin_vision.find_ffmpeg()
        self.probe = video.plugin_vision.find_ffmpeg('ffprobe')
        self.tools = self.enterContext(patch.object(video.plugin_vision, 'find_ffmpeg',
                                       side_effect=lambda name='ffmpeg': name))
        self.target = self.project / 'out.mp4'

    def generate(self, **args):
        return self.native.call('toolbox_call', {'tool': 'generate_video', 'arguments': args})['result']

    def h3(self, **args):
        return self.generate(**{'provider': 'laozhang', **args})

    def requests(self):
        return [c.args[0] for c in self.open.call_args_list]

    def bailian(self, **overrides):
        identity = 'source_testbailian'
        self.enterContext(patch.object(local_settings, 'bailian_video_source', return_value=identity))
        row = {'id': identity, 'label': '阿里云百炼', 'protocol': 'chat_completions',
               'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1', **overrides}
        directory = self.data / 'credentials'
        directory.mkdir(exist_ok=True, parents=True)
        (directory / (identity + '.dpapi')).write_bytes(b'official encrypted fixture')
        (self.data / 'providers.json').write_text(json.dumps({'schema_version': 1, 'providers': [row]}), encoding='utf8')
        return self.enterContext(patch.object(video.providers, '_dpapi', return_value=b'fixture-bailian'))

    def frames(self):
        from PIL import Image
        for name, color in [('first.png', 'red'), ('last.png', 'blue')]:
            Image.new('RGB', (360, 240), color).save(self.project / name)
        return {'first_frame': 'first.png', 'last_frame': 'last.png', 'prompt': '坐下'}

    def wan_response(self, state, **extra):
        return response({'output': {'task_id': ID, 'task_status': state, **extra},
                         'usage': {'video_count': 1, 'video_duration': 5, 'SR': 480, 'private': 'hidden'}})

    def test_default_bailian_22_post_query_and_download(self):
        decrypt = self.bailian()
        self.cred.unlink()
        with closing(NativeTools(self.scope, toolbox_only=True)) as runtime:
            self.assertIn('generate_video', runtime.callable_names())
        decrypt.assert_not_called()
        frames = self.frames()
        self.open.side_effect = [self.wan_response('PENDING'), self.wan_response('RUNNING'),
                                 self.wan_response('SUCCEEDED', video_url=URL), response(MP4)]
        def copy_stream(command, what):
            Path(command[-1]).write_bytes(MP4)
            return subprocess.CompletedProcess(command, 0)
        with patch.object(video.plugin_vision, '_run', side_effect=copy_stream), \
                patch.object(video.plugin_vision, '_probe', return_value={'duration': 5.04,
                      'streams': [{'codec_type': 'video', 'width': 832, 'height': 480}]}):
            result = self.generate(**frames, save_to='out.mp4')
        create, first, second, download = self.requests()
        self.assertEqual(create.full_url, 'https://dashscope.aliyuncs.com/api/v1/services/aigc/image2video/video-synthesis')
        self.assertEqual(create.get_header('X-dashscope-async'), 'enable')
        self.assertEqual(create.get_method(), 'POST')
        for req in [first, second]:
            self.assertEqual((req.get_method(), req.full_url), ('GET', 'https://dashscope.aliyuncs.com/api/v1/tasks/' + ID))
            self.assertIsNone(req.get_header('X-dashscope-async'))
        for req in (create, first, second):
            self.assertEqual(req.get_header('Authorization'), 'Bearer fixture-bailian')
        self.assertIsNone(download.get_header('Authorization'))
        self.assertEqual(download.full_url, URL)
        inputs = {'prompt': frames['prompt']}
        for name in ('first_frame', 'last_frame'):
            encoded = base64.b64encode((self.project / frames[name]).read_bytes()).decode()
            inputs[name + '_url'] = 'data:image/png;base64,' + encoded
        self.assertEqual(json.loads(create.data), {'model': 'wan2.2-kf2v-flash', 'input': inputs, 'parameters': {
                         'duration': 5, 'resolution': '480P', 'prompt_extend': False, 'watermark': False}})
        decrypt.assert_called_once_with(b'official encrypted fixture')
        self.crypt.assert_not_called()
        self.sleep.assert_called_once_with(10)
        self.assertEqual(result['provider'], 'bailian')
        self.assertEqual(result['usage'], {'video_count': 1, 'video_duration': 5, 'SR': 480})
        self.assertEqual((result['duration'], result['resolution'], result['task_id']), (5, '480P', ID))
        self.assertEqual(Path(result['saved']).read_bytes(), MP4)
        self.assertNotIn(URL, json.dumps(result))

    def test_bailian_27_media_and_minimum_duration(self):
        self.bailian()
        args = self.frames()
        for last in (True, False):
            if not last:
                args.pop('last_frame')
            self.open.return_value = self.wan_response('PENDING')
            result = self.generate(**args, model='wan2.7-i2v', wait=False)
            req = self.requests()[-1]
            self.assertEqual(req.full_url, 'https://dashscope.aliyuncs.com/api/v1/services/aigc/video-generation/video-synthesis')
            body = json.loads(req.data)
            self.assertEqual(body['parameters']['duration'], 2)
            self.assertEqual(body['parameters']['resolution'], '720P')
            frames = body['input']['media']
            self.assertEqual([f['type'] for f in frames], ['first_frame', 'last_frame'] if last else ['first_frame'])
            self.assertTrue(all(f['url'].startswith('data:image/png;base64,') for f in frames))
            self.assertEqual(result['model'], 'wan2.7-i2v')

    def test_bailian_timeout_then_resume_only_get(self):
        self.bailian()
        self.open.side_effect = [self.wan_response('PENDING'), self.wan_response('RUNNING'),
                                 self.wan_response('SUCCEEDED', video_url=URL)]
        frames = self.frames()
        with patch.object(video.time, 'monotonic', side_effect=[0, 0, 1, 1801]):
            pending = self.generate(**frames)
        self.assertTrue(pending['timed_out'])
        with patch.object(video, '_save', return_value={'saved': str(self.target)}) as save:
            done = self.generate(task_id=pending['task_id'], wait=False, save_to='out.mp4')
        save.assert_called_once_with(URL, self.target, 'ffmpeg')
        self.assertEqual((done['duration'], done['resolution']), (5, '480P'))
        self.assertEqual([req.get_method() for req in self.requests()], ['POST', 'GET', 'GET'])

    def test_bailian_rejects_wrong_models_frames_and_options_locally(self):
        from PIL import Image
        decrypt = self.bailian()
        args = self.frames()
        Image.new('RGBA', (360, 240)).save(self.project / 'alpha.png')
        Image.new('RGB', (120, 120)).save(self.project / 'tiny.png')
        for change in ({'model': 'MiniMax-H3'}, {'first_frame': 'alpha.png'}, {'last_frame': 'tiny.png'},
                       {'duration': 4}, {'resolution': '768P'}, {'ratio': '16:9'}, {'first_frame': '../outside.png'},
                       {'task_id': ID}, {'model': 'wan2.7-i2v', 'resolution': '480P'}, {'prompt': 'x' * 801}):
            with self.subTest(change=list(change)), self.assertRaises(ToolError):
                self.generate(**{**args, **change})
        with self.assertRaises(ToolError):
            self.generate(prompt='test', first_frame='first.png')
        with self.assertRaises(ToolError):
            self.generate(task_id='')
        decrypt.assert_not_called()
        self.crypt.assert_not_called()
        self.open.assert_not_called()

    def test_bailian_missing_or_relay_never_uses_h3(self):
        with self.assertRaises(ToolError):
            self.generate(task_id=ID)
        decrypt = self.bailian(base_url='https://dashscope.aliyuncs.com.example.org/compatible-mode/v1')
        with self.assertRaises(ToolError):
            self.generate(**self.frames())
        decrypt.assert_not_called()
        self.crypt.assert_not_called()
        self.open.assert_not_called()

    def test_bailian_live_usage_shape_and_socket_timeout(self):
        self.bailian()
        usage = {'duration': 5, 'video_count': 1, 'SR': 480}
        self.open.side_effect = [urllib.error.URLError(TimeoutError(self.secret)), response({
            'output': {'task_id': ID, 'task_status': 'SUCCEEDED', 'video_url': URL}, 'usage': usage})]
        pending = self.generate(task_id=ID)
        self.assertTrue(pending['timed_out'])
        self.assertEqual(pending['task_id'], ID)
        self.assertNotIn(self.secret, json.dumps(pending))
        with patch.object(video, '_save', return_value={'saved': str(self.target)}):
            result = self.generate(task_id=ID)
        self.assertEqual(result['usage'], usage)
        self.assertEqual((result['duration'], result['resolution']), (5, '480P'))
        self.assertIsNone(result['model'])
        self.assertIn('创建回执', result['model_note'])
        self.assertEqual([req.get_method() for req in self.requests()], ['GET', 'GET'])

    def test_bailian_failures_no_retry_or_secret(self):
        self.bailian()
        private = 'fixture-bailian private ' + URL
        for state in ('FAILED', 'CANCELED', 'UNKNOWN'):
            self.open.reset_mock()
            self.open.return_value = self.wan_response(state, message=private, code='AccessDenied')
            with self.assertRaisesRegex(ToolError, 'AccessDenied') as caught:
                self.generate(task_id=ID)
            self.assertIn(ID, str(caught.exception))
            self.assertNotIn('fixture-bailian', str(caught.exception))
            self.open.assert_called_once()
        self.open.reset_mock()
        self.open.side_effect = urllib.error.HTTPError(video.WAN_CREATE, 403, private, {},
                                                        response({'code': 'Model.AccessDenied', 'message': private}))
        with self.assertRaisesRegex(ToolError, 'HTTP 403') as caught:
            self.generate(**self.frames())
        self.assertNotIn('private', str(caught.exception))
        self.assertIn('Model.AccessDenied', str(caught.exception))
        self.open.assert_called_once()
        self.crypt.assert_not_called()

    def test_full_only_discovery_doctor_and_disable(self):
        matches = self.native.call('toolbox', {'action': 'search', 'query': '首尾帧'})['matches']
        self.assertIn('generate_video', [x['tool'] for x in matches])
        self.assertIn('首尾帧/生成视频', self.native.toolbox.directory())
        doctor = self.native.call('toolbox', {'action': 'doctor', 'pack': 'video_generation'})['packs'][0]
        self.assertTrue(doctor['local_ready'] and doctor['needs_network'])
        with closing(NativeTools({**self.scope, 'mode': 'read'}, toolbox_only=True)) as reader:
            self.assertNotIn('generate_video', reader.callable_names())
        work_plugins.set_enabled(self.data, 'video_generation', False)
        with self.assertRaises(ToolError):
            self.h3(prompt='test')
        self.cred.unlink()
        self.assertFalse(video.configured(self.data))
        self.crypt.assert_not_called()
        self.open.assert_not_called()

    def test_create_poll_download_and_upload_order(self):
        from PIL import Image
        first, last = self.project / 'private.jpg', self.project / 'private.png'
        Image.new('RGB', (16, 10), 'red').save(first, 'PNG')
        Image.new('RGB', (16, 10), 'green').save(last, 'JPEG')
        self.open.side_effect = [response({'task_id': ID}), task('queued'), task('running'), task(), response(MP4)]

        def copy_stream(command, what):
            Path(command[-1]).write_bytes(MP4)
            self.assertIn('-an', command)
            return subprocess.CompletedProcess(command, 0)
        with patch.object(video.plugin_vision, '_run', side_effect=copy_stream), \
                patch.object(video.plugin_vision, '_probe', return_value={'duration': 4.2,
                      'streams': [{'codec_type': 'video', 'width': 1344, 'height': 768}]}):
            result = self.h3(prompt='固定机位', first_frame=first.name, last_frame=last.name, save_to='out.mp4')
        create, *queries, download = self.requests()
        self.assertEqual((create.full_url, create.get_method()), ('https://api.laozhang.ai/hailuo/v2/video_generation', 'POST'))
        self.assertEqual(create.get_header('Content-type'), 'application/json')
        self.assertEqual(len(queries), 3)
        self.assertEqual([c.args[0] for c in self.sleep.call_args_list], [10, 10])
        for req in [create, *queries]:
            self.assertEqual(req.get_header('Authorization'), 'Bearer ' + self.secret)
        for req in queries:
            self.assertEqual((req.full_url, req.get_method()), (video.QUERY + ID, 'GET'))
        self.assertEqual(download.full_url, URL)
        self.assertIsNone(download.get_header('Authorization'))
        self.assertTrue(download.get_header('User-agent'))
        self.assertEqual(self.resolve.call_args.args[0], 'media.example.org')
        content = [{'type': 'text', 'text': '固定机位'}]
        for role, path, mime in [('first_frame', first, 'png'), ('last_frame', last, 'jpeg')]:
            encoded = base64.b64encode(path.read_bytes()).decode()
            content.append({'type': 'image_url', 'role': role, 'image_url': {'url': f'data:image/{mime};base64,{encoded}'}})
        self.assertEqual(json.loads(create.data), {'model': 'MiniMax-H3', 'content': content, 'duration': 4,
                                                   'resolution': '768P', 'ratio': 'adaptive'})
        self.assertEqual(Path(result['saved']).read_bytes(), MP4)
        self.assertEqual(result['sha256'], hashlib.sha256(MP4).hexdigest())
        self.assertEqual(result['task_id'], ID)
        self.assertEqual(result['usage'], USAGE)
        self.assertEqual((result['duration'], result['actual_duration'], result['resolution']), (4, 4.2, '768P'))
        for hidden in [self.secret, URL, 'private.jpg']:
            self.assertNotIn(hidden, json.dumps(result))

    def test_submit_only_and_text_default_cli(self):
        self.open.return_value = response({'task_id': ID})
        output = io.StringIO()
        args = {'provider': 'laozhang', 'model': 'MiniMax-H3', 'prompt': 'fixture', 'wait': False,
                'duration': 15, 'resolution': '2K'}
        with redirect_stdout(output), patch.object(mw, '_setup_streams'):
            self.assertEqual(mw.main(['tool', 'call', 'generate_video', '--json', '--no-start',
                                      '--args', json.dumps(args)]), 0, output.getvalue())
        self.assertEqual(json.loads(output.getvalue())['result']['task_id'], ID)
        self.open.assert_called_once()
        self.assertEqual(json.loads(self.requests()[0].data), {'model': video.MODEL, 'content': [
            {'type': 'text', 'text': 'fixture'}], 'ratio': '16:9', 'duration': 15, 'resolution': '2K'})
        self.sleep.assert_not_called()

    def test_resume_wait_false_get_only(self):
        self.open.return_value = task('running')
        result = self.h3(task_id=ID, wait=False)
        self.assertEqual(result['status'], 'running')
        self.assertEqual(result['task_id'], ID)
        self.open.assert_called_once()
        self.assertEqual(self.requests()[0].get_method(), 'GET')
        self.sleep.assert_not_called()

    def test_resume_real_silent_mp4(self):
        if not self.ffmpeg or not self.probe:
            self.skipTest('FFmpeg not installed')
        self.tools.side_effect = lambda name='ffmpeg': self.ffmpeg if name == 'ffmpeg' else self.probe
        source = self.project / 'fixture.mp4'
        subprocess.run([self.ffmpeg, '-nostdin', '-v', 'error', '-f', 'lavfi', '-i', 'color=size=64x48:rate=5',
                        '-t', '1', '-an', '-c:v', 'mpeg4', str(source)], check=True, capture_output=True)
        self.open.side_effect = [task(), response(source.read_bytes())]
        result = self.h3(task_id=ID, wait=False)
        self.assertEqual([r.get_method() for r in self.requests()], ['GET', 'GET'])
        self.assertEqual(Path(result['saved']), self.project / 'generated-videos' / (ID + '.mp4'))
        self.assertEqual((result['width'], result['height'], result['actual_duration']), (64, 48, 1))
        self.assertEqual(len(list(Path(result['saved']).parent.iterdir())), 1)

    def test_timeout_preserves_id_then_resume_never_posts_again(self):
        self.open.side_effect = [response({'task_id': ID}), task('running'), task('queued')]
        with patch.object(video.time, 'monotonic', side_effect=[0, 0, 1, 1801]):
            pending = self.h3(prompt='test')
        self.assertTrue(pending['timed_out'])
        self.assertEqual(pending['task_id'], ID)
        self.assertIsNone(pending['saved'])
        self.h3(task_id=pending['task_id'], wait=False)
        self.assertEqual([r.get_method() for r in self.requests()], ['POST', 'GET', 'GET'])

    def test_invalid_inputs_never_decrypt_or_submit(self):
        outside = self.project.parent / 'outside.png'
        outside.write_bytes(b'outside')
        (self.project / 'bad.jpg').write_bytes(b'not an image')
        self.target.write_bytes(b'original')
        for kwargs in ({'duration': 3}, {'duration': 16}, {'duration': True}, {'duration': 4.5},
                       {'resolution': '720p'}, {'provider': 'openai'}, {'model': 'other'}, {'ratio': 'adaptive'},
                       {'last_frame': 'bad.jpg'}, {'first_frame': '../outside.png'}, {'first_frame': 'bad.jpg'},
                       {'prompt': ' '}, {'prompt': 'x' * 7001}, {'save_to': '../out.mp4'}, {'save_to': 'out.mov'},
                       {'save_to': 'out.mp4'}, {'task_id': ID}, {'task_id': ''}):
            with self.subTest(fields=list(kwargs)), self.assertRaises(ToolError):
                self.h3(**{'prompt': 'test', **kwargs})
        for kwargs in ({}, {'task_id': '../123'}, {'task_id': ''}, {'task_id': ID, 'first_frame': 'bad.jpg'}):
            with self.assertRaises(ToolError):
                self.h3(**kwargs)
        self.assertEqual(self.target.read_bytes(), b'original')
        self.open.assert_not_called()
        self.crypt.assert_not_called()

    def test_failed_unknown_and_mismatched_tasks_do_not_download(self):
        for result in (task('failed', error={'message': self.secret}), task('other'), task(id='other'),
                       task(content={}), task(content={'url': 'http://localhost/demo.mp4'})):
            self.open.reset_mock()
            self.open.return_value = result
            with self.assertRaisesRegex(ToolError, ID) as caught:
                self.h3(task_id=ID, save_to='out.mp4')
            self.assertNotIn(self.secret, str(caught.exception))
            self.open.assert_called_once()
            self.assertFalse(self.target.exists())

    def test_http_errors_redacted_post_never_retried(self):
        for status in (400, 401, 403, 429, 503):
            self.open.reset_mock()
            detail = 'Current group private has no available channels for model MiniMax-H3 under billing mode [pay-per-request]'
            self.open.side_effect = urllib.error.HTTPError(video.CREATE, status, self.secret, {},
                response({'error': {'message': detail + ' ' + self.secret + URL}}))
            with self.assertRaisesRegex(ToolError, 'pay-per-request') as caught:
                self.h3(prompt='test')
            self.assertNotIn('private', str(caught.exception))
            self.assertNotIn('signed', str(caught.exception))
            self.open.assert_called_once()

    def test_503_pay_as_you_go_channel_unavailable_is_not_a_billing_mode_mismatch(self):
        reason = 'has no available channels for model MiniMax-H3 under billing mode [pay-as-you-go]'
        self.open.side_effect = urllib.error.HTTPError(video.CREATE, 503, 'private', {},
            response({'error': {'message': f'Current group private {reason} ' + self.secret}}))
        with self.assertRaisesRegex(ToolError, 'HTTP 503') as caught:
            self.h3(prompt='test')
        self.assertIn(reason, str(caught.exception))
        self.assertNotIn('private', str(caught.exception))
        self.assertNotIn('pay-per-request', str(caught.exception))
        self.open.assert_called_once()

    def test_uncertain_creation_and_broken_query_keep_charge_boundary(self):
        for error in (TimeoutError(self.secret), response(b'not json'), response({}), response({'task_id': self.secret})):
            self.open.reset_mock()
            self.open.side_effect = [error]
            with self.assertRaisesRegex(ToolError, '重提') as caught:
                self.h3(prompt='test')
            self.assertNotIn(self.secret, str(caught.exception))
            self.open.assert_called_once()
        self.open.reset_mock()
        self.open.side_effect = [response({'task_id': ID}), TimeoutError(self.secret)]
        result = self.h3(prompt='test')
        self.assertTrue(result['timed_out'])
        self.assertEqual(result['task_id'], ID)
        self.assertNotIn(self.secret, json.dumps(result))
        self.assertEqual([r.get_method() for r in self.requests()], ['POST', 'GET'])

    def test_rejected_redirect_and_corrupt_download_do_not_leave_files(self):
        bad = response(b'bad body')
        truncated = response(MP4)
        truncated.headers['Content-Length'] = str(len(MP4) + 20)
        redirect = urllib.error.HTTPError(URL, 302, self.secret, {'Location': 'https://127.0.0.1/test'}, io.BytesIO())
        for download in (bad, truncated, redirect):
            self.open.reset_mock()
            self.open.side_effect = [task(), download]
            with self.assertRaisesRegex(ToolError, ID) as caught:
                self.h3(task_id=ID, save_to='out.mp4')
            self.assertNotIn(URL, str(caught.exception))
            self.assertEqual(self.open.call_count, 2)
            self.assertIsNone(self.requests()[-1].get_header('Authorization'))
            self.assertEqual(list(self.project.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
