"""Verify shared discovery, skill handoff and CLI without rendering or model calls."""
import hashlib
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
import mw_paths  # noqa: F401,E402
import local_settings
import mw_toolbox
import plugin_web_video
from native_tools import NativeTools, ToolError

TOOLS = {'hyperframes_status', 'hyperframes_check', 'hyperframes_snapshot', 'hyperframes_render'}


class WebVideoIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-web-video-integration-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = self.root/'project'; self.workspace.mkdir()
        self.data = self.root/'data'
        self.enterContext(patch.object(local_settings, 'tool_services_dir', return_value=self.root/'services'))

    def native(self):
        native = NativeTools({'mode':'full', 'workspace':str(self.workspace), 'data_dir':str(self.data),
            'project_id':'', 'run_id':'fixture-video', 'provider':'fixture', 'model':'fixture', 'messages':[]}, toolbox_only=True)
        self.addCleanup(native.close)
        return native

    def test_discovery_and_reference_handoff_do_not_change_resident_surface(self):
        native = self.native(); before = native.schemas
        skill_id = 'builtin:web-video-creation'
        for query in ('网页视频', 'HyperFrames', '视频制作', 'Claude 动效'):
            result = native.call('toolbox', {'action':'search', 'query':query})
            self.assertIn('web_video', {x['pack'] for x in result['matches']}, query)
            self.assertIn(skill_id, {x['skill'] for x in result['skills']}, query)
        spec = native.call('toolbox', {'action':'describe', 'pack':'web_video'})
        self.assertEqual({s['name'] for s in spec['tools']}, TOOLS)
        for path in [ROOT/'skills/web-video-creation/SKILL.md', *(ROOT/'skills/web-video-creation/references').glob('*.md')]:
            args = {'id':skill_id}
            if path.name != 'SKILL.md': args['reference'] = 'references/'+path.name
            result = native.call('toolbox_call', {'tool':'skill_read', 'arguments':args})['result']
            self.assertEqual(result['content'], path.read_text(encoding='utf-8'))
            self.assertEqual(result['sha256'], hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertFalse(result['truncated'])
        self.assertIn('web-video-creation', native.toolbox.directory())
        self.assertEqual(native.schemas, before)
        self.assertFalse(TOOLS & {s['name'] for s in before})

    def test_dispatch_validates_before_execution(self):
        native = self.native()
        with patch.object(plugin_web_video, 'call', return_value={'ready':False}) as invoke:
            reply = native.call('toolbox_call', {'tool':'hyperframes_status', 'arguments':{}})
            self.assertFalse(reply['result']['ready'])
            invoke.assert_called_once_with(native, 'hyperframes_status', {})
            with self.assertRaises(ToolError):
                native.call('toolbox_call', {'tool':'hyperframes_status', 'arguments':{'api_key':'synthetic'}})
            self.assertEqual(invoke.call_count, 1)

    def test_standalone_cli_discovers_without_backend_or_database(self):
        env = dict(os.environ, MW_DATA_DIR=str(self.data), PYTHONDONTWRITEBYTECODE='1')
        env.pop(mw_toolbox.ENV, None)
        result = subprocess.run([sys.executable, '-B', '-X', 'utf8', str(ROOT/'mw.py'),
            'tool', 'search', '网页视频', '--json', '--no-start'], cwd=self.workspace, env=env,
            capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', 'replace'))
        value = json.loads(result.stdout)
        self.assertIn('web_video', {x['pack'] for x in value['matches']})
        self.assertIn('builtin:web-video-creation', {x['skill'] for x in value['skills']})
        self.assertFalse((self.data/'workbench.sqlite3').exists())
        self.assertFalse((self.data/'session.json').exists())


if __name__ == '__main__':
    unittest.main()
