"""Bilibili discovery and dispatch use the shared toolbox, without live requests."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401
import local_settings  # noqa: E402
import mw_toolbox  # noqa: E402
import plugin_bilibili  # noqa: E402
import work_plugins  # noqa: E402
from native_tools import NativeTools, ToolError  # noqa: E402


TOOLS = {
    'bilibili_search', 'bilibili_video_info', 'bilibili_subtitles', 'bilibili_comments',
    'bilibili_user_info', 'bilibili_user_videos', 'bilibili_popular', 'bilibili_status',
    'bilibili_media', 'bilibili_transcribe',
}


class BilibiliIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-bilibili-integration-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.data = self.root / 'data'
        self.workspace = self.root / 'project'
        self.workspace.mkdir()
        self.enterContext(patch.object(local_settings, 'tool_services_dir',
                                       return_value=self.root / 'services'))
        self.invoke = self.enterContext(patch.object(plugin_bilibili, 'call',
            side_effect=AssertionError('Unexpected external tool request')))

    def native(self, mode='full'):
        native = NativeTools({'data_dir': str(self.data), 'workspace': str(self.workspace),
            'mode': mode, 'run_id': 'bilibili-fixture', 'project_id': '', 'provider': 'fixture',
            'model': 'fixture', 'messages': []}, toolbox_only=True)
        self.addCleanup(native.close)
        return native

    def test_search_describe_and_task_route_keep_wire_schemas_unchanged(self):
        native = self.native()
        before = copy.deepcopy(native.schemas)
        self.assertFalse(TOOLS & {item['name'] for item in before})
        for query in ('B站', 'bilibili', '哔哩哔哩', '字幕', 'UP主'):
            result = native.call('toolbox', {'action': 'search', 'query': query})
            self.assertTrue(any(row['pack'] == 'bilibili' for row in result['matches']), query)
        pack = native.call('toolbox', {'action': 'describe', 'pack': 'bilibili'})
        self.assertEqual({item['name'] for item in pack['tools']}, TOOLS)
        self.assertIn('未登录', pack['guide'])
        self.assertIn('非可信', pack['guide'])
        for name in TOOLS:
            tool = native.call('toolbox', {'action': 'describe', 'tool': name})
            self.assertEqual(tool['pack'], 'bilibili')
            self.assertEqual(tool['parameters']['type'], 'object')
            self.assertEqual(tool['call']['tool'], 'toolbox_call')
        self.assertIn('B站/字幕/UP主→bilibili', native.toolbox.directory())
        self.assertEqual(native.schemas, before)
        self.invoke.assert_not_called()

    def test_network_diagnostic_does_not_make_requests_or_claim_online_success(self):
        native = self.native()
        result = native.call('toolbox', {'action': 'doctor', 'pack': 'bilibili'})
        diagnostic, = result['packs']
        self.assertTrue(diagnostic['needs_network'])
        self.assertTrue(diagnostic['local_ready'])
        self.assertFalse(diagnostic['online_verified'])
        self.invoke.assert_not_called()

    def test_shared_dispatch_validates_before_call_and_rechecks_disable(self):
        native = self.native()
        self.invoke.side_effect = None
        self.invoke.return_value = {'configured': False, 'status': '未登录'}
        reply = native.call('toolbox_call', {'tool': 'bilibili_status', 'arguments': {}})
        self.assertEqual(reply['result']['status'], '未登录')
        self.invoke.assert_called_once_with(native, 'bilibili_status', {})
        with self.assertRaises(ToolError) as invalid:
            native.call('toolbox_call', {'tool': 'bilibili_status', 'arguments': {'cookie': 'fixture'}})
        self.assertEqual(invalid.exception.code, 'arguments')
        self.assertEqual(self.invoke.call_count, 1)
        work_plugins.set_enabled(self.data, 'bilibili', False)
        with self.assertRaises(ToolError) as disabled:
            native.call('toolbox_call', {'tool': 'bilibili_status', 'arguments': {}})
        self.assertEqual(disabled.exception.code, 'plugin_disabled')
        self.assertEqual(self.invoke.call_count, 1)
        later = self.native()
        self.assertNotIn('bilibili_status', later.toolbox.entries)
        diagnostic = later.call('toolbox', {'action': 'doctor', 'pack': 'bilibili'})['packs'][0]
        self.assertFalse(diagnostic['enabled'])
        self.assertNotIn('B站/字幕/UP主', later.toolbox.directory())

    def test_network_pack_cannot_be_called_in_read_mode(self):
        native = self.native('read')
        self.assertFalse(TOOLS & native.callable_names())
        with self.assertRaises(ToolError) as denied:
            native.call('toolbox_call', {'tool': 'bilibili_status', 'arguments': {}})
        self.assertEqual(denied.exception.code, 'toolbox_unknown')
        self.invoke.assert_not_called()

    def cli(self, *arguments):
        env = dict(os.environ, MW_DATA_DIR=str(self.data), PYTHONDONTWRITEBYTECODE='1')
        env.pop(mw_toolbox.ENV, None)
        result = subprocess.run([sys.executable, '-B', '-X', 'utf8', str(ROOT / 'mw.py'),
            'tool', *arguments, '--json', '--no-start'], cwd=self.workspace,
            env=env, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', 'replace') +
                         result.stdout.decode('utf-8', 'replace'))
        return json.loads(result.stdout.decode('utf-8'))

    def test_standalone_cli_discovers_shared_tools_without_a_server(self):
        search = self.cli('search', 'B站')
        self.assertTrue(any(row['pack'] == 'bilibili' for row in search['matches']))
        pack = self.cli('list', 'bilibili')
        self.assertEqual({item['name'] for item in pack['tools']}, TOOLS)
        detail = self.cli('describe', 'bilibili_subtitles')
        self.assertIn('bilibili_subtitles', detail['call']['argv'])
        diagnostic, = self.cli('doctor', 'bilibili')['packs']
        self.assertTrue(diagnostic['needs_network'])
        self.assertFalse(diagnostic['online_verified'])
        self.assertFalse((self.data / 'workbench.sqlite3').exists())
        self.assertFalse((self.data / 'session.json').exists())


if __name__ == '__main__':
    unittest.main()
