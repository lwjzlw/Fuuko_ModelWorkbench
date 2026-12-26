"""Native steering with real inbox files, ordered tool results and synthetic model replies."""
import json
from pathlib import Path
import sys
import unittest
import uuid
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(1, str(Path(__file__).resolve().parent))
import worker
from native_tools import NativeTools, ToolError
from tests import test_initial_followups as followups
from tests import test_native_execution_b as native
from test_handoff_worker import reply


def call(identity, name, **arguments):
    return {'id': identity, 'name': name, 'arguments': arguments}


def results(step):
    return {row['id']: json.loads(row['content']) for row in step['tool_results']}


class NativeSteeringTests(unittest.TestCase):
    setUp = followups.InitialFollowupsTests.setUp
    configure = followups.InitialFollowupsTests.configure
    queue = followups.InitialFollowupsTests.queue
    ack_ids = native.FollowupDeliveryTests.ack_ids
    run_real = native.FollowupDeliveryTests.run_real

    def scripted(self, respond, *, on_event=None, steering='immediate', **updates):
        class Session:
            def __init__(self, **kwargs):
                self.index = 0

            def step(self, **kwargs):
                self.index += 1
                return respond(self.index, kwargs)

        def emit(kind, **values):
            self.events.append(dict(type=kind, **values))
            if on_event:
                on_event(kind, values)

        self.request.update(native_harness={'steering': steering}, **updates)
        with patch.object(worker, 'emit', side_effect=emit), patch.object(worker, 'global_rules', return_value=''):
            return worker.run(self.request, session_factory=Session)

    def answer(self, identity, question_id, text):
        value = {'id': identity, 'kind': 'answer', 'question_id': question_id, 'text': text}
        (self.inbox / (identity + '.json')).write_text(json.dumps(value), encoding='utf-8')

    def test_answer_matching_cannot_consume_note_or_answer_for_another_question(self):
        key = 'q' * 210
        def on_event(kind, event):
            if kind == 'tool' and event.get('status') == 'waiting':
                self.queue('另附摘要')
                self.answer('a1', key + '0', '其他问题的回复')
                self.answer('a2', key, '全部保留')

        def step(index, args):
            if index == 1:
                return {'calls': [call(key, 'ask_user', question='保留哪些列？'),
                                  call('write', 'write_file', path='unexpected.txt', content='bad')]}
            self.assertEqual(self.ack_ids(), ['a2'])
            self.assertEqual(args['user_notes'], ['另附摘要'])
            self.assertEqual(results(args)[key]['result']['answer'], '全部保留')
            self.assertEqual(results(args)['write']['error']['code'], 'input_superseded')
            return {'text': '已采纳'}
        with patch.object(worker.time, 'sleep', side_effect=AssertionError('answer did not match')):
            self.assertEqual(self.scripted(step, on_event=on_event), 0)
        self.assertEqual(self.ack_ids(), ['a2', self.notes[0]['id']])
        self.assertFalse((self.project_dir / 'unexpected.txt').exists())

    def test_answer_alone_invalidates_remaining_writes_and_never_becomes_a_note(self):
        def on_event(kind, event):
            if kind == 'tool' and event.get('status') == 'waiting':
                self.answer('a1', 'q1', '不要改')
        def step(index, args):
            if index == 1:
                return {'calls': [call('q1', 'ask_user', question='要修改吗？'),
                                  call('write', 'write_file', path='never.txt', content='bad')]}
            self.assertNotIn('user_notes', args)
            self.assertEqual(results(args)['write']['error']['code'], 'input_superseded')
            return {'text': '保留原样'}
        self.assertEqual(self.scripted(step, on_event=on_event), 0)
        self.assertEqual(self.ack_ids(), ['a1'])
        self.assertFalse((self.project_dir / 'never.txt').exists())

    def test_wait_checks_cancellation_and_keeps_wrong_answer_unacknowledged(self):
        inbox = worker.Inbox(self.request, sleep=lambda _: (self.inbox / 'cancel').touch())
        self.answer('old', 'q0', '旧回复')
        with patch.object(worker, 'emit') as emit, self.assertRaises(ToolError) as caught:
            worker.ask_user(inbox, 'q1', {'question': '另一个问题'})
        self.assertEqual(caught.exception.code, 'cancelled')
        self.assertFalse(any(e.args[0] == 'input_ack' for e in emit.call_args_list))

    def test_note_before_question_skips_old_question_without_fabricating_an_answer(self):
        def step(index, args):
            if index == 1:
                self.queue('已决定采用第二项')
                return {'calls': [call('ask', 'ask_user', question='用哪一项？')]}
            self.assertEqual(args['user_notes'], ['已决定采用第二项'])
            self.assertEqual(results(args)['ask']['error']['code'], 'input_superseded')
            return {'text': '已采纳'}
        self.assertEqual(self.scripted(step), 0)
        self.assertFalse(any(e.get('status') == 'waiting' for e in self.events))

    def test_superseded_call_does_not_ack_a_failed_followup_request(self):
        self.answer('obsolete', 'missing-question', 'not-a-note')
        def step(index, args):
            if index == 1:
                self.queue('不写旧文件')
                return {'calls': [call('stale', 'write_file', path='obsolete.txt', content='old')]}
            self.assertEqual(args['user_notes'], ['不写旧文件'])
            self.assertEqual(results(args)['stale']['error']['code'], 'input_superseded')
            raise RuntimeError('synthetic failed request')
        with self.assertRaisesRegex(RuntimeError, 'synthetic failed request'):
            self.scripted(step)
        self.assertEqual(self.ack_ids(), [])
        self.assertFalse((self.project_dir / 'obsolete.txt').exists())

    def test_mid_batch_note_keeps_first_write_skips_following_call_and_acks_once(self):
        def on_event(kind, event):
            if kind == 'tool' and event.get('call_id') == 'first' and event.get('status') == 'complete':
                self.queue('第一份够了')
        def step(index, args):
            if index == 1:
                return {'calls': [call(key, 'write_file', path=key + '.txt', content=key) for key in ('first', 'second')]}
            self.assertEqual(self.ack_ids(), [])
            self.assertTrue(results(args)['first']['ok'])
            self.assertEqual(results(args)['second']['error']['code'], 'input_superseded')
            self.assertEqual(args['user_notes'], ['第一份够了'])
            return {'text': '保留第一份'}
        self.assertEqual(self.scripted(step, on_event=on_event), 0)
        self.assertEqual((self.project_dir / 'first.txt').read_text(encoding='utf-8'), 'first')
        self.assertFalse((self.project_dir / 'second.txt').exists())
        self.assertEqual(self.ack_ids(), [self.notes[0]['id']])
        ledger = self.store.get_chat(self.chat['id'])['messages'][-1]['tools']
        self.assertEqual([(t['call_id'], t['status']) for t in ledger[:2]], [('first', 'complete'), ('second', 'error')])

    def test_next_step_preserves_tool_order_and_waits_for_matching_answer(self):
        def on_event(kind, event):
            if kind == 'tool' and event.get('status') == 'waiting':
                self.answer('a1', 'q1', '有')
        def step(index, args):
            if index == 1:
                self.queue('另附摘要')
                return {'calls': [call('write', 'write_file', path='old.txt', content='base'),
                                  call('q1', 'ask_user', question='有附件吗？')]}
            self.assertTrue(results(args)['write']['ok'])
            self.assertEqual(results(args)['q1']['result']['answer'], '有')
            self.assertEqual(args['user_notes'], ['另附摘要'])
            return {'text': 'ok'}
        self.assertEqual(self.scripted(step, on_event=on_event, steering='next_step'), 0)
        self.assertEqual((self.project_dir / 'old.txt').read_text(encoding='utf-8'), 'base')

    def test_parallel_pairs_receive_one_result_per_slot_without_dispatch(self):
        def step(index, args):
            if index == 1:
                self.queue('缩小查找范围')
                return {'calls': [call(str(i), 'list_directory', path='.') for i in range(3)]}
            self.assertEqual(list(results(args)), ['0', '1', '2'])
            self.assertTrue(all(row['error']['code'] == 'input_superseded' for row in results(args).values()))
            return {'text': 'done'}
        with patch.object(NativeTools, 'call_readonly') as read:
            self.assertEqual(self.scripted(step), 0)
            read.assert_not_called()

    def test_next_delegation_wave_skips_all_unlaunched_and_keeps_completed_results(self):
        launched = []
        def delegate(req, emit, name, args, identity, step):
            launched.append(identity)
            if identity == '0':
                self.queue('暂停后续派发')
            return {'charged_steps': 1, 'status': 'returned', 'result': identity}
        def step(index, args):
            if index == 1:
                return {'calls': [call(str(i), 'delegate_task', task='task', scope=[str(i)], max_steps=1, mode='full')
                                  for i in range(5)]}
            rows = results(args)
            self.assertEqual(list(rows), ['0', '1', '2', '3', '4'])
            for key in ('0', '1', '2'):
                self.assertEqual(rows[key]['result']['result'], key)
            for key in ('3', '4'):
                self.assertEqual(rows[key]['error']['code'], 'input_superseded')
            return {'text': 'done'}
        with patch('delegation_client.call', side_effect=delegate):
            self.assertEqual(self.scripted(step, delegation_enabled=True, delegation_parallel_limit=3, max_steps=20), 0)
        self.assertCountEqual(launched, ['0', '1', '2'])

    def test_steering_keeps_poll_and_cancel_of_a_live_command(self):
        def step(index, args):
            if index == 1:
                return {'calls': [call('start', 'run_command', script='Start-Sleep -Seconds 30', yield_seconds=1)]}
            if index == 2:
                session_id = results(args)['start']['result']['session_id']
                self.queue('取消命令，不写文件')
                return {'calls': [call('poll', 'command_session', session_id=session_id, wait_seconds=1),
                                  call('stop', 'command_session', action='cancel', session_id=session_id),
                                  call('stale', 'write_file', path='stale.txt', content='obsolete')]}
            rows = results(args)
            self.assertTrue(rows['poll']['result']['running'])
            self.assertTrue(rows['stop']['result']['cancelled'])
            self.assertEqual(rows['stale']['error']['code'], 'input_superseded')
            return {'text': '已停止'}
        self.assertEqual(self.scripted(step), 0)
        self.assertFalse((self.project_dir / 'stale.txt').exists())

    def test_real_protocol_pairs_superseded_tool_before_new_note(self):
        for protocol in ('chat_completions', 'anthropic', 'responses'):
            with self.subTest(protocol=protocol):
                self.protocol = protocol
                self.configure()
                self.payloads.clear()
                self.events.clear()
                self.request['run_id'] = uuid.uuid4().hex
                self.inbox = self.store.data_dir / 'run-inbox' / self.request['run_id']
                self.inbox.mkdir()
                def respond(index, payload):
                    if index == 1:
                        self.queue('correction-' + protocol)
                        return reply(protocol, '', tool=True)
                    raw = json.dumps(payload, ensure_ascii=False)
                    self.assertIn('input_superseded', raw)
                    self.assertEqual(raw.count('correction-' + protocol), 1)
                    self.assertEqual(self.ack_ids(), [])
                    return reply(protocol, 'done')
                self.assertEqual(self.run_real(respond), 0)
                self.assertEqual(self.ack_ids(), [self.notes[-1]['id']])
