"""Real host/worker processes: revise a merged child without overwriting its history."""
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
        revision='REPLACE_BAD_WITH_FIXED' in request['messages'][0]['content']
        before=tools.read_file('amount.txt')
        tools.write_file('amount.txt','fixed' if revision else 'bad',expected_sha256=before['file_sha256'])
        emit('result',text='REVISED' if revision else 'INITIAL_BAD',steps=1)
    else:
        first=call(request,emit,'delegate_task',{'task':'Update amount.txt only','scope':['amount.txt'],'max_steps':2,'timeout_seconds':30},'initial',1)
        failure_args={'script':"if ((Get-Content -LiteralPath amount.txt -Raw) -ne 'fixed') { exit 1 }",'timeout':30}
        failure=tools.run_command(**failure_args)
        assert failure['exit_code']==1,failure
        failure_payload={'ok':False,'result':failure}
        tools.record_tool_receipt('run_command',failure_args,failure_payload,'failed-integration')
        emit('tool',name='run_command',arguments=failure_args,call_id='failed-integration',status='error',result=failure_payload)
        call(request,emit,'delegation_review',{'delegation_id':first['id'],'result_sha256':first['sha256'],'verdict':'needs_revision','note':'Value must be fixed','evidence_call_ids':['failed-integration']},'request-revision',2)
        args={'delegation_id':first['id'],'result_sha256':first['sha256'],'feedback':'REPLACE_BAD_WITH_FIXED','max_steps':2,'timeout_seconds':30}
        revised=call(request,emit,'delegation_revise',args,'revision',3)
        replay=call(request,emit,'delegation_revise',args,'revision',3)
        observed=tools.read_file('amount.txt')
        assert observed['content']=='fixed',observed
        tools.record_tool_receipt('read_file',{'path':'amount.txt'},{'ok':True,'result':observed},'verify-final')
        emit('tool',name='read_file',arguments={'path':'amount.txt'},call_id='verify-final',status='complete',result={'ok':True,'result':observed})
        call(request,emit,'delegation_review',{'delegation_id':revised['id'],'result_sha256':revised['sha256'],'verdict':'accepted','note':'Parent read current fixed value','evidence_call_ids':['verify-final']},'accept-revision',4)
        emit('result',text=json.dumps({'initial':first['id'],'revised':revised['id'],'replay':replay['id'],'value':observed['content']}),steps=4)
except Exception:
    import traceback
    emit('error',text=traceback.format_exc(),code='fixture_failed',stage='execution')
    raise
finally:tools.close()
'''.replace('ROOT_PATH', repr(str(ROOT)))


class RevisionProcessTests(unittest.TestCase):
    def test_real_process_revision_delivery_and_parent_acceptance(self):
        with tempfile.TemporaryDirectory(prefix='revision-process-') as temp:
            root = Path(temp); project = root/'project'; project.mkdir()
            (project/'amount.txt').write_text('original', encoding='utf-8')
            worker = root/'synthetic_worker.py'; worker.write_text(SCRIPT, encoding='utf-8')
            app = server.Workbench(root/'data', worker=worker)
            app.provider = lambda *args: None
            try:
                record = app.store.add_project('fixture',project)
                chat = app.store.create_chat(record['id'],'fixture','exact')
                started = app.send({'chat_id':chat['id'],'text':'Fix the synthetic amount','provider':'fixture','model':'exact','mode':'full'})
                run = app.runs[started['run_id']]
                deadline = time.monotonic()+30
                while run['status']=='running' and time.monotonic()<deadline: time.sleep(.02)
                self.assertEqual(run['status'],'complete',run.get('final_content',run.get('text')))
                result = json.loads(run['final_content'])
                self.assertEqual(result['replay'],result['revised'])
                self.assertEqual((project/'amount.txt').read_text(),'fixed')
                records = app.delegations.store.list_for_chat(chat['id'])
                self.assertEqual(len(records),2)
                initial = app.delegations.store.get(result['initial'])
                revision = app.delegations.store.get(result['revised'])
                self.assertEqual(initial['parent_acceptance'],'needs_revision')
                self.assertIn('INITIAL_BAD',initial['result_text'])
                self.assertEqual(revision['revision_of'],initial['id'])
                self.assertEqual(revision['parent_acceptance'],'accepted')
                self.assertNotEqual(initial['child_chat_id'],revision['child_chat_id'])
                self.assertTrue(initial['result_metadata']['revision_safe'])
                self.assertTrue(revision['result_metadata']['revision_safe'])
                self.assertEqual(sum(row['allocated_steps'] for row in records),4)
            finally:
                for item in list(app.runs.values()):
                    if item['status']=='running':app.cancel(item['id'])
                app.shutdown()


if __name__ == '__main__':unittest.main()
