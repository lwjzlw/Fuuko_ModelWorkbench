"""Unit and interface tests for financing, time/tier selection and read-only summaries."""
import json
import tempfile
import unittest
from datetime import datetime
from unittest.mock import Mock,patch
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import mw, cost_rules, economy, quota

def rate(**kw):
    row=dict(provider='a',model='m',kind='metered',unit='点',source='fixed',reserve=10)
    row.update(kw)
    return row

def wallet(**kw):
    row=dict(provider='a',aliases=['a','b'],kind='points',face=20,paid=10,gift=2,unit='点',
             cash_unit='CNY',source='receipt',period='2026-12')
    row.update(kw)
    return row

def tokens(n):
    return dict(input_tokens=n,output_tokens=100,cache_read_tokens=10,cache_write_tokens=0,uncached_input_tokens=n-10)

def charge(n=5):
    return dict(type='usage',protocol='responses',step=1,raw={},confirmed_cost=dict(unit='点',amount=n))

class Costs(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.e=economy.Economy(d.name)
        self.e.seed([wallet()],[rate(),rate(provider='b')])

    def snap(self):
        return self.e.snapshot('proj')

    def test_record_once_per_pool_and_period(self):
        self.e.seed([wallet()],[rate()])
        self.assertEqual(self.snap()['cash_totals'],[dict(unit='CNY',paid=10,unknown=0)])
        self.e.update('proj',dict(action='wallet',**wallet(provider='b',paid=12)))
        self.e.update('proj',dict(action='wallet',**wallet(provider='b',paid=0,gift=20,period='new')))
        self.assertEqual(len(self.snap()['wallet_history']),2)
        self.assertEqual(self.snap()['cash_totals'][0]['paid'],12)
        self.assertEqual(self.snap()['wallets'][0]['cash_rate'],0)
        self.e.update('proj',dict(action='wallet',**wallet(paid=None,period='newer')))
        self.assertIsNone(self.snap()['wallets'][0]['cash_rate'])
        self.assertEqual(self.snap()['cash_totals'][0]['unknown'],1)
        with self.assertRaises(ValueError):
            self.e.update('proj',dict(action='wallet',**wallet(gift=21)))

    def test_discount_locked_in_and_cap_in_cash(self):
        self.e.reserve('proj','one','a','m',team_cap=6,team_id='T')
        self.e.update('proj',dict(action='wallet',**wallet(provider='b',paid=40)))
        self.e.observe('one',charge())
        self.e.finish('one','complete')
        self.assertEqual(self.snap()['runs'][0]['cash_estimate'],2.5)
        self.assertEqual(self.snap()['totals'][0]['actual'],5)
        with self.assertRaises(economy.BudgetHold):
            self.e.reserve('proj','two','b','m',team_cap=22,team_id='T')
        self.e.reserve('proj','two','b','m',team_cap=22.5,team_id='T')

    def test_grant_is_not_a_payment_for_each_run(self):
        self.e.seed([wallet(provider='coupon',aliases=['coupon'],conditional_credit=True,paid=0,gift=20)],
                    [rate(provider='coupon')])
        self.e.reserve('proj','r','coupon','m')
        self.e.observe('r',charge())
        self.e.finish('r','complete')
        self.assertIsNone(self.snap()['runs'][0]['cash_estimate'])
        a=self.e.annotate('proj','general',[dict(provider='coupon',model='m')])[0]['economy']
        self.assertTrue(a['conditional_credit'])
        self.assertIsNone(a['cash_rate'])

    def test_no_foreign_balance_in_percent(self):
        self.e.update('proj',dict(action='balance',provider='a',amount=123,unit='点',source='test'))
        self.e.update('proj',dict(action='profile',**rate(kind='subscription',unit='%',reserve=None)))
        r=self.e.annotate('proj','general',[dict(provider='a',model='m')])[0]['economy']
        self.assertIsNone(r['balance'])

    def test_shared_funds_and_duplicate_invoice(self):
        self.e.update('proj',dict(action='balance',provider='a',amount=15,unit='点',source='test'))
        self.e.reserve('proj','one','a','m')
        with self.assertRaises(economy.BudgetHold):
            self.e.reserve('proj','two','b','m')
        for provider in ('a','b'):
            self.e.update('proj',dict(action='receipts',rows=[dict(provider=provider,unit='点',amount=3,
                                         source='bill',receipt_id='INVOICE-1')]))
        self.assertEqual(self.snap()['totals'][0]['actual'],3)
        self.assertEqual(len(self.snap()['receipts']),1)

    def test_subscriber_is_not_metered(self):
        self.e.update('proj',dict(action='wallet',**wallet(kind='subscription',list_price=15,paid=10)))
        self.assertIsNone(self.snap()['wallets'][0]['cash_rate'])
        self.assertFalse(self.snap()['totals'])

    def test_charge_alias_calibration_and_default_fallback(self):
        self.e.seed([wallet(provider='d',aliases=['d'],par=True,kind='metered',face=None,gift=None,paid=None,unit='CNY')],[])
        self.e.update('proj',dict(action='wallet',**wallet(provider='d',kind='metered',face=None,gift=None,paid=None,unit='CNY')))
        self.assertEqual(self.snap()['wallets'][0]['cash_rate'],1)
        self.e.update('proj',dict(action='reserve_price',provider='b',model='m',reserve=7))
        self.assertEqual(next(p for p in self.snap()['profiles'] if p['provider']=='b')['reserve'],7)

    def test_slabs_apply_per_event_not_summed_input(self):
        p=rate(model='tier',tiers=[dict(up_to=500,input_per_million=2,cached_input_per_million=1,output_per_million=5),
                                  dict(up_to=None,input_per_million=20,cached_input_per_million=10,output_per_million=50)])
        self.e.seed([],[p])
        for run,agg in [('separate',False),('bundled',True)]:
            self.e.reserve('proj',run,'a','tier')
            for step,count in enumerate([500,501],1):
                event=dict(type='usage',step=step,protocol='responses',aggregate=agg,raw={'input_tokens':count,
                         'input_tokens_details':{'cached_tokens':10,'cache_write_tokens':0},'output_tokens':100})
                self.e.observe(run,event)
                self.e.observe(run,event)
            self.e.finish(run,'complete')
        prices={r['run_id']:r['estimated'] for r in self.snap()['runs']}
        self.assertIsNone(prices['bundled'])
        self.assertAlmostEqual(prices['separate'],(490*2+10+500+491*20+100+5000)/1e6)
        self.assertEqual(cost_rules.estimate(dict(per_request=7),tokens(80),0,aggregate=True),(None,False))

    def test_cache_write_overlap_and_unknown(self):
        p=dict(cache_write_per_million=4)
        self.assertFalse(cost_rules.estimate(p,tokens(100),0)[1])
        p.update(input_per_million=2,cached_input_per_million=1,output_per_million=6)
        bad=dict(tokens(100),cache_write_tokens=10)
        self.assertFalse(cost_rules.estimate(p,bad,0)[1])
        good=dict(bad,uncached_input_tokens=80)
        self.assertEqual(cost_rules.estimate(p,good,0),(.00081,True))

    def test_times_and_known_holidays(self):
        p={'peak':{'per_request':4},'offpeak':{'per_request':2}}
        for date,value in [('2026-12-26 10:00',2),('2026-12-28 10:00',4),('2026-12-28 12:00',2),
                           ('2026-12-28 14:00',4),('2027-02-10 10:00',2),('2027-12-08 17:59',4),
                           ('2028-01-04 10:00',None)]:
            ts=datetime.fromisoformat(date+'+08:00').timestamp()
            self.assertEqual(cost_rules.select(p,{},ts).get('per_request'),value)
        self.assertEqual(cost_rules.select(p,{},None),{})

    def test_sub2api_actual_key_cost_not_in_project(self):
        obj={'planName':'wallet','unit':'USD','balance':88,'model_stats':[{'model':'gpt-example','requests':3,
                  'secret':'test'}],'usage':{'total':{'cost':1.123456789,'actual_cost':0.120001239}}}
        result=dict(extra=[],checked_at=datetime.now().astimezone().isoformat())
        with patch.object(quota,'_request_json',return_value=(200,obj,'')):
            self.assertTrue(quota._sub2api_usage(dict(base_url='https://example.test'),'mock',1,result))
        self.assertNotIn('secret',str(result))
        self.e.sync_quota(dict(accounts=[dict(ids=['a','b'],adapter='relay',result=result)]))
        self.assertEqual([round(x['amount'],9) for x in sorted(self.snap()['account_usage'],key=lambda r:r['amount'])],
                         [0.120001239,1.123456789])
        self.assertFalse(self.snap()['totals'])
        self.assertIsNone(self.snap()['wallets'][0]['used'])
        del obj['usage']
        obj['model_stats'][0]['actual_cost']=0.1234
        fresh=dict(extra=[],checked_at=result['checked_at'])
        with patch.object(quota,'_request_json',return_value=(200,obj,'')):
            quota._sub2api_usage(dict(base_url='https://example.test'),'mock',1,fresh)
        self.assertEqual(fresh['key_models'][0]['actual_cost'],0.1234)
        self.assertNotIn('key_actual_cost',fresh)

    def test_cli_index_is_scoped_omits_private_fields(self):
        args=mw.build_parser().parse_args(['costs','--project','proj','--provider','a','--json'])
        client=Mock()
        client.bootstrap.return_value=dict(projects=[dict(id='proj')])
        client.get.return_value=dict(self.snap(),routes=[dict(provider='a',model='m'),dict(provider='b',model='m')])
        out=Mock(json=True)
        self.assertEqual(mw.cmd_costs(client,out,args),0)
        values=[a.args[0] for a in out.line.call_args_list]
        self.assertEqual([v['type'] for v in values],['budget','account','price'])
        self.assertNotIn('source',values[-1])
        self.assertNotIn('b',values[1]['channels'])

if __name__=='__main__':unittest.main()

