"""Offline contract tests for comparison evidence; no model or DSH install."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('benchmark_harness', ROOT / 'scripts' / 'benchmark_harness.py')
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)

FIXED = '''import csv,io
from decimal import Decimal, ROUND_HALF_UP
def summarize(text):
    result={'rows':0,'units':0,'total_cents':0}
    for row in csv.DictReader(io.StringIO(text.lstrip('\\ufeff'))):
        if row['active'].strip().lower() != 'yes': continue
        quantity=int(row['quantity']);price=Decimal(row['unit_price'])
        if quantity < 0 or price < 0: raise ValueError('negative')
        result['rows']+=1;result['units']+=quantity
        result['total_cents']+=int((price*quantity).quantize(Decimal('0.01'),rounding=ROUND_HALF_UP)*100)
    return result
'''


class BenchmarkHarnessTests(unittest.TestCase):
    def test_judge_rejects_baseline_and_accepts_real_code_with_exact_rounding(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)/'case'
            manifest = bench.prepare(root)
            self.assertFalse(bench.judge(root, manifest)['passed'])
            (root/'invoice.py').write_text(FIXED, encoding='utf-8')
            accepted = bench.judge(root, manifest)
            self.assertTrue(accepted['passed'], accepted)
            self.assertEqual(len(accepted['checks']), 7)
            (root/'tests/test_invoice.py').write_text('pass\n', encoding='utf-8')
            self.assertFalse(bench.judge(root, manifest)['passed'])

    def test_prepare_refuses_existing_workspace_and_preserves_previous_result(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)/'case'
            bench.prepare(root)
            with self.assertRaises(FileExistsError): bench.prepare(root)
            path = Path(folder)/'result.json'
            bench.save_new(path, {'status':'error'})
            with self.assertRaises(FileExistsError): bench.save_new(path, {})
            self.assertEqual(json.loads(path.read_text()), {'status':'error'})

    def test_private_reasoning_does_not_set_first_public_or_survive_report(self):
        clock = [1.0]
        obs = bench.Observation('dsh', lambda: clock[0])
        clock[0] = 2.0
        obs.observe({'type':'thinking','text':'PRIVATE_CANARY'})
        self.assertIsNone(obs.first_public_ms)
        clock[0] = 3.0
        obs.observe({'type':'text','text':'PUBLIC_CANARY'})
        clock[0] = 4.0
        obs.observe({'type':'text','text':'later'})
        result = obs.result('complete')
        self.assertEqual(result['timing']['first_public_output_ms'], 2000)
        self.assertEqual(result['timing']['wall_ms'], 3000)
        self.assertIsNone(result['timing']['first_token_ms'])
        self.assertNotIn('CANARY', json.dumps(result))

    def test_dsh_usage_missing_steps_stays_unknown_and_duplicate_steps_are_not_added(self):
        obs = bench.Observation('dsh')
        event = {'type':'status','phase':'step_end','turn':1,'step':1,
                 'usage':{'inputTokens':10,'outputTokens':2,'cacheReadTokens':0}}
        obs.observe(event);obs.observe(event)
        self.assertEqual(obs.usage()['input_tokens'],10)
        self.assertEqual(obs.usage()['cache_read_tokens'],0)
        self.assertIsNone(obs.usage()['cache_write_tokens'])
        obs.observe({'type':'status','phase':'step_end','turn':1,'step':2})
        self.assertIsNone(obs.usage()['input_tokens'])
        self.assertEqual(obs.usage()['known_totals']['input_tokens'],10)

    def test_mw_usage_is_cumulative_snapshot_not_sum_and_missing_is_unknown(self):
        obs = bench.Observation('mw')
        self.assertIsNone(obs.usage()['input_tokens'])
        obs.observe({'type':'usage','usage':{'input_tokens':5,'output_tokens':1,'requests':1}})
        obs.observe({'type':'usage','usage':{'input_tokens':12,'output_tokens':3,'requests':2}})
        self.assertEqual(obs.usage()['input_tokens'],12)
        self.assertEqual(obs.usage()['reported_steps'],2)

    def test_tool_double_events_not_counted_twice_and_delegation_visible(self):
        obs = bench.Observation('mw')
        event = {'type':'tool','name':'run_command','call_id':'a'}
        obs.observe(event);obs.observe(event)
        obs.observe({'type':'tool','name':'delegate_task','call_id':'b'})
        self.assertEqual(obs.command_calls,1)
        self.assertEqual(len(obs.tools),2)
        self.assertTrue(obs.delegated)
        dsh = bench.Observation('dsh')
        dsh.observe({'type':'tool_call','tool':'pwsh','callId':'dsh-a'})
        self.assertEqual(dsh.command_calls,1)

    def test_failures_and_unavailable_remain_in_same_denominator(self):
        results = [{'status':'complete','acceptance':{'passed':True}},
                   {'status':'error'}, {'status':'unavailable'},
                   {'status':'complete','acceptance':{'passed':False}}]
        result = bench.summarize(results)
        self.assertEqual(result['acceptance_rate'],.25)
        self.assertEqual(result['planned_observed_runs'],4)
        self.assertIsNone(bench.summarize([])['acceptance_rate'])

    def test_execution_requires_explicit_opt_in(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)/'case';bench.prepare(root)
            with self.assertRaises(SystemExit), patch.object(bench,'run_mw') as runner:
                bench.main(['run','--host','mw','--workspace',str(root),'--output',str(Path(folder)/'r.json'),
                            '--provider','fixture','--model','fixed','--binding-file','absent.json'])
            runner.assert_not_called()

    def test_dsh_adapter_rejects_implicit_download_launcher(self):
        result = bench.run_dsh('.', ['npx','@deepseek-ai/dsh'], 'missing.yml','unused',30)
        self.assertEqual(result['error_code'],'use_existing_dsh_cli_binary')


if __name__ == '__main__': unittest.main()
