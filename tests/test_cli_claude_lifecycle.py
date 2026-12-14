"""Claude run lifetime regressions. Real subprocesses, synthetic protocol, no model calls."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import cli_claude


CHILD = r'''
import json, sys, time
from pathlib import Path
scenario, log_path = sys.argv[1:]
def log(value):
    with open(log_path, 'a', encoding='utf-8') as stream:
        stream.write(json.dumps(value) + '\n')
def out(value): print(json.dumps(value), flush=True)
def read():
    value = sys.stdin.readline()
    return json.loads(value) if value else None
def state(value): out({'type':'system', 'subtype':'session_state_changed', 'state':value, 'sdk_host_only':True})
def result(text): out({'type':'result', 'subtype':'success', 'result':text, 'is_error':False, 'num_turns':1})
def control(tool, payload, identity):
    out({'type':'control_request', 'request_id':identity,
         'request':{'subtype':'can_use_tool','tool_name':tool,'input':payload}})
    value = read()
    log({'control':identity, 'response':value})
    if value is None:
        # Native sendRequest rejects on inputClosed before emitting the request;
        # this protocol fixture exposes the same lost channel to the host.
        out({'type':'result','subtype':'error_during_execution','is_error':True,
             'errors':['Tool permission request failed: AbortError: Stream closed']})
        sys.exit(17)
log({'pid':__import__('os').getpid()})
read(); read()
if scenario == 'exit': sys.exit(7)
if scenario == 'broken':
    out({'type':'fixture_raise'})
    time.sleep(60)
    sys.exit(8)
if scenario == 'legacy':
    result('legacy')
elif scenario == 'idle_first':
    state('running'); state('idle'); result('done')
elif scenario == 'ceiling':
    state('running'); result('waiting for background')
    time.sleep(60)
elif scenario == 'child_tree':
    import subprocess
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], stdin=subprocess.DEVNULL,
                             stdout=sys.stdout, stderr=sys.stderr)
    log({'owned_descendant_pid':child.pid})
    state('running'); result('waiting for background')
    time.sleep(60)
elif scenario == 'wait_answer_exit':
    state('requires_action')
    out({'type':'control_request','request_id':'dying','request':{'subtype':'can_use_tool','tool_name':'Bash','input':{}}})
    time.sleep(.03)
    sys.exit(9)
elif scenario == 'supplement':
    state('running'); result('first'); time.sleep(.05); state('idle')
    value = read(); log({'supplement':value})
    if value is None: sys.exit(18)
    state('running')
    control('Bash', {'command':'fixture only'}, 'after-note')
    result('after supplement'); state('idle')
else:
    state('running')
    out({'type':'system','subtype':'background_tasks_changed','tasks':[{'task_id':'fixture-background'}]})
    result('initial answer'); state('idle')
    time.sleep(.08)
    out({'type':'system','subtype':'task_notification','task_id':'fixture-background'})
    out({'type':'system','subtype':'background_tasks_changed','tasks':[]})
    state('running')
    control('Bash', {'command':'fixture only'}, 'background-bash')
    result('background answer')
    time.sleep(.08)
    state('requires_action')
    control('AskUserQuestion', {'questions':[{'question':'fixture question?','options':[{'label':'blue'}]}]}, 'background-question')
    state('running'); result('final answer'); state('idle')
log({'eof':read() is None})
'''


class Inbox:
    enabled = True

    def __init__(self):
        self.queue = []

    def take(self):
        values, self.queue = self.queue, []
        return values


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.life = cli_claude._RunLifecycle(clock=lambda: self.now)

    def state(self, value):
        return self.life.feed({'type': 'system', 'subtype': 'session_state_changed', 'state': value})

    def result(self):
        return self.life.feed({'type': 'result'})

    def test_result_while_running_waits_for_idle(self):
        self.state('running')
        self.assertFalse(self.result())
        self.assertTrue(self.state('idle'))

    def test_idle_before_result_and_legacy_result_both_finish(self):
        self.assertTrue(self.result())
        self.life.sent_input()
        self.assertFalse(self.state('idle'))
        self.assertTrue(self.result())

    def test_new_input_prevents_previous_result_from_ending_its_turn(self):
        self.state('running'); self.result(); self.life.sent_input()
        self.assertFalse(self.state('idle'))
        self.assertFalse(self.life.expired())

    def test_waiting_for_user_suspends_the_ceiling_even_after_result(self):
        self.state('running'); self.result(); self.state('requires_action')
        self.now = 10000
        self.assertFalse(self.life.expired())
        self.assertFalse(self.result())
        self.now += 10000
        self.assertFalse(self.life.expired())
        self.state('running')
        self.now += cli_claude.RUN_END_TIMEOUT
        self.assertTrue(self.life.expired())

    def test_new_main_output_clears_ceiling_but_subagent_output_does_not(self):
        self.state('running'); self.result()
        self.life.feed({'type': 'assistant', 'parent_tool_use_id': 'background'})
        self.now += cli_claude.RUN_END_TIMEOUT
        self.assertTrue(self.life.expired())
        self.life.feed({'type': 'stream_event', 'parent_tool_use_id': None})
        self.assertFalse(self.life.expired())

    def test_unknown_state_does_not_invent_new_lifecycle_semantics(self):
        self.state('future_state')
        self.assertIsNone(self.life.state)
        self.assertTrue(self.result())

    def tasks(self, *ids):
        return self.life.feed({'type': 'system', 'subtype': 'background_tasks_changed',
                               'tasks': [{'task_id': identity} for identity in ids]})

    def notification(self, identity='bg'):
        return self.life.feed({'type': 'system', 'subtype': 'task_notification', 'task_id': identity})

    def test_native_idle_with_live_background_does_not_close_stdin(self):
        self.state('running'); self.tasks('bg')
        self.assertFalse(self.result())
        self.assertFalse(self.state('idle'))
        self.assertFalse(self.notification())
        self.assertFalse(self.tasks())
        self.assertFalse(self.state('idle'))
        self.state('running'); self.assertFalse(self.result())
        self.assertTrue(self.state('idle'))

    def test_level_can_arrive_before_completion_notification_without_reusing_result(self):
        self.state('running'); self.tasks('bg'); self.result(); self.state('idle')
        self.tasks()
        self.assertFalse(self.state('idle'))
        self.notification()
        self.assertFalse(self.state('idle'))
        self.assertTrue(self.result())

    def test_late_empty_level_does_not_forget_result_after_completion(self):
        self.state('running'); self.tasks('bg'); self.result(); self.state('idle')
        self.notification(); self.assertFalse(self.result())
        self.tasks()
        self.assertTrue(self.state('idle'))

    def test_task_level_replaces_prior_set_without_waiting_for_missing_bookends(self):
        self.state('running'); self.tasks('one', 'two'); self.result()
        self.tasks('two')
        self.assertEqual(self.life.background_tasks, [{'task_id': 'two'}])
        self.assertFalse(self.state('idle'))
        self.tasks(); self.assertFalse(self.state('idle'))
        self.assertTrue(self.result())

    def test_live_background_job_is_not_cut_off_by_the_fallback_ceiling(self):
        self.state('running'); self.tasks('bg'); self.result(); self.state('idle')
        self.now = cli_claude.RUN_END_TIMEOUT * 10
        self.assertFalse(self.life.expired())
        self.tasks(); self.notification()
        self.now += cli_claude.RUN_END_TIMEOUT
        self.assertTrue(self.life.expired())

    def test_writer_closes_handle_even_after_failed_write(self):
        stream = mock.Mock()
        stream.write.side_effect = BrokenPipeError()
        writer = cli_claude._Writer(stream)
        self.assertFalse(writer.send({'x': 1}))
        self.assertTrue(writer.closed)
        writer.close()
        stream.close.assert_called_once()

    def test_child_env_requests_native_lifecycle_without_inheriting_overrides(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ, {
            'CLAUDE_CODE_SDK_READS_SESSION_STATE': '0', 'CLAUDE_OTHER': 'private',
        }):
            env = cli_claude.child_env(directory)
        self.assertEqual(env['CLAUDE_CODE_SDK_READS_SESSION_STATE'], '1')
        self.assertNotIn('CLAUDE_OTHER', env)


class ProcessLifecycleTests(unittest.TestCase):
    def exercise(self, scenario, answers=('允许', 'blue'), mode='full', approval='ask', ceiling=600,
                 timeout=4, raise_on_feed=False):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            script = root / 'child.py'
            script.write_text(CHILD, encoding='utf-8')
            log = root / 'events.jsonl'
            inbox, events, pending = Inbox(), [], list(answers)

            def emit(kind, **values):
                events.append({'type': kind, **values})
                if kind == 'tool' and values.get('status') == 'waiting' and pending:
                    inbox.queue.append({'id': str(len(events)), 'text': pending.pop(0),
                                        'kind': 'answer', 'question_id': values['call_id']})

            host = cli_claude._Host(emit, inbox, mode, {'approval': approval})
            mapper = cli_claude._Mapper(emit)
            if scenario == 'supplement':
                original_feed = mapper.feed

                def after_result(line):
                    value = original_feed(line)
                    if isinstance(value, dict) and value.get('type') == 'result' and mapper.results == 1:
                        inbox.queue.append({'id': 'note', 'text': 'keep going'})
                    return value

                mapper.feed = after_result
            if raise_on_feed:
                mapper.feed = mock.Mock(side_effect=RuntimeError('fixture mapper failed'))
            created = []
            popen = subprocess.Popen

            def spawn(*args, **kwargs):
                child = popen(*args, **kwargs)
                created.append(child)
                return child

            caught = None
            with mock.patch.object(cli_claude.subprocess, 'Popen', side_effect=spawn), \
                 mock.patch.object(cli_claude, 'POLL_SECONDS', .02), \
                 mock.patch.object(cli_claude, 'RUN_END_TIMEOUT', ceiling):
                started = time.monotonic()
                try:
                    code, error = cli_claude._execute([sys.executable, '-X', 'utf8', str(script), scenario, str(log)],
                        root, os.environ.copy(), 'fixture', mapper, host, timeout=timeout)
                except RuntimeError as exception:
                    caught = exception
                    code, error = None, ''
                elapsed = time.monotonic() - started
            self.assertLess(elapsed, 8)
            self.assertIsNotNone(created[0].poll(), 'owned CLI must be reaped')
            self.assertTrue(all(stream.closed for stream in (created[0].stdin, created[0].stdout, created[0].stderr)))
            rows = [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()]
            return code, error, rows, events, mapper, caught

    def test_delayed_background_bash_and_question_keep_full_approval_channel(self):
        code, _, rows, events, mapper, _ = self.exercise('background')
        self.assertEqual(code, 0)
        controls = [row['response']['response']['response'] for row in rows if 'control' in row]
        self.assertEqual([row['behavior'] for row in controls], ['allow', 'allow'])
        self.assertEqual(controls[1]['updatedInput']['answers'], {'fixture question?': 'blue'})
        self.assertEqual(sum(e.get('status') == 'waiting' for e in events), 2)
        self.assertEqual(mapper.results, 3)
        self.assertEqual(rows[-1], {'eof': True})

    def test_background_denial_preserves_user_choice(self):
        code, _, rows, _, _, _ = self.exercise('background', answers=('拒绝', 'blue'))
        self.assertEqual(code, 0)
        response = next(r['response']['response']['response'] for r in rows if 'control' in r)
        self.assertEqual(response['behavior'], 'deny')

    def test_background_read_mode_cannot_escalate(self):
        code, _, rows, events, _, _ = self.exercise('background', answers=('blue',), mode='read')
        self.assertEqual(code, 0)
        response = next(r['response']['response']['response'] for r in rows if 'control' in r)
        self.assertEqual(response['behavior'], 'deny')
        self.assertEqual(sum(e.get('status') == 'waiting' for e in events), 1)

    def test_explicit_approval_allow_and_deny_remain_supported(self):
        for approval, behavior in (('allow', 'allow'), ('deny', 'deny')):
            with self.subTest(approval=approval):
                code, _, rows, events, _, _ = self.exercise('background', answers=('blue',), approval=approval)
                self.assertEqual(code, 0)
                response = next(r['response']['response']['response'] for r in rows if 'control' in r)
                self.assertEqual(response['behavior'], behavior)
                self.assertEqual(sum(e.get('status') == 'waiting' for e in events), 1)

    def test_supplement_before_idle_starts_turn_with_live_approval(self):
        code, _, rows, events, mapper, _ = self.exercise('supplement')
        self.assertEqual(code, 0)
        self.assertEqual(mapper.results, 2)
        self.assertTrue(any('supplement' in row and row['supplement'] for row in rows))
        self.assertIn({'type': 'input_ack', 'ids': ['note']}, events)

    def test_idle_first_and_legacy_exit_cleanly(self):
        for scenario in ('idle_first', 'legacy'):
            with self.subTest(scenario=scenario):
                self.assertEqual(self.exercise(scenario)[0], 0)

    def test_no_idle_ceiling_stops_cli_instead_of_leaving_half_closed_channel(self):
        code, error, _, _, _, _ = self.exercise('ceiling', ceiling=.06)
        self.assertNotEqual(code, 0)
        self.assertIn('等待超时', error)

    def test_process_deadline_stops_and_reaps_owned_cli(self):
        self.assertNotEqual(self.exercise('ceiling', timeout=.08)[0], 0)

    @unittest.skipUnless(os.name == 'nt', 'Windows-owned tree termination')
    def test_timeout_also_stops_owned_descendant_holding_output_pipes(self):
        import ctypes
        from ctypes import wintypes
        code, _, rows, _, _, _ = self.exercise('child_tree', timeout=.2)
        self.assertNotEqual(code, 0)
        identity = next(row['owned_descendant_pid'] for row in rows if 'owned_descendant_pid' in row)
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel.OpenProcess(0x100000, False, identity)  # SYNCHRONIZE, read-only wait.
        if handle:
            try:
                self.assertEqual(kernel.WaitForSingleObject(handle, 0), 0)
            finally:
                kernel.CloseHandle(handle)

    def test_mapper_failure_closes_streams_and_reaps_owned_cli(self):
        _, _, _, _, _, caught = self.exercise('broken', raise_on_feed=True)
        self.assertRegex(str(caught), 'fixture mapper failed')

    def test_cli_exit_while_waiting_does_not_leave_question_waiting(self):
        code, _, _, events, _, _ = self.exercise('wait_answer_exit', answers=())
        self.assertEqual(code, 9)
        self.assertEqual([e['status'] for e in events if e['type'] == 'tool'], ['waiting', 'error'])

    def test_process_exit_before_result_is_reaped(self):
        self.assertEqual(self.exercise('exit')[0], 7)


if __name__ == '__main__':
    unittest.main()
