"""Isolated command-output storage tests; no production data, commands or network."""
import copy
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from store import Store
import tool_output_store as outputs


class ToolOutputStoreTests(unittest.TestCase):
    def setUp(self):
        work = ROOT / 'work' / 'harness-v7-20261020' / 'storage-tests'
        work.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='synthetic-', dir=work)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        project = self.root / 'project'; project.mkdir()
        self.store = Store(self.root / 'data')
        self.project = self.store.add_project('Synthetic output', project)
        self.chat = self.store.create_chat(self.project['id'], 'fixture', 'model')['id']
        self.message = self.store.add_message(self.chat, 'assistant', '', provider='fixture',
                                              model='model', status='pending')['id']
        self.call = 'command-/中文-😀'
        self.original = {'stdout': 'start\n' + '甲"\\😀' * 20000 + '\nMIDDLE_MARKER_731\n' + 'x' * 90000 + '\nend',
                         'stderr': 'synthetic diagnostic', 'exit_code': 0,
                         'output_capture': {'complete': True}}

    def save(self, result=None, **changes):
        args = {'chat_id': self.chat, 'provider': 'fixture', 'model': 'model',
                'message_id': self.message, 'call_id': self.call,
                'result': self.original if result is None else result}
        args.update(changes)
        return self.store.save_command_output(**args)

    def path(self, message=None, call=None):
        return self.store.data_dir / 'tool-output' / (message or self.message) / (
            hashlib.sha256((call or self.call).encode()).hexdigest() + '.txt')

    def ledger(self, ref, *, name='run_command'):
        payload = {'ok': True, 'result': {'stdout': 'small preview', 'output_evidence': ref}}
        self.store.save_tools(self.message, [{'name': name, 'arguments': {'command': 'synthetic'},
                                              'call_id': self.call, 'result': payload, 'status': 'complete'}])

    def read(self, **changes):
        args = {'chat_id': self.chat, 'provider': 'fixture', 'model': 'model',
                'message_id': self.message, 'call_id': self.call}
        args.update(changes)
        return self.store.get_history_evidence(**args)

    def test_full_unicode_source_search_and_exact_read_arguments_round_trip(self):
        before = copy.deepcopy(self.original)
        ref = self.save()
        self.assertEqual(self.original, before)
        text = self.path().read_text(encoding='utf-8')
        self.assertEqual(json.loads(text), self.original)
        self.assertEqual(ref['source_sha256'], hashlib.sha256(text.encode()).hexdigest())
        self.assertEqual(ref['total_chars'], len(text))
        self.assertEqual(ref['stored_bytes'], len(text.encode()))
        self.assertLess(len(json.dumps(ref)), 1200)
        self.assertNotIn('path', ref)
        self.ledger(ref)
        initial = self.read(**{k: v for k, v in ref['read_arguments'].items()
                               if k not in ('message_id', 'call_id')})
        self.assertEqual(initial['content'], text[:8000])
        found = self.store.find_history_evidence(self.chat, 'fixture', 'model', self.message,
                                                'MIDDLE_MARKER_731', self.call)
        args = found['matches'][0]['read_arguments']
        page = self.store.get_history_evidence(self.chat, 'fixture', 'model', **args)
        self.assertEqual(page['content'], found['matches'][0]['content'])
        self.assertEqual(found['source_sha256'], ref['source_sha256'])
        self.assertGreater(found['matches'][0]['match_offset'], 64000)
        with patch.object(outputs, 'read_text', side_effect=AssertionError('Index must not open full output')):
            index = self.read(call_id='')
        self.assertIn(self.call, index['content'])
        self.assertNotIn('MIDDLE_MARKER', index['content'])

    def test_save_and_read_require_current_chat_provider_model_and_assistant(self):
        other = self.store.create_chat(self.project['id'], 'fixture', 'model')['id']
        user = self.store.add_message(self.chat, 'user', 'user', provider='fixture', model='model')['id']
        for changed in ({'chat_id': other}, {'provider': 'other'}, {'model': 'other'},
                        {'message_id': user}, {'message_id': 'f' * 32}, {'call_id': ''},
                        {'message_id': '../escape'}):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                self.save(**changed)
        self.assertFalse((self.store.data_dir / 'tool-output').exists())
        ref = self.save(); self.ledger(ref)
        for changed in ({'chat_id': other}, {'provider': 'other'}, {'model': 'other'}, {'call_id': 'unknown'}):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                self.read(**changed)

    def test_missing_modified_and_forged_source_fail_instead_of_returning_preview(self):
        ref = self.save(); self.ledger(ref)
        original = self.path().read_bytes()
        self.path().write_bytes(original[:-1] + b'!')
        with self.assertRaisesRegex(ValueError, '变化'):
            self.read()
        self.path().unlink()
        with self.assertRaisesRegex(ValueError, '缺失'):
            self.read()
        self.path().write_bytes(original)
        for change in ({'message_id': 'f' * 32}, {'call_id': 'other'}, {'source_sha256': '0' * 64},
                       {'stored_bytes': ref['stored_bytes'] + 1}, {'total_chars': ref['total_chars'] - 1},
                       {'path': str(self.root / 'unrelated')}):
            self.ledger({**ref, **change})
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.read()

    def test_plugin_fields_do_not_trigger_file_read_and_duplicate_calls_are_rejected(self):
        ref = self.save(); self.ledger(ref, name='plugin_document_read')
        with patch.object(outputs, 'read_text', side_effect=AssertionError('Plugin cannot dereference')):
            self.assertIn('small preview', self.read()['content'])
        self.ledger(ref)
        with self.store._connection() as db:
            payload = json.loads(db.execute('SELECT payload FROM message_tools WHERE message_id=?',
                                             (self.message,)).fetchone()[0])
        self.store.save_tools(self.message, payload * 2)
        with self.assertRaisesRegex(ValueError, '唯一'):
            self.read()

    def test_idempotent_save_never_overwrites_different_existing_output(self):
        ref = self.save()
        self.assertEqual(self.save(), ref)
        before = self.path().read_bytes()
        with self.assertRaisesRegex(ValueError, '未覆盖'):
            self.save({'stdout': 'different'})
        self.assertEqual(self.path().read_bytes(), before)
        self.assertEqual([p.name for p in self.path().parent.iterdir()], [self.path().name])

    def test_file_and_message_quotas_fail_without_new_ref_or_touching_old_output(self):
        self.assertEqual(outputs.MAX_OUTPUT_BYTES, 32 * 1024 * 1024)
        self.assertEqual(outputs.MAX_MESSAGE_BYTES, 128 * 1024 * 1024)
        with patch.object(outputs, 'MAX_OUTPUT_BYTES', 64), self.assertRaises(ValueError):
            self.save()
        self.assertFalse((self.store.data_dir / 'tool-output').exists())
        ref = self.save({'stdout': 'old'})
        original = self.path().read_bytes()
        with patch.object(outputs, 'MAX_MESSAGE_BYTES', len(original) + 10), self.assertRaises(ValueError):
            self.save({'stdout': 'second output'}, call_id='second')
        self.assertEqual(self.path().read_bytes(), original)
        self.assertFalse(self.path(call='second').exists())
        self.assertEqual(self.save({'stdout': 'old'}), ref)

    def test_write_failure_cleans_only_own_temporary_and_keeps_original_artifacts(self):
        self.save({'stdout': 'old'})
        original = self.path().read_bytes()
        with patch.object(outputs.os, 'fsync', side_effect=OSError('SENSITIVE_LOCAL_PATH')), \
             self.assertRaises(ValueError) as caught:
            self.save({'stdout': 'new'}, call_id='second')
        self.assertNotIn('SENSITIVE_LOCAL_PATH', str(caught.exception))
        self.assertEqual(self.path().read_bytes(), original)
        self.assertEqual([p.name for p in self.path().parent.iterdir()], [self.path().name])
        lock = self.path().parent / '.write-lock'; lock.write_text('unknown lock', encoding='utf-8')
        with self.assertRaises(ValueError):
            self.save({'stdout': 'new'}, call_id='second')
        self.assertEqual(lock.read_text(encoding='utf-8'), 'unknown lock')

    def test_exclusive_publish_does_not_overwrite_unknown_racing_target(self):
        real_link = os.link
        def conflict(source, destination):
            Path(destination).write_text('unknown original', encoding='utf-8')
            return real_link(source, destination)
        with patch.object(outputs.os, 'link', side_effect=conflict), self.assertRaises(ValueError):
            self.save({'stdout': 'new'})
        self.assertEqual(self.path().read_text(encoding='utf-8'), 'unknown original')
        self.assertEqual([p.name for p in self.path().parent.iterdir()], [self.path().name])

    def test_credentials_are_redacted_before_json_escaping_and_file_hashing(self):
        secrets = ['SyntheticPasswordValue123456', 'sk-SYNTHETICNOTAREALKEY1234567890']
        value = {'stdout': '{"password": "' + secrets[0] + '"}\n' + secrets[1],
                 'stderr': 'visible', 'nested': {'access_token': 'HIDDEN_TOKEN_VALUE'}}
        before = copy.deepcopy(value)
        ref = self.save(value); self.ledger(ref)
        raw = self.path().read_text(encoding='utf-8')
        for secret in secrets + ['HIDDEN_TOKEN_VALUE']:
            self.assertNotIn(secret, raw)
            self.assertNotIn(secret, self.read()['content'])
        self.assertEqual(value, before)
        self.assertEqual(ref['source_sha256'], hashlib.sha256(raw.encode()).hexdigest())

    def test_saved_capture_incompleteness_is_preserved_and_ledger_reference_wins_native_preview(self):
        value = {'stdout': 'retained source', 'output_capture': {'complete': False,
                 'streams': {'stdout': {'limit_reached': True, 'captured_bytes': 15, 'total_bytes': 100}}}}
        ref = self.save(value); self.ledger(ref)
        state = {'provider': 'fixture', 'model': 'model', 'protocol': 'chat_completions',
                 'base_url': 'https://synthetic.invalid', 'trace': [
            {'role': 'assistant', 'content': None, 'tool_calls': [{'id': self.call, 'type': 'function',
                'function': {'name': 'run_command', 'arguments': '{}'}}]},
            {'role': 'tool', 'tool_call_id': self.call, 'content': '{"ok":true,"result":"native preview"}'},
            {'role': 'assistant', 'content': 'done'}]}
        self.store.save_native_state(self.message, state)
        read = json.loads(self.read()['content'])
        self.assertEqual(read, value)
        self.assertFalse(read['output_capture']['complete'])
        self.assertTrue(read['output_capture']['streams']['stdout']['limit_reached'])

    def test_invalid_json_and_reference_input_have_no_file_side_effects(self):
        for value in ({'stdout': float('nan')}, {'output_evidence': {}}, ['not an object']):
            with self.subTest(value=value), self.assertRaises((ValueError, TypeError)):
                self.save(value)
        self.assertFalse((self.store.data_dir / 'tool-output').exists())
        for reference in ({}, {'kind': 'command_output'}, {'path': '../escape'}):
            with self.assertRaises(ValueError):
                outputs.read_text(self.store.data_dir, self.message, self.call, reference)

    def test_reparse_metadata_and_directory_checks_reject_before_publishing(self):
        self.assertFalse(outputs._ordinary(SimpleNamespace(st_mode=stat.S_IFDIR,
            st_file_attributes=outputs._REPARSE), directory=True))
        self.assertFalse(outputs._ordinary(SimpleNamespace(st_mode=stat.S_IFREG,
            st_file_attributes=outputs._REPARSE)))
        root = self.store.data_dir / 'tool-output'; root.mkdir()
        original_lstat = Path.lstat
        def changed_info(path, *args, **kwargs):
            info = original_lstat(path, *args, **kwargs)
            if path == root:
                return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=outputs._REPARSE)
            return info
        with patch.object(Path, 'lstat', changed_info), self.assertRaises(ValueError):
            self.save({'stdout': 'must not escape'})
        self.assertEqual(list(root.iterdir()), [])

    def test_existing_symlink_directory_is_rejected_when_host_supports_fixture(self):
        target = self.root / 'outside'; target.mkdir()
        link = self.store.data_dir / 'tool-output'
        try:
            os.symlink(target, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('Host does not allow creating a synthetic directory symlink.')
        with self.assertRaises(ValueError):
            self.save({'stdout': 'must not escape'})
        self.assertEqual(list(target.iterdir()), [])

    def test_native_only_saved_reference_resolves_the_same_visible_source(self):
        ref = self.save({'stdout': 'native-only original source'})
        payload = json.dumps({'ok': True, 'result': {'stdout': 'preview', 'output_evidence': ref}})
        state = {'provider': 'fixture', 'model': 'model', 'protocol': 'anthropic',
                 'base_url': 'https://synthetic.invalid', 'trace': [
            {'role': 'assistant', 'content': [
                {'type': 'thinking', 'thinking': 'PRIVATE_NATIVE_ONLY', 'signature': 'PRIVATE_SIGNATURE'},
                {'type': 'tool_use', 'id': self.call, 'name': 'run_command', 'input': {}}]},
            {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': self.call, 'content': payload}]},
            {'role': 'assistant', 'content': [{'type': 'text', 'text': 'done'}]}]}
        self.store.save_native_state(self.message, state)
        found = self.read()
        self.assertEqual(json.loads(found['content']), {'stdout': 'native-only original source'})
        self.assertNotIn('PRIVATE_', found['content'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
