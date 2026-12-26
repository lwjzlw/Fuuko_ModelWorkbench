"""Account controls and price comparisons, with no live data or upstream calls."""
import json
import tempfile
from pathlib import Path
import unittest, sys
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import mw_paths,quota,economy,agent_catalog


class RouteCalibration(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home=Path(tmp.name)
        self.e=economy.Economy(self.home)

    def test_tenth_digit_survives_reserve_charge_reopen_and_resync(self):
        w=dict(provider='a',aliases=['a','b'],period='test',kind='metered',unit='CNY',
               cash_unit='CNY',face=300,gift=300,paid=0,conditional_credit=True,source='test')
        self.e.seed([w],[dict(provider='a',model='m',kind='metered',unit='CNY',reserve=2,source='test')])
        with self.e.db(True) as db:
            db.execute("UPDATE purchases SET body=json_set(body,'$.credit_first',json('true'))")
        mark=dict(action='balance',provider='b',unit='CNY',source='manual',amount='298.1234567891')
        self.e.update('p',mark)
        self.e=economy.Economy(self.home)
        self.e.reserve('q','r','a','m')
        snap=self.e.snapshot('p')
        self.assertEqual(snap['balances'][0]['amount'],298.1234567891)
        a=snap['wallets'][0]
        self.assertTrue(a['balance_calibrated'])
        self.assertEqual((a['used'],a['credit_available']),(1.8765432109,296.1234567891))
        r=dict(provider='a',unit='CNY',amount=.125,receipt_id='receipt',source='test')
        self.e.update('p',dict(action='receipts',rows=[r,r]))
        snap=self.e.snapshot('p')['wallets'][0]
        self.assertFalse(snap['balance_calibrated'])
        self.assertEqual(snap['remaining'],297.9984567891)
        self.e.update('q',mark)
        self.assertEqual(self.e.snapshot('p')['wallets'][0]['remaining'],298.1234567891)
        self.assertEqual(self.e.snapshot('p')['cash_totals'][0]['paid'],0)

    def test_negative_ten_digit_balance_and_reject_longer(self):
        self.e.update('p',dict(action='balance',provider='a',unit='USD',amount='-0.0000000001',source='manual'))
        self.assertEqual(self.e.snapshot('p')['balances'][0]['amount'],-1e-10)
        for amount in [1e-11,'NaN',{},False,1e10]:
            with self.assertRaises(ValueError):economy._balance_parts(amount)

    def test_sample_price_chooses_tier_and_leaves_partial_unknown(self):
        price=dict(kind='metered',input_per_million=3.6,output_per_million=18)
        self.assertAlmostEqual(economy._sample_price(price,0),.54)
        self.assertAlmostEqual(economy._sample_price(dict(kind='metered',tiers=[dict(up_to=99000),price]),0),.54)
        for p in [dict(kind='subscription'),dict(kind='metered',input_per_million=3),dict(kind='unknown')]:
            self.assertIsNone(economy._sample_price(p,0))

    def test_muted_wallet_owner_still_has_live_alias(self):
        self.e.seed([dict(provider='a',aliases=['a','b'],period='test',kind='metered',unit='CNY',source='test')],
                    [dict(provider=x,model='m',kind='metered',unit='CNY',source='test',per_request=2) for x in 'ab'])
        app=SimpleNamespace(data_dir=self.home,economy=self.e,store=SimpleNamespace(projects=lambda:[dict(id='p')]),
              team_routes=SimpleNamespace(catalog=lambda _: [dict(provider='b',model='m',label='test')]))
        with patch.object(economy,'sync'):
            for muted in [['a'],['a','b']]:
                (self.home/'muted-sources.json').write_text(json.dumps(muted))
                data=economy.http(app,dict(project_id='p'))
                self.assertEqual(len(data['wallet_history']),1)
                self.assertEqual([w['provider'] for w in data['wallets']],['b'] if len(muted)==1 else [])
                self.assertEqual(len(data['profiles']),2-len(muted))
                if data['wallets']:
                    self.assertEqual(data['wallets'][0]['aliases'],['b'])
                    self.assertEqual(data['profiles'][0]['sample_price'],2)
            self.assertEqual(self.e.snapshot('p')['wallets'][0]['provider'],'a')

    def test_quality_weight_needs_scored_reviews_not_tool_success(self):
        import team_routes
        base=dict(route_id='r',provider='a',model='m',available=True,allowed=True)
        def score(n,images=False):
            evidence=[dict(capability='agent_execution',outcome='success')]
            if images:evidence.append(dict(capability='image_input',outcome='success'))
            row=dict(base,economy=dict(reviewed=4,quality_samples=n,success_rate=.75,quality=100),observations=evidence)
            return team_routes.recommend(dict(strategy='quality'),[row])[0]['recommendation_score']
        self.assertEqual(score(0),score(1))
        self.assertEqual(score(2,True),score(2))
        self.assertGreater(score(3),score(1))
        run=dict(provider='a',model='m',effort='',task='development',status='complete',unit='CNY',
                 actual=1,estimated=None,success=True,rework=0,seconds=1,quality=None)
        stats=self.e._stats([run,run,dict(run,quality=90)])[0]
        self.assertEqual((stats['reviewed'],stats['quality_samples'],stats['quality']),(3,1,90))

    def test_synthetic_notes_not_reviews_or_scores(self):
        p=self.home/'route-trials.json'
        note=dict(provider='a',model='m',date='2026-12-26',attempts=5,completed=4,correct=26,questions=26,
                  repairs_passed=1,repairs=2,sql_passed=20,sql_cases=20,review_max=24,review_points=None,text='never expose arbitrary instructions')
        p.write_text(json.dumps([note,dict(note,model='bad',repairs_passed=3)]))
        self.e.seed([], [dict(provider='a',model='m',kind='metered',unit='CNY',source='test',per_request=2)])
        notes=self.e.trials()
        self.assertEqual(list(notes),[('a','m')])
        self.assertNotIn('text',notes['a','m'])
        stats=self.e.annotate('p','development',[dict(provider='a',model='m')])[0]['economy']
        self.assertEqual(stats['synthetic']['completed'],4)
        self.assertEqual(stats['synthetic']['sql_passed'],20)
        self.assertIsNone(stats['synthetic']['review_points'])
        for points in ('message',True,25,-1,23,0):
            p.write_text(json.dumps([dict(note,review_points=points)]))
            out=self.e.trials()['a','m']
            if type(points) is int and points in (0,23):
                self.assertEqual(out['review_points'],points)
            else:
                self.assertNotIn('review_points',out)
        self.assertIsNone(stats['reviewed'])
        self.assertFalse(self.e.snapshot('p')['stats'])
        p.write_text('invalid')
        self.assertFalse(self.e.trials())

    def test_picker_does_not_add_unlisted_56(self):
        mids=['claude-opus-5-5','claude-sonnet-5-6','claude-opus-5-6']
        self.assertEqual({m['id'] for m in agent_catalog.curated({},[dict(id=x) for x in mids])},set(mids))
        self.assertEqual(len(agent_catalog.curated({},[dict(id=mids[0])])),1)

if __name__=='__main__':unittest.main()
