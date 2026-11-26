"""Automatic preflight against a tools-free, loopback-only real worker."""
import threading
from contextlib import contextmanager
import uuid
import unittest
from unittest.mock import patch

import test_handoff_manager as fixtures
from auto_handoff import update_settings
from handoff_manager import HandoffManager
import handoff_worker


class AutomaticHandoffManagerTests(unittest.TestCase):
    setUp = fixtures.HandoffManagerTests.setUp
    tearDown = fixtures.HandoffManagerTests.tearDown
    configure = fixtures.HandoffManagerTests.configure
    new_chat = fixtures.HandoffManagerTests.new_chat
    wait = fixtures.HandoffManagerTests.wait
    finished = fixtures.HandoffManagerTests.finished

    def pending(self):
        binding = self.binding
        user = self.store.add_message(binding['chat_id'], 'user', 'Continue the synthetic task.', 'fixture', 'exact-fixture')
        assistant = self.store.add_message(binding['chat_id'], 'assistant', '', 'fixture', 'exact-fixture', status='pending')
        run = {'id': uuid.uuid4().hex, 'chat_id': binding['chat_id'], 'message_id': assistant['id'],
               'status': 'running', 'cancel': False}
        self.app.runs[run['id']] = run
        request = {**binding, 'run_id': run['id'], 'source_message_id': user['id'],
                   'assistant_message_id': assistant['id'],
                   'source_fingerprint': handoff_worker.source_fingerprint('fixture', 'exact-fixture'),
                   'auto_handoff_pressure': {'input_chars': 50000, 'context_chars': 20000,
                       'input_token_estimate': 50000, 'context_window_tokens': 100000,
                       'output_tokens': 1024, 'omitted_messages': 4}}
        return run, request

    def test_automatic_installs_and_keeps_current_pending_turn_out_of_summary(self):
        run, request = self.pending()
        events = []
        result = self.manager.prepare(self.binding, run, request, notify=events.append)
        self.assertTrue(result['installed'], result)
        self.assertEqual(len(self.requests), 1)
        job = self.manager.status(self.binding, result['job_id'])
        self.assertEqual(job['owner_run_id'], run['id'])
        self.assertEqual(job['trigger'], 'automatic')
        record = self.app.handoff_store.get(result['handoff_id'])
        self.assertEqual(record['state'], 'installed')
        self.assertNotIn(request['source_message_id'], record['covered_message_ids'])
        self.assertNotIn('Continue the synthetic task.', self.requests[0][0]['messages'][-1]['content'])
        self.assertEqual(events[-1]['auto_handoff']['state'], 'installed')
        self.assertFalse(run['cancel'])

    def test_disabled_and_below_threshold_make_no_call(self):
        run, request = self.pending()
        update_settings(self.store.data_dir, {'auto_enabled': False})
        self.assertEqual(self.manager.prepare(self.binding, run, request)['status'], 'disabled')
        update_settings(self.store.data_dir, {'auto_enabled': True})
        request['auto_handoff_pressure'].update(input_chars=100, input_token_estimate=100, omitted_messages=0)
        self.assertEqual(self.manager.prepare(self.binding, run, request)['status'], 'below_threshold')
        self.assertEqual(self.requests, [])

    def test_failed_prefix_cools_down_across_manager_restart(self):
        self.mode = 'error'
        run, request = self.pending()
        result = self.manager.prepare(self.binding, run, request)
        self.assertEqual(result['status'], 'failed', result)
        reopened = HandoffManager(self.app)
        self.managers.append(reopened)
        self.assertEqual(reopened.prepare(self.binding, run, request)['status'], 'cooldown')
        self.assertEqual(len(self.requests), 1)
        with self.store._connection() as db:
            self.assertEqual(db.execute('SELECT status FROM handoff_auto_attempts').fetchone()[0], 'failed')

    def test_cancel_parent_stops_summary_and_does_not_install(self):
        self.mode = 'delay'
        run, request = self.pending()
        results = []
        thread = threading.Thread(target=lambda: results.append(self.manager.prepare(self.binding, run, request)))
        thread.start()
        self.assertTrue(self.entered.wait(5))
        run['cancel'] = True
        thread.join(timeout=8)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results[0]['status'], 'cancelled')
        self.assertFalse(results[0]['installed'])
        self.assertEqual(self.app.handoff_store.get(results[0]['handoff_id'])['state'], 'rejected')

    def test_cancel_summary_also_cancels_owner_and_does_not_install(self):
        self.mode = 'delay'
        run, request = self.pending()
        results = []
        thread = threading.Thread(target=lambda: results.append(self.manager.prepare(self.binding, run, request)))
        thread.start()
        self.assertTrue(self.entered.wait(5))
        self.manager.cancel(self.binding, run['handoff_job_id'])
        thread.join(timeout=8)
        self.assertTrue(run['cancel'])
        self.assertFalse(thread.is_alive())
        self.assertEqual(results[0]['status'], 'cancelled')

    def test_automatic_job_reuses_reserved_parent_slot(self):
        self.mode = 'delay'
        run, request = self.pending()
        for _ in range(2):
            identity = uuid.uuid4().hex
            self.app.runs[identity] = {'id': identity, 'chat_id': uuid.uuid4().hex, 'status': 'running'}
        results = []
        thread = threading.Thread(target=lambda: results.append(self.manager.prepare(self.binding, run, request)))
        thread.start()
        self.assertTrue(self.entered.wait(5))
        self.assertEqual(self.manager.active_count(), 0)
        self.assertTrue(self.manager.busy())
        with self.assertRaises(ValueError):
            self.manager.start(self.new_chat())
        self.release.set()
        thread.join(timeout=8)
        self.assertTrue(results[0]['installed'], results)

    def test_changed_source_rejected_before_model_call(self):
        run, request = self.pending()
        self.configure(max_output_tokens=2048)
        result = self.manager.prepare(self.binding, run, request)
        self.assertFalse(result['installed'])
        self.assertEqual(result['status'], 'unavailable')
        self.assertEqual(self.requests, [])

    def test_small_window_skips_unsafe_summary_without_call(self):
        self.configure(context_window_tokens=4096, max_output_tokens=1024)
        run, request = self.pending()
        result = self.manager.prepare(self.binding, run, request)
        self.assertFalse(result['installed'])
        self.assertEqual(result['status'], 'unavailable')
        self.assertEqual(self.requests, [])

    def test_install_failure_keeps_old_history_and_is_not_retried(self):
        run, request = self.pending()
        with patch.object(self.app.handoff_store, 'install', side_effect=ValueError('changed task state')):
            result = self.manager.prepare(self.binding, run, request)
        self.assertFalse(result['installed'])
        self.assertEqual(result['status'], 'unavailable')
        self.assertEqual(self.app.handoff_store.get(result['handoff_id'])['state'], 'rejected')
        self.assertEqual(self.manager.prepare(self.binding, run, request)['status'], 'cooldown')
        self.assertEqual(len(self.requests), 1)

    def test_new_prompt_alone_does_not_repeat_failed_compressible_prefix(self):
        self.mode = 'error'
        run, request = self.pending()
        self.assertEqual(self.manager.prepare(self.binding, run, request)['status'], 'failed')
        self.store.update_message(request['source_message_id'], content='Another new prompt about this task.')
        self.assertEqual(self.manager.prepare(self.binding, run, request)['status'], 'cooldown')
        self.assertEqual(len(self.requests), 1)

    def test_new_completed_turn_changes_prefix_and_allows_one_new_attempt(self):
        self.mode = 'error'
        run, request = self.pending()
        self.assertEqual(self.manager.prepare(self.binding, run, request)['status'], 'failed')
        self.store.update_message(request['assistant_message_id'], content='Completed synthetic answer.', status='complete')
        run['status'] = 'complete'
        next_run, next_request = self.pending()
        self.assertEqual(self.manager.prepare(self.binding, next_run, next_request)['status'], 'failed')
        self.assertEqual(len(self.requests), 2)

    def test_source_change_during_summary_rejects_returned_answer(self):
        self.mode = 'delay'
        run, request = self.pending()
        results = []
        thread = threading.Thread(target=lambda: results.append(self.manager.prepare(self.binding, run, request)))
        thread.start()
        self.assertTrue(self.entered.wait(5))
        self.configure(max_output_tokens=2048)
        self.release.set()
        thread.join(timeout=8)
        self.assertFalse(thread.is_alive())
        self.assertFalse(results[0]['installed'])
        self.assertEqual(results[0]['status'], 'failed')
        self.assertEqual(len(self.requests), 1)

    def test_forged_owner_run_cannot_claim_parent_slot(self):
        run, request = self.pending()
        with self.assertRaises(ValueError):
            self.manager.start_automatic(self.binding, dict(run), request)
        with self.assertRaises(ValueError):
            self.manager.start_automatic(self.binding, run, {**request, 'assistant_message_id': uuid.uuid4().hex})
        self.assertEqual(self.requests, [])

    def assert_no_owned_process_alive(self, run):
        for owned in self.manager.owned.values():
            if owned.get('owner_run_id') != run['id']:
                continue
            self.assertFalse(owned['thread'].is_alive())
            if owned['process'] is not None:
                self.assertIsNotNone(owned['process'].poll())

    def test_attempt_write_failure_after_start_stops_owned_job_before_fallback(self):
        self.mode = 'delay'
        run, request = self.pending()
        original = self.store._connection
        injected = []

        class Connection:
            def __init__(self, db):
                self.db = db
            def execute(self, query, *args, **kwargs):
                if query.startswith('UPDATE handoff_auto_attempts SET job_id=') and not injected:
                    injected.append(True)
                    raise OSError('synthetic one-time attempt write failure')
                return self.db.execute(query, *args, **kwargs)
            def __getattr__(self, name):
                return getattr(self.db, name)

        @contextmanager
        def connection():
            with original() as db:
                yield Connection(db)

        with patch.object(self.store, '_connection', connection):
            result = self.manager.prepare(self.binding, run, request)
        self.assertEqual(injected, [True])
        self.assertEqual(result['status'], 'unavailable')
        self.assertFalse(run['cancel'])
        self.assert_no_owned_process_alive(run)
        self.assertFalse(self.manager.busy())

    def test_status_read_failure_before_start_returns_job_still_cleans_owned_thread(self):
        self.mode = 'delay'
        run, request = self.pending()
        original = self.manager.status
        injected = []
        def status(*args, **kwargs):
            if not injected:
                injected.append(True)
                raise OSError('synthetic first status read failure')
            return original(*args, **kwargs)
        with patch.object(self.manager, 'status', status):
            result = self.manager.prepare(self.binding, run, request)
        self.assertEqual(result['status'], 'unavailable')
        self.assertFalse(run['cancel'])
        self.assert_no_owned_process_alive(run)
        self.assertFalse(self.manager.busy())

    def test_exception_with_real_inflight_worker_stops_it_before_fallback(self):
        self.mode = 'delay'
        run, request = self.pending()
        injected = []
        def notify(event):
            if event.get('auto_handoff', {}).get('state') != 'generating':
                return
            self.assertTrue(self.entered.wait(5))
            thread = self.manager.owned[run['handoff_job_id']]['thread']
            original = thread.is_alive
            def is_alive():
                if not injected:
                    injected.append(True)
                    raise RuntimeError('synthetic active-job monitor failure')
                return original()
            thread.is_alive = is_alive
        result = self.manager.prepare(self.binding, run, request, notify=notify)
        self.assertEqual(injected, [True])
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(result['status'], 'unavailable')
        self.assertFalse(run['cancel'])
        self.assert_no_owned_process_alive(run)
        self.assertFalse(self.manager.busy())

    def test_unconfirmed_cleanup_cancels_parent_instead_of_starting_foreground(self):
        self.mode = 'delay'
        run, request = self.pending()
        patches = []
        def notify(event):
            if event.get('auto_handoff', {}).get('state') != 'generating':
                return
            self.assertTrue(self.entered.wait(5))
            thread = self.manager.owned[run['handoff_job_id']]['thread']
            original = thread.is_alive
            injected = []
            def is_alive():
                if not injected:
                    injected.append(True)
                    raise RuntimeError('synthetic active-job monitor failure')
                return original()
            thread.is_alive = is_alive
            for patcher in (patch.object(thread, 'join', return_value=None), patch.object(self.manager, '_kill', return_value=None)):
                patcher.start()
                patches.append(patcher)
        try:
            result = self.manager.prepare(self.binding, run, request, notify=notify)
            self.assertEqual(result['status'], 'cancelled')
            self.assertTrue(run['cancel'])
            self.assertEqual(len(self.requests), 1)
        finally:
            for patcher in reversed(patches):
                patcher.stop()
            self.manager.stop()
        self.assert_no_owned_process_alive(run)


if __name__ == '__main__':
    unittest.main()
