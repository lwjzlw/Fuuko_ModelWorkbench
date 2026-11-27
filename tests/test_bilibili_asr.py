"""Offline ASR bridge tests: synthetic media/model responses, no model loading."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
import wave
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths
import bilibili_asr as b
from native_tools import ToolError

spec = importlib.util.spec_from_file_location('bilibili_asr_worker_test', b.WORKER)
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)


class AsrTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.native = SimpleNamespace(data=self.folder/'ModelWorkbench')
        self.audio = self.folder/'audio.mp4'
        self.audio.write_bytes(b'synthetic-media')
        self.python = self.folder/'python.exe'
        self.python.touch()
        self.media = {'path':str(self.audio), 'duration':250, 'bvid':'BV1xx411c7mD',
            'cid':10, 'part':2, 'source_url':'https://www.bilibili.com/video/BV1xx411c7mD/?p=2'}
        self.raw = {'ok':True,'language':'zh','device':'cuda',
            'segments':[{'start':1.25,'end':3.5,'text':'<术语> & 原文'}]}
        self.fetch = Mock(return_value=self.media)
        self.enterContext(patch.dict(sys.modules, {'bilibili_media':SimpleNamespace(fetch=self.fetch)}))
        self.enterContext(patch.object(b, 'find_python', return_value=self.python))
        self.enterContext(patch('plugin_vision.find_ffmpeg', return_value='synthetic-ffmpeg'))
        self.enterContext(patch.dict(os.environ, {'AI_PLATFORM_RESOURCE_DIR':str(self.folder/'locks')}))

    def fake_run(self, command, *, timeout, env=None):
        if command[0] == 'synthetic-ffmpeg':
            requested = float(command[command.index('-t') + 1])
            actual = max(0, requested - getattr(self, 'clip_delta', 0))
            with wave.open(str(command[-1]), 'wb') as stream:
                stream.setnchannels(1)
                stream.setsampwidth(2)
                stream.setframerate(16000)
                stream.writeframes(b'\0' * round(actual * 16000) * 2)
        else:
            self.assertEqual(env['HF_HUB_OFFLINE'], '1')
            output = Path(command[command.index('--output')+1])
            output.write_text(json.dumps(self.raw), encoding='utf-8')
        return 0

    def test_pipeline_absolute_times_and_retained_media(self):
        with patch.object(b, '_run', side_effect=self.fake_run) as run:
            result = b.transcribe(self.native, {'video':'BV1xx411c7mD', 'part':2, 'start':120})
        self.fetch.assert_called_once_with(self.native, {'video':'BV1xx411c7mD','part':2,'kind':'audio'})
        self.assertEqual(result['segments'][0]['start'], 121.25)
        self.assertEqual(result['segments'][0]['text'], '<术语> & 原文')
        self.assertIn('p=2&t=121', result['segments'][0]['timestamp_url'])
        self.assertEqual(result['next_start'], 240)
        self.assertEqual(result['coverage'], {'start':120.,'end':240.,'part_duration':250.,'whole_part':False,'end_of_part':False})
        self.assertEqual(result['source_kind'], 'local_asr')
        self.assertTrue(self.audio.is_file())
        self.assertEqual(run.call_args_list[1].kwargs['timeout'], 180)
        clip_command = run.call_args_list[0].args[0]
        protocol_index = clip_command.index('-protocol_whitelist')
        self.assertEqual(clip_command[protocol_index + 1], 'file,pipe')
        self.assertLess(protocol_index, clip_command.index('-i'))
        self.assertLess(len(json.dumps(result, ensure_ascii=False)), 60000)

    def test_short_actual_audio_rejected_before_model_not_claimed_as_full_range(self):
        self.clip_delta = 2
        with patch.object(b, '_run', side_effect=self.fake_run) as run:
            with self.assertRaises(ToolError) as raised:
                b.transcribe(self.native, {'video':'BV1xx411c7mD','duration':120})
        self.assertEqual(raised.exception.code, 'bilibili_asr_audio')
        self.assertEqual(run.call_count, 1)
        self.assertTrue(self.audio.is_file())

    def test_small_codec_rounding_uses_actual_end_and_next_start(self):
        self.clip_delta = .25
        with patch.object(b, '_run', side_effect=self.fake_run):
            result = b.transcribe(self.native, {'video':'BV1xx411c7mD','start':120,'duration':120})
        self.assertEqual(result['coverage']['end'], 239.75)
        self.assertEqual(result['next_start'], 239.75)
        self.assertFalse(result['coverage']['whole_part'])

    def test_end_of_part_rounding_keeps_actual_end_without_an_empty_retry(self):
        self.clip_delta = .25
        with patch.object(b, '_run', side_effect=self.fake_run):
            result = b.transcribe(self.native, {'video':'BV1xx411c7mD','duration':300})
        self.assertEqual(result['coverage'], {'start':0.,'end':249.75,
            'part_duration':250.,'whole_part':True,'end_of_part':True})
        self.assertIsNone(result['next_start'])
        with patch.object(b, '_run', side_effect=self.fake_run):
            result = b.transcribe(self.native, {'video':'BV1xx411c7mD','start':240})
        self.assertEqual(result['coverage'], {'start':240.,'end':249.75,
            'part_duration':250.,'whole_part':False,'end_of_part':True})
        self.assertIsNone(result['next_start'])

    def test_wav_validation_rejects_wrong_format_or_truncated_frames(self):
        path = self.folder / 'invalid.wav'
        for channels, rate, truncate in ((2,16000,False),(1,8000,False),(1,16000,True)):
            with self.subTest(channels=channels, rate=rate, truncate=truncate):
                with wave.open(str(path), 'wb') as stream:
                    stream.setnchannels(channels)
                    stream.setsampwidth(2)
                    stream.setframerate(rate)
                    stream.writeframes(b'\0' * channels * rate * 2)
                if truncate:
                    path.write_bytes(path.read_bytes()[:-10])
                with self.assertRaises(ToolError) as raised:
                    b._wav_duration(path, 1)
                self.assertEqual(raised.exception.code, 'bilibili_asr_audio')

    def test_last_partial_range_is_not_claimed_as_whole_video(self):
        with patch.object(b, '_run', side_effect=self.fake_run):
            result = b.transcribe(self.native, {'video':'BV1xx411c7mD','start':240})
        self.assertIsNone(result['next_start'])
        self.assertEqual(result['coverage']['end'],250)
        self.assertFalse(result['coverage']['whole_part'])

    def test_whole_part_and_no_speech(self):
        self.raw['segments'] = []
        with patch.object(b, '_run', side_effect=self.fake_run):
            result = b.transcribe(self.native, {'video':'BV1xx411c7mD','duration':300})
        self.assertTrue(result['coverage']['whole_part'])
        self.assertEqual(result['status'], 'no_speech_detected')

    def test_busy_lock_fails_before_network_and_does_not_release_owner(self):
        owner = b._gpu_lock(self.native)
        self.assertTrue(owner.acquire(blocking=False))
        try:
            with self.assertRaises(ToolError) as raised:
                b.transcribe(self.native, {'video':'BV1xx411c7mD'})
            self.assertEqual(raised.exception.code,'bilibili_asr_busy')
            self.fetch.assert_not_called()
            contender = b._gpu_lock(self.native)
            self.assertFalse(contender.acquire(blocking=False))
        finally:
            owner.release()

    def test_timeout_releases_lock_and_preserves_audio(self):
        with patch.object(b, '_run', side_effect=ToolError('bilibili_asr_timeout','fixture')):
            with self.assertRaises(ToolError):
                b.transcribe(self.native, {'video':'BV1xx411c7mD'})
        contender = b._gpu_lock(self.native)
        self.assertTrue(contender.acquire(blocking=False))
        contender.release()
        self.assertTrue(self.audio.is_file())

    def test_subprocess_timeout_never_exposes_command(self):
        with patch.object(b.subprocess,'run',side_effect=subprocess.TimeoutExpired(['secret-url'],1)):
            with self.assertRaises(ToolError) as raised:
                b._run(['secret-url'], timeout=1)
        self.assertNotIn('secret-url', str(raised.exception))

    def test_invalid_options_rejected_without_fetch(self):
        for args in ({'duration':301},{'start':-1},{'duration':float('nan')},
                     {'duration':True},{'language':'zh --token anything'}):
            with self.subTest(args=args),self.assertRaises(ToolError):
                b.transcribe(self.native, {'video':'BV1xx411c7mD',**args})
        self.fetch.assert_not_called()

    def test_invalid_timestamps_rejected(self):
        for a,c in ((float('nan'),3),(4,3),(-1,3),(121,121.5),(1,999)):
            self.raw['segments']=[{'start':a,'end':c,'text':'fixture'}]
            with self.subTest(start=a,end=c),self.assertRaises(ToolError):
                b._format_result(self.raw,self.media,0,120,250)

    def test_oversized_text_is_error_not_silent_omission(self):
        self.raw['segments'][0]['text']='中'*60000
        with self.assertRaises(ToolError) as raised:
            b._format_result(self.raw,self.media,0,120,250)
        self.assertEqual(raised.exception.code,'bilibili_asr_size')

    def test_worker_environment_is_offline_without_inherited_hf_token(self):
        with patch.dict(os.environ, {'HF_TOKEN':'synthetic-secret','HUGGING_FACE_HUB_TOKEN':'another'}):
            env=b._worker_env()
        self.assertNotIn('HF_TOKEN',env)
        self.assertNotIn('HUGGING_FACE_HUB_TOKEN',env)
        self.assertEqual(env['HF_HUB_DISABLE_IMPLICIT_TOKEN'],'1')
        self.assertEqual(env['TRANSFORMERS_OFFLINE'],'1')

    def test_structured_failure_does_not_leak_extra_worker_fields(self):
        output=self.folder/'result.json'
        output.write_text(json.dumps({'ok':False,'error':'transcription_failed','detail':'secret-cookie'}))
        with self.assertRaises(ToolError) as raised:
            b._read_result(output)
        self.assertNotIn('secret-cookie',str(raised.exception))


class WorkerTests(unittest.TestCase):
    def test_cache_resolution_needs_full_local_snapshot(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'HF_HUB_CACHE':folder}):
            self.assertIsNone(worker.model_path())
            model=Path(folder)/'models--Systran--faster-whisper-large-v3'/'snapshots'/('a'*40)
            model.mkdir(parents=True)
            for name in ('model.bin','config.json','tokenizer.json'):
                (model/name).touch()
            self.assertIsNone(worker.model_path())
            (model/'preprocessor_config.json').touch()
            self.assertEqual(worker.model_path(), model)

    def test_worker_uses_only_local_model_and_no_alignment_or_diarization(self):
        model=Mock()
        model.transcribe.return_value=([SimpleNamespace(start=1,end=2,text='fixture')], SimpleNamespace(language='zh'))
        constructor=Mock(return_value=model)
        modules={'ctranslate2':SimpleNamespace(get_cuda_device_count=lambda:1),
                 'faster_whisper':SimpleNamespace(WhisperModel=constructor)}
        with patch.object(worker,'model_path',return_value=Path('synthetic-cache')),patch.object(worker, '_pcm_audio', return_value='synthetic-pcm'),patch.object(worker, '_prepare_cuda_dlls'),patch.dict(sys.modules,modules):
            result=worker.execute(Path('synthetic.wav'),'auto')
        self.assertTrue(result['ok'])
        self.assertEqual(result['segments'][0]['start'],1)
        constructor.assert_called_once_with('synthetic-cache',device='cuda',compute_type='float16',local_files_only=True)
        self.assertEqual(model.transcribe.call_args.args[0], 'synthetic-pcm')
        self.assertEqual(model.transcribe.call_args.kwargs,
            {'language':None,'beam_size':5,'vad_filter':True,'condition_on_previous_text':False})

    def test_worker_missing_cache_never_attempts_download(self):
        with patch.object(worker,'model_path',return_value=None):
            self.assertEqual(worker.execute(Path('unused.wav'),'zh'),{'ok':False,'error':'model_unavailable'})


if __name__=='__main__':
    unittest.main()
