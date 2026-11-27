"""Anthropic cache annotations can move; content and business fields stay bound."""
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers
import request_budget
import transport
from test_harness_checkpoint import envelope
from test_harness_transport import reply, TOOLS


class CacheIdentityAnchorTests(unittest.TestCase):
    def payload(self):
        return {'model': 'fixture-model', 'system': 'same policy', 'max_tokens': 1000,
            'tools': [{'name': 'read_file', 'description': 'read a file',
                'input_schema': {'type': 'object', 'properties': {'cache_control': {'type': 'string'}}}}],
            'messages': [{'role': 'user', 'content': [{'type': 'text', 'text': '中' * 10000},
                {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': 'AAAA'}}]},
                {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 'one', 'name': 'read_file',
                    'input': {'path': 'file.txt', 'cache_control': {'type': 'ephemeral', 'business': 1}}}]},
                {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'one',
                    'content': [{'type': 'text', 'text': 'business result',
                        'cache_control': {'type': 'ephemeral', 'business': 1}}]}]}]}

    def cached(self, value):
        result = copy.deepcopy(value)
        transport._anthropic_cache_payload(result, None)
        return result

    def assert_changed(self, original, changed):
        self.assertFalse(request_budget.extends_request(request_budget.request_identity(changed),
                                                       request_budget.request_identity(original)))

    def test_real_cache_application_moves_breakpoints_over_three_requests(self):
        original = self.payload()
        last = None
        for index in range(3):
            payload = self.cached(original)
            before = copy.deepcopy(payload)
            current = request_budget.request_identity(payload)
            self.assertEqual(payload, before, 'identity normalization must not mutate the sent request')
            if last is not None:
                self.assertTrue(request_budget.extends_request(current, last))
            last = current
            original['messages'].extend([
                {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 'next-' + str(index),
                    'name': 'read_file', 'input': {'path': 'another.txt'}}]},
                {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'next-' + str(index),
                    'content': 'another visible result'}]},
            ])

    def test_content_model_settings_schema_and_media_changes_invalidate_anchor(self):
        original = self.cached(self.payload())
        changes = {
            'model': lambda p: p.update(model='different-model'),
            'settings': lambda p: p.update(temperature=0.7),
            'system': lambda p: p['system'][0].update(text='changed policy'),
            'schema': lambda p: p['tools'][0]['input_schema']['properties']['cache_control'].update(type='integer'),
            'tool_description': lambda p: p['tools'][0].update(description='different tool'),
            'text': lambda p: p['messages'][0]['content'][0].update(text='changed user input'),
            'image': lambda p: p['messages'][0]['content'][1]['source'].update(data='BBBB'),
            'image_source': lambda p: p['messages'][0]['content'][1]['source'].update(media_type='image/jpeg'),
            'image_dimensions': lambda p: p['messages'][0]['content'][1].update(width=256, height=512),
            'image_detail': lambda p: p['messages'][0]['content'][1].update(detail='high'),
            'tool_input': lambda p: p['messages'][1]['content'][0]['input']['cache_control'].update(business=2),
            'tool_result': lambda p: p['messages'][2]['content'][0]['content'][0]['cache_control'].update(business=2),
        }
        for name, change in changes.items():
            with self.subTest(change=name):
                changed = copy.deepcopy(original)
                change(changed)
                self.assert_changed(original, changed)

    def test_only_known_protocol_annotations_on_envelopes_are_ignored(self):
        original = self.cached(self.payload())
        changed = copy.deepcopy(original)
        changed['cache_control'] = {'type': 'ephemeral'}
        changed['tools'][0]['cache_control'] = {'type': 'ephemeral', 'ttl': '1h'}
        changed['messages'][0]['content'][1]['cache_control'] = {'type': 'ephemeral'}
        changed['messages'][1]['content'][0]['cache_control'] = {'type': 'ephemeral'}
        self.assertEqual(request_budget.request_identity(original), request_budget.request_identity(changed))
        changed['tools'][0]['input_schema']['cache_control'] = {'type': 'ephemeral'}
        self.assert_changed(original, changed)

    def test_unknown_cache_annotation_fields_remain_bound(self):
        original = self.cached(self.payload())
        for annotation in ({'type': 'future'}, {'type': 'ephemeral', 'ttl': 'unknown'},
                           {'type': 'ephemeral', 'unknown': True}):
            with self.subTest(annotation=annotation):
                changed = copy.deepcopy(original)
                changed['system'][0]['cache_control'] = annotation
                self.assert_changed(original, changed)

    def test_non_anthropic_and_unknown_blocks_keep_same_named_fields(self):
        for key in ('messages', 'input'):
            original = {'model': 'fixture', key: [{'role': 'user', 'content': [
                {'type': 'text', 'text': 'business data', 'cache_control': {'type': 'ephemeral'}}]}]}
            changed = copy.deepcopy(original)
            changed[key][0]['content'][0]['cache_control']['ttl'] = '1h'
            self.assert_changed(original, changed)
        original = self.cached(self.payload())
        original['messages'][0]['content'].append({'type': 'unknown', 'cache_control': {'type': 'ephemeral'}})
        changed = copy.deepcopy(original)
        changed['messages'][0]['content'][-1]['cache_control']['ttl'] = '1h'
        self.assert_changed(original, changed)

    def test_real_native_session_reuses_usage_with_moving_cache_markers(self):
        source = providers.normalize({'id': 'fixture', 'label': 'Fixture', 'protocol': 'anthropic',
            'base_url': 'https://fixture.invalid', 'model': 'fixture-model', 'retry_count': 0,
            'prompt_cache': 'anthropic_5m', 'context_window_tokens': 50000,
            'context_chars': 150000})
        contexts, checkpoints, sent = [], [], []
        with patch.object(providers, 'get_provider', return_value=source), \
                patch.object(providers, 'get_key', return_value=''):
            session = transport.AgentSession('fixture', 'fixture-model',
                [{'role': 'user', 'content': 'x' * 40000}], tools=TOOLS, system='same policy', max_tokens=1000,
                checkpoint_context=lambda: 'persisted synthetic state', checkpoint_listener=checkpoints.append,
                context_listener=contexts.append)

            def send(item, path, payload, **kwargs):
                sent.append(copy.deepcopy(payload))
                result = reply('anthropic', len(sent) < 3)
                if len(sent) == 2:
                    result['content'][-1]['id'] = 'call-2'
                result['usage'] = {'input_tokens': 10000, 'output_tokens': 5,
                    'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 0}
                return 'json', result

            with patch.object(transport, '_request_with_retry', side_effect=send):
                session.step()
                session.step([{'id': 'call-1', 'content': envelope('call-1', result='r' * 6000)}])
                result = session.step([{'id': 'call-2', 'content': envelope('call-2', result='s' * 6000)}])
        self.assertEqual(result['text'], 'done')
        self.assertEqual(len(sent), 3)
        self.assertEqual(checkpoints, [])
        self.assertTrue(all(row['input_token_estimate'] < 18000 for row in contexts[1:]))
        self.assertIn('r' * 6000, json.dumps(sent[-1]))
        self.assertIn('s' * 6000, json.dumps(sent[-1]))


if __name__ == '__main__':
    unittest.main()
