"""Post-worker copy settlement, cancellation and real outbound projection.

Only temporary projects/DBs and a stand-in worker; all model transport is mocked.
"""
import copy
import json
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import server
import providers
import transport
from dev_copy import DevCopies
from store import Store, BASE_SYSTEM, _host_result_context
from turn_notes import turn_note, with_turn_note
from ai_platform.control.resources import OperationLock

TOOLS = [{'name': 'read_file', 'description': 'Read a synthetic file', 'parameters': {'type': 'object'}}]


def reply(protocol, tool=False):
    if protocol == 'anthropic':
        return {'stop_reason': 'tool_use' if tool else 'end_turn', 'content': [
            {'type': 'thinking', 'thinking': '', 'signature': 'opaque-signature'},
            *([{'type': 'tool_use', 'id': 'call-1', 'name': 'read_file', 'input': {}}] if tool else
              [{'type': 'text', 'text': 'done'}])]}
    if protocol == 'responses':
        return {'status': 'completed', 'output': [
            {'type': 'reasoning', 'id': 'reasoning-1' if tool else 'reasoning-2',
             'summary': [], 'encrypted_content': 'opaque-encrypted'},
            *([{'type': 'function_call', 'id': 'item-1', 'call_id': 'call-1', 'name': 'read_file', 'arguments': '{}'}] if tool else
              [{'type': 'message', 'id': 'message-1', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': 'done'}]}])]}
    return {'choices': [{'finish_reason': 'tool_calls' if tool else 'stop', 'message': {
        'role': 'assistant', 'content': None if tool else 'done', 'reasoning_content': 'private synthetic reasoning',
        **({'tool_calls': [{'id': 'call-1', 'type': 'function', 'function': {'name': 'read_file', 'arguments': '{}'}}]} if tool else {})}}]}


class DevCopyHostSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mwb-copy-host-safety-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / 'project'
        self.project.mkdir()
        (self.project / 'a.txt').write_text('base', encoding='utf-8')
        self.data = self.root / 'data'
        self.copies = DevCopies(self.data)
        self.app = server.Workbench.__new__(server.Workbench)
        self.app.data_dir = self.data
        self.app.emit = lambda *args: None
        self.store = Store(self.data)
        self.project_record = self.store.add_project('Synthetic', self.project)
        self.recall = patch('long_memory.LongMemory.recall', return_value=[])
        self.recall.start()
        self.addCleanup(self.recall.stop)

    def candidate(self):
        record = self.copies.create(self.project, owner_run='synthetic', reason='test')
        run = {'dev_copy': record['id'], 'cancel': False,
               'dev_copy_plan': {'target': str(self.project), 'shared_root': str(self.project)}}
        return record, run

    def test_cancel_during_real_lock_wait_does_not_commit_or_remove_copy(self):
        record, run = self.candidate()
        (Path(record['copy']) / 'a.txt').write_text('candidate', encoding='utf-8')
        lease = OperationLock(self.data / '.workspace-write.lock')
        self.assertTrue(lease.acquire(timeout=2))
        entered = threading.Event()
        enter = server._TimedLock.__enter__
        errors = []
        def observed(lock):
            entered.set()
            return enter(lock)
        def close():
            try:
                self.app._close_dev_copy(run, True)
            except BaseException as error:
                errors.append(error)
        with patch.object(server._TimedLock, '__enter__', observed):
            thread = threading.Thread(target=close)
            thread.start()
            try:
                self.assertTrue(entered.wait(3))
                run['cancel'] = True
            finally:
                lease.release()
                thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual((self.project / 'a.txt').read_text(encoding='utf-8'), 'base')
        self.assertEqual(self.copies.get(record['id'])['status'], 'kept')
        self.assertTrue(Path(record['copy']).is_dir())
        self.assertEqual(run['host_result']['copy_presence'], 'present')

    def test_failed_copy_with_no_tracked_changes_and_excluded_output_is_kept(self):
        for output in (False, True):
            with self.subTest(excluded_output=output):
                record, run = self.candidate()
                folder = Path(record['copy'])
                if output:
                    (folder / 'work').mkdir()
                    (folder / 'work' / 'only-evidence.txt').write_text('unique', encoding='utf-8')
                self.app._close_dev_copy(run, False)
                self.assertEqual(self.copies.get(record['id'])['status'], 'kept')
                self.assertTrue(folder.is_dir())
                if output:
                    self.assertEqual((folder / 'work' / 'only-evidence.txt').read_text(encoding='utf-8'), 'unique')

    def test_cancel_returns_while_another_owner_still_holds_merge_lock(self):
        record, run = self.candidate()
        (Path(record['copy']) / 'a.txt').write_text('candidate', encoding='utf-8')
        lease = OperationLock(self.data / '.workspace-write.lock')
        self.assertTrue(lease.acquire(timeout=2))
        entered = threading.Event()
        enter = server._TimedLock.__enter__
        def observed(lock):
            entered.set()
            return enter(lock)
        with patch.object(server._TimedLock, '__enter__', observed):
            thread = threading.Thread(target=lambda: self.app._close_dev_copy(run, True))
            thread.start()
            try:
                self.assertTrue(entered.wait(3))
                run['cancel'] = True
                thread.join(2)
                self.assertFalse(thread.is_alive(), 'cancel must settle without releasing the other owner lock')
                self.assertEqual((self.project / 'a.txt').read_text(encoding='utf-8'), 'base')
                self.assertEqual(self.copies.get(record['id'])['status'], 'kept')
            finally:
                lease.release()
                thread.join(5)

    def test_missing_copy_error_does_not_claim_changes_are_preserved(self):
        for succeeded in (True, False):
            with self.subTest(succeeded=succeeded):
                record, run = self.candidate()
                self.assertTrue(Path(record['copy']).resolve().is_relative_to(self.root.resolve()))
                shutil.rmtree(Path(record['copy']))  # synthetic owned fixture only
                note = self.app._close_dev_copy(run, succeeded)
                self.assertEqual(run['host_result']['copy_presence'], 'missing')
                self.assertIn('不能确认', note)
                self.assertNotIn('改动保留在', note)

    def test_installed_handoff_still_includes_settlement_for_covered_history(self):
        from handoff_store import HandoffStore
        record, run = self.candidate()
        self.app._close_dev_copy(run, False)
        chat = self.store.create_chat(self.project_record['id'], 'fixture', 'fixture-model')
        messages = []
        for index in range(5):
            messages.append(self.store.add_message(chat['id'], 'user', 'Preserve originals and verify changes '+str(index), 'fixture', 'fixture-model'))
            messages.append(self.store.add_message(chat['id'], 'assistant', 'old details '*300, 'fixture', 'fixture-model'))
        self.store.save_host_result(messages[1]['id'], run['host_result'])
        handoffs = HandoffStore(self.store)
        handoff = handoffs.capture(chat['id'], 'fixture', 'fixture-model', 'fingerprint')
        source = handoff['sources'][0]
        handoffs.ready(handoff['id'], {'schema_version': 1, 'items': [
            {'section': section, 'text': section+': preserve originals and verify changes.', 'verification': 'reported',
             'sources': [{'source_id': source['source_id'], 'quote': messages[0]['content']}]}
            for section in ('objective', 'unfinished', 'next_action')]})
        handoffs.install(handoff['id'], 'fingerprint')
        self.store.add_message(chat['id'], 'user', 'continue', 'fixture', 'fixture-model')
        context = self.store.build_context(chat['id'], 'fixture', 'fixture-model', handoff_fingerprint='fingerprint')
        self.assertEqual(context['handoff_id'], handoff['id'])
        self.assertIn(record['id'], context['turn_context'])
        self.assertIn(messages[1]['id'], context['turn_context'])

    def test_all_native_protocols_keep_public_trace_and_host_result_in_outbound(self):
        for protocol in ('chat_completions', 'anthropic', 'responses'):
            for outcome in ('merged', 'conflict', 'kept'):
                with self.subTest(protocol=protocol, outcome=outcome):
                    record, run = self.candidate()
                    candidate = Path(record['copy'])
                    (candidate / 'a.txt').write_text('candidate-' + protocol + outcome, encoding='utf-8')
                    if outcome == 'conflict':
                        (self.project / 'a.txt').write_text('external-' + protocol, encoding='utf-8')
                    note = self.app._close_dev_copy(run, outcome != 'kept')
                    self.assertEqual(run['host_result']['status'], outcome)
                    chat = self.store.create_chat(self.project_record['id'], 'fixture', 'fixture-model')
                    self.store.add_message(chat['id'], 'user', 'first', 'fixture', 'fixture-model')
                    item = providers.normalize({'id': 'fixture', 'label': 'Fixture', 'protocol': protocol,
                        'base_url': 'https://fixture.invalid', 'model': 'fixture-model', 'retry_count': 0})
                    with patch.object(providers, 'get_provider', return_value=item), patch.object(providers, 'get_key', return_value=''):
                        session = transport.AgentSession('fixture', 'fixture-model', [{'role': 'user', 'content': 'first'}], tools=TOOLS)
                        with patch.object(transport, '_request_with_retry', side_effect=[('json', reply(protocol, True)), ('json', reply(protocol))]):
                            session.step()
                            session.step([{'id': 'call-1', 'content': 'PUBLIC_TOOL_EVIDENCE'}])
                        native = session.export_native_state()
                        original = copy.deepcopy(native)
                        answer = self.store.add_message(chat['id'], 'assistant', 'done\n' + note, 'fixture', 'fixture-model')
                        self.store.save_native_state(answer['id'], native)
                        self.store.save_host_result(answer['id'], run['host_result'])
                        self.store.add_message(chat['id'], 'user', 'continue', 'fixture', 'fixture-model')
                        context = self.store.build_context(chat['id'], 'fixture', 'fixture-model')
                        messages = with_turn_note(context['messages'], turn_note({'turn_context': context['turn_context']}))
                        restored = transport.AgentSession('fixture', 'fixture-model', messages, tools=TOOLS, native_turns=context['native_turns'])
                        with patch.object(transport, '_request_with_retry', return_value=('json', reply(protocol))) as outbound:
                            restored.step()
                        payload = json.dumps(outbound.call_args.args[2], ensure_ascii=False)
                    self.assertIn('PUBLIC_TOOL_EVIDENCE', payload)
                    self.assertIn(record['id'], payload)
                    self.assertIn('宿主副本结算记录', payload)
                    self.assertIn(outcome, payload)
                    self.assertEqual(context['native_turns'][0]['trace'], original['trace'])
                    self.assertEqual(native, original)
                    evidence = self.store.get_history_evidence(chat['id'], 'fixture', 'fixture-model', answer['id'])
                    self.assertIn('宿主结算记录', evidence['content'])
                    self.assertNotIn('private synthetic reasoning', evidence['content'])

    def test_host_settlement_survives_history_budget_truncation_and_provider_switch(self):
        record, run = self.candidate()
        self.app._close_dev_copy(run, False)
        chat = self.store.create_chat(self.project_record['id'], 'fixture', 'fixture-model')
        self.store.add_message(chat['id'], 'user', 'old task', 'fixture', 'fixture-model')
        answer = self.store.add_message(chat['id'], 'assistant', 'old details ' * 10000, 'fixture', 'fixture-model')
        self.store.save_host_result(answer['id'], run['host_result'])
        self.store.add_message(chat['id'], 'user', 'continue', 'fixture', 'fixture-model')
        context = self.store.build_context(chat['id'], 'other', 'other-model', limit_chars=4000)
        self.assertGreater(context['omitted_messages'], 0)
        self.assertIn(record['id'], context['turn_context'])
        other = self.store.create_chat(self.project_record['id'], 'fixture', 'fixture-model')
        self.store.add_message(other['id'], 'user', 'unrelated')
        self.assertNotIn(record['id'], self.store.build_context(other['id'], 'fixture', 'fixture-model')['turn_context'])

    def test_execute_persists_post_worker_result_without_rewriting_native(self):
        worker = self.root / 'fake_worker.py'
        worker.write_text('''import json,sys\nfrom pathlib import Path\nr=json.load(sys.stdin)\n(Path(r['workspace'])/'a.txt').write_text('worker candidate',encoding='utf-8')\nprint(json.dumps({'type':'native_state','state':{'provider':'fixture','model':'fixture-model','protocol':'chat_completions','base_url':'https://fixture.invalid','trace':[{'role':'assistant','content':'done'}]}}),flush=True)\nprint(json.dumps({'type':'result','text':'done'}),flush=True)\n''', encoding='utf-8')
        app = server.Workbench(self.root / 'execute-data', worker=worker)
        self.addCleanup(app.auto_memory.stop)
        project = app.store.add_project('Synthetic execute', self.project)
        chat = app.store.create_chat(project['id'], 'fixture', 'fixture-model')
        user = app.store.add_message(chat['id'], 'user', 'first', 'fixture', 'fixture-model')
        answer = app.store.add_message(chat['id'], 'assistant', '', 'fixture', 'fixture-model', status='pending')
        run = {'id': 'synthetic-execute', 'chat_id': chat['id'], 'message_id': answer['id'], 'status': 'running',
            'events': [], 'process': None, 'group': None, 'text': '', 'cancel': False, 'tools': [], 'inputs': [],
            'waiting': None, 'mode': 'full', 'project_id': project['id'], 'dev_copy_plan': {
                'source': str(self.project), 'origins': [str(self.project)], 'shared_root': str(self.project),
                'target': str(self.project), 'reason': 'same_project'}}
        app.runs[run['id']] = run
        request = {'provider': 'fixture', 'model': 'fixture-model', 'messages': [{'role': 'user', 'content': 'first'}],
            'workspace': str(self.project), 'chat_id': chat['id'], 'source_message_id': user['id'],
            'assistant_message_id': answer['id'], 'auto_handoff_enabled': False}
        app.execute(run, request)
        self.assertEqual(run['status'], 'complete', run.get('final_content'))
        self.assertEqual((self.project / 'a.txt').read_text(encoding='utf-8'), 'worker candidate')
        app.store.add_message(chat['id'], 'user', 'continue', 'fixture', 'fixture-model')
        context = app.store.build_context(chat['id'], 'fixture', 'fixture-model')
        self.assertIn(run['dev_copy'], context['turn_context'])
        self.assertEqual(context['native_turns'][0]['trace'], [{'role': 'assistant', 'content': 'done'}])
        self.assertEqual(run['host_result']['status'], 'merged')

    def test_clean_copy_retained_artifacts_have_distinct_code_and_artifact_trees(self):
        record, run = self.candidate()
        output = Path(record['copy']) / 'work'
        output.mkdir()
        (output / 'only-result.txt').write_text('unique result', encoding='utf-8')
        self.app._close_dev_copy(run, True)
        self.assertEqual(run['host_result']['status'], 'clean')
        self.assertEqual(run['host_result']['code_workspace'], str(self.project))
        self.assertEqual(run['host_result']['artifact_workspace'], record['copy'])
        self.assertGreater(run['host_result']['retained_files'], 0)
        self.assertTrue((output / 'only-result.txt').is_file())

    def test_many_long_paths_do_not_block_a_small_context_and_omissions_are_visible(self):
        chat = self.store.create_chat(self.project_record['id'], 'fixture', 'fixture-model')
        for index in range(10):
            self.store.add_message(chat['id'], 'user', 'task '+str(index), 'fixture', 'fixture-model')
            answer = self.store.add_message(chat['id'], 'assistant', 'done', 'fixture', 'fixture-model')
            self.store.save_host_result(answer['id'], {'kind': 'dev_copy', 'id': 'copy-'+str(index), 'status': 'kept',
                'next_default_workspace': 'D:/'+'long-path/'*300, 'copy_presence': 'present',
                'code_workspace': 'D:/'+'candidate/'*300, 'artifact_workspace': 'D:/'+'artifacts/'*300})
        self.store.add_message(chat['id'], 'user', 'continue', 'fixture', 'fixture-model')
        context = self.store.build_context(chat['id'], 'fixture', 'fixture-model', limit_chars=1800)
        self.assertLess(len(context['turn_context']), 600)
        self.assertIn(answer['id'], context['turn_context'])
        self.assertIn('history_evidence', context['turn_context'])
        self.assertTrue('"paths_omitted":true' in context['turn_context'] or '已省略路径' in context['turn_context'])

    def test_minimum_remaining_budget_never_truncates_ids_or_displaces_latest_user(self):
        chat = self.store.create_chat(self.project_record['id'], 'fixture', 'fixture-model')
        self.store.add_message(chat['id'], 'user', 'old task', 'fixture', 'fixture-model')
        answer = self.store.add_message(chat['id'], 'assistant', 'done', 'fixture', 'fixture-model')
        latest = 'x' * 1000
        self.store.add_message(chat['id'], 'user', latest, 'fixture', 'fixture-model')
        budget = len(BASE_SYSTEM) + len(latest) + 30
        without = self.store.build_context(chat['id'], 'fixture', 'fixture-model', limit_chars=budget)
        result = {'kind': 'dev_copy', 'id': 'synthetic-copy', 'status': 'kept', 'copy_presence': 'present'}
        self.store.save_host_result(answer['id'], result)
        with_host = self.store.build_context(chat['id'], 'fixture', 'fixture-model', limit_chars=budget)
        self.assertEqual(without['messages'][-1]['content'], latest)
        self.assertEqual(with_host['messages'][-1]['content'], latest)
        self.assertLessEqual(len(with_host['turn_context']), 10)
        self.assertIn('待核对', with_host['turn_context'])
        for remaining in range(15):
            text = _host_result_context([{'id': answer['id'], 'payload': json.dumps(result)}], 1, remaining)
            self.assertLessEqual(len(text), remaining)
            self.assertNotIn('history_evidence', text, 'an ID reference must never be truncated')
        minimal = self.store.build_context(chat['id'], 'fixture', 'fixture-model', limit_chars=len(BASE_SYSTEM)+len(latest))
        self.assertTrue(minimal['host_results_context_omitted'])
        self.assertEqual(minimal['messages'][-1]['content'], latest)


if __name__ == '__main__':
    unittest.main()
