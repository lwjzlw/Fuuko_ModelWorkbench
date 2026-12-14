"""Offline UI fixture. Contains no API client or network calls."""
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from store import Store

request = json.load(sys.stdin)
prompt = request['messages'][-1]['content']


def emit(**event):
    print(json.dumps(event, ensure_ascii=False), flush=True)


def wait_input(seen):
    # Mirrors worker.Inbox: atomic NNNNNN.json files written by the server.
    inbox = Path(request['data_dir']) / 'run-inbox' / request['run_id']
    while True:
        for entry in sorted(inbox.glob('*.json')):
            if entry.name not in seen:
                seen.add(entry.name)
                return json.loads(entry.read_text(encoding='utf-8'))
        time.sleep(.2)


if prompt == '测试追问' and request.get('interactive'):
    seen = set()
    question = {'question': '选哪个方案？', 'options': ['方案甲', '方案乙']}
    emit(type='tool', name='ask_user', arguments=question, call_id='fixture-ask', status='waiting')
    answer = wait_input(seen)
    emit(type='input_ack', ids=[answer['id']])
    emit(type='tool', name='ask_user', arguments=question, call_id='fixture-ask', status='complete', result={'ok': True, 'result': {'answer': answer['text']}})
    emit(type='status', text='进度：已收到回答', progress=True)
    note = wait_input(seen)
    emit(type='tool', name='user_followup', arguments={'text': note['text']}, call_id='note-' + note['id'], status='complete', result={'ok': True})
    emit(type='input_ack', ids=[note['id']])
    time.sleep(.3)
    emit(type='result', text='离线追问结果：' + answer['text'] + ' / ' + note['text'], usage={})
elif isinstance(prompt, str) and prompt.endswith('测试流式'):
    # R15: draft deltas, a retry reset, then the authoritative final text.
    emit(type='delta', text='丢弃的草稿')
    time.sleep(.4)
    emit(type='delta', text='', reset=True)
    emit(type='delta', text='流式草稿第一段')
    time.sleep(.4)
    emit(type='delta', text='，第二段')
    time.sleep(1.2)
    emit(type='result', text='流式测试最终答复。', usage={})
elif prompt == '测试请求时间线':
    from datetime import datetime, timezone
    store = Store(request['data_dir'])
    event = dict(seq=1, step=1, request_seq=1, attempt=1, stage='start',
                 timestamp=datetime.now(timezone.utc).isoformat(), elapsed_ms=0)
    clean = store.save_request_event(request['assistant_message_id'], event)
    emit(type='request', event=clean)
    time.sleep(2)
    event.update(seq=2, stage='complete', elapsed_ms=2000,
                 timestamp=datetime.now(timezone.utc).isoformat())
    clean = store.save_request_event(request['assistant_message_id'], event)
    emit(type='request', event=clean)
    emit(type='result', text='请求时间线测试完成。', usage={})
elif prompt == '测试来源异常':
    # Source health (tests/source_health_browser.test.cjs): one upstream 503 the
    # way worker.py reports it — a request error event, then a model-stage error.
    from datetime import datetime, timezone
    store = Store(request['data_dir'])
    event = dict(seq=1, step=1, request_seq=1, attempt=1, stage='start',
                 timestamp=datetime.now(timezone.utc).isoformat(), elapsed_ms=0)
    emit(type='request', event=store.save_request_event(request['assistant_message_id'], event))
    event.update(seq=2, stage='error', elapsed_ms=900, http_status=503, error_code='http_error',
                 diagnostics={'reason': 'unsupported_model', 'phase': 'http_error_body'},
                 timestamp=datetime.now(timezone.utc).isoformat())
    emit(type='request', event=store.save_request_event(request['assistant_message_id'], event))
    emit(type='error', code='http_error:503', stage='model', http_status=503,
         text='HTTP 503：来源返回 HTTP 错误；未自动重试。 原因类别：unsupported_model。')
    sys.exit(1)
elif prompt == '测试停止':
    time.sleep(30)
elif prompt == '测试过程':
    # Public progress segments: persisted first, then announced, like worker.py does.
    store = Store(request['data_dir'])
    message_id = request['assistant_message_id']
    emit(type='status', text='正在运行离线过程段测试')
    first = '进度说明甲：先读取合成文件。'
    saved = store.save_process_segment(message_id, 1, 1, first)
    emit(type='text', text=first, segment={'seq': 1, 'step': 1, 'final': False, 'sep': False, 'saved': saved['saved']})
    emit(type='tool', name='read_file', arguments={'path': 'synthetic.txt'}, call_id='fixture-tool-p1', status='running')
    time.sleep(.2)
    emit(type='tool', name='read_file', arguments={'path': 'synthetic.txt'}, call_id='fixture-tool-p1', status='complete', result={'ok': True, 'exitcode': 0, 'output': 'OFFLINE_TOOL_RESULT'})
    second = '进度说明乙：准备汇总结果。'
    saved = store.save_process_segment(message_id, 2, 2, second)
    emit(type='text', text='\n\n' + second, segment={'seq': 2, 'step': 2, 'final': False, 'sep': True, 'saved': saved['saved']})
    time.sleep(.3)
    emit(type='result', text='过程段测试最终答复。', usage={})
elif isinstance(prompt, str) and prompt.startswith('测试工作树'):
    # The run writes the chat's work-node plan the way session_organize does (tests/work_map_sync_ui.test.cjs):
    # 计划 = reported mid-run as a tool event (native toolbox_call envelope), then keeps running;
    # 收尾 / 后台 = no event seen, the change only shows once the run ends.
    store = Store(request['data_dir'])
    done = {'测试工作树计划': 3, '测试工作树收尾': 1, '测试工作树后台': 2}.get(prompt, 0)
    total = 3 if prompt == '测试工作树计划' else 4
    steps = [{'title': '步骤' + str(i + 1), 'status': 'done' if i < done else 'pending'} for i in range(total)]
    if prompt != '测试工作树计划':
        time.sleep(2.5 if prompt == '测试工作树后台' else 1.5)
    store.work_graph.set_plan_for_chat(request['project_id'], request['chat_id'], steps)
    if prompt == '测试工作树计划':
        emit(type='tool', name='toolbox_call', arguments={'tool': 'session_organize', 'arguments': {'plan': steps}},
             call_id='fixture-plan', status='complete', result={'ok': True, 'result': {'changed': ['work_plan']}})
        time.sleep(3)
    emit(type='result', text='工作树测试：计划 ' + str(done) + '/' + str(total) + '。', usage={})
else:
    print(json.dumps({'type': 'status', 'text': '正在运行离线界面测试'}, ensure_ascii=False), flush=True)
    print(json.dumps({'type': 'tool', 'name': 'read_file', 'arguments': {'path': 'synthetic.txt'}, 'call_id': 'fixture-tool-1', 'status': 'running'}, ensure_ascii=False), flush=True)
    time.sleep(.2)
    print(json.dumps({'type': 'tool', 'name': 'read_file', 'arguments': {'path': 'synthetic.txt'}, 'call_id': 'fixture-tool-1', 'status': 'complete', 'result': {'ok': True, 'exitcode': 0, 'output': 'OFFLINE_TOOL_RESULT'}}, ensure_ascii=False), flush=True)
    time.sleep(.5)
    store = Store(request['data_dir'])
    store.save_memory(request['project_id'], request['provider'], request['model'], 'model',
                      '模型自动记忆：当前测试只使用合成材料。', actor='model', reason='离线测试显式验证自动记忆',
                      source_chat_id=request['chat_id'])
    history = store.memory_history(request['project_id'], request['provider'], request['model'], 'model')
    print(json.dumps({'type': 'memory', 'scope': 'model', 'summary': '当前测试使用合成材料', 'revision_id': history[0]['id']}, ensure_ascii=False), flush=True)
    time.sleep(.5)
    print(json.dumps({'type': 'result', 'text': '这是离线界面测试结果。\n\n**模型工作台**已收到消息。\n\n- 历史保存在本机\n- 自动记忆保留修改记录\n\n```python\nprint("你好，工作台")\n```\n\n<script>alert("blocked")</script>', 'usage': {}}, ensure_ascii=False), flush=True)
