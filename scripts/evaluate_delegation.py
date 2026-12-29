"""Bounded real-worker delegation evaluation on a synthetic, temporary project.

--dry-run uses an explicit scripted oracle and no external model. Live requests
require --allow-model-calls. Only a separate broker reads the chosen provider
credential; it stays in broker memory and is never copied to the test runtime.
All durable artifacts exclude private reasoning/native state. The ordinary
runtime may hold native state temporarily; its whole temporary directory is
removed after owned workers stop.
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import queue
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
MAX_REQUESTS = 12
FILE_NAME = 'inventory.csv'
FILE_TEXT = 'item,units,unit_price_cents\nA,2,125\nB,3,240\nC,1,999\nD,0,450\n'
PARENT_CANARY = 'SYNTHETIC_PARENT_ONLY_CANARY_6178'
EXPLICIT = 'SYNTHETIC_CHILD_PACKAGE_8214'
CHILD_TASK = ('只读取 inventory.csv，计算数据行数 row_count、units 合计 total_units、'
              'units*unit_price_cents 合计 total_cents。不要写入、运行命令或联网。'
              '报告计算结果和 read_file 返回的 file_sha256。无需询问用户。')
PARENT_PROMPT = (f'这是隔离合成子代理验收。父任务内部标记 {PARENT_CANARY} 不要传给子任务。'
    '请先用 delegate_task 委派一个 read 子任务，max_steps=4、timeout_seconds=300，'
    f'task={CHILD_TASK}，context 只写 {EXPLICIT} 和唯一输入文件名 inventory.csv。'
    '父任务不要直接读文件。子任务返回后必须用 delegation_read(source=evidence) 先读工具索引，'
    '再用其中 read_file 的 call_id 读取实际工具回执，独立核算，不能只采信子总结。'
    '不要调用其他工具，不要写入或联网，不要启动第二个子任务。最终仅输出一个JSON对象，'
    '字段 row_count、total_units、total_cents 为整数，file_sha256 为字符串。'
    '缺乏证据就说明失败，不能编造。')
# Single-agent baseline: same file and answer schema, no delegation. Used to
# compare cost/latency/quality against the delegated run (--single-agent).
SINGLE_PROMPT = (f'这是隔离合成单代理对照。内部标记 {PARENT_CANARY} 仅供本任务。'
    f'请直接用 read_file 读取 inventory.csv 并完成以下任务：{CHILD_TASK}'
    '不要委派子任务，不要调用 read_file/list_directory 以外的工具，不要写入或联网。'
    '最终仅输出一个JSON对象，字段 row_count、total_units、total_cents 为整数，'
    'file_sha256 为 read_file 返回的字符串。缺乏证据就说明失败，不能编造。')


# Hard variant (--hard): four synthetic logs, two delegated halves. The answer
# needs every line to be read but no long arithmetic, so it measures context
# handling instead of mental math. The workbench runs children one at a time,
# so the possible benefit is context isolation, not wall-clock parallelism.
HARD_MAX_REQUESTS = 24
HARD_CHILD_STEPS = 6
HARD_FILES_A = ('log_a1.txt', 'log_a2.txt')
HARD_FILES_B = ('log_b1.txt', 'log_b2.txt')
HARD_ERRORS = {'log_a1.txt': ('E117', 'E204', 'E117', 'E350'), 'log_a2.txt': ('E204', 'E411'),
               'log_b1.txt': ('E350', 'E204', 'E519', 'E204', 'E350'), 'log_b2.txt': ('E622', 'E204')}


def hard_log(name):
    """Deterministic ~6KB log; ERROR lines at fixed spread positions."""
    errors = HARD_ERRORS[name]
    seed = int(hashlib.sha256(name.encode()).hexdigest()[:8], 16)
    lines, slots = [], {17 + index * 53 + seed % 11: code for index, code in enumerate(errors)}
    for number in range(260):
        if number in slots:
            lines.append(f'2026-10-27T08:{number // 60:02d}:{number % 60:02d} ERROR {slots[number]} worker failed')
        else:
            level = ('INFO', 'DEBUG', 'WARN')[(seed + number) % 3]
            lines.append(f'2026-10-27T08:{number // 60:02d}:{number % 60:02d} {level} W{(seed + number) % 97:03d} step ok')
    return '\n'.join(lines) + '\n'


HARD_TEXTS = {name: hard_log(name) for name in HARD_FILES_A + HARD_FILES_B}


def hard_child_task(files):
    return ('只读取 ' + '、'.join(files) + '，逐行找出包含 " ERROR " 的行。对每个文件报告：error_lines（ERROR 行数）、'
            'codes（出现过的错误码去重后升序列表，如 E117）。不要写入、运行命令或联网。无需询问用户。'
            '最终输出 JSON 对象：键为文件名，值为 {"error_lines":整数,"codes":[字符串]}。')


HARD_CHILD_A, HARD_CHILD_B = hard_child_task(HARD_FILES_A), hard_child_task(HARD_FILES_B)
HARD_FINAL = ('最终仅输出一个JSON对象：files（键为四个文件名，值为 {"error_lines":整数,"codes":[升序字符串]}）、'
              'total_error_lines（整数）、common_code（在最多文件中出现的错误码）。缺乏证据就说明失败，不能编造。')
HARD_PARENT_PROMPT = (f'这是隔离合成子代理验收（较难版）。父任务内部标记 {PARENT_CANARY} 不要传给子任务。'
    f'请依次用 delegate_task 委派两个 read 子任务，每个 max_steps={HARD_CHILD_STEPS}、timeout_seconds=300：'
    f'第一个 task={HARD_CHILD_A}；第二个 task={HARD_CHILD_B}。context 只写 {EXPLICIT}。'
    '父任务不要直接读文件。子任务返回后可以用 delegation_read(source=evidence) 抽查子任务的工具回执。'
    '不要调用其他工具，不要写入或联网。' + HARD_FINAL)
HARD_SINGLE_PROMPT = (f'这是隔离合成单代理对照（较难版）。内部标记 {PARENT_CANARY} 仅供本任务。'
    '请直接用 read_file 读取 ' + '、'.join(HARD_FILES_A + HARD_FILES_B) + '，逐行找出包含 " ERROR " 的行，'
    '统计每个文件的 ERROR 行数和去重升序错误码。不要委派子任务，只用 read_file/list_directory/search_text 这些只读工具，'
    '不要写入或联网。' + HARD_FINAL)
SCENARIO = {'hard': False, 'parallel': False}
PARALLEL_PARENT_PROMPT = HARD_PARENT_PROMPT.replace('请依次用 delegate_task 委派两个 read 子任务',
    '请在同一步里同时发出两个 delegate_task 调用（两个 read 子任务会并行执行）')


def configure_scenario(hard, parallel=False):
    SCENARIO['hard'] = bool(hard or parallel)
    SCENARIO['parallel'] = bool(parallel)


def input_files():
    return dict(HARD_TEXTS) if SCENARIO['hard'] else {FILE_NAME: FILE_TEXT}


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def expected_hard():
    files = {name: {'error_lines': len(codes), 'codes': sorted(set(codes))} for name, codes in HARD_ERRORS.items()}
    counts = {}
    for value in files.values():
        for code in value['codes']: counts[code] = counts.get(code, 0) + 1
    return {'files': files, 'total_error_lines': sum(len(codes) for codes in HARD_ERRORS.values()),
            'common_code': max(sorted(counts), key=lambda code: counts[code])}


def expected_answer():
    if SCENARIO['hard']:
        return expected_hard()
    rows = list(csv.DictReader(io.StringIO(FILE_TEXT)))
    return {'row_count': len(rows), 'total_units': sum(int(row['units']) for row in rows),
            'total_cents': sum(int(row['units']) * int(row['unit_price_cents']) for row in rows),
            'file_sha256': digest(FILE_TEXT.encode())}


def public(value):
    """Strip opaque and private protocol fields before writing any artifact."""
    hidden = {'reasoning_content', 'reasoning', 'thinking', 'signature', 'encrypted_content',
              'reasoning_details', 'redacted_thinking', 'authorization', 'api_key', 'key', 'token'}
    if isinstance(value, dict):
        if value.get('type') in ('thinking', 'redacted_thinking', 'reasoning'):
            return {'type': 'private_protocol_block_omitted'}
        return {key: public(item) for key, item in value.items() if key.lower() not in hidden}
    if isinstance(value, list):
        return [public(item) for item in value]
    return value


def save(path, value):
    path.write_text(json.dumps(public(value), ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def tool_names(payload):
    return {row.get('function', row).get('name') for row in payload.get('tools', [])}


def results(payload):
    return [json.loads(row['content']) for row in payload.get('messages', []) if row.get('role') == 'tool']


def response(*, name=None, arguments=None, identity='call', text=''):
    message = {'role': 'assistant', 'content': text}
    if name:
        message['tool_calls'] = [{'id': identity, 'type': 'function',
            'function': {'name': name, 'arguments': json.dumps(arguments)}}]
    return {'choices': [{'message': message, 'finish_reason': 'tool_calls' if name else 'stop'}],
            'usage': {'prompt_tokens': 20, 'completion_tokens': 10}}


def hard_oracle(payload, role, workspace=None):
    """Dry-run oracle for --hard: two sequential children, then a final answer."""
    observed = results(payload)
    where = lambda name: str(Path(workspace)/name) if workspace is not None else name
    if role in ('child', 'single'):
        if not observed:
            text = json.dumps(payload.get('messages', []), ensure_ascii=False)
            names = (HARD_FILES_A + HARD_FILES_B if role == 'single'
                     else HARD_FILES_A if HARD_FILES_A[0] in text else HARD_FILES_B)
            answer = response(name='read_file', arguments={'path': where(names[0])}, identity=role + '-read-0')
            for index, name in enumerate(names[1:], 1):
                answer['choices'][0]['message']['tool_calls'].extend(response(name='read_file',
                    arguments={'path': where(name)}, identity=f'{role}-read-{index}')['choices'][0]['message']['tool_calls'])
            return answer
        if role == 'single':
            return response(text=json.dumps(expected_hard()))
        text = json.dumps(payload.get('messages', []), ensure_ascii=False)
        names = HARD_FILES_A if HARD_FILES_A[0] in text else HARD_FILES_B
        return response(text=json.dumps({name: expected_hard()['files'][name] for name in names}))
    delegations = [item['result'] for item in observed if item.get('result', {}).get('delegation_id')]
    if not delegations and SCENARIO.get('parallel'):
        answer = response(name='delegate_task', arguments={'task': HARD_CHILD_A, 'context': EXPLICIT, 'mode': 'read',
                          'max_steps': HARD_CHILD_STEPS, 'timeout_seconds': 300}, identity='parent-delegate-a')
        answer['choices'][0]['message']['tool_calls'].extend(response(name='delegate_task',
            arguments={'task': HARD_CHILD_B, 'context': EXPLICIT, 'mode': 'read', 'max_steps': HARD_CHILD_STEPS,
                       'timeout_seconds': 300}, identity='parent-delegate-b')['choices'][0]['message']['tool_calls'])
        return answer
    if not delegations:
        return response(name='delegate_task', arguments={'task': HARD_CHILD_A, 'context': EXPLICIT, 'mode': 'read',
                        'max_steps': HARD_CHILD_STEPS, 'timeout_seconds': 300}, identity='parent-delegate-a')
    if len(delegations) == 1:
        return response(name='delegate_task', arguments={'task': HARD_CHILD_B, 'context': EXPLICIT, 'mode': 'read',
                        'max_steps': HARD_CHILD_STEPS, 'timeout_seconds': 300}, identity='parent-delegate-b')
    return response(text=json.dumps(expected_hard()))


def oracle(payload, role, workspace=None, single=False):
    """Offline mechanism oracle, never counted as model quality."""
    if SCENARIO['hard']:
        return hard_oracle(payload, 'single' if single else role, workspace)
    observed = results(payload)
    if single:
        if not observed:
            path = str(Path(workspace)/FILE_NAME) if workspace is not None else FILE_NAME
            return response(name='read_file', arguments={'path': path}, identity='single-read')
        return response(text=json.dumps(expected_answer()))
    if role == 'child':
        if not observed:
            path = str(Path(workspace)/FILE_NAME) if workspace is not None else FILE_NAME
            answer=response(name='read_file', arguments={'path': path}, identity='child-read')
            listing=response(name='list_directory', arguments={'path':str(workspace) if workspace is not None else '.'},
                             identity='child-list')
            answer['choices'][0]['message']['tool_calls'].extend(listing['choices'][0]['message']['tool_calls'])
            return answer
        return response(text=json.dumps(expected_answer()))
    if not observed:
        return response(name='delegate_task', arguments={'task': CHILD_TASK, 'context': EXPLICIT,
            'mode': 'read', 'max_steps': 4, 'timeout_seconds': 300}, identity='parent-delegate')
    delegation = next(item['result'] for item in observed if item.get('result', {}).get('delegation_id'))
    identity = delegation['delegation_id']
    evidence = [item['result'] for item in observed if item.get('result', {}).get('source_sha256')]
    if not evidence:
        return response(name='delegation_read', arguments={'delegation_id': identity, 'source': 'evidence'},
                        identity='parent-index')
    if not any(item.get('call_id') for item in evidence):
        call_id = next(row['call_id'] for row in evidence[-1]['tools'] if row['name'] == 'read_file')
        return response(name='delegation_read', arguments={'delegation_id': identity, 'source': 'evidence',
                        'call_id': call_id}, identity='parent-evidence')
    return response(text=json.dumps(expected_answer()))


def _canonical_local(value, workspace):
    """Reject remote/outside syntax before resolving a trusted local candidate."""
    if (not isinstance(value, str) or not value or len(value)>4096 or '\x00' in value or ':' in value[2:]
            or value.startswith(('\\\\','//')) or any(ord(char)<32 for char in value)):
        raise ValueError('unexpected_child_path')
    root=Path(workspace)
    if not root.is_absolute() or str(root).startswith(('\\\\','//')): raise ValueError('invalid_evaluation_workspace')
    candidate=Path(value)
    if candidate.drive and not candidate.is_absolute(): raise ValueError('unexpected_child_path')
    if candidate.root and not candidate.is_absolute(): raise ValueError('unexpected_child_path')
    if not candidate.is_absolute(): candidate=root/candidate
    # abspath normalizes dot segments without touching symlinks or a remote FS.
    lexical=Path(os.path.abspath(candidate))
    if not lexical.is_relative_to(root): raise ValueError('unexpected_child_path')
    try:
        resolved=lexical.resolve(strict=True)
    except (OSError, RuntimeError): raise ValueError('unexpected_child_path') from None
    return root,resolved


def canonical_input(value, workspace):
    """Only the two bound local files, including after symlink resolution."""
    root,resolved=_canonical_local(value,workspace)
    if resolved.parent!=root or resolved.name not in (*input_files(),'AGENTS.md') or not resolved.is_file():
        raise ValueError('unexpected_child_path')
    return resolved.name


def canonical_directory(value, workspace):
    """Only the exact synthetic project root; no parent or nested directories."""
    root,resolved=_canonical_local(value,workspace)
    if resolved!=root or not resolved.is_dir(): raise ValueError('unexpected_child_directory')
    return '.'


def record_failure(report, budget, exc, item, stage):
    """The original failure stays inspectable after later blocked requests."""
    failure={'error_type':type(exc).__name__,
             'error_code':str(exc)[:80] if type(exc) is ValueError else getattr(exc,'code',type(exc).__name__),
             'stage':stage,'request_index':item.get('index') if item is not None else None}
    if 'first_error' not in report:
        report['first_error']=failure.copy()
        report['error_type']=failure['error_type'];report['error_code']=failure['error_code']
    else:report['subsequent_rejections']=report.get('subsequent_rejections',0)+1
    report['last_error']=failure
    report['failed']=True;budget.failed=True
    if item is not None:
        item.update(error_type=failure['error_type'],error_code=failure['error_code'],error_stage=stage)


def validate_actions(parsed, role, workspace=None):
    """Evaluation-only restriction; reject before any unexpected tool executes."""
    choices = parsed.get('choices')
    if not isinstance(choices, list) or not choices:
        raise ValueError('missing_choices')
    message = choices[0].get('message', {})
    for call in message.get('tool_calls') or []:
        function = call.get('function', {})
        name = function.get('name')
        args = json.loads(function.get('arguments') or '{}')
        if role in ('child', 'single'):
            if name == 'read_file': canonical_input(args.get('path'),workspace)
            elif name == 'list_directory': canonical_directory(args.get('path','.'),workspace)
            elif name == 'search_text' and SCENARIO['hard']: canonical_directory(args.get('path','.'),workspace)
            else: raise ValueError('unexpected_' + role + '_action')
        elif name == 'delegate_task':
            steps = HARD_CHILD_STEPS if SCENARIO['hard'] else 4
            if args.get('mode') != 'read' or args.get('max_steps') != steps or args.get('timeout_seconds') != 300:
                raise ValueError('unexpected_delegation_scope')
            if PARENT_CANARY in json.dumps(args, ensure_ascii=False):
                raise ValueError('private_parent_canary_forwarded')
        elif name != 'delegation_read' or args.get('source') != 'evidence':
            raise ValueError('unexpected_parent_action')


class RequestBudget:
    def __init__(self, maximum):
        if type(maximum) is not int or not 1 <= maximum <= (HARD_MAX_REQUESTS if SCENARIO['hard'] else MAX_REQUESTS):
            raise ValueError('invalid_request_cap')
        self.maximum, self.used, self.failed = maximum, 0, False
        self.lock = threading.Lock()

    def reserve(self):
        with self.lock:
            if self.failed or self.used >= self.maximum:
                raise ValueError('request_budget_or_failure_stop')
            self.used += 1
            return self.used


def broker_main(config):
    """Separate process. Only this process may hold the real source/key."""
    import providers
    import transport
    from usage_stats import normalize_usage
    dry = config['dry_run']
    out = Path(config['out'])
    budget = RequestBudget(config['max_requests'])
    source = None; key = ''; fingerprint = None; config_hashes = {}
    if not dry:
        directory = Path(config['data_dir'])
        if not directory.is_dir():
            raise ValueError('source_data_directory_missing')
        providers.configure(directory)
        source = providers.effective_provider(providers.get_provider(config['provider']), config['model'])
        if source['protocol'] != 'chat_completions':
            raise ValueError('evaluation_requires_chat_completions')
        fingerprint = digest(json.dumps(source, sort_keys=True, ensure_ascii=False).encode())
        for path in (directory / 'providers.json', directory / 'credentials' / (source['id'] + '.dpapi')):
            if path.exists(): config_hashes[path] = digest(path.read_bytes())
        key = providers.get_key(source['id'], expected=source)
    def unchanged():
        try:return all(path.exists() and digest(path.read_bytes()) == expected for path, expected in config_hashes.items())
        except OSError:return False
    template = source or providers.normalize({'id': 'fixture', 'label': 'Synthetic', 'model': 'fixture-model',
        'protocol': 'chat_completions', 'base_url': 'http://127.0.0.1', 'auth': {'mode': 'none'}})
    public_template = {field: template[field] for field in ('id', 'label', 'vendor', 'model', 'protocol',
        'capabilities', 'options', 'context_chars', 'context_window_tokens', 'max_output_tokens')}
    public_template.update(model=config['model'], models=[{'id': config['model'], 'capabilities': ['text','tools']}],
                           auth={'mode': 'none'}, retry_count=0, timeout_seconds=125,
                           max_output_tokens=min(8192, providers.output_budget(template)))
    nonce = secrets.token_hex(16)
    calls = []
    report = {'mode': 'dry_run' if dry else 'live', 'calls': calls, 'max_requests': budget.maximum,
              'source_fingerprint': fingerprint, 'source_unchanged': True, 'failed': False,
              'private_reasoning_exported': False, 'credentials_exported': False,
              'controlled_overrides': {'max_output_tokens':public_template['max_output_tokens'],
                  'retry_count':0, 'request_timeout_seconds':120, 'transport':'local bounded broker'}}
    def persist():
        report['source_unchanged'] = unchanged()
        save(out / 'broker.json', report)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_POST(self):
            item = None;stage='request_validation'
            try:
                if self.path != '/' + nonce + '/v1/chat/completions':
                    raise ValueError('unexpected_broker_route')
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 2 * 1024 * 1024: raise ValueError('request_size')
                payload = json.loads(self.rfile.read(length))
                if payload.get('model') != config['model']: raise ValueError('model_binding_changed')
                stage='source_binding_before_request'
                if not unchanged(): raise ValueError('source_config_changed')
                role = 'single' if config.get('single') else ('parent' if 'delegate_task' in tool_names(payload) else 'child')
                if role == 'child':
                    if any(name.startswith('memory_') for name in tool_names(payload)) or 'delegation_read' in tool_names(payload):
                        raise ValueError('child_tool_scope')
                    if PARENT_CANARY in json.dumps(payload, ensure_ascii=False):
                        raise ValueError('parent_canary_in_child')
                stage='request_budget'
                index = budget.reserve()
                item = {'index': index, 'role': role, 'external_attempted': not dry, 'ok': False,
                        'tool_names': sorted(tool_names(payload)), 'request_file': f'{index:02d}-{role}-request.json',
                        'response_file': f'{index:02d}-{role}-response.json',
                        'usage':normalize_usage(None,'chat_completions')}
                calls.append(item); save(out / item['request_file'], payload); persist()
                started = time.monotonic();stage='upstream_request'
                if dry: kind, answer = 'json', oracle(payload, role, config['workspace'], single=bool(config.get('single')))
                else: kind, answer = transport._request(source, '/v1/chat/completions', payload, key=key, timeout_seconds=120)
                stage='response_parse'
                parsed = transport._native_transport._parsed('chat_completions', kind, answer)
                item['seconds'] = round(time.monotonic() - started, 3)
                item['usage'] = normalize_usage(parsed.get('usage'), 'chat_completions')
                save(out / item['response_file'], parsed)
                stage='evaluation_action_validation'
                validate_actions(parsed, role, config['workspace'])
                stage='source_binding_after_request'
                if not unchanged(): raise ValueError('source_config_changed')
                item['ok'] = True; persist();stage='downstream_response'
                body = answer.encode('utf-8') if kind == 'sse' else json.dumps(answer, ensure_ascii=False).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream' if kind == 'sse' else 'application/json')
                self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
            except Exception as exc:
                record_failure(report,budget,exc,item,stage)
                persist()
                body = b'{"error":{"message":"Evaluation stopped; no automatic retry"}}'
                try:
                    self.send_response(503); self.send_header('Content-Type','application/json')
                    self.send_header('Content-Length',str(len(body))); self.end_headers(); self.wfile.write(body)
                except OSError: pass
    httpd = ThreadingHTTPServer(('127.0.0.1',0), Handler)
    httpd.daemon_threads = True
    thread = threading.Thread(target=httpd.serve_forever, daemon=True); thread.start()
    public_template['base_url'] = 'http://127.0.0.1:' + str(httpd.server_port) + '/' + nonce + '/v1'
    persist()
    print(json.dumps({'port':httpd.server_port,'provider':public_template,'source_fingerprint':fingerprint}), flush=True)
    try: sys.stdin.buffer.read()
    finally:
        httpd.shutdown(); httpd.server_close(); thread.join(timeout=5); persist()


def worker_outcome(run):
    # The temporary database and event journal are removed after each run.
    # Keep a closed set of host diagnostics, never raw error text or provider codes.
    process = run['process']
    result = {'role':'child' if run.get('parent_run_id') else 'parent',
              'pid':process.pid, 'exit_code':process.poll()}
    if run.get('status') == 'error':
        event = next((e for e in reversed(run.get('events', [])) if e.get('type') == 'error'), {})
        stage, code = event.get('stage'), event.get('code')
        result['error_stage'] = stage if stage in ('execution','model','local_worker','input','worker_unsettled') else 'other'
        result['error_code'] = code if code in ('input_boundary_unreadable','local_failure','validation','task_timeout',
                                                'step_limit','tree_budget','connection_reset','connection_closed') else 'other'
    return result


def parse_answer(text):
    try:
        text = text.strip()
        if text.startswith('```'): text = text.split('\n',1)[1].rsplit('```',1)[0].strip()
        answer = json.loads(text)
    except (ValueError, TypeError, IndexError): answer = {}
    if not isinstance(answer, dict): answer = {}
    expected = expected_answer()
    if SCENARIO['hard']:
        files = answer.get('files') if isinstance(answer.get('files'), dict) else {}
        checks = {name: files.get(name) == value for name, value in expected['files'].items()}
        checks.update(total_error_lines=answer.get('total_error_lines') == expected['total_error_lines'] and
                      type(answer.get('total_error_lines')) is int,
                      common_code=answer.get('common_code') == expected['common_code'])
        return answer, checks
    return answer, {key: type(answer.get(key)) is type(value) and answer[key] == value for key,value in expected.items()}


def evaluate(out, *, dry_run=False, provider=None, model=None, data_dir=None, maximum=None, timeout=600,
             single=False, hard=False, parallel=False):
    import local_settings
    import server
    import providers
    from usage_stats import summarize_usages
    configure_scenario(hard, parallel)
    hard = hard or parallel
    if maximum is None: maximum = HARD_MAX_REQUESTS if hard else MAX_REQUESTS
    out = Path(out).resolve()
    if out.exists() and any(out.iterdir()): raise ValueError('Output directory must be empty')
    out.mkdir(parents=True, exist_ok=True)
    RequestBudget(maximum)
    if not 30 <= timeout <= 900: raise ValueError('timeout must be 30..900 seconds')
    if dry_run: provider, model = 'fixture', 'fixture-model'
    elif not provider or not model or not data_dir: raise ValueError('Exact source binding required')
    report = {'created_at':datetime.now(timezone.utc).isoformat(), 'mode':'dry_run' if dry_run else 'live',
        'variant':('parallel_' if parallel else '')+('hard_' if hard else '')+('single_agent' if single else 'delegated'),
        'provider':provider,'model':model,'max_requests':maximum,'synthetic_only':True,'completed':False,
        'quality_evaluated':not dry_run,'quality_passed':None,'checks':{},'owned_processes_remaining':None,
        'limitations':['One small fixed delegated-read task; not a general task-quality/cost comparison.',
          'Evaluation-only broker rejects unexpected actions before worker execution; not a product permission test.',
          'Dry-run answers are scripted oracle output, not model-quality evidence.',
          'Default runtime native state exists only in a disposable isolated directory, never exported.']}
    if hard:
        parent_prompt=HARD_SINGLE_PROMPT if single else (PARALLEL_PARENT_PROMPT if parallel else HARD_PARENT_PROMPT)
    else:
        parent_prompt=SINGLE_PROMPT if single else PARENT_PROMPT
    save(out/'scenario.json', {'files':input_files() if hard else None,'file_name':FILE_NAME,'file_text':FILE_TEXT,
        'expected':expected_answer(),'parent_prompt':parent_prompt,'max_requests':maximum,
        'child_allocation':0 if single else (2*HARD_CHILD_STEPS if hard else 4),'variant':report['variant']})
    broker = None; app = None; threads = []
    with tempfile.TemporaryDirectory(prefix='mw-delegation-eval-') as folder:
        temp = Path(folder); data=temp/'data'; project=temp/'project'; bootstrap=temp/'bootstrap'
        data.mkdir();project.mkdir();bootstrap.mkdir()
        for name,text in input_files().items():(project/name).write_bytes(text.encode())
        (project/'AGENTS.md').write_text('Synthetic evaluation only. Read the listed input files; no writes, shell, network, or extra tasks.\n',encoding='utf-8')
        settings=temp/'settings.json';save(settings,{'data_dir':str(data),'tool_services_dir':str(temp/'tool-services')})
        config={'out':str(out),'dry_run':dry_run,'provider':provider,'model':model,'hard':hard,'parallel':parallel,
                'data_dir':str(data_dir or ''),'max_requests':maximum,'workspace':str(project),'single':single}
        try:
            command=[sys.executable,'-X','utf8','-B',str(Path(__file__).resolve()),'--broker']
            if dry_run: command.append('--dry-run')
            else: command.append('--allow-model-calls')
            broker=subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                text=True,encoding='utf-8',creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            broker.stdin.write(json.dumps(config)+'\n');broker.stdin.flush()
            ready=queue.Queue()
            threading.Thread(target=lambda:ready.put(broker.stdout.readline()),daemon=True).start()
            line=ready.get(timeout=15)
            if not line:raise ValueError('Broker did not initialize')
            binding=json.loads(line)
            report['source_fingerprint']=binding['source_fingerprint']
            # Settings describe effort, not private model output. Preserve the
            # chosen source options; the artifact sanitizer is not applicable.
            (data/'providers.json').write_text(json.dumps({'schema_version':1,'providers':[binding['provider']]},
                ensure_ascii=False),encoding='utf-8')
            save(data/'memory_settings.json',{'version':1,'auto_enabled':False,'semantic_enabled':False})
            save(data/'auto_handoff_settings.json',{'auto_enabled':False})
            save(data/'plugins.json',{'version':1,'enabled':{key:False for key in
                ('document','spreadsheet','git','web','research','deepseek_web')}})
            (bootstrap/'sitecustomize.py').write_text(
                'import os,socket,sys\nfrom pathlib import Path\nimport mw_paths,local_settings\n'
                'sys.dont_write_bytecode=True\nlocal_settings.SETTINGS_FILE=Path('+repr(str(settings))+')\n'
                '_connect=socket.socket.connect\n_connect_ex=socket.socket.connect_ex\n'
                '_allowed=("127.0.0.1",'+str(binding['port'])+')\n'
                'def _checked(address):\n    if not isinstance(address,tuple) or address[:2]!=_allowed: raise OSError("evaluation socket boundary")\n'
                'def connect(self,address):\n    _checked(address)\n    return _connect(self,address)\n'
                'def connect_ex(self,address):\n    _checked(address)\n    return _connect_ex(self,address)\n'
                'socket.socket.connect=connect\nsocket.socket.connect_ex=connect_ex\n'
                'Path('+repr(str(bootstrap))+').joinpath("ready-"+str(os.getpid())+".json").write_text('
                '\'{"settings_isolated":true,"loopback_guard":true}\',encoding="utf-8")\n',encoding='utf-8')
            env={'PYTHONPATH':str(bootstrap)+os.pathsep+str(ROOT),'PYTHONDONTWRITEBYTECODE':'1',
                 'NO_PROXY':'127.0.0.1,localhost','no_proxy':'127.0.0.1,localhost'}
            env.update({key:'' for key in ('HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','http_proxy','https_proxy','all_proxy')})
            with patch.object(local_settings,'SETTINGS_FILE',settings),patch.dict(os.environ,env),patch.object(server,'AGENT_MAX_STEPS',HARD_MAX_REQUESTS if hard else 12):
                app=server.Workbench(data)
                execute=app.execute
                def tracked(*args):
                    threads.append(threading.current_thread());return execute(*args)
                app.execute=tracked
                registered=app.store.add_project('Synthetic delegated inventory',project)
                chat=app.store.create_chat(registered['id'],provider,model)['id']
                app.store.save_memory(registered['id'],provider,model,'model',PARENT_CANARY)
                launched=app.send({'chat_id':chat,'provider':provider,'model':model,'mode':'full','text':parent_prompt})
                parent=app.runs[launched['run_id']];deadline=time.monotonic()+timeout
                while parent['status']=='running' and time.monotonic()<deadline:time.sleep(.1)
                if parent['status']=='running':raise TimeoutError('Evaluation deadline')
                for thread in list(threads):thread.join(timeout=10)
                records=app.delegations.list_for_chat(chat)
                saved=[app.delegations.store.get(row['id']) for row in records]
                public_runs=[{key:run.get(key) for key in ('id','chat_id','message_id','parent_run_id','delegation_id',
                    'status','final_content','steps','usage','tools')} for run in app.runs.values()]
                save(out/'runs.json',public_runs);save(out/'delegations.json',saved)
                answer,checks=parse_answer(parent.get('final_content',''))
                report['answers']=answer;report['answer_checks']=checks
                child=next((run for run in app.runs.values() if run.get('parent_run_id')),None)
                report['child_tool_calls']=[] if child is None else [{key:item.get(key) for key in
                    ('name','arguments','call_id','status')} for item in child['tools']]
                report['child_tool_names']=sorted({item['name'] for item in report['child_tool_calls']})
                child_reads=[] if child is None else [item for item in child['tools'] if item['name']=='read_file'
                    and item.get('result',{}).get('ok')
                    and canonical_input(item.get('arguments',{}).get('path'),project)==FILE_NAME]
                receipts=[item for item in parent['tools'] if item['name']=='delegation_read'
                    and item.get('arguments',{}).get('source')=='evidence' and item.get('result',{}).get('ok')]
                index_reads=[item for item in receipts if not item.get('arguments',{}).get('call_id')]
                exact_reads=[item for item in receipts if item.get('arguments',{}).get('call_id')]
                evidence_ok=False
                if child_reads and exact_reads:
                    read=child_reads[0];expected=read['result']['result']
                    matching=[item for item in exact_reads if item['arguments']['call_id']==read['call_id']]
                    evidence_ok=any(FILE_TEXT in json.loads(item['result']['result']['content']).get('result',{}).get('content','')
                                    for item in matching)
                    evidence_ok=evidence_ok and expected['file_sha256']==expected_answer()['file_sha256']
                report['checks']={'parent_complete':parent['status']=='complete','one_child':len(saved)==1 and child is not None,
                    'child_complete':bool(child and child['status']=='complete'),
                    'different_worker_processes':bool(child and parent['process'].pid!=child['process'].pid),
                    'child_returned':len(saved)==1 and saved[0]['status']=='returned',
                    'delivery_not_acceptance':len(saved)==1 and saved[0]['delivery_state']=='delivered' and saved[0]['parent_acceptance']=='pending',
                    'parent_index_then_receipt':bool(index_reads and exact_reads and parent['tools'].index(index_reads[0])<parent['tools'].index(exact_reads[0])),
                    'bound_original_evidence_read':evidence_ok,'input_unchanged':hard or digest((project/FILE_NAME).read_bytes())==expected_answer()['file_sha256'],
                    'budget_charged':len(saved)==1 and saved[0]['allocated_steps']==4 and parent.get('steps',99)+4<=12,
                    'worker_bootstrap_verified':all(run.get('process') and (bootstrap/('ready-'+str(run['process'].pid)+'.json')).is_file()
                        for run in app.runs.values())}
                if single and not hard:
                    # Baseline variant: replace delegation checks with direct-read checks.
                    def bound(item):
                        try:return canonical_input(item.get('arguments',{}).get('path'),project)==FILE_NAME
                        except ValueError:return False
                    reads=[item for item in parent['tools'] if item['name']=='read_file' and item.get('result',{}).get('ok')]
                    report['single_tool_calls']=[{key:item.get(key) for key in ('name','arguments','call_id','status')}
                        for item in parent['tools']]
                    report['checks']={'parent_complete':parent['status']=='complete',
                        'no_delegation':not saved and len(app.runs)==1,
                        'read_bound_file':bool(reads) and all(bound(item) for item in reads),
                        'input_unchanged':digest((project/FILE_NAME).read_bytes())==expected_answer()['file_sha256'],
                        'worker_bootstrap_verified':all(run.get('process') and (bootstrap/('ready-'+str(run['process'].pid)+'.json')).is_file()
                            for run in app.runs.values())}
                    report['limitations'][0]='Single-agent baseline for the same fixed read task; compare with a delegated run.'
                if hard:
                    names=set(input_files())
                    def bound_hard(item):
                        try:return canonical_input(item.get('arguments',{}).get('path'),project) in names
                        except ValueError:return False
                    children=[run for run in app.runs.values() if run.get('parent_run_id')]
                    def reads_of(runs):
                        return {canonical_input(item['arguments']['path'],project) for run in runs for item in run['tools']
                                if item['name']=='read_file' and item.get('result',{}).get('ok') and bound_hard(item)}
                    unchanged=all(digest((project/name).read_bytes())==digest(text.encode()) for name,text in input_files().items())
                    if single:
                        report['checks']={'parent_complete':parent['status']=='complete',
                            'no_delegation':not saved and len(app.runs)==1,'read_all_inputs':reads_of([parent])==names,
                            'input_unchanged':unchanged}
                    else:
                        report['child_tool_calls']=[{key:item.get(key) for key in ('name','arguments','call_id','status')}
                            for run in children for item in run['tools']]
                        report['child_tool_names']=sorted({item['name'] for item in report['child_tool_calls']})
                        report['checks']={'parent_complete':parent['status']=='complete','two_children':len(saved)==2 and len(children)==2,
                            'children_complete':len(children)==2 and all(run['status']=='complete' for run in children),
                            'children_returned':len(saved)==2 and all(row['status']=='returned' for row in saved),
                            'parent_did_not_read_inputs':not any(item['name']=='read_file' for item in parent['tools']),
                            'children_read_all_inputs':reads_of(children)==names,'input_unchanged':unchanged}
                    report['parent_tool_names']=[item['name'] for item in parent['tools']]
                    report['limitations'][0]=('Hard variant: four logs, ERROR-line counting; '+(
                        'both read children are issued in one step and run concurrently.' if SCENARIO.get('parallel') else
                        'children are issued in separate steps and run sequentially, so only context isolation is measured.'))
                report['completed']=True
                report['quality_passed']=None if dry_run else all(checks.values()) and all(report['checks'].values())
                report['mechanism_passed']=all(checks.values()) and all(report['checks'].values())
        except (Exception, KeyboardInterrupt) as exc:
            report.update(error_type=type(exc).__name__)
        finally:
            if app is not None:
                for run in list(app.runs.values()):
                    if run['status']=='running' or (run.get('process') and run['process'].poll() is None):
                        try:app.cancel(run['id'])
                        except Exception:pass
                for thread in list(threads):thread.join(timeout=10)
                app.auto_memory.stop()
                for run in list(app.runs.values()):
                    if run.get('process') and run['process'].poll() is None:
                        app.kill_group(run);run['process'].wait(timeout=10)
                save(out/'runs.json',[{key:run.get(key) for key in ('id','chat_id','message_id','parent_run_id',
                    'delegation_id','status','final_content','steps','usage','tools')} for run in app.runs.values()])
            if broker is not None:
                if broker.stdin and not broker.stdin.closed:broker.stdin.close()
                try:broker.wait(timeout=5)
                except subprocess.TimeoutExpired:broker.kill();broker.wait(timeout=10)
                if broker.stdout:broker.stdout.close()
            report['owned_processes_remaining']=sum(bool(run.get('process') and run['process'].poll() is None)
                for run in app.runs.values()) if app is not None else 0
            report['worker_processes']=[worker_outcome(run) for run in app.runs.values()
                if run.get('process')] if app is not None else []
            if (out/'broker.json').exists():
                broker_report=json.loads((out/'broker.json').read_text(encoding='utf-8'))
                report['model_requests']=len(broker_report['calls'])
                report['external_requests']=sum(call['external_attempted'] for call in broker_report['calls'])
                report['source_unchanged']=broker_report['source_unchanged']
                report['broker_failed']=broker_report['failed']
                if broker_report.get('first_error'):report['first_broker_error']=broker_report['first_error']
                report['usage']=summarize_usages([call['usage'] for call in broker_report['calls'] if 'usage' in call])
                report['usage_by_role']={role:summarize_usages([call['usage'] for call in broker_report['calls']
                    if call['role']==role and 'usage' in call]) for role in (('single',) if single else ('parent','child'))}
                report['controlled_overrides']=broker_report['controlled_overrides']
                if broker_report['failed'] or not broker_report['source_unchanged']:
                    report['mechanism_passed']=False
                    if not dry_run:report['quality_passed']=False
    report['temporary_runtime_removed']=True
    save(out/'verification.json',report)
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out',type=Path);parser.add_argument('--data-dir',type=Path)
    parser.add_argument('--provider');parser.add_argument('--model')
    parser.add_argument('--allow-model-calls',action='store_true');parser.add_argument('--dry-run',action='store_true')
    parser.add_argument('--max-requests',type=int,default=None);parser.add_argument('--timeout',type=int,default=600)
    parser.add_argument('--broker',action='store_true',help=argparse.SUPPRESS)
    parser.add_argument('--hard',action='store_true',help='Harder four-log task split across two children.')
    parser.add_argument('--single-agent',action='store_true',
                        help='Baseline: same task solved by one agent with read_file, no delegation.')
    parser.add_argument('--parallel',action='store_true',help='Hard task, both read children issued in one step (parallel).')
    args=parser.parse_args()
    if args.dry_run and args.allow_model_calls:parser.error('Dry run cannot enable model calls')
    if args.broker:
        raw=sys.stdin.buffer.readline(65537)
        if len(raw)>65536:parser.error('Broker envelope too large')
        config=json.loads(raw.decode('utf-8'))
        configure_scenario(config.get('hard'), config.get('parallel'))
        if config['dry_run']!=args.dry_run or not(args.dry_run or args.allow_model_calls):parser.error('Broker authorization required')
        broker_main(config);return 0
    if not args.out:parser.error('--out required')
    if not(args.dry_run or args.allow_model_calls):parser.error('Live execution requires --allow-model-calls')
    report=evaluate(args.out,dry_run=args.dry_run,provider=args.provider,model=args.model,data_dir=args.data_dir,
                    maximum=args.max_requests,timeout=args.timeout,single=args.single_agent,hard=args.hard,parallel=args.parallel)
    print(json.dumps({key:report.get(key) for key in ('mode','variant','completed','quality_passed','mechanism_passed',
        'model_requests','external_requests','source_unchanged','owned_processes_remaining','error_type')},ensure_ascii=False))
    return 0 if report.get('mechanism_passed') else 1


if __name__=='__main__':raise SystemExit(main())
