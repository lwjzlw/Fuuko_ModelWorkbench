"""Credential bridge boundaries; synthetic data only, no WSL or network."""
import json,subprocess,sys,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import kimi_auth

class KimiAuthTests(unittest.TestCase):
    def setUp(self):
        self.settings = patch.object(kimi_auth.local_settings, 'load', return_value={})
        self.settings_mock = self.settings.start()
        self.addCleanup(self.settings.stop)

    def test_token_uses_fixed_captured_pipe_not_arguments(self):
        result=SimpleNamespace(returncode=0,stdout=b'{"access_token":"SYNTHETIC-ONLY"}')
        with patch.object(kimi_auth,'run_native',return_value=result) as run:
            self.assertEqual(kimi_auth.get_token(),'SYNTHETIC-ONLY')
        args=run.call_args.args[0]
        self.assertEqual(args[0],sys.executable)
        self.assertEqual(args[1:3],['-u',str(kimi_auth.BROKER)])
        self.assertEqual(args[-1],'token')
        self.assertNotIn('SYNTHETIC-ONLY',str(run.call_args))
        self.assertEqual(run.call_args.kwargs['timeout'],80)

    def test_only_explicit_wsl_backend_uses_wsl_and_keeps_captured_pipe(self):
        self.settings_mock.return_value={'kimi_cli_backend':'wsl','kimi_wsl_distro':'Synthetic','kimi_wsl_user':'test-user'}
        result=SimpleNamespace(returncode=0,stdout=b'{"access_token":"SYNTHETIC-ONLY"}')
        with patch.object(kimi_auth.subprocess,'run',return_value=result) as run, patch.object(kimi_auth,'run_native') as native:
            self.assertEqual(kimi_auth.get_token(),'SYNTHETIC-ONLY')
        native.assert_not_called()
        self.assertEqual(run.call_args.args[0],['wsl.exe','-d','Synthetic','-u','test-user','--','python3',
            kimi_auth.local_settings.wsl_path(kimi_auth.BROKER),'token','--backend','wsl'])
        self.assertEqual(run.call_args.kwargs['stderr'],subprocess.DEVNULL)
        self.assertEqual(run.call_args.kwargs['stdout'],subprocess.PIPE)

    def test_native_failure_never_falls_back_to_wsl(self):
        self.settings_mock.return_value={'kimi_wsl_distro':'Synthetic','kimi_wsl_user':'test-user'}
        with patch.object(kimi_auth,'run_native',side_effect=OSError('SYNTHETIC-PRIVATE')),patch.object(kimi_auth.subprocess,'run') as wsl:
            with self.assertRaises(RuntimeError):kimi_auth.get_token()
        wsl.assert_not_called()

    def test_pythonw_uses_console_interpreter_with_private_pipe(self):
        with patch.object(kimi_auth.sys,'executable','C:/Synthetic/pythonw.exe'):
            self.assertEqual(Path(kimi_auth._command('token')[0]).name,'python.exe')

    def test_failures_never_expose_raw_helper_or_token(self):
        for result in [SimpleNamespace(returncode=1,stdout=b'SECRET-ERROR'),
                       SimpleNamespace(returncode=0,stdout=b'SECRET-ERROR'),
                       SimpleNamespace(returncode=0,stdout=b'{"access_token":"SECRET ERROR"}')]:
            with self.subTest(result=result.returncode),patch.object(kimi_auth,'run_native',return_value=result):
                with self.assertRaises(RuntimeError) as error:kimi_auth.get_token()
                self.assertNotIn('SECRET',str(error.exception))

    def test_status_is_cached_nonsecret_and_does_not_acquire_token(self):
        with patch.object(kimi_auth,'_STATUS',(0,False)),patch.object(kimi_auth,'_run',return_value={'available':True}) as run:
            self.assertTrue(kimi_auth.is_available())
            self.assertTrue(kimi_auth.is_available())
            run.assert_called_once_with('status')

    def test_status_failure_is_unavailable(self):
        with patch.object(kimi_auth,'_STATUS',(0,False)),patch.object(kimi_auth,'_run',side_effect=TimeoutError('SECRET')):
            self.assertFalse(kimi_auth.is_available())

if __name__=='__main__':unittest.main()
