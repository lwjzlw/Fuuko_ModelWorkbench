"""Real tools-free worker processes against synthetic loopback model endpoints."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import handoff_manager
from handoff_manager import HandoffManager
from handoff_store import HandoffStore
import handoff_worker
import providers
from store import Store
from test_handoff_worker import reply


def summary_for(material):
    source = material['sources'][0]
    ref = {'source_id': source['source_id'], 'quote': source['text'][:40]}
    return {'schema_version': 1, 'items': [
        {'section': section, 'text': 'Synthetic summary: ' + section, 'verification': 'reported', 'sources': [ref]}
        for section in ('objective', 'unfinished', 'next_action')]}


class HandoffManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-handoff-manager-')
        self.root = Path(self.temp.name)
        project = self.root / 'project'
        project.mkdir()
        self.store = Store(self.root / 'data')
        self.project_id = self.store.add_project('Synthetic', project)['id']
        self.app = SimpleNamespace(store=self.store, lock=threading.RLock(), runs={},
            auto_memory=SimpleNamespace(active=threading.Event()), provider=lambda *args: None,
            _source_fingerprint=handoff_worker.source_fingerprint)
        from run_slots import RunSlots
        self.app.slots = RunSlots(self.app.lock, lambda: len(self.app.runs) + self.manager.active_count(), exec_limit=3)
        self.app.handoff_store = HandoffStore(self.store)
        self.requests = []
        self.mode, self.protocol = 'normal', 'chat_completions'
        self.entered, self.release = threading.Event(), threading.Event()
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                fixture.requests.append((body, dict(self.headers), self.path))
                fixture.entered.set()
                if fixture.mode == 'delay':
                    fixture.release.wait(8)
                if fixture.mode == 'error':
                    self.send_response(503)
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                rows = body.get('messages', body.get('input'))
                content = rows[-1]['content']
                if isinstance(content, list):
                    content = ''.join(block.get('text', '') for block in content)
                material = json.loads(content)
                text = '' if fixture.mode in ('empty', 'exhausted') else json.dumps(summary_for(material))
                _, result = reply(fixture.protocol, text, usage=fixture.mode != 'unknown', incomplete=fixture.mode == 'exhausted')
                if fixture.mode == 'exhausted':
                    result['choices'][0]['message']['reasoning_content'] = 'PRIVATE_EXHAUSTED_THINKING'
                    result['usage'] = {'prompt_tokens': 7893, 'completion_tokens': 8192,
                                      'completion_tokens_details': {'reasoning_tokens': 8192}}
                data = json.dumps(result).encode('utf-8')
                try:
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass

        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.httpd.daemon_threads = True
        self.http_thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.http_thread.start()
        bootstrap = self.root / 'bootstrap'
        self.bootstrap = bootstrap
        bootstrap.mkdir()
        settings = self.root / 'local_settings.json'
        settings.write_text('{}', encoding='utf-8')
        (bootstrap / 'sitecustomize.py').write_text(
            'import sys,socket,os\nfrom pathlib import Path\nsys.dont_write_bytecode=True\n'
            'import mw_paths,local_settings\nlocal_settings.SETTINGS_FILE=Path(' + repr(str(settings)) + ')\n'
            '_connect=socket.socket.connect\n_allowed=("127.0.0.1",' + str(self.httpd.server_port) + ')\n'
            'def connect(self,address):\n'
            '    if not isinstance(address,tuple) or address[:2]!=_allowed: raise OSError("non-fixture socket denied")\n'
            '    return _connect(self,address)\n'
            'socket.socket.connect=connect\n'
            'Path(' + repr(str(bootstrap)) + ').joinpath("ready-"+str(os.getpid())).write_text("loopback_guard",encoding="utf-8")\n', encoding='utf-8')
        env = {'PYTHONPATH': str(bootstrap) + os.pathsep + str(ROOT), 'PYTHONDONTWRITEBYTECODE': '1',
               'NO_PROXY': '127.0.0.1,localhost', 'no_proxy': '127.0.0.1,localhost'}
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy'):
            env[key] = ''
        self.environment = patch.dict(os.environ, env)
        self.environment.start()
        providers.configure(self.store.data_dir)
        self.configure()
        self.binding = self.new_chat()
        self.manager = HandoffManager(self.app, timeout_seconds=6)
        self.managers = [self.manager]

    def tearDown(self):
        self.release.set()
        for manager in self.managers:
            manager.stop()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.http_thread.join(timeout=3)
        self.environment.stop()
        self.temp.cleanup()

    def configure(self, **extra):
        providers.save_provider({'id': 'fixture', 'label': 'Synthetic fixture', 'protocol': self.protocol,
            'base_url': 'http://127.0.0.1:' + str(self.httpd.server_port), 'model': 'exact-fixture',
            'models': ['exact-fixture'], 'auth': {'mode': 'none'}, 'retry_count': 4,
            'timeout_seconds': 5, 'max_output_tokens': 1024, **extra})

    def new_chat(self, origin='human'):
        chat = self.store.create_chat(self.project_id, 'fixture', 'exact-fixture', origin=origin)['id']
        for index in range(4):
            self.store.add_message(chat, 'user', 'Synthetic public goal ' + str(index) + ': preserve original evidence.', 'fixture', 'exact-fixture')
            self.store.add_message(chat, 'assistant', ('Synthetic detailed report ' + str(index) + '. ') * 220, 'fixture', 'exact-fixture')
        return {'chat_id': chat, 'provider': 'fixture', 'model': 'exact-fixture'}

    def wait(self, predicate, timeout=10):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if predicate():
                return
            time.sleep(.02)
        self.assertTrue(predicate(), 'condition timed out')

    def finished(self, job, binding=None):
        binding = binding or self.binding
        self.wait(lambda: self.manager.status(binding, job['id'])['status'] in handoff_manager.TERMINAL)
        owned = self.manager.owned.get(job['id'])
        if owned:
            owned['thread'].join(timeout=5)
            self.assertFalse(owned['thread'].is_alive())
            if owned['process'] is not None:
                self.assertIsNotNone(owned['process'].poll())
        self.assertFalse(self.manager.busy(binding['chat_id']))
        return self.manager.status(binding, job['id'])

    def test_real_worker_three_protocols_ready_saved_without_install_and_persistent_status(self):
        self.store.save_memory(self.project_id, 'fixture', 'exact-fixture', 'model', 'PRIVATE_MEMORY_DO_NOT_SUMMARIZE')
        for protocol in ('chat_completions', 'anthropic', 'responses'):
            with self.subTest(protocol=protocol):
                self.protocol = protocol
                self.configure()
                job = self.manager.start(self.binding)
                result = self.finished(job)
                self.assertEqual(result['status'], 'complete', result)
                record = self.app.handoff_store.get(job['handoff_id'])
                self.assertEqual(record['state'], 'ready')
                self.assertIsNone(self.app.handoff_store.active(**self.binding,
                    source_fingerprint=handoff_worker.source_fingerprint('fixture', 'exact-fixture')))
                body, headers, path = self.requests[-1]
                self.assertNotIn('tools', body)
                self.assertEqual(body['model'], 'exact-fixture')
                self.assertEqual(body.get('max_tokens', body.get('max_output_tokens')), 1024)
                self.assertNotIn('Authorization', headers)
                self.assertNotIn('PRIVATE_MEMORY_DO_NOT_SUMMARIZE', json.dumps(body))
                self.assertEqual(result['usage_state'], 'reported')
                process = self.manager.owned[job['id']]['process']
                self.assertEqual((self.bootstrap / ('ready-' + str(process.pid))).read_text(), 'loopback_guard')
                evidence = os.environ.get('WORKBENCH_HANDOFF_TEST_OUTPUT')
                if evidence:
                    with (Path(evidence) / (protocol + '.json')).open('x', encoding='utf-8') as handle:
                        json.dump({'protocol': protocol, 'path': path, 'requests': 1,
                            'worker': str(self.manager.worker), 'pid': process.pid,
                            'exit_code': process.returncode, 'loopback_guard_loaded': True,
                            'tools_absent': True, 'exact_model': body['model'],
                            'job_status': result['status'], 'candidate_state': record['state'],
                            'installed': False, 'usage_state': result['usage_state']}, handle, indent=2)
                self.app.handoff_store.reject(job['handoff_id'], 'synthetic_test_complete')
        self.assertEqual(len(self.requests), 3)
        reopened = HandoffManager(self.app)
        self.managers.append(reopened)
        self.assertEqual(reopened.status(self.binding, job['id'])['status'], 'complete')
        self.assertEqual(len(reopened.list(self.binding)), 3)
        with self.assertRaises(ValueError):
            reopened.status({**self.binding, 'model': 'other-model'}, job['id'])

    def test_missing_usage_persists_unknown_without_zero_cost_claim(self):
        self.mode = 'unknown'
        result = self.finished(self.manager.start(self.binding))
        self.assertEqual(result['status'], 'complete', result)
        self.assertEqual(result['usage_state'], 'unknown')
        self.assertIsNone(result['usage']['input_tokens'])
        self.assertIsNone(result['usage']['output_tokens'])

    def test_http_error_and_empty_reply_each_make_one_attempt(self):
        for mode in ('error', 'empty'):
            self.mode = mode
            before = len(self.requests)
            result = self.finished(self.manager.start(self.binding))
            self.assertEqual(result['status'], 'failed', result)
            self.assertEqual(len(self.requests), before + 1)
            self.assertEqual(self.app.handoff_store.get(result['handoff_id'])['state'], 'rejected')

    def test_output_exhaustion_persists_safe_diagnostics_usage_and_explicit_error_without_retry(self):
        self.mode = 'exhausted'
        self.configure(max_output_tokens=8192,
                       options={'thinking': {'type': 'enabled'}, 'reasoning_effort': 'high'})
        job = self.manager.start(self.binding)
        result = self.finished(job)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['error'], '本次输出额度耗尽，接续包未生成；原历史保留。')
        self.assertEqual(result['usage']['input_tokens'], 7893)
        self.assertEqual(result['usage']['output_tokens'], 8192)
        self.assertEqual(result['diagnostics'], {'status': 'incomplete', 'stop_reason': 'length',
                          'visible_text_chars': 0, 'output_budget': 8192})
        self.assertNotIn('PRIVATE_EXHAUSTED_THINKING', json.dumps(result))
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.app.handoff_store.get(job['handoff_id'])['state'], 'rejected')
        reopened = HandoffManager(self.app)
        self.managers.append(reopened)
        self.assertEqual(reopened.status(self.binding, job['id'])['diagnostics'], result['diagnostics'])

    def test_existing_job_table_adds_safe_diagnostics_column_without_losing_records(self):
        import uuid
        identity = uuid.uuid4().hex
        with self.store._connection() as db:
            db.execute('INSERT INTO handoff_jobs(id,handoff_id,chat_id,provider,model,source_fingerprint,owner_pid,status,usage,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)',
                (identity, uuid.uuid4().hex, self.binding['chat_id'], 'fixture', 'exact-fixture', '0' * 64,
                 os.getpid(), 'failed', '{}', '2026-10-27'))
            db.execute('ALTER TABLE handoff_jobs DROP COLUMN diagnostics')
        reopened = HandoffManager(self.app)
        self.managers.append(reopened)
        result = reopened.status(self.binding, identity)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['diagnostics'], {'status': 'unknown', 'stop_reason': 'unknown',
                          'visible_text_chars': None, 'output_budget': None})

    def test_cancel_kills_real_worker_and_does_not_install(self):
        self.mode = 'delay'
        job = self.manager.start(self.binding)
        self.assertTrue(self.entered.wait(5))
        start = time.monotonic()
        self.manager.cancel(self.binding, job['id'])
        self.assertLess(time.monotonic() - start, 5)
        result = self.finished(job)
        self.assertEqual(result['status'], 'cancelled')
        self.assertEqual(self.app.handoff_store.get(job['handoff_id'])['state'], 'rejected')
        self.assertEqual(len(self.requests), 1)

    def test_wall_clock_timeout_releases_slot_and_rejects(self):
        self.mode = 'delay'
        self.manager.timeout_seconds = .8
        job = self.manager.start(self.binding)
        result = self.finished(job)
        self.assertEqual(result['status'], 'timed_out', result)
        self.assertEqual(self.manager.active_count(), 0)
        self.assertEqual(self.app.handoff_store.get(job['handoff_id'])['state'], 'rejected')

    def test_binding_change_while_model_running_rejects_saved_candidate(self):
        self.mode = 'delay'
        job = self.manager.start(self.binding)
        self.assertTrue(self.entered.wait(5))
        self.configure(max_output_tokens=2048)
        self.release.set()
        result = self.finished(job)
        self.assertEqual(result['status'], 'failed', result)
        self.assertEqual(self.app.handoff_store.get(job['handoff_id'])['state'], 'rejected')

    def test_human_only_existing_run_limit_and_auto_memory_gates(self):
        with self.assertRaises(ValueError):
            self.manager.start(self.new_chat(origin='delegation'))
        self.app.runs['same'] = {'chat_id': self.binding['chat_id'], 'status': 'running'}
        with self.assertRaises(ValueError):
            self.manager.start(self.binding)
        self.app.runs = {str(i): {'chat_id': 'other', 'status': 'running'} for i in range(3)}
        with self.assertRaises(ValueError):
            self.manager.start(self.binding)
        self.app.runs = {}
        self.app.auto_memory.active.set()
        with self.assertRaises(ValueError):
            self.manager.start(self.binding)
        self.assertEqual(self.requests, [])
        self.assertEqual(self.manager.active_count(), 0)

    def test_process_and_thread_start_failures_release_slots(self):
        with patch.object(handoff_manager.threading.Thread, 'start', side_effect=RuntimeError('sensitive detail')):
            with self.assertRaisesRegex(ValueError, '接续任务未能启动'):
                self.manager.start(self.binding)
        self.assertEqual(self.manager.active_count(), 0)
        self.assertNotIn('sensitive detail', json.dumps(self.manager.list(self.binding)))
        with patch.object(handoff_manager.subprocess, 'Popen', side_effect=OSError('sensitive detail')):
            result = self.finished(self.manager.start(self.binding))
        self.assertEqual(result['status'], 'failed')
        self.assertNotIn('sensitive detail', json.dumps(result))
        self.assertEqual(self.manager.active_count(), 0)

    def test_handoff_consumes_same_global_slot_and_blocks_same_chat(self):
        self.mode = 'delay'
        self.app.runs = {str(i): {'chat_id': 'other', 'status': 'running'} for i in range(2)}
        job = self.manager.start(self.binding)
        self.assertTrue(self.entered.wait(5))
        self.assertEqual(self.manager.active_count(), 1)
        with self.assertRaises(ValueError):
            self.manager.start(self.binding)
        with self.assertRaises(ValueError):
            self.manager.start(self.new_chat())
        self.manager.cancel(self.binding, job['id'])
        self.finished(job)

    def test_failed_ready_preserves_billed_usage_releases_slot_and_never_installs(self):
        with patch.object(self.app.handoff_store, 'ready', side_effect=OSError('SENSITIVE_STORAGE_DETAIL')):
            result = self.finished(self.manager.start(self.binding))
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['usage_state'], 'reported')
        self.assertEqual(result['usage']['input_tokens'], 7)
        self.assertEqual(self.app.handoff_store.get(result['handoff_id'])['state'], 'rejected')
        self.assertEqual(len(self.requests), 1)
        self.assertNotIn('SENSITIVE_STORAGE_DETAIL', json.dumps(result))

    def test_recovery_only_dead_owner_no_replay_and_stop_owns_only_own_processes(self):
        candidate = self.app.handoff_store.capture(**self.binding,
            source_fingerprint=handoff_worker.source_fingerprint('fixture', 'exact-fixture'))
        import uuid
        identity = uuid.uuid4().hex
        with self.store._connection() as db:
            db.execute('INSERT INTO handoff_jobs(id,handoff_id,chat_id,provider,model,source_fingerprint,owner_pid,status,usage,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)',
                (identity, candidate['id'], self.binding['chat_id'], 'fixture', 'exact-fixture', '0' * 64,
                 99999999, 'running', '{}', '2026-10-27'))
        reopened = HandoffManager(self.app)
        self.managers.append(reopened)
        self.assertEqual(reopened.status(self.binding, identity)['status'], 'interrupted')
        self.assertEqual(self.app.handoff_store.get(candidate['id'])['state'], 'rejected')
        self.assertEqual(self.requests, [])
        self.mode = 'delay'
        job = self.manager.start(self.binding)
        self.assertTrue(self.entered.wait(5))
        other = HandoffManager(self.app)
        self.managers.append(other)
        self.assertEqual(other.status(self.binding, job['id'])['status'], 'running')
        self.assertEqual(other.stop()['status'], 'stopped')
        self.assertIsNone(self.manager.owned[job['id']]['process'].poll())
        self.manager.cancel(self.binding, job['id'])
        self.finished(job)


if __name__ == '__main__':
    unittest.main()
