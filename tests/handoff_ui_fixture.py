"""Create an isolated synthetic chat and note for the browser acceptance test."""
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from store import Store
from long_memory import LongMemory

root=Path(sys.argv[1]);(root/'project').mkdir(exist_ok=True)
store=Store(root)
project=store.add_project('接续合成测试',root/'project')
chat=store.create_chat(project['id'],'fixture','gpt-fixture',title='接续验收')
for index in range(5):
    store.add_message(chat['id'],'user',f'Synthetic human task {index}: preserve inputs and verify local changes.','fixture','gpt-fixture')
    store.add_message(chat['id'],'assistant',f'Progress item {index}. '+('Synthetic public evidence, no secrets. '*200),'fixture','gpt-fixture')
memory=LongMemory(store)
note=memory.save_note(project['id'],'fixture','gpt-fixture','model','待确认端口','Synthetic service port is 4312.','Synthetic source',actor='auto')
print(json.dumps({'project_id':project['id'],'chat_id':chat['id'],'note_id':note['id']},ensure_ascii=False))
