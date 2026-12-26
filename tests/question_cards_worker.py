"""Offline Claude control request through the production host, followed by one MW optional question."""
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: F401
from cli_claude import _Host
from worker import Inbox, ask_user, emit

request = json.load(sys.stdin)
inbox = Inbox(request)
host = _Host(emit, inbox, request['mode'], {'approval': 'deny'})
payload = {'questions': [{'header': '定稿', 'question': '保留哪些配色？请对照 [说明](说明.md) 与图片。', 'multiSelect': True,
                          'options': [{'label': '海蓝, 浅色', 'description': '偏冷', 'preview': 'a.png'},
                                      {'label': '夕阳', 'description': '偏暖', 'preview': 'b.png'},
                                      {'label': '松绿', 'description': '低饱和', 'preview': 'c.png'}]}]}
response = host._questions(payload)
assert response['updatedInput']['answers'] == {'保留哪些配色？请对照 [说明](说明.md) 与图片。': '海蓝, 浅色, 松绿, 再看一版灰色'}
args = {'question':'要另存哪个格式？', 'options':['PNG','JPEG'], 'required':False, 'allow_custom':False}
res = ask_user(inbox, 'optional', args)
assert res['skipped'] and res['answer'] == ''
emit('tool', name='ask_user', call_id='optional', status='complete', arguments=args, result={'ok':True,'result':res})
emit('result', text='已收到两次回答。', steps=2)
