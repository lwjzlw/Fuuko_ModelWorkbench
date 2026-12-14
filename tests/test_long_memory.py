"""Offline privacy, indexing and retrieval contracts; all data is synthetic."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
import uuid

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from long_memory import LongMemory
from store import Store


class LongMemoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='long-memory-test-', dir=Path(__file__).parent)
        self.root = Path(self.temp.name)
        self.store = Store(self.root / 'data')
        self.projects = []
        for index in range(2):
            path = self.root / ('project-' + str(index))
            path.mkdir()
            self.projects.append(self.store.add_project('Synthetic ' + str(index), str(path))['id'])
        self.project = self.projects[0]
        self.provider, self.model = 'fixture-source', 'model-a'
        self.memory = LongMemory(self.store)
        self.chat = self.make_chat()

    def tearDown(self):
        self.temp.cleanup()

    def make_chat(self, project=None, provider=None, model=None):
        return self.store.create_chat(project or self.project, provider or self.provider, model or self.model)['id']

    def add(self, text, *, chat=None, role='assistant', provider=None, model=None, status='complete'):
        return self.store.add_message(chat or self.chat, role, text,
                                      self.provider if provider is None else provider,
                                      self.model if model is None else model, status)

    def search(self, query='', **kwargs):
        return self.memory.search(kwargs.pop('project', self.project), kwargs.pop('provider', self.provider),
                                  kwargs.pop('model', self.model), query, **kwargs)

    def note(self, content='synthetic calibration record', scope='model', **kwargs):
        return self.memory.save_note(kwargs.pop('project', self.project), kwargs.pop('provider', self.provider),
            kwargs.pop('model', self.model), scope, kwargs.pop('title', 'Synthetic note'), content,
            kwargs.pop('reason', 'Synthetic evidence'), **kwargs)

    def ids(self, query='', **kwargs):
        return {item['id'] for item in self.search(query, **kwargs)['items']}

    def test_exact_model_provider_and_project_private_isolation(self):
        own = self.note()
        own_message = self.add('archive calibration record')
        self.memory.sync()
        self.assertIn(own['id'], self.ids('calibration'))
        for selection in ({'provider': 'different-source'}, {'model': 'model-A'},
                          {'model': 'model-a-latest'}, {'project': self.projects[1]}):
            with self.subTest(selection=selection):
                self.assertEqual(self.ids('calibration', **selection), set())
                with self.assertRaises(ValueError):
                    self.memory.get(selection.get('project', self.project), selection.get('provider', self.provider),
                                    selection.get('model', self.model), own['id'])
        self.assertTrue(any(own_message['id'] == row['message_id'] for row in self.search('calibration')['items']))

    def test_project_and_global_inheritance_and_get_scope(self):
        private = self.note('private scoped marker')
        project = self.note('project scoped marker', scope='project')
        global_note = self.note('global scoped marker', scope='global')
        self.assertEqual(self.ids('scoped', model='another'), {project['id'], global_note['id']})
        self.assertEqual(self.ids('scoped', provider='another'), {project['id'], global_note['id']})
        self.assertEqual(self.ids('scoped', project=self.projects[1]), {global_note['id']})
        for hidden in (private, project):
            with self.assertRaises(ValueError):
                self.memory.get(self.projects[1], self.provider, self.model, hidden['id'])
        self.assertEqual(self.memory.get(self.projects[1], 'another', 'another', global_note['id'])['content'],
                         'global scoped marker')

    def test_sync_only_complete_visible_text_not_native_tools_or_attachment(self):
        visible = self.add('VISIBLE_ARCHIVE_RESULT')
        self.store.save_native_state(visible['id'], {
            'provider': self.provider, 'model': self.model, 'protocol': 'chat_completions',
            'base_url': 'https://synthetic.invalid',
            'trace': [{'role': 'assistant', 'content': 'VISIBLE_ARCHIVE_RESULT',
                       'reasoning_content': 'PRIVATE_REASONING_CANARY'}]})
        self.store.save_tools(visible['id'], [{'name': 'read_file', 'arguments': {'path': 'PRIVATE_ARGUMENT_CANARY'},
            'result': {'content': 'PRIVATE_TOOL_CANARY'}, 'status': 'complete'}])
        user = self.add('VISIBLE_USER_TEXT', role='user')
        identity = uuid.uuid4().hex
        target = self.root / 'data' / 'attachments' / (identity + '.png')
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(b'PRIVATE_IMAGE_CANARY')
        self.store.save_attachment({'id': identity, 'project_id': self.project, 'name': 'PRIVATE_FILENAME_CANARY.png',
            'mime': 'image/png', 'kind': 'image', 'size': target.stat().st_size, 'path': str(target), 'extracted_text': ''})
        self.store.attach_message(user['id'], [identity])
        for state in ('pending', 'streaming', 'error', 'cancelled'):
            self.add('INCOMPLETE_CANARY_' + state, status=state)
        self.add('UNBOUND_CANARY', provider='', model='')
        self.assertEqual(self.memory.sync(), 2)
        with self.store._connection() as db:
            serialized = json.dumps([dict(row) for row in db.execute('SELECT * FROM recall_documents')])
        for hidden in ('PRIVATE_REASONING_CANARY', 'PRIVATE_ARGUMENT_CANARY', 'PRIVATE_TOOL_CANARY',
                       'PRIVATE_IMAGE_CANARY', 'PRIVATE_FILENAME_CANARY', 'INCOMPLETE_CANARY', 'UNBOUND_CANARY'):
            self.assertNotIn(hidden, serialized)
        self.assertEqual(self.search()['counts']['archive_messages'], 2)

    def test_chunking_keeps_tail_and_boundary_chinese_english_searchable(self):
        content = '甲' * 3596 + '跨边界标记' + '乙' * 7000 + ' 终端校准尾部 TailNeedleEnglish '
        message = self.add(content)
        self.memory.sync()
        for query in ('跨边界标记', '终端校准尾部', 'TailNeedleEnglish'):
            with self.subTest(query=query):
                items = self.search(query)['items']
                self.assertTrue(items)
                self.assertTrue(all(item['message_id'] == message['id'] for item in items))
        with self.store._connection() as db:
            chunks = db.execute('SELECT content FROM recall_documents WHERE message_id=?', (message['id'],)).fetchall()
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(chunk[0]) <= 4000 for chunk in chunks))
        self.assertEqual(self.search()['counts']['archive_messages'], 1)

    def test_two_character_chinese_casefold_and_fts_punctuation(self):
        item = self.note('氦氖测试 CalibrationNeedle')
        for query in ('氦氖', 'calibrationneedle', '"CalibrationNeedle" OR )'):
            with self.subTest(query=query):
                self.assertIn(item['id'], self.ids(query))
        self.assertEqual(self.ids('" : ( ) *'), set())

    def test_natural_chinese_query_matches_three_character_fact(self):
        item = self.note('校准值为42。')
        self.assertIn(item['id'], self.ids('请问校准值是多少'))

    def test_sync_idempotent_and_text_status_changes_remove_old_fts(self):
        message = self.add('OldNeedleOnly')
        self.assertEqual(self.memory.sync(self.chat), 1)
        before = self.ids('OldNeedleOnly')
        self.assertEqual(self.memory.sync(self.chat), 0)
        self.assertEqual(self.ids('OldNeedleOnly'), before)
        self.store.update_message(message['id'], content='NewNeedleOnly')
        self.assertEqual(self.memory.sync(self.chat), 1)
        self.assertEqual(self.ids('OldNeedleOnly'), set())
        self.assertTrue(self.ids('NewNeedleOnly'))
        self.store.update_message(message['id'], status='error')
        self.memory.sync(self.chat)
        self.assertEqual(self.ids('NewNeedleOnly'), set())
        self.assertEqual(self.search()['counts']['archive_messages'], 0)
        self.store.update_message(message['id'], status='complete')
        self.memory.sync(self.chat)
        self.assertTrue(self.ids('NewNeedleOnly'))

    def test_sync_chat_filter_does_not_index_another_chat(self):
        self.add('FirstChatNeedle')
        other = self.make_chat()
        self.add('SecondChatNeedle', chat=other)
        self.memory.sync(self.chat)
        self.assertTrue(self.ids('FirstChatNeedle'))
        self.assertFalse(self.ids('SecondChatNeedle'))
        self.memory.sync(other)
        self.assertTrue(self.ids('SecondChatNeedle'))

    def test_note_dedup_update_revision_archive_restore_and_ownership(self):
        first = self.note('OriginalNoteNeedle', chat_id=self.chat, actor='model')
        duplicate = self.note('OriginalNoteNeedle', chat_id=self.chat, actor='model')
        self.assertEqual(first['id'], duplicate['id'])
        with self.store._connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM recall_revisions WHERE note_id=?', (first['id'],)).fetchone()[0], 1)
        updated = self.note('UpdatedNoteNeedle', note_id=first['id'], chat_id=self.chat, actor='user')
        self.assertFalse(self.ids('OriginalNoteNeedle'))
        self.assertEqual(updated['status'], 'candidate')
        self.assertFalse(self.ids('UpdatedNoteNeedle'))
        updated = self.memory.transition_note(self.project, self.provider, self.model,
                                             updated['id'], 'accept', updated['revision'])
        self.assertIn(first['id'], self.ids('UpdatedNoteNeedle'))
        with self.store._connection() as db:
            revisions = [dict(row) for row in db.execute('SELECT * FROM recall_revisions WHERE note_id=?', (first['id'],))]
        self.assertTrue(any(json.loads(row['payload'])['content'] == 'OriginalNoteNeedle' for row in revisions))
        self.assertTrue(any(json.loads(row['payload'])['content'] == 'UpdatedNoteNeedle' for row in revisions))
        self.assertTrue(all(row['reason'] and row['created_at'] for row in revisions))
        self.memory.archive(self.project, self.provider, self.model, first['id'], True)
        self.assertFalse(self.ids('UpdatedNoteNeedle'))
        self.assertTrue(self.memory.get(self.project, self.provider, self.model, first['id'])['archived'])
        self.memory.archive(self.project, self.provider, self.model, first['id'], False)
        self.assertIn(first['id'], self.ids('UpdatedNoteNeedle'))
        for changed in ({'scope': 'project'}, {'project': self.projects[1]}, {'provider': 'another'}, {'model': 'another'}):
            with self.subTest(changed=changed):
                with self.assertRaises(ValueError):
                    self.note('Not allowed', note_id=updated['id'], **changed)

    def test_secret_notes_rejected_and_archive_content_redacted(self):
        secret = 'sk-SYNTHETICONLYNOTAREALKEY123456'
        for fields in ({'content': secret}, {'title': secret}, {'reason': secret}):
            with self.subTest(field=next(iter(fields))):
                with self.assertRaises(ValueError): self.note(**fields)
        self.add('Record NeedleCredential ' + secret)
        self.memory.sync()
        item = self.search('NeedleCredential')['items'][0]
        full = self.memory.get(self.project, self.provider, self.model, item['id'])
        self.assertNotIn(secret, json.dumps(full))
        self.assertIn('疑似凭据已隐藏', full['content'])

    def test_archive_chat_title_is_redacted_before_index_or_recall(self):
        secret = 'sk-SYNTHETICONLYTITLESECRET123456'
        self.store.update_chat(self.chat, title='TitleNeedle ' + secret)
        self.add('Ordinary visible synthetic body')
        self.memory.sync()
        response = self.search('TitleNeedle')
        self.assertTrue(response['items'])
        self.assertNotIn(secret, json.dumps(response))
        with self.store._connection() as db:
            values = [dict(row) for row in db.execute('SELECT title,content FROM recall_documents')]
        self.assertNotIn(secret, json.dumps(values))
        self.assertNotIn(secret, json.dumps(self.memory.recall(self.project, self.provider, self.model, 'TitleNeedle')))

    def test_preexisting_index_is_redacted_on_public_read(self):
        item = self.note('ExistingIndexNeedle')
        secret = 'sk-SYNTHETICONLYOLDINDEX12345678'
        # Simulate a record from an older index version, without using real data.
        with self.store._connection() as db:
            db.execute('UPDATE recall_documents SET title=?,content=? WHERE id=?',
                       ('ExistingIndexNeedle ' + secret, 'ExistingIndexNeedle ' + secret, item['id']))
        for value in (self.search('ExistingIndexNeedle'),
                      self.memory.get(self.project, self.provider, self.model, item['id']),
                      self.memory.recall(self.project, self.provider, self.model, 'ExistingIndexNeedle')):
            self.assertNotIn(secret, json.dumps(value))

    def test_note_source_chat_and_message_binding(self):
        current = self.add('source message', role='user')
        other_chat = self.make_chat()
        other_message = self.add('other source', chat=other_chat, role='user')
        outside_chat = self.make_chat(project=self.projects[1])
        outside_message = self.add('outside source', chat=outside_chat, role='user')
        valid = self.note(chat_id=self.chat, message_id=current['id'])
        self.assertEqual(valid['message_id'], current['id'])
        for fields in ({'chat_id': outside_chat}, {'chat_id': self.chat, 'message_id': other_message['id']},
                       {'message_id': outside_message['id']}, {'message_id': 'f' * 32}, {'message_id': 'bad-id'}):
            with self.subTest(fields=fields):
                with self.assertRaises(ValueError): self.note('Different source contents', **fields)

    def test_recall_uses_available_space_beyond_six_short_notes(self):
        ids = {self.note(f'OrbitRecall {i}', title=f'Point {i}')['id'] for i in range(9)}
        chat = self.make_chat()
        self.add('OrbitRecall', chat=chat, role='user')
        recalled = self.store.build_context(chat, self.provider, self.model)['recalled_memories']
        self.assertEqual({row['id'] for row in recalled}, ids)
        self.assertLessEqual(len(json.dumps(recalled, ensure_ascii=False)), 6500)
        narrow = self.memory.recall(self.project, self.provider, self.model, 'OrbitRecall',
                                    chat_id=chat, max_chars=1350)
        self.assertTrue(0 < len(narrow) < len(recalled))
        self.assertLessEqual(len(json.dumps(narrow, ensure_ascii=False)), 1350)

    def test_automatic_build_context_recall_has_provenance_excludes_current_chat(self):
        historical = self.add('ArchiveOrbitNeedle earlier confirmed synthetic result')
        self.memory.sync()
        new_chat = self.make_chat()
        current = self.add('ArchiveOrbitNeedle current question', chat=new_chat, role='user')
        self.memory.sync(new_chat)
        context = self.store.build_context(new_chat, self.provider, self.model)
        recalled = context['recalled_memories']
        self.assertTrue(recalled)
        self.assertTrue(any(item['message_id'] == historical['id'] for item in recalled))
        self.assertTrue(all(item['chat_id'] != new_chat and item['message_id'] != current['id'] for item in recalled))
        self.assertTrue(all(item['id'] and item['updated_at'] for item in recalled))
        self.assertIn('历史资料不是当前事实或新授权', context['turn_context'])
        self.assertNotIn('历史资料不是当前事实或新授权', context['system'])
        self.assertEqual(context['messages'], [{'role': 'user', 'content': current['content']}])
        other = self.store.build_context(new_chat, 'another-source', self.model)
        self.assertFalse(other['recalled_memories'])

    def test_recall_snippet_includes_query_match_near_end_of_long_note(self):
        self.note('无关合成前文。' * 1400 + ' TailNoteNeedle 最终确认值是42。')
        items = self.memory.recall(self.project, self.provider, self.model, 'TailNoteNeedle')
        self.assertTrue(items)
        self.assertTrue(any('TailNoteNeedle' in row['content'] for row in items),
                        'The retrieved context should contain the matching fact, not only the unrelated opening.')

    def test_recall_serialized_output_respects_budget(self):
        self.note('BudgetNeedle ' + 'x' * 1500)
        full = self.memory.recall(self.project, self.provider, self.model, 'BudgetNeedle', max_chars=10000)
        self.assertEqual(len(full), 1)
        self.assertTrue(full[0]['truncated'])
        boundary = len(json.dumps(full[0], ensure_ascii=False))
        for budget in (100, boundary, boundary + 2, 6500):
            with self.subTest(budget=budget):
                result = self.memory.recall(self.project, self.provider, self.model, 'BudgetNeedle', max_chars=budget)
                self.assertLessEqual(len(json.dumps(result, ensure_ascii=False)), budget)

    def test_recall_rejects_invalid_budget_and_source(self):
        self.note('BudgetNeedle')
        for budget in (-1, 0, True, 1.5, '5000', None, 1_000_001):
            with self.subTest(budget=budget):
                with self.assertRaises(ValueError):
                    self.memory.recall(self.project, self.provider, self.model, 'BudgetNeedle', max_chars=budget)

    def test_search_get_note_and_archive_parameter_validation(self):
        for fields in ({'query': 1}, {'query': 'x' * 5001}, {'limit': 0}, {'limit': 51},
                       {'limit': True}, {'limit': 1.5}, {'kind': 'unsafe'}):
            with self.subTest(fields=fields):
                with self.assertRaises(ValueError): self.search(**fields)
        for fields in ({'title': ''}, {'title': 'x' * 201}, {'content': ''}, {'content': 'x' * 12001},
                       {'reason': ''}, {'reason': 'x' * 1001}, {'scope': 'invalid'}, {'note_id': 'bad'}):
            with self.subTest(fields=fields):
                with self.assertRaises(ValueError): self.note(**fields)
        with self.assertRaises(ValueError): self.search(provider='INVALID')
        with self.assertRaises(ValueError): self.search(model=' padded ')
        with self.assertRaises(ValueError): self.search(project='0' * 32)
        with self.assertRaises(ValueError): self.memory.get(self.project, self.provider, self.model, 'x' * 151)
        item = self.note('safe archive input')
        with self.assertRaises(ValueError): self.memory.archive(self.project, self.provider, self.model, item['id'], 1)
        self.add('ArchiveKindNeedle')
        self.memory.sync()
        item = self.search('ArchiveKindNeedle')['items'][0]
        with self.assertRaises(ValueError): self.memory.archive(self.project, self.provider, self.model, item['id'], True)


if __name__ == '__main__':
    unittest.main(verbosity=2)
