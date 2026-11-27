"""Deterministic streaming run for tests/ui_stability.test.cjs: deltas, tools, a subagent, then a long answer.

About 7 seconds of events at realistic CLI rates. No model or external network.
"""
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from cli_process import ProcessRecorder

request = json.load(sys.stdin)
emit = ProcessRecorder(request, lambda kind, **values: print(json.dumps({'type': kind, **values}, ensure_ascii=False), flush=True))
STEP = float(request.get('ui_stability_step', 0) or 0.12)


def tool(name, call, raw, **origin):
    arguments = {'source': 'claude', 'tool': name, 'input': raw}
    emit('tool', name='cc·' + name, call_id='cc-' + call, status='running', arguments=arguments, **origin)
    time.sleep(STEP)
    emit('tool', name='cc·' + name, call_id='cc-' + call, status='complete', arguments=arguments,
         result={'ok': True, 'result': {'source': 'claude', 'output': 'ok\nline 2'}}, **origin)


emit('status', text='已交给合成 CLI。')
for i in range(12):
    emit('delta', text=f'正在检查第 {i + 1} 部分，' + '说明文字' * 6 + '。')
    time.sleep(STEP)
    if i % 3 == 0:
        tool('Read', f'live-r{i}', {'file_path': f'D:/project/static/live_{i}.js', 'offset': 1, 'limit': 50})
    if i == 5:
        agent = {'parent_call_id': 'cc-live-agent', 'agent_id': 'live-agent', 'agent_label': 'Explore · Live audit'}
        emit('tool', name='cc·Agent', call_id='cc-live-agent', status='running', target_agent_label='Explore · Live audit',
             arguments={'source': 'claude', 'tool': 'Agent', 'input': {'description': 'Live audit', 'subagent_type': 'Explore'}})
        for j in range(4):
            tool('Grep', f'live-a{j}', {'pattern': f'live{j}', 'path': 'D:/project'}, **agent)
        emit('tool', name='cc·Agent', call_id='cc-live-agent', status='complete', target_agent_label='Explore · Live audit',
             arguments={'source': 'claude', 'tool': 'Agent', 'input': {'description': 'Live audit', 'subagent_type': 'Explore'}},
             result={'ok': True, 'result': {'source': 'claude', 'output': 'subagent done'}})
    if i == 8:
        emit('text', text='阶段说明：已完成前八部分。', segment={'final': False})
emit('result', text='## 合成结果\n\n' + '\n'.join(f'- 第 {i} 项：已检查，未发现问题。' for i in range(1, 15)),
     returned_model=request.get('model', ''), usage={}, completion_basis='cli_terminal_only')
