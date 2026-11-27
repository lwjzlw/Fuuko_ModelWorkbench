"""Protocol-safe live continuation: immutable prefixes, durable receipts, no replay."""
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers
import request_budget
from harness_eval import SyntheticTokenWindow
import transport
import store
from test_harness_transport import TOOLS, record, reply

PROTOCOLS = ('anthropic', 'responses', 'chat_completions')
MESSAGE_ID = 'a' * 32


def returned(identity, size=16000):
    return [{'id':identity, 'content':json.dumps({'ok':True, 'result':'source-start-'+'X'*size+'-source-end',
        'evidence':{'message_id':MESSAGE_ID, 'call_id':identity}})}]


def wire(payload):
    return payload.get('input', payload.get('messages'))


def next_call(protocol, number):
    return json.loads(json.dumps(reply(protocol, True)).replace('call-1', 'call-'+str(number)))


class ContinuationTests(unittest.TestCase):
    def test_cache_markers_do_not_change_previous_message_shapes_or_business_data(self):
        configured = record('anthropic'); configured['prompt_cache']='anthropic_5m'
        with patch.object(providers,'get_provider',return_value=configured),patch.object(providers,'get_key',return_value=''):
            session=transport.AgentSession('fixture','fixture-model',[{'role':'user','content':'task'}],tools=TOOLS,system='rules')
            payloads=[]
            def model(item,path,payload,**kwargs):
                payloads.append(copy.deepcopy(payload))
                return 'json', next_call('anthropic',len(payloads)) if len(payloads)<3 else reply('anthropic')
            with patch.object(transport,'_request_with_retry',side_effect=model):
                session.step();session.step(returned('call-1',50));session.step(returned('call-2',50))
            def clean(messages):
                return [{**row,'content':[{k:v for k,v in block.items() if k!='cache_control'} for block in row['content']]}
                        for row in messages]
            for before,after in zip(payloads,payloads[1:]):
                self.assertEqual(clean(before['messages']),clean(after['messages'][:len(before['messages'])]))

    def test_archive_limit_checked_before_network_and_before_final_success(self):
        with patch.object(providers,'get_provider',return_value=record('anthropic')),patch.object(providers,'get_key',return_value=''):
            session=transport.AgentSession('fixture','fixture-model',[{'role':'user','content':'task'}],tools=TOOLS,checkpoint_context=lambda:'')
            with patch.object(transport,'_request_with_retry',return_value=('json',reply('anthropic',True))) as send:
                session.step()
                with patch.object(store,'MAX_NATIVE_BYTES',4000),self.assertRaises(providers.MicuError) as caught:
                    session.step(returned('call-1'))
                self.assertEqual(caught.exception.code,'native_archive_budget')
                self.assertEqual(send.call_count,1)
                self.assertFalse(session.finished)
            final=transport.AgentSession('fixture','fixture-model',[{'role':'user','content':'task'}])
            huge={'stop_reason':'end_turn','content':[{'type':'text','text':'X'*5000}]}
            with patch.object(transport,'_request_with_retry',return_value=('json',huge)),patch.object(store,'MAX_NATIVE_BYTES',4000), \
                 self.assertRaises(providers.MicuError) as caught:final.step()
            self.assertEqual(caught.exception.code,'native_archive_budget')
            self.assertFalse(final.finished)

    def test_live_history_append_only_even_after_old_compaction_threshold(self):
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol), patch.object(providers,'get_provider',return_value=record(protocol)), \
                 patch.object(providers,'get_key',return_value=''):
                session = transport.AgentSession('fixture','fixture-model',[{'role':'user','content':'task'}],tools=TOOLS)
                sent = []
                def request(item, path, payload, **kwargs):
                    sent.append(copy.deepcopy(payload))
                    return 'json', next_call(protocol,len(sent)) if len(sent)<=22 else reply(protocol)
                results = None
                with patch.object(transport,'_request_with_retry',side_effect=request):
                    for step in range(23):
                        output = session.step(results)
                        results = returned(output['calls'][0]['id'],5000) if output['calls'] else None
                for before, after in zip(sent,sent[1:]):
                    self.assertEqual(wire(before),wire(after)[:len(wire(before))])
                self.assertIn('X'*5000,json.dumps(sent[-1]))
                self.assertTrue(session.export_native_state()['replayable'])

    def test_checkpoint_discards_wire_reasoning_preserves_archive_and_next_prefix(self):
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol), patch.object(providers,'get_provider',return_value=record(protocol)), \
                 patch.object(providers,'get_key',return_value=''), SyntheticTokenWindow(3333):
                events, payloads = [], []
                session = transport.AgentSession('fixture','fixture-model',[{'role':'user','content':'Original constraint'}],
                    tools=TOOLS,checkpoint_context=lambda:'Latest verified task state',checkpoint_listener=events.append)
                replies=[reply(protocol,True),next_call(protocol,2),reply(protocol)]
                def request(item,path,payload,**kwargs):
                    payloads.append(copy.deepcopy(payload))
                    return 'json',replies.pop(0)
                with patch.object(transport,'_request_with_retry',side_effect=request):
                    session.step()
                    session.step(returned('call-1'),user_notes=['Later constraint: preserve originals'])
                    session.step(returned('call-2',20))
                checkpoint = json.dumps(payloads[1],ensure_ascii=False)
                self.assertNotIn('opaque-signature',checkpoint)
                self.assertNotIn('opaque-encrypted',checkpoint)
                self.assertNotIn('private fixture reasoning',checkpoint)
                for value in ('Original constraint','Later constraint: preserve originals',MESSAGE_ID,'call-1'):
                    self.assertIn(value,checkpoint)
                self.assertEqual(wire(payloads[1]),wire(payloads[2])[:len(wire(payloads[1]))])
                self.assertEqual(len(events),1)
                self.assertLess(events[0]['request_chars_after'],events[0]['request_chars_before'])
                state=session.export_native_state()
                self.assertFalse(state['replayable'])
                self.assertIn('X'*16000,json.dumps(state))
                self.assertIn('Later constraint',json.dumps(state))
                restored=transport.AgentSession('fixture','fixture-model',[
                    {'role':'user','content':'Original constraint'}, {'role':'assistant','content':'done'},
                    {'role':'user','content':'Next'}],tools=TOOLS,native_turns=[{'index':1,'message_id':MESSAGE_ID,**state}])
                self.assertNotIn('opaque-',json.dumps(restored.history))
                self.assertNotIn('private fixture reasoning',json.dumps(restored.history))
                self.assertIn(MESSAGE_ID,json.dumps(restored.history))

    def test_no_callback_or_no_receipt_cannot_trigger_context_rewrite(self):
        for callback, content in ((None,returned('call-1')), (lambda:'', [{'id':'call-1','content':'X'*16000}])):
            with patch.object(providers,'get_provider',return_value=record('anthropic')), \
                 patch.object(providers,'get_key',return_value=''), SyntheticTokenWindow(3333), \
                 patch.object(transport,'_request_with_retry',return_value=('json',reply('anthropic',True))) as send:
                session=transport.AgentSession('fixture','fixture-model',[{'role':'user','content':'task'}],tools=TOOLS,
                                               checkpoint_context=callback)
                session.step()
                original=copy.deepcopy(session.history)
                with self.assertRaises(providers.MicuError) as caught: session.step(content)
                self.assertEqual(caught.exception.code,'context_budget')
                self.assertEqual(send.call_count,1)
                self.assertEqual(session.history,original)

    def test_oversized_user_constraint_stops_without_silent_truncation(self):
        with patch.object(providers,'get_provider',return_value=record('anthropic')), \
             patch.object(providers,'get_key',return_value=''), \
             patch.object(transport,'_request_with_retry',return_value=('json',reply('anthropic',True))) as send:
            session=transport.AgentSession('fixture','fixture-model',[{'role':'user','content':'U'*11000}],
                tools=TOOLS,checkpoint_context=lambda:'')
            session.step()
            with SyntheticTokenWindow(3333), self.assertRaises(providers.MicuError):
                session.step(returned('call-1'))
            self.assertEqual(send.call_count,1)
            self.assertEqual(session.checkpoint_count,0)

    def test_anthropic_replay_requires_exact_prefix_and_legacy_falls_back(self):
        with patch.object(providers,'get_provider',return_value=record('anthropic')), patch.object(providers,'get_key',return_value=''):
            session=transport.AgentSession('fixture','fixture-model',[{'role':'user','content':'task'}],system='rules',tools=TOOLS)
            with patch.object(transport,'_request_with_retry',side_effect=[('json',reply('anthropic',True)),('json',reply('anthropic'))]):
                session.step();session.step(returned('call-1',20))
            state=session.export_native_state()
            messages=[{'role':'user','content':'task'}, {'role':'assistant','content':'done'}, {'role':'user','content':'next'}]
            for change in ('none','system','tools','user','legacy'):
                kwargs={'messages':copy.deepcopy(messages),'system':'rules','tools':TOOLS,
                        'native_turns':[{'index':1,'message_id':MESSAGE_ID,**state}]}
                if change=='system':kwargs['system']='changed rules'
                if change=='tools':kwargs['tools']=[]
                if change=='user':kwargs['messages'][0]['content']='changed task'
                if change=='legacy':kwargs['native_turns'][0].pop('prefix_hash')
                restored=transport.AgentSession('fixture','fixture-model',**kwargs)
                self.assertEqual('opaque-signature' in json.dumps(restored.history),change=='none')
                if change!='none':self.assertIn(MESSAGE_ID,json.dumps(restored.history))

    def test_multiple_checkpoints_keep_all_receipts_and_do_not_restore_old_reasoning(self):
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol), patch.object(providers,'get_provider',return_value=record(protocol)), \
                 patch.object(providers,'get_key',return_value=''), SyntheticTokenWindow(4666):
                session=transport.AgentSession('fixture','fixture-model',[{'role':'user','content':'task'}],
                    tools=TOOLS,checkpoint_context=lambda:'')
                payloads=[]
                def request(item,path,payload,**kwargs):
                    payloads.append(copy.deepcopy(payload))
                    return 'json',next_call(protocol,len(payloads)) if len(payloads)<4 else reply(protocol)
                with patch.object(transport,'_request_with_retry',side_effect=request):
                    session.step()
                    for n in range(1,4):session.step(returned('call-'+str(n)),user_notes=['constraint-'+str(n)])
                self.assertEqual(session.checkpoint_count,3)
                state=session.export_native_state()
                self.assertFalse(state['replayable'])
                for n in range(1,4):
                    self.assertIn('call-'+str(n),json.dumps(payloads[-1]))
                    self.assertIn('constraint-'+str(n),json.dumps(payloads[-1]))
                self.assertNotIn('opaque-',json.dumps(payloads[-1]))
                self.assertIn('X'*16000,json.dumps(state))

    def test_reused_call_id_after_checkpoint_rejected_and_state_not_committed(self):
        with patch.object(providers,'get_provider',return_value=record('anthropic')), \
             patch.object(providers,'get_key',return_value=''), SyntheticTokenWindow(3333), \
             patch.object(transport,'_request_with_retry',return_value=('json',reply('anthropic',True))):
            session=transport.AgentSession('fixture','fixture-model',[{'role':'user','content':'task'}],
                tools=TOOLS,checkpoint_context=lambda:'')
            session.step()
            original=copy.deepcopy(session.history)
            original_wire=copy.deepcopy(session._wire_history)
            with self.assertRaises(providers.MicuError) as caught:session.step(returned('call-1'))
            self.assertEqual(caught.exception.code,'tool_call')
            self.assertEqual(session.history,original)
            self.assertEqual(session._wire_history,original_wire)
            self.assertEqual(session.checkpoint_count,0)


if __name__ == '__main__':unittest.main()
