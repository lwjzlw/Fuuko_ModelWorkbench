"""Synthetic receipts, conservative controls, real archive and protocol replay."""
import copy
import hashlib
import json
import unittest
from unittest.mock import patch
from scripts.measure_receipt_compaction import command_fixture, fixed_trajectory, wire
from tool_model_view import model_view, result_view

class ReceiptCompactionTests(unittest.TestCase):
    def test_success_exact_fields_and_no_mutation(self):
        payload = command_fixture(); before = copy.deepcopy(payload)
        view = model_view('run_command', payload)
        self.assertEqual(payload, before)
        expected = copy.deepcopy(payload)
        for key in ('stderr','timed_out','cancelled','truncated','output_notice'): expected['result'].pop(key)
        expected['result']['output_capture'].pop('streams')
        self.assertEqual(view, expected)
        self.assertEqual(view['result']['stdout'], payload['result']['stdout'])
        self.assertIsNot(view['result']['output_capture'], payload['result']['output_capture'])

    def test_preview_keeps_notice_and_exact_stdout(self):
        payload = fixed_trajectory()[6][1]
        view = model_view('command_session', payload)
        self.assertNotIn('streams', view['result']['output_capture'])
        for key in ('stdout','output_notice','truncated','output_evidence','launch_context','launch'):
            self.assertEqual(view['result'][key], payload['result'][key])

    def test_abnormal_and_unknown_shapes_fail_closed(self):
        for _, payload in fixed_trajectory()[7:16]:
            self.assertEqual(model_view('run_command', payload), payload)
        paths = [('output_capture','future'), ('output_capture','streams','stdout','future'),
                 ('output_evidence','future'), ('output_evidence','read_arguments','future')]
        for path in paths:
            payload = command_fixture(); node = payload['result']
            for key in path[:-1]: node = node[key]
            node[path[-1]] = False
            self.assertEqual(model_view('run_command', payload), payload)
        for key, value in [('exit_code',False), ('running',None), ('truncated','false'), ('stdout',[]), ('stderr',{})]:
            payload = command_fixture(); payload['result'][key] = value
            self.assertEqual(model_view('run_command', payload), payload)
        for capture in (None, [], {'complete': False}):
            payload = command_fixture(); payload['result']['output_capture'] = capture
            self.assertEqual(model_view('run_command', payload), payload)
        payload = command_fixture(); payload['ok'] = False
        self.assertIs(model_view('run_command', payload), payload)
        payload = command_fixture(); payload['result']['output_evidence']['read_arguments']['expected_sha256'] = 'b'*64
        self.assertEqual(model_view('run_command', payload), payload)

    def test_nondefault_notice_and_file_warnings_preserved(self):
        payload = command_fixture(); payload['result']['output_notice'] = 'future warning'
        self.assertEqual(model_view('run_command',payload)['result']['output_notice'],'future warning')
        for fields in ({'replacement_characters':1}, {'page_limited':True}, {'warning':'decoding'}):
            payload = fixed_trajectory()[16][1]; payload['result'].update(fields)
            self.assertEqual(model_view('read_file',payload), payload)
        payload = fixed_trajectory()[-1][1]
        self.assertEqual(model_view('edit_file',payload),payload)

    def test_real_archive_ledger_and_three_protocols_preserve_readback(self):
        import test_command_output_capture as capture_tests
        from test_harness_transport import record, reply
        import providers, transport
        from store import validate_native_state
        fixture = capture_tests.CommandOutputCaptureTests('test_small_output_is_not_archived')
        fixture.setUp(); self.addCleanup(fixture.doCleanups)
        result, _ = fixture.command(capture_tests.captured())
        canonical = {'ok':True,'result':result}
        fixture.record(result)
        before = copy.deepcopy(fixture.tools.tool_ledger)
        view = model_view('run_command',canonical)
        self.assertNotIn('streams', view['result']['output_capture'])
        text_before = fixture.tools.history_evidence(**result['output_evidence']['read_arguments'])
        chunks = [text_before['content']]
        page = text_before
        while page['next_offset'] is not None:
            args = dict(result['output_evidence']['read_arguments'], offset=page['next_offset'], limit=16000)
            page = fixture.tools.history_evidence(**args)
            chunks.append(page['content'])
        full_text = ''.join(chunks)
        self.assertEqual(hashlib.sha256(full_text.encode()).hexdigest(), text_before['source_sha256'])
        source = json.loads(full_text)
        self.assertIn('streams', source['output_capture'])
        self.assertIn('MIDDLE_DIAGNOSTIC', source['stdout'])
        for protocol in ('chat_completions','anthropic','responses'):
            raw = reply(protocol,True)
            if protocol == 'chat_completions': raw['choices'][0]['message']['tool_calls'][0]['function']['name']='run_command'
            elif protocol == 'anthropic': raw['content'][-1]['name']='run_command'
            else: raw['output'][-1]['name']='run_command'
            with self.subTest(protocol=protocol), patch.object(providers,'get_provider',return_value=record(protocol)), patch.object(providers,'get_key',return_value=''), patch.object(transport,'_request_with_retry',side_effect=[('json',raw),('json',reply(protocol))]) as send:
                session=transport.AgentSession('fixture','fixture-model',[{'role':'user','content':'synthetic task'}],tools=[{'name':'run_command','description':'fixture','parameters':{'type':'object','properties':{}}}])
                session.step(); session.step([{'id':'call-1','content':wire(view)}])
                request=send.call_args.args[2]
                if protocol=='chat_completions': contents=[r['content'] for r in request['messages'] if r.get('role')=='tool']
                elif protocol=='responses': contents=[r['output'] for r in request['input'] if r.get('type')=='function_call_output']
                else: contents=[b['content'] for r in request['messages'] if isinstance(r.get('content'),list) for b in r['content'] if b.get('type')=='tool_result']
                self.assertEqual(json.loads(contents[0]),view)
                state=session.export_native_state(); validate_native_state(state)
                restored=transport.AgentSession('fixture','fixture-model',[{'role':'user','content':'synthetic task'},{'role':'assistant','content':'done'},{'role':'user','content':'next'}],tools=[{'name':'run_command','description':'fixture','parameters':{'type':'object','properties':{}}}],native_turns=[{'index':1,**state}])
                self.assertIn('output_evidence',json.dumps(restored.history))
        self.assertEqual(fixture.tools.tool_ledger,before)
        again=fixture.tools.history_evidence(**result['output_evidence']['read_arguments'])
        # A second complete read of one location carries the readback-guard notice (2026-12-06).
        self.assertIn('readback_notice',again)
        self.assertEqual({k:v for k,v in again.items() if k!='readback_notice'},text_before)
        wrong=dict(result['output_evidence']['read_arguments'],expected_sha256='0'*64)
        with self.assertRaises(ValueError): fixture.tools.history_evidence(**wrong)

if __name__=='__main__': unittest.main()