"""Host-created copies expose execution semantics in the actual worker request."""
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import native_tools
from native_tools import NativeTools, ToolError
import server
from store import Store
import worker

MARKER = '当前执行工作区（宿主已建立并绑定的开发副本）'


class DevelopmentWorkspacePromptTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='cwd-contract-', dir=os.environ.get('MW_CWD_REVIEW_TMP'))
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.project = self.root / 'project'
        self.project.mkdir()
        (self.project / 'marker.txt').write_text('ORIGINAL', encoding='utf-8')
        self.data = self.root / 'data'
        p = Store(self.data).add_project('fixture', str(self.project))
        self.parent_text = 'Compare the original ' + str(self.project) + ' and repair marker.txt in the active workspace.'
        self.request = worker.checked_request(dict(provider='fixture', model='fixture', workspace=str(self.project),
            data_dir=str(self.data), project_id=p['id'], run_id='cwd-contract', mode='full',
            delegation_depth=1, system='这是有范围的子任务。', messages=[{'role': 'user', 'content': self.parent_text}]))
        host = SimpleNamespace(data_dir=self.data, emit=lambda *args, **kwargs: None)
        run = {'id': self.request['run_id'], 'dev_copy_plan': {'source': str(self.project),
            'origins': [str(self.project)], 'shared_root': str(self.project), 'target': str(self.project),
            'reason': 'delegation', 'scope': ['marker.txt']}}
        server.Workbench._open_dev_copy(host, run, self.request)
        self.copy = Path(self.request['workspace'])

    def capture_worker(self, request=None):
        captured = {}
        class Session:
            def __init__(self, **kwargs): captured.update(kwargs)
            def step(self, **kwargs): return {'text': 'synthetic done', 'calls': []}
        with patch.object(worker, 'global_rules', return_value=''), contextlib.redirect_stdout(io.StringIO()):
            worker.run(request or self.request, session_factory=Session)
        return captured

    def tools(self, request=None):
        tools = NativeTools(request or self.request)
        self.addCleanup(tools.close)
        return tools

    def test_workspace_contract_is_in_system_and_cache_prefix_not_only_reference_note(self):
        sent = self.capture_worker({**self.request, 'turn_context': ''})
        self.assertIn(MARKER, sent['system'])
        self.assertIn(MARKER, sent['cache_prefix'])
        self.assertIn(str(self.copy), sent['system'])
        self.assertIn('父任务材料中的原项目路径不改变当前工作区', sent['system'])
        self.assertNotIn(worker.TURN_NOTE_OPEN, sent['system'])
        self.assertTrue(sent['messages'][-1]['content'].endswith(self.parent_text))
        self.assertIn(str(self.project), sent['messages'][-1]['content'])

    def test_wire_command_schema_describes_the_copy_and_script_boundary(self):
        sent = self.capture_worker()
        schema = next(row for row in sent['tools'] if row['name'] == 'run_command')
        self.assertIn(MARKER, schema['description'])
        self.assertIn('script', schema['description'])
        self.assertIn(json.dumps(str(self.copy), ensure_ascii=False), schema['description'])
        self.assertIn('原目录的测试结果不能证明副本修改通过', schema['description'])
        self.assertIn('当前开发副本', schema['parameters']['properties']['cwd']['description'])

    def test_normal_full_schemas_permissions_and_global_definitions_stay_unchanged(self):
        before = copy.deepcopy(native_tools.SCHEMAS)
        child = self.tools()
        normal_request = {k: v for k, v in self.request.items() if k not in ('dev_copy', 'turn_context')}
        normal_request['workspace'] = str(self.project)
        normal_request['run_id'] = 'normal-contract'
        normal = self.tools(normal_request)
        self.assertEqual(child._allowed_names(), normal._allowed_names())
        self.assertTrue({'read_file', 'write_file', 'edit_file', 'run_command', 'command_session', 'fetch_url'} <= child._allowed_names())
        child.schemas
        self.assertEqual(native_tools.SCHEMAS, before)
        resident = normal._allowed_names() - set(native_tools.EXTENSION_TOOLS)
        expected = [row for row in before if row['name'] in resident]
        self.assertEqual(normal.schemas, expected)
        for tools in (normal, child):
            # run_command is resident, never an on-demand toolbox entry.
            with self.assertRaises(ToolError):
                tools.toolbox.describe_tool('run_command')
        self.assertNotIn(MARKER, self.capture_worker(normal_request)['system'])

    def test_invalid_copy_metadata_is_rejected_before_session(self):
        bad = {**self.request, 'dev_copy': {**self.request['dev_copy'], 'copy': str(self.project)}}
        with self.assertRaises(ToolError):
            self.capture_worker(bad)

    @unittest.skipUnless(os.name == 'nt', 'actual PowerShell synthetic fixture')
    def test_shell_default_copy_original_read_and_other_cwd_remain_supported(self):
        tools = self.tools()
        tools.write_file('marker.txt', 'CANDIDATE')
        result = tools.run_command("Get-Content -LiteralPath 'marker.txt' -Raw", timeout=15)
        self.assertEqual(result['exit_code'], 0, result)
        self.assertEqual(result['stdout'].strip(), 'CANDIDATE')
        quoted = "'" + str(self.project / 'marker.txt').replace("'", "''") + "'"
        result = tools.run_command('Get-Content -LiteralPath ' + quoted + ' -Raw', timeout=15)
        self.assertEqual(result['exit_code'], 0, result)
        self.assertEqual(result['stdout'].strip(), 'ORIGINAL')
        outside = self.root / 'other-authorized-directory'
        outside.mkdir()
        (outside / 'marker.txt').write_text('OTHER', encoding='utf-8')
        result = tools.run_command("Get-Content -LiteralPath 'marker.txt' -Raw", cwd=str(outside), timeout=15)
        self.assertEqual(result['exit_code'], 0, result)
        self.assertEqual(result['stdout'].strip(), 'OTHER')
        self.assertEqual((self.project / 'marker.txt').read_text(encoding='utf-8'), 'ORIGINAL')


if __name__ == '__main__':
    unittest.main()
