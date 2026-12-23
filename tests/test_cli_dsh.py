"""DSH headless fixture exercises terminal semantics, source binding and profile policy."""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import cli_dsh as cli

FAKE=r'''
import json,os,sys
args=sys.argv[1:]; prompt=sys.stdin.read()
config=json.load(open(args[args.index('--patch')+1],encoding='utf-8'))
with open(os.environ['MW_TEST_DSH_LOG'],'a',encoding='utf-8') as f: f.write(json.dumps({'args':args,'prompt':prompt,'config':config})+'\n')
def out(value): print(json.dumps(value),flush=True)
out({'type':'session','sessionId':'dsh-one'})
out({'type':'tool_call','callId':'t1','tool':'read_file','input':{'path':'fixture.txt'}})
out({'type':'tool_result','callId':'t1','status':'completed','result':'synthetic'})
out({'type':'status','phase':'step_end','usage':{'inputTokens':12,'outputTokens':5}})
out({'type':'status','phase':'turn_end','reason':'error' if os.environ.get('MW_TEST_DSH_FAIL')=='1' else 'completed'})
out({'type':'final','text':'synthetic final'})
'''

class Gateway:
    def __init__(self,*args,**kwargs): self.url='http://127.0.0.1:9999';self.token='fake-local-only'
    def __enter__(self): return self
    def __exit__(self,*args): return False

class DSHTests(unittest.TestCase):
    def test_native_model_effort_omits_even_a_saved_disabled_level(self):
        source = {'cli_api_protocol':'chat_completions', 'options':{'thinking':{'type':'disabled'}, 'reasoning_effort':'max'}}
        config = cli.patch_config(source, 'deepseek-flash', 'http://127.0.0.1:1', cli.default_options(),
                                  'full', self.root, 'model')
        provider = config[-1]['config']['providers']['mw-api']
        self.assertNotIn('reasoningEffort', config[0]['config'])
        self.assertNotIn('reasoning', provider)
        self.assertNotIn('reasoningEfforts', provider['models'][0])

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='mw-test-dsh-');self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.script=self.root/'fake.py';self.script.write_text(FAKE,encoding='utf-8')
        self.log=self.root/'observed.jsonl'
        self.request={'workspace':str(self.root),'data_dir':str(self.root/'data'),'chat_id':'synthetic-chat',
                      'model':'deepseek-flash','mode':'full','messages':[{'role':'user','content':'synthetic task'}]}
        self.item={'id':'source','protocol':'cli_dsh','cli_api_protocol':'chat_completions','base_url':'https://fixture.invalid'}
        for p in [patch.object(cli,'DSH_COMMAND',[sys.executable,'-B',str(self.script)]),patch.object(cli,'Gateway',Gateway),
                  patch.object(cli.common,'source_key',return_value='upstream-secret'),patch.dict(os.environ,{'MW_TEST_DSH_LOG':str(self.log),'MW_TEST_DSH_FAIL':'0'})]:
            p.start();self.addCleanup(p.stop)
        self.events=[]
    def emit(self,kind,**value): self.events.append({'type':kind,**value})
    def run_cli(self): return cli.run(self.request,self.emit,self.item,rules='简体中文，证据先行。')
    def records(self): return [json.loads(line) for line in self.log.read_text().splitlines()]
    def test_turn_mapping_and_no_api_key_on_disk(self):
        self.assertEqual(self.run_cli(),0,self.events)
        row=self.records()[0]
        config={x['id']:x for x in row['config']}
        self.assertEqual(config['sandbox-policy']['config']['mode'],'workspace-write')
        self.assertEqual(config['approval']['config']['policy'],'never')
        self.assertIn('简体中文',row['prompt'])
        self.assertNotIn('upstream-secret',json.dumps(row))
        self.assertEqual(self.events[-1]['type'],'result')
        self.assertEqual(self.events[-1]['usage']['input_tokens'],12)
        self.assertFalse(list((self.root/'data/cli-homes').rglob('*.patch.yml')))
    def test_resume_only_same_source_and_permission(self):
        self.assertEqual(self.run_cli(),0)
        self.assertEqual(self.run_cli(),0)
        self.assertIn('--session-id',self.records()[-1]['args'])
        self.request['mode']='read'
        self.assertEqual(self.run_cli(),0)
        self.assertNotIn('--session-id',self.records()[-1]['args'])
        config={x['id']:x for x in self.records()[-1]['config']}
        self.assertEqual(config['sandbox-policy']['config']['mode'],'read-only')

    def test_known_model_change_creates_a_separate_native_journal(self):
        self.assertEqual(self.run_cli(),0)
        first = self.records()[-1]['args']
        self.request['model']='alternate-fixture'
        self.assertEqual(self.run_cli(),0)
        second = self.records()[-1]['args']
        self.assertNotIn('--session-id',second)
        self.assertNotEqual(Path(first[first.index('--patch')+1]).parent,
                            Path(second[second.index('--patch')+1]).parent)
        self.assertEqual(self.run_cli(),0)
        self.assertIn('--session-id',self.records()[-1]['args'])

    def test_legacy_same_model_session_can_resume_until_search_is_enabled(self):
        source=cli.common.source_binding(self.item)
        legacy=source+':full:workspace-write'
        cli.save_conversation(self.request['data_dir'],self.request['chat_id'],'older-id',self.request['model'],legacy)
        self.assertEqual(self.run_cli(),0)
        self.assertIn('older-id',self.records()[-1]['args'])
        cli.save_options(self.request['data_dir'],{'session_history':True})
        self.assertEqual(self.run_cli(),0)
        self.assertNotIn('--session-id',self.records()[-1]['args'])
        self.assertIn('mw-tool-session-query',str(self.records()[-1]['config']))

    def test_child_id_requires_native_spawn_receipt(self):
        mapper=cli.Mapper(self.emit)
        for name, expected in [('read',None),('subagent','child-one')]:
            mapper.feed({'type':'tool_call','callId':'tool','tool':name,'input':{}})
            mapper.feed({'type':'tool_result','callId':'tool','status':'completed','result':'started subagent child-one'})
            self.assertEqual(self.events[-1].get('target_agent_id'),expected)

    def test_api_version_and_native_permission_policy(self):
        self.assertFalse(cli.interactive_available())
        settings={**cli.default_options(),'approval':'ask'}
        for mode, sandbox, approval in [('read','read-only','never'),('chat','read-only','never'),
                                        ('full','workspace-write','ask')]:
            native=cli.input_patch(settings,mode)
            preset=next(row['config'] for row in native if row.get('id')=='permission')
            self.assertEqual(preset['presets'][preset['defaultPreset']],{'sandbox':sandbox,'approval':approval})
            self.assertIn('@deepseek-ai/dsh-tool-ask-user',[p['name'] for p in native[-1]['insert']])
        binary=self.root/'@deepseek-ai'/'dsh'/'lib'/'bin.js'
        binary.parent.mkdir(parents=True)
        binary.touch()
        packages=('dsh','dsh-headless','dsh-agent-loop','dsh-user-questions','dsh-tool-ask-user','dsh-llm','dsh-user-approval')
        for package in packages:
            path=binary.parents[2]/package/'package.json'
            path.parent.mkdir(exist_ok=True)
            path.write_text('{"version":"0.2.1-rc.2"}')
        with patch.object(cli,'PINNED_BIN',binary),patch.object(cli,'find_dsh',return_value=['node',str(binary)]):
            self.assertTrue(cli.interactive_available())
            path.write_text('{"version":"other"}')
            self.assertFalse(cli.interactive_available())

    def test_text_attachments_reach_the_headless_input_text_field(self):
        child = MagicMock()
        child.receive.side_effect = [{'type': 'session', 'sessionId': 's1'}, {'type': 'final', 'text': 'ok'}, None]
        child.process.wait.return_value = 0
        inbox = MagicMock(enabled=True)
        inbox.take.return_value = [{'kind': 'note', 'id': 'n', 'text': 'see', 'send_now': True,
                                    'blocks': [{'type': 'text', 'text': 'first'}, {'type': 'text', 'text': 'second'}]},
                                   {'kind': 'note', 'id': 'file', 'text': '', 'blocks': [{'type': 'text', 'text': 'only'}]}]
        with patch.object(cli, 'interactive_available', return_value=True), patch.object(cli.common, 'JsonProcess', return_value=child):
            self.assertEqual(cli.run(self.request, self.emit, self.item, inbox=inbox), 0, self.events)
        self.assertEqual([call.args[0] for call in child.send.call_args_list[1:]], [
            {'kind': 'note', 'id': 'n', 'text': 'see\n\nfirst\n\nsecond', 'send_now': True},
            {'kind': 'note', 'id': 'file', 'text': 'only'}])

    def test_headless_input_rejects_an_unsupported_attachment_before_sending(self):
        with self.assertRaisesRegex(ValueError, '仅支持文本附件'):
            cli._headless_input({'kind': 'note', 'id': 'n', 'blocks': [{'type': 'image'}]})

    def test_interactive_answer_history_and_final_stdout_after_closed_input(self):
        child=MagicMock()
        child.receive.side_effect=[
            {'type':'session','sessionId':'s1'},
            {'type':'mw_ask','id':'q','question':'Approve the fixture?','options':['拒绝'],'permission':True},
            {'type':'mw_decided','id':'q','inputId':'a','answered':True,'text':'拒绝'},
            {'type':'final','text':'done'},None]
        child.process.wait.return_value=0
        child.send.side_effect=[None,BrokenPipeError()]
        inbox=MagicMock(enabled=True)
        inbox.take.return_value=[{'kind':'note','id':'late','text':'queued'}]
        awake=SimpleNamespace(active=True,release=MagicMock(),acquire=MagicMock())
        with patch.object(cli,'interactive_available',return_value=True),patch.object(cli.common,'JsonProcess',return_value=child):
            self.assertEqual(cli.run(self.request,self.emit,self.item,inbox=inbox,awake=awake),0,self.events)
        self.assertEqual([e['ids'] for e in self.events if e['type']=='input_ack'],[['a']])
        question,decision=[e for e in self.events if e['type']=='tool']
        self.assertEqual(question['arguments']['interaction_kind'],'permission')
        self.assertEqual(decision['result']['result'],{'answer':'拒绝','from':'user'})
        awake.release.assert_called_once()
        awake.acquire.assert_called_once()
        self.assertEqual(self.events[-1]['text'],'done')

    def test_pi_ai_counts_reach_workbench_and_include_cached_input(self):
        from usage_stats import normalize_usage
        mapper=cli.Mapper(self.emit)
        mapper.feed({'type':'status','phase':'step_end','usage':{
            'inputTokens':4,'cacheReadTokens':6,'cacheWriteTokens':2,'outputTokens':3,'totalTokens':15}})
        event=self.events[-1]
        normalized=normalize_usage(event['raw'],event['protocol'])
        self.assertEqual((normalized['input_tokens'],normalized['output_tokens'],normalized['cache_read_tokens'],
                          normalized['cache_write_tokens'],normalized['uncached_input_tokens']),(12,3,6,2,4))
        self.assertEqual(mapper.usage,{'input_tokens':12,'output_tokens':3})
    def test_failed_turn_with_zero_exit_is_not_success(self):
        with patch.dict(os.environ,{'MW_TEST_DSH_FAIL':'1'}): self.assertEqual(self.run_cli(),1)
        self.assertFalse(any(e['type']=='result' for e in self.events))
    def test_protocol_profiles(self):
        for protocol,kind in cli.API_TYPES.items():
            cfg=cli.patch_config({'cli_api_protocol':protocol},'m','http://127.0.0.1:1',cli.default_options(),'full',self.root)
            self.assertEqual(cfg[-1]['config']['providers']['mw-api']['api'],kind)
    def test_unsupported_command_and_image_never_sent(self):
        self.request['cli_command']={'name':'compact'}
        self.assertEqual(self.run_cli(),1)
        self.request.pop('cli_command')
        self.request['messages'][-1]['content']=[{'type':'image_url','image_url':{'url':'data:image/png;base64,AAAA'}}]
        self.assertEqual(self.run_cli(),1)
        self.assertFalse(self.log.exists())
    def test_settings_and_capabilities_are_explicit(self):
        cli.save_options(self.root,{'max_tokens':32000})
        self.assertEqual(cli.load_options(self.root)['max_tokens'],32000)
        self.assertFalse(cli.describe(self.root)['capabilities']['input'])
        with self.assertRaises(ValueError): cli.save_options(self.root,{'approval':'allow'})

    def test_declared_model_budgets_and_reasoning_inherited(self):
        source={**self.item,'max_output_tokens':32000,'context_window_tokens':1000000,
                'options':{'thinking':{'type':'enabled'},'reasoning_effort':'high'},
                'model_overrides':{'deepseek-flash':{'max_output_tokens':48000}}}
        cfg=cli.patch_config(source,'deepseek-flash','http://127.0.0.1:1',cli.default_options(),'full',self.root)
        provider=cfg[-1]['config']['providers']['mw-api']
        self.assertEqual(provider['models'][0]['contextWindow'],1000000)
        self.assertEqual(provider['models'][0]['maxTokens'],48000)
        self.assertEqual(cfg[0]['config']['reasoningEffort'],'high')
        custom=cli.default_options();custom.update(max_tokens=8192,context_window=32768)
        cfg=cli.patch_config(source,'deepseek-flash','http://127.0.0.1:1',custom,'full',self.root)
        self.assertEqual(cfg[-1]['config']['providers']['mw-api']['models'][0]['contextWindow'],32768)

    def test_registered_and_unknown_model_windows(self):
        import providers
        def window(model):
            cfg=cli.patch_config(self.item,model,'http://127.0.0.1:1',cli.default_options(),'full',self.root)
            return cfg[-1]['config']['providers']['mw-api']['models'][0]['contextWindow']
        self.assertEqual(window('gpt-6.2-sol'),922000)
        # Unknown: the shared long-context assumption (was a separate 131072 fallback).
        self.assertEqual(window('fixture-unlisted-model'),providers.ASSUMED_CONTEXT_WINDOW_TOKENS)

    def test_skill_directories_reach_the_native_filesystem_provider(self):
        skill_dir = self.root / 'skills'
        skill_dir.mkdir()
        cli.save_options(self.root / 'data', {'skill_dirs': [str(skill_dir)]})
        self.assertEqual(self.run_cli(), 0)
        patch = {row['id']: row for row in self.records()[0]['config']}
        self.assertEqual(patch['skill-filesystem']['config'], {'customSkillDirs': [str(skill_dir)]})

    def test_changed_rules_reach_existing_session(self):
        self.assertEqual(self.run_cli(),0)
        self.assertEqual(cli.run(self.request,self.emit,self.item,rules='Updated user convention: preserve evidence.'),0)
        self.assertIn('--session-id',self.records()[-1]['args'])
        self.assertIn('Updated user convention',self.records()[-1]['prompt'])

if __name__=='__main__': unittest.main()
