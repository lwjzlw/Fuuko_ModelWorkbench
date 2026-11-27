"""Planning receipts must not poison long-run checkpoints or become evidence."""
import copy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from context_checkpoint import _completed_receipts, build_checkpoint
from runtime_compaction import material_for, validate_summary
from todo_list import TodoList, record_todo_receipt
from test_harness_checkpoint import PROTOCOLS, trace_for, text_of


def plan_payload(*, failed=False, unconfirmed=False):
    arguments = {'todos': [{'content': 'SELF_REPORTED_DONE', 'status': 'completed'}]}
    result = TodoList('test-run').write(**arguments)
    payload = ({'ok': False, 'error': {'code': 'validation', 'message': 'invalid plan'}} if failed
               else {'ok': True, 'result': result})
    payload['evidence'] = {'message_id': 'a' * 32, 'call_id': 'plan0'}
    def persist(entry):
        if unconfirmed:
            raise OSError('synthetic auxiliary persistence failure')
    record_todo_receipt(persist, arguments, payload, 'plan0')
    return payload, result


def plan_trace(protocol, payload):
    trace = trace_for(protocol, count=1, call_prefix='plan', include_notes=False)
    encoded = json.dumps(payload)
    if protocol == 'chat_completions':
        trace[0]['tool_calls'][0]['function']['name'] = 'todo_write'
        trace[1]['content'] = encoded
    elif protocol == 'anthropic':
        trace[0]['content'][-1]['name'] = 'todo_write'
        trace[1]['content'][0].update(content=encoded, is_error=not payload['ok'])
    else:
        trace[1]['name'] = 'todo_write'
        trace[2]['output'] = encoded
    return trace


class TodoCheckpointTests(unittest.TestCase):
    def test_three_protocols_success_failure_and_unconfirmed_plan_do_not_block_business(self):
        for protocol in PROTOCOLS:
            for failed, unconfirmed in ((False, False), (True, False), (False, True), (True, True)):
                with self.subTest(protocol=protocol, failed=failed, unconfirmed=unconfirmed):
                    payload, plan = plan_payload(failed=failed, unconfirmed=unconfirmed)
                    self.assertNotIn('evidence', payload)
                    trace = plan_trace(protocol, payload) + trace_for(protocol, count=2, include_notes=False)
                    original = copy.deepcopy(trace)
                    state = '[本轮自报计划；不是验证证据]\n' + json.dumps(plan)
                    packet = json.loads(text_of(build_checkpoint([], trace, protocol, task_state=state)[0]))
                    self.assertEqual(trace, original)
                    self.assertEqual(packet['tool_count'], 2)
                    self.assertEqual([r['call_id'] for r in packet['receipts']], ['c0', 'c1'])
                    auxiliary = packet['auxiliary_tools']['todo_write']
                    self.assertEqual(auxiliary['count'], 1)
                    self.assertEqual(auxiliary['status_counts']['error'], int(failed))
                    self.assertEqual(auxiliary['persistence_unconfirmed'], int(unconfirmed))
                    self.assertIn('不是业务执行或验收证据', packet['auxiliary_tools']['notice'])
                    self.assertIn('SELF_REPORTED_DONE', packet['task_state_reference'])
                    self.assertNotIn('SELF_REPORTED_DONE', json.dumps(packet['receipts']))
                    self.assertNotIn('plan0', json.dumps(packet))

    def test_plan_only_checkpoint_has_zero_business_receipts(self):
        for protocol in PROTOCOLS:
            for failed, unconfirmed in ((False, False), (True, False), (False, True), (True, True)):
                with self.subTest(protocol=protocol, failed=failed, unconfirmed=unconfirmed):
                    payload, plan = plan_payload(failed=failed, unconfirmed=unconfirmed)
                    packet = json.loads(text_of(build_checkpoint([], plan_trace(protocol, payload), protocol,
                        task_state=json.dumps(plan))[0]))
                    self.assertEqual(packet['tool_count'], 0)
                    self.assertEqual(packet['receipts'], [])
                    self.assertEqual(packet['omitted']['tool_receipts'], 0)
                    self.assertNotIn('receipt_indexes', packet)
                    self.assertNotIn('key_facts', packet)
                    self.assertIn('SELF_REPORTED_DONE', packet['task_state_reference'])
                    self.assertIn('"self_reported": true', packet['task_state_reference'])
                    self.assertEqual(packet['auxiliary_tools']['todo_write']['status_counts']['error'], int(failed))

    def test_missing_business_evidence_still_rejected_and_bad_plan_still_rejected(self):
        for protocol in PROTOCOLS:
            payload, _ = plan_payload()
            business = trace_for(protocol, count=1, include_notes=False)
            if protocol == 'chat_completions':
                business[-1]['content'] = json.dumps({'ok': True, 'result': 'business'})
            elif protocol == 'anthropic':
                business[-1]['content'][0]['content'] = json.dumps({'ok': True, 'result': 'business'})
            else:
                business[-1]['output'] = json.dumps({'ok': True, 'result': 'business'})
            with self.assertRaisesRegex(ValueError, '可读取落盘回执引用'):
                build_checkpoint([], plan_trace(protocol, payload) + business, protocol)
            with self.assertRaisesRegex(ValueError, '有效执行状态'):
                build_checkpoint([], plan_trace(protocol, {'ok': 'true', 'result': 'invalid'}), protocol)
            with self.assertRaisesRegex(ValueError, '没有可引用的结果'):
                build_checkpoint([], plan_trace(protocol, {'ok': True}), protocol)

    def test_long_business_index_counts_do_not_include_plan_calls(self):
        for protocol in PROTOCOLS:
            payload, _ = plan_payload()
            trace = plan_trace(protocol, payload) + trace_for(protocol, count=150, include_notes=False)
            row = build_checkpoint([], trace, protocol, max_chars=4500)[0]
            packet = json.loads(text_of(row))
            self.assertLessEqual(len(json.dumps(row, ensure_ascii=False)), 4500)
            self.assertEqual(sum(i['tool_count'] for i in packet['receipt_indexes']), 150)
            self.assertEqual(packet['tool_count'], 150)
            self.assertEqual(packet['auxiliary_tools']['todo_write']['count'], 1)
            self.assertNotIn('plan0', json.dumps(packet))

    def test_semantic_material_never_uses_plan_as_tool_verification_source(self):
        for protocol in PROTOCOLS:
            payload, plan = plan_payload()
            # Even a legacy/forged citation on a plan never makes it business evidence.
            payload['evidence'] = {'message_id': 'a' * 32, 'call_id': 'plan0'}
            trace = plan_trace(protocol, payload) + trace_for(protocol, count=1, include_notes=False)
            receipts = _completed_receipts(trace, protocol)
            material, encoded = material_for([{'role': 'user', 'content': 'Verify the actual output.'}],
                                             receipts, [], json.dumps(plan))
            tools = [source for source in material['sources'] if source['kind'] == 'tool']
            self.assertEqual(len(tools), 1)
            self.assertEqual(tools[0]['evidence']['call_id'], 'c0')
            self.assertNotIn('SELF_REPORTED_DONE', tools[0]['text'])
            forged = {'schema_version': 1, 'items': [
                {'section': section, 'text': 'Derived state', 'verification': 'reported',
                 'sources': [{'source_id': 'current_request', 'quote': 'Verify the actual output.'}]}
                for section in ('objective', 'unfinished', 'next_action')]}
            forged['items'].append({'section': 'completed', 'text': 'Plan proves completion',
                'verification': 'runtime_checked',
                'sources': [{'source_id': 'plan0', 'quote': 'SELF_REPORTED_DONE'}]})
            with self.assertRaises(ValueError):
                validate_summary(forged, material['sources'])


if __name__ == '__main__':
    unittest.main()
