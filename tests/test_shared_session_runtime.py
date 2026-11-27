"""Host compatibility and late-bound policy adapter for the shared runtime."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers
import transport
from ai_platform.agent_runtime import native_session
from ai_platform.contracts.inference import MicuError


class SharedSessionRuntimeTests(unittest.TestCase):
    def test_host_uses_shared_methods_and_compatible_helpers(self):
        self.assertTrue(issubclass(transport.AgentSession, native_session.NativeSession))
        for name in ('export_native_state', '_payload', '_read_response'):
            self.assertIs(getattr(transport.AgentSession, name), getattr(native_session.NativeSession, name))
        # The host adds an explicit continuation boundary; ordinary steps still
        # delegate unchanged to the shared runtime instead of copying its loop.
        runtime = object.__new__(transport.AgentSession)
        results, notes = [{'id':'call', 'content':'result'}], ['human note']
        with patch.object(native_session.NativeSession, 'step', autospec=True, return_value={'text':'done'}) as step:
            self.assertEqual(runtime.step(results, notes), {'text':'done'})
            step.assert_called_once_with(runtime, tool_results=results, user_notes=notes)
        for name in ('_text_parts', '_user_note', 'compact_tool_schema'):
            self.assertIs(getattr(transport, name), getattr(native_session, name))
        self.assertIs(providers.MicuError, MicuError)

    def test_credentials_and_transport_are_resolved_after_construction(self):
        item = providers.normalize({'id': 'fixture', 'label': 'Fixture', 'protocol': 'chat_completions',
            'base_url': 'http://127.0.0.1', 'model': 'fixture-model', 'models': ['fixture-model'],
            'auth': {'mode': 'bearer'}, 'retry_count': 0})
        with patch.object(providers, 'get_provider', return_value=item):
            runtime = transport.AgentSession('fixture', 'fixture-model', [{'role': 'user', 'content': 'task'}])
        response = {'choices': [{'message': {'role': 'assistant', 'content': 'final'}, 'finish_reason': 'stop'}]}
        with patch.object(providers, 'get_key', return_value='SYNTHETIC_RUNTIME_KEY') as key, \
             patch.object(transport, '_request', return_value=('json', response)) as request:
            self.assertEqual(runtime.step()['text'], 'final')
        key.assert_called_once_with('fixture', expected=runtime.item)
        self.assertEqual(request.call_args.kwargs['key'], 'SYNTHETIC_RUNTIME_KEY')
        self.assertEqual(request.call_count, 1)


if __name__ == '__main__':
    unittest.main()
