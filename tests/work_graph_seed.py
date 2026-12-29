"""Seed for tests/work_map_ui.test.cjs: one content tree fed from two projects, plus an unfiled closeout.

Usage: work_graph_seed.py DATA_DIR [--backlog] [--history]. Prints ids as JSON. Synthetic data only.
"""
import hashlib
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
    if '--versions' in sys.argv:
        folder = data / 'projects' / folder.name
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
    if '--versions' in sys.argv and payload.get('limitations'):
        store.save_tools(message_id,[{'name':'run_command','arguments':{'verify_paths':['other.txt']},
            'call_id':'mismatch','status':'complete','result':{'ok':True,'result':{'exit_code':0,
            'launch_context':dict(workspace=proj['path'],cwd=proj['path'],development_copy_id='',semantics='launch_only')}}}])
        payload['checks'].append(dict(status='passed',summary='没有对应的目标',message_id=message_id,
                                      call_id='mismatch',path='artifact.txt',test_dir='.'))
    result = session_closeout.call(ctx, {'category': 'code', **payload})
    store.update_message(message_id, '已收尾。', 'complete')
    return result


a, b = project('项目甲'), project('项目乙')
map_chat = chat(a, '做工作地图')
ctx, message_id = native(a, map_chat)
plugin_session.organize(ctx, {'work_path': '工作台/界面/工作地图', 'plan': [
    {'title': '数据模型', 'status': 'done'}, {'title': '画布', 'status': 'done'}, {'title': '验收', 'status': 'active'}]})
store.update_message(message_id, '已写计划。', 'complete')
version = {}
if '--versions' in sys.argv:
    file = Path(a['path']) / 'artifact.txt'
    file.write_bytes(b'first edition')
    version = dict(waiting_for='external', limitations=['只覆盖合成样本'],
                   checks=[dict(status='passed', summary='检查首版', path=file.name,
                                sha256=hashlib.sha256(file.read_bytes()).hexdigest(), test_dir='.')])
closeout(a, map_chat, summary='工作地图改为按内容生长', changes=['work_graph.py'], pending=['重开工作台后验收'], next_action='重开后看地图', **version)
# The same work continued in the wrong project: still the same node.
wrong = chat(b, '误开在项目乙')
closeout(b, wrong, summary='补了合并功能', changes=['work_graph.py'], pending=['重开工作台后验收'], work_path='工作台/界面/工作地图')
buttons = chat(a, '整理按钮')
closeout(a, buttons, summary='按钮收进菜单', changes=['app.js'], checks=[{'status': 'passed', 'summary': 'ui OK'}], work_path='工作台/界面/按钮整理')
cat = chat(b, '桌宠人格')
closeout(b, cat, summary='人格底本', work_path='桌宠/人格设定')
stray = chat(b, '没说属于哪项')
closeout(b, stray, summary='查了一个问题，需要确认方向', pending=['确认方向'])
if '--backlog' in sys.argv:
    # More than one API page and more than one cardful. The first entry is also older than the old age cutoff.
    with store.organization.connection(True) as db:
        db.execute("UPDATE task_closeouts SET created_at='2021-01-01T00:00:00+00:00' WHERE chat_id=?", (stray['id'],))
    ctx, message_id = native(b, stray)
    for index in range(64):
        session_closeout.call(ctx, {'category': 'analysis', 'summary': f'积压记录 {index}', 'pending': ['待确认']})
    store.update_message(message_id, '已批量记录。', 'complete')
if '--history' in sys.argv:
    # More than one page even with 项目甲 selected. 项目乙 fits on a single page.
    path = '工作台/界面/工作地图'
    history = out['history'] = {
        'chats': {'项目甲': ['做工作地图'], '项目乙': ['误开在项目乙']},
        'contributions': {'项目甲': ['工作地图改为按内容生长'], '项目乙': ['补了合并功能']},
        'marker': '潮汐刻度复查',
    }
    for index in range(32):
        proj, name = (b, '项目乙') if index % 3 == 1 else (a, '项目甲')
        title = f'{name} · 第{index + 1:02}轮校对'
        summary = f'{name}第{index + 1:02}次复测完成'
        closeout(proj, chat(proj, title), summary=summary, changes=['work_map.js'], work_path=path)
        history['chats'][name].append(title)
        history['contributions'][name].append(summary)
    history['steps'] = [history['marker'] if i == 93 else f'校对界面第{i:02}项' for i in range(1, 97)]
    plan = [{'title': title, 'status': 'done' if i < 36 else 'active' if i == 36 else 'pending'}
            for i, title in enumerate(history['steps'])]
    store.work_graph.set_plan_for_chat(a['id'], map_chat['id'], plan, work_path=path)
    # The leaf names intentionally repeat under different parents. Pure work
    # nodes do not belong to either project unless linked to a chat or record.
    categories = ['工作台', '桌宠', '论文', '配乐', '实验', '工具箱', '图书馆']
    stages = ['素材收集', '资料整理', '版本比较', '交付检查']
    tasks = ['检查目录', '更新索引', '标注来源', '核对引用', '比对差异', '复查结果', '整理清单']
    followups = []
    with store.organization.connection(True) as db:
        for category in categories:
            for stage in stages:
                for task in tasks:
                    row = store.work_graph.resolve(db, '/'.join((category, stage, task)), origin='user')
                    if stage == stages[0] and task in tasks[:2]:
                        followups.append((row['id'], row['revision'], task == tasks[0]))
    for identity, revision, blocked in followups:
        changes = ({'state': 'blocked', 'next_action': '补齐缺失资料'} if blocked else
                   {'state': 'waiting', 'waiting_on': '确认目录版本'})
        store.work_graph.update({'id': identity, 'revision': revision, **changes})
    # Keep a dozen real root paths visible in a narrow overview. One helper
    # has both a legacy wait and a higher-priority verification issue.
    for category in ('笔记', '导出', '绘图', '检查'):
        store.work_graph.create({'path': category + '/仅手工登记'})
        categories.append(category)
    aux = store.auxiliary_project(a['id'], '独立审阅')
    closeout(aux, chat(aux, '辅助校稿'), work_path='校稿/复核版次', summary='待复验的旧稿',
             pending=['确认受测版次'], checks=[{'status':'not_run','summary':'未在另一工作区运行'}])
    categories.append('校稿')
    graph = store.work_graph.graph()
    history['categories'] = categories
    history['node_count'] = len(graph['nodes'])
    history['inbox'] = {kind: sum(r['attention'] == kind for r in graph['inbox']) for kind in ('blocked', 'you')}
with store.organization.connection() as db:
    for path in ('工作台/界面/工作地图', '工作台/界面/按钮整理', '桌宠/人格设定', '工作台'):
        out.setdefault('nodes', {})[path] = store.work_graph.resolve(db, path, create=False)['id']
print(json.dumps(out, ensure_ascii=False))
