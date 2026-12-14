"""Backend A contracts using synthetic hosts and temporary SQLite databases."""
import copy
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import mw_paths
import ui_theme
from project_team import ProjectTeamError
from team_presets import TeamPresets
from team_routes import TeamRouteError, TeamRoutes, configuration_fingerprint, route_id
from team_scores import failure_kind, insert_evaluation, read_score_history
from tests import test_project_team as team_fixture
from tests import test_team_routes as route_fixture
from tests import test_team_config_runtime as runtime_fixture
from tests import test_team_budget as budget_fixture


class ReadingPreferenceTests(unittest.TestCase):
    def test_defaults_legacy_and_all_choices_roundtrip(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(ui_theme.load(root)['read_size'], 'standard')
            (root / ui_theme.FILE_NAME).write_text('{"mode":"mono"}', encoding='utf-8')
            self.assertEqual(ui_theme.load(root)['read_font'], 'system')
            for size in ('compact', 'standard', 'large'):
                for font in ('system', 'noto', 'serif'):
                    saved = ui_theme.save(root, {'mode': 'mono', 'read_size': size, 'read_font': font})
                    self.assertEqual(ui_theme.load(root), saved)
                    self.assertEqual((saved['read_size'], saved['read_font']), (size, font))

    def test_invalid_choices_do_not_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ui_theme.save(root, {'mode': 'mono', 'read_size': 'large'})
            before = (root / ui_theme.FILE_NAME).read_bytes()
            for field in ('read_size', 'read_font'):
                for value in ('bad', None, [], {}, False, 3):
                    with self.subTest(field=field, value=value), self.assertRaisesRegex(ValueError, '阅读'):
                        ui_theme.save(root, {'mode': 'mono', field: value})
            self.assertEqual(before, (root / ui_theme.FILE_NAME).read_bytes())


class RoleSettingsTests(unittest.TestCase):
    setUp = route_fixture.TeamRoutesTests.setUp
    save = route_fixture.TeamRoutesTests.save

    def test_old_settings_and_snapshot_default_empty_bindings(self):
        self.assertEqual(self.routes.settings()['role_bindings'], {})
        self.save(strategy='quality')
        self.assertEqual(TeamRoutes(self.temp.name).settings()['role_bindings'], {})
        presets = TeamPresets(self.temp.name, self.routes)
        saved = presets.save('旧配置', {}, 0)['preset']
        presets.record_history({}, {'provider': 'official', 'model': 'model-x'}, 'p')
        doc = json.loads(presets.path.read_text(encoding='utf-8'))
        for key in ('presets', 'history'):
            doc[key][0]['settings'].pop('role_bindings')
        presets.path.write_text(json.dumps(doc), encoding='utf-8')
        self.assertEqual(presets.resolve({'mode': 'preset', 'id': saved['id']})['role_bindings'], {})
        history = presets.listing('p')['history'][0]
        self.assertEqual(presets.resolve({'mode': 'history', 'id': history['id']}, 'p')['role_bindings'], {})

    def test_allowed_validation_inheritance_revision_and_null(self):
        identity = route_id('official', 'model-x')
        self.save(allowed_routes=[identity], role_bindings={'backend': {'route_id': identity, 'effort': 'medium'}, 'secretary': None})
        self.assertNotIn('secretary', self.routes.settings()['role_bindings'])
        self.assertEqual(self.routes.settings('p')['role_bindings']['backend']['effort'], 'medium')
        self.routes.save_settings({'revision': 1, 'role_bindings': {}}, 'p')
        self.assertEqual(self.routes.settings('p')['role_bindings'], {})
        self.routes.save_settings({'revision': 2, 'inherit': ['role_bindings']}, 'p')
        self.assertIn('backend', self.routes.settings('p')['role_bindings'])
        before = self.routes.path.read_bytes()
        for change in ({'allowed_routes': []}, {'role_bindings': {'backend': {'route_id': 'other::model'}}},
                       {'role_bindings': {'director': {'route_id': identity}}},
                       {'role_bindings': {'backend': {'route_id': identity, 'effort': 'bogus'}}}):
            with self.assertRaises(TeamRouteError):
                self.save(**change)
            self.assertEqual(before, self.routes.path.read_bytes())
        with self.assertRaises(TeamRouteError):
            self.routes.save_settings({'revision': 0, 'role_bindings': {}})

    def test_binding_snapshots_and_fingerprints(self):
        identity = 'official::model-x'
        values = self.save(allowed_routes=[identity], role_bindings={'backend': {'route_id': identity}})
        presets = TeamPresets(self.temp.name, self.routes)
        saved = presets.save('角色配置', values, 0)['preset']
        history = presets.record_history(values, {'provider': 'official', 'model': 'model-x'}, 'p')
        original = configuration_fingerprint(values)
        route_before = self.routes.catalog()[0]['config_fingerprint']
        self.save(role_bindings={})
        self.assertNotEqual(configuration_fingerprint(self.routes.settings()), original)
        self.assertNotEqual(self.routes.catalog()[0]['config_fingerprint'], route_before)
        for selection in ({'mode': 'preset', 'id': saved['id']}, {'mode': 'history', 'id': history['id']}):
            self.assertIn('backend', presets.resolve(selection, 'p')['role_bindings'])


class TeamRoleReviewTests(unittest.TestCase):
    setUp = team_fixture.ProjectTeamTests.setUp
    make_service = team_fixture.ProjectTeamTests.make_service
    start = team_fixture.ProjectTeamTests.start
    stop = team_fixture.ProjectTeamTests.stop
    inspect = team_fixture.ProjectTeamTests.inspect
    verify = team_fixture.ProjectTeamTests.verify
    call = team_fixture.ProjectTeamTests.call
    task = team_fixture.ProjectTeamTests.task
    plan = team_fixture.ProjectTeamTests.plan
    settle = team_fixture.ProjectTeamTests.settle
    publish = team_fixture.ProjectTeamTests.publish
    review = team_fixture.ProjectTeamTests.review
    assert_code = team_fixture.ProjectTeamTests.assert_code

    def evaluations(self, task_id=None):
        with self.service._db() as db:
            rows = [json.loads(r['payload']) for r in db.execute('SELECT payload FROM team_evaluations ORDER BY rowid')]
        return [r for r in rows if task_id is None or r['task_id'] == task_id]

    def execute(self, identity='work', **values):
        self.plan(identity, **values)
        self.call('dispatch', {'task_id': identity})
        self.settle(identity)
        self.publish(identity)
        self.review(identity)

    def audit(self, targets, *, identity='audit', route='relay', role='审阅'):
        self.plan(identity, role=role, route_id=route, dependencies=[t['task_id'] for t in targets], review_targets=targets)
        self.call('dispatch', {'task_id': identity})
        member = self.service.context_for_chat(self.started[-1]['handle']['chat_id'])
        self.publish(identity, context=member)
        self.settle(identity)
        self.review(identity)

    def test_role_normalization_and_free_text(self):
        aliases = {'秘书': 'secretary', '前端': 'frontend', '后端': 'backend', '审查': 'reviewer',
                   '审核': 'reviewer', '审阅': 'reviewer', 'reviewer': 'reviewer', '自由岗位': '自由岗位'}
        for index, (raw, expected) in enumerate(aliases.items()):
            identity = 'role-' + str(index)
            self.plan(identity, role=raw)
            self.assertEqual(self.task(identity)['role'], expected)

    def test_legacy_settings_rebinding_keeps_revision_when_unchanged(self):
        before = self.service.get(self.team['id'])['revision']
        current = self.service.ensure('main-chat', 'project', settings={'workspace': str(self.workspace)})
        self.assertEqual(current['revision'], before)
        self.assertEqual(current['settings']['role_bindings'], {})

    def test_three_selection_priorities_and_permission(self):
        self.service.ensure('main-chat', 'project', settings={'workspace': str(self.workspace),
            'role_bindings': {'backend': {'route_id': 'relay', 'effort': 'medium'}}})
        self.service.select_route = lambda team, task, routes: [routes[0]]
        self.plan('explicit', role='后端', route_id='official')
        self.plan('bound', role='backend')
        self.plan('recommended', role='other')
        self.call('dispatch')
        for identity, source, route in [('explicit', 'task', 'official'), ('bound', 'role', 'relay'),
                                         ('recommended', 'recommend', 'official')]:
            attempt = self.task(identity)['attempts'][0]
            self.assertEqual(attempt['selection']['source'], source)
            self.assertEqual(attempt['route']['route_id'], route)
            self.assertEqual(attempt['permission'], 'full')
            self.assertTrue(attempt['selection']['reasons'])
        self.assertEqual(self.task('bound')['attempts'][0]['route']['effort'], 'medium')
        self.assertIsNone(self.task('recommended')['attempts'][0]['selection']['role'])
        self.assertEqual(self.call('overview', {'section': 'attempts', 'task_id': 'bound'})['attempts'][0]['permission'], 'full')

    def test_attempt_config_identity_is_frozen(self):
        self.plan('work', role='backend')
        self.call('dispatch')
        fingerprint = self.task('work')['attempts'][0]['config_fingerprint']
        self.service.ensure('main-chat', 'project', settings={'workspace': str(self.workspace), 'strategy': 'quality'})
        self.settle('work')
        self.publish('work')
        self.review('work')
        self.assertEqual(self.evaluations()[0]['config_fingerprint'], fingerprint)

    def test_reviews_revisions_failures_and_idempotency(self):
        self.plan('work', role='backend')
        self.call('dispatch')
        self.settle('work')
        self.publish('work')
        self.review('work', 'needs_revision')
        self.review('work', 'needs_revision')
        self.assertEqual(len(self.evaluations()), 1)
        self.call('dispatch')
        self.settle('work')
        self.publish('work', content='revised')
        self.review('work')
        self.review('work')
        records = self.evaluations()
        self.assertEqual([r['verdict'] for r in records], ['needs_revision', 'accepted'])
        self.assertEqual(records[1]['revision_index'], 1)
        self.assertFalse(records[1]['first_pass'])
        self.assertEqual(self.service.scores()['roles'][0]['routes'][0]['samples'], 2)
        self.plan('bad', role='backend')
        self.call('dispatch', {'task_id': 'bad'})
        self.settle('bad', 'failed')
        self.service.tick(self.team['id'])
        self.assertEqual(len(self.evaluations('bad')), 1)
        self.assertEqual(self.evaluations('bad')[0]['verdict'], 'failed')

    def test_cancel_and_restart_are_recorded_once(self):
        self.plan('stop', role='backend')
        self.call('dispatch')
        self.call('cancel')
        self.service.tick(self.team['id'])
        self.assertEqual([r['verdict'] for r in self.evaluations()], ['cancelled'])
        self.assertFalse(self.evaluations()[0]['independent'])
        self.assertEqual(self.service.scores()['roles'][0]['routes'][0]['samples'], 1)

    def test_infra_terminal_attempt_keeps_trace_without_capability_penalty(self):
        self.plan('work', role='backend')
        self.call('dispatch')
        attempt = self.task('work')['attempts'][0]
        self.runs[attempt['handle']['run_id']] = {'status': 'error', 'error': 'HTTP 429 upstream rate limit'}
        self.service.tick(self.team['id'])
        event = self.evaluations()[0]
        self.assertEqual(event['failure_kind'], 'infra')
        row = self.service.scores()['roles'][0]['routes'][0]
        self.assertEqual((row['samples'], row['infra_samples'], row['score']), (0, 1, 0.5))

    def test_restart_migrates_database_and_records_infra(self):
        self.plan('work')
        self.call('dispatch')
        self.service = self.make_service()
        self.assertEqual(self.evaluations()[0]['failure_kind'], 'infra')
        self.assertEqual(self.service.scores()['roles'][0]['routes'][0]['samples'], 0)
        self.service = self.make_service()
        self.assertEqual(len(self.evaluations()), 1)
        with self.service._db(True) as db:
            db.execute('ALTER TABLE team_attempts DROP COLUMN details')
            db.execute('DROP TABLE team_evaluations')
            db.execute('DROP TABLE team_ratings')
        self.service = self.make_service()
        self.assertEqual(self.task('work')['attempts'][0]['permission'], 'full')
        self.assertEqual(self.service.scores()['roles'], [])

    def test_bound_report_covers_current_version_and_supplies_independent_identity(self):
        self.service.ensure('main-chat', 'project', settings={'workspace': str(self.workspace), 'review_policy': 'independent'})
        self.execute(role='backend')
        manifest = self.task('work')['publication']['manifest_sha256']
        self.audit([{'task_id': 'work'}])
        report = self.task('audit')['publication']
        self.assertEqual(report['review_targets'], [{'task_id': 'work', 'manifest_sha256': manifest}])
        event = self.evaluations('work')[-1]
        self.assertTrue(event['independent'])
        self.assertFalse(event['self_eval'])
        self.assertEqual(event['reviewer_route_id'], 'relay')
        self.assertEqual(event['reviewed_by'], self.task('audit')['attempts'][0]['handle']['run_id'])
        self.assertEqual(self.service.scores()['roles'][0]['routes'][0]['independent_samples'], 1)
        self.publish('')
        self.assertEqual(self.call('complete', {}, cas=True)['status'], 'completed')

    def test_same_route_is_self_eval_and_does_not_cover_independent_policy(self):
        self.service.ensure('main-chat', 'project', settings={'workspace': str(self.workspace), 'review_policy': 'independent'})
        self.execute(role='backend')
        self.audit([{'task_id': 'work'}], route='official')
        event = self.evaluations('work')[-1]
        self.assertTrue(event['self_eval'])
        self.assertFalse(event['independent'])
        self.publish('')
        self.assert_code('acceptance', lambda: self.call('complete', {}, cas=True))

    def test_independent_review_prefers_different_execution_route_before_effort(self):
        self.service.ensure('main-chat', 'project', settings={'workspace': str(self.workspace), 'review_policy': 'independent'})
        self.routes[0]['effort_capability'] = {'mode': 'level', 'options': [{'value': 'high', 'status': 'verified'}]}
        self.routes[1]['effort_capability'] = {'mode': 'none', 'options': []}
        self.service.select_route = lambda team, task, routes: routes
        self.execute(role='backend')
        self.plan('audit', role='reviewer', dependencies=['work'], review_targets=[{'task_id': 'work'}], effort='auto')
        self.assertEqual(self.call('dispatch')['started_count'], 1)
        attempt = self.task('audit')['attempts'][0]
        self.assertEqual(attempt['route']['route_id'], 'relay')
        self.assertIn('独立审核', str(attempt['selection']['reasons']))
        member = self.service.context_for_chat(self.started[-1]['handle']['chat_id'])
        self.publish('audit', context=member)
        self.settle('audit')
        self.review('audit')
        self.publish('')
        self.assertEqual(self.call('complete', cas=True)['status'], 'completed')

    def test_independent_review_keeps_fixed_route_and_reports_conflict(self):
        self.service.ensure('main-chat', 'project', settings={'workspace': str(self.workspace),
            'review_policy': 'independent', 'role_bindings': {'reviewer': {'route_id': 'official'}}})
        self.execute()
        self.plan('audit', role='reviewer', dependencies=['work'], review_targets=[{'task_id': 'work'}])
        result = self.call('dispatch')
        self.assertEqual(self.task('audit')['attempts'][0]['route']['route_id'], 'official')
        self.assertIn('独立审核', result['started'][0]['review_warning'])

    def test_each_execution_task_needs_current_coverage(self):
        self.service.ensure('main-chat', 'project', settings={'workspace': str(self.workspace), 'review_policy': 'independent'})
        self.execute('first', role='backend')
        self.execute('second', role='frontend')
        self.audit([{'task_id': 'first'}])
        self.publish('')
        with self.assertRaisesRegex(ProjectTeamError, 'second'):
            self.call('complete', {}, cas=True)

    def test_target_updates_after_dispatch_cannot_be_published_as_reviewed(self):
        self.execute(role='backend')
        self.plan('audit', role='reviewer', route_id='relay', review_targets=[{'task_id': 'work'}])
        self.call('dispatch', {'task_id': 'audit'})
        member = self.service.context_for_chat(self.started[-1]['handle']['chat_id'])
        self.publish('work', content='updated')
        self.assert_code('review_targets', lambda: self.publish('audit', context=member))

    def test_coordinator_publication_cannot_forge_member_coverage(self):
        self.execute()
        self.plan('audit', role='reviewer', route_id='relay', review_targets=[{'task_id': 'work'}])
        self.call('dispatch', {'task_id': 'audit'})
        self.settle('audit')
        self.publish('audit')
        self.review('audit')
        self.assertNotIn('review_targets', self.task('audit')['publication'])
        self.assertEqual(len(self.evaluations('work')), 1)

    def test_report_must_cover_manifest_current_at_final_delivery(self):
        self.service.ensure('main-chat', 'project', settings={'workspace': str(self.workspace), 'review_policy': 'independent'})
        self.execute(role='backend')
        self.audit([{'task_id': 'work'}])
        self.publish('work', content='changed after audit')
        self.review('work')
        self.publish('')
        with self.assertRaises(ProjectTeamError):
            self.call('complete', {}, cas=True)
        self.assertFalse(self.evaluations('work')[-1]['independent'])

    def test_explicit_redispatch_only_for_outdated_reviewer_report(self):
        self.service.ensure('main-chat', 'project', settings={'workspace': str(self.workspace), 'review_policy': 'independent'})
        self.execute(role='backend')
        self.audit([{'task_id': 'work'}])
        self.assertEqual(self.call('dispatch', {'task_id': 'audit'})['started_count'], 0)
        self.publish('work', content='updated')
        self.review('work')
        self.assertEqual(self.call('dispatch')['started_count'], 0)
        self.assertEqual(self.call('overview', {'task_id': 'audit'})['task']['outdated_review_targets'], ['work'])
        result = self.call('dispatch', {'task_id': 'audit'})
        self.assertEqual(result['started_count'], 1, result['waiting'])
        self.assertEqual(self.call('dispatch', {'task_id': 'audit'})['started_count'], 0)
        member = self.service.context_for_chat(self.started[-1]['handle']['chat_id'])
        self.publish('audit', context=member)
        self.settle('audit')
        self.review('audit')
        self.publish('')
        self.assertEqual(self.call('complete', cas=True)['status'], 'completed')
        self.assertEqual(len(self.task('work')['attempts']), 1)

    def test_same_run_identity_is_self_eval_even_if_route_differs(self):
        self.execute(role='backend')
        self.audit([{'task_id': 'work'}])
        work = self.task('work')['attempts'][0]
        audit = self.task('audit')['attempts'][0]
        with self.service._db(True) as db:
            publication = self.service._publication(db, self.team['id'], 'audit')
            fake_audit = {**audit, 'route': json.dumps(audit['route']),
                          'handle': json.dumps({'run_id': work['handle']['run_id']})}
            self.service._record_evaluation(db, work['id'], 'accepted', key='same-run-test',
                report={'attempt': fake_audit, 'publication': publication})
        self.assertTrue(self.evaluations('work')[-1]['self_eval'])
        self.assertFalse(self.evaluations('work')[-1]['independent'])

    def test_review_targets_validation_and_fixed_manifest(self):
        for values in ([{'task_id': 'missing'}], [{'task_id': 'work', 'manifest_sha256': 'bad'}]):
            self.assert_code('review_targets', lambda: self.plan('audit', role='reviewer', review_targets=values))
        self.execute()
        self.assert_code('review_targets', lambda: self.plan('other', role='backend', review_targets=[{'task_id': 'work'}]))
        self.plan('audit', role='reviewer', review_targets=[{'task_id': 'work', 'manifest_sha256': '0' * 64}])
        result = self.call('dispatch', {'task_id': 'audit'})
        self.assertEqual(result['started_count'], 0)
        self.assertIn('版本', result['waiting'][0]['reason'])
        self.assertIn('plan', result['waiting'][0]['reason'])

    def test_task_and_team_ratings_replace_and_keep_attribution(self):
        self.execute(role='backend')
        self.service.rate(self.team['id'], 1, ['返工较多'], '初评')
        self.service.rate(self.team['id'], 5, ['沟通好'], '更新')
        self.assertEqual(self.service.get(self.team['id'])['rating']['stars'], 5)
        result = self.service.scores()
        self.assertEqual(result['configs'][0]['user_samples'], 1)
        self.assertIsNone(result['roles'][0]['routes'][0]['user_stars'])
        self.service.rate(self.team['id'], 3, ['理解准确'], '', 'work')
        self.service.rate(self.team['id'], 4, ['一次到位'], '', 'work')
        result = self.service.scores()
        self.assertEqual(result['roles'][0]['routes'][0]['user_stars'], 4)
        self.assertEqual(result['roles'][0]['routes'][0]['user_samples'], 1)
        self.assertEqual(result['configs'][0]['user_stars'], 5)
        self.assertEqual(self.task('work')['rating']['stars'], 4)
        self.service.rate(self.team['id'], 2, [], task_id='')
        self.assertEqual(self.service.get(self.team['id'])['rating']['stars'], 2)

    def test_invalid_ratings_are_atomic(self):
        self.execute()
        for stars in (0, 6, True, 2.5, '5', None):
            with self.assertRaises(ProjectTeamError):
                self.service.rate(self.team['id'], stars, [])
        for tags in (None, ['自造标签'], '沟通好', [1]):
            with self.assertRaises(ProjectTeamError):
                self.service.rate(self.team['id'], 4, tags)
        with self.assertRaises(ProjectTeamError):
            self.service.rate(self.team['id'], 4, [], task_id='foreign')
        self.assertIsNone(self.service.get(self.team['id'])['rating'])

    def test_score_shrinkage_independence_users_infra_and_suggestion_threshold(self):
        def add(identity, route, *, role='backend', independent=True, verdict='accepted', kind='model'):
            value = {'id': identity, 'team_id': self.team['id'], 'project_id': 'project', 'chat_id': 'main-chat',
                'task_id': identity, 'attempt_id': identity, 'role': role, 'route_id': route,
                'config_fingerprint': 'frozen', 'verdict': verdict, 'failure_kind': kind, 'idempotency_key': identity,
                'first_pass': verdict == 'accepted', 'revision_index': 0, 'independent': independent,
                'duration_ms': 100, 'created_at': identity, 'route_label': route}
            with self.service._db(True) as db:
                insert_evaluation(db, value)
        settings = {'allowed_routes': ['candidate', 'current'], 'role_bindings': {'backend': {'route_id': 'current'}}}
        add('a', 'candidate')
        first = self.service.scores(settings=settings)['roles'][0]['routes'][0]
        self.assertTrue(first['low_sample'])
        self.assertGreater(first['score'], 0.5)
        self.assertLess(first['score'], 1)
        for identity in ('b', 'c', 'd'):
            add(identity, 'candidate')
        self.assertEqual(self.service.scores(settings=settings)['suggestions'], [])
        add('e', 'candidate')
        self.assertEqual(len(self.service.scores(settings=settings)['suggestions']), 1)
        # The same strong history stays visible, but an effort-only role has no fixed model to replace.
        for level in ('', 'auto', 'medium'):
            with self.subTest(effort_only=level):
                effort_only = {**settings, 'role_bindings': {'backend': {'effort': level}}}
                result = self.service.scores(settings=effort_only)
                self.assertEqual(result['suggestions'], [])
                self.assertEqual(result['roles'][0]['routes'][0]['samples'], 5)
        settings['allowed_routes'] = ['current']
        self.assertEqual(self.service.scores(settings=settings)['suggestions'], [])
        for identity in ('f', 'g', 'h', 'i', 'j'):
            add(identity, 'self', independent=False)
        result = self.service.scores()['roles'][0]['routes']
        self.assertGreater(next(r['score'] for r in result if r['route_id'] == 'candidate'),
                           next(r['score'] for r in result if r['route_id'] == 'self'))
        before = next(r for r in result if r['route_id'] == 'candidate')['score']
        add('k', 'candidate', verdict='failed', kind='infra')
        row = next(r for r in self.service.scores()['roles'][0]['routes'] if r['route_id'] == 'candidate')
        self.assertEqual(row['score'], before)
        self.assertEqual(row['samples'], 5)
        add('l', 'candidate', verdict='failed')
        row = next(r for r in self.service.scores()['roles'][0]['routes'] if r['route_id'] == 'candidate')
        self.assertEqual(row['samples'], 6)
        self.assertLess(row['score'], before)
        add('m', 'unassigned', role=None)
        self.assertIn(None, [r['role'] for r in self.service.scores()['roles']])
        self.assertEqual(self.service.scores('other')['roles'], [])

    def test_suggestion_margin_and_user_weight(self):
        self.execute(role='backend')
        before = self.service.scores()['roles'][0]['routes'][0]['score']
        self.service.rate(self.team['id'], 1, [], task_id='work')
        after = self.service.scores()['roles'][0]['routes'][0]['score']
        self.assertLess(after, 0.5)
        self.assertGreater(before, 0.5)
        # Current and candidate with comparable performance never meet the margin.
        with self.service._db(True) as db:
            template = self.evaluations()[0]
            for identity in range(5):
                for route in ('candidate', 'current'):
                    key = route + str(identity)
                    value = {**template, 'id': key, 'attempt_id': key, 'task_id': key, 'route_id': route,
                             'idempotency_key': key, 'created_at': 'z' + key, 'independent': True}
                    insert_evaluation(db, value)
        settings = {'allowed_routes': ['candidate', 'current'], 'role_bindings': {'backend': {'route_id': 'current'}}}
        self.assertEqual(self.service.scores(settings=settings)['suggestions'], [])

    def test_model_failure_text_stays_in_capability_samples(self):
        for index, text in enumerate(('第 512 行断言失败', '测试 500 条数据未通过', '任务超时')):
            with self.subTest(text=text):
                identity = 'failure-' + str(index)
                self.assertEqual(failure_kind({'error': text}), 'unknown')
                self.plan(identity, role='backend')
                self.call('dispatch', {'task_id': identity})
                attempt = self.task(identity)['attempts'][0]
                self.runs[attempt['handle']['run_id']] = {'status': 'error', 'error': text}
                self.service.tick(self.team['id'])
                self.assertEqual(self.evaluations(identity)[0]['failure_kind'], 'unknown')
        row = self.service.scores()['roles'][0]['routes'][0]
        self.assertEqual(row['samples'], 3)
        self.assertEqual(row['infra_samples'], 0)
        self.assertLess(row['score'], 0.5)

    def test_structured_failure_metadata_precedes_text(self):
        cases = [
            ({'failure_kind': 'model', 'error': 'HTTP 503'}, 'model'),
            ({'failure_kind': 'unknown', 'error': 'HTTP 503'}, 'unknown'),
            ({'error_http_status': 503, 'error': 'unclassified'}, 'infra'),
            ({'http_status': '429'}, 'infra'),
            ({'http_status': 400, 'error': 'HTTP 503'}, 'unknown'),
            ({'error_code': 'network'}, 'infra'),
            ({'interruption_reason': 'host_restart'}, 'infra'),
            ({'error_code': 'task_timeout', 'error': 'HTTP 503'}, 'model'),
            ({'stop_reason': 'step_limit', 'error': 'network disconnected'}, 'model'),
            ({'error_code': 'timeout', 'error_stage': 'model'}, 'infra'),
            ({'error_code': 'timeout', 'error_stage': 'execution'}, 'unknown'),
        ]
        for result, expected in cases:
            with self.subTest(result=result):
                self.assertEqual(failure_kind(result), expected)
        for text in ('429 items failed', 'timeout', 'timed out', '断言连接数量失败', '宿主配置校验失败'):
            with self.subTest(text=text):
                self.assertEqual(failure_kind({'error': text}), 'unknown')

    def test_infrastructure_classifier(self):
        for text in ('HTTP 429', 'HTTP 503', 'network disconnected', '网络中断', 'connection reset',
                     'status 502', 'HTTP/1.1 504', 'HTTP 5xx', '429 Too Many Requests',
                     'rate limit', '网络连接已断开', '上游返回错误', '宿主重启'):
            self.assertEqual(failure_kind({'error': text}), 'infra')
        self.assertEqual(failure_kind({}, interrupted=True), 'infra')
        self.assertEqual(failure_kind({'failure_kind': 'model'}), 'model')
        self.assertEqual(failure_kind({'error': 'unknown'}), 'unknown')


class TeamBackendHttpTests(unittest.TestCase):
    setUp = runtime_fixture.TeamConfigRuntimeTests.setUp
    tearDown = runtime_fixture.TeamConfigRuntimeTests.tearDown
    capture = runtime_fixture.TeamConfigRuntimeTests.capture
    request = runtime_fixture.TeamConfigRuntimeTests.request
    send = runtime_fixture.TeamConfigRuntimeTests.send
    wait = runtime_fixture.TeamConfigRuntimeTests.wait
    initial = runtime_fixture.TeamConfigRuntimeTests.initial
    finish = runtime_fixture.TeamConfigRuntimeTests.finish
    append_event = runtime_fixture.TeamConfigRuntimeTests.append_event
    messages = runtime_fixture.TeamConfigRuntimeTests.messages
    dispatch_member = runtime_fixture.TeamConfigRuntimeTests.dispatch_member

    def test_http_rating_scores_budget_and_theme(self):
        run, _ = self.initial()
        code, state = self.request('GET', '/api/team?chat_id=' + self.chat['id'])
        self.assertEqual(code, 200)
        self.assertEqual(state['team']['budget_unlimited'], ['max_cash', 'max_runtime', 'max_steps'])
        code, settings = self.request('GET', '/api/team/settings?project_id=' + self.project['id'])
        self.assertEqual(settings['budget_unlimited'], ['max_cash', 'max_runtime', 'max_steps'])
        self.assertEqual(self.request('POST', '/api/team/rate', {'chat_id': self.chat['id'], 'stars': 5, 'tags': ['沟通好']})[0], 200)
        code, scores = self.request('GET', '/api/team/scores?project_id=' + self.project['id'])
        self.assertEqual(code, 200)
        self.assertEqual(scores['configs'][0]['user_stars'], 5)
        self.assertEqual(scores['roles'], [])
        self.assertEqual(self.request('POST', '/api/team/rate', {'chat_id': self.chat['id'], 'stars': 8})[0], 400)
        self.assertEqual(self.request('GET', '/api/team/scores?project_id=missing')[0], 400)
        self.assertEqual(self.request('GET', '/api/team/scores')[0], 200)
        values = self.app.team_routes.settings(self.project['id'])
        self.app.team_routes.save_settings({'revision': values['revision'], 'max_cash': 0}, self.project['id'])
        self.assertEqual(self.request('GET', '/api/team/settings?project_id=' + self.project['id'])[1]['budget_unlimited'],
                         ['max_runtime', 'max_steps'])
        code, theme = self.request('POST', '/api/theme', {'mode': 'mono', 'read_size': 'large', 'read_font': 'serif'})
        self.assertEqual(code, 200)
        self.assertEqual(theme['preference']['read_size'], 'large')
        self.assertEqual(self.request('GET', '/api/theme')[1]['preference']['read_font'], 'serif')
        self.assertEqual(self.request('POST', '/api/theme', {'mode': 'mono', 'read_font': 'bad'})[0], 400)
        self.finish(run)

    def test_role_effort_reaches_worker_and_coordinator_prompt(self):
        values = self.app.team_routes.settings(self.project['id'])
        self.app.team_routes.save_settings({'revision': values['revision'],
            'allowed_routes': ['team_a::fixture-model', 'team_b::fixture-model'],
            'role_bindings': {'backend': {'route_id': 'team_b::fixture-model', 'effort': 'medium'}}}, self.project['id'])
        run, _ = self.initial()
        from team_client import instructions
        text = instructions(run['team_request'])
        self.assertIn('后端 →', text)
        self.assertIn('role', text)
        context = run['team_context']
        state = self.app.teams.get(context['team_id'])
        self.app.teams.call(context, 'plan', {'expected_revision': state['revision'], 'tasks': [{
            'id': 'backend', 'title': '后端', 'role': '后端', 'write_scope': ['backend.py'],
            'criteria': [{'id': 'ok', 'description': '实现要求'}]}]})
        self.app.teams.call(context, 'dispatch', {})
        member = next(r for r in self.app.runs.values() if r.get('team_task_id') == 'backend')
        self.assertEqual(member['team_request']['provider'], 'team_b')
        self.assertEqual(member['team_request']['effort'], 'medium')
        self.assertEqual(member['team_request']['mode'], 'full')
        self.finish(member)
        self.finish(run)

    def test_effort_only_binding_and_task_overrides_reach_captured_workers(self):
        values = self.app.team_routes.settings(self.project['id'])
        self.app.team_routes.save_settings({'revision': values['revision'],
            'role_bindings': {'backend': {'effort': 'medium'}, 'secretary': {'effort': 'auto'}}}, self.project['id'])
        run, team_id = self.initial()
        from team_client import instructions
        self.assertIn('后端 → 自动选模', instructions(run['team_request']))
        context = run['team_context']
        tasks = [{'id': name, 'goal': '整理结果', 'role': role, 'effort': effort,
                  'write_scope': [name], 'criteria': [{'id': 'ok', 'description': '结果正确'}]}
                 for name, role, effort in [('bound', 'backend', 'high'), ('automatic', 'secretary', ''),
                                            ('planned', 'frontend', 'high'), ('once', 'frontend', 'low')]]
        self.app.teams.call(context, 'plan', {'expected_revision': self.app.teams.get(team_id)['revision'], 'tasks': tasks})
        for name, level, origin in [('bound', 'medium', 'role'), ('automatic', 'low', 'role'),
                                    ('planned', 'high', 'task'), ('once', 'high', 'dispatch')]:
            args = {'task_id': name}
            if name in ('bound', 'once'):
                args['effort'] = 'high'
            result = self.app.teams.call(context, 'dispatch', args)
            self.assertEqual(result['started_count'], 1, result['waiting'])
            member = self.app.runs[result['started'][0]['handle']['run_id']]
            choice = self.app.teams.call(context, 'overview', {'section': 'attempts', 'task_id': name})['attempts'][0]
            self.assertEqual(choice['selection']['source'], 'recommend')
            self.assertEqual(choice['selection']['effort_source'], origin)
            self.assertEqual(choice['selection']['effective_effort'], level)
            self.assertEqual(member['team_request']['effort'], level)
            self.assertEqual(member['team_route']['effort'], level)
            self.finish(member)
        self.finish(run)

    def test_binding_empty_effort_resets_route_profile_effort(self):
        values = self.app.team_routes.settings(self.project['id'])
        self.app.team_routes.save_settings({'revision': values['revision'],
            'allowed_routes': ['team_a::fixture-model', 'team_b::fixture-model'],
            'route_profiles': {'team_b::fixture-model': {'effort': 'high'}},
            'role_bindings': {'backend': {'route_id': 'team_b::fixture-model', 'effort': ''}}}, self.project['id'])
        run, _ = self.initial()
        context = run['team_context']
        state = self.app.teams.get(context['team_id'])
        self.app.teams.call(context, 'plan', {'expected_revision': state['revision'], 'tasks': [{
            'id': 'backend', 'title': '后端', 'role': 'backend', 'write_scope': ['backend.py'],
            'criteria': [{'id': 'ok', 'description': '实现要求'}]}]})
        self.app.teams.call(context, 'dispatch', {})
        member = next(r for r in self.app.runs.values() if r.get('team_task_id') == 'backend')
        self.assertEqual(member['team_request'].get('effort', ''), '')
        self.assertEqual(member['team_route']['effort'], '')
        self.finish(member)
        self.finish(run)

    def test_runtime_infra_record_and_observation_use_same_attribution(self):
        run, team_id = self.initial()
        member = self.dispatch_member(run)
        self.finish(member, 'error')
        import server
        outcome = server.RunOutcome()
        outcome.error = 'request failed'
        outcome.error_stage = 'model'
        outcome.error_code = 'http'
        outcome.error_http_status = 503
        self.app._settle(member, member['team_request'], outcome)
        self.assertEqual(member['error_http_status'], 503)
        with self.app.teams._db() as db:
            event = json.loads(db.execute('SELECT payload FROM team_evaluations WHERE team_id=?', (team_id,)).fetchone()[0])
        self.assertEqual(event['failure_kind'], 'infra')
        observations = self.app.team_routes._observations()['observations']
        self.assertEqual(observations[-1]['evidence']['failure_kind'], 'infra')
        self.assertEqual(self.app.teams.scores(self.project['id'])['roles'][0]['routes'][0]['samples'], 0)
        self.finish(run)


class EvaluationCostTests(unittest.TestCase):
    setUp = budget_fixture.TeamBudgetTests.setUp

    def test_per_attempt_cost_and_time_follow_ledger(self):
        self.budget.start('team', 'run', budget_fixture.route())
        self.budget.observe('team', 'run', budget_fixture.event(), steps=1)
        self.budget.observe('team', 'run', steps=1, status='completed')
        value = self.budget.evaluation_metrics('team', 'run')
        self.assertEqual(value['currency'], 'USD')
        self.assertAlmostEqual(value['cash_amount'], 0.0026)
        self.assertGreaterEqual(value['duration_ms'], 0)
        self.assertEqual(self.budget.evaluation_metrics('team', 'missing'), {})

    def test_missing_and_subscription_cost_are_unknown(self):
        for identity, route in [('unknown', {**budget_fixture.route(), 'price': None}),
                                ('subscription', budget_fixture.route(subscription=True))]:
            self.budget.start('team', identity, route)
            self.budget.observe('team', identity, budget_fixture.event(), status='completed')
            self.assertIsNone(self.budget.evaluation_metrics('team', identity)['cash_amount'])


class RecommendationHistoryTests(unittest.TestCase):
    def test_low_sample_is_display_only_and_history_explains_ranking(self):
        route = {'route_id': 'p::m', 'allowed': True, 'available': True,
                 'role_scores': {'backend': {'samples': 2, 'first_pass_rate': 1, 'score': 0.9, 'low_sample': True}}}
        cold = TeamRoutes.recommend({'role': 'backend'}, [route])[0]
        self.assertEqual(cold['recommendation_score'], 0)
        self.assertIn('后端历史：2 次', cold['recommendation_reasons'][0])
        route['role_scores']['backend'].update(samples=3, low_sample=False)
        warm = TeamRoutes.recommend({'role': '后端'}, [route])[0]
        self.assertGreater(warm['recommendation_score'], 0)

    def test_infra_observation_keeps_prior_success_weight(self):
        route = {'route_id': 'p::m', 'allowed': True, 'available': True,
                 'observations': [{'capability': 'agent_execution', 'outcome': 'success'},
                                  {'capability': 'agent_execution', 'outcome': 'failure', 'evidence': {'failure_kind': 'infra'}}]}
        self.assertEqual(TeamRoutes.recommend({}, [route])[0]['recommendation_score'], 2)

    def test_reading_missing_and_legacy_database_is_side_effect_free(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(read_score_history(directory)['roles'], [])
            self.assertEqual(list(Path(directory).iterdir()), [])
            path = Path(directory) / 'project-teams.sqlite3'
            db = sqlite3.connect(path)
            db.execute('CREATE TABLE old_table(id TEXT)')
            db.close()
            self.assertEqual(read_score_history(directory)['roles'], [])
            path.unlink()  # Windows also proves the read-only connection is closed.
