"""P1 toolbox: pack tools are reachable only through the fixed entry tools.

Synthetic data only; temporary folders live in the system temp directory.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import work_plugins  # noqa: E402
import local_settings  # noqa: E402
import worker  # noqa: E402
from native_tools import NativeTools, ToolError  # noqa: E402
from store import Store  # noqa: E402

PACK_TOOLS = {'document_read', 'table_info', 'table_read', 'git_status', 'git_log', 'git_diff',
              'web_read', 'papers_search', 'paper_lookup', 'skill_list', 'skill_read',
              'dsh_catalog', 'dsh_describe', 'dsh_call', 'music_score_example', 'music_score_validate',
              'music_reaper_doctor', 'music_score_build', 'music_score_guide', 'music_score_render',
              'wechat_status', 'wechat_sessions', 'wechat_export'}
EXTENSION_TOOLS = {'plugin_catalog', 'plugin_install', 'plugin_install_status', 'plugin_enable',
                   'plugin_tools', 'plugin_call'}


class ToolboxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-toolbox-')
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.data, self.project = root / 'data', root / 'project'
        services = patch.object(local_settings, 'tool_services_dir', return_value=root / 'services')
        services.start()
        self.addCleanup(services.stop)
        self.project.mkdir()
        (self.project / 'notes.txt').write_text('TOOLBOX_SENTINEL', encoding='utf-8')
        self.store = Store(self.data)
        self.registered = self.store.add_project('Synthetic toolbox', self.project)
        which = patch.object(work_plugins.shutil, 'which', return_value='git')
        which.start()
        self.addCleanup(which.stop)

    def tools(self, mode='full'):
        native = NativeTools({'mode': mode, 'workspace': str(self.project), 'data_dir': str(self.data),
                              'run_id': 'toolbox-test', 'project_id': self.registered['id'],
                              'provider': 'fixture', 'model': 'model', 'messages': []})
        self.addCleanup(native.close)
        return native

    def test_pack_and_extension_tools_are_not_resident(self):
        for mode in ('read', 'full'):
            names = {row['name'] for row in self.tools(mode).schemas}
            self.assertTrue({'toolbox', 'toolbox_call'} <= names, mode)
            self.assertFalse(names & (PACK_TOOLS | EXTENSION_TOOLS), mode)
        chat = {row['name'] for row in self.tools('chat').schemas}
        self.assertFalse(chat & {'toolbox', 'toolbox_call'})

    def test_modes_limit_what_the_toolbox_offers(self):
        read = self.tools('read').toolbox
        # page_screenshot / vision tools depend on a local browser and an image-capable model.
        vision = {'page_screenshot', 'view_image', 'video_frames', 'audio_view', 'media_info', 'screen_capture'}
        self.assertEqual(set(read.entries) - vision, {'document_read', 'table_info', 'table_read', 'git_status', 'git_log', 'git_diff',
                                             'skill_list', 'skill_read', 'office_inspect', 'music_score_example', 'music_score_guide', 'music_score_validate', 'music_score_review', 'music_score_theory'})
        full = self.tools('full').toolbox
        self.assertTrue(PACK_TOOLS | EXTENSION_TOOLS | {'office_create', 'office_edit'} <= set(full.entries))
        with self.assertRaises(ToolError) as caught:
            self.tools('read').call('toolbox_call', {'tool': 'web_read', 'arguments': {'url': 'https://example.org'}})
        self.assertEqual(caught.exception.code, 'toolbox_unknown')

    def test_search_describe_call_round_trip(self):
        native = self.tools('full')
        hits = native.call('toolbox', {'action': 'search', 'query': 'pdf 文档'})['matches']
        self.assertEqual(hits[0]['tool'], 'document_read')
        described = native.call('toolbox', {'action': 'describe', 'tool': 'document_read'})
        self.assertEqual(described['parameters']['type'], 'object')
        self.assertTrue(described['guide'])
        result = native.call('toolbox_call', {'tool': 'document_read', 'arguments': {'path': 'notes.txt'}})
        self.assertEqual((result['tool'], result['pack']), ('document_read', 'document'))
        self.assertIn('TOOLBOX_SENTINEL', json.dumps(result, ensure_ascii=False))
        # Local read-only plugin evidence still grounds shared facts, as before P1.
        self.assertIn('TOOLBOX_SENTINEL', native.receipts[-1])

    def test_call_keeps_validation_and_switch_checks(self):
        native = self.tools('full')
        with self.assertRaises(ToolError) as caught:
            native.call('toolbox_call', {'tool': 'git_diff', 'arguments': {'staged': 'yes'}})
        self.assertEqual(caught.exception.code, 'arguments')
        work_plugins.set_enabled(self.data, 'git', False)
        with self.assertRaises(ToolError) as caught:
            native.call('toolbox_call', {'tool': 'git_status', 'arguments': {}})
        self.assertEqual(caught.exception.code, 'plugin_disabled')
        doctor = {row['id']: row for row in self.tools('full').call('toolbox', {'action': 'doctor'})['packs']}
        self.assertFalse(doctor['git']['available'])

    def test_entry_tools_and_resident_tools_are_not_reachable_through_call(self):
        native = self.tools('full')
        for name in ('toolbox', 'toolbox_call', 'run_command', 'write_file', 'memory_write'):
            with self.subTest(name=name), self.assertRaises(ToolError) as caught:
                native.call('toolbox_call', {'tool': name, 'arguments': {}})
            self.assertEqual(caught.exception.code, 'toolbox_unknown')
        for bad in ({}, {'tool': 'git_status'}, {'tool': 'git_status', 'arguments': '{}'},
                    {'tool': 'git_status', 'arguments': {}, 'extra': 1}):
            with self.assertRaises(ToolError):
                native.call('toolbox_call', bad)
        for bad in ({}, {'action': 'list', 'unknown': 'x'}, {'action': 'search'}, {'action': 'nope'}):
            with self.assertRaises(ToolError):
                native.call('toolbox', bad)

    def test_wire_tools_unchanged_by_discovery(self):
        native = self.tools('full')
        before = copy.deepcopy(native.schemas)
        native.call('toolbox', {'action': 'list'})
        native.call('toolbox', {'action': 'describe', 'pack': 'git'})
        native.call('toolbox_call', {'tool': 'document_read', 'arguments': {'path': 'notes.txt'}})
        self.assertEqual(native.schemas, before)

    def test_wechat_pack_contract(self):
        """The native full toolbox can diagnose an empty source without reading any host account."""
        import plugin_wechat

        rows = {row['id']: row for row in work_plugins.catalog(self.data)['plugins']}
        self.assertIn('wechat', rows)
        self.assertEqual(rows['wechat']['name'], '微信记录')
        self.assertEqual(rows['wechat']['modes'], ['full'])
        names = {'wechat_status', 'wechat_sessions', 'wechat_export'}
        self.assertEqual(set(rows['wechat']['tools']), names)
        for mode in ('chat', 'read'):
            limited = self.tools(mode)
            self.assertFalse(names & limited.callable_names(), mode)
            self.assertNotIn('wechat', limited.toolbox.packs)
        with patch.object(plugin_wechat.store, 'find_accounts', side_effect=AssertionError('host account scan')):
            native = self.tools('full')
            self.assertIn('微信聊天记录→wechat', native.toolbox.directory())
            hits = native.call('toolbox', {'action': 'search', 'query': '微信聊天记录'})['matches']
            self.assertTrue(names <= {row['tool'] for row in hits})
            export = native.call('toolbox', {'action': 'describe', 'tool': 'wechat_export'})
            envelope = {'tool': 'wechat_status', 'arguments': {'source_dir': str(self.project)}}
            receipt = native.call('toolbox_call', envelope)
        self.assertEqual((receipt['pack'], receipt['tool']), ('wechat', 'wechat_status'))
        self.assertFalse(receipt['result']['export_available'])
        self.assertEqual(export['pack'], 'wechat')
        self.assertEqual(export['parameters']['required'], ['chat'])
        self.assertEqual(export['parameters']['properties']['format']['enum'],
                         ['markdown', 'html', 'json'])
        self.assertIn('source_dir', export['parameters']['properties'])
        work_plugins.set_enabled(self.data, 'wechat', False)
        with patch.object(plugin_wechat, 'call', side_effect=AssertionError('disabled handler')):
            with self.assertRaises(ToolError) as caught:
                native.call('toolbox_call', envelope)
        self.assertEqual(caught.exception.code, 'plugin_disabled')
        disabled = self.tools('full')
        self.assertFalse(names & disabled.callable_names())
        self.assertNotIn('微信聊天记录→wechat', disabled.toolbox.directory())

    def test_doctor_refreshes_switches_without_changing_this_turn_tools(self):
        native = self.tools('full')
        schemas, entries, packs = (copy.deepcopy(native.schemas), copy.deepcopy(native.toolbox.entries),
                                  copy.deepcopy(native.toolbox.packs))
        before = native.call('toolbox', {'action': 'doctor', 'pack': 'web'})['packs'][0]
        self.assertTrue(before['available'])
        work_plugins.set_enabled(self.data, 'web', False)
        after = native.call('toolbox', {'action': 'doctor', 'pack': 'web'})['packs'][0]
        self.assertFalse(after['enabled'])
        self.assertFalse(after['available'])
        self.assertEqual(after['status'], '已关闭')
        self.assertEqual(after['tools_loaded'], before['tools_loaded'])
        with self.assertRaises(ToolError) as caught:
            native.call('toolbox_call', {'tool': 'web_read', 'arguments': {'url': 'https://example.org'}})
        self.assertEqual(caught.exception.code, 'plugin_disabled')
        work_plugins.set_enabled(self.data, 'web', True)
        self.assertTrue(native.call('toolbox', {'action': 'doctor', 'pack': 'web'})['packs'][0]['available'])
        self.assertEqual((native.schemas, native.toolbox.entries, native.toolbox.packs), (schemas, entries, packs))

    def test_doctor_does_not_admit_newly_enabled_tools(self):
        work_plugins.set_enabled(self.data, 'web', False)
        native = self.tools('full')
        before = copy.deepcopy(native.schemas)
        work_plugins.set_enabled(self.data, 'web', True)
        row = native.call('toolbox', {'action': 'doctor', 'pack': 'web'})['packs'][0]
        self.assertTrue(row['enabled'])
        self.assertFalse(row['available'])
        self.assertEqual(row['status'], '本轮未加载')
        self.assertEqual(row['tools_loaded'], 0)
        self.assertNotIn('web_read', native.toolbox.entries)
        with self.assertRaises(ToolError) as caught:
            native.call('toolbox_call', {'tool': 'web_read', 'arguments': {'url': 'https://example.org'}})
        self.assertEqual(caught.exception.code, 'toolbox_unknown')
        self.assertEqual(native.schemas, before)

    def test_doctor_refreshes_dependency_availability(self):
        native = self.tools('full')
        self.assertTrue(native.call('toolbox', {'action': 'doctor', 'pack': 'git'})['packs'][0]['available'])
        with patch.object(work_plugins.shutil, 'which', return_value=None):
            row = native.call('toolbox', {'action': 'doctor', 'pack': 'git'})['packs'][0]
        self.assertTrue(row['enabled'])
        self.assertFalse(row['available'])
        self.assertEqual(row['status'], '未找到本机 Git')
        self.assertGreater(row['tools_loaded'], 0)

    def test_doctor_preserves_missing_service_reason(self):
        native = self.tools('full')
        with patch.object(native.tool_services, 'snapshot', return_value={'enabled': True, 'configured': False}):
            row = native.call('toolbox', {'action': 'doctor', 'pack': 'deepseek_web'})['packs'][0]
        self.assertFalse(row['available'])
        self.assertEqual(row['tools_loaded'], 0)
        self.assertEqual(row['status'], '工具服务未配置密钥')

    def test_prompt_directory_lists_loaded_packs_only(self):
        work_plugins.set_enabled(self.data, 'web', False)
        native = self.tools('full')
        request = worker.checked_request({'provider': 'fixture', 'model': 'model', 'workspace': str(self.project),
                                          'data_dir': str(self.data), 'project_id': self.registered['id'],
                                          'run_id': 'toolbox-test', 'mode': 'full', 'system': '',
                                          'messages': [{'role': 'user', 'content': 'x'}]})
        stable, _ = worker.system_prompt_parts(request, native)
        line = next(row for row in stable.splitlines() if row.startswith('按需工具箱'))
        self.assertIn('Git', line)
        self.assertIn('MCP 扩展', line)
        self.assertNotIn('网页读取', line)
        self.assertLessEqual(len(line), 400)
        self.assertNotIn('plugin_catalog发现', stable)


if __name__ == '__main__':
    unittest.main()
