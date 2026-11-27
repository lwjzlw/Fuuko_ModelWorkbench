"""Worker consumes the public batch engine with synthetic tools and session."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import worker
from ai_platform.agent_runtime import tool_batch


class SharedBatchIntegrationTests(unittest.TestCase):
    def test_worker_uses_public_batch_and_preserves_receipt_order(self):
        events = []
        class Tools:
            schemas = [{'name': 'read_file', 'description': '', 'parameters': {'type': 'object'}}]
            def __init__(self, *args, **kwargs): pass
            def call(self, name, arguments):
                events.append('execute')
                return {'content': 'synthetic evidence'}
            def record_tool_receipt(self, name, arguments, payload, identity):
                events.append('persist')
            def close(self): events.append('close')
        class Session:
            def __init__(self, **kwargs): self.first = True
            def step(self, tool_results=None):
                if self.first:
                    self.first = False
                    return {'calls': [{'id': 'call-1', 'name': 'read_file', 'arguments': {'path': 'fixture.txt'}}]}
                assert tool_results[0]['id'] == 'call-1'
                assert json.loads(tool_results[0]['content'])['result']['content'] == 'synthetic evidence'
                return {'text': 'synthetic final', 'calls': []}
        def emit(kind, **value):
            if kind == 'tool': events.append(value['status'])
        with tempfile.TemporaryDirectory(prefix='shared-batch-host-') as directory:
            request = worker.checked_request({'provider': 'synthetic', 'model': 'synthetic',
                'workspace': directory, 'data_dir': str(Path(directory)/'data'), 'run_id': 'synthetic', 'project_id': 'synthetic',
                'mode': 'read', 'messages': [{'role': 'user', 'content': 'synthetic'}]})
            with patch.object(worker.transport, 'configure'), patch.object(worker, 'emit', side_effect=emit), \
                    patch.object(worker, 'system_prompt_parts', return_value=('stable', 'context')), \
                    patch.object(tool_batch, 'run_tool_batch', wraps=tool_batch.run_tool_batch) as shared:
                self.assertEqual(worker.run(request, session_factory=Session, tools_factory=Tools), 0)
            self.assertEqual(shared.call_count, 1)
            self.assertFalse(list(Path(directory).rglob('*.sqlite3')))
        self.assertEqual(events, ['running', 'execute', 'persist', 'complete', 'close'])


if __name__ == '__main__':
    unittest.main()
