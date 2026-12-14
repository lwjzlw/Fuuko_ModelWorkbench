import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from store import Store

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('full_eval',ROOT/'scripts/evaluate_full_delegation.py')
ev=importlib.util.module_from_spec(spec);spec.loader.exec_module(ev)
PARSE='''import csv,io
def parse_orders(text):
    rows=[]
    for row in csv.DictReader(io.StringIO(text.lstrip('\\ufeff'))):
        if row['active'].strip().lower()!='yes':continue
        n=int(row['quantity'])
        if n<0:raise ValueError('negative')
        rows.append({'item':row['item'],'quantity':n,'unit_price':row['unit_price']})
    return rows
'''
PRICE='''from decimal import Decimal,ROUND_HALF_UP
def total_cents(rows):
    result=0
    for row in rows:
        price=Decimal(row['unit_price'])
        if price<0:raise ValueError('negative')
        result+=int((price*row['quantity']).quantize(Decimal('0.01'),rounding=ROUND_HALF_UP)*100)
    return result
'''


class FullDelegationEvalTests(unittest.TestCase):
    def test_both_repairs_required_and_protected_tests_cannot_be_changed(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'case';m=ev.prepare(p)
            self.assertFalse(ev.judge(p,m)['artifact_passed'])
            (p/'parse_orders.py').write_text(PARSE,encoding='utf-8')
            self.assertFalse(ev.judge(p,m)['artifact_passed'])
            (p/'price_orders.py').write_text(PRICE,encoding='utf-8')
            self.assertTrue(ev.judge(p,m)['artifact_passed'])
            (p/'invoice.py').write_text('pass\n',encoding='utf-8')
            self.assertFalse(ev.judge(p,m)['artifact_passed'])
    def test_summary_is_not_command_evidence(self):
        e=ev.FullEvidence()
        for number,name in enumerate(('parse_orders.py','price_orders.py')):
            identity=str(number)
            e.observe({'type':'tool','status':'complete','name':'delegate_task','arguments':{'scope':[name]},
                       'result':{'ok':True,'result':{'delegation_id':identity,'mode':'full','status':'returned'}}})
        self.assertTrue(e.checks()['two_full_children'])
        self.assertFalse(e.checks()['parent_read_both_command_receipts'])
        with tempfile.TemporaryDirectory() as d:
            # Exercise the real public Store shape, including archived results.
            root=Path(d);project=root/'project';project.mkdir();store=Store(root/'data')
            project_id=store.add_project('Synthetic benchmark',str(project))['id']
            chat=store.create_chat(project_id,'fixture','fixed-model')['id']
            for identity in ('0','1'):
                message=store.add_message(chat,'assistant','Child summary is insufficient.',provider='fixture',model='fixed-model')['id']
                result={'exit_code':0,'timed_out':False,'stdout':'','stderr':'Ran 3 tests in 0.001s\n\nOK\n'}
                if identity=='1':
                    reference=store.save_command_output(chat,'fixture','fixed-model',message,'cmd',result)
                    result={**result,'output_evidence':reference}
                store.save_tools(message,[{'name':'run_command','call_id':'cmd','arguments':{'script':'python -m unittest discover -s tests'},
                                            'status':'complete','result':{'ok':True,'result':result}}])
                for call_id in ('','cmd'):
                    page=store.get_history_evidence(chat,'fixture','fixed-model',message,call_id)
                    e.observe({'type':'tool','status':'complete','name':'delegation_read',
                               'arguments':{'delegation_id':identity,'source':'evidence','call_id':call_id},
                               'result':{'ok':True,'result':page}})
        self.assertTrue(e.checks()['parent_read_both_command_receipts'])
        e.observe({'type':'tool','status':'complete','name':'run_command',
                   'arguments':{'script':'python -B -m unittest discover -s tests'},
                   'result':{'ok':True,'result':{'exit_code':0,'stderr':'Ran 7 tests in 0.001s\n\nOK\n'}}})
        self.assertTrue(all(e.checks().values()))
    def test_successful_non_test_or_unindexed_receipt_does_not_qualify(self):
        e=ev.FullEvidence();e.indexes['child']={'other':'read_file'}
        body={'exit_code':0,'stderr':'Ran 3 tests in 0.001s\n\nOK\n'}
        for call_id in ('other','unknown'):
            e.observe({'type':'tool','status':'complete','name':'delegation_read',
                       'arguments':{'delegation_id':'child','source':'evidence','call_id':call_id},
                       'result':{'ok':True,'result':{'call_id':call_id,'content':json.dumps(body)}}})
        self.assertFalse(e.receipts)
        self.assertFalse(ev.unittest_success({'exit_code':0,'stdout':'OK'},3))
        self.assertFalse(ev.unittest_success({'exit_code':False,'stderr':body['stderr']},3))
        e.observe({'type':'tool','status':'complete','name':'run_command',
                   'arguments':{'script':'python -B -m unittest discover -s tests'},
                   'result':{'ok':True,'result':{'exit_code':0,'stderr':'Ran 7 tests in 0.001s\n\nOK\n'}}})
        self.assertFalse(e.parent_integration)
    def test_failed_or_read_child_cannot_pass(self):
        e=ev.FullEvidence();e.children={'a':{'mode':'read','status':'returned','scope':['parse_orders.py']},
                                      'b':{'mode':'full','status':'failed','scope':['price_orders.py']}}
        self.assertFalse(e.checks()['two_full_children']);self.assertFalse(e.checks()['children_returned'])
    def test_failed_child_identity_is_counted_without_becoming_accepted(self):
        e=ev.FullEvidence()
        for identity,scope,status in (('a','parse_orders.py','budget_exhausted'),('b','price_orders.py','returned')):
            e.observe({'type':'tool','status':'error' if identity=='a' else 'complete','name':'delegate_task',
                       'arguments':{'scope':[scope]},'result':{'ok':identity!='a','result':{
                           'delegation_id':identity,'mode':'full','status':status,'isError':identity=='a'}}})
        self.assertTrue(e.checks()['two_full_children'])
        self.assertTrue(e.checks()['separate_scope'])
        self.assertFalse(e.checks()['children_returned'])
        self.assertFalse(e.checks()['parent_read_both_command_receipts'])
    def test_review_requires_current_result_and_parent_integration_receipt(self):
        e=ev.FullEvidence(require_review=True)
        for identity,scope in (('a','parse_orders.py'),('b','price_orders.py')):
            e.children[identity]={'mode':'full','status':'returned','scope':[scope],'sha256':identity*64}
        e.receipts={'a','b'}
        e.parent_integration=True;e.integration_calls={'parent-test'}
        def review(identity,digest,call_id):
            e.observe({'type':'tool','status':'complete','name':'delegation_review',
                       'result':{'ok':True,'result':{'delegation_id':identity,'parent_acceptance':'accepted',
                           'review':{'verdict':'accepted','current':True,'result_sha256':digest,
                                     'evidence':[{'call_id':call_id}]}}}})
        review('a','a'*64,'child-test')
        review('b','c'*64,'parent-test')
        self.assertFalse(e.checks()['parent_recorded_both_reviews'])
        self.assertFalse(e.reviews)
        review('a','a'*64,'parent-test');review('b','b'*64,'parent-test')
        self.assertTrue(all(e.checks().values()))
    def test_prompts_require_full_edit_test_and_parent_readback(self):
        self.assertIn('mode=full',ev.PARENT_PROMPT)
        self.assertIn('run_command receipt by call_id',ev.PARENT_PROMPT)
        self.assertIn('Do not edit either module yourself',ev.PARENT_PROMPT)


if __name__=='__main__':unittest.main()
