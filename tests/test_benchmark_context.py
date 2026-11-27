"""Run the offline context benchmark against current and legacy source layouts."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
MODULES = ('request_budget', 'context_checkpoint')


class ContextBenchmarkTests(unittest.TestCase):
    def run_benchmark(self, source_root, cwd):
        # A fresh interpreter and unrelated working directory must not need development shims or PYTHONPATH.
        env = dict(os.environ)
        env.pop('PYTHONPATH', None)
        result = subprocess.run(
            [sys.executable, '-I', '-B', str(ROOT / 'scripts' / 'benchmark_context.py'),
             '--repeat', '1', '--source-root', str(source_root)],
            cwd=cwd, env=env, capture_output=True, text=True, encoding='utf-8', timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(len(report['rows']), 9)
        self.assertEqual({row['protocol'] for row in report['rows']},
                         {'chat_completions', 'anthropic', 'responses'})
        self.assertTrue(all(row['archive_unchanged'] for row in report['rows']))
        return report

    def test_current_source_layout(self):
        with tempfile.TemporaryDirectory(prefix='context-benchmark-') as temp:
            report = self.run_benchmark(ROOT, temp)
        for name in MODULES:
            source = ROOT / 'src' / 'agent' / (name + '.py')
            self.assertEqual(report['sha256'][name + '.py'], hashlib.sha256(source.read_bytes()).hexdigest())

    def test_legacy_source_root_loads_and_hashes_selected_files(self):
        with tempfile.TemporaryDirectory(prefix='context-benchmark-') as temp:
            legacy = Path(temp) / 'legacy'
            legacy.mkdir()
            expected = {}
            for name in MODULES:
                data = (ROOT / 'src' / 'agent' / (name + '.py')).read_bytes()
                data += b'\n# synthetic legacy snapshot; distinct from the installed source\n'
                if name == 'request_budget':
                    # Observable evidence that execution uses this source-root, not just its reported hash.
                    data += b'\n_measure_original = measure\ndef measure(*args, **kwargs):\n    value = _measure_original(*args, **kwargs)\n    value["request_chars"] += 10000000\n    return value\n'
                (legacy / (name + '.py')).write_bytes(data)
                expected[name + '.py'] = hashlib.sha256(data).hexdigest()
            report = self.run_benchmark(legacy, temp)
            self.assertEqual(report['sha256'], expected)
            self.assertTrue(all(row['request_chars_before'] >= 10000000 for row in report['rows']))
            self.assertTrue(all(row['request_chars_after'] >= 10000000 for row in report['rows']))


if __name__ == '__main__':
    unittest.main()
