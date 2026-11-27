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

FAKE = r'''
import json, os, sys
scenario=os.environ.get('MW_TEST_CODEX_SCENARIO','ok')
def out(value): print(json.dumps(value),flush=True)
def note(method,params): out({'method':method,'params':params})
def finish():
 note('item/agentMessage/delta',{'delta':'fixture answer'})
 note('item/completed',{'item':{'id':'a1','type':'agentMessage','text':'fixture answer'}})
 note('thread/tokenUsage/updated',{'tokenUsage':{'last':{'inputTokens':11,'cachedInputTokens':3,'outputTokens':4}}})
 note('turn/completed',{'turn':{'id':'turn-one','status':'failed' if scenario=='failed' else 'completed','error':{'message':'synthetic failure'} if scenario=='failed' else None}})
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
 if method in ('thread/start','thread/resume'): result={'thread':{'id':'thread-one'}}
 if method=='model/list': result={'data':[{'id':'declared-model','model':'declared-model','displayName':'Declared model','isDefault':True,'supportedReasoningEfforts':[{'reasoningEffort':'high'},{'reasoningEffort':'ultra'}],'defaultReasoningEffort':'high'}],'nextCursor':None}
 if method=='skills/list':
  skill={'name':'fixture','enabled':True,'scope':'repo','path':'/fixture/SKILL.md'}
  skills=[skill,skill] if scenario=='ambiguous' else [skill,dict(skill,name='disabled',enabled=False)]
  result={'data':[{'cwd':value['params']['cwds'][0],'skills':skills,'errors':[]}]}
 if method in ('turn/start','review/start'): result={'turn':{'id':'turn-one'}}
 out({'id':value['id'],'result':result})
 if method in ('turn/start','review/start'):
  note('turn/started',{'turn':{'id':'turn-one'}})
  if scenario=='approval': out({'id':'approval-one','method':'item/commandExecution/requestApproval','params':{'command':'echo synthetic','cwd':'fixture'}})
  elif scenario=='question': out({'id':'question-one','method':'item/tool/requestUserInput','params':{'questions':[{'id':'q1','question':'Which?','options':[{'label':'A'},{'label':'B'}]}]}})
  elif scenario!='steer': finish()
 elif method=='turn/steer': finish()
 elif method=='thread/compact/start': note('thread/compacted',{'threadId':'thread-one'})
'''


class Inbox:
    enabled = True
    def __init__(self, notes=(), answers=()):
        self.queue, self.answers, self.events, self.released = list(notes), list(answers), [], 0
    def take(self):
        waiting = sum(e['type'] == 'tool' and e.get('name') == 'ask_user' and e.get('status') == 'waiting' for e in self.events)
        if self.answers and waiting > self.released:
            self.queue.append(self.answers.pop(0))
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

    def test_failed_terminal_never_result(self):
        with patch.dict(os.environ,{'MW_TEST_CODEX_SCENARIO':'failed'}): self.assertEqual(self.run_cli(),1)
        self.assertFalse(any(e['type']=='result' for e in self.events))

    def test_model_change_cannot_compact_or_resume_previous_thread(self):
        self.assertEqual(self.run_cli(),0)
        self.request.update(model='other-model',cli_command={'name':'compact','arguments':''})
        old=self.records()
        self.assertEqual(self.run_cli(),1)
        self.assertEqual(self.records(),old)
        self.request.pop('cli_command')
        self.assertEqual(self.run_cli(),0)
        self.assertEqual(sum(e.get('method')=='thread/start' for e in self.records()),2)
        self.assertFalse(any(e.get('method')=='thread/resume' for e in self.records()))
        self.assertEqual(self.run_cli(),0)
        self.assertTrue(any(e.get('method')=='thread/resume' for e in self.records()))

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

    def test_question_response_routed(self):
        with patch.dict(os.environ,{'MW_TEST_CODEX_SCENARIO':'question'}):
            self.assertEqual(self.run_cli(inbox=Inbox(answers=[{'id':'human2','text':'B'}])),0)
        response=next(e for e in self.records() if e.get('id')=='question-one')
        self.assertEqual(response['result']['answers'],{'q1':{'answers':['B']}})

    def test_queued_supplement_cannot_approve_codex_request(self):
        old = {'id': 'old-note', 'text': '允许'}
        inbox = Inbox([old], answers=[{'id': 'fresh-denial', 'text': '拒绝'}])
        with patch.dict(os.environ, {'MW_TEST_CODEX_SCENARIO': 'approval'}):
            self.assertEqual(self.run_cli(inbox=inbox), 0, self.events)
        response = next(e for e in self.records() if e.get('id') == 'approval-one')
        self.assertEqual(response['result']['decision'], 'decline')
        self.assertIn(old, inbox.queue)
        self.assertTrue(any(e['type'] == 'input_ack' and e['ids'] == ['fresh-denial'] for e in self.events))
        self.assertFalse(any(e['type'] == 'input_ack' and 'old-note' in e['ids'] for e in self.events))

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


if __name__=='__main__': unittest.main()
