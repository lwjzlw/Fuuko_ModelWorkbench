"""Bound public handoff citation readback; isolated synthetic stores only."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from handoff_store import HandoffStore, HandoffError
from native_tools import NativeTools
from store import Store


class HandoffEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='handoff-evidence-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project_path = self.root / 'project'
        self.project_path.mkdir()
        self.store = Store(self.root / 'data')
        self.project = self.store.add_project('Synthetic source review', self.project_path)
        self.chat = self.store.create_chat(self.project['id'], 'fixture', 'exact-model')
        self.handoffs = HandoffStore(self.store)
        self.turns = []
        for number in range(4):
            self.add_turn(number)
        self.record = self.capture_ready()
        self.handoffs.install(self.record['id'], 'synthetic-binding')
        self.sources = {source['kind']: source for source in json.loads(self.record['context_text'])['source_index']}
        # These methods only use the source-binding fields; no plugin, transport,
        # process, shared settings or model runtime is initialized in this test.
        self.tools = object.__new__(NativeTools)
        self.tools.store = self.store
        self.tools.chat_id = self.chat['id']
        self.tools.provider = 'fixture'
        self.tools.model = 'exact-model'

    def add_turn(self, number):
        user = self.store.add_message(self.chat['id'], 'user',
            f'Synthetic human instruction {number}: preserve original fixture evidence.', 'fixture', 'exact-model')
        assistant = self.store.add_message(self.chat['id'], 'assistant', '', 'fixture', 'exact-model', status='pending')
        if number == 0:
            self.store.save_process_segment(assistant['id'], 1, 1,
                'PROCESS_ONLY_MARKER: this original public process segment can be read in full.')
            self.store.save_turn_note(assistant['id'], user['id'],
                'TURN_NOTE_ONLY_MARKER: retain queued user constraints exactly as recorded.')
            self.store.save_tools(assistant['id'], [{'call_id': 'failed-call', 'name': 'run_command',
                'arguments': {'command': 'TOOL_ARGUMENT_ONLY_MARKER: preserve original synthetic files'},
                'status': 'error', 'result': {'ok': False, 'error': 'SYNTHETIC_FAILURE_ONLY_MARKER'}}])
            folder = self.store.data_dir / 'attachments'
            folder.mkdir(parents=True)
            path = folder / 'synthetic.txt'
            content = 'ATTACHMENT_ONLY_MARKER: retain the captured textual attachment.'
            path.write_text(content, encoding='utf-8')
            self.attachment = self.store.save_attachment({'id': 'a' * 32, 'project_id': self.project['id'],
                'name': path.name, 'mime': 'text/plain', 'kind': 'text', 'size': path.stat().st_size,
                'path': str(path), 'extracted_text': content, 'warning': ''})
            self.store.attach_message(user['id'], [self.attachment['id']])
        self.store.update_message(assistant['id'], status='complete',
            content=f'PUBLIC_RESULT_{number} ' + 'bounded synthetic original material ' * 200)
        self.turns.append((user, assistant))

    def capture_ready(self):
        record = self.handoffs.capture(self.chat['id'], 'fixture', 'exact-model', 'synthetic-binding')
        with self.store._connection() as db:
            _, _, sources = self.handoffs._snapshot(db, self.chat['id'], 'fixture', 'exact-model', record['cut_sequence'])
        by_kind = {}
        for source in sources:
            by_kind.setdefault(source['kind'], source)
        message = by_kind['message']
        items = [{'section': section, 'text': 'Synthetic bounded source evidence remains relevant.',
            'verification': 'reported', 'sources': [{'source_id': message['source_id'], 'quote': message['text'][:40]}]}
            for section in ('objective', 'unfinished', 'next_action')]
        for kind, source in by_kind.items():
            items.append({'section': 'artifacts', 'text': 'Read the cited ' + kind + ' original source.',
                'verification': 'reported', 'sources': [{'source_id': source['source_id'], 'quote': source['text'][:40]}]})
        ready = self.handoffs.ready(record['id'], {'schema_version': 1, 'items': items})
        self.assertEqual(ready['state'], 'ready', ready['validation'])
        return ready

    def test_every_source_kind_reads_and_finds_the_exact_captured_representation(self):
        self.assertEqual(set(self.sources), {'message', 'tool', 'process', 'turn_note', 'attachment'})
        needles = {'message': 'Synthetic human instruction', 'tool': 'TOOL_ARGUMENT_ONLY_MARKER',
            'process': 'PROCESS_ONLY_MARKER', 'turn_note': 'TURN_NOTE_ONLY_MARKER', 'attachment': 'ATTACHMENT_ONLY_MARKER'}
        for kind, source in self.sources.items():
            with self.subTest(kind=kind):
                read = self.tools.history_evidence(**source['read_arguments'])
                self.assertEqual(read['source_sha256'], source['sha256'])
                self.assertEqual(hashlib.sha256(read['content'].encode()).hexdigest(), source['sha256'])
                arguments = {key: value for key, value in source['read_arguments'].items() if key not in ('offset', 'limit')}
                found = self.tools.history_evidence_find(**arguments, query=needles[kind].lower())
                self.assertEqual(found['match_count'], 1)
                matched = found['matches'][0]
                reread = self.tools.history_evidence(**matched['read_arguments'])
                self.assertEqual(reread['content'], matched['content'])
                self.assertIn(needles[kind], reread['content'])

    def test_tool_failure_status_is_distinct_from_message_completion(self):
        source = self.sources['tool']
        for value in (source, self.tools.history_evidence(**source['read_arguments'])):
            self.assertEqual(value['status'], 'error')
            self.assertEqual(value['tool_status'], 'error')
            self.assertEqual(value['message_status'], 'complete')

    def test_pagination_preserves_one_hash_and_reassembles_source(self):
        arguments = self.sources['attachment']['read_arguments']
        full = self.tools.history_evidence(**arguments)
        content, offset = '', 0
        while offset is not None:
            page = self.tools.history_evidence(**{**arguments, 'offset': offset, 'limit': 17})
            content += page['content']
            self.assertEqual(page['source_sha256'], full['source_sha256'])
            offset = page['next_offset']
        self.assertEqual(content, full['content'])

    def test_cross_binding_wrong_message_and_uncaptured_source_are_rejected(self):
        arguments = self.sources['message']['read_arguments']
        other = self.store.create_chat(self.project['id'], 'fixture', 'exact-model')
        for field, invalid in [('chat_id', other['id']), ('provider', 'other'), ('model', 'other-model')]:
            with self.subTest(field=field):
                original = getattr(self.tools, field)
                setattr(self.tools, field, invalid)
                try:
                    with self.assertRaises(HandoffError):
                        self.tools.history_evidence(**arguments)
                finally:
                    setattr(self.tools, field, original)
        with self.assertRaises(HandoffError):
            self.tools.history_evidence(**{**arguments, 'message_id': self.turns[1][0]['id']})
        with self.assertRaises(HandoffError):
            self.tools.history_evidence(**{**arguments, 'message_id': self.turns[-1][0]['id'],
                'source_id': 'message:' + self.turns[-1][0]['id']})

    def test_partial_or_ambiguous_bindings_and_wrong_hash_are_rejected(self):
        arguments = self.sources['tool']['read_arguments']
        invalids = [dict(arguments, call_id='failed-call'), dict(arguments, handoff_id=''),
            dict(arguments, source_id=''), dict(arguments, expected_sha256='0' * 64)]
        for invalid in invalids:
            with self.subTest(arguments=invalid):
                with self.assertRaises(ValueError):
                    self.tools.history_evidence(**invalid)
                find_args = {key: value for key, value in invalid.items() if key not in ('offset', 'limit')}
                with self.assertRaises(ValueError):
                    self.tools.history_evidence_find(**find_args, query='MARKER')

    def test_changed_source_of_every_kind_rejects_stale_read_and_find(self):
        operations = {
            'message': ('UPDATE messages SET content=? WHERE id=?', ('changed original message', self.turns[0][0]['id'])),
            'tool': ('UPDATE message_tools SET payload=? WHERE message_id=?', (json.dumps([{'call_id': 'failed-call',
                'name': 'run_command', 'arguments': {}, 'status': 'error', 'result': 'changed original tool'}]), self.turns[0][1]['id'])),
            'process': ('UPDATE message_process SET text=? WHERE message_id=?', ('changed original process', self.turns[0][1]['id'])),
            'turn_note': ('UPDATE message_turn_notes SET note=? WHERE message_id=?', ('changed original note', self.turns[0][1]['id'])),
            'attachment': ('UPDATE attachments SET extracted_text=? WHERE id=?', ('changed original attachment', self.attachment['id']))}
        for kind, (sql, parameters) in operations.items():
            with self.subTest(kind=kind):
                with self.store._connection() as db:
                    db.execute(sql, parameters)
                args = self.sources[kind]['read_arguments']
                with self.assertRaises(HandoffError) as error:
                    self.tools.history_evidence(**args)
                self.assertEqual(error.exception.code, 'handoff_stale')
                find_args = {key: value for key, value in args.items() if key not in ('offset', 'limit')}
                with self.assertRaises(HandoffError):
                    self.tools.history_evidence_find(**find_args, query='MARKER')

    def test_deleted_source_is_not_replaced_by_summary_text(self):
        with self.store._connection() as db:
            db.execute('DELETE FROM message_process WHERE message_id=?', (self.turns[0][1]['id'],))
        with self.assertRaises(HandoffError) as error:
            self.tools.history_evidence(**self.sources['process']['read_arguments'])
        self.assertEqual(error.exception.code, 'handoff_stale')

    def test_superseded_package_and_new_tail_keep_original_readable(self):
        before = self.tools.history_evidence(**self.sources['process']['read_arguments'])
        for number in (4, 5):
            self.add_turn(number)
        newer = self.capture_ready()
        self.handoffs.install(newer['id'], 'synthetic-binding')
        self.assertEqual(self.handoffs.get(self.record['id'])['state'], 'superseded')
        self.assertEqual(self.tools.history_evidence(**self.sources['process']['read_arguments']), before)
        self.add_turn(6)
        self.assertEqual(self.tools.history_evidence(**self.sources['process']['read_arguments']), before)

    def test_old_installed_projection_refreshes_without_mutating_saved_record(self):
        with self.store._connection() as db:
            row = db.execute('SELECT snapshot_json FROM handoffs WHERE id=?', (self.record['id'],)).fetchone()
            snapshot = json.loads(row['snapshot_json'])
            for source in snapshot['sources']:
                if source['kind'] == 'tool':
                    source['status'] = 'complete'
                    source.pop('tool_status', None)
                    source.pop('message_status', None)
            db.execute('UPDATE handoffs SET snapshot_json=?,context_text=? WHERE id=?',
                (json.dumps(snapshot), 'LEGACY_PROJECTION', self.record['id']))
        before = self.handoffs.get(self.record['id'])
        active = self.handoffs.active(self.chat['id'], 'fixture', 'exact-model', 'synthetic-binding')
        projected = json.loads(active['context_text'])
        tool = next(source for source in projected['source_index'] if source['kind'] == 'tool')
        self.assertEqual(tool['tool_status'], 'error')
        self.assertEqual(self.tools.history_evidence(**tool['read_arguments'])['tool_status'], 'error')
        self.assertEqual(self.handoffs.get(self.record['id']), before)

    def test_private_native_state_never_enters_public_readback(self):
        with self.store._connection() as db:
            db.execute('INSERT INTO message_native VALUES(?,?,?,?,?,?,?)',
                (self.turns[0][1]['id'], 'fixture', 'exact-model', 'chat_completions',
                 'https://synthetic.invalid', 'PRIVATE_NATIVE_CANARY', '2026-01-01'))
        for source in self.sources.values():
            self.assertNotIn('PRIVATE_NATIVE_CANARY', json.dumps(self.tools.history_evidence(**source['read_arguments'])))


if __name__ == '__main__':
    unittest.main()
