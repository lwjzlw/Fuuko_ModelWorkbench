"""Real loopback broker contract; installers and model calls are substituted."""
import contextlib
import io
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch,MagicMock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import server
from native_tools import NativeTools,ToolError
import worker


class ExtensionIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.app=server.Workbench(self.root/'data');self.project=self.app.store.add_project('Fixture',str(self.root))
        self.httpd=ThreadingHTTPServer(('127.0.0.1',0),server.Handler);self.httpd.app=self.app;self.app.httpd=self.httpd
        self.thread=threading.Thread(target=self.httpd.serve_forever,daemon=True);self.thread.start()
        self.request={'data_dir':str(self.app.data_dir),'project_id':self.project['id'],'provider':'fixture','model':'fixture-model',
            'workspace':str(self.root),'run_id':'fixture-run','mode':'full','messages':[{'role':'user','content':'synthetic'}],
            'plugin_broker':{'port':self.httpd.server_port,'token':self.app.token}}
        self.tools=NativeTools(self.request)

    def tearDown(self):
        self.tools.close();self.app.shutdown();self.httpd.shutdown();self.httpd.server_close();self.thread.join();self.tmp.cleanup()

    def test_broker_install_owned_by_server_and_token_not_returned(self):
        with patch('mcp_plugins.install',return_value={'job_id':'1'*32,'status':'queued'}) as install:
            result=self.tools.call('plugin_install',{'id':'sequential-thinking'})
        install.assert_called_once_with(self.app.data_dir,'sequential-thinking')
        self.assertEqual(result['job']['status'],'queued');self.assertNotIn(self.app.token,json.dumps(result))
        with self.assertRaises(ToolError):
            NativeTools({**self.request,'plugin_broker':{'port':self.httpd.server_port,'token':'x'*43}}).call('plugin_install',{'id':'sequential-thinking'})

    def test_modes_do_not_expose_extensions_and_nested_arg_types_checked(self):
        for mode in ('chat','read'):
            tools=NativeTools({**self.request,'mode':mode})
            self.assertFalse(any(s['name'].startswith('plugin_') for s in tools.schemas))
            with self.assertRaises(ToolError):tools.call('plugin_install',{'id':'sequential-thinking'})
        with self.assertRaises(ToolError):self.tools.call('plugin_call',{'plugin_id':'playwright','tool':'x','arguments':'wrong'})
        with self.assertRaises(ToolError):self.tools.call('plugin_enable',{'id':'playwright','enabled':'true'})

    def test_runtime_closed_on_worker_error(self):
        fake=MagicMock();fake.workspace=self.root;fake.project_instructions.return_value='';fake.schemas=[]
        def fail(**kwargs):raise RuntimeError('synthetic model failure')
        request=worker.checked_request({**self.request,'system':''})
        with contextlib.redirect_stdout(io.StringIO()),self.assertRaises(RuntimeError):
            worker.run(request,tools_factory=lambda *a,**k:fake,session_factory=fail)
        fake.close.assert_called_once()

if __name__=='__main__':unittest.main()
