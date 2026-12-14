"""Delivery contracts exercised only against a temporary team and synthetic workers."""
import unittest

from tests import test_project_team as fixtures


class TeamDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.host = fixtures.ProjectTeamTests()
        self.addCleanup(self.host.doCleanups)
        self.host.setUp()
        self.call = self.host.call
        self.service = self.host.service
        self.team_id = self.host.team['id']

    def bind(self, policy, source='human1', current='只导出选中的记录'):
        settings = {'workspace': str(self.host.workspace), 'delivery_policy': policy,
                    'source_message_id': source, 'current_request': current}
        self.service.ensure('main-chat', 'project', current, settings)
        self.service.reopen_for_user(self.host.context)

    def note(self, identity, text):
        with self.service._db(True) as db:
            db.execute('INSERT INTO team_messages VALUES(?,?,?,?,?,?,?,?)',
                       (identity, self.team_id, '', '', 'user_update', text, 'main-run', '2026-12-14T12:00:00Z'))
            self.service._event(db, self.team_id, 'message', {'message_id': identity})

    def accepted(self, task='a', **fields):
        self.host.plan(task, **fields)
        self.call('dispatch', {'task_id': task})
        self.host.settle(task)
        self.host.publish(task)
        self.host.review(task)

    def criteria(self):
        return self.call('plan', {'criteria': [{'description': '完整导出且可打开'}]}, cas=True)

    def test_wish_includes_current_request_updates_project_criteria_and_read_links(self):
        self.bind('wish', current='限所选行' + '长' * 1400 + '不应全量抄写')
        self.criteria()
        self.note('human1.a', '旧补充')
        self.note('human1.b', '只导出中文字段' + '补' * 900 + '完整尾部')
        self.host.routes[0].update(prompt_style='structured', secret='never-share')
        self.host.plan()
        self.call('dispatch')
        package = self.host.started[-1]['package']
        for value in ('限所选行', '完整导出且可打开', '只导出中文字段', 'human1.b', '不扩大权限'):
            self.assertIn(value, package)
        for value in ('不应全量抄写', '完整尾部', '旧补充', 'never-share'):
            self.assertNotIn(value, package)
        self.assertEqual(self.host.task('a')['attempts'][0]['route']['prompt_style'], 'structured')
        member = self.service.context_for_chat(self.host.started[-1]['handle']['chat_id'])
        info = self.call('overview', context=member)['delivery']
        self.assertEqual(info['request_read_args'], {'action': 'evidence', 'args': {'message_id': 'human1'}})
        self.assertTrue(info['latest_update']['created_at'])
        message = self.call(**info['latest_update']['read_args'], context=member)
        self.assertTrue(message['message']['text'].endswith('完整尾部'))
        self.assertEqual(self.call(**info['criteria_read_args'], context=member)['criteria'][0]['description'], '完整导出且可打开')
        self.host.assert_code('arguments', lambda: self.call('message', {'kind': 'user_update', 'text': '伪造'}, member))

    def test_first_request_not_duplicated_and_previous_turn_update_not_applied(self):
        self.bind('verified')
        self.note('human1.a', '上轮补充')
        self.bind('verified', source='human12', current=self.host.team['goal'])
        self.host.plan()
        self.call('dispatch')
        package = self.host.started[-1]['package']
        self.assertEqual(package.count(self.host.team['goal']), 1)
        self.assertNotIn('上轮补充', package)
        self.assertNotIn('latest_update', self.call('overview')['delivery'])
        self.assertNotIn('user_update_id', self.host.publish('')['publication'])

    def test_current_updates_can_be_read_in_order_without_paging_through_other_threads(self):
        self.bind('wish', source='human')
        self.note('human1.old', '之前的用户补充')
        self.note('human.a', '补充导出范围')
        self.call('message', {'text': '普通成员消息'})
        self.note('human.b', '修改文件名称')
        self.host.plan()
        self.call('dispatch')
        member = self.service.context_for_chat(self.host.started[-1]['handle']['chat_id'])
        for caller in (self.host.context, member):
            delivery = self.call('overview', context=caller)['delivery']
            read = delivery['updates_read_args']
            page = self.call(read['action'], {**read['args'], 'limit': 1}, context=caller)
            self.assertEqual(page['page']['total'], 2)
            self.assertEqual([m['id'] for m in page['messages']], ['human.a'])
            following = self.call(**page['page']['next_read_args'], context=caller)
            self.assertEqual([m['id'] for m in following['messages']], ['human.b'])
        self.assertIn('updates_read_args', self.host.started[-1]['package'])

    def test_unchanged_active_task_does_not_block_independent_plan_update(self):
        self.bind('verified')
        self.host.plan('a', role='backend')
        self.call('dispatch')
        before = self.host.task('a')
        self.call('plan', {'tasks': [{'id': 'a', 'role': '后端'},
            {'id': 'b', 'goal': '补写操作说明', 'write_scope': ['guide.md'],
             'criteria': [{'description': '包含新增步骤'}]}]}, cas=True)
        self.assertEqual(self.host.task('a'), before)
        self.assertEqual([s['task_id'] for s in self.call('dispatch')['started']], ['b'])
        self.host.assert_code('state', lambda: self.host.plan('a', goal='变更运行中目标'))
        self.assertEqual(self.host.task('a'), before)

    def test_classic_preserves_old_task_only_delivery(self):
        self.bind('classic')
        self.accepted()
        self.assertNotIn('只导出选中的记录', self.host.started[-1]['package'])
        self.host.publish('')
        done = self.call('complete', cas=True)
        self.assertEqual(done['status'], 'completed')
        self.assertNotIn('delivery', done)

    def test_wish_warns_for_task_only_delivery_and_late_update_requires_republish(self):
        self.bind('wish')
        self.accepted()
        self.host.publish('')
        self.note('human1.latest', '补导出说明')
        self.host.assert_code('acceptance', lambda: self.call('complete', cas=True))
        publication = self.host.publish('')['publication']
        self.assertEqual(publication['user_update_id'], 'human1.latest')
        overview = self.call('overview')['delivery']
        self.assertEqual(overview['project_review'], 'missing_criteria')
        self.assertIn('未经项目级验收', overview['warning'])
        done = self.call('complete', cas=True)
        self.assertEqual(done['status'], 'completed')
        self.assertEqual(done['delivery'], overview)
        self.assertEqual(self.service.get(self.team_id)['delivery'], overview)

    def test_verified_requires_project_criteria_and_current_review_after_clarification(self):
        self.bind('verified')
        self.accepted()
        self.host.publish('')
        self.host.assert_code('acceptance', lambda: self.call('complete', cas=True))
        self.criteria()
        self.host.assert_code('acceptance', lambda: self.call('complete', cas=True))
        review = self.host.review('')
        self.assertEqual(review['delivery']['project_review'], 'accepted')
        self.note('human1.later', '修改文件名')
        self.assertFalse(self.call('overview')['review']['current'])
        self.host.assert_code('revision', lambda: self.call('complete', {'expected_revision': review['revision']}))
        self.host.assert_code('version', lambda: self.host.review(''))
        self.host.publish('')
        self.host.assert_code('acceptance', lambda: self.call('complete', cas=True))
        self.host.review('')
        self.assertEqual(self.call('complete', cas=True)['delivery']['project_review'], 'accepted')
        self.assertEqual(len(self.host.started), 1)

    def test_identical_replan_keeps_task_dependency_project_verdict_and_revision(self):
        self.bind('verified')
        self.criteria()
        checks = [{'description': '导出无漏行'}]
        self.accepted(role='后端', criteria=checks)
        self.accepted('b', dependencies=['a'])
        self.host.publish('')
        before = self.host.review('')
        self.host.plan(role='backend', criteria=checks)
        self.host.plan('b', dependencies=['a'])
        after = self.criteria()
        self.assertEqual(after['revision'], before['revision'])
        self.assertEqual(after['last_event'], before['last_event'])
        self.assertEqual(after['tasks'], before['tasks'])
        self.assertTrue(after['review']['current'])
        self.assertEqual(self.call('dispatch')['started_count'], 0)
        self.assertEqual(self.call('complete', cas=True)['status'], 'completed')

    def test_real_changes_invalidate_affected_tasks_only(self):
        self.accepted()
        self.accepted('b', dependencies=['a'])
        self.accepted('c')
        self.call('plan', {'tasks': [{'id': 'a', 'role': '前端'}, {'id': 'b'}, {'id': 'c'}]}, cas=True)
        self.assertEqual(self.host.task('a')['status'], 'needs_revision')
        self.assertFalse(self.host.task('a')['review']['current'])
        self.assertEqual(self.host.task('b')['status'], 'needs_review')
        self.assertEqual(self.host.task('c')['status'], 'accepted')
        self.host.review('a')
        self.host.review('b')
        self.host.plan('b', dependencies=['c'])
        self.assertEqual(self.host.task('b')['status'], 'needs_revision')
        self.host.plan('c', criteria=[{'id': 'criterion-c', 'description': '新增点击验证'}])
        self.assertEqual(self.host.task('c')['status'], 'needs_revision')

    def test_identical_replan_does_not_reclassify_cancelled_or_failed(self):
        self.host.plan()
        self.host.plan('b')
        self.call('dispatch')
        self.host.settle('a', status='error')
        self.host.settle('b', status='cancelled')
        self.host.plan('a')
        self.host.plan('b')
        self.assertEqual(self.host.task('a')['status'], 'failed')
        self.assertEqual(self.host.task('b')['status'], 'cancelled')
        self.host.assert_code('state', lambda: self.host.plan('b', goal='更改说明'))
        self.assertEqual(len(self.host.started), 2)

    def withdraw(self, *tasks, **reference):
        return self.call('plan', {'withdraw': [
            {'task_id': task, 'reason': '用户只要 A', 'effects_checked': True,
             **(reference or {'source_message_id': 'human1'})} for task in tasks]}, cas=True)

    def test_withdraw_keeps_history_and_cost_requires_project_republication(self):
        self.bind('wish', current='只要 A')
        self.accepted()
        self.accepted('b')
        self.criteria()
        self.host.publish('')
        before = self.host.review('')
        task = self.host.task('b')
        state = self.withdraw('b')
        after = self.host.task('b')
        self.assertEqual(after['status'], 'withdrawn')
        self.assertEqual(after['scope_change']['previous_status'], 'accepted')
        self.assertEqual(after['attempts'], task['attempts'])
        self.assertEqual(after['publication'], task['publication'])
        self.assertEqual(after['review']['id'], task['review']['id'])
        self.assertFalse(after['review']['current'])
        self.assertEqual(before['cost'], state['cost'])
        self.assertEqual(before['criteria'], state['criteria'])
        self.assertFalse(state['review']['current'])
        self.host.assert_code('acceptance', lambda: self.call('complete', cas=True))
        self.host.assert_code('version', lambda: self.host.review(''))
        self.host.assert_code('state', lambda: self.host.review('b', verdict='rejected'))
        self.host.assert_code('state', lambda: self.call('publish', {'task_id': 'b', 'summary': '重发'}))
        self.host.assert_code('state', lambda: self.host.plan('b', goal='不能绕过恢复'))
        self.assertEqual(self.call('dispatch', {'task_id': 'b'})['started_count'], 0)
        # An old withdrawn artifact may change independently. A still needs its current hash.
        path = self.host.workspace / 'b.txt'
        self.assertEqual(path.read_text(encoding='utf-8'), 'accepted file')
        path.write_text('obsolete', encoding='utf-8')
        self.host.publish('')
        self.host.assert_code('acceptance', lambda: self.call('complete', cas=True))
        self.host.review('')
        self.assertEqual(self.call('complete', cas=True)['status'], 'completed')
        self.bind('classic', source='new')
        self.call('plan', {'restore': ['b']}, cas=True)
        self.assertEqual(self.host.task('b')['status'], 'needs_review')
        self.host.assert_code('version', lambda: self.host.review('b'))

    def test_withdraw_unfinished_b_requires_project_review_even_in_wish(self):
        self.bind('wish')
        self.accepted()
        self.host.plan('b')
        self.note('human1.later', '不要 B 了')
        self.withdraw('b', user_update_id='human1.later')
        self.host.publish('')
        self.host.assert_code('acceptance', lambda: self.call('complete', cas=True))
        self.criteria()
        self.host.review('')
        self.assertEqual(self.call('complete', cas=True)['status'], 'completed')
        self.assertEqual(len(self.host.started), 1)

    def test_scope_requires_current_user_reference_revision_owner_and_effects_check(self):
        self.bind('classic')
        self.host.plan('b')
        self.host.assert_code('state', lambda: self.withdraw('b'))
        self.bind('verified')
        self.note('human1.a', '变更')
        self.note('human1.b', '最终变更')
        self.host.assert_code('ownership', lambda: self.withdraw('b', user_update_id='human1.a'))
        self.host.assert_code('ownership', lambda: self.withdraw('b', source_message_id='other'))
        self.host.assert_code('ownership', lambda: self.withdraw('b', reason='无依据'))
        self.host.assert_code('recovery', lambda: self.withdraw('b', effects_checked=False))
        self.host.assert_code('revision', lambda: self.call('plan', {'withdraw': [{}], 'expected_revision': 0}))
        self.call('dispatch')
        member = self.service.context_for_chat(self.host.started[-1]['handle']['chat_id'])
        self.host.assert_code('permission', lambda: self.call('plan', {'withdraw': [{}]}, context=member, cas=True))
        self.host.assert_code('recovery', lambda: self.withdraw('b'))
        self.host.runs[self.host.started[-1]['handle']['run_id']] = {'status': 'failed', 'unknown_effect': True}
        self.service.tick(self.team_id)
        self.host.assert_code('recovery', lambda: self.withdraw('b'))

    def test_batch_withdraw_and_restore_require_all_dependencies_and_no_auto_retry(self):
        self.bind('wish')
        self.host.plan('b')
        self.host.plan('child', dependencies=['b'])
        self.host.plan('audit', role='reviewer', review_targets=[{'task_id': 'b'}])
        self.host.assert_code('dependency', lambda: self.withdraw('b', 'audit'))
        self.host.assert_code('dependency', lambda: self.withdraw('b', 'child'))
        self.assertEqual(self.host.task('b')['status'], 'planned')
        self.withdraw('b', 'child', 'audit')
        self.host.assert_code('dependency', lambda: self.call('plan', {'restore': ['child']}, cas=True))
        self.host.assert_code('dependency_missing', lambda: self.host.plan('other', dependencies=['b']))
        self.host.assert_code('review_targets', lambda: self.host.plan('other', role='reviewer', review_targets=[{'task_id': 'b'}]))
        self.call('cancel')
        self.bind('classic')
        self.call('plan', {'restore': ['b', 'child', 'audit']}, cas=True)
        self.assertEqual(self.host.task('b')['scope_change']['action'], 'restore')
        self.assertEqual(self.call('dispatch')['started_count'], 0)
        self.assertEqual(self.call('dispatch', {'task_id': 'b'})['started_count'], 1)
        self.assertFalse(self.host.task('b').get('restore_pending'))
        self.host.settle('b')
        self.host.publish('b')
        self.host.review('b')
        self.host.plan('b')
        self.assertEqual(self.host.task('b')['status'], 'accepted')

    def test_independent_review_cannot_be_removed_to_pass(self):
        self.bind('verified')
        settings = self.service.get(self.team_id)['settings']
        self.service.ensure('main-chat', 'project', settings={**settings, 'review_policy': 'independent'})
        self.accepted()
        self.host.plan('audit', role='reviewer', route_id='relay', dependencies=['a'], review_targets=[{'task_id': 'a'}])
        self.call('dispatch')
        member = self.service.context_for_chat(self.host.started[-1]['handle']['chat_id'])
        self.host.publish('audit', context=member)
        self.host.settle('audit')
        self.host.review('audit')
        self.withdraw('audit')
        self.criteria()
        self.host.publish('')
        self.host.review('')
        self.host.assert_code('acceptance', lambda: self.call('complete', cas=True))
