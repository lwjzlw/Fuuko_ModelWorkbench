import contextlib
import base64
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid
from types import SimpleNamespace
from unittest import mock

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(APP))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import native_tools
import attachments as attachment_module
import worker
import store as store_module
from store import Store


class NativeAgentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='native-test-',dir=Path(__file__).parent)
        self.root = Path(self.temp.name)
        self.project = self.root/'project'
        self.project.mkdir()
        self.data = self.root/'data'
        self.store = Store(self.data)
        project = self.store.add_project('Test',str(self.project))
        chat = self.store.create_chat(project['id'],'fixture','model-a')
        message = self.store.add_message(chat['id'],'user','请记住：所有模型共用项目约定是使用 pytest 做测试。')
        self.request = worker.checked_request({'provider':'fixture','model':'model-a','workspace':str(self.project),
            'data_dir':str(self.data),'run_id':'offline-run','project_id':project['id'],'chat_id':chat['id'],
            'source_message_id':message['id'],'messages':[{'role':'user','content':message['content']}],
            'system':'不要声称已读取项目目录中的文件。','mode':'full'})
        self.events = []
        self.tools = native_tools.NativeTools(self.request,emit=lambda kind,**values:self.events.append({'type':kind,**values}))

    def tearDown(self):
        self.temp.cleanup()

    def test_unlimited_default_survives_long_model_wait_then_runs_tool(self):
        self.assertEqual(self.request['timeout'],0)
        elapsed=[0]
        (self.project/'long-wait.txt').write_text('still needed after model thinking',encoding='utf-8')
        class SlowSession:
            def __init__(self,**kwargs): self.steps=0
            def step(self,tool_results=None):
                self.steps+=1
                elapsed[0]+=3600
                if self.steps==1:
                    return {'calls':[{'id':'after-wait','name':'read_file','arguments':{'path':'long-wait.txt'}}]}
                assert tool_results and 'still needed' in tool_results[0]['content']
                return {'text':'Completed after a simulated long wait.','calls':[]}
        with mock.patch.object(worker.transport,'configure'),contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(worker.run(self.request,session_factory=SlowSession,clock=lambda:elapsed[0]),0)
        limited={**self.request,'timeout':45}; elapsed[0]=0
        with mock.patch.object(worker.transport,'configure'),contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(native_tools.ToolError) as caught:
                worker.run(limited,session_factory=SlowSession,clock=lambda:elapsed[0])
        self.assertEqual(caught.exception.code,'task_timeout')

    def test_main_only_arms_task_watchdog_for_explicit_limit(self):
        for seconds in (0,45):
            request={**self.request,'timeout':seconds}
            incoming=SimpleNamespace(buffer=io.BytesIO(json.dumps(request).encode('utf-8')))
            with mock.patch.object(worker.sys,'stdin',incoming),mock.patch.object(worker,'run',return_value=0),mock.patch.object(worker.threading,'Timer') as timer:
                self.assertEqual(worker.main(),0)
                if seconds:
                    self.assertEqual(timer.call_args.args[0],45)
                    timer.return_value.start.assert_called_once()
                    timer.return_value.cancel.assert_called_once()
                else:
                    timer.assert_not_called()
        for value in (-1,True,1,29,7201):
            with self.subTest(value=value),self.assertRaises(native_tools.ToolError):
                worker.checked_request({**self.request,'timeout':value})

    def test_mode_boundaries_and_private_paths(self):
        (self.root/'outside.txt').write_text('outside',encoding='utf-8')
        read = native_tools.NativeTools({**self.request,'mode':'read'})
        with self.assertRaises(native_tools.ToolError):
            read.call('read_file',{'path':'../outside.txt'})
        with self.assertRaises(native_tools.ToolError):
            read.call('write_file',{'path':'x','content':'x'})
        self.assertEqual(self.tools.call('read_file',{'path':'../outside.txt'})['content'],'outside')
        (self.project/'.env.example').write_text('EXAMPLE_SETTING=demo',encoding='utf-8')
        self.assertEqual(self.tools.call('read_file',{'path':'.env.example'})['content'],'EXAMPLE_SETTING=demo')
        for path in ('.env','.ssh/config',str(self.data/'providers.json')):
            with self.assertRaises(native_tools.ToolError):
                self.tools.call('read_file',{'path':path})
        chat = native_tools.NativeTools({**self.request,'mode':'chat'})
        self.assertEqual({x['name'] for x in chat.schemas},{'memory_read','memory_write','memory_search','memory_get','memory_note_write',
            'history_evidence','history_evidence_find','task_state_read','task_state_update','todo_write'})

    def test_write_backup_and_exact_edit_conflict(self):
        target = self.project/'notes.txt'
        target.write_text('original contents',encoding='utf-8')
        receipt = self.tools.call('write_file',{'path':'notes.txt','content':'replacement'})
        self.assertEqual(Path(receipt['backup']).read_text(encoding='utf-8'),'original contents')
        self.assertEqual(target.read_text(),'replacement')
        with self.assertRaises(native_tools.ToolError):
            self.tools.call('edit_file',{'path':'notes.txt','old_text':'does not exist','new_text':'bad'})
        self.assertEqual(target.read_text(),'replacement')
        changed = self.tools.call('edit_file',{'path':'notes.txt','old_text':'replacement','new_text':'edited'})
        self.assertEqual(target.read_text(),'edited')
        self.assertEqual(Path(changed['backup']).read_text(),'replacement')

    def test_read_search_bounds(self):
        (self.project/'read.txt').write_text('needle\nsecond needle\n',encoding='utf-8')
        result = self.tools.call('read_file',{'path':'read.txt','max_bytes':6})
        self.assertTrue(result['truncated'])
        self.assertEqual(result['content'],'needle')
        (self.project/'.private').mkdir()
        (self.project/'.private'/'hidden.txt').write_text('needle secret',encoding='utf-8')
        found = self.tools.call('search_text',{'path':'.','text':'needle','max_results':1})
        self.assertEqual(len(found['matches']),1)
        self.assertTrue(found['truncated'])
        self.assertNotIn('.private',found['matches'][0]['path'])
        with self.assertRaises(native_tools.ToolError):
            self.tools.call('fetch_url',{'url':'https://example.invalid/?api_key=FAKE-NO-NETWORK'})

    def test_model_memory_history_restore_and_isolation(self):
        first = self.tools.call('memory_write',{'content':'用户偏好精简答复。','reason':'用户明确偏好。'})
        self.tools.call('memory_write',{'content':'项目入口为 app.py。','reason':'本轮确认。'})
        history = self.store.memory_history(self.request['project_id'],'fixture','model-a','model')
        self.assertEqual(len(history),3)
        self.assertEqual(history[0]['actor'],'model')
        self.assertEqual(history[0]['source_message_id'],self.request['source_message_id'])
        self.assertEqual(self.store.memories(self.request['project_id'],'fixture','model-b')['model'],'')
        restored = self.store.restore_memory(first['revision_id'])
        self.assertEqual(restored['content'],'用户偏好精简答复。')
        self.assertEqual(len(self.events),2)
        self.assertEqual(self.events[0]['type'],'memory')

    def test_shared_memory_evidence_and_secret_rejection(self):
        with self.assertRaises(native_tools.ToolError):
            self.tools.call('memory_write',{'scope':'project','content':'pytest','reason':'guessed'})
        result = self.tools.call('memory_write',{'scope':'project','content':'项目使用 pytest。','reason':'用户指定共用约定。',
            'shared_basis':'explicit_user_request','evidence':'所有模型共用项目约定是使用 pytest 做测试'})
        self.assertEqual(result['scope'],'project')
        with self.assertRaises(native_tools.ToolError):
            self.tools.call('memory_write',{'content':'sk-FAKESECRETSTRING123456789','reason':'bad'})
        self.assertEqual(self.store.memories(self.request['project_id'],'fixture','model-a')['model'],'')

    def test_project_archive_and_tool_results_compatible(self):
        row = self.store.update_project(self.request['project_id'],name='Renamed',archived=True)
        self.assertTrue(row['archived'])
        self.assertEqual(self.store.projects()[0]['name'],'Renamed')
        msg = self.store.add_message(self.request['chat_id'],'assistant','done')
        saved = self.store.save_tools(msg['id'],[{'name':'read_file','arguments':{'path':'a'},'result':{'ok':True},'status':'complete','call_id':'x'}])
        self.assertTrue(saved[0]['result']['ok'])
        many = [{'name':'read_file','arguments':{'path':'a'},'result':{'text':'x'*49000},'status':'complete','call_id':str(i)} for i in range(20)]
        self.assertEqual(len(self.store.save_tools(msg['id'],many)),20)
        self.store.save_memory(self.request['project_id'],'fixture','model-a','model','legacy five argument call')
        self.assertEqual(self.store.memories(self.request['project_id'],'fixture','model-a')['model'],'legacy five argument call')

    def test_offline_tool_loop_and_memory(self):
        answers = [
            {'text':'I will save a note.','calls':[{'id':'m1','name':'memory_write','arguments':{'content':'偏好中文。','reason':'用户对话使用中文。'}}],'usage':{'input_tokens':2},'returned_model':'fixture'},
            {'text':'Saved.','calls':[],'usage':{'output_tokens':3},'returned_model':'fixture','status':'complete'}]
        received = []
        class FakeSession:
            def __init__(self,**kwargs):
                self.kwargs=kwargs
            def step(self,tool_results=None):
                received.append(tool_results)
                return answers.pop(0)
        with mock.patch.object(worker.transport,'configure'),contextlib.redirect_stdout(io.StringIO()) as capture:
            code = worker.run(self.request,session_factory=FakeSession)
        events = [json.loads(line) for line in capture.getvalue().splitlines()]
        self.assertEqual(code,0)
        self.assertEqual(events[-1]['text'],'Saved.')
        self.assertEqual(events[-1]['usage'],{'input_tokens':2,'output_tokens':3})
        self.assertEqual(received[1][0]['id'],'m1')
        self.assertTrue(any(item['type']=='memory' for item in events))
        self.assertFalse(any('Kimi' in str(item) or 'WSL' in str(item) for item in events))

    def test_repeated_tool_errors_continue_until_task_budget(self):
        class FakeSession:
            def __init__(self,**kwargs): pass
            def step(self,tool_results=None):
                return {'calls':[{'id':'bad','name':'read_file','arguments':{'path':'missing.txt'}}]}
        with mock.patch.object(worker.transport,'configure'),contextlib.redirect_stdout(io.StringIO()) as capture:
            with self.assertRaises(native_tools.ToolError) as error:
                worker.run({**self.request, 'max_steps':5},session_factory=FakeSession)
        self.assertEqual(error.exception.code,'step_limit')
        events = [json.loads(line) for line in capture.getvalue().splitlines()]
        self.assertEqual(len([e for e in events if e.get('status')=='error']),5)

    def test_chat_does_not_read_project_and_missing_directory_is_valid(self):
        request = {**self.request,'mode':'chat','workspace':str(self.root/'absent-project')}
        tools = native_tools.NativeTools(request)
        with mock.patch.object(Path,'read_text',side_effect=AssertionError('Chat read a project file')):
            prompt = worker.system_prompt(request,tools)
        self.assertIn('纯聊天模式',prompt)

    def test_truncated_response_does_not_execute_tool(self):
        class FakeSession:
            def __init__(self,**kwargs): pass
            def step(self,tool_results=None):
                return {'text':'partial','stop_reason':'max_tokens','calls':[{'id':'w','name':'write_file','arguments':{'path':'never.txt','content':'bad'}}]}
        with mock.patch.object(worker.transport,'configure'),contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(native_tools.ToolError) as error:
                worker.run(self.request,session_factory=FakeSession)
        self.assertEqual(error.exception.code,'incomplete')
        self.assertFalse((self.project/'never.txt').exists())

    def native_state(self, reasoning='PRIVATE_NATIVE_REASONING'):
        return {'provider':'fixture','model':'model-a','protocol':'chat_completions','base_url':'https://synthetic.invalid',
                'trace':[{'role':'assistant','content':None,'reasoning_content':reasoning,
                          'tool_calls':[{'id':'call_1','type':'function','function':{'name':'read_file','arguments':'{"path":"read.txt"}'}}]},
                         {'role':'tool','tool_call_id':'call_1','content':'synthetic tool receipt'},
                         {'role':'assistant','content':'done','reasoning_content':'PRIVATE_FINAL_REASONING'}]}

    def save_native_turn(self, state=None):
        message=self.store.add_message(self.request['chat_id'],'assistant','done',provider='fixture',model='model-a')
        self.store.save_native_state(message['id'],state or self.native_state())
        return message

    def test_native_context_index_identity_and_ui_privacy(self):
        self.save_native_turn()
        self.store.add_message(self.request['chat_id'],'user','Please continue.')
        context=self.store.build_context(self.request['chat_id'],'fixture','model-a')
        self.assertEqual(context['native_turns'][0]['index'],1)
        self.assertEqual(context['native_turns'][0]['trace'],self.native_state()['trace'])
        self.assertNotIn('PRIVATE_NATIVE_REASONING',json.dumps(self.store.get_chat(self.request['chat_id'])))
        self.assertEqual(self.store.build_context(self.request['chat_id'],'fixture','model-b')['native_turns'],[])
        self.assertEqual(self.store.build_context(self.request['chat_id'],'other-provider','model-a')['native_turns'],[])

    def test_native_budget_tiny_omits_and_larger_summarizes_and_reindexes(self):
        self.save_native_turn(self.native_state('r'*7000))
        self.store.add_message(self.request['chat_id'],'user','Next task.')
        limit=len(store_module.BASE_SYSTEM)+len('Next task.')+20
        context=self.store.build_context(self.request['chat_id'],'fixture','model-a',limit_chars=limit)
        self.assertEqual(context['messages'],[{'role':'user','content':'Next task.'}])
        self.assertEqual(context['native_turns'],[])
        self.assertEqual(context['omitted_messages'],2)
        # With room for an evidence summary, the older pair survives without
        # private reasoning and the next complete native turn is reindexed.
        self.save_native_turn()
        self.store.add_message(self.request['chat_id'],'user','Third task.')
        context=self.store.build_context(self.request['chat_id'],'fixture','model-a',limit_chars=2000)
        self.assertEqual(context['native_turns'][0]['index'],3)
        self.assertIn('原生轨迹因预算未重放',context['messages'][1]['content'])
        self.assertNotIn('r'*7000,context['messages'][1]['content'])
        self.assertEqual(context['messages'][2]['content'],'Next task.')
        self.assertEqual(len(context['native_turns']),1)

    def test_native_invalid_pairs_binding_bytes_and_corruption_are_errors(self):
        message=self.store.add_message(self.request['chat_id'],'assistant','done',provider='fixture',model='model-a')
        bad=self.native_state(); bad['trace'][1]['tool_call_id']='wrong'
        with self.assertRaises(ValueError): self.store.save_native_state(message['id'],bad)
        bad=self.native_state(); bad['model']='model-b'
        with self.assertRaises(ValueError): self.store.save_native_state(message['id'],bad)
        with mock.patch.object(store_module,'MAX_NATIVE_BYTES',100):
            with self.assertRaises(ValueError): self.store.save_native_state(message['id'],self.native_state())
        self.store.save_native_state(message['id'],self.native_state())
        self.store.add_message(self.request['chat_id'],'user','Next.')
        with self.store._connection() as db:
            db.execute('UPDATE message_native SET payload=? WHERE message_id=?',('{malformed',message['id']))
        with self.assertRaises(ValueError): self.store.build_context(self.request['chat_id'],'fixture','model-a')

    def test_worker_and_real_transport_roundtrip_preserves_raw_reasoning(self):
        (self.project/'read.txt').write_text('fixture read result',encoding='utf-8')
        first=self.native_state()['trace'][0]
        final=self.native_state()['trace'][-1]
        responses=[('json',{'model':'model-a','choices':[{'message':first,'finish_reason':'tool_calls'}]}),
                   ('json',{'model':'model-a','choices':[{'message':final,'finish_reason':'stop'}]})]
        item={'id':'fixture','protocol':'chat_completions','base_url':'https://synthetic.invalid','options':{},'models':[]}
        with mock.patch.object(worker.transport.registry,'get_provider',return_value=item), \
             mock.patch.object(worker.transport.registry,'get_key',return_value='FAKE-OFFLINE-ONLY'), \
             mock.patch.object(worker.transport,'_request',side_effect=responses), \
             contextlib.redirect_stdout(io.StringIO()) as capture:
            self.assertEqual(worker.run(self.request),0)
        events=[json.loads(line) for line in capture.getvalue().splitlines()]
        state_event=next(item for item in events if item['type']=='native_state')
        self.assertEqual(events[-2]['type'],'native_state')
        public=[event for event in events if event['type']!='native_state']
        # Provider reasoning may reach the UI only as a display-only thought segment, never as answer text.
        thoughts=[event for event in public if event['type']=='text' and (event.get('segment') or {}).get('kind')=='thought']
        self.assertEqual([event['text'] for event in thoughts],['PRIVATE_NATIVE_REASONING','PRIVATE_FINAL_REASONING'])
        self.assertTrue(all(event['segment']['final'] is False for event in thoughts))
        others=[event for event in public if event not in thoughts]
        self.assertNotIn('PRIVATE_NATIVE_REASONING',json.dumps(others))
        self.assertNotIn('PRIVATE_FINAL_REASONING',json.dumps(others))
        self.save_native_turn(state_event['state'])
        self.store.add_message(self.request['chat_id'],'user','Next user turn.')
        context=self.store.build_context(self.request['chat_id'],'fixture','model-a')
        next_response=('json',{'model':'model-a','choices':[{'finish_reason':'stop','message':
                       {'role':'assistant','content':'next done','reasoning_content':'NEXT_PRIVATE_REASONING'}}]})
        with mock.patch.object(worker.transport.registry,'get_provider',return_value=item), \
             mock.patch.object(worker.transport.registry,'get_key',return_value='FAKE-OFFLINE-ONLY'), \
             mock.patch.object(worker.transport,'_request',return_value=next_response) as send:
            session=worker.transport.AgentSession('fixture','model-a',context['messages'],native_turns=context['native_turns'])
            session.step()
            payload=send.call_args.args[2]
            self.assertEqual([row['role'] for row in payload['messages']],['user','assistant','tool','assistant','user'])
            self.assertEqual(payload['messages'][1]['reasoning_content'],'PRIVATE_NATIVE_REASONING')
            self.assertEqual(payload['messages'][3]['reasoning_content'],'PRIVATE_FINAL_REASONING')
            self.assertEqual(len(session.export_native_state()['trace']),1)

    def test_native_export_failure_does_not_emit_completed_result(self):
        class FakeSession:
            protocol='chat_completions'
            def __init__(self,**kwargs): pass
            def step(self,tool_results=None): return {'text':'done','calls':[]}
            def export_native_state(self): raise ValueError('synthetic incomplete state')
        with mock.patch.object(worker.transport,'configure'),contextlib.redirect_stdout(io.StringIO()) as capture:
            with self.assertRaises(native_tools.ToolError) as error:
                worker.run(self.request,session_factory=FakeSession)
        self.assertEqual(error.exception.code,'native_state_export')
        self.assertNotIn('"type": "result"',capture.getvalue())

    def attachment(self, *, kind='image', text='', project_id=None):
        identity = uuid.uuid4().hex
        folder = self.data/'attachments'
        folder.mkdir(exist_ok=True)
        raw = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aZ1sAAAAASUVORK5CYII=') if kind=='image' else text.encode('utf-8') or b'fixture'
        path = folder/(identity+('.png' if kind=='image' else '.txt'))
        path.write_bytes(raw)
        record = {'id':identity,'project_id':project_id or self.request['project_id'],
                  'name':'fixture.png' if kind=='image' else 'fixture.txt','mime':'image/png' if kind=='image' else 'text/plain',
                  'kind':kind,'size':len(raw),'path':str(path),'extracted_text':text}
        self.store.save_attachment(record)
        return record

    @staticmethod
    def fixture_blocks(record):
        if record['kind']=='text':
            return [{'type':'text','text':'[附件资料] '+record['extracted_text']}]
        return [{'type':'text','text':'[附件图片资料]'},
                {'type':'image','mime':record['mime'],'data':base64.b64encode(Path(record['path']).read_bytes()).decode()}]

    def test_attachments_private_metadata_order_and_project_binding(self):
        picture, text = self.attachment(), self.attachment(kind='text',text='PRIVATE_EXTRACTED_FIXTURE')
        ids = [text['id'],picture['id']]
        self.store.attach_message(self.request['source_message_id'],ids)
        self.store.attach_message(self.request['source_message_id'],ids)
        chat = self.store.get_chat(self.request['chat_id'])
        metadata = chat['messages'][0]['attachments']
        self.assertEqual([row['id'] for row in metadata],ids)
        self.assertTrue(all(set(row)=={'id','name','mime','kind','size'} for row in metadata))
        self.assertNotIn('PRIVATE_EXTRACTED_FIXTURE',json.dumps(chat))
        self.assertNotIn(str(self.data),json.dumps(chat))
        self.assertEqual(self.store.get_attachment(text['id'])['extracted_text'],'PRIVATE_EXTRACTED_FIXTURE')
        self.assertEqual(self.store.get_attachment_metadata(picture['id']),metadata[1])
        other = self.root/'other-project'; other.mkdir()
        other_project = self.store.add_project('Other',str(other))
        foreign = self.attachment(project_id=other_project['id'])
        message = self.store.add_message(self.request['chat_id'],'user','Next')
        with self.assertRaises(ValueError): self.store.attach_message(message['id'],[foreign['id']])
        assistant = self.store.add_message(self.request['chat_id'],'assistant','Done')
        with self.assertRaises(ValueError): self.store.attach_message(assistant['id'],[picture['id']])
        with self.assertRaises(ValueError): self.store.attach_message(self.request['source_message_id'],[picture['id']])

    def test_attachment_multiturn_context_keeps_images_text_and_native_indices(self):
        picture, text = self.attachment(), self.attachment(kind='text',text='ATTACHED_DOCUMENT_BODY')
        self.store.attach_message(self.request['source_message_id'],[picture['id'],text['id']])
        self.save_native_turn()
        self.store.add_message(self.request['chat_id'],'user','Continue using these files.')
        with mock.patch.dict(sys.modules,{'attachments':SimpleNamespace(load_blocks=self.fixture_blocks,checked_path=attachment_module.checked_path)}):
            context = self.store.build_context(self.request['chat_id'],'fixture','model-a')
            other = self.store.build_context(self.request['chat_id'],'fixture','model-b')
        self.assertEqual(context['messages'][0]['content'][0]['text'],self.request['messages'][0]['content'])
        self.assertEqual(sum(b['type']=='image' for b in context['messages'][0]['content']),1)
        self.assertIn('ATTACHED_DOCUMENT_BODY',str(context['messages'][0]['content']))
        self.assertEqual(context['native_turns'][0]['index'],1)
        self.assertEqual(other['native_turns'],[])
        self.assertEqual(other['messages'][0]['content'],context['messages'][0]['content'])
        checked = worker.checked_request({**self.request,'messages':context['messages'],'native_turns':context['native_turns']})
        received = []
        class FakeSession:
            def __init__(self,**kwargs): received.append(kwargs)
            def step(self,tool_results=None): return {'text':'done','calls':[]}
        with mock.patch.object(worker.transport,'configure'),contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(worker.run(checked,session_factory=FakeSession),0)
        # R13: only the latest user message gains the turn note; older turns are byte-identical.
        self.assertEqual(received[0]['messages'][:-1],context['messages'][:-1])
        latest, original = received[0]['messages'][-1]['content'], context['messages'][-1]['content']
        if isinstance(original, str):
            self.assertTrue(latest.startswith(worker.TURN_NOTE_OPEN) and latest.endswith(original))
        else:
            self.assertTrue(latest[0]['text'].startswith(worker.TURN_NOTE_OPEN))
            self.assertEqual(latest[1:], original)

    def test_attachment_image_and_text_budget_drop_complete_older_turn(self):
        first = self.attachment()
        self.store.attach_message(self.request['source_message_id'],[first['id']])
        self.save_native_turn()
        next_message = self.store.add_message(self.request['chat_id'],'user','New picture.')
        second = self.attachment()
        self.store.attach_message(next_message['id'],[second['id']])
        with mock.patch.dict(sys.modules,{'attachments':SimpleNamespace(load_blocks=self.fixture_blocks,checked_path=attachment_module.checked_path)}):
            context = self.store.build_context(self.request['chat_id'],'fixture','model-a',limit_chars=6000)
        self.assertEqual(len(context['messages']),1)
        self.assertEqual(context['messages'][0]['content'][0]['text'],'New picture.')
        self.assertEqual(context['native_turns'],[])
        self.assertEqual(context['omitted_messages'],2)
        # The current image is charged 4000 chars, not its base64 representation.
        with mock.patch.dict(sys.modules,{'attachments':SimpleNamespace(load_blocks=self.fixture_blocks,checked_path=attachment_module.checked_path)}):
            with self.assertRaises(ValueError): self.store.build_context(self.request['chat_id'],'fixture','model-a',limit_chars=1000)
        latest = self.store.add_message(self.request['chat_id'],'user','Text only now.')
        with mock.patch.dict(sys.modules,{'attachments':SimpleNamespace(load_blocks=mock.Mock(side_effect=AssertionError('omitted file was read')),checked_path=attachment_module.checked_path)}):
            context = self.store.build_context(self.request['chat_id'],'fixture','model-a',limit_chars=1000)
        self.assertEqual(context['messages'],[{'role':'user','content':latest['content']}])
        document_chat = self.store.create_chat(self.request['project_id'],'fixture','model-a')
        document_message = self.store.add_message(document_chat['id'],'user','Read the document.')
        document = self.attachment(kind='text',text='DOCUMENT_BODY_'*1000)
        self.store.attach_message(document_message['id'],[document['id']])
        self.store.add_message(document_chat['id'],'assistant','Read it.')
        self.store.add_message(document_chat['id'],'user','A small new task.')
        with mock.patch.dict(sys.modules,{'attachments':SimpleNamespace(load_blocks=mock.Mock(side_effect=AssertionError('over-budget document was read')),checked_path=attachment_module.checked_path)}):
            context = self.store.build_context(document_chat['id'],'fixture','model-a',limit_chars=1000)
        self.assertEqual(context['messages'],[{'role':'user','content':'A small new task.'}])

    def test_attachment_metadata_bounds_and_missing_payload_fail_explicitly(self):
        picture = self.attachment()
        for change in ({'name':'../bad.png'},{'mime':'image/png\nInjected'},{'size':picture['size']+1},
                       {'path':str(self.project/'outside.png')}):
            with self.subTest(change=list(change)):
                with self.assertRaises(ValueError): self.store.save_attachment({**picture,'id':uuid.uuid4().hex,**change})
        with self.assertRaises(ValueError): self.store.attach_message(self.request['source_message_id'],[picture['id']]*2)
        records = [picture]+[self.attachment() for _ in range(8)]
        self.store.attach_message(self.request['source_message_id'],[r['id'] for r in records])
        text = 'x' * 22001
        record = {**picture,'id':uuid.uuid4().hex,'extracted_text':text}
        self.assertEqual(self.store.save_attachment(record)['id'],record['id'])
        self.assertEqual(self.store.get_attachment(record['id'])['extracted_text'],text)
        with mock.patch.dict(sys.modules,{'attachments':SimpleNamespace(load_blocks=lambda record:[],checked_path=attachment_module.checked_path)}):
            with self.assertRaises(ValueError): self.store.build_context(self.request['chat_id'],'fixture','model-a')

    def test_worker_multimodal_validation_checks_structure_without_local_capacity_gates(self):
        image = {'type':'image','mime':'image/png','data':base64.b64encode(b'fixture').decode()}
        good = [{'type':'text','text':'Analyze attached image.'},image]
        self.assertEqual(worker.checked_request({**self.request,'messages':[{'role':'user','content':good}]})['messages'][0]['content'],good)
        for bad in ([{**image,'data':'not base64!'}],[{**image,'mime':'image/svg+xml'}],
                    [{'type':'image','url':'https://synthetic.invalid/image.png'}]):
            with self.subTest(shape=str(bad)[:60]):
                with self.assertRaises(native_tools.ToolError): worker.checked_request({**self.request,'messages':[{'role':'user','content':bad}]})
        with self.assertRaises(native_tools.ToolError):
            worker.checked_request({**self.request,'messages':[{'role':'user','content':'a'},{'role':'assistant','content':good},{'role':'user','content':'b'}]})
        many = [image] * 129
        self.assertEqual(worker.checked_request({**self.request,'messages':[{'role':'user','content':many}]})['messages'][0]['content'], many)
        large = {**image, 'data': base64.b64encode(b'x' * (10 * 1024 * 1024 + 1)).decode()}
        self.assertEqual(worker.checked_request({**self.request,'messages':[{'role':'user','content':[large]}]})['messages'][0]['content'], [large])
        full_text = [{'type': 'text', 'text': 'x' * 120001}] * 33
        self.assertEqual(worker.note_blocks(full_text), full_text)
        tools = native_tools.NativeTools({**self.request,'chat_id':'','source_message_id':'',
            'messages':[{'role':'user','content':good}]})
        self.assertEqual(tools.user_sources,['Analyze attached image.'])
        self.assertNotIn(image['data'],str(tools.user_sources))

    @unittest.skipUnless(os.name=='nt','Windows process checks')
    def test_powershell_command_and_timeout_descendants(self):
        result = self.tools.call('run_command',{'script':"Write-Output 'NATIVE_OK'"})
        self.assertEqual(result['exit_code'],0)
        self.assertIn('NATIVE_OK',result['stdout'])
        pid_file = self.project/'synthetic-child.pid'
        helper = "import sys,subprocess,time,pathlib; sys.stdin.read(); p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); pathlib.Path(sys.argv[1]).write_text(str(p.pid)); time.sleep(60)"
        result = native_tools.run_process([sys.executable,'-c',helper,str(pid_file)],cwd=self.project,timeout=1)
        self.assertTrue(result['timed_out'])
        pid = int(pid_file.read_text())
        import ctypes
        api=ctypes.WinDLL('kernel32',use_last_error=True)
        api.OpenProcess.restype=ctypes.c_void_p
        handle=api.OpenProcess(0x1000,False,pid)
        if handle:
            code=ctypes.c_ulong()
            api.GetExitCodeProcess(ctypes.c_void_p(handle),ctypes.byref(code))
            api.CloseHandle(ctypes.c_void_p(handle))
            self.assertNotEqual(code.value,259,'Synthetic descendant survived command timeout')


if __name__=='__main__':
    unittest.main()
