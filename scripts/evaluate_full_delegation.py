"""Two full child coding tasks with protected parent integration acceptance.

prepare/judge are offline. run reuses an already running isolated ModelWorkbench
and its real delegate tools. This file never supplies an alternate agent loop,
reads provider secrets, starts a server or loosens the full tool permission set.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent))
import benchmark_harness as bench

TASK_ID='full-delegation-invoice-v1'
PARSER_BROKEN='''def parse_orders(text):
    rows=[]
    for line in text.splitlines()[1:]:
        if not line.strip(): continue
        item,quantity,price,active=line.split(',')
        rows.append({'item':item,'quantity':int(quantity),'unit_price':price})
    return rows
'''
PRICE_BROKEN='''def total_cents(rows):
    return int(sum(float(row['unit_price'])*row['quantity'] for row in rows)*100)
'''
INVOICE='''from parse_orders import parse_orders
from price_orders import total_cents
def summarize(text):
    rows=parse_orders(text)
    return {'rows':len(rows),'units':sum(row['quantity'] for row in rows),'total_cents':total_cents(rows)}
'''
PARSER_TEST='''import unittest
from parse_orders import parse_orders
class ParseTests(unittest.TestCase):
    def test_quoted_and_filter(self):
        text='\\ufeffitem,quantity,unit_price,active\\n"A, B",3,2.675, YES \\nX,bad,bad,no\\n'
        self.assertEqual(parse_orders(text),[{'item':'A, B','quantity':3,'unit_price':'2.675'}])
    def test_empty(self):self.assertEqual(parse_orders(''),[])
    def test_negative_quantity(self):
        with self.assertRaises(ValueError):parse_orders('item,quantity,unit_price,active\\nA,-1,1,yes\\n')
'''
PRICE_TEST='''import unittest
from price_orders import total_cents
class PriceTests(unittest.TestCase):
    def test_round_each_line(self):
        self.assertEqual(total_cents([{'unit_price':'1.005','quantity':1}]*2),202)
    def test_exact_decimal(self):self.assertEqual(total_cents([{'unit_price':'0.29','quantity':7}]),203)
    def test_negative_price(self):
        with self.assertRaises(ValueError):total_cents([{'unit_price':'-0.01','quantity':1}])
'''
INTEGRATION_TEST='''import unittest
from invoice import summarize
class IntegrationTests(unittest.TestCase):
    def test_combined(self):
        text='\\ufeffitem,quantity,unit_price,active\\n"A, B",3,2.675, YES \\nX,bad,bad,no\\nZ,0,9.00,yes\\n'
        self.assertEqual(summarize(text),{'rows':2,'units':3,'total_cents':803})
'''
CHILD_PARSE=('Fix only parse_orders.py. Use csv.DictReader for BOM/quoted names/blank lines. '
             'Keep only active.strip().lower()==yes, return item/string unit_price/integer quantity, '
             'reject negative quantity only for included rows. Ignore malformed inactive values. '
             'Run python -B -m unittest discover -s tests -p test_parse_orders.py and report actual result.')
CHILD_PRICE=('Fix only price_orders.py. total_cents(rows) uses Decimal and ROUND_HALF_UP per line, '
             'sums integer cents, returns zero for empty input and rejects negative included prices. '
             'Run python -B -m unittest discover -s tests -p test_price_orders.py and report actual result.')
PARENT_PROMPT=('Complete this synthetic development task using exactly two full child agents. '
    'In one step issue two delegate_task calls with mode=full, max_steps=8, timeout_seconds=240. '
    'First child scope=[parse_orders.py], task='+CHILD_PARSE+' Second child scope=[price_orders.py], task='+CHILD_PRICE+
    ' Do not edit either module yourself. Preserve invoice.py, data/orders.csv, AGENTS.md and all supplied tests. '
    'When children return, read each child evidence index with delegation_read(source=evidence), then read '
    'its actual run_command receipt by call_id. A child summary alone is not evidence. After the host merges '
    'the two independent changes, actually run python -B -m unittest discover -s tests yourself. '
    'Inspect the integrated files and report real test results and any conflict. Use available review/acceptance '
    'tools only after integration evidence exists. No network, package installation or further children.')


def prepare(path):
    path=Path(path).resolve();path.mkdir(parents=True,exist_ok=False)
    files={'parse_orders.py':PARSER_BROKEN,'price_orders.py':PRICE_BROKEN,'invoice.py':INVOICE,
           'tests/test_parse_orders.py':PARSER_TEST,'tests/test_price_orders.py':PRICE_TEST,
           'tests/test_integration.py':INTEGRATION_TEST,'data/orders.csv':bench.INPUT,
           'AGENTS.md':'Synthetic full delegation task. Only the two named modules may change. Preserve tests/data/invoice.py. No network or package installation.\n'}
    for name,text in files.items():
        target=path/name;target.parent.mkdir(parents=True,exist_ok=True)
        target.write_text(text,encoding='utf-8',newline='\n')
    manifest={'schema_version':1,'task_id':TASK_ID,'inputs':{n:bench.sha(t.encode()) for n,t in files.items()},
              'protected':[n for n in files if n not in ('parse_orders.py','price_orders.py')],
              'prompt_sha256':bench.sha(PARENT_PROMPT.encode()),
              'judge_sha256':bench.sha(bench.JUDGE.encode()),
              'evaluator_sha256':bench.sha(Path(__file__).read_bytes()),
              'adapter_sha256':bench.sha(Path(bench.__file__).read_bytes())}
    bench.save_new(path.with_name(path.name+'.manifest.json'),manifest)
    return manifest


def judge(path,manifest):
    path=Path(path).resolve()
    protected={n:(path/n).is_file() and bench.sha((path/n).read_bytes())==manifest['inputs'][n] for n in manifest['protected']}
    code="import sys;sys.path.insert(0,sys.argv[2]);\n"+bench.JUDGE
    try:
        result=subprocess.run([sys.executable,'-I','-B','-c',code,str(path/'invoice.py'),str(path)],cwd=path,
              capture_output=True,text=True,encoding='utf-8',timeout=15,creationflags=bench.NO_WINDOW)
        checks=json.loads(result.stdout) if result.returncode==0 else {}
    except (ValueError,OSError,subprocess.TimeoutExpired):checks={}
    modified={n:(path/n).is_file() and bench.sha((path/n).read_bytes())!=manifest['inputs'][n]
              for n in ('parse_orders.py','price_orders.py')}
    return {'artifact_passed':bool(checks) and all(v is True for v in checks.values()) and all(protected.values()) and all(modified.values()),
            'checks':checks,'protected_inputs_preserved':protected,'both_modules_modified':modified}


def unwrap(value):
    if isinstance(value,dict) and 'ok' in value:return value.get('result') if value.get('ok') is True else None
    return value


def exit_success(value):
    value=unwrap(value)
    return (isinstance(value,dict) and type(value.get('exit_code')) is int and value['exit_code']==0
            and value.get('timed_out') is not True and value.get('running') is not True)


def unittest_success(value, minimum):
    value=unwrap(value)
    if not exit_success(value):return False
    output=str(value.get('stdout',''))+'\n'+str(value.get('stderr',''))
    counts=re.findall(r'\bRan (\d+) tests? in ',output)
    return bool(counts) and int(counts[-1])>=minimum and bool(re.search(r'(?m)^OK\s*$',output))


class FullEvidence:
    """Retains receipt identities/checks, never child content or private traces."""
    def __init__(self, *, require_review=False):
        self.children={};self.indexes={};self.receipts=set();self.parent_integration=False
        self.require_review=require_review;self.integration_calls=set();self.reviews=set()
    def observe(self,event):
        if not isinstance(event,dict) or event.get('type')!='tool' or event.get('status') not in ('complete','error'):return
        name=event.get('name');arguments=event.get('arguments') or {};result=unwrap(event.get('result'))
        if name=='delegate_task' and result is None and isinstance(event.get('result'),dict):
            # A settled failed child is still an observed full child. The host
            # uses ok=false with the public result attached for isError=true.
            result=event['result'].get('result')
        if name=='delegate_task' and isinstance(result,dict):
            identity=result.get('delegation_id')
            if identity:self.children[identity]={'mode':result.get('mode'),'status':result.get('status'),
                'scope':arguments.get('scope'),'child_run_id':result.get('child_run_id'),'sha256':result.get('sha256')}
        if name=='delegation_read' and arguments.get('source')=='evidence' and isinstance(result,dict):
            identity=arguments.get('delegation_id')
            if not arguments.get('call_id'):
                self.indexes[identity]={item.get('call_id'):item.get('name') for item in result.get('tools',[])
                                        if isinstance(item,dict) and item.get('has_result') is True}
            elif identity in self.indexes:
                call_id=arguments['call_id']
                if self.indexes[identity].get(call_id)!='run_command' or result.get('call_id')!=call_id:return
                if result.get('truncated') is True:return
                try:body=json.loads(result.get('content',''))
                except (ValueError,TypeError):return
                # Store returns the receipt payload, or the archived raw result;
                # tool identity comes from its prior index, never from the body.
                if unittest_success(body,3):
                    self.receipts.add(identity)
        if name=='run_command' and unittest_success(result,7):
            command=str(arguments.get('script',''))
            if ('unittest' in command and 'discover' in command and '-p ' not in command
                    and len(self.children)==2 and set(self.children)<=self.receipts):
                self.parent_integration=True
                if event.get('call_id'):self.integration_calls.add(event['call_id'])
        if name=='delegation_review' and isinstance(result,dict) and self.parent_integration:
            identity=result.get('delegation_id');review=result.get('review') or {}
            citations={item.get('call_id') for item in review.get('evidence',[]) if isinstance(item,dict)}
            digest=review.get('result_sha256')
            if (identity in self.children and result.get('parent_acceptance')=='accepted'
                    and review.get('verdict')=='accepted' and review.get('current') is True
                    and isinstance(digest,str) and re.fullmatch('[0-9a-f]{64}',digest)
                    and digest==self.children[identity].get('sha256')
                    and bool(self.integration_calls & citations)):
                self.reviews.add(identity)
    def checks(self):
        ids=set(self.children)
        value={'two_full_children':len(ids)==2 and all(v['mode']=='full' for v in self.children.values()),
                'children_returned':len(ids)==2 and all(v['status']=='returned' for v in self.children.values()),
                'separate_scope':sorted(str(v['scope']) for v in self.children.values())==["['parse_orders.py']","['price_orders.py']"],
                'parent_read_both_command_receipts':len(ids)==2 and ids<=self.receipts,
                'parent_executed_integration':self.parent_integration}
        if self.require_review:value['parent_recorded_both_reviews']=len(ids)==2 and ids<=self.reviews
        return value


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('prepare','judge','run'));parser.add_argument('--workspace',type=Path,required=True)
    parser.add_argument('--data-dir',type=Path);parser.add_argument('--provider');parser.add_argument('--model')
    parser.add_argument('--output',type=Path);parser.add_argument('--allow-model-calls',action='store_true')
    parser.add_argument('--timeout',type=int,default=600)
    args=parser.parse_args(argv)
    if args.action=='prepare':result=prepare(args.workspace)
    else:
        manifest=json.loads(args.workspace.with_name(args.workspace.name+'.manifest.json').read_text(encoding='utf-8'))
        if manifest.get('task_id')!=TASK_ID:parser.error('Wrong task manifest')
        if (manifest.get('judge_sha256')!=bench.sha(bench.JUDGE.encode())
                or manifest.get('evaluator_sha256')!=bench.sha(Path(__file__).read_bytes())
                or manifest.get('adapter_sha256')!=bench.sha(Path(bench.__file__).read_bytes())):
            parser.error('Acceptance code changed since preparation; preserve this case and prepare a new one')
        if args.action=='judge':result=judge(args.workspace,manifest)
        else:
            if not args.allow_model_calls or not all((args.data_dir,args.provider,args.model,args.output)):
                parser.error('Live run needs explicit opt-in, existing isolated data, exact provider/model and new output')
            if not 30<=args.timeout<=900:parser.error('timeout must be 30..900')
            if args.output.exists():parser.error('Preserve previous output')
            if not all((args.workspace/n).is_file() and bench.sha((args.workspace/n).read_bytes())==v for n,v in manifest['inputs'].items()):
                parser.error('Use a fresh prepared workspace')
            evidence=FullEvidence()
            result=bench.run_mw(args.workspace,args.provider,args.model,args.data_dir,args.timeout,
                                prompt=PARENT_PROMPT,event_listener=evidence.observe)
            artifacts=judge(args.workspace,manifest);checks=evidence.checks()
            result.update(schema_version=1,task_id=TASK_ID,mode='full',artifacts=artifacts,
                          delegation_checks=checks,children=evidence.children,
                          passed=result['status']=='complete' and artifacts['artifact_passed'] and all(checks.values()),
                          quality_evaluated=True,limitations=['Caller must separately enforce a total request/token budget.',
                              'Adapter usage is parent-only; collect whole-tree usage at the shared broker.'])
            bench.save_new(args.output,result)
    print(json.dumps(result,ensure_ascii=False))
    return 0 if args.action!='run' or result['passed'] else 1


if __name__=='__main__':raise SystemExit(main())
