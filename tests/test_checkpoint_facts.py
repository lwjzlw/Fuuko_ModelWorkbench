"""Synthetic key-fact checkpoint tests: no database, model, network or real tools."""
import copy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from context_checkpoint import build_checkpoint
from context_state import USER_NOTE_PREFIX

PROTOCOLS = ('chat_completions', 'anthropic', 'responses')
MID = 'a' * 32
H1, H2, H3 = '1' * 64, '2' * 64, 'abcdef0123456789' * 4


def build_trace(protocol, calls, *, note=None, message_id=MID):
    """calls: list of (name, arguments_dict, payload_without_evidence or full payload)."""
    trace = []
    for index, (name, arguments, payload) in enumerate(calls):
        identity = 'k' + str(index)
        payload = copy.deepcopy(payload)
        if payload.pop('_no_evidence', False) is False:
            payload['evidence'] = {'message_id': message_id, 'call_id': identity}
        text = json.dumps(payload, ensure_ascii=False)
        args = json.dumps(arguments, ensure_ascii=False)
        if protocol == 'chat_completions':
            trace += [{'role': 'assistant', 'content': None, 'tool_calls': [
                {'id': identity, 'type': 'function', 'function': {'name': name, 'arguments': args}}]},
                {'role': 'tool', 'tool_call_id': identity, 'content': text}]
        elif protocol == 'anthropic':
            trace += [{'role': 'assistant', 'content': [{'type': 'tool_use', 'id': identity, 'name': name, 'input': arguments}]},
                      {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': identity, 'content': text,
                                                    'is_error': not payload.get('ok')}]}]
        else:
            trace += [{'type': 'function_call', 'id': 'fc' + str(index), 'call_id': identity, 'name': name, 'arguments': args},
                      {'type': 'function_call_output', 'call_id': identity, 'output': text}]
    if note is not None:
        if protocol == 'chat_completions': trace.append({'role': 'user', 'content': note})
        elif protocol == 'anthropic':
            trace[-1]['content'].append({'type': 'text', 'text': note})
        else: trace.append({'role': 'user', 'content': [{'type': 'input_text', 'text': note}]})
    return trace


def command(exit_code=0, ok=None, **extra):
    result = {'exit_code': exit_code, 'timed_out': False, 'stdout': 'x' * 3000, 'stderr': '', 'truncated': False}
    result.update(extra)
    return {'ok': (exit_code == 0) if ok is None else ok, 'result': result}


def read(path='D:\\p\\a.py', digest=H1, offset=0, truncated=False, next_offset=None):
    return {'ok': True, 'result': {'path': path, 'content': 'c' * 4000, 'offset': offset, 'bytes_read': 4000,
                                   'truncated': truncated, 'next_offset': next_offset, 'file_size': 9000,
                                   'file_sha256': digest, 'replacement_characters': 0}}


def write(path='D:\\p\\a.py', digest=H2, previous=H1):
    return {'ok': True, 'result': {'path': path, 'bytes_written': 10, 'sha256': digest,
                                   'previous_sha256': previous, 'backup': None}}


def material(result, initial=0):
    message = result[initial]
    text = message['content'] if isinstance(message['content'], str) else message['content'][0]['text']
    return json.loads(text)


def facts_of(data):
    return data['key_facts']['groups']


class CheckpointFactsTests(unittest.TestCase):
    def test_three_protocols_command_and_file_facts_survive_excerpt_scaling(self):
        calls = [('run_command', {'script': 'echo hi'}, command(0, running=False,
                  output_capture={'complete': True, 'streams': {}}))]
        calls += [('read_file', {'path': 'f' + str(i)}, read(path='D:\\p\\f' + str(i) + '.py', digest=H1))
                  for i in range(40)]
        calls.append(('write_file', {'path': 'w', 'content': 'y' * 2000}, write()))
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol):
                trace = build_trace(protocol, calls)
                before = copy.deepcopy(trace)
                result = build_checkpoint([], trace, protocol, max_chars=18000)
                self.assertEqual(trace, before)
                self.assertLessEqual(len(json.dumps(result[0], ensure_ascii=False)), 18000)
                data = material(result)
                groups = facts_of(data)
                self.assertEqual(data['key_facts']['total_calls'], 42)
                self.assertEqual(groups[0]['tool'], 'run_command')
                self.assertEqual(groups[0]['facts'], {'ok': True, 'exit_code': 0, 'running': False,
                                                      'timed_out': False, 'output_capture_complete': True})
                self.assertEqual(groups[1]['facts']['sha256'], H2)
                self.assertEqual(groups[1]['facts']['previous_sha256'], H1)
                hashes = {g['facts'].get('file_sha256') for g in groups if g['tool'] == 'read_file'}
                self.assertEqual(hashes, {H1})
                wire = json.dumps(data, ensure_ascii=False)
                for word in ('"accepted"', '"verified"', '"business_ok"'):
                    self.assertNotIn(word, wire)
                self.assertEqual(data['omitted']['key_fact_groups'], data['key_facts']['total_groups'] - data['key_facts']['shown_groups'])

    def test_command_states_failure_running_unknown_and_types(self):
        calls = [
            ('run_command', {'script': 'a'}, command(1)),
            ('run_command', {'script': 'b'}, {'ok': True, 'result': {'session_id': 'abc123def456', 'running': True}}),
            ('command_session', {'session_id': 'abc123def456'}, {'ok': False, 'result': {
                'session_id': 'abc123def456', 'running': False, 'exit_code': -1, 'timed_out': True, 'cancelled': True}}),
            ('run_command', {'script': 'c'}, {'ok': True, 'result': {'stdout': 'no status fields'}}),
            ('run_command', {'script': 'd'}, {'ok': True, 'result': {'exit_code': True, 'running': 'false',
                                                                     'timed_out': 0, 'output_capture': {'complete': 1}}}),
            ('run_command', {'script': 'e'}, {'ok': True, 'evidence_saved': True, 'result': {'exit_code': 0}}),
            ('run_command', {'script': 'f'}, {'ok': True, 'evidence_saved': 'yes', 'result': {'exit_code': 0, 'result': {'exit_code': 5}}}),
        ]
        data = material(build_checkpoint([], build_trace('chat_completions', calls), 'chat_completions'))
        by_call = {g['latest_evidence']['call_id']: g for g in facts_of(data)}
        self.assertEqual(by_call['k0']['facts'], {'ok': False, 'exit_code': 1, 'timed_out': False})
        self.assertEqual(by_call['k1']['facts'], {'ok': True, 'running': True, 'session_id': 'abc123def456'})
        self.assertNotIn('missing', by_call['k1'])
        self.assertEqual(by_call['k2']['facts']['exit_code'], -1)
        self.assertTrue(by_call['k2']['facts']['cancelled'])
        self.assertEqual(by_call['k3']['missing'], ['exit_code'])  # unknown, not dropped
        self.assertEqual(by_call['k4']['facts'], {'ok': True})
        self.assertEqual(by_call['k4']['missing'], ['exit_code'])
        self.assertTrue(by_call['k5']['facts']['evidence_saved'])
        self.assertNotIn('evidence_saved', by_call['k6']['facts'])
        self.assertEqual(by_call['k6']['facts']['exit_code'], 0)  # nested result not trusted

    def test_failed_save_without_evidence_keeps_existing_stop_path(self):
        failed = {'ok': False, 'evidence_saved': False, '_no_evidence': True,
                  'error': {'code': 'evidence_save', 'message': 'x'}, 'result': {'exit_code': 0}}
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol), self.assertRaises(ValueError):
                build_checkpoint([], build_trace(protocol, [('run_command', {'script': 'a'}, failed)]), protocol)
        saved_error = {'ok': False, 'evidence_saved': False, 'error': {'code': 'evidence_save', 'message': 'x'}}
        data = material(build_checkpoint([], build_trace('responses', [('write_file', {}, saved_error)]), 'responses'))
        group = facts_of(data)[0]
        self.assertEqual(group['facts'], {'ok': False, 'evidence_saved': False, 'error_code': 'evidence_save'})
        self.assertEqual(group['missing'], ['path', 'sha256'])

    def test_unknown_or_wrapped_tools_are_not_trusted(self):
        wrapped = {'ok': True, 'result': {'tool': 'git_status', 'exit_code': 0, 'result': {'file_sha256': H1}}}
        calls = [('toolbox_call', {'tool': 'x', 'arguments': {}}, wrapped),
                 ('plugin_call', {}, {'ok': True, 'result': {'exit_code': 0, 'path': 'p', 'file_sha256': H1}}),
                 ('generic_tool', {}, {'ok': True, 'result': {'exit_code': 0}})]
        data = material(build_checkpoint([], build_trace('anthropic', calls), 'anthropic'))
        self.assertNotIn('key_facts', data)
        self.assertEqual(data['omitted']['key_fact_groups'], 0)

    def test_invalid_hash_types_and_paths_stay_unknown(self):
        calls = [('read_file', {}, read(digest=H1[:40])), ('read_file', {}, read(digest=H3.upper())),
                 ('read_file', {}, read(path='D:\\' + 'x' * 2000)),
                 ('read_file', {}, read(path='D:\\p\\api_key=' + 'Z' * 20 + '.txt')),
                 ('read_file', {}, {'ok': True, 'result': {'path': 'D:\\a', 'file_sha256': H1, 'offset': True,
                                                           'truncated': 'no'}})]
        data = material(build_checkpoint([], build_trace('chat_completions', calls), 'chat_completions'))
        by_call = {g['latest_evidence']['call_id']: g for g in facts_of(data)}
        for key in ('k0', 'k1'):
            self.assertNotIn('file_sha256', by_call[key]['facts']); self.assertIn('file_sha256', by_call[key]['missing'])
            self.assertIsNone(by_call[key].get('merge_key'))
        self.assertIn('path', by_call['k2']['missing'])
        self.assertIn('path', by_call['k3']['missing'])
        self.assertNotIn('Z' * 20, json.dumps(data, ensure_ascii=False))
        self.assertEqual(sorted(by_call['k4']['missing']), ['offset', 'truncated'])
        # Incomplete observations are never merged even when visible values agree.
        self.assertEqual(len(facts_of(data)), 5)

    def test_versions_offsets_encodings_and_outcomes_are_not_merged(self):
        path = 'D:\\p\\"quoted"\\ü\\a.py'
        calls = [('read_file', {'path': path}, read(path=path, digest=H1)),
                 ('read_file', {'path': path}, read(path=path, digest=H3)),
                 ('read_file', {'path': path}, read(path=path, digest=H1, offset=4000)),
                 ('read_file', {'path': path, 'encoding': 'gbk'}, read(path=path, digest=H1)),
                 ('read_file', {'path': path}, read(path=path, digest=H1, truncated=True, next_offset=4000)),
                 ('read_file', {'path': path}, {'ok': False, 'error': {'code': 'io', 'message': 'x'}}),
                 ('read_file', {'path': path}, read(path=path.upper(), digest=H1)),
                 ('read_file', {'path': 'D:\\p\\api_key=' + 'A' * 20}, read(path='D:\\p\\api_key=' + 'A' * 20, digest=H1)),
                 ('read_file', {'path': 'D:\\p\\api_key=' + 'B' * 20}, read(path='D:\\p\\api_key=' + 'B' * 20, digest=H1)),
                 ('read_file', {'path': path}, read(path=path, digest=H1))]
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol):
                data = material(build_checkpoint([], build_trace(protocol, calls), protocol))
                groups = facts_of(data)
                self.assertEqual(len(groups), 9)
                merged = [g for g in groups if g['count'] == 2]
                self.assertEqual(len(merged), 1)
                self.assertEqual(merged[0]['latest_evidence']['call_id'], 'k9')
                self.assertEqual(merged[0]['facts']['path'], path)
                self.assertEqual(merged[0]['facts']['file_sha256'], H1)

    def test_read_request_semantics_gate_merging(self):
        path = 'D:\\p\\m.py'
        same = read(path=path, digest=H1)
        calls = [('read_file', {'path': path}, same),
                 ('read_file', {'path': path, 'encoding': 'utf-8-sig', 'offset': 0}, same),   # explicit defaults
                 ('read_file', {'path': path, 'max_bytes': 4000}, same),
                 ('read_file', {'path': path, 'max_bytes': True}, same),
                 ('read_file', {'path': path, 'encoding': 5}, same),
                 ('read_file', {'path': path, 'unknown': 1}, same),
                 ('read_file', {'path': path}, {'ok': True, 'result': {**same['result'], 'bytes_read': 3999}}),
                 ('read_file', {'path': path}, {'ok': True, 'result': {k: v for k, v in same['result'].items()
                                                                      if k != 'next_offset'}})]
        data = material(build_checkpoint([], build_trace('chat_completions', calls), 'chat_completions'))
        by_call = {g['latest_evidence']['call_id']: g for g in facts_of(data)}
        self.assertEqual(by_call['k1']['count'], 2)            # omitted == explicit native defaults
        self.assertEqual(by_call['k1']['facts']['encoding'], 'utf-8-sig')
        for key in ('k2', 'k3', 'k4', 'k5', 'k6', 'k7'):
            self.assertEqual(by_call[key]['count'], 1, key)
        for key in ('k3', 'k4', 'k5'):
            self.assertNotIn('encoding', by_call[key]['facts'])  # unknown request is not a default

    def test_redacted_command_arguments_are_never_merged(self):
        secret = 'password=' + 'Q' * 20
        calls = [('run_command', {'script': 'echo ' + secret}, command(0)),
                 ('run_command', {'script': 'echo ' + secret}, command(0)),
                 ('run_command', {'script': 'echo same'}, command(0)),
                 ('run_command', {'script': 'echo same'}, command(0)),
                 ('run_command', {'script': 'echo other'}, command(0))]
        data = material(build_checkpoint([], build_trace('responses', calls), 'responses'))
        counts = sorted(g['count'] for g in facts_of(data))
        self.assertEqual(counts, [1, 1, 1, 2])
        self.assertNotIn('Q' * 20, json.dumps(data, ensure_ascii=False))

    def test_repeated_same_version_cost_is_bounded(self):
        calls = [('run_command', {'script': 'pytest'}, command(0))]
        calls += [('read_file', {'path': 'a'}, read(path='D:\\p\\a.py', digest=H1)) for _ in range(28)]
        calls += [('read_file', {'path': 'b'}, read(path='D:\\p\\b.py', digest=H3)) for _ in range(29)]
        data = material(build_checkpoint([], build_trace('chat_completions', calls), 'chat_completions'))
        facts = data['key_facts']
        self.assertEqual((facts['total_calls'], facts['total_groups'], facts['shown_groups']), (58, 3, 3))
        self.assertEqual(sorted(g['count'] for g in facts['groups']), [1, 28, 29])
        self.assertLess(len(json.dumps(facts['groups'], ensure_ascii=False)), 1500)

    def test_small_budget_inlines_whole_groups_and_reports_omission(self):
        calls = [('read_file', {}, read(path='D:\\p\\r' + str(i) + '.py', digest=H1)) for i in range(30)]
        calls.append(('run_command', {'script': 'x'}, command(2)))
        trace = build_trace('chat_completions', calls)
        sizes = []
        for budget in (6000, 9000, 12000, 18000):
            with self.subTest(budget=budget):
                result = build_checkpoint([], trace, 'chat_completions', task_state='STATE_KEEP', max_chars=budget)
                self.assertLessEqual(len(json.dumps(result[0], ensure_ascii=False)), budget)
                data = material(result)
                self.assertEqual(data['task_state_reference'], 'STATE_KEEP')
                if 'key_facts' in data:
                    facts = data['key_facts']
                    self.assertEqual(len(facts['groups']), facts['shown_groups'])
                    self.assertEqual(data['omitted']['key_fact_groups'], facts['total_groups'] - facts['shown_groups'])
                    if facts['groups']:
                        self.assertEqual(facts['groups'][0]['facts']['exit_code'], 2)
                    for group in facts['groups']:
                        digest = group['facts'].get('file_sha256')
                        self.assertTrue(digest is None or len(digest) == 64)
                    sizes.append(facts['shown_groups'])
                else:
                    self.assertEqual(data['omitted']['key_fact_groups'], 31)
        # References keep priority over facts; facts still appear at every budget here.
        self.assertTrue(all(count > 0 for count in sizes))

    def test_index_degradation_keeps_facts_bounded_and_indexes(self):
        calls = [('run_command', {'script': 's' * 900}, command(0, ok=True))]
        calls += [('read_file', {'path': 'p' * 400}, read(path='D:\\p\\i' + str(i) + '.py', digest=H1)) for i in range(150)]
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol):
                result = build_checkpoint([], build_trace(protocol, calls), protocol, max_chars=18000)
                self.assertLessEqual(len(json.dumps(result[0], ensure_ascii=False)), 18000)
                data = material(result)
                self.assertIn('receipt_indexes', data)
                self.assertEqual(data['receipt_indexes'][0]['tool_count'], 151)
                facts = data['key_facts']
                self.assertEqual(facts['groups'][0]['tool'], 'run_command')
                self.assertLess(facts['shown_groups'], facts['total_groups'])

    def test_task_state_user_notes_initial_and_trace_unchanged(self):
        note = USER_NOTE_PREFIX + ' 只改候选文件\n  原文保留 '
        initial = [{'role': 'user', 'content': 'ORIGINAL_TASK'}]
        state = 'STATE_' + 'z' * 30000
        calls = [('run_command', {'script': 'x'}, command(0)), ('read_file', {}, read())]
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol):
                trace = build_trace(protocol, calls, note=note)
                trace_before, initial_before = copy.deepcopy(trace), copy.deepcopy(initial)
                result = build_checkpoint(initial, trace, protocol, task_state=state, max_chars=18000)
                self.assertEqual(trace, trace_before); self.assertEqual(initial, initial_before)
                self.assertEqual(result[0], initial[0])
                last = result[-1]
                text = last['content'] if isinstance(last['content'], str) else last['content'][0]['text']
                self.assertEqual(text, note)
                data = material(result, 1)
                self.assertTrue(data['task_state_reference'].startswith('STATE_'))
                self.assertGreater(len(data['task_state_reference']), 10000)
                self.assertLessEqual(len(json.dumps(result[1], ensure_ascii=False)), 18000)

    def test_recent_short_readbacks_remain_complete_with_older_command_facts(self):
        # A returned command status must not consume the space needed to keep
        # the verification text the model has just explicitly read back.
        calls = [('run_command', {'script': 'python check_' + str(i) + '.py'},
                  {'ok': True, 'result': {'exit_code': 0, 'running': False, 'timed_out': False,
                   'output_capture': {'complete': True}, 'stdout': 'OLD_OUTPUT_' + 'x' * 6000}})
                 for i in range(6)]
        wanted = {}
        for i in (6, 7):
            arguments = {'message_id': 'b' * 32, 'call_id': 'prior_verification_' + str(i),
                         'offset': 12000, 'limit': 900, 'expected_sha256': 'f' * 64}
            result = {'message_id': 'b' * 32, 'call_id': 'prior_verification_' + str(i),
                      'source_sha256': 'f' * 64, 'offset': 12000, 'end_offset': 12900,
                      'total_chars': 12900, 'next_offset': None,
                      'content': 'a' * 350 + 'LATEST_REQUIRED_READBACK_' + str(i) + 'b' * 350}
            calls.append(('history_evidence', arguments, {'ok': True, 'result': result}))
            wanted['k' + str(i)] = (json.dumps(arguments, ensure_ascii=False),
                                    json.dumps(result, ensure_ascii=False))
        state = 'CURRENT_STATE_REFERENCE_' + 'z' * 402
        for protocol in PROTOCOLS:
            for budget in (6000, 7000, 8000, 9000):
                with self.subTest(protocol=protocol, budget=budget):
                    data = material(build_checkpoint([], build_trace(protocol, calls), protocol,
                                                     task_state=state, max_chars=budget))
                    receipts = {row['call_id']: row for row in data['receipts']}
                    required = ('k7',) if budget == 6000 else ('k6', 'k7')
                    for call_id in required:
                        self.assertIn(call_id, receipts)
                        self.assertEqual(receipts[call_id]['arguments_excerpt'], wanted[call_id][0])
                        self.assertEqual(receipts[call_id]['result_excerpt'], wanted[call_id][1])
                        self.assertEqual(receipts[call_id]['omitted_argument_chars'], 0)
                        self.assertEqual(receipts[call_id]['omitted_result_chars'], 0)

    def test_failed_native_read_encoding_cannot_bypass_checkpoint_redaction(self):
        import tempfile
        from native_tools import NativeTools, ToolError
        from store import Store
        calls = []
        tokens = ['sk-' + 'A' * 24, 'ghp_' + 'a' * 24]
        with tempfile.TemporaryDirectory(prefix='checkpoint-encoding-redaction-') as folder:
            root = Path(folder)
            project = root / 'project'
            project.mkdir()
            (project / 'source.txt').write_text('synthetic content', encoding='utf-8')
            registered = Store(root / 'data').add_project('Synthetic encoding redaction', project)
            tools = NativeTools({'mode': 'full', 'workspace': str(project),
                                 'data_dir': str(root / 'data'), 'run_id': 'c' * 32,
                                 'project_id': registered['id'],
                                 'provider': 'fixture', 'model': 'model', 'messages': []})
            try:
                for token in tokens:
                    arguments = {'path': 'source.txt', 'encoding': token}
                    with self.assertRaises(ToolError) as caught:
                        tools.call('read_file', arguments)
                    self.assertEqual(caught.exception.code, 'io')
                    calls.append(('read_file', arguments, {'ok': False, 'error': {
                        'code': caught.exception.code, 'message': caught.exception.message}}))
            finally:
                tools.close()
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol):
                trace = build_trace(protocol, calls)
                original = copy.deepcopy(trace)
                wire = build_checkpoint([], trace, protocol)
                rendered = json.dumps(wire, ensure_ascii=False)
                for token in tokens:
                    self.assertNotIn(token, rendered)
                self.assertEqual(trace, original)
                for group in material(wire)['key_facts']['groups']:
                    self.assertIs(group['facts']['ok'], False)
                    self.assertNotIn('encoding', group['facts'])

    def test_secret_shaped_error_code_is_not_copied_into_facts(self):
        token = 'ghp_' + 'a' * 24
        calls = [('run_command', {'script': 'synthetic'},
                  {'ok': False, 'error': {'code': token, 'message': 'Synthetic error'}})]
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol):
                wire = build_checkpoint([], build_trace(protocol, calls), protocol)
                self.assertNotIn(token, json.dumps(wire, ensure_ascii=False))
                for group in material(wire)['key_facts']['groups']:
                    self.assertIs(group['facts']['ok'], False)
                    self.assertNotIn('error_code', group['facts'])


if __name__ == '__main__':
    unittest.main()
