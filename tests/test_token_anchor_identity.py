"""Usage only prices its unchanged request prefix; no provider/model calls."""
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers
import request_budget
import transport


class AnchorIdentityTests(unittest.TestCase):
    def payload(self, protocol='chat_completions'):
        key = 'input' if protocol == 'responses' else 'messages'
        row = {'role': 'user', 'content': 'a' * 20000}
        return {'model': 'fixture', key: [row], 'tools': [], 'max_tokens': 1000}

    def service(self, payload, protocol='chat_completions'):
        service = transport._WorkbenchSessionServices()
        service.measure(payload)
        service._remember_sent(payload)
        usage = ({'input_tokens': 5000, 'output_tokens': 1} if protocol != 'chat_completions'
                 else {'prompt_tokens': 5000, 'completion_tokens': 1})
        if protocol == 'anthropic':
            usage.update(cache_read_input_tokens=0, cache_creation_input_tokens=0)
        service._update_anchor({'usage': usage}, protocol)
        return service

    def assert_conservative(self, service, payload):
        self.assertEqual(service.measure(payload), request_budget.measure(payload))

    def test_same_size_replacement_cannot_inherit_usage(self):
        payload = self.payload(); service = self.service(payload)
        payload['messages'][0]['content'] = 'z' * 20000
        self.assert_conservative(service, payload)
        with self.assertRaises(providers.MicuError):
            service.check_budget(service.measure(payload), {'context_window_tokens': 6000}, 1000)

    def test_shrunk_checkpoint_cannot_scale_old_density(self):
        payload = self.payload(); service = self.service(payload)
        payload['messages'][0]['content'] = 'new checkpoint ' * 800
        self.assert_conservative(service, payload)

    def test_growth_that_replaces_prefix_is_not_append(self):
        payload = self.payload(); service = self.service(payload)
        payload['messages'][0]['content'] = 'z' * 22000
        self.assert_conservative(service, payload)

    def test_changed_model_tools_and_options_drop_anchor(self):
        initial = self.payload()
        for key, value in [('model', 'different'), ('tools', [{'name': 'new_tool'}]),
                           ('temperature', 0.7), ('system', 'new policy')]:
            with self.subTest(key=key):
                payload = copy.deepcopy(initial); service = self.service(payload)
                payload[key] = value
                self.assert_conservative(service, payload)

    def test_all_three_protocols_reuse_only_exact_message_prefix(self):
        for protocol in ('chat_completions', 'responses', 'anthropic'):
            with self.subTest(protocol=protocol):
                payload = self.payload(protocol); service = self.service(payload, protocol)
                original = request_budget.measure(payload)['input_token_estimate']
                key = 'input' if protocol == 'responses' else 'messages'
                payload[key].append({'role': 'assistant', 'content': 'reply'})
                measured = service.measure(payload)
                self.assertEqual(measured['input_token_estimate'],
                                 5000 + request_budget.measure(payload)['input_token_estimate'] - original)
                payload[key][0]['content'] = 'b' * 20000
                self.assert_conservative(service, payload)

    def test_media_bytes_are_bound_even_when_measurement_uses_placeholder(self):
        blocks = [
            {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,AAAA'}},
            {'type': 'input_image', 'image_url': 'data:image/png;base64,AAAA'},
            {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': 'AAAA'}},
        ]
        for block in blocks:
            with self.subTest(block=block['type']):
                payload = self.payload()
                payload['messages'][0]['content'] = [{'type': 'text', 'text': 'a' * 20000}, block]
                service = self.service(payload)
                before = request_budget.measure(payload)
                if block['type'] == 'image_url': block['image_url']['url'] += 'BBBB'
                elif block['type'] == 'input_image': block['image_url'] += 'BBBB'
                else: block['source']['data'] += 'BBBB'
                self.assertEqual(before, request_budget.measure(payload))
                self.assert_conservative(service, payload)

    def test_mutation_after_measurement_prices_actual_sent_request(self):
        payload = self.payload(); service = transport._WorkbenchSessionServices()
        service.measure(payload)
        payload['messages'][0]['content'] += 'b' * 20000
        service._remember_sent(payload)
        service._update_anchor({'usage': {'prompt_tokens': 10000, 'completion_tokens': 1}}, 'chat_completions')
        payload['messages'].append({'role': 'assistant', 'content': 'reply'})
        self.assertLess(service.measure(payload)['input_token_estimate'], 11000)

    def test_anchor_retains_only_bounded_digests_not_old_payloads(self):
        payload = self.payload(); service = self.service(payload)
        for i in range(12):
            service.measure({'model': 'fixture', 'messages': [{'role': 'user', 'content': str(i) * 3000}]})
        self.assertFalse(hasattr(service, '_measured'))
        self.assertNotIn('a' * 100, repr(service.__dict__))
        self.assertEqual(len(service._usage_anchor_identity[2]), 1)

    def test_unsupported_or_ambiguous_message_shapes_drop_anchor(self):
        payload = self.payload(); service = self.service(payload)
        payload['input'] = [{'role': 'user', 'content': 'extra'}]
        self.assert_conservative(service, payload)
        del payload['messages']; payload['input'] = 'string input'
        self.assert_conservative(service, payload)


if __name__ == '__main__':
    unittest.main()
