"""Model-facing note search, durable evidence and scope checks with synthetic chats."""
import hashlib
import json
from pathlib import Path
import secrets
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import local_settings
import memory_settings
from native_tools import NativeTools, ToolError
from semantic_memory import SemanticMemory
from store import Store


class MemorySearchCursorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.data = root/'data'
        settings = root/'settings.json'
        settings.write_text(json.dumps({'tool_services_dir':str(root/'services')}),encoding='utf-8')
        setting_patch = patch.object(local_settings,'SETTINGS_FILE',settings)
        setting_patch.start()
        self.addCleanup(setting_patch.stop)
        self.store = Store(self.data)
        memory_settings.update(self.data,{'auto_enabled':False,'semantic_enabled':False})
        self.projects = []
        for name in ('first','second'):
            folder = root/name
            folder.mkdir()
            self.projects.append(self.store.add_project(name,folder))
        self.token = 'Canary'+secrets.token_hex(10)
        self.content = 'chunk '*1810+self.token+' rotor setpoint 67423'

    def chat_tools(self, project, model='model-a', provider='fixture'):
        chat = self.store.create_chat(project['id'],provider,model)['id']
        user = self.store.add_message(chat,'user','Synthetic runbook acceptance',provider,model,'complete')
        tools = NativeTools({'mode':'full','workspace':project['path'],'data_dir':str(self.data),
            'project_id':project['id'],'provider':provider,'model':model,'run_id':secrets.token_hex(8),
            'chat_id':chat,'source_message_id':user['id']})
        self.addCleanup(tools.close)
        return tools

    def test_search_and_recall_open_matched_note_in_new_chat_and_reject_stale_bytes(self):
        first = self.chat_tools(self.projects[0])
        note = first.call('memory_note_write',dict(title='Synthetic note',content=self.content,
                                                    reason='Fixture input',scope='model'))
        # The model's note takes effect without a user click (same checks as 「采用」).
        self.assertEqual(note['status'],'active')
        fresh = self.chat_tools(self.projects[0])
        self.assertNotEqual(fresh.chat_id,first.chat_id)
        query = {'query':self.token,'kind':'note'}
        memory = fresh.long_memory
        context = fresh.project_id, fresh.provider, fresh.model
        hit, = fresh.call('memory_search',query)['items']
        self.assertNotIn('content',hit)
        self.assertEqual(hit['source_refs'][0]['chat_id'],first.chat_id)
        self.assertEqual(hit['source_refs'][0]['message_id'],first.source_message_id)
        self.assertEqual(hit['source_refs'][0]['sha256'],hashlib.sha256(b'Synthetic runbook acceptance').hexdigest())
        self.assertTrue(hit['source_valid'])
        old_first_page = fresh.call('memory_get',{'id':note['id'],'offset':0,'limit':8000})
        self.assertNotIn(self.token,old_first_page['content'])
        self.assertIn(self.token,hit['excerpt'])
        page = fresh.call('memory_get',hit['read_arguments'])
        self.assertTrue(page['content'].startswith(hit['excerpt']))
        self.assertIn(self.token,page['content'])
        self.assertEqual(page['offset'],hit['excerpt_offset'])
        self.assertEqual(page['sha256'],hashlib.sha256(self.content.encode()).hexdigest())
        recalled, = memory.recall(*context,self.token,chat_id=fresh.chat_id)
        auto_page = fresh.call('memory_get',recalled['read_arguments'])
        self.assertIn(self.token,auto_page['content'])
        for other in (self.chat_tools(self.projects[1]),self.chat_tools(self.projects[0],'model-A'),
                      self.chat_tools(self.projects[0],provider='another')):
            self.assertNotEqual(other.chat_id,first.chat_id)
            self.assertEqual(other.call('memory_search',query)['items'],[])
            with self.assertRaisesRegex(ToolError,'当前范围'):
                other.call('memory_get',hit['read_arguments'])
        memory.save_note(*context,'model','Synthetic note',self.content+' Revised','Synthetic edit',
                         note_id=note['id'],expected_revision=hit['revision'])
        for args in (hit['read_arguments'],recalled['read_arguments']):
            with self.assertRaisesRegex(ToolError,'内容已变化'):
                fresh.call('memory_get',args)
        revised, = fresh.call('memory_search',query)['items']
        self.assertIn('Revised',fresh.call('memory_get',revised['read_arguments'])['content'])
        self.receipt = {'same_project_new_chat':first.chat_id!=fresh.chat_id,'adopted_without_click':True,
            'source_message_and_hash_verified':True,'accepted_note_chars':len(self.content),
            'match_position':self.content.index(self.token),'old_first_page_chars':len(old_first_page['content']),
            'marker_in_old_first_page':False,'new_search_read_offset':page['offset'],
            'new_search_read_chars':len(page['content']),'new_read_contains_marker':True,
            'cross_project_denied':True,'different_exact_model_denied':True,'different_provider_denied':True,
            'edited_note_rejects_search_and_auto_recall_cursor':True,'fresh_retry_reads_edited_note':True}

    def test_semantic_near_end_opens_matching_page_without_literal_query(self):
        tools = self.chat_tools(self.projects[0])
        context = tools.project_id,tools.provider,tools.model
        note = tools.long_memory.save_note(*context,'model','Synthetic',self.content,'Synthetic test')
        memory_settings.update(self.data,{'semantic_enabled':True})
        vector_hit = {'available':True,'items':[{'id':note['id'],'offset':self.content.index(self.token),'score':.99}]}
        with patch.object(SemanticMemory,'search',return_value=vector_hit):
            result = tools.call('memory_search',{'query':'totally unrelated synonym','kind':'note'})
        self.assertEqual(result['retrieval'],'hybrid')
        hit, = result['items']
        self.assertIn(self.token,hit['excerpt'])
        self.assertTrue(tools.call('memory_get',hit['read_arguments'])['content'].startswith(hit['excerpt']))


if __name__=='__main__':
    unittest.main()
