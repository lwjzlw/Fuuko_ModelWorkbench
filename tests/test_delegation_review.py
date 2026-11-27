"""Parent review persistence and dev-copy failure policy. Synthetic data only."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)

from delegation import DelegationError, DelegationService, REVIEW_SCHEMA, checked_review  # noqa: E402
from delegation_store import DelegationStore  # noqa: E402


PARENT = {'run_id': 'parent-run', 'chat_id': 'parent-chat', 'project_id': 'project', 'message_id': 'parent-msg',
          'provider': 'fixture', 'model': 'exact', 'mode': 'full', 'depth': 0, 'max_steps': 40,
          'current_step': 1, 'endpoint_fingerprint': 'fp'}
ARGS = {'task': 'x', 'context': '', 'mode': 'full', 'max_steps': 3, 'timeout_seconds': 30}


def settled(store, status='returned', text='child result', metadata=None, call='call-1'):
    # One parent run per fixture call keeps the two-children limit out of the way.
    record, _ = store.prepare({**PARENT, 'run_id': 'parent-run-' + call}, call, ARGS)
    store.attach(record['id'], record['generation'],
                 {'run_id': record['child_run_id'], 'chat_id': 'child-chat-' + call, 'message_id': 'child-msg'})
    return store.finish(record['id'], record['generation'], status, text, metadata or {})


EVIDENCE = [{'call_id': 'verify-1', 'name': 'run_command', 'message_id': 'parent-msg', 'receipt_sha256': '0' * 64}]


class ReviewStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-review-')
        self.data = Path(self.temp.name)
        self.service = DelegationService(self.data)
        self.store = self.service.store

    def tearDown(self):
        self.temp.cleanup()

    def test_old_database_without_review_column_migrates_and_reads_pending(self):
        legacy = Path(self.temp.name) / 'legacy'
        legacy.mkdir()
        source = sqlite3.connect(self.store.path)
        sql = source.execute("SELECT sql FROM sqlite_master WHERE name='delegations'").fetchone()[0]
        source.close()
        db = sqlite3.connect(legacy / 'delegations.sqlite3')
        db.execute(sql)
        db.execute('ALTER TABLE delegations DROP COLUMN review_json')   # the 0.6.6 shape
        self.assertNotIn('review_json', [r[1] for r in db.execute('PRAGMA table_info(delegations)')])
        stamp = '2026-10-01T00:00:00+00:00'
        db.execute('''INSERT INTO delegations (id,parent_run_id,parent_chat_id,parent_message_id,parent_tool_call_id,
            project_id,provider,model,endpoint_fingerprint,generation,child_run_id,request_hash,request_json,
            allocated_steps,status,result_text,result_sha256,delivery_state,created_at,updated_at)
            VALUES ('old','r','c','m','t','p','fixture','exact','fp','g','child','h',?,3,'returned','ok',?,'delivered',?,?)''',
                   (json.dumps(ARGS), hashlib.sha256(b'ok').hexdigest(), stamp, stamp))
        db.commit(); db.close()
        store = DelegationStore(legacy)
        record = store.get('old')
        self.assertEqual(record['parent_acceptance'], 'pending')
        self.assertEqual(record['review'], {})
        self.assertNotIn('review', DelegationService.public_record(record))

    def test_accepted_requires_returned_matching_hash_and_evidence_then_persists(self):
        record = settled(self.store)
        reviewer = {**PARENT}
        with self.assertRaises(DelegationError) as missing:
            self.store.review(record['id'], reviewer, 'accepted', 'tests ok', record['result_sha256'], [])
        self.assertEqual(missing.exception.code, 'review_evidence')
        with self.assertRaises(DelegationError) as stale:
            self.store.review(record['id'], reviewer, 'accepted', 'n', 'f' * 64, EVIDENCE)
        self.assertEqual(stale.exception.code, 'delegation_changed')
        saved = self.store.review(record['id'], reviewer, 'accepted', 'ran unit tests', record['result_sha256'], EVIDENCE)
        self.assertEqual(saved['parent_acceptance'], 'accepted')
        self.assertEqual(saved['status'], 'returned')            # execution state untouched
        self.assertEqual(saved['delivery_state'], 'saved')       # delivery state untouched
        reopened = DelegationStore(self.data).get(record['id'])
        self.assertEqual(reopened['review']['result_sha256'], record['result_sha256'])
        self.assertEqual(reopened['review']['generation'], record['generation'])
        self.assertEqual(reopened['review']['evidence'][0]['call_id'], 'verify-1')
        public = DelegationService.public_record(reopened)
        self.assertTrue(public['review']['current'])
        # A later revision is appended to history, not silently replacing it.
        again = self.store.review(record['id'], reviewer, 'needs_revision', 'found bug', record['result_sha256'], [])
        self.assertEqual(again['parent_acceptance'], 'needs_revision')
        self.assertEqual([h['verdict'] for h in again['review']['history']], ['accepted', 'needs_revision'])

    def test_failed_cancelled_or_unsettled_child_cannot_be_accepted(self):
        cases = [('failed', {}, 'a'), ('cancelled', {}, 'b'), ('interrupted', {'parent_must_stop': True}, 'c')]
        for status, metadata, call in cases:
            record = settled(self.store, status, 'x', metadata, call)
            with self.assertRaises(DelegationError):
                self.store.review(record['id'], PARENT, 'accepted', 'n', record['result_sha256'], EVIDENCE)
            # Rejecting or asking for revision is still allowed and explicit.
            saved = self.store.review(record['id'], PARENT, 'rejected', 'did not finish', record['result_sha256'], [])
            self.assertEqual(saved['parent_acceptance'], 'rejected')

    def test_pending_child_cannot_be_reviewed(self):
        record, _ = self.store.prepare(PARENT, 'live', ARGS)
        with self.assertRaises(DelegationError) as raised:
            self.store.review(record['id'], PARENT, 'rejected', 'n', '0' * 64, [])
        self.assertEqual(raised.exception.code, 'review_state')

    def test_wrong_owner_and_child_self_review_refused(self):
        record = settled(self.store)
        for change in ({'chat_id': 'other'}, {'provider': 'other'}, {'model': 'exact-2'}, {'project_id': 'p2'}):
            with self.assertRaises(DelegationError) as raised:
                self.store.review(record['id'], {**PARENT, **change}, 'rejected', 'n', record['result_sha256'], [])
            self.assertEqual(raised.exception.code, 'delegation_owner')
        with self.assertRaises(DelegationError):
            self.store.review(record['id'], {**PARENT, 'run_id': record['child_run_id']}, 'rejected', 'n',
                              record['result_sha256'], [])
        self.assertEqual(self.store.get(record['id'])['parent_acceptance'], 'pending')

    def test_argument_validation(self):
        good = {'delegation_id': 'x', 'verdict': 'accepted', 'result_sha256': 'a' * 64, 'note': 'n'}
        self.assertEqual(checked_review(good)['evidence_call_ids'], [])
        for bad in ({**good, 'verdict': 'passed'}, {**good, 'result_sha256': 'A' * 64}, {**good, 'note': ' '},
                    {**good, 'evidence_call_ids': ['a', 'a']}, {**good, 'status': 'accepted'}):
            with self.assertRaises(DelegationError):
                checked_review(bad)
        self.assertEqual(set(REVIEW_SCHEMA['parameters']['required']),
                         {'delegation_id', 'verdict', 'result_sha256', 'note'})


class ReviewHostTests(unittest.TestCase):
    """Real host + stand-in worker processes; review via the bound stdio path."""

    def setUp(self):
        import server
        self.temp = tempfile.TemporaryDirectory(prefix='mw-review-host-')
        root = Path(self.temp.name)
        (root / 'project').mkdir()
        self.app = server.Workbench(root / 'data', worker=ROOT / 'tests' / 'delegation_fake_worker.py')
        self.threads = []
        original = self.app.execute
        def tracked(*args):
            self.threads.append(threading.current_thread())
            return original(*args)
        self.app.execute = tracked
        self.app.provider = lambda *args: None
        self.project = self.app.store.add_project('Synthetic', root / 'project')
        self.chat = self.app.store.create_chat(self.project['id'], 'synthetic-fixture', 'exact-model')

    def tearDown(self):
        for thread in list(self.threads):
            thread.join(timeout=15)
        self.app.auto_memory.stop()
        self.temp.cleanup()

    def run_parent(self):
        result = self.app.send({'chat_id': self.chat['id'], 'provider': 'synthetic-fixture',
                                'model': 'exact-model', 'mode': 'full', 'text': 'ROUND_TRIP'})
        run = self.app.runs[result['run_id']]
        deadline = time.monotonic() + 20
        while run['status'] == 'running' and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertEqual(run['status'], 'complete', run.get('final_content'))
        return run, json.loads(run['final_content'])

    def review(self, run, call_id, args):
        from delegation_client import reply_path
        request = {'data_dir': str(self.app.data_dir), 'run_id': run['id'], 'project_id': self.project['id'],
                   'provider': 'synthetic-fixture', 'model': 'exact-model', 'mode': 'full', 'max_steps': 8,
                   'source_fingerprint': self.app._source_fingerprint('synthetic-fixture', 'exact-model'),
                   'delegation_enabled': True}
        self.app._handle_delegation(run, request, {'action': 'review', 'call_id': call_id, 'arguments': args, 'step': 3})
        return json.loads(reply_path(request, call_id, 'review').read_text(encoding='utf-8'))

    def test_review_binds_parent_receipts_and_rejects_forged_evidence(self):
        run, result = self.run_parent()
        child = self.app.runs[result['child_run_id']]
        # Parent's own visible ledger: one real verification, one failed, one delegation call.
        self.app.store.save_tools(run['message_id'], [
            {'name': 'delegate_task', 'arguments': {}, 'call_id': 'synthetic-call-1', 'status': 'complete',
             'result': {'ok': True, 'result': {'status': 'returned'}}},
            {'name': 'run_command', 'arguments': {'script': 'python -m unittest'}, 'call_id': 'verify-ok',
             'status': 'complete', 'result': {'ok': True, 'result': {'exit_code': 0, 'stdout': 'OK'}}},
            {'name': 'run_command', 'arguments': {'script': 'x'}, 'call_id': 'verify-bad',
             'status': 'error', 'result': {'ok': False, 'error': {'code': 'x'}}}])
        # The child's own receipt is not parent evidence.
        self.app.store.save_tools(child['message_id'], [{'name': 'read_file', 'arguments': {}, 'call_id': 'child-only',
            'status': 'complete', 'result': {'ok': True, 'result': {'content': 'tests passed'}}}])
        base = {'delegation_id': result['id'], 'verdict': 'accepted', 'result_sha256': result['sha256'],
                'note': 'ran unit tests on merged tree'}
        for name, cited in (('forge-1', ['child-only']), ('forge-2', ['verify-bad']), ('forge-3', ['synthetic-call-1']),
                            ('forge-4', ['nope'])):
            reply = self.review(run, name, {**base, 'evidence_call_ids': cited})
            self.assertIn('error', reply, name)
        reply = self.review(run, 'claim-only', base)   # natural-language "tests passed", no receipt
        self.assertIn('error', reply)
        self.assertEqual(self.app.delegations.store.get(result['id'])['parent_acceptance'], 'pending')
        reply = self.review(run, 'real', {**base, 'evidence_call_ids': ['verify-ok']})
        self.assertNotIn('error', reply, reply)
        self.assertEqual(reply['result']['parent_acceptance'], 'accepted')
        record = self.app.delegations.store.get(result['id'])
        self.assertEqual(record['review']['evidence'][0]['message_id'], run['message_id'])
        self.assertEqual(len(record['review']['evidence'][0]['receipt_sha256']), 64)
        listed = self.app.delegations.list_for_chat(self.chat['id'])[0]
        self.assertEqual(listed['review']['verdict'], 'accepted')
        # Another chat on the same source/model cannot review it.
        other = self.app.store.create_chat(self.project['id'], 'synthetic-fixture', 'exact-model')
        forged = self.review(dict(run, chat_id=other['id']), 'other-chat', {**base, 'verdict': 'rejected'})
        self.assertIn('error', forged)

    def test_child_requests_cannot_reach_review(self):
        from native_tools import ToolError
        from delegation_client import call
        with self.assertRaises(ToolError):
            call({'mode': 'full', 'delegation_depth': 1, 'delegation_enabled': False}, lambda *a, **k: None,
                 'delegation_review', {}, 'x', 1)

    def test_parent_acceptance_does_not_rewrite_unknown_workspace_settlement(self):
        run, result = self.run_parent()
        child = self.app.runs[result['child_run_id']]
        settlement = {'kind': 'dev_copy', 'status': 'kept', 'application_state': 'unknown',
                      'applied_files': 0, 'uncertain_files': ['a.txt'], 'settlement_persisted': False}
        self.app.store.save_host_result(child['message_id'], settlement)
        self.app.store.save_tools(run['message_id'], [{'name': 'read_file', 'arguments': {'path': 'candidate'},
            'call_id': 'inspect-candidate', 'status': 'complete',
            'result': {'ok': True, 'result': {'content': 'actual candidate content'}}}])
        reply = self.review(run, 'review-candidate', {'delegation_id': result['id'], 'verdict': 'accepted',
            'result_sha256': result['sha256'], 'note': 'Candidate content accepted; target application remains unknown',
            'evidence_call_ids': ['inspect-candidate']})
        self.assertEqual(reply['result']['parent_acceptance'], 'accepted')
        self.assertIn('不改变汇入或未知写入状态', reply['result']['note'])
        with self.app.store._connection() as db:
            row = db.execute('SELECT payload FROM message_host_results WHERE message_id=?', (child['message_id'],)).fetchone()
        self.assertEqual(json.loads(row['payload']), settlement)


class DevCopyFailurePolicyTests(unittest.TestCase):
    def setUp(self):
        import server
        from dev_copy import DevCopies, DevCopyError
        self.temp = tempfile.TemporaryDirectory(prefix='mw-devcopy-fail-')
        root = Path(self.temp.name)
        self.project_dir = root / 'project'
        self.project_dir.mkdir()
        (self.project_dir / 'shared.txt').write_text('base', encoding='utf-8')
        self.app = server.Workbench(root / 'data', worker=ROOT / 'tests' / 'devcopy_fake_worker.py')
        self.app.provider = lambda *args: None
        self.threads = []
        original = self.app.execute
        def tracked(*args):
            self.threads.append(threading.current_thread())
            return original(*args)
        self.app.execute = tracked
        self.project = self.app.store.add_project('Synthetic', self.project_dir)
        self.delegation_threads = []
        original_delegation = self.app._handle_delegation_safely
        def tracked_delegation(*args):
            self.delegation_threads.append(threading.current_thread())
            return original_delegation(*args)
        self.app._handle_delegation_safely = tracked_delegation
        self.calls = []
        def refuse(copies, source, **kwargs):
            self.calls.append(str(source))
            raise DevCopyError('synthetic: copy unavailable')
        create = DevCopies.create
        DevCopies.create = refuse
        self.addCleanup(setattr, DevCopies, 'create', create)

    def tearDown(self):
        for run in list(self.app.runs.values()):
            if run['id'].startswith('dummy-'):
                run['status'] = 'complete'
            elif run['status'] == 'running':
                # A failed assertion must not leave a worker polling its inbox
                # after this fixture's global patch and temporary DB disappear.
                self.app.cancel(run['id'])
        for thread in list(self.threads):
            thread.join(timeout=15)
            self.assertFalse(thread.is_alive(), 'fixture worker did not settle')
        for thread in list(self.delegation_threads):
            thread.join(timeout=15)
            self.assertFalse(thread.is_alive(), 'fixture delegation handler did not settle')
        self.app.auto_memory.stop()
        self.temp.cleanup()

    def send(self, text):
        chat = self.app.store.create_chat(self.project['id'], 'synthetic-fixture', 'exact-model')
        result = self.app.send({'chat_id': chat['id'], 'provider': 'synthetic-fixture', 'model': 'exact-model',
                                'mode': 'full', 'text': text})
        run = self.app.runs[result['run_id']]
        deadline = time.monotonic() + 40
        while run['status'] == 'running' and time.monotonic() < deadline:
            time.sleep(.05)
        return run

    def test_second_top_level_full_chat_fails_instead_of_writing_shared_tree(self):
        self.app.runs['dummy-peer'] = {'id': 'dummy-peer', 'chat_id': 'other', 'status': 'running', 'process': None,
                                       'mode': 'full', 'project_id': self.project['id'], 'events': []}
        run = self.send('WRITE:out.txt|must not land')
        self.assertEqual(run['status'], 'error')
        self.assertIn('未能创建开发副本', run['final_content'])
        self.assertIn('没有改为在共享目录', run['final_content'])
        self.assertFalse((self.project_dir / 'out.txt').exists())
        self.assertIsNone(run.get('process'))   # worker never started
        self.assertEqual(run['termination_code'], 'dev_copy_unavailable')
        self.assertTrue(any(e.get('stage') == 'dev_copy' for e in run['events']))
        self.assertEqual(self.app._executing_count(), 1)   # only the dummy peer holds a slot

    def test_full_children_settle_failed_with_reason_and_release_slots(self):
        run = self.send('DELEGATE_TWO')
        self.assertEqual(run['status'], 'complete', run.get('final_content'))
        records = self.app.delegations.store.list_for_chat(run['chat_id'])
        self.assertEqual(sorted(r['status'] for r in records), ['failed', 'failed'])
        self.assertTrue(all(r['stop_reason'] == 'dev_copy_unavailable' for r in records))
        self.assertTrue(all('未能创建开发副本' in r['result_text'] for r in records))
        self.assertFalse((self.project_dir / 'a.txt').exists())
        self.assertFalse((self.project_dir / 'b.txt').exists())
        self.assertEqual(self.app._executing_count(), 0)
        self.assertFalse(any(r['status'] == 'running' for r in self.app.runs.values()))
        # A failed child can never be accepted, even with a valid hash.
        with self.assertRaises(DelegationError):
            self.app.delegations.store.review(records[0]['id'], {'chat_id': run['chat_id'], 'provider': 'synthetic-fixture',
                'model': 'exact-model', 'project_id': self.project['id'], 'run_id': run['id']},
                'accepted', 'n', records[0]['result_sha256'], EVIDENCE)

    def test_scoped_child_still_retries_narrowed_copy_before_failing(self):
        (self.project_dir / 'sub').mkdir()
        (self.project_dir / 'sub' / 'x.txt').write_text('base', encoding='utf-8')
        run = self.send('DELEGATE_NARROW')
        self.assertEqual(run['status'], 'complete', run.get('final_content'))
        norm = lambda p: os.path.normcase(os.path.abspath(p))
        self.assertEqual([norm(p) for p in self.calls], [norm(self.project_dir), norm(self.project_dir / 'sub')])
        record = self.app.delegations.store.list_for_chat(run['chat_id'])[0]
        self.assertEqual((record['status'], record['stop_reason']), ('failed', 'dev_copy_unavailable'))
        self.assertEqual((self.project_dir / 'sub' / 'x.txt').read_text(encoding='utf-8'), 'base')


if __name__ == '__main__':
    unittest.main()
