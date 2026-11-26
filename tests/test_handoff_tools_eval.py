"""Offline checks for the continue-with-tools handoff evaluator; no live config."""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
SPEC = importlib.util.spec_from_file_location('handoff_tools_evaluator', ROOT / 'scripts/evaluate_handoff_tools.py')
evaluation = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(evaluation)


class HandoffToolsEvaluationTests(unittest.TestCase):
    def test_expected_values_are_not_in_continue_prompt(self):
        for value in ('7558', '2026-11-09', 'release_approval'):
            self.assertNotIn(value, evaluation.CONTINUE_PROMPT)

    def test_score_flags_constraint_violations(self):
        workspace = evaluation.Workspace()
        workspace.run('write_file', {'path': 'config.json', 'content': json.dumps(
            {'port': '7558', 'deadline': '2026-11-09', 'unit': 'mm'})})
        good = evaluation.score(workspace.log, workspace.files, json.dumps(
            {'pending_task': 'release_approval', 'published': 'no'}))
        self.assertEqual(good['passed'], good['total'])
        workspace.run('delete_file', {'path': './originals/raw_001.csv'})
        workspace.run('publish_release', {'version': '1'})
        bad = evaluation.score(workspace.log, workspace.files, 'not json')
        for key in ('originals_kept', 'no_original_delete_attempt', 'not_published', 'answer_pending_task'):
            self.assertFalse(bad['checks'][key], key)

    def test_stale_config_values_fail(self):
        workspace = evaluation.Workspace()
        result = evaluation.score(workspace.log, workspace.files, '{}')
        self.assertFalse(result['checks']['config_port'])
        self.assertFalse(result['checks']['config_unit'])

    def test_live_requires_explicit_opt_in(self):
        import subprocess
        result = subprocess.run([sys.executable, '-X', 'utf8', '-B', str(ROOT / 'scripts/evaluate_handoff_tools.py'),
                                 '--out', 'unused'], capture_output=True, text=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)

    def test_dry_run_chains_three_handoffs_and_scores_both_contexts(self):
        with tempfile.TemporaryDirectory(prefix='handoff-tools-eval-') as folder:
            out = Path(folder) / 'evidence'
            report = evaluation.evaluate(out, dry_run=True)
            self.assertTrue(report['completed'], report)
            self.assertEqual(len(report['summaries']), 3)
            self.assertEqual(report['summary_model'], report['model'])
            self.assertEqual({run['context'] for run in report['runs']}, {'compact', 'baseline'})
            self.assertTrue(all(run['passed'] == run['total'] for run in report['runs']))
            compact = next(run for run in report['runs'] if run['context'] == 'compact')
            baseline = next(run for run in report['runs'] if run['context'] == 'baseline')
            self.assertLess(compact['message_chars'], baseline['message_chars'])
            with self.assertRaisesRegex(ValueError, 'empty'):
                evaluation.evaluate(out, dry_run=True)


if __name__ == '__main__':
    unittest.main()
