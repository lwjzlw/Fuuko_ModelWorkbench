"""Project collaboration contracts with synthetic workers and temporary files."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401
from project_team import ProjectTeam, ProjectTeamError, SCHEMA, build_task_package, conflicts


class ProjectTeamTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-project-team-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = self.root / 'workspace'
        self.workspace.mkdir()
        self.started, self.stopped, self.runs = [], [], {}
        self.routes = [{'route_id': 'official', 'provider': 'fixture', 'model': 'M', 'capabilities': 'unknown',
                        'service_origin': 'official', 'account_pool': 'same-account', 'allowed': True},
                       {'route_id': 'relay', 'provider': 'relay-fixture', 'model': 'M', 'capabilities': 'unknown',
                        'operator': 'third-party', 'observations': [], 'allowed': True}]
        self.service = self.make_service()
        self.team = self.service.ensure('main-chat', 'project', '实现批量导出', {'workspace': str(self.workspace)},
                                        {'run_id': 'main-run', 'chat_id': 'main-chat'})
        self.context = self.service.context_for_chat('main-chat')

    def make_service(self, **overrides):
        options = {'start_task': self.start, 'stop_task': self.stop, 'inspect_run': self.inspect,
                   'route_catalog': lambda team: self.routes, 'verify_evidence': self.verify}
        options.update(overrides)
        return ProjectTeam(self.root / 'state', **options)

    def start(self, team, task, route, package):
        handle = {'run_id': 'run-' + task['attempt_id'], 'chat_id': 'chat-' + task['attempt_id'],
                  'message_id': 'message-' + task['attempt_id']}
        self.service.bind_attempt(team['id'], task['id'], task['attempt_id'], handle)
        self.started.append({'team': team, 'task': task, 'route': route, 'package': package, 'handle': handle})
        self.runs[handle['run_id']] = {'status': 'running'}
        return handle

    def stop(self, handle):
        self.stopped.append(handle)
        self.runs[handle['run_id']] = {'status': 'cancelled', 'steps': 1, 'usage': None}

    def inspect(self, handle):
        return self.runs.get(handle['run_id'])

    def verify(self, context, evidence, target):
        out = []
        for item in evidence:
            if item.get('message_id') != 'verified-message' or item.get('call_id') != 'verified-call':
                raise ProjectTeamError('evidence', 'Not in the synthetic host ledger')
            out.append({**item, 'receipt_sha256': 'a' * 64, 'verified': True, 'successful': True})
        return out

    def call(self, action, args=None, context=None, cas=False):
        args = dict(args or {})
        if cas:
            args['expected_revision'] = self.service.get(self.team['id'])['revision']
        return self.service.call(context or self.context, action, args)

    def task(self, identity):
        return next(t for t in self.service.get(self.team['id'])['tasks'] if t['id'] == identity)

    def plan(self, identity='a', *, dependencies=(), scope=None, kind='objective', **extra):
        task = {'id': identity, 'title': '任务 ' + identity, 'goal': '完成 ' + identity,
                'dependencies': list(dependencies), 'write_scope': [identity + '.py'] if scope is None else scope,
                'criteria': [{'id': 'criterion-' + identity, 'description': '行为符合要求', 'kind': kind}], **extra}
        return self.call('plan', {'tasks': [task]}, cas=True)

    def settle(self, identity='a', status='complete'):
        attempt = self.task(identity)['attempts'][-1]
        self.runs[attempt['handle']['run_id']] = {'status': status, 'text': 'public result', 'steps': 2,
                                                 'usage': {'input_tokens': 100, 'output_tokens': 20}}
        self.service.tick(self.team['id'])

    def publish(self, identity='a', *, content='accepted file', context=None):
        output = self.workspace / ((identity or 'project') + '.txt')
        output.write_text(content, encoding='utf-8')
        return self.call('publish', {'task_id': identity, 'summary': '实际交付', 'artifacts': [{'path': str(output)}]}, context)

    def review(self, identity='a', verdict='accepted', *, kind='objective', **overrides):
        task = self.task(identity) if identity else self.service.get(self.team['id'])
        publication = task['publication']
        reports = [{'id': c['id'], 'status': 'passed', 'reason': '已核对具体产物的组织与可读性' if kind == 'judgment' else '',
                    'evidence': [] if kind == 'judgment' else [{'message_id': 'verified-message', 'call_id': 'verified-call'}]}
                   for c in task['criteria']]
        return self.call('review', {'task_id': identity, 'verdict': verdict,
                                   'manifest_sha256': publication['manifest_sha256'] if publication else '',
                                   'note': '核对了当前产物和验收要求', 'criteria': reports, **overrides}, cas=True)

    def assert_code(self, code, function):
        with self.assertRaises(ProjectTeamError) as caught:
            function()
        self.assertEqual(caught.exception.code, code, str(caught.exception))

    def test_schema_and_empty_team_have_no_default_limits(self):
        self.assertIn('args', SCHEMA['parameters']['properties'])
        self.assertNotIn('arguments', SCHEMA['parameters']['properties'])
        self.assertEqual(self.team['tasks'], [])
        self.assertNotIn('max_parallel', self.team['settings'])
        self.assertIsNone(self.team['cost']['cash'])

    def test_ensure_is_stable_and_coordinator_can_change_model(self):
        before = self.team['id']
        new = self.service.ensure('main-chat', 'project', coordinator={'run_id': 'next-run', 'provider': 'new', 'model': 'new'})
        self.assertEqual(new['id'], before)
        self.assert_code('ownership', lambda: self.call('overview'))
        self.assertEqual(self.service.call(self.service.context_for_chat('main-chat'), 'overview')['id'], before)
        self.assert_code('ownership', lambda: self.service.ensure('main-chat', 'other-project'))

    def test_plan_cas_is_atomic_and_cycle_rejected(self):
        revision = self.team['revision']
        self.plan('a')
        self.assert_code('revision', lambda: self.call('plan', {'expected_revision': revision, 'tasks': []}))
        self.plan('b', dependencies=['a'])
        snapshot = self.service.get(self.team['id'])
        self.assert_code('dependency_cycle', lambda: self.plan('a', dependencies=['b']))
        self.assertEqual(self.service.get(self.team['id'])['revision'], snapshot['revision'])
        self.assertEqual(self.task('a')['dependencies'], [])

    def test_missing_dependency_and_duplicate_id_do_not_write(self):
        self.assert_code('dependency_missing', lambda: self.plan('a', dependencies=['missing']))
        self.assertEqual(self.service.get(self.team['id'])['tasks'], [])
        entry = {'id': 'a', 'title': 'a', 'criteria': [{'id': 'c', 'description': 'check'}]}
        self.assert_code('arguments', lambda: self.call('plan', {'tasks': [entry, entry]}, cas=True))

    def test_plan_requires_criteria(self):
        self.assert_code('criteria', lambda: self.call('plan', {'tasks': [{'id': 'a', 'title': 'a'}]}, cas=True))

    def test_unknown_capabilities_and_more_than_six_members_are_allowed(self):
        for number in range(9):
            self.plan(str(number), route_id='relay' if number % 2 else 'official')
        result = self.call('dispatch')
        self.assertEqual(len(result['started']), 9)
        self.assertEqual(len(self.started), 9)
        self.assertEqual({x['route']['provider'] for x in self.started}, {'fixture', 'relay-fixture'})
        self.assertTrue(all(x['task']['max_steps'] is None for x in self.started))
        self.assertTrue(all(x['task']['runtime_seconds'] is None for x in self.started))
        self.assertEqual(self.task('1')['attempts'][0]['route']['operator'], 'third-party')

    def test_scope_overlap_serializes_without_global_count_limit(self):
        self.plan('a', scope=['src'])
        self.plan('b', scope=['src/app.py'])
        self.plan('c', scope=['other.py'])
        result = self.call('dispatch')
        self.assertEqual({x['task_id'] for x in result['started']}, {'a', 'c'})
        self.assertEqual(result['waiting'][0]['conflicts_with'], 'a')
        self.settle('a')
        self.assertEqual([x['task_id'] for x in self.call('dispatch')['started']], ['b'])

    def test_shared_resource_and_serial_policy_are_respected(self):
        self.plan('a', resources=['db'])
        self.plan('b', resources=['db'])
        self.assertEqual(len(self.call('dispatch')['started']), 1)
        self.settle('a')
        self.call('dispatch')
        self.settle('b')
        self.service.ensure('main-chat', 'project', settings={'workspace': str(self.workspace), 'workspace_policy': 'serial'})
        self.plan('c'); self.plan('d')
        self.assertEqual(len(self.call('dispatch')['started']), 1)

    def test_dependency_requires_acceptance_not_returned_text(self):
        self.plan('a'); self.plan('b', dependencies=['a'])
        self.assertEqual([x['task_id'] for x in self.call('dispatch')['started']], ['a'])
        self.settle('a')
        self.assertEqual(self.call('dispatch')['started'], [])
        self.publish('a'); self.review('a')
        self.assertEqual([x['task_id'] for x in self.call('dispatch')['started']], ['b'])

    def test_concurrent_dispatch_is_not_duplicate_execution(self):
        self.plan()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.call('dispatch'), range(2)))
        self.assertEqual(sum(len(x['started']) for x in results), 1)
        self.assertEqual(len(self.started), 1)

    def test_host_binding_allows_member_tools_before_start_returns(self):
        observed = []
        original = self.service.start_task
        def early(team, task, route, package):
            handle = original(team, task, route, package)
            context = self.service.context_for_chat(handle['chat_id'], handle['run_id'])
            observed.append(self.service.call(context, 'message', {'text': '成员已启动'}))
            return handle
        self.service.start_task = early
        self.plan(); self.call('dispatch')
        self.assertEqual(observed[0]['sent'], True)
        self.assertEqual(self.service.get_for_chat(self.started[0]['handle']['chat_id'])['id'], self.team['id'])

    def test_members_can_message_and_propose_but_cannot_dispatch_or_review(self):
        self.plan('a'); self.plan('b'); self.call('dispatch')
        handle = self.task('a')['attempts'][0]['handle']
        member = self.service.context_for_chat(handle['chat_id'], handle['run_id'])
        self.call('message', {'text': '接口字段已确定', 'to_task_id': 'b'}, member)
        self.call('message', {'text': '建议增加新范围', 'kind': 'proposal'}, member)
        self.assert_code('permission', lambda: self.call('dispatch', {}, member))
        self.assert_code('permission', lambda: self.call('review', {}, member))
        self.assertEqual([m['kind'] for m in self.call('overview')['messages']], ['message', 'proposal'])
        self.assert_code('permission', lambda: self.call('publish', {'task_id': 'b', 'summary': 'lie'}, member))

    def test_forged_member_or_wrong_project_is_denied(self):
        self.plan(); self.call('dispatch')
        handle = self.task('a')['attempts'][0]['handle']
        member = self.service.context_for_chat(handle['chat_id'], handle['run_id'])
        self.assert_code('ownership', lambda: self.call('overview', context={**member, 'run_id': 'forged'}))
        self.assert_code('ownership', lambda: self.call('overview', context={**self.context, 'project_id': 'foreign'}))

    def test_publish_reads_actual_hash_and_rejects_external_file(self):
        self.plan(); self.call('dispatch')
        result = self.publish()
        self.assertEqual(result['artifacts'][0]['sha256'], hashlib.sha256(b'accepted file').hexdigest())
        outside = self.root / 'outside.txt'; outside.write_text('private')
        self.assert_code('artifacts', lambda: self.call('publish', {'task_id': 'a', 'summary': 'x', 'artifacts': [{'path': str(outside)}]}))

    def test_publish_rejects_forged_evidence(self):
        self.assert_code('evidence', lambda: self.call('publish', {'summary': 'x', 'evidence': [{'message_id': 'fake', 'call_id': 'fake'}]}))
        self.assertIsNone(self.call('overview')['publication'])

    def test_required_artifact_paths_must_be_relative_files_and_plan_is_atomic(self):
        for path in ('../x', r'..\x', 'x/../y', '/x', r'\\server\share', 'C:foo', 'D:/x',
                     '.', './', '', 'x/', 'folder/.', 'x*.png', 'x?.txt', 'x:stream', 'x\x00', 'x. '):
            with self.subTest(path=path):
                self.assert_code('arguments', lambda: self.plan(required_artifacts=[path]))
        for raw in ('a.txt', [None], None, [3]):
            self.assert_code('arguments', lambda: self.call('plan', {
                'tasks': [{'id': 'a', 'title': 'a', 'criteria': [{'id': 'c', 'description': 'ok'}]}],
                'required_artifacts': raw}, cas=True))
        self.assertEqual(self.call('overview')['task_count'], 0)

    def test_required_files_reach_member_and_must_be_verified_by_host(self):
        self.plan(required_artifacts=[r'.\out\a.txt', 'out/a.txt', 'b.txt'])
        self.call('plan', {'tasks': [{'id': 'a', 'title': 'Renamed'}]}, cas=True)
        self.call('dispatch')
        self.assertIn('"required_artifacts":["out/a.txt","b.txt"]', self.started[0]['package'])
        handle = self.started[0]['handle']
        member = self.service.context_for_chat(handle['chat_id'], handle['run_id'])
        self.assertEqual(self.call('overview', context=member)['task']['required_artifacts'], ['out/a.txt', 'b.txt'])
        (self.workspace / 'out').mkdir()
        for path in ('a.txt', 'b.txt', 'out/a.txt'):
            (self.workspace / path).write_text('content')
        args = {'summary': 'delivered'}
        self.assert_code('required_artifacts', lambda: self.call('publish', args, member))
        # Both files already exist. Neither a label nor a same-name file elsewhere counts.
        args['artifacts'] = [{'path': 'b.txt'}, {'path': 'a.txt', 'label': 'out/a.txt'}]
        self.assert_code('required_artifacts', lambda: self.call('publish', args, member))
        self.assertIsNone(self.task('a')['publication'])
        args['artifacts'].append({'path': 'out/a.txt'})
        self.call('publish', args, member)
        self.settle(); self.review(); self.publish('')
        (self.workspace / 'out/a.txt').write_text('changed')
        self.assert_code('version', lambda: self.call('complete', cas=True))

    def test_required_task_files_change_rebinds_previous_manifest(self):
        self.plan(); self.call('dispatch'); self.settle(); self.publish(); self.review()
        self.call('plan', {'tasks': [{'id': 'a', 'required_artifacts': ['new.txt']}]}, cas=True)
        self.assertFalse(self.task('a')['review']['current'])
        self.assert_code('version', lambda: self.review())
        self.assert_code('required_artifacts', lambda: self.publish())
        self.call('plan', {'tasks': [{'id': 'a', 'required_artifacts': []}]}, cas=True)
        self.assert_code('version', lambda: self.review())
        self.call('publish', {'task_id': 'a', 'summary': 'analysis only'})
        self.review()

    def test_required_project_files_force_final_review_and_survive_settings_rebind(self):
        self.plan(); self.call('dispatch'); self.settle(); self.publish(); self.review()
        self.call('plan', {'required_artifacts': ['project.txt']}, cas=True)
        self.service.ensure('main-chat', 'project', settings={'workspace': str(self.workspace), 'strategy': 'auto'})
        self.assertEqual(self.call('overview')['required_artifacts'], ['project.txt'])
        self.assert_code('required_artifacts', lambda: self.call('publish', {'summary': 'no files'}))
        self.publish('')
        self.assert_code('acceptance', lambda: self.call('complete', cas=True))
        self.call('plan', {'criteria': [{'id': 'p', 'description': 'final result checked'}]}, cas=True)
        self.review('')
        self.call('plan', {'required_artifacts': []}, cas=True)
        self.call('plan', {'required_artifacts': ['project.txt']}, cas=True)
        self.assertFalse(self.call('overview')['review']['current'])
        self.assert_code('version', lambda: self.review(''))
        self.assert_code('acceptance', lambda: self.call('complete', cas=True))
        self.publish(''); self.review('')
        self.assertEqual(self.call('complete', cas=True)['status'], 'completed')

    def test_required_files_page_and_host_relative_path_receipt(self):
        paths = [f'out/{n}.txt' for n in range(40)]
        view = self.call('plan', {'required_artifacts': paths}, cas=True)
        self.assertEqual(view['required_artifacts_count'], len(paths))
        args, result = view['required_artifacts_read_args'], []
        while args:
            page = self.call(**args)
            result.extend(page['required_artifacts'])
            args = page['page']['next_read_args']
        self.assertEqual(paths, result)
        # Only the host's verified paths count, even when the caller claims the right name.
        def verify(context, raw, target):
            return [{'path': p, 'sha256': 'a' * 64} for p in verified]
        self.service.verify_artifacts = verify
        verified = paths[:-1] + ['out/other.txt']
        args = {'summary': 'delivered', 'artifacts': [{'path': p} for p in paths]}
        self.assert_code('required_artifacts', lambda: self.call('publish', args))
        verified = [str(Path(p)) for p in paths]
        self.call('publish', args)

    def test_required_files_changed_during_hashing_prevent_publish(self):
        self.plan()
        def verify(context, raw, target):
            self.call('plan', {'tasks': [{'id': 'a', 'required_artifacts': ['new.txt']}]}, cas=True)
            return [{'path': 'a.txt', 'sha256': 'b' * 64}]
        self.service.verify_artifacts = verify
        self.assert_code('version', lambda: self.publish())
        self.assertIsNone(self.task('a')['publication'])

    def test_required_files_use_real_runtime_verifier_across_restart(self):
        from team_runtime import TeamRuntimeMixin
        runtime = TeamRuntimeMixin()
        self.call('plan', {'required_artifacts': ['成品/报告.md'],
                           'criteria': [{'id': 'p', 'description': '已交付'}]}, cas=True)
        runtime.teams = self.service = self.make_service(verify_artifacts=runtime._team_artifacts)
        self.assertEqual(self.call('overview')['required_artifacts'], ['成品/报告.md'])
        path = self.workspace / '成品' / '报告.md'
        path.parent.mkdir()
        path.write_text('v1')
        args = {'summary': 'ready', 'artifacts': [{'path': str(path)}]}
        self.call('publish', args)
        path.write_text('v2')
        self.assert_code('version', lambda: self.review(''))
        self.call('publish', args); self.review('')
        self.assertEqual(self.call('complete', cas=True)['status'], 'completed')

    def test_accepted_requires_current_publication_and_actual_evidence(self):
        self.plan(); self.call('dispatch'); self.settle()
        self.assert_code('version', lambda: self.review())
        self.publish()
        self.assert_code('evidence', lambda: self.review(criteria=[{'id': 'criterion-a', 'status': 'passed', 'evidence': []}]))
        self.assert_code('evidence', lambda: self.review(criteria=[{'id': 'criterion-a', 'status': 'passed', 'evidence': [{'message_id': 'fake'}]}]))
        self.review()
        self.assertEqual(self.task('a')['status'], 'accepted')
        self.assertTrue(self.task('a')['review']['current'])

    def test_files_changed_after_publish_cannot_be_accepted(self):
        self.plan(); self.call('dispatch'); self.settle(); self.publish()
        (self.workspace / 'a.txt').write_text('edited behind manifest')
        self.assert_code('version', lambda: self.review())

    def test_running_and_failed_tasks_cannot_be_accepted(self):
        self.plan(); self.call('dispatch'); self.publish()
        self.assert_code('state', lambda: self.review())
        self.settle(status='error')
        self.assert_code('state', lambda: self.review())

    def test_judgment_criteria_require_reason_but_not_fake_tests(self):
        self.plan(kind='judgment'); self.call('dispatch'); self.settle(); self.publish()
        self.assert_code('evidence', lambda: self.review(kind='judgment', criteria=[{'id': 'criterion-a', 'status': 'passed'}]))
        self.review(kind='judgment')
        self.assertEqual(self.task('a')['status'], 'accepted')

    def test_rework_preserves_attempt_and_feedback(self):
        self.plan(); self.call('dispatch'); self.settle(); self.publish()
        self.review(verdict='needs_revision', criteria=[{'id': 'criterion-a', 'status': 'failed', 'reason': '漏了取消分支'}])
        self.call('dispatch')
        self.assertEqual(len(self.task('a')['attempts']), 2)
        self.assertEqual(self.task('a')['attempts'][0]['result']['text'], 'public result')
        self.assertIn('漏了取消分支', self.started[-1]['package'])
        old = self.started[0]['handle']
        old_context = {'team_id': self.team['id'], 'project_id': 'project', 'task_id': 'a', **old}
        self.assert_code('ownership', lambda: self.call('message', {'text': 'late'}, old_context))

    def test_changed_goal_and_criteria_can_recheck_existing_artifact_without_new_attempt(self):
        self.plan(); self.call('dispatch'); self.settle(); self.publish(); self.review()
        before = self.task('a')
        self.plan(goal='按修正后的要求核对现有结果', criteria=[{'id': 'updated', 'description': '修正标准仍由当前文件满足'}])
        self.assertEqual(self.task('a')['status'], 'needs_revision')
        self.assertFalse(self.task('a')['review']['current'])
        # Old criterion names and a claim with no actual receipt still cannot pass.
        self.assert_code('criteria', lambda: self.review(criteria=[{'id': 'criterion-a', 'status': 'passed'}]))
        self.assert_code('evidence', lambda: self.review(criteria=[{'id': 'updated', 'status': 'passed', 'evidence': []}]))
        self.review()
        after = self.task('a')
        self.assertEqual(after['status'], 'accepted')
        self.assertTrue(after['review']['current'])
        self.assertEqual(after['publication']['id'], before['publication']['id'])
        self.assertEqual(after['publication']['manifest_sha256'], before['publication']['manifest_sha256'])
        self.assertEqual([a['id'] for a in after['attempts']], [a['id'] for a in before['attempts']])
        self.assertEqual(len(self.started), 1)

    def test_recheck_after_plan_does_not_accept_failed_latest_attempt(self):
        self.plan(); self.call('dispatch'); self.settle(status='error'); self.publish()
        self.plan(goal='修正标准但不掩盖失败')
        self.assertEqual(self.task('a')['status'], 'needs_revision')
        self.assert_code('state', lambda: self.review())
        self.assertEqual(len(self.started), 1)

    def test_recheck_refuses_host_live_failed_or_unknown_execution(self):
        self.plan(); self.call('dispatch'); self.settle(); self.publish(); self.review()
        self.plan(goal='只修改标准说明')
        handle = self.started[0]['handle']
        for observation in ({'status': 'running'}, {'status': 'error'}, {'status': 'interrupted'},
                            {'status': 'complete', 'unknown_effect': True}, None):
            with self.subTest(observation=observation):
                self.runs[handle['run_id']] = observation
                self.assert_code('state', lambda: self.review())
        self.assertEqual(len(self.started), 1)

    def test_recheck_refuses_unresolved_attempt_even_with_valid_publication(self):
        self.plan(); self.call('dispatch'); self.settle(); self.publish(); self.review()
        self.plan(goal='纠正需求说明')
        with self.service._db(True) as db:
            db.execute("UPDATE team_attempts SET status='interrupted' WHERE task_id='a'")
        self.assert_code('state', lambda: self.review())
        self.assertEqual(self.task('a')['status'], 'needs_revision')

    def test_recheck_revalidates_current_file_hash(self):
        self.plan(); self.call('dispatch'); self.settle(); self.publish(); self.review()
        self.plan(goal='按新说明复核原产物')
        (self.workspace / 'a.txt').write_text('changed after the accepted manifest', encoding='utf-8')
        self.assert_code('version', lambda: self.review())
        self.assertEqual(len(self.started), 1)

    def test_new_version_invalidates_accepted_downstream(self):
        self.plan('a'); self.plan('b', dependencies=['a'])
        self.call('dispatch'); self.settle('a'); self.publish('a'); self.review('a')
        self.call('dispatch'); self.settle('b'); self.publish('b'); self.review('b')
        self.publish('a', content='new version')
        self.assertEqual(self.task('a')['status'], 'needs_review')
        self.assertEqual(self.task('b')['status'], 'needs_review')
        self.assertTrue(self.task('b')['input_stale'])
        self.assertFalse(self.task('b')['review']['current'])
        self.assert_code('dependency', lambda: self.review('b'))

    def test_project_criteria_change_invalidates_prior_review(self):
        self.call('plan', {'criteria': [{'id': 'main', 'description': '易读', 'kind': 'judgment'}]}, cas=True)
        self.publish(''); self.review('', kind='judgment')
        self.call('plan', {'criteria': [{'id': 'main', 'description': '更新后的标准', 'kind': 'judgment'}]}, cas=True)
        self.assertFalse(self.call('overview')['review']['current'])
        self.assert_code('acceptance', lambda: self.call('complete', {}, cas=True))

    def test_simple_single_agent_can_complete_without_any_member(self):
        self.call('plan', {'criteria': [{'id': 'main', 'description': '实际生成文件'}]}, cas=True)
        self.publish(''); self.review('')
        state = self.call('complete', {}, cas=True)
        self.assertEqual(state['status'], 'completed')
        self.assertEqual(state['tasks'], [])
        self.assertEqual(self.started, [])

    def test_independent_policy_requires_actual_reviewer_member_publication(self):
        self.service.ensure('main-chat', 'project', settings={'workspace': str(self.workspace), 'review_policy': 'independent'})
        self.call('plan', {'criteria': [{'id': 'main', 'description': '实际生成文件'}]}, cas=True)
        self.publish(''); self.review('')
        # Ordinary single-agent acceptance cannot satisfy an independent policy.
        self.assert_code('acceptance', lambda: self.call('complete', {}, cas=True))
        self.plan('audit', role='reviewer')
        self.call('dispatch')
        member = self.service.context_for_chat(self.started[-1]['handle']['chat_id'])
        self.publish('audit', context=member); self.settle('audit'); self.review('audit')
        self.publish(''); self.review('')
        # Legacy reviewer reports remain readable, but have no version-bound coverage.
        self.assert_code('acceptance', lambda: self.call('complete', {}, cas=True))

    def test_independent_policy_rejects_coordinator_publication_after_reviewer_returns(self):
        self.service.ensure('main-chat', 'project', settings={'workspace': str(self.workspace), 'review_policy': 'independent'})
        self.plan('audit', role='reviewer'); self.call('dispatch'); self.settle('audit')
        self.publish('audit'); self.review('audit'); self.publish('')
        self.assert_code('acceptance', lambda: self.call('complete', {}, cas=True))

    def test_unknown_cost_can_pause_mid_batch_without_spending_attempt(self):
        self.plan('a'); self.plan('b')
        self.service.dispatch_guard = lambda team: '费用待核实' if self.started else ''
        result = self.call('dispatch', {'task_ids':['a','b']})
        self.assertEqual(result['waiting'], [{'task_id':'b', 'reason':'费用待核实'}])
        self.assertFalse(self.task('b')['attempts'])
        self.assertEqual(self.task('b')['status'], 'planned')

    def test_different_upstream_requires_known_names_and_honours_assignments(self):
        self.service.ensure('main-chat', 'project', settings={'workspace': str(self.workspace), 'review_policy': 'upstream'})
        self.routes[0].update(operator='Example AI',source_evidence='configured_endpoint')
        self.plan('work', route_id='official')
        self.plan('audit', role='reviewer', dependencies=['work'], review_targets=[{'task_id':'work'}])
        self.call('dispatch'); self.settle('work'); self.publish('work'); self.review('work')
        for upstream in ('', 'unknown', 'EXAMPLEai'):
            self.routes[1]['upstream'] = upstream
            result = self.call('dispatch')
            self.assertIn('上游', result['waiting'][0]['reason'])
            self.assertEqual(self.task('audit')['attempts'], [])
        self.routes[1]['upstream'] = 'Other'
        self.assertFalse(self.call('dispatch', {'route_id':'official'})['started'])
        self.call('dispatch')
        member = self.service.context_for_chat(self.started[-1]['handle']['chat_id'])
        self.publish('audit', context=member); self.settle('audit'); self.review('audit'); self.publish('')
        self.assertEqual(self.task('audit')['attempts'][0]['route']['upstream'], 'Other')
        self.call('complete', cas=True)

    def test_upstream_review_never_attributes_an_old_report_to_a_new_member(self):
        self.service.ensure('main-chat','project',settings={'workspace':str(self.workspace),'review_policy':'upstream'})
        self.routes[0]['upstream'], self.routes[1]['upstream'] = 'A','B'
        self.plan('work')
        self.call('dispatch', {'route_id':'official'})
        self.publish('work',context=self.service.context_for_chat(self.started[-1]['handle']['chat_id']))
        self.settle('work'); self.review('work','needs_revision')
        self.call('dispatch', {'route_id':'relay'}); self.settle('work')
        with self.assertRaisesRegex(ProjectTeamError,'最近一次执行'):
            self.review('work')
        self.publish('work',content='republished after checking latest execution')
        self.review('work')

    def test_renaming_a_completed_assignment_to_reviewer_cannot_skip_review(self):
        self.service.ensure('main-chat', 'project', settings={'workspace': str(self.workspace), 'review_policy': 'upstream'})
        self.routes[0]['upstream'], self.routes[1]['upstream'] = 'A', 'B'
        for identity in ('work', 'realwork'):
            self.plan(identity, route_id='official')
            self.call('dispatch'); self.settle(identity); self.publish(identity); self.review(identity)
        self.call('plan', {'tasks': [{'id': 'realwork', 'role': 'reviewer'}]}, cas=True)
        self.review('realwork')
        self.plan('audit', role='reviewer', route_id='relay', review_targets=[{'task_id': 'work'}])
        self.call('dispatch')
        member = self.service.context_for_chat(self.started[-1]['handle']['chat_id'])
        self.publish('audit', context=member); self.settle('audit'); self.review('audit'); self.publish('')
        with self.assertRaisesRegex(ProjectTeamError, '审核.*realwork'):
            self.call('complete', cas=True)

    def test_stricter_review_rechecks_original_attempts_on_completion(self):
        self.service.ensure('main-chat','project',settings={'workspace':str(self.workspace),'review_policy':'independent'})
        self.plan('work'); self.plan('audit',role='reviewer',dependencies=['work'],review_targets=[{'task_id':'work'}])
        self.call('dispatch'); self.settle('work'); self.publish('work'); self.review('work')
        self.call('dispatch')
        member = self.service.context_for_chat(self.started[-1]['handle']['chat_id'])
        self.publish('audit',context=member); self.settle('audit'); self.review('audit'); self.publish('')
        self.routes[0]['upstream'], self.routes[1]['upstream'] = 'A', 'B'
        self.service.ensure('main-chat','project',settings={'workspace':str(self.workspace),'review_policy':'upstream'})
        with self.assertRaisesRegex(ProjectTeamError,'上游'):
            self.call('complete',cas=True)

    def test_independent_policy_acceptance_tracks_reviewer_input_version(self):
        self.service.ensure('main-chat', 'project', settings={'workspace': str(self.workspace), 'review_policy': 'independent'})
        self.plan('work'); self.plan('audit', role='reviewer', dependencies=['work'])
        self.call('dispatch'); self.settle('work'); self.publish('work'); self.review('work')
        self.call('dispatch')
        member = self.service.context_for_chat(self.started[-1]['handle']['chat_id'])
        self.publish('audit', context=member); self.settle('audit'); self.review('audit'); self.publish('')
        self.publish('work', content='changed after independent audit'); self.review('work')
        self.assertFalse(self.task('audit')['review']['current'])
        self.assert_code('acceptance', lambda: self.call('complete', {}, cas=True))

    def test_pure_text_completion_is_rejected(self):
        self.assert_code('acceptance', lambda: self.call('complete', {}, cas=True))
        self.call('publish', {'summary': '自称全部完成'})
        self.assert_code('acceptance', lambda: self.call('complete', {}, cas=True))

    def test_pause_resume_does_not_cancel_existing_work(self):
        self.plan('a'); self.plan('b')
        self.call('dispatch', {'task_ids': ['a']})
        self.assertEqual(self.call('pause')['status'], 'paused')
        self.assertEqual(self.stopped, [])
        self.assert_code('state', lambda: self.call('dispatch'))
        self.call('resume')
        self.assertEqual([x['task_id'] for x in self.call('dispatch')['started']], ['b'])

    def bind_new_human(self, source='new-user', run='new-root'):
        settings = {**self.service.get(self.team['id'])['settings'], 'source_message_id': source}
        self.service.ensure('main-chat', 'project', '继续', settings,
                            {'run_id': run, 'chat_id': 'main-chat'})
        self.context = self.service.context_for_chat('main-chat')
        return self.service.reopen_for_user(self.context)

    def test_real_new_user_reopens_empty_cancelled_team_without_replacing_goal(self):
        self.call('cancel')
        self.assert_code('state', lambda: self.plan('new'))
        reopened = self.bind_new_human()
        self.assertEqual(reopened['status'], 'active')
        self.assertEqual(reopened['goal'], '实现批量导出')
        self.plan('new')
        self.assertEqual(self.task('new')['status'], 'planned')

    def test_reopening_preserves_cancelled_tasks_and_does_not_replay(self):
        self.plan(); self.call('dispatch'); self.call('cancel')
        reopened = self.bind_new_human()
        self.assertEqual(reopened['status'], 'active')
        self.assertEqual(self.task('a')['status'], 'cancelled')
        self.assertEqual(self.call('dispatch')['started_count'], 0)
        self.assertEqual(len(self.started), 1)

    def test_new_user_does_not_reopen_stop_still_in_flight(self):
        self.plan(); self.call('dispatch')
        self.service.stop_task = lambda handle: None
        self.assertEqual(self.call('cancel')['status'], 'cancelling')
        self.assertEqual(self.bind_new_human()['status'], 'cancelling')
        self.assert_code('state', lambda: self.plan('new'))

    def test_new_user_invalidates_project_review_and_requires_new_publication(self):
        self.call('plan', {'criteria': [{'id': 'main', 'description': '实际生成文件'}]}, cas=True)
        self.publish(''); self.review(''); self.call('complete', {}, cas=True)
        previous_publication = self.service.get(self.team['id'])['publication']['id']
        state = self.bind_new_human()
        self.assertEqual(state['publication']['id'], previous_publication)
        self.assertFalse(state['review']['current'])
        self.assert_code('acceptance', lambda: self.call('complete', {}, cas=True))
        self.publish('')
        self.assert_code('acceptance', lambda: self.call('complete', {}, cas=True))
        self.review('')
        self.assertEqual(self.call('complete', {}, cas=True)['status'], 'completed')

    def test_new_user_cannot_reuse_task_only_old_delivery_without_republishing(self):
        self.plan(); self.call('dispatch'); self.settle(); self.publish(); self.review()
        self.publish(''); self.call('complete', {}, cas=True)
        state = self.bind_new_human()
        self.assertEqual(state['tasks'][0]['status'], 'accepted')
        self.assertEqual(state['criteria'], [])
        self.assert_code('acceptance', lambda: self.call('complete', {}, cas=True))
        self.publish('')
        self.assertEqual(self.call('complete', {}, cas=True)['status'], 'completed')

    def test_reopen_is_host_only_and_requires_bound_source_message(self):
        self.assert_code('ownership', lambda: self.service.reopen_for_user(self.context))
        self.plan(); self.call('dispatch')
        member = self.service.context_for_chat(self.started[0]['handle']['chat_id'])
        self.assert_code('permission', lambda: self.service.reopen_for_user(member))
        self.assertNotIn('reopen_for_user', SCHEMA['parameters']['properties']['action']['enum'])

    def test_cancel_waits_for_confirmed_stop_and_preserves_result(self):
        self.plan('a'); self.plan('b'); self.call('dispatch')
        state = self.call('cancel')
        self.assertEqual(state['status'], 'cancelled')
        self.assertEqual(len(self.stopped), 2)
        self.assertTrue(all(t['status'] == 'cancelled' for t in state['tasks']))
        self.assertTrue(all(t['attempts'][0]['result']['steps'] == 1 for t in self.service.get(self.team['id'])['tasks']))
        self.assert_code('state', lambda: self.call('resume'))

    def test_failed_stop_remains_cancelling(self):
        self.plan(); self.call('dispatch')
        self.service.stop_task = lambda handle: (_ for _ in ()).throw(OSError('still alive'))
        self.assertEqual(self.call('cancel')['status'], 'cancelling')
        self.assertEqual(self.task('a')['status'], 'stopping')

    def test_restart_preserves_interrupted_without_replaying(self):
        self.plan(); self.call('dispatch'); handle = self.started[0]['handle']
        self.service = self.make_service()
        self.assertEqual(self.task('a')['status'], 'interrupted')
        self.assertEqual(self.call('dispatch')['started'], [])
        self.assertEqual(len(self.started), 1)
        self.runs[handle['run_id']] = {'status': 'complete', 'text': 'finished during restart', 'steps': 2}
        self.service.tick(self.team['id'])
        self.assertEqual(self.task('a')['status'], 'returned')
        self.assertEqual(self.task('a')['attempts'][0]['result']['text'], 'finished during restart')

    def test_uncertain_start_does_not_retry_automatically(self):
        self.plan()
        self.service.start_task = lambda *args: (_ for _ in ()).throw(OSError('reply lost'))
        self.call('dispatch')
        self.assertEqual(self.task('a')['status'], 'interrupted')
        self.assertEqual(self.call('dispatch')['started'], [])
        self.assertEqual(len(self.task('a')['attempts']), 1)
        self.assert_code('state', lambda: self.plan())

    def test_explicit_step_budget_requires_reservations_and_keeps_unknown_spend(self):
        self.service.ensure('main-chat', 'project', settings={'workspace': str(self.workspace), 'budget': {'max_steps': 10, 'closeout_steps': 2}})
        self.plan('a', max_steps=5); self.plan('b', max_steps=5); self.plan('c')
        result = self.call('dispatch')
        self.assertEqual([x['task_id'] for x in result['started']], ['a'])
        self.assertEqual(len(result['waiting']), 2)
        self.assertEqual(result['team']['cost']['reserved_steps'], 5)
        self.settle('a')
        self.assertEqual(self.call('dispatch')['started'], [])

    def test_wait_wakes_for_message_without_model_polling(self):
        after = self.call('overview')['last_event']
        outcome = []
        waiter = threading.Thread(target=lambda: outcome.append(self.call('wait', {'after_event': after, 'timeout_seconds': 2})))
        waiter.start()
        self.call('message', {'text': '重要变化'})
        waiter.join(3)
        self.assertFalse(waiter.is_alive())
        self.assertGreater(outcome[0]['last_event'], after)
        self.assert_code('arguments', lambda: self.call('wait', {'timeout_seconds': float('nan')}))

    def test_wait_builds_one_snapshot_and_returns_settled_work_without_idle_sleep(self):
        self.plan()
        self.call('dispatch')
        self.settle()
        with patch.object(self.service, '_snapshot', wraps=self.service._snapshot) as snapshots, \
                patch.object(self.service.changed, 'wait', side_effect=AssertionError('no worker can progress')):
            result = self.call('wait', {'timeout_seconds': 2})
        self.assertEqual(result['tasks'][0]['status'], 'returned')
        self.assertIn('验收', result['wait_reason'])
        self.assertEqual(snapshots.call_count, 1)

    def test_wait_rechecks_coordinator_after_event(self):
        after = self.call('overview')['last_event']
        def rebind(_timeout):
            self.service.ensure('main-chat', 'project', coordinator={'run_id': 'replace', 'chat_id': 'main-chat'})
        with patch.object(self.service.changed, 'wait', side_effect=rebind):
            self.assert_code('ownership', lambda: self.call('wait', {'after_event': after, 'timeout_seconds': 2}))

    def test_scope_matching_handles_windows_paths_and_unknowns(self):
        self.assertTrue(conflicts({'write_scope': ['SRC\\App']}, {'write_scope': ['src/app/main.py']}))
        self.assertTrue(conflicts({'write_scope': ['..\\outside']}, {'write_scope': ['anywhere']}))
        self.assertFalse(conflicts({'write_scope': ['src/a.py']}, {'write_scope': ['src/b.py']}))

    def test_failed_receipt_is_allowed_for_rework_but_cannot_pass(self):
        self.plan(); self.call('dispatch'); self.settle(); self.publish()
        self.service.verify_evidence = lambda context, refs, target: [{**x, 'successful': False} for x in refs]
        self.assert_code('evidence', lambda: self.review())
        self.review(verdict='needs_revision', criteria=[{'id': 'criterion-a', 'status': 'failed', 'evidence': [{'message_id': 'failed', 'call_id': 'exit-1'}]}])
        self.assertEqual(self.task('a')['status'], 'needs_revision')

    def test_negative_review_cannot_reclassify_live_worker(self):
        self.plan(); self.call('dispatch'); self.publish()
        self.assert_code('state', lambda: self.review(verdict='needs_revision', criteria=[]))
        self.assertEqual(self.task('a')['status'], 'running')
        self.assertEqual(len(self.call('dispatch')['started']), 0)

    def test_completion_rechecks_files_after_acceptance(self):
        self.call('plan', {'criteria': [{'id': 'main', 'description': '文件可用'}]}, cas=True)
        self.publish(''); self.review('')
        (self.workspace / 'project.txt').write_text('changed after review')
        self.assert_code('version', lambda: self.call('complete', {}, cas=True))

    def test_task_aware_selection_and_role_context_are_preserved(self):
        self.service.select_route = lambda team, task, routes: next(r for r in routes if r['route_id'] == ('relay' if task['role'] == 'reviewer' else 'official'))
        self.plan('a', role='reviewer', context='原文入口', selection_reason='需要独立核对')
        self.call('dispatch')
        self.assertEqual(self.started[0]['route']['route_id'], 'relay')
        self.assertIn('原文入口', self.started[0]['package'])
        self.assertEqual(self.call('overview')['tasks'][0]['selection_reason'], '需要独立核对')

    def test_member_package_includes_only_the_assigned_role_brief(self):
        for role, duty in (('secretary', '交负责人决定'), ('frontend', '用户入口'),
                           ('backend', '异常路径'), ('reviewer', '由负责人验收')):
            self.plan(role, role=role)
            package = build_task_package(self.team, self.task(role))
            self.assertIn(duty, package)
            self.assertEqual('秘书辅助' in package, role == 'secretary')

    @staticmethod
    def effort_capability(*levels):
        return {'mode': 'level' if levels else 'none', 'account_token': 'private-token',
                'options': [{'value': level, 'status': 'verified', 'trace': 'private-trace'} for level in levels]}

    def test_effort_priority_and_independent_role_bindings(self):
        self.routes[0].update(effort='high', effort_capability=self.effort_capability('low', 'medium', 'high'))
        self.service.ensure('main-chat', 'project', settings={'role_bindings': {
            'backend': {'effort': 'medium'}, 'secretary': {'effort': 'auto'},
            'frontend': {'route_id': 'official', 'effort': ''}, 'reviewer': {'route_id': 'official'}}})
        for name, role, dispatch, origin, level in (
                ('fixed', 'backend', 'low', 'role', 'medium'),
                ('inherit', 'reviewer', 'low', 'route', 'high'),
                ('reset', 'frontend', 'low', 'role', ''),
                ('planned', 'secretary', '', 'task', 'medium'),
                ('once', 'secretary', 'low', 'dispatch', 'low')):
            with self.subTest(name=name):
                self.plan(name, role=role, effort='medium')
                self.call('dispatch', {'task_id': name, 'effort': dispatch})
                attempt = self.task(name)['attempts'][0]
                choice = attempt['selection']
                self.assertEqual(choice['source'], 'role' if role in ('frontend', 'reviewer') else 'recommend')
                self.assertEqual(choice['effort_source'], origin)
                self.assertEqual(choice['effective_effort'], level)
                self.assertEqual(self.started[-1]['route']['role_effort'], level)
                self.assertEqual(attempt['route']['effort'], level)
                self.assertEqual(self.task(name)['effort'], 'medium')
        self.assertEqual(self.routes[0]['effort'], 'high')

    def test_auto_effort_per_task_and_revision_feedback(self):
        self.routes[0].update(effort='auto', effort_capability=self.effort_capability('low', 'medium', 'high'))
        self.plan('simple', role='secretary')
        self.plan('audit', role='reviewer', effort='auto')
        self.plan('routine', role='frontend')
        self.call('dispatch')
        for name, level in [('simple', 'low'), ('audit', 'high'), ('routine', 'medium')]:
            attempt = self.task(name)['attempts'][0]
            self.assertEqual(attempt['route']['effort'], level)
            self.assertEqual(attempt['selection']['requested_effort'], 'auto')
        self.assertIn('审查任务', self.task('audit')['attempts'][0]['selection']['effort_reason'])
        self.settle('routine')
        self.publish('routine')
        self.review('routine', verdict='needs_revision', criteria=[])
        self.call('dispatch', {'task_id': 'routine'})
        self.assertEqual([a['route']['effort'] for a in self.task('routine')['attempts']], ['medium', 'high'])
        self.assertIn('返工', self.task('routine')['attempts'][-1]['selection']['effort_reason'])

    def test_effort_filter_prefers_compatible_route_but_does_not_block(self):
        self.routes[0]['effort_capability'] = self.effort_capability('medium')
        self.routes[1]['effort_capability'] = self.effort_capability('high')
        self.service.select_route = lambda team, task, routes: routes
        self.plan('prefer', effort='high', selection_reason='需要交叉检查')
        self.plan('bound', route_id='official', effort='high')
        self.plan('unavailable', effort='max')
        self.assertEqual(self.call('dispatch')['started_count'], 3)
        first = self.task('prefer')['attempts'][0]
        self.assertEqual(first['route']['route_id'], 'relay')
        self.assertIn('需要交叉检查', first['selection']['reasons'])
        for name in ('bound', 'unavailable'):
            attempt = self.call('overview', {'section': 'attempts', 'task_id': name})['attempts'][0]
            self.assertEqual(attempt['route']['route_id'], 'official')
            self.assertEqual(attempt['route']['effort'], '')
            self.assertIn('不支持', attempt['selection']['effort_reason'])
        routes = self.call('overview', {'section': 'routes'})['routes']
        self.assertEqual(routes[1]['effort_capability']['options'][0]['value'], 'high')
        self.assertNotIn('private-', str(routes))
        self.assertNotIn('private-', self.started[0]['package'])

    def test_auto_effort_marks_untested_levels_and_no_suitable_level(self):
        self.routes[0]['effort_capability'] = self.effort_capability('low')
        self.routes[0]['effort_capability']['options'][0]['status'] = 'unverified'
        self.routes[1]['effort_capability'] = self.effort_capability()
        self.plan('one', effort='auto', route_id='official')
        self.plan('two', effort='auto', route_id='relay')
        self.assertEqual(self.call('dispatch')['started_count'], 2)
        first = self.task('one')['attempts'][0]['selection']
        second = self.task('two')['attempts'][0]['selection']
        self.assertEqual(first['effective_effort'], 'low')
        self.assertIn('尚未实测', first['effort_reason'])
        self.assertEqual(second['effective_effort'], '')
        self.assertIn('来源默认', second['effort_reason'])

    def test_automatic_assignment_prefers_an_adjustable_route_without_breaking_bindings(self):
        self.routes[0]['effort_capability'] = self.effort_capability()
        self.routes[1]['effort_capability'] = self.effort_capability('low', 'medium', 'high')
        self.service.select_route = lambda team, task, routes: routes
        self.service.ensure('main-chat', 'project', settings={'role_bindings': {
            'secretary': {'effort': 'auto'}, 'frontend': {'effort': ''},
            'backend': {'route_id': 'official', 'effort': 'auto'}}})
        for name, role, planned, override, expected, level in (
                ('role', 'secretary', '', '', 'relay', 'low'),
                ('task', 'reviewer', 'auto', '', 'relay', 'high'),
                ('dispatch', 'other', 'low', 'auto', 'relay', 'medium'),
                ('reset', 'frontend', 'auto', 'auto', 'official', ''),
                ('bound', 'backend', 'auto', '', 'official', '')):
            with self.subTest(name=name):
                self.plan(name, role=role, effort=planned)
                self.call('dispatch', {'task_id': name, 'effort': override})
                attempt = self.task(name)['attempts'][0]
                self.assertEqual(attempt['route']['route_id'], expected)
                self.assertEqual(attempt['route']['effort'], level)
        self.routes[0].update(effort='low', effort_capability=self.effort_capability('low', 'high'))
        self.plan('fixed', effort='auto', role='reviewer')
        self.call('dispatch', {'task_id': 'fixed'})
        self.assertEqual(self.task('fixed')['attempts'][0]['selection']['effort_source'], 'route')
        self.assertEqual(self.task('fixed')['attempts'][0]['route']['effort'], 'low')
        for route in self.routes:
            route.update(effort='', effort_capability=self.effort_capability())
        self.plan('fallback', effort='auto')
        self.assertEqual(self.call('dispatch', {'task_id': 'fallback'})['started_count'], 1)
        self.assertIn('来源默认', self.task('fallback')['attempts'][0]['selection']['effort_reason'])

    def test_automatic_reassignment_uses_current_capabilities_after_review(self):
        for route in self.routes:
            route.update(effort='auto', effort_capability=self.effort_capability('medium', 'high'))
        self.plan()
        self.call('dispatch')
        self.settle()
        self.publish()
        self.review(verdict='needs_revision', criteria=[])
        self.routes[0]['effort_capability'] = self.effort_capability()
        self.call('dispatch')
        self.assertEqual([(a['route']['route_id'], a['route']['effort']) for a in self.task('a')['attempts']],
                         [('official', 'medium'), ('relay', 'high')])

    def test_effort_preference_does_not_displace_healthy_route_with_unavailable_model(self):
        self.routes[0].update(effort_capability=self.effort_capability('high'), catalog_notice='型号当前不可用')
        self.routes[1]['effort_capability'] = self.effort_capability()
        self.plan('automatic', effort='auto')
        self.plan('fixed', effort='high')
        self.plan('explicit', route_id='official', effort='auto')
        self.assertEqual(self.call('dispatch')['started_count'], 3)
        for name in ('automatic', 'fixed'):
            attempt = self.task(name)['attempts'][0]
            self.assertEqual(attempt['route']['route_id'], 'relay')
            self.assertIn('来源默认', attempt['selection']['effort_reason'])
        self.assertEqual(self.task('explicit')['attempts'][0]['route']['route_id'], 'official')

    def test_legacy_task_without_effort_replans_without_invalidating_or_rerunning(self):
        self.plan()
        self.call('dispatch')
        self.settle()
        self.publish()
        self.review()
        with self.service._db(True) as db:
            payload = json.loads(db.execute("SELECT payload FROM team_tasks WHERE id='a'").fetchone()[0])
            payload.pop('effort')
            db.execute("UPDATE team_tasks SET payload=? WHERE id='a'", (json.dumps(payload),))
        before = self.task('a')['revision']
        self.plan()
        self.assertEqual(self.task('a')['revision'], before)
        self.assertEqual(self.task('a')['status'], 'accepted')

    def test_effort_checked_before_dispatch_and_preserved_on_partial_plan(self):
        self.plan(effort='auto')
        self.call('plan', {'tasks': [{'id': 'a', 'goal': '补充细节'}]}, cas=True)
        self.assertEqual(self.call('overview')['tasks'][0]['effort'], 'auto')
        for bad in ('nonexistent', True, ['high'], None):
            self.assert_code('arguments', lambda: self.plan(effort=bad))
            self.assert_code('arguments', lambda: self.call('dispatch', {'effort': bad}))
        self.assertEqual(self.started, [])
        self.call('dispatch', {'effort': 'high'})
        self.assertEqual(self.started[0]['route']['effort'], 'high')
        self.assertEqual(self.task('a')['effort'], 'auto')

    def test_member_package_leads_with_own_task_before_long_global_background(self):
        self.plan('alpha', goal='只写alpha结果', scope=['alpha.txt'])
        self.plan('beta', goal='只写beta结果', scope=['beta.txt'])
        background = '全局包含alpha和beta；beta负责编写另一模块。' * 400
        package = build_task_package({**self.team, 'goal': background}, self.task('alpha'), self.routes[0])
        self.assertIn('task_id: alpha', package[:300])
        self.assertIn('write_scope: ["alpha.txt"]', package[:300])
        self.assertIn('你自己的任务目标: 只写alpha结果', package[:300])
        self.assertLess(package.index('【自己的任务详情与验收条件】'), package.index(background))
        self.assertIn('【项目背景：用于理解协作，不是让你执行其他成员的任务】', package)

    def test_member_default_overview_locates_self_and_own_evidence_message(self):
        self.plan('alpha', goal='自己的目标', scope=['alpha.txt'])
        self.plan('beta', scope=['beta.txt'])
        self.call('dispatch')
        handle = self.started[0]['handle']
        member = self.service.context_for_chat(handle['chat_id'])
        # Caller-provided attempt labels must not replace the host ledger identity.
        member['attempt_id'] = 'invented-attempt'
        page = self.call('overview', context=member)
        self.assertEqual([task['id'] for task in page['tasks']], ['alpha'])
        self.assertEqual(page['task']['id'], 'alpha')
        self.assertEqual(page['self']['role'], 'member')
        self.assertEqual(page['self']['task_id'], 'alpha')
        self.assertEqual(page['self']['task_goal'], '自己的目标')
        self.assertEqual(page['self']['write_scope'], ['alpha.txt'])
        self.assertEqual(page['self']['attempt_id'], self.task('alpha')['attempts'][0]['id'])
        self.assertEqual(page['self']['message_id'], handle['message_id'])
        self.assertEqual(page['self']['evidence_message_id'], handle['message_id'])
        self.assertEqual(page['self']['run_id'], handle['run_id'])

    def test_explicit_team_and_peer_views_never_change_member_identity(self):
        self.plan('alpha'); self.plan('beta'); self.call('dispatch')
        handle = self.started[0]['handle']
        member = self.service.context_for_chat(handle['chat_id'])
        all_tasks = self.call('overview', {'section': 'tasks'}, member)
        self.assertEqual([task['id'] for task in all_tasks['tasks']], ['alpha', 'beta'])
        other = self.call('overview', {'task_id': 'beta'}, member)
        self.assertEqual(other['task']['id'], 'beta')
        for page in (all_tasks, other, self.call('overview', {'section': 'messages'}, member)):
            self.assertEqual(page['self']['task_id'], 'alpha')
            self.assertEqual(page['self']['message_id'], handle['message_id'])
        self.assertEqual(self.call('overview')['self']['role'], 'coordinator')
        self.assertEqual(len(self.call('overview')['tasks']), 2)

    def test_member_publication_keeps_current_evidence_identity_visible(self):
        self.plan('alpha'); self.call('dispatch')
        handle = self.started[0]['handle']
        member = self.service.context_for_chat(handle['chat_id'])
        result = self.publish('alpha', context=member)
        self.assertEqual(result['self']['task_id'], 'alpha')
        self.assertEqual(result['self']['message_id'], handle['message_id'])
        self.assertEqual(result['publication']['id'], self.task('alpha')['publication']['id'])

    def test_cancelled_task_can_explicitly_requeue_after_check(self):
        self.plan(); self.call('dispatch'); self.call('cancel')
        self.assert_code('recovery', lambda: self.call('requeue', {'task_id': 'a', 'reason': 'resume'}, cas=True))
        self.call('requeue', {'task_id': 'a', 'reason': '核对仅留下已保存文件，无待执行发布', 'effects_checked': True}, cas=True)
        self.assertEqual(self.task('a')['status'], 'planned')
        self.call('dispatch')
        self.assertEqual(len(self.task('a')['attempts']), 2)
        self.assertEqual(self.task('a')['attempts'][0]['status'], 'resolved')

    def test_unknown_start_requires_recovery_evidence(self):
        self.plan()
        self.service.start_task = lambda *args: (_ for _ in ()).throw(OSError('uncertain'))
        self.call('dispatch')
        args = {'task_id': 'a', 'reason': '已核对进程与目标文件', 'effects_checked': True}
        self.assert_code('recovery', lambda: self.call('requeue', args, cas=True))
        self.call('requeue', {**args, 'evidence': [{'message_id': 'verified-message', 'call_id': 'verified-call'}]}, cas=True)
        self.assertEqual(self.task('a')['status'], 'planned')

    def test_restart_requeue_refuses_still_alive_execution(self):
        self.plan(); self.call('dispatch'); self.service = self.make_service()
        self.assert_code('recovery', lambda: self.call('requeue', {'task_id': 'a', 'reason': 'retry', 'effects_checked': True}, cas=True))

    def test_tool_pagination_preserves_all_tasks_and_long_messages(self):
        for i in range(12):
            self.plan(str(i))
        first = self.call('overview', {'limit': 4})
        self.assertEqual(len(first['tasks']), 4)
        self.assertEqual(first['page']['next_offset'], 4)
        second = self.call('overview', first['page']['next_read_args']['args'])
        self.assertEqual(len(second['tasks']), 4)
        self.assertFalse({t['id'] for t in first['tasks']} & {t['id'] for t in second['tasks']})
        long = 'ABCDE' * 8000
        message = self.call('message', {'text': long})
        page = self.call('overview', {'section': 'messages', 'message_id': message['id'], 'text_limit': 8000})
        self.assertEqual(page['message']['text'], long[:8000])
        self.assertEqual(page['message']['next_text_offset'], 8000)
        self.assertLess(len(__import__('json').dumps(page, ensure_ascii=False)), 60000)
        self.assertEqual(self.service.get(self.team['id'])['messages'][0]['text'], long)

    def test_route_directory_is_paged_public_and_preserves_selection_fields(self):
        self.routes[0].update(harness='Official CLI', effort='high', billing_kind='subscription',
                              price={'input_per_million': 2, 'currency': 'USD'},
                              recommendation_reasons=['适合核对'], api_key='secret',
                              credential_ref='private-reference')
        overview = self.call('overview')
        self.assertEqual(overview['routes_count'], 2)
        self.assertNotIn('routes', overview)
        first = self.call('overview', {**overview['routes_read_args']['args'], 'limit': 1})
        self.assertEqual(first['page']['next_offset'], 1)
        route = first['routes'][0]
        self.assertEqual(route['harness'], 'Official CLI')
        self.assertEqual(route['effort'], 'high')
        self.assertEqual(route['price']['currency'], 'USD')
        self.assertEqual(route['billing_kind'], 'subscription')
        self.assertEqual(route['recommendation_reasons'], ['适合核对'])
        self.assertNotIn('api_key', route)
        self.assertNotIn('credential_ref', route)
        second = self.call('overview', first['page']['next_read_args']['args'])
        self.assertEqual(second['routes'][0]['route_id'], 'relay')
        self.assertIsNone(second['page']['next_offset'])
        self.plan(); self.call('dispatch')
        member = self.service.context_for_chat(self.started[0]['handle']['chat_id'])
        self.assertEqual(self.call('overview', {'section': 'routes'}, member)['routes_count'], 2)

    def test_long_route_observations_have_full_text_readback(self):
        self.routes[0]['observations'] = [{'id': str(i), 'summary': 'evidence' * 1000} for i in range(20)]
        page = self.call('overview', {'section': 'routes', 'limit': 1})
        self.assertLess(len(__import__('json').dumps(page, ensure_ascii=False)), 60000)
        self.assertEqual(page['routes'][0]['observations_count'], 20)
        detail = self.call('overview', {**page['routes'][0]['read_args']['args'], 'text_limit': 4000})
        self.assertEqual(detail['route_text']['next_text_offset'], 4000)
        self.assertEqual(len(detail['route_text']['text']), 4000)

    def test_long_attempt_result_has_explicit_text_readback(self):
        self.plan(); self.call('dispatch')
        attempt = self.task('a')['attempts'][0]
        self.runs[attempt['handle']['run_id']] = {'status': 'complete', 'text': 'result' * 20000}
        self.service.tick(self.team['id'])
        page = self.call('overview', {'section': 'attempts', 'task_id': 'a', 'attempt_id': attempt['id'], 'text_offset': 8000})
        self.assertEqual(len(page['attempt_text']['text']), 8000)
        self.assertEqual(page['attempt_text']['next_text_offset'], 16000)
        self.assertEqual(page['attempts'][0]['text_chars'], 120000)
        self.assertLess(len(__import__('json').dumps(page, ensure_ascii=False)), 60000)

    def test_attempt_receipt_index_is_paged_scoped_and_never_a_verdict(self):
        self.plan('a')
        self.plan('b')
        self.call('dispatch')
        attempt = self.task('a')['attempts'][0]
        handle = attempt['handle']
        message = handle['message_id']
        self.runs[handle['run_id']] = {'status': 'complete', 'evidence': [
            {'message_id': message, 'call_id': 'check-1', 'name': 'run_command', 'secret': 'not-public'},
            {'message_id': 'wrong', 'call_id': 'not-public', 'name': 'run_command'},
            {'message_id': message, 'call_id': 'chat-1', 'name': 'project_team'},
            {'message_id': message, 'call_id': 'check-2', 'name': 'read_file', 'successful': True}]}
        self.assertNotIn('check-1', str(self.call('overview')))
        attempts = self.call('overview', {'section': 'attempts', 'task_id': 'a'})
        read = attempts['attempts'][0]['evidence_read_args']
        page = self.call(read['action'], {**read['args'], 'limit': 1})
        self.assertEqual(page['page']['total'], 2)
        self.assertEqual(page['evidence'], [{'message_id': message, 'call_id': 'check-1', 'name': 'run_command'}])
        following = self.call(**page['page']['next_read_args'])
        self.assertEqual(following['evidence'], [{'message_id': message, 'call_id': 'check-2', 'name': 'read_file'}])
        self.assertNotIn('not-public', str(page))
        self.assert_code('missing', lambda: self.call('overview', {**read['args'], 'task_id': 'b'}))
        self.assertEqual(self.call('overview', {'section': 'evidence', 'task_id': 'a'})['evidence'], [])

    def test_unknown_effect_failure_is_not_automatically_retried(self):
        self.plan(); self.call('dispatch')
        attempt = self.task('a')['attempts'][0]
        self.runs[attempt['handle']['run_id']] = {'status': 'error', 'unknown_effect': True, 'text': 'no final external receipt'}
        self.service.tick(self.team['id'])
        self.assertEqual(self.task('a')['status'], 'interrupted')
        self.assertEqual(self.call('dispatch')['started_count'], 0)
        self.assert_code('recovery', lambda: self.call('requeue', {'task_id': 'a', 'reason': '仅自述核对', 'effects_checked': True}, cas=True))

    def test_downstream_publication_keeps_upstream_stale_marker(self):
        self.plan('a'); self.plan('b', dependencies=['a'])
        self.call('dispatch'); self.settle('a'); self.publish('a'); self.review('a')
        self.call('dispatch'); self.publish('a', content='new upstream')
        self.publish('b', content='concurrent downstream')
        self.assertTrue(self.task('b')['input_stale'])

    def test_host_evidence_authorization_rejects_old_coordinator(self):
        old = dict(self.context)
        self.service.ensure('main-chat', 'project', coordinator={'run_id': 'new-root'})
        self.assert_code('ownership', lambda: self.service.authorize(old, 'overview'))

    def test_verified_live_worker_can_reattach_without_new_attempt(self):
        self.plan(); self.call('dispatch')
        handle = self.started[0]['handle']
        self.service = self.make_service()
        member = self.service.context_for_chat(handle['chat_id'], handle['run_id'])
        self.assert_code('state', lambda: self.call('message', {'text': 'before reattach'}, member))
        result = self.service.restore_attempt(member)
        self.assertTrue(result['restored'])
        self.call('message', {'text': 'same worker continued'}, member)
        self.assertEqual(len(self.task('a')['attempts']), 1)
        self.assertEqual(self.task('a')['status'], 'running')
        self.assertEqual(len(self.started), 1)


if __name__ == '__main__':
    unittest.main()
