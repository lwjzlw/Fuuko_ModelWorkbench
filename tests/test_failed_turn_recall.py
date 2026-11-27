"""Failed requests remain auditable without being silently replayed as memory."""
import sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import native_tools, semantic_memory, memory_settings
from long_memory import LongMemory
from store import Store

class FailedTurnRecallTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='failed-recall-')
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.workspace=self.root/'project';self.workspace.mkdir()
        self.store=Store(self.root/'data');self.project=self.store.add_project('Fixture',str(self.workspace))
        self.memory=LongMemory(self.store)
        self.chat=self.store.create_chat(self.project['id'],'fixture','fixture-model')
        self.failed=self.store.add_message(self.chat['id'],'user','RecallMarker FAILED_REQUEST_BODY','fixture','fixture-model')
        self.error=self.store.add_message(self.chat['id'],'assistant','empty response','fixture','fixture-model','error')
        self.good=self.store.add_message(self.chat['id'],'user','RecallMarker CONFIRMED_REQUEST','fixture','fixture-model')
        self.store.add_message(self.chat['id'],'assistant','RecallMarker CONFIRMED_RESULT','fixture','fixture-model')
        self.memory.sync()

    def search(self,**kwargs):
        return self.memory.search(self.project['id'],'fixture','fixture-model','RecallMarker',**kwargs)

    def ids(self,result):return {i['message_id'] for i in result['items']}

    def test_default_tool_excludes_failed_request_but_archive_and_get_preserve_it(self):
        request={'mode':'read','run_id':'failed-recall-fixture','workspace':str(self.workspace),'data_dir':str(self.root/'data'),
                 'project_id':self.project['id'],'provider':'fixture','model':'fixture-model','chat_id':self.chat['id']}
        with mock_context(request) as tools:
            default=tools.memory_search('RecallMarker')
            archive=tools.memory_search('RecallMarker',kind='archive')
        self.assertNotIn(self.failed['id'],self.ids(default))
        self.assertIn(self.good['id'],self.ids(default))
        self.assertIn(self.failed['id'],self.ids(archive))
        found=next(i for i in archive['items'] if i['message_id']==self.failed['id'])
        self.assertIn('FAILED_REQUEST_BODY',self.memory.get(self.project['id'],'fixture','fixture-model',found['id'])['content'])
        self.assertIn(self.failed['id'],self.ids(self.search())) # History UI remains complete.

    def test_automatic_context_skips_failed_body_but_preserves_successful_history(self):
        chat=self.store.create_chat(self.project['id'],'fixture','fixture-model')
        self.store.add_message(chat['id'],'user','RecallMarker','fixture','fixture-model')
        context=self.store.build_context(chat['id'],'fixture','fixture-model')
        self.assertNotIn('FAILED_REQUEST_BODY',context['system'])
        self.assertNotIn('FAILED_REQUEST_BODY',context['turn_context'])
        # R13: recall travels in turn_context, not the cached system prompt.
        self.assertIn('CONFIRMED_',context['turn_context'])
        self.assertNotIn('CONFIRMED_',context['system'])
        self.assertIn(self.failed['id'],self.ids(self.search()))

    def test_filter_rechecks_status_without_reindexing_and_before_limit(self):
        for status,visible in [('complete',True),('cancelled',False),('error',False),('complete',True)]:
            with self.subTest(status=status):
                self.store.update_message(self.error['id'],status=status)
                self.assertEqual(self.failed['id'] in self.ids(self.search(exclude_failed_turns=True)),visible)
        self.store.update_message(self.error['id'],status='error')
        self.assertEqual(len(self.search(exclude_failed_turns=True,limit=1)['items']),1)

    def test_failure_does_not_bind_to_an_earlier_user_across_another_user(self):
        earlier=self.store.add_message(self.chat['id'],'user','RecallMarker earlier standalone','fixture','fixture-model')
        failed=self.store.add_message(self.chat['id'],'user','RecallMarker failed adjacent','fixture','fixture-model')
        self.store.add_message(self.chat['id'],'assistant','no response','fixture','fixture-model','error')
        self.memory.sync()
        found=self.ids(self.search(exclude_failed_turns=True))
        self.assertIn(earlier['id'],found);self.assertNotIn(failed['id'],found)

    def test_cached_semantic_hit_cannot_reintroduce_failed_request(self):
        identity=next(i['id'] for i in self.search()['items'] if i['message_id']==self.failed['id'])
        with mock.patch.object(memory_settings,'read',return_value={'semantic_enabled':True}), \
             mock.patch.object(semantic_memory.SemanticMemory,'search',return_value={'available':True,'items':[{'id':identity,'score':.99,'offset':0}]}):
            self.assertNotIn(self.failed['id'],self.ids(self.search(exclude_failed_turns=True)))
        with self.assertRaises(ValueError):self.search(exclude_failed_turns='true')

from contextlib import contextmanager
@contextmanager
def mock_context(request):
    tools=native_tools.NativeTools(request)
    try:yield tools
    finally:tools.close()

if __name__=='__main__':unittest.main()
