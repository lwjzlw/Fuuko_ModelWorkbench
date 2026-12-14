"""F1 development copies: copy/merge logic, path mapping, and host wiring.

Synthetic folders in the system temp directory; no model or network IO.
"""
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
import dev_copy  # noqa: E402
from dev_copy import DevCopies, DevCopyError, map_path, summary  # noqa: E402


class DevCopyLogicTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='mwb-devcopy-')
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.project = root / 'project'
        (self.project / 'src').mkdir(parents=True)
        (self.project / 'work').mkdir()
        (self.project / 'src' / 'a.py').write_bytes(b'a = 1\r\n')
        (self.project / 'keep.txt').write_bytes('中文\n'.encode('utf-8-sig'))
        (self.project / 'gone.txt').write_text('old', encoding='utf-8')
        (self.project / 'work' / 'big.log').write_text('log', encoding='utf-8')
        (self.project / '.env').write_text('SECRET=fixture', encoding='utf-8')
        self.copies = DevCopies(root / 'data')

    def test_copy_excludes_work_and_credentials_and_keeps_bytes(self):
        record = self.copies.create(self.project, owner_run='r1', reason='test')
        copy = Path(record['copy'])
        self.assertFalse((copy / 'work').exists())
        self.assertFalse((copy / '.env').exists())
        self.assertEqual((copy / 'keep.txt').read_bytes(), (self.project / 'keep.txt').read_bytes())
        self.assertEqual((copy / 'src' / 'a.py').read_bytes(), b'a = 1\r\n')
        self.assertEqual(set(record['base']), {'src/a.py', 'keep.txt', 'gone.txt'})
        self.assertFalse(Path(record['copy']).is_relative_to(self.project))

    def test_merge_applies_add_modify_delete_and_saves_originals(self):
        record = self.copies.create(self.project, owner_run='r1', reason='test')
        copy = Path(record['copy'])
        (copy / 'src' / 'a.py').write_bytes(b'a = 2\r\n')
        (copy / 'new.txt').write_text('new', encoding='utf-8')
        (copy / 'gone.txt').unlink()
        merged = self.copies.merge(record['id'])
        self.assertEqual(merged['status'], 'merged')
        self.assertEqual((self.project / 'src' / 'a.py').read_bytes(), b'a = 2\r\n')
        self.assertEqual((self.project / 'new.txt').read_text(encoding='utf-8'), 'new')
        self.assertFalse((self.project / 'gone.txt').exists())
        before = Path(merged['merge']['before_dir'])
        self.assertEqual((before / 'src' / 'a.py').read_bytes(), b'a = 1\r\n')
        self.assertEqual((before / 'gone.txt').read_text(encoding='utf-8'), 'old')
        self.assertTrue(merged['copy_removed'])
        self.assertIn('3 个文件', summary(merged))
        with self.assertRaises(DevCopyError):
            self.copies.merge(record['id'])

    def test_conflicting_original_edit_is_kept_not_overwritten(self):
        record = self.copies.create(self.project, owner_run='r1', reason='test')
        copy = Path(record['copy'])
        (copy / 'src' / 'a.py').write_bytes(b'a = 2\r\n')
        (copy / 'keep.txt').write_text('copy edit', encoding='utf-8')
        (self.project / 'src' / 'a.py').write_bytes(b'a = 99  # human edit\r\n')   # someone else
        merged = self.copies.merge(record['id'])
        self.assertEqual(merged['status'], 'conflict')
        self.assertEqual((self.project / 'src' / 'a.py').read_bytes(), b'a = 99  # human edit\r\n')
        self.assertEqual((self.project / 'keep.txt').read_text(encoding='utf-8'), 'copy edit')
        self.assertEqual([item['path'] for item in merged['merge']['conflicts']], ['src/a.py'])
        self.assertTrue(copy.is_dir(), 'conflicting copy is unique evidence and must stay')
        self.assertIn('src/a.py', summary(merged))

    def test_three_full_delegations_disjoint_scopes_merge_without_count_cap(self):
        from delegation import DelegationService
        service=DelegationService(self.project.parent/'delegation-data')
        parent=dict(run_id='parent',chat_id='chat',project_id='project',message_id='message',
                    provider='fixture',model='exact',endpoint_fingerprint='fixture',
                    mode='full',depth=0,max_steps=40,current_step=1)
        records=[]
        def start(record,package):
            copy=self.copies.create(self.project,owner_run=record['child_run_id'],reason='delegation')
            path=record['request']['scope'][0]
            (Path(copy['copy'])/path).write_text(path,encoding='utf-8')
            records.append(copy)
            return dict(run_id=record['child_run_id'],chat_id='child-'+record['id'],message_id='msg-'+record['id'])
        # Reserve and execute simultaneously while every copy sees the base tree.
        barrier=threading.Barrier(3)
        def wait(handle,timeout=.2):
            barrier.wait(timeout=5)
            return dict(status='complete',text='fixture',revision_safe=True)
        def run(index):
            return service.run(parent,'call-'+str(index),dict(task='edit',mode='full',scope=['part-'+str(index)+'.txt'],max_steps=2),
                               start_child=start,wait_child=wait,cancel_child=lambda handle:None)
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=3) as pool:
            results=list(pool.map(run,range(3)))
        self.assertEqual([r['status'] for r in results],['returned']*3)
        for record in records:
            self.assertEqual(self.copies.merge(record['id'])['status'],'merged')
        for i in range(3):
            path='part-'+str(i)+'.txt'
            self.assertEqual((self.project/path).read_text(encoding='utf-8'),path)

    def test_identical_change_counts_as_already_applied(self):
        record = self.copies.create(self.project, owner_run='r1', reason='test')
        (Path(record['copy']) / 'keep.txt').write_text('same', encoding='utf-8')
        (self.project / 'keep.txt').write_text('same', encoding='utf-8')
        merged = self.copies.merge(record['id'])
        self.assertEqual(merged['status'], 'merged')
        self.assertEqual(merged['merge']['already'], ['keep.txt'])

    def test_unchanged_copy_is_clean_and_silent(self):
        record = self.copies.create(self.project, owner_run='r1', reason='test')
        merged = self.copies.merge(record['id'])
        self.assertEqual(merged['status'], 'clean')
        self.assertEqual(summary(merged), '')

    def test_abandon_keeps_copy(self):
        record = self.copies.create(self.project, owner_run='r1', reason='test')
        (Path(record['copy']) / 'keep.txt').write_text('x', encoding='utf-8')
        kept = self.copies.abandon(record['id'], '任务未正常完成')
        self.assertEqual(kept['status'], 'kept')
        self.assertTrue(Path(record['copy']).is_dir())
        self.assertNotEqual((self.project / 'keep.txt').read_text(encoding='utf-8-sig'), 'x')
        self.assertIn('未汇入', summary(kept))

    def test_narrowed_plan_moves_every_root_to_common_scope_folder(self):
        source = str(self.project)
        plan = {'source': source, 'origins': [source], 'shared_root': source, 'target': source, 'reason': 'x'}
        narrow = dev_copy.narrowed_plan(plan, ['src/a.py', str(self.project / 'src' / 'b.py')])
        expected = os.path.normcase(str(self.project / 'src'))
        self.assertEqual(narrow['narrowed'], 'src')
        for key in ('source', 'shared_root', 'target'):
            self.assertEqual(os.path.normcase(narrow[key]), expected)
        self.assertEqual([os.path.normcase(o) for o in narrow['origins']], [expected])

    def test_narrowed_plan_refuses_root_outside_and_excluded_scopes(self):
        source = str(self.project)
        plan = {'source': source, 'origins': [source], 'shared_root': source, 'target': source, 'reason': 'x'}
        for scope in (None, [], ['keep.txt'], ['src/a.py', 'keep.txt'], ['work/big.log'],
                      [str(self.project.parent / 'elsewhere' / 'f.txt')], ['.']):
            self.assertIsNone(dev_copy.narrowed_plan(plan, scope), scope)

    def test_size_limit_refuses_before_copying(self):
        small = DevCopies(self.copies.data, max_files=1)
        with self.assertRaises(DevCopyError):
            small.create(self.project, owner_run='r1', reason='test')
        self.assertEqual(small.list(), [])

    @unittest.skipUnless(os.name == 'nt', 'junctions are Windows-only')
    def test_junction_inside_project_refuses(self):
        import _winapi
        outside = self.project.parent / 'outside'
        outside.mkdir()
        _winapi.CreateJunction(str(outside), str(self.project / 'link'))
        with self.assertRaises(DevCopyError):
            self.copies.create(self.project, owner_run='r1', reason='test')

    def test_map_path_keeps_copy_view_and_explicit_original_exclusions(self):
        copy, origin = Path('C:/copies/x/project'), Path('D:/proj')
        mapped = lambda value: map_path(value, copy=copy, origins=[str(origin)], shared_root=str(origin))
        self.assertEqual(mapped(origin / 'src' / 'a.py'), copy / 'src' / 'a.py')
        self.assertEqual(mapped(origin), copy)
        self.assertEqual(mapped(copy / 'b.txt'), copy / 'b.txt')
        self.assertEqual(mapped(origin / 'work' / 'log.txt'), origin / 'work' / 'log.txt')
        self.assertEqual(mapped(copy / 'work' / 'log.txt'), copy / 'work' / 'log.txt')
        self.assertEqual(mapped(Path('D:/other/file.txt')), Path('D:/other/file.txt'))
        self.assertEqual(mapped(Path('D:/projX/file.txt')), Path('D:/projX/file.txt'))


class NativeToolsCopyTests(unittest.TestCase):
    def setUp(self):
        from native_tools import NativeTools
        from store import Store
        temporary = tempfile.TemporaryDirectory(prefix='mwb-devcopy-native-')
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.project = root / 'project'
        self.project.mkdir()
        (self.project / 'a.txt').write_text('base', encoding='utf-8')
        (self.project / 'AGENTS.md').write_text('PROJECT_RULE', encoding='utf-8')
        (root / 'AGENTS.md').write_text('ANCESTOR_RULE', encoding='utf-8')
        self.data = root / 'data'
        row = Store(self.data).add_project('fixture', str(self.project))
        self.record = DevCopies(self.data).create(self.project, owner_run='r1', reason='test')
        self.tools = NativeTools({'workspace': self.record['copy'], 'data_dir': str(self.data), 'run_id': 'devcopy-run',
                                  'project_id': row['id'], 'provider': 'fixture', 'model': 'fixture', 'mode': 'full',
                                  'dev_copy': {'id': self.record['id'], 'copy': self.record['copy'],
                                               'origins': [str(self.project)], 'shared_root': str(self.project)}})
        self.addCleanup(self.tools.close)

    def test_original_absolute_path_writes_land_in_copy(self):
        result = self.tools.write_file(str(self.project / 'a.txt'), 'changed')
        self.assertTrue(Path(result['path']).is_relative_to(Path(self.record['copy'])))
        self.assertEqual((self.project / 'a.txt').read_text(encoding='utf-8'), 'base')
        self.assertEqual((Path(self.record['copy']) / 'a.txt').read_text(encoding='utf-8'), 'changed')
        self.assertEqual(self.tools.read_file('a.txt')['content'], 'changed')

    def test_relative_work_folder_stays_in_copy(self):
        self.tools.write_file('work/note.txt', 'private output')
        self.assertEqual((Path(self.record['copy']) / 'work/note.txt').read_text(encoding='utf-8'), 'private output')
        self.assertFalse((self.project / 'work/note.txt').exists())

    def test_explicit_original_work_path_stays_shared(self):
        self.tools.write_file(str(self.project / 'work/note.txt'), 'explicit shared output')
        self.assertEqual((self.project / 'work/note.txt').read_text(encoding='utf-8'), 'explicit shared output')
        self.assertFalse((Path(self.record['copy']) / 'work/note.txt').exists())

    @unittest.skipUnless(os.name == 'nt', 'actual PowerShell command fixture')
    def test_child_can_read_parent_copy_artifact_by_its_explicit_path(self):
        from native_tools import NativeTools
        self.tools.write_file('work/parent-input.txt', 'parent artifact')
        parent_copy = Path(self.record['copy'])
        record = DevCopies(self.data).create(parent_copy, owner_run='nested-child', reason='nested fixture',
                                             target=parent_copy, shared_root=self.project)
        child = NativeTools({**self.tools.request, 'workspace': record['copy'], 'run_id': 'nested-child',
                             'dev_copy': {'id': record['id'], 'copy': record['copy'],
                                          'origins': [str(self.project), str(parent_copy)], 'shared_root': str(self.project)}})
        self.addCleanup(child.close)
        artifact = parent_copy / 'work/parent-input.txt'
        self.assertEqual(child.read_file(str(artifact))['content'], 'parent artifact')
        script = "Get-Content -LiteralPath '" + str(artifact).replace("'", "''") + "'"
        result = child.run_command(script, timeout=15)
        self.assertEqual(result['exit_code'], 0, result)
        self.assertIn('parent artifact', result['stdout'])
        self.assertFalse((Path(record['copy']) / 'work/parent-input.txt').exists())

    @unittest.skipUnless(os.name == 'nt', 'actual PowerShell command fixture')
    def test_file_tools_and_shell_share_copy_view_and_keep_outputs(self):
        self.tools.write_file('work/input.txt', 'copy input')
        result = self.tools.run_command("$text = Get-Content -LiteralPath 'work/input.txt' -Raw\n"
                                        "[IO.File]::WriteAllText((Join-Path $PWD 'work/output.txt'), $text + ' from command')", timeout=15)
        self.assertEqual(result['exit_code'], 0, result)
        self.assertEqual(self.tools.read_file('work/output.txt')['content'], 'copy input from command')
        copy = Path(self.record['copy'])
        self.assertFalse((self.project / 'work/output.txt').exists())
        merged = DevCopies(self.data).merge(self.record['id'])
        self.assertTrue(copy.is_dir())
        self.assertEqual((copy / 'work/output.txt').read_text(encoding='utf-8'), 'copy input from command')
        self.assertIn(str(copy), summary(merged))

    @unittest.skipUnless(os.name == 'nt', 'actual PowerShell command fixture')
    def test_explicit_original_inputs_and_dependency_are_visible_to_both_tools(self):
        (self.project / '.venv').mkdir()
        dependency = self.project / '.venv/fixture-marker'
        dependency.write_text('existing dependency', encoding='utf-8')
        shared_input = self.project / 'work/input.txt'
        self.tools.write_file(str(shared_input), 'shared input')
        quoted = lambda path: "'" + str(path).replace("'", "''") + "'"
        result = self.tools.run_command('Get-Content -LiteralPath ' + quoted(shared_input) + '\n'
                                        'Get-Content -LiteralPath ' + quoted(dependency), timeout=15)
        self.assertEqual(result['exit_code'], 0, result)
        self.assertIn(self.tools.read_file(str(shared_input))['content'], result['stdout'])
        self.assertIn(self.tools.read_file(str(dependency))['content'], result['stdout'])

    def test_rules_load_from_original_ancestors(self):
        text = self.tools.project_instructions()
        self.assertIn('ANCESTOR_RULE', text)
        self.assertIn('PROJECT_RULE', text)

    def test_invalid_copy_binding_refused(self):
        from native_tools import NativeTools, ToolError
        with self.assertRaises(ToolError):
            NativeTools({'workspace': str(self.project), 'data_dir': str(self.data), 'run_id': 'devcopy-bad',
                         'project_id': 'x', 'provider': 'fixture', 'model': 'fixture', 'mode': 'full',
                         'dev_copy': {'copy': self.record['copy'], 'origins': [str(self.project)],
                                      'shared_root': str(self.project)}})


class IntegrationWorkerFrameTests(unittest.TestCase):
    def test_concurrent_delegation_frames_are_serialized(self):
        """Force a context switch between print's body and newline writes."""
        import io
        from unittest.mock import patch
        from tests import devcopy_integration_worker as fixture

        entered = threading.Event()
        release = threading.Event()
        contended = threading.Event()
        output = io.StringIO()
        failures = []

        class ObservedLock:
            def __init__(self):
                self.lock = threading.Lock()

            def __enter__(self):
                if threading.current_thread().name == 'second-frame':
                    contended.set()
                self.lock.acquire()

            def __exit__(self, *args):
                self.lock.release()

        def split_print(body, *, flush):
            output.write(body)
            if threading.current_thread().name == 'first-frame':
                entered.set()
                if not release.wait(5):
                    raise AssertionError('frame release was not signalled')
            output.write('\n')

        def emit(call_id):
            try:
                fixture.emit('delegation_request', call_id=call_id)
            except BaseException as error:
                failures.append(error)

        first = threading.Thread(target=emit, args=('first',), name='first-frame')
        second = threading.Thread(target=emit, args=('second',), name='second-frame')
        with patch.object(fixture, '_OUTPUT_LOCK', ObservedLock()), patch.object(fixture, 'print', split_print, create=True):
            try:
                first.start()
                self.assertTrue(entered.wait(5), 'first frame did not start')
                second.start()
                self.assertTrue(contended.wait(5), 'second emit did not acquire the frame lock')
                self.assertNotIn('second', output.getvalue(), 'second body entered an unfinished frame')
            finally:
                release.set()
                first.join(5)
                if second.ident is not None:
                    second.join(5)
        self.assertFalse(first.is_alive() or second.is_alive())
        self.assertEqual(failures, [])
        self.assertEqual([json.loads(line)['call_id'] for line in output.getvalue().splitlines()], ['first', 'second'])


class DevCopyHostTests(unittest.TestCase):
    def setUp(self):
        import server
        self.temp = tempfile.TemporaryDirectory(prefix='mwb-devcopy-host-')
        root = Path(self.temp.name)
        self.project_dir = root / 'project'
        self.project_dir.mkdir()
        (self.project_dir / 'shared.txt').write_text('base', encoding='utf-8')
        self.app = server.Workbench(root / 'data', worker=ROOT / 'tests' / 'devcopy_fake_worker.py')
        self.app.provider = lambda *args: None
        self.threads = []
        self.requests = []
        original = self.app.execute
        def tracked(*args):
            self.threads.append(threading.current_thread())
            self.requests.append(args[1])
            return original(*args)
        self.app.execute = tracked
        self.project = self.app.store.add_project('Synthetic', self.project_dir)

    def tearDown(self):
        for run in list(self.app.runs.values()):
            if run['id'].startswith('dummy-'):
                run['status'] = 'complete'
        for thread in list(self.threads):
            thread.join(timeout=15)
        self.app.auto_memory.stop()
        self.temp.cleanup()

    def wait(self, run, timeout=20):
        deadline = time.monotonic() + timeout
        while run['status'] == 'running' and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertNotEqual(run['status'], 'running')
        return run

    def send(self, text):
        chat = self.app.store.create_chat(self.project['id'], 'synthetic-fixture', 'exact-model')
        result = self.app.send({'chat_id': chat['id'], 'provider': 'synthetic-fixture', 'model': 'exact-model',
                                'mode': 'full', 'text': text})
        return self.app.runs[result['run_id']]

    def test_second_full_chat_in_same_project_uses_project_without_copy(self):
        self.app.runs['dummy-peer'] = {'id': 'dummy-peer', 'chat_id': 'other', 'status': 'running', 'process': None,
                                       'mode': 'full', 'project_id': self.project['id'], 'events': []}
        with patch.object(DevCopies, 'create', side_effect=AssertionError('must not copy project')) as create:
            run = self.wait(self.send('WRITE:out.txt|from second chat'))
        create.assert_not_called()
        self.assertEqual(run['status'], 'complete', run.get('final_content'))
        answer = run['final_content']
        payload = json.loads(answer.split('\n\n', 1)[0])
        self.assertEqual(os.path.normcase(payload['workspace']), os.path.normcase(str(self.project_dir)))
        self.assertNotIn('dev_copy_plan', run)
        self.assertNotIn('开发副本已汇入', answer)
        self.assertEqual((self.project_dir / 'out.txt').read_text(encoding='utf-8'), 'from second chat')
        self.assertTrue(any('直接使用项目目录' in e.get('text', '') for e in self.app.runs['dummy-peer']['events']))
        self.assertTrue(any('直接使用项目目录' in e.get('text', '') for e in run['events']))

    def test_single_full_chat_uses_project_directly(self):
        run = self.wait(self.send('WRITE:solo.txt|direct'))
        self.assertEqual(run['status'], 'complete', run.get('final_content'))
        payload = json.loads(run['final_content'])
        self.assertEqual(os.path.normcase(payload['workspace']), os.path.normcase(str(self.project_dir)))
        self.assertNotIn('开发副本', run['final_content'])

    def test_native_and_cli_root_turns_receive_shared_policy_before_start(self):
        for cli in (False, True):
            with self.subTest(cli=cli), patch.object(self.app, '_is_cli_source', return_value=cli):
                run = self.wait(self.send('WRITE:policy-' + str(cli) + '.txt|shared'))
            self.assertEqual(run['status'], 'complete', run.get('final_content'))
            request = self.requests[-1]
            self.assertEqual(request['workspace_mode'], 'shared')
            self.assertIn('只备份实际需要修改的文件', request['workspace_context'])
            self.assertIn(request['workspace_context'], request['turn_context'])
            self.assertEqual('expected_sha256' in request['workspace_context'], not cli)
            self.assertNotIn('dev_copy', request)

    def test_two_full_children_each_get_a_copy_and_both_merge(self):
        run = self.wait(self.send('DELEGATE_TWO'), timeout=40)
        self.assertEqual(run['status'], 'complete', run.get('final_content'))
        children = json.loads(run['final_content'])['children']
        workspaces = [json.loads(text.split('\n\n', 1)[0])['workspace'] for text in children]
        self.assertEqual(len(set(map(os.path.normcase, workspaces))), 2)
        self.assertTrue(all('开发副本已汇入' in text for text in children))
        self.assertEqual((self.project_dir / 'a.txt').read_text(encoding='utf-8'), 'child a.txt\n')
        self.assertEqual((self.project_dir / 'b.txt').read_text(encoding='utf-8'), 'child b.txt\n')
        records = DevCopies(self.app.data_dir).list()
        self.assertEqual(sorted(r['status'] for r in records), ['merged', 'merged'])

    @unittest.skipUnless(os.name == 'nt', 'actual full PowerShell tool flow')
    def test_full_children_edit_test_and_merge_into_shared_parent(self):
        self.app.worker = ROOT / 'tests/devcopy_integration_worker.py'
        for name in ('alpha', 'beta'):
            (self.project_dir / (name + '.py')).write_text('VALUE = 1\n', encoding='utf-8')
        self.app.runs['dummy-peer'] = {'id': 'dummy-peer', 'chat_id': 'other', 'status': 'running', 'process': None,
                                       'mode': 'full', 'project_id': self.project['id'], 'events': []}
        run = self.wait(self.send('FULL_FLOW'), timeout=50)
        self.assertEqual(run['status'], 'complete', run.get('final_content'))
        payload = json.loads(run['final_content'].split('\n\n', 1)[0])
        self.assertEqual(payload['integration_exit'], 0)
        children = [json.loads(text.split('\n\n', 1)[0]) for text in payload['children']]
        self.assertEqual(len({child['workspace'] for child in children}), 2)
        self.assertTrue(all(child['workspace'] != payload['workspace'] for child in children))
        for child in children:
            self.assertEqual(child['command_exit'], 0)
            self.assertEqual(child['artifact'], 'child test passed')
            self.assertEqual((Path(child['workspace']) / 'work/test-result.txt').read_text(encoding='utf-8'), 'child test passed')
        self.assertEqual((self.project_dir / 'alpha.py').read_text(encoding='utf-8'), 'VALUE = 2\n')
        self.assertEqual((self.project_dir / 'beta.py').read_text(encoding='utf-8'), 'VALUE = 3\n')
        self.assertFalse((self.project_dir / 'work/test-result.txt').exists())

    def test_oversized_tree_narrows_full_child_copy_to_scope_folder(self):
        (self.project_dir / 'sub').mkdir()
        (self.project_dir / 'sub' / 'x.txt').write_text('base', encoding='utf-8')
        (self.project_dir / 'other.txt').write_text('outside', encoding='utf-8')
        original = DevCopies.create
        root = os.path.normcase(str(self.project_dir))
        def create(copies, source, **kwargs):
            if os.path.normcase(os.path.abspath(str(source))) == root:
                raise DevCopyError('synthetic: tree too large')
            return original(copies, source, **kwargs)
        DevCopies.create = create
        self.addCleanup(setattr, DevCopies, 'create', original)
        run = self.wait(self.send('DELEGATE_NARROW'), timeout=40)
        self.assertEqual(run['status'], 'complete', run.get('final_content'))
        child = json.loads(run['final_content'])['children'][0]
        payload = json.loads(child.split('\n\n', 1)[0])
        self.assertEqual(Path(payload['workspace']).name, 'sub')
        self.assertNotEqual(os.path.normcase(payload['workspace']), os.path.normcase(str(self.project_dir / 'sub')))
        self.assertIn('开发副本已汇入', child)
        self.assertEqual((self.project_dir / 'sub' / 'x.txt').read_text(encoding='utf-8'), 'child at x.txt\n')
        self.assertEqual((self.project_dir / 'other.txt').read_text(encoding='utf-8'), 'outside')
        records = DevCopies(self.app.data_dir).list()
        self.assertEqual([r['status'] for r in records], ['merged'])
        self.assertEqual(os.path.normcase(records[0]['target']), os.path.normcase(str(self.project_dir / 'sub')))


if __name__ == '__main__':
    unittest.main()
