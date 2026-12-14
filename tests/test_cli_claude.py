"""Claude Code CLI + external API source: gateway, event mapping, sessions and registry rules."""
import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import cli_claude  # noqa: E402
import cli_gateway  # noqa: E402
import providers  # noqa: E402

SECRET = 'sk-SYNTHETIC-upstream-secret-0123456789'
FAKE = r'''
import json, os, sys
argv = sys.argv[1:]
def out(value): print(json.dumps(value, ensure_ascii=False), flush=True)
def log(value):
    with open(os.environ['FAKE_CC_LOG'], 'a', encoding='utf-8') as h:
        h.write(json.dumps(value, ensure_ascii=False) + '\n')
def read():
    while True:
        line = sys.stdin.readline()
        if not line:
            return None
        value = json.loads(line)
        if value.get('type') == 'control_request' and value['request'].get('subtype') == 'initialize':
            out({'type': 'control_response', 'response': {'subtype': 'success', 'request_id': value['request_id'], 'response': {}}})
            continue
        return value
def text_of(content):
    return content if isinstance(content, str) else ' '.join(b.get('text', '') for b in content if b.get('type') == 'text')
first = read()
content = first['message']['content'] if first else ''
log({'argv': argv, 'prompt': text_of(content), 'blocks': [b.get('type') for b in content] if isinstance(content, list) else [],
     'media': [b['source']['media_type'] for b in content if b.get('type') == 'image'] if isinstance(content, list) else [],
     'url': os.environ.get('ANTHROPIC_BASE_URL'), 'token': os.environ.get('ANTHROPIC_AUTH_TOKEN'),
     'key': os.environ.get('ANTHROPIC_API_KEY'), 'config': os.environ.get('CLAUDE_CONFIG_DIR'),
     'stale': os.environ.get('CLAUDE_STALE'),
     'system': open(argv[argv.index('--append-system-prompt-file') + 1], encoding='utf-8').read()
               if '--append-system-prompt-file' in argv else None})
def control(subtype_input, rid):
    tool, payload = subtype_input
    out({'type': 'control_request', 'request_id': rid, 'request': {'subtype': 'can_use_tool', 'tool_name': tool, 'input': payload}})
    while True:
        value = read()
        if value is None:
            return None
        if value.get('type') == 'control_response':
            log({'control': value['response']})
            return value['response']['response']
        log({'early_user': text_of(value['message']['content'])})
def finish(text='最终回答', turns=3, denials=()):
    out({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': text, 'num_turns': turns, 'session_id': 'sess-1',
         'stop_reason': 'end_turn', 'usage': {'input_tokens': 10, 'output_tokens': 5, 'cache_read_input_tokens': 7,
                                              'cache_creation_input_tokens': 2}, 'permission_denials': list(denials)})
    while True:  # Like the real CLI: more user input starts another turn; EOF ends the process.
        value = read()
        if value is None:
            sys.exit(0)
        if value.get('type') == 'user':
            log({'late_user': text_of(value['message']['content'])})
            out({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': '补充后的回答', 'num_turns': 1,
                 'session_id': 'sess-1', 'usage': {'input_tokens': 1, 'output_tokens': 1}})
if '--resume' in argv and os.environ.get('FAKE_CC_STALE'):
    out({'type': 'result', 'subtype': 'error_during_execution', 'is_error': True, 'result': None, 'num_turns': 0,
         'errors': ['No conversation found with session ID: x'], 'session_id': 'new-but-unstarted'})
    sys.exit(1)
init = {'type': 'system', 'subtype': 'init', 'session_id': 'sess-1', 'model': 'claude-opus-5',
        'permissionMode': 'plan', 'claude_code_version': '2.1.319'}
mode = os.environ.get('FAKE_CC_MODE', 'ok')
if mode == 'large_init':
    init['metadata'] = 'x' * (5 * 1024 * 1024)
if mode == 'exit':
    sys.stderr.write('boom token=abc12345678'); sys.exit(3)
out(init)
out({'type': 'stream_event', 'parent_tool_use_id': None, 'event': {'type': 'message_start', 'message': {'model': 'claude-opus-5-20261101'}}})
out({'type': 'stream_event', 'parent_tool_use_id': None, 'event': {'type': 'content_block_start', 'content_block': {'type': 'text'}}})
out({'type': 'stream_event', 'parent_tool_use_id': None, 'event': {'type': 'content_block_delta', 'delta': {'type': 'text_delta', 'text': '半句'}}})
out({'type': 'stream_event', 'parent_tool_use_id': 'sub', 'event': {'type': 'content_block_delta', 'delta': {'type': 'text_delta', 'text': '子代理'}}})
if mode == 'api_error':
    out({'type': 'result', 'subtype': 'success', 'is_error': True, 'result': 'API Error: 403 forbidden', 'api_error_status': 403,
         'num_turns': 1, 'session_id': 'sess-1'})
    sys.exit(1)
if mode == 'bash':
    answers = [control(('Bash', {'command': 'echo hi > made.txt'}), 'r' + str(i)) for i in range(int(os.environ.get('FAKE_CC_ASKS', '1')))]
    finish('bash:' + ','.join((a or {}).get('behavior', 'none') + ':' + (a or {}).get('message', '') for a in answers), 2)
if mode == 'ask':
    answer = control(('AskUserQuestion', {'questions': [{'question': '用哪种颜色？', 'header': '颜色', 'multiSelect': False,
        'options': [{'label': '红', 'description': '暖色'}, {'label': '蓝', 'description': '冷色'}]}]}), 'q1')
    finish('ask:' + json.dumps(answer, ensure_ascii=False), 2)
if mode == 'inject':
    value = read()
    finish('inject:' + (text_of(value['message']['content']) if value else 'none'), 2)
if mode == 'late':
    finish('第一次回答', 1)
out({'type': 'assistant', 'parent_tool_use_id': None, 'message': {'model': 'claude-opus-5-20261101', 'content': [
    {'type': 'tool_use', 'id': 'toolu_1', 'name': 'Read', 'input': {'file_path': 'a.txt'}}]}})
out({'type': 'user', 'parent_tool_use_id': None, 'message': {'content': [
    {'type': 'tool_result', 'tool_use_id': 'toolu_1', 'content': '1\\thello', 'is_error': False}]}})
out({'type': 'assistant', 'parent_tool_use_id': None, 'message': {'content': [
    {'type': 'tool_use', 'id': 'toolu_2', 'name': 'Bash', 'input': {'command': 'rm x'}}]}})
out({'type': 'user', 'parent_tool_use_id': None, 'message': {'content': [
    {'type': 'tool_result', 'tool_use_id': 'toolu_2', 'content': [{'type': 'text', 'text': 'denied'}], 'is_error': True}]}})
print('not json', flush=True)
finish(denials=[{'tool_name': 'Bash', 'tool_use_id': 'toolu_2', 'tool_input': {}}] if mode == 'denied' else [])
'''


class ClaudeBase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        script = self.dir / 'fake_cc.py'
        script.write_text(FAKE, encoding='utf-8')
        self.log = self.dir / 'calls.log'
        self.workspace = self.dir / 'ws'
        self.workspace.mkdir()
        self.data = self.dir / 'data'
        self.data.mkdir()
        previous = providers._DATA
        providers.configure(self.data)
        self.addCleanup(providers.configure, previous)
        env = {'FAKE_CC_LOG': str(self.log), 'ANTHROPIC_API_KEY': 'inherited-must-not-leak',
               'ANTHROPIC_BASE_URL': 'https://inherited.invalid', 'CLAUDE_STALE': 'x'}
        patches = [mock.patch.object(cli_claude, 'CLAUDE_COMMAND', [sys.executable, '-B', str(script)]),
                   mock.patch.dict(os.environ, env),
                   mock.patch.object(providers, '_dpapi', side_effect=lambda raw, encrypt=False: raw)]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        for name in ('FAKE_CC_MODE', 'FAKE_CC_STALE', 'FAKE_CC_ASKS'):
            os.environ.pop(name, None)
        self.source = providers.save_provider({
            'id': 'source_cc', 'label': '4Router CC', 'vendor': '4Router', 'protocol': 'cli_claude', 'group': 'ClaudeMax',
            'base_url': 'https://4router.net', 'model': 'claude-opus-5'}, key=SECRET)
        self.item = providers.get_provider('source_cc')

    def test_child_env_keeps_cc_prompt_caching_enabled(self):
        with mock.patch.dict(os.environ, {'DISABLE_PROMPT_CACHING': '1', 'DISABLE_PROMPT_CACHING_OPUS': '1',
                                          'KEEP_ME': 'ok'}):
            env = cli_claude.child_env(self.data)
        self.assertNotIn('DISABLE_PROMPT_CACHING', env)
        self.assertNotIn('DISABLE_PROMPT_CACHING_OPUS', env)
        self.assertEqual(env['KEEP_ME'], 'ok')
        self.assertNotIn('ANTHROPIC_API_KEY', env)

    def request(self, **extra):
        value = {'provider': 'source_cc', 'model': 'claude-opus-5', 'workspace': str(self.workspace),
                 'data_dir': str(self.data), 'chat_id': 'chat_1', 'mode': 'read', 'cli_input': True,
                 'messages': [{'role': 'user', 'content': '旧问题'}, {'role': 'user', 'content': '本轮问题'}]}
        value.update(extra)
        return value

    def turn(self, inbox=None, rules='', **extra):
        events = []
        if inbox is not None:
            inbox.events = events
        code = cli_claude.run(self.request(**extra), lambda kind, **values: events.append({'type': kind, **values}), self.item,
                              inbox=inbox, rules=rules)
        return code, events

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding='utf-8').splitlines()]


class RegistryTests(ClaudeBase):
    def test_source_is_cli_api_with_key_and_configured_default(self):
        row = next(p for p in providers.providers() if p['id'] == 'source_cc')
        self.assertEqual(row['kind'], 'cli_api')
        self.assertTrue(row['configured'])
        self.assertEqual(row['auth']['mode'], 'bearer')
        self.assertEqual(row['group'], 'ClaudeMax')
        self.assertEqual([m['id'] for m in row['models']], ['claude-opus-5'])
        self.assertTrue(all(not m['default'] or m['id'] == 'claude-opus-5' for m in row['models']))

    def test_key_reaches_the_executor_but_never_workbench_api_traffic(self):
        self.assertEqual(providers.get_key('source_cc', expected=self.item), SECRET)
        import transport
        with self.assertRaisesRegex(Exception, 'CLI'):
            transport._request(self.item, '/v1/models', key=SECRET)

    def test_refresh_reads_public_group_without_cli_credentials(self):
        doc = {'success': True, 'data': [
            {'model_name':'claude-opus-5-5','enable_groups':['ClaudeMax'],'supported_endpoint_types':['anthropic']},
            {'model_name':'wrong-protocol','enable_groups':['ClaudeMax'],'supported_endpoint_types':['openai']},
            {'model_name':'other-group','enable_groups':['ClaudeExtern'],'supported_endpoint_types':['anthropic']}]}
        with mock.patch('quota._request_json', return_value=(200,doc,'')) as public, \
             mock.patch.object(providers,'get_key',side_effect=AssertionError('key read')), \
             mock.patch('transport._request',side_effect=AssertionError('private request')):
            rows = providers.models('source_cc', refresh=True)
            public.assert_called_once_with('https://4router.net/api/pricing', {'Accept':'application/json'}, 20)
            self.assertEqual([r['id'] for r in rows], ['claude-opus-5-5'])
            self.assertFalse(rows[0]['verified'])
            self.assertEqual(providers.models('source_cc'), rows)
            self.assertEqual(providers.get_provider('source_cc')['model'], 'claude-opus-5')
            doc['data'].clear()
            with self.assertRaises(providers.MicuError): providers.models('source_cc', refresh=True)
            self.assertEqual(providers.models('source_cc'), [])
            self.assertEqual(providers.get_provider('source_cc')['models'][0]['id'], 'claude-opus-5-5')

    def test_agy_remains_uneditable(self):
        with self.assertRaises(ValueError):
            providers.save_provider({'id': 'x_agy', 'protocol': 'cli_agy', 'base_url': 'https://a.invalid'})

    def test_worker_routes_only_this_protocol(self):
        import worker
        self.assertEqual(worker.cli_source(self.request())['protocol'], 'cli_claude')
        self.assertIsNone(worker.cli_source({'provider': 'not_configured', 'data_dir': str(self.data)}))


class TurnTests(ClaudeBase):
    def test_large_init_precedes_normal_stream_events(self):
        with mock.patch.dict(os.environ, {'FAKE_CC_MODE': 'large_init'}):
            code, events = self.turn()
        self.assertEqual(code, 0)
        self.assertTrue(any(e['type'] == 'status' and '2.1.319' in e['text'] for e in events))
        self.assertEqual(events[-1]['text'], '最终回答')

    def test_success_maps_events_and_keeps_key_out_of_the_cli(self):
        code, events = self.turn()
        self.assertEqual(code, 0)
        call = self.calls()[0]
        self.assertEqual(call['prompt'], '本轮问题')
        self.assertNotIn('本轮问题', ' '.join(call['argv']))
        self.assertTrue(call['url'].startswith('http://127.0.0.1:'))
        self.assertTrue(call['token'].startswith('mwb-'))
        self.assertIsNone(call['key'])
        self.assertIsNone(call['stale'])
        self.assertNotIn(SECRET, json.dumps(call))
        self.assertTrue(call['config'].endswith(str(Path('cli-home') / 'claude')))
        self.assertEqual(call['argv'][call['argv'].index('--permission-mode') + 1], 'plan')
        self.assertEqual(call['argv'][call['argv'].index('--permission-prompts') + 1], 'host')
        self.assertEqual(call['argv'][call['argv'].index('--input-format') + 1], 'stream-json')
        self.assertEqual(call['argv'][call['argv'].index('--permission-prompt-tool') + 1], 'stdio')
        self.assertNotIn(SECRET, json.dumps(events, ensure_ascii=False))
        self.assertEqual([e['text'] for e in events if e['type'] == 'delta'], ['半句'])
        tools = [(e['name'], e['status']) for e in events if e['type'] == 'tool']
        self.assertEqual(tools, [('cc·Read', 'running'), ('cc·Read', 'complete'), ('cc·Bash', 'running'), ('cc·Bash', 'error')])
        final = events[-1]
        self.assertEqual((final['type'], final['text'], final['steps']), ('result', '最终回答', 3))
        self.assertEqual(final['returned_model'], 'claude-opus-5-20261101')
        self.assertEqual(final['usage']['cache_read_input_tokens'], 7)
        self.assertTrue(any(e['type'] == 'usage' and e['protocol'] == 'anthropic' for e in events))
        self.assertTrue(any(e['type'] == 'status' and '无法解析' in e['text'] for e in events))

    def test_session_is_resumed_and_can_be_forgotten(self):
        self.turn()
        self.assertEqual(cli_claude.load_conversation(self.data, 'chat_1'), 'sess-1')
        self.turn()
        argv = self.calls()[1]['argv']
        self.assertEqual(argv[argv.index('--resume') + 1], 'sess-1')
        cli_claude.forget_conversation(self.data, 'chat_1')
        self.turn()
        self.assertNotIn('--resume', self.calls()[2]['argv'])

    def test_model_change_cannot_compact_or_resume_previous_session(self):
        self.assertEqual(self.turn()[0], 0)
        code, events = self.turn(model='claude-other', cli_command={'name':'compact','arguments':''})
        self.assertEqual(code, 1)
        self.assertEqual(events[-1]['code'], 'cli_claude_session')
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.turn(model='claude-other')[0], 0)
        self.assertNotIn('--resume', self.calls()[-1]['argv'])
        self.assertEqual(self.turn(model='claude-other')[0], 0)
        self.assertIn('--resume', self.calls()[-1]['argv'])

    def test_stale_session_retries_once_fresh(self):
        cli_claude.save_conversation(self.data, 'chat_1', 'gone')
        os.environ['FAKE_CC_STALE'] = '1'
        code, events = self.turn()
        self.assertEqual(code, 0)
        self.assertEqual(len(self.calls()), 2)
        self.assertNotIn('--resume', self.calls()[1]['argv'])
        self.assertEqual(cli_claude.load_conversation(self.data, 'chat_1'), 'sess-1')

    def test_api_error_is_a_failure_and_keeps_partial_text(self):
        os.environ['FAKE_CC_MODE'] = 'api_error'
        code, events = self.turn()
        self.assertEqual(code, 1)
        self.assertFalse(any(e['type'] == 'result' for e in events))
        self.assertEqual([e['text'] for e in events if e['type'] == 'text'], ['半句'])
        self.assertIn('HTTP 403', events[-1]['text'])
        self.assertEqual(len(self.calls()), 1)

    def test_crash_without_result_is_redacted(self):
        os.environ['FAKE_CC_MODE'] = 'exit'
        code, events = self.turn()
        self.assertEqual(code, 1)
        self.assertEqual(events[-1]['code'], 'cli_claude_exit')
        self.assertNotIn('abc12345678', events[-1]['text'])

    def test_denials_are_reported(self):
        os.environ['FAKE_CC_MODE'] = 'denied'
        _, events = self.turn()
        self.assertIn('被拒绝的 Claude Code 操作：Bash', events[-1]['text'])

    def test_missing_key_never_starts_the_cli(self):
        (self.data / 'credentials' / 'source_cc.dpapi').unlink()
        code, events = self.turn()
        self.assertEqual((code, events[-1]['code']), (1, 'cli_claude_key'))
        self.assertEqual(self.calls(), [])

    def test_subtask_and_missing_cli_are_refused(self):
        self.assertEqual(self.turn(delegation_depth=1)[0], 1)
        with mock.patch.object(cli_claude, 'find_claude', return_value=None):
            self.assertEqual(self.turn()[1][-1]['code'], 'cli_claude_missing')
        self.assertEqual(self.calls(), [])

    def test_probe_is_a_toolless_sessionless_turn(self):
        result = cli_claude.probe(self.item, 'claude-opus-5', self.data)
        self.assertTrue(result['ok'], result)
        argv = self.calls()[0]['argv']
        self.assertIn('--no-session-persistence', argv)
        self.assertEqual(argv[argv.index('--tools') + 1], '')


class FakeInbox:
    """Stands in for worker.Inbox: answers/notes appear after the CLI asks or starts."""

    def __init__(self, items=(), after=None):
        # after=None: each item is an answer, released only while an ask_user card is waiting;
        # after=N: items are supplements, released from the N+1-th poll on.
        self.enabled, self.queue, self.pending, self.after, self.calls = True, [], list(items), after, 0
        self.events, self.released = [], 0

    def take(self):
        self.calls += 1
        if self.pending:
            if self.after is None:
                waiting = sum(1 for e in self.events if e['type'] == 'tool' and e.get('status') == 'waiting')
                if waiting > self.released:
                    self.released += 1
                    question = next(e for e in reversed(self.events) if e.get('status') == 'waiting')
                    self.queue.append({**self.pending.pop(0), 'kind': 'answer', 'question_id': question['call_id']})
            elif self.calls > self.after:
                self.queue.append(self.pending.pop(0))
        items, self.queue = self.queue, []
        return items


class HostAnswerBoundaryTests(unittest.TestCase):
    def host(self, queued=(), batches=(), alive=lambda: True):
        inbox = FakeInbox()
        inbox.queue = list(queued)
        events, answers = [], list(batches)
        def emit(kind, **values):
            events.append({'type': kind, **values})
            if kind == 'tool' and values.get('status') == 'waiting' and answers:
                answer, *others = answers.pop(0)
                inbox.queue.extend([{'kind': 'answer', 'question_id': values['call_id'], **answer}, *others])
        host = cli_claude._Host(emit, inbox, 'full', {'approval': 'ask'}, alive=alive)
        return host, inbox, events

    def test_queued_allow_is_preserved_and_only_fresh_denial_is_consumed(self):
        notes = [{'id': 'old-1', 'text': '允许'}, {'id': 'old-2', 'text': 'keep order'}]
        host, inbox, events = self.host(notes, [[{'id': 'fresh', 'text': '拒绝'}]])
        result = host._permission('Bash', {'command': 'echo fixture'}, {})
        self.assertEqual(result['behavior'], 'deny')
        self.assertEqual(inbox.queue, notes)
        self.assertEqual([e['ids'] for e in events if e['type'] == 'input_ack'], [['fresh']])

    def test_consecutive_permissions_do_not_reuse_a_previous_answer_batch(self):
        extra = {'id': 'extra-old', 'text': '允许'}
        old = {'id': 'ordinary-note', 'text': 'a normal supplement'}
        host, inbox, events = self.host([old], [
            [{'id': 'first-answer', 'text': '允许'}, extra],
            [{'id': 'second-answer', 'text': '拒绝'}],
        ])
        self.assertEqual(host._permission('Bash', {}, {})['behavior'], 'allow')
        self.assertEqual(host._permission('Bash', {}, {})['behavior'], 'deny')
        self.assertEqual(inbox.queue, [old, extra])
        self.assertEqual([e['ids'] for e in events if e['type'] == 'input_ack'], [['first-answer'], ['second-answer']])

    def test_multiple_questions_each_require_a_fresh_answer(self):
        extra = {'id': 'previous-batch-extra', 'text': 'previous question only'}
        host, inbox, events = self.host(batches=[
            [{'id': 'first', 'text': 'blue'}, extra],
            [{'id': 'second', 'text': 'green'}],
        ])
        result = host._questions({'questions': [{'question': 'first?'}, {'question': 'second?'}]})
        self.assertEqual(result['updatedInput']['answers'], {'first?': 'blue', 'second?': 'green'})
        self.assertEqual(inbox.queue, [extra])

    def test_no_fresh_answer_after_cli_exit_cannot_use_old_allow(self):
        old = {'id': 'old', 'text': '允许'}
        host, inbox, events = self.host([old], alive=lambda: False)
        self.assertEqual(host._permission('Bash', {}, {})['behavior'], 'deny')
        self.assertEqual(inbox.queue, [old])
        self.assertFalse(any(e['type'] == 'input_ack' for e in events))
        self.assertEqual(events[-1]['status'], 'error')

    def test_late_note_and_answer_to_an_old_card_cannot_grant_permission(self):
        late_note = {'id': 'late', 'kind': 'note', 'text': '允许'}
        stale = {'id': 'stale', 'kind': 'answer', 'question_id': 'old', 'text': '允许'}
        host, inbox, events = self.host(batches=[[late_note, stale]], alive=lambda: False)
        self.assertEqual(host._permission('Bash', {}, {})['behavior'], 'deny')
        self.assertEqual([i['id'] for i in inbox.queue], ['late'])
        self.assertEqual(events[0]['arguments']['interaction_kind'], 'permission')
        self.assertFalse(any(e['type'] == 'input_ack' for e in events))

    def test_wait_exception_preserves_queued_notes(self):
        old = {'id': 'old', 'text': 'keep me'}
        host, inbox, events = self.host([old])
        with mock.patch.object(host, '_wait_answer', side_effect=RuntimeError('fixture wait failed')):
            with self.assertRaisesRegex(RuntimeError, 'fixture wait failed'):
                host.ask('Current question?', ['yes', 'no'])
        self.assertEqual(inbox.queue, [old])


class HostTests(ClaudeBase):
    def controls(self):
        return [c['control'] for c in self.calls() if 'control' in c]

    def asks(self, events):
        return [e for e in events if e['type'] == 'tool' and e['name'] == 'ask_user']

    def test_read_mode_denies_without_asking(self):
        os.environ['FAKE_CC_MODE'] = 'bash'
        inbox = FakeInbox([{'id': 'a1', 'text': '允许'}])
        code, events = self.turn(inbox=inbox)
        self.assertEqual(code, 0)
        self.assertTrue(events[-1]['text'].startswith('bash:deny:'))
        self.assertEqual(self.asks(events), [])

    def test_full_mode_asks_and_allow_reaches_the_cli(self):
        os.environ['FAKE_CC_MODE'] = 'bash'
        code, events = self.turn(inbox=FakeInbox([{'id': 'a1', 'text': '允许'}]), mode='full')
        self.assertEqual(code, 0)
        self.assertTrue(events[-1]['text'].startswith('bash:allow:'), events[-1])
        self.assertEqual(self.controls()[0]['response']['updatedInput'], {'command': 'echo hi > made.txt'})
        waiting, done = self.asks(events)
        self.assertEqual((waiting['status'], done['status']), ('waiting', 'complete'))
        self.assertEqual(waiting['call_id'], done['call_id'])
        self.assertIn('Bash', waiting['arguments']['question'])
        self.assertEqual(waiting['arguments']['options'], ['允许', '本轮都允许', '拒绝'])
        self.assertIn({'type': 'input_ack', 'ids': ['a1']}, events)

    def test_waiting_for_an_answer_lets_the_machine_sleep(self):
        os.environ['FAKE_CC_MODE'] = 'bash'
        calls = []

        class Awake:
            active = True
            def release(self): calls.append('release'); Awake.active = False
            def acquire(self): calls.append('acquire'); Awake.active = True
        events = []
        inbox = FakeInbox([{'id': 'a1', 'text': '允许'}])
        inbox.events = events
        cli_claude.run(self.request(mode='full'), lambda kind, **values: events.append({'type': kind, **values}), self.item,
                       inbox=inbox, awake=Awake())
        self.assertEqual(calls, ['release', 'acquire'])

    def test_old_backend_without_input_flag_never_raises_a_card(self):
        for scenario in ('bash', 'ask'):
            os.environ['FAKE_CC_MODE'] = scenario
            inbox = FakeInbox([{'id': 'a1', 'text': '允许'}])
            code, events = self.turn(inbox=inbox, mode='full', cli_input=False)
            self.assertEqual(code, 0)  # Finished instead of waiting forever.
            self.assertEqual(self.asks(events), [])
            self.assertIn(':deny' if scenario == 'ask' else 'bash:deny:', events[-1]['text'].replace('"behavior": "deny"', ':deny'))
            self.assertTrue(any(e['type'] == 'status' and '关窗重开' in e['text'] for e in events))

    def test_free_text_answer_denies_with_the_users_reason(self):
        os.environ['FAKE_CC_MODE'] = 'bash'
        _, events = self.turn(inbox=FakeInbox([{'id': 'a1', 'text': '别写文件，改成只打印'}]), mode='full')
        self.assertIn('bash:deny:', events[-1]['text'])
        self.assertIn('别写文件，改成只打印', events[-1]['text'])

    def test_allow_all_for_this_turn_asks_once(self):
        os.environ.update(FAKE_CC_MODE='bash', FAKE_CC_ASKS='2')
        _, events = self.turn(inbox=FakeInbox([{'id': 'a1', 'text': '本轮都允许'}]), mode='full')
        self.assertEqual(events[-1]['text'].count('allow:'), 2)
        self.assertEqual(len(self.asks(events)), 2)  # One card: waiting + complete.

    def test_saved_approval_setting_and_no_inbox(self):
        os.environ['FAKE_CC_MODE'] = 'bash'
        cli_claude.save_options(self.data, {'approval': 'allow'})
        self.assertTrue(self.turn(mode='full')[1][-1]['text'].startswith('bash:allow:'))
        cli_claude.save_options(self.data, {'approval': 'deny'})
        self.assertTrue(self.turn(inbox=FakeInbox([{'id': 'a', 'text': '允许'}]), mode='full')[1][-1]['text'].startswith('bash:deny:'))
        cli_claude.save_options(self.data, {'approval': 'ask'})
        _, events = self.turn(mode='full')  # Not interactive: nobody can answer, so it is denied.
        self.assertTrue(events[-1]['text'].startswith('bash:deny:'))
        self.assertEqual(self.asks(events), [])

    def test_cli_question_goes_through_ask_user(self):
        os.environ['FAKE_CC_MODE'] = 'ask'
        code, events = self.turn(inbox=FakeInbox([{'id': 'a1', 'text': '蓝'}]))  # Allowed even in read mode.
        self.assertEqual(code, 0)
        waiting = self.asks(events)[0]
        self.assertIn('用哪种颜色？', waiting['arguments']['question'])
        self.assertEqual(waiting['arguments']['options'], ['红', '蓝'])
        response = self.controls()[0]['response']
        self.assertEqual(response['behavior'], 'allow')
        self.assertEqual(response['updatedInput']['answers'], {'用哪种颜色？': '蓝'})

    def test_supplement_is_written_to_stdin_and_acknowledged(self):
        os.environ['FAKE_CC_MODE'] = 'inject'
        code, events = self.turn(inbox=FakeInbox([{'id': 'n1', 'text': '顺便说再见'}], after=1))
        self.assertEqual(code, 0)
        self.assertEqual(events[-1]['text'], 'inject:' + cli_claude.SUPPLEMENT_PREFIX + '顺便说再见')
        self.assertIn({'type': 'input_ack', 'ids': ['n1']}, events)

    def test_supplement_after_the_answer_starts_one_more_turn(self):
        os.environ['FAKE_CC_MODE'] = 'late'
        inbox = FakeInbox([{'id': 'n2', 'text': '再补一句'}], after=0)
        code, events = self.turn(inbox=inbox)
        self.assertEqual(code, 0)
        late = [c['late_user'] for c in self.calls() if 'late_user' in c]
        self.assertEqual(late, [cli_claude.SUPPLEMENT_PREFIX + '再补一句'])
        self.assertEqual(events[-1]['text'], '第一次回答\n\n补充后的回答')
        self.assertEqual(events[-1]['usage']['input_tokens'], 11)  # Both CLI turns are counted.

    def test_images_and_rules_reach_the_cli(self):
        png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgAAIAAAUAAen63NgAAAAASUVORK5CYII='
        message = {'role': 'user', 'content': [{'type': 'text', 'text': '看图'}, {'type': 'image', 'mime': 'image/png', 'data': png}]}
        code, events = self.turn(rules='规则甲', messages=[message])
        self.assertEqual(code, 0)
        call = self.calls()[0]
        self.assertEqual((call['prompt'], call['blocks'], call['media']), ('看图', ['text', 'image'], ['image/png']))
        self.assertIn('规则甲', call['system'])
        self.assertIn('工作台通用约定（CLI 版）', call['system'])
        self.assertIn('status_tool.py check', call['system'])
        self.assertIn(cli_claude.SUPPLEMENT_PREFIX.strip(), call['system'])
        self.turn(rules='规则甲')
        self.assertEqual(self.calls()[1]['argv'][self.calls()[1]['argv'].index('--append-system-prompt-file') + 1],
                         call['argv'][call['argv'].index('--append-system-prompt-file') + 1])  # Stable for the prompt cache.
        self.turn(rules='规则甲', mode='chat')
        self.assertNotIn('规则甲', self.calls()[2]['system'])

    def test_image_only_message_is_not_empty(self):
        png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgAAIAAAUAAen63NgAAAAASUVORK5CYII='
        code, _ = self.turn(messages=[{'role': 'user', 'content': [{'type': 'image', 'mime': 'image/png', 'data': png}]}])
        self.assertEqual(code, 0)


class ProbeRouteTests(ClaudeBase):
    def test_child_process_side_finds_the_source_in_the_requested_data_dir(self):
        import model_probe
        providers.configure(self.dir)  # The probe child starts with the default directory.
        result = model_probe.probe({'data_dir': str(self.data), 'provider': 'source_cc', 'model': 'claude-opus-5'})
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['provider'], 'source_cc')
        self.assertEqual(len(self.calls()), 1)


class OptionTests(ClaudeBase):
    def test_modes_never_escalate(self):
        base = ['claude']
        self.assertIn('plan', cli_claude.build_command(base, 'read', 'm'))
        self.assertIn('plan', cli_claude.build_command(base, 'chat', 'm', options={'full_mode': 'auto'}))
        self.assertIn('acceptEdits', cli_claude.build_command(base, 'full', 'm'))
        self.assertIn('auto', cli_claude.build_command(base, 'full', 'm', options={'full_mode': 'auto'}))
        options = {'skip_permissions': True}
        self.assertNotIn('--dangerously-skip-permissions', cli_claude.build_command(base, 'read', 'm', options=options))
        self.assertIn('--dangerously-skip-permissions', cli_claude.build_command(base, 'full', 'm', options=options))

    def test_saved_options_become_flags(self):
        values = cli_claude.save_options(self.data, {
            'effort': 'high', 'allowed_tools': ['Bash(git *)', 'Edit'], 'disallowed_tools': 'WebFetch',
            'add_dirs': [str(self.workspace)], 'settings': '{"a": 1}'})
        self.assertEqual(cli_claude.load_options(self.data), values)
        flags = cli_claude.option_flags(values, 'read')
        self.assertEqual(flags[flags.index('--allowedTools') + 1], 'Bash(git *),Edit')
        self.assertEqual(flags[flags.index('--disallowedTools') + 1], 'WebFetch')
        self.assertEqual(flags[flags.index('--effort') + 1], 'high')
        self.assertEqual(flags[flags.index('--settings') + 1], '{"a":1}')

    def test_invalid_options_rejected(self):
        for values in ({'nope': 1}, {'full_mode': 'bypassPermissions'}, {'allowed_tools': ['--dangerously-skip-permissions']},
                       {'add_dirs': ['relative']}):
            with self.assertRaises(ValueError):
                cli_claude.validate_options(values)

    def test_describe_matches_panel_contract(self):
        data = cli_claude.describe(self.data, 'chat_1')
        for key in ('label', 'available', 'executable', 'schema', 'values', 'mode_map', 'info', 'managed_by_cli'):
            self.assertIn(key, data)

    def test_find_uses_native_exe_behind_npm_wrapper(self):
        folder = self.dir / 'npm'
        native = folder / 'node_modules' / '@anthropic-ai' / 'claude-code' / 'bin' / 'claude.exe'
        native.parent.mkdir(parents=True)
        native.write_bytes(b'')
        with mock.patch.object(cli_claude, 'CLAUDE_COMMAND', None), mock.patch.object(cli_claude.shutil, 'which', return_value=str(folder / 'claude.cmd')):
            self.assertEqual(cli_claude.find_claude(), [str(native)])


class _Upstream(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    seen = []

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
        type(self).seen.append((self.path, dict(self.headers), body))
        if self.path.startswith('/v1/deny'):
            payload = b'{"error":"no"}'
            self.send_response(403)
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('X-Upstream', 'yes')
        self.send_header('Connection', 'close')
        self.end_headers()
        for part in (b'data: one\n\n', b'data: two\n\n'):
            self.wfile.write(part)
            self.wfile.flush()
        self.close_connection = True


class GatewayTests(unittest.TestCase):
    def setUp(self):
        _Upstream.seen = []
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), _Upstream)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        proxyless = cli_gateway.urllib.request.build_opener(cli_gateway.urllib.request.ProxyHandler({}), cli_gateway._NoRedirect)
        self.gateway = cli_gateway.Gateway(f'http://127.0.0.1:{self.server.server_address[1]}/v1', SECRET, opener=proxyless)
        self.gateway.__enter__()
        self.addCleanup(self.gateway.close)

    def call(self, path='/v1/messages?beta=true', token=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', int(self.gateway.url.rsplit(':', 1)[1]), timeout=10)
        self.addCleanup(conn.close)
        conn.request('POST', path, b'{"x":1}', {'Authorization': 'Bearer ' + (token or self.gateway.token),
                                                'User-Agent': 'claude-cli/2.1.319', 'anthropic-beta': 'b1', **(headers or {})})
        response = conn.getresponse()
        return response, response.read()

    def test_binds_loopback_with_a_token_unrelated_to_the_key(self):
        self.assertTrue(self.gateway.url.startswith('http://127.0.0.1:'))
        self.assertNotIn(SECRET, self.gateway.token)

    def test_swaps_auth_keeps_client_headers_and_relays_stream(self):
        response, body = self.call()
        self.assertEqual((response.status, body), (200, b'data: one\n\ndata: two\n\n'))
        self.assertEqual(response.getheader('X-Upstream'), 'yes')
        path, headers, sent = _Upstream.seen[0]
        self.assertEqual((path, sent), ('/v1/messages?beta=true', b'{"x":1}'))
        headers = {name.lower(): value for name, value in headers.items()}
        self.assertEqual(headers['authorization'], 'Bearer ' + SECRET)
        self.assertEqual(headers['user-agent'], 'claude-cli/2.1.319')
        self.assertEqual(headers['anthropic-beta'], 'b1')

    def test_wrong_token_and_other_paths_never_reach_upstream(self):
        self.assertEqual(self.call(token='wrong')[0].status, 401)
        self.assertEqual(self.call(token=SECRET)[0].status, 401)
        self.assertEqual(self.call(path='/admin')[0].status, 404)
        self.assertEqual(self.call(path='/v1/../admin')[0].status, 404)
        self.assertEqual(_Upstream.seen, [])

    def test_upstream_errors_pass_through(self):
        response, body = self.call(path='/v1/deny')
        self.assertEqual((response.status, body), (403, b'{"error":"no"}'))

    def test_unreachable_upstream_is_a_keyless_502(self):
        self.gateway._server.upstream = 'http://127.0.0.1:9'
        response, body = self.call()
        self.assertEqual(response.status, 502)
        self.assertNotIn(SECRET.encode(), body)


if __name__ == '__main__':
    unittest.main()
