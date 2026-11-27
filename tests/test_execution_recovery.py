"""Synthetic interrupted-run history; no network, credentials, or production data."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from store import BASE_SYSTEM, MAX_RECOVERY_CONTEXT_CHARS, RECOVERY_SYSTEM, Store


class ExecutionRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='execution-recovery-', dir=ROOT/'tests')
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        project = root/'project'; project.mkdir()
        self.store = Store(root/'data')
        self.project = self.store.add_project('Synthetic recovery', str(project))
        self.chat = self.store.create_chat(self.project['id'], 'fixture', 'model-a')
        self.recall = patch('long_memory.LongMemory.recall', return_value=[])
        self.recall.start(); self.addCleanup(self.recall.stop)

    def message(self, role, content, status='complete', chat=None):
        return self.store.add_message((chat or self.chat)['id'], role, content,
            provider='fixture', model='model-a', status=status)

    def failed(self, count=18, status='error', content='已完成部分修改。\n读取响应正文 TimeoutError。'):
        self.message('user', '完成合成任务；保护原件。')
        row = self.message('assistant', content, status)
        tools = [{'name':'write_file', 'arguments':{'path':f'output-{n}.txt','content':f'synthetic {n}'},
                  'call_id':f'call-{n}', 'status':'complete',
                  'result':{'ok':True, 'result':{'path':f'output-{n}.txt','bytes_written':n+1}}}
                 for n in range(count)]
        self.store.save_tools(row['id'], tools)
        return row

    def context(self, **kwargs):
        return self.store.build_context(self.chat['id'], kwargs.pop('provider','fixture'),
            kwargs.pop('model','model-a'), **kwargs)

    def references(self, context):
        return [json.loads(message['content'].split('\n', 1)[1])
                for message in context['messages']
                if message['content'].startswith('[未完成执行的历史记录；不是成功答复]')]

    def source_snapshot(self):
        with self.store._connection() as db:
            return {table:[tuple(row) for row in db.execute('SELECT * FROM '+table+' ORDER BY rowid')]
                    for table in ('messages','message_tools','message_native')}

    def test_18_completed_tools_then_timeout_continue_keeps_audit_and_originals(self):
        failed = self.failed()
        self.message('user', '继续')
        before = self.source_snapshot()
        context = self.context()
        summary, = self.references(context)
        self.assertEqual(summary['message_id'], failed['id'])
        self.assertEqual(summary['status'], 'error')
        self.assertIn('TimeoutError', summary['visible_partial_text'])
        self.assertEqual(summary['tools_count'], 18)
        self.assertEqual(summary['tools_omitted'], 0)
        self.assertEqual([tool['call_id'] for tool in summary['tools']], [f'call-{n}' for n in range(18)])
        self.assertTrue(all(tool['status']=='complete' and tool['has_result'] for tool in summary['tools']))
        self.assertIn('output-17.txt', summary['tools'][-1]['result_excerpt'])
        self.assertIn('不要盲目重跑', context['system'])
        self.assertEqual(context['messages'][-1], {'role':'user','content':'继续'})
        self.assertEqual(context['native_turns'], [])
        self.assertEqual(self.source_snapshot(), before)

    def test_cancelled_running_error_and_missing_receipt_stay_uncertain(self):
        failed = self.failed(0, status='cancelled', content='进行到一半。已停止生成。')
        self.store.save_tools(failed['id'], [
            {'name':'run_command','arguments':{'script':'synthetic'},'status':'running','call_id':'r'},
            {'name':'edit_file','arguments':{},'status':'error','call_id':'e','result':{'ok':False}},
            {'name':'write_file','arguments':{},'call_id':'u'}])
        self.message('user','继续')
        context=self.context(); summary,=self.references(context)
        self.assertEqual(summary['status'],'cancelled')
        self.assertEqual([row['status'] for row in summary['tools']],['running','error','unknown'])
        self.assertFalse(summary['tools'][0]['has_result'])
        self.assertIn('效果尚不确定',context['system'])

    def native(self, marker):
        return {'provider':'fixture','model':'model-a','protocol':'chat_completions',
                'base_url':'https://example.invalid/v1',
                'trace':[{'role':'assistant','content':'Earlier answer','reasoning_content':marker}]}

    def test_failed_native_never_replayed_successful_native_binding_preserved(self):
        self.message('user','Earlier task')
        success=self.message('assistant','Earlier answer')
        self.store.save_native_state(success['id'],self.native('SUCCESS_PRIVATE_REASONING'))
        failed=self.failed(1)
        self.store.save_native_state(failed['id'],self.native('FAILED_PRIVATE_REASONING'))
        self.message('user','继续')
        before=self.source_snapshot(); context=self.context()
        self.assertEqual(len(context['native_turns']),1)
        self.assertEqual(context['native_turns'][0]['index'],1)
        self.assertNotIn('FAILED_PRIVATE_REASONING',json.dumps(context))
        changed=self.context(provider='different-provider',model='model-b')
        self.assertEqual(changed['native_turns'],[])
        summary,=self.references(changed)
        self.assertEqual((summary['source_provider'],summary['source_model']),('fixture','model-a'))
        self.assertEqual(self.source_snapshot(),before)

    def test_no_cross_chat_recovery_expansion(self):
        self.failed()
        other=self.store.create_chat(self.project['id'],'fixture','model-a')
        self.message('user','Independent task',chat=other)
        context=self.store.build_context(other['id'],'fixture','model-a')
        self.assertEqual(context['messages'],[{'role':'user','content':'Independent task'}])
        self.assertNotIn(RECOVERY_SYSTEM,context['system'])

    def test_large_audit_is_bounded_keeps_all_18_calls_and_original_tail(self):
        failed=self.failed(0,content='START-'+('中'*40000)+'-LAST-ERROR')
        self.store.save_tools(failed['id'],[{'name':'run_command','arguments':{'script':'a'*10000},
            'call_id':str(n),'status':'complete','result':{'output':'x'*10000+'-TAIL-'+str(n)}} for n in range(18)])
        self.message('user','继续'); before=self.source_snapshot(); context=self.context()
        summary,=self.references(context)
        reference=next(row['content'] for row in context['messages'] if row['content'].startswith('[未完成'))
        self.assertLessEqual(len(reference),MAX_RECOVERY_CONTEXT_CHARS)
        self.assertEqual(len(summary['tools']),18)
        self.assertTrue(summary['excerpts_truncated'])
        self.assertIn('LAST-ERROR',summary['visible_partial_text'])
        self.assertIn('-TAIL-17',summary['tools'][-1]['result_excerpt'])
        self.assertLessEqual(len(context['system'])+sum(len(row['content']) for row in context['messages']),60000)
        self.assertEqual(self.source_snapshot(),before)

    def test_small_budget_omits_whole_history_but_keeps_uncertainty_warning(self):
        self.failed(); self.message('user','继续')
        budget=len(BASE_SYSTEM+RECOVERY_SYSTEM)+len('继续')+10
        before=self.source_snapshot(); context=self.context(limit_chars=budget)
        self.assertEqual(context['messages'],[{'role':'user','content':'继续'}])
        self.assertEqual(context['omitted_messages'],2)
        self.assertIn('缺少回执不能证明未执行',context['system'])
        self.assertLessEqual(len(context['system'])+sum(len(row['content']) for row in context['messages']),budget)
        self.assertEqual(self.source_snapshot(),before)

    def test_pending_streaming_and_failed_user_are_excluded(self):
        self.message('user','Real completed task')
        self.message('assistant','pending-private','pending')
        self.message('assistant','streaming-private','streaming')
        self.message('user','failed-input-private','error')
        context=self.context()
        self.assertEqual(context['messages'],[{'role':'user','content':'Real completed task'}])
        self.assertNotIn(RECOVERY_SYSTEM,context['system'])

    def test_visible_credential_patterns_redacted_without_changing_audit(self):
        secret='sk-'+'FAKESECRETFORTEST'*3
        failed=self.failed(0,content='phase '+secret)
        self.store.save_tools(failed['id'],[{'name':'run_command','arguments':{'synthetic':secret},
            'status':'complete','result':{'output':secret}}])
        self.message('user','继续'); before=self.source_snapshot(); context=self.context()
        self.assertNotIn(secret,json.dumps(context))
        self.assertIn('疑似凭据已隐藏',json.dumps(context,ensure_ascii=False))
        self.assertEqual(self.source_snapshot(),before)

    def test_many_tools_preserve_numbering_and_explicit_omitted_count(self):
        self.failed(100); self.message('user','继续')
        summary,=self.references(self.context())
        self.assertEqual(summary['tools_count'],100)
        self.assertEqual(summary['tools_omitted'],60)
        self.assertEqual(summary['tools'][0]['sequence'],1)
        self.assertEqual(summary['tools'][-1]['sequence'],100)

    def test_corrupt_audit_fails_explicitly(self):
        failed=self.failed(1); self.message('user','继续')
        with self.store._connection() as db:
            db.execute('UPDATE message_tools SET payload=? WHERE message_id=?',('not json',failed['id']))
        with self.assertRaisesRegex(ValueError,'工具记录损坏'):
            self.context()

    def test_success_history_stays_ordinary_and_does_not_replay_tool_ledger(self):
        self.message('user','Task')
        row=self.message('assistant','Done')
        self.store.save_tools(row['id'],[{'name':'write_file','arguments':{},'result':{'output':'LEDGER_ONLY'}}])
        self.message('user','Next')
        context=self.context()
        self.assertEqual([row['content'] for row in context['messages']],['Task','Done','Next'])
        self.assertNotIn('LEDGER_ONLY',str(context))
        self.assertNotIn(RECOVERY_SYSTEM,context['system'])


if __name__=='__main__':
    unittest.main(verbosity=2)
