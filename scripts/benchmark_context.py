"""Rebuildable synthetic CPU benchmark. No provider, database or file access.

python -B scripts/benchmark_context.py --label baseline --repeat 3
Capture stdout to work/reliability-performance-20261024/transport-*.json.
"""
import argparse
import copy
import json
import hashlib
import importlib.util
from pathlib import Path
import statistics
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
from context_checkpoint import build_checkpoint
from test_harness_checkpoint import trace_for, text_of
import request_budget


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--label', default='candidate')
    parser.add_argument('--repeat', type=int, default=3)
    parser.add_argument('--source-root', type=Path, default=ROOT,
                        help='Frozen backup source for baseline; current repository for candidate.')
    args = parser.parse_args()
    def module(name):
        path = args.source_root / (name + '.py')
        spec = importlib.util.spec_from_file_location('benchmark_' + name, path)
        value = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(value)
        return value
    budget_module, checkpoint_module = module('request_budget'), module('context_checkpoint')
    rows = []
    for protocol in ('chat_completions', 'anthropic', 'responses'):
        for count in (100, 500, 1000):
            trace = trace_for(protocol, text='synthetic result ' * 64, count=count, include_notes=False)
            original = copy.deepcopy(trace)
            timing = {'pack_ms': [], 'measure_ms': [], 'checkpoint_ms': [], 'synthetic_index_scan_ms': []}
            for _ in range(args.repeat):
                start = time.perf_counter()
                payload = {('input' if protocol == 'responses' else 'messages'): copy.deepcopy(trace)}
                timing['pack_ms'].append((time.perf_counter() - start) * 1000)
                start = time.perf_counter()
                measured = budget_module.measure(payload)
                if args.label == 'baseline': budget_module.breakdown(payload, protocol)
                else: budget_module.breakdown(payload, protocol, measured=measured)
                timing['measure_ms'].append((time.perf_counter() - start) * 1000)
                start = time.perf_counter()
                checkpoint = checkpoint_module.build_checkpoint([], trace, protocol)
                timing['checkpoint_ms'].append((time.perf_counter() - start) * 1000)
                material = json.loads(text_of(checkpoint[0]))
                start = time.perf_counter()
                index = '\n'.join('c' + str(i) + ' read_file' for i in range(count))
                located = index.find('c' + str(count - 1) + ' ')
                timing['synthetic_index_scan_ms'].append((time.perf_counter() - start) * 1000)
            assert trace == original and located >= 0
            after = budget_module.measure({('input' if protocol == 'responses' else 'messages'): checkpoint})
            rows.append({'protocol': protocol, 'tools': count,
                         'request_chars_before': measured['request_chars'], 'request_chars_after': after['request_chars'],
                         'index_count': len(material.get('receipt_indexes', [])),
                         'index_readback_chars': len(index), 'archive_unchanged': True,
                         **{name: round(statistics.median(values), 3) for name, values in timing.items()}})
    hashes = {name: hashlib.sha256((args.source_root / name).read_bytes()).hexdigest()
              for name in ('request_budget.py', 'context_checkpoint.py')}
    print(json.dumps({'label': args.label, 'repeat': args.repeat, 'kind': 'synthetic_cpu_only',
                     'source_root': str(args.source_root), 'sha256': hashes, 'rows': rows}, indent=2))


if __name__ == '__main__': main()
