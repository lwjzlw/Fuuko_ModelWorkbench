"""Real worker/NativeTools/Store loop, scripted model responses, no model IO."""
import copy
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = next(p for p in Path(__file__).resolve().parents if (p/'mw_paths.py').is_file())
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
selected = Path(os.environ.get('LOOP_SOURCE', str(ROOT))) / 'worker.py'
sys.path.insert(0, str(selected.parent))
spec = importlib.util.spec_from_file_location('_loop_candidate_worker', selected)
worker = importlib.util.module_from_spec(spec); sys.modules[spec.name] = worker; spec.loader.exec_module(worker)
from native_tools import NativeTools, ToolError
from store import Store
import local_settings


class GuidanceTests(unittest.TestCase):
    def setUp(self):
        scratch = ROOT/'work/dsh-soft-guidance-20261030/loop/test-work'; scratch.mkdir(parents=True, exist_ok=True)
        temp = tempfile.TemporaryDirectory(prefix='guidance-', dir=scratch); self.addCleanup(temp.cleanup)
        self.root = Path(temp.name); self.project = self.root/'project'; self.project.mkdir()
        (self.project/'answer.txt').write_text('verified material', encoding='utf-8')
        self.store = Store(self.root/'data'); project = self.store.add_project('fixture', self.project)
        chat = self.store.create_chat(project['id'], 'fixture', 'fixture-model')
        user = self.store.add_message(chat['id'], 'user', 'Find the answer file.', 'fixture', 'fixture-model')
        assistant = self.store.add_message(chat['id'], 'assistant', '', 'fixture', 'fixture-model', status='pending')
        self.request = worker.checked_request({'provider':'fixture', 'model':'fixture-model',
            'workspace':str(self.project), 'data_dir':str(self.root/'data'), 'run_id':'a'*32,
            'project_id':project['id'], 'chat_id':chat['id'], 'source_message_id':user['id'],
            'assistant_message_id':assistant['id'], 'messages':[{'role':'user', 'content':'Find the answer file.'}],
            'mode':'full', 'max_steps':10, 'interactive':True})
        self.enterContext(patch.object(local_settings, 'tool_services_dir', return_value=self.root/'services'))

    def call(self, identity, path='missing.txt', name='read_file'):
        return {'id':identity, 'name':name, 'arguments':{'path':path}}

    def run_script(self, batches, *, request=None, error_on_call=None, save_error=None, clock=None, followup_at=None):
        captured = {'steps':[], 'events':[]}; original_call = NativeTools.call_bound
        if followup_at:
            reads = [0]
            def take(inbox):
                reads[0] += 1
                return [{'id':'human-note', 'text':'Try another approach'}] if reads[0] == followup_at else []
            self.enterContext(patch.object(worker.Inbox, 'take', take))
        class Session:
            def __init__(self, **kwargs):
                captured['session'] = kwargs
            def step(self, **kwargs):
                captured['steps'].append(copy.deepcopy(kwargs)); index = len(captured['steps']) - 1
                return {'calls':copy.deepcopy(batches[index])} if index < len(batches) else {'calls':[], 'text':'done'}
        def call(tools, *args):
            if error_on_call:
                raise error_on_call
            return original_call(tools, *args)
        with patch.object(worker.transport, 'configure'), patch.object(worker, 'emit',
                side_effect=lambda kind, **values: captured['events'].append({'type':kind, **copy.deepcopy(values)})), \
             patch.object(NativeTools, 'call_bound', call):
            if save_error:
                self.enterContext(patch.object(NativeTools, 'record_tool_receipt', side_effect=save_error))
            try:
                captured['exit'] = worker.run(request or self.request, session_factory=Session,
                    **({'clock':clock} if clock else {}))
            except BaseException as error:
                captured['error'] = error
        return captured

    def ledger(self):
        with self.store._connection() as db:
            row = db.execute('SELECT payload FROM message_tools WHERE message_id=?',
                             (self.request['assistant_message_id'],)).fetchone()
        return json.loads(row['payload']) if row else []

    def test_third_identical_error_can_be_observed_then_strategy_changes(self):
        batches = [[self.call(str(i))] for i in range(3)]
        batches += [[self.call('discover', '.', 'list_directory')], [self.call('read', 'answer.txt')]]
        captured = self.run_script(batches)
        self.assertNotIn('error', captured); self.assertEqual(captured['exit'], 0)
        self.assertEqual(len(captured['steps']), 6)
        wire = json.loads(captured['steps'][3]['tool_results'][0]['content'])
        self.assertFalse(wire['ok']); self.assertEqual(wire['error']['code'], 'not_found')
        context = wire.pop('host_context')
        self.assertEqual(context['repeat_tool_reminder']['origin'], 'host_runtime')
        self.assertEqual(wire, self.ledger()[2]['result'])
        self.assertNotIn('host_context', json.dumps(self.ledger()))
        self.assertNotIn('host_context', captured['steps'][4]['tool_results'][0]['content'])
        self.assertFalse(any('user_notes' in step for step in captured['steps']))
        self.assertFalse(any(e['type']=='input_ack' or e.get('name')=='user_followup' for e in captured['events']))
        user = next(m for m in self.store.get_chat(self.request['chat_id'])['messages']
                    if m['id']==self.request['source_message_id'])
        self.assertEqual(user['content'], 'Find the answer file.')
        self.assertNotIn('repeat-tool-reminder', captured['session']['system'])
        self.assertNotIn('repeat-tool-reminder', captured['session']['cache_prefix'])

    def test_fifth_varied_failure_can_replan(self):
        captured = self.run_script([[self.call(str(i), str(i)+'.txt')] for i in range(5)] +
                                   [[self.call('discover', '.', 'list_directory')]])
        self.assertNotIn('error', captured); self.assertEqual(len(captured['steps']), 7)
        self.assertNotIn('host_context', captured['steps'][5]['tool_results'][0]['content'])

    def test_reminders_are_limited_to_three_five_eight_until_real_progress(self):
        captured = self.run_script([[self.call(str(i))] for i in range(9)])
        self.assertNotIn('error', captured)
        warned = [i for i, step in enumerate(captured['steps']) if step.get('tool_results')
                  and 'repeat-tool-reminder' in step['tool_results'][-1]['content']]
        self.assertEqual(warned, [3, 5, 8])

    def test_todo_and_progress_are_transparent_to_same_call_chain(self):
        reminder = worker.RepeatCallReminder(exclude=worker.NEUTRAL_TOOLS)
        reminder.observe('read_file', {'path':'missing'}, True)
        reminder.observe('todo_write', {'todos':[]}, False)
        reminder.observe('report_progress', {'summary':'working'}, False)
        reminder.observe('ask_user', {'question':'x'}, False)
        reminder.observe('read_file', {'path':'missing'}, False)
        self.assertIsNone(reminder.take())
        reminder.observe('read_file', {'path':'missing'}, True)
        self.assertEqual(reminder.take()['count'], 3)

    def test_many_failures_in_one_batch_return_all_original_errors_and_one_short_reminder(self):
        captured = self.run_script([[self.call(str(i)) for i in range(32)]])
        self.assertNotIn('error', captured)
        results = captured['steps'][1]['tool_results']
        self.assertEqual(len(results), 32)
        self.assertEqual(sum('host_context' in json.loads(r['content']) for r in results), 1)
        self.assertTrue(all(json.loads(r['content'])['ok'] is False for r in results))
        guidance = json.loads(results[-1]['content'])['host_context']['repeat_tool_reminder']
        self.assertLess(len(json.dumps(guidance, ensure_ascii=False)), 300)

    def test_budget_remains_a_hard_limit_without_success(self):
        captured = self.run_script([[self.call(str(i))] for i in range(5)],
                                   request={**self.request, 'max_steps':5})
        self.assertEqual(captured['error'].code, 'step_limit')
        self.assertEqual(len(captured['steps']), 5)
        self.assertFalse(any(e['type']=='result' for e in captured['events']))
        self.assertEqual(len(self.ledger()), 5)

    def test_timeout_remains_a_hard_limit(self):
        ticks = iter((0, 2))
        captured = self.run_script([[self.call('read')]], request={**self.request, 'timeout':1},
                                   clock=lambda:next(ticks))
        self.assertEqual(captured['error'].code, 'task_timeout')
        self.assertEqual(captured['steps'], [])

    def test_receipt_save_failure_is_still_terminal(self):
        captured = self.run_script([[self.call('read', 'answer.txt')]],
                                   save_error=ToolError('evidence_save', 'synthetic failure'))
        self.assertEqual(captured['error'].code, 'evidence_save')
        self.assertEqual(len(captured['steps']), 1)
        self.assertFalse(any(e['type']=='result' for e in captured['events']))

    def test_unsettled_or_cancelled_child_runtime_error_is_not_softened(self):
        for message in ('child process not settled', 'parent cancelled'):
            with self.subTest(message=message):
                # A new assistant message avoids immutable turn-note reuse.
                a = self.store.add_message(self.request['chat_id'], 'assistant', '', 'fixture', 'fixture-model', status='pending')
                captured = self.run_script([[self.call('read')]], request={**self.request, 'assistant_message_id':a['id']},
                                           error_on_call=RuntimeError(message))
                self.assertIsInstance(captured['error'], RuntimeError)
                self.assertEqual(len(captured['steps']), 1)
                self.assertFalse(any(e['type']=='result' for e in captured['events']))

    def test_child_budget_context_survives_failure_guidance(self):
        captured = self.run_script([[self.call(str(i))] for i in range(3)],
                                   request={**self.request, 'delegation_depth':1, 'max_steps':7})
        self.assertNotIn('error', captured)
        context = json.loads(captured['steps'][3]['tool_results'][0]['content'])['host_context']
        self.assertEqual(context['kind'], 'delegation_step_budget')
        self.assertEqual(context['remaining_including_current'], 4)
        self.assertEqual(context['repeat_tool_reminder']['source']['kind'], 'repeat-tool-reminder')

    def test_identical_successes_are_also_counted_without_being_failed(self):
        captured = self.run_script([[self.call(str(i), 'answer.txt')] for i in range(3)])
        self.assertNotIn('error', captured)
        wire = json.loads(captured['steps'][3]['tool_results'][0]['content'])
        self.assertTrue(wire['ok'])
        self.assertEqual(wire['host_context']['repeat_tool_reminder']['count'], 3)
        notices = [e for e in captured['events'] if e.get('phase')=='repeat_tool_reminder']
        self.assertEqual(len(notices), 1)
        self.assertEqual(set(notices[0]), {'type','phase','origin','source','count'})

    def test_deep_key_order_is_canonical_but_full_changed_argument_resets(self):
        reminder = worker.RepeatCallReminder()
        reminder.observe('read', {'a':[{'z':1,'b':2}], 'x':'a'*2000})
        reminder.observe('read', {'x':'a'*2000, 'a':[{'b':2,'z':1}]})
        self.assertEqual(reminder.count, 2)
        reminder.observe('read', {'x':'a'*1999+'b', 'a':[{'b':2,'z':1}]})
        self.assertEqual(reminder.count, 1)
        self.assertIsNone(reminder.take())
        reminder.observe('other', {'x':'a'*1999+'b', 'a':[{'b':2,'z':1}]})
        self.assertEqual(reminder.count, 1)
        self.assertFalse(hasattr(reminder, 'calls'))

    def test_true_user_followup_resets_chain_and_remains_human_only(self):
        captured = self.run_script([[self.call(str(i))] for i in range(5)], followup_at=3)
        self.assertNotIn('error', captured)
        warned = [i for i, step in enumerate(captured['steps']) if step.get('tool_results')
                  and 'repeat-tool-reminder' in step['tool_results'][-1]['content']]
        self.assertEqual(warned, [5])
        self.assertEqual(captured['steps'][2]['user_notes'], ['Try another approach'])
        self.assertEqual([e['ids'] for e in captured['events'] if e['type']=='input_ack'], [['human-note']])

    def test_tool_permission_failure_remains_false_without_broader_access(self):
        captured = self.run_script([[self.call(str(i), '.env')] for i in range(3)])
        self.assertNotIn('error', captured)
        errors = [row['result'] for row in self.ledger()]
        self.assertEqual(len(errors), 3)
        self.assertTrue(all(row['ok'] is False and row['error']['code'] for row in errors))
        self.assertFalse((self.project/'.env').exists())

    def test_three_native_protocols_keep_notice_out_of_human_messages_and_stable_prefix(self):
        sys.path.insert(0, str(ROOT/'tests'))
        from test_harness_transport import record, reply
        from store import validate_native_state
        import providers
        import transport
        for protocol in ('chat_completions', 'anthropic', 'responses'):
            with self.subTest(protocol=protocol):
                assistant = self.store.add_message(self.request['chat_id'], 'assistant', '', 'fixture', 'fixture-model', status='pending')
                request = {**self.request, 'assistant_message_id':assistant['id'], 'max_steps':4}
                wires, sessions = [], []
                def factory(**kwargs):
                    session = transport.AgentSession(**kwargs); sessions.append(session); return session
                def send(item, path, payload, **kwargs):
                    wires.append(copy.deepcopy(payload)); index = len(wires)
                    raw = reply(protocol, index < 4)
                    return 'json', json.loads(json.dumps(raw).replace('call-1','call-'+str(index)).replace('item-1','item-'+str(index)))
                with patch.object(worker, 'global_rules', return_value=''), \
                     patch.object(providers, 'get_provider', return_value=record(protocol)), \
                     patch.object(providers, 'get_key', return_value=''), \
                     patch.object(transport, '_request_with_retry', side_effect=send), \
                     contextlib.redirect_stdout(io.StringIO()):
                    worker.run(request, session_factory=factory)
                self.assertEqual(len(wires), 4)
                self.assertTrue('repeat-tool-reminder' in json.dumps(wires[-1], ensure_ascii=False))
                histories = [[m for m in p.get('messages', p.get('input', [])) if m.get('role')!='system'] for p in wires]
                self.assertFalse('[执行中用户补充]' in json.dumps(histories, ensure_ascii=False))
                def system(payload):
                    return payload.get('system', payload.get('instructions',
                        [m for m in payload.get('messages', []) if m.get('role')=='system']))
                self.assertTrue(all(system(p)==system(wires[0]) for p in wires))
                native = sessions[0].export_native_state(); validate_native_state(native)
                self.assertTrue('repeat-tool-reminder' in json.dumps(native, ensure_ascii=False))
                self.assertFalse('[执行中用户补充]' in json.dumps(native, ensure_ascii=False))


if __name__ == '__main__': unittest.main()
