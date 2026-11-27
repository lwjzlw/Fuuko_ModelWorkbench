"""Offline synthetic character counts, NOT tokens or speed; no production data."""
import argparse, copy, hashlib, importlib.util, json
from pathlib import Path
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)

def command_fixture(index=0):
    text = 'synthetic %d: 中文  "\\😀\nOK\n' % index
    digest = hashlib.sha256(text.encode()).hexdigest()
    args = dict(message_id='synthetic-message', call_id='command-%d' % index, offset=0, limit=8000, expected_sha256=digest)
    return {'ok': True, 'result': {'stdout': text, 'stderr': '', 'exit_code': 0,
        'timed_out': False, 'truncated': False, 'cancelled': False, 'running': False,
        'session_id': 'fixture', 'elapsed_seconds': 0.1,
        'launch_context': dict(cwd='D:/synthetic/devcopy', workspace='D:/synthetic/devcopy', development_copy_id='fixture', semantics='launch_only'),
        'launch': dict(call_id=args['call_id'], timeout_seconds=120, yield_seconds=1),
        'output_capture': {'complete': True, 'streams': {
            name: dict(total_bytes=len(value.encode()), captured_bytes=len(value.encode()), eof=True, read_error=False, limit_reached=False)
            for name, value in (('stdout', text), ('stderr', ''))},
            'encoding': 'UTF-8；无效或被上限截断的字节序列以替换字符表示', 'limit_bytes_per_stream': 4194304},
        'output_archived': True,
        'output_notice': '已保存本次可见 stdout/stderr；需要细节时用 history_evidence/find 按引用回读。',
        'output_evidence': dict(kind='command_output', message_id=args['message_id'], call_id=args['call_id'],
            source_sha256=digest, total_chars=len(text), stored_bytes=len(text.encode()), read_arguments=args)},
        'evidence': dict(message_id=args['message_id'], call_id=args['call_id'])}

def fixed_trajectory():
    rows = [('run_command', command_fixture(i)) for i in range(6)]
    item = command_fixture(6); item['result'].update(truncated=True, stdout='HEAD\n…[仅展示已采集输出的首尾片段；保存范围见 output_notice]…\nTAIL')
    rows.append(('command_session', item))
    for change in ({'exit_code': 1}, {'running': True}, {'timed_out': True}, {'cancelled': True}, {'output_archived': False}, {'future_state': 'unknown'}):
        item = command_fixture(len(rows)); item['result'].update(change); rows.append(('run_command', item))
    for key in ('read_error', 'limit_reached', 'eof'):
        item = command_fixture(len(rows)); item['result']['output_capture']['streams']['stdout'][key] = key != 'eof'
        rows.append(('command_session', item))
    for i in range(3):
        rows.append(('read_file', {'ok': True, 'result': dict(path='D:/synthetic/source.py', content='exact  quoted\n\t"\\😀', offset=i*4096,
            next_offset=(i+1)*4096 if i<2 else None, truncated=i<2, file_size=10000, file_sha256='a'*64,
            requested_max_bytes=4096, bytes_read=4096, replacement_characters=0, page_limited=False,
            applicable_rules=[dict(path='D:/synthetic/AGENTS.md', content='exact rule', truncated=False)]),
            'evidence': dict(message_id='synthetic-message', call_id='file-%d' % i)}))
    for syntax in ('passed', 'failed'):
        result = dict(path='D:/synthetic/source.py', sha256='b'*64, previous_sha256='a'*64, backup='D:/synthetic/backup.py', syntax_check=syntax)
        if syntax == 'failed': result['warning'] = 'syntax warning: restore backup'
        rows.append(('edit_file', dict(ok=True, result=result)))
    return rows

def wire(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)

def measure(baseline_path):
    import tool_model_view
    path = Path(baseline_path).resolve(); spec = importlib.util.spec_from_file_location('receipt_baseline', path)
    baseline = importlib.util.module_from_spec(spec); spec.loader.exec_module(baseline)
    rows = fixed_trajectory(); before = copy.deepcopy(rows)
    old = [len(wire(baseline.model_view(n,p))) for n,p in rows]; new = [len(wire(tool_model_view.model_view(n,p))) for n,p in rows]
    assert rows == before
    def stats(v): return dict(model_view_chars=sum(v), cumulative_replay_chars=sum(sum(v[:i+1]) for i in range(len(v))))
    a,b = stats(old),stats(new)
    return dict(metric='Unicode JSON characters, not tokens/speed; cumulative prefix replay after every receipt', baseline_module=str(path),
        baseline_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), current_sha256=hashlib.sha256((mw_paths.module_file('tool_model_view')).read_bytes()).hexdigest(),
        fixture_sha256=hashlib.sha256(wire(rows).encode()).hexdigest(), receipts=len(rows), baseline=a, current=b, saved={k:a[k]-b[k] for k in a},
        per_receipt=[dict(tool=n, baseline_chars=x,current_chars=y,saved_chars=x-y) for (n,_),x,y in zip(rows,old,new)])

if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__); parser.add_argument('--baseline-module',required=True,type=Path)
    print(json.dumps(measure(parser.parse_args().baseline_module),ensure_ascii=False,indent=2))