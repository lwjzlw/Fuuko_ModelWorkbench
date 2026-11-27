"""Offline tests for user-approved elevated file rights and tool fixes."""
import sys, tempfile, unittest, urllib.error
from pathlib import Path
from unittest import mock

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import native_tools
import worker
from native_tools import ToolError
from store import Store


class ToolPermissionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='perm-test-', dir=Path(__file__).parent)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / 'project'; self.project.mkdir()
        self.data = self.root / 'data'
        store = Store(self.data)
        project = store.add_project('Test', str(self.project))
        self.base = {'provider': 'fixture', 'model': 'model-a', 'workspace': str(self.project), 'data_dir': str(self.data),
                     'run_id': 'perm-run', 'project_id': project['id'], 'messages': [{'role': 'user', 'content': 'x'}],
                     'system': '', 'mode': 'full'}
        self.codex = self.root / 'home' / '.codex'; self.codex.mkdir(parents=True)
        (self.codex / 'AGENTS.md').write_text('# rules', encoding='utf-8')
        (self.codex / 'auth.json').write_text('{}', encoding='utf-8')
        (self.root / 'home' / '.ssh').mkdir()
        (self.root / 'home' / '.ssh' / 'config').write_text('Host x', encoding='utf-8')
        (self.root / 'home' / 'token.dpapi').write_bytes(b'x')

    def tools(self, **extra):
        return native_tools.NativeTools(worker.checked_request({**self.base, **extra}))

    def test_standard_mode_keeps_previous_boundaries(self):
        tools = self.tools()
        self.assertFalse(tools.elevated)
        for path in (self.codex / 'AGENTS.md', self.codex / 'auth.json', self.data / 'workbench.sqlite3'):
            with self.subTest(path=path), self.assertRaises(ToolError): tools.path(str(path))
        with self.assertRaises(ToolError): tools._write(self.project / 'big.txt', b'x' * (native_tools.MAX_FILE + 1))

    def test_elevated_mode_opens_assistant_rules_but_not_credentials(self):
        tools = self.tools(elevated=True)
        self.assertTrue(tools.elevated)
        self.assertEqual(tools.read_file(str(self.codex / 'AGENTS.md'))['content'], '# rules')
        tools.write_file(str(self.codex / 'notes.md'), 'ok')
        for path in (self.codex / 'auth.json', self.root / 'home' / '.ssh' / 'config', self.root / 'home' / 'token.dpapi',
                     self.project / '.env', self.data / 'credentials' / 'x.dpapi'):
            with self.subTest(path=path), self.assertRaises(ToolError) as caught: tools.path(str(path))
            self.assertEqual(caught.exception.code, 'credential_path')
        # Managed data: read-only.
        self.assertTrue(tools.path(str(self.data / 'anything.json')))
        with self.assertRaises(ToolError) as caught: tools.path(str(self.data / 'anything.json'), write=True)
        self.assertEqual(caught.exception.code, 'managed_data')
        result = tools._write(self.project / 'big.txt', b'x' * (native_tools.MAX_FILE + 1))
        self.assertEqual(result['bytes_written'], native_tools.MAX_FILE + 1)

    def test_elevated_requires_full_mode_and_bool(self):
        with self.assertRaises(ToolError): worker.checked_request({**self.base, 'mode': 'read', 'elevated': True})
        with self.assertRaises(ToolError): worker.checked_request({**self.base, 'elevated': 'yes'})

    def test_system_prompt_states_elevation(self):
        tools = self.tools(elevated=True)
        self.assertIn('扩展权限', worker.system_prompt(tools.request, tools))
        plain = self.tools()
        self.assertNotIn('用户已准许扩展权限', worker.system_prompt(plain.request, plain))

    def test_read_file_pages_on_utf8_boundaries(self):
        tools = self.tools()
        text = '中文字符测试' * 50
        (self.project / 'cn.txt').write_text(text, encoding='utf-8')
        pieces, offset = [], 0
        while True:
            page = tools.read_file('cn.txt', offset=offset, max_bytes=100)
            self.assertEqual(page['replacement_characters'], 0)
            pieces.append(page['content'])
            if not page['truncated']: break
            offset = page['next_offset']
        self.assertEqual(''.join(pieces), text)
        # Arbitrary mid-character offset is realigned instead of producing U+FFFD.
        self.assertEqual(tools.read_file('cn.txt', offset=1, max_bytes=30)['replacement_characters'], 0)

    def test_list_directory_reports_size_and_time(self):
        tools = self.tools()
        (self.project / 'a.txt').write_text('abc', encoding='utf-8')
        item = next(row for row in tools.list_directory('.')['items'] if row['name'] == 'a.txt')
        self.assertEqual(item['size'], 3); self.assertIn('modified', item)

    def test_run_command_keeps_head_and_tail(self):
        tools = self.tools()
        result = tools.run_command("1..20000 | ForEach-Object { \"line $_\" }; 'THE-END'", timeout=120)
        self.assertTrue(result['truncated'])
        self.assertIn('line 1\r\n', result['stdout'])
        self.assertIn('THE-END', result['stdout'])
        self.assertIn('中间省略', result['stdout'])

    def test_fetch_url_retries_transient_failures(self):
        tools = self.tools()
        ok = {'url': 'https://x.invalid', 'status': 200, 'content_type': 'text/plain', 'text': 'ok', 'truncated': False}
        with mock.patch.object(native_tools.time, 'sleep') as sleep, \
                mock.patch.object(tools, '_fetch_once', side_effect=[urllib.error.URLError(ConnectionResetError()), ok]) as fetch:
            self.assertEqual(tools.fetch_url('https://x.invalid')['text'], 'ok')
        self.assertEqual(fetch.call_count, 2); sleep.assert_called_once()
        with mock.patch.object(native_tools.time, 'sleep'), \
                mock.patch.object(tools, '_fetch_once', side_effect=urllib.error.URLError(TimeoutError())) as fetch, \
                self.assertRaises(ToolError) as caught:
            tools.fetch_url('https://x.invalid')
        self.assertEqual(fetch.call_count, native_tools.FETCH_RETRIES + 1)
        self.assertIn('已自动重试', caught.exception.message)


if __name__ == '__main__':
    unittest.main(verbosity=2)
