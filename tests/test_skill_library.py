"""Skill library and toolbox discovery: real temporary folders, no network, no MCP start.

Synthetic data only; temporary folders live in the system temp directory.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import local_settings  # noqa: E402
import skill_library  # noqa: E402
import work_plugins  # noqa: E402
from native_tools import NativeTools, ToolError  # noqa: E402
from store import Store  # noqa: E402

BUILTIN = {'builtin:code-change-and-test', 'builtin:document-table-reading', 'builtin:paper-sources-and-evidence'}


def _skill(root, name, text):
    folder = Path(root) / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'SKILL.md').write_text(text, encoding='utf-8')
    return folder


class FrontMatterTests(unittest.TestCase):
    def test_simple_keys_and_quotes(self):
        meta, body = skill_library.parse_front_matter('---\nname: demo\ndescription: "说明：带冒号"\n---\n# 标题\n正文')
        self.assertEqual(meta, {'name': 'demo', 'description': '说明：带冒号'})
        self.assertTrue(body.startswith('# 标题'))

    def test_yaml_tags_and_anchors_are_ignored_and_block_description_is_text(self):
        text = ('---\nname: !!python/object/apply:os.system ["echo pwned"]\n'
                'description: |\n  multi\nversion: &a 1\n---\nbody')
        meta, body = skill_library.parse_front_matter(text)
        self.assertEqual((meta['name'], meta['description'], meta['version']), ('', 'multi', ''))
        self.assertEqual(body, 'body')

    def test_unterminated_header_is_body(self):
        meta, body = skill_library.parse_front_matter('---\nname: x\nno end')
        self.assertEqual(meta, {})
        self.assertIn('no end', body)

    def test_chinese_tokenizer(self):
        terms = dict(skill_library.tokenize('怎么精确读取Excel表格数据？'))
        self.assertIn('excel', terms)
        self.assertIn('表格', terms)
        self.assertIn('读取', terms)
        self.assertNotIn('怎么', terms)


class _Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-skills-')
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.data, self.project, self.outside = root / 'data', root / 'project', root / 'outside'
        self.project.mkdir()
        self.outside.mkdir()
        services = patch.object(local_settings, 'tool_services_dir', return_value=root / 'services')
        services.start()
        self.addCleanup(services.stop)
        which = patch.object(work_plugins.shutil, 'which', return_value='git')
        which.start()
        self.addCleanup(which.stop)
        self.store = Store(self.data)
        self.registered = self.store.add_project('Synthetic skills', self.project)
        self.skills = self.project / '.workbench' / 'skills'

    def tools(self, mode='full'):
        native = NativeTools({'mode': mode, 'workspace': str(self.project), 'data_dir': str(self.data),
                              'run_id': 'skills-test', 'project_id': self.registered['id'],
                              'provider': 'fixture', 'model': 'model', 'messages': []})
        self.addCleanup(native.close)
        return native

    def call(self, native, tool, **arguments):
        return native.call('toolbox_call', {'tool': tool, 'arguments': arguments})['result']


class SkillLibraryTests(_Fixture):

    def test_project_cli_skill_search_and_reference_paging(self):
        original = _skill(self.skills, 'handbook', '---\ndescription: 内部指南\n---\n内部版本')
        shared = _skill(self.project / '.agents/skills', 'handbook',
                        '---\nname: handbook\ndescription: >-\n  ParitySentinel handbook\n  for reviewers\n---\n'
                        'See [表格](references/表格.md).')
        (shared / 'references').mkdir()
        reference = shared / 'references/表格.md'
        reference.write_text('ABC😀DEF', encoding='utf-8')
        native = self.tools()
        hit, = native.call('toolbox', {'action': 'search', 'query': 'ParitySentinel'})['skills']
        self.assertEqual(hit['summary'], 'ParitySentinel handbook for reviewers')
        body = native.call(hit['read']['tool'], hit['read']['arguments'])['result']
        self.assertEqual(body['id'], 'project-agents:handbook')
        self.assertIn('references/表格.md', body['content'])
        self.assertIn('内部版本', self.call(native, 'skill_read', id='project:' + original.name)['content'])
        args = {'id': body['id'], 'reference': 'references/表格.md'}
        first = self.call(native, 'skill_read', **args, limit=3)
        self.assertEqual(first['reference'], args['reference'])
        self.assertNotEqual(first['sha256'], body['sha256'])
        second = self.call(native, 'skill_read', **args, offset=first['next_offset'], expected_sha256=first['sha256'])
        self.assertEqual(first['content'] + second['content'], 'ABC😀DEF')
        self.assertFalse(self.call(native, 'skill_read', id=body['id']).get('changed_since_list'))
        reference.write_text('updated', encoding='utf-8')
        with self.assertRaises(ToolError) as changed:
            self.call(native, 'skill_read', **args, offset=3, expected_sha256=first['sha256'])
        self.assertEqual(changed.exception.code, 'skill_changed')

    def test_only_skill_reference_documents_are_readable(self):
        shared = _skill(self.project / '.agents/skills', 'sample', 'main')
        (shared / 'references').mkdir()
        (shared / 'references/run.py').write_text('script', encoding='utf-8')
        native = self.tools()
        for value in ('../outside.txt', 'references/../SKILL.md', 'references/.hidden.txt', 'references/run.py',
                      'scripts/demo.txt', 'references/guide.md:stream.txt', 'C:/guide.md', 'references\\outside.txt'):
            with self.subTest(value=value), self.assertRaises(ToolError):
                self.call(native, 'skill_read', id='project-agents:sample', reference=value)
        with self.assertRaises(ToolError):
            self.call(native, 'skill_read', id='project-agents:sample', reference='references/missing.txt')
        if os.name == 'nt':
            import _winapi
            (self.outside / 'doc.md').write_text('other', encoding='utf-8')
            _winapi.CreateJunction(str(self.outside), str(shared / 'references/alias'))
            with patch.object(skill_library.SkillLibrary, '_read', side_effect=AssertionError('unexpected read')):
                with self.assertRaises(ToolError) as linked:
                    self.call(native, 'skill_read', id='project-agents:sample', reference='references/alias/doc.md')
            self.assertEqual(linked.exception.code, 'skill_link')
        with patch.object(Path, 'home', return_value=self.project):
            self.assertNotIn('project-agents', {source for source, *_ in
                                               skill_library.default_roots(self.data, self.project)})

    def test_large_library_pages_and_checks_the_catalog_between_pages(self):
        for root in (self.skills, self.project / '.agents/skills'):
            for index in range(64):
                _skill(root, f'review-{index:02}', '---\ndescription: ' + 'coverage ' * 37 + '\n---\nBody')
        native = self.tools()
        args = {'query': 'coverage'}
        first = self.call(native, 'skill_list', **args)
        self.assertEqual(first['total'], 128)
        self.assertLess(len(first['skills']), 64)
        self.assertLess(len(json.dumps(first, ensure_ascii=False)), 16000)
        seen = list(first['skills'])
        cursor = first['next_offset']
        while cursor is not None:
            page = self.call(native, 'skill_list', **args, offset=cursor, expected_catalog_sha256=first['catalog_sha256'])
            seen.extend(page['skills'])
            cursor = page['next_offset']
        self.assertEqual(len(seen), len({row['id'] for row in seen}))
        self.assertEqual(len(seen), 128)
        _skill(self.skills, 'review-22', 'updated')
        with self.assertRaises(ToolError) as changed:
            self.call(native, 'skill_list', **args, offset=first['next_offset'], expected_catalog_sha256=first['catalog_sha256'])
        self.assertEqual(changed.exception.code, 'skill_changed')

    def test_fixed_prompt_routes_do_not_scan_shared_or_project_skills(self):
        _skill(self.skills, 'unrelated', 'Local skill')
        native = self.tools()
        with patch.object(skill_library.SkillLibrary, '_scan_root', side_effect=AssertionError('full scan')):
            self.assertIn('web-preview-loop', native.toolbox.directory())
        self.assertEqual({Path(path).parent.name for path in native._skill_library._parsed},
                         {'code-change-and-test', 'frontend-design', 'web-preview-loop', 'bilibili-video-reading', 'web-video-creation'})

    def test_builtin_packs_have_required_sections(self):
        rows = {row['id']: row for row in self.call(self.tools('read'), 'skill_list')['skills']}
        self.assertTrue(BUILTIN <= set(rows))
        for ident in BUILTIN:
            body = skill_library.SkillLibrary(skill_library.default_roots(self.data, None)).read(ident, 0, 16000)['content']
            for section in ('适用：', '不适用：', '## 步骤', '## 结果判据', '## 失败与回读'):
                self.assertIn(section, body, ident)
            self.assertLess(rows[ident]['chars'], 4000)

    def test_project_unicode_skill_paged_read_and_scripts_not_listed(self):
        text = '---\nname: 中文-skill\ndescription: 中文技能：合并发票表格\n---\n' + '正文😀' * 3000
        folder = _skill(self.skills, 'invoice-merge', text)
        (folder / 'run.ps1').write_text('Write-Output EXECUTED', encoding='utf-8')
        native = self.tools('read')
        listed = self.call(native, 'skill_list', query='发票 表格')
        row = listed['skills'][0]
        self.assertEqual(row['id'], 'project:invoice-merge')
        self.assertEqual(row['name'], 'invoice-merge')  # non-ASCII name falls back to folder
        self.assertNotIn('run.ps1', json.dumps(listed, ensure_ascii=False))
        first = self.call(native, 'skill_read', id='project:invoice-merge', limit=5000)
        self.assertTrue(first['truncated'])
        self.assertEqual(first['sha256'], row['sha256'])
        second = self.call(native, 'skill_read', id='project:invoice-merge', offset=first['next_offset'],
                           limit=16000, expected_sha256=first['sha256'])
        self.assertEqual(first['content'] + second['content'] + '', (first['content'] + second['content']))
        self.assertIn('不是用户授权', first['note'])
        with self.assertRaises(ToolError) as caught:  # continuation without a version is refused
            self.call(native, 'skill_read', id='project:invoice-merge', offset=10)
        self.assertEqual(caught.exception.code, 'skill_version')

    def test_content_change_drift_and_cache_invalidation(self):
        folder = _skill(self.skills, 'drift', '---\ndescription: v1\n---\n' + 'a' * 9000)
        native = self.tools('read')
        page = self.call(native, 'skill_read', id='project:drift', limit=4000)
        (folder / 'SKILL.md').write_text('---\ndescription: v2 changed\n---\n' + 'b' * 9000, encoding='utf-8')
        os.utime(folder / 'SKILL.md', ns=(1, 1))  # force a distinct mtime even on coarse clocks
        with self.assertRaises(ToolError) as caught:
            self.call(native, 'skill_read', id='project:drift', offset=4000, expected_sha256=page['sha256'])
        self.assertEqual(caught.exception.code, 'skill_changed')
        row = next(r for r in self.call(native, 'skill_list')['skills'] if r['id'] == 'project:drift')
        self.assertEqual(row['description'], 'v2 changed')
        self.assertNotEqual(row['sha256'], page['sha256'])
        (folder / 'SKILL.md').unlink()
        folder.rmdir()
        self.assertNotIn('project:drift', {r['id'] for r in self.call(native, 'skill_list')['skills']})
        with self.assertRaises(ToolError) as caught:
            self.call(native, 'skill_read', id='project:drift')
        self.assertEqual(caught.exception.code, 'skill_missing')

    def test_limits_encoding_and_names(self):
        _skill(self.skills, 'big', 'x' * (skill_library.MAX_SKILL_BYTES + 1))
        bad = self.skills / 'latin1'
        bad.mkdir(parents=True)
        (bad / 'SKILL.md').write_bytes(b'\xff\xfe\xfa not utf8')
        _skill(self.skills, 'bad name!', 'ok')
        result = self.call(self.tools('read'), 'skill_list')
        ids = {row['id'] for row in result['skills']}
        self.assertFalse(ids & {'project:big', 'project:latin1', 'project:bad name!'})
        reasons = ' '.join(row['reason'] for row in result['problems'])
        self.assertIn('上限', reasons)
        self.assertIn('UTF-8', reasons)
        for ident in ('project:big', 'project:../outside', 'nosuch:x', 'project'):
            with self.subTest(ident=ident), self.assertRaises(ToolError):
                self.call(self.tools('read'), 'skill_read', id=ident)

    def test_links_and_junctions_are_rejected(self):
        _skill(self.outside, 'secret', '---\ndescription: OUTSIDE_SENTINEL\n---\nOUTSIDE_SENTINEL')
        self.skills.mkdir(parents=True)
        made = []
        if os.name == 'nt':
            import _winapi
            _winapi.CreateJunction(str(self.outside / 'secret'), str(self.skills / 'junction'))
            made.append('junction')
        try:
            os.symlink(self.outside / 'secret', self.skills / 'dirlink', target_is_directory=True)
            made.append('dirlink')
            (self.skills / 'filelink').mkdir()
            os.symlink(self.outside / 'secret' / 'SKILL.md', self.skills / 'filelink' / 'SKILL.md')
            made.append('filelink')
        except OSError:
            pass  # symlinks need developer mode on Windows; the junction still covers reparse points
        if not made:
            self.skipTest('cannot create links here')
        native = self.tools('read')
        result = self.call(native, 'skill_list')
        self.assertNotIn('OUTSIDE_SENTINEL', json.dumps(result, ensure_ascii=False))
        for name in made:
            with self.subTest(name=name), self.assertRaises(ToolError) as caught:
                self.call(native, 'skill_read', id='project:' + name)
            self.assertEqual(caught.exception.code, 'skill_link')
        # A linked skills root itself is skipped too.
        root2 = Path(self.temp.name) / 'project2'
        (root2 / '.workbench').mkdir(parents=True)
        if os.name == 'nt':
            _winapi.CreateJunction(str(self.outside), str(root2 / '.workbench' / 'skills'))
            library = skill_library.SkillLibrary([('project', root2 / '.workbench' / 'skills')])
            self.assertEqual(library.discover(), [])
            self.assertIn('链接', library.problems[0]['reason'])

    def test_host_registered_roots_are_controlled(self):
        host = Path(self.temp.name) / 'host-skills'
        _skill(host, 'review', '---\ndescription: 宿主登记的审阅技能\n---\nHOST_SENTINEL')
        registry = {'version': 1, 'roots': [
            {'id': 'team', 'path': str(host)},
            {'id': 'rel', 'path': 'relative/skills'},
            {'id': 'home', 'path': str(Path.home())},
            {'id': 'cred', 'path': str(Path(self.temp.name) / '.ssh' / 'skills')},
            {'id': 'team', 'path': str(host)},
            {'id': 'Bad Id', 'path': str(host)}]}
        self.data.mkdir(exist_ok=True)
        (self.data / skill_library.REGISTRY_NAME).write_text(json.dumps(registry), encoding='utf-8')
        roots, problems = skill_library._registered_roots(self.data)
        self.assertEqual(roots, [('host:team', host, Path(host.anchor))])
        self.assertEqual(len(problems), 5)
        native = self.tools('full')
        self.assertIn('HOST_SENTINEL', self.call(native, 'skill_read', id='host:team:review')['content'])
        (self.data / skill_library.REGISTRY_NAME).write_text('{not json', encoding='utf-8')
        self.assertEqual(skill_library._registered_roots(self.data)[0], [])

    def test_toolbox_chinese_search_and_wire_stability(self):
        native = self.tools('full')
        before = copy.deepcopy(native.schemas)
        result = native.call('toolbox', {'action': 'search', 'query': '怎么精确读取Excel表格数据'})
        self.assertIn(result['matches'][0]['tool'], {'table_read', 'table_info'})
        self.assertIn('builtin:document-table-reading', [row['skill'] for row in result['skills']])
        papers = native.call('toolbox', {'action': 'search', 'query': '帮我查论文的原文出处'})
        self.assertIn('builtin:paper-sources-and-evidence', [row['skill'] for row in papers['skills']])
        self.assertTrue({'papers_search', 'paper_lookup'} & {row['tool'] for row in papers['matches']})
        code = native.call('toolbox', {'action': 'search', 'query': '修改代码后跑测试'})
        self.assertEqual(code['skills'][0]['skill'], 'builtin:code-change-and-test')
        self.assertTrue(code['matches'])
        self.assertEqual(native.schemas, before)
        names = {row['name'] for row in native.schemas}
        self.assertFalse(names & {'skill_list', 'skill_read'})

    def test_disabled_skills_pack(self):
        work_plugins.set_enabled(self.data, 'skills', False)
        native = self.tools('full')
        self.assertNotIn('skill_read', native.toolbox.entries)
        self.assertNotIn('skills', native.call('toolbox', {'action': 'search', 'query': '技能 表格'}))
        row = native.call('toolbox', {'action': 'doctor', 'pack': 'skills'})['packs'][0]
        self.assertEqual((row['enabled'], row['available'], row['status']), (False, False, '已关闭'))

    def test_disabling_mid_turn_stops_search_before_reading_sources(self):
        _skill(self.skills, 'mid', '---\ndescription: 中途关闭 表格\n---\nMID_SENTINEL')
        native = self.tools('full')
        self.assertIn('skills', native.call('toolbox', {'action': 'search', 'query': '表格'}))
        work_plugins.set_enabled(self.data, 'skills', False)
        with patch.object(skill_library.SkillLibrary, 'discover',
                          side_effect=AssertionError('disabled pack must not touch sources')), \
                patch.object(skill_library.SkillLibrary, 'read',
                             side_effect=AssertionError('disabled pack must not touch sources')):
            result = native.call('toolbox', {'action': 'search', 'query': '表格'})
            with self.assertRaises(ToolError) as caught:
                self.call(native, 'skill_list')
        self.assertNotIn('skills', result)
        self.assertNotIn('MID_SENTINEL', json.dumps(result, ensure_ascii=False))
        self.assertEqual(caught.exception.code, 'plugin_disabled')

    def test_search_results_are_redacted(self):
        fake = 'sk-' + 'A1b2C3d4E5f6G7h8J9k0'
        _skill(self.skills, 'leaky', '---\ndescription: 表格 key ' + fake + '\n---\nbody')
        result = self.tools('full').call('toolbox', {'action': 'search', 'query': '表格'})
        self.assertNotIn(fake, json.dumps(result, ensure_ascii=False))

    @unittest.skipUnless(os.name == 'nt', 'junctions are Windows-only')
    def test_ancestor_junctions_make_roots_unusable(self):
        import _winapi
        base = Path(self.temp.name)
        private = base / 'fake-home' / '.codex' / 'skills' / 'private'
        private.mkdir(parents=True)
        (private / 'SKILL.md').write_text('PRIVATE_SENTINEL', encoding='utf-8')
        # Project: .workbench itself is a junction into a fake .codex (never the real one).
        _winapi.CreateJunction(str(base / 'fake-home' / '.codex'), str(self.project / '.workbench'))
        # Host: lexically innocent registered path whose ancestor is a junction.
        _winapi.CreateJunction(str(base / 'fake-home' / '.codex'), str(base / 'innocent'))
        # Host: deeper ancestor junction to a plain, non-protected folder.
        plain = base / 'plain' / 'skills' / 'ok'
        plain.mkdir(parents=True)
        (plain / 'SKILL.md').write_text('PLAIN_SENTINEL', encoding='utf-8')
        _winapi.CreateJunction(str(base / 'plain'), str(base / 'alias'))
        self.data.mkdir(exist_ok=True)
        (self.data / skill_library.REGISTRY_NAME).write_text(json.dumps({'version': 1, 'roots': [
            {'id': 'innocent', 'path': str(base / 'innocent' / 'skills')},
            {'id': 'alias', 'path': str(base / 'alias' / 'skills')}]}), encoding='utf-8')
        native = self.tools('full')
        listed = self.call(native, 'skill_list')
        rendered = json.dumps(listed, ensure_ascii=False)
        self.assertNotIn('PRIVATE_SENTINEL', rendered)
        self.assertFalse({r['id'] for r in listed['skills']} & {'project:private', 'host:innocent:private', 'host:alias:ok'})
        reasons = {row['source']: row['reason'] for row in listed['problems']}
        for source in ('project', 'host:innocent', 'host:alias'):
            self.assertIn('不可用', reasons[source], source)
        for ident in ('project:private', 'host:innocent:private', 'host:alias:ok'):
            with self.subTest(ident=ident), self.assertRaises(ToolError) as caught:
                self.call(native, 'skill_read', id=ident)
            self.assertEqual(caught.exception.code, 'skill_link')
        search = native.call('toolbox', {'action': 'search', 'query': 'private'})
        self.assertNotIn('PRIVATE_SENTINEL', json.dumps(search, ensure_ascii=False))

    def test_resolved_protected_root_is_rejected(self):
        # Real directory (no links) whose path contains a protected component.
        root = Path(self.temp.name) / 'x' / '.codex' / 'skills'
        _skill(root, 'p', 'P')
        with self.assertRaises(skill_library.SkillError) as caught:
            skill_library.checked_root(root, Path(self.temp.name))
        self.assertEqual(caught.exception.code, 'skill_protected')
        with self.assertRaises(skill_library.SkillError):
            skill_library.checked_root(Path(self.temp.name) / 'elsewhere', self.project)


class McpDiscoveryTests(_Fixture):
    """Reuses the fixture; MCP runtime is never constructed by search or doctor."""

    def _catalog(self, *_args, **_kwargs):
        return {'plugins': [{'id': 'playwright', 'name': 'Playwright 浏览器', 'description': '浏览器 MCP 网页截图',
                             'capabilities': ['browser'], 'installed': True, 'enabled': True,
                             'runtime_available': True, 'available': True, 'status': 'ready'},
                            {'id': 'sequential-thinking', 'name': 'Sequential Thinking', 'description': '结构化步骤',
                             'capabilities': [], 'installed': False, 'enabled': True,
                             'runtime_available': False, 'available': False, 'status': 'not_installed'}]}

    def test_search_without_cache_does_not_start_servers(self):
        import mcp_plugins
        native = self.tools('full')
        with patch.object(mcp_plugins, 'catalog', self._catalog), \
                patch.object(mcp_plugins, 'Runtime', side_effect=AssertionError('must not start MCP')):
            result = native.call('toolbox', {'action': 'search', 'query': '浏览器截图'})
            doctor = native.call('toolbox', {'action': 'doctor', 'pack': 'extensions'})['packs'][0]
        self.assertIsNone(native.mcp_runtime)
        hit = result['mcp'][0]
        self.assertEqual(hit['plugin_id'], 'playwright')
        self.assertIn('未发现', hit['internal_tools'])
        self.assertIn('未验证', hit['internal_tools'])
        self.assertFalse(doctor['online_verified'])
        self.assertTrue(doctor['needs_network'])
        rows = {row['id']: row for row in doctor['mcp']}
        self.assertIsNone(rows['playwright']['tools_discovered'])
        self.assertFalse(rows['sequential-thinking']['local_ready'])
        self.assertEqual(rows['sequential-thinking']['status'], 'not_installed')

    def test_search_uses_tool_cache_already_filled_this_turn(self):
        import mcp_plugins
        native = self.tools('full')

        class Cached:
            def close(self):
                pass

            _tools = {'playwright': [{'name': 'browser_take_screenshot', 'description': 'Take a screenshot 截图'},
                                     {'name': 'browser_click', 'description': 'Click'}]}
        native.mcp_runtime = Cached()
        with patch.object(mcp_plugins, 'catalog', self._catalog):
            result = native.call('toolbox', {'action': 'search', 'query': 'screenshot'})
            doctor = native.call('toolbox', {'action': 'doctor', 'pack': 'extensions'})['packs'][0]
        self.assertEqual(result['mcp'][0]['internal_tools'], ['browser_take_screenshot'])
        self.assertEqual({r['id']: r for r in doctor['mcp']}['playwright']['tools_discovered'], 2)

    def test_mcp_component_failure_is_reported_not_success(self):
        import mcp_plugins
        native = self.tools('full')
        with patch.object(mcp_plugins, 'catalog', side_effect=RuntimeError('boom')):
            self.assertNotIn('mcp', native.call('toolbox', {'action': 'search', 'query': 'browser'}))
            doctor = native.call('toolbox', {'action': 'doctor', 'pack': 'extensions'})['packs'][0]
        self.assertEqual(doctor['mcp']['status'], 'MCP 组件不可用')

    def test_doctor_marks_local_only(self):
        native = self.tools('full')
        result = native.call('toolbox', {'action': 'doctor'})
        self.assertIn('online_verified', result['note'])
        for row in result['packs']:
            self.assertFalse(row['online_verified'])
            self.assertEqual(row['local_ready'], row['available'])
        flags = {row['id']: row['needs_network'] for row in result['packs']}
        self.assertTrue(flags['research'])
        self.assertFalse(flags['skills'])


if __name__ == '__main__':
    unittest.main()
