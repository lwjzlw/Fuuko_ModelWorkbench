import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import cli_claude
import cli_codex


class NativeOriginTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.host = SimpleNamespace(mode='full', approval='ask', ask=Mock(return_value='允许'))
        self.codex = cli_codex.Turn(self.emit, self.host)
        self.codex.thread_id = 'main'

    def emit(self, kind, **values):
        self.events.append({'type': kind, **values})

    def test_user_auto_memory_opt_out_survives_account_environment_isolation(self):
        with tempfile.TemporaryDirectory() as data, patch.dict(os.environ,{'CLAUDE_CODE_DISABLE_AUTO_MEMORY':'1',
                                                                           'ANTHROPIC_AUTH_TOKEN':'unrelated'}):
            for native in (False,True):
                env=cli_claude.child_env(data,native=native)
                self.assertEqual(env.get('CLAUDE_CODE_DISABLE_AUTO_MEMORY'),'1')
                self.assertNotIn('ANTHROPIC_AUTH_TOKEN',env)

    def codex_event(self, thread, phase, item_type, item_id, **kwargs):
        self.codex.notify('item/'+phase, {'threadId': thread, 'item': {'id':item_id,'type': item_type, **kwargs}})

    def test_claude_results_keep_first_parameters_and_parent_when_result_omits_it(self):
        mapper = cli_claude._Mapper(self.emit)
        mapper.feed(json.dumps({'type':'assistant','agent_id':'reader', 'parent_tool_use_id':'agent-tool',
                                'message':{'content':[{'type':'tool_use','name':'Read','id':'proof','input':{'path':'fixture'}}]}}))
        mapper.feed(json.dumps({'type':'user','message':{'content':[
            {'type':'tool_result','tool_use_id':'proof','content':'fixture value'}]}}))
        self.assertEqual(self.events[0]['arguments'], self.events[1]['arguments'])
        self.assertEqual(self.events[1]['arguments']['input'], {'path': 'fixture'})
        for event in self.events:
            self.assertEqual((event['call_id'], event['parent_call_id'], event['agent_id']),
                             ('cc-proof','cc-agent-tool','reader'))

    def test_claude_approval_identifies_requesting_agent_without_accepting_for_it(self):
        host = cli_claude._Host(self.emit, None, 'full', {'approval':'ask'})
        host.ask = Mock(return_value='拒绝')
        reply = host.handle({'type':'control_request','request_id':'r','request':{
            'subtype':'can_use_tool','tool_name':'Read','input':{'path':'fixture'},
            'tool_use_id':'read1','parent_tool_use_id':'agent1','agent_id':'reader'}})
        self.assertEqual(reply['response']['response']['behavior'], 'deny')
        self.assertEqual(host.ask.call_args.args[2],
                         {'agent_id':'reader','parent_call_id':'cc-agent1','related_call_id':'cc-read1'})

    def test_claude_shell_receipt_preserves_table_values_and_still_bounds_long_output(self):
        mapper = cli_claude._Mapper(self.emit)
        marker = 'FIXTURE_VALUE'
        output = ('column description ' * 34) + marker
        for native_output in (output, output + ' X' * 2000):
            mapper.feed(json.dumps({'type':'user','message':{'content':[
                {'type':'tool_result','tool_use_id':'table','content':native_output}]}}))
            preview = self.events[-1]['result']['result']['output']
            self.assertIn(marker, preview)
            self.assertEqual(preview.endswith('…（已截断）'), len(native_output) > cli_claude.TOOL_OUTPUT_LIMIT)

    def test_codex_known_child_text_is_public_progress_without_parent_answer_error_or_usage(self):
        self.codex_event('main','completed','collabAgentToolCall','spawn',tool='spawnAgent',receiverThreadIds=['child'])
        self.codex.notify('thread/started',{'thread':{'id':'child','parentThreadId':'main','agentNickname':'reader'}})
        self.codex_event('child','completed','commandExecution','read',command='type fixture',status='completed')
        self.codex_event('child','completed','agentMessage','answer',text='child only')
        self.codex.notify('turn/completed',{'threadId':'child','turn':{'status':'completed'}})
        self.codex.notify('thread/tokenUsage/updated',{'threadId':'child','tokenUsage':{'last':{'inputTokens':99}}})
        self.codex_event('unrelated','completed','commandExecution','read',command='do not show')
        child = self.events[-2]
        self.assertEqual((child['agent_id'],child['agent_label'],child['parent_call_id'],child['call_id']),
                         ('child','reader','spawn','child/read'))
        self.assertEqual(len(self.events), 3)
        self.assertEqual((self.events[-1]['type'], self.events[-1]['segment']['final'], self.events[-1]['agent_id']),
                         ('text', False, 'child'))
        self.assertIn('子代理 reader', self.events[-1]['text'])
        self.assertIn('child only', self.events[-1]['text'])
        self.assertEqual(self.codex.final, [])
        self.assertFalse(self.codex.done)
        self.assertEqual(self.codex.usage, {})

    def test_known_descendant_approval_and_unknown_thread_rejection(self):
        self.codex_event('main','completed','subAgentActivity','activity',kind='started',
                         agentThreadId='child',agentPath='/root/reader')
        self.codex_event('child','completed','collabAgentToolCall','spawn2',tool='spawnAgent',receiverThreadIds=['grandchild'])
        req={'threadId':'grandchild','itemId':'cmd','command':'type fixture'}
        self.assertEqual(self.codex.approval('item/commandExecution/requestApproval',req)['result']['decision'], 'accept')
        self.assertEqual(self.host.ask.call_args.args[2], {'agent_id':'grandchild',
                         'parent_call_id':'child/spawn2','related_call_id':'grandchild/cmd'})
        self.assertIn('error', self.codex.approval('item/commandExecution/requestApproval',dict(req,threadId='unrelated')))
        self.host.ask.assert_called_once()

    def test_permissions_grant_is_exact_turn_only_with_complete_visible_request(self):
        method='item/permissions/requestApproval'
        permissions={'fileSystem':{'read':['/fixture/input']}}
        req={'threadId':'main','itemId':'request','cwd':'/fixture','permissions':permissions}
        self.assertEqual(self.codex.approval(method,req)['result'],{'permissions': permissions,'scope':'turn'})
        self.assertIn('/fixture/input', self.host.ask.call_args.args[0])
        self.host.ask.reset_mock()
        for p in [{'futureFeature':True}, {'fileSystem':{'read':['x'*2800]}}]:
            self.assertEqual(self.codex.approval(method,dict(req,permissions=p))['result']['permissions'], {})
        self.host.mode='read'
        self.assertEqual(self.codex.approval(method,req)['result']['permissions'], {})
        self.host.ask.assert_not_called()
