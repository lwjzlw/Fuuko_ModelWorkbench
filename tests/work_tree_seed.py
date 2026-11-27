"""Seed a synthetic data dir for tests/work_tree_ui.test.cjs. Usage: work_tree_seed.py DATA_DIR PROJECT_DIR"""
import json
from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from store import Store
import session_closeout

data, project_dir = Path(sys.argv[1]), Path(sys.argv[2])
store = Store(data)
project = store.add_project('工作树验证', str(project_dir))
org, tree = store.organization, store.work_tree
out = {'project_id': project['id'], 'goals': {}}


def goal(title, **fields):
    chat = store.create_chat(project['id'], 'api_fixture', 'fixture-model', title)
    store.add_message(chat['id'], 'user', '合成请求：' + title)
    item = org.create({'project_id': project['id'], 'title': title, **fields})
    org.chat({'id': item['id'], 'revision': item['revision'], 'chat_id': chat['id'], 'primary': True})
    out['goals'][title] = {'id': item['id'], 'chat_id': chat['id']}
    return item, chat


def closeout(chat, **payload):
    message = store.add_message(chat['id'], 'assistant', '', 'api_fixture', 'fixture-model', 'pending')
    native = SimpleNamespace(store=store, project_id=project['id'], chat_id=chat['id'], assistant_message_id=message['id'],
                             provider='api_fixture', model='fixture-model', run_id='run', mode='full', delegated=False, request={})
    session_closeout.call(native, {'category': 'code', **payload})


item, chat = goal('agy 图片支持')
with org.connection() as db:
    revision = org.row(db, item['id'])['revision']
tree.move_goal({'id': item['id'], 'revision': revision, 'workstream': 'CLI 接入'})
tree.set_plan(item['id'], [{'title': '调查拦截点', 'status': 'done'}, {'title': 'ACP 发原图', 'status': 'done'}, {'title': '界面验收', 'status': 'active'}])
closeout(chat, summary='原图经 ACP 发送，真实识图通过', changes=['cli_agy_acp.py'], pending=['重开工作台后发图验收'], next_action='重开后在 agy 聊天发图')

item2, chat2 = goal('子代理显示')
with org.connection() as db:
    revision = org.row(db, item2['id'])['revision']
tree.move_goal({'id': item2['id'], 'revision': revision, 'workstream': 'CLI 接入'})
closeout(chat2, summary='工具卡片嵌套显示子代理', changes=['static/app.js'], checks=[{'status': 'passed', 'summary': 'tool_views_ui OK'}])

goal('随便问问')  # auto-created, never substantive → "只聊过" group
(project_dir / 'status').mkdir(parents=True, exist_ok=True)
(project_dir / 'status' / 'work_items.json').write_text(json.dumps({'work_items': [
    {'id': 'X-1', 'title': '文档读取', 'workstream': '文档与本机工具'}]}, ensure_ascii=False), encoding='utf-8')
print(json.dumps(out, ensure_ascii=False))
