"""Actual Store request projection, original history and protocol role preservation."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from store import Store
from handoff_store import HandoffStore


class HandoffContextTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='mw-handoff-context-')
        self.addCleanup(self.temp.cleanup)
        root=Path(self.temp.name);(root/'project').mkdir()
        self.store=Store(root/'data')
        project=self.store.add_project('Synthetic',root/'project')
        self.chat=self.store.create_chat(project['id'],'fixture','exact')
        self.messages=[]
        for index in range(5):
            self.messages.append(self.store.add_message(self.chat['id'],'user',f'Human instruction {index}: preserve originals and verify changes.', 'fixture','exact'))
            self.messages.append(self.store.add_message(self.chat['id'],'assistant',f'OLD_MARKER_{index} '+('Public progress details. '*250),'fixture','exact'))
        self.handoffs=HandoffStore(self.store)
        record=self.handoffs.capture(self.chat['id'],'fixture','exact','fingerprint')
        source=record['sources'][0]
        summary={'schema_version':1,'items':[{'section':section,'text':section+': preserve originals and verify changes.',
            'verification':'reported','sources':[{'source_id':source['source_id'],'quote':self.messages[0]['content']}]} for section in ('objective','unfinished','next_action')]}
        ready=self.handoffs.ready(record['id'],summary)
        self.assertEqual(ready['state'],'ready')
        self.record=self.handoffs.install(record['id'],'fingerprint')
        self.latest=self.store.add_message(self.chat['id'],'user','Latest correction: do not deploy; only finish the local tests.','fixture','exact')

    def build(self,**kwargs):
        return self.store.build_context(self.chat['id'],'fixture','exact',handoff_fingerprint='fingerprint',**kwargs)

    def test_installed_projection_keeps_real_human_roles_recent_original_and_original_db(self):
        before=self.store.get_chat(self.chat['id'])['messages']
        result=self.build()
        self.assertEqual(result['handoff_id'],self.record['id'])
        self.assertEqual(result['messages'][0],{'role':'user','content':self.messages[0]['content']})
        self.assertEqual(result['messages'][1]['role'],'assistant')
        self.assertIn('derived_history_handoff',result['messages'][1]['content'])
        self.assertNotIn('derived_history_handoff',result['system'])
        self.assertEqual(result['messages'][-1]['content'],self.latest['content'])
        self.assertIn('OLD_MARKER_3',json.dumps(result['messages']))
        self.assertIn('OLD_MARKER_4',json.dumps(result['messages']))
        self.assertNotIn('OLD_MARKER_0',json.dumps(result['messages']))
        self.assertEqual(self.store.get_chat(self.chat['id'])['messages'],before)

    def test_budget_fallback_does_not_partially_use_summary_and_drop_uncaptured_suffix(self):
        actual=self.build(limit_chars=4000)
        expected=self.store.build_context(self.chat['id'],'fixture','exact',limit_chars=4000)
        self.assertEqual(actual,expected)
        self.assertIsNone(actual['handoff_id'])

    def test_source_change_or_revoke_returns_to_ordinary_history(self):
        wrong=self.store.build_context(self.chat['id'],'fixture','exact',handoff_fingerprint='changed')
        self.assertIsNone(wrong['handoff_id'])
        self.handoffs.revoke(self.record['id'])
        self.assertIsNone(self.build()['handoff_id'])

    def test_original_prefix_edit_invalidates_active_projection(self):
        self.store.update_message(self.messages[1]['id'],content='The public result was corrected.')
        self.assertIsNone(self.build()['handoff_id'])

    def test_native_replay_indices_account_for_two_prepended_messages(self):
        message=self.messages[-1]
        self.store.save_native_state(message['id'],{'provider':'fixture','model':'exact','protocol':'chat_completions',
            'base_url':'https://fixture.invalid','trace':[{'role':'assistant','content':message['content']}]})
        result=self.build()
        self.assertEqual(len(result['native_turns']),1)
        native=result['native_turns'][0]
        self.assertEqual(result['messages'][native['index']]['content'],message['content'])
        self.assertGreaterEqual(native['index'],2)


if __name__=='__main__':unittest.main()
