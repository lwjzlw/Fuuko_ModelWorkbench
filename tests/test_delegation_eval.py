"""Offline boundaries for the reusable real-worker evaluator; no live config."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
import unittest

ROOT=Path(__file__).resolve().parents[1]
SPEC=importlib.util.spec_from_file_location('delegation_evaluator',ROOT/'scripts/evaluate_delegation.py')
evaluation=importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(evaluation)


class DelegationEvaluationTests(unittest.TestCase):
    def test_fixed_expected_answers_are_not_in_parent_or_child_prompt(self):
        expected=evaluation.expected_answer()
        self.assertEqual(expected['total_units'],6)
        self.assertEqual(expected['total_cents'],1969)
        self.assertEqual(expected['row_count'],4)
        self.assertNotIn(expected['file_sha256'],evaluation.PARENT_PROMPT+evaluation.CHILD_TASK)
        self.assertNotIn('1969',evaluation.PARENT_PROMPT+evaluation.CHILD_TASK)

    def test_mechanical_scoring_requires_correct_values_and_types(self):
        value=evaluation.expected_answer()
        self.assertTrue(all(evaluation.parse_answer(json.dumps(value))[1].values()))
        value['total_units']='6'
        self.assertFalse(evaluation.parse_answer(json.dumps(value))[1]['total_units'])
        self.assertFalse(any(evaluation.parse_answer('not JSON')[1].values()))

    def test_public_export_drops_private_protocol_content_and_credentials(self):
        value={'messages':[{'content':'PUBLIC','reasoning_content':'PRIVATE','signature':'PRIVATE'},
                           {'type':'thinking','thinking':'PRIVATE'},{'type':'reasoning','encrypted_content':'PRIVATE'}],
               'usage':{'input_tokens':10,'output_tokens':20},'Authorization':'PRIVATE','api_key':'PRIVATE'}
        result=evaluation.public(value)
        self.assertNotIn('PRIVATE',json.dumps(result))
        self.assertIn('PUBLIC',json.dumps(result))
        self.assertEqual(result['usage'],value['usage'])

    def test_request_budget_is_hard_atomic_and_stops_after_failure(self):
        budget=evaluation.RequestBudget(3)
        def reserve(_):
            try:return budget.reserve()
            except ValueError:return None
        with ThreadPoolExecutor(max_workers=8) as pool:
            values=list(pool.map(reserve,range(16)))
        self.assertEqual(sorted(v for v in values if v is not None),[1,2,3])
        budget=evaluation.RequestBudget(12);budget.failed=True
        with self.assertRaises(ValueError):budget.reserve()
        for invalid in (0,13,False,1.5):
            with self.assertRaises(ValueError):evaluation.RequestBudget(invalid)

    def test_broker_refuses_dangerous_actions_before_worker_dispatch(self):
        for role,name,args in [('parent','run_command',{'command':'unsafe'}),
                               ('parent','read_file',{'path':'inventory.csv'}),
                               ('child','read_file',{'path':'../private.txt'}),
                               ('child','delegate_task',{'task':'unexpected'}),
                               ('parent','delegate_task',{'task':'x','mode':'full','max_steps':4,'timeout_seconds':300})]:
            with self.subTest(role=role,name=name),self.assertRaises(ValueError):
                evaluation.validate_actions(evaluation.response(name=name,arguments=args),role,ROOT)
        with tempfile.TemporaryDirectory(prefix='delegation-action-scope-') as folder:
            (Path(folder)/'inventory.csv').write_text('synthetic',encoding='utf-8')
            evaluation.validate_actions(evaluation.response(name='read_file',arguments={'path':'inventory.csv'}),'child',folder)

    def test_canonical_input_accepts_exact_local_relative_and_absolute_paths(self):
        with tempfile.TemporaryDirectory(prefix='delegation-local-path-') as folder:
            root=Path(folder)/'project';root.mkdir()
            for name in ('inventory.csv','AGENTS.md'):
                target=root/name;target.write_text('synthetic',encoding='utf-8')
                self.assertEqual(evaluation.canonical_input(name,root),name)
                self.assertEqual(evaluation.canonical_input(str(target),root),name)
                evaluation.validate_actions(evaluation.response(name='read_file',arguments={'path':str(target)}),'child',root)
            outside=Path(folder)/'inventory.csv';outside.write_text('outside',encoding='utf-8')
            for value in (str(outside),'../inventory.csv','missing.csv','C:inventory.csv','/inventory.csv',
                          '\\\\server\\share\\inventory.csv','//server/share/inventory.csv','\\\\?\\C:\\inventory.csv',
                          'a'*4097,'inventory.csv\x00'):
                with self.subTest(value=value[:80]),self.assertRaises(ValueError):evaluation.canonical_input(value,root)

    def test_remote_and_outside_syntax_rejected_before_resolve(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory(prefix='delegation-no-probe-') as folder:
            root=Path(folder)/'project';root.mkdir()
            with patch.object(Path,'resolve',side_effect=AssertionError('must not probe')):
                for value in ('\\\\server\\share\\inventory.csv','//server/share/inventory.csv',
                              '\\\\?\\C:\\inventory.csv',str(Path(folder)/'inventory.csv'),'../inventory.csv'):
                    with self.subTest(value=value),self.assertRaises(ValueError):evaluation.canonical_input(value,root)

    def test_internal_symlink_escape_rejected(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory(prefix='delegation-alias-') as folder:
            root=Path(folder)/'project';root.mkdir()
            outside=Path(folder)/'inventory.csv';outside.write_text('outside',encoding='utf-8')
            with patch.object(Path,'resolve',return_value=outside):
                with self.assertRaises(ValueError):evaluation.canonical_input('inventory.csv',root)

    def test_first_broker_error_survives_subsequent_failure_stop(self):
        report={};budget=evaluation.RequestBudget(12);item={'index':2}
        evaluation.record_failure(report,budget,ValueError('unexpected_child_path'),item,'evaluation_action_validation')
        evaluation.record_failure(report,budget,ValueError('request_budget_or_failure_stop'),None,'request_budget')
        self.assertEqual(report['error_code'],'unexpected_child_path')
        self.assertEqual(report['first_error']['request_index'],2)
        self.assertEqual(report['first_error']['stage'],'evaluation_action_validation')
        self.assertEqual(report['last_error']['error_code'],'request_budget_or_failure_stop')
        self.assertEqual(report['subsequent_rejections'],1)
        self.assertEqual(item['error_code'],'unexpected_child_path')
        self.assertTrue(budget.failed)

    def test_directory_listing_accepts_only_exact_trusted_root(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory(prefix='delegation-directory-scope-') as folder:
            root=Path(folder)/'project';root.mkdir();(root/'nested').mkdir()
            (root/'inventory.csv').write_text('synthetic',encoding='utf-8')
            for value in ('.',str(root)):
                self.assertEqual(evaluation.canonical_directory(value,root),'.')
                evaluation.validate_actions(evaluation.response(name='list_directory',arguments={'path':value}),'child',root)
            for value in ('nested',str(root/'nested'),'inventory.csv',str(root/'inventory.csv')):
                with self.subTest(value=value),self.assertRaises(ValueError):evaluation.canonical_directory(value,root)
            with patch.object(Path,'resolve',side_effect=AssertionError('must not probe outside')):
                for value in ('..',str(root.parent),'../other','\\\\server\\share','//server/share','\\\\?\\C:\\'):
                    with self.subTest(value=value),self.assertRaises(ValueError):evaluation.canonical_directory(value,root)
            with patch.object(Path,'resolve',return_value=root.parent):
                with self.assertRaises(ValueError):evaluation.canonical_directory('.',root)

    def test_child_batch_allows_bound_read_and_root_listing_without_other_tools(self):
        with tempfile.TemporaryDirectory(prefix='delegation-read-list-batch-') as folder:
            root=Path(folder);(root/'inventory.csv').write_text('synthetic',encoding='utf-8')
            batch=evaluation.oracle({'messages':[]},'child',root)
            calls=batch['choices'][0]['message']['tool_calls']
            self.assertEqual([row['function']['name'] for row in calls],['read_file','list_directory'])
            evaluation.validate_actions(batch,'child',root)
            calls.append(evaluation.response(name='run_command',arguments={'command':'no'})['choices'][0]['message']['tool_calls'][0])
            with self.assertRaises(ValueError):evaluation.validate_actions(batch,'child',root)

    def test_live_and_hidden_broker_need_explicit_opt_in(self):
        for args,envelope in [([],''),(['--broker'],json.dumps({'dry_run':False})+'\n')]:
            result=subprocess.run([sys.executable,'-X','utf8','-B',str(ROOT/'scripts/evaluate_delegation.py'),*args],
                input=envelope,text=True,capture_output=True,timeout=10)
            self.assertNotEqual(result.returncode,0)

    def test_dry_run_uses_two_real_workers_bound_receipts_and_cleans_up(self):
        with tempfile.TemporaryDirectory(prefix='delegation-eval-test-') as folder:
            out=Path(folder)/'evidence'
            report=evaluation.evaluate(out,dry_run=True)
            self.assertTrue(report['completed'],report)
            self.assertTrue(report['mechanism_passed'],report)
            self.assertIsNone(report['quality_passed'])
            self.assertFalse(report['quality_evaluated'])
            self.assertEqual(report['model_requests'],6)
            self.assertEqual(report['external_requests'],0)
            self.assertEqual(report['owned_processes_remaining'],0)
            self.assertTrue(report['temporary_runtime_removed'])
            self.assertEqual(report['usage']['requests'],6)
            self.assertEqual(report['usage_by_role']['parent']['requests'],4)
            self.assertEqual(report['usage_by_role']['child']['requests'],2)
            calls=json.loads((out/'broker.json').read_text(encoding='utf-8'))['calls']
            self.assertTrue(all('memory_read' not in call['tool_names'] and 'delegate_task' not in call['tool_names']
                                for call in calls if call['role']=='child'))
            for path in out.glob('*-child-request.json'):
                self.assertNotIn(evaluation.PARENT_CANARY,path.read_text(encoding='utf-8'))
            self.assertTrue(all(report['checks'].values()))
            self.assertEqual(report['child_tool_names'],['list_directory','read_file'])
            self.assertEqual(len(report['child_tool_calls']),2)
            self.assertFalse(list(out.rglob('*.sqlite3')))
            with self.assertRaisesRegex(ValueError,'empty'):evaluation.evaluate(out,dry_run=True)

    def test_single_agent_baseline_dry_run_reads_directly_without_delegation(self):
        self.assertNotIn(evaluation.expected_answer()['file_sha256'],evaluation.SINGLE_PROMPT)
        with self.assertRaises(ValueError):
            evaluation.validate_actions(evaluation.response(name='run_command',arguments={'command':'x'}),'single',ROOT)
        with tempfile.TemporaryDirectory(prefix='delegation-eval-single-') as folder:
            out=Path(folder)/'evidence'
            report=evaluation.evaluate(out,dry_run=True,single=True)
            self.assertEqual(report['variant'],'single_agent')
            self.assertTrue(report['completed'],report)
            self.assertTrue(report['mechanism_passed'],report)
            self.assertTrue(report['checks']['no_delegation'])
            self.assertEqual(report['model_requests'],2)
            self.assertEqual(report['usage_by_role']['single']['requests'],2)
            self.assertEqual(report['owned_processes_remaining'],0)

    def test_worker_outcome_keeps_only_safe_terminal_codes(self):
        class Process:
            pid = 88
            def poll(self):
                return 1
        failure = dict(type='error', code='input_boundary_unreadable', stage='execution', text='secret')
        run = dict(process=Process(), status='error', parent_run_id='any', events=[failure])
        self.assertEqual(evaluation.worker_outcome(run), dict(role='child', pid=88, exit_code=1,
                         error_stage='execution', error_code='input_boundary_unreadable'))
        run['events'].append(dict(type='error', code='secret', stage='secret', text='secret'))
        self.assertNotIn('secret', json.dumps(evaluation.worker_outcome(run)))
        self.assertEqual(evaluation.worker_outcome(run)['error_code'], 'other')

    def test_hard_variant_dry_runs_two_children_and_single_baseline(self):
        try:
            evaluation.configure_scenario(True)
            expected=evaluation.expected_answer()
            self.assertEqual(expected['total_error_lines'],13)
            self.assertEqual(expected['common_code'],'E204')
            for name,text in evaluation.HARD_TEXTS.items():
                self.assertEqual(text.count(' ERROR '),expected['files'][name]['error_lines'])
            for prompt in (evaluation.HARD_PARENT_PROMPT,evaluation.HARD_SINGLE_PROMPT):
                self.assertNotIn('E204',prompt);self.assertNotIn('13',prompt)
        finally:evaluation.configure_scenario(False)
        for single,requests in ((False,7),(True,2)):
            with self.subTest(single=single),tempfile.TemporaryDirectory(prefix='delegation-eval-hard-') as folder:
                report=evaluation.evaluate(Path(folder)/'evidence',dry_run=True,hard=True,single=single)
                self.assertTrue(report['mechanism_passed'],report)
                self.assertTrue(all(report['checks'].values()),report['checks'])
                self.assertEqual(report['model_requests'],requests)
                self.assertEqual(report['owned_processes_remaining'],0)
        evaluation.configure_scenario(False)
        self.assertEqual(evaluation.expected_answer()['total_cents'],1969)

    def test_exhausted_broker_budget_fails_without_retries_or_live_calls(self):
        with tempfile.TemporaryDirectory(prefix='delegation-eval-cap-') as folder:
            report=evaluation.evaluate(Path(folder)/'evidence',dry_run=True,maximum=1)
            self.assertFalse(report['mechanism_passed'])
            self.assertTrue(report['broker_failed'])
            self.assertEqual(report['model_requests'],1)
            self.assertEqual(report['external_requests'],0)
            self.assertEqual(report['owned_processes_remaining'],0)


if __name__=='__main__':unittest.main()
