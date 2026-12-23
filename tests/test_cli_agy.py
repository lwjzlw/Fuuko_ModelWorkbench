"""Antigravity CLI (agy) shell-mode source: fake agy replays recorded JSONL fixtures."""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import cli_agy  # noqa: E402
import providers  # noqa: E402

FIXTURES = ROOT / 'tests' / 'fixtures' / 'agy'
FAKE = r'''
import json, os, sys
argv = sys.argv[1:]
log = os.environ.get('FAKE_AGY_LOG')
if log:
    with open(log, 'a', encoding='utf-8') as h: h.write(json.dumps(argv) + '\n')
if argv[:1] == ['models']:
    sys.stderr.write('Fetching models...\n')
    print('gemini-3.8-flash-low\tGemini 3.8 Flash (Low)')
    print('claude-opus-5-5-medium\tClaude Opus 5.5 (Medium)')
    print('gemini-4-neon-low\tGemini 4 Neon (Low)')
    print('bad line without tab')
    sys.exit(0)
if '--output-format' in argv and argv[argv.index('--output-format') + 1] == 'json':
    name = argv[argv.index('-p') + 1].lstrip('/')
    print(json.dumps({'status': 'SUCCESS', 'num_turns': 0, 'response': 'Synthetic ' + name,
                      'command': {'name': name, 'data': {'skills': [{'name': 'demo'}]}}}))
    sys.exit(0)
if '--input-format' in argv:
    incoming = json.loads(sys.stdin.buffer.readline())
    if incoming.get('event') != 'user' or not incoming.get('message', {}).get('content'):
        sys.exit(5)
    if log:
        with open(log + '.stdin', 'w', encoding='utf-8') as h: h.write(incoming['message']['content'])
if '--conversation' in argv and os.environ.get('FAKE_AGY_RESUME_FAIL'):
    sys.stderr.write('Error: conversation not found\n'); sys.exit(1)
fixture = os.environ.get('FAKE_AGY_FIXTURE')
if fixture:
    with open(fixture, encoding='utf-8') as h: sys.stdout.write(h.read())
sys.stdout.write(os.environ.get('FAKE_AGY_EXTRA', ''))
sys.stdout.flush()
if os.environ.get('FAKE_AGY_STDERR'): sys.stderr.write(os.environ['FAKE_AGY_STDERR'])
sys.exit(int(os.environ.get('FAKE_AGY_EXIT', '0')))
'''


class AgyTestBase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.dir = Path(self.temp.name)
        script = self.dir / 'fake_agy.py'
        script.write_text(FAKE, encoding='utf-8')
        self.log = self.dir / 'argv.log'
        self.workspace = self.dir / 'ws'
        self.workspace.mkdir()
        self.data = self.dir / 'data'
        self.data.mkdir()
        patches = [mock.patch.object(cli_agy, 'AGY_COMMAND', [sys.executable, '-B', str(script)]),
                   mock.patch.dict(os.environ, {'FAKE_AGY_LOG': str(self.log)})]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        for name in ('FAKE_AGY_FIXTURE', 'FAKE_AGY_EXTRA', 'FAKE_AGY_EXIT', 'FAKE_AGY_STDERR', 'FAKE_AGY_RESUME_FAIL'):
            os.environ.pop(name, None)
        cli_agy.clear_models_cache()
        self.addCleanup(cli_agy.clear_models_cache)
        self.addCleanup(self.temp.cleanup)

    def request(self, **extra):
        value = {'provider': 'agy_cli', 'model': 'gemini-3.8-flash-low', 'workspace': str(self.workspace),
                 'data_dir': str(self.data), 'run_id': 'r' * 32, 'project_id': 'p1', 'chat_id': 'chat_1',
                 'mode': 'read', 'system': 'WORKBENCH SYSTEM PROMPT',
                 'messages': [{'role': 'user', 'content': '旧问题'}, {'role': 'assistant', 'content': '旧回答'},
                              {'role': 'user', 'content': '本轮问题'}]}
        value.update(extra)
        return value

    def run_agy(self, fixture=None, **extra):
        if fixture:
            os.environ['FAKE_AGY_FIXTURE'] = str(FIXTURES / fixture)
        events = []
        code = cli_agy.run(self.request(**extra), lambda kind, **values: events.append({'type': kind, **values}))
        return code, events

    def argv(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding='utf-8').splitlines()]


class EventMappingTests(AgyTestBase):
    def test_large_result_frame_is_mapped(self):
        fixture = self.dir / 'large.jsonl'
        record = {'event': 'result', 'result': {'status': 'SUCCESS', 'response': 'complete'},
                  'metadata': 'x' * (5 * 1024 * 1024)}
        fixture.write_text(json.dumps(record) + '\n', encoding='utf-8')
        code, events = self.run_agy(fixture)
        self.assertEqual(code, 0)
        self.assertEqual((events[-1]['type'], events[-1]['text']), ('result', 'complete'))

    def test_subagent_membership_and_readable_tool_output(self):
        events = []
        mapper = cli_agy._Mapper(lambda kind, **obj: events.append(obj))
        mapper._step({'step_type': 'subagent', 'tool_name': 'invoke_subagent', 'step_index': 7, 'state': 'DONE',
                      'subagent_info': {'subagents': [{'conversation_id': 'child-one', 'role': 'File Reader',
                                                      'log_uri': 'file:///private-log'}]}})
        self.assertEqual((events[-1]['target_agent_id'], events[-1]['target_agent_label']), ('child-one', 'File Reader'))
        self.assertNotIn('agent_id',events[-1])
        self.assertNotIn('private-log', str(events[-1]))
        self.assertNotIn('parent_call_id', events[-1])
        mapper._step({'step_type':'tool','state':'DONE','step_index':8,'tool_name':'run_command',
                      'tool_info':{'output':'row one\nrow two'}})
        self.assertEqual(events[-1]['result']['result']['output'], 'row one\nrow two')

    def test_text_tool_usage_result(self):
        code, events = self.run_agy('out3.jsonl')
        self.assertEqual(code, 0)
        kinds = [e['type'] for e in events]
        self.assertEqual(kinds[-1], 'result')
        texts = ''.join(e['text'] for e in events if e['type'] == 'delta')
        self.assertTrue(texts.startswith('I have created the implementation plan'))
        # Streaming goes only to the preview channel; final text comes from result.
        self.assertFalse([e for e in events if e['type'] == 'text'])
        tools = [e for e in events if e['type'] == 'tool']
        self.assertEqual([t['status'] for t in tools], ['running', 'complete'])
        self.assertEqual(tools[0]['name'], 'agy·write_file')
        self.assertEqual(tools[0]['call_id'], tools[1]['call_id'])
        self.assertEqual(tools[0]['arguments']['source'], 'agy')
        usage = [e for e in events if e['type'] == 'usage']
        self.assertEqual([u['step'] for u in usage], [1, 2])
        self.assertEqual(usage[0]['raw']['input_tokens'], 7643)
        result = events[-1]
        self.assertIn('Proceed', result['text'])
        self.assertEqual(result['steps'], 1)
        self.assertEqual(result['usage']['output_tokens'], 294 + 34)

    def test_denied_note_and_tool_error(self):
        code, events = self.run_agy('out1.jsonl')
        self.assertEqual(code, 0)
        tool = [e for e in events if e['type'] == 'tool'][-1]
        self.assertEqual(tool['status'], 'error')
        self.assertEqual(tool['result']['error']['code'], 'TOOL_ERROR')
        self.assertLessEqual(len(tool['result']['error']['message']), cli_agy.ERROR_LIMIT)
        result = events[-1]
        self.assertEqual(result['type'], 'result')
        self.assertIn('agy 在无界面模式下自动拒绝了：RunCommand', result['text'])
        self.assertIn('permissions.allow', result['text'])

    def test_long_parameters_truncated(self):
        line = json.dumps({'event': 'step_update', 'step_update': {'step_index': 2, 'state': 'ACTIVE', 'step_type': 'tool',
                           'tool_name': 'view_file', 'tool_info': {'name': 'view_file', 'parameters': {'Path': 'x' * 5000}}}})
        os.environ['FAKE_AGY_EXTRA'] = line + '\n'
        code, events = self.run_agy('out3.jsonl')
        tool = next(e for e in events if e['type'] == 'tool' and e['name'] == 'agy·view_file')
        field = tool['arguments']['input']['Path']
        self.assertLess(len(field),5000)
        self.assertTrue(field.startswith('xxx'))

    def test_step_completion_preserves_earlier_real_name_input_and_structured_result(self):
        events = []
        mapper = cli_agy._Mapper(lambda kind, **data: events.append(data))
        mapper._step({'step_type':'tool','state':'ACTIVE','step_index':3,'tool_name':'run_command',
                      'tool_info':{'parameters':json.dumps({'CommandLine':'echo hello','Cwd':'fixture'})}})
        mapper._step({'step_type':'tool','state':'DONE','step_index':3,'tool_info':{'output':{'exitCode':0,'stdout':'hello'}}})
        first, completed = events
        self.assertEqual(first['call_id'],completed['call_id'])
        self.assertEqual(completed['name'],'agy·run_command')
        self.assertEqual(completed['arguments']['input'],{'CommandLine':'echo hello','Cwd':'fixture'})
        self.assertEqual(completed['result']['result']['output'],{'exitCode':0,'stdout':'hello'})

    def test_response_empty_falls_back_to_deltas(self):
        lines = [json.dumps({'event': 'init', 'conversation_id': 'c-1', 'init': {'model': 'm'}}),
                 json.dumps({'event': 'step_update', 'step_update': {'step_index': 1, 'state': 'ACTIVE', 'step_type': 'agent_response', 'text_delta': '你好'}}),
                 json.dumps({'event': 'result', 'result': {'conversation_id': 'c-1', 'status': 'SUCCESS', 'response': ''}})]
        os.environ['FAKE_AGY_EXTRA'] = '\n'.join(lines) + '\n'
        code, events = self.run_agy()
        self.assertEqual(code, 0)
        self.assertEqual(events[-1]['text'], '你好')


class FailureTests(AgyTestBase):
    def test_result_error_beats_nonfatal_warning_and_is_redacted(self):
        for error in ('model connection lost; token=secretvalue123456',
                      {'message': 'model connection lost; token=secretvalue123456', 'headers': {'private': 'must-not-show'}}):
            with self.subTest(error_type=type(error).__name__):
                os.environ['FAKE_AGY_EXTRA'] = json.dumps({'event': 'result', 'result': {
                    'status': 'SUCCESS', 'response': 'partial', 'finished_reason': 'error', 'error': error}}) + '\n'
                os.environ['FAKE_AGY_STDERR'] = 'warning: --mode auto is not available for this account; continuing in the default mode.'
                code, events = self.run_agy()
                self.assertEqual(code, 1)
                self.assertIn('model connection lost', events[-1]['text'])
                self.assertNotIn('warning:', events[-1]['text'])
                self.assertNotIn('secretvalue123456', str(events))
                self.assertNotIn('must-not-show', str(events))
                self.assertTrue(events[-1]['cli_diagnostic']['mode_fallback'])
                self.assertFalse(any(e['type'] == 'result' for e in events))

    def test_warning_only_failure_stays_failed_with_unknown_reason(self):
        os.environ['FAKE_AGY_EXTRA'] = json.dumps({'event': 'result', 'result': {
            'status': 'SUCCESS', 'response': 'looks complete', 'finished_reason': 'error'}}) + '\n'
        os.environ['FAKE_AGY_STDERR'] = 'warning: --mode auto is not available for this account; continuing in the default mode.'
        code, events = self.run_agy()
        self.assertEqual(code, 1)
        self.assertIn('未返回具体错误原因', events[-1]['text'])
        self.assertNotIn('warning:', events[-1]['text'])
        self.assertTrue(any(e['type'] == 'status' and 'default 模式' in e['text'] for e in events))
        self.assertEqual(len(self.argv()), 1, 'Never replay an already executed task to hide its failure')

    def test_stream_error_is_used_and_recovery_can_succeed(self):
        for result in ({'status': 'ERROR', 'response': 'partial'}, {'status': 'SUCCESS', 'response': 'recovered'}):
            os.environ['FAKE_AGY_EXTRA'] = '\n'.join(json.dumps(e) for e in (
                {'event': 'error', 'error': {'message': 'stream disconnected'}},
                {'event': 'result', 'result': result})) + '\n'
            code, events = self.run_agy()
            self.assertEqual(code, 0 if result['status'] == 'SUCCESS' else 1)
            if code:
                self.assertIn('stream disconnected', events[-1]['text'])

    def test_agent_error_step_is_not_silently_discarded(self):
        os.environ['FAKE_AGY_EXTRA'] = '\n'.join(json.dumps(e) for e in (
            {'event': 'step_update', 'step_update': {'step_type': 'agent_response', 'state': 'ERROR',
                'error_info': {'message': 'model request rejected'}}},
            {'event': 'result', 'result': {'status': 'SUCCESS', 'response': 'partial', 'finished_reason': 'error'}})) + '\n'
        code, events = self.run_agy()
        self.assertEqual(code, 1)
        self.assertIn('model request rejected', events[-1]['text'])

    def test_structured_stderr_survives_large_envelope(self):
        os.environ['FAKE_AGY_STDERR'] = 'AGY_ERROR: ' + json.dumps({
            'short_error': 'RPC unavailable', 'debug': 'private-detail-' * 1000})
        os.environ['FAKE_AGY_EXIT'] = '3'
        code, events = self.run_agy()
        self.assertEqual(code, 1)
        self.assertIn('RPC unavailable', events[-1]['text'])
        self.assertNotIn('private-detail', str(events))

    def test_final_error_never_becomes_success(self):
        os.environ['FAKE_AGY_EXTRA'] = json.dumps({'event': 'result', 'result': {
            'status': 'SUCCESS', 'response': 'partial', 'error': 'public failure'}}) + '\n'
        code, events = self.run_agy()
        self.assertEqual(code, 1)
        self.assertIn('public failure', events[-1]['text'])

    def test_nonzero_exit_is_error_with_redacted_stderr(self):
        os.environ['FAKE_AGY_EXIT'] = '3'
        os.environ['FAKE_AGY_STDERR'] = 'boom Bearer abcdefghijklmnop token_ABCDEFGHIJKL ' + 'z' * 2000
        code, events = self.run_agy()
        self.assertEqual(code, 1)
        error = events[-1]
        self.assertEqual((error['type'], error['code']), ('error', 'cli_agy_exit'))
        self.assertNotIn('abcdefghijklmnop', error['text'])
        self.assertNotIn('ABCDEFGHIJKL', error['text'])
        self.assertLess(len(error['text']), 600)
        self.assertNotIn('Traceback', error['text'])

    def test_structured_error_is_visible_before_mode_warning(self):
        os.environ['FAKE_AGY_STDERR'] = (
            'warning: --mode auto is not available for this account; continuing in the default mode.\n'
            'AGY_ERROR: ' + json.dumps({'short_error': 'FAILED_PRECONDITION: User location is not supported for the API use.',
                                      'status': 'INVALID_ARGUMENT', 'retryable': False}) + '\n')
        os.environ['FAKE_AGY_EXIT'] = '3'
        code, events = self.run_agy()
        self.assertEqual(code, 1)
        self.assertIn('User location is not supported', events[-1]['text'])
        self.assertNotIn('AGY_ERROR', events[-1]['text'])
        self.assertNotIn('warning:', events[-1]['text'])

    def test_incomplete_answer_keeps_redacted_error_and_never_succeeds(self):
        os.environ['FAKE_AGY_EXTRA'] = json.dumps({'event': 'result', 'result': {
            'status': 'SUCCESS', 'response': '已生成的部分回答', 'finished_reason': 'error'}}) + '\n'
        os.environ['FAKE_AGY_STDERR'] = 'AGY_ERROR: ' + json.dumps({
            'short_error': 'TLS handshake timeout; token=secretvalue123456'}) + '\n'
        code, events = self.run_agy()
        self.assertEqual(code, 1)
        self.assertEqual(events[-1]['code'], 'cli_agy_incomplete')
        self.assertIn('TLS handshake timeout', events[-1]['text'])
        self.assertNotIn('secretvalue123456', events[-1]['text'])
        self.assertTrue(any(e['type'] == 'text' and e['text'] == '已生成的部分回答' for e in events))
        self.assertFalse(any(e['type'] == 'result' for e in events))

    def test_malformed_structured_error_falls_back_safely(self):
        text = cli_agy._stderr_summary('error: connection failed\nAGY_ERROR: {broken token=secretvalue123456')
        self.assertIn('connection failed', text)
        self.assertNotIn('secretvalue123456', text)

    def test_missing_result_is_error(self):
        os.environ['FAKE_AGY_EXTRA'] = json.dumps({'event': 'init', 'conversation_id': 'c-2', 'init': {}}) + '\n'
        code, events = self.run_agy()
        self.assertEqual(code, 1)
        self.assertEqual(events[-1]['code'], 'cli_agy_no_result')

    def test_bad_lines_only_is_error(self):
        os.environ['FAKE_AGY_EXTRA'] = 'not json\n{broken\n'
        code, events = self.run_agy()
        self.assertEqual(code, 1)
        self.assertEqual(events[-1]['type'], 'error')

    def test_bad_line_amid_valid_stream_is_skipped(self):
        os.environ['FAKE_AGY_EXTRA'] = 'garbage line\n'
        code, events = self.run_agy('r1.jsonl')
        self.assertEqual(code, 0)
        self.assertTrue(any(e['type'] == 'status' and '无法解析' in e.get('text', '') for e in events))

    def test_delegation_child_refused(self):
        code, events = self.run_agy('out3.jsonl', delegation_depth=1)
        self.assertEqual(code, 1)
        self.assertEqual(events[-1]['code'], 'cli_agy_delegation')
        self.assertEqual(self.argv(), [])


class CommandTests(AgyTestBase):
    def test_native_reports_and_named_skill_preserve_command_position(self):
        code, events = self.run_agy(cli_command={'name': 'skills'})
        self.assertEqual((code, events[-1]['steps'], events[-1]['text']), (0, 0, 'Synthetic skills'))
        self.assertIsNone(cli_agy.load_conversation(self.data, 'chat_1'))
        code, _ = self.run_agy(cli_command={'name': 'skill', 'arguments': 'absent'})
        self.assertEqual(code, 1)
        self.assertEqual(len(self.argv()), 2)
        os.environ['FAKE_AGY_FIXTURE'] = str(FIXTURES / 'r1.jsonl')
        req = self.request(cli_command={'name': 'skill', 'arguments': 'demo example task'})
        self.assertEqual(cli_agy.run(req, lambda *a, **kw: None, rules='synthetic rule'), 0)
        last = self.argv()[-1]
        prompt = last[last.index('-p') + 1]
        self.assertTrue(prompt.startswith('/demo '))
        self.assertIn('synthetic rule', prompt)
        self.assertTrue(prompt.endswith('example task'))

    @unittest.skipUnless(os.name == 'nt', 'Windows CreateProcess length boundary')
    def test_long_prompt_crosses_process_pipe_once_and_in_full(self):
        prompt = '😀\n第1行𠀀' * 7000
        code, events = self.run_agy('r1.jsonl', messages=[{'role':'user','content':prompt}])
        self.assertEqual(code, 0, events[-1])
        self.assertEqual(self.log.with_suffix('.log.stdin').read_text(encoding='utf-8'), prompt)
        self.assertEqual(len(self.argv()), 1)
        self.assertNotIn('-p', self.argv()[0])

    def test_mode_mapping_and_no_dangerous_flag(self):
        for mode, expected in (('chat', 'plan'), ('read', 'plan'), ('full', 'accept-edits')):
            self.run_agy('r1.jsonl', mode=mode, chat_id='chat_' + mode)
        self.run_agy('r1.jsonl', mode='full', elevated=True, chat_id='chat_elev')
        calls = self.argv()
        modes = [argv[argv.index('--mode') + 1] for argv in calls]
        self.assertEqual(modes, ['plan', 'plan', 'accept-edits', 'accept-edits'])
        for argv in calls:
            self.assertFalse(any('dangerously' in part for part in argv))
            self.assertEqual(argv[argv.index('-p') + 1], '本轮问题')
            self.assertNotIn('WORKBENCH SYSTEM PROMPT', ' '.join(argv))
            self.assertEqual(argv[argv.index('--output-format') + 1], 'stream-json')
            self.assertEqual(argv[argv.index('--model') + 1], 'gemini-3.8-flash-low')

    def test_images_never_silently_dropped_on_print_path(self):
        # Images go through ACP (tests/test_cli_agy_acp.py). The print path has
        # no image input, so it refuses as a transport limit instead of
        # sending the text and dropping the picture.
        image = {'type': 'image', 'mime': 'image/png', 'data': 'AAAA'}
        message = {'role': 'user', 'content': [{'type': 'text', 'text': '看图'}, image]}
        cli_agy.save_options(self.data, {'settings': '{"permissions":{"deny":["Read"]}}'})
        code, events = self.run_agy('r1.jsonl', messages=[message])
        self.assertEqual(code, 1)
        self.assertEqual(events[-1]['code'], 'cli_agy_image_transport')
        self.assertIn('不代表所选模型不支持图片', events[-1]['text'])
        code, events = self.run_agy('r1.jsonl', messages=[message], cli_command={'name': 'review', 'arguments': ''})
        self.assertEqual(code, 1)
        self.assertEqual(events[-1]['code'], 'cli_agy_image_transport')
        self.assertEqual(self.argv(), [])

    def test_resume_saved_and_used(self):
        code, _ = self.run_agy('r1.jsonl')
        self.assertEqual(code, 0)
        saved = json.loads((self.data / 'cli-sessions' / 'agy' / 'chat_1.json').read_text(encoding='utf-8'))
        first = json.loads((FIXTURES / 'r1.jsonl').read_text(encoding='utf-8').splitlines()[0])['conversation_id']
        self.assertEqual(saved['conversation_id'], first)
        self.assertNotIn('--conversation', self.argv()[0])
        code, events = self.run_agy('r2.jsonl')
        self.assertEqual(code, 0)
        second = self.argv()[1]
        self.assertEqual(second[second.index('--conversation') + 1], first)
        self.assertIn('PLUM-42', events[-1]['text'])
        code, _ = self.run_agy('r1.jsonl', model='alternate-fixture')
        self.assertEqual(code, 0)
        self.assertNotIn('--conversation', self.argv()[-1])

    def test_resume_failure_retries_without_conversation(self):
        cli_agy.save_conversation(self.data, 'chat_1', 'stale-conversation')
        os.environ['FAKE_AGY_RESUME_FAIL'] = '1'
        code, events = self.run_agy('r1.jsonl')
        self.assertEqual(code, 0)
        calls = self.argv()
        self.assertEqual(len(calls), 2)
        self.assertIn('--conversation', calls[0])
        self.assertNotIn('--conversation', calls[1])
        self.assertTrue(any('改为新会话' in e.get('text', '') for e in events if e['type'] == 'status'))
        self.assertNotEqual(cli_agy.load_conversation(self.data, 'chat_1'), 'stale-conversation')

    def test_invalid_chat_id_not_persisted(self):
        self.assertFalse(cli_agy.save_conversation(self.data, '../evil', 'abc'))
        self.assertIsNone(cli_agy.load_conversation(self.data, '..\\evil'))
        self.run_agy('r1.jsonl', chat_id='../x')
        self.assertFalse((self.data / 'cli-sessions' / 'agy').exists()
                         and any((self.data / 'cli-sessions' / 'agy').iterdir()))


class OptionTests(AgyTestBase):
    def test_defaults_and_validation(self):
        values = cli_agy.load_options(self.data)
        self.assertEqual(values, cli_agy.default_options())
        self.assertEqual(values['full_mode'], 'accept-edits')
        self.assertFalse(values['skip_permissions'])
        bad = [{'nope': 1}, {'effort': 'ultra'}, {'sandbox': 'yes'}, {'print_timeout': -1},
               {'print_timeout': 1.5}, {'agent': '--evil'}, {'settings': '[1]'}, {'settings': '{bad'},
               {'add_dirs': ['relative\\dir']}, {'add_dirs': [str(self.dir / 'missing')]}, {'full_mode': 'yolo'}]
        for value in bad:
            with self.assertRaises(ValueError, msg=value):
                cli_agy.validate_options(value)
        saved = cli_agy.save_options(self.data, {'effort': 'high', 'agent': 'reviewer', 'add_dirs': str(self.workspace) + '\n\n',
                                                 'settings': '{ "a": 1 }', 'print_timeout': 600, 'sandbox': True})
        self.assertEqual(saved['add_dirs'], [str(self.workspace)])
        self.assertEqual(saved['settings'], '{"a":1}')
        self.assertEqual(cli_agy.load_options(self.data), saved)
        (self.data / 'cli-settings' / 'agy.json').write_text('{"values": {"effort": "bogus"}}', encoding='utf-8')
        self.assertEqual(cli_agy.load_options(self.data), cli_agy.default_options())

    def test_flags_passed_and_mode_boundaries(self):
        cli_agy.save_options(self.data, {'effort': 'high', 'agent': 'reviewer', 'project': 'demo', 'sandbox': True,
                                         'disable_slash_commands': True, 'print_timeout': 90,
                                         'add_dirs': [str(self.workspace)], 'settings': '{"x":true}',
                                         'full_mode': 'auto', 'skip_permissions': True})
        self.run_agy('r1.jsonl', mode='read', chat_id='c_read', model='gemini-4-argon')
        self.run_agy('r1.jsonl', mode='full', chat_id='c_full', model='gemini-4-argon')
        read, full = [argv for argv in self.argv() if argv != ['models']]
        for argv in (read, full):
            self.assertEqual(argv[argv.index('--effort') + 1], 'high')
            self.assertEqual(argv[argv.index('--agent') + 1], 'reviewer')
            self.assertEqual(argv[argv.index('--project') + 1], 'demo')
            self.assertEqual(argv[argv.index('--add-dir') + 1], str(self.workspace))
            self.assertEqual(argv[argv.index('--print-timeout') + 1], '90s')
            self.assertEqual(argv[argv.index('--settings') + 1], '{"x":true}')
            self.assertIn('--sandbox', argv)
            self.assertIn('--disable-slash-commands', argv)
        # Read/chat stay in plan and never get the auto-approve flag, whatever the user saved.
        self.assertEqual(read[read.index('--mode') + 1], 'plan')
        self.assertNotIn('--dangerously-skip-permissions', read)
        self.assertEqual(full[full.index('--mode') + 1], 'auto')
        self.assertIn('--dangerously-skip-permissions', full)

    def test_exact_effort_models_are_not_overridden_by_global_effort(self):
        cli_agy.save_options(self.data, {'effort': 'high'})
        for model in ('gemini-4-argon-medium', 'gemini-4-argon-high',
                      'gemini-3.8-flash-low', 'gpt-oss-120b-medium'):
            with self.subTest(model=model):
                code, events = self.run_agy('r1.jsonl', mode='full', model=model)
                self.assertEqual(code, 0)
                argv = self.argv()[-1]
                self.assertEqual(argv[argv.index('--model')+1], model)
                self.assertNotIn('--effort', argv)
                self.assertTrue(any('不叠加全局 effort' in e.get('text','') for e in events))

    def test_family_and_effort_reach_print_as_advertised_id_and_resume_same_session(self):
        rows = [{'id': 'gemini-4-neon-medium'}, {'id': 'gemini-4-neon-high'}]
        with mock.patch.object(cli_agy, 'list_models', return_value=rows):
            for level in ('medium', 'high'):
                code, events = self.run_agy('r1.jsonl', mode='full', model='gemini-4-neon', effort=level)
                self.assertEqual(code, 0, events)
                argv = self.argv()[-1]
                self.assertEqual(argv[argv.index('--model')+1], 'gemini-4-neon-' + level)
                self.assertNotIn('--effort', argv)
            self.assertIn('--conversation', argv)
            self.assertEqual(cli_agy.resolve_model('gemini-4-neon-high', 'medium'), rows[0]['id'])
            with self.assertRaises(ValueError):
                cli_agy.resolve_model('gemini-4-neon', 'xhigh')

    def test_cached_exact_model_is_respected_without_suffix_guess_or_discovery(self):
        cli_agy._MODELS_CACHE.update(at=0, ttl=1, models=[{'id':'fixed-budget-model','label':'Fixed'}])
        with mock.patch.object(cli_agy, 'list_models', side_effect=AssertionError('Unexpected discovery')):
            argv=cli_agy.build_command(['agy'], 'fixture', 'full', 'fixed-budget-model', options={'effort':'high'})
        self.assertNotIn('--effort', argv)
        self.assertEqual(argv[argv.index('--model')+1], 'fixed-budget-model')

    def test_unavailable_auto_is_a_visible_warning_not_failed_completion(self):
        os.environ['FAKE_AGY_STDERR']='warning: --mode auto is not available for this account; continuing in the default mode.'
        code, events=self.run_agy('r1.jsonl', mode='full')
        self.assertEqual(code, 0)
        self.assertEqual(events[-1]['type'], 'result')
        self.assertTrue(any(e['type']=='status' and 'default 模式' in e.get('text','') for e in events))

    def test_resume_can_be_disabled(self):
        self.run_agy('r1.jsonl', mode='read')
        cli_agy.save_options(self.data, {'resume': False})
        self.run_agy('r1.jsonl', mode='read')
        self.assertTrue(all('--conversation' not in argv for argv in self.argv()))

    def test_finished_reason_noted(self):
        lines = (FIXTURES / 'r1.jsonl').read_text(encoding='utf-8').splitlines()
        patched = []
        for line in lines:
            event = json.loads(line) if line.strip() else None
            if event and event.get('event') == 'result':
                event['result']['finished_reason'] = 'print_timeout'
            patched.append(json.dumps(event) if event else line)
        fixture = self.dir / 'timeout.jsonl'
        fixture.write_text('\n'.join(patched) + '\n', encoding='utf-8')
        os.environ['FAKE_AGY_FIXTURE'] = str(fixture)
        code, events = self.run_agy()
        self.assertEqual(code, 1)
        self.assertEqual(events[-1]['type'], 'error')
        self.assertFalse(any(event['type'] == 'result' for event in events))
        self.assertTrue(any(event['type'] == 'text' for event in events))
        self.assertIn('单轮时间上限', events[-1]['text'])

    def test_describe_does_not_start_agy(self):
        data = cli_agy.describe(self.data, 'chat_1')
        self.assertTrue(data['available'])
        self.assertEqual([item['key'] for item in data['schema']][0], 'full_mode')
        self.assertIsNone(data['conversation_id'])
        self.assertEqual(self.argv(), [])

    def test_info_runs_only_whitelisted_subcommands(self):
        with self.assertRaises(ValueError):
            cli_agy.info('update')
        result = cli_agy.info('models')
        self.assertTrue(result['ok'])
        self.assertIn('gemini-3.8-flash-low', result['text'])
        self.assertTrue(cli_agy.models_cached())
        self.assertEqual(self.argv(), [['models']])


def make_summaries(home, rows):
    import sqlite3
    home.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(home / 'conversation_summaries.db')
    con.execute('CREATE TABLE conversation_summaries (conversation_id text, title text, preview text, step_count integer,'
                ' last_modified_time datetime, workspace_uris text, status text, nesting_depth integer, killed integer)')
    con.executemany('INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?,?,?)', rows)
    con.commit(); con.close()


SUMMARY_ROWS = [
    ('aaaa-1111', 'Old task', 'Old task preview', 4, '2026-10-30 13:40:45.16+00:00', '["file:///D:/Work/demo"]', 'IDLE', 0, 0),
    ('bbbb-2222', 'Newest', 'Newest', 2, '2026-11-01 09:00:00+00:00', '[]', 'IDLE', 0, 0),
    ('cccc-3333', 'Sub agent', '', 1, '2026-11-01 10:00:00+00:00', '[]', 'IDLE', 1, 0),
    ('dddd-4444', 'Killed', '', 1, '2026-11-01 11:00:00+00:00', '[]', 'IDLE', 0, 1),
    ('bad id!', 'Bad', '', 1, '2026-11-01 12:00:00+00:00', '[]', 'IDLE', 0, 0),
]


class ExternalConversationTests(AgyTestBase):
    def setUp(self):
        super().setUp()
        self.home = self.dir / 'agyhome'
        make_summaries(self.home, SUMMARY_ROWS)
        patch = mock.patch.object(cli_agy, 'AGY_HOME', str(self.home))
        patch.start(); self.addCleanup(patch.stop)

    def test_lists_top_level_unbound_newest_first(self):
        items = cli_agy.external_conversations(self.data)
        self.assertEqual([i['conversation_id'] for i in items], ['bbbb-2222', 'aaaa-1111'])
        old = items[1]
        self.assertEqual((old['title'], old['steps'], old['updated_at']), ('Old task', 4, '2026-10-30T13:40:45'))
        self.assertTrue(old['workspace'].replace('\\', '/').endswith('D:/Work/demo'))
        cli_agy.save_conversation(self.data, 'chat_x', 'aaaa-1111')
        self.assertEqual([i['conversation_id'] for i in cli_agy.external_conversations(self.data)], ['bbbb-2222'])
        bound = cli_agy.external_conversations(self.data, include_bound=True)
        self.assertEqual(next(i for i in bound if i['conversation_id'] == 'aaaa-1111')['bound_chat_id'], 'chat_x')
        self.assertIn('原工作目录', cli_agy.import_note(old))
        self.assertEqual(self.argv(), [])

    def test_missing_or_broken_store_is_empty(self):
        with mock.patch.object(cli_agy, 'AGY_HOME', str(self.dir / 'nowhere')):
            self.assertEqual(cli_agy.external_conversations(self.data), [])
        broken = self.dir / 'broken'; broken.mkdir()
        (broken / 'conversation_summaries.db').write_bytes(b'not sqlite')
        with mock.patch.object(cli_agy, 'AGY_HOME', str(broken)):
            self.assertEqual(cli_agy.external_conversations(self.data), [])


class ExternalConversationApiTests(AgyTestBase):
    def setUp(self):
        super().setUp()
        from http.server import ThreadingHTTPServer
        import threading
        import server
        self.home = self.dir / 'agyhome'
        make_summaries(self.home, SUMMARY_ROWS)
        patch = mock.patch.object(cli_agy, 'AGY_HOME', str(self.home))
        patch.start(); self.addCleanup(patch.stop)
        previous = providers._DATA
        self.addCleanup(lambda: setattr(providers, '_DATA', previous))
        self.app = server.Workbench(self.dir / 'appdata', worker=Path(__file__))
        self.project = self.app.store.add_project('Synthetic', self.workspace)
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.daemon_threads = True; self.httpd.app = self.app; self.app.httpd = self.httpd
        thread = threading.Thread(target=self.httpd.serve_forever, daemon=True); thread.start()
        self.addCleanup(lambda: (self.httpd.shutdown(), self.httpd.server_close(), thread.join(timeout=3)))

    def request(self, method, path, body=None):
        import http.client
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=10)
        try:
            payload = json.dumps(body).encode() if body is not None else None
            headers = {'X-Workbench-Token': self.app.token}
            if payload is not None:
                headers['Content-Type'] = 'application/json'
            connection.request(method, path, body=payload, headers=headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_import_creates_ordinary_chat_bound_to_agy_session(self):
        code, data = self.request('GET', '/api/cli/conversations?provider=agy_cli')
        self.assertEqual(code, 200, data)
        self.assertEqual([i['conversation_id'] for i in data['items']], ['bbbb-2222', 'aaaa-1111'])
        body = {'provider': 'agy_cli', 'model': 'gemini-3.8-flash-low', 'conversation_id': 'aaaa-1111',
                'project_id': self.project['id']}
        code, data = self.request('POST', '/api/cli/import', body)
        self.assertEqual(code, 200, data)
        chat = self.app.store.get_chat(data['chat']['id'])
        self.assertEqual((chat['provider'], chat['title']), ('agy_cli', 'agy · Old task'))
        self.assertEqual(chat['messages'][0]['role'], 'assistant')
        self.assertIn('Old task', chat['messages'][0]['content'])
        self.assertEqual(cli_agy.load_conversation(self.app.data_dir, chat['id']), 'aaaa-1111')
        self.assertIn(chat['id'], [c['id'] for c in self.app.store.chats(self.project['id'])])
        # Already attached: no longer listed, cannot be imported twice.
        code, data = self.request('GET', '/api/cli/conversations?provider=agy_cli')
        self.assertEqual([i['conversation_id'] for i in data['items']], ['bbbb-2222'])
        code, data = self.request('POST', '/api/cli/import', body)
        self.assertNotEqual(code, 200)
        code, data = self.request('POST', '/api/cli/import', {**body, 'conversation_id': 'cccc-3333'})
        self.assertNotEqual(code, 200)
        code, data = self.request('GET', '/api/cli/conversations?provider=claude')
        self.assertNotEqual(code, 200)


class ProviderTests(AgyTestBase):
    def setUp(self):
        super().setUp()
        self.registry = self.dir / 'registry'
        previous = providers._DATA
        providers.configure(self.registry)
        self.addCleanup(lambda: setattr(providers, '_DATA', previous))

    def test_virtual_source_listed_with_models(self):
        rows = providers.providers()
        item = next(row for row in rows if row['id'] == 'agy_cli')
        self.assertEqual(item['protocol'], 'cli_agy')
        self.assertEqual(item['kind'], 'cli')
        self.assertTrue(item['configured'] and item['readonly'])
        # Listing sources (workbench start-up) never starts agy.
        self.assertEqual(item['models'], [])
        self.assertFalse(item['models_loaded'])
        self.assertEqual(providers.get_provider('agy_cli')['label'], 'Antigravity CLI (agy)')
        self.assertEqual(self.argv(), [])
        # Opening the CLI category fetches the list on demand.
        self.assertEqual({m['id'] for m in providers.models('agy_cli')}, {'gemini-4-neon', 'claude-opus-5-5'})
        self.assertEqual(self.argv(), [['models']])
        item = next(row for row in providers.providers() if row['id'] == 'agy_cli')
        self.assertTrue(item['models_loaded'])
        self.assertEqual(len(item['models']), 2)
        self.assertEqual({m['id'] for m in providers.models('agy_cli', refresh=True)}, {'gemini-4-neon', 'claude-opus-5-5'})
        self.assertEqual(len(self.argv()), 2)
        self.assertFalse((self.registry / 'providers.json').exists())

    def test_api_sources_marked_api_kind(self):
        self.assertEqual(providers.source_kind({'protocol': 'anthropic'}), 'api')
        self.assertEqual(providers.source_kind({'protocol': 'cli_agy'}), 'cli')
        self.assertEqual(providers.source_kind({'protocol': 'anthropic', 'kind': 'cli_api'}), 'cli_api')
        for row in providers.providers():
            self.assertEqual(row['kind'], 'cli' if row['protocol'].startswith('cli_') else 'api')

    def test_hidden_when_agy_missing(self):
        with mock.patch.object(cli_agy, 'AGY_COMMAND', None), mock.patch.object(cli_agy.shutil, 'which', return_value=None):
            self.assertFalse(any(row['id'] == 'agy_cli' for row in providers.providers()))
            with self.assertRaises(ValueError):
                providers.get_provider('agy_cli')
        with mock.patch.object(cli_agy, 'AGY_COMMAND', None), mock.patch.dict(os.environ, {'MODELWORKBENCH_AGY_CLI': '0'}):
            self.assertIsNone(cli_agy.find_agy())
            self.assertFalse(any(row['id'] == 'agy_cli' for row in providers.providers()))

    def test_failed_refresh_preserves_last_agy_directory(self):
        first = cli_agy.list_models(refresh=True)
        with mock.patch.object(cli_agy.subprocess, 'run', side_effect=OSError):
            with self.assertRaises(ValueError):
                cli_agy.list_models(refresh=True)
            self.assertFalse(cli_agy.probe(first[0]['id'])['ok'])
        self.assertEqual(cli_agy.cached_models(), first)

    def test_expired_directory_is_visible_but_picker_can_rediscover(self):
        first = cli_agy.list_models(refresh=True)
        cli_agy._MODELS_CACHE['at'] -= cli_agy.MODELS_TTL + 1
        item = providers._builtin_agy()
        self.assertFalse(item['models_loaded'])
        self.assertEqual([row['id'] for row in item['models']], [row['id'] for row in first])
        self.assertEqual(self.argv(), [['models']])
        current = b'gemini-pro-orchestrator-argon\tOrchestrator (Argon)\n'
        with mock.patch.object(cli_agy.subprocess, 'run', return_value=mock.Mock(returncode=0, stdout=current)) as run:
            self.assertEqual(cli_agy.list_models(), [{'id': 'gemini-pro-orchestrator-argon',
                                                     'label': 'Orchestrator (Argon)'}])
            self.assertEqual(cli_agy.list_models(), cli_agy.cached_models())
            run.assert_called_once()
        self.assertTrue(providers._builtin_agy()['models_loaded'])

    def test_refresh_does_not_block_cached_source_listing(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        first = cli_agy.list_models(refresh=True)
        started, release = threading.Event(), threading.Event()

        def fetch(*args, **kwargs):
            started.set()
            release.wait(5)
            return mock.Mock(returncode=0, stdout=b'gemini-4-neon-high\tGemini 4 Neon (High)\n')

        with mock.patch.object(cli_agy.subprocess, 'run', side_effect=fetch), ThreadPoolExecutor(2) as pool:
            pending = pool.submit(cli_agy.list_models, refresh=True)
            try:
                self.assertTrue(started.wait(2))
                item = pool.submit(providers._builtin_agy).result(timeout=2)
                self.assertEqual([row['id'] for row in item['models']], [row['id'] for row in first])
            finally:
                release.set()
            self.assertEqual(pending.result()[0]['id'], 'gemini-4-neon-high')

    def test_cannot_save_or_replace(self):
        with self.assertRaises(ValueError):
            providers.save_provider(providers.get_provider('agy_cli'))
        with self.assertRaises(ValueError):
            providers.save_provider({'id': 'other', 'protocol': 'cli_agy', 'base_url': 'https://x.invalid'})
        with self.assertRaises(ValueError):
            providers.normalize({'id': 'other', 'protocol': 'cli_agy', 'base_url': 'https://x.invalid'})

    def test_budget_and_key_paths_do_not_crash(self):
        import request_budget
        item = providers.get_provider('agy_cli')
        policy = providers.context_policy(item, 'gemini-3.8-flash-low')
        # The CLI sizes its own context; MW only labels its long-context assumption.
        self.assertEqual(policy['window_source'], 'assumed')
        self.assertEqual(providers.context_window_for(item, 'gemini-3.8-flash-low'), 0)
        metrics = request_budget.check({'model': 'gemini-3.8-flash-low', 'messages': []}, item, 32000)
        self.assertIn('request_chars', metrics)
        with self.assertRaises(providers.MicuError):
            providers.get_key('agy_cli')
        import transport
        with self.assertRaises(providers.MicuError):
            transport._request(item, '/v1/models')

    def test_model_probe_lists_models_without_conversation(self):
        import model_probe
        with mock.patch('store._selection', return_value=None):
            ok = model_probe.probe({'data_dir': str(self.registry), 'provider': 'agy_cli', 'model': 'gemini-3.8-flash-low'})
            missing = model_probe.probe({'data_dir': str(self.registry), 'provider': 'agy_cli', 'model': 'nope'})
        self.assertTrue(ok['ok'])
        self.assertFalse(missing['ok'])
        self.assertTrue(all(argv == ['models'] for argv in self.argv()))


class WorkerRouteTests(AgyTestBase):
    def test_worker_routes_cli_source(self):
        import worker
        os.environ['FAKE_AGY_FIXTURE'] = str(FIXTURES / 'r1.jsonl')
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = worker.run(worker.checked_request(self.request()), session_factory=lambda *a, **k: self.fail('native session used'))
        self.assertEqual(code, 0)
        events = [json.loads(line) for line in buffer.getvalue().splitlines()]
        self.assertEqual(events[-1]['type'], 'result')
        self.assertFalse(any(e['type'] == 'native_state' for e in events))

    def test_worker_keeps_native_path_for_api_sources(self):
        import worker
        self.assertIsNone(worker.cli_source({'provider': 'some_api'}))


if __name__ == '__main__':
    unittest.main()
