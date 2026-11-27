"""Real server -> parent worker -> child worker -> native file tool, three protocols.

Model HTTP is synthetic and bound only to 127.0.0.1. The real default worker,
AgentSession, delegation service and NativeTools are unmodified. A temporary
sitecustomize only isolates machine settings and denies non-fixture sockets.
No production credentials, models, MCP servers or data are used.
"""
from __future__ import annotations

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import local_settings
import memory_settings
import providers
import server
from tool_model_view import model_view

PARENT_MEMORY = 'PRIVATE_PARENT_MEMORY_CANARY_42A7'
PARENT_CONTEXT = 'PRIVATE_PARENT_CONTEXT_CANARY_D918'
PARENT_OPAQUE = 'PRIVATE_PARENT_REASONING_CANARY_93C2'
EXPLICIT = 'EXPLICIT_CHILD_CONTEXT_4271'
FILE_TEXT = 'SYNTHETIC_FILE_EVIDENCE_5B19\nsecond line\n'
CHILD_FINAL = 'CHILD_VERIFIED_FILE_EVIDENCE_5B19'
PARENT_FINAL = 'PARENT_VERIFIED_CHILD_RESULT_4271'
PARENT_CALL = 'parent-delegate-1'
CHILD_CALL = 'child-read-1'


def _sse(events):
    return ('\n\n'.join('data: ' + (event if isinstance(event, str) else json.dumps(event))
                        for event in events) + '\n\n').encode('utf-8')


def _reply(protocol, *, call=None, text='', parent=False):
    identity, name, arguments = call if call else ('', '', {})
    if protocol == 'anthropic':
        blocks = []
        if parent and call:
            blocks.append({'type': 'thinking', 'thinking': PARENT_OPAQUE, 'signature': 'synthetic-signature'})
        blocks.append({'type': 'tool_use', 'id': identity, 'name': name, 'input': arguments} if call
                      else {'type': 'text', 'text': text})
        return _sse([{'type': 'message_start', 'message': {'id': 'message-fixture', 'model': 'fixture-model',
            'role': 'assistant', 'content': [], 'usage': {'input_tokens': 5}}},
            *[{'type': 'content_block_start', 'index': index, 'content_block': block}
              for index, block in enumerate(blocks)],
            {'type': 'message_delta', 'delta': {'stop_reason': 'tool_use' if call else 'end_turn'},
             'usage': {'output_tokens': 3}}, {'type': 'message_stop'}])
    if protocol == 'responses':
        output = []
        if parent and call:
            output.append({'type': 'reasoning', 'id': 'reasoning-fixture', 'summary': [], 'encrypted_content': PARENT_OPAQUE})
        output.append({'type': 'function_call', 'id': 'fc-' + identity, 'call_id': identity,
            'name': name, 'arguments': json.dumps(arguments), 'status': 'completed'} if call else
            {'type': 'message', 'id': 'final-message', 'role': 'assistant',
             'content': [{'type': 'output_text', 'text': text, 'annotations': []}]})
        return _sse([{'type': 'response.completed', 'response': {'id': 'response-fixture',
            'status': 'completed', 'model': 'fixture-model', 'output': output,
            'usage': {'input_tokens': 5, 'output_tokens': 3}}}])
    delta = {'role': 'assistant', 'content': text}
    if call:
        delta['tool_calls'] = [{'index': 0, 'id': identity, 'type': 'function',
                               'function': {'name': name, 'arguments': json.dumps(arguments)}}]
    if parent and call:
        delta['reasoning_content'] = PARENT_OPAQUE
    return _sse([{'model': 'fixture-model', 'choices': [{'delta': delta,
        'finish_reason': 'tool_calls' if call else 'stop'}]},
        {'choices': [], 'usage': {'prompt_tokens': 5, 'completion_tokens': 3}}, '[DONE]'])


def _tool_names(payload):
    return {row.get('function', row).get('name') for row in payload['tools']}


def _results(payload, protocol):
    if protocol == 'chat_completions':
        return {row['tool_call_id']: json.loads(row['content']) for row in payload['messages']
                if row.get('role') == 'tool'}
    if protocol == 'responses':
        return {row['call_id']: json.loads(row['output']) for row in payload['input']
                if row.get('type') == 'function_call_output'}
    return {block['tool_use_id']: json.loads(block['content']) for row in payload['messages']
            for block in (row['content'] if isinstance(row.get('content'), list) else [])
            if block.get('type') == 'tool_result'}


class DelegationProtocolTests(unittest.TestCase):
    def exercise(self, protocol):
        fixture = tempfile.TemporaryDirectory(prefix='mw-real-delegation-')
        root = Path(fixture.name)
        data, project, bootstrap = root / 'data', root / 'project', root / 'bootstrap'
        project.mkdir(); bootstrap.mkdir()
        target = project / 'fixture.txt'
        target.write_bytes(FILE_TEXT.encode('utf-8'))
        file_hash = hashlib.sha256(target.read_bytes()).hexdigest()
        settings = root / 'local_settings.json'
        settings.write_text(json.dumps({'tool_services_dir': str(root / 'tool-services')}), encoding='utf-8')
        requests, failures, execute_threads, stage_checks = [], [], [], []
        app = None
        parent_chat = None
        counts = {'parent': 0, 'child': 0}

        def ledger(chat_id, message_id):
            return next(row['tools'] for row in app.store.get_chat(chat_id)['messages'] if row['id'] == message_id)

        def respond(payload, headers, path):
            names = _tool_names(payload)
            role = 'parent' if 'delegate_task' in names else 'child'
            counts[role] += 1
            number = counts[role]
            requests.append({'role': role, 'number': number, 'path': path,
                             'payload': payload, 'headers': headers})
            self.assertEqual(path, {'chat_completions': '/v1/chat/completions', 'anthropic': '/v1/messages',
                                   'responses': '/v1/responses'}[protocol])
            self.assertFalse({'authorization', 'x-api-key'} & {key.lower() for key in headers})
            wire = json.dumps(payload, ensure_ascii=False)
            if role == 'child':
                self.assertFalse(names & {'delegate_task', 'delegation_read'})
                self.assertFalse(any(name.startswith('memory_') for name in names))
                for marker in (PARENT_MEMORY, PARENT_CONTEXT, PARENT_OPAQUE):
                    self.assertNotIn(marker, wire)
                self.assertIn(EXPLICIT, wire)
                self.assertIn('read_file', names)
                if number == 1:
                    return _reply(protocol, call=(CHILD_CALL, 'read_file', {'path': 'fixture.txt'}))
                self.assertEqual(number, 2)
                results = _results(payload, protocol)
                self.assertEqual(set(results), {CHILD_CALL})
                self.assertTrue(results[CHILD_CALL]['ok'])
                self.assertEqual(results[CHILD_CALL]['result']['content'], FILE_TEXT)
                self.assertEqual(results[CHILD_CALL]['result']['file_sha256'], file_hash)
                child = next(row for row in list(app.runs.values()) if row.get('parent_run_id'))
                saved = ledger(child['chat_id'], child['message_id'])
                self.assertEqual([row['call_id'] for row in saved], [CHILD_CALL])
                canonical = saved[0]['result']
                self.assertEqual(canonical['result']['content'], FILE_TEXT)
                self.assertEqual(canonical['result']['file_sha256'], file_hash)
                self.assertEqual(canonical['result']['bytes_read'], len(FILE_TEXT.encode('utf-8')))
                self.assertEqual(canonical['result']['requested_max_bytes'], 262144)
                self.assertEqual(canonical['result']['replacement_characters'], 0)
                self.assertEqual(canonical['evidence'], {
                    'message_id': child['message_id'], 'call_id': CHILD_CALL})
                self.assertEqual(model_view('read_file', canonical), results[CHILD_CALL])
                self.assertNotIn('bytes_read', results[CHILD_CALL]['result'])
                self.assertNotIn('requested_max_bytes', results[CHILD_CALL]['result'])
                stage_checks.append('child_receipt_saved_before_next_model_request')
                return _reply(protocol, text=CHILD_FINAL)
            self.assertIn(PARENT_MEMORY, wire)
            if number == 1:
                self.assertIn(PARENT_CONTEXT, wire)
                return _reply(protocol, parent=True, call=(PARENT_CALL, 'delegate_task', {
                    'task': 'Read fixture.txt and report its verified content.',
                    'context': EXPLICIT + '; fixture.txt is the only input file.',
                    'mode': 'read', 'max_steps': 3, 'timeout_seconds': 30}))
            self.assertEqual(number, 2)
            results = _results(payload, protocol)
            self.assertEqual(set(results), {PARENT_CALL})
            self.assertTrue(results[PARENT_CALL]['ok'])
            delivered = results[PARENT_CALL]['result']
            self.assertEqual(delivered['status'], 'returned')
            self.assertEqual(delivered['result'], CHILD_FINAL)
            record = app.delegations.store.get(delivered['delegation_id'])
            self.assertEqual(record['result_text'], CHILD_FINAL)
            self.assertEqual(record['result_sha256'], hashlib.sha256(CHILD_FINAL.encode()).hexdigest())
            self.assertIn(record['delivery_state'], ('saved', 'delivered'))
            child = app.runs[record['child_run_id']]
            self.assertIsNotNone(child['process'].poll())
            self.assertEqual(child['status'], 'complete')
            parent = app.runs[record['parent_run_id']]
            saved = ledger(parent['chat_id'], parent['message_id'])
            self.assertEqual([row['call_id'] for row in saved], [PARENT_CALL])
            self.assertEqual(saved[0]['result'], results[PARENT_CALL])
            stage_checks.append('child_result_and_parent_receipt_saved_before_parent_continues')
            return _reply(protocol, text=PARENT_FINAL)

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_POST(self):
                try:
                    payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                    body = respond(payload, dict(self.headers), self.path)
                except BaseException as error:
                    failures.append(error)
                    body = _reply(protocol, text='SYNTHETIC_TEST_ASSERTION_FAILED')
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        httpd.daemon_threads = True
        http_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        http_thread.start()
        # The bootstrap affects test process I/O boundaries only. It never
        # replaces worker, transport, tool handlers or delegation code.
        (bootstrap / 'sitecustomize.py').write_text(
            'import json,os,socket,sys\nfrom pathlib import Path\n'
            'sys.dont_write_bytecode=True\nimport mw_paths,local_settings\n'
            'local_settings.SETTINGS_FILE=Path(' + repr(str(settings)) + ')\n'
            '_connect=socket.socket.connect\n_connect_ex=socket.socket.connect_ex\n'
            '_allowed=("127.0.0.1",' + str(httpd.server_port) + ')\n'
            'def _checked(address):\n'
            '    if not isinstance(address,tuple) or address[:2]!=_allowed: raise OSError("non-fixture socket denied")\n'
            'def connect(self,address):\n    _checked(address)\n    return _connect(self,address)\n'
            'def connect_ex(self,address):\n    _checked(address)\n    return _connect_ex(self,address)\n'
            'socket.socket.connect=connect\nsocket.socket.connect_ex=connect_ex\n'
            'Path(' + repr(str(bootstrap)) + ').joinpath("ready-"+str(os.getpid())+".json").write_text('
            'json.dumps({"pid":os.getpid(),"settings_isolated":True,"loopback_guard":True}),encoding="utf-8")\n',
            encoding='utf-8')
        env = {'PYTHONPATH': str(bootstrap) + os.pathsep + str(ROOT), 'PYTHONDONTWRITEBYTECODE': '1',
               'NO_PROXY': '127.0.0.1,localhost', 'no_proxy': '127.0.0.1,localhost'}
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy'):
            env[key] = ''
        try:
            with patch.object(local_settings, 'SETTINGS_FILE', settings), patch.dict(os.environ, env), \
                    patch.object(server, 'AGENT_MAX_STEPS', 8):
                memory_settings.update(data, {'auto_enabled': False, 'semantic_enabled': False})
                app = server.Workbench(data)
                self.assertEqual(app.worker, ROOT / 'worker.py')
                original_execute = app.execute
                def tracked_execute(*args):
                    execute_threads.append(threading.current_thread())
                    return original_execute(*args)
                app.execute = tracked_execute
                providers.save_provider({'id': 'synthetic-fixture', 'label': 'Synthetic local protocol',
                    'vendor': 'synthetic', 'protocol': protocol,
                    'base_url': 'http://127.0.0.1:' + str(httpd.server_port), 'model': 'fixture-model',
                    'models': ['fixture-model'], 'auth': {'mode': 'none'}, 'retry_count': 0,
                    'timeout_seconds': 5, 'max_output_tokens': 1024, 'capabilities': ['tools']})
                registered = app.store.add_project('Synthetic delegated read', project)
                parent_chat = app.store.create_chat(registered['id'], 'synthetic-fixture', 'fixture-model')['id']
                app.store.save_memory(registered['id'], 'synthetic-fixture', 'fixture-model', 'model', PARENT_MEMORY)
                launched = app.send({'chat_id': parent_chat, 'provider': 'synthetic-fixture', 'model': 'fixture-model',
                    'mode': 'full', 'text': 'Delegate a fixture read. Keep this private context at the parent: ' + PARENT_CONTEXT})
                parent = app.runs[launched['run_id']]
                deadline = time.monotonic() + 35
                while parent['status'] == 'running' and time.monotonic() < deadline:
                    time.sleep(.03)
                self.assertNotEqual(parent['status'], 'running', 'Real worker did not terminate within the fixture deadline')
                if failures:
                    raise failures[0]
                self.assertEqual(parent['status'], 'complete', parent.get('final_content'))
                self.assertEqual(parent['final_content'], PARENT_FINAL)
                records = app.delegations.list_for_chat(parent_chat)
                self.assertEqual(len(records), 1)
                record = app.delegations.store.get(records[0]['id'])
                child = app.runs[record['child_run_id']]
                self.assertEqual(len(app.runs), 2)
                self.assertNotEqual(parent['process'].pid, child['process'].pid)
                for run in (parent, child):
                    self.assertEqual(run['process'].poll(), 0)
                    ready = bootstrap / ('ready-' + str(run['process'].pid) + '.json')
                    self.assertTrue(json.loads(ready.read_text())['loopback_guard'])
                for thread in list(execute_threads):
                    thread.join(timeout=5)
                    self.assertFalse(thread.is_alive())
                self.assertEqual(child['final_content'], CHILD_FINAL)
                self.assertEqual(record['parent_tool_call_id'], PARENT_CALL)
                self.assertEqual(record['parent_chat_id'], parent_chat)
                self.assertEqual(record['parent_run_id'], parent['id'])
                self.assertEqual(record['child_chat_id'], child['chat_id'])
                self.assertEqual(record['child_message_id'], child['message_id'])
                self.assertEqual(record['delivery_state'], 'delivered')
                self.assertEqual(record['parent_acceptance'], 'pending')
                self.assertEqual(app.delegations.parent_for_chat(child['chat_id'])['id'], record['id'])
                self.assertEqual(hashlib.sha256(target.read_bytes()).hexdigest(), file_hash)
                self.assertEqual(counts, {'parent': 2, 'child': 2})
                self.assertEqual(len(stage_checks), 2)
                with app.store._connection() as db:
                    child_rows = db.execute('SELECT origin,status FROM messages WHERE chat_id=?', (child['chat_id'],)).fetchall()
                    self.assertTrue(all(row['origin'] == 'delegation' and row['status'] == 'complete' for row in child_rows))
                    self.assertEqual(db.execute('SELECT COUNT(*) FROM recall_documents WHERE chat_id=?',
                                                (child['chat_id'],)).fetchone()[0], 0)
                receipt = {'protocol': protocol, 'http_requests': 4, 'parent_requests': 2, 'child_requests': 2,
                    'parent_pid': parent['process'].pid, 'child_pid': child['process'].pid,
                    'parent_exit': parent['process'].poll(), 'child_exit': child['process'].poll(),
                    'parent_steps': parent['steps'], 'child_steps': child['steps'],
                    'charged_child_steps': record['allocated_steps'],
                    'call_ids': [PARENT_CALL, CHILD_CALL], 'stage_checks': stage_checks,
                    'public_result_sha256': record['result_sha256'], 'input_sha256': file_hash,
                    'parent_child_links_verified': True, 'child_memory_and_delegate_tools_absent': True,
                    'private_parent_markers_absent_from_child': True, 'real_worker': True,
                    'loopback_guard_verified_in_both_processes': True, 'external_requests': 0,
                    'production_data_used': False, 'real_model_requests': 0}
                destination = os.environ.get('WORKBENCH_DELEGATION_TEST_OUTPUT')
                if destination:
                    out = Path(destination); out.mkdir(parents=True, exist_ok=True)
                    with (out / (protocol + '.json')).open('x', encoding='utf-8') as handle:
                        json.dump(receipt, handle, ensure_ascii=False, indent=2)
                return receipt
        finally:
            if app is not None:
                for run in list(app.runs.values()):
                    if run.get('process') is not None and run['process'].poll() is None:
                        app.cancel(run['id'])
                for thread in list(execute_threads):
                    thread.join(timeout=8)
                app.auto_memory.stop()
            httpd.shutdown(); httpd.server_close(); http_thread.join(timeout=5)
            fixture.cleanup()

    def test_chat_completions_real_worker_delegation(self):
        self.exercise('chat_completions')

    def test_anthropic_real_worker_delegation(self):
        self.exercise('anthropic')

    def test_responses_real_worker_delegation(self):
        self.exercise('responses')


if __name__ == '__main__':
    unittest.main()
