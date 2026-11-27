"""Exercise the model-facing tools end-to-end, without touching host REAPER or user projects."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import local_settings
from native_tools import NativeTools, ToolError
from store import Store
import work_plugins


class CompositionToolboxTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='mw-composition-')
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.data, self.project = root / 'data', root / 'project'
        self.project.mkdir()
        services = patch.object(local_settings, 'tool_services_dir', return_value=root / 'services')
        services.start()
        self.addCleanup(services.stop)
        self.record = Store(self.data).add_project('Composition test', self.project)

    def native(self, mode):
        current = NativeTools({'mode': mode, 'workspace': str(self.project), 'data_dir': str(self.data),
                               'run_id': 'composition-test', 'project_id': self.record['id'],
                               'provider': 'fixture', 'model': 'fixture', 'messages': []})
        self.addCleanup(current.close)
        return current

    def call(self, native, name, **arguments):
        return native.call('toolbox_call', {'tool': name, 'arguments': arguments})['result']

    def test_discovery_to_editable_midi_and_non_overwrite(self):
        mw = self.native('full')
        result = mw.call('toolbox', {'action': 'search', 'query': '作曲'})
        self.assertIn('music_score_build', {r['tool'] for r in result['matches']})
        self.assertIn('builtin:reaper-composition', {r['skill'] for r in result['skills']})
        score = self.call(mw, 'music_score_example')
        self.call(mw, 'music_score_validate', score=score)
        self.call(mw, 'music_score_build', score=score, out_dir='exports', reaper=False)
        out = self.project / 'exports'
        self.assertEqual(json.loads((out / 'score.json').read_text(encoding='utf-8')), score)
        midi = (out / 'song.mid').read_bytes()
        self.assertTrue(midi.startswith(b'MThd'))
        self.assertFalse((out / 'song.rpp').exists())
        with self.assertRaises(ToolError):
            self.call(mw, 'music_score_build', score=score, out_dir='exports', reaper=False)
        self.assertEqual((out / 'song.mid').read_bytes(), midi)

    def test_review_shaped_phrase_in_read_mode(self):
        mw = self.native('read')
        search = mw.call('toolbox', {'action': 'search', 'query': '审听'})
        self.assertIn('music_score_review', {row['tool'] for row in search['matches']})
        score = self.call(mw, 'music_score_example', expressive=True)
        report = self.call(mw, 'music_score_review', score=score, start_section=2, limit=1)
        self.assertEqual(report['sections'][0]['bars'], [5, 8])
        self.assertEqual(report['boundaries'][0]['parts']['flute']['rest_before_qn'], .5)

    def test_read_mode_instruments_uses_only_the_verified_template_profile(self):
        reader = self.native('read')
        search = reader.call('toolbox', {'action':'search', 'query':'模板音色'})
        self.assertEqual(search['matches'][0]['tool'], 'music_score_guide')
        path = self.project / 'private-template.rpp'
        path.write_text('unreviewed template')
        with patch('music_compose.profile', return_value={'template': str(path)}):
            result = self.call(reader, 'music_score_guide', topic='instruments')
            self.assertFalse(result['available'])
            self.assertEqual(result['tracks'], {})
            self.assertNotIn(str(path), json.dumps(result, ensure_ascii=False))
        with patch('music_compose.profile', return_value={}):
            self.assertFalse(self.call(reader, 'music_score_guide', topic='instruments')['available'])

    def test_personal_music_library_reads_current_files_and_bounds_long_entries(self):
        reader = self.native('read')
        library = self.project / 'Library'
        library.mkdir()
        (library/'INDEX.md').write_text('个人曲风索引', encoding='utf-8')
        preference = library/'偏好.md'
        preference.write_text('只适用于本次作品', encoding='utf-8')
        with patch('music_compose.profile', return_value={'library':str(library)}):
            search = reader.call('toolbox', {'action':'search', 'query':'曲风 偏好'})
            self.assertEqual(search['matches'][0]['tool'], 'music_score_guide')
            result = self.call(reader, 'music_score_guide', topic='preferences')
            self.assertTrue(result['available'])
            self.assertEqual(result['documents'][1]['text'], '只适用于本次作品')
            preference.write_text('新反馈' * 5000, encoding='utf-8')
            updated = self.call(reader, 'music_score_guide', topic='preferences')['documents'][1]
            self.assertEqual(updated['path'], str(preference))
            self.assertEqual(len(updated['text']), 12000)
            self.assertTrue(updated['truncated'])
        with patch('music_compose.profile', return_value={}):
            self.assertFalse(self.call(reader, 'music_score_guide', topic='preferences')['available'])

    def test_instrument_palette_remains_available_without_a_reviewed_template(self):
        library = self.project / 'Library'
        library.mkdir()
        palette = library / '音源.md'
        palette.write_text('模板外的独奏音源', encoding='utf-8-sig')
        bad_template = self.project / 'custom.rpp'
        bad_template.write_text('custom unreviewed template')
        reader = self.native('read')
        with patch('music_compose.profile', return_value={'library':str(library), 'template':str(bad_template)}):
            result = self.call(reader, 'music_score_guide', topic='instruments')
            self.assertFalse(result['available'])
            self.assertEqual(result['tracks'], {})
            self.assertEqual(result['palette'][0]['text'], '模板外的独奏音源')
            palette.write_text('更新库存' * 4000, encoding='utf-8')
            current = self.call(reader, 'music_score_guide', topic='instruments')['palette'][0]
            self.assertTrue(current['truncated'])
            self.assertEqual(len(current['text']), 12000)
            self.assertEqual(current['path'], str(palette))
        with patch('music_compose.profile', return_value={'library':str(library)}):
            self.assertTrue(self.call(reader, 'music_score_guide', topic='instruments')['palette'])

    def test_missing_palette_does_not_disable_reviewed_template(self):
        with patch('music_compose.profile', return_value={'template':'unused', 'library':str(self.project/'missing')}), \
                patch('music_patch_profile.describe', return_value={'tracks':{'piano':{'documented_patch':'fixture'}}}):
            result = self.call(self.native('read'), 'music_score_guide', topic='instruments')
            self.assertTrue(result['available'])
            self.assertEqual(result['palette'], [])
            self.assertIn('piano', result['tracks'])

    def test_theory_tool_is_discoverable_and_passes_requested_bars_in_read_mode(self):
        reader = self.native('read')
        search = reader.call('toolbox', {'action': 'search', 'query': 'music21'})
        self.assertIn('music_score_theory', {row['tool'] for row in search['matches']})
        score = self.call(reader, 'music_score_example')
        with patch('music_theory.analyze', return_value={'bars': []}) as analyze:
            self.assertEqual(self.call(reader, 'music_score_theory', score=score, start_bar=2, limit=1), {'bars': []})
            analyze.assert_called_once_with(score, start_bar=2, limit=1)

    def test_read_mode_cannot_inspect_host_or_export_and_switch_rechecked(self):
        reader = self.native('read')
        self.assertTrue({'music_score_example', 'music_score_validate'} <= set(reader.toolbox.entries))
        self.assertFalse({'music_score_build', 'music_reaper_doctor', 'music_score_render', 'music_audio_compare'} & set(reader.toolbox.entries))
        full = self.native('full')
        score = self.call(full, 'music_score_example')
        work_plugins.set_enabled(self.data, 'composition_write', False)
        with self.assertRaises(ToolError) as error:
            self.call(full, 'music_score_build', score=score, out_dir='disabled', reaper=False)
        self.assertEqual(error.exception.code, 'plugin_disabled')
        self.assertFalse((self.project / 'disabled').exists())

    def test_live_edit_respects_plugin_switch_project_path_and_file_rules(self):
        full = self.native('full')
        hits = full.call('toolbox', {'action':'search', 'query':'TwelveTake'})['matches']
        self.assertTrue({'music_live_inspect','music_live_edit','music_live_native'} <= {row['tool'] for row in hits})
        self.assertFalse({'music_live_inspect','music_live_edit','music_live_native'} & self.native('read').toolbox.entries.keys())
        guarded = self.project / 'advanced'
        guarded.mkdir()
        (guarded / 'AGENTS.md').write_text('Fixture project rule.', encoding='utf-8')
        arguments = {'operation':'velocity','track_index':0,'item_index':0,'revision':'a'*64,
                     'note_index':1,'velocity':70}
        with patch('music_live.edit', return_value={'changed':1}) as edit:
            for path, expected in ((guarded/'score.rpp','rules_unseen'),(self.data/'score.rpp','managed_data')):
                with self.subTest(path=path), self.assertRaises(ToolError) as exc:
                    self.call(full, 'music_live_edit', project=str(path), **arguments)
                self.assertEqual(exc.exception.code, expected)
            edit.assert_not_called()
            self.call(full, 'music_live_edit', project='cue.rpp', **arguments)
            edit.assert_called_once_with(project=str(self.project/'cue.rpp'), **arguments)
            work_plugins.set_enabled(self.data, 'composition_live', False)
            with self.assertRaises(ToolError) as exc:
                self.call(full, 'music_live_edit', project='cue.rpp', **arguments)
            self.assertEqual(exc.exception.code, 'plugin_disabled')
            self.assertEqual(edit.call_count, 1)

    def test_live_inspection_hides_a_managed_project(self):
        full = self.native('full')
        with patch('music_live.inspect', return_value={'project':str(self.data/'private.rpp'),'notes':[]}):
            with self.assertRaises(ToolError) as exc:
                self.call(full, 'music_live_inspect', track_index=0, item_index=0)
        self.assertEqual(exc.exception.code, 'managed_data')

    def test_native_schema_lookup_cannot_execute_and_write_outcomes_are_not_retried(self):
        from mcp_protocol import MCPError
        full = self.native('full')
        tool = 'save_project'
        card = {'name':tool, 'inputSchema':{'type':'object','properties':{}}}
        with patch('music_live_native._paths',return_value=(Path(sys.executable),self.project)), \
                patch('music_live_native.Client') as start:
            client = start.return_value
            client.request.return_value = {'tools':[card]}
            self.assertEqual(self.call(full,'music_live_native',tool=tool)['name'],tool)
            self.assertEqual(client.request.call_count,1)
            client.request.assert_called_with('tools/list',{})
            client.request.reset_mock()
            client.request.side_effect = [{'tools':[card]},{'structuredContent':{'ok':True,'project_path':''}},
                                          MCPError('timeout','fixture timeout')]
            with self.assertRaisesRegex(ToolError,'执行结果未确认'):
                self.call(full,'music_live_native',tool=tool,arguments={})
            self.assertEqual([call.args[1]['name'] for call in client.request.call_args_list if call.args[0]=='tools/call'],
                             ['get_project_summary',tool])
            client.request.side_effect = [{'tools':[card]},{'structuredContent':{'ok':True,'project_path':''}},
                     {'structuredContent':{'ok':False,'error':'foreign message from REAPER'}}]
            with self.assertRaisesRegex(ToolError,'请检查本机连接') as exc:
                self.call(full,'music_live_native',tool=tool,arguments={})
            self.assertNotIn('foreign message',str(exc.exception))

    def test_native_write_checks_active_project_paths_outputs_and_development_copy(self):
        full = self.native('full')
        tool = 'render_project'
        schema = {'required':['output_path'],'properties':{'output_path':{'type':'string'}}}
        card = {'name':tool,'inputSchema':schema,'annotations':{'destructiveHint':True}}
        with patch('music_live_native._paths',return_value=(Path(sys.executable),self.project)), \
                patch('music_live_native.Client') as start:
            client = start.return_value
            for project, output in ((self.data/'private.rpp', self.project/'output.wav'),
                                    (self.project/'cue.rpp', self.data/'output.wav')):
                client.request.side_effect = [{'tools':[card]},{'structuredContent':{'ok':True,'project_path':str(project)}}]
                with self.assertRaises(ToolError) as exc:
                    self.call(full,'music_live_native',tool=tool,arguments={'output_path':str(output)})
                self.assertEqual(exc.exception.code, 'managed_data')
            full.dev_copy = {'id':'copy', 'origins':[], 'shared_root':str(self.project.parent)}
            client.request.side_effect = [{'tools':[card]}]
            with self.assertRaisesRegex(ToolError,'开发副本'):
                self.call(full,'music_live_native',tool=tool,arguments={'output_path':'output.wav'})
            self.assertFalse(any(call.args[1].get('name')==tool for call in client.request.call_args_list))

    def test_protected_path_and_new_rules_before_writing(self):
        mw = self.native('full')
        score = self.call(mw, 'music_score_example')
        guarded = self.project / 'advanced'
        guarded.mkdir()
        (guarded / 'AGENTS.md').write_text('Synthetic subtree rule.', encoding='utf-8')
        for dest, code in [(self.data / 'private-export', 'managed_data'), (guarded / 'demo', 'rules_unseen')]:
            with self.subTest(dest=dest), self.assertRaises(ToolError) as error:
                self.call(mw, 'music_score_build', score=score, out_dir=str(dest), reaper=False)
            self.assertEqual(error.exception.code, code)
            self.assertFalse(dest.exists())
