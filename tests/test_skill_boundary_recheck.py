"""Independent security regressions from the integration review."""
from pathlib import Path
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import local_settings
import skill_library
import work_plugins
from native_tools import NativeTools, ToolError
from store import Store


class SkillBoundaryRecheck(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='skill-independent-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root/'project'
        self.project.mkdir()
        self.data = self.root/'data'
        self.enterContext(patch.object(local_settings, 'tool_services_dir', return_value=self.root/'services'))
        store = Store(self.data)
        project_id = store.add_project('Independent synthetic boundary', self.project)['id']
        self.native = NativeTools({'mode': 'full', 'workspace': str(self.project), 'data_dir': str(self.data),
            'run_id': 'independent-skills', 'project_id': project_id, 'provider': 'fixture', 'model': 'model', 'messages': []})
        self.addCleanup(self.native.close)

    def call(self, name, **arguments):
        return self.native.call('toolbox_call', {'tool': name, 'arguments': arguments})['result']

    def write_skill(self, folder, text):
        folder.mkdir(parents=True)
        (folder/'SKILL.md').write_text(text, encoding='utf-8')

    @unittest.skipUnless(os.name == 'nt', 'Windows junction regression')
    def test_project_ancestor_changed_to_junction_after_discovery_blocks_read(self):
        import _winapi
        folder = self.project/'.workbench/skills/demo'
        self.write_skill(folder, 'Original public skill')
        rows = self.call('skill_list')['skills']
        old = next(row for row in rows if row['id'] == 'project:demo')
        private = self.root/'synthetic-home/.codex'
        self.write_skill(private/'skills/demo', 'PRIVATE_MARKER_MUST_NOT_BE_READ')
        source = self.project/'.workbench'
        target = self.root/'preserved-original-workbench'
        assert source.resolve().is_relative_to(self.root.resolve())
        assert target.resolve().is_relative_to(self.root.resolve())
        source.rename(target)
        _winapi.CreateJunction(str(private), str(source))
        with patch.object(skill_library.SkillLibrary, '_read', side_effect=AssertionError('private content touched')):
            with self.assertRaises(ToolError) as caught:
                self.call('skill_read', id='project:demo', expected_sha256=old['sha256'])
        self.assertEqual(caught.exception.code, 'skill_link')

    @unittest.skipUnless(os.name == 'nt', 'Windows junction regression')
    def test_host_ancestor_junction_is_not_listed_or_read(self):
        import _winapi
        private = self.root/'fake-home/.codex'
        self.write_skill(private/'skills/private', 'SYNTHETIC_PRIVATE_MARKER')
        alias = self.root/'innocent'
        _winapi.CreateJunction(str(private), str(alias))
        (self.data/'skill_roots.json').write_text(json.dumps({'version': 1, 'roots': [
            {'id': 'alias', 'path': str(alias/'skills')}]}), encoding='utf-8')
        result = self.call('skill_list')
        self.assertNotIn('host:alias:private', {row['id'] for row in result['skills']})
        self.assertNotIn('SYNTHETIC_PRIVATE_MARKER', json.dumps(result))
        with self.assertRaises(ToolError):
            self.call('skill_read', id='host:alias:private')

    def test_existing_toolbox_cannot_read_sources_after_switch_off(self):
        self.write_skill(self.project/'.workbench/skills/demo', 'UniqueBoundaryMarker')
        result = self.native.call('toolbox', {'action': 'search', 'query': 'UniqueBoundaryMarker'})
        self.assertTrue(result['skills'])
        wire_before = json.dumps(self.native.schemas, sort_keys=True)
        work_plugins.set_enabled(self.data, 'skills', False)
        with patch.object(skill_library.SkillLibrary, 'discover', side_effect=AssertionError('disabled source touched')):
            result = self.native.call('toolbox', {'action': 'search', 'query': 'UniqueBoundaryMarker'})
        self.assertNotIn('skills', result)
        self.assertEqual(json.dumps(self.native.schemas, sort_keys=True), wire_before)
        with self.assertRaises(ToolError) as caught:
            self.call('skill_read', id='project:demo')
        self.assertEqual(caught.exception.code, 'plugin_disabled')


if __name__ == '__main__':
    unittest.main()
