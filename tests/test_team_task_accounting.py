"""Synthetic task histories and metering. No live routes or project stores."""
import sqlite3
import tempfile
import unittest

import mw_paths
import team_scores
from economy import Economy
from team_budget import TeamBudget
from team_routes import TeamRoutes


def event(kind='usage', **extra):
    return dict(type=kind,protocol='responses',raw=dict(input_tokens=8,output_tokens=3),**extra)


class Accounting(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.e = Economy(folder.name)
        self.e.update('p',dict(action='profile',provider='a',model='m',source='synthetic',
                               unit='CNY',kind='metered',per_request=2))
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        team_scores.init_schema(self.db)

    def review(self,n,route='a',task='task',team='team',accepted=False):
        team_scores.insert_evaluation(self.db,dict(id=str(n),team_id=team,project_id='p',role='backend',
            task_id=task,attempt_id=str(n),route_id=route,config_fingerprint='same',failure_kind='model',
            verdict='accepted' if accepted else 'needs_revision',first_pass=False,revision_index=n-1,
            independent=True,idempotency_key=str(n),created_at=str(n),duration_ms=100))

    def scores(self):
        return team_scores.summarize(self.db,settings={'allowed_routes':['a','b'],
            'role_bindings':{'backend':{'route_id':'b'}}})

    def test_two_revisions_count_as_one_task_and_do_not_affect_ranking(self):
        self.review(1)
        self.review(2)
        self.review(3,accepted=True)
        row=self.scores()['roles'][0]['routes'][0]
        self.assertEqual((row['samples'],row['accept_rate']),(3,1/3))
        self.assertEqual((row['task_samples'],row['delivery_rate'],row['avg_revisions']),(1,1,2))
        self.assertEqual(row['median_duration_ms'],300)
        self.assertAlmostEqual(row['score'],(1.5+.8)/4)
        route=dict(route_id='a',allowed=True,available=True,role_scores={'backend':row},
                   economy=dict(reviewed=3,reviewed_tasks=1,success_rate=1/3))
        self.assertEqual(TeamRoutes.recommend(dict(role='backend'),[route])[0]['recommendation_score'],0)
        for n in range(4,8):
            self.review(n,accepted=True)
        self.assertEqual(self.scores()['suggestions'],[])
        self.assertEqual(self.scores()['configs'][0]['task_samples'],1)
        self.review(8,team='other',accepted=True)
        self.assertEqual(self.scores()['configs'][0]['task_samples'],2)

    def test_handoff_does_not_transfer_prior_rework_or_later_success(self):
        self.review(1)
        self.review(2)
        self.review(3,route='b',accepted=True)
        a,b=self.scores()['roles'][0]['routes']
        self.assertEqual((a['relay_out'],a['avg_revisions'],a['delivery_rate']),(1,1,0))
        self.assertEqual((b['relay_in'],b['avg_revisions'],b['delivery_rate']),(1,0,1))
        self.assertEqual(self.scores()['configs'][0]['task_samples'],1)
        self.assertTrue(a['low_sample'] and b['low_sample'])

    def test_unreviewed_failures_and_unknown_costs_do_not_change_reviewed_ranking(self):
        def add(i,status,priced=True):
            self.e.reserve('p',str(i),'a','m')
            if priced:
                self.e.observe(str(i),event(step=1))
            self.e.finish(str(i),status)
        def ranked():
            rows=[dict(provider='a',model='m',route_id='a',allowed=True,available=True)]
            self.e.annotate('p','general',rows)
            return TeamRoutes.recommend({'strategy':'cash'},rows)[0]
        for n in range(3):
            add(n,'complete')
            self.e.update('p',dict(action='review',run_id=str(n),success=True))
        before=ranked()
        add(3,'error')
        add(4,'complete')
        row=ranked()
        stats=row['economy']
        self.assertEqual((stats['expected'],stats['unreviewed_cost'],stats['unreviewed_failure_cost']),(2,4,2))
        self.assertAlmostEqual(stats['expected_with_failures'],2+2/3)
        self.assertEqual(stats['review_coverage'],3/5)
        self.assertEqual(row['recommendation_score'],before['recommendation_score'])
        add(5,'error',False)
        row=ranked()
        self.assertEqual((row['economy']['unpriced'],row['economy']['unpriced_failures']),(1,1))
        self.assertIsNone(row['economy']['expected_with_failures'])
        self.assertEqual(row['recommendation_score'],before['recommendation_score'])

    def test_summary_namespaces_replay_large_steps_live_and_settled(self):
        self.e.reserve('p','r','a','m')
        team=TeamBudget(self.e.path.parent)
        team.start('t','r',dict(source_kind='api',route_id='a'))
        for n in (1,3,2,3):
            self.e.checkpoint('r',n)
        records=[event(step=1025),event('compaction_usage',sequence=1025,elapsed_ms=270),
            event('compaction_usage',event_id='preflight:1',stage='preflight',installed=True,elapsed_ms=120)]
        for receipt in records*2:
            self.e.observe('r',receipt)
            team.observe('t','r',receipt,steps=1025)
        self.e.observe('r',dict(type='result',usage=dict(input_tokens=16)))
        team.observe('t','r',dict(event_id='result-usage',raw=dict(input_tokens=16)))
        live=self.e.snapshot('p')['runs'][0]
        self.e.finish('r','complete')
        done=self.e.snapshot('p')['runs'][0]
        self.assertEqual(live['handoff'],done['handoff'])
        self.assertEqual(done['handoff']['checkpoints'],3)
        self.assertEqual(done['estimated'],6)
        self.assertEqual(team.snapshot('t')['known_steps'],1026)
        for run in (live,done,team.snapshot('t')['runs'][0]):
            self.assertEqual(run['usage']['input_tokens'],24)
            self.assertEqual(run['handoff']['usage']['input_tokens'],16)
            self.assertEqual(run['handoff']['elapsed_ms'],390)
            self.assertEqual(run['handoff']['preflight_segments'],1)
