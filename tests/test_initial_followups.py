"""Queued handoff-time corrections reach the first request without new authority."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import memory_settings
import providers
import transport
import worker
from native_tools import NativeTools
from store import Store, validate_native_state
from turn_notes import TURN_NOTE_CLOSE
from test_handoff_worker import reply


class InitialFollowupsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-initial-followups-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project_dir = self.root / 'project'
        self.project_dir.mkdir()
        self.store = Store(self.root / 'data')
        memory_settings.update(self.store.data_dir, {'auto_enabled': False, 'semantic_enabled': False})
        providers.configure(self.store.data_dir)
        self.protocol = 'chat_completions'
        self.configure()
        project = self.store.add_project('Synthetic startup notes', self.project_dir)
        self.chat = self.store.create_chat(project['id'], 'fixture', 'exact-fixture')
        self.original = 'Write the requested project file, then verify it.'
        self.user = self.store.add_message(self.chat['id'], 'user', self.original, 'fixture', 'exact-fixture')
        self.assistant = self.store.add_message(self.chat['id'], 'assistant', '', 'fixture', 'exact-fixture', status='pending')
        self.request = worker.checked_request({'provider': 'fixture', 'model': 'exact-fixture',
            'workspace': str(self.project_dir), 'data_dir': str(self.store.data_dir),
            'run_id': uuid.uuid4().hex, 'project_id': project['id'], 'chat_id': self.chat['id'],
            'source_message_id': self.user['id'], 'assistant_message_id': self.assistant['id'],
            'messages': [{'role': 'user', 'content': self.original}], 'system': '',
            'mode': 'full', 'interactive': True, 'auto_handoff_enabled': False})
        self.inbox = self.store.data_dir / 'run-inbox' / self.request['run_id']
        self.inbox.mkdir(parents=True)
        self.notes, self.events, self.payloads, self.sessions, self.toolsets = [], [], [], [], []

    def configure(self):
        providers.save_provider({'id': 'fixture', 'label': 'Synthetic fixture', 'protocol': self.protocol,
            'base_url': 'http://127.0.0.1:9', 'model': 'exact-fixture', 'models': ['exact-fixture'],
            'auth': {'mode': 'none'}, 'retry_count': 0, 'timeout_seconds': 5, 'max_output_tokens': 1024})

    def queue(self, text):
        note = {'id': uuid.uuid4().hex, 'kind': 'note', 'text': text}
        self.notes.append(note)
        (self.inbox / ('%06d.json' % len(self.notes))).write_text(json.dumps(note, ensure_ascii=False), encoding='utf-8')
        return note

    def run_worker(self, *, primary=None):
        def factory(**kwargs):
            session = transport.AgentSession(**kwargs)
            self.sessions.append(session)
            return session
        def tools_factory(request, emit):
            tools = NativeTools(request, emit=emit)
            self.toolsets.append(tools)
            return tools
        def respond(item, path, payload, **kwargs):
            self.payloads.append(copy.deepcopy(payload))
            # Nothing has been called delivered merely because the worker
            # captured its inbox or constructed a session.
            self.assertFalse(any(event['type'] == 'input_ack' for event in self.events))
            if primary:
                return primary(item, path, payload, **kwargs)
            return reply(self.protocol, 'Checked only; no file was modified.')
        with patch.object(worker, 'emit', side_effect=lambda kind, **values: self.events.append({'type': kind, **values})), \
             patch.object(worker, 'global_rules', return_value=''), \
             patch('long_memory.LongMemory.recall', return_value=[]), \
             patch.object(transport, '_request_with_retry', side_effect=respond):
            return worker.run(self.request, session_factory=factory, tools_factory=tools_factory)

    def wire_text(self):
        payload = self.payloads[0]
        rows = payload.get('messages', payload.get('input'))
        content = rows[-1]['content']
        return content if isinstance(content, str) else '\n'.join(row.get('text', '') for row in content)

    def test_first_request_sees_correction_and_ack_follows_response(self):
        note = self.queue('  Correction: inspect only, DO NOT WRITE FILES.\n保留原件和原始证据。  ')
        def primary(item, path, payload, **kwargs):
            self.assertIn(note['text'], self.wire_text())
            return reply(self.protocol, 'Checked only; no file was modified.')
        self.assertEqual(self.run_worker(primary=primary), 0)
        self.assertEqual(len(self.payloads), 1)
        self.assertEqual(list(self.project_dir.iterdir()), [])
        acknowledgements = [event for event in self.events if event['type'] == 'input_ack']
        self.assertEqual(acknowledgements, [{'type': 'input_ack', 'ids': [note['id']]}])
        receipts = [event for event in self.events if event['type'] == 'tool']
        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts[0]['arguments']['text'], note['text'])
        self.assertEqual(receipts[0]['result']['result']['delivered_before_step'], 1)
        # Keep automatic-memory authorization provenance unchanged.
        self.assertNotIn(note['text'], json.dumps(self.toolsets[0].user_sources, ensure_ascii=False))
        with self.store._connection() as db:
            row = db.execute('SELECT content FROM messages WHERE id=?', (self.user['id'],)).fetchone()
            self.assertEqual(row['content'], self.original)

    def test_order_and_exact_text_outside_workbench_reference_three_protocol_archives(self):
        for protocol in ('chat_completions', 'anthropic', 'responses'):
            with self.subTest(protocol=protocol):
                self.protocol = protocol
                self.configure()
                # Each protocol uses its own still-pending reply and inbox run.
                self.assistant = self.store.add_message(self.chat['id'], 'assistant', '', 'fixture', 'exact-fixture', status='pending')
                self.request['assistant_message_id'] = self.assistant['id']
                self.events.clear(); self.payloads.clear()
                if not self.notes:
                    first = self.queue('  First correction: inspect only.\n第一行\n第二行  ')
                    second = self.queue('Second correction: preserve ORIGINALS; verify later.\n末行')
                else:
                    first, second = self.notes
                self.assertEqual(self.run_worker(), 0)
                text = self.wire_text()
                self.assertLess(text.index(TURN_NOTE_CLOSE), text.index(first['text']))
                self.assertLess(text.index(first['text']), text.index(second['text']))
                self.assertLess(text.index(second['text']), text.index(self.original))
                native = next(event['state'] for event in self.events if event['type'] == 'native_state')
                validate_native_state(native)
                self.assertTrue(native['replayable'])
                with self.store._connection() as db:
                    note = db.execute('SELECT note FROM message_turn_notes WHERE message_id=?', (self.assistant['id'],)).fetchone()['note']
                self.assertEqual(text, note + self.original)

    def test_persisted_note_rebuilds_anthropic_native_prefix(self):
        self.protocol = 'anthropic'; self.configure()
        correction = self.queue('Do not write; inspect only. 原始记录保持不变。')
        self.assertEqual(self.run_worker(), 0)
        original_session = self.sessions[0]
        native = next(event['state'] for event in self.events if event['type'] == 'native_state')
        self.store.save_native_state(self.assistant['id'], native)
        self.store.update_message(self.assistant['id'], content='Checked only; no file was modified.', status='complete')
        self.store.add_message(self.chat['id'], 'user', 'Continue to explain the findings.', 'fixture', 'exact-fixture')
        with patch('long_memory.LongMemory.recall', return_value=[]):
            context = self.store.build_context(self.chat['id'], 'fixture', 'exact-fixture', limit_chars=150000)
        self.assertIn(correction['text'], context['messages'][0]['content'])
        replay = transport.AgentSession('fixture', 'exact-fixture', context['messages'], system=original_session.system,
            tools=original_session.tools, max_tokens=original_session.max_tokens, native_turns=context['native_turns'])
        # The saved turn prefix (including the initial correction) is rebuilt
        # exactly, so this native state replays instead of becoming a summary.
        self.assertEqual(replay._prefix_hash(replay.history[:1]), native['prefix_hash'])
        self.assertEqual(replay.history[1:1 + len(native['trace'])], native['trace'])

    def test_save_failure_and_oversized_full_notes_never_ack_or_send(self):
        self.queue('Preserve every original file; do not write.')
        with patch.object(Store, 'save_turn_note', side_effect=ValueError('synthetic save failure')):
            with self.assertRaises(ValueError):
                self.run_worker()
        self.assertFalse(self.payloads)
        self.assertFalse(any(event['type'] == 'input_ack' for event in self.events))
        self.events.clear()
        for _ in range(19):
            self.queue('Full untruncated correction ' + '界' * 12000)
        with self.assertRaisesRegex(ValueError, '本轮参考记录无效'):
            self.run_worker()
        self.assertFalse(self.payloads)
        self.assertFalse(any(event['type'] == 'input_ack' for event in self.events))
        self.assertEqual(len(list(self.inbox.glob('*.json'))), 20)

    def test_request_budget_failure_keeps_notes_unacknowledged(self):
        self.queue('Correction: inspect only; do not modify original files.')
        from harness_eval import SyntheticTokenWindow
        with SyntheticTokenWindow(50), self.assertRaises(providers.MicuError):
            self.run_worker()
        self.assertFalse(self.payloads)
        self.assertFalse(any(event['type'] == 'input_ack' for event in self.events))

    def test_model_failure_keeps_notes_unacknowledged(self):
        self.queue('Correction: inspect only; do not modify original files.')
        def failure(*args, **kwargs):
            raise providers.MicuError('network', 'synthetic pre-response failure')
        with self.assertRaises(providers.MicuError):
            self.run_worker(primary=failure)
        self.assertEqual(len(self.payloads), 1)
        self.assertFalse(any(event['type'] == 'input_ack' for event in self.events))

    def test_maximum_single_followup_retains_tail_and_newlines(self):
        text = 'Original correction\n' + '中' * (20000 - len('Original correction\n') - len('\nEND_EXACT_TAIL  ')) + '\nEND_EXACT_TAIL  '
        self.assertEqual(len(text), 20000)
        self.queue(text)
        self.assertEqual(self.run_worker(), 0)
        self.assertIn(text, self.wire_text())
        receipt = next(event for event in self.events if event['type'] == 'tool')
        self.assertEqual(receipt['arguments']['text'], text)


if __name__ == '__main__':
    unittest.main()
