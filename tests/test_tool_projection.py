"""A2 full-result preservation and bounded projection, using synthetic data only."""
from __future__ import annotations

import contextlib
import copy
import hashlib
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
import tool_projection
from work_plugins import _redact
from context_state import safe_text
from ai_platform.agent_runtime.tool_batch import ToolBatchHooks, run_tool_batch


class ToolProjectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-full-result-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / 'project'; self.project.mkdir()
        self.store = Store(self.root / 'data')
        project = self.store.add_project('Synthetic projection', self.project)
        self.chat = self.store.create_chat(project['id'], 'fixture', 'model')['id']
        user = self.store.add_message(self.chat, 'user', 'Read synthetic evidence.', provider='fixture', model='model')
        self.message = self.store.add_message(self.chat, 'assistant', '', provider='fixture', model='model', status='pending')['id']
        guard = patch.object(local_settings, 'tool_services_dir', return_value=self.root / 'services')
        guard.start(); self.addCleanup(guard.stop)
        self.tools = NativeTools({'workspace': str(self.project), 'data_dir': str(self.store.data_dir),
            'project_id': project['id'], 'chat_id': self.chat, 'source_message_id': user['id'],
            'assistant_message_id': self.message, 'provider': 'fixture', 'model': 'model',
            'run_id': 'projection-fixture', 'mode': 'full', 'messages': []})
        self.addCleanup(self.tools.close)
        self.call = 'full-result-中文'

    def output_path(self, call=None):
        return self.store.data_dir / 'tool-output' / self.message / (
            hashlib.sha256((self.call if call is None else call).encode('utf-8')).hexdigest() + '.txt')

    def payload(self, text=None, *, ok=True):
        return {'ok': ok, 'result': {'content': text if text is not None else
            'BEGIN_' + '甲"\\😀\n' * 70000 + '_MIDDLE_SENTINEL_43_' + 'z' * 1000 + '_END'},
            'evidence': {'message_id': self.message, 'call_id': self.call}}

    def record(self, payload, name='fetch_url', call=None, arguments=None):
        self.tools.record_tool_receipt(name, {} if arguments is None else arguments,
                                       payload, self.call if call is None else call)
        return payload

    def read_all(self, call=None, sha=''):
        offset, chunks, pages = 0, [], 0
        while True:
            page = self.tools.history_evidence(self.message, self.call if call is None else call,
                                              offset, 16000, sha)
            chunks.append(page['content']); pages += 1
            if not sha: sha = page['source_sha256']
            self.assertEqual(page['source_sha256'], sha)
            if page['next_offset'] is None:
                break
            offset = page['next_offset']
        return ''.join(chunks), pages, sha

    def native_state(self, content):
        return {'provider': 'fixture', 'model': 'model', 'protocol': 'chat_completions',
            'base_url': 'https://synthetic.invalid', 'trace': [
                {'role': 'assistant', 'content': None, 'tool_calls': [{'id': self.call, 'type': 'function',
                    'function': {'name': 'fetch_url', 'arguments': '{}'}}]},
                {'role': 'tool', 'tool_call_id': self.call, 'content': content},
                {'role': 'assistant', 'content': 'done'}]}

    def test_result_above_ledger_limit_has_full_hashed_paged_readback(self):
        original = self.payload()
        expected = safe_text(json.dumps(_redact(original), ensure_ascii=False, allow_nan=False))
        self.assertGreater(len(expected), 300000)
        projected = self.record(copy.deepcopy(original))
        self.assertTrue(projected['truncated'])
        self.assertLessEqual(len(json.dumps(projected, ensure_ascii=False)), tool_projection.MAX_PREVIEW_CHARS)
        text, pages, sha = self.read_all(sha=projected['full_result_evidence']['source_sha256'])
        self.assertEqual(text, expected)
        self.assertEqual(json.loads(text), original)
        self.assertGreater(pages, 20)
        self.assertEqual(sha, hashlib.sha256(text.encode('utf-8')).hexdigest())
        hit = self.tools.history_evidence_find(self.message, '_MIDDLE_SENTINEL_43_', self.call)
        located = self.tools.history_evidence(**hit['matches'][0]['read_arguments'])
        self.assertIn('_MIDDLE_SENTINEL_43_', located['content'])
        self.assertEqual(located['source_sha256'], sha)

    def test_missing_or_tampered_file_never_returns_preview_as_original(self):
        self.record(self.payload())
        path = self.output_path(); original = path.read_bytes()
        path.write_bytes(original[:-1] + b'!')
        with self.assertRaisesRegex(ValueError, '变化'):
            self.tools.history_evidence(self.message, self.call)
        path.unlink()
        with self.assertRaisesRegex(ValueError, '缺失'):
            self.tools.history_evidence(self.message, self.call)

    def test_readback_remains_bound_to_chat_provider_model_and_call(self):
        self.record(self.payload())
        other = self.store.create_chat(self.tools.project_id, 'fixture', 'model')['id']
        for chat, provider, model, call in ((other, 'fixture', 'model', self.call),
                (self.chat, 'other', 'model', self.call), (self.chat, 'fixture', 'other', self.call),
                (self.chat, 'fixture', 'model', 'different-call')):
            with self.subTest(binding=(chat, provider, model, call)), self.assertRaises(ValueError):
                self.store.get_history_evidence(chat, provider, model, self.message, call)

    def test_preview_error_metadata_and_heavily_escaped_text_are_bounded_and_redacted(self):
        secret = 'sk-SYNTHETICNOTAREALKEY1234567890'
        self.call = '\x01"\\' * 90
        original = self.payload('\x02"\\\n' * 100000, ok=False)
        original['error'] = {'code': 'synthetic_failure', 'message': '\x03' * 50000 + secret}
        original['result'].update(path=secret, isError=True)
        projected = self.record(original)
        wire = json.dumps(projected, ensure_ascii=False)
        self.assertLessEqual(len(wire), tool_projection.MAX_PREVIEW_CHARS)
        self.assertFalse(projected['ok'])
        self.assertEqual(projected['error']['code'], 'synthetic_failure')
        self.assertTrue(projected['result_metadata']['isError'])
        self.assertNotIn(secret, wire)
        self.assertNotIn(secret, self.output_path().read_text(encoding='utf-8'))
        self.assertIn('full_result_evidence', projected)

    def test_wrapped_mcp_business_failure_keeps_failure_state_and_full_inner_content(self):
        inner = {'isError': True, 'content': [{'type': 'text', 'text': 'Synthetic failure ' * 30000}]}
        payload = {'ok': False, 'result': {'tool': 'plugin_call', 'pack': 'extensions', 'isError': True, 'result': inner}}
        projected = self.record(payload, name='toolbox_call')
        self.assertFalse(projected['ok'])
        self.assertTrue(projected['result_metadata']['isError'])
        self.assertEqual(projected['result_metadata']['tool'], 'plugin_call')
        text, _, _ = self.read_all()
        self.assertEqual(json.loads(text)['result']['result'], inner)
        ledger = self.tools.tool_ledger[-1]
        self.assertEqual(ledger['status'], 'error')

    def test_save_failure_stops_batch_without_reexecuting_or_returning_success(self):
        executed, events = [], []
        def execute(call):
            executed.append(call['id'])
            return {'content': 'already executed ' * 25000}
        hooks = ToolBatchHooks(begin_batch=lambda: None, before_group=lambda: None,
            parallel_ready=lambda: False, measure_group=lambda batch: contextlib.nullcontext({}),
            execute=execute, read_pair=lambda batch: [], remember=lambda *args: None,
            persist=self.tools.record_tool_receipt, emit=lambda event, **values: events.append((event, values)),
            track_failure=lambda *args: None, render=lambda payload: json.dumps(payload),
            record_readback=lambda *args: None, evidence_message_id=self.message)
        with patch.object(self.tools.store, 'save_command_output', side_effect=ValueError('Synthetic storage failure')):
            with self.assertRaises(ToolError) as caught:
                run_tool_batch([{'id': self.call, 'name': 'fetch_url', 'arguments': {}}], hooks=hooks)
        self.assertEqual(caught.exception.code, 'evidence_save')
        self.assertEqual(executed, [self.call])
        terminal = [event for _, event in events if event.get('status') != 'running']
        self.assertEqual(len(terminal), 1)
        self.assertEqual(terminal[0]['status'], 'error')
        self.assertFalse(terminal[0]['result']['ok'])
        self.assertTrue(terminal[0]['result']['tool_execution_ok'])
        self.assertFalse(terminal[0]['result'].get('evidence_saved', True))
        self.assertLess(len(json.dumps(terminal[0]['result'], ensure_ascii=False)), 2000)
        self.assertFalse(self.output_path().exists())

    def test_ledger_failure_after_archive_is_bounded_and_does_not_claim_saved_receipt(self):
        payload = self.payload()
        with patch.object(self.tools.store, 'save_tools', side_effect=ValueError('Synthetic ledger failure')):
            with self.assertRaises(ToolError) as caught:
                self.record(payload)
        self.assertEqual(caught.exception.code, 'evidence_save')
        self.assertTrue(self.output_path().exists())
        self.assertFalse(payload['ok'])
        self.assertFalse(payload['evidence_saved'])
        self.assertNotIn('full_result_evidence', payload)
        self.assertLess(len(json.dumps(payload, ensure_ascii=False)), 2000)

    def test_file_read_delivers_full_rule_attachment_above_generic_preview_threshold(self):
        sub = self.project / 'sub'; sub.mkdir()
        # Fits the full rule-attachment character limit, but JSON escaping
        # takes the delivered envelope over the new model-preview threshold.
        rules = 'rule start\n' + '"\\\n' * 3500 + 'rule end\n'
        (sub / 'AGENTS.md').write_bytes(rules.encode('utf-8'))
        (sub / 'source.txt').write_text('source', encoding='utf-8')
        self.tools.begin_rule_batch()
        result = self.tools.call_bound('read_file', {'path': 'sub/source.txt'}, self.call)
        self.assertIn('applicable_rules', result)
        projected = self.record({'ok': True, 'result': result}, name='read_file')
        self.assertNotIn('full_result_evidence', projected)
        self.assertEqual(projected['result']['applicable_rules'][0]['content'], rules)
        self.tools.complete_rule_batch()
        self.tools.call_bound('write_file', {'path': 'sub/out.txt', 'content': 'done'}, 'allowed-write')
        self.assertEqual((sub / 'out.txt').read_text(encoding='utf-8'), 'done')

    def test_large_rule_pages_authorize_only_after_complete_version_delivered(self):
        sub = self.project / 'sub'; sub.mkdir()
        rules = 'rule start\n' + '"\\\n' * 18000 + 'rule end\n'
        path = sub / 'AGENTS.md'; path.write_bytes(rules.encode('utf-8'))
        offset, page_index = 0, 0
        while True:
            page_index += 1
            self.tools.begin_rule_batch()
            result = self.tools.call_bound('read_file', {'path': 'sub/AGENTS.md', 'offset': offset,
                'max_bytes': 65536}, 'rule-page-' + str(page_index))
            view = self.record({'ok': True, 'result': result}, name='read_file', call='rule-page-' + str(page_index))
            self.assertNotIn('full_result_evidence', view)
            self.assertNotIn(str(path), self.tools._rules_seen)
            self.tools.complete_rule_batch()
            if not result['truncated']: break
            self.assertNotIn(str(path), self.tools._rules_seen)
            offset = result['next_offset']
        self.assertGreater(page_index, 1)
        self.assertEqual(self.tools._rules_seen[str(path)], hashlib.sha256(path.read_bytes()).hexdigest())
        self.tools.call_bound('write_file', {'path': 'sub/out.txt', 'content': 'done'}, 'allowed-write')
        self.assertEqual((sub / 'out.txt').read_text(encoding='utf-8'), 'done')

    def test_existing_command_output_is_not_archived_again_under_same_call(self):
        result = {'stdout': 'command source ' * 25000, 'stderr': '', 'exit_code': 0}
        reference = self.store.save_command_output(self.chat, 'fixture', 'model', self.message, self.call, result)
        before = self.output_path().read_bytes()
        payload = {'ok': True, 'result': {'stdout': 'large synthetic preview ' * 1500,
                    'output_evidence': reference, 'exit_code': 0}}
        with patch.object(self.tools.store, 'save_command_output', side_effect=AssertionError('Must not archive twice')):
            self.record(payload, name='run_command')
        self.assertEqual(self.output_path().read_bytes(), before)
        text, _, _ = self.read_all()
        self.assertEqual(json.loads(text), result)

    def test_host_ledger_reference_wins_over_native_unmarked_preview(self):
        original = self.payload()
        self.record(copy.deepcopy(original))
        self.store.save_native_state(self.message, self.native_state('{"ok":true,"result":"native preview"}'))
        text, _, _ = self.read_all()
        self.assertEqual(json.loads(text), original)
        self.output_path().unlink()
        with self.assertRaisesRegex(ValueError, '缺失'):
            self.tools.history_evidence(self.message, self.call)

    def test_native_only_reference_resolves_full_source_and_rejects_missing_file(self):
        original = self.payload()
        projected = self.record(copy.deepcopy(original))
        self.store.save_native_state(self.message, self.native_state(json.dumps(projected, ensure_ascii=False)))
        with self.store._connection() as db:
            db.execute('DELETE FROM message_tools WHERE message_id=?', (self.message,))
        text, _, _ = self.read_all()
        self.assertEqual(json.loads(text), original)
        self.output_path().unlink()
        with self.assertRaisesRegex(ValueError, '缺失'):
            self.tools.history_evidence(self.message, self.call)


if __name__ == '__main__':
    unittest.main()
