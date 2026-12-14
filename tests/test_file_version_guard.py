"""R02: read_file version → write_file/edit_file expected_sha256 / create_only."""
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import native_tools
import store
import worker


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class FileVersionGuardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='file-version-')
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.project = root / 'project'
        self.project.mkdir()
        data = root / 'data'
        db = store.Store(data)
        project = db.add_project('Fixture', str(self.project))
        chat = db.create_chat(project['id'], 'fixture', 'fixture-model')
        user = db.add_message(chat['id'], 'user', 'edit the fixture')
        request = worker.checked_request({
            'provider': 'fixture', 'model': 'fixture-model', 'project_id': project['id'],
            'chat_id': chat['id'], 'source_message_id': user['id'],
            'workspace': str(self.project), 'data_dir': str(data),
            'run_id': 'file-version-guard', 'mode': 'full',
            'messages': [{'role': 'user', 'content': user['content']}]})
        self.tools = native_tools.NativeTools(request)
        self.addCleanup(self.tools.close)
        self.target = self.project / 'notes.txt'
        # BOM + CRLF + multibyte: the version must cover the actual bytes.
        self.original = '\ufeff第一行\r\nalpha\r\n中文 beta\r\nlast\r\n'.encode('utf-8')
        self.target.write_bytes(self.original)

    def call(self, name, **arguments):
        return self.tools.call(name, arguments)

    def error(self, name, code, **arguments):
        with self.assertRaises(native_tools.ToolError) as caught:
            self.call(name, **arguments)
        self.assertEqual(caught.exception.code, code)

    def test_read_reports_whole_file_version_even_for_a_page(self):
        page = self.call('read_file', path='notes.txt', offset=3, max_bytes=8)
        self.assertTrue(page['truncated'])
        self.assertEqual(page['file_sha256'], sha(self.original))
        self.assertEqual(self.call('read_file', path='notes.txt')['file_sha256'], sha(self.original))

    def test_external_change_after_read_blocks_edit_until_reread(self):
        version = self.call('read_file', path='notes.txt')['file_sha256']
        changed = self.original.replace(b'last', b'LAST')  # unrelated line
        self.target.write_bytes(changed)
        self.error('edit_file', 'conflict', path='notes.txt', old_text='alpha',
                   new_text='ALPHA', expected_sha256=version)
        self.assertEqual(self.target.read_bytes(), changed)
        fresh = self.call('read_file', path='notes.txt')['file_sha256']
        result = self.call('edit_file', path='notes.txt', old_text='alpha',
                           new_text='ALPHA', expected_sha256=fresh.upper())
        self.assertEqual(result['previous_sha256'], sha(changed))
        self.assertEqual(Path(result['backup']).read_bytes(), changed)
        self.assertIn(b'ALPHA\r\n', self.target.read_bytes())
        self.assertIn(b'LAST', self.target.read_bytes())

    def test_write_with_stale_version_or_deleted_file_is_refused(self):
        version = self.call('read_file', path='notes.txt')['file_sha256']
        self.target.write_bytes(b'someone else')
        self.error('write_file', 'conflict', path='notes.txt', content='mine', expected_sha256=version)
        self.assertEqual(self.target.read_bytes(), b'someone else')
        self.target.unlink()
        self.error('write_file', 'conflict', path='notes.txt', content='mine', expected_sha256=version)
        self.assertFalse(self.target.exists())
        ok = self.call('write_file', path='notes.txt', content='mine', create_only=True)
        self.assertTrue(ok['created'])
        self.assertEqual(self.target.read_bytes(), b'mine')

    def test_matching_version_overwrites_with_backup(self):
        version = self.call('read_file', path='notes.txt')['file_sha256']
        result = self.call('write_file', path='notes.txt', content='new', expected_sha256=version)
        self.assertEqual(result['previous_sha256'], version)
        self.assertEqual(Path(result['backup']).read_bytes(), self.original)
        self.assertEqual(self.target.read_bytes(), b'new')

    def test_create_only_never_overwrites(self):
        self.error('write_file', 'exists', path='notes.txt', content='x', create_only=True)
        self.assertEqual(self.target.read_bytes(), self.original)
        created = self.call('write_file', path='sub/new.txt', content='新文件', create_only=True)
        self.assertEqual((self.project / 'sub' / 'new.txt').read_bytes(), '新文件'.encode('utf-8'))
        self.assertIsNone(created['backup'])

    def test_invalid_arguments_rejected_before_touching_files(self):
        for bad in ('', 'abc', 'g' * 64, 'a' * 63):
            self.error('write_file', 'arguments', path='notes.txt', content='x', expected_sha256=bad)
        self.error('write_file', 'arguments', path='other.txt', content='x',
                   create_only=True, expected_sha256='a' * 64)
        self.error('write_file', 'arguments', path='other.txt', content='x', create_only='yes')
        self.assertFalse((self.project / 'other.txt').exists())
        self.assertEqual(self.target.read_bytes(), self.original)

    def test_legacy_calls_without_version_still_work(self):
        self.call('edit_file', path='notes.txt', old_text='alpha', new_text='a2')
        self.call('write_file', path='notes.txt', content='plain')
        self.assertEqual(self.target.read_bytes(), b'plain')

    def test_schemas_advertise_optional_fields_only(self):
        specs = {s['name']: s['parameters'] for s in self.tools.schemas}
        self.assertEqual(specs['write_file']['required'], ['path', 'content'])
        self.assertEqual(specs['edit_file']['required'], ['path'])
        self.assertIn('edits', specs['edit_file']['properties'])
        self.assertIn('expected_sha256', specs['write_file']['properties'])
        self.assertIn('create_only', specs['write_file']['properties'])
        self.assertIn('expected_sha256', specs['edit_file']['properties'])

    def test_full_mode_prompt_guides_version_use(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        fake = SimpleNamespace(workspace=Path('synthetic'), project_instructions=lambda: '')
        with patch.object(worker, 'global_rules', return_value=''):
            full, _ = worker.system_prompt_parts({'mode': 'full', 'system': ''}, fake)
            read, _ = worker.system_prompt_parts({'mode': 'read', 'system': ''}, fake)
        self.assertIn('expected_sha256=该值', full)
        self.assertIn('create_only=true', full)
        self.assertNotIn('expected_sha256', read)


if __name__ == '__main__':
    unittest.main()
