"""Deterministic public CLI events and real inbox reads; no model or external network."""
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from cli_process import ProcessRecorder
from store import Store
import session_lifecycle

request = json.load(sys.stdin)
store = Store(request['data_dir'])
emit = ProcessRecorder(request, lambda kind, **values: print(json.dumps({'type': kind, **values}, ensure_ascii=False), flush=True))
inbox = Path(request['data_dir']) / 'run-inbox' / request['run_id']
seen = set()


def wait_input(kind):
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        for path in sorted(inbox.glob('*.json')):
            if path.name in seen:
                continue
            seen.add(path.name)
            item = json.loads(path.read_text(encoding='utf-8'))
            if item.get('kind') == kind:
                return item
        time.sleep(.05)
    raise RuntimeError('Synthetic input timed out')


emit('delta', text='公开过程甲：正在查看合成输入。')
emit('tool', name='read_file', call_id='synthetic-read', arguments={'path': 'synthetic.txt'}, status='running')
emit('tool', name='read_file', call_id='synthetic-read', status='complete', result={'ok': True, 'result': {'content': 'synthetic'}})
native = SimpleNamespace(store=store, chat_id=request['chat_id'], project_id=request['project_id'], assistant_message_id=request['assistant_message_id'])
revision = store.chat_header(request['chat_id'])['title_revision']
organized = session_lifecycle.organize(native, {'title': '运行中更新的合成标题', 'title_revision': revision})
emit('tool', name='session_organize', call_id='synthetic-title', arguments={'title': organized['title']}, status='complete', result={'ok': True, 'result': organized})
emit('status', text='等待合成补充')
note = wait_input('note')
time.sleep(2)
emit('input_ack', ids=[note['id']])
time.sleep(.7)
emit('delta', text='公开过程乙：已读取补充，准备确认方案。')
question = {'question': '合成任务选择哪种方案？', 'options': ['方案甲', '方案乙']}
emit('tool', name='ask_user', call_id='synthetic-question', arguments=question, status='waiting')
answer = wait_input('answer')
time.sleep(2)
emit('input_ack', ids=[answer['id']])
emit('tool', name='ask_user', call_id='synthetic-question', arguments=question, status='complete', result={'ok': True, 'result': {'answer': answer['text']}})
time.sleep(.6)
emit('result', text='合成任务最终答复：'+note['text']+'；'+answer['text'])
