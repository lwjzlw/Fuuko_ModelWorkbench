"""Synthetic private homes and real Windows children; no real CLI/login/model."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import kimi_oauth_broker as broker


def synthetic_child(mode, directory):
    directory = Path(directory)
    if mode == 'owner':
        with broker.NativeProcess([sys.executable, __file__, '--helper', 'tree', str(directory)]):
            time.sleep(120)
        return
    if mode == 'exit-tree':
        subprocess.Popen([sys.executable,__file__,'--helper','branch',str(directory)])
        deadline=time.monotonic()+10
        while not (directory/'leaf.pid').exists():
            if time.monotonic()>deadline:raise TimeoutError('synthetic leaf startup')
            time.sleep(.03)
        (directory/'tree.pid').write_text(str(os.getpid()),encoding='ascii')
        return
    if mode == 'tree':
        with broker.NativeProcess([sys.executable, __file__, '--helper', 'branch', str(directory)]):
            (directory/'tree.pid').write_text(str(os.getpid()),encoding='ascii')
            time.sleep(120)
        return
    if mode == 'branch':
        subprocess.Popen([sys.executable, __file__, '--helper', 'leaf', str(directory)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    (directory / (mode + '.pid')).write_text(str(os.getpid()), encoding='ascii')
    time.sleep(120)


class BrokerInvocationTests(unittest.TestCase):
    def test_windows_old_style_arguments_always_default_to_native(self):
        with patch.object(broker.os,'name','nt'),patch.object(broker.sys,'platform','win32'):
            for mode in ('status','token'):
                with self.subTest(mode=mode),patch.object(broker.sys,'argv',['broker.py',mode]):
                    self.assertEqual(broker.parse_invocation(),(mode,'native'))

    def test_linux_old_style_arguments_retain_legacy_wsl_paths(self):
        with patch.object(broker.os,'name','posix'),patch.object(broker.sys,'platform','linux'):
            for mode in ('status','token'):
                with self.subTest(mode=mode),patch.object(broker.sys,'argv',['broker.py',mode]):
                    self.assertEqual(broker.parse_invocation(),(mode,'wsl'))

    def test_explicit_recognized_backend_is_validated_and_retained(self):
        for name,platform in (('nt','win32'),('posix','linux')):
            with patch.object(broker.os,'name',name),patch.object(broker.sys,'platform',platform):
                for backend in ('native','wsl'):
                    with self.subTest(runtime=name,backend=backend):
                        self.assertEqual(broker.parse_invocation(['token','--backend',backend]),('token',backend))

    def test_invalid_arguments_return_before_paths_credentials_or_processes(self):
        invalid=([],['other'],['token','wsl'],['status','--backend','auto'],
            ['token','--other','wsl'],['token','--backend','wsl','extra'])
        with patch.object(broker,'cli_paths') as paths,patch.object(broker,'credential') as credential,\
             patch.object(broker,'NativeProcess') as native,patch.object(broker.subprocess,'Popen') as child:
            for arguments in invalid:
                with self.subTest(arguments=arguments),patch.object(broker.sys,'argv',['broker.py']+arguments):
                    self.assertEqual(broker.main(),2)
        paths.assert_not_called();credential.assert_not_called()
        native.assert_not_called();child.assert_not_called()

    def test_other_posix_platform_does_not_implicitly_use_wsl(self):
        with patch.object(broker.os,'name','posix'),patch.object(broker.sys,'platform','darwin'):
            with self.assertRaises(ValueError):broker.parse_invocation(['status'])


class BrokerTests(unittest.TestCase):
    def setUp(self):
        work = ROOT / 'work/native-cli-migration-20261017'
        work.mkdir(parents=True, exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(prefix='synthetic-', dir=work)
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name)
        (self.home/'credentials').mkdir()
        self.write_login()

    def write_login(self, endpoint=broker.ENDPOINT, expires=None):
        (self.home/'config.toml').write_text('[providers."managed:kimi-code"]\nbase_url = "'+endpoint+'"\n'
            'oauth = {storage="file", key="oauth/kimi-code"}\n', encoding='utf-8')
        (self.home/'credentials/kimi-code.json').write_text(json.dumps({
            'access_token':'SYNTHETIC-ACCESS', 'refresh_token':'SYNTHETIC-REFRESH',
            'expires_at': time.time()+3600 if expires is None else expires}), encoding='utf-8')
        (self.home/'server.token').write_text('SYNTHETIC-LOOPBACK', encoding='utf-8')

    def test_fixed_official_endpoint_and_required_credential(self):
        self.assertTrue(broker.fresh(broker.credential(self.home)))
        for endpoint in ('https://api.kimi.com.evil.invalid/coding/v1',
                         'https://api.kimi.com/coding/v1?x=1','http://api.kimi.com/coding/v1'):
            self.write_login(endpoint=endpoint)
            with self.assertRaises(ValueError):broker.credential(self.home)
        self.write_login()
        (self.home/'credentials/kimi-code.json').write_text('{"access_token":"SYNTHETIC"}', encoding='utf-8')
        with self.assertRaises(ValueError):broker.credential(self.home)

    def test_native_fresh_login_does_not_start_service(self):
        with patch.object(broker,'cli_paths',return_value=(Path(sys.executable),self.home)),\
             patch.object(broker.sys,'argv',['broker','token']),\
             patch.object(broker,'refresh') as refresh,contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(broker.main(),0)
        self.assertEqual(json.loads(output.getvalue()),{'access_token':'SYNTHETIC-ACCESS'})
        refresh.assert_not_called()

    def test_status_is_nonsecret_and_never_refreshes(self):
        self.write_login(expires=0)
        with patch.object(broker,'cli_paths',return_value=(Path(sys.executable),self.home)),\
             patch.object(broker.sys,'argv',['broker','status']),\
             patch.object(broker,'refresh') as refresh,contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(broker.main(),0)
        self.assertEqual(json.loads(output.getvalue()),{'available':True})
        refresh.assert_not_called()

    def test_failure_is_redacted(self):
        with patch.object(broker,'cli_paths',side_effect=ValueError('SYNTHETIC-PRIVATE')),\
             patch.object(broker.sys,'argv',['broker','token']),\
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(broker.main(),1)
        self.assertNotIn('PRIVATE',output.getvalue())

    def test_refresh_calls_only_authenticated_loopback_official_action(self):
        self.write_login(expires=0)
        events=[]
        home=self.home
        testcase=self
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                events.append((self.command,self.path,self.headers.get('Authorization')))
                self.send_response(200);self.end_headers();self.wfile.write(b'{"data":{}}')
            def do_POST(self):
                events.append((self.command,self.path,self.headers.get('Authorization')))
                self.rfile.read(int(self.headers.get('Content-Length','0')))
                testcase.write_login()
                self.send_response(200);self.end_headers();self.wfile.write(b'{"data":{}}')
            def log_message(self,*_):pass
        class FakeProcess:
            def __init__(self,command,**kwargs):
                testcase.assertEqual(command[1:4],['web','--host','127.0.0.1'])
                testcase.assertEqual(command[-1],'--no-open')
                testcase.assertNotIn('--dangerous-bypass-auth',command)
                testcase.assertEqual(kwargs['env']['KIMI_CODE_HOME'],str(home))
                testcase.assertNotIn('KIMI_API_KEY',kwargs['env'])
                testcase.assertNotIn('capture',kwargs)
                self.server=ThreadingHTTPServer(('127.0.0.1',int(command[5])),Handler)
                self.thread=threading.Thread(target=self.server.serve_forever,daemon=True)
                self.thread.start()
            def poll(self):return None
            def close(self):
                self.server.shutdown();self.server.server_close();self.thread.join(3)
                events.append(('closed',))
        with patch.object(broker,'NativeProcess',FakeProcess),\
             patch.object(broker.local_settings,'data_dir',return_value=self.home/'work'),\
             patch.dict(os.environ,{'KIMI_API_KEY':'SYNTHETIC-IGNORED'}):
            broker.refresh(Path('C:/Synthetic/kimi.exe'),self.home)
        self.assertEqual(events,[('GET','/api/v1/meta','Bearer SYNTHETIC-LOOPBACK'),
            ('POST','/api/v1/providers:refresh_oauth','Bearer SYNTHETIC-LOOPBACK'),('closed',)])
        self.assertTrue(broker.fresh(broker.credential(self.home)))

    def test_redirect_is_rejected_before_sending_authorization_to_target(self):
        hits=[]
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append(self.path)
                self.send_response(302)
                self.send_header('Location','http://127.0.0.1:'+str(self.server.server_port)+'/target')
                self.end_headers()
            def log_message(self,*_):pass
        service=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        thread=threading.Thread(target=service.serve_forever,daemon=True);thread.start()
        try:
            opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),broker.NoRedirect())
            request=urllib.request.Request('http://127.0.0.1:'+str(service.server_port)+'/source',
                headers={'Authorization':'Bearer SYNTHETIC-LOOPBACK'})
            with self.assertRaises(urllib.error.HTTPError) as error:
                opener.open(request,timeout=2)
            error.exception.close()
        finally:
            service.shutdown();service.server_close();thread.join(3)
        self.assertEqual(hits,['/source'])


@unittest.skipUnless(os.name=='nt','real Windows Job lifecycle')
class NativeProcessTests(unittest.TestCase):
    def setUp(self):
        work=ROOT/'work/native-cli-migration-20261017'
        work.mkdir(parents=True,exist_ok=True)
        self.temporary=tempfile.TemporaryDirectory(prefix='process-synthetic-',dir=work)
        self.addCleanup(self.temporary.cleanup)
        self.directory=Path(self.temporary.name)

    def command(self,mode):
        return [sys.executable,__file__,'--helper',mode,str(self.directory)]

    def tree_pids(self):
        deadline=time.monotonic()+10
        while time.monotonic()<deadline:
            files=[self.directory/(mode+'.pid') for mode in ('tree','branch','leaf')]
            if all(path.exists() for path in files):
                return [int(path.read_text(encoding='ascii')) for path in files]
            time.sleep(.03)
        self.fail('synthetic process tree did not start')

    def assert_stopped(self,pids):
        import ctypes
        from ctypes import wintypes
        api=ctypes.WinDLL('kernel32',use_last_error=True)
        api.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
        api.OpenProcess.restype=wintypes.HANDLE
        api.WaitForSingleObject.argtypes=[wintypes.HANDLE,wintypes.DWORD]
        api.CloseHandle.argtypes=[wintypes.HANDLE]
        for pid in pids:
            handle=api.OpenProcess(0x100000,False,pid)
            if handle:
                try:self.assertEqual(api.WaitForSingleObject(handle,5000),0,'surviving synthetic pid '+str(pid))
                finally:api.CloseHandle(handle)

    def test_private_output_is_bounded_stderr_is_discarded(self):
        result=broker.run_native([sys.executable,'-c',
            'import sys;print("SYNTHETIC-OUTPUT");sys.stderr.write("SYNTHETIC-SECRET-ERROR");print("x"*10000)'],timeout=5,limit=64)
        self.assertEqual(result.returncode,0)
        self.assertEqual(len(result.stdout),65)
        self.assertTrue(result.stdout.startswith(b'SYNTHETIC-OUTPUT'))
        self.assertNotIn(b'SECRET',result.stdout)

    def test_job_configuration_failure_never_starts_child(self):
        api=MagicMock()
        api.CreateJobObjectW.return_value=123
        api.SetInformationJobObject.return_value=False
        with patch('ctypes.WinDLL',return_value=api):
            with self.assertRaises(OSError):
                broker.NativeProcess([sys.executable,'-c','raise SystemExit(0)'])
        api.CreateProcessW.assert_not_called()
        api.CloseHandle.assert_called_once_with(123)

    def test_close_kills_created_child_grandchild_and_leaf_only(self):
        sentinel=subprocess.Popen([sys.executable,'-c','import time;time.sleep(120)'],
            creationflags=subprocess.CREATE_NO_WINDOW)
        self.addCleanup(sentinel.wait)
        self.addCleanup(sentinel.kill)
        with broker.NativeProcess(self.command('tree')) as process:
            pids=self.tree_pids()
            self.assertIsNone(process.poll())
        self.assert_stopped(pids)
        self.assertIsNone(sentinel.poll())

    def test_parent_force_kill_closes_job_and_kills_all_descendants(self):
        owner=subprocess.Popen(self.command('owner'),stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
        def cleanup():
            if owner.poll() is None:
                subprocess.run(['taskkill.exe','/PID',str(owner.pid),'/T','/F'],
                    stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10)
            owner.wait(timeout=10)
        self.addCleanup(cleanup)
        pids=self.tree_pids()
        owner.kill();owner.wait(timeout=5)
        self.assert_stopped(pids)

    def test_timeout_cleans_child_tree_and_does_not_wait_for_inherited_pipe(self):
        # Establish the fixture before measuring timeout cleanup. Three Python
        # startups can exceed two seconds on Windows even when Job cleanup is
        # correct; the production wait still receives the original 2s limit.
        original=broker.NativeProcess
        ready={}
        def ready_process(*args,**kwargs):
            process=original(*args,**kwargs)
            try:
                ready['pids']=self.tree_pids()
                ready['started']=time.monotonic()
                return process
            except BaseException:
                process.close()
                raise
        with patch.object(broker,'NativeProcess',side_effect=ready_process):
            with self.assertRaises(subprocess.TimeoutExpired):
                broker.run_native(self.command('tree'),timeout=2)
        pids=ready['pids']
        self.assertEqual(len(pids),3)
        self.assert_stopped(pids)
        self.assertLess(time.monotonic()-ready['started'],10)

    def test_normal_exit_cleans_background_child_holding_output_pipe(self):
        started=time.monotonic()
        result=broker.run_native(self.command('exit-tree'),timeout=10)
        self.assertEqual(result.returncode,0)
        self.assert_stopped(self.tree_pids())
        self.assertLess(time.monotonic()-started,8)


if __name__=='__main__':
    if len(sys.argv)==4 and sys.argv[1]=='--helper':
        synthetic_child(sys.argv[2],sys.argv[3])
    else:
        unittest.main()
