"""Single-attempt worker contracts; temporary provider config and synthetic replies."""
from pathlib import Path
import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import handoff_worker as worker
import providers
import transport


SUMMARY = {'schema_version': 1, 'items': []}


def reply(protocol, text, *, usage=True, incomplete=False, tool=False):
    if protocol == 'anthropic':
        value = {'type': 'message', 'id': 'synthetic', 'role': 'assistant', 'model': 'exact-fixture',
                 'content': [{'type': 'tool_use', 'id': 'tool-1', 'name': 'read_file', 'input': {}}] if tool else [{'type': 'text', 'text': text}],
                 'stop_reason': 'max_tokens' if incomplete else 'tool_use' if tool else 'end_turn'}
        if usage:
            value['usage'] = {'input_tokens': 7, 'output_tokens': 4, 'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 0}
    elif protocol == 'responses':
        value = {'id': 'synthetic', 'status': 'incomplete' if incomplete else 'completed', 'model': 'exact-fixture',
                 'output': [{'type': 'function_call', 'id': 'fc-1', 'call_id': 'call-1', 'name': 'read_file', 'arguments': '{}'}] if tool else
                           [{'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': text}]}]}
        if usage:
            value['usage'] = {'input_tokens': 7, 'output_tokens': 4}
    else:
        message = {'role': 'assistant', 'content': text}
        if tool:
            message['tool_calls'] = [{'id': 'call-1', 'type': 'function', 'function': {'name': 'read_file', 'arguments': '{}'}}]
        value = {'id': 'synthetic', 'model': 'exact-fixture', 'choices': [{'message': message,
                 'finish_reason': 'length' if incomplete else 'tool_calls' if tool else 'stop'}]}
        if usage:
            value['usage'] = {'prompt_tokens': 7, 'completion_tokens': 4}
    return 'json', value


class HandoffWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-handoff-worker-')
        self.data = Path(self.temp.name)
        providers.configure(self.data)
        self.configure('chat_completions')

    def tearDown(self):
        self.temp.cleanup()

    def configure(self, protocol, **extra):
        providers.save_provider({'id': 'fixture', 'label': 'Synthetic fixture', 'protocol': protocol,
            'base_url': 'http://127.0.0.1:9', 'model': 'exact-fixture', 'models': ['exact-fixture'],
            'auth': {'mode': 'none'}, 'retry_count': 4, 'timeout_seconds': 5,
            'max_output_tokens': 1024, **extra})

    def request(self):
        return {'data_dir': str(self.data), 'provider': 'fixture', 'model': 'exact-fixture',
                'source_fingerprint': worker.source_fingerprint('fixture', 'exact-fixture'),
                'model_input': 'Synthetic public source material.'}

    def test_three_protocols_tools_free_exact_model_and_effective_output_limit(self):
        for protocol in ('chat_completions', 'anthropic', 'responses'):
            with self.subTest(protocol=protocol):
                self.configure(protocol)
                before = providers.get_provider('fixture')
                with patch.object(transport, '_request', return_value=reply(protocol, json.dumps(SUMMARY))) as call:
                    result = worker.run(self.request())
                self.assertTrue(result['ok'], result)
                self.assertEqual(call.call_count, 1)
                payload = call.call_args.args[2]
                self.assertNotIn('tools', payload)
                self.assertNotIn('functions', payload)
                self.assertEqual(payload['model'], 'exact-fixture')
                self.assertEqual(payload.get('max_tokens', payload.get('max_output_tokens')), 1024)
                self.assertEqual(providers.get_provider('fixture'), before)
                self.assertEqual(result['usage_state'], 'reported')

    def test_missing_usage_is_unknown(self):
        with patch.object(transport, '_request', return_value=reply('chat_completions', json.dumps(SUMMARY), usage=False)):
            result = worker.run(self.request())
        self.assertTrue(result['ok'])
        self.assertEqual(result['usage_state'], 'unknown')
        self.assertIsNone(result['usage_summary']['input_tokens'])
        self.assertIsNone(result['usage_summary']['output_tokens'])

    def test_explicit_amount_survives_invalid_summary_without_extra_fields(self):
        for protocol in ('anthropic', 'responses', 'chat_completions'):
            self.configure(protocol)
            kind, payload = reply(protocol, 'not a summary')
            payload['usage']['confirmed_cost'] = {'amount': .42, 'currency': 'CNY', 'opaque': 'PRIVATE_CANARY'}
            with self.subTest(protocol=protocol), patch.object(transport, '_request', return_value=(kind, payload)):
                result = worker.run(self.request())
                self.assertFalse(result['ok'])
                self.assertEqual(result['usage']['confirmed_cost'], {'amount': .42, 'currency': 'CNY'})
                self.assertNotIn('PRIVATE_CANARY', json.dumps(result))

    def test_output_cap_32768_respects_smaller_source_and_effective_model_override(self):
        for configured, expected in ((8192, 8192), (24000, 24000), (32768, 32768), (65536, 32768), (0, 32000)):
            with self.subTest(configured=configured):
                self.configure('chat_completions', max_output_tokens=configured)
                with patch.object(transport, '_request', return_value=reply('chat_completions', json.dumps(SUMMARY))) as call:
                    result = worker.run(self.request())
                self.assertTrue(result['ok'], result)
                self.assertEqual(call.call_args.args[2]['max_tokens'], expected)
                self.assertEqual(result['diagnostics']['output_budget'], expected)
        self.configure('chat_completions', max_output_tokens=65536,
                       model_overrides={'exact-fixture': {'max_output_tokens': 16000}})
        with patch.object(transport, '_request', return_value=reply('chat_completions', json.dumps(SUMMARY))) as call:
            result = worker.run(self.request())
        self.assertEqual(call.call_args.args[2]['max_tokens'], 16000)
        self.assertEqual(result['diagnostics']['output_budget'], 16000)

    def test_exhausted_reasoning_preserves_usage_and_safe_failure_diagnostics(self):
        self.configure('chat_completions', max_output_tokens=8192,
                       options={'thinking': {'type': 'enabled'}, 'reasoning_effort': 'high'})
        kind, payload = reply('chat_completions', '', incomplete=True)
        payload['choices'][0]['message']['reasoning_content'] = 'PRIVATE_THINKING_MUST_NOT_LEAK'
        payload['usage'] = {'prompt_tokens': 7893, 'completion_tokens': 8192,
                            'completion_tokens_details': {'reasoning_tokens': 8192}}
        with patch.object(transport, '_request', return_value=(kind, payload)) as call:
            result = worker.run(self.request())
        self.assertFalse(result['ok'])
        self.assertEqual(call.call_count, 1)
        self.assertEqual(result['diagnostics'], {'status': 'incomplete', 'stop_reason': 'length',
                          'visible_text_chars': 0, 'output_budget': 8192})
        self.assertEqual(result['usage_summary']['input_tokens'], 7893)
        self.assertEqual(result['usage_summary']['output_tokens'], 8192)
        self.assertEqual(result['usage']['completion_tokens_details']['reasoning_tokens'], 8192)
        self.assertNotIn('PRIVATE_THINKING_MUST_NOT_LEAK', json.dumps(result))

    def test_diagnostics_discard_free_text_thinking_and_invalid_numbers(self):
        result = worker.safe_diagnostics({'status': 'PRIVATE_STATUS', 'stop_reason': 'PRIVATE_STOP',
            'visible_text_chars': True, 'output_budget': 32769, 'thinking': 'PRIVATE_THINKING'})
        self.assertEqual(result, {'status': 'unknown', 'stop_reason': 'unknown',
                          'visible_text_chars': None, 'output_budget': None})

    def test_failure_stdout_protocol_is_utf8_even_with_legacy_console_encoding(self):
        process = subprocess.run([sys.executable, '-B', str(mw_paths.module_file('handoff_worker'))],
            input=b'{}', stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5,
            env=dict(os.environ, PYTHONIOENCODING='cp1252'),
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.assertEqual(process.returncode, 1)
        answer = json.loads(process.stdout.decode('utf-8'))
        self.assertFalse(answer['ok'])
        self.assertEqual(answer['usage_state'], 'unknown')
        self.assertEqual(answer['diagnostics']['status'], 'unknown')

    def test_empty_and_network_errors_never_retry_even_provider_retries_enabled(self):
        for output in (reply('chat_completions', ''), OSError('secret synthetic detail')):
            with self.subTest(output=type(output).__name__):
                options = {'side_effect': output} if isinstance(output, Exception) else {'return_value': output}
                with patch.object(transport, '_request', **options) as call:
                    result = worker.run(self.request())
                self.assertFalse(result['ok'])
                self.assertEqual(call.call_count, 1)
                self.assertNotIn('secret synthetic', json.dumps(result))

    def test_tool_and_incomplete_outputs_rejected_without_execution(self):
        for protocol in ('chat_completions', 'anthropic', 'responses'):
            self.configure(protocol)
            for flags in ({'tool': True}, {'incomplete': True}):
                with self.subTest(protocol=protocol, flags=flags), patch.object(transport, '_request',
                        return_value=reply(protocol, json.dumps(SUMMARY), **flags)) as call:
                    result = worker.run(self.request())
                    self.assertFalse(result['ok'])
                    self.assertEqual(call.call_count, 1)

    def test_changed_source_preflight_sends_nothing(self):
        request = self.request()
        self.configure('chat_completions', max_output_tokens=2048)
        with patch.object(transport, '_request') as call:
            result = worker.run(request)
        self.assertFalse(result['ok'])
        call.assert_not_called()

    def test_source_change_during_response_rejects_but_preserves_usage(self):
        def changed(*args, **kwargs):
            self.configure('chat_completions', max_output_tokens=2048)
            return reply('chat_completions', json.dumps(SUMMARY))
        with patch.object(transport, '_request', side_effect=changed) as call:
            result = worker.run(self.request())
        self.assertFalse(result['ok'])
        self.assertEqual(result['usage_state'], 'reported')
        self.assertEqual(call.call_count, 1)

    def test_final_request_budget_includes_system_and_encoding(self):
        self.configure('chat_completions', context_window_tokens=4096)
        request = self.request()
        request['model_input'] = '\\"\n' * 3000
        with patch.object(transport, '_request') as call:
            result = worker.run(request)
        self.assertFalse(result['ok'])
        call.assert_not_called()

    def test_oversized_input_and_output_fail_boundedly(self):
        # A source that configures a legacy character budget keeps the character bound.
        self.configure('chat_completions', context_chars=20000)
        request = self.request()
        request['model_input'] = 'x' * 120001
        with patch.object(transport, '_request') as call:
            result = worker.run(request)
        self.assertFalse(result['ok'])
        call.assert_not_called()
        # Unregistered window: the long-context assumption bounds tokens (2026-12-06).
        self.configure('chat_completions')
        request = self.request()
        request['model_input'] = '中文' * 60000  # about 150K estimated tokens, over the assumed 128K
        with patch.object(transport, '_request') as call:
            result = worker.run(request)
        self.assertFalse(result['ok'])
        call.assert_not_called()
        with patch.object(transport, '_request', return_value=reply('chat_completions', 'x' * 30001)):
            result = worker.run(self.request())
        self.assertFalse(result['ok'])
        self.assertLess(len(json.dumps(result)), 3000)

    def test_single_services_enforces_at_most_one_request_and_no_tools(self):
        services = worker._SingleRequestServices(self.request())
        item = providers.get_provider('fixture')
        with patch.object(transport, '_request', return_value=reply('chat_completions', '{}')) as call:
            with self.assertRaises(ValueError):
                services.request(item, '/v1/chat/completions', {'model': 'exact-fixture', 'tools': []}, key='')
            services.request(item, '/v1/chat/completions', {'model': 'exact-fixture'}, key='')
            with self.assertRaises(ValueError):
                services.request(item, '/v1/chat/completions', {'model': 'exact-fixture'}, key='')
        self.assertEqual(call.call_count, 1)


if __name__ == '__main__':
    unittest.main()
