"""End-to-end local policy checks. Real registrations, fake model and isolated workspaces."""
import json
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401
import native_harness as nh
from native_verification import WriteVerification
import providers
from readback_guard import ReadbackGuard, ReadbackProgress
import request_budget
from tests import test_server as api, test_preflight_token_context as preflight
import transport
import worker


class HarnessTests(unittest.TestCase):
    def test_workflows_are_independent_of_permissions_and_team_prompts(self):
        tools = SimpleNamespace(workspace='sample', schemas=[], project_instructions=lambda:'PROJECT_RULE')
        request = dict(system='CONTEXT',mode='full',chat_id='chat',delegation_enabled=True,delegation_protocol_version=2)
        _,local = worker.session_schema_parts(request,tools,interactive=True)
        with patch.object(worker,'global_rules',return_value='USER_RULE'):
            variants = {}
            for style in nh.CHOICES['style']:
                req = {**request,'native_harness':{'style':style}}
                stable,ctx = worker.session_system_parts(req,tools,local)
                self.assertEqual(ctx,'CONTEXT')
                for fact in ('USER_RULE','PROJECT_RULE','expected_sha256','create_only','ask_user',
                             'UAC','权限','command_session','session_closeout','delegation_review'):
                    self.assertIn(fact,stable)
                self.assertEqual(stable,worker.session_system_parts(dict(req, run_id='not-a-prefix'),tools,local)[0])
                variants[style]=stable
            self.assertLess(len(variants['autonomous']),len(variants['classic']))
            self.assertIn('失败反例',variants['guided'])
            self.assertIn('保留已满足的要求',variants['balanced'])
            self.assertNotIn('保留已满足的要求',variants['classic'])
            self.assertEqual(worker.session_system_parts(request,tools,local)[0],variants['balanced'])
            for special in ({'team_context':{'role':'coordinator'}},{'delegation_depth':1}):
                self.assertEqual(nh.policy_for({**special,'native_harness':nh.DEFAULTS}),nh.CLASSIC)
            self.assertFalse(nh.method_for(dict(request,mode='chat')))
            self.assertNotIn('ask_user',nh.method_for(request))
            self.assertEqual(nh.policy_for({'native_harness':{'style':'junk','other':'text'}}),nh.DEFAULTS)

    @staticmethod
    def observed(tracker,name,args=None,**result):
        tracker.observe(name,args or {},{'ok':True,'result':result})

    def test_only_successful_explicit_check_of_current_write_retires_the_reminder(self):
        t=WriteVerification(dict(mode='full',workspace=str(ROOT)))
        self.observed(t,'write_file',path=str(ROOT/'a.py'))
        self.observed(t,'edit_file',path='b.py')
        self.observed(t,'run_command',{'script':'Get-Date'},exit_code=0)
        self.observed(t,'run_command',{'verify_paths':['a.py']},exit_code=1)
        self.observed(t,'run_command',{'verify_paths':['a.py']},exit_code=0,timed_out=True)
        self.observed(t,'run_command',{'verify_paths':['a.py']},exit_code=0,cancelled=True)
        self.observed(t,'run_command',{'verify_paths':['a.py']},exit_code=0,evidence_saved=False)
        self.assertIn('a.py',t.notice())
        self.observed(t,'run_command',{'verify_paths':['a.py']},exit_code=0)
        self.assertNotIn('a.py',t.notice())
        self.assertIn('b.py',t.notice())
        self.observed(t,'run_command',{'verify_paths':['b.py']},running=True,session_id='job')
        self.observed(t,'edit_file',path='b.py')
        self.observed(t,'command_session',session_id='job',exit_code=0)
        self.assertIn('b.py',t.notice())
        self.observed(t,'run_command',{'verify_paths':['b.py']},running=True,session_id='new')
        self.observed(t,'command_session',session_id='new',running=True)
        self.assertTrue(t.notice())
        self.observed(t,'command_session',session_id='new',exit_code=0)
        self.assertEqual(t.notice(),'')
        t=WriteVerification(dict(mode='full',native_harness={'verification':'off'}))
        self.observed(t,'edit_file',path='b.py')
        self.assertFalse(t.notice())

    def test_only_fresh_progress_or_human_input_interrupts_a_refusal_streak(self):
        guard=ReadbackGuard('adaptive')
        p=ReadbackProgress(guard,'adaptive')
        for i in range(3): guard.admit('read',{'call_id':'x'})
        self.assertEqual(guard.refusals,1)
        result={'ok':True,'result':{'file_sha256':'v1'}}
        self.assertFalse(p.refused())
        p.observe('read_file',{'path':'A'},result)
        self.assertEqual(p.steps,0)
        self.assertFalse(p.refused())
        p.observe('read_file',{'path':'A'},result)
        p.observe('report_progress',{},result)
        p.observe('read_file',{'path':'B'},{'ok':False})
        self.assertEqual(p.steps,1)
        self.assertFalse(p.refused())
        p.observe('read_file',{'path':'A'},{'ok':True,'result':{'file_sha256':'v2'}})
        self.assertEqual(p.steps,0)
        self.assertFalse(p.refused())
        p.observe('ask_user',{},result)
        self.assertEqual(p.steps,0)
        self.assertEqual(guard.admit('read',{'call_id':'x'}),(1,None))
        old=ReadbackProgress(None,'classic')
        for last in (False,False,True):
            self.assertEqual(old.refused(),last)
            old.observe('read_file',{},result)
            old.new_input()


class PreflightProfiles(unittest.TestCase):
    fixture = preflight.PreflightTokenContextTests
    setUp = fixture.setUp
    actual_worker_payload = fixture.actual_worker_payload
    provider = fixture.provider
    context = fixture.context

    def test_preflight_equals_wire_for_each_native_style_and_protocol(self):
        for protocol in ('anthropic','responses','chat_completions'):
            for style in nh.CHOICES['style']:
                with self.subTest(protocol=protocol,style=style), patch.object(providers,'get_provider', return_value=self.provider(protocol)):
                    req = {**self.request,'native_harness':{'style':style,'verification':'off' if style=='classic' else 'targeted'}}
                    preview = self.app._handoff_pressure(self.context(req),req)
                    payload = self.actual_worker_payload(req)
                    measured = request_budget.measure(payload)
                    self.assertEqual(preview['input_chars'],measured['request_chars'])
                    self.assertEqual(preview['input_token_estimate'],measured['input_token_estimate'])
                    wire=json.dumps(payload,ensure_ascii=False)
                    self.assertIn('GLOBAL_RULE_CANARY',wire)
                    self.assertIn('PROJECT_RULE_CANARY',wire)
                    self.assertNotIn('native_harness',wire)
                    self.assertEqual('verify_paths' in wire,style!='classic')
                    self.assertEqual('失败反例' in wire,style=='guided')


class RouteSelection(unittest.TestCase):
    setUp = api.ServerTests.setUp
    tearDown = api.ServerTests.tearDown
    request = api.ServerTests.request

    def test_save_resolve_real_send_snapshot_reset_and_fingerprint(self):
        self.assertEqual(Path(providers._DATA).resolve(),(self.root/'data').resolve())
        def post(route,body):
            code,result=self.request('POST',route,body)
            self.assertEqual(code,200,result)
            return result
        result=post('/api/providers',{'protocol':'responses','model':'other','label':'Test','auth':{'mode':'none'},
            'base_url':'https://model.invalid','models':['other']})
        provider=result['provider']['id']
        fingerprint=self.app._source_fingerprint(provider,'Exact')
        prefs={'default':{'style':'guided','steering':'next_step'},
               'models':{'Exact':{'style':'autonomous','verification':'off'}}}
        self.assertEqual(post('/api/providers',{'id':provider,'harness':prefs})['provider']['harness'],prefs)
        self.assertEqual(self.app._source_fingerprint(provider,'Exact'),fingerprint)
        event=threading.Event()
        captured=[]
        def fake(run,request):
            captured.append(request)
            run.update(status='complete')
            event.set()
        with patch.object(self.app,'execute',side_effect=fake),patch.object(transport,'providers',return_value=[{'id':provider}]):
            for model in ('Exact','exact'):
                event.clear()
                chat=self.app.store.create_chat(self.project['id'],provider,model)
                post('/api/send',dict(chat_id=chat['id'],provider=provider,model=model,text='local only',mode='read'))
                self.assertTrue(event.wait(5))
        reset=post('/api/providers',{'id':provider,'harness':{}})
        self.assertFalse(reset['provider'].get('harness'))
        self.assertEqual(captured[0]['native_harness'],dict(style='autonomous',verification='off',steering='next_step'))
        self.assertEqual(captured[1]['native_harness'],prefs['default'])
        self.assertEqual(providers.native_harness_for(providers.get_provider(provider),'Exact'),{})
        self.assertEqual(self.app._source_fingerprint(provider,'Exact'),fingerprint)
