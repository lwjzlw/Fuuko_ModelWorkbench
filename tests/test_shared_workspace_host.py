"""Shared workspace semantics survive host context replacement and native dispatch."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401
from store import Store
import worker
import mw_toolbox
from tests import test_auto_handoff_integration as handoff_fixture


class SharedWorkspaceNativePromptTests(unittest.TestCase):
    def test_cli_toolbox_context_roundtrip_keeps_shared_version_guard_flag(self):
        with tempfile.TemporaryDirectory(prefix='mw-shared-toolbox-') as directory:
            root = Path(directory)
            scope = {'mode': 'full', 'workspace': str(root), 'data_dir': str(root / 'data'),
                     'project_id': 'synthetic', 'workspace_mode': 'shared'}
            encoded = mw_toolbox.context_value(scope)
            args = SimpleNamespace(mode=None, workspace=None, data_dir=None)
            with patch.dict(os.environ, {mw_toolbox.ENV: encoded}):
                restored = mw_toolbox._request(args, root / 'data')
            self.assertEqual(restored['workspace_mode'], 'shared')
            self.assertEqual(restored['mode'], 'full')
            self.assertEqual(Path(restored['workspace']).resolve(), root.resolve())
            self.assertEqual(json.loads(encoded)['workspace_mode'], 'shared')

    def test_native_first_request_and_saved_note_keep_shared_contract_outside_user_text(self):
        with tempfile.TemporaryDirectory(prefix='mw-shared-prompt-') as directory:
            root = Path(directory)
            project = root / 'project'
            project.mkdir()
            store = Store(root / 'data')
            p = store.add_project('Synthetic', str(project))
            chat = store.create_chat(p['id'], 'fixture', 'fixture')
            user = store.add_message(chat['id'], 'user', 'ONLY_THE_USER_TEXT', 'fixture', 'fixture')
            answer = store.add_message(chat['id'], 'assistant', '', 'fixture', 'fixture', status='pending')
            contract = 'SHARED_WORKSPACE: read_file then expected_sha256; preserve other sessions.'
            request = worker.checked_request(dict(
                provider='fixture', model='fixture', workspace=str(project), data_dir=str(root / 'data'),
                project_id=p['id'], run_id='native-shared-fixture', mode='full', system='',
                chat_id=chat['id'], source_message_id=user['id'], assistant_message_id=answer['id'],
                workspace_mode='shared', workspace_context=contract, turn_context='CURRENT_HANDOFF\n' + contract,
                messages=[{'role': 'user', 'content': user['content']}]))
            sent = {}
            class Session:
                def __init__(self, **kwargs): sent.update(kwargs)
                def step(self, **kwargs): return {'text': 'synthetic done', 'calls': []}
            with patch.object(worker, 'cli_source', return_value=None), \
                    patch.object(worker, 'global_rules', return_value=''), contextlib.redirect_stdout(io.StringIO()):
                worker.run(request, session_factory=Session)
            wire = sent['messages'][-1]['content']
            self.assertIn(contract, wire)
            self.assertIn('CURRENT_HANDOFF', wire)
            self.assertTrue(wire.endswith(user['content']))
            self.assertEqual(request['messages'][-1]['content'], 'ONLY_THE_USER_TEXT')
            self.assertEqual(store.get_chat(chat['id'])['messages'][0]['content'], 'ONLY_THE_USER_TEXT')
            with store._connection() as db:
                saved = db.execute('SELECT note FROM message_turn_notes WHERE message_id=?', (answer['id'],)).fetchone()
            self.assertIn(contract, saved['note'])


class SharedWorkspaceHandoffTests(unittest.TestCase):
    # Reuse only the synthetic fixture lifecycle, not its unrelated test suite.
    setUp = handoff_fixture.AutomaticHostTests.setUp
    tearDown = handoff_fixture.AutomaticHostTests.tearDown
    wait = handoff_fixture.AutomaticHostTests.wait
    finished = handoff_fixture.AutomaticHostTests.finished

    def test_installed_handoff_keeps_shared_contract_and_version_guard_in_worker_request(self):
        rebuilt = {'messages': [{'role': 'user', 'content': 'REBUILT_CURRENT_TURN'}],
                   'system': '', 'native_turns': [], 'turn_context': 'REBUILT_REFERENCE',
                   'omitted_messages': 4, 'handoff_id': 'fixture-handoff', 'handoff_covered_messages': 4}
        pressure = {'input_chars': 100, 'context_chars': 40000}
        with patch.object(self.app.handoffs, 'prepare', return_value={'installed': True, 'handoff_id': 'fixture-handoff'}), \
                patch.object(self.app.handoff_store, 'get', return_value={'cut_sequence': 1}), \
                patch.object(self.app.store, 'build_context', return_value=rebuilt), \
                patch.object(self.app, '_handoff_pressure', return_value=pressure):
            result = self.app.send({**self.binding, 'text': 'USER_CURRENT_TURN', 'mode': 'full'})
            run = self.app.runs[result['run_id']]
            sent = self.finished(run)
        self.assertEqual(run['status'], 'complete', run['events'])
        self.assertEqual(sent['workspace_mode'], 'shared')
        self.assertIn('expected_sha256', sent['workspace_context'])
        self.assertIn(sent['workspace_context'], sent['turn_context'])
        self.assertIn('REBUILT_REFERENCE', sent['turn_context'])
        self.assertEqual(sent['turn_context'].count(sent['workspace_context']), 1)
        self.assertEqual(sent['messages'], rebuilt['messages'])
        self.assertNotIn('dev_copy', sent)


if __name__ == '__main__':
    unittest.main()
