"""R00: only the specified guard failures count as successful ablations."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import harness_eval


class HarnessEvalTests(unittest.TestCase):
    def test_scenarios_pass_and_ablation_is_detected(self):
        for name in harness_eval.SCENARIOS:
            with self.subTest(scenario=name):
                normal = harness_eval.run_scenario(name)
                self.assertTrue(normal['passed'], normal)
                self.assertTrue(normal['ok'], normal)
                self.assertEqual(normal['verdict'], 'pass')
                ablated = harness_eval.run_scenario(name, ablate=True)
                self.assertFalse(ablated['passed'], ablated)
                self.assertTrue(ablated['ok'], ablated)
                self.assertEqual(ablated['verdict'], 'expected_failure')
                self.assertEqual(ablated['failed_checks'], ablated['expected_failed_checks'])
        self.assertEqual(set(harness_eval.SCENARIOS), set(harness_eval.SCENARIO_CONTRACTS))

    def test_ablation_only_crash_fails_record_cli_and_json_report(self):
        original = harness_eval.SCENARIOS['prompt_version_guidance']

        def crashing(harness, stack, ablate):
            if ablate:
                raise RuntimeError('unrelated fixture crash')
            return original(harness, stack, False)

        with patch.dict(harness_eval.SCENARIOS, {'prompt_version_guidance': crashing}), \
                tempfile.TemporaryDirectory() as temp:
            self.assertTrue(harness_eval.run_scenario('prompt_version_guidance')['ok'])
            report = Path(temp) / 'report.json'
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = harness_eval.main(['--ablate', '-s', 'prompt_version_guidance', '--json', str(report)])
            result = json.loads(report.read_text(encoding='utf-8'))
        self.assertEqual(code, 1)
        self.assertFalse(result['ok'])
        self.assertFalse(result['results'][0]['ok'])
        self.assertEqual(result['results'][0]['failure_stage'], 'no_crash')
        self.assertEqual(result['results'][0]['verdict'], 'unexpected_failure')
        self.assertIn('FAILED:', output.getvalue())

    def test_extra_missing_nonboolean_or_untriggered_failures_rejected(self):
        original = harness_eval.SCENARIOS['context_metrics']

        for fault in ('extra_failure', 'missing_check', 'non_boolean', 'untriggered', 'unexpected_tool_error'):
            with self.subTest(fault=fault):
                def defective(harness, stack, ablate):
                    checks, details = original(harness, stack, ablate and fault != 'untriggered')
                    if fault == 'extra_failure':
                        checks['finished'] = False
                    elif fault == 'missing_check':
                        checks.pop('events_emitted')
                    elif fault == 'non_boolean':
                        checks['events_emitted'] = 1
                    elif fault == 'unexpected_tool_error':
                        from native_tools import ToolError
                        harness.error = ToolError('io', 'unrelated fixture error')
                    return checks, details
                with patch.dict(harness_eval.SCENARIOS, {'context_metrics': defective}):
                    result = harness_eval.run_scenario('context_metrics', ablate=True)
                self.assertFalse(result['ok'], result)
                self.assertEqual(result['verdict'], 'unexpected_failure')

    def test_expected_checks_without_executing_scenario_are_rejected(self):
        contract = harness_eval.SCENARIO_CONTRACTS['context_metrics']

        def skipped(harness, stack, ablate):
            return {key: key not in contract['ablation_failures'] for key in contract['checks']}, {}

        with patch.dict(harness_eval.SCENARIOS, {'context_metrics': skipped}):
            result = harness_eval.run_scenario('context_metrics', ablate=True)
        self.assertEqual(result['failed_checks'], result['expected_failed_checks'])
        self.assertEqual(result['model_steps'], 0)
        self.assertEqual(result['tool_executions'], 0)
        self.assertFalse(result['ok'])
        self.assertEqual(result['verdict_errors'], ['execution_mismatch'])

    def test_cli_accepts_valid_normal_and_specific_ablation(self):
        for ablate in (False, True):
            with self.subTest(ablate=ablate), tempfile.TemporaryDirectory() as temp:
                report = Path(temp) / 'report.json'
                args = ['-s', 'prompt_version_guidance', '--json', str(report)]
                if ablate:
                    args.append('--ablate')
                with contextlib.redirect_stdout(io.StringIO()):
                    code = harness_eval.main(args)
                result = json.loads(report.read_text(encoding='utf-8'))
                self.assertEqual(code, 0)
                self.assertTrue(result['ok'])
                self.assertTrue(result['results'][0]['ok'])
                self.assertEqual(result['results'][0]['verdict'], 'expected_failure' if ablate else 'pass')


if __name__ == '__main__':
    unittest.main()
