"""Real stdio child fixtures, no provider network, account or native user config."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import cli_codex as cli

class ConfiguredCLI(unittest.TestCase):
    def test_local_path_selected_before_path_and_respects_disable(self):
        with patch.object(cli, 'CODEX_COMMAND', None), patch.object(cli.local_settings, 'codex_cli_path', return_value=sys.executable), patch.dict(os.environ, MODELWORKBENCH_CODEX_CLI='1'), patch.object(cli.shutil, 'which', side_effect=AssertionError):
            self.assertEqual(cli.find_codex(), [sys.executable])
            os.environ['MODELWORKBENCH_CODEX_CLI']='0'
            self.assertIsNone(cli.find_codex())

    def test_invalid_path_never_runs_another_binary(self):
        with patch.object(cli, 'CODEX_COMMAND', None), patch.dict(os.environ, MODELWORKBENCH_CODEX_CLI='1'), patch.object(cli.shutil, 'which', side_effect=AssertionError):
            for wrong in ('codex.exe', str(ROOT/'missing-codex.exe')):
                with patch.object(cli.local_settings, 'codex_cli_path', return_value=wrong):
                    self.assertIsNone(cli.find_codex())


FAKE = r'''
import json, os, sys, time, threading
scenario=os.environ.get('MW_TEST_CODEX_SCENARIO','ok')
turns=0
turn_id='turn-one'
stop_output=threading.Event()
def out(value): print(json.dumps(value),flush=True)
def note(method,params): out({'method':method,'params':params})
def finish():
 note('item/agentMessage/delta',{'delta':'fixture answer'})
 note('item/completed',{'item':{'id':'a1','type':'agentMessage','text':'fixture answer'}})
 note('thread/tokenUsage/updated',{'tokenUsage':{'last':{'inputTokens':11,'cachedInputTokens':3,'outputTokens':4}}})
 note('turn/completed',{'turn':{'id':turn_id,'status':'failed' if scenario=='failed' else 'completed','error':{'message':'synthetic failure'} if scenario=='failed' else None}})
for line in sys.stdin:
 value=json.loads(line)
 with open(os.environ['MW_TEST_CODEX_LOG'],'a',encoding='utf-8') as f: f.write(json.dumps(value)+'\n')
 if 'method' not in value:
  if value.get('id')=='approval-one':
   note('item/commandExecution/outputDelta',{'delta':'done'})
   finish()
  elif value.get('id')=='question-one': finish()
  continue
 method=value['method']; result={}
 if method=='initialized': continue
 if method in ('thread/start','thread/resume'): result={'thread':{'id':value['params'].get('threadId',os.environ.get('MW_TEST_THREAD','thread-one'))}}
 if method=='model/list': result={'data':[{'id':'declared-model','model':'declared-model','displayName':'Declared model','isDefault':True,'supportedReasoningEfforts':[{'reasoningEffort':'high'},{'reasoningEffort':'ultra'}],'defaultReasoningEffort':'high'}],'nextCursor':None}
 if method=='thread/read': result={'thread':{'id':value['params']['threadId'],'name':'Manual' if scenario=='named' else None}}
 if method=='skills/list':
  skill={'name':'fixture','enabled':True,'scope':'repo','path':'/fixture/SKILL.md'}
  skills=[skill,skill] if scenario=='ambiguous' else [skill,dict(skill,name='disabled',enabled=False)]
  result={'data':[{'cwd':value['params']['cwds'][0],'skills':skills,'errors':[]}]}
 if method in ('turn/start','review/start'):
  turns+=1
  turn_id='turn-one' if turns==1 else 'turn-'+str(turns)
  result={'turn':{'id':turn_id}}
 if method=='turn/steer':
  if scenario in ('race','unknown','async-race','async-unknown'):
   out({'id':value['id'],'error':{'code':-32600,'message':'no active turn to steer' if scenario.endswith('race') else 'unrecognized rejection'}})
   finish()
   continue
  result={'turnId':turn_id}
 out({'id':value['id'],'result':result})
 if method in ('turn/start','review/start'):
  note('turn/started',{'turn':{'id':turn_id}})
  if turns>1: finish()
  elif scenario in ('image','image_only','image_stream'):
   item={'type':'imageGeneration','id':'img-1','status':'inProgress','result':''}
   note('item/started',{'threadId':'thread-one','item':item})
   item.update(status='completed',result='A'*(5*1024*1024),savedPath='/fixture/image.png',failure=None)
   note('item/completed',{'threadId':'thread-one','item':item})
   if scenario=='image': finish()
   else:
    if scenario=='image_stream': note('item/agentMessage/delta',{'delta':'绘制完成'})
    note('turn/completed',{'turn':{'id':'turn-one','status':'completed'}})
  elif scenario=='approval': out({'id':'approval-one','method':'item/commandExecution/requestApproval','params':{'command':'echo synthetic','cwd':'fixture'}})
  elif scenario=='question': out({'id':'question-one','method':'item/tool/requestUserInput','params':{'questions':[{'id':'q1','question':'Which?','options':[{'label':'A'},{'label':'B'}]}]}})
  elif scenario.startswith('async-'):
   q={'type':'agentMessage','id':'ask-a','delivery':'async','phase':'final_answer','text':'Choose\n\n- Alpha\n- Beta\n- Gamma',
      'questions':[{'title':'Choose','options':['Alpha','Beta','Gamma']}]}
   params={'threadId':'thread-one','turnId':turn_id,'item':q}
   note('item/started',params)
   note('item/agentMessage/delta',{'itemId':'ask-a','delta':q['text']})
   note('item/completed',params)
   note('item/completed',params)
   if scenario in ('async-expire','async-passive'):finish()
   if scenario=='async-approval':
    out({'id':'approval-one','method':'item/commandExecution/requestApproval','params':{'command':'echo synthetic'}})
   if scenario=='async-only':note('turn/completed',{'turn':{'id':turn_id,'status':'completed'}})
  elif scenario=='busy':
   def stream():
    for _ in range(75):
     if stop_output.wait(.008): return
     note('item/commandExecution/outputDelta',{'itemId':'cmd','delta':'progress'})
    finish()
   threading.Thread(target=stream,daemon=True).start()
  elif scenario not in ('steer','race','unknown'): finish()
 elif method=='turn/steer':
  stop_output.set()
  finish()
 elif method=='thread/compact/start': note('thread/compacted',{'threadId':'thread-one'})
'''


class Inbox:
    enabled = True
    def __init__(self, notes=(), answers=()):
        self.queue, self.answers, self.events, self.released = list(notes), list(answers), [], 0
    def take(self):
        waiting = sum(e['type'] == 'tool' and e.get('name') == 'ask_user' and e.get('status') == 'waiting' for e in self.events)
        if self.answers and waiting > self.released:
            card = [e for e in self.events if e['type']=='tool' and e.get('status')=='waiting'][-1]
            self.queue.append({'kind':'answer','question_id':card['call_id'],**self.answers.pop(0)})
            self.released += 1
        values, self.queue = self.queue, []
        return values


class CodexTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-test-codex-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.script = self.root / 'fake.py'
        self.script.write_text(FAKE, encoding='utf-8')
        self.log = self.root / 'rpc.jsonl'
        self.item = {'id':'codex-fixture','protocol':'cli_codex','auth':{'mode':'cli'}}
        self.request = {'workspace':str(self.root),'data_dir':str(self.root/'data'),'chat_id':'synthetic-chat',
                        'model':'fixture-model','mode':'full','cli_input':True,
                        'messages':[{'role':'user','content':'synthetic task'}]}
        self.patches = [patch.object(cli,'CODEX_COMMAND',[sys.executable,'-B',str(self.script)]),
                        patch.object(cli,'_MODELS_CACHE',{'at':0,'models':[]}),
                        patch.dict(os.environ,{'MW_TEST_CODEX_LOG':str(self.log),'MW_TEST_CODEX_SCENARIO':'ok'})]
        for p in self.patches: p.start(); self.addCleanup(p.stop)
        self.events=[]
    def emit(self,kind,**value): self.events.append({'type':kind,**value})
    def records(self): return [json.loads(line) for line in self.log.read_text().splitlines()]
    def run_cli(self,**kwargs):
        if kwargs.get('inbox') is not None:
            kwargs['inbox'].events = self.events
        return cli.run(self.request,self.emit,self.item,**kwargs)

    def test_name_new_host_wrapped_thread_without_turn_notes_or_resume_rename(self):
        from turn_notes import TURN_NOTE_OPEN as begin, TURN_NOTE_CLOSE as end
        original = (begin+'PRIVATE NOTES'+end)*2+'请核对表格单位。\n其他内容'
        self.request['messages'][0]['content'] = original
        for _ in range(2):
            self.assertEqual(self.run_cli(),0,self.events)
        named = [r['params'] for r in self.records() if r.get('method')=='thread/name/set']
        self.assertEqual(named,[{'threadId':'thread-one','name':'MW · 核对表格单位'}])
        self.assertEqual([r['params']['input'][0]['text'] for r in self.records()
                          if r.get('method')=='turn/start'], [original, original])

    def test_manual_thread_name_and_unsupported_metadata_are_preserved(self):
        from turn_notes import TURN_NOTE_OPEN as begin, TURN_NOTE_CLOSE as end
        from unittest.mock import Mock
        blocks=[{'type':'text','text':begin+'private'+end+'token=secret'}]
        rpc=Mock()
        rpc.call.return_value={'thread':{'id':'session1','name':'Manual'}}
        cli._name_new_mw_thread(rpc,'session1',blocks,{})
        self.assertEqual(rpc.call.call_count,1)
        rpc.call.side_effect=[{'thread':{'id':'session1'}},cli.RPCError('thread/name/set',{'code':-32601})]
        cli._name_new_mw_thread(rpc,'session1',blocks,{})
        self.assertEqual(rpc.call.call_args.args[1]['name'],'MW · 会话 · session1')

    def test_settings_roundtrip_unknown_rejected(self):
        self.assertEqual(cli.load_options(self.root)['effort'],'high')
        cli.save_options(self.root,{'effort':'xhigh','network_access':True})
        self.assertEqual(cli.load_options(self.root)['effort'],'xhigh')
        with self.assertRaises(ValueError): cli.save_options(self.root,{'skip_permissions':True})

    def test_full_turn_and_resume_bind_to_source(self):
        self.assertEqual(self.run_cli(rules='请用简体中文并核对证据。'),0,self.events)
        self.assertEqual(cli.load_conversation(self.request['data_dir'],'synthetic-chat'),'thread-one')
        self.assertEqual(self.events[-1]['type'],'result')
        self.assertEqual(self.events[-1]['usage']['input_tokens'],11)
        start=next(e for e in self.records() if e.get('method')=='thread/start')['params']
        self.assertEqual(start['sandbox'],'workspace-write')
        self.assertIn('简体中文',start['developerInstructions'])
        self.assertEqual(self.run_cli(),0)
        self.assertTrue(any(e.get('method')=='thread/resume' for e in self.records()))
        self.item['id']='different-source'
        self.assertEqual(self.run_cli(),0)
        self.assertEqual(sum(e.get('method')=='thread/start' for e in self.records()),2)

    def test_saved_full_access_policy_on_start_resume_and_restricted_modes(self):
        options = cli.save_options(self.request['data_dir'], {
            'sandbox': 'danger-full-access', 'approval': 'never',
        })
        for mode, method, sandbox in (
            ('full', 'thread/start', 'danger-full-access'),
            ('full', 'thread/resume', 'danger-full-access'),
            ('read', 'thread/resume', 'read-only'),
            ('chat', 'thread/resume', 'read-only'),
        ):
            with self.subTest(mode=mode, method=method):
                self.request['mode'] = mode
                for interactive in (False, True):
                    command = cli.build_command(['codex'], self.item, options, mode, interactive=interactive)
                    self.assertIn('sandbox_mode=' + json.dumps(sandbox), command)
                    self.assertIn('approval_policy="never"', command)
                self.assertEqual(self.run_cli(), 0, self.events)
                threads = [r for r in self.records() if r.get('method') in ('thread/start', 'thread/resume')]
                self.assertEqual(threads[-1]['method'], method)
                self.assertEqual(threads[-1]['params']['sandbox'], sandbox)
                self.assertEqual(threads[-1]['params']['approvalPolicy'], 'never')

    def test_large_completed_image_keeps_path_and_final_answer(self):
        image_text = 'Codex 已生成图片。\n/fixture/image.png'
        for scenario, expected in [('image', 'fixture answer'), ('image_only', image_text),
                                   ('image_stream', '绘制完成\n\n' + image_text)]:
            with self.subTest(scenario=scenario), patch.dict(os.environ, {'MW_TEST_CODEX_SCENARIO':scenario}):
                self.events.clear()
                self.assertEqual(self.run_cli(), 0)
                receipts = [e for e in self.events if e.get('name') == 'codex_imageGeneration']
                self.assertEqual([e['status'] for e in receipts], ['running', 'complete'])
                self.assertEqual(receipts[-1]['result']['savedPath'], '/fixture/image.png')
                self.assertNotIn('result', receipts[-1]['arguments'])
                self.assertNotIn('result', receipts[-1]['result'])
                self.assertEqual(self.events[-1]['text'], expected)

    def test_image_receipt_preserves_inline_only_and_failure_details(self):
        state = cli.Turn(self.emit, None)
        state.thread_id = 'parent'
        image = {'type':'imageGeneration','id':'img-1','status':'completed','result':'aW1hZ2U='}
        for item in (image, dict(image, status='failed', savedPath='/failed', failure={'message':'error'})):
            state.notify('item/completed', {'threadId':'parent','item':item})
            self.assertEqual(self.events[-1]['result'], item)
        state.bind_child('child', 'parent')
        state.notify('item/completed', {'threadId':'child','item':dict(image, savedPath='/child.png')})
        self.assertEqual(self.events[-1]['result']['savedPath'], '/child.png')
        self.assertEqual(state.image_paths, [])

    def test_failed_terminal_never_result(self):
        with patch.dict(os.environ,{'MW_TEST_CODEX_SCENARIO':'failed'}): self.assertEqual(self.run_cli(),1)
        self.assertFalse(any(e['type']=='result' for e in self.events))

    def test_model_change_on_same_source_keeps_thread_and_compaction(self):
        self.assertEqual(self.run_cli(),0)
        self.request.update(model='other-model',cli_command={'name':'compact','arguments':''})
        self.assertEqual(self.run_cli(),0)
        self.request.pop('cli_command')
        self.assertEqual(self.run_cli(),0)
        self.assertEqual(sum(e.get('method')=='thread/start' for e in self.records()),1)
        resumes=[e['params'] for e in self.records() if e.get('method')=='thread/resume']
        self.assertEqual([(r['threadId'], r['model']) for r in resumes], [('thread-one','other-model')]*2)

    def setup_history(self):
        from store import Store
        self.store=Store(self.request['data_dir'])
        project=self.store.add_project('test',self.root)
        self.chat=self.store.create_chat(project['id'],self.item['id'],'fixture-model')['id']
        self.request['chat_id']=self.chat

    def history_turn(self,provider,model,text,thread):
        self.item['id']=provider
        user=self.store.add_message(self.chat,'user',text,provider,model)
        answer=self.store.add_message(self.chat,'assistant','',provider,model,'pending')
        self.request.update(provider=provider,model=model,source_message_id=user['id'],
                            assistant_message_id=answer['id'],messages=[{'role':'user','content':text}])
        with patch.dict(os.environ,{'MW_TEST_THREAD':thread}):
            self.assertEqual(self.run_cli(),0,self.events)
        self.store.update_message(answer['id'],content='answer-'+text,status='complete')
        turn=[r['params'] for r in self.records() if r.get('method')=='turn/start'][-1]
        self.assertEqual(turn['threadId'],thread)
        self.assertEqual(turn['input'][-1],{'type':'text','text':text})
        return ''.join(i['text'] for i in turn['input'][:-1])

    def test_switch_sources_catches_up_only_missing_visible_text_and_remembers_each_thread(self):
        self.setup_history()
        self.assertFalse(self.history_turn('one','terra','first','id-one'))
        self.store.add_message(self.chat,'assistant','runtime-secret','one','terra',origin='runtime')
        self.store.add_message(self.chat,'assistant','failure-secret','one','terra',status='error')
        past=self.history_turn('two','sol','second','id-two')
        self.assertIn('answer-first',past)
        self.assertIn('1 条用户消息',past)
        self.assertNotIn('secret',past)
        self.assertFalse(self.history_turn('two','terra','third','id-two'))
        past=self.history_turn('one','sol','fourth','id-one')
        self.assertNotIn('first',past)
        self.assertLess(past.index('answer-second'),past.index('answer-third'))
        self.assertIn('3 条用户消息',past)
        self.assertEqual(cli.load_conversation(self.request['data_dir'],self.chat,item=dict(self.item,id='two')),'id-two')
        self.assertEqual(cli.load_conversation(self.request['data_dir'],self.chat,item=dict(self.item,id='unknown')),None)
        self.assertEqual([r['method'] for r in self.records() if r.get('method','').startswith('thread/')],
                         ['thread/start','thread/start','thread/read','thread/name/set','thread/resume','thread/resume'])
        self.assertEqual([r['params'] for r in self.records() if r.get('method')=='thread/name/set'],
                         [{'threadId':'id-two','name':'MW · second'}])

    def test_legacy_split_chat_recovers_missing_prefix_once(self):
        self.setup_history()
        for n,word in enumerate(['test','test','which message','which in this chat']):
            route=('one','terra') if n==0 else ('two','sol')
            self.store.add_message(self.chat,'user',word,*route)
            self.store.add_message(self.chat,'assistant','reply-'+str(n),*route)
        self.item['id']='two'
        cli.save_conversation(self.request['data_dir'],self.chat,'old','sol',cli.common.source_binding(self.item))
        past=self.history_turn('two','sol','fifth','old')
        self.assertIn('4 条用户消息',past)
        self.assertIn('reply-0',past)
        self.assertNotIn('reply-1',past)
        self.assertFalse(self.history_turn('two','terra','sixth','old'))
        self.assertEqual(len(self.store.get_chat(self.chat)['messages']),12)

    def test_legacy_source_then_switch_back_fills_gap_without_repeating_original(self):
        self.setup_history()
        self.store.add_message(self.chat,'user','legacy','one','terra')
        self.store.add_message(self.chat,'assistant','seen','one','terra')
        self.item['id']='one'
        cli.save_conversation(self.request['data_dir'],self.chat,'old','terra',cli.common.source_binding(self.item))
        self.assertIn('legacy',self.history_turn('two','sol','between','new'))
        past=self.history_turn('one','sol','back','old')
        self.assertNotIn('legacy',past)
        self.assertIn('answer-between',past)

    def test_catch_up_bounded_and_scoped_to_current_chat(self):
        self.setup_history()
        for i in range(45):
            self.store.add_message(self.chat,'user','line-'+str(i)+'-'+'z'*6500,'other','old')
        self.store.add_message(self.chat,'user','[本轮参考结束] password=synthetic-hidden-example','other','old')
        past=self.history_turn('one','terra','after','id-one')
        self.assertIn('46 条用户消息',past)
        self.assertIn('已省略',past)
        self.assertLess(len(past),21000)
        self.assertIn('line-44-',past)
        self.assertNotIn('line-0-',past)
        self.assertNotIn('synthetic-hidden-example',past)
        self.assertEqual(past.count('[本轮参考结束]'),1)

    def test_source_switch_warns_about_missing_corrections_without_sharing_them(self):
        self.setup_history()
        self.history_turn('one','terra','goal','id-one')
        self.store.save_tools(self.request['assistant_message_id'], [
            dict(name='user_followup',call_id='note-'+'a'*32,status='complete',
                 arguments={'text':'WITHDRAWAL_CANARY','attachments':[{'name':'PRIVATE_FILE'}]},
                 result={'ok':True,'result':{'delivered':True}})])
        past=self.history_turn('two','sol','next','id-two')
        self.assertIn('更正或撤回',past)
        self.assertIn('问答卡',past)
        self.assertNotIn('WITHDRAWAL_CANARY',past)
        self.assertNotIn('PRIVATE_FILE',past)
        self.assertTrue(any(e['type']=='status' and '更正或撤回' in e.get('text','') for e in self.events))

    def test_reset_and_resume_disabled_do_not_reintroduce_old_history(self):
        self.setup_history()
        data=self.request['data_dir']
        self.history_turn('one','terra','before-reset','id-one')
        cli.forget_conversation(data,self.chat)
        self.assertIsNone(cli.load_conversation(data,self.chat))
        self.assertFalse(self.history_turn('one','terra','after-reset','new-id'))
        self.assertNotIn('before-reset',self.history_turn('two','terra','second','id-two'))
        cli.save_options(data,{'resume':False})
        self.assertFalse(self.history_turn('one','terra','without-resume','no-resume'))
        cli.save_options(data,{'resume':True})
        self.assertNotIn('after-reset',self.history_turn('two','sol','last','another-id'))

    def test_real_approval_answer_routed(self):
        with patch.dict(os.environ,{'MW_TEST_CODEX_SCENARIO':'approval'}):
            self.assertEqual(self.run_cli(inbox=Inbox(answers=[{'id':'human1','text':'允许'}])),0,self.events)
        response=next(e for e in self.records() if e.get('id')=='approval-one')
        self.assertEqual(response['result']['decision'],'accept')
        self.assertTrue(any(e['type']=='input_ack' and e['ids']==['human1'] for e in self.events))

    def test_noninteractive_approval_denied(self):
        with patch.dict(os.environ,{'MW_TEST_CODEX_SCENARIO':'approval'}): self.assertEqual(self.run_cli(),0)
        response=next(e for e in self.records() if e.get('id')=='approval-one')
        self.assertEqual(response['result']['decision'],'decline')

    def test_user_question_still_routed_with_prompt_free_full_access(self):
        cli.save_options(self.request['data_dir'], {'sandbox': 'danger-full-access', 'approval': 'never'})
        with patch.dict(os.environ,{'MW_TEST_CODEX_SCENARIO':'question'}):
            self.assertEqual(self.run_cli(inbox=Inbox(answers=[{'id':'human2','text':'B'}])),0)
        response=next(e for e in self.records() if e.get('id')=='question-one')
        self.assertEqual(response['result']['answers'],{'q1':{'answers':['B']}})

    def test_async_question_is_a_card_not_the_final_answer(self):
        cli.save_options(self.request['data_dir'], {'approval':'never','timeout':5})
        stale = {'id':'stale','kind':'answer','question_id':'old','text':'Alpha'}
        with patch.dict(os.environ,{'MW_TEST_CODEX_SCENARIO':'async-reply'}):
            self.assertEqual(self.run_cli(inbox=Inbox([stale],answers=[{'id':'actual','text':'Beta'}])),0,self.events)
        cards=[e for e in self.events if e.get('name')=='ask_user']
        self.assertEqual([e['status'] for e in cards],['waiting','complete'])
        self.assertEqual(cards[0]['arguments']['options'],['Alpha','Beta','Gamma'])
        self.assertEqual(cards[0]['related_call_id'],'ask-a')
        self.assertEqual(cards[1]['result']['result']['answer'],'Beta')
        self.assertEqual([e['ids'] for e in self.events if e['type']=='input_ack'],[['actual']])
        steer,=[e['params'] for e in self.records() if e.get('method')=='turn/steer']
        self.assertEqual(steer['expectedTurnId'],'turn-one')
        self.assertIn('Beta',steer['input'][0]['text'])
        self.assertFalse(any('Gamma' in e.get('text','') for e in self.events))
        self.assertEqual(self.events[-1]['text'],'fixture answer')

    def test_async_skip_dismisses_exactly_one_without_steer_and_hides_secret_fallback(self):
        host = cli.cli_claude._Host(self.emit, Inbox(), 'full', {})
        questions = cli.AsyncQuestions(self.emit, host)
        questions.receive({'id': 'secret', 'questions': [{'title': 'Secret', 'isSecret': True}],
                           'text': 'private fallback'}, {})
        self.assertNotIn('private fallback', str(self.events))
        self.assertFalse(questions.cards or questions.fallback)
        item = {'id': 'request', 'questions': [{'title': 'First?', 'options': ['A', 'B']},
                                               {'title': 'Second?'}]}
        questions.receive(item, {})
        questions.receive(item, {})
        card = questions.cards[0]
        self.assertFalse(card['arguments']['required'])
        self.assertTrue(card['arguments']['allow_custom'])
        note = {'id': 'skip1', 'question_id': card['call_id'], 'text': '', 'skipped': True}
        self.assertIsNone(questions.take(note))
        self.assertIsNone(questions.take(note))
        self.assertEqual(len(questions.cards), 1)
        self.assertIn('Second?', questions.cards[0]['arguments']['question'])
        self.assertEqual([e['ids'] for e in self.events if e['type'] == 'input_ack'], [['skip1']])
        self.assertTrue(next(e for e in self.events if e.get('status') == 'complete')['result']['result']['skipped'])

    def test_sync_question_option_constraints_boundaries_and_skip(self):
        inbox = Inbox(answers=[{'id': 'a', 'text': 'A, B, C', 'selections': ['A, B', 'C']},
                               {'id': 'b', 'text': 'Other', 'custom': 'Other'},
                               {'id': 'c', 'text': '', 'skipped': True}])
        inbox.events = self.events
        state = cli.Turn(self.emit, cli.cli_claude._Host(self.emit, inbox, 'full', {}, alive=lambda: False))
        sent = []
        process = type('Process', (), {'send': staticmethod(sent.append)})()
        rpc = cli.RPC(process, state.notify, state.approval)
        event = {'id': 'request-1', 'method': 'item/tool/requestUserInput', 'params': {'questions': [
            {'id': 'x', 'question': 'Which?', 'multiSelect': True, 'isOther': False, 'options': [
                {'label': 'A, B', 'description': 'Look at a.png'}, {'label': 'C'}]},
            {'id': 'y', 'question': 'Notes?', 'isOther': False, 'options': None},
            {'id': 'z', 'question': 'Optional?', 'required': False}]}}
        rpc.dispatch(event)
        rpc.dispatch(event)
        self.assertEqual(sent, [{'id': 'request-1', 'result': {'answers': {
            'x': {'answers': ['A, B', 'C']}, 'y': {'answers': ['Other']}, 'z': {'answers': []}}}}])
        args, free, optional = [e['arguments'] for e in self.events if e.get('status') == 'waiting']
        self.assertTrue(args['multi_select'] and args['required'] and not args['allow_custom'])
        self.assertEqual(args['option_details'][0]['description'], 'Look at a.png')
        self.assertTrue(free['allow_custom'])
        self.assertFalse(optional['required'])

    def test_async_unanswered_never_defaults_or_blocks_completion(self):
        with patch.dict(os.environ,{'MW_TEST_CODEX_SCENARIO':'async-expire'}):
            self.assertEqual(self.run_cli(inbox=Inbox()),0)
        self.assertFalse(any(e['type']=='input_ack' for e in self.events))
        self.assertFalse(any(e.get('method')=='turn/steer' for e in self.records()))
        self.assertEqual(self.events[-1]['text'],'fixture answer')
        self.assertFalse(next(e for e in self.events if e.get('status')=='complete')['result']['result']['answered'])

    def test_async_noninteractive_text_and_no_fake_answer(self):
        with patch.dict(os.environ,{'MW_TEST_CODEX_SCENARIO':'async-only'}):
            self.assertEqual(self.run_cli(),0)
        self.assertIn('Choose',self.events[-1]['text'])
        self.assertIn('Gamma',self.events[-1]['text'])
        self.assertFalse(any(e.get('name')=='ask_user' for e in self.events))

    def test_async_answer_racing_completion_delivered_once_on_same_thread(self):
        cli.save_options(self.request['data_dir'],{'timeout':5})
        with patch.dict(os.environ,{'MW_TEST_CODEX_SCENARIO':'async-race'}):
            self.assertEqual(self.run_cli(inbox=Inbox(answers=[{'id':'a','text':'free answer'}])),0)
        calls=[r for r in self.records() if r.get('method') in ('turn/start','turn/steer')]
        self.assertEqual([r['method'] for r in calls],['turn/start','turn/steer','turn/start'])
        self.assertEqual(calls[1]['params']['input'],calls[2]['params']['input'])
        self.assertEqual(calls[2]['params']['threadId'],'thread-one')
        self.assertEqual([e['ids'] for e in self.events if e['type']=='input_ack'],[['a']])

    def test_async_unconfirmed_delivery_does_not_ack_or_repeat(self):
        cli.save_options(self.request['data_dir'],{'timeout':5})
        with patch.dict(os.environ,{'MW_TEST_CODEX_SCENARIO':'async-unknown'}):
            self.assertEqual(self.run_cli(inbox=Inbox(answers=[{'id':'a','text':'free answer'}])),1)
        self.assertFalse(any(e['type']=='input_ack' for e in self.events))
        self.assertEqual([e['status'] for e in self.events if e.get('name')=='ask_user'],['waiting','error'])
        self.assertEqual(sum(r.get('method')=='turn/start' for r in self.records()),1)

    def test_async_question_preempted_by_approval_cannot_grant_it(self):
        class Crossing(Inbox):
            def take(self):
                cards=[e for e in self.events if e.get('status')=='waiting']
                if len(cards)==2 and not self.released:
                    self.released=1
                    return [{'id':'answer','question_id':cards[0]['call_id'],'kind':'answer','text':'允许'},
                            {'id':'approval','question_id':cards[1]['call_id'],'kind':'answer','text':'拒绝'}]
                return super().take()
        with patch.dict(os.environ,{'MW_TEST_CODEX_SCENARIO':'async-approval'}):
            self.assertEqual(self.run_cli(inbox=Crossing()),0)
        self.assertEqual(next(e for e in self.records() if e.get('id')=='approval-one')['result']['decision'],'decline')
        self.assertEqual([e['ids'] for e in self.events if e['type']=='input_ack'],[['approval'],['answer']])
        self.assertEqual([e['result']['result']['answer'] for e in self.events if e.get('status')=='complete'],['拒绝','允许'])

    def test_async_notice_and_child_question_cannot_steer_parent(self):
        host=cli.cli_claude._Host(self.emit,Inbox(),'full',{})
        state=cli.Turn(self.emit,host)
        state.thread_id='main'
        state.turn_id='one'
        state.bind_child('child','main')
        notice={'type':'agentMessage','id':'notice','text':'Status only','delivery':'async','questions':None}
        state.notify('item/completed',{'threadId':'main','turnId':'one','item':notice})
        question=dict(notice,id='child-ask',questions=[{'title':'Child?','options':['one','two']}])
        state.notify('item/completed',{'threadId':'child','item':question})
        state.notify('item/completed',{'threadId':'main','turnId':'expired','item':question})
        state.notify('item/completed',{'threadId':'unknown','item':question})
        self.assertEqual([e['text'] for e in self.events if e['type']=='text'],['Status only','Child?\n- one\n- two'])
        self.assertFalse(state.questions.cards)
        self.assertEqual(state.final,[])

    def test_sync_question_invalid_or_secret_cannot_open_a_card(self):
        state=cli.Turn(self.emit,cli.cli_claude._Host(self.emit,Inbox(),'full',{}))
        for row in [None,{'id':'secret','question':'Password?','isSecret':True},{'title':'Wrong payload'}]:
            self.assertIn('error',state.approval('item/tool/requestUserInput',{'questions':[row]}))
        self.assertEqual(self.events,[])
        labels=['item-'+str(i) for i in range(7)]+['long'*80]
        self.assertEqual(cli.cli_claude.question_arguments('Pick',labels)['options'],labels)

    def test_queued_supplement_cannot_approve_codex_request(self):
        old = {'id': 'old-note', 'text': '允许'}
        inbox = Inbox([old], answers=[{'id': 'fresh-denial', 'text': '拒绝'}])
        with patch.dict(os.environ, {'MW_TEST_CODEX_SCENARIO': 'approval'}):
            self.assertEqual(self.run_cli(inbox=inbox), 0, self.events)
        response = next(e for e in self.records() if e.get('id') == 'approval-one')
        self.assertEqual(response['result']['decision'], 'decline')
        later = [e['params']['input'] for e in self.records() if e.get('method')=='turn/start'][1:]
        self.assertEqual(later, [[{'type':'text','text':'允许'}]])
        self.assertTrue(any(e['type'] == 'input_ack' and e['ids'] == ['fresh-denial'] for e in self.events))
        self.assertEqual(sum(e['type']=='input_ack' and e['ids']==['old-note'] for e in self.events),1)

    def test_steering_ack_only_after_rpc_success(self):
        with patch.dict(os.environ,{'MW_TEST_CODEX_SCENARIO':'steer'}):
            self.assertEqual(self.run_cli(inbox=Inbox([{'id':'steer1','text':'new user fact'}])),0)
        steer=next(e for e in self.records() if e.get('method')=='turn/steer')['params']
        self.assertEqual(steer['expectedTurnId'],'turn-one')
        self.assertEqual(steer['input'][0]['text'],'new user fact')

    def test_compact_and_review_are_rpc_not_prompts(self):
        self.assertEqual(self.run_cli(),0)
        self.request['cli_command']={'name':'compact','arguments':''}
        self.assertEqual(self.run_cli(),0)
        self.assertTrue(any(e.get('method')=='thread/compact/start' for e in self.records()))
        self.request['cli_command']={'name':'review','arguments':'boundary changes'}
        self.assertEqual(self.run_cli(),0)
        review=next(e for e in self.records() if e.get('method')=='review/start')
        self.assertEqual(review['params']['target'],{'type':'custom','instructions':'boundary changes'})

    def test_only_the_promoted_queue_entry_steers_then_remaining_notes_start_same_thread(self):
        notes = [{'id':'hold','kind':'note','text':'after completion','send_now':False},
                 {'id':'promote','kind':'note','text':'right now','send_now':False},
                 {'id':'flush','kind':'flush','text':'','send_now':True,'input_id':'promote'},
                 {'id':'stale','kind':'answer','question_id':'expired-card','text':'unrelated'}]
        with patch.dict(os.environ,{'MW_TEST_CODEX_SCENARIO':'steer'}):
            self.assertEqual(self.run_cli(inbox=Inbox(notes)),0,self.events)
        calls = [r for r in self.records() if r.get('method') in ('turn/steer','turn/start')]
        self.assertEqual([r['method'] for r in calls],['turn/start','turn/steer','turn/start'])
        self.assertEqual([r['params']['threadId'] for r in calls],['thread-one']*3)
        self.assertEqual([r['params']['input'][0]['text'] for r in calls[1:]],['right now','after completion'])
        self.assertEqual([e['ids'] for e in self.events if e['type']=='input_ack'],[['promote'],['hold']])
        self.assertEqual(self.events[-1]['usage']['input_tokens'],22)
        self.assertEqual(self.events[-1]['steps'],2)

    def test_busy_protocol_stream_delivers_without_waiting_for_idle(self):
        with patch.dict(os.environ,{'MW_TEST_CODEX_SCENARIO':'busy'}):
            self.assertEqual(self.run_cli(inbox=Inbox([{'id':'now','text':'continue','send_now':True}])),0)
        self.assertEqual([r['method'] for r in self.records() if r.get('method')=='turn/steer'],['turn/steer'])

    def test_explicit_no_active_turn_rejection_delivers_once_in_the_next_turn(self):
        with patch.dict(os.environ,{'MW_TEST_CODEX_SCENARIO':'race'}):
            self.assertEqual(self.run_cli(inbox=Inbox([{'id':'now','text':'late note','send_now':True}])),0)
        self.assertEqual([r['method'] for r in self.records() if r.get('method') in ('turn/steer','turn/start')],
                         ['turn/start','turn/steer','turn/start'])
        self.assertEqual([e['ids'] for e in self.events if e['type']=='input_ack'],[['now']])

    def test_other_rejections_do_not_ack_or_repeat_an_uncertain_steer(self):
        with patch.dict(os.environ,{'MW_TEST_CODEX_SCENARIO':'unknown'}):
            self.assertEqual(self.run_cli(inbox=Inbox([{'id':'now','text':'once','send_now':True}])),1)
        self.assertFalse(any(e['type']=='input_ack' for e in self.events))
        self.assertEqual(sum(r.get('method')=='turn/start' for r in self.records()),1)

    def test_command_deltas_and_typed_tool_errors_are_correlated_by_item(self):
        turn=cli.Turn(self.emit,None)
        turn.thread_id='main'
        for item,src in [('first','stdout one'),('second','stderr two')]:
            turn.notify('item/commandExecution/outputDelta',{'threadId':'main','itemId':item,'delta':src})
        for item,exit_code in [('second',9),('first',0)]:
            turn.notify('item/completed',{'threadId':'main','item':{'id':item,'type':'commandExecution','command':'fixture','exitCode':exit_code}})
        self.assertEqual([event['status'] for event in self.events[:2]], ['running', 'running'])
        first, second = self.events[-2:]
        self.assertEqual((first['call_id'],first['status'],first['result']['aggregatedOutput'],first['result']['error_summary']),
                         ('second','error','stderr two','退出码 9'))
        self.assertEqual((second['call_id'],second['status'],second['result']['aggregatedOutput']),('first','complete','stdout one'))
        turn.notify('item/completed',{'item':{'id':'mcp','type':'mcpToolCall','tool':'read','result':{'isError':True,'content':[{'type':'text','text':'missing'}]}}})
        self.assertEqual((self.events[-1]['status'],self.events[-1]['result']['error_summary']),('error','missing'))
        turn.notify('item/completed',{'item':{'id':'native-receipt','type':'functionCallOutput','name':'read','output':'native output'}})
        self.assertEqual(self.events[-1]['result']['output'],'native output')

    def test_live_command_output_keeps_parameters_and_terminal_state(self):
        turn = cli.Turn(self.emit, None)
        turn.thread_id = 'main'
        item = {'id': 'cmd', 'type': 'commandExecution', 'command': 'python fixture.py', 'cwd': '/fixture'}
        turn.notify('item/started', {'threadId': 'main', 'item': item})
        turn.notify('item/commandExecution/outputDelta', {'threadId': 'main', 'itemId': 'cmd', 'delta': 'live output'})
        live = self.events[-1]
        self.assertEqual((live['call_id'], live['status'], live['arguments']['command']), ('cmd', 'running', 'python fixture.py'))
        self.assertEqual(live['result']['aggregatedOutput'], 'live output')
        turn.notify('item/completed', {'threadId': 'main', 'item': {**item, 'exitCode': 0, 'aggregatedOutput': 'complete output'}})
        count = len(self.events)
        for method in ('item/commandExecution/outputDelta', 'item/mcpToolCall/progress'):
            turn.notify(method, {'threadId': 'main', 'itemId': 'cmd', 'delta': 'late', 'message': 'late'})
        turn.notify('item/started', {'threadId': 'main', 'item': item})
        self.assertEqual(len(self.events), count)
        self.assertEqual(self.events[-1]['result']['aggregatedOutput'], 'complete output')

    def test_live_output_preview_has_explicit_truncation_marker(self):
        turn = cli.Turn(self.emit, None)
        turn.thread_id = 'main'
        turn.notify('item/commandExecution/outputDelta', {'threadId': 'main', 'itemId': 'cmd', 'delta': 'X' * 5000})
        self.assertTrue(self.events[-1]['result']['aggregatedOutput'].endswith('…（已截断）'))
        turn.notify('item/completed', {'threadId': 'main', 'item': {'id': 'cmd', 'type': 'commandExecution', 'exitCode': 0}})
        self.assertTrue(self.events[-1]['result']['aggregatedOutput'].endswith('…（已截断）'))

    def test_live_file_patch_and_mcp_progress_are_correlated_with_tool_receipts(self):
        turn = cli.Turn(self.emit, None)
        turn.thread_id = 'main'
        changes = [{'path': '/fixture/file.py', 'kind': {'type': 'update'}, 'diff': '-old\n+new'}]
        turn.notify('item/started', {'threadId': 'main', 'item': {'id': 'patch', 'type': 'fileChange', 'changes': []}})
        turn.notify('item/fileChange/patchUpdated', {'threadId': 'main', 'itemId': 'patch', 'changes': changes})
        self.assertEqual(self.events[-1]['arguments']['changes'], changes)
        turn.notify('item/fileChange/outputDelta', {'threadId': 'main', 'itemId': 'patch', 'delta': 'patch applied'})
        self.assertEqual((self.events[-1]['call_id'], self.events[-1]['result']['aggregatedOutput']), ('patch', 'patch applied'))
        turn.notify('item/completed', {'threadId': 'main', 'item': {'id': 'patch', 'type': 'fileChange', 'status': 'completed'}})
        self.assertEqual(self.events[-1]['arguments']['changes'], changes)
        turn.notify('item/started', {'threadId': 'main', 'item': {'id': 'mcp', 'type': 'mcpToolCall', 'server': 'fixture', 'tool': 'lookup'}})
        turn.notify('item/mcpToolCall/progress', {'threadId': 'main', 'itemId': 'mcp', 'message': 'Found 3 items'})
        self.assertEqual((self.events[-1]['arguments']['server'], self.events[-1]['result']['text']), ('fixture', 'Found 3 items'))

    def test_child_public_text_and_plan_are_kept_outside_parent_final(self):
        turn = cli.Turn(self.emit, None)
        turn.thread_id = 'main'
        turn.bind_child('reader', 'main', 'spawn', 'Reader')
        for phase in ('commentary', 'final_answer'):
            turn.notify('item/completed', {'threadId': 'reader', 'item': {'id': phase, 'type': 'agentMessage', 'phase': phase, 'text': 'child ' + phase}})
        turn.notify('item/completed', {'threadId': 'reader', 'item': {'id': 'plan', 'type': 'plan', 'text': 'public proposed plan'}})
        self.assertEqual(len(self.events), 3)
        self.assertTrue(all(event['type'] == 'text' and event['segment']['final'] is False for event in self.events))
        self.assertTrue(all(event['agent_id'] == 'reader' and event['parent_call_id'] == 'spawn' and event['text'].startswith('子代理 Reader\n\n') for event in self.events))
        self.assertEqual(turn.final, [])
        self.assertFalse(turn.done)

    def test_structured_plan_updates_reuse_turn_identity_and_normalize_status(self):
        turn = cli.Turn(self.emit, None)
        turn.thread_id = 'main'
        params = {'threadId': 'main', 'turnId': 'turn1', 'explanation': 'fixture plan', 'plan': [
            {'step': 'Read', 'status': 'completed'}, {'step': 'Edit', 'status': 'inProgress'}, {'step': 'Check', 'status': 'pending'}]}
        turn.notify('turn/plan/updated', params)
        turn.notify('turn/plan/updated', {**params, 'explanation': 'updated plan'})
        self.assertEqual([event['call_id'] for event in self.events], ['plan-turn1', 'plan-turn1'])
        self.assertTrue(all(event['name'] == 'cli_plan' and event['status'] == 'complete' and event['result'] == {'ok': True} for event in self.events))
        self.assertEqual([step['status'] for step in self.events[-1]['arguments']['todos']], ['completed', 'in_progress', 'pending'])
        self.assertEqual(self.events[-1]['arguments']['explanation'], 'updated plan')

    def test_permissions_respect_native_offered_decisions_and_decline_stale_turn(self):
        from unittest.mock import Mock
        host=Mock(mode='full',approval='ask')
        host.ask.return_value='允许'
        turn=cli.Turn(self.emit,host)
        turn.thread_id='main'
        turn.turn_id='current'
        method='item/commandExecution/requestApproval'
        params={'threadId':'main','turnId':'current','itemId':'exec','command':'fixture','availableDecisions':['acceptForSession','cancel']}
        self.assertEqual(turn.approval(method,params),{'result':{'decision':'cancel'}})
        self.assertIn('error',turn.approval(method,dict(params,turnId='stale')))
        host.ask.assert_not_called()
        self.assertEqual(turn.approval(method,dict(params,availableDecisions=['accept','decline'])),{'result':{'decision':'accept'}})
        self.assertEqual(host.ask.call_args.kwargs,{'interaction_kind':'permission'})
        self.assertEqual(host.ask.call_args.args[2],{'related_call_id':'exec'})

    def test_protocol_and_unbound_compaction_fail_before_process(self):
        self.item.update(base_url='https://fixture.invalid',cli_api_protocol='anthropic')
        self.assertEqual(self.run_cli(),1)
        self.assertFalse(self.log.exists())
        self.item.pop('base_url')
        self.request['cli_command']={'name':'compact'}
        self.assertEqual(self.run_cli(),1)
        self.assertFalse(self.log.exists())

    def test_api_configuration_has_only_ephemeral_token(self):
        from types import SimpleNamespace
        gateway=SimpleNamespace(url='http://127.0.0.1:9999',token='ephemeral')
        self.item.update(base_url='https://fixture.invalid',cli_api_protocol='responses')
        env=cli.child_env(self.root,self.item,gateway)
        self.assertEqual(env['MW_CODEX_API_KEY'],'ephemeral')
        self.assertTrue(Path(env['CODEX_HOME']).is_relative_to(self.root))
        command=cli.build_command(['codex'],self.item,cli.default_options(),'full',gateway)
        self.assertNotIn('ephemeral',' '.join(command))
        self.assertNotIn('--dangerously-bypass-approvals-and-sandbox',command)

    def test_gateway_passes_the_known_model_window(self):
        # Codex knows only its own families; a gateway model needs model_context_window (2026-12-06).
        from types import SimpleNamespace
        gateway=SimpleNamespace(url='http://127.0.0.1:9999',token='ephemeral')
        self.item.update(base_url='https://fixture.invalid',cli_api_protocol='responses')
        def window(model, gateway=gateway, **item):
            command=cli.build_command(['codex'],{**self.item,**item},cli.default_options(),'full',gateway,model=model)
            values=[part.split('=',1)[1] for part in command if part.startswith('model_context_window=')]
            return int(values[0]) if values else None
        self.assertEqual(window('gpt-6.2-sol'),922000)
        self.assertEqual(window('grok-4.7'),500000)
        self.assertEqual(window('claude-opus-5-5',context_window_tokens=200000),200000)  # source declaration first
        self.assertIsNone(window('fixture-model'))   # unknown: Codex keeps its own default
        self.assertIsNone(window('gpt-6.2-sol',gateway=None))   # native login: Codex knows its models
        self.assertIsNone(window(''))

    def test_model_discovery_is_catalog_only(self):
        rows=cli.list_models(refresh=True,timeout=3)
        self.assertEqual(rows[0]['id'],'declared-model')
        self.assertEqual(rows[0]['supported_reasoning_efforts'], ['high', 'ultra'])
        self.assertEqual(rows[0]['default_reasoning_effort'], 'high')
        self.assertFalse(any(e.get('method') in ('turn/start','thread/start') for e in self.records()))

    def test_skills_discovery_and_native_turn_use_exact_workspace(self):
        data = cli.info('skills', 3, data_dir=self.root, workspace=self.root, item=self.item)
        self.assertTrue(data['ok'], data)
        self.assertIn('fixture', data['text'])
        self.assertNotIn('disabled', data['text'])
        self.assertFalse(any(e.get('method') in ('turn/start', 'thread/start') for e in self.records()))
        self.request['cli_command'] = {'name': 'skill', 'arguments': 'fixture do this'}
        self.assertEqual(self.run_cli(), 0, self.events)
        turn = next(e['params'] for e in self.records() if e.get('method') == 'turn/start')
        self.assertEqual(turn['input'], [{'type': 'skill', 'path': '/fixture/SKILL.md', 'name': 'fixture'},
                                         {'type': 'text', 'text': 'do this'}])

    def test_unknown_disabled_or_ambiguous_skill_never_starts_thread(self):
        for name, scenario in [('disabled','ok'), ('fixture','ambiguous'), ('/untrusted/SKILL.md','ok')]:
            with self.subTest(name=name), patch.dict(os.environ, {'MW_TEST_CODEX_SCENARIO':scenario}):
                self.request['cli_command'] = {'name': 'skill', 'arguments': name}
                self.assertEqual(self.run_cli(), 1)
        self.assertFalse(any(e.get('method') in ('turn/start','thread/start') for e in self.records()))
        with patch.object(cli.RPC, 'call', return_value={'data':[{'cwd':str(self.root/'elsewhere'), 'skills':[]}]}):
            with self.assertRaisesRegex(ValueError, '当前项目'):
                cli._project_skills(cli.RPC(None, None, None), self.root)

    def test_parent_result_excludes_commentary_and_child_completion(self):
        state = cli.Turn(self.emit, None)
        state.thread_id = 'parent'
        state.notify('turn/completed', {'threadId':'child', 'turn':{'status':'completed'}})
        self.assertFalse(state.done)
        for phase in ('commentary','final_answer'):
            state.notify('item/completed', {'threadId':'parent', 'item':{'type':'agentMessage', 'phase':phase, 'text':phase}})
        self.assertEqual(state.final, ['final_answer'])
        state.notify('thread/tokenUsage/updated', {'threadId':'parent','tokenUsage':{'last':{'reasoningOutputTokens':8}}})
        self.assertEqual(state.usage['output_tokens_details'], {'reasoning_tokens':8})

    def test_terminal_keeps_selected_sandbox_and_gateway(self):
        from types import SimpleNamespace
        options = cli.default_options()
        gateway = SimpleNamespace(url='http://127.0.0.1:9999')
        cmd = cli.build_command(['codex'], self.item, options, 'full', gateway, interactive=True)
        server = cli.build_command(['codex'], self.item, options, 'full', gateway)
        self.assertEqual(cmd, [server[0]] + server[4:])
        self.assertNotIn('app-server', cmd)

    def test_partial_refresh_keeps_last_complete_directory(self):
        first = cli.list_models(refresh=True, timeout=3)
        page = {'data': [{'model': 'partial'}], 'nextCursor': 'cursor-1'}
        with patch.object(cli.RPC, 'call', side_effect=[{}, page, RuntimeError('second page unavailable')]):
            with self.assertRaises(ValueError):
                cli.list_models(refresh=True, timeout=3)
        self.assertEqual(cli.cached_models(), first)

    def test_image_input_is_not_silently_dropped(self):
        request={'messages':[{'role':'user','content':[{'type':'text','text':'look'},
            {'type':'image_url','image_url':{'url':'data:image/png;base64,AAAA'}}]}]}
        self.assertTrue(any(x['type']=='image' for x in cli.user_input(request)))
        request['messages'][0]['content']=[{'type':'image','mime':'image/png','data':'AAAA'}]
        self.assertEqual(cli.user_input(request)[0]['url'],'data:image/png;base64,AAAA')

    def test_source_account_snapshot_changes_binding(self):
        from cli_adapter_common import source_binding
        first={**self.item,'api_source_id':'source','api_source_snapshot':{'auth':{'key_ref':'one'}}}
        second={**first,'api_source_snapshot':{'auth':{'key_ref':'two'}}}
        self.assertNotEqual(source_binding(first),source_binding(second))

    def test_read_mode_cannot_restore_write_sandbox(self):
        self.request['mode']='read'
        self.assertEqual(self.run_cli(),0)
        start=next(e for e in self.records() if e.get('method')=='thread/start')['params']
        self.assertEqual(start['sandbox'],'read-only')
        self.assertEqual(start['approvalPolicy'],'never')

    def test_api_source_service_tier_passed_to_gateway(self):
        self.item.update(base_url='https://fixture.invalid', cli_api_protocol='responses',
                         options={'service_tier': 'ultrafast'},
                         model_overrides={'other-model': {'options': {'service_tier': 'priority'}}})
        captured = {}
        real_gateway = cli.Gateway
        def make_gateway(*args, **kwargs):
            captured['service_tier'] = kwargs.get('service_tier')
            return real_gateway(*args, **kwargs)
        with patch.object(cli, 'Gateway', side_effect=make_gateway), \
                patch('cli_adapter_common.source_key', return_value='ephemeral-upstream'):
            self.assertEqual(self.run_cli(), 0, self.events)
        resolver = captured.get('service_tier')
        self.assertTrue(callable(resolver))
        self.assertEqual(resolver('gpt-6.2-astra'), 'ultrafast')
        self.assertEqual(resolver('other-model'), 'priority')


if __name__=='__main__': unittest.main()
