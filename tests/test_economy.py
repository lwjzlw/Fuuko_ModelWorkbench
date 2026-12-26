"""Project cost control. Local SQLite, synthetic providers and the real HTTP dispatch host."""
import concurrent.futures
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch,Mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import mw_paths, mw, economy, team_director, team_routes
from tests import test_team_resume as fixture


def profile(provider='p', model='m', **extra):
    return dict(dict(action='profile',provider=provider,model=model,kind='points',unit='点',
                     source='本地模拟',reserve=3,per_request=1),**extra)


def event(step=1, **kwargs):
    return dict(type='usage',step=step,protocol='responses',raw={
        'input_tokens':500,'input_tokens_details':{'cached_tokens':100,'cache_write_tokens':0},
        'output_tokens':200},**kwargs)


class Ledger(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.e=economy.Economy(d.name)
        self.e.update('a',profile())
        self.e.update('a',dict(action='budget',unit='点',budget=5))

    def test_racing_parallel_workers(self):
        def start(i):
            try:
                economy.Economy(self.e.path.parent).reserve('a',str(i),'p','m')
                return str(i)
            except economy.BudgetHold:
                return None
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            good=list(filter(None,pool.map(start,range(1,10))))
        self.assertEqual(len(good),1)
        self.assertEqual(self.e.snapshot('a')['totals'][0]['available'],2)
        r=good[0]
        self.e.finish(r,'complete')
        with self.assertRaises(economy.BudgetHold):self.e.reserve('a','next','p','m')
        self.e.update('a',dict(action='release',run_id=r))
        self.e.reserve('a','next','p','m')
        self.assertIsNone(self.e.snapshot('a')['totals'][0]['actual'])
        self.e.reserve('b','other','p','m')
        with self.assertRaises(economy.BudgetHold):self.e.reserve('a','another','q','m')

    def test_replay_snapshot_and_partial(self):
        e=self.e
        e.reserve('a','r','p','m')
        e.update('a',profile(per_request=8))
        e.observe('r',event())
        e.observe('r',event())
        e.observe('r',dict(type='result',usage=event()['raw']))
        e.finish('r','complete')
        row=e.snapshot('a')['runs'][0]
        self.assertEqual(row['estimated'],1)
        self.assertEqual(row['usage']['requests'],1)
        self.assertIsNone(row['actual'])
        receipt=dict(receipt_id='invoice123',provider='p',unit='点',source='bill.csv',amount=2,run_id='r')
        data=dict(action='receipts',rows=[receipt,receipt])
        e.update('a',data)
        e.update('a',data)
        self.assertEqual(len(e.snapshot('a')['receipts']),1)
        total=e.snapshot('a')['totals'][0]
        self.assertEqual((total['available'],total['estimated'],total['actual']),(3,None,2))
        with self.assertRaises(ValueError):e.update('a',dict(action='receipts',rows=[
            dict(receipt,run_id='',receipt_id='2'),dict(receipt,amount=3)]))
        self.assertEqual(len(e.snapshot('a')['receipts']),1)
        with self.assertRaises(ValueError):e.update('b',data)
        with self.assertRaises(ValueError):e.update('a',dict(data,rows=[dict(receipt,receipt_id='alt')]))

    def test_unknown_unit_zero_unequal_currency_and_stale_quota(self):
        e=self.e
        for amount in (False,-1,float('inf'),.00000000001,'NaN',2e20):
            with self.assertRaises(ValueError):e.update('a',dict(action='budget',unit='USD',budget=amount))
        e.update('a',profile(effort='high',unit='USD'))
        with self.assertRaises(economy.BudgetHold):e.reserve('a','m','p','m','high')
        e.update('a',dict(action='budget',unit='USD',budget=3))
        e.reserve('a','m','p','m','high')
        e.observe('m',event(confirmed_cost={'amount':0,'currency':'USD'}))
        e.finish('m','complete')
        self.assertEqual(e.snapshot('a')['runs'][0]['actual'],0)
        e.sync_quota({'accounts':[dict(adapter='relay',ids=['p'],result={'status':'ok','checked_at':
            '2020-01-01T00:00:00+08:00','balance':dict(unit='点',amount=.5)})]})
        self.assertTrue(e.snapshot('a')['balances'][0]['stale'])
        e.reserve('a','r','p','m')
        e.abort('r')
        e.update('a',dict(action='balance',provider='p',amount=4,unit='点',source='test'))
        e.reserve('a','r1','p','m')
        with self.assertRaises(economy.BudgetHold):e.reserve('b','r2','p','m')

    def test_confirmed_receipt_quote_and_account_spend_do_not_mix(self):
        import transport
        service=transport._WorkbenchSessionServices()
        paid=service.sanitize_usage(dict(confirmed_cost={'currency':'CNY','amount':.42,'opaque':'hidden'}))
        self.assertEqual(paid,dict(confirmed_cost={'currency':'CNY','amount':.42}))
        for bad in ({'cost':1},{'confirmed_cost':{'amount':1}},{'confirmed_cost':{'amount':False,'currency':'USD'}}):
            self.assertEqual(service.sanitize_usage(bad),{})
        self.e.reserve('b','bill','other','n')
        self.e.observe('bill',event(1,event_id='stable',cli_reference_usd=3.2,**paid))
        self.e.observe('bill',event(3,event_id='stable',**paid))
        self.e.finish('bill','complete')
        self.e.sync_quota({'accounts':[dict(adapter='test',ids=['other'],result={'status':'ok',
            'checked_at':'2026-10-01T00:00:00+08:00','used':{'amount':90,'unit':'CNY'}})]})
        s=self.e.snapshot('b')
        self.assertEqual(s['runs'][0]['cli_reference_usd'],3.2)
        self.assertEqual(s['runs'][0]['usage']['requests'],1)
        self.assertEqual(s['totals'][0]['actual'],.42)
        self.assertEqual(s['account_usage'][0]['amount'],90)

    def test_token_pricing_and_unknown(self):
        self.e.update('a',profile(per_request=None,input_per_million=1,cached_input_per_million=.5,
                                  output_per_million=10))
        self.e.reserve('a','r','p','m')
        self.e.observe('r',event())
        self.e.finish('r','complete')
        self.assertAlmostEqual(self.e.snapshot('a')['runs'][0]['estimated'],.00245)
        self.e.reserve('a','r2','p','m')
        self.e.observe('r2',dict(type='usage',step=1,raw={'input_tokens':500},protocol='responses'))
        self.e.finish('r2','complete')
        row=self.e.snapshot('a')['runs'][0]
        self.assertIsNone(row['estimated'])
        self.assertEqual(row['reserved'],3)

    def test_total_cost_not_list_price(self):
        rows=[]
        for provider,price in [('cheap',.4),('reliable',.8)]:
            self.e.update('b',profile(provider,per_request=price))
            rows.append(dict(provider=provider,route_id=provider,model='m',effort='',available=True,allowed=True))
            for i in range(4):
                run=provider+str(i)
                self.e.reserve('b',run,provider,'m',task='creative')
                self.e.observe(run,event())
                self.e.finish(run,'complete')
                self.e.update('b',dict(action='review',run_id=run,success=i==0 or provider=='reliable',
                                       quality=80,rework=.05))
        self.e.annotate('b','creative',rows)
        self.assertAlmostEqual(rows[0]['economy']['expected'],1.8)
        self.assertAlmostEqual(rows[1]['economy']['expected'],.85)
        self.assertEqual(team_routes.recommend({'strategy':'cash'},rows)[0]['provider'],'reliable')
        self.assertIsNone(self.e.annotate('b','development',[dict(provider='cheap',model='m')])[0]['economy']['expected'])


class Runtime(unittest.TestCase):
    setUp = fixture.TeamResumeTests.setUp
    tearDown = fixture.TeamResumeTests.tearDown
    request = fixture.TeamResumeTests.request
    capture = fixture.TeamResumeTests.capture
    wait = fixture.TeamResumeTests.wait
    finish = fixture.TeamResumeTests.finish
    send = fixture.TeamResumeTests.send
    initial = fixture.TeamResumeTests.initial

    def fund(self,cap):
        for item in (profile('team_a','fixture-model'),profile('team_b','fixture-model'),
                     dict(action='budget',unit='点',budget=cap)):
            code,data=self.request('POST','/api/team/economy',dict(item,project_id=self.project['id']))
            self.assertEqual(code,200,data)

    def test_atomic_preflight_and_aux_project(self):
        self.fund(3)
        owner=self.send('main','full')
        aux=self.app.store.create_chat(self.project['id'],'team_a','fixture-model')
        code,data=self.request('POST','/api/send',dict(chat_id=aux['id'],provider='team_a',model='fixture-model',
                                                    text='next',team_assist=True))
        self.assertEqual(code,400,data)
        self.assertIn('预算',data['error'])
        self.assertEqual(self.app.store.get_chat(aux['id'])['messages'],[])
        self.assertEqual(len(self.executions),1)
        owner['waiting']='q'
        code,data=self.request('GET','/api/runs/signals?ids='+owner['id'])
        self.assertEqual(data['runs'][0]['status'],'waiting')
        self.assertNotIn('text',data['runs'][0])
        self.assertEqual(self.request('GET','/api/runs/signals?ids=bad')[0],400)
        client=Mock()
        client.get.return_value=data
        out=Mock(json=True)
        self.assertEqual(mw.cmd_wait_any(client,out,Mock(run=[owner['id']],timeout=0)),0)
        self.assertEqual(out.line.call_args[0][0]['ready'][0]['run_id'],owner['id'])

    def test_budget_denial_keeps_unstarted_assignment_pending(self):
        self.fund(6)
        root,team_id=self.initial()
        ctx=root['team_context']
        team=self.app.teams.get(team_id)
        self.app.teams.call(ctx,'plan',{'expected_revision':team['revision'],'tasks':[
            dict(id=name,goal='synthetic',write_scope=[name+'.txt'],route_id='team_b::fixture-model',
                 criteria=[dict(id='pass',description='result checked',kind='judgment')]) for name in ('first','second')]})
        result=self.app.teams.call(ctx,'dispatch',{})
        self.assertEqual(result['started_count'],1,result)
        self.assertIn('预算',result['waiting'][0]['reason'])
        self.assertEqual(self.app.teams.get(team_id)['tasks'][1]['attempts'],[])
        self.assertEqual(self.app.economy.snapshot(self.project['id'])['totals'][0]['available'],0)
        self.fund(9)
        self.assertEqual(self.app.teams.call(ctx,'dispatch',{})['started_count'],1)


if __name__ == '__main__':
    unittest.main()

