"""Native B contracts with temporary files, real protocol sessions and fake I/O."""
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
import uuid
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths
import native_file_tools
from native_tools import NativeTools, ToolError
from native_verification import WriteVerification
import providers
import run_journal
import server
import transport
import worker
from tests import test_initial_followups as followups
from tests import test_edit_file_eol as eol_fixture
from tests import test_run_interaction as interaction
from test_handoff_worker import reply


class MultiEditTests(unittest.TestCase):
    setUp = eol_fixture.EditFileEolTests.setUp

    def edit(self, edits, **extra):
        return self.tools.call('edit_file', {'path': str(self.path), 'edits': edits, **extra})

    def test_original_based_multi_edit_single_write_and_backup(self):
        original = b'alpha beta gamma\n'
        self.path.write_bytes(original)
        with patch.object(native_file_tools.WorkbenchFileTools, '_write', autospec=True,
                          wraps=None, side_effect=native_file_tools.FileTools._write) as write:
            result = self.edit([{'old_text': 'alpha', 'new_text': 'beta'}, {'old_text': 'beta', 'new_text': 'BETA'}],
                               expected_sha256=hashlib.sha256(original).hexdigest())
        self.assertEqual(write.call_count, 1)
        self.assertEqual(self.path.read_bytes(), b'beta BETA gamma\n')
        self.assertEqual(result['file_sha256'], hashlib.sha256(self.path.read_bytes()).hexdigest())
        self.assertEqual(result['edits'], [{'index': 0, 'replacements': 1}, {'index': 1, 'replacements': 1}])
        self.assertEqual(Path(result['backup']).read_bytes(), original)

    def test_second_mismatch_and_overlap_reject_without_backup_or_write(self):
        original = b'abcdef abcdef\n'
        for edits in ([{'old_text': 'abc', 'new_text': 'A', 'expected_count': 2}, {'old_text': 'missing', 'new_text': 'B'}],
                      [{'old_text': 'abc', 'new_text': 'A', 'expected_count': 2}, {'old_text': 'bcd', 'new_text': 'B', 'expected_count': 2}]):
            self.path.write_bytes(original)
            with self.assertRaises(ToolError), patch.object(native_file_tools.WorkbenchFileTools, '_write') as write:
                self.edit(edits)
            write.assert_not_called()
            self.assertEqual(self.path.read_bytes(), original)
        self.assertFalse((self.tools.data / 'backups').exists())

    def test_crlf_and_mixed_eol_are_preserved(self):
        self.path.write_bytes(b'head\r\na\r\nb\r\nx\ny\ntail\r\n')
        self.edit([{'old_text': 'a\nb', 'new_text': 'A\nB\nC'}, {'old_text': 'x\ny', 'new_text': 'X\nY'}])
        self.assertEqual(self.path.read_bytes(), b'head\r\nA\r\nB\r\nC\r\nX\nY\ntail\r\n')

    def test_expected_count_and_adjacent_ranges(self):
        self.path.write_bytes(b'ab ab END')
        result = self.edit([{'old_text': 'a', 'new_text': 'A', 'expected_count': 2},
                            {'old_text': 'b', 'new_text': 'B', 'expected_count': 2}])
        self.assertEqual(self.path.read_bytes(), b'AB AB END')
        self.assertEqual([r['replacements'] for r in result['edits']], [2, 2])

    def test_stale_version_and_shared_mode_version_required(self):
        self.path.write_text('original', encoding='utf-8')
        self.tools.request['workspace_mode'] = 'shared'
        edits = [{'old_text': 'original', 'new_text': 'new'}]
        for extra in ({}, {'expected_sha256': '0' * 64}):
            with self.assertRaises(ToolError):
                self.edit(edits, **extra)
        self.assertEqual(self.path.read_text(encoding='utf-8'), 'original')

    def test_external_change_at_write_boundary_is_protected(self):
        self.path.write_text('original', encoding='utf-8')
        original_write = native_file_tools.FileTools._write
        def raced_write(adapter, selected, raw, *args, **kwargs):
            self.path.write_text('external', encoding='utf-8')
            return original_write(adapter, selected, raw, *args, **kwargs)
        with patch.object(native_file_tools.WorkbenchFileTools, '_write', autospec=True, side_effect=raced_write), self.assertRaises(ToolError):
            self.edit([{'old_text': 'original', 'new_text': 'new'}])
        self.assertEqual(self.path.read_text(encoding='utf-8'), 'external')

    def test_mutually_exclusive_and_invalid_items(self):
        self.path.write_text('a', encoding='utf-8')
        valid = [{'old_text': 'a', 'new_text': 'b'}]
        for extra in ({'old_text': 'a'}, {'new_text': 'b'}, {'expected_count': 1}):
            with self.assertRaises(ToolError):
                self.edit(valid, **extra)
        for edits in ([], None, {}, [{}], [{'old_text': '', 'new_text': 'x'}],
                      [{'old_text': 'a', 'new_text': 'x', 'expected_count': True}],
                      [{'old_text': 'a', 'new_text': 'x', 'extra': 1}]):
            with self.assertRaises(ToolError):
                self.edit(edits)
        self.assertEqual(self.path.read_text(encoding='utf-8'), 'a')


class SyntaxCheckTests(unittest.TestCase):
    setUp = eol_fixture.EditFileEolTests.setUp

    def test_json_success_and_failure_keep_written_bytes(self):
        for content, valid in (('{"a":1}', True), ('{bad', False)):
            receipt = self.tools.write_file('value.json', content)
            self.assertEqual(receipt['syntax_check']['ok'], valid)
            self.assertTrue(receipt['syntax_check']['message'])
            self.assertEqual((self.tools.workspace / 'value.json').read_text(encoding='utf-8'), content)
        self.tools.write_file('value.json', '{"a":1}')
        result = self.tools.call('edit_file', {'path': 'value.json', 'edits': [{'old_text': '1', 'new_text': '!'}]})
        self.assertFalse(result['syntax_check']['ok'])

    def test_python_uses_same_structured_shape(self):
        self.assertTrue(self.tools.write_file('a.py', 'value = 1\n')['syntax_check']['ok'])
        self.assertFalse(self.tools.write_file('a.py', 'def f(:')['syntax_check']['ok'])

    def test_node_success_failure_and_timeout(self):
        with patch.object(native_file_tools.shutil, 'which', return_value='node-fixture'), \
             patch.object(native_file_tools.subprocess, 'run') as check:
            for suffix in ('.js', '.cjs', '.mjs'):
                check.return_value = SimpleNamespace(returncode=0, stderr='', stdout='')
                receipt = self.tools.write_file('value' + suffix, 'const a = 1;')
                self.assertTrue(receipt['syntax_check']['ok'])
                self.assertEqual(check.call_args.kwargs['timeout'], 10)
                self.assertEqual(check.call_args.args[0][:2], ['node-fixture', '--check'])
            check.return_value = SimpleNamespace(returncode=1, stderr='SyntaxError', stdout='')
            self.assertFalse(self.tools.write_file('value.js', 'const = ;')['syntax_check']['ok'])
            check.side_effect = subprocess.TimeoutExpired('node', 10)
            self.assertIsNone(self.tools.write_file('value.js', 'const a = 1;')['syntax_check']['ok'])

    def test_no_node_skips_and_text_has_no_check(self):
        with patch.object(native_file_tools.shutil, 'which', return_value=None), \
             patch.object(native_file_tools.subprocess, 'run') as check:
            value = self.tools.write_file('value.js', 'invalid')
            self.assertIsNone(value['syntax_check']['ok'])
            self.assertIn('跳过', value['syntax_check']['message'])
            check.assert_not_called()
        self.assertNotIn('syntax_check', self.tools.write_file('notes.txt', '{bad'))

    @unittest.skipUnless(native_file_tools.shutil.which('node'), 'node unavailable')
    def test_installed_node_checks_real_javascript(self):
        self.assertTrue(self.tools.write_file('real.mjs', 'export const value = 1;')['syntax_check']['ok'])
        self.assertFalse(self.tools.write_file('real.cjs', 'const = ;')['syntax_check']['ok'])


class FollowupDeliveryTests(unittest.TestCase):
    setUp = followups.InitialFollowupsTests.setUp
    configure = followups.InitialFollowupsTests.configure
    queue = followups.InitialFollowupsTests.queue

    def run_real(self, respond, **request_changes):
        self.request.update(request_changes)
        def factory(**kwargs):
            session = transport.AgentSession(**kwargs)
            self.sessions.append(session)
            return session
        def wire(item, path, payload, **kwargs):
            self.payloads.append(copy.deepcopy(payload))
            return respond(len(self.payloads), payload)
        with patch.object(worker, 'emit', side_effect=lambda kind, **values: self.events.append({'type': kind, **values})), \
             patch.object(worker, 'global_rules', return_value=''), \
             patch('long_memory.LongMemory.recall', return_value=[]), \
             patch.object(transport, '_request_with_retry', side_effect=wire):
            return worker.run(self.request, session_factory=factory)

    def ack_ids(self):
        return [identity for e in self.events if e['type'] == 'input_ack' for identity in e['ids']]

    def test_late_note_resumes_final_for_both_protocols_exactly_once(self):
        for protocol in ('chat_completions', 'anthropic', 'responses'):
            with self.subTest(protocol=protocol):
                self.protocol = protocol
                self.configure()
                self.events.clear(); self.payloads.clear()
                self.request['run_id'] = uuid.uuid4().hex
                self.inbox = self.store.data_dir / 'run-inbox' / self.request['run_id']
                self.inbox.mkdir()
                self.notes.clear()
                def respond(index, payload):
                    if index == 1:
                        self.queue('末轮纠正，请保留这条精确文字。')
                        return reply(protocol, 'First final')
                    self.assertNotIn(self.notes[0]['id'], self.ack_ids())
                    self.assertEqual(json.dumps(payload, ensure_ascii=False).count(self.notes[0]['text']), 1)
                    return reply(protocol, 'Revised final')
                self.assertEqual(self.run_real(respond), 0)
                self.assertEqual(len(self.payloads), 2)
                self.assertEqual(self.ack_ids(), [self.notes[0]['id']])
                finals = [e for e in self.events if e['type'] == 'text' and e.get('segment', {}).get('final')]
                self.assertEqual([e['text'].strip() for e in finals], ['Revised final'])

    def test_followup_after_tool_request_is_not_acked_before_success(self):
        def respond(index, payload):
            if index == 1:
                self.queue('本轮中途补充')
                result = reply(self.protocol, '', tool=True)
                result[1]['choices'][0]['message']['tool_calls'][0]['function']['arguments'] = '{"path":"."}'
                result[1]['choices'][0]['message']['tool_calls'][0]['function']['name'] = 'list_directory'
                return result
            self.assertEqual(self.ack_ids(), [])
            self.assertIn(self.notes[0]['text'], json.dumps(payload, ensure_ascii=False))
            return reply(self.protocol, 'done')
        self.assertEqual(self.run_real(respond), 0)
        self.assertEqual(self.ack_ids(), [self.notes[0]['id']])

    def test_failure_and_exhausted_retries_leave_note_unacknowledged(self):
        for protocol in ('chat_completions', 'anthropic'):
            with self.subTest(protocol=protocol):
                self.protocol = protocol; self.configure()
                self.events.clear(); self.payloads.clear()
                self.request['run_id'] = uuid.uuid4().hex
                self.inbox = self.store.data_dir / 'run-inbox' / self.request['run_id']; self.inbox.mkdir()
                self.notes.clear()
                def respond(index, payload):
                    if index == 1:
                        self.queue('末轮补充应在失败后退回')
                        return reply(protocol, 'first')
                    self.assertEqual(self.ack_ids(), [])
                    raise providers.MicuError('network', 'synthetic retries exhausted')
                with self.assertRaises(providers.MicuError):
                    self.run_real(respond)
                self.assertEqual(self.ack_ids(), [])

    def test_step_budget_keeps_late_note_unconsumed(self):
        def respond(index, payload):
            self.queue('预算不够请下轮处理')
            return reply(self.protocol, 'done')
        self.assertEqual(self.run_real(respond, max_steps=1), 0)
        self.assertEqual(len(self.payloads), 1)
        self.assertEqual(self.ack_ids(), [])

    def test_time_budget_keeps_late_note_unconsumed(self):
        elapsed = [0]
        def respond(index, payload):
            self.queue('time exhausted correction')
            elapsed[0] = 31
            return reply(self.protocol, 'done')
        original = worker._run
        with patch.object(worker, '_run', wraps=original) as run_loop:
            run_loop.side_effect = lambda request, **kw: original(request, **{**kw, 'clock': lambda: elapsed[0]})
            self.assertEqual(self.run_real(respond, timeout=30), 0)
        self.assertEqual(len(self.payloads), 1)
        self.assertEqual(self.ack_ids(), [])

    def test_same_note_id_in_multiple_files_is_read_once(self):
        note = self.queue('unique input')
        (self.inbox / '999999.json').write_text(json.dumps(note), encoding='utf-8')
        inbox = worker.Inbox(self.request)
        self.assertEqual([n['id'] for n in inbox.take()], [note['id']])
        self.assertEqual(inbox.take(), [])

    def test_cancel_during_success_response_keeps_note_unacknowledged(self):
        note = self.queue('取消竞争中的补充')
        def respond(index, payload):
            (self.inbox / 'cancel').write_text('cancel')
            return reply(self.protocol, 'done')
        with self.assertRaises(ToolError) as caught:
            self.run_real(respond)
        self.assertEqual(caught.exception.code, 'cancelled')
        self.assertNotIn(note['id'], self.ack_ids())

    def test_failed_resumed_session_can_retry_same_notes_without_duplicate_history(self):
        for protocol in ('chat_completions', 'anthropic'):
            with self.subTest(protocol=protocol):
                self.protocol = protocol; self.configure()
                session = transport.AgentSession('fixture', 'exact-fixture', [{'role': 'user', 'content': 'task'}])
                with patch.object(transport, '_request_with_retry', return_value=reply(protocol, 'first')):
                    session.step()
                self.assertTrue(session.resume_with_host_notice('continue'))
                before = copy.deepcopy(session.history)
                with patch.object(transport, '_request_with_retry', side_effect=providers.MicuError('network', 'failed')):
                    with self.assertRaises(providers.MicuError):
                        session.step(user_notes=['unique correction'])
                self.assertEqual(session.history, before)
                with patch.object(transport, '_request_with_retry', return_value=reply(protocol, 'revised')) as wire:
                    session.step(user_notes=['unique correction'])
                self.assertEqual(json.dumps(wire.call_args.args[2]).count('unique correction'), 1)
                self.assertEqual(json.dumps(session.history).count('unique correction'), 1)

    def test_transient_request_failure_retries_without_early_ack(self):
        for protocol in ('chat_completions', 'anthropic'):
            with self.subTest(protocol=protocol):
                self.protocol = protocol; self.configure()
                providers.save_provider({**providers.get_provider('fixture'), 'retry_count': 1, 'retry_interval_seconds': 1})
                self.events.clear(); self.payloads.clear()
                self.request['run_id'] = uuid.uuid4().hex
                self.inbox = self.store.data_dir / 'run-inbox' / self.request['run_id']; self.inbox.mkdir()
                self.notes.clear()
                wire_payloads = []
                actual_retry = transport._request_with_retry
                def respond(index, payload):
                    if index == 1:
                        self.queue('retry this exact correction')
                        return reply(protocol, 'first')
                    return actual_retry(providers.get_provider('fixture'), '/synthetic', payload, key=None)
                def low_request(item, path, payload, **options):
                    wire_payloads.append(copy.deepcopy(payload))
                    self.assertEqual(self.ack_ids(), [])
                    if len(wire_payloads) == 1:
                        raise providers.MicuError('network', 'transient network failure')
                    return reply(protocol, 'successful retry')
                with patch.object(transport, '_request', side_effect=low_request), patch.object(transport, '_sleep'):
                    self.assertEqual(self.run_real(respond), 0)
                self.assertEqual(len(wire_payloads), 2)
                self.assertEqual(wire_payloads[0], wire_payloads[1])
                self.assertEqual(self.ack_ids(), [self.notes[0]['id']])


class InputBoundaryTests(unittest.TestCase):
    setUp = interaction.ServerInputTests.setUp
    tearDown = interaction.ServerInputTests.tearDown

    def event(self, kind, **values):
        self.run.setdefault('tools', [])
        self.run.setdefault('text', '')
        return self.app._run_event(self.run, {}, json.dumps({'type': kind, **values}).encode('utf-8'), server.RunOutcome())

    def boundary(self, budget=True, identity=None):
        identity = identity or uuid.uuid4().hex
        self.event('input_boundary', id=identity, has_budget=budget)
        return json.loads((self.app.inbox_root / self.run_id / 'input-boundary' / (identity + '.json')).read_text(encoding='utf-8'))

    def test_empty_cutoff_closes_input_atomically(self):
        self.assertFalse(self.boundary()['continue'])
        with self.assertRaisesRegex(ValueError, '最终提交'):
            self.app.run_input({'run_id': self.run_id, 'text': 'too late'})

    def test_pending_continues_and_states_change_only_on_ack(self):
        first = self.app.run_input({'run_id': self.run_id, 'text': 'pending'})
        self.assertEqual(self.run['inputs'][0]['state'], 'received')
        self.assertTrue(self.boundary()['continue'])
        self.event('input_delivery', ids=[first['id']], request_seq=2)
        self.assertEqual(self.run['inputs'][0]['state'], 'delivered')
        self.assertFalse(self.run['inputs'][0]['consumed'])
        self.event('input_ack', ids=[first['id']])
        self.assertTrue(self.run['inputs'][0]['consumed'])
        self.assertEqual(self.run['inputs'][0]['state'], 'acknowledged')

    def test_no_budget_or_cancel_preserves_pending_for_return(self):
        self.app.run_input({'run_id': self.run_id, 'text': 'return me'})
        self.assertFalse(self.boundary(False)['continue'])
        self.assertFalse(self.run['inputs'][0]['consumed'])
        self.run['cancel'] = True
        self.assertTrue(self.boundary()['cancelled'])
        self.assertFalse(self.run['inputs'][0]['consumed'])

    def test_existing_boundary_decision_survives_replay_after_ack(self):
        note = self.app.run_input({'run_id': self.run_id, 'text': 'pending'})
        identity = uuid.uuid4().hex
        self.assertTrue(self.boundary(identity=identity)['continue'])
        self.event('input_ack', ids=[note['id']])
        self.assertTrue(self.boundary(identity=identity)['continue'])
        self.assertFalse(self.run.get('input_closed', False))

    def test_competing_input_and_boundary_has_one_consistent_cutoff(self):
        barrier = threading.Barrier(2)
        results = {}
        def add_input():
            barrier.wait()
            try:
                self.app.run_input({'run_id': self.run_id, 'text': 'racing'})
                results['received'] = True
            except ValueError:
                results['received'] = False
        thread = threading.Thread(target=add_input)
        thread.start(); barrier.wait()
        decision = self.boundary()
        thread.join(3)
        self.assertEqual(decision['continue'], results['received'])
        self.assertEqual(bool(self.run['inputs']), results['received'])

    def test_worker_waits_for_host_boundary_reply(self):
        request = {'interactive': True, 'run_id': self.run_id, 'data_dir': str(self.app.data_dir), 'native_input_boundary': True}
        self.app.run_input({'run_id': self.run_id, 'text': 'final correction'})
        inbox = worker.Inbox(request)
        with patch.object(worker, 'emit', side_effect=self.event):
            notes = inbox.final_notes(True)
        self.assertEqual([n['text'] for n in notes], ['final correction'])
        self.assertFalse(self.run['inputs'][0]['consumed'])

    def test_boundary_sharing_conflict_reads_same_decision_and_preserves_correction(self):
        request = dict(interactive=True, run_id=self.run_id, data_dir=str(self.app.data_dir), native_input_boundary=True)
        self.app.run_input({'run_id': self.run_id, 'text': 'final correction'})
        pauses, reads = [], []
        inbox = worker.Inbox(request, sleep=pauses.append)
        read = Path.read_text

        def busy(path, *args, **kwargs):
            if path.parent.name == 'input-boundary':
                reads.append(path)
                if len(reads) <= 2:
                    raise PermissionError(13, 'synthetic sharing violation')
            return read(path, *args, **kwargs)

        with patch.object(worker, 'emit', side_effect=self.event) as emit, patch.object(Path, 'read_text', busy):
            notes = inbox.final_notes(True)
        emit.assert_called_once()
        self.assertEqual(len(reads), 3)
        self.assertEqual(len(set(reads)), 1)
        self.assertEqual(len(pauses), 2)
        self.assertEqual([n['text'] for n in notes], ['final correction'])
        self.assertFalse(self.run['inputs'][0]['consumed'])

    def test_boundary_persistent_denial_never_means_empty(self):
        request = dict(interactive=True, run_id=self.run_id, data_dir=str(self.app.data_dir), native_input_boundary=True)
        pauses = []
        inbox = worker.Inbox(request, sleep=pauses.append)
        with patch.object(worker, 'emit', side_effect=self.event) as emit, \
                patch.object(Path, 'read_text', side_effect=PermissionError(13, 'secret path')), \
                self.assertRaises(ToolError) as error:
            inbox.final_notes(True)
        emit.assert_called_once()
        self.assertEqual(error.exception.code, 'input_boundary_unreadable')
        self.assertNotIn('secret path', error.exception.message)
        self.assertGreater(len(pauses), 0)
        self.assertLessEqual(sum(pauses), 0.5)

    def test_boundary_cancel_during_read_backoff_and_corrupt_data(self):
        request = dict(interactive=True, run_id=self.run_id, data_dir=str(self.app.data_dir), native_input_boundary=True)
        inbox = worker.Inbox(request, sleep=lambda _: (inbox.path / 'cancel').touch())
        with patch.object(worker, 'emit', side_effect=self.event), \
                patch.object(Path, 'read_text', return_value='{'), self.assertRaises(json.JSONDecodeError):
            inbox.final_notes(True)
        with patch.object(worker, 'emit', side_effect=self.event) as emit, \
                patch.object(Path, 'read_text', side_effect=PermissionError(13, 'busy')), \
                self.assertRaises(ToolError) as error:
            inbox.final_notes(True)
        emit.assert_called_once()
        self.assertEqual(error.exception.code, 'cancelled')

    def test_journal_restores_delivery_and_ack_separately(self):
        note = self.app.run_input({'run_id': self.run_id, 'text': 'keep me'})
        journal = Path(self.temp.name) / 'events.jsonl'
        journal.write_text(json.dumps({'type': 'input_delivery', 'ids': [note['id']], 'request_seq': 2}) + '\n')
        restored = run_journal.restore_inputs(self.app.inbox_root / self.run_id, journal)
        self.assertEqual(restored[0]['state'], 'delivered')
        self.assertFalse(restored[0]['consumed'])
        with journal.open('a') as stream:
            stream.write(json.dumps({'type': 'input_ack', 'ids': [note['id']]}) + '\n')
        restored = run_journal.restore_inputs(self.app.inbox_root / self.run_id, journal)
        self.assertEqual(restored[0]['state'], 'acknowledged')
        self.assertTrue(restored[0]['consumed'])

    def test_budget_exhausted_pending_is_returned_by_existing_settlement(self):
        project = self.app.store.add_project('fixture', Path(self.temp.name))
        chat = self.app.store.create_chat(project['id'], 'fixture', 'model')
        message = self.app.store.add_message(chat['id'], 'assistant', '', status='pending')
        self.run.update(chat_id=chat['id'], message_id=message['id'], text='', tools=[],
                        process=None, provider='fixture', mode='full', project_id=project['id'])
        self.app.run_input({'run_id': self.run_id, 'text': 'return after budget'})
        self.boundary(False)
        outcome = server.RunOutcome()
        outcome.final = 'existing final answer'
        with patch.object(self.app, '_record_source_health'), patch.object(self.app, 'team_after_settle'):
            self.app._settle(self.run, {}, outcome)
        returned = [event for event in self.run['events'] if event.get('returned_inputs')]
        self.assertEqual(returned[0]['returned_inputs'], ['return after budget'])
        self.assertFalse(self.run['inputs'][0]['consumed'])


class VerificationReminderTests(unittest.TestCase):
    setUp = followups.InitialFollowupsTests.setUp
    configure = followups.InitialFollowupsTests.configure
    run_real = FollowupDeliveryTests.run_real

    def write_call(self, identity='write-1', path='value.txt'):
        data = reply(self.protocol, '', tool=True)
        function = data[1]['choices'][0]['message']['tool_calls'][0]
        function['id'] = identity
        function['function'] = {'name': 'write_file', 'arguments': json.dumps({'path': path, 'content': 'value'})}
        return data

    def test_written_unverified_reminds_once_with_host_note(self):
        def respond(index, payload):
            if index == 1:
                return self.write_call()
            if index == 2:
                return reply(self.protocol, 'done without checking')
            self.assertIn('value.txt', json.dumps(payload))
            self.assertIn('退出码', json.dumps(payload, ensure_ascii=False))
            return reply(self.protocol, 'No further validation is needed because this is plain text.')
        self.assertEqual(self.run_real(respond), 0)
        self.assertEqual(len(self.payloads), 3)
        reminders = [e for e in self.events if e.get('phase') == 'write_verification']
        self.assertEqual(len(reminders), 1)
        self.assertEqual(reminders[0]['text'], '已提醒模型验证修改')

    def test_null_team_context_allows_top_level_reminder(self):
        self.request['team_context'] = None
        self.test_written_unverified_reminds_once_with_host_note()

    def test_budget_exhaustion_does_not_add_request(self):
        def respond(index, payload):
            return self.write_call() if index == 1 else reply(self.protocol, 'done')
        self.assertEqual(self.run_real(respond, max_steps=2), 0)
        self.assertEqual(len(self.payloads), 2)
        self.assertFalse(any(e.get('phase') == 'write_verification' for e in self.events))

    def test_unrelated_success_does_not_clear_targeted_reminder(self):
        def respond(index, payload):
            if index == 1:
                return self.write_call()
            if index == 2:
                data = self.write_call('command')
                function = data[1]['choices'][0]['message']['tool_calls'][0]['function']
                function.update(name='run_command', arguments=json.dumps({'script':'Write-Output verified'}))
                return data
            return reply(self.protocol, 'done')
        self.assertEqual(self.run_real(respond), 0)
        self.assertEqual(len(self.payloads), 4)
        self.assertEqual(sum(e.get('phase') == 'write_verification' for e in self.events), 1)

    def test_successful_validation_command_skips_worker_reminder(self):
        def respond(index, payload):
            if index == 1:
                return self.write_call()
            if index == 2:
                data = self.write_call('command')
                call = data[1]['choices'][0]['message']['tool_calls'][0]['function']
                call.update(name='run_command', arguments=json.dumps({
                    'script': "if ((Get-Content -LiteralPath value.txt -Raw) -ne 'value') { exit 1 }",
                    'verify_paths': ['value.txt']}))
                return data
            return reply(self.protocol, 'done')
        self.assertEqual(self.run_real(respond), 0)
        self.assertEqual(len(self.payloads), 3)
        self.assertFalse(any(e.get('phase') == 'write_verification' for e in self.events))

    def test_classic_successful_command_clears_only_preceding_writes(self):
        tracker = WriteVerification({'mode': 'full', 'native_harness': {'verification': 'classic'}})
        tracker.observe('run_command', {}, {'ok': True, 'result': {'exit_code': 0}})
        tracker.observe('write_file', {'path': 'a.txt'}, {'ok': True, 'result': {'path': 'a.txt'}})
        self.assertTrue(tracker.notice())
        tracker.observe('command_session', {}, {'ok': True, 'result': {'exit_code': 1}})
        self.assertTrue(tracker.notice())
        tracker.observe('command_session', {}, {'ok': True, 'result': {'exit_code': 0}})
        self.assertEqual(tracker.notice(), '')
        tracker.observe('edit_file', {'path': 'a.txt'}, {'ok': True, 'result': {'path': 'a.txt'}})
        self.assertTrue(tracker.notice())
        tracker.reminded = True
        self.assertFalse(tracker.notice())

    def test_read_chat_and_members_are_excluded(self):
        for request in ({'mode': 'read'}, {'mode': 'chat'}, {'mode': 'full', 'delegation_depth': 1},
                        {'mode': 'full', 'team_context': {'task_id': 'member'}}):
            tracker = WriteVerification(request)
            tracker.observe('write_file', {'path': 'a'}, {'ok': True, 'result': {'path': 'a'}})
            self.assertEqual(tracker.notice(), '')

    def test_toolbox_apply_results_and_failures(self):
        tracker = WriteVerification({'mode': 'full'})
        tracker.observe('write_file', {'path': 'failed'}, {'ok': False, 'result': {}})
        self.assertFalse(tracker.notice())
        tracker.observe('toolbox_call', {'tool': 'apply_patch', 'arguments': {}},
            {'ok': True, 'result': {'tool': 'apply_patch', 'result': {'files': [{'path': 'b.py'}]}}})
        self.assertIn('b.py', tracker.notice())


def native_subprocess_fixture():
    import sys
    request = worker.checked_request(json.load(sys.stdin))
    project = Path(request['workspace'])
    index = [0]
    def respond(item, path, payload, **options):
        index[0] += 1
        if index[0] == 1:
            (project / 'model-started').write_text('ready', encoding='utf-8')
            deadline = time.monotonic() + 15
            while not (project / 'model-release').exists():
                if time.monotonic() > deadline:
                    raise RuntimeError('synthetic fixture release timeout')
                time.sleep(0.01)
            return reply(item['protocol'], 'first-final')
        if (project / 'fail-second').exists():
            raise providers.MicuError('network', 'synthetic retries exhausted')
        if '末轮真实补充' not in json.dumps(payload, ensure_ascii=False):
            raise AssertionError('late input absent from resumed request')
        return reply(item['protocol'], 'revised-final')
    if (project / 'one-step').exists():
        request['max_steps'] = 1
    with patch.object(transport, '_request_with_retry', side_effect=respond), \
         patch.object(worker, 'global_rules', return_value=''), \
         patch('long_memory.LongMemory.recall', return_value=[]):
        worker.run(request)


class NativeSubprocessInputTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='native-b-subprocess-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = self.root / 'project'
        self.workspace.mkdir()
        self.app = server.Workbench(self.root / 'data', worker=Path(__file__))
        self.addCleanup(self.app.shutdown)
        providers.configure(self.app.data_dir)
        providers.save_provider({'id': 'fixture', 'label': 'fixture', 'protocol': 'chat_completions',
            'base_url': 'http://127.0.0.1:9', 'auth': {'mode': 'none'}, 'model': 'exact-fixture',
            'models': ['exact-fixture'], 'retry_count': 0})
        self.project = self.app.store.add_project('Native subprocess', self.workspace)
        self.chat = self.app.store.create_chat(self.project['id'], 'fixture', 'exact-fixture')

    def wait(self, predicate):
        deadline = time.monotonic() + 20
        while not predicate():
            if time.monotonic() >= deadline:
                self.fail('synthetic subprocess did not reach expected state')
            time.sleep(0.02)

    def execute(self, marker=None):
        if marker:
            (self.workspace / marker).write_text('true')
        with patch.dict(os.environ, {'MW_NATIVE_B_FIXTURE': '1'}):
            sent = self.app.send({'chat_id': self.chat['id'], 'provider': 'fixture', 'model': 'exact-fixture',
                                  'mode': 'full', 'text': 'synthetic native input test'})
            run = self.app.runs[sent['run_id']]
            self.wait(lambda: (self.workspace / 'model-started').exists() or run['status'] != 'running')
            self.assertEqual(run['status'], 'running', run.get('events'))
            note = self.app.run_input({'run_id': run['id'], 'text': '末轮真实补充'})
            self.assertFalse(run['inputs'][0]['consumed'])
            (self.workspace / 'model-release').write_text('release')
            self.wait(lambda: run['status'] != 'running')
            # Settlement writes after publishing status under this same lock.
            with self.app.lock:
                pass
            return run, note

    def test_real_worker_host_boundary_delivers_and_acks(self):
        run, note = self.execute()
        self.assertEqual(run['status'], 'complete', run.get('final_content'))
        self.assertEqual(run['final_content'], 'revised-final')
        self.assertTrue(run['inputs'][0]['consumed'])
        self.assertEqual(run['inputs'][0]['state'], 'acknowledged')
        self.assertEqual(sum(note['id'] in e.get('ids', []) for e in run['events'] if e['type'] == 'input_ack'), 1)

    def test_real_budget_cutoff_returns_note(self):
        run, _ = self.execute('one-step')
        self.assertEqual(run['status'], 'complete', run.get('final_content'))
        self.assertFalse(run['inputs'][0]['consumed'])
        self.assertTrue(any(e.get('returned_inputs') == ['末轮真实补充'] for e in run['events']))

    def test_real_failed_resumed_request_returns_note(self):
        run, _ = self.execute('fail-second')
        self.assertFalse(run['inputs'][0]['consumed'])
        self.assertTrue(any(e.get('returned_inputs') == ['末轮真实补充'] for e in run['events']))


if __name__ == '__main__' and os.environ.get('MW_NATIVE_B_FIXTURE') == '1':
    try:
        native_subprocess_fixture()
    except Exception as error:
        worker.emit('error', text=str(error), stage='execution')
