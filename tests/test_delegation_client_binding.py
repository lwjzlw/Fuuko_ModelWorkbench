"""Offline receipt regression. REJECTED_DELEGATION_ERRORS=1 checks preserved v1."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import delegation_client as client
from native_tools import ToolError


def fingerprint(request, identity, action, arguments):
    # Independent protocol fixture: old rejected client need not expose helper.
    binding = {key: request.get(key) for key in (
        'run_id', 'chat_id', 'project_id', 'assistant_message_id',
        'source_message_id', 'provider', 'model', 'source_fingerprint', 'mode')}
    binding['delegation_depth'] = request.get('delegation_depth', 0)
    body = {'binding': binding, 'call_id': identity, 'action': action, 'arguments': arguments}
    raw = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


class ReceiptBindingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='binding-')
        self.addCleanup(temp.cleanup)
        self.request = {
            'data_dir':temp.name, 'run_id':'run-a', 'chat_id':'chat-a',
            'project_id':'project-a', 'assistant_message_id':'assistant-a',
            'source_message_id':'user-a', 'provider':'deepseek', 'model':'model-a',
            'source_fingerprint':'endpoint-a', 'mode':'full',
            'delegation_depth':0, 'delegation_enabled':True, 'delegation_protocol_version':2}
        self.args = {'task':'读取甲文件', 'max_steps':12}
        self.events = []
        self.response = {'result':{'status':'returned','result':'fresh'}}

    def save(self, identity='call', arguments=None, bound=True, payload=None):
        args = self.args if arguments is None else arguments
        value = {'call_id':identity, 'action':'run', **(self.response if payload is None else payload)}
        if bound:
            value['request_sha256'] = fingerprint(self.request, identity, 'run', args)
        target = client.reply_path(self.request, identity, 'run')
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
        return target

    def emit(self, kind, **event):
        self.events.append(event)
        self.save(event['call_id'], event['arguments'], self.request.get('delegation_protocol_version') == 2)

    def invoke(self, identity='call', arguments=None, emit=None):
        return client.call(self.request, emit or self.emit, 'delegate_task',
                           self.args if arguments is None else arguments, identity, 2)

    def conflict(self, **kwargs):
        with self.assertRaises(ToolError) as raised:
            self.invoke(**kwargs)
        self.assertEqual(raised.exception.code, 'delegation_conflict')

    def test_v2_same_id_changed_task_or_budget_cannot_reuse_success(self):
        self.save()
        for args in ({'task':'改写乙文件','max_steps':12}, {'task':'读取甲文件','max_steps':1}):
            with self.subTest(args=args):
                self.conflict(arguments=args)
        self.assertFalse(self.events)

    def test_v2_changed_request_source_cannot_reuse_success(self):
        self.save()
        for key in ('provider','model','source_fingerprint','chat_id','project_id','assistant_message_id','source_message_id'):
            before = self.request[key]
            with self.subTest(key=key):
                self.request[key] = before + '-changed'
                self.conflict()
            self.request[key] = before
        self.assertFalse(self.events)

    def test_v2_missing_binding_rejected_and_not_cached_as_limit(self):
        for identity, payload in (
            ('old-success',{'result':{'status':'returned','result':'stale'}}),
            ('old-limit',{'error':'old quota','error_code':'delegation_limit'})):
            with self.subTest(identity=identity):
                self.save(identity, bound=False, payload=payload)
                self.conflict(identity=identity)
                self.assertNotIn('_delegation_limit_run', self.request)
        self.assertEqual(self.invoke('fresh')['result'], 'fresh')
        self.assertEqual(len(self.events), 1)

    def test_v2_canonical_key_order_allows_exact_replay_without_emit(self):
        self.save()
        self.assertEqual(self.invoke(arguments={'max_steps':12,'task':'读取甲文件'})['result'], 'fresh')
        self.assertFalse(self.events)

    def test_v2_valid_error_keeps_code_and_hash(self):
        self.response = {'error':'budget','error_code':'delegation_budget'}
        with self.assertRaises(ToolError) as raised:
            self.invoke()
        self.assertEqual(raised.exception.code, 'delegation_budget')
        self.assertEqual(len(self.events), 1)

    def test_v2_quota_cache_is_also_bound_to_request_source(self):
        self.response = {'error':'quota','error_code':'delegation_limit'}
        with self.assertRaises(ToolError):
            self.invoke('quota')
        self.request['source_fingerprint'] = 'different-endpoint'
        self.response = {'result':{'status':'returned','result':'fresh'}}
        self.assertEqual(self.invoke('fresh')['result'], 'fresh')
        self.assertEqual(len(self.events), 2)

    def test_legacy_first_call_works_without_hash_and_repeat_emits_again(self):
        self.request.pop('delegation_protocol_version')
        self.assertEqual(self.invoke()['result'], 'fresh')
        self.assertEqual(self.invoke()['result'], 'fresh')
        self.assertEqual(len(self.events), 2)

    def test_legacy_version_one_first_call_works(self):
        self.request['delegation_protocol_version'] = 1
        self.assertEqual(self.invoke()['status'], 'returned')
        self.assertEqual(len(self.events), 1)

    def test_legacy_same_id_argument_or_source_change_rejected(self):
        self.request.pop('delegation_protocol_version')
        self.invoke()
        self.conflict(arguments={'task':'改写乙文件','max_steps':12})
        self.request['source_fingerprint'] = 'other-endpoint'
        self.conflict()
        self.assertEqual(len(self.events), 1)

    def test_legacy_unknown_preexisting_receipt_rejected_without_emit(self):
        self.request.pop('delegation_protocol_version')
        self.save(bound=False)
        self.conflict()
        self.assertFalse(self.events)

    def test_legacy_preexisting_fatal_envelope_and_result_stop_before_emit(self):
        self.request.pop('delegation_protocol_version')
        for identity, payload in (
            ('fatal-envelope', {'error':'unsettled', 'parent_must_stop':True}),
            ('fatal-result', {'result':{'status':'returned','parent_must_stop':True}})):
            with self.subTest(identity=identity):
                self.save(identity, bound=False, payload=payload)
                with self.assertRaisesRegex(RuntimeError, '未可靠结算'):
                    self.invoke(identity)
        self.assertFalse(self.events)

    def test_legacy_quota_error_does_not_enable_new_dispatch_cache(self):
        self.request.pop('delegation_protocol_version')
        self.response = {'error':'quota','error_code':'delegation_limit'}
        with self.assertRaises(ToolError) as raised:
            self.invoke('quota')
        self.assertEqual(raised.exception.code, 'delegation_limit')
        self.assertNotIn('_delegation_limit_run', self.request)
        self.response = {'result':{'status':'returned','result':'fresh'}}
        self.assertEqual(self.invoke('later')['status'], 'returned')
        self.assertEqual(len(self.events), 2)

    def test_legacy_plain_host_error_remains_failure_and_next_call_works(self):
        self.request.pop('delegation_protocol_version')
        self.response = {'error':'old host error'}
        with self.assertRaises(ToolError) as raised:
            self.invoke('failed')
        self.assertEqual(raised.exception.code, 'delegation_failed')
        self.response = {'result':{'status':'returned','result':'fresh'}}
        self.assertEqual(self.invoke('later')['status'], 'returned')

    def test_legacy_emit_failure_does_not_establish_unknown_binding(self):
        self.request.pop('delegation_protocol_version')
        def broken(*args, **kwargs):
            raise OSError('pipe closed')
        with self.assertRaises(OSError):
            self.invoke(emit=broken)
        self.save(bound=False)
        self.conflict()

    def test_unsupported_protocol_rejected_before_emit(self):
        for value in (True, '2', 3):
            with self.subTest(value=value):
                self.request['delegation_protocol_version'] = value
                with self.assertRaises(ToolError) as raised:
                    self.invoke()
                self.assertEqual(raised.exception.code, 'delegation_denied')
        self.assertFalse(self.events)

    def test_legacy_fresh_host_must_stop_and_cancel_remain_fatal(self):
        self.request.pop('delegation_protocol_version')
        self.response = {'error':'unsettled', 'parent_must_stop':True}
        with self.assertRaisesRegex(RuntimeError, '未可靠结算'):
            self.invoke()
        cancel = client.reply_path(self.request, 'new', 'run').parent.parent/'cancel'
        cancel.write_text('cancel', encoding='utf-8')
        with self.assertRaisesRegex(RuntimeError, '取消'):
            self.invoke('new')
        self.assertEqual(len(self.events), 1)


if __name__ == '__main__':
    unittest.main()
