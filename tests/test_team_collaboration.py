"""Project-team collaboration contracts with synthetic providers only."""
import unittest

from tests import test_project_team as fixture


class CollaborationTests(unittest.TestCase):
    def setUp(self):
        self.host = fixture.ProjectTeamTests()
        self.addCleanup(self.host.doCleanups)
        self.host.setUp()
        self.service = self.host.service
        self.call = self.host.call
        self.team_id = self.host.team['id']

    def consult(self, identity='ideas'):
        return self.call('assign', {'tasks': [{'id': identity, 'goal': 'Evaluate the idea', 'consult': True}]})

    def test_assign_is_append_only_and_cannot_start_prior_tasks(self):
        self.host.plan('prior')
        result = self.consult()
        self.assertEqual([s['task_id'] for s in result['started']], ['ideas'])
        task = self.host.task('ideas')
        self.assertEqual(task['criteria'][0]['kind'], 'judgment')
        self.assertEqual(task['write_scope'], [])
        self.host.assert_code('arguments', self.consult)
        for invalid in ({'consult': 'true'}, {'consult': True, 'required_artifacts': ['result.txt']},
                        {'consult': True, 'write_scope': ['*']}, {'consult': True, 'role':'reviewer'},
                        {'continue_from':'missing', 'consult': True},
                        {'fresh_context':True, 'continue_from':'ideas', 'consult':True}):
            self.host.assert_code('arguments', lambda: self.call('assign', {'tasks':[{'goal':'a', **invalid}]}))
        self.assertEqual(self.host.task('prior')['status'], 'planned')
        self.assertEqual(len(self.host.started), 1)

    def test_detailed_brief_does_not_require_a_separate_title(self):
        brief = '作品面向第一次观看的读者。' * 350 + '保留原结尾。'
        new = self.call('assign', {'tasks':[{'goal':brief, 'consult':True}]})
        self.assertEqual(new['started_count'], 1)
        task = self.host.task(new['started'][0]['task_id'])
        self.assertEqual(task['goal'], brief)
        self.assertLess(len(task['title']), 100)
        self.assertIn('保留原结尾。', self.host.started[0]['package'])

    def test_decisions_round_trip_through_reopen_and_supersede_earlier_feedback(self):
        self.consult()
        member = self.service.context_for_chat(self.host.started[-1]['handle']['chat_id'])
        proposal = self.call('message', {'kind':'proposal', 'text':'Anecdote instead of list'}, member)
        args = {'proposal_id':proposal['id'], 'reason':'Preserve pacing', 'status':'accepted'}
        for action in ('decide', 'assign'):
            self.host.assert_code('permission', lambda: self.call(action, args, member, cas=True))
        self.host.assert_code('revision', lambda: self.call('decide', {**args, 'expected_revision':0}))
        self.host.assert_code('missing', lambda: self.call('decide', {**args, 'proposal_id':'another-team'}, cas=True))
        self.host.settle('ideas')
        self.host.publish('ideas')
        self.host.review('ideas', kind='judgment')
        self.host.publish('')
        self.call('decide', args, cas=True)
        self.host.assert_code('acceptance', lambda: self.call('complete', cas=True))
        self.call('decide', {**args, 'reason':'New constraint', 'status':'deferred'}, cas=True)
        paged = self.call('overview', {'section':'proposals'})
        self.assertEqual(paged['proposals'][0]['status'], 'deferred')
        state = self.host.make_service().get(self.team_id)
        decisions = [m for m in state['messages'] if m['kind']=='decision']
        self.assertEqual([m['to_task_id'] for m in decisions], ['ideas','ideas'])
        self.assertEqual(state['proposals'][0]['reason'], 'New constraint')
        self.assertEqual(state['integration']['pending_proposals'], 0)
        self.assertEqual(self.host.task('ideas')['status'], 'accepted')

    def accept(self, identity):
        self.host.plan(identity)
        self.call('dispatch', {'task_id':identity})
        self.host.settle(identity)
        self.host.publish(identity)
        self.host.review(identity)

    def test_merged_final_reports_changes_and_must_be_read_before_close(self):
        self.accept('one')
        self.accept('two')
        self.host.publish('')
        items = self.call('overview', {'section':'integration', 'limit':2})
        self.assertEqual(len(items['integration']), 2)
        self.assertEqual(items['assessment']['requires_review'], True)
        page = self.call('overview', items['page']['next_read_args']['args'])
        self.assertEqual(page['integration'][0]['kind'], 'added')
        self.host.assert_code('acceptance', lambda: self.call('complete', cas=True))
        self.call('complete', {'integration_note':'Checked audience wording and sequence.'}, cas=True)
        final = self.service.get(self.team_id)
        self.assertTrue(final['integration']['reviewed'])
        self.assertIsNone(final['review'])
        self.assertIn('audience', final['integration']['feedback'])

    def test_stale_or_changed_final_never_inherits_earlier_approval(self):
        self.accept('one')
        self.accept('two')
        self.call('publish', {'summary':'Brief', 'integration_note':'Version 1 checked'})
        self.assertTrue(self.service.get(self.team_id)['integration']['reviewed'])
        self.host.publish('one', content='revised brief')
        self.host.review('one')
        self.assertFalse(self.service.get(self.team_id)['integration']['reviewed'])
        self.host.assert_code('acceptance', lambda: self.call('complete', cas=True))
        self.call('plan', {'criteria':[{'description':'Verify merged result.'}]}, cas=True)
        self.host.assert_code('acceptance', lambda: self.call('complete', {'integration_note':'shortcut'}, cas=True))

    def test_single_judgment_and_receipt_shortcuts_preserve_pinned_version(self):
        self.consult()
        self.host.settle('ideas')
        self.host.publish('ideas')
        args = {'task_id':'ideas', 'verdict':'accepted', 'version':1, 'note':'Reasoned counterexample.'}
        self.host.publish('ideas', content='changed')
        for override in ({}, {'version': True}, {'version':2, 'manifest_sha256':'incorrect'}):
            self.host.assert_code('version', lambda: self.call('review', {**args, **override}, cas=True))
        self.call('review', {**args, 'version':2}, cas=True)
        self.host.plan('produce')
        self.call('dispatch'); self.host.settle('produce')
        self.call('publish', {'task_id':'produce','summary':'saved', 'evidence':[
            {'message_id':'verified-message', 'call_id':'verified-call'}]})
        base = {'task_id':'produce','version':1,'verdict':'accepted','note':'Read output'}
        self.host.assert_code('criteria', lambda: self.call('review', base, cas=True))
        for n in (-1,1,True):
            report = {'id':'criterion-produce','status':'passed','evidence_indices':[n]}
            self.host.assert_code('evidence', lambda: self.call('review', {**base,'criteria':[report]}, cas=True))
        self.call('review', {**base,'criteria':[{'id':'criterion-produce','status':'passed','evidence_indices':[0]}]}, cas=True)

    def test_collection_skips_manual_publication_missing_files_and_failures(self):
        collected = []
        def collect(store, handle, task, workspace):
            collected.append(task['id'])
            return {'summary':'Host draft','artifacts':[{'path':'missing.txt'}], 'evidence':[]}
        self.service.collect_delivery = collect
        self.host.plan('missing', required_artifacts=['missing.txt'])
        self.host.plan('failed')
        self.host.plan('manual')
        self.call('dispatch')
        self.host.publish('manual')
        self.host.settle('manual'); self.host.settle('missing'); self.host.settle('failed', status='error')
        self.assertEqual(collected, ['missing'])
        self.assertIsNone(self.host.task('failed')['publication'])
        self.assertIsNone(self.host.task('missing')['publication'])
        self.assertIn('collection_issue',self.host.task('missing')['attempts'][0]['result'])
        self.assertEqual(self.host.task('manual')['publication']['version'], 1)
        self.assertNotIn('collected_by_host', self.host.task('manual')['publication'])

    def test_a_member_publishing_during_host_collection_keeps_its_own_version(self):
        def collect(store, handle, task, workspace):
            self.host.publish('parallel')
            return {'summary':'Automatic', 'artifacts':[], 'evidence':[]}
        self.service.collect_delivery = collect
        self.host.plan('parallel'); self.call('dispatch'); self.host.settle('parallel')
        publication = self.host.task('parallel')['publication']
        self.assertEqual(publication['version'], 1)
        self.assertNotIn('collected_by_host', publication)

    def test_failed_collection_of_new_attempt_cannot_reapprove_prior_version(self):
        self.host.plan('again', kind='judgment')
        self.call('dispatch'); self.host.settle('again'); self.host.publish('again')
        self.host.review('again', verdict='needs_revision', kind='judgment')
        self.service.collect_delivery = lambda *a: {'summary':'bad', 'artifacts':[{'path':'missing.txt'}], 'evidence':[]}
        self.call('dispatch'); self.host.settle('again')
        page = self.call('overview')
        self.assertTrue(page['tasks'][0]['republish_required'])
        brief = page['briefing']['deliveries'][0]
        self.assertTrue(brief['republish_required'])
        self.assertIsNone(brief['version'])
        with self.assertRaisesRegex(ValueError, '最近一次执行'):
            self.call('review', {'task_id':'again', 'verdict':'accepted','version':1,'note':'old'}, cas=True)

    def test_automatic_delivery_never_impersonates_an_independent_reviewer(self):
        self.accept('work')
        self.service.collect_delivery = lambda *a: {'summary':'unbound', 'evidence':[], 'artifacts':[]}
        self.host.plan('audit', role='reviewer', review_targets=[{'task_id':'work'}])
        self.call('dispatch'); self.host.settle('audit')
        self.assertIsNone(self.host.task('audit')['publication'])
