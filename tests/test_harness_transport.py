"""Harness boundaries: stopped output, native round trips and full-request budget."""
import contextlib
import copy
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers
import request_budget
import transport
import worker

TOOLS = [{'name':'read_file','description':'Read synthetic data',
          'parameters':{'type':'object','properties':{'path':{'type':'string'}},'required':['path']}}]


def record(protocol):
    return providers.normalize({'id':'fixture','label':'Fixture','protocol':protocol,
        'base_url':'https://fixture.invalid','model':'fixture-model','retry_count':0})


def reply(protocol, tool=False):
    if protocol == 'anthropic':
        return {'stop_reason':'tool_use' if tool else 'end_turn', 'content':[
            {'type':'thinking','thinking':'','signature':'opaque-signature'},
            *([{'type':'tool_use','id':'call-1','name':'read_file','input':{'path':'synthetic.txt'}}] if tool else
              [{'type':'text','text':'done'}])]}
    if protocol == 'responses':
        return {'status':'completed','output':[
            {'type':'reasoning','id':'reasoning-1' if tool else 'reasoning-2','summary':[], 'encrypted_content':'opaque-encrypted'},
            *([{'type':'function_call','id':'item-1','call_id':'call-1','name':'read_file','arguments':'{"path":"synthetic.txt"}'}] if tool else
              [{'type':'message','id':'message-1','role':'assistant','content':[{'type':'output_text','text':'done'}]}])]}
    return {'choices':[{'finish_reason':'tool_calls' if tool else 'stop','message':{
        'role':'assistant','content':None if tool else 'done','reasoning_content':'private fixture reasoning',
        **({'tool_calls':[{'id':'call-1','type':'function','function':{
            'name':'read_file','arguments':'{"path":"synthetic.txt"}'}}]} if tool else {})}}]}


class HarnessTransportTests(unittest.TestCase):
    def test_all_protocols_export_replay_raw_state_and_signatures(self):
        for protocol in ('anthropic','responses','chat_completions'):
            with self.subTest(protocol=protocol), patch.object(providers,'get_provider',return_value=record(protocol)), \
                 patch.object(providers,'get_key',return_value=''):
                session = transport.AgentSession('fixture','fixture-model',[{'role':'user','content':'first'}],tools=TOOLS)
                with patch.object(transport,'_request_with_retry',side_effect=[('json',reply(protocol,True)),('json',reply(protocol))]):
                    session.step()
                    session.step([{'id':'call-1','content':'TOOL_EVIDENCE_MARKER'}], user_notes=['Keep the source unchanged'])
                state = session.export_native_state()
                before = copy.deepcopy(state)
                restored = transport.AgentSession('fixture','fixture-model',[
                    {'role':'user','content':'first'},{'role':'assistant','content':'done'},
                    {'role':'user','content':'continue'}],tools=TOOLS,native_turns=[{'index':1,**state}])
                self.assertIn('TOOL_EVIDENCE_MARKER',json.dumps(restored.history))
                self.assertIn('Keep the source unchanged',json.dumps(restored.history))
                with patch.object(transport,'_request_with_retry',return_value=('json',reply(protocol))) as send:
                    restored.step()
                payload = send.call_args.args[2]
                self.assertIn('TOOL_EVIDENCE_MARKER',json.dumps(payload))
                if protocol=='anthropic': self.assertIn('opaque-signature',json.dumps(payload))
                if protocol=='responses': self.assertIn('opaque-encrypted',json.dumps(payload))
                self.assertEqual(state,before)

    def test_anthropic_context_exhaustion_never_finishes_or_executes_calls(self):
        for with_text in (False,True):
            raw={'stop_reason':'model_context_window_exceeded','content':[
                *([{'type':'text','text':'partial'}] if with_text else []),
                {'type':'tool_use','id':'call-1','name':'read_file','input':{'path':'a'}}]}
            with self.subTest(with_text=with_text), patch.object(providers,'get_provider',return_value=record('anthropic')), \
                 patch.object(providers,'get_key',return_value=''), \
                 patch.object(transport,'_request_with_retry',return_value=('json',raw)):
                session=transport.AgentSession('fixture','fixture-model',[{'role':'user','content':'do all'}],tools=TOOLS)
                result=session.step()
                self.assertEqual(result['status'],'incomplete')
                self.assertEqual(result['calls'],[])
                with self.assertRaises(ValueError): session.export_native_state()

    def test_unknown_stop_reason_rejected(self):
        for protocol in ('anthropic','responses','chat_completions'):
            raw=reply(protocol)
            if protocol=='anthropic': raw['stop_reason']='new_unknown'
            elif protocol=='responses': raw['status']='new_unknown'
            else: raw['choices'][0]['finish_reason']='new_unknown'
            with self.subTest(protocol=protocol), patch.object(providers,'get_provider',return_value=record(protocol)), \
                 patch.object(providers,'get_key',return_value=''), patch.object(transport,'_request_with_retry',return_value=('json',raw)):
                session=transport.AgentSession('fixture','fixture-model',[{'role':'user','content':'task'}])
                with self.assertRaises(providers.MicuError) as caught:session.step()
                self.assertEqual(caught.exception.code,'response_status')

    def test_missing_or_null_terminal_status_cannot_become_success(self):
        for protocol in ('anthropic','responses','chat_completions'):
            for missing in (True,False):
                raw=reply(protocol)
                target=raw['choices'][0] if protocol=='chat_completions' else raw
                field={'anthropic':'stop_reason','responses':'status','chat_completions':'finish_reason'}[protocol]
                if missing: target.pop(field)
                else: target[field]=None
                with self.subTest(protocol=protocol,missing=missing), \
                     patch.object(providers,'get_provider',return_value=record(protocol)), \
                     patch.object(providers,'get_key',return_value=''), \
                     patch.object(transport,'_request_with_retry',return_value=('json',raw)):
                    session=transport.AgentSession('fixture','fixture-model',[{'role':'user','content':'task'}])
                    with self.assertRaises(providers.MicuError) as caught: session.step()
                    self.assertEqual(caught.exception.code,'response_status')
                    self.assertFalse(session.finished)
                    with self.assertRaises(ValueError): session.export_native_state()

    def test_cross_step_duplicate_call_id_is_rejected_before_execution(self):
        for protocol in ('anthropic','responses','chat_completions'):
            with self.subTest(protocol=protocol), patch.object(providers,'get_provider',return_value=record(protocol)), \
                 patch.object(providers,'get_key',return_value=''), \
                 patch.object(transport,'_request_with_retry',return_value=('json',reply(protocol,True))) as send:
                session=transport.AgentSession('fixture','fixture-model',[{'role':'user','content':'task'}],tools=TOOLS)
                first=session.step()
                self.assertEqual([call['id'] for call in first['calls']],['call-1'])
                before=copy.deepcopy(session.history)
                with self.assertRaises(providers.MicuError) as caught:
                    session.step([{'id':'call-1','content':'already executed'}])
                self.assertEqual(caught.exception.code,'tool_call')
                self.assertEqual(send.call_count,2)
                self.assertEqual(session.history,before)
                self.assertFalse(session.finished)
                with self.assertRaises(ValueError): session.export_native_state()

    def test_all_protocol_replay_uses_same_strict_persistence_validation(self):
        for protocol in ('anthropic','responses','chat_completions'):
            if protocol=='anthropic':
                assistant={'role':'assistant','content':reply(protocol,True)['content']}
                result={'role':'user','content':[{'type':'tool_result','tool_use_id':'call-1','content':'ok'}]}
                final={'role':'assistant','content':reply(protocol)['content']}
                trace=[assistant,result,copy.deepcopy(assistant),copy.deepcopy(result),final]
            elif protocol=='responses':
                call=reply(protocol,True)['output']
                result={'type':'function_call_output','call_id':'call-1','output':'ok'}
                trace=[*call,result,*copy.deepcopy(call),copy.deepcopy(result),*reply(protocol)['output']]
            else:
                assistant=reply(protocol,True)['choices'][0]['message']
                result={'role':'tool','tool_call_id':'call-1','content':'ok'}
                trace=[assistant,result,copy.deepcopy(assistant),copy.deepcopy(result),reply(protocol)['choices'][0]['message']]
            with self.subTest(protocol=protocol),self.assertRaises(ValueError):
                transport._validate_native_trace(trace,protocol)

    def test_complete_request_limit_counts_system_before_credentials_or_http(self):
        with patch.object(providers,'get_provider',return_value={**record('anthropic'), 'context_window_tokens': 200000}), \
             patch.object(providers,'get_key') as key, patch.object(transport,'_request_with_retry') as send:
            session=transport.AgentSession('fixture','fixture-model',[{'role':'user','content':'task'}],system='X'*600001)
            with self.assertRaises(providers.MicuError) as caught:session.step()
            self.assertEqual(caught.exception.code,'context_budget')
            key.assert_not_called();send.assert_not_called()

    def test_large_current_turn_arguments_cannot_escape_final_gate(self):
        history=[{'role':'user','content':'task'}]
        for i in range(8):
            history.extend([{'role':'assistant','content':None,'tool_calls':[{'id':str(i),'type':'function',
                'function':{'name':'write_file','arguments':json.dumps({'content':'A'*80000})}}]},
                {'role':'tool','tool_call_id':str(i),'content':'ok'}])
        sent=copy.deepcopy(history)
        with self.assertRaises(providers.MicuError) as caught:
            request_budget.check({'messages':sent,'tools':TOOLS,'model':'fixture'}, {'context_window_tokens': 200000},32000)
        self.assertEqual(caught.exception.code,'context_budget')

    def test_image_encoding_not_counted_as_text_context(self):
        result=request_budget.check({'messages':[{'role':'user','content':[
            {'type':'image_url','image_url':{'url':'data:image/png;base64,'+'A'*1000000}}]}]}, {}, 1000)
        self.assertEqual(result['images'],1)
        self.assertLess(result['request_chars'],5000)

    def test_image_shaped_tool_arguments_and_schema_count_as_full_text(self):
        fake={'type':'image','source':{'type':'base64','data':'A'*700000}}
        payloads=[
            {'messages':[{'role':'assistant','content':[{'type':'tool_use','id':'call-1','name':'fixture','input':fake}]}]},
            {'tools':[{'name':'fixture','input_schema':{'type':'object','properties':{'record':{'default':fake}}}}]},
            {'input':[{'type':'function_call','call_id':'call-1','name':'fixture','arguments':json.dumps(fake)}]},
            {'messages':[{'role':'tool','tool_call_id':'call-1','content':json.dumps(fake)}]},
        ]
        for payload in payloads:
            with self.subTest(location=next(iter(payload))):
                metrics=request_budget.measure(payload)
                self.assertEqual(metrics['images'],0)
                self.assertGreater(metrics['request_chars'],700000)
                with self.assertRaises(providers.MicuError) as caught:request_budget.check(payload,{'context_window_tokens':200000},32000)
                self.assertEqual(caught.exception.code,'context_budget')

    def test_three_protocol_images_replace_only_encoding_and_preserve_other_fields(self):
        for protocol in ('anthropic','responses','chat_completions'):
            if protocol=='anthropic':
                block={'type':'image','source':{'type':'base64','media_type':'image/png','data':'A'*1000000}}
            elif protocol=='responses':block={'type':'input_image','image_url':'data:image/png;base64,'+'A'*1000000}
            else:block={'type':'image_url','image_url':{'url':'data:image/png;base64,'+'A'*1000000,'detail':'high'}}
            key='input' if protocol=='responses' else 'messages'
            payload={key:[{'role':'user','content':[block]}]}
            before=copy.deepcopy(payload)
            with self.subTest(protocol=protocol):
                metrics=request_budget.check(payload,{},1000)
                self.assertEqual(metrics['images'],1)
                self.assertLess(metrics['request_chars'],5000)
                self.assertEqual(payload,before)
                block['description']='B'*700000
                with self.assertRaises(providers.MicuError):request_budget.check(payload,{'context_window_tokens':200000},1000)

    def test_explicit_window_reserves_output(self):
        with self.assertRaises(providers.MicuError):
            request_budget.check({'messages':[{'role':'user','content':'abc'}]}, {'context_window_tokens':1024},1024)
        self.assertGreater(request_budget.check({'messages':[]},{'context_window_tokens':8192},1024)['input_token_estimate'],0)

    def test_exact_model_profile_applies_to_request(self):
        source=record('anthropic')
        source['model_overrides']={'fixture-model':{'options':{'output_config':{'effort':'high'}}}}
        with patch.object(providers,'get_provider',return_value=source), patch.object(providers,'get_key',return_value=''), \
             patch.object(transport,'_request_with_retry',return_value=('json',reply('anthropic'))) as send:
            session=transport.AgentSession('fixture','fixture-model',[{'role':'user','content':'task'}])
            session.step()
        self.assertEqual(send.call_args.args[2]['output_config'],{'effort':'high'})
        self.assertNotIn('output_config',source['options'])


if __name__=='__main__':unittest.main()
