"""Wire-size reduction preserves input contracts and stable replay prefixes."""
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers
import transport
from native_tools import SCHEMAS


class ToolSchemaCompactionTests(unittest.TestCase):
    def test_only_empty_schema_annotations_removed_not_business_values(self):
        original = {'type': 'object', 'description': '', 'required': [],
                    'properties': {'description': {'type': 'string', 'description': ''},
                                   'required': {'type': 'array', 'items': {'type': 'object', 'required': []}}},
                    'default': {'description': '', 'required': []},
                    'examples': [{'description': '', 'required': []}],
                    'enum': [{'description': '', 'required': []}]}
        before = copy.deepcopy(original)
        result = transport.compact_tool_schema(original)
        self.assertEqual(original, before)
        self.assertNotIn('description', result)
        self.assertNotIn('required', result)
        self.assertEqual(result['properties']['description'], {'type': 'string'})
        self.assertEqual(result['properties']['required']['items'], {'type': 'object'})
        for key in ('default', 'examples', 'enum'):
            self.assertEqual(result[key], original[key])

    def test_nested_schema_contracts_and_nonempty_annotations_survive(self):
        value = {'description': 'useful', 'required': ['x'], 'additionalProperties': False,
                 '$defs': {'x': {'description': '', 'type': 'integer', 'minimum': 1}},
                 'anyOf': [{'required': [], 'properties': {'x': {'description': 'x'}}}],
                 'items': {'description': '', 'required': [], 'type': 'object'}}
        result = transport.compact_tool_schema(value)
        self.assertEqual(result['description'], 'useful')
        self.assertEqual(result['required'], ['x'])
        self.assertIs(result['additionalProperties'], False)
        self.assertEqual(result['$defs']['x'], {'type': 'integer', 'minimum': 1})
        self.assertEqual(result['anyOf'], [{'properties': {'x': {'description': 'x'}}}])
        self.assertEqual(transport.compact_tool_schema(result), result)

    def test_every_native_schema_keeps_validation_contract_and_reduces_size(self):
        # Compare after stripping ONLY the two semantically empty annotations.
        def contracts(value):
            if isinstance(value, list): return [contracts(x) for x in value]
            if not isinstance(value, dict): return value
            return {k: contracts(v) for k, v in value.items()
                    if not (k == 'description' and v == '' or k == 'required' and v == [])}
        compact = [transport.compact_tool_schema(row['parameters']) for row in SCHEMAS]
        originals = [row['parameters'] for row in SCHEMAS]
        self.assertEqual(contracts(compact), contracts(originals))
        self.assertLess(len(json.dumps(compact)), len(json.dumps(originals)))

    def test_wire_schema_stable_across_protocols_and_steps(self):
        tools = [{'name': 'fixture', 'description': 'fixture',
                  'parameters': {'type': 'object', 'description': '', 'required': [],
                                 'properties': {'x': {'type': 'string', 'description': ''}}}}]
        before = copy.deepcopy(tools)
        for protocol in providers.PROTOCOLS:
            item = providers.normalize({'id': 'test', 'protocol': protocol,
                'base_url': 'https://example.invalid', 'model': 'exact', 'auth': {'mode': 'none'}})
            with patch.object(providers, 'get_provider', return_value=item):
                session = transport.AgentSession('test', 'exact', [{'role': 'user', 'content': 'x'}], tools=tools)
            _, first = session._payload(session.history)
            _, second = session._payload(session.history + [{'role': 'user', 'content': 'next'}])
            self.assertEqual(first['tools'], second['tools'])
            row = first['tools'][0]
            schema = row['input_schema'] if protocol == 'anthropic' else (row['function'] if protocol == 'chat_completions' else row)['parameters']
            self.assertEqual(schema, {'type': 'object', 'properties': {'x': {'type': 'string'}}})
        self.assertEqual(tools, before)

    def test_state_field_constraints_survive_all_wire_protocols(self):
        from context_state import STATE_FIELDS
        tool = next(row for row in SCHEMAS if row['name'] == 'task_state_update')
        for protocol in providers.PROTOCOLS:
            with self.subTest(protocol=protocol):
                item = providers.normalize({'id': 'test', 'protocol': protocol,
                    'base_url': 'https://example.invalid', 'model': 'exact', 'auth': {'mode': 'none'}})
                with patch.object(providers, 'get_provider', return_value=item):
                    session = transport.AgentSession('test', 'exact', [{'role': 'user', 'content': 'x'}], tools=[tool])
                _, payload = session._payload(session.history)
                row = payload['tools'][0]
                schema = row['input_schema'] if protocol == 'anthropic' else (row['function'] if protocol == 'chat_completions' else row)['parameters']
                state = schema['properties']['state']
                self.assertEqual(set(state['properties']), set(STATE_FIELDS))
                self.assertIs(state['additionalProperties'], False)
                for field in STATE_FIELDS:
                    self.assertEqual(state['properties'][field]['items']['required'], ['text', 'sources'])

    def test_legacy_schema_prefix_falls_back_without_replaying_private_thinking(self):
        tools = [{'name': 'fixture', 'description': 'fixture',
                  'parameters': {'type': 'object', 'properties': {}, 'required': []}}]
        item = providers.normalize({'id': 'test', 'protocol': 'anthropic',
            'base_url': 'https://example.invalid', 'model': 'exact', 'auth': {'mode': 'none'}})
        first = [{'role': 'user', 'content': 'first'}]
        with patch.object(providers, 'get_provider', return_value=item):
            session = transport.AgentSession('test', 'exact', first, tools=tools)
            new_prefix = session._prefix_hash(first)
            session.tools = copy.deepcopy(tools)
            old_prefix = session._prefix_hash(first)
            self.assertNotEqual(new_prefix, old_prefix)
            turn = {**session._native_binding(), 'index': 1, 'prefix_hash': old_prefix, 'trace': [
                {'role': 'assistant', 'content': [
                    {'type': 'thinking', 'thinking': 'PRIVATE_SYNTHETIC', 'signature': 'sig'},
                    {'type': 'text', 'text': 'visible answer'}]}]}
            resumed = transport.AgentSession('test', 'exact',
                first + [{'role': 'assistant', 'content': 'visible answer'},
                         {'role': 'user', 'content': 'continue'}], tools=tools, native_turns=[turn])
        self.assertNotIn('PRIVATE_SYNTHETIC', json.dumps(resumed.history))
        self.assertIn('visible answer', json.dumps(resumed.history))


if __name__ == '__main__':
    unittest.main()
