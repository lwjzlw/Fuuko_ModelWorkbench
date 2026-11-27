"""Command capture/projection integration, using isolated data and synthetic output."""
import copy
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import native_tools
import worker
from store import Store


def captured(stdout='x' * 70000 + 'MIDDLE_DIAGNOSTIC' + 'y' * 70000,
             stderr='synthetic stderr', *, complete=True, exit_code=0, timed_out=False):
    values = {'stdout': stdout, 'stderr': stderr}
    details = {name: {'total_bytes': len(text.encode()), 'captured_bytes': len(text.encode()),
                      'eof': complete, 'read_error': False, 'limit_reached': False}
               for name, text in values.items()}
    return {'stdout': stdout[:30000] + stdout[-30000:] if len(stdout) > 65536 else stdout,
            'stderr': stderr[:30000] + stderr[-30000:] if len(stderr) > 65536 else stderr,
            'exit_code': exit_code, 'timed_out': timed_out,
            'truncated': any(len(text.encode()) > 65536 for text in values.values()),
            '_captured_output': values, '_capture_info': details}


class CommandOutputCaptureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='command-output-', dir=ROOT / 'tests')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        project_dir = self.root / 'project'
        project_dir.mkdir()
        self.store = Store(self.root / 'data')
        project = self.store.add_project('Synthetic', str(project_dir))
        chat = self.store.create_chat(project['id'], 'fixture', 'model')
        user = self.store.add_message(chat['id'], 'user', 'Run the synthetic fixture once.')
        message = self.store.add_message(chat['id'], 'assistant', '', provider='fixture',
                                         model='model', status='pending')
        self.request = worker.checked_request({
            'provider': 'fixture', 'model': 'model', 'workspace': str(project_dir),
            'data_dir': str(self.root / 'data'), 'project_id': project['id'], 'chat_id': chat['id'],
            'source_message_id': user['id'], 'assistant_message_id': message['id'],
            'run_id': 'synthetic-command', 'mode': 'full',
            'messages': [{'role': 'user', 'content': user['content']}], 'max_steps': 8})
        self.tools = native_tools.NativeTools(self.request)
        self.addCleanup(self.tools.close)

    def command(self, source, *, bound=True):
        with (patch.object(native_tools.shutil, 'which', return_value='synthetic-powershell'),
              patch.object(native_tools, 'run_process', return_value=copy.deepcopy(source)) as process):
            result = (self.tools.call_bound('run_command', {'script': 'synthetic fixture'}, 'command-1')
                      if bound else self.tools.call('run_command', {'script': 'synthetic fixture'}))
        self.assertEqual(process.call_count, 1)
        return result, process.call_args

    def record(self, value):
        self.tools.record_tool_receipt('run_command', {'script': 'synthetic fixture'},
                                       {'ok': True, 'result': value}, 'command-1')

    def test_long_output_short_projection_recovers_missing_middle(self):
        result, invocation = self.command(captured())
        self.assertEqual(invocation.kwargs['capture_limit'], 4 * 1024 * 1024)
        self.assertNotIn('MIDDLE_DIAGNOSTIC', result['stdout'])
        self.assertLessEqual(len(json.dumps(result, ensure_ascii=False)), native_tools.COMMAND_INLINE_CHARS)
        self.assertTrue(result['output_capture']['complete'])
        self.assertEqual(self.tools._tool_call_id, '')
        self.record(result)
        found = self.tools.history_evidence_find(self.request['assistant_message_id'],
                                                  'MIDDLE_DIAGNOSTIC', 'command-1')
        page = self.tools.history_evidence(**found['matches'][0]['read_arguments'])
        self.assertIn('MIDDLE_DIAGNOSTIC', page['content'])
        self.assertEqual(page['source_sha256'], result['output_evidence']['source_sha256'])
        self.assertNotIn('_captured_output', json.dumps(self.tools.tool_ledger))
        self.assertNotIn('_capture_info', json.dumps(self.tools.receipts))

    def test_small_output_is_not_archived(self):
        with patch.object(self.tools.store, 'save_command_output') as save:
            result, _ = self.command(captured('tiny 中文😀'))
        save.assert_not_called()
        self.assertEqual(result['stdout'], 'tiny 中文😀')
        self.assertNotIn('output_evidence', result)
        self.assertFalse(result['truncated'])

    def test_medium_output_and_escaping_trigger_projection_before_64k(self):
        result, _ = self.command(captured('\x01' * 15000))
        self.assertTrue(result['output_archived'])
        self.assertLessEqual(len(json.dumps(result, ensure_ascii=False)), native_tools.COMMAND_INLINE_CHARS)
        self.assertIn('output_capture', worker.render_tool_payload({'ok': True, 'result': result}))

    def test_output_between_8k_and_old_20k_limit_has_full_readback(self):
        text = 'start-' + 'x' * 5000 + 'MEDIUM_DIAGNOSTIC' + 'y' * 5000 + '-end'
        result, _ = self.command(captured(text))
        self.assertTrue(result['output_archived'])
        self.assertLessEqual(len(json.dumps(result, ensure_ascii=False)), native_tools.COMMAND_INLINE_CHARS)
        self.assertNotIn('MEDIUM_DIAGNOSTIC', result['stdout'])
        self.record(result)
        found = self.tools.history_evidence_find(self.request['assistant_message_id'],
                                                'MEDIUM_DIAGNOSTIC', 'command-1')
        page = self.tools.history_evidence(**found['matches'][0]['read_arguments'])
        self.assertIn('MEDIUM_DIAGNOSTIC', page['content'])
        self.assertEqual(page['source_sha256'], result['output_evidence']['source_sha256'])

    def test_save_failure_preserves_exit_status_and_warning_under_wire_budget(self):
        for exception in (OSError('synthetic failure'), ValueError('synthetic quota')):
            with self.subTest(exception=type(exception).__name__):
                with patch.object(self.tools.store, 'save_command_output', side_effect=exception):
                    result, _ = self.command(captured('\x01' * 70000, '\x02' * 70000,
                                                      exit_code=7, timed_out=True))
                self.assertFalse(result['output_archived'])
                self.assertNotIn('output_evidence', result)
                self.assertEqual(result['exit_code'], 7)
                self.assertTrue(result['timed_out'])
                self.assertLessEqual(len(json.dumps(result, ensure_ascii=False)), native_tools.COMMAND_INLINE_CHARS)
                wire = worker.render_tool_payload({'ok': False, 'result': result})
                self.assertIn('未能保存', wire)
                self.assertIn('盲目重跑', wire)
                self.assertIn('output_capture', wire)

    def test_partial_capture_keeps_observed_tail_separate_from_prefix(self):
        source = captured('prefix-' + 'x' * 70000, complete=False)
        source['stdout'] = 'prefix\n[omitted]\nOBSERVED_END'
        source['_capture_info']['stdout']['limit_reached'] = True
        source['_capture_info']['stdout']['total_bytes'] = 5000000
        with patch.object(self.tools.store, 'save_command_output',
                          wraps=self.tools.store.save_command_output) as save:
            result, _ = self.command(source)
        saved = save.call_args.args[-1]
        self.assertFalse(saved['output_capture']['complete'])
        self.assertNotIn('OBSERVED_END', saved['stdout'])
        self.assertIn('OBSERVED_END', saved['observed_tail_preview']['stdout'])
        self.assertIn('OBSERVED_END', result['stdout'])
        self.assertIn('前缀', result['output_notice'])
        self.assertIn('不连续', result['output_notice'])

    def test_incomplete_small_output_is_not_claimed_complete(self):
        result, _ = self.command(captured('short prefix', complete=False))
        self.assertTrue(result['output_archived'])
        self.assertFalse(result['output_capture']['complete'])
        self.assertIn('EOF', result['output_notice'])

    def test_full_stream_is_redacted_before_the_preview_cut(self):
        synthetic = 'sk-' + 'SYNTHETIC_' * 5
        source = captured('x' * 3995 + ' ' + synthetic + ' ' + 'y' * 70000)
        result, _ = self.command(source)
        self.record(result)
        self.assertNotIn('sk-', result['stdout'])
        self.assertNotIn(synthetic, json.dumps(result))
        page = self.tools.history_evidence(**result['output_evidence']['read_arguments'])
        self.assertNotIn(synthetic, page['content'])
        self.assertIn('疑似凭据已隐藏', page['content'])

    def test_binding_clears_after_exception_and_rejects_nested_binding(self):
        with patch.object(self.tools, 'call', side_effect=RuntimeError('synthetic')):
            with self.assertRaises(RuntimeError):
                self.tools.call_bound('run_command', {}, 'id')
        self.assertEqual(self.tools._tool_call_id, '')
        self.tools._tool_call_id = 'busy'
        with self.assertRaises(native_tools.ToolError):
            self.tools.call_bound('run_command', {}, 'other')
        self.tools._tool_call_id = ''
        for identity in ('', 'x' * 301, '\x00', 1):
            with self.subTest(identity=repr(identity)), self.assertRaises(native_tools.ToolError):
                self.tools.call_bound('run_command', {}, identity)

    def test_unbound_and_admin_calls_keep_existing_execution_path(self):
        plain = {'stdout': 'old preview', 'stderr': '', 'exit_code': 0,
                 'timed_out': False, 'truncated': False}
        result, invocation = self.command(plain, bound=False)
        self.assertEqual({key:value for key,value in result.items() if key != 'launch_context'}, plain)
        self.assertEqual(result['launch_context'], {'cwd': str(self.tools.workspace),
            'workspace': str(self.tools.workspace), 'development_copy_id': '', 'semantics': 'launch_only'})
        self.assertNotIn('capture_limit', invocation.kwargs)
        with (patch.object(native_tools.shutil, 'which', return_value='synthetic'),
              patch.object(native_tools, 'run_elevated', return_value=dict(plain)) as elevated,
              patch.object(native_tools, 'run_process') as process):
            result = self.tools.call_bound('run_command', {'script': 'fixture', 'elevated': True}, 'admin')
        self.assertEqual({key:value for key,value in result.items() if key != 'launch_context'}, plain)
        self.assertEqual(result['launch_context'], {'cwd': str(self.tools.workspace),
            'workspace': str(self.tools.workspace), 'development_copy_id': '', 'semantics': 'launch_only'})
        elevated.assert_called_once()
        process.assert_not_called()

    def test_process_snapshot_reports_read_error_and_never_claims_eof(self):
        class BrokenPipe(io.BytesIO):
            def read(self, size=-1):
                raise OSError('synthetic pipe read failure')
        process = SimpleNamespace(stdin=io.BytesIO(), stdout=BrokenPipe(),
                                  stderr=io.BytesIO(b'ok'), returncode=0, wait=lambda **kw: 0)
        with (patch.object(native_tools.subprocess, 'Popen', return_value=process),
              patch('ai_platform.tools.process._windows_job', return_value=None)):
            result = native_tools.run_process(['synthetic'], cwd=self.root, capture_limit=1024)
        self.assertTrue(result['_capture_info']['stdout']['read_error'])
        self.assertFalse(result['_capture_info']['stdout']['eof'])
        self.assertTrue(result['_capture_info']['stderr']['eof'])

    def test_worker_round_trip_binds_saves_then_finds_and_reads_without_rerun(self):
        owner = self
        class Session:
            def __init__(self, **kwargs):
                self.step_number = 0
            def step(self, tool_results=None):
                self.step_number += 1
                if self.step_number == 1:
                    return {'calls': [{'id': 'command-1', 'name': 'run_command',
                                       'arguments': {'script': 'synthetic fixture'}}]}
                content = tool_results[0]['content']
                owner.assertNotIn('_captured_output', content)
                payload = json.loads(content)
                owner.assertTrue(payload['ok'])
                if self.step_number == 2:
                    owner.assertNotIn('MIDDLE_DIAGNOSTIC', content)
                    owner.assertLess(len(content), 21000)
                    ref = payload['result']['output_evidence']
                    return {'calls': [{'id': 'find-1', 'name': 'history_evidence_find',
                                       'arguments': {'message_id': ref['message_id'],
                                                     'call_id': ref['call_id'], 'query': 'MIDDLE_DIAGNOSTIC'}}]}
                if self.step_number == 3:
                    return {'calls': [{'id': 'read-1', 'name': 'history_evidence',
                                       'arguments': payload['result']['matches'][0]['read_arguments']}]}
                owner.assertIn('MIDDLE_DIAGNOSTIC', payload['result']['content'])
                return {'text': 'Synthetic evidence recovered.', 'calls': []}
        events = []
        with (patch.object(native_tools.shutil, 'which', return_value='synthetic'),
              patch.object(native_tools, 'run_process', return_value=captured()) as process,
              patch.object(worker.transport, 'configure'),
              patch.object(worker, 'emit', side_effect=lambda kind, **values: events.append({'type': kind, **values}))):
            self.assertEqual(worker.run(self.request, session_factory=Session), 0)
        process.assert_called_once()
        self.assertNotIn('_capture_info', json.dumps(events))
        self.assertEqual([event['type'] for event in events].count('result'), 1)


if __name__ == '__main__':
    unittest.main()
