import datetime, json, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import mw_paths,quota,economy

class Calibration(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.home=Path(d.name)
        self.e=economy.Economy(self.home)
        self.e.seed([dict(provider='a',aliases=['a','b'],period='test',kind='metered',unit='CNY',cash_unit='CNY',
                           face=3,gift=3,paid=0,source='test',conditional_credit=True)],
                    [dict(provider=p,model='m',kind='metered',unit='CNY',source='test',per_request=2,reserve=2) for p in ('a','b')])
        self.mode(credit_first=True)
    def mode(self,**attrs):
        with self.e.db(True) as db:
            w=json.loads(db.execute('SELECT body FROM purchases').fetchone()[0])
            w.update(attrs)
            db.execute('UPDATE purchases SET body=?',(json.dumps(w),))
    def snap(self):
        return self.e.snapshot('p')
    def finish(self,id):
        self.e.observe(id,dict(type='usage',protocol='responses',step=1,raw={}))
        self.e.finish(id,'complete')
    def test_shared_prepaid_credit_and_cash_spill(self):
        self.e.reserve('q','1','a','m')
        self.e.reserve('p','2','b','m')
        s=self.snap()['wallets'][0]
        self.assertEqual((s['credit_reserved'],s['credit_available']),(4,0))
        self.finish('1')
        self.finish('2')
        snap=self.snap()
        row=snap['runs'][0]
        self.assertEqual((row['estimated'],row['coupon_estimate'],row['cash_estimate']),(2,1,1))
        self.assertEqual(snap['wallets'][0]['remaining'],0)
        self.assertEqual(snap['wallets'][0]['cash_overage'],1)
        self.assertEqual(snap['cash_totals'][0]['paid'],0)
        self.assertEqual(self.e.annotate('p','general',[dict(provider='a',model='m')])[0]['economy']['coupon_estimate'],0)
        self.e.update('p',dict(action='balance',unit='CNY',amount=.5,provider='b',source='manual'))
        self.e.reserve('p','3','a','m')
        self.finish('3')
        self.assertEqual(self.snap()['runs'][0]['cash_estimate'],1.5)
    def test_claims_and_standalone_receipts(self):
        self.e.reserve('p','1','a','m')
        self.finish('1')
        row=dict(provider='a',unit='CNY',amount=.8,source='bill',run_id='1',receipt_id='r')
        self.e.update('p',dict(action='receipts',rows=[row,row]))
        other=dict(row,run_id='',receipt_id='s',amount=.25)
        self.e.update('p',dict(action='receipts',rows=[other,other]))
        self.assertEqual(self.snap()['wallets'][0]['remaining'],1.95)
        self.assertEqual(self.snap()['runs'][0]['coupon_estimate'],.8)
    def test_wan_resume_dedup(self):
        job=dict(task_id='t1',provider='bailian',model='wan2.2-kf2v-flash',resolution='480P',duration=5,status='submitted')
        self.e.video_charge('b',job)
        self.assertEqual(self.snap()['wallets'][0]['remaining'],3)
        for i in range(2):
            self.assertEqual(self.e.video_charge('a',dict(job,status='succeeded',model=None)),.5)
        self.e.video_charge('a',dict(job,task_id='t2',model='wan2.7-i2v',resolution='720P',duration=2,status='succeeded'))
        self.e.video_charge('a',dict(job,task_id='t3',status='failed'))
        self.assertEqual(self.snap()['wallets'][0]['remaining'],1.3)
    def test_local_unit_correction_only_on_opted_host(self):
        raw=dict(adapter='relay',host='example.test',endpoint='/v1/usage',balance=dict(amount=123,unit='USD'),
                 key_actual_cost=dict(amount=4,unit='$'),extra=[],checked_at=datetime.datetime.now().astimezone().isoformat())
        with patch.object(quota,'_DATA',self.home):
            self.assertEqual(quota._public_result(raw)['balance']['unit'],'USD')
            (self.home/'quota-units.json').write_text('{"example.test":"CNY"}',encoding='utf8')
            actual=quota._public_result(raw)
            self.assertEqual(actual['balance'],dict(amount=123,unit='CNY',reported_unit='USD'))
            self.assertEqual(actual['key_actual_cost']['unit'],'CNY')
            self.assertEqual(quota._public_result(dict(raw,host='another.test'))['balance']['unit'],'USD')
            self.assertEqual(raw['balance']['unit'],'USD')
    def test_correction_receipts_and_automatic_debit(self):
        self.mode(credit_first=False,conditional_credit=False,dollar_label_cny=True,par=True,face=None,gift=None,paid=None)
        self.e.update('p',dict(action='profile',provider='a',model='m',kind='metered',unit='USD',source='site'))
        self.assertEqual(next(p for p in self.snap()['profiles'] if p['provider']=='a')['unit'],'CNY')
        self.e.reserve('p','1','a','m')
        self.e.observe('1',dict(type='usage',step=1,raw={},protocol='responses',confirmed_cost=dict(unit='USD',amount=1.23)))
        self.e.finish('1','complete')
        self.e.update('p',dict(action='receipts',rows=[dict(provider='b',receipt_id='s',amount=1,source='s',unit='$')]))
        s=self.snap()
        self.assertEqual(s['runs'][0]['cash_estimate'],1.23)
        self.assertEqual(s['totals'][0]['unit'],'CNY')
        self.assertEqual(s['totals'][0]['actual'],2.23)
        self.assertEqual(s['receipts'][0]['unit'],'CNY')
if __name__=='__main__':unittest.main()
