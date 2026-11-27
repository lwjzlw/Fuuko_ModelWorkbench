"""Real host processes recover an unaccepted candidate without auto-adoption."""
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import server
from dev_copy import DevCopies

SCRIPT = r'''import sys,json
from pathlib import Path
sys.path.insert(0,ROOT_PATH)
import mw_paths  # noqa: E402,F401  (module folders under src/)
from delegation_client import call
from native_tools import NativeTools
import local_settings
def emit(kind,**values):print(json.dumps(dict(type=kind,**values)),flush=True)
request=json.load(sys.stdin)
local_settings.tool_services_dir=lambda data:Path(request['data_dir'])/'test-services'
tools=NativeTools(request)
try:
    if request.get('delegation_depth'):
        if 'RECOVER_CANDIDATE' in request['messages'][0]['content']:
            note=request['turn_context']
            refs=json.loads(note.split('[宿主提供的未验收修订材料]\n')[1].splitlines()[-1])
            manifest_read=tools.read_file(refs['manifest_path'])
            assert manifest_read['file_sha256']==refs['manifest_sha256']
            manifest=json.loads(manifest_read['content'])
            item=manifest['files'][0]
            material=tools.read_file(item['material_path'])
            assert material['file_sha256']==item['sha256']
            before=tools.read_file('amount.txt')
            assert before['content']=='parent updated',before
            assert tools.read_file('sibling.txt')['content']=='peer updated'
            tools.write_file('amount.txt',before['content']+'\n'+material['content'],expected_sha256=before['file_sha256'])
            assert tools.read_file('amount.txt')['content']=='parent updated\nretained candidate'
            emit('result',text='REVISED_FROM_EXPLICITLY_READ_MATERIAL',steps=2)
        else:
            before=tools.read_file('amount.txt')
            tools.write_file('amount.txt','retained candidate',expected_sha256=before['file_sha256'])
            emit('error',text='Synthetic step limit after useful candidate edit',code='step_limit',stage='execution')
    else:
        first=call(request,emit,'delegate_task',{'task':'Update amount.txt only','scope':['amount.txt'],'max_steps':2,'timeout_seconds':30},'initial',1)
        assert first['status']=='budget_exhausted',first
        before=tools.read_file('amount.txt');assert before['content']=='original',before
        tools.write_file('amount.txt','parent updated',expected_sha256=before['file_sha256'])
        peer=tools.read_file('sibling.txt')
        tools.write_file('sibling.txt','peer updated',expected_sha256=peer['file_sha256'])
        call(request,emit,'delegation_review',{'delegation_id':first['id'],'result_sha256':first['sha256'],'verdict':'needs_revision','note':'Recover useful retained edit after reading current files','evidence_call_ids':[]},'review',2)
        revised=call(request,emit,'delegation_revise',{'delegation_id':first['id'],'result_sha256':first['sha256'],'feedback':'RECOVER_CANDIDATE','max_steps':2,'timeout_seconds':30},'revision',3)
        current=tools.read_file('amount.txt')
        assert current['content']=='parent updated\nretained candidate',current
        assert tools.read_file('sibling.txt')['content']=='peer updated'
        payload={'ok':True,'result':current}
        tools.record_tool_receipt('read_file',{'path':'amount.txt'},payload,'verify-current')
        emit('tool',name='read_file',arguments={'path':'amount.txt'},call_id='verify-current',status='complete',result=payload)
        call(request,emit,'delegation_review',{'delegation_id':revised['id'],'result_sha256':revised['sha256'],'verdict':'accepted','note':'Parent verified current combined text','evidence_call_ids':['verify-current']},'accept',4)
        emit('result',text=json.dumps({'initial':first['id'],'revision':revised['id']}),steps=4)
except Exception:
    import traceback
    emit('error',text=traceback.format_exc(),code='fixture_failed',stage='execution')
    raise
finally:tools.close()
'''.replace('ROOT_PATH', repr(str(ROOT)))


class RecoveryProcessTests(unittest.TestCase):
    def test_failed_copy_material_is_explicitly_read_and_current_peer_edits_survive(self):
        with tempfile.TemporaryDirectory(prefix='recovery-process-') as temp:
            root=Path(temp); project=root/'project'; project.mkdir()
            (project/'amount.txt').write_text('original',encoding='utf-8')
            (project/'sibling.txt').write_text('peer original',encoding='utf-8')
            worker=root/'synthetic_worker.py';worker.write_text(SCRIPT,encoding='utf-8')
            app=server.Workbench(root/'data',worker=worker);app.provider=lambda *args:None
            try:
                registered=app.store.add_project('fixture',project)
                chat=app.store.create_chat(registered['id'],'fixture','exact')
                started=app.send({'chat_id':chat['id'],'text':'Recover the synthetic candidate','provider':'fixture','model':'exact','mode':'full'})
                run=app.runs[started['run_id']];deadline=time.monotonic()+30
                while run['status']=='running' and time.monotonic()<deadline:time.sleep(.02)
                self.assertEqual(run['status'],'complete',run.get('final_content',run.get('text')))
                ids=json.loads(run['final_content'])
                first=app.delegations.store.get(ids['initial']);revised=app.delegations.store.get(ids['revision'])
                self.assertEqual(first['status'],'budget_exhausted')
                self.assertEqual(first['parent_acceptance'],'needs_revision')
                self.assertEqual(revised['status'],'returned')
                self.assertEqual(revised['parent_acceptance'],'accepted')
                new=app.runs[revised['child_run_id']];old=app.runs[first['child_run_id']]
                self.assertNotIn('_revision_materials_context',new)
                self.assertTrue(new['revision_materials']['available'],new.get('revision_materials'))
                self.assertFalse(new['revision_materials']['accepted'])
                copies=DevCopies(root/'data');old_copy=copies.get(old['dev_copy'])
                self.assertEqual(old_copy['status'],'kept')
                self.assertEqual((Path(old_copy['copy'])/'amount.txt').read_text(),'retained candidate')
                self.assertEqual((project/'amount.txt').read_text(),'parent updated\nretained candidate')
                self.assertEqual((project/'sibling.txt').read_text(),'peer updated')
                self.assertFalse((project/'work').exists())
                current_copy=copies.get(new['dev_copy'])
                self.assertTrue((Path(current_copy['copy'])/new['revision_materials']['manifest_path']).is_file())
                self.assertEqual(sum(row['allocated_steps'] for row in app.delegations.store.list_for_chat(chat['id'])),4)
            finally:
                for item in list(app.runs.values()):
                    if item['status']=='running':app.cancel(item['id'])
                app.shutdown()


if __name__ == '__main__':unittest.main()
