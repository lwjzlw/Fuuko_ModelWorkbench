"""Seed a realistic synthetic data dir for tests/ui_stability.test.cjs.

Usage: ui_stability_seed.py DATA_DIR. Prints {"projects":..., "long_chat":..., ...} as JSON.
Long chats with markdown, tool cards (incl. nested subagent tools), process text, a draft,
and work goals with plans/closeouts. No model calls, no production data.
"""
import json
from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from store import Store
import session_closeout

PROVIDER, MODEL = 'claude_fixture', 'fixture-model'
data = Path(sys.argv[1])
store = Store(data)
out = {'chats': {}}


def project(name):
    folder = data / ('project-' + str(len(out.get('projects', {})) + 1))
    folder.mkdir(parents=True, exist_ok=True)
    row = store.add_project(name, str(folder))
    out.setdefault('projects', {})[name] = row['id']
    return row


def cc(tool, call, raw, output='ok', **origin):
    arguments = {'source': 'claude', 'tool': tool, 'input': raw}
    for key in ('old_string', 'new_string', 'content'):
        if isinstance(raw.get(key), str):
            arguments.setdefault('lines', {})[key] = raw[key].count('\n') + 1
    return {'name': 'cc·' + tool, 'call_id': 'cc-' + call, 'status': 'complete', 'arguments': arguments,
            'result': {'ok': True, 'result': {'source': 'claude', 'output': output}}, **origin}


ANSWER = '''## 第 {n} 轮结论

已核对 `static/app.js` 与 `server.py` 中的相关路径，结论如下：

1. 渲染入口在 `renderMessages`，流式事件经 `pollRun` 合并；
2. 侧栏在每次运行状态变化时刷新；
3. 需要补一项回归测试。

| 项目 | 现状 | 建议 |
|---|---|---|
| 侧栏 | 每次全量重建 | 增量更新 |
| 工具卡片 | 状态可保留 | 保持 |

```python
def example(n):
    return sum(range(n))  # 合成示例代码
```

后续：等你确认后再改界面。'''


def assistant_turn(chat, n, tools=6, nested=True):
    store.add_message(chat['id'], 'user', f'第 {n} 个合成请求：请检查界面渲染并说明原因，包含较长的描述文字以模拟真实输入。')
    message = store.add_message(chat['id'], 'assistant', '', PROVIDER, MODEL, 'pending')
    store.save_process_segment(message['id'], 1, 1, f'先读取相关文件，确认第 {n} 轮的范围。')
    store.save_process_segment(message['id'], 2, 2, '已找到入口，接着检查调用方与测试。')
    records = []
    for i in range(tools):
        kind = i % 4
        if kind == 0:
            records.append(cc('Read', f'{n}-r{i}', {'file_path': f'D:/project/static/app_{i}.js', 'offset': 10 * i, 'limit': 80}, '第 1 行\n第 2 行'))
        elif kind == 1:
            records.append(cc('Bash', f'{n}-b{i}', {'command': f'python -m unittest tests.test_case_{i}', 'description': f'Run test group {i}'}, 'Ran 12 tests\nOK'))
        elif kind == 2:
            records.append(cc('Grep', f'{n}-g{i}', {'pattern': 'renderTools', 'path': 'D:/project/static'}, 'app.js:652'))
        else:
            records.append(cc('Edit', f'{n}-e{i}', {'file_path': 'D:/project/static/style.css', 'old_string': '.a{}\n.b{}', 'new_string': '.a{color:red}\n.b{}\n.c{}'}))
    if nested:
        agent = cc('Agent', f'{n}-a', {'description': 'Audit render paths', 'subagent_type': 'Explore', 'prompt': '合成子代理说明'})
        agent['target_agent_label'] = 'Explore · Audit render paths'
        records.append(agent)
        for j in range(5):
            records.append(cc('Grep' if j % 2 else 'Read', f'{n}-a{j}', {'pattern': f'pattern{j}', 'file_path': f'D:/project/x{j}.js'} if j % 2 == 0 else {'pattern': f'pattern{j}', 'path': 'D:/project'},
                              parent_call_id='cc-' + f'{n}-a', agent_id='agent-' + str(n), agent_label='Explore · Audit render paths'))
    store.save_tools(message['id'], records)
    store.update_message(message['id'], ANSWER.format(n=n), 'complete')
    return message


main = project('工作台改进')
long_chat = store.create_chat(main['id'], PROVIDER, MODEL, '界面渲染稳定性排查（长对话）')
for n in range(1, 13):
    assistant_turn(long_chat, n, tools=6 + (n % 3) * 4, nested=n % 2 == 0)
out['long_chat'] = long_chat['id']

for n in range(1, 24):
    chat = store.create_chat(main['id'], PROVIDER if n % 3 else 'api_fixture', MODEL, f'合成会话 {n:02d}：' + '较长的标题用于检查截断' * (n % 2))
    store.add_message(chat['id'], 'user', f'合成问题 {n}')
    store.add_message(chat['id'], 'assistant', f'合成回答 {n}', PROVIDER if n % 3 else 'api_fixture', MODEL, 'complete')
    out['chats'][str(n)] = chat['id']
store.save_draft(main['id'], out['chats']['3'], '写到一半的草稿，用于侧栏草稿标记。')

daily = project('日常对话')
for n in range(1, 4):
    chat = store.create_chat(daily['id'], 'api_fixture', MODEL, f'日常 {n}')
    store.add_message(chat['id'], 'user', '你好')
    store.add_message(chat['id'], 'assistant', '你好！', 'api_fixture', MODEL, 'complete')

# Work goals: the long chat belongs to a goal with a plan and a closeout waiting on the user.
org, tree = store.organization, store.work_tree


def goal(chat_id, title, workstream, steps, closeout=None):
    item = org.create({'project_id': main['id'], 'title': title})
    org.chat({'id': item['id'], 'revision': item['revision'], 'chat_id': chat_id, 'primary': True})
    with org.connection() as db:
        revision = org.row(db, item['id'])['revision']
    tree.move_goal({'id': item['id'], 'revision': revision, 'workstream': workstream})
    tree.set_plan(item['id'], steps)
    if closeout:
        message = store.add_message(chat_id, 'assistant', '', PROVIDER, MODEL, 'pending')
        native = SimpleNamespace(store=store, project_id=main['id'], chat_id=chat_id, assistant_message_id=message['id'],
                                 provider=PROVIDER, model=MODEL, run_id='seed', mode='full', delegated=False, request={})
        session_closeout.call(native, {'category': 'code', **closeout})
        store.update_message(message['id'], '已登记收尾。', 'complete')
    return item


goal(long_chat['id'], '界面稳定性', 'UI 与交互', [{'title': '测量', 'status': 'done'}, {'title': '修复', 'status': 'active'}, {'title': '验收', 'status': 'pending'}],
     {'summary': '定位到三处重渲染', 'changes': ['static/app.js'], 'pending': ['重开工作台后验收'], 'next_action': '修复侧栏重建'})
goal(out['chats']['1'], '补充带图', 'CLI 接入', [{'title': '实现', 'status': 'done'}, {'title': '验收', 'status': 'done'}],
     {'summary': '四个 CLI 支持', 'changes': ['cli_claude.py'], 'checks': [{'status': 'passed', 'summary': 'unit OK'}]})
goal(out['chats']['2'], '工作树', 'UI 与交互', [{'title': '设计', 'status': 'done'}, {'title': '画布', 'status': 'pending'}])
print(json.dumps(out, ensure_ascii=False))
