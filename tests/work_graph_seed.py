"""Seed for tests/work_map_ui.test.cjs: one content tree fed from two projects, plus an unfiled closeout.

Usage: work_graph_seed.py DATA_DIR. Prints ids as JSON. Synthetic data only.
"""
import json
from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from store import Store
import plugin_session
import session_closeout

data = Path(sys.argv[1])
store = Store(data)
out = {'projects': {}, 'chats': {}}


def project(name):
    folder = data / ('p' + str(len(out['projects']) + 1))
    folder.mkdir(parents=True, exist_ok=True)
    row = store.add_project(name, str(folder))
    out['projects'][name] = row['id']
    return row


def chat(proj, title):
    row = store.create_chat(proj['id'], 'api_fixture', 'fixture-model', title)
    store.add_message(row['id'], 'user', '合成请求：' + title)
    out['chats'][title] = row['id']
    return row


def native(proj, chat_row):
    message = store.add_message(chat_row['id'], 'assistant', '', 'api_fixture', 'fixture-model', 'pending')
    return SimpleNamespace(store=store, project_id=proj['id'], chat_id=chat_row['id'], assistant_message_id=message['id'],
                           provider='api_fixture', model='fixture-model', run_id='seed', mode='full', delegated=False, request={},
                           workspace=proj['path']), message['id']


def closeout(proj, chat_row, **payload):
    ctx, message_id = native(proj, chat_row)
    result = session_closeout.call(ctx, {'category': 'code', **payload})
    store.update_message(message_id, '已收尾。', 'complete')
    return result


a, b = project('项目甲'), project('项目乙')
map_chat = chat(a, '做工作地图')
ctx, message_id = native(a, map_chat)
plugin_session.organize(ctx, {'work_path': '工作台/界面/工作地图', 'plan': [
    {'title': '数据模型', 'status': 'done'}, {'title': '画布', 'status': 'done'}, {'title': '验收', 'status': 'active'}]})
store.update_message(message_id, '已写计划。', 'complete')
closeout(a, map_chat, summary='工作地图改为按内容生长', changes=['work_graph.py'], pending=['重开工作台后验收'], next_action='重开后看地图')
# The same work continued in the wrong project: still the same node.
wrong = chat(b, '误开在项目乙')
closeout(b, wrong, summary='补了合并功能', changes=['work_graph.py'], pending=['重开工作台后验收'], work_path='工作台/界面/工作地图')
buttons = chat(a, '整理按钮')
closeout(a, buttons, summary='按钮收进菜单', changes=['app.js'], checks=[{'status': 'passed', 'summary': 'ui OK'}], work_path='工作台/界面/按钮整理')
cat = chat(b, '桌宠人格')
closeout(b, cat, summary='人格底本', work_path='桌宠/人格设定')
stray = chat(b, '没说属于哪项')
closeout(b, stray, summary='查了一个问题，需要确认方向', pending=['确认方向'])
with store.organization.connection() as db:
    for path in ('工作台/界面/工作地图', '工作台/界面/按钮整理', '桌宠/人格设定', '工作台'):
        out.setdefault('nodes', {})[path] = store.work_graph.resolve(db, path, create=False)['id']
print(json.dumps(out, ensure_ascii=False))
