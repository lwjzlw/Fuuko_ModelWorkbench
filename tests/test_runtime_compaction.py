"""Bounded runtime handoffs: synthetic protocols, no live models or user data."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers
import runtime_compaction as compact
import transport
from token_estimation import estimate_text
from handoff import serialize
from test_harness_checkpoint import trace_for, text_of, envelope
from test_handoff_worker import reply


def answer(request):
    material = json.loads(request['model_input'])
    source = material['sources'][0]
    quote = source['text'][:40]
    return {'ok': True, 'protocol': 'chat_completions', 'usage': {'prompt_tokens': 10, 'completion_tokens': 20},
            'derived_summary': {'schema_version': 1, 'items': [
                {'section': section, 'text': 'Derived task state ' + section, 'verification': 'reported',
                 'sources': [{'source_id': source['source_id'], 'quote': quote}]}
                for section in ('objective', 'unfinished', 'next_action')]}}


class RuntimeCompactionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='runtime-compaction-')
        self.addCleanup(self.temp.cleanup)
        self.data = Path(self.temp.name)
        providers.configure(self.data)
        providers.save_provider({'id': 'fixture', 'label': 'Synthetic fixture', 'protocol': 'chat_completions',
            'base_url': 'http://127.0.0.1:9', 'model': 'exact-fixture', 'models': ['exact-fixture'],
            'auth': {'mode': 'none'}, 'retry_count': 0, 'timeout_seconds': 5, 'max_output_tokens': 1024})
        self.request = {'data_dir': str(self.data), 'provider': 'fixture', 'model': 'exact-fixture'}
        self.initial = [{'role': 'user', 'content': 'Keep all original files and verify the completed changes.'}]

    def run_compactor(self, value, protocol='chat_completions', count=2, size=5000, budget=18000):
        return value(self.initial, trace_for(protocol, count=count, text='Public receipt data. ' + 'x' * size),
                     protocol, task_state='Unfinished validation remains.', max_chars=budget,
                     binding={'provider': 'fixture', 'model': 'exact-fixture', 'protocol': protocol,
                              'base_url': 'http://127.0.0.1:9'})

    def test_three_protocols_keep_notes_refs_no_private_state_and_bounded_checkpoint(self):
        for protocol in ('chat_completions', 'anthropic', 'responses'):
            calls = []
            def runner(request):
                calls.append(request)
                return answer(request)
            value = compact.RuntimeCompactor(self.request, runner=runner)
            result = self.run_compactor(value, protocol=protocol)
            self.assertEqual(len(calls), 1)
            self.assertNotIn('PRIVATE_', calls[0]['model_input'])
            self.assertEqual(result[0], self.initial[0])
            self.assertIn('exact latest constraint 1', text_of(result[-1]))
            row = result[len(self.initial)]
            packet = json.loads(text_of(row))
            self.assertIn('derived_semantic_summary', packet)
            self.assertEqual(packet['tool_count'], 2)
            self.assertEqual(len(packet['receipts']), 2)
            self.assertLessEqual(len(json.dumps(row, ensure_ascii=False)), 18000)
            self.assertEqual(value.status, 'included')

    def test_budget_retries_share_one_summary_but_new_receipts_get_new_boundary(self):
        runner = Mock(side_effect=answer)
        value = compact.RuntimeCompactor(self.request, runner=runner)
        for budget in (18000, 9000, 4500):
            self.run_compactor(value, budget=budget)
        self.assertEqual(runner.call_count, 1)
        self.run_compactor(value, count=3)
        self.assertEqual(runner.call_count, 2)

    def test_original_source_fingerprint_must_match_before_summary(self):
        from handoff_worker import source_fingerprint
        current = source_fingerprint('fixture', 'exact-fixture')
        value = compact.RuntimeCompactor({**self.request, 'source_fingerprint': current}, runner=Mock())
        self.assertEqual(value.request['source_fingerprint'], current)
        with self.assertRaisesRegex(ValueError, '来源已变化'):
            compact.RuntimeCompactor({**self.request, 'source_fingerprint': '0' * 64}, runner=Mock())

    def test_small_window_adapts_excerpts_or_skips_without_request(self):
        runner = Mock(side_effect=answer)
        value = compact.RuntimeCompactor(self.request, runner=runner)
        value.max_input_tokens = 2200
        result = self.run_compactor(value, count=20)
        self.assertEqual(runner.call_count, 1)
        self.assertLessEqual(estimate_text(serialize(runner.call_args.args[0]['model_input'])), 2200)
        self.assertIn('derived_semantic_summary', json.loads(text_of(result[1])))
        runner = Mock(side_effect=answer)
        value = compact.RuntimeCompactor(self.request, runner=runner)
        value.max_input_tokens = 0
        result = self.run_compactor(value)
        runner.assert_not_called()
        self.assertNotIn('derived_semantic_summary', json.loads(text_of(result[1])))

    def test_summary_worker_timeout_has_duration_and_unknown_usage_without_retry(self):
        usage = []
        runner = Mock(side_effect=TimeoutError())
        value = compact.RuntimeCompactor(self.request, runner=runner, usage_listener=lambda *args: usage.append(args))
        with patch.object(compact, 'time') as clock:
            clock.monotonic.side_effect = [1, 3.25]
            self.run_compactor(value)
            self.run_compactor(value, budget=9000)
        self.assertEqual(value.last_elapsed_ms,2250)
        self.assertEqual(usage,[({},None,1)])
        self.assertEqual(runner.call_count,1)

    def test_summary_failure_reports_usage_once_and_falls_back_without_retry(self):
        usage, notices = [], []
        runner = Mock(return_value={'ok': False, 'protocol': 'responses', 'usage': {'input_tokens': 17}})
        value = compact.RuntimeCompactor(self.request, runner=runner,
            listener=notices.append, usage_listener=lambda *args: usage.append(args))
        for budget in (18000, 9000):
            result = self.run_compactor(value, budget=budget)
            self.assertNotIn('derived_semantic_summary', json.loads(text_of(result[1])))
        self.assertEqual(runner.call_count, 1)
        self.assertEqual(usage, [({'input_tokens': 17}, 'responses', 1)])
        self.assertEqual(value.status, 'fallback')
        self.assertEqual(len(notices), 2)

    def test_unsettled_command_skips_semantics_and_resumes_after_settled(self):
        allowed, runner = [False], Mock(side_effect=answer)
        value = compact.RuntimeCompactor(self.request, allowed=lambda: allowed[0], runner=runner)
        self.run_compactor(value)
        runner.assert_not_called()
        self.assertEqual(value.status, 'pending_command')
        allowed[0] = True
        self.run_compactor(value)
        self.assertEqual(runner.call_count, 1)

    def test_incomplete_batch_rejected_before_any_model(self):
        runner = Mock(side_effect=answer)
        value = compact.RuntimeCompactor(self.request, runner=runner)
        with self.assertRaises(ValueError):
            value(self.initial, trace_for('chat_completions')[:-2], 'chat_completions', task_state='',
                  max_chars=18000, binding={'protocol': 'chat_completions'})
        runner.assert_not_called()

    def test_invalid_quote_and_invented_acceptance_never_enter_checkpoint(self):
        for change in ('quote', 'accepted', 'extra_field'):
            def runner(request):
                result = answer(request)
                item = result['derived_summary']['items'][0]
                if change == 'quote': item['sources'][0]['quote'] = 'This quotation is fabricated'
                elif change == 'accepted': item['verification'] = 'user_accepted'
                else: item['permission'] = 'administrator'
                return result
            value = compact.RuntimeCompactor(self.request, runner=runner)
            result = self.run_compactor(value)
            self.assertNotIn('derived_semantic_summary', json.loads(text_of(result[1])))
            self.assertEqual(value.status, 'fallback')

    def test_input_is_bounded_and_all_originals_unchanged(self):
        initial = copy.deepcopy(self.initial)
        trace = trace_for('chat_completions', count=100, text='large visible ' * 1000)
        original = copy.deepcopy(trace)
        runner = Mock(side_effect=answer)
        value = compact.RuntimeCompactor(self.request, runner=runner)
        value(initial, trace, 'chat_completions', task_state='state', max_chars=18000, binding={'protocol': 'chat_completions'})
        self.assertEqual(trace, original)
        self.assertEqual(initial, self.initial)
        self.assertLessEqual(len(runner.call_args.args[0]['model_input']), compact.INPUT_CHARS)

    def test_child_timeout_and_interrupt_kill_before_propagating(self):
        for failure in (subprocess.TimeoutExpired('child', 305), KeyboardInterrupt()):
            process = Mock()
            process.communicate.side_effect = [failure, (b'', b'')]
            with patch.object(compact.subprocess, 'Popen', return_value=process), self.assertRaises(type(failure)):
                compact.run_summary({'synthetic': True})
            process.kill.assert_called_once()

    def test_native_loop_two_boundaries_preserves_archive_and_never_reexecutes_tools(self):
        summaries, events, sent = Mock(side_effect=answer), [], []
        compactor = compact.RuntimeCompactor(self.request, runner=summaries)
        names = [{'name': 'read_file', 'parameters': {'type': 'object', 'properties': {}}}]
        session = transport.AgentSession('fixture', 'exact-fixture', self.initial, tools=names,
            max_tokens=1024, checkpoint_context=lambda: 'Still verify next result.',
            checkpoint_listener=events.append, runtime_compactor=compactor)
        counter = [0]
        def primary(item, path, payload, **options):
            sent.append(copy.deepcopy(payload))
            counter[0] += 1
            raw = reply('chat_completions', 'Visible primary response', tool=counter[0] < 3)[1]
            message = raw['choices'][0]['message']
            message['reasoning_content'] = 'PRIVATE_REASONING_SENTINEL'
            if counter[0] < 3:
                message['tool_calls'][0]['id'] = 'call-' + str(counter[0])
            return 'json', raw
        from harness_eval import SyntheticTokenWindow
        with patch.object(transport, '_request_with_retry', side_effect=primary), SyntheticTokenWindow(15000):
            result = session.step()
            self.assertEqual([call['id'] for call in result['calls']], ['call-1'])
            result = session.step(tool_results=[{'id': 'call-1', 'content': envelope('call-1', result='x' * 50000)}])
            self.assertEqual([call['id'] for call in result['calls']], ['call-2'])
            result = session.step(tool_results=[{'id': 'call-2', 'content': envelope('call-2', result='y' * 50000)}])
        self.assertFalse(result['calls'])
        self.assertEqual(summaries.call_count, 2)
        self.assertEqual(len(sent), 3)
        self.assertEqual([event['count'] for event in events], [1, 2])
        self.assertTrue(all(event['semantic_status'] == 'included' for event in events))
        self.assertTrue(all(event['request_chars_after'] < event['request_chars_before'] for event in events))
        archive = session.export_native_state()
        self.assertIn('x' * 50000, json.dumps(archive))
        self.assertIn('y' * 50000, json.dumps(archive))
        self.assertFalse(archive['replayable'])

    def test_real_summary_subprocess_three_protocols_no_tools_or_external_sockets(self):
        import test_handoff_manager
        fixture = test_handoff_manager.HandoffManagerTests()
        fixture.setUp()
        try:
            for protocol in ('chat_completions', 'anthropic', 'responses'):
                fixture.protocol = protocol
                fixture.configure()
                request = {**self.request, 'data_dir': str(fixture.store.data_dir)}
                value = compact.RuntimeCompactor(request)
                result = self.run_compactor(value, protocol=protocol)
                self.assertEqual(value.status, 'included')
                self.assertIn('derived_semantic_summary', json.loads(text_of(result[1])))
                payload = fixture.requests[-1][0]
                self.assertNotIn('tools', payload)
                self.assertEqual(payload['model'], 'exact-fixture')
            self.assertEqual(len(fixture.requests), 3)
            self.assertEqual(len(list(fixture.bootstrap.glob('ready-*'))), 3)
        finally:
            fixture.tearDown()

    @unittest.skipUnless(os.name == 'nt', 'production cancellation uses Windows child trees')
    def test_cancel_parent_kills_real_summary_child(self):
        import ctypes
        from ctypes import wintypes
        import test_handoff_manager
        from native_tools import kill_tree
        from handoff_worker import source_fingerprint
        fixture = test_handoff_manager.HandoffManagerTests()
        fixture.setUp()
        parent = None
        try:
            fixture.mode = 'delay'
            request = {'data_dir': str(fixture.store.data_dir), 'provider': 'fixture',
                       'model': 'exact-fixture', 'source_fingerprint': source_fingerprint('fixture', 'exact-fixture'),
                       'model_input': json.dumps({'sources': [{'source_id': 'synthetic', 'text': 'Synthetic public data only.'}]})}
            child_file = fixture.root / 'owned-summary-child.txt'
            script = ('import json,sys\nfrom pathlib import Path\nimport mw_paths\nimport runtime_compaction as c\n'
                      'launch=c.subprocess.Popen\n'
                      'def owned(*a,**k):\n'
                      ' p=launch(*a,**k)\n'
                      ' Path(' + repr(str(child_file)) + ').write_text(str(p.pid),encoding="ascii")\n'
                      ' return p\n'
                      'c.subprocess.Popen=owned\n'
                      'print(json.dumps(c.run_summary(json.load(sys.stdin))))\n')
            parent = subprocess.Popen([sys.executable, '-X', 'utf8', '-c', script], cwd=ROOT,
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      creationflags=subprocess.CREATE_NO_WINDOW)
            parent.stdin.write(json.dumps(request).encode('utf-8'))
            parent.stdin.close()
            self.assertTrue(fixture.entered.wait(5), 'summary child did not reach loopback fixture')
            child_pid = int(child_file.read_text(encoding='ascii'))
            kernel = ctypes.WinDLL('kernel32', use_last_error=True)
            kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = kernel.OpenProcess(0x1000, False, child_pid)
            self.assertTrue(handle)
            try:
                kill_tree(parent.pid)
                parent.wait(timeout=5)
                code = wintypes.DWORD(259)
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    self.assertTrue(kernel.GetExitCodeProcess(handle, ctypes.byref(code)))
                    if code.value != 259:
                        break
                    time.sleep(.05)
                self.assertNotEqual(code.value, 259, 'owned summary child survived parent cancellation')
            finally:
                kernel.CloseHandle(handle)
            self.assertEqual(len(fixture.requests), 1)
        finally:
            if parent is not None:
                if parent.poll() is None:
                    kill_tree(parent.pid)
                    parent.wait(timeout=5)
                parent.stdout.close()
                parent.stderr.close()
            fixture.tearDown()


if __name__ == '__main__':
    unittest.main()
