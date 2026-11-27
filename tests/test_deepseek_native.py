"""Synthetic official DeepSeek Messages compatibility; never calls a provider."""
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

from context_checkpoint import build_checkpoint
from context_state import unsigned_thinking_allowed, validate_trace
import memory_settings
import providers
import request_budget
from harness_eval import SyntheticTokenWindow
from store import Store, validate_native_state
import transport

MODEL = 'deepseek-flash'
ENDPOINT = 'https://api.deepseek.com/anthropic'
PRIVATE = 'SYNTHETIC_PRIVATE_THINKING'
TOOLS = [{'name': 'read_file', 'description': 'Read synthetic evidence', 'parameters': {
    'type': 'object', 'properties': {'path': {'type': 'string'}}, 'required': ['path']}}]


def binding(**changes):
    return {'provider': 'synthetic', 'model': MODEL, 'protocol': 'anthropic',
            'base_url': ENDPOINT, **changes}


def reply(tool=False):
    return {'stop_reason': 'tool_use' if tool else 'end_turn', 'content': [
        {'type': 'thinking', 'thinking': PRIVATE},
        *([{'type': 'tool_use', 'id': 'c1', 'name': 'read_file', 'input': {'path': 'source.txt'}}]
          if tool else [{'type': 'text', 'text': 'Visible answer'}])]}


def receipt(message_id='a' * 32, text='PUBLIC_EVIDENCE'):
    return json.dumps({'ok': True, 'result': {'content': text},
                       'evidence': {'message_id': message_id, 'call_id': 'c1'}})


def native():
    return {**binding(), 'trace': [
        {'role': 'assistant', 'content': reply(True)['content']},
        {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'c1', 'content': receipt()}]},
        {'role': 'assistant', 'content': reply()['content']}]}


class DeepSeekBindingTests(unittest.TestCase):
    def test_official_binding_allows_only_normalized_messages_endpoint_and_model(self):
        for endpoint in (ENDPOINT, ENDPOINT + '/', ENDPOINT + '/v1', ENDPOINT + '/v1/',
                         'https://api.deepseek.com:443/anthropic',
                         'https://API.DEEPSEEK.COM/anthropic/'):
            with self.subTest(endpoint=endpoint):
                self.assertTrue(unsigned_thinking_allowed(binding(base_url=endpoint)))
                value = native(); value['base_url'] = endpoint
                before = copy.deepcopy(value)
                self.assertEqual(json.loads(validate_native_state(value)), before)
                self.assertEqual(value, before)
        for model in ('deepseek-v4-pro', 'deepseek-future-1.0'):
            self.assertTrue(unsigned_thinking_allowed(binding(model=model)))

    def test_other_origins_protocols_and_model_names_remain_strict(self):
        rejected = [
            {'base_url': 'https://api.anthropic.com'},
            {'base_url': 'https://proxy.invalid/anthropic'},
            {'base_url': 'https://api.deepseek.com.evil.invalid/anthropic'},
            {'base_url': 'https://api.deepseek.com:444/anthropic'},
            {'base_url': 'http://api.deepseek.com/anthropic'},
            {'base_url': 'https://api.deepseek.com'},
            {'base_url': 'https://api.deepseek.com/v1'},
            {'base_url': 'https://api.deepseek.com/anthropic/v2'},
            {'base_url': 'https://user@api.deepseek.com/anthropic'},
            {'base_url': ENDPOINT + '?x=1'}, {'base_url': ENDPOINT + '#fragment'},
            {'base_url': ENDPOINT + '?'}, {'base_url': ENDPOINT + '#'},
            {'base_url': ENDPOINT + ' '}, {'base_url': 'https://api.deepseek.com:invalid/anthropic'},
            {'model': 'claude-sonnet-4-5'}, {'model': 'deepseek-*'},
            {'model': 'deepseek-flash\n'}, {'model': 'deepseek-'},
        ]
        for changed in rejected:
            with self.subTest(changed=changed):
                self.assertFalse(unsigned_thinking_allowed(binding(**changed)))
                with self.assertRaises(ValueError):
                    validate_native_state({**native(), **changed})
        for changed in ({'protocol': 'responses'}, {'protocol': 'chat_completions'},
                        {'model': None}, {'base_url': None}):
            self.assertFalse(unsigned_thinking_allowed(binding(**changed)))
        for value in (None, [], 'https://api.deepseek.com/anthropic'):
            self.assertFalse(unsigned_thinking_allowed(value))

    def test_absent_signature_differs_from_invalid_present_signature(self):
        value = native()
        with self.assertRaises(ValueError):
            validate_trace(value['trace'], 'anthropic')
        with self.assertRaises(ValueError):
            transport._validate_native_trace(value['trace'], 'anthropic')
        for signature in (None, 1, False, [], {}):
            malformed = native()
            malformed['trace'][0]['content'][0]['signature'] = signature
            with self.subTest(signature=signature), self.assertRaises(ValueError):
                validate_native_state(malformed)
        for signature in ('', 'EXACT_OPAQUE_SIGNATURE'):
            signed = native()
            for item in signed['trace']:
                for block in item['content']:
                    if block['type'] == 'thinking':
                        block['signature'] = signature
            self.assertEqual(json.loads(validate_native_state(signed)), signed)
            strict = {**signed, 'base_url': 'https://api.anthropic.com', 'model': 'claude-sonnet-4-5'}
            self.assertEqual(json.loads(validate_native_state(strict)), strict)
        for flag in (None, 1, 'true'):
            with self.assertRaises(ValueError):
                validate_trace(value['trace'], 'anthropic', allow_unsigned_thinking=flag)

    def test_official_endpoint_resolution_matches_upstream_and_other_prefixes_stay_literal(self):
        for base, expected in (
            (ENDPOINT, ENDPOINT + '/v1/messages'),
            (ENDPOINT + '/', ENDPOINT + '/v1/messages'),
            (ENDPOINT + '/v1', ENDPOINT + '/v1/messages'),
            (ENDPOINT + '/v1/', ENDPOINT + '/v1/messages'),
            ('https://api.deepseek.com:443/anthropic', 'https://api.deepseek.com:443/anthropic/v1/messages'),
            ('https://proxy.invalid/anthropic', 'https://proxy.invalid/anthropic/messages'),
            ('https://api.deepseek.com:444/anthropic', 'https://api.deepseek.com:444/anthropic/messages'),
            ('https://api.deepseek.com/other', 'https://api.deepseek.com/other/messages'),
            ('https://api.deepseek.com', 'https://api.deepseek.com/v1/messages'),
            ('https://api.anthropic.com', 'https://api.anthropic.com/v1/messages'),
        ):
            with self.subTest(base=base):
                self.assertEqual(transport._endpoint_url(base, '/v1/messages'), expected)

    def test_unsigned_policy_does_not_relax_call_pairing_or_private_field_types(self):
        for change in ('missing_result', 'wrong_id', 'duplicate_result', 'thinking_type'):
            value = native()
            if change == 'missing_result':
                value['trace'].pop(1)
            elif change == 'wrong_id':
                value['trace'][1]['content'][0]['tool_use_id'] = 'other'
            elif change == 'duplicate_result':
                value['trace'].insert(2, copy.deepcopy(value['trace'][1]))
            else:
                value['trace'][0]['content'][0]['thinking'] = None
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_native_state(value)
        with patch('store.MAX_NATIVE_BYTES', 100), self.assertRaises(ValueError):
            validate_native_state(native())

    def test_checkpoint_uses_strict_default_and_never_exposes_unsigned_reasoning(self):
        trace = native()['trace'][:-1]
        before = copy.deepcopy(trace)
        with self.assertRaises(ValueError):
            build_checkpoint([{'role': 'user', 'content': 'Original task'}], trace, 'anthropic')
        result = build_checkpoint([{'role': 'user', 'content': 'Original task'}], trace, 'anthropic',
                                  max_chars=2500, allow_unsigned_thinking=unsigned_thinking_allowed(binding()))
        self.assertEqual(trace, before)
        self.assertNotIn(PRIVATE, json.dumps(result))
        self.assertNotIn('signature', json.dumps(result))
        self.assertIn('PUBLIC_EVIDENCE', json.dumps(result))
        self.assertIn('a' * 32, json.dumps(result))
        self.assertLessEqual(len(json.dumps(result[1], ensure_ascii=False)), 2500)


class DeepSeekSessionTests(unittest.TestCase):
    def setUp(self):
        work = ROOT / 'work' / 'harness-v6-20261020' / 'context'
        work.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='synthetic-native-', dir=work)
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        project = root / 'project'; project.mkdir()
        self.store = Store(root / 'data')
        self.project = self.store.add_project('Synthetic DeepSeek compatibility', project)
        self.chat = self.store.create_chat(self.project['id'], 'synthetic', MODEL)['id']
        memory_settings.update(self.store.data_dir, {'auto_enabled': False, 'semantic_enabled': False})
        self.item = providers.normalize({'id': 'synthetic', 'label': 'Synthetic',
            'protocol': 'anthropic', 'base_url': ENDPOINT, 'model': MODEL, 'retry_count': 0})
        for mock in (patch.object(providers, 'get_provider', return_value=self.item),
                     patch.object(providers, 'get_key', return_value=''),
                     patch('long_memory.LongMemory.recall', return_value=[]),
                     patch('urllib.request.urlopen', side_effect=AssertionError('Network forbidden'))):
            mock.start(); self.addCleanup(mock.stop)

    def run_turn(self):
        session = transport.AgentSession('synthetic', MODEL, [{'role': 'user', 'content': 'First task'}],
                                         tools=TOOLS, system='Fixed system')
        with patch.object(transport, '_request_with_retry',
                          side_effect=[('json', reply(True)), ('json', reply())]):
            first = session.step()
            second = session.step([{'id': 'c1', 'content': receipt()}])
        self.assertNotIn(PRIVATE, json.dumps([first, second]))
        return session, session.export_native_state()

    def test_unsigned_export_save_replay_and_public_evidence_round_trip(self):
        session, state = self.run_turn()
        original = copy.deepcopy(state)
        self.assertTrue(state['replayable'])
        self.assertEqual(state['base_url'], ENDPOINT)
        self.assertNotIn('signature', json.dumps(state))
        self.store.add_message(self.chat, 'user', 'First task', provider='synthetic', model=MODEL)
        answer = self.store.add_message(self.chat, 'assistant', 'Visible answer', provider='synthetic', model=MODEL)
        self.store.save_native_state(answer['id'], state)
        self.store.add_message(self.chat, 'user', 'Continue', provider='synthetic', model=MODEL)
        with self.store._connection() as db:
            saved = json.loads(db.execute('SELECT payload FROM message_native WHERE message_id=?',
                                         (answer['id'],)).fetchone()[0])
        self.assertEqual(saved, original)
        built = self.store.build_context(self.chat, 'synthetic', MODEL, 150000)
        self.assertEqual(built['native_turns'][0]['trace'], original['trace'])
        self.assertNotIn(PRIVATE, json.dumps(built['messages']))
        self.assertNotIn(PRIVATE, json.dumps(self.store.get_chat(self.chat)))
        evidence = self.store.get_history_evidence(self.chat, 'synthetic', MODEL, answer['id'], 'c1')
        self.assertIn('PUBLIC_EVIDENCE', evidence['content'])
        self.assertNotIn(PRIVATE, json.dumps(evidence))
        restored = transport.AgentSession('synthetic', MODEL, [
            {'role': 'user', 'content': 'First task'}, {'role': 'assistant', 'content': 'Visible answer'},
            {'role': 'user', 'content': 'Continue'}], tools=TOOLS, system='Fixed system',
            native_turns=[{**state, 'index': 1, 'message_id': answer['id']}])
        self.assertEqual(restored.history[1:1 + len(state['trace'])], state['trace'])
        with patch.object(transport, '_request_with_retry', return_value=('json', reply())) as send:
            restored.step()
        self.assertIn(PRIVATE, json.dumps(send.call_args.args[2]))
        self.assertEqual(state, original)
        self.assertEqual(session.history[session._native_start:], state['trace'])

    def test_session_request_resolves_both_official_prefix_forms_without_network(self):
        for base in (ENDPOINT, ENDPOINT + '/v1', ENDPOINT + '/v1/'):
            item = providers.normalize({'id': 'synthetic', 'label': 'Synthetic', 'protocol': 'anthropic',
                'base_url': base, 'model': MODEL, 'retry_count': 0})
            captured = []
            def request(source, path, payload, **kwargs):
                captured.append((transport._endpoint_url(source['base_url'], path), copy.deepcopy(payload)))
                return 'json', reply()
            with self.subTest(base=base), patch.object(providers, 'get_provider', return_value=item), \
                 patch.object(transport, '_request_with_retry', side_effect=request):
                session = transport.AgentSession('synthetic', MODEL, [{'role': 'user', 'content': 'Synthetic task'}])
                result = session.step()
                saved = session.export_native_state()
            self.assertEqual(captured[0][0], ENDPOINT + '/v1/messages')
            self.assertEqual(captured[0][1]['model'], MODEL)
            self.assertEqual(result['text'], 'Visible answer')
            self.assertNotIn(PRIVATE, json.dumps(result))
            self.assertNotIn('signature', json.dumps(saved))

    def test_prefix_and_source_mismatches_do_not_replay_unsigned_reasoning(self):
        _, state = self.run_turn()
        messages = [{'role': 'user', 'content': 'First task'}, {'role': 'assistant', 'content': 'Visible answer'},
                    {'role': 'user', 'content': 'Continue'}]
        for changed in ({}, {'provider': 'other'}, {'model': 'deepseek-other'},
                        {'base_url': 'https://other.invalid/anthropic'}):
            with self.subTest(changed=changed):
                restored = transport.AgentSession('synthetic', MODEL, messages, tools=TOOLS,
                    system='Changed system' if not changed else 'Fixed system',
                    native_turns=[{**state, **changed, 'index': 1, 'message_id': 'a' * 32}])
                self.assertNotIn(PRIVATE, json.dumps(restored.history))
                self.assertNotIn(PRIVATE, json.dumps(restored._initial_messages))
        archived = transport.AgentSession('synthetic', MODEL, messages, tools=TOOLS, system='Fixed system',
            native_turns=[{**state, 'replayable': False, 'index': 1, 'message_id': 'a' * 32}])
        self.assertNotIn(PRIVATE, json.dumps(archived.history))
        self.assertIn('PUBLIC_EVIDENCE', json.dumps(archived.history))

    def test_transport_checkpoint_accepts_official_unsigned_trace_and_keeps_private_archive(self):
        session = transport.AgentSession('synthetic', MODEL, [{'role': 'user', 'content': 'Task'}],
            tools=TOOLS, checkpoint_context=lambda: 'Latest verified task state')
        with patch.object(transport, '_request_with_retry', return_value=('json', reply(True))):
            session.step()
        with SyntheticTokenWindow(2000), \
             patch.object(transport, '_request_with_retry', return_value=('json', reply())) as send:
            result = session.step([{'id': 'c1', 'content': receipt(text='PUBLIC_EVIDENCE ' + 'x' * 16000)}])
        self.assertEqual(session.checkpoint_count, 1)
        self.assertNotIn(PRIVATE, json.dumps(send.call_args.args[2]))
        self.assertIn('PUBLIC_EVIDENCE', json.dumps(send.call_args.args[2]))
        self.assertIn('a' * 32, json.dumps(send.call_args.args[2]))
        self.assertNotIn(PRIVATE, json.dumps(result))
        saved = session.export_native_state()
        self.assertFalse(saved['replayable'])
        self.assertIn(PRIVATE, json.dumps(saved))
        self.assertIn('x' * 16000, json.dumps(saved))

    def test_nonofficial_transport_export_and_same_binding_replay_remain_strict(self):
        for endpoint, model in (('https://api.anthropic.com', 'claude-sonnet-4-5'),
                                ('https://proxy.invalid/anthropic', MODEL),
                                (ENDPOINT, 'claude-sonnet-4-5')):
            item = providers.normalize({'id': 'synthetic', 'label': 'Synthetic', 'protocol': 'anthropic',
                'base_url': endpoint, 'model': model, 'retry_count': 0})
            with self.subTest(endpoint=endpoint, model=model), \
                 patch.object(providers, 'get_provider', return_value=item):
                session = transport.AgentSession('synthetic', model, [{'role': 'user', 'content': 'Task'}])
                with patch.object(transport, '_request_with_retry', return_value=('json', reply())):
                    session.step()
                with self.assertRaises(ValueError):
                    session.export_native_state()
                state = {**native(), 'base_url': endpoint, 'model': model, 'index': 1}
                with self.assertRaises(ValueError):
                    transport.AgentSession('synthetic', model, [
                        {'role': 'user', 'content': 'Task'}, {'role': 'assistant', 'content': 'Visible answer'},
                        {'role': 'user', 'content': 'Continue'}], native_turns=[state])


if __name__ == '__main__':
    unittest.main(verbosity=2)
