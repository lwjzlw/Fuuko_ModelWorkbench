import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import mw_toolbox
import mw_wechat_mcp as mcp
from native_tools import ToolError


class WeChatMcpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.server = mcp.Server(data_dir=self.root/'data', workspace=str(self.root))
        env = patch.dict(os.environ, {mw_toolbox.ENV: mw_toolbox.context_value({
            'workspace': str(self.root), 'data_dir': str(self.root/'data'), 'mode': 'full'})})
        env.start(); self.addCleanup(env.stop)
        self.send('initialize', {'protocolVersion': mcp.PROTOCOL})

    def send(self, method, params=None):
        return self.server.handle({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params or {}})

    def test_real_tool_listing_uses_shared_schema_and_inherited_permissions(self):
        result = self.send('tools/list')['result']
        self.assertEqual({t['name'] for t in result['tools']}, set(mcp.TOOLS))
        export = next(t for t in result['tools'] if t['name'] == 'wechat_export')
        self.assertEqual(export['inputSchema']['required'], ['chat'])
        context = json.loads(os.environ[mw_toolbox.ENV]); context['mode'] = 'read'
        with patch.dict(os.environ, {mw_toolbox.ENV: json.dumps(context)}):
            self.assertEqual(self.send('tools/list')['result']['tools'], [])
            denied = self.send('tools/call', {'name':'wechat_export', 'arguments':{'chat':'synthetic'}})
            self.assertTrue(denied['result']['isError'])
            self.server.mode = 'full'
            denied = self.send('tools/call', {'name':'wechat_status'})
            self.assertTrue(denied['result']['isError'])

    def test_other_tools_and_invalid_schema_cannot_reach_execution(self):
        with patch.object(self.server, 'execute') as execute:
            for params in ({'name':'run_command', 'arguments':{}}, {'name':'wechat_status', 'arguments':[]}):
                self.assertIn('error', self.send('tools/call', params))
            execute.assert_not_called()
        invalid = self.send('tools/call', {'name':'wechat_export', 'arguments':{}})
        self.assertTrue(invalid['result']['isError'])

    def test_client_cannot_redirect_bound_workspace(self):
        self.server.workspace = str(self.root/'another-project')
        denied = self.send('tools/call', {'name':'wechat_status'})
        self.assertTrue(denied['result']['isError'])
        self.assertIn('绑定', denied['result']['content'][0]['text'])

    def test_error_code_is_preserved_for_model_recovery(self):
        with patch.object(self.server, 'execute', side_effect=ToolError('wechat_history_desktop','isolated desktop')):
            result = self.send('tools/call', {'name':'wechat_export', 'arguments':{'chat':'synthetic'}})['result']
        self.assertTrue(result['isError'])
        self.assertEqual(json.loads(result['content'][0]['text'])['code'], 'wechat_history_desktop')

    def test_stdio_framing_notifications_parse_errors_and_bounds(self):
        data = b'{bad}\n' + json.dumps({'jsonrpc':'2.0','method':'notifications/initialized'}).encode() + b'\n'
        data += json.dumps({'jsonrpc':'2.0','id':5,'method':'ping'}).encode() + b'\n'
        out = io.BytesIO()
        self.assertEqual(mcp.serve(self.server, io.BytesIO(data), out), 0)
        replies = [json.loads(row) for row in out.getvalue().splitlines()]
        self.assertEqual(len(replies), 2)
        self.assertEqual(replies[0]['error']['code'], -32700)
        self.assertEqual(replies[1], {'jsonrpc':'2.0','id':5,'result':{}})
        self.assertEqual(mcp.serve(self.server, io.BytesIO(b'x'*(mcp.MAX_LINE+1)), io.BytesIO()), 1)

    def test_real_stdio_process_initializes_and_exits_on_closed_input(self):
        request = {'jsonrpc':'2.0','id':'init','method':'initialize','params':{'protocolVersion':mcp.PROTOCOL}}
        p = subprocess.run([sys.executable,'-X','utf8','-B',str(Path(mcp.__file__))],
            input=json.dumps(request)+'\n',encoding='utf-8',capture_output=True,timeout=15)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)['result']['protocolVersion'], mcp.PROTOCOL)


if __name__ == '__main__':
    unittest.main()
