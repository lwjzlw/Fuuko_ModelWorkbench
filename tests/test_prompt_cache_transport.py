"""Offline provider and wire-format checks for opt-in Anthropic prompt caching."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers as registry
import transport

MESSAGES = [{'role': 'user', 'content': 'synthetic task'}]
TOOLS = [{'name': 'read_file', 'description': 'Read synthetic input',
          'parameters': {'type': 'object', 'properties': {'path': {'type': 'string'}}}}]
DONE = ('json', {'stop_reason': 'end_turn', 'content': [{'type': 'text', 'text': 'done'}]})


def record(protocol='anthropic', **extra):
    return {'id': 'cache_test', 'protocol': protocol, 'base_url': 'https://synthetic.invalid/v1',
            'model': 'exact-model', 'models': [{'id': 'exact-model', 'capabilities': ['tools']}], **extra}


def markers(value):
    if isinstance(value, dict):
        return int('cache_control' in value) + sum(markers(item) for item in value.values())
    if isinstance(value, list):
        return sum(markers(item) for item in value)
    return 0


class PromptCacheTransportTests(unittest.TestCase):
    def setUp(self):
        previous = registry._DATA
        self.temp = tempfile.TemporaryDirectory(prefix='mwb-prompt-cache-')
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(setattr, registry, '_DATA', previous)
        registry.configure(self.temp.name)
        keys = patch.object(registry, 'get_key', return_value='synthetic-key')
        keys.start()
        self.addCleanup(keys.stop)

    def session(self, *, protocol='anthropic', cache='anthropic_5m', system='stable\n\ndynamic',
                cache_prefix=None, messages=None, usage_listener=None, **extra):
        registry.save_provider(record(protocol, prompt_cache=cache, **extra))
        return transport.AgentSession('cache_test', 'exact-model', messages or MESSAGES,
                                      system=system, tools=TOOLS, cache_prefix=cache_prefix,
                                      usage_listener=usage_listener)

    def capture(self, session, response=DONE):
        with patch.object(transport, '_request', return_value=copy.deepcopy(response)) as send:
            result = session.step()
        return copy.deepcopy(send.call_args.args[2]), result

    def test_provider_defaults_off_and_round_trips_opt_in(self):
        self.assertEqual(registry.normalize(record())['prompt_cache'], 'off')
        registry.save_provider(record(prompt_cache='anthropic_5m'))
        self.assertEqual(registry.get_provider('cache_test')['prompt_cache'], 'anthropic_5m')
        registry.save_provider({**registry.get_provider('cache_test'), 'prompt_cache': 'off'})
        self.assertEqual(registry.get_provider('cache_test')['prompt_cache'], 'off')

    def test_provider_rejects_unknown_cache_modes_and_other_protocols(self):
        for value in (None, False, {}, [], 'auto', 'anthropic_2h'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                registry.normalize(record(prompt_cache=value))
        for protocol in ('chat_completions', 'responses'):
            for mode in ('anthropic_5m', 'anthropic_1h'):
                with self.subTest(protocol=protocol, mode=mode), self.assertRaises(ValueError):
                    registry.normalize(record(protocol, prompt_cache=mode))

    def test_off_keeps_existing_wire_format_even_with_cache_prefix(self):
        session = self.session(cache='off', cache_prefix='stable', options={'temperature': 0.2})
        payload, result = self.capture(session)
        self.assertEqual(payload['system'], 'stable\n\ndynamic')
        self.assertEqual(payload['messages'], MESSAGES)
        self.assertEqual(payload['temperature'], 0.2)
        self.assertEqual(payload['tools'][0]['input_schema'], TOOLS[0]['parameters'])
        self.assertEqual(markers(payload), 0)
        self.assertEqual(result['text'], 'done')

    def test_two_breakpoints_preserve_every_system_character(self):
        original = '固定规则\n\n  动态参考\n'
        session = self.session(system=original, cache_prefix='固定规则\n')
        payload, _ = self.capture(session)
        self.assertEqual(''.join(block['text'] for block in payload['system']), original)
        self.assertEqual(payload['system'][0], {'type': 'text', 'text': '固定规则\n',
                                               'cache_control': {'type': 'ephemeral'}})
        self.assertNotIn('cache_control', payload['system'][1])
        self.assertEqual(payload['messages'][-1]['content'][-1]['cache_control'], {'type': 'ephemeral'})
        self.assertNotIn('cache_control', payload)
        self.assertEqual(markers(payload), 2)

    def test_without_prefix_entire_system_is_one_cacheable_block(self):
        session = self.session()
        payload, _ = self.capture(session)
        self.assertEqual(len(payload['system']), 1)
        self.assertEqual(payload['system'][0]['text'], session.system)
        self.assertEqual(markers(payload), 2)

    def test_whitespace_only_dynamic_section_preserves_exact_stable_breakpoint(self):
        for mode, marker in [('anthropic_5m', {'type':'ephemeral'}),
                             ('anthropic_1h', {'type':'ephemeral','ttl':'1h'})]:
            prefix = 'stable prefix\n'
            session = self.session(cache=mode, system=prefix + '\n\t ', cache_prefix=prefix)
            payload, _ = self.capture(session)
            self.assertEqual(payload['system'], [{'type':'text','text':prefix,'cache_control':marker}])
            self.assertEqual(session.system, prefix+'\n\t ')

    def test_whitespace_only_system_is_omitted_in_all_anthropic_cache_modes(self):
        for mode in ('off','anthropic_5m','anthropic_1h'):
            with self.subTest(mode=mode):
                payload, _ = self.capture(self.session(cache=mode, system='\n \t'))
                self.assertNotIn('system', payload)

    def test_full_system_prefix_has_no_empty_trailing_block(self):
        payload, _ = self.capture(self.session(system='stable', cache_prefix='stable'))
        self.assertEqual(len(payload['system']), 1)
        self.assertEqual(markers(payload), 2)

    def test_no_system_has_only_message_breakpoint(self):
        payload, _ = self.capture(self.session(system=''))
        self.assertNotIn('system', payload)
        self.assertEqual(markers(payload), 1)

    def test_invalid_prefix_rejected_before_any_request(self):
        for prefix in ('', '   ', 'unrelated', 'stable\n\ndynamic extra', 1, [], {}):
            with self.subTest(prefix=prefix), patch.object(transport, '_request') as send:
                with self.assertRaises(ValueError):
                    self.session(cache_prefix=prefix)
                send.assert_not_called()

    def test_other_protocols_receive_no_cache_fields(self):
        replies = {
            'chat_completions': ('json', {'choices': [{'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': 'done'}}]}),
            'responses': ('json', {'status': 'completed', 'output': [{'type': 'message', 'role': 'assistant',
                                'content': [{'type': 'output_text', 'text': 'done'}]}]})}
        for protocol, response in replies.items():
            with self.subTest(protocol=protocol):
                session = self.session(protocol=protocol, cache='off', cache_prefix='stable')
                payload, result = self.capture(session, response)
                self.assertEqual(markers(payload), 0)
                self.assertEqual(result['text'], 'done')
                if protocol == 'responses':
                    self.assertEqual(payload['instructions'], session.system)
                    self.assertIs(payload['store'], False)
                else:
                    self.assertEqual(payload['messages'][0], {'role': 'system', 'content': session.system})

    def test_input_and_history_are_not_annotated(self):
        original = [{'role': 'user', 'content': [{'type': 'text', 'text': 'one'}, {'type': 'text', 'text': 'two'}]}]
        before = copy.deepcopy(original)
        session = self.session(messages=original)
        history_before = copy.deepcopy(session.history)
        payload, _ = self.capture(session)
        self.assertEqual(original, before)
        self.assertEqual(session.history[:len(history_before)], history_before)
        self.assertEqual(markers(session.history), 0)
        self.assertNotIn('cache_control', payload['messages'][-1]['content'][0])
        self.assertIn('cache_control', payload['messages'][-1]['content'][1])

    def test_tool_continuation_preserves_signed_thinking_and_notes(self):
        thought = {'type': 'thinking', 'thinking': 'synthetic thought', 'signature': 'opaque-signature'}
        first = ('json', {'stop_reason': 'tool_use', 'content': [thought,
                 {'type': 'tool_use', 'id': 'call_1', 'name': 'read_file', 'input': {'path': 'test.txt'}}]})
        original = copy.deepcopy(first)
        session = self.session(cache_prefix='stable')
        with patch.object(transport, '_request', side_effect=[first, copy.deepcopy(DONE)]) as send:
            session.step()
            first_history = copy.deepcopy(session.history)
            session.step([{'id': 'call_1', 'content': 'synthetic result'}], user_notes=['additional instruction'])
        payload = send.call_args.args[2]
        self.assertEqual(first, original)
        self.assertEqual(session.history[:len(first_history)], first_history)
        self.assertEqual(payload['messages'][1]['content'][0], thought)
        self.assertEqual(payload['messages'][-1]['content'][0]['type'], 'tool_result')
        self.assertIn('additional instruction', payload['messages'][-1]['content'][-1]['text'])
        # system + newest tail + previous request's tail (the first user turn)
        self.assertEqual(payload['messages'][0]['content'][-1]['cache_control'], {'type': 'ephemeral'})
        self.assertEqual(markers(payload), 3)
        self.assertEqual(markers(session.history), 0)

    def test_thinking_blocks_are_never_cache_breakpoints(self):
        thought = {'type': 'thinking', 'thinking': 'opaque', 'signature': 'signature'}
        redacted = {'type': 'redacted_thinking', 'data': 'opaque-redacted'}
        messages = [{'role': 'user', 'content': 'question'},
                    {'role': 'assistant', 'content': [thought, redacted]}]
        original = copy.deepcopy(messages)
        payload = {'system': 'stable', 'messages': messages}
        transport._anthropic_cache_payload(payload, 'stable')
        self.assertEqual(messages, original)
        self.assertEqual(payload['messages'][1], original[1])
        self.assertIn('cache_control', payload['messages'][0]['content'][0])
        self.assertEqual(markers(payload), 2)

    def test_one_hour_mode_round_trips_and_marks_every_breakpoint(self):
        registry.save_provider(record(prompt_cache='anthropic_1h'))
        self.assertEqual(registry.get_provider('cache_test')['prompt_cache'], 'anthropic_1h')
        payload, _ = self.capture(self.session(cache='anthropic_1h', cache_prefix='stable'))
        self.assertEqual(payload['system'][0]['cache_control'], {'type': 'ephemeral', 'ttl': '1h'})
        self.assertEqual(payload['messages'][-1]['content'][-1]['cache_control'], {'type': 'ephemeral', 'ttl': '1h'})
        self.assertEqual(markers(payload), 2)

    def test_previous_tail_marker_survives_long_assistant_turns(self):
        # The previous request ended at messages[2]; the new turn appends many
        # blocks. A marker must sit exactly where the previous request wrote.
        long_reply = [{'type': 'text', 'text': 'step ' + str(n)} for n in range(30)]
        messages = [{'role': 'user', 'content': 'task'},
                    {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 'a', 'name': 'read_file', 'input': {}}]},
                    {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'a', 'content': 'r'}]},
                    {'role': 'assistant', 'content': long_reply + [{'type': 'tool_use', 'id': 'b', 'name': 'read_file', 'input': {}}]},
                    {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'b', 'content': 'r'}]}]
        original = copy.deepcopy(messages)
        payload = {'system': 'stable', 'messages': messages}
        transport._anthropic_cache_payload(payload, 'stable')
        self.assertEqual(messages, original)
        sent = payload['messages']
        self.assertIn('cache_control', sent[4]['content'][-1])
        self.assertIn('cache_control', sent[2]['content'][-1])
        self.assertEqual(markers(sent[3]), 0)
        self.assertEqual(markers(payload), 3)
        self.assertLessEqual(markers(payload), 4)

    def test_first_request_has_no_previous_tail_marker(self):
        payload = {'system': 'stable', 'messages': [{'role': 'user', 'content': 'only'}]}
        transport._anthropic_cache_payload(payload, 'stable', '1h')
        self.assertEqual(markers(payload), 2)

    def test_retries_keep_identical_breakpoints_and_payload(self):
        session = self.session(retry_count=1, cache_prefix='stable')
        error = registry.MicuError('connection_reset', 'synthetic connection reset')
        attempts = []
        def request(item, path, payload, **kwargs):
            attempts.append(copy.deepcopy(payload))
            if len(attempts) == 1:
                raise error
            return copy.deepcopy(DONE)
        with patch.object(transport, '_request', side_effect=request), patch.object(transport, '_sleep'):
            self.assertEqual(session.step()['text'], 'done')
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0], attempts[1])
        self.assertEqual(markers(attempts[1]), 2)

    def test_cache_enabled_sse_keeps_cache_usage(self):
        events = [
            {'type': 'message_start', 'message': {'content': [], 'usage': {'input_tokens': 10, 'cache_read_input_tokens': 1200}}},
            {'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'text', 'text': ''}},
            {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': 'done'}},
            {'type': 'message_delta', 'delta': {'stop_reason': 'end_turn'}, 'usage': {'output_tokens': 1}},
            {'type': 'message_stop'}]
        raw = '\n\n'.join('data: ' + json.dumps(event) for event in events) + '\n\n'
        payload, result = self.capture(self.session(cache_prefix='stable'), ('sse', raw))
        self.assertEqual(result['text'], 'done')
        self.assertEqual(result['usage']['cache_read_input_tokens'], 1200)
        self.assertEqual(result['usage']['output_tokens'], 1)
        self.assertEqual(markers(payload), 2)

    def test_empty_retry_reports_each_usage_before_retry(self):
        records = []
        first_usage = {'input_tokens': 10, 'cache_read_input_tokens': 0,
                       'cache_creation_input_tokens': 20, 'output_tokens': 0}
        last_usage = {'input_tokens': 3, 'cache_read_input_tokens': 40,
                      'cache_creation_input_tokens': 0, 'output_tokens': 1}
        empty = ('json', {'stop_reason': 'end_turn', 'content': [], 'usage': first_usage})
        done = copy.deepcopy(DONE)
        done[1]['usage'] = last_usage
        session = self.session(usage_listener=lambda raw, protocol: records.append((raw, protocol)))
        def sleeping(_delay):
            self.assertEqual(records, [(first_usage, 'anthropic')])
        with patch.object(transport, '_request', side_effect=[empty, done]) as send, \
                patch.object(transport, '_sleep', side_effect=sleeping):
            result = session.step()
        self.assertEqual(result['text'], 'done')
        self.assertEqual(send.call_count, 2)
        self.assertEqual(records, [(first_usage, 'anthropic'), (last_usage, 'anthropic')])
        self.assertEqual(result['usage'], last_usage)
        self.assertEqual(markers(session.history), 0)

    def test_response_shape_error_still_reports_sanitized_usage(self):
        records = []
        session = self.session(usage_listener=lambda raw, protocol: records.append((raw, protocol)))
        before = copy.deepcopy(session.history)
        malformed = ('json', {'content': [None], 'usage': {'input_tokens': 25, 'note': 'do not retain'}})
        with patch.object(transport, '_request', return_value=malformed), self.assertRaises(registry.MicuError) as caught:
            session.step()
        self.assertEqual(caught.exception.code, 'response_format')
        self.assertEqual(records, [({'input_tokens': 25}, 'anthropic')])
        self.assertEqual(session.history, before)

    def test_incomplete_response_reports_usage(self):
        records = []
        session = self.session(usage_listener=lambda raw, protocol: records.append((raw, protocol)))
        reply = ('json', {'stop_reason': 'max_tokens', 'content': [], 'usage': {'output_tokens': 32}})
        _, result = self.capture(session, reply)
        self.assertEqual(result['status'], 'incomplete')
        self.assertEqual(records, [({'output_tokens': 32}, 'anthropic')])

    def test_http_failure_without_response_does_not_invent_usage(self):
        records = []
        session = self.session(usage_listener=lambda raw, protocol: records.append((raw, protocol)))
        with patch.object(transport, '_request', side_effect=registry.MicuError('http_error', 'synthetic', 401)), \
                self.assertRaises(registry.MicuError):
            session.step()
        self.assertEqual(records, [])

    def test_usage_listener_exception_propagates_before_history_changes(self):
        def fail(_raw, _protocol):
            raise RuntimeError('synthetic listener failure')
        session = self.session(usage_listener=fail)
        before = copy.deepcopy(session.history)
        with patch.object(transport, '_request', return_value=copy.deepcopy(DONE)), \
                self.assertRaisesRegex(RuntimeError, 'synthetic listener failure'):
            session.step()
        self.assertEqual(session.history, before)


if __name__ == '__main__':
    unittest.main()
