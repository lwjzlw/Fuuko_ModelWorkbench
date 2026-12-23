"""MW-only Codex startup options. No inference or account access."""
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: F401
import cli_codex as cli


KEY = 'agents.max_concurrent_threads_per_session'
NATIVE = {'id': 'codex_cli', 'protocol': 'cli_codex', 'auth': {'mode': 'cli'}}
RELAY = {'id': 'mock_relay', 'protocol': 'cli_codex', 'auth': {'mode': 'bearer'}}
GATEWAY = SimpleNamespace(url='http://127.0.0.1:1', token='synthetic-only')


class CodexConcurrencyTests(unittest.TestCase):
    def test_codex_guidance_keeps_existing_instructions_and_gives_no_target_count(self):
        for mode, existing in (('full', '原有规则'), ('read', '只读规则'), ('chat', '')):
            with self.subTest(mode=mode), patch.object(cli.cli_rules, 'compose', return_value=existing) as compose:
                text = cli._developer_instructions('fixture', 'workspace', mode, 'rules')
                compose.assert_called_once_with(cli.LABEL, 'fixture', 'workspace', mode, 'rules')
                self.assertTrue(text.startswith(existing))
                self.assertEqual(text.count('无需用满'), 1)
                self.assertNotRegex(text[len(existing):], r'\d|三个|三名')

    def test_native_and_gateway_use_one_process_override_without_permission_changes(self):
        base = ['codex']
        options = {**cli.default_options(), 'network_access': True, 'add_dirs': ['fixture']}
        for mode in ('full', 'read', 'chat'):
            for interactive in (False, True):
                for item, gateway in ((NATIVE, None), (RELAY, GATEWAY)):
                    with self.subTest(mode=mode, interactive=interactive, source=item['id']):
                        cmd = cli.build_command(base, item, options, mode, gateway, interactive=interactive)
                        settings = [cmd[i+1] for i, flag in enumerate(cmd) if flag == '-c']
                        agent_flags = [s for s in settings if s.startswith(('agents.', 'features.'))]
                        self.assertEqual(agent_flags, [f'{KEY}={cli.MW_CODEX_SUBAGENT_CAPACITY}'])
                        self.assertGreater(cli.MW_CODEX_SUBAGENT_CAPACITY, 3)
                        self.assertLess(cli.MW_CODEX_SUBAGENT_CAPACITY + 1, 2**31)
                        config = {k: json.loads(v) for k, v in (s.split('=', 1) for s in settings)}
                        full = mode == 'full'
                        self.assertEqual(config['sandbox_mode'], options['sandbox'] if full else 'read-only')
                        self.assertEqual(config['approval_policy'], options['approval'] if full else 'never')
                        self.assertEqual(config['sandbox_workspace_write.network_access'], full)
                        self.assertEqual(config['sandbox_workspace_write.writable_roots'], ['fixture'] if full else [])
                        self.assertEqual('model_provider' in config, bool(gateway))
                        self.assertNotIn(GATEWAY.token, ' '.join(cmd))
        self.assertEqual(base, ['codex'])

    def _isolated_cli(self):
        base = cli.find_codex()
        self.assertTrue(base, 'MW could not locate the installed Codex CLI')
        directory = tempfile.TemporaryDirectory(prefix='mw-codex-options-')
        self.addCleanup(directory.cleanup)
        tmp = directory.name
        root = Path(tmp)
        for name in ('workspace', 'profile', 'roaming', 'local', 'codex'):
            (root / name).mkdir()
        keep = {'SYSTEMROOT', 'WINDIR', 'PATH', 'PATHEXT', 'COMSPEC', 'SYSTEMDRIVE', 'OS',
                'PROCESSOR_ARCHITECTURE'}
        env = {k: v for k, v in os.environ.items() if k.upper() in keep}
        env.update(CODEX_HOME=str(root / 'codex'), HOME=str(root / 'profile'), USERPROFILE=str(root / 'profile'),
                   TEMP=tmp, TMP=tmp, LOCALAPPDATA=str(root / 'local'), APPDATA=str(root / 'roaming'),
                   HTTP_PROXY=GATEWAY.url, HTTPS_PROXY=GATEWAY.url, ALL_PROXY=GATEWAY.url, NO_PROXY='127.0.0.1')
        version = cli.common.info_command(base, ['--version'], env=env, cwd=root / 'workspace')
        self.assertTrue(version['ok'])
        return base, root, env, version['text']

    def _initialize(self, proc, workspace, notify=lambda *_: None):
        rpc = cli.RPC(proc, notify, lambda *_: self.fail('unexpected server request'))
        rpc.call('initialize', {'clientInfo': {'name': 'model_workbench', 'version': '0.6'},
                                'capabilities': {'experimentalApi': True}}, 15)
        proc.send({'method': 'initialized', 'params': {}})
        return rpc, rpc.call('config/read', {'includeLayers': True, 'cwd': str(workspace)}, 15)

    @unittest.skipUnless(os.environ.get('MW_TEST_CODEX_CONFIG_READ') == '1', 'opt-in local Codex config/read')
    def test_installed_codex_resolves_session_flags_without_changing_config(self):
        base, root, env, version = self._isolated_cli()
        workspace = root / 'workspace'
        for item, gateway in ((NATIVE, None), (RELAY, GATEWAY)):
            with self.subTest(source=item['id']):
                with patch.dict(os.environ, env, clear=True):
                    child_env = cli.child_env(root, item, gateway)
                home = Path(child_env['CODEX_HOME'])
                self.assertTrue(home.is_relative_to(root))
                self.assertEqual(home == root / 'codex', not gateway)
                config_file = home / 'config.toml'
                original = b'[agents]\nmax_threads = 2\n' if not gateway else b'[agents]\nmax_depth = 1\n'
                config_file.write_bytes(original)
                cmd = cli.build_command(base, item, cli.default_options(), 'full', gateway)
                proc = cli.common.JsonProcess(cmd, workspace, child_env)
                try:
                    _, result = self._initialize(proc, workspace)
                    agents = result['config']['agents']
                    capacity = agents['max_concurrent_threads_per_session']
                    self.assertEqual(capacity, cli.MW_CODEX_SUBAGENT_CAPACITY)
                    layer = next(entry for entry in result['layers'] if entry['name']['type'] == 'sessionFlags')
                    self.assertEqual(layer['config']['agents'], {'max_concurrent_threads_per_session': capacity})
                    if gateway:
                        self.assertEqual(agents['max_depth'], 1)
                finally:
                    proc.close()
                self.assertEqual(config_file.read_bytes(), original)
                print(json.dumps({'cli': version, 'source': item['id'], 'method': 'config/read',
                                  KEY: capacity, 'layer': 'sessionFlags', 'config_unchanged': True}))

    @unittest.skipUnless(os.environ.get('MW_TEST_CODEX_LOOPBACK') == '1', 'opt-in local Codex with mock Responses')
    def test_four_v2_children_reach_loopback_before_any_child_reply(self):
        # A mock sends the same four tool calls with and without the MW flag. No API account is used.
        for override in (False, True):
            with self.subTest(override=override):
                self._run_four_spawns(override)

    def _run_four_spawns(self, override):
        base, root, env, version = self._isolated_cli()
        workspace = root / 'workspace'
        model = 'gpt-6.3-astra'
        threads = set()

        def notify(method, params):
            item = params.get('item') or {}
            if method == 'item/completed' and item.get('type') == 'subAgentActivity' and item['kind'] == 'started':
                threads.add(item['agentThreadId'])

        with ThreadingHTTPServer(('127.0.0.1', 0), _FixtureResponses) as mock:
            mock.ready = threading.Event()
            mock.lock = threading.Lock()
            mock.children, mock.results, mock.prompts = set(), [], {}
            mock.first_reply_at = None
            threading.Thread(target=mock.serve_forever, daemon=True).start()
            gateway = SimpleNamespace(url=f'http://127.0.0.1:{mock.server_port}', token='synthetic-only')
            with patch.dict(os.environ, env, clear=True):
                child_env = cli.child_env(root, RELAY, gateway)
            options = {**cli.default_options(), 'web_search': 'disabled'}
            cmd = cli.build_command(base, RELAY, options, 'chat', gateway, model=model)
            if not override:
                i = cmd.index(f'{KEY}={cli.MW_CODEX_SUBAGENT_CAPACITY}')
                del cmd[i-1:i+1]
            proc = cli.common.JsonProcess(cmd, workspace, child_env)
            try:
                rpc, result = self._initialize(proc, workspace, notify)
                config = result['config']
                self.assertEqual(config['model_provider'], 'mw_gateway')
                self.assertEqual(config['model_providers']['mw_gateway']['base_url'], gateway.url + '/v1')
                params = {'model': model, 'cwd': str(workspace), 'modelProvider': 'mw_gateway', 'ephemeral': True,
                          'approvalPolicy': 'never', 'sandbox': 'read-only',
                          'developerInstructions': cli._developer_instructions(model, str(workspace), 'chat', '')}
                thread = rpc.call('thread/start', params, 15)['thread']
                self.assertEqual(thread['modelProvider'], 'mw_gateway')
                rpc.call('turn/start', {'threadId': thread['id'], 'input': [{'type': 'text', 'text': 'fixture'}]}, 15)
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    rpc.dispatch(proc.receive())
                    if mock.first_reply_at and len(threads) == mock.first_reply_at and len(mock.results) == 4:
                        break
                rejected = sum('thread limit reached' in r for r in mock.results)
                print(json.dumps({'cli': version, 'loopback_only': True, 'override': override,
                                  'started_events': len(threads), 'concurrent_children': mock.first_reply_at,
                                  'thread_limit_errors': rejected, **mock.prompts}))
                self.assertTrue(mock.prompts.get('guidance'))
                self.assertEqual(len(mock.results), 4)
                self.assertEqual(mock.first_reply_at, len(threads))
                if override:
                    self.assertEqual(len(threads), 4)
                    self.assertEqual(rejected, 0)
                else:
                    self.assertEqual(len(threads) + rejected, 4)
            finally:
                mock.ready.set()
                proc.close()
                mock.shutdown()


class _FixtureResponses(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        if self.path != '/v1/responses':
            self.send_error(404)
            return
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        mock = self.server
        results = [str(item.get('output')) for item in body['input'] if item.get('type') == 'function_call_output']
        child = next((n for n in range(4) if f'fixture_child_{n}' in str(body['input'])), None)
        spawn = child is None and not results
        with mock.lock:
            if spawn:
                mock.prompts = {'guidance': cli._SUBAGENT_GUIDANCE in str(body),
                                'capacity_in_prompt': str(cli.MW_CODEX_SUBAGENT_CAPACITY + 1) in str(body)}
            elif results:
                mock.results = results
            else:
                mock.children.add(child)
            rejected = sum('thread limit reached' in r for r in mock.results)
            if len(mock.children) + rejected == 4:
                mock.ready.set()
        if child is not None and not results:
            # No child may finish before all accepted children have actually reached the provider.
            mock.ready.wait(10)
            with mock.lock:
                if mock.first_reply_at is None:
                    mock.first_reply_at = len(mock.children)
        if spawn:
            items = [{'type': 'function_call', 'namespace': 'collaboration', 'name': 'spawn_agent',
                      'id': f'fc_{n}', 'call_id': f'call_{n}',
                      'arguments': json.dumps({'task_name': f'child_{n}', 'fork_turns': 'none',
                                               'message': f'fixture_child_{n}'})} for n in range(4)]
        else:
            items = [{'type': 'message', 'id': 'm1', 'role': 'assistant', 'status': 'completed',
                      'content': [{'type': 'output_text', 'text': 'fixture ok'}]}]
        response = {'id': f'r_{child}_{len(results)}', 'object': 'response'}
        events = [{'type': 'response.created', 'response': {**response, 'status': 'in_progress'}}]
        for index, item in enumerate(items):
            for phase in ('added', 'done'):
                events.append({'type': 'response.output_item.' + phase, 'output_index': index, 'item': item})
        events.append({'type': 'response.completed', 'response': {**response, 'status': 'completed', 'output': items}})
        content = ''.join('event: ' + e['type'] + '\ndata: ' + json.dumps(dict(e, sequence_number=i)) + '\n\n'
                          for i, e in enumerate(events)).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Content-Length', str(len(content)))
        self.end_headers()
        self.wfile.write(content)


if __name__ == '__main__':
    unittest.main()
