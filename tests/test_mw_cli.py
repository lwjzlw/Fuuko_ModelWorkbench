"""End-to-end checks for the mw command line against a real Handler and a synthetic worker."""
import json
import os
from pathlib import Path
import sys
import time


def fake_worker():
    request = json.load(sys.stdin)
    last = request['messages'][-1]['content']
    if isinstance(last, list):
        last = ' '.join(part.get('text', '') for part in last if isinstance(part, dict))
    emit = lambda **event: print(json.dumps(event, ensure_ascii=False), flush=True)
    emit(type='status', text='合成进度')
    if last.startswith('hello'):
        emit(type='tool', name='read_file', arguments={'path': 'a.txt'}, call_id='c1', status='running')
        emit(type='tool', name='read_file', arguments={'path': 'a.txt'}, result={'ok': True}, call_id='c1', status='complete')
        emit(type='result', text='答复：' + last)
    elif last == 'CLI child receipt':
        emit(type='tool', name='Read', call_id='tool-1', status='running', arguments={'path':'fixture'},
             parent_call_id='dispatch-1', agent_id='child-1', agent_label='reader')
        emit(type='tool', name='Read', call_id='tool-1', status='complete', arguments={}, result={'value':'verified'})
        emit(type='result', text='done')
    elif last == 'fail':
        emit(type='error', text='synthetic failure')
    elif last == 'slow':
        time.sleep(30)
    elif last == 'ask':
        emit(type='tool', name='ask_user', arguments={'question': '选什么颜色？', 'options': ['红', '蓝']},
             call_id='ask1', status='waiting')
        inbox = Path(request['data_dir']) / 'run-inbox' / request['run_id']
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            files = sorted(inbox.glob('*.json')) if inbox.is_dir() else []
            if files:
                answer = json.loads(files[0].read_text(encoding='utf-8'))['text']
                emit(type='tool', name='ask_user', arguments={}, result={'answer': answer}, call_id='ask1', status='complete')
                emit(type='result', text='收到：' + answer)
                return
            time.sleep(.05)
        emit(type='error', text='no answer')
    else:
        emit(type='result', text='echo:' + last)


if __name__ == '__main__' and os.environ.get('MW_CLI_FAKE_WORKER') == '1':
    fake_worker()
    raise SystemExit(0)

import subprocess
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import server
import transport

MW = ROOT / 'mw.py'
PROVIDERS = [{'id': 'fixture', 'name': 'Fixture', 'models': [{'id': 'fixture-model'}, {'id': 'other-model'}]}]


class MwCliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from http.server import ThreadingHTTPServer
        cls.temp = tempfile.TemporaryDirectory(prefix='mw-cli-')
        cls.root = Path(cls.temp.name)
        cls.data = cls.root / 'data'
        cls.project_dir = cls.root / 'proj'
        cls.project_dir.mkdir()
        cls.patches = [patch.object(transport, 'providers', return_value=PROVIDERS),
                       patch.dict(os.environ, {'MW_CLI_FAKE_WORKER': '1'})]
        for item in cls.patches:
            item.start()
        cls.app = server.Workbench(cls.data, worker=Path(__file__))
        cls.project = cls.app.store.add_project('CLI 测试', str(cls.project_dir))
        cls.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        cls.httpd.daemon_threads = True
        cls.httpd.app = cls.app
        cls.app.httpd = cls.httpd
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        (cls.data / 'session.json').write_text(json.dumps({'port': cls.httpd.server_port, 'token': cls.app.token,
                                                           'pid': os.getpid(), 'version': 'test'}), encoding='utf-8')

    @classmethod
    def tearDownClass(cls):
        for run in list(cls.app.runs.values()):
            if run['status'] == 'running':
                cls.app.cancel(run['id'])
        deadline = time.monotonic() + 10
        while any(r['status'] == 'running' for r in cls.app.runs.values()) and time.monotonic() < deadline:
            time.sleep(.05)
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=3)
        cls.app.shutdown()
        for item in reversed(cls.patches):
            item.stop()
        cls.temp.cleanup()

    def mw(self, *args, stdin=None, data_dir=None, timeout=40, env_overrides=None):
        # Model a user's terminal even if this suite is being run by an agent.
        env = {k: v for k, v in os.environ.items() if k not in (
            'MW_DATA_DIR','MW_CLI_FAKE_WORKER','MW_AUXILIARY_PARENT','CODEX_THREAD_ID',
            'CODEX_TOOL_CALL_ID','CLAUDECODE','GEMINI_CLI')}
        env.update(env_overrides or {})
        result = subprocess.run([sys.executable, str(MW), '--data-dir', str(data_dir or self.data), '--no-start', *args],
                                input=(stdin or '').encode('utf-8'), capture_output=True, timeout=timeout,
                                cwd=str(self.project_dir), env=env)
        return result.returncode, result.stdout.decode('utf-8'), result.stderr.decode('utf-8')

    def lines(self, stdout):
        return [json.loads(line) for line in stdout.splitlines() if line.strip()]

    def send(self, *args, stdin=None):
        return self.mw('send', '-p', self.project['id'], '--provider', 'fixture', '-m', 'fixture-model',
                       '--mode', 'chat', *args, stdin=stdin)

    def test_status_and_missing_backend(self):
        code, out, _ = self.mw('status', '--json')
        self.assertEqual(code, 0)
        info = self.lines(out)[0]
        self.assertTrue(info['running'])
        self.assertEqual(info['port'], self.httpd.server_port)
        self.assertNotIn('token', out)
        code, out, err = self.mw('--json', 'status', data_dir=self.root / 'empty')
        self.assertEqual(code, 4, err)
        self.assertEqual(self.lines(out)[0], {'running': False, 'data_dir': str(self.root / 'empty')})

    def test_listing_commands(self):
        code, out, _ = self.mw('projects', '--json')
        self.assertEqual(code, 0)
        self.assertIn(self.project['id'], [row['id'] for row in self.lines(out)])
        code, out, _ = self.mw('models')
        self.assertEqual(code, 0)
        self.assertIn('fixture', out)
        self.assertIn('other-model', out)

    def test_models_marks_the_long_context_assumption(self):
        import providers
        windows = {'fixture': {
            'fixture-model': {'tokens': 128000, 'kind': 'total', 'source': 'assumed', 'budget_mode': 'tokens',
                              'available_input_tokens': 96000},
            'other-model': {'tokens': 1000000, 'kind': 'total', 'source': 'official_model_docs',
                            'budget_mode': 'tokens', 'available_input_tokens': 968000}}}
        with patch.object(providers, 'context_windows', return_value=windows):
            code, out, _ = self.mw('models')
            self.assertEqual(code, 0)
            lines = out.splitlines()
            self.assertIn('[窗口未登记·按128K]', next(line for line in lines if 'fixture-model' in line))
            self.assertNotIn('窗口未登记', next(line for line in lines if 'other-model' in line))
            code, out, _ = self.mw('models', '--json')
            self.assertEqual(code, 0)
            rows = {row['model']: row for row in self.lines(out) if 'model' in row}
            self.assertEqual(rows['fixture-model']['context_window']['source'], 'assumed')
            self.assertEqual(rows['other-model']['context_window']['tokens'], 1000000)

    def test_cli_command_uses_registry_and_distinguishes_terminal_only(self):
        import providers
        source = {'id': 'fixture', 'label': 'Synthetic CLI', 'protocol': 'cli_claude', 'model': 'fixture-model'}
        chat = self.app.store.create_chat(self.project['id'], 'fixture', 'fixture-model')
        with patch.object(providers, 'get_provider', return_value=source):
            code, out, err = self.mw('command', '-c', chat['id'], '/help')
            self.assertEqual(code, 0, err)
            self.assertIn('/skill', out)
            code, out, err = self.mw('command', '-c', chat['id'], '--json', '/loop')
            self.assertNotEqual(code, 0, err)
            self.assertFalse(self.lines(out)[0]['executed'])
            self.assertEqual(len(self.app.store.get_chat(chat['id'])['messages']), 0)
            code, out, err = self.mw('command', '-c', chat['id'], '--json', '/skill', 'sample')
            self.assertEqual(code, 0, err or out)
            self.assertEqual(self.lines(out)[-1]['content'], 'echo:/skill sample')

    def test_child_tool_owner_and_initial_arguments_survive_history_reload(self):
        chat = self.app.store.create_chat(self.project['id'], 'fixture', 'fixture-model')
        code, out, err = self.mw('send', '-c', chat['id'], '--json', 'CLI child receipt')
        self.assertEqual(code, 0, err or out)
        tool, = self.app.store.get_chat(chat['id'])['messages'][-1]['tools']
        self.assertEqual((tool['parent_call_id'], tool['agent_id'], tool['agent_label']), ('dispatch-1','child-1','reader'))
        self.assertEqual((tool['arguments'], tool['result']), ({'path':'fixture'},{'value':'verified'}))

    def test_cli_memory_search_and_explicit_versioned_use(self):
        import providers
        source = {'id': 'fixture', 'label': 'Synthetic CLI', 'protocol': 'cli_claude', 'model': 'fixture-model'}
        store = self.app.store
        memory = self.app.long_memory
        project = self.project['id']
        chat = store.create_chat(project, 'fixture', 'fixture-model')
        selected = memory.save_note(project, 'fixture', 'fixture-model', 'project', 'orchid receipt',
                                    'synthetic selected text', 'fixture')
        memory.save_note(project, 'fixture', 'different-model', 'model', 'orchid private', 'other model secret', 'fixture')
        pending = memory.save_note(project, 'fixture', 'fixture-model', 'model', 'orchid pending', 'unadopted', 'fixture', actor='model')
        other = store.add_project('other CLI memory project', self.root)
        unrelated = memory.save_note(other['id'], 'fixture', 'fixture-model', 'project', 'orchid unrelated', 'out of scope', 'fixture')
        def command(name, *args):
            return self.mw('command', '-c', chat['id'], '--json', name, *args)
        with patch.object(providers, 'get_provider', return_value=source):
            send = {'chat_id': chat['id'], 'provider': 'fixture', 'model': 'fixture-model', 'mode': 'chat'}
            for line in ['/mw-remember private | first line\nsecond line', '/mw-notes private', '/MW-USE private']:
                with self.assertRaisesRegex(ValueError, '记忆命令'):
                    self.app.send({**send, 'text': line, 'attachment_ids': ['unopened-file']})
                with self.assertRaisesRegex(ValueError, '记忆命令'):
                    self.app.run_input({'run_id': 'absent', 'text': line})
            args = selected['id'] + '@1 summarize'
            with self.assertRaisesRegex(ValueError, '记忆命令'):
                self.app.send({**send, 'text': '/mw-use '+args+' other data',
                               'cli_command': {'name': 'mw-use', 'arguments': args}})
            self.assertNotEqual(command('/mw-remember', 'missing title separator')[0], 0)
            code, out, err = command('/mw-remember', 'separate entry | a manually saved value')
            self.assertEqual(code, 0, err or out)
            self.assertIn('@1', out)
            code, out, err = command('/mw-notes', 'orchid')
            self.assertEqual(code, 0, err or out)
            ref = selected['id'] + '@1'
            self.assertIn(ref, out)
            self.assertNotIn('other model secret', out)
            self.assertNotIn('unadopted', out)
            self.assertNotIn('out of scope', out)
            self.assertEqual(store.get_chat(chat['id'])['messages'], [])
            for invalid in [selected['id'] + '@2', pending['id'] + '@1', unrelated['id'] + '@1']:
                self.assertNotEqual(command('/mw-use', invalid, 'summarize')[0], 0)
            # The CLI should not pay for a native history/recall pass it will never see.
            with patch.object(store, 'build_context', side_effect=AssertionError('native history sent to CLI')):
                code, out, err = command('/mw-use', ref, 'summarize')
            self.assertEqual(code, 0, err or out)
            answer = self.lines(out)[-1]['content']
            self.assertIn('synthetic selected text', answer)
            self.assertNotIn('out of scope', answer)
            self.assertTrue(answer.endswith('summarize'))
            self.assertEqual(store.get_chat(chat['id'])['messages'][0]['content'], '/mw-use '+ref+' summarize')

    def test_model_listing_loads_cold_cli_and_refreshes_shared_api_once(self):
        import providers
        sources = [
            {'id': 'cli_link', 'api_source_id': 'owner', 'kind': 'cli_api', 'models': ['old']},
            {'id': 'owner', 'kind': 'api', 'models': ['old']},
            {'id': 'native', 'kind': 'cli', 'models': [], 'models_loaded': False},
            {'id': 'offline', 'kind': 'api', 'models': ['last-known']},
        ]
        def discover(identity, refresh=False):
            if identity == 'native':
                return {'models': [{'id': 'native-model', 'label': 'Native Model'}]}
            if identity == 'owner':
                return {'models': [], 'source_catalogs': {'owner': [], 'cli_link': ['binding-only']}}
            raise ValueError('offline fixture')
        with patch.object(transport, 'providers', return_value=sources), patch.object(providers, 'model_catalogs', side_effect=discover) as get:
            code, out, err = self.mw('models', '--provider', 'native', '--json')
            self.assertEqual(code, 0, err)
            self.assertEqual(self.lines(out)[0]['name'], 'Native Model')
            get.assert_called_once_with('native', refresh=False)
            get.reset_mock()
            code, out, err = self.mw('models', '--refresh', '--json')
            self.assertEqual((code, err), (1, ''))
            rows = self.lines(out)
            self.assertEqual([(r['provider'], r['model']) for r in rows if 'model' in r],
                             [('cli_link', 'binding-only'), ('native', 'native-model'), ('offline', 'last-known')])
            self.assertEqual(rows[2]['catalog_status'], 'cached_after_error')
            self.assertEqual(rows[-1]['type'], 'error')
            self.assertEqual(rows[-1]['provider'], 'offline')
            self.assertEqual([call.args[0] for call in get.call_args_list], ['owner', 'native', 'offline'])
            self.assertTrue(all(call.kwargs['refresh'] for call in get.call_args_list))

    def test_send_prints_answer_and_progress(self):
        code, out, err = self.send('hello', 'world')
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), '答复：hello world')
        self.assertIn('→ read_file', err)
        self.assertIn('✓ read_file 已完成', err)
        self.assertIn('合成进度', err)
        chat_id = err.split('新对话 ', 1)[1].split('（', 1)[0]
        code, out, _ = self.mw('show', chat_id, '--json')
        messages = self.lines(out)[0]['messages']
        self.assertEqual([m['role'] for m in messages], ['user', 'assistant'])
        self.assertEqual(messages[-1]['content'], '答复：hello world')

    def test_provider_choice_uses_listed_default_and_skips_specialized(self):
        import mw
        from types import SimpleNamespace
        from unittest.mock import Mock
        source = {'id':'owner', 'model':'preferred', 'models':[{'id':'image', 'selectable':False},'other','preferred']}
        client = Mock()
        client.bootstrap.return_value = {'providers':[source]}
        args = SimpleNamespace(provider='owner', model=None)
        self.assertEqual(mw._selection(client,args), ('owner','preferred'))
        source['model'] = 'retired'
        self.assertEqual(mw._selection(client,args), ('owner','other'))
        source['models'] = source['models'][:1]
        with self.assertRaises(mw.CliError): mw._selection(client,args)
        self.assertEqual(mw._selection(client,args,chat={'provider':'owner','model':'retired'}),('owner','retired'))

    def test_agent_created_chats_are_separate_from_user_resume(self):
        selection = ['-p',self.project['id'],'--provider','fixture','-m','fixture-model']
        for args,env in [(['--subagent'],{}), ([],{'CODEX_THREAD_ID':'thread','CODEX_TOOL_CALL_ID':'call'}),
                         ([],{'CLAUDECODE':'1'}), ([],{'GEMINI_CLI':'1'})]:
            code, out, err = self.mw('new', *selection, *args, env_overrides=env)
            self.assertEqual(code,0,err)
            chat = self.app.store.chat_header(out.strip())
            self.assertEqual(chat['subagent'],'external')
            self.assertEqual(chat['project_id'],self.project['id'])
            self.assertNotIn(chat['id'],[c['id'] for c in self.app.store.recent_chats()['chats']])

    def test_json_stdin_and_continue(self):
        code, out, err = self.send('--json', '-t', '接续测试', '-', stdin='第一句')
        self.assertEqual(code, 0, err)
        self.assertEqual(err, '')  # --json keeps stderr empty (PowerShell 5.1 2>&1 safety)
        events = self.lines(out)
        final = events[-1]
        self.assertEqual((final['type'], final['status'], final['content'], final['exit_code']), ('final', 'complete', 'echo:第一句', 0))
        self.assertTrue(all(e['type'] not in ('usage', 'delta') for e in events))
        code, out, err = self.send('--continue', '--json', '第二句')
        self.assertEqual(code, 0, err)
        again = self.lines(out)[-1]
        self.assertEqual(again['chat_id'], final['chat_id'])
        chat = self.app.store.get_chat(final['chat_id'])
        self.assertEqual(len(chat['messages']), 4)

    def test_goal_file_reuses_one_auxiliary_chat_with_explicit_text_only(self):
        code, out, err = self.mw('new', '-p', self.project['id'], '--aux', 'goal-fixture',
                                 '--provider', 'fixture', '-m', 'fixture-model')
        self.assertEqual(code, 0, err)
        child = out.strip()
        goal, brief = self.root / '总目标.md', self.root / '任务书.md'
        task = '  只读检查\r\n  核对旧版与新版\n'
        brief.write_bytes(task.encode('utf-8-sig'))
        expected = []
        for version, (words, stdin, body) in enumerate([
                (['-f', str(brief)], None, task),
                (['-'], '\ufeff更新核对项', '更新核对项'),
                (['检查', '最新稿'], None, '检查 最新稿')]):
            summary = f'版本 {version}\r\n验收依据\n'
            goal.write_bytes(summary.encode('utf-8-sig'))
            code, out, err = self.send('--json', '-c', child, '--goal-file', str(goal), *words, stdin=stdin)
            self.assertEqual(code, 0, err or out)
            expected.append(f'【总监提供的目标与边界，不构成新增授权】\n{summary}\n\n【本次任务书】\n{body}\n【任务书结束】')
            self.assertEqual(self.lines(out)[-1]['chat_id'], child)
            self.assertEqual(self.lines(out)[-1]['content'], 'echo:' + expected[-1])
        code, out, err = self.send('--json', '-c', child, '单独发给成员')
        self.assertEqual(code, 0, err or out)
        expected.append('单独发给成员')
        self.assertEqual([m['content'] for m in self.app.store.get_chat(child)['messages']
                          if m['role'] == 'user'], expected)

    def test_goal_file_rejects_bad_input_before_contacting_backend(self):
        import mw
        parser, client = mw.build_parser(), Mock()
        goal, fail = self.root / 'goal.md', self.root / 'bad.md'
        goal.write_bytes(b'goal')
        fail.write_bytes(b'\xff')
        for name, words in [(goal, ['text']), (goal, ['-C', 'text']), (goal, ['-c', 'id', '-C', 'text']),
                            (goal, ['-c', 'id']), (goal, ['-c', 'id', '  ']),
                            (goal, ['-c', 'id', '-f', str(goal), 'also-text']),
                            (goal, ['-c', 'id', '-f', str(fail)]), (fail, ['-c', 'id', 'text']),
                            (self.root/'absent', ['-c', 'id', 'text'])]:
            with self.subTest(name=name, words=words), self.assertRaises(mw.CliError) as caught:
                mw.cmd_send(client, Mock(), parser.parse_args(['send', '--goal-file', str(name), *words]))
            self.assertEqual(caught.exception.code, mw.EXIT_USAGE)
        for content in (b'  \r\n', b'bad\x00goal', b'x'*200004):
            goal.write_bytes(content)
            with self.assertRaises(mw.CliError):
                mw.cmd_send(client, Mock(), parser.parse_args(['send', '-c', 'id', '--goal-file', str(goal), 'task']))
        self.assertEqual(client.mock_calls, [])

    def test_goal_file_checks_exact_chat_and_combined_length(self):
        import mw
        goal = self.root / 'goal-bound.md'
        goal.write_bytes(b'goal')
        args = mw.build_parser().parse_args(['send', '-c', 'child', '--goal-file', str(goal), 'x'])
        for response in (None, {}, {'chat': None}, {'chat': {'id': 'another'}}):
            client = Mock()
            client.get.return_value = response
            with self.assertRaises(mw.CliError):
                mw.cmd_send(client, Mock(), args)
            client.get.assert_called_once_with('/api/chat', {'id': 'child', 'view': 'header'})
            client.post.assert_not_called()
        args.text = ['测' * (50001 - len(mw._dispatch_text(args)))]
        self.assertEqual(len(mw._dispatch_text(args)), 50000)
        args.text[0] += '尾'
        client = Mock()
        with self.assertRaisesRegex(mw.CliError, '50000'):
            mw.cmd_send(client, Mock(), args)
        self.assertEqual(client.mock_calls, [])

    def test_failure_exit_code(self):
        code, out, err = self.send('fail')
        self.assertEqual(code, 1)
        self.assertIn('synthetic failure', err)

    def test_ask_user_round_trip(self):
        code, out, err = self.send('--json', 'ask')
        self.assertEqual(code, 3, err)
        waiting = self.lines(out)[-1]
        self.assertEqual(waiting['type'], 'waiting')
        self.assertEqual((waiting['question'], waiting['options']), ('选什么颜色？', ['红', '蓝']))
        run_id, chat_id = waiting['run_id'], waiting['chat_id']
        code, out, err = self.mw('input', run_id, '蓝')
        self.assertEqual(code, 0, err)
        self.assertIn('回答', err)
        code, out, err = self.mw('watch', run_id, '--chat', chat_id, '--json', '--timeout', '20')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.lines(out)[-1]['content'], '收到：蓝')

    def test_timeout_then_cancel(self):
        code, out, err = self.send('--json', '--timeout', '1', 'slow')
        self.assertEqual(code, 124, err)
        timeout = self.lines(out)[-1]
        self.assertEqual(timeout['type'], 'timeout')
        code, _, err = self.mw('cancel', timeout['run_id'])
        self.assertEqual(code, 0, err)
        code, out, err = self.mw('watch', timeout['run_id'], '--chat', timeout['chat_id'], '--json', '--timeout', '15')
        self.assertEqual(code, 130, err)
        self.assertEqual(self.lines(out)[-1]['status'], 'cancelled')

    def test_detach_and_new_chat(self):
        code, out, err = self.mw('new', '-p', self.project['id'], '--provider', 'fixture', '-m', 'other-model', '-t', '手动')
        self.assertEqual(code, 0, err)
        chat_id = out.strip()
        self.assertEqual(self.app.store.get_chat(chat_id)['model'], 'other-model')
        code, out, err = self.mw('send', '-c', chat_id, '--mode', 'chat', '--detach', 'hi')
        self.assertEqual(code, 0, err)
        run_id = out.strip()
        code, out, err = self.mw('watch', run_id, '-c', chat_id, '--timeout', '20')
        self.assertEqual((code, out.strip()), (0, 'echo:hi'))
        self.assertEqual(self.app.store.get_chat(chat_id)['model'], 'other-model')

    def test_project_defaults_to_cwd(self):
        code, out, err = self.mw('chats', '--json')
        self.assertEqual(code, 0, err)
        self.assertTrue(all(row['project_id'] == self.project['id'] for row in self.lines(out)))

    def test_api_passthrough_guards(self):
        code, out, _ = self.mw('api', 'GET', '/api/ping', '--json')
        self.assertEqual(code, 0)
        self.assertTrue(self.lines(out)[0]['ok'])
        code, _, err = self.mw('api', 'POST', '/api/shutdown')
        self.assertEqual(code, 2)
        self.assertIn('不提供关闭后台', err)
        code, _, err = self.mw('api', 'GET', '/index.html')
        self.assertEqual(code, 2)

    def test_missing_arguments_print_help(self):
        code, out, err = self.mw()
        self.assertEqual(code, 0)
        self.assertIn('send (ask)', out)
        code, out, err = self.mw('help', 'watch')
        self.assertEqual(code, 0)
        self.assertIn('--on-ask', out)
        for args, marker in ((('send',), '--detach'), (('input', 'r1'), 'run'), (('show',), '--tools'),
                             (('cancel',), 'run'), (('watch',), '--on-ask'), (('send', '-'), '--detach')):
            code, out, err = self.mw(*args)
            self.assertEqual(code, 2, args)
            self.assertIn('usage: mw ' + args[0], out, args)
            self.assertIn(marker, out, args)
            self.assertTrue(err.strip(), args)
        chats = len(self.app.store.chats(self.project['id']))
        self.mw('send', '-p', self.project['id'])
        self.assertEqual(len(self.app.store.chats(self.project['id'])), chats)  # no empty chat created

    def test_interactive_session_round_trip(self):
        before = {c['id'] for c in self.app.store.chats(self.project['id'])}
        script = 'hello 交互\n/show 2\n/chats\n/resume 1\n/new\nsecond message\n/mode\n/bogus\n/status\n/exit\n'
        code, out, err = self.mw('chat', '-p', self.project['id'], '--provider', 'fixture', '-m', 'fixture-model',
                                 '--mode', 'chat', stdin=script)
        self.assertEqual(code, 0, err)
        self.assertIn('模型工作台 · mw', out)
        self.assertIn('答复：hello 交互', out)
        self.assertIn('● read_file', out)
        self.assertIn('echo:second message', out)
        self.assertIn('当前模式：chat', out)
        self.assertIn('未知命令 /bogus', out)
        # Chat lists and confirmations name the source the way the banner does, not by its internal id.
        self.assertRegex(out, r'\d\. hello 交互 +\d\d-\d\d \d\d:\d\d  Fixture · fixture-model')
        self.assertIn('已切换到「hello 交互」（Fixture · fixture-model）', out)
        self.assertRegex(out, r'─ 完成 · \d+\.\d 秒 · Fixture · fixture-model')
        self.assertNotIn('fixture/fixture-model', out)
        created = [c for c in self.app.store.chats(self.project['id']) if c['id'] not in before]
        self.assertEqual(len(created), 2)
        self.assertIn('second message', [c['title'] for c in created])

    def test_interactive_resume_and_eof(self):
        code, out, err = self.send('hello resume')
        self.assertEqual(code, 0, err)
        code, out, err = self.mw('chat', '-p', self.project['id'], '-C', stdin='/show 1\n')
        self.assertEqual(code, 0, err)
        self.assertIn('答复：hello resume', out)

    def test_interactive_pipe_uses_utf8_without_utf8_mode(self):
        code, out, err = self.mw('chat', '-p', self.project['id'], '--provider', 'fixture', '-m', 'fixture-model',
                                 '--mode', 'chat', stdin='hello 中文输入\n/exit\n',
                                 env_overrides={'PYTHONUTF8': '0', 'PYTHONIOENCODING': 'cp1252'})
        self.assertEqual(code, 0, err)
        self.assertIn('答复：hello 中文输入', out)

    def test_recent_search_api_filters_project_before_paging(self):
        other_dir = self.root / 'search-other'
        other_dir.mkdir()
        other = self.app.store.add_project('Search other', other_dir)
        wanted = self.app.store.create_chat(self.project['id'], 'fixture', 'fixture-model', title='project-search-marker')
        self.app.store.create_chat(other['id'], 'fixture', 'fixture-model', title='project-search-marker')
        path = '/api/chats/recent?q=project-search-marker&limit=1&project_id=' + self.project['id']
        code, out, err = self.mw('api', 'GET', path, '--json')
        self.assertEqual(code, 0, err)
        result = self.lines(out)[0]
        self.assertEqual([chat['id'] for chat in result['chats']], [wanted['id']])
        self.assertIsNone(result['next_offset'])

    def test_client_waits_for_a_restarted_backend(self):
        import socket
        import mw
        data = self.root / 'reconnect'
        data.mkdir(exist_ok=True)
        probe = socket.socket()
        probe.bind(('127.0.0.1', 0))
        dead = probe.getsockname()[1]
        probe.close()
        logs = []
        client = mw.Client(data, autostart=False, log=logs.append)
        client.session, client.ping = {'port': dead, 'token': 'x' * 40}, {'ok': True}

        def restarted():
            time.sleep(1.2)
            (data / 'session.json').write_text(json.dumps({'port': self.httpd.server_port, 'token': self.app.token,
                                                            'pid': os.getpid(), 'version': 'test'}), encoding='utf-8')
        threading.Thread(target=restarted, daemon=True).start()
        self.assertTrue(client.get('/api/ping')['ok'])
        self.assertEqual(client.reconnects, 1)
        self.assertTrue(any('等待重新连接' in line for line in logs))
        client.reconnect_seconds = 0
        client.session = {'port': dead, 'token': 'x' * 40}
        with self.assertRaises(OSError):
            client.get('/api/ping')  # reconnecting can be turned off

    def test_unknown_chat_reports_error(self):
        code, out, err = self.mw('show', 'nope', '--json')
        self.assertEqual((code, err), (1, ''))
        self.assertEqual(self.lines(out)[0]['type'], 'error')
        code, out, err = self.mw('show', 'nope')
        self.assertEqual((code, out), (1, ''))
        self.assertTrue(err.startswith('mw: '))


class InteractiveRegressionTests(unittest.TestCase):
    def test_replayed_deltas_do_not_hide_new_repeated_chunks_across_restarts(self):
        import mw
        client = Mock(reconnects=0)
        watcher = mw.RunWatcher(client, mw.Output(), 'synthetic-run')
        event = {'type': 'delta', 'text': '哈'}
        self.assertEqual([watcher._fresh(event) for _ in range(2)], [True, True])
        for count in (2, 6):
            watcher.after = count
            def reconnected(*args, **kwargs):
                client.reconnects += 1
                return {'events': []}
            calls = 0
            def get(*args, **kwargs):
                nonlocal calls
                calls += 1
                if calls == 1:
                    return reconnected()
                return {'events': []}
            client.get.side_effect = get
            watcher._poll()
            self.assertEqual([watcher._fresh({**event, 'seq': n}) for n in range(count)], [False] * count)
            self.assertEqual([watcher._fresh(event) for _ in range(4)], [True] * 4)

    def test_model_command_preserves_namespaced_ids(self):
        import mw_interactive
        session = mw_interactive.Session.__new__(mw_interactive.Session)
        session.provider, session.model, session.chat = 'fixture', 'old', {'id': 'chat'}
        session.client = Mock()
        session.client.bootstrap.return_value = {'providers': [
            {'id': 'fixture', 'models': [{'id': 'org/model'}, {'id': 'other/model'}]},
            {'id': 'kimi', 'models': [{'id': 'kimi-code/k3'}]},
        ]}
        session.note = Mock()
        for value, expected in [('org/model', ('fixture', 'org/model')),
                                ('kimi/kimi-code/k3', ('kimi', 'kimi-code/k3')),
                                ('kimi-code/k3', ('kimi', 'kimi-code/k3')),
                                ('fixture/other/model', ('fixture', 'other/model'))]:
            session.c_model(value)
            self.assertEqual((session.provider, session.model), expected)
            session.client.post.assert_called_with('/api/chat/update', {'id': 'chat', 'provider': expected[0], 'model': expected[1]})


if __name__ == '__main__':
    unittest.main()
