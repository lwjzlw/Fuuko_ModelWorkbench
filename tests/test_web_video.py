"""Wrapper boundaries, fixed CLI contracts and owned process lifecycle."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: F401
import plugin_web_video as video
from native_tools import ToolError
REAL_CONFIGURATION = video._configuration


class WebVideoTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-web-video-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / 'project'; self.project.mkdir()
        (self.project / 'index.html').write_text('<div data-composition-id="root" data-duration="2"></div>')
        def checked(value, write=False):
            p = Path(value)
            return p.resolve() if p.is_absolute() else (self.root / p).resolve()
        self.native = SimpleNamespace(mode='full', data=self.root/'data', workspace=self.root,
                                      run_id='synthetic', path=checked)
        self.config = {'runtime': self.root/'runtime', 'entry': self.root/'runtime/cli.mjs',
            'node': Path(sys.executable), 'browser': 'synthetic-browser', 'ffmpeg': 'synthetic-ffmpeg',
            'ffprobe': 'synthetic-ffprobe', 'verified': True}
        self.enterContext(patch.object(video, '_configuration', return_value=self.config))
        self.enterContext(patch.object(video, '_node_version', return_value=('v24.6.0', True)))
        self.run = self.enterContext(patch.object(video, '_run', side_effect=self.fake_run))

    def fake_run(self, native, config, command, project, timeout):
        name = command[0]
        if name == 'info':
            return 0, b'{"duration":2,"width":640,"height":360}', 'fixture-hash'
        if name == 'check':
            return 0, b'{"ok":true,"runtime":{"errors":[]}}', 'fixture-hash'
        if name == 'snapshot':
            folder = Path(command[command.index('--output')+1])
            frames = []
            for i, t in enumerate(command[command.index('--at')+1].split(',')):
                p = folder / (str(i)+'.png'); p.write_bytes(b'\x89PNG\r\n\x1a\nfixture')
                frames.append({'path': str(p), 'time': float(t)})
            return 0, json.dumps({'ok': True, 'frames': frames}).encode(), 'fixture-hash'
        if name == 'render':
            Path(command[command.index('--output')+1]).write_bytes(b'synthetic render bytes'*10)
            return 0, b'', 'fixture-hash'
        raise AssertionError(name)

    def call(self, name, **args):
        return video.call(self.native, name, {'project': str(self.project), **args})

    def test_status_is_presence_only_and_does_not_execute(self):
        result = video.call(self.native, 'hyperframes_status', {})
        self.assertTrue(result['ready']); self.assertFalse(result['render_verified'])
        self.run.assert_not_called()
        self.config['verified'] = False
        self.assertFalse(video.call(self.native, 'hyperframes_status', {})['ready'])
        with self.assertRaises(ToolError): self.call('hyperframes_check')
        self.config['verified'] = True
        with patch.object(video, '_node_version', return_value=('v20.0.0', False)):
            self.assertFalse(video.call(self.native, 'hyperframes_status', {})['ready'])

    def test_mode_and_project_arguments(self):
        self.native.mode = 'read'
        with self.assertRaises(ToolError): self.call('hyperframes_check')
        self.native.mode = 'full'
        for value in ('https://example.com', '', str(self.root/'missing')):
            with self.subTest(value=value), self.assertRaises(ToolError):
                video.call(self.native, 'hyperframes_check', {'project':value})
        self.run.assert_not_called()

    def test_old_node_blocks_all_execution_before_cli_or_output_creation(self):
        with patch.object(video, '_node_version', return_value=('v20.0.0', False)):
            for name in ('hyperframes_check', 'hyperframes_snapshot', 'hyperframes_render'):
                with self.subTest(name=name), self.assertRaises(ToolError) as error:
                    self.call(name)
                self.assertEqual(error.exception.code, 'hyperframes_unavailable')
        self.run.assert_not_called()
        self.assertFalse((self.project/'work').exists())

    def test_check_preserves_diagnostics_and_failure_state(self):
        self.assertTrue(self.call('hyperframes_check')['ok'])
        self.run.side_effect = None
        self.run.return_value = (1,b'{"ok":false,"layout":{"errors":["overlap"]}}','fixture')
        result = self.call('hyperframes_check')
        self.assertFalse(result['ok'])
        self.assertEqual(result['diagnostics']['layout']['errors'], ['overlap'])

    def test_snapshot_creates_new_directories_and_returns_real_file_hashes(self):
        out = self.root/'results'; out.mkdir(); original=out/'original.png'; original.write_bytes(b'keep')
        a = self.call('hyperframes_snapshot', timestamps=[0,1], out_dir=str(out))
        b = self.call('hyperframes_snapshot', timestamps=[0,1], out_dir=str(out))
        self.assertNotEqual(a['output_dir'],b['output_dir'])
        self.assertEqual(original.read_bytes(),b'keep')
        self.assertEqual([x['time'] for x in a['frames']],[0,1])
        self.assertTrue(all(Path(x['saved']).is_file() and len(x['sha256'])==64 for x in a['frames']))

    def test_snapshot_rejects_outside_output_and_bad_counts(self):
        for stamps in ([],[True],[float('nan')],[-1],[1]*17):
            with self.subTest(stamps=stamps),self.assertRaises(ToolError):
                self.call('hyperframes_snapshot',timestamps=stamps)
        self.run.assert_not_called()
        self.run.side_effect=None
        self.run.return_value=(0,json.dumps({'frames':[{'path':str(self.project/'index.html'),'time':0}]}).encode(),'fixture')
        with self.assertRaises(ToolError):self.call('hyperframes_snapshot')

    def test_existing_render_output_is_not_overwritten(self):
        target=self.root/'video.mp4';target.write_bytes(b'original')
        with self.assertRaises(ToolError) as error:self.call('hyperframes_render',save_to=str(target))
        self.assertEqual(error.exception.code,'hyperframes_exists')
        self.assertEqual(target.read_bytes(),b'original');self.run.assert_not_called()

    def test_render_is_bounded_and_media_is_verified(self):
        info={'duration':2.0,'streams':[{'codec_type':'video','width':640,'height':360,'fps':30}]}
        target=self.root/'new.mp4'
        with patch('plugin_vision._probe',return_value=info):
            result=self.call('hyperframes_render',save_to=str(target),quality='delivery')
        self.assertTrue(result['verified']);self.assertEqual(result['saved'],str(target))
        command=self.run.call_args.args[2]
        self.assertEqual(command[command.index('--quality')+1],'delivery')
        for flag in ('--strict','--no-best-effort','--no-wait','--json'):self.assertIn(flag,command)
        self.assertEqual(command[command.index('--workers')+1],'1')
        self.assertNotIn('npx',command)

    def test_render_rejects_duration_and_wrong_actual_media(self):
        with self.assertRaises(ToolError) as error:self.call('hyperframes_render',max_duration=1)
        self.assertEqual(error.exception.code,'hyperframes_duration')
        self.assertEqual(self.run.call_count,1)
        with patch('plugin_vision._probe',return_value={'duration':8,'streams':[{'codec_type':'video'}]}):
            with self.assertRaises(ToolError):self.call('hyperframes_render',save_to=str(self.root/'bad.mp4'))
        self.assertFalse((self.root/'bad.mp4').exists())

    def test_bad_render_options_do_not_execute(self):
        for args in ({'fps':True},{'fps':61},{'quality':'upload'},{'max_duration':121},{'save_to':'x.txt'}):
            with self.subTest(args=args),self.assertRaises(ToolError):self.call('hyperframes_render',**args)
        self.run.assert_not_called()

    def test_environment_fixes_binaries_and_disables_implicit_install(self):
        # Replacing the mapping avoids putenv/unsetenv restoration changing
        # inherited native empty values (notably Git's process config on Windows).
        synthetic_environment = dict(os.environ, NODE_OPTIONS='--require fixture', GEMINI_API_KEY='synthetic-key')
        with patch.object(video.os, 'environ', synthetic_environment):
            env=video._environment(self.config,self.root/'scratch')
        self.assertNotIn('NODE_OPTIONS',env);self.assertNotIn('GEMINI_API_KEY',env)
        for key in ('HYPERFRAMES_NO_TELEMETRY','HYPERFRAMES_NO_AUTO_INSTALL','HYPERFRAMES_NO_OPTIONAL_INSTALL',
                    'HYPERFRAMES_NO_UPDATE_CHECK','HYPERFRAMES_NO_ORPHAN_CLEANUP'):
            self.assertEqual(env[key],'1')
        self.assertEqual(env['HYPERFRAMES_BROWSER_PATH'],'synthetic-browser')

    def test_invalid_or_oversized_json_diagnostics_fail_explicitly(self):
        for raw in (b'not-json',b'[]',json.dumps({'text':'x'*51000}).encode()):
            with self.assertRaises(ToolError):video._payload(raw)

    def test_configuration_requires_exact_published_version_and_integrity(self):
        runtime=self.root/'runtime';package=runtime/'node_modules/hyperframes'
        (package/'bin').mkdir(parents=True);(package/'bin/hyperframes.mjs').write_text('// fixture')
        (package/'package.json').write_text(json.dumps({'name':'hyperframes','version':video.VERSION}))
        lock=runtime/'package-lock.json'
        def pin(integrity):
            lock.write_text(json.dumps({'packages':{'node_modules/hyperframes':{'version':video.VERSION,'integrity':integrity}}}))
        pin(video.INTEGRITY)
        with patch.object(video.local_settings,'load',return_value={'hyperframes_runtime_dir':str(runtime)}):
            self.assertTrue(REAL_CONFIGURATION(self.native)['verified'])
            pin('sha512-synthetic-different')
            self.assertFalse(REAL_CONFIGURATION(self.native)['verified'])


@unittest.skipUnless(os.name=='nt','Windows process ownership')
class ProcessTests(unittest.TestCase):
    def test_real_owned_process_uses_empty_cwd_and_times_out(self):
        with tempfile.TemporaryDirectory(prefix='mw-hyperframes-process-') as d:
            root=Path(d);project=root/'project';project.mkdir()
            (project/'.env').write_text('SYNTHETIC_DO_NOT_READ=yes')
            script=root/'fixture.py'
            script.write_text('import os,json\nprint(json.dumps({"has_env":os.path.exists(".env"),"telemetry":os.environ["HYPERFRAMES_NO_TELEMETRY"]}))\n')
            config={'node':Path(sys.executable),'entry':script,'browser':'fixture','ffmpeg':'fixture','ffprobe':'fixture'}
            native=SimpleNamespace(data=root/'data',run_id='synthetic')
            code,raw,_=video._run(native,config,[],project,5)
            self.assertEqual(code,0);self.assertEqual(json.loads(raw),{'has_env':False,'telemetry':'1'})
            script.write_text('import time\ntime.sleep(30)\n')
            with self.assertRaises(ToolError) as error:video._run(native,config,[],project,.1)
            self.assertEqual(error.exception.code,'hyperframes_timeout')

    def test_real_child_is_closed_with_owned_job(self):
        import ctypes
        from ctypes import wintypes
        with tempfile.TemporaryDirectory(prefix='mw-hyperframes-child-') as d:
            root=Path(d);script=root/'fixture.py'
            script.write_text('import subprocess,sys,json\np=subprocess.Popen([sys.executable,"-c","import time;time.sleep(30)"])\nprint(json.dumps({"pid":p.pid}))\n')
            config={'node':Path(sys.executable),'entry':script,'browser':'fixture','ffmpeg':'fixture','ffprobe':'fixture'}
            native=SimpleNamespace(data=root/'data',run_id='synthetic')
            code,raw,_=video._run(native,config,[],root,5)
            self.assertEqual(code,0);pid=json.loads(raw)['pid']
            api=ctypes.WinDLL('kernel32',use_last_error=True)
            api.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD];api.OpenProcess.restype=wintypes.HANDLE
            api.GetExitCodeProcess.argtypes=[wintypes.HANDLE,ctypes.POINTER(wintypes.DWORD)]
            api.CloseHandle.argtypes=[wintypes.HANDLE]
            handle=api.OpenProcess(0x1000,False,pid)
            if handle:
                try:
                    exit_code=wintypes.DWORD();self.assertTrue(api.GetExitCodeProcess(handle,ctypes.byref(exit_code)))
                    self.assertNotEqual(exit_code.value,259,'owned child remained alive')
                finally:api.CloseHandle(handle)


if __name__=='__main__':unittest.main()
