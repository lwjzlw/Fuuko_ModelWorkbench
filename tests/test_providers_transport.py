"""Offline v2 registry, tool protocol and HTTP security regression tests."""
import base64, copy, errno, json, os, socket, ssl, subprocess, sys, tempfile, threading, time, types, unittest
from pathlib import Path
from unittest.mock import Mock, patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers as registry
import transport

KEY = 'synthetic-private-key-never-real'
TOOLS = [{'name':'read_file','description':'Read a synthetic file','parameters':{'type':'object','properties':{'path':{'type':'string'}},'required':['path']}}]
MESSAGES = [{'role':'user','content':'synthetic task'}]
PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC'
IMAGE = {'type':'image','mime':'image/png','data':PNG}

def record(identity='custom',protocol='anthropic',base='https://synthetic.invalid'):
    return {'id':identity,'label':'Synthetic','vendor':'synthetic','protocol':protocol,'base_url':base,'model':'exact-model',
            'group':'synthetic-group','auth':{'mode':'both' if protocol == 'anthropic' else 'bearer'},
            'models':[{'id':'exact-model','family':'synthetic','tier':'flagship','verified':True,'default':True,'capabilities':['tools']}],
            'capabilities':['tools']}

def sse(*events):
    return '\n\n'.join('data: ' + (event if isinstance(event,str) else json.dumps(event)) for event in events) + '\n\n'

def first_response(protocol):
    if protocol == 'anthropic': return {'model':'returned-model','stop_reason':'tool_use','content':[{'type':'thinking','thinking':'native internal summary','signature':'opaque-native-signature'},{'type':'tool_use','id':'call_1','name':'read_file','input':{'path':'synthetic.txt'}}]}
    if protocol == 'responses': return {'model':'returned-model','status':'completed','output':[{'type':'reasoning','id':'reason_1','summary':[],'encrypted_content':'opaque-native-encrypted'},{'type':'function_call','id':'fc_1','call_id':'call_1','name':'read_file','arguments':'{"path":"synthetic.txt"}','status':'completed'}]}
    return {'model':'returned-model','choices':[{'finish_reason':'tool_calls','message':{'role':'assistant','content':None,'reasoning_content':'native internal summary','tool_calls':[{'id':'call_1','type':'function','function':{'name':'read_file','arguments':'{"path":"synthetic.txt"}'}}]}}]}

def last_response(protocol):
    if protocol == 'anthropic': return {'model':'returned-model','stop_reason':'end_turn','content':[{'type':'text','text':'synthetic done'}]}
    if protocol == 'responses': return {'model':'returned-model','status':'completed','output':[{'type':'message','id':'m1','role':'assistant','content':[{'type':'output_text','text':'synthetic done','annotations':[]}]}]}
    return {'model':'returned-model','choices':[{'finish_reason':'stop','message':{'role':'assistant','content':'synthetic done'}}]}

class LocalGatewayTests(unittest.TestCase):
    item = dict(id='local_llm', vendor='local', protocol='chat_completions')
    url = 'http://127.0.0.1:18081/v1/chat/completions'

    def test_only_known_local_inference_can_wake_console(self):
        with patch.object(Path, 'is_file', return_value=True), \
                patch.object(socket, 'create_connection', side_effect=ConnectionRefusedError) as probe, \
                patch.object(subprocess, 'run') as launch:
            for item,url,payload in [
                (self.item,self.url,None), (self.item,self.url,{'model':'other'}),
                (self.item,self.url.replace('chat/completions','models'),{'model':'auto'}),
                (self.item,self.url.replace('18081','18083'),{'model':'auto'}),
                (dict(self.item,id='other'),self.url,{'model':'auto'}),
                (dict(self.item,api_source_id='other'),self.url,{'model':'auto'})]:
                transport._ensure_local_gateway(item,url,payload)
            probe.assert_not_called()
            transport._ensure_local_gateway(self.item,self.url,{'model':'fast','messages':['private']})
            launch.assert_called_once()
            self.assertEqual(launch.call_args.args[0][-1],'start')
            self.assertNotIn('private',str(launch.call_args))
            launch.side_effect=subprocess.TimeoutExpired('mock',26)
            with self.assertRaises(registry.MicuError):
                transport._ensure_local_gateway(self.item,self.url,{'model':'daily'})

    def test_existing_or_slow_gateway_not_restarted(self):
        with patch.object(Path, 'is_file', return_value=True), \
                patch.object(socket, 'create_connection') as probe, patch.object(subprocess, 'run') as launch:
            transport._ensure_local_gateway(self.item,self.url,{'model':'auto'})
            probe.side_effect=TimeoutError()
            transport._ensure_local_gateway(self.item,self.url,{'model':'auto'})
            launch.assert_not_called()


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='registry-synthetic-',dir=Path(__file__).parent)
        self.addCleanup(self.temp.cleanup)
        registry.configure(self.temp.name)
    def test_timeout_default_unlimited_preserves_explicit_settings_and_bounds(self):
        self.assertEqual(registry.normalize(record())['timeout_seconds'],0)
        for value in (0,1,120,300.5,600):
            with self.subTest(value=value):
                self.assertEqual(registry.normalize({**record(),'timeout_seconds':value})['timeout_seconds'],value)
        for value in (-1,.5,601,True,'600',None,float('nan'),float('inf'),-float('inf')):
            with self.subTest(value=value),self.assertRaises(ValueError):registry.normalize({**record(),'timeout_seconds':value})
    def test_timeout_is_passed_to_http_without_retry(self):
        for explicit,expected in (({},None),({'timeout_seconds':0},None),({'timeout_seconds':120},120)):
            item=registry.normalize({**record(),**explicit})
            with self.subTest(expected=expected),patch.object(transport.urllib.request,'build_opener') as factory:
                response=factory.return_value.open.return_value.__enter__.return_value
                response.read1.side_effect=[b'{"data":[]}',b''];response.headers={'Content-Type':'application/json'}
                transport._request(item,'/v1/messages',{'messages':MESSAGES},key=KEY)
                self.assertEqual(factory.return_value.open.call_args.kwargs['timeout'],expected)
                self.assertEqual(factory.return_value.open.call_count,1)
    def test_models_refresh_is_bounded_even_when_inference_is_unlimited(self):
        registry.save_provider(record())
        with patch.object(registry,'get_key',return_value=KEY),patch.object(transport.urllib.request,'build_opener') as factory:
            response=factory.return_value.open.return_value.__enter__.return_value
            response.read1.side_effect=[b'{"data":[{"id":"exact-model"}]}',b''];response.headers={'Content-Type':'application/json'}
            self.assertEqual(registry.models('custom',refresh=True), [])
            self.assertEqual(registry.get_provider('custom')['models'][0]['id'],'exact-model')
            self.assertEqual(factory.return_value.open.call_args.kwargs['timeout'],30)
            self.assertEqual(factory.return_value.open.call_count,1)
        self.assertEqual(registry.get_provider('custom')['timeout_seconds'],0)
    def test_unlimited_network_error_reports_no_fixed_wait_and_keeps_safe_diagnostics(self):
        item=registry.normalize(record())
        with patch.object(transport.urllib.request,'build_opener') as factory:
            factory.return_value.open.side_effect=TimeoutError(KEY)
            with self.assertRaises(registry.MicuError) as caught:
                transport._request(item,'/v1/messages',{'messages':MESSAGES},key=KEY)
            self.assertIsNone(factory.return_value.open.call_args.kwargs['timeout'])
            self.assertEqual(factory.return_value.open.call_count,1)
        self.assertEqual(caught.exception.diagnostics['timeout_seconds'],0)
        self.assertTrue(caught.exception.diagnostics['unlimited_wait'])
        self.assertIn('未设置固定等待时限',caught.exception.message)
        self.assertNotIn(KEY,caught.exception.message)
    def test_fresh_worker_process_reads_current_timeout_configuration(self):
        script='import mw_paths,providers,sys; providers.configure(sys.argv[1]); print(providers.get_provider("custom")["timeout_seconds"])'
        for fields,expected in (({},0),({'timeout_seconds':120},120)):
            registry.save_provider({**record(),**fields})
            # A fresh Python import is the same configuration boundary used by
            # each foreground/background worker; no API key or request is used.
            result=subprocess.run([sys.executable,'-c',script,self.temp.name],cwd=ROOT,
                capture_output=True,text=True,timeout=10,check=True,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            self.assertEqual(float(result.stdout.strip()),expected)
    def test_create_custom_provider_secret_not_in_json_and_blank_preserves_blob(self):
        saved = registry.save_provider(record(),key=KEY)
        self.assertTrue(saved['configured'])
        config = (Path(self.temp.name)/'providers.json').read_text(encoding='utf-8')
        self.assertNotIn(KEY,config)
        path = Path(self.temp.name)/'credentials/custom.dpapi'
        before = path.read_bytes()
        changed = record(); changed['label'] = 'renamed'
        registry.save_provider(changed,key='  ')
        self.assertEqual(path.read_bytes(),before)
        self.assertEqual(registry.get_key('custom'),KEY)
        self.assertEqual(registry.providers()[0]['label'],'renamed')
    def test_models_cache_no_network_refresh_keeps_verified_metadata(self):
        registry.save_provider(record(), key=KEY)
        with patch.object(transport,'_request',side_effect=AssertionError('no network')):
            self.assertEqual(transport.models('custom'),[])
            self.assertEqual(registry.get_provider('custom')['models'][0]['tier'],'flagship')
        with patch.object(registry,'get_key',return_value=KEY), patch.object(transport,'_request',return_value=('json',{'data':[{'id':'gpt-6.2-astra'},{'id':'exact-model'},{'id':KEY}]})) as send:
            catalog = registry.models('custom',refresh=True)
        self.assertEqual(send.call_count,1)
        self.assertEqual(send.call_args.kwargs['timeout_seconds'],30)
        self.assertEqual(catalog[0]['family'],'gpt')
        self.assertEqual(catalog[0]['tier'],'unknown')
        self.assertFalse(catalog[0]['verified'])
        self.assertEqual(len(catalog), 1)
        self.assertTrue(registry.get_provider('custom')['models'][1]['verified'])
    def test_invalid_config_and_key_in_record_are_rejected(self):
        for change in ({'id':'../escape'},{'base_url':'http://outside.invalid'},{'base_url':'https://user:password@host.invalid'},{'api_key':KEY},{'headers':{'Authorization':KEY}},{'user_agent':'a\r\nsecret'}):
            with self.subTest(change=list(change)),self.assertRaises(ValueError): registry.save_provider({**record(),**change})
        # Built-in CLI sources (agy on PATH) are virtual and never persisted.
        self.assertEqual([row for row in registry.providers() if not row.get('builtin')],[])

    def test_link_refresh_reads_all_owner_pages_and_preserves_other_sources(self):
        registry.save_provider(record())
        registry.save_provider({'id':'linked','protocol':'cli_claude','api_source_id':'custom','model':'exact-model'})
        path = Path(self.temp.name)/'providers.json'
        doc = json.loads(path.read_text(encoding='utf-8'))
        doc['providers'][1]['future_field'] = 'preserve'
        path.write_text(json.dumps(doc), encoding='utf-8')
        with patch.object(registry,'get_key',return_value=KEY), patch.object(transport,'_request',side_effect=[
                ('json',{'data':[{'id':'exact-model'}], 'has_more':True, 'last_id':'exact-model'}),
                ('json',{'data':[{'id':'new-model'}], 'has_more':False})]) as send:
            rows = registry.models('linked',refresh=True)
        self.assertEqual(send.call_args.kwargs['after_model'],'exact-model')
        self.assertEqual(rows, [])
        raw = registry.get_provider('linked')['models']
        self.assertEqual([r['id'] for r in raw],['exact-model','new-model'])
        self.assertTrue(raw[0]['verified'])
        self.assertEqual(rows, registry.models('custom'))
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['providers'][1],doc['providers'][1])
        for bad in ({'data':[{}]}, {'data':[{'id':'partial'}],'has_more':True}, {'data':[], 'success':False}):
            with self.subTest(bad=bad), patch.object(registry,'get_key',return_value=KEY), \
                 patch.object(transport,'_request',return_value=('json',bad)), self.assertRaises(registry.MicuError):
                registry.models('custom',refresh=True)
            self.assertEqual(rows, registry.models('custom'))

    def test_new_chat_models_and_specialized_outputs(self):
        for mid in ('gemini-4-carbon','gemini-4-argon','claude-fable-5-2','k3.1-pro','k3.1-pro-highspeed'):
            m = registry.model_metadata(mid)
            self.assertTrue(m['selectable'])
            self.assertTrue({'text','tools','image_input'} <= set(m['capabilities']))
            self.assertFalse(m['verified'])
            self.assertEqual(registry.context_policy({},mid)['window_kind'],'total')
        for mid in ('gemini-3.1-flash-image','gemini-3.1-flash-tts-preview','wan3.0-video-prime','doubao-seedance-2-5',
                    'gpt-image-2.6-sunburst','omni-moderation-latest','whisper-1','dall-e-3','text-embedding-3-small'):
            self.assertFalse(registry.model_metadata(mid)['selectable'], mid)
    def test_distinct_provider_credentials_and_no_env_fallback(self):
        registry.save_provider(record('one'),key=KEY)
        registry.save_provider(record('two'))
        with patch.dict(os.environ,{'OPENAI_API_KEY':KEY,'MICU_TWO_API_KEY':KEY}):
            with self.assertRaises(registry.MicuError) as caught: registry.get_key('two')
        self.assertEqual(caught.exception.code,'missing_key')
        self.assertEqual(registry.get_key('one'),KEY)
    def test_inferred_families_tiers_and_modalities_are_not_verification(self):
        cases = [('claude-fable-5-1','flagship',['text','tools']),('claude-opus-5-5','flagship',['text','tools']),
                 ('claude-sonnet-5','balanced',['text','tools']),('claude-haiku-5','fast',['text','tools']),
                 ('gemini-3.1-pro-preview','flagship',['text','tools']),('gemini-3.8-flash','fast',['text','tools']),
                 ('gemini-3.1-flash-lite','economy',['text','tools']),('gemini-3-pro-image','flagship',['image']),
                 ('gemini-2.5-flash-preview-tts','fast',['audio']),('gemini-embedding-001','unknown',['embedding']),
                 ('veo-3.1-generate-preview','unknown',['video']),('gemini-robotics-er-1.5-preview','unknown',['non_chat'])]
        for name,tier,caps in cases:
            with self.subTest(name=name):
                model = registry.model_metadata(name)
                self.assertEqual(model['tier'],tier); self.assertEqual([cap for cap in model['capabilities'] if cap != 'image_input'],caps)
                self.assertFalse(model['verified']); self.assertEqual(model['capability_source'],'name_inference')
        wildcard = registry.model_metadata({'id':'gemini-2.5-pro-thinking-*','capabilities':['text','tools'],'verified':True})
        self.assertFalse(wildcard['selectable']); self.assertEqual(wildcard['capabilities'],[])
        self.assertTrue(wildcard['verified'])
    def test_catalog_ranks_grok_numerically_and_preserves_manual_metadata(self):
        item = record(); item['models'] = ['grok-4.9','grok-4.10',{'id':'grok-4.5','tier':'economy','capabilities':['text'],'verified':True}]
        saved = registry.save_provider(item)
        older,newer,manual = registry.get_provider('custom')['models']
        self.assertEqual(older['tier'],'balanced'); self.assertEqual(newer['tier'],'flagship')
        self.assertEqual(manual['tier'],'economy'); self.assertEqual(manual['capabilities'],['text']); self.assertTrue(manual['verified'])
        with patch.object(transport,'_request',side_effect=AssertionError('no network')): registry.reclassify_cached()
        self.assertEqual(registry.models('custom'),saved['models'])
        with patch.object(registry,'get_key',return_value=KEY), patch.object(transport,'_request',return_value=('json',{'data':[{'id':'grok-4.9'},{'id':'grok-4.10'},{'id':'grok-4.11'},{'id':'grok-4.5'}]})):
            refreshed = registry.models('custom',refresh=True)
        self.assertEqual(refreshed, [])
        self.assertEqual([model['tier'] for model in registry.get_provider('custom')['models']],
                         ['balanced','balanced','flagship','economy'])
    def test_deepseek_and_kimi_family_and_reasoning_options(self):
        for name in ('kimi-k3','kimi-k2.7-code','kimi-k2.6','moonshot-v1-32k','k3','k3-256k','kimi-for-coding','kimi-for-coding-highspeed'):
            with self.subTest(name=name):
                metadata = registry.model_metadata(name)
                self.assertEqual(metadata['family'],'kimi'); self.assertEqual([cap for cap in metadata['capabilities'] if cap != 'image_input'],['text','tools'])
                self.assertFalse(metadata['verified'])
        self.assertEqual(registry.model_metadata('kimi-k3')['tier'],'flagship')
        self.assertEqual(registry.model_metadata('kimi-for-coding-highspeed')['tier'],'fast')
        for name,tier in (('deepseek-flash','fast'),('deepseek-v4-pro','flagship')):
            metadata=registry.model_metadata(name)
            self.assertEqual(metadata['family'],'deepseek'); self.assertEqual(metadata['tier'],tier)
            self.assertEqual([cap for cap in metadata['capabilities'] if cap not in ('image_input','text_only')],['text','tools']); self.assertFalse(metadata['verified'])
        item=record(); item['options']={'thinking':{'type':'enabled'},'reasoning_effort':'max'}
        self.assertEqual(registry.save_provider(item)['options'],item['options'])
        for invalid in ({'reasoning_effort':[]},{'reasoning_effort':'secret-url'},{'api_key':KEY}):
            with self.assertRaises(ValueError): registry.normalize({**item,'options':invalid})
    def test_refreshed_catalog_uses_canonical_kimi_family(self):
        registry.save_provider(record())
        with patch.object(registry,'get_key',return_value=KEY),patch.object(transport,'_request',return_value=('json',{'data':[{'id':'kimi-k3'},{'id':'moonshot-v1-32k'},{'id':'k3'}]})):
            models=registry.models('custom',refresh=True)
        self.assertEqual(models, [])
        self.assertEqual([item['family'] for item in registry.get_provider('custom')['models']],['kimi','kimi','kimi'])
    def test_kimi_cli_status_token_and_switch_preserve_existing_key(self):
        item=record('kimi_code','chat_completions',registry.KIMI_CLI_BASE_URL)
        item['model']='k3'
        registry.save_provider(item,key=KEY)
        path=Path(self.temp.name)/'credentials/kimi_code.dpapi'; before=path.read_bytes()
        broker=types.SimpleNamespace(is_available=lambda:True,get_token=lambda:'synthetic-cli-access-token')
        with patch.dict(sys.modules,{'kimi_auth':broker}):
            cli={**item,'auth':{'mode':'kimi_cli'},'user_agent':'kimi-cli-fake'}
            saved=registry.save_provider(cli)
            self.assertTrue(saved['configured']); self.assertTrue(saved['has_key'])
            self.assertEqual(saved['user_agent'],'ModelWorkbench/2.0')
            self.assertEqual(registry.get_key('kimi_code'),'synthetic-cli-access-token')
            self.assertEqual(path.read_bytes(),before)
            with self.assertRaises(ValueError): registry.save_provider(cli,key='another-synthetic-key')
            self.assertEqual(path.read_bytes(),before)
            registry.save_provider(item)
            self.assertEqual(registry.get_key('kimi_code'),KEY)
        self.assertNotIn('synthetic-cli-access-token',(Path(self.temp.name)/'providers.json').read_text())
    def test_kimi_cli_rejects_other_origin_protocol_and_hides_broker_errors(self):
        item=record('kimi_code','chat_completions',registry.KIMI_CLI_BASE_URL); item['auth']={'mode':'kimi_cli'}
        for change in ({'base_url':'https://api.kimi.ai/coding/v1'},{'base_url':'https://api.moonshot.cn/v1'},{'base_url':'https://other.invalid/coding/v1'},{'base_url':'https://api.kimi.com/coding/v1/extra'},{'protocol':'anthropic'},{'protocol':'responses'}):
            with self.assertRaises(ValueError): registry.normalize({**item,**change})
        def broken(): raise RuntimeError(KEY + ' https://private.invalid')
        with patch.dict(sys.modules,{'kimi_auth':types.SimpleNamespace(is_available=lambda:False,get_token=broken)}):
            saved=registry.save_provider(item)
            self.assertFalse(saved['configured']); self.assertFalse(saved['has_key'])
            with self.assertRaises(registry.MicuError) as caught: registry.get_key('kimi_code')
            self.assertEqual(caught.exception.code,'kimi_cli_auth'); self.assertNotIn(KEY,str(caught.exception)); self.assertNotIn('private.invalid',str(caught.exception))
        with patch.dict(sys.modules,{'kimi_auth':types.SimpleNamespace(is_available=broken,get_token=broken)}):
            self.assertFalse(registry.providers()[0]['configured'])
    def test_active_session_auth_switch_refused_before_token_or_http(self):
        external=record('changing','chat_completions','https://external.invalid')
        cli={**external,'base_url':registry.KIMI_CLI_BASE_URL,'auth':{'mode':'kimi_cli'},'model':'k3'}
        broker=types.SimpleNamespace(is_available=lambda:True,get_token=Mock(side_effect=AssertionError('must not read OAuth token')))
        with patch.dict(sys.modules,{'kimi_auth':broker}):
            for initial,changed in ((external,cli),(cli,external)):
                with self.subTest(initial_mode=initial['auth']['mode']):
                    registry.save_provider(initial)
                    session=transport.AgentSession('changing',initial['model'],MESSAGES)
                    registry.save_provider(changed)
                    with patch.object(transport,'_request') as send,patch.object(registry,'_dpapi') as decrypt:
                        with self.assertRaises(registry.MicuError) as caught: session.step()
                        self.assertEqual(caught.exception.code,'config_changed')
                        send.assert_not_called(); decrypt.assert_not_called()
                    broker.get_token.assert_not_called()
    def test_implicit_request_key_checks_bound_endpoint_protocol_and_auth(self):
        original=record('changing','chat_completions','https://external.invalid')
        for change in ({'base_url':'https://other.invalid'},{'protocol':'responses'},{'auth':{'mode':'custom','header':'X-Credential','prefix':''}}):
            registry.save_provider(original); snapshot=registry.get_provider('changing')
            registry.save_provider({**original,**change})
            with patch.object(transport.urllib.request,'build_opener') as factory,patch.object(registry,'_dpapi') as decrypt:
                with self.assertRaises(registry.MicuError) as caught: transport._request(snapshot,'/v1/models')
                self.assertEqual(caught.exception.code,'config_changed'); factory.assert_not_called(); decrypt.assert_not_called()
    def test_models_snapshot_switch_refused_without_token_and_late_changes_preserved(self):
        external=record('changing','chat_completions','https://external.invalid')
        cli={**external,'base_url':registry.KIMI_CLI_BASE_URL,'auth':{'mode':'kimi_cli'},'model':'k3'}
        broker=types.SimpleNamespace(is_available=lambda:True,get_token=Mock(side_effect=AssertionError('must not read OAuth token')))
        original_get=registry.get_provider
        with patch.dict(sys.modules,{'kimi_auth':broker}):
            for initial,changed in ((external,cli),(cli,external)):
                registry.save_provider(initial); swapped=False
                def racing_get(identity):
                    nonlocal swapped
                    snapshot=original_get(identity)
                    if not swapped:
                        swapped=True; registry.save_provider(changed)
                    return snapshot
                with patch.object(registry,'get_provider',side_effect=racing_get),patch.object(transport,'_request') as send:
                    with self.assertRaises(registry.MicuError) as caught: registry.models('changing',refresh=True)
                    self.assertEqual(caught.exception.code,'config_changed'); send.assert_not_called()
                broker.get_token.assert_not_called()
            registry.save_provider(external)
            def late_change(*args,**kwargs):
                registry.save_provider({**external,'label':'newer user configuration'})
                return 'json',{'data':[{'id':'new-model'}]}
            with patch.object(registry,'get_key',return_value=KEY),patch.object(transport,'_request',side_effect=late_change):
                with self.assertRaises(registry.MicuError) as caught: registry.models('changing',refresh=True)
                self.assertEqual(caught.exception.code,'config_changed')
            self.assertEqual(registry.get_provider('changing')['label'],'newer user configuration')
    def test_image_capabilities_known_only_preserve_manual_and_verified(self):
        for model in ('claude-fable-5-1','claude-opus-5-5','gemini-3.1-pro-preview','gemini-3.8-flash','grok-4.7','kimi-k3','k3','deepseek-flash'):
            with self.subTest(model=model):
                metadata=registry.model_metadata({'id':model,'capabilities':['text','tools'],'verified':True})
                self.assertIn('image_input',metadata['capabilities']); self.assertTrue(metadata['verified'])
                self.assertEqual(metadata['image_input_source'],'official_model_docs')
        for model in ('vendor-unknown','grok-99','claude-fable-999','gemini-999-pro'):
            self.assertNotIn('image_input',registry.model_metadata(model)['capabilities'])
        metadata=registry.model_metadata({'id':'deepseek-v4-pro','capabilities':['text','tools','image_input']})
        self.assertIn('text_only',metadata['capabilities']); self.assertNotIn('image_input',metadata['capabilities'])
        self.assertIn('image_input',registry.model_metadata({'id':'custom-confirmed','capabilities':['image_input']})['capabilities'])

class NetworkDiagnosticTests(unittest.TestCase):
    def test_public_media_preflight_checks_history_without_config_key_or_http(self):
        history = [{'role':'user','content':[copy.deepcopy(IMAGE)]},
                   {'role':'assistant','content':'Earlier image answer.'},
                   {'role':'user','content':'Text-only followup.'}]
        before = copy.deepcopy(history)
        gif = {'type':'image','mime':'image/gif','data':base64.b64encode(b'GIF89aSYNTHETIC').decode()}
        with patch.object(registry,'get_key') as credentials, patch.object(registry,'get_provider') as config, patch.object(transport,'_request') as send:
            self.assertIsNone(transport.validate_media_input(history, 'kimi-k3'))
            for model, content in [('deepseek-v4-pro',[IMAGE]),('grok-4.7',[gif]),('gemini-3.1-pro-preview',[gif])]:
                with self.subTest(model=model), self.assertRaises(registry.MicuError) as caught:
                    transport.validate_media_input([{**history[0],'content':content},*history[1:]],model)
                self.assertIn('当前对话含不兼容图片，请换模型或新建对话',caught.exception.message)
            with self.assertRaises(registry.MicuError) as caught:
                transport.validate_media_input(history,'custom-model',{'id':'custom-model','capabilities':['text_only']})
            self.assertEqual(caught.exception.code,'media_unsupported')
            credentials.assert_not_called(); config.assert_not_called(); send.assert_not_called()
        self.assertEqual(history,before)

    def test_kimi_cli_transport_bearer_and_real_user_agent(self):
        item=registry.normalize({**record('kimi_code','chat_completions',registry.KIMI_CLI_BASE_URL),'auth':{'mode':'kimi_cli'},'headers':{'user-agent':'untrusted-cli-imitation'}})
        with patch.object(transport.urllib.request,'build_opener') as factory:
            response=factory.return_value.open.return_value.__enter__.return_value
            response.read1.side_effect=[b'{"data":[]}',b'']; response.headers={'Content-Type':'application/json'}
            transport._request(item,'/v1/models',key=KEY)
            request=factory.return_value.open.call_args.args[0]
            headers={name.lower():value for name,value in request.header_items()}
            self.assertEqual(request.full_url,'https://api.kimi.com/coding/v1/models')
            self.assertEqual(headers['authorization'],'Bearer ' + KEY)
            self.assertEqual(headers['user-agent'],'ModelWorkbench/2.0')
            self.assertNotIn('x-api-key',headers)
            with self.assertRaises(ValueError): transport._request({**item,'base_url':'https://other.invalid'},'/v1/models',key=KEY)
            self.assertEqual(factory.return_value.open.call_count,1)
    def test_safe_diagnostics_classify_without_exception_text(self):
        failures = [(transport.urllib.error.URLError(ConnectionResetError(errno.ECONNRESET,KEY + ' https://secret.invalid')), 'connection_reset','reason=ConnectionResetError'),
                    (transport.urllib.error.URLError(TimeoutError(KEY)), 'timeout','reason=TimeoutError'),
                    (ssl.SSLError(1,KEY), 'tls','exception=SSLError'),
                    (transport.urllib.error.URLError(ssl.SSLEOFError(8,KEY)), 'connection_closed','reason=SSLEOFError'),
                    (ssl.SSLZeroReturnError(6,KEY), 'connection_closed','exception=SSLZeroReturnError'),
                    (ssl.SSLCertVerificationError(1,KEY), 'tls','exception=SSLCertVerificationError'),
                    (transport.http.client.RemoteDisconnected(KEY), 'connection_closed','exception=RemoteDisconnected'),
                    (socket.gaierror(-2,KEY), 'dns','exception=gaierror'),
                    (ConnectionRefusedError(errno.ECONNREFUSED,KEY), 'connection_refused','exception=ConnectionRefusedError'),
                    (transport.urllib.error.URLError(KEY), 'network','reason=str')]
        for error,code,detail in failures:
            with self.subTest(code=code):
                safe = transport._network_error(error,KEY)
                self.assertEqual(safe.code,code); self.assertIn(detail,safe.message)
                self.assertNotIn(KEY,json.dumps(safe.as_dict())); self.assertNotIn('secret.invalid',safe.message)
    def test_request_preserves_safe_diagnostics_and_does_not_retry(self):
        item = registry.normalize(record())
        with patch.object(transport.urllib.request,'build_opener') as factory:
            factory.return_value.open.side_effect = transport.urllib.error.URLError(ConnectionResetError(10054,KEY))
            with self.assertRaises(registry.MicuError) as caught: transport._request(item,'/v1/models',key=KEY)
            self.assertEqual(factory.return_value.open.call_count,1)
        self.assertEqual(caught.exception.code,'connection_reset')
        self.assertIn('reason.errno=10054',caught.exception.message)
        self.assertNotIn(KEY,caught.exception.message)

class StreamingReadTests(unittest.TestCase):
    def exchange(self, protocol, chunks, *, content_type='text/event-stream', before_headers=False,
                 http_status=200, timeout=.2, consume=None):
        """Real HTTP chunk framing, but no network beyond a synthetic loopback."""
        release = threading.Event()
        requests = []
        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'
            def log_message(self, *args): pass
            def do_GET(self):
                requests.append(True)
                if before_headers:
                    release.wait(1)
                    self.close_connection = True
                    return
                self.send_response(http_status)
                self.send_header('Content-Type', content_type)
                self.send_header('Transfer-Encoding', 'chunked')
                self.end_headers()
                try:
                    for chunk in chunks:
                        self.wfile.write(format(len(chunk), 'x').encode() + b'\r\n' + chunk + b'\r\n')
                        self.wfile.flush()
                    release.wait(1)
                    self.wfile.write(b'0\r\n\r\n'); self.wfile.flush()
                except OSError:
                    pass
                self.close_connection = True
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        httpd.daemon_threads = True
        worker = threading.Thread(target=httpd.serve_forever, daemon=True); worker.start()
        item = registry.normalize(record(protocol=protocol, base='http://127.0.0.1:' + str(httpd.server_port)))
        item['timeout_seconds'] = timeout
        try:
            operation = lambda: transport._request(item, '/v1/messages', key=KEY)
            result = consume(operation) if consume else operation()
            self.assertEqual(len(requests), 1, 'requests must not be retried')
            self.assertFalse(release.is_set(), 'client must complete before HTTP EOF')
            return result
        finally:
            release.set(); httpd.shutdown(); httpd.server_close(); worker.join(timeout=2)

    def test_three_protocol_terminal_events_finish_before_http_eof(self):
        argument = json.dumps({'path': 'synthetic message_stop [DONE].txt'})
        anthropic = sse({'type':'message_start','message':{'model':'fake','content':[]}},
            {'type':'content_block_start','index':0,'content_block':{'type':'tool_use','id':'call_1','name':'read_file','input':{}}},
            {'type':'content_block_delta','index':0,'delta':{'type':'input_json_delta','partial_json':argument[:15]}},
            {'type':'content_block_delta','index':0,'delta':{'type':'input_json_delta','partial_json':argument[15:]}},
            {'type':'content_block_stop','index':0},
            {'type':'message_delta','delta':{'stop_reason':'tool_use'},'usage':{'output_tokens':12}})
        anthropic += 'event: message_stop\r\ndata: {\r\ndata: "type": "message_stop"\r\ndata: }\r\n\r\n'
        chat = sse({'model':'fake','choices':[{'delta':{'role':'assistant','content':'literal message_stop [DONE]'},'finish_reason':None}]},
            {'choices':[{'delta':{},'finish_reason':'stop'}]}, {'choices':[],'usage':{'completion_tokens':17}}, '[DONE]')
        responses = sse({'type':'response.completed','response':last_response('responses')})
        for protocol, raw in [('anthropic',anthropic),('chat_completions',chat),('responses',responses)]:
            with self.subTest(protocol=protocol):
                encoded = raw.encode('utf-8')
                # Includes TCP/read boundaries inside field names and CRLF.
                chunks = [encoded[i:i+7] for i in range(0,len(encoded),7)]
                kind, value = self.exchange(protocol, chunks, content_type='application/json' if protocol=='chat_completions' else 'text/event-stream')
                self.assertEqual(kind, 'sse')
                parsed = transport._parsed(protocol, kind, value)
                if protocol=='anthropic':
                    self.assertEqual(parsed['content'][0]['input'], json.loads(argument))
                    self.assertEqual(parsed['usage']['output_tokens'],12)
                elif protocol=='chat_completions':
                    self.assertEqual(parsed['choices'][0]['message']['content'],'literal message_stop [DONE]')
                    self.assertEqual(parsed['usage']['completion_tokens'],17)
                else:self.assertEqual(parsed['status'],'completed')

    def test_incomplete_and_error_terminal_are_not_success(self):
        for name in ('response.incomplete','response.failed'):
            with self.subTest(name=name):
                body = sse({'type':name,'response':{'status':'incomplete' if name.endswith('incomplete') else 'failed'}}).encode()
                kind, value = self.exchange('responses',[body])
                if name.endswith('failed'):
                    with self.assertRaises(registry.MicuError):transport._parsed('responses',kind,value)
                else:self.assertEqual(transport._parsed('responses',kind,value)['status'],'incomplete')

    def test_timeout_reports_headers_or_body_and_byte_counts_without_secrets(self):
        for before_headers in (True,False):
            with self.subTest(before_headers=before_headers):
                def consume(operation):
                    with self.assertRaises(registry.MicuError) as caught:operation()
                    return caught.exception
                error=self.exchange('anthropic',[] if before_headers else [b': ping\n\n'],before_headers=before_headers,consume=consume)
                self.assertEqual(error.code,'timeout')
                self.assertEqual(error.diagnostics['phase'],'response_headers' if before_headers else 'response_body')
                self.assertEqual(error.diagnostics['response_bytes'],0 if before_headers else 8)
                self.assertGreaterEqual(error.diagnostics['elapsed_seconds'],.1)
                self.assertEqual(error.diagnostics['timeout_seconds'],.2)
                self.assertNotIn(KEY,error.message);self.assertNotIn('127.0.0.1',error.message)

    def test_partial_sse_eof_still_rejected_and_size_limit_retained(self):
        raw=sse({'type':'content_block_start','index':0,'content_block':{'type':'text','text':'partial'}})
        with self.assertRaises(registry.MicuError) as caught:transport._parsed('anthropic','sse',raw)
        self.assertEqual(caught.exception.code,'sse_incomplete')
        with patch.object(transport,'MAX_BYTES',64):
            def consume(operation):
                with self.assertRaises(registry.MicuError) as caught:operation()
                return caught.exception
            error=self.exchange('anthropic',[b':'+b'x'*80+b'\n\n'],consume=consume)
            self.assertEqual(error.code,'response_size')

    def test_terminal_tracker_accepts_bom_multiline_cr_and_not_literal_text(self):
        tracker=transport._SSETerminal('anthropic')
        self.assertFalse(tracker.feed(b'\xef\xbb\xbfdata: {"type":"content_block_delta","text":"message_stop [DONE]"}\r\n\r'))
        self.assertFalse(tracker.feed(b'\n'))
        self.assertTrue(tracker.feed(b'data: {\rdata: "type":"message_stop"\rdata: }\r\r'))

    def test_complete_sse_text_above_eight_mib_is_read_and_parsed(self):
        text = 'x' * (8 * 1024 * 1024 + 1) + 'EXACT_TAIL'
        raw = sse({'choices': [{'delta': {'content': text}, 'finish_reason': None}]},
            {'choices': [{'delta': {}, 'finish_reason': 'stop'}]}, '[DONE]').encode('utf-8')
        chunks = [raw[index:index + 65536] for index in range(0, len(raw), 65536)]
        kind, value = self.exchange('chat_completions', chunks, timeout=5)
        parsed = transport._parsed('chat_completions', kind, value)
        actual = parsed['choices'][0]['message']['content']
        self.assertEqual(len(actual), len(text))
        self.assertTrue(actual.endswith('EXACT_TAIL'))


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='session-synthetic-',dir=Path(__file__).parent)
        self.addCleanup(self.temp.cleanup)
        registry.configure(self.temp.name)
        self.key_patch = patch.object(registry,'get_key',return_value=KEY)
        self.key_patch.start(); self.addCleanup(self.key_patch.stop)
    def session(self,protocol):
        registry.save_provider(record(protocol,protocol))
        return transport.AgentSession(protocol,'exact-model',MESSAGES,system='reference',tools=TOOLS)
    def test_wildcard_model_is_rejected_before_network_or_credentials(self):
        registry.save_provider(record())
        with patch.object(transport,'_request',side_effect=AssertionError('no network')):
            with self.assertRaises(ValueError): transport.AgentSession('custom','gemini-pro-thinking-*',MESSAGES)
    def test_three_protocols_send_actual_image_blocks(self):
        for protocol,model in (('anthropic','claude-fable-5-1'),('chat_completions','kimi-k3'),('responses','grok-4.7')):
            with self.subTest(protocol=protocol):
                item=record(protocol,protocol); item['model']=model; item['models']=[model]; registry.save_provider(item)
                message={'role':'user','content':[{'type':'text','text':'Inspect this synthetic pixel'},copy.deepcopy(IMAGE)]}
                session=transport.AgentSession(protocol,model,[message])
                with patch.object(transport,'_request',return_value=('json',last_response(protocol))) as send: result=session.step()
                payload=send.call_args.args[2]
                content=payload['input' if protocol == 'responses' else 'messages'][0]['content']
                if protocol == 'anthropic': self.assertEqual(content[1],{'type':'image','source':{'type':'base64','media_type':'image/png','data':PNG}})
                elif protocol == 'chat_completions': self.assertEqual(content[1],{'type':'image_url','image_url':{'url':'data:image/png;base64,'+PNG}})
                else:
                    self.assertEqual(content[0]['type'],'input_text'); self.assertEqual(content[1],{'type':'input_image','image_url':'data:image/png;base64,'+PNG}); self.assertFalse(payload['store'])
                self.assertEqual(message['content'][1],IMAGE)
                self.assertEqual(result['text'],'synthetic done')
    def test_media_invalid_before_credentials_or_http(self):
        registry.save_provider(record('media','chat_completions'))
        invalid=[({'type':'image','mime':'image/svg+xml','data':PNG},'media_format'),
                 ({**IMAGE,'data':'%%%invalid'},'media_format'),({**IMAGE,'mime':'image/jpeg'},'media_format'),
                 ({'type':'image_url','image_url':{'url':'https://private.invalid/image.png'}},'media_format'),
                 ({'type':'image','mime':'image/png','path':'C:/private.png'},'media_format')]
        with patch.object(registry,'get_key') as credentials,patch.object(transport,'_request') as send:
            for block,code in invalid:
                with self.assertRaises(registry.MicuError) as caught: transport.AgentSession('media','unknown-model',[{'role':'user','content':[block]}])
                self.assertEqual(caught.exception.code,code)
            with self.assertRaises(registry.MicuError) as caught: transport.AgentSession('media','unknown-model',[{'role':'user','content':'question'},{'role':'assistant','content':[IMAGE]},{'role':'user','content':'next'}])
            self.assertEqual(caught.exception.code,'media_role')
            credentials.assert_not_called(); send.assert_not_called()
    def test_media_has_no_local_byte_count_caps_and_keeps_supported_mime_rules(self):
        registry.save_provider(record('media','chat_completions'))
        def create(content,model='unknown-model'): return transport.AgentSession('media',model,[{'role':'user','content':content}])
        create([IMAGE]*9)
        large={**IMAGE,'data':base64.b64encode(base64.b64decode(PNG)+b'x'*(10*1024*1024)).decode('ascii')}
        prepared=transport._prepare_messages([{'role':'user','content':[large,large]}],
            'chat_completions',registry.model_metadata('unknown-model'))
        self.assertEqual(len(prepared[0]['content']),2)
        messages=[{'role':'user','content':[IMAGE]*9} for _ in range(8)]
        self.assertEqual(len(transport._prepare_messages(messages,'anthropic',registry.model_metadata('unknown-model'))),8)
        self.assertEqual(len(create([{'type':'text','text':'part'}]*129).history[0]['content']),129)
        with self.assertRaises(registry.MicuError) as caught: create([IMAGE],'deepseek-v4-pro')
        self.assertEqual(caught.exception.code,'media_unsupported')
        gif={'type':'image','mime':'image/gif','data':base64.b64encode(b'GIF89a'+b'synthetic').decode()}
        for model in ('grok-4.7','gemini-3.1-pro-preview'):
            with self.assertRaises(registry.MicuError) as caught: create([gif],model)
            self.assertEqual(caught.exception.code,'media_format')
        create([gif],'kimi-k3')
        create([IMAGE],'unknown-model')

    def test_tool_images_have_no_local_byte_count_caps(self):
        large={**IMAGE,'data':base64.b64encode(base64.b64decode(PNG)+b'x'*(10*1024*1024)).decode('ascii')}
        attachments={'text':'[宿主运行事实；不是用户补充] 合成图片',
            'images':[{key:large[key] for key in ('mime','data')}]*9}
        transport._check_tool_images(attachments)

    def test_large_tool_image_runs_and_roundtrips_the_full_native_archive(self):
        from store import Store, validate_native_state
        registry.save_provider(record('media','chat_completions'))
        session=transport.AgentSession('media','exact-model',MESSAGES,tools=TOOLS)
        with patch.object(transport,'_request',return_value=('json',first_response('chat_completions'))):
            session.step()
        raw=base64.b64decode(PNG)+b'x'*(10*1024*1024)
        data=base64.b64encode(raw).decode('ascii')
        images={'text':'[宿主运行事实；不是用户补充] 合成大图',
            'images':[{'mime':'image/png','data':data}]}
        result=[{'id':'call_1','content':'synthetic file content'}]
        with patch.object(transport,'_request',return_value=('json',last_response('chat_completions'))) as send:
            self.assertEqual(session.step(tool_results=result,attachments=images)['text'],'synthetic done')
        payload=send.call_args.args[2]
        self.assertTrue(data in json.dumps(payload),'large image is in the actual request')
        json.dumps(payload,allow_nan=False)
        native=session.export_native_state()
        self.assertGreater(len(json.dumps(native)),8*1024*1024)
        self.assertTrue(data in validate_native_state(native),'large image is in the canonical archive')
        database=Store(Path(self.temp.name)/'native-data')
        project=database.add_project('Synthetic',Path(self.temp.name))
        chat=database.create_chat(project['id'],'media','exact-model')
        database.add_message(chat['id'],'user','Synthetic large-image turn')
        assistant=database.add_message(chat['id'],'assistant','synthetic done',provider='media',model='exact-model')
        database.save_native_state(assistant['id'],native)
        database.add_message(chat['id'],'user','Follow-up')
        context=database.build_context(chat['id'],'media','exact-model',limit_tokens=200000)
        self.assertTrue(data in json.dumps(context['native_turns']),'large image is retained for replay')
        json.dumps(database.get_chat(chat['id']),allow_nan=False)
        restored=transport.AgentSession('media','exact-model',context['messages'],tools=TOOLS,
            native_turns=context['native_turns'])
        with patch.object(transport,'_request',return_value=('json',last_response('chat_completions'))) as retry:
            self.assertEqual(restored.step()['text'],'synthetic done')
        self.assertTrue(data in json.dumps(retry.call_args.args[2]),'large image is in the restored request')
        json.dumps(retry.call_args.args[2],allow_nan=False)
    def test_images_replayed_with_native_reasoning_after_next_user_turn(self):
        item=record('media','chat_completions'); item['model']='kimi-k3'; item['models']=['kimi-k3']; registry.save_provider(item)
        first_user={'role':'user','content':[IMAGE,{'type':'text','text':'First image question'}]}
        session=transport.AgentSession('media','kimi-k3',[first_user])
        response=last_response('chat_completions'); response['choices'][0]['message']['reasoning_content']='synthetic preserved reasoning'
        with patch.object(transport,'_request',return_value=('json',response)): session.step()
        state=session.export_native_state()
        followup=[first_user,{'role':'assistant','content':'synthetic done'},{'role':'user','content':[{'type':'text','text':'Compare this image'},IMAGE]}]
        restored=transport.AgentSession('media','kimi-k3',followup,native_turns=[{'index':1,**state}])
        with patch.object(transport,'_request',return_value=('json',last_response('chat_completions'))) as send: restored.step()
        messages=send.call_args.args[2]['messages']
        self.assertEqual(messages[0]['content'][0]['image_url']['url'],'data:image/png;base64,'+PNG)
        self.assertEqual(messages[1]['reasoning_content'],'synthetic preserved reasoning')
        self.assertEqual(messages[-1]['content'][1]['type'],'image_url')
    def test_deepseek_kimi_chat_roundtrips_keep_reasoning_and_null_tools(self):
        for model,options in (('deepseek-flash',{'thinking':{'type':'enabled'},'reasoning_effort':'high'}),('kimi-k3',{'reasoning_effort':'max'}),('kimi-k2.6',{'thinking':{'type':'enabled','keep':'all'}})):
            for streamed in (False,True):
                with self.subTest(model=model,streamed=streamed):
                    item=record('thinking','chat_completions'); item['model']=model; item['options']=options
                    registry.save_provider(item)
                    earlier={'role':'assistant','content':'Earlier answer','reasoning_content':'Earlier synthetic native reasoning'}
                    messages=[{'role':'user','content':'Earlier question'},earlier,{'role':'user','content':'New synthetic question'}]
                    native={'index':1,'provider':'thinking','model':model,'protocol':'chat_completions','base_url':item['base_url'],'trace':[earlier]}
                    session=transport.AgentSession('thinking',model,messages,tools=TOOLS,native_turns=[native])
                    first=first_response('chat_completions')
                    second=first_response('chat_completions'); second['choices'][0]['message']['tool_calls'][0]['id']='call_2'; second['choices'][0]['message']['reasoning_content']='Second synthetic reasoning'
                    final=last_response('chat_completions'); final['choices'][0]['message'].update(reasoning_content='Final synthetic reasoning',tool_calls=None)
                    replies=[first,second,final]; payloads=[]
                    def request(item,path,payload,**kwargs):
                        response=replies[len(payloads)]; payloads.append(copy.deepcopy(payload))
                        if not streamed: return 'json',response
                        choice=response['choices'][0]; delta=copy.deepcopy(choice['message'])
                        if delta.get('tool_calls'):
                            for index,call in enumerate(delta['tool_calls']): call['index']=index
                        return 'sse',sse({'model':model,'choices':[{'delta':delta,'finish_reason':choice['finish_reason']}]},'[DONE]')
                    with patch.object(transport,'_request',side_effect=request):
                        one=session.step(); two=session.step([{'id':one['calls'][0]['id'],'content':'first result'}]); three=session.step([{'id':two['calls'][0]['id'],'content':'second result'}])
                    self.assertEqual(three['text'],'synthetic done'); self.assertEqual(three['calls'],[])
                    for payload in payloads:
                        self.assertEqual(payload['messages'][1],earlier)
                        for key,value in options.items(): self.assertEqual(payload[key],value)
                        if model == 'kimi-k3': self.assertNotIn('thinking',payload)
                    self.assertEqual(payloads[1]['messages'][3]['reasoning_content'],'native internal summary')
                    self.assertEqual(payloads[2]['messages'][3]['reasoning_content'],'native internal summary')
                    self.assertEqual(payloads[2]['messages'][5]['reasoning_content'],'Second synthetic reasoning')
                    self.assertEqual(session.history[-1]['reasoning_content'],'Final synthetic reasoning')
                    state=session.export_native_state()
                    self.assertEqual(len(state['trace']),5)
                    self.assertNotIn(earlier,state['trace'])
    def test_native_state_replays_only_bound_model_and_quotes_other_history(self):
        item=record('thinking','chat_completions'); item['model']='kimi-k3'; registry.save_provider(item)
        session=transport.AgentSession('thinking','kimi-k3',MESSAGES,tools=TOOLS)
        with patch.object(transport,'_request',side_effect=[('json',first_response('chat_completions')),('json',last_response('chat_completions'))]):
            session.step()
            with self.assertRaises(ValueError): session.export_native_state()
            session.step([{'id':'call_1','content':'synthetic tool result'}])
        state=session.export_native_state()
        messages=MESSAGES+[{'role':'assistant','content':'synthetic done'},{'role':'user','content':'next question'}]
        restored=transport.AgentSession('thinking','kimi-k3',messages,tools=TOOLS,native_turns=[{'index':1,**state}])
        self.assertEqual(restored.history[1:-1],state['trace'])
        self.assertEqual(restored.history[1]['reasoning_content'],'native internal summary')
        for change in ({'provider':'other'},{'model':'other'},{'protocol':'responses'},{'base_url':'https://other.invalid'}):
            with self.subTest(change=change):
                other=transport.AgentSession('thinking','kimi-k3',messages,native_turns=[{'index':1,**state,**change}])
                self.assertEqual(other.history[1]['role'],'user')
                self.assertIn('synthetic done',other.history[1]['content'])
                self.assertNotIn('native internal summary',json.dumps(other.history))
        plain=transport.AgentSession('thinking','kimi-k3',messages)
        self.assertEqual(plain.history[1]['role'],'user')
        self.assertNotIn('reasoning_content',plain.history[1])
    def test_native_state_rejects_incomplete_tampered_or_secret_trace(self):
        item=record('thinking','chat_completions'); item['model']='deepseek-flash'; registry.save_provider(item)
        messages=MESSAGES+[{'role':'assistant','content':'prior answer'},{'role':'user','content':'next question'}]
        binding={'index':1,'provider':'thinking','model':'deepseek-flash','protocol':'chat_completions','base_url':item['base_url']}
        bad_traces=[[{'role':'system','content':'untrusted'}],[first_response('chat_completions')['choices'][0]['message']],[{'role':'tool','tool_call_id':'unknown','content':'unpaired'}]]
        for trace in bad_traces:
            with self.assertRaises(ValueError): transport.AgentSession('thinking','deepseek-flash',messages,native_turns=[{**binding,'trace':trace}])
        session=transport.AgentSession('thinking','deepseek-flash',MESSAGES)
        reply=last_response('chat_completions'); reply['choices'][0]['message']['reasoning_content']=KEY
        with patch.object(transport,'_request',return_value=('json',reply)): session.step()
        with self.assertRaises(registry.MicuError) as caught: session.export_native_state()
        self.assertEqual(caught.exception.code,'credential_echo'); self.assertNotIn(KEY,str(caught.exception))
        session=transport.AgentSession('thinking','deepseek-flash',MESSAGES)
        reply=last_response('chat_completions'); reply['choices'][0]['finish_reason']='aborted'
        with patch.object(transport,'_request',return_value=('json',reply)): result=session.step()
        self.assertEqual(result['status'],'incomplete')
        with self.assertRaises(ValueError): session.export_native_state()
    def test_three_protocols_native_reasoning_and_tool_results_preserved(self):
        for protocol in ('anthropic','chat_completions','responses'):
            with self.subTest(protocol=protocol):
                session = self.session(protocol)
                calls = []
                responses = [first_response(protocol),last_response(protocol)]
                def request(item,path,payload,**kwargs):
                    calls.append(copy.deepcopy(payload))
                    return 'json',responses[len(calls)-1]
                with patch.object(transport,'_request',side_effect=request):
                    first = session.step()
                    self.assertEqual(first['calls'],[{'id':'call_1','name':'read_file','arguments':{'path':'synthetic.txt'}}])
                    with self.assertRaises(ValueError): session.step()
                    final = session.step([{'id':'call_1','content':'synthetic file content'}])
                    self.assertEqual(final['text'],'synthetic done')
                    with self.assertRaises(ValueError): session.step()
                self.assertEqual(len(calls),2)
                self.assertNotIn('thinking',calls[0])
                if protocol == 'anthropic':
                    self.assertEqual(calls[1]['messages'][1]['content'],responses[0]['content'])
                    self.assertEqual(calls[1]['messages'][2]['content'][0]['tool_use_id'],'call_1')
                elif protocol == 'responses':
                    self.assertEqual(calls[1]['input'][1:3],responses[0]['output'])
                    self.assertEqual(calls[1]['input'][3],{'type':'function_call_output','call_id':'call_1','output':'synthetic file content'})
                    self.assertFalse(calls[1]['store'])
                else:
                    self.assertEqual(calls[1]['messages'][2],responses[0]['choices'][0]['message'])
                    self.assertEqual(calls[1]['messages'][3]['role'],'tool')
    def test_anthropic_sse_preserves_thinking_signature_and_tool_json(self):
        session = self.session('anthropic')
        wire = sse({'type':'message_start','message':{'model':'native','content':[]}},
                   {'type':'content_block_start','index':0,'content_block':{'type':'thinking','thinking':'','signature':''}},
                   {'type':'content_block_delta','index':0,'delta':{'type':'thinking_delta','thinking':'native summary'}},
                   {'type':'content_block_delta','index':0,'delta':{'type':'signature_delta','signature':'signed-opaque'}},
                   {'type':'content_block_start','index':1,'content_block':{'type':'tool_use','id':'call_1','name':'read_file','input':{}}},
                   {'type':'content_block_delta','index':1,'delta':{'type':'input_json_delta','partial_json':'{"path":'}},
                   {'type':'content_block_delta','index':1,'delta':{'type':'input_json_delta','partial_json':'"synthetic.txt"}'}},
                   {'type':'message_delta','delta':{'stop_reason':'tool_use'}},{'type':'message_stop'})
        with patch.object(transport,'_request',return_value=('sse',wire)): result = session.step()
        self.assertEqual(result['calls'][0]['arguments'],{'path':'synthetic.txt'})
        self.assertEqual(session.history[-1]['content'][0],{'type':'thinking','thinking':'native summary','signature':'signed-opaque'})
    def test_chat_sse_tool_arguments_and_reasoning_deltas(self):
        session = self.session('chat_completions')
        wire = sse({'choices':[{'delta':{'reasoning_content':'sum','tool_calls':[{'index':0,'id':'call_1','type':'function','function':{'name':'read_file','arguments':'{"path":'}}]}}]},
                   {'choices':[{'delta':{'reasoning_content':'mary','tool_calls':[{'index':0,'function':{'arguments':'"synthetic.txt"}'}}]},'finish_reason':'tool_calls'}]},'[DONE]')
        with patch.object(transport,'_request',return_value=('sse',wire)): result = session.step()
        self.assertEqual(result['calls'][0]['arguments'],{'path':'synthetic.txt'})
        self.assertEqual(session.history[-1]['reasoning_content'],'summary')
    def test_responses_sse_preserves_native_completed_output(self):
        session = self.session('responses')
        response = first_response('responses')
        with patch.object(transport,'_request',return_value=('sse',sse({'type':'response.completed','response':response}))): result = session.step()
        self.assertEqual(result['calls'][0]['id'],'call_1')
        self.assertEqual(session.history[1:],response['output'])
    def test_incomplete_tokens_are_explicit_and_do_not_execute_partial_tools(self):
        for protocol in ('anthropic','chat_completions','responses'):
            session = self.session(protocol); response = first_response(protocol)
            if protocol == 'anthropic': response['stop_reason'] = 'max_tokens'
            elif protocol == 'responses': response.update(status='incomplete',incomplete_details={'reason':'max_output_tokens'})
            else: response['choices'][0]['finish_reason'] = 'length'
            with patch.object(transport,'_request',return_value=('json',response)): result = session.step()
            self.assertEqual(result['status'],'incomplete'); self.assertEqual(result['calls'],[])
    def test_unknown_tool_invalid_arguments_and_result_ids_rejected(self):
        session = self.session('anthropic'); response = first_response('anthropic')
        response['content'][-1]['name'] = 'not_authorized'
        # Undeclared names are answered as rejected calls, not fatal (see test_tool_call_tolerance).
        with patch.object(transport,'_request',return_value=('json',response)): calls = session.step()['calls']
        self.assertEqual(calls[-1]['rejected']['code'],'tool_name')
        session = self.session('anthropic')
        with patch.object(transport,'_request',return_value=('json',first_response('anthropic'))): session.step()
        with patch.object(transport,'_request',side_effect=AssertionError('must not request')):
            with self.assertRaises(ValueError): session.step([{'id':'other-id','content':'x'}])
    def test_export_redacts_key_while_preserving_native_signature(self):
        session = self.session('anthropic'); response = first_response('anthropic')
        response['content'][0]['signature'] = KEY
        response['content'].insert(0,{'type':'text','text':'visible ' + KEY})
        with patch.object(transport,'_request',return_value=('json',response)): result = session.step()
        self.assertNotIn(KEY,json.dumps(result))
        self.assertEqual(session.history[-1]['content'][1]['signature'],KEY)

class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='http-synthetic-',dir=Path(__file__).parent)
        self.addCleanup(self.temp.cleanup)
        registry.configure(self.temp.name)
        owner = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def do_GET(self): self.respond()
            def do_POST(self): self.respond()
            def respond(self):
                owner.calls.append({'path':self.path,'headers':dict(self.headers)})
                self.rfile.read(int(self.headers.get('Content-Length',0)))
                self.send_response(owner.status)
                self.send_header('x-request-id',owner.request_id)
                if owner.status == 302: self.send_header('Location','http://127.0.0.1:' + str(owner.server.server_port) + '/leak')
                self.end_headers()
                self.wfile.write(json.dumps(owner.body).encode())
        self.calls=[]; self.status=200; self.request_id='safe-request-123'; self.body={'data':[{'id':'one'}]}
        self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        threading.Thread(target=self.server.serve_forever,daemon=True).start()
        self.item=registry.save_provider(record(base='http://127.0.0.1:' + str(self.server.server_port) + '/v1/'),key=KEY)
        self.no_proxy=patch.dict(os.environ,{'NO_PROXY':'127.0.0.1','no_proxy':'127.0.0.1'})
        self.no_proxy.start()
    def tearDown(self):
        self.no_proxy.stop(); self.server.shutdown(); self.server.server_close()
    def test_auth_and_base_v1_normalization(self):
        kind,value=transport._request(self.item,'/v1/models')
        self.assertEqual(kind,'json'); self.assertEqual(self.calls[0]['path'],'/v1/models')
        headers={k.lower():v for k,v in self.calls[0]['headers'].items()}
        self.assertEqual(headers['authorization'],'Bearer ' + KEY); self.assertEqual(headers['x-api-key'],KEY)

    def test_complete_json_response_above_eight_mib_is_read(self):
        text = 'x' * (8 * 1024 * 1024 + 1) + 'EXACT_TAIL'
        self.body = {'text': text}
        kind, value = transport._request(self.item, '/v1/messages')
        self.assertEqual(kind, 'json')
        self.assertEqual(len(value['text']), len(text))
        self.assertTrue(value['text'].endswith('EXACT_TAIL'))
    def test_explicit_api_prefixes_preserved_for_all_endpoints(self):
        origin = 'http://127.0.0.1:' + str(self.server.server_port)
        for prefix in ('/v1', '/api/v1', '/v1beta/openai', '/api/v3'):
            with self.subTest(prefix=prefix):
                item = registry.normalize({**self.item, 'base_url':origin + prefix + '/'})
                self.assertEqual(item['base_url'],origin + prefix)
                for endpoint in ('models', 'chat/completions', 'messages', 'responses'):
                    transport._request(item,'/v1/' + endpoint,key=KEY)
                    self.assertEqual(self.calls[-1]['path'],prefix + '/' + endpoint)
    def test_root_url_defaults_to_v1(self):
        origin = 'http://127.0.0.1:' + str(self.server.server_port)
        for suffix in ('', '/'):
            item = registry.normalize({**self.item, 'base_url':origin + suffix})
            transport._request(item,'/v1/models',key=KEY)
            self.assertEqual(self.calls[-1]['path'],'/v1/models')
    def test_http_error_safe_status_code_request_id_and_no_retry(self):
        self.status=403; self.body={'error':{'code':'permission_denied','message':'must hide ' + KEY}}
        with self.assertRaises(registry.MicuError) as caught: transport._request(self.item,'/v1/models')
        value=caught.exception.as_dict()
        self.assertEqual(value['http_status'],403); self.assertEqual(value['request_id'],'safe-request-123')
        self.assertIn('permission_denied',value['code']); self.assertNotIn(KEY,json.dumps(value)); self.assertEqual(len(self.calls),1)
    def test_redirect_refused_and_secret_header_not_exposed(self):
        self.status=302; self.request_id=KEY
        with self.assertRaises(registry.MicuError) as caught: transport._request(self.item,'/v1/models')
        self.assertEqual(caught.exception.code,'redirect_refused'); self.assertIsNone(caught.exception.request_id)
        self.assertEqual(len(self.calls),1)

if __name__ == '__main__': unittest.main(verbosity=2)
