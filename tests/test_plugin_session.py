"""Session pack: logical attribution + retitle, and temp-file collection into work/ (move only, never delete)."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import native_tools
import worker
from store import Store


class SessionPackTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='session-pack-', dir=ROOT / 'tests')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project_dir = self.root / 'project'
        (self.project_dir / 'status').mkdir(parents=True)
        (self.project_dir / 'status' / 'work_items.json').write_text(json.dumps({
            'schema_version': 1, 'work_items': [{'id': 'MW-WI-008', 'title': '长上下文接续'},
                                                {'id': 'MW-WI-015', 'title': '旧批次', 'retired': True},
                                                {'id': 'MW-WI-102', 'title': '项目记录与工作项导航'}]},
            ensure_ascii=False), encoding='utf-8')
        self.store = Store(self.root / 'data')
        self.project = self.store.add_project('Synthetic', str(self.project_dir))
        self.chat = self.store.create_chat(self.project['id'], 'fixture', 'model', '新对话')

    def tools(self, mode='full', chat=True):
        request = {'provider': 'fixture', 'model': 'model', 'workspace': str(self.project_dir),
                   'data_dir': str(self.root / 'data'), 'project_id': self.project['id'],
                   'run_id': 'synthetic-session', 'mode': mode, 'max_steps': 4,
                   'messages': [{'role': 'user', 'content': '整理'}]}
        if chat:
            user = self.store.add_message(self.chat['id'], 'user', '整理')
            message = self.store.add_message(self.chat['id'], 'assistant', '', provider='fixture', model='model',
                                             status='pending')
            request.update(chat_id=self.chat['id'], source_message_id=user['id'], assistant_message_id=message['id'])
        tools = native_tools.NativeTools(worker.checked_request(request))
        self.addCleanup(tools.close)
        return tools

    def pack(self, tools, name, arguments):
        return tools.call('toolbox_call', {'tool': name, 'arguments': arguments})

    @staticmethod
    def unwrap(result):
        return result.get('result', result) if isinstance(result, dict) else result

    def test_pack_only_for_full_bound_chats(self):
        self.assertIn('temp_collect', self.tools().plugins.bindings)
        self.assertNotIn('temp_collect', self.tools(chat=False).plugins.bindings)
        self.assertNotIn('session_organize', self.tools(mode='read').plugins.bindings)
        names = [item['name'] for item in self.tools().schemas]
        self.assertNotIn('session_organize', names)  # behind the toolbox, resident schema unchanged

    def test_organize_lists_candidates_then_sets_title_and_attribution(self):
        tools = self.tools()
        listing = self.unwrap(self.pack(tools, 'session_organize', {}))
        self.assertEqual([row['id'] for row in listing['work_items']], ['MW-WI-008', 'MW-WI-102'])
        self.assertIsNone(listing['attribution'])
        done = self.unwrap(self.pack(tools, 'session_organize',
                                     {'title': '接续窗口调整', 'work_item': 'MW-WI-008', 'note': '接续'}))
        self.assertEqual(done['title'], '接续窗口调整')
        self.assertTrue(done['known_work_item'])
        chat = self.store.get_chat(self.chat['id'])
        self.assertEqual(chat['title'], '接续窗口调整')
        self.assertEqual((chat['attribution']['work_item'], chat['attribution']['note']), ('MW-WI-008', '接续'))
        custom = self.unwrap(self.pack(tools, 'session_organize', {'work_item': '小项目:gal翻译'}))
        self.assertFalse(custom['known_work_item'])
        self.assertEqual(custom['attribution']['note'], '接续')
        cleared = self.unwrap(self.pack(tools, 'session_organize', {'work_item': ''}))
        self.assertIsNone(cleared['attribution'])
        self.assertIsNone(self.store.get_chat(self.chat['id'])['attribution'])

    def test_new_tools_discovered_and_reject_unknown_arguments(self):
        tools = self.tools()
        names = {'session_inventory', 'session_handoff_status', 'session_classification_preview', 'session_classification_apply', 'session_closeout'}
        self.assertTrue(names <= set(tools.plugins.bindings))
        for name in names:
            with self.assertRaises(native_tools.ToolError):
                self.pack(tools, name, {'confirmed': True})
        listing = self.unwrap(self.pack(tools, 'session_inventory', {'include_first_human': True}))
        self.assertEqual(listing['chats'][0]['id'], self.chat['id'])
        self.assertEqual(listing['chats'][0]['first_human']['excerpt'], '整理')
        status = self.unwrap(self.pack(tools, 'session_handoff_status', {}))
        self.assertIsNone(status['handoffs']['count'])
        organized = self.unwrap(self.pack(tools, 'session_organize',
            {'formal_action': 'create', 'fields': {'title': '正式事项'}}))
        self.assertEqual(organized['formal_item']['state'], 'triage')
        self.assertIsNone(organized['attribution'])
        # Directory registration must work before the parallel closeout module arrives.
        spec = tools.plugins.bindings['session_closeout']
        self.assertIsNotNone(spec)

    def test_classification_apply_routes_through_real_pack_and_receipt_ledger(self):
        tools = self.tools()
        inventory = self.unwrap(self.pack(tools, 'session_inventory', {'include_first_human':True}))
        first = inventory['chats'][0]['first_human']
        preview = self.unwrap(self.pack(tools,'session_classification_preview',{'mappings':[{
            'chat_id':self.chat['id'],'new_triage':{'title':'explicit goal'},
            'reason':'explicit user goal','source_id':first['source_id']}]}))
        tools.record_tool_receipt('ask_user',{'question':'完整预览 '+preview['preview_hash']},
            {'ok':True,'result':{'from':'user','answer':preview['confirmation_phrase']}},'confirmation-native')
        result = self.unwrap(self.pack(tools,'session_classification_apply',{
            'preview_hash':preview['preview_hash'],'confirmation_message_id':tools.assistant_message_id,
            'confirmation_call_id':'confirmation-native'}))
        self.assertTrue(result['applied'])
        self.assertEqual(result['results'][0]['chat_id'],self.chat['id'])
        self.assertEqual(self.store.organization.for_chat(self.chat['id'])['item']['title'],'explicit goal')

    def test_collect_previews_then_moves_and_never_deletes(self):
        tools = self.tools()
        created = self.unwrap(tools.call('write_file', {'path': 'check_tmp.py', 'content': 'print(1)\n'}))
        self.assertIsNone(created['previous_sha256'])
        self.assertEqual([Path(p).name for p in tools.created_files], ['check_tmp.py'])
        tools.call('write_file', {'path': 'check_tmp.py', 'content': 'print(1)\n'})  # overwrite: not re-added
        self.assertEqual(len(tools.created_files), 1)
        (self.project_dir / 'run.log').write_text('log', encoding='utf-8')
        (self.project_dir / 'work').mkdir()
        (self.project_dir / 'work' / 'already.txt').write_text('x', encoding='utf-8')
        args = {'task': 'session tools', 'paths': ['check_tmp.py', 'run.log', 'work/already.txt', 'missing.txt',
                                                   str(self.root / 'outside.txt')]}
        preview = self.unwrap(self.pack(tools, 'temp_collect', args))
        self.assertFalse(preview['apply'])
        self.assertEqual(preview['counts'], {'move': 2, 'in_place': 1, 'skipped': 2})
        self.assertTrue(any(Path(row['path']).name == 'check_tmp.py' for row in preview['created_this_run']))
        self.assertTrue((self.project_dir / 'check_tmp.py').exists())  # preview moves nothing
        batch = Path(preview['batch_dir'])
        self.assertTrue(batch.name.endswith('-session-tools'))

        done = self.unwrap(self.pack(tools, 'temp_collect', dict(args, apply=True, reason='收尾')))
        self.assertEqual(done['counts']['moved'], 2)
        self.assertFalse((self.project_dir / 'check_tmp.py').exists())
        self.assertEqual((batch / 'check_tmp.py').read_text(encoding='utf-8'), 'print(1)\n')
        self.assertEqual((batch / 'run.log').read_text(encoding='utf-8'), 'log')
        self.assertTrue((self.project_dir / 'work' / 'already.txt').exists())
        manifest = (batch / 'MANIFEST.md').read_text(encoding='utf-8')
        self.assertIn('check_tmp.py', manifest)
        self.assertIn('原在 work，未移动', manifest)
        self.assertIn('收尾', manifest)
        index = (self.project_dir / 'work' / 'TEMP_INDEX.md').read_text(encoding='utf-8')
        self.assertIn(batch.relative_to(self.project_dir).as_posix(), index)
        self.assertIn('| 2/1 |', index)

        # Same name again goes beside, never overwrites; index gains a line.
        (self.project_dir / 'run.log').write_text('second', encoding='utf-8')
        again = self.unwrap(self.pack(tools, 'temp_collect', {'task': 'session tools', 'paths': ['run.log'], 'apply': True}))
        self.assertEqual(Path(again['items'][0]['target']).name, 'run-1.log')
        self.assertEqual((batch / 'run.log').read_text(encoding='utf-8'), 'log')
        self.assertEqual(index.count('\n') + 1,
                         (self.project_dir / 'work' / 'TEMP_INDEX.md').read_text(encoding='utf-8').count('\n'))

    def test_collect_rejects_empty_task(self):
        tools = self.tools()
        with self.assertRaises(native_tools.ToolError):
            self.pack(tools, 'temp_collect', {'task': '  ', 'paths': []})


if __name__ == '__main__':
    unittest.main()
