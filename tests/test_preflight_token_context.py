"""Compare host preflight with actual worker assembly; no model or network I/O."""
import contextlib
import copy
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import native_tools
import providers
import request_budget
import server
import transport
import worker
from store import Store


class PreflightTokenContextTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='mw-preflight-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project_path = self.root / 'project'
        self.project_path.mkdir()
        (self.project_path / 'AGENTS.md').write_text('PROJECT_RULE_CANARY: preserve original evidence.', encoding='utf-8')
        rules = self.root / 'rules'
        rules.mkdir()
        (rules / 'test.md').write_text('GLOBAL_RULE_CANARY: verify changed behavior.', encoding='utf-8')
        rules_patch = patch.object(worker, 'RULES_DIR', rules)
        rules_patch.start()
        self.addCleanup(rules_patch.stop)
        self.store = Store(self.root / 'data')
        self.project = self.store.add_project('Synthetic', self.project_path)
        self.chat = self.store.create_chat(self.project['id'], 'fixture', 'exact')
        user = self.store.add_message(self.chat['id'], 'user', 'CURRENT_USER', 'fixture', 'exact')
        reply = self.store.add_message(self.chat['id'], 'assistant', '', 'fixture', 'exact', status='pending')
        self.request = worker.checked_request({'provider': 'fixture', 'model': 'exact',
            'workspace': str(self.project_path), 'data_dir': str(self.store.data_dir),
            'run_id': 'a' * 32, 'project_id': self.project['id'], 'chat_id': self.chat['id'],
            'source_message_id': user['id'], 'assistant_message_id': reply['id'],
            'system': 'Original system reference.', 'turn_context': 'CURRENT_TURN_REFERENCE',
            'messages': [{'role': 'user', 'content': 'CURRENT_USER'}], 'native_turns': [],
            'mode': 'full', 'interactive': True, 'delegation_enabled': True,
            'delegation_depth': 0, 'delegation_protocol_version': 2,
            'max_tokens': 4096, 'max_steps': 2, 'auto_handoff_enabled': False})
        self.app = object.__new__(server.Workbench)
        self.app.store = self.store

    def provider(self, protocol):
        return providers.normalize({'id': 'fixture', 'label': 'Synthetic', 'protocol': protocol,
            'base_url': 'https://synthetic.invalid', 'model': 'exact', 'models': ['exact'],
            'auth': {'mode': 'none'}, 'context_window_tokens': 1000000, 'max_output_tokens': 4096,
            'prompt_cache': 'anthropic_5m' if protocol == 'anthropic' else 'off'})

    def context(self, request):
        return {**{key: request[key] for key in ('messages', 'system', 'turn_context', 'native_turns')},
                'omitted_messages': 0, 'omitted_uncovered_messages': 0}

    def actual_worker_payload(self, request):
        captured = []
        class Session:
            def __init__(self, **kwargs):
                native = transport.AgentSession(**kwargs)
                captured.append(native._payload(native._wire_history)[1])
            def step(self, **kwargs):
                return {'status': 'complete', 'text': 'Synthetic result', 'calls': []}
        with patch.object(worker.transport, 'configure'), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(worker.run(copy.deepcopy(request), session_factory=Session), 0)
        self.assertEqual(len(captured), 1)
        return captured[0]

    def test_three_protocols_match_actual_worker_with_project_rules_and_delegation(self):
        for protocol in ('anthropic', 'responses', 'chat_completions'):
            with self.subTest(protocol=protocol), patch.object(providers, 'get_provider', return_value=self.provider(protocol)), \
                 patch.object(providers, 'get_key', side_effect=AssertionError('preflight must not read credentials')):
                # Preflight neither creates NativeTools executors nor acknowledges input.
                with patch.object(native_tools.NativeTools, '__init__', side_effect=AssertionError('executor constructed')):
                    pressure = self.app._handoff_pressure(self.context(self.request), self.request)
                payload = self.actual_worker_payload(self.request)
                measured = request_budget.measure(payload)
                self.assertEqual(pressure['input_chars'], measured['request_chars'])
                self.assertEqual(pressure['input_token_estimate'], measured['input_token_estimate'])
                rendered = json.dumps(payload, ensure_ascii=False)
                for marker in ('PROJECT_RULE_CANARY', 'GLOBAL_RULE_CANARY', 'delegation_revise',
                               'CURRENT_TURN_REFERENCE', '按需工具箱'):
                    self.assertIn(marker, rendered)

    def test_queued_human_note_is_counted_without_consuming_delivery(self):
        inbox = self.store.data_dir / 'run-inbox' / self.request['run_id']
        inbox.mkdir(parents=True)
        (inbox / '000001.json').write_text(json.dumps({'id': 'n1', 'text': 'QUEUED_CORRECTION_CANARY'}), encoding='utf-8')
        with patch.object(providers, 'get_provider', return_value=self.provider('anthropic')):
            pressure = self.app._handoff_pressure(self.context(self.request), self.request)
            payload = self.actual_worker_payload(self.request)
        self.assertIn('QUEUED_CORRECTION_CANARY', json.dumps(payload))
        self.assertEqual(pressure['input_token_estimate'], request_budget.measure(payload)['input_token_estimate'])
        self.assertTrue((inbox / '000001.json').exists())

    def test_linked_chats_are_counted_in_all_three_protocols(self):
        source = self.store.create_chat(self.project['id'], 'other', 'other-model', 'Linked reference')
        self.store.add_message(source['id'], 'user', 'LINKED_REFERENCE_CANARY ' * 20)
        self.store.link_chats(self.chat['id'], source['id'])
        for protocol in ('anthropic', 'responses', 'chat_completions'):
            with self.subTest(protocol=protocol), patch.object(providers, 'get_provider', return_value=self.provider(protocol)), \
                 patch.object(providers, 'get_key', side_effect=AssertionError('must not read credentials')):
                with patch.object(native_tools.NativeTools, '__init__', side_effect=AssertionError('executor constructed')):
                    pressure = self.app._handoff_pressure(self.context(self.request), self.request)
                payload = self.actual_worker_payload(self.request)
                measured = request_budget.measure(payload)
                self.assertEqual(pressure['input_chars'], measured['request_chars'])
                self.assertEqual(pressure['input_token_estimate'], measured['input_token_estimate'])
                rendered = json.dumps(payload, ensure_ascii=False)
                self.assertIn('LINKED_REFERENCE_CANARY', rendered)
                self.assertIn(source['id'], rendered)
                self.assertIn('linked_chat_overview', rendered)
                self.assertIn('source_chat_id', rendered)

    def test_preview_linked_tool_catalog_matches_worker_for_each_mode(self):
        source = self.store.create_chat(self.project['id'], 'other', 'other-model')
        self.store.link_chats(self.chat['id'], source['id'])
        for mode in ('full', 'read', 'chat'):
            with self.subTest(mode=mode):
                request = {**self.request, 'mode': mode}
                preview = worker.prompt_tools_preview(request, self.store)
                actual = native_tools.NativeTools(request)
                try:
                    self.assertEqual(preview.linked_sources, actual.linked_sources)
                    self.assertEqual(preview.schemas, actual.schemas)
                    self.assertEqual(worker.first_request_note(request, preview),
                                     worker.first_request_note(request, actual))
                finally:
                    actual.close()

    def test_signed_native_replay_uses_same_prefix_hash_and_is_counted_once(self):
        request = copy.deepcopy(self.request)
        request['messages'] = [{'role': 'user', 'content': 'HISTORICAL_USER'},
                               {'role': 'assistant', 'content': 'PUBLIC_REPLY'},
                               {'role': 'user', 'content': 'CURRENT_USER'}]
        with patch.object(providers, 'get_provider', return_value=self.provider('anthropic')):
            view = worker.prompt_tools_preview(request, self.store)
            schemas, local = worker.session_schema_parts(request, view, interactive=True)
            stable, original = worker.session_system_parts(request, view, local)
            initial = transport.AgentSession('fixture', 'exact', request['messages'][:1],
                stable + '\n\n' + original, tools=schemas, max_tokens=4096, cache_prefix=stable)
            request['native_turns'] = [{'index': 1, 'provider': 'fixture', 'model': 'exact',
                'protocol': 'anthropic', 'base_url': 'https://synthetic.invalid',
                'prefix_hash': initial._prefix_hash(initial.history), 'trace': [{'role': 'assistant',
                    'content': [{'type': 'thinking', 'thinking': 'NATIVE_REASONING_CANARY ' * 3000, 'signature': 'signature'},
                                {'type': 'text', 'text': 'PUBLIC_REPLY'}]}]}]
            pressure = self.app._handoff_pressure(self.context(request), request)
            payload = self.actual_worker_payload(request)
        rendered = json.dumps(payload)
        self.assertEqual(rendered.count('NATIVE_REASONING_CANARY'), 3000)
        self.assertEqual(pressure['input_chars'], request_budget.measure(payload)['request_chars'])
        self.assertEqual(pressure['input_token_estimate'], request_budget.measure(payload)['input_token_estimate'])

    def test_chat_mode_reads_no_project_rules_and_has_no_delegation_schema(self):
        request = {**self.request, 'mode': 'chat', 'delegation_enabled': False}
        with patch.object(providers, 'get_provider', return_value=self.provider('chat_completions')):
            pressure = self.app._handoff_pressure(self.context(request), request)
            payload = self.actual_worker_payload(request)
        rendered = json.dumps(payload)
        self.assertNotIn('PROJECT_RULE_CANARY', rendered)
        self.assertNotIn('GLOBAL_RULE_CANARY', rendered)
        self.assertNotIn('delegation_revise', rendered)
        self.assertEqual(pressure['input_token_estimate'], request_budget.measure(payload)['input_token_estimate'])

    def test_elevated_read_and_development_copy_use_worker_prompt_contract(self):
        copy_path = self.root / 'copy'
        copy_path.mkdir()
        (copy_path / 'AGENTS.md').write_text('COPY_RULE_CANARY: validate this copy.', encoding='utf-8')
        variants = [
            {**self.request, 'elevated': True},
            {**self.request, 'mode': 'read', 'delegation_enabled': False},
            {**self.request, 'workspace': str(copy_path), 'dev_copy': {'copy': str(copy_path),
                'origins': [str(self.project_path)], 'shared_root': str(self.project_path), 'id': 'synthetic-copy'}}]
        for index, request in enumerate(variants):
            with self.subTest(index=index), patch.object(providers, 'get_provider', return_value=self.provider('anthropic')):
                pressure = self.app._handoff_pressure(self.context(request), request)
                payload = self.actual_worker_payload(request)
                self.assertEqual(pressure['input_token_estimate'], request_budget.measure(payload)['input_token_estimate'])
                if index == 2:
                    self.assertIn('COPY_RULE_CANARY', json.dumps(payload))

    def test_worker_accepts_large_low_density_history_within_resource_bound(self):
        text = ' ' * 2100000 + 'task'
        for content in (text, [{'type': 'text', 'text': text}]):
            with self.subTest(blocks=isinstance(content, list)):
                checked = worker.checked_request({**self.request, 'messages': [{'role': 'user', 'content': content}]})
                self.assertEqual(checked['messages'][0]['content'], content)

    def test_worker_resource_bound_is_utf8_bytes(self):
        with patch.object(worker, 'MAX_INPUT', 1024):
            for content in ('汉' * 400, [{'type': 'text', 'text': '汉' * 400}]):
                with self.subTest(blocks=isinstance(content, list)), self.assertRaisesRegex(native_tools.ToolError, '传输资源'):
                    worker.checked_request({**self.request, 'messages': [{'role': 'user', 'content': content}]})


if __name__ == '__main__':
    unittest.main()
