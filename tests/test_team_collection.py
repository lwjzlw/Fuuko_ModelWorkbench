"""Offline automatic member delivery against the real public Store schema."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401
from store import Store
from team_collection import collect_member_delivery, successful_tool_receipt


def receipt(name, identity, result=None, arguments=None, **extra):
    return {'name': name, 'call_id': identity, 'arguments': arguments or {},
            'result': result if result is not None else {'ok': True, 'result': {}},
            'status': 'complete', **extra}


def command(identity, code=0, **fields):
    return receipt('run_command', identity, {'ok': True, 'result': {'exit_code': code, **fields}})


class CollectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'workspace'
        self.root.mkdir()
        self.store = Store(self.root.parent / 'data')
        self.project = self.store.add_project('fixture', self.root)
        self.chat = self.store.create_chat(self.project['id'], 'fixture', 'model', origin='delegation')
        self.message = self.store.add_message(self.chat['id'], 'assistant', '当前回复', 'fixture', 'model')
        self.handle = {'run_id': 'run', 'chat_id': self.chat['id'], 'message_id': self.message['id']}

    def collect(self, rows=(), **task):
        self.store.save_tools(self.message['id'], list(rows))
        return collect_member_delivery(self.store, self.handle, task, self.root)

    @staticmethod
    def ids(candidate):
        return [r['call_id'] for r in candidate['evidence']]

    def test_only_current_member_message_can_supply_public_facts(self):
        other = self.store.add_message(self.chat['id'], 'assistant', 'older', 'fixture', 'model')
        self.store.save_tools(other['id'], [command('unrelated')])
        self.store.update_message(self.message['id'], status='pending')
        self.store.save_process_segment(self.message['id'], 1, 1, 'private-reasoning', kind='thought')
        self.store.update_message(self.message['id'], status='complete')
        data = self.collect()
        self.assertEqual(data, {'summary': '当前回复', 'artifacts': [], 'evidence': []})
        self.assertIsNone(self.collect(attempts=[{'handle': {**self.handle, 'message_id': other['id']}}]))
        self.assertIsNone(collect_member_delivery(self.store, self.handle, {}, self.root.parent))
        self.assertIsNone(collect_member_delivery(self.store, {**self.handle, 'chat_id': 'foreign'}, {}, self.root))
        for status in ('pending', 'error', 'cancelled'):
            self.store.update_message(self.message['id'], status=status)
            self.assertIsNone(self.collect([command('do-not-publish')]))

    def test_empty_result_does_not_invent_a_report(self):
        # Current Store rejects blank final responses. Model a legacy row.
        with self.store._connection() as db:
            db.execute("UPDATE messages SET content='' WHERE id=?", (self.message['id'],))
        self.assertIsNone(self.collect(required_artifacts=['file.txt']))
        self.assertIsNone(self.collect([command('failed', 1)]))
        self.assertEqual(self.ids(self.collect([command('checked')])), ['checked'])

    def test_large_text_is_redacted_and_receipts_are_references_only(self):
        text = '开头 Bearer do-not-copy\n' + ('示例' * 60000) + '\npassword=do-not-copy\n末尾'
        self.store.update_message(self.message['id'], content=text)
        data = self.collect([command('proof', stdout='do-not-copy')])
        self.assertLessEqual(len(data['summary']), 4000)
        self.assertIn('开头', data['summary'])
        self.assertIn('末尾', data['summary'])
        self.assertNotIn('do-not-copy', json.dumps(data))
        self.assertEqual(data['evidence'], [{'message_id': self.message['id'], 'call_id': 'proof'}])

    def test_native_writes_require_matching_fingerprint_and_no_workspace_scan(self):
        target = self.root / 'deliver.txt'
        target.write_bytes(b'v2')
        sha = hashlib.sha256(b'v2').hexdigest()
        def write(identity, version):
            return receipt('edit_file', identity, {'ok': True, 'result': {'path': str(target), 'sha256': version}})
        rows = [write('first', '1'*64), write('second', sha), command('tests')]
        with patch.object(Path, 'rglob', side_effect=AssertionError('no workspace scan')):
            data = self.collect(rows, write_scope=['deliver.txt'])
        self.assertEqual(data['artifacts'], [{'path': 'deliver.txt'}])
        self.assertEqual(self.ids(data), ['tests', 'second', 'first'])
        target.write_text('changed by another task')
        self.assertEqual(self.collect(rows)['artifacts'], [])

    def test_required_files_are_kept_for_host_validation_even_when_missing(self):
        data = self.collect([], required_artifacts=['out/needed.txt'], write_scope=[])
        self.assertEqual(data['artifacts'], [{'path': 'out/needed.txt'}])
        self.assertIsNone(self.collect([], required_artifacts=['../elsewhere.txt']))
        self.assertIsNone(self.collect([], required_artifacts=['credentials/auth.json']))

    def test_cli_receipts_and_project_scope_keep_actual_writes_only(self):
        names = ['out/说明.md', 'out/kimi.txt', 'out/agy.js', 'out/qoder.py', 'out/dsh.txt',
                 'out/codex.txt', 'out/deleted.txt', 'other.txt', 'out/not-written.txt', 'out/.env',
                 'out/temp/ignored.txt', 'out/.private/ignored.txt', 'out/backup.bak']
        for name in names:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'file')
        def cli(name, index, key):
            return receipt(name, str(index), arguments={'input': {key: str(self.root / names[index])}})
        changes = [{'path': names[5], 'kind': {'type': 'update'}}, {'path': names[6], 'kind': 'delete'}]
        rows = [cli('cc·Write', 0, 'file_path'), cli('kimi·StrReplaceFile', 1, 'path'),
                cli('agy·multi_replace_file_content', 2, 'TargetFile'), cli('qoder·Edit', 3, 'file_path'),
                receipt('write', 'dsh', {'ok': True, 'source': 'dsh', 'text': 'done'},
                        {'source': 'dsh', 'input': {'path': names[4]}}),
                receipt('codex_fileChange', 'codex', {'type': 'fileChange', 'status': 'completed', 'changes': changes}),
                cli('cc·Write', 7, 'file_path'), cli('cc·Read', 8, 'file_path'),
                *[cli('cc·Edit', n, 'file_path') for n in range(9, len(names))]]
        self.assertEqual([x['path'] for x in self.collect(rows, write_scope=['out'])['artifacts']], names[:6])
        self.assertFalse(self.collect(rows, write_scope=[])['artifacts'])
        self.assertEqual(self.collect(rows, write_scope=[str(self.root / names[0])])['artifacts'], [{'path': names[0]}])

    def test_bad_duplicate_private_unfinished_and_planning_calls_are_skipped(self):
        rows = [command('ok'), command('failed', 7), command('timed', timed_out=True), command('duplicate'),
                command('duplicate'), command('bad-code', False), command('pending', running=True),
                receipt('run_command', 'bad-shape', {'ok': True, 'result': 'no code'}),
                receipt('cli_plan', 'plan'), receipt('cc·Agent', 'subagent'),
                receipt('cc·Bash', 'nested', agent_id='child'), receipt('read_file', 'unsettled', status='running'),
                receipt('toolbox_call', 'team', {'ok': True, 'result': {'tool': 'project_team', 'result': {}}}),
                receipt('read_file', 'truncated', {'ok': True, 'truncated': True}),
                receipt('read_file', 'malformed', 'not-json'),
                receipt('kimi·Shell', 'nested-failed', {'ok': True, 'result': {'output': {'exitCode': 2}}})]
        self.assertEqual(self.ids(self.collect(rows)), ['ok'])

    def test_priority_is_bounded_without_dropping_history(self):
        rows = [command('tests')] + [receipt('read_file', f'read-{i}') for i in range(15)]
        data = self.collect(rows)
        self.assertEqual(self.ids(data), ['tests', *[f'read-{i}' for i in range(14, 7, -1)]])
        self.assertIn('16 条候选', data['summary'])
        with self.store._connection() as db:
            payload = db.execute('SELECT payload FROM message_tools WHERE message_id=?', (self.message['id'],)).fetchone()[0]
        self.assertEqual(len(json.loads(payload)), 16)

    def test_missing_or_failed_archive_does_not_discard_valid_receipts(self):
        def archived(identity, passed):
            bound = self.store.save_command_output(self.chat['id'], 'fixture', 'model', self.message['id'],
                                                   identity, {'ok': passed, 'result': {'matches': []}})
            return receipt('search_files', identity, {'ok': True, 'truncated': True, 'full_result_evidence': bound})
        broken = archived('broken', True)
        broken['result']['full_result_evidence']['sha256'] = 'a' * 64
        data = self.collect([archived('failed', False), broken, archived('complete', True), command('verified')])
        self.assertEqual(self.ids(data), ['verified', 'complete'])

    def test_codex_native_items_require_explicit_success(self):
        payload = {'type': 'commandExecution', 'status': 'completed', 'exitCode': 0}
        check = lambda p: successful_tool_receipt('codex_commandExecution', p, None)
        self.assertTrue(check(payload))
        for fields in ({'exitCode': None}, {'exitCode': False}, {'exitCode': 2}, {'status': 'inProgress'},
                       {'ok': False}, {'truncated': True}, {'output_archived': False}, {'error': 'bad'}):
            self.assertFalse(check({**payload, **fields}), fields)
        self.assertFalse(check({'type': 'commandExecution', 'status': 'completed'}))
        self.assertEqual(self.ids(self.collect([receipt('codex_commandExecution','cmd',payload)])), ['cmd'])

    def host(self):
        from types import SimpleNamespace
        from team_runtime import TeamRuntimeMixin
        runtime = TeamRuntimeMixin()
        runtime.store, runtime.runs = self.store, {}
        runtime.teams = SimpleNamespace(get=lambda _: {'chat_id': self.chat['id'], 'tasks': []})
        return runtime

    def test_codex_and_wrapped_receipts_survive_the_host_second_check(self):
        runtime = self.host()
        rows = [
            receipt('codex_commandExecution', 'codex', {
                'type': 'commandExecution', 'status': 'completed', 'exitCode': 0, 'aggregatedOutput': 'checked'}),
            receipt('cc·Bash', 'cc', {'ok': True, 'result': {'source': 'claude', 'output': 'ok'}}),
            receipt('toolbox_call', 'doc', {'ok': True, 'result': {'tool': 'document_read', 'result': {'pages': 3}}}),
            receipt('codex_commandExecution', 'missing', {'type': 'commandExecution', 'status': 'completed'}),
            command('native', stdout='ok')]
        refs = self.collect(rows)['evidence']
        verified = runtime._team_evidence({'team_id': 'test'}, refs, {})
        self.assertEqual({r['call_id'] for r in verified if r['successful']}, {'codex', 'native', 'cc', 'doc'})
        self.assertTrue(all(len(r['receipt_sha256']) == 64 for r in verified))

    def test_coordination_cannot_supply_either_manual_or_automatic_evidence(self):
        runtime = self.host()
        team_call = 'mw tool call project_team --input args.json --json'
        excluded = [
            receipt('cli_plan', 'plan', {'ok': True}), receipt('cc·TodoWrite', 'todo'),
            receipt('kimi·SetTodoList', 'kimi-plan'), receipt('cc·Agent', 'agent'),
            receipt('qoder·Task', 'task'), receipt('subagent_fork', 'child'),
            receipt('read_file', 'agent-read', agent_id='child'),
            receipt('cc·Bash', 'nested', parent_call_id='agent'),
            receipt('cc·Bash', 'bridge', arguments={'input': {'command': team_call}}),
            receipt('agy·run_command', 'describe', arguments={'input': {'CommandLine':
                r'''& "D:\Tools\mw.cmd" tool describe project_team --json'''}}),
            receipt('pwsh', 'pipe', arguments={'input': {'cmd': 'Get-Content args.json | ' + team_call}}),
            receipt('codex_commandExecution', 'codex-bridge', {'type': 'commandExecution', 'status': 'completed',
                    'exitCode': 0, 'command': ['powershell.exe', '-Command', team_call]}),
            {**command('native-bridge'), 'arguments': {'script': 'python mw.py tool call project_team'}},
            receipt('toolbox_call', 'wrapped', {'ok': True, 'result': {'tool': 'project_team', 'result': {}}})]
        allowed = [
            receipt('cc·Bash', 'tests', arguments={'input': {'command': 'python -m unittest test_project_team'}}),
            receipt('kimi·Shell', 'inspect', arguments={'input': {'command': 'mw tool call document_read'}}),
            receipt('codex_commandExecution', 'search', {'type': 'commandExecution', 'status': 'completed',
                    'exitCode': 0, 'command': "rg 'mw tool call project_team' docs"}),
            command('output', stdout=team_call)]
        refs = self.collect([*excluded, *allowed])['evidence']
        self.assertEqual({r['call_id'] for r in refs}, {r['call_id'] for r in allowed})
        self.assertTrue(all(r['successful'] for r in runtime._team_evidence({'team_id': 'test'}, refs, {})))
        for row in excluded:
            with self.subTest(row['call_id']), self.assertRaisesRegex(ValueError, '协作'):
                runtime._team_evidence({'team_id': 'test'}, [
                    {'message_id': self.message['id'], 'call_id': row['call_id']}], {})

    def test_command_poll_keeps_the_launch_classification(self):
        runtime = self.host()
        def pair(identity, script):
            bound = self.store.save_command_output(self.chat['id'], 'fixture', 'model', self.message['id'],
                                                   identity, {'exit_code': 0, 'stdout': 'ok'})
            launch = command(identity, output_evidence=bound, running=False, session_id=identity)
            launch['arguments'] = {'script': script}
            return [launch, receipt('command_session', 'poll-' + identity, launch['result'], {'session_id': identity})]
        rows = [*pair('bridge', 'mw tool call project_team --input args.json'),
                *pair('tests', 'python -m unittest test_project_team')]
        refs = self.collect(rows)['evidence']
        self.assertEqual({r['call_id'] for r in refs}, {'tests', 'poll-tests'})
        self.assertTrue(all(r['successful'] for r in runtime._team_evidence({'team_id': 'test'}, refs, {})))
        with self.assertRaisesRegex(ValueError, '协作'):
            runtime._team_evidence({'team_id': 'test'}, [
                {'message_id': self.message['id'], 'call_id': 'poll-bridge'}], {})

    def test_paths_cannot_be_inferred_from_shell_text_or_user_prose(self):
        (self.root / 'looks-real.txt').write_text('unrelated')
        self.store.update_message(self.message['id'], content='I wrote looks-real.txt')
        data = self.collect([command('shell', stdout='wrote looks-real.txt'),
                             receipt('cc·Write', 'bad', arguments={'input': {'path': '../outside'}}),
                             receipt('cc·Write', 'net', arguments={'input': {'path': r'\\outside\share\secret'}})])
        self.assertEqual(data['artifacts'], [])

