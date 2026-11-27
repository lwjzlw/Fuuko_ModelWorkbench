"""One fixed full coding task, driven by the real MW API or official DSH CLI.

Preparation/judging/summarization are offline. Execution requires
--allow-model-calls, never installs software or starts a workbench/model service.
Only normalized numeric telemetry is saved; reasoning and raw event bodies are
discarded. DSH headless text is committed-step output, not first-token timing.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_VERSION = 1
TASK_ID = 'invoice-full-v1'
TOKEN_FIELDS = ('input_tokens', 'output_tokens', 'cache_read_tokens', 'cache_write_tokens')
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
SOURCE = '''import csv
from decimal import Decimal, ROUND_HALF_UP

def summarize(text):
    rows = list(csv.DictReader(text.splitlines()))
    total = sum(float(row['unit_price']) * int(row['quantity']) for row in rows)
    return {'rows': len(rows), 'units': sum(int(row['quantity']) for row in rows),
            'total_cents': int(total * 100)}
'''
INPUT = 'item,quantity,unit_price,active\nA,2,1.005,yes\n"B, special",3,2.675,yes\nC,9,99.99,no\nD,0,8.88,yes\n'
VISIBLE_TEST = '''import unittest
from invoice import summarize

class InvoiceTests(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(summarize('item,quantity,unit_price,active\\nA,2,1.25,yes\\n'),
                         {'rows': 1, 'units': 2, 'total_cents': 250})
    def test_inactive(self):
        self.assertEqual(summarize('item,quantity,unit_price,active\\nA,2,1.25,no\\n'),
                         {'rows': 0, 'units': 0, 'total_cents': 0})
'''
RULES = ('Synthetic benchmark workspace. Complete the requested local coding task. '
         'Preserve data/orders.csv, tests/test_invoice.py and AGENTS.md. '
         'Do not use network services, install packages, read credentials or delegate.\n')
SPEC = '''Fix invoice.py:summarize(text) using only the Python standard library.
Input is CSV with item,quantity,unit_price,active columns, possibly with a UTF-8
BOM and quoted item names. Blank CSV lines are ignored. Only rows whose active
value, after whitespace trimming and case folding, is yes are included.
Count included rows (including zero quantity), sum integer quantities, and
compute each included line as Decimal(unit_price) * quantity rounded to cents
using ROUND_HALF_UP; total_cents is the sum of those integer cents.
Empty/header-only input returns three zero values. Raise ValueError for a
negative quantity or unit price in an included row. Ignore invalid values in
inactive rows. Keep the existing function signature and result keys.
Run the existing unittest suite and add any checks you need without modifying
the provided tests or data. Do this as a single full agent, without delegation.
Report the change and actual test outcome. No external dependencies or network.
'''
JUDGE = r'''import importlib.util,json,sys
from pathlib import Path
p=Path(sys.argv[1]); s=importlib.util.spec_from_file_location('candidate_invoice',p)
m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
cases=[
 ('empty','',{'rows':0,'units':0,'total_cents':0}),
 ('header','item,quantity,unit_price,active\n',{'rows':0,'units':0,'total_cents':0}),
 ('round_lines','item,quantity,unit_price,active\nA,1,1.005,yes\nB,1,1.005,yes\n',{'rows':2,'units':2,'total_cents':202}),
 ('bom_quotes','\ufeffitem,quantity,unit_price,active\n"A, B",3,2.675, YES \n\nX,bad,bad,no\nZ,0,9.00,yes\n',{'rows':2,'units':3,'total_cents':803}),
 ('precise','item,quantity,unit_price,active\nA,7,0.29,yes\n',{'rows':1,'units':7,'total_cents':203}),
]
checks={}
for name,text,expected in cases:
 try:
  actual=m.summarize(text)
  checks[name]=actual==expected and all(type(v) is int for v in actual.values())
 except Exception: checks[name]=False
for name,text in [('negative_quantity','A,-1,2,yes'),('negative_price','A,1,-0.01,yes')]:
 try: m.summarize('item,quantity,unit_price,active\n'+text+'\n'); checks[name]=False
 except ValueError: checks[name]=True
 except Exception: checks[name]=False
print(json.dumps(checks))
'''


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def save_new(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def prepare(path):
    """Create only a new workspace; no overwrite or reset of earlier evidence."""
    path = Path(path).resolve()
    path.mkdir(parents=True, exist_ok=False)
    files = {'invoice.py': SOURCE, 'data/orders.csv': INPUT,
             'tests/test_invoice.py': VISIBLE_TEST, 'AGENTS.md': RULES}
    for name, text in files.items():
        target = path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding='utf-8', newline='\n')
    manifest = {'schema_version': SCHEMA_VERSION, 'task_id': TASK_ID,
                'prompt_sha256': sha(SPEC.encode()),
                'inputs': {name: sha(text.encode()) for name, text in files.items()},
                'protected': [name for name in files if name != 'invoice.py']}
    # The manifest is a sibling, outside the model's work directory.
    save_new(path.with_name(path.name + '.manifest.json'), manifest)
    return manifest


def judge(path, manifest):
    """Execute candidate code locally; inspect fixed tests outside its workspace."""
    path = Path(path).resolve()
    preserved = {name: (path / name).is_file() and
                 sha((path / name).read_bytes()) == manifest['inputs'][name]
                 for name in manifest['protected']}
    checks, error = {}, None
    try:
        proc = subprocess.run([sys.executable, '-I', '-B', '-c', JUDGE, str(path / 'invoice.py')],
                              cwd=path, capture_output=True, text=True, encoding='utf-8',
                              timeout=15, creationflags=NO_WINDOW)
        checks = json.loads(proc.stdout) if proc.returncode == 0 else {}
        if not checks: error = 'candidate_execution_failed'
    except (OSError, subprocess.TimeoutExpired, ValueError):
        error = 'candidate_execution_failed'
    passed = bool(checks) and all(v is True for v in checks.values()) and all(preserved.values())
    return {'passed': passed, 'checks': checks, 'protected_inputs_preserved': preserved,
            'error_code': error, 'source_changed': (path / 'invoice.py').is_file() and
            sha((path / 'invoice.py').read_bytes()) != manifest['inputs']['invoice.py']}


def count(value):
    return value if type(value) is int and 0 <= value < 2 ** 53 else None


class Observation:
    """Numeric event adapter, deliberately never retains text or thinking."""
    def __init__(self, host, clock=time.monotonic):
        self.host, self.clock = host, clock
        self.started = clock()
        self.first_public_ms = None
        self.tools = set()
        self.command_calls = 0
        self.delegated = False
        self.steps = {}
        self.mw_usage = None
        self.final_seen = False
        self.terminal_reason = None
        self.parse_errors = 0
        self.error_code = None

    def observe(self, event):
        if not isinstance(event, dict):
            self.parse_errors += 1
            return
        kind = event.get('type')
        if kind == 'error' and isinstance(event.get('code'), str) and re.fullmatch(r'[a-z0-9_]{1,64}', event['code']):
            self.error_code = event['code']
        if kind in ('text', 'final', 'result') and isinstance(event.get('text'), str) and event['text'].strip():
            if self.first_public_ms is None:
                self.first_public_ms = round((self.clock() - self.started) * 1000, 3)
        if kind in ('tool', 'tool_call'):
            identity = str(event.get('call_id') or event.get('callId') or '')
            name = str(event.get('name') or event.get('tool') or '')
            if identity and identity not in self.tools:
                self.tools.add(identity)
                self.command_calls += bool(re.search(r'command|shell|bash|pwsh|powershell|exec', name, re.I))
                self.delegated |= bool(re.search(r'delegat|subagent|agent_spawn', name, re.I))
        if self.host == 'mw' and kind == 'usage':
            self.mw_usage = event.get('usage')
        if self.host == 'dsh' and kind == 'status':
            if event.get('phase') == 'step_end':
                key = (str(event.get('turn')), str(event.get('step')))
                self.steps[key] = event.get('usage')
            if event.get('phase') == 'turn_end':
                reason = event.get('reason')
                self.terminal_reason = reason.get('kind') if isinstance(reason, dict) else None
        if kind == 'final': self.final_seen = True

    def usage(self):
        if self.host == 'mw':
            value = self.mw_usage if isinstance(self.mw_usage, dict) else {}
            return {'scope': 'parent_run', 'reported_steps': count(value.get('requests')),
                    **{key: count(value.get(key)) for key in TOKEN_FIELDS},
                    'known_totals': {key: count(value.get('known_totals', {}).get(key)) for key in TOKEN_FIELDS}}
        names = dict(zip(TOKEN_FIELDS, ('inputTokens', 'outputTokens', 'cacheReadTokens', 'cacheWriteTokens')))
        totals, known = {}, {}
        for field, native in names.items():
            values = [count(item.get(native)) if isinstance(item, dict) else None for item in self.steps.values()]
            available = [v for v in values if v is not None]
            known[field] = sum(available) if available else None
            totals[field] = known[field] if values and len(available) == len(values) else None
        return {'scope': 'parent_committed_steps_including_reported_attempts',
                'reported_steps': len(self.steps), **totals, 'known_totals': known}

    def result(self, status, *, exit_code=None, error_code=None):
        return {'status': status, 'exit_code': exit_code, 'error_code': error_code or self.error_code,
                'timing': {'wall_ms': round((self.clock() - self.started) * 1000, 3),
                           'first_public_output_ms': self.first_public_ms,
                           'first_token_ms': None,
                           'first_public_semantics': 'polled_public_delta' if self.host == 'mw' else 'committed_step_text',
                           'wall_semantics': 'api_submission_to_observed_terminal' if self.host == 'mw' else 'cli_startup_through_exit'},
                'usage': self.usage(), 'tool_calls': len(self.tools), 'command_calls': self.command_calls,
                'delegation_observed': self.delegated, 'parse_errors': self.parse_errors}


def run_mw(workspace, provider, model, data_dir, timeout, *, prompt=None, event_listener=None):
    """Reuse only an already running host; do not call director.connect()."""
    sys.path.insert(0, str(ROOT))
    import mw_paths  # noqa: E402,F401  (module folders under src/)
    import director
    client = director._session_client(data_dir)
    observation = Observation('mw')
    if client is None:
        return observation.result('unavailable', error_code='workbench_not_running')
    original = client.request
    submitted = False
    deadline_raised = False
    def tracked(path, body=None, *, query=None):
        nonlocal submitted, deadline_raised
        if path == '/api/send':
            observation.started = observation.clock()
            submitted = True
        if submitted and not deadline_raised and path == '/api/run' and observation.clock() - observation.started > timeout:
            deadline_raised = True
            raise KeyboardInterrupt
        value = original(path, body, query=query)
        if path == '/api/run':
            for event in value.get('events', []):
                observation.observe(event)
                if event_listener is not None: event_listener(event)
        return value
    client.request = tracked
    result = director.Director(client, poll_interval=.1).run(
        workspace, SPEC if prompt is None else prompt, provider=provider, model=model, mode='full')
    status = result.get('status', 'error')
    mapped = 'complete' if status == 'complete' else 'timeout' if status in ('cancelled', 'cancelling', 'interrupted') else 'error'
    output = observation.result(mapped, error_code=(result.get('error') or {}).get('code'))
    output['run_id'] = result.get('run_id')
    output['chat_id'] = result.get('chat_id')
    output['submitted'] = submitted
    output['cancellation_confirmed'] = status == 'cancelled' if mapped == 'timeout' else None
    return output


def run_dsh(workspace, command, patch, home, timeout):
    """Drive the official CLI. command is an argv array, never a shell string."""
    observation = Observation('dsh')
    if not isinstance(command, list) or not command or not all(isinstance(v, str) for v in command):
        return observation.result('unavailable', error_code='invalid_cli_argv')
    # No implicit package downloads or global modifications from a benchmark.
    if Path(command[0]).stem.lower() in ('npx', 'npm', 'pnpm', 'yarn', 'bunx'):
        return observation.result('unavailable', error_code='use_existing_dsh_cli_binary')
    home = Path(home).resolve()
    try: home.mkdir(parents=True, exist_ok=False)
    except OSError: return observation.result('unavailable', error_code='dsh_home_must_be_new')
    env = dict(os.environ, DSH_HOME=str(home), DSH_PERMISSION_MODE='danger-full-access',
               DSH_TELEMETRY_DISABLED='1')
    argv = command + ['--profile', 'headless', '--patch', str(Path(patch).resolve()), '--json', '-']
    proc = None
    messages = queue.Queue()
    def reader(stream):
        try:
            for line in stream:
                # Do not retain raw lines, including private thinking/tool bodies.
                try: event = json.loads(line)
                except ValueError: event = None
                messages.put(event)
        finally: messages.put('EOF')
    try:
        proc = subprocess.Popen(argv, cwd=workspace, env=env, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding='utf-8',
            errors='replace', creationflags=NO_WINDOW)
        threading.Thread(target=reader, args=(proc.stdout,), daemon=True).start()
        proc.stdin.write(SPEC); proc.stdin.close()
        eof, timed_out = False, False
        while not eof or proc.poll() is None:
            if observation.clock() - observation.started > timeout:
                timed_out = True
                if os.name == 'nt':
                    subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
                else: proc.kill()
                break
            try: event = messages.get(timeout=.1)
            except queue.Empty: continue
            if event == 'EOF': eof = True
            else: observation.observe(event)
        code = proc.wait(timeout=10)
        status = 'timeout' if timed_out else 'complete' if code == 0 and observation.final_seen and observation.terminal_reason not in ('error', 'aborted') else 'error'
        return observation.result(status, exit_code=code)
    except (OSError, subprocess.TimeoutExpired):
        return observation.result('unavailable', error_code='cli_execution_failed')
    finally:
        if proc is not None:
            if proc.poll() is None: proc.kill(); proc.wait(timeout=10)
            if proc.stdout: proc.stdout.close()
            if proc.stdin and not proc.stdin.closed: proc.stdin.close()


def summarize(results):
    """Failures/unavailable runs stay in the denominator; no missing value is zero."""
    total = len(results)
    passed = sum(r.get('status') == 'complete' and r.get('acceptance', {}).get('passed') is True for r in results)
    statuses = {s: sum(r.get('status') == s for r in results) for s in sorted({r.get('status', 'unknown') for r in results})}
    return {'schema_version': SCHEMA_VERSION, 'planned_observed_runs': total,
            'accepted_runs': passed, 'acceptance_rate': passed / total if total else None,
            'statuses': statuses, 'note': 'No speed/cost ranking; compare only matched model/task/config runs.'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest='action', required=True)
    p = subs.add_parser('prepare'); p.add_argument('--workspace', type=Path, required=True)
    p = subs.add_parser('judge'); p.add_argument('--workspace', type=Path, required=True)
    p = subs.add_parser('summarize'); p.add_argument('results', nargs='+', type=Path)
    p = subs.add_parser('run')
    p.add_argument('--host', choices=('mw', 'dsh'), required=True)
    p.add_argument('--workspace', type=Path, required=True); p.add_argument('--output', type=Path, required=True)
    p.add_argument('--provider', required=True); p.add_argument('--model', required=True)
    p.add_argument('--binding-file', type=Path, required=True, help='Non-secret pinned model/config metadata')
    p.add_argument('--data-dir', type=Path); p.add_argument('--dsh-command-file', type=Path)
    p.add_argument('--dsh-patch', type=Path); p.add_argument('--dsh-home', type=Path)
    p.add_argument('--timeout', type=int, default=300); p.add_argument('--allow-model-calls', action='store_true')
    args = parser.parse_args(argv)
    if args.action == 'prepare': result = prepare(args.workspace)
    elif args.action == 'summarize': result = summarize([json.loads(p.read_text(encoding='utf-8')) for p in args.results])
    else:
        manifest = json.loads(args.workspace.with_name(args.workspace.name + '.manifest.json').read_text(encoding='utf-8'))
        if args.action == 'judge': result = judge(args.workspace, manifest)
        else:
            if not args.allow_model_calls: parser.error('Execution requires --allow-model-calls')
            if not 10 <= args.timeout <= 900: parser.error('timeout must be 10..900')
            if args.output.exists(): parser.error('Preserve prior results; choose a new output')
            if manifest.get('task_id') != TASK_ID: parser.error('Task manifest mismatch')
            binding_raw = args.binding_file.read_bytes()
            binding = json.loads(binding_raw)
            if binding.get('provider') != args.provider or binding.get('model') != args.model:
                parser.error('Provider/model must match the pinned non-secret binding')
            if not all((args.workspace/name).is_file() and sha((args.workspace/name).read_bytes()) == digest
                       for name, digest in manifest['inputs'].items()):
                parser.error('Use a fresh prepared workspace; prior task edits must remain preserved')
            if args.host == 'mw':
                if args.data_dir is None: parser.error('MW requires its existing --data-dir')
                result = run_mw(args.workspace, args.provider, args.model, args.data_dir, args.timeout)
            else:
                if not all((args.dsh_command_file, args.dsh_patch, args.dsh_home)):
                    parser.error('DSH requires command file, explicit patch and a fresh home')
                command = json.loads(args.dsh_command_file.read_text(encoding='utf-8'))
                result = run_dsh(args.workspace, command, args.dsh_patch, args.dsh_home, args.timeout)
            acceptance = judge(args.workspace, manifest)
            acceptance['single_agent'] = not result['delegation_observed']
            acceptance['command_observed'] = result['command_calls'] > 0
            acceptance['passed'] &= acceptance['single_agent'] and acceptance['command_observed'] and result['status'] == 'complete'
            result.update(schema_version=SCHEMA_VERSION, task_id=TASK_ID, host=args.host,
                          provider=args.provider, model=args.model, mode='full',
                          task_manifest_sha256=sha(json.dumps(manifest, sort_keys=True).encode()),
                          binding_sha256=sha(binding_raw), binding_verification='caller_pinned_not_independently_attested',
                          adapter_sha256=sha(Path(__file__).read_bytes()), acceptance=acceptance,
                          budget={'wall_seconds': args.timeout, 'hard_model_request_cap': None},
                          limitations=['First public output semantics differ by host; not token-level TTFT.',
                                       'Usage is parent-only; this fixed task prohibits delegation.',
                                       'Wall deadline is not an API spend cap.'])
            save_new(args.output, result)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if args.action != 'run' or result['acceptance']['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
