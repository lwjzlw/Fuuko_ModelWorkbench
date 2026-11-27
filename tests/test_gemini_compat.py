"""Google catalog names and opaque tool replay; synthetic data only."""
import copy
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers
import transport


def sse(*deltas):
    events = [{'choices': [{'delta': delta}]} for delta in deltas]
    events.append({'choices': [{'delta': {}, 'finish_reason': 'tool_calls'}]})
    return '\n\n'.join('data: ' + json.dumps(event) for event in events) + '\n\ndata: [DONE]\n\n'


class GeminiCompatTests(unittest.TestCase):
    def test_official_catalog_resource_prefix_only(self):
        for base, expected in [('https://generativelanguage.googleapis.com/v1beta/openai', 'gemini-4-hydrogen'),
                               ('https://relay.invalid/v1', 'models/gemini-4-hydrogen')]:
            item = providers.normalize({'id': 'fixture', 'label': 'Fixture', 'protocol': 'chat_completions',
                                        'base_url': base, 'model': 'gemini-4-hydrogen'})
            with patch.object(providers, 'get_key', return_value='synthetic'), \
                    patch.object(transport, '_request', return_value=('json', {'data': [{'id': 'models/gemini-4-hydrogen'}]})):
                self.assertEqual(providers._api_model_ids(item), [expected])

    def test_new_models_have_tools_images_and_unified_window(self):
        for name in ('gemini-4-hydrogen', 'gemini-4-neon'):
            metadata = providers.model_metadata(name)
            self.assertTrue({'text', 'tools', 'image_input'} <= set(metadata['capabilities']))
            policy = providers.context_policy({}, name, 32000)
            self.assertEqual(policy['available_input_tokens'], 1048576 - 32000)
            self.assertFalse(metadata['verified'])

    def test_special_endpoints_are_not_chat(self):
        for name in ('gemini-omni-1.2-flash', 'gemini-3.5-transcribe', 'gemini-3.8-live',
                     'lyria-3.5', 'nano-banana-pro-preview', 'gemini-nano-banana-2.1',
                     'deep-research-max-preview-04-2026', 'antigravity-preview-latest',
                     'gemini-decision-1', 'genie-4', 'gemini-robotics-er-2-preview'):
            self.assertFalse(providers.model_metadata(name)['selectable'], name)

    def test_interleaved_stream_signatures_survive_exactly(self):
        extra = {'google': {'thought_signature': 'OPAQUE+/==', 'future_metadata': {'v': 1}}}
        raw = sse(
            {'tool_calls': [{'index': 2, 'id': 'a', 'function': {'name': 'read_file', 'arguments': '{'}, 'extra_content': extra},
                            {'index': 5, 'id': 'b', 'function': {'name': 'read_file', 'arguments': '{}'}}]},
            {'tool_calls': [{'index': 2, 'function': {'arguments': '}'}, 'extra_content': {'google': {'thought_signature': 'OPAQUE+/=='}}}]})
        message = transport._parsed('chat_completions', 'sse', raw)['choices'][0]['message']
        self.assertEqual(message['tool_calls'][0]['extra_content'], extra)
        self.assertEqual(message['tool_calls'][0]['function']['arguments'], '{}')
        self.assertNotIn('extra_content', message['tool_calls'][1])
        self.assertNotIn('OPAQUE', message['content'])

    def test_google_calls_without_indices_stay_distinct(self):
        raw = sse({'tool_calls': [
            {'id': 'a', 'function': {'name': 'read_file', 'arguments': '{'},
             'extra_content': {'google': {'thought_signature': 'SIG'}}},
            {'id': 'b', 'function': {'name': 'read_file', 'arguments': '{}'}}]},
            {'tool_calls': [{'id': 'a', 'function': {'arguments': '}'}}]})
        calls = transport._chat_sse(raw)['choices'][0]['message']['tool_calls']
        self.assertEqual([call['id'] for call in calls], ['a', 'b'])
        self.assertEqual([call['function']['arguments'] for call in calls], ['{}', '{}'])
        self.assertEqual(calls[0]['extra_content']['google']['thought_signature'], 'SIG')

    def test_json_response_extensions_unchanged(self):
        value = {'choices': [{'message': {'role': 'assistant', 'tool_calls': [
            {'id': 'a', 'extra_content': {'google': {'thought_signature': 'SIG'}},
             'function': {'name': 'read_file', 'arguments': '{}'}}]}}]}
        self.assertEqual(transport._parsed('chat_completions', 'json', copy.deepcopy(value)), value)


if __name__ == '__main__':
    unittest.main()
