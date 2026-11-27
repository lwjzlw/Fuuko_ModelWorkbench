"""Review permission and concrete receipt-state boundaries; synthetic local data."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import server
from store import Store
from delegation import DelegationService, DelegationError


class ReviewBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mwb-review-boundaries-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.service = DelegationService(self.root / 'data')
        self.parent = {'run_id': 'parent-run', 'chat_id': 'parent-chat', 'project_id': 'project',
            'message_id': 'parent-message', 'provider': 'fixture', 'model': 'exact', 'mode': 'full',
            'depth': 0, 'max_steps': 40, 'current_step': 2, 'endpoint_fingerprint': 'endpoint-a'}
        args = {'task': 'synthetic', 'context': '', 'mode': 'full', 'max_steps': 3, 'timeout_seconds': 30}
        record, _ = self.service.store.prepare(self.parent, 'child-call', args)
        self.record = self.service.store.finish(record['id'], record['generation'], 'returned', 'candidate', {})
        self.args = {'delegation_id': record['id'], 'verdict': 'accepted',
                     'result_sha256': self.record['result_sha256'], 'note': 'Parent checked the candidate',
                     'evidence_call_ids': ['check']}

    def evidence(self, call_ids, record):
        return [{'call_id': 'check', 'name': 'read_file', 'message_id': 'parent-message', 'receipt_sha256': '0'*64}]

    def test_service_rejects_nonfull_or_child_even_with_valid_evidence(self):
        for change in ({'mode': 'read'}, {'mode': 'chat'}, {'depth': 1}):
            with self.subTest(change=change), self.assertRaises(DelegationError):
                self.service.review({**self.parent, **change}, self.args, verify_evidence=self.evidence)
        self.assertEqual(self.service.store.get(self.record['id'])['parent_acceptance'], 'pending')

    def test_endpoint_change_cannot_review_old_source_result(self):
        for fingerprint in ('endpoint-b', None):
            with self.subTest(fingerprint=fingerprint), self.assertRaises(DelegationError):
                self.service.review({**self.parent, 'endpoint_fingerprint': fingerprint}, self.args,
                                    verify_evidence=self.evidence)

    def test_same_parent_chat_same_endpoint_may_review_in_a_later_turn(self):
        reviewer = {**self.parent, 'run_id': 'later-run', 'message_id': 'later-message'}
        result = self.service.review(reviewer, self.args, verify_evidence=self.evidence)
        self.assertEqual(result['parent_acceptance'], 'accepted')
        saved = self.service.store.get(self.record['id'])
        self.assertEqual(saved['review']['reviewer_run_id'], 'later-run')
        self.assertEqual(saved['status'], 'returned')
        self.assertEqual(saved['delivery_state'], 'saved')


class ReceiptBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mwb-review-receipts-')
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        project = root / 'project'
        project.mkdir()
        self.store = Store(root / 'data')
        p = self.store.add_project('fixture', project)
        chat = self.store.create_chat(p['id'], 'fixture', 'exact')
        message = self.store.add_message(chat['id'], 'assistant', 'synthetic', 'fixture', 'exact')
        self.run = {'message_id': message['id']}
        self.app = server.Workbench.__new__(server.Workbench)
        self.app.store = self.store

    def receipt(self, name, payload, arguments=None):
        self.store.save_tools(self.run['message_id'], [{'name': name, 'call_id': 'check', 'arguments': arguments or {},
                              'status': 'complete', 'result': {'ok': True, 'result': payload}}])
        return self.app._review_evidence(self.run, ['check'], {})

    def test_running_failed_cancelled_or_incomplete_commands_are_not_success_evidence(self):
        invalid = [{'running': True}, {'exit_code': 1}, {'exit_code': None}, {'exit_code': False},
                   {'exit_code': 0, 'timed_out': True}, {'exit_code': 0, 'cancelled': True},
                   {'exit_code': 0, 'isError': True}, {'stdout': 'claimed tests passed'}]
        for name in ('run_command', 'command_session'):
            for payload in invalid:
                with self.subTest(name=name, payload=payload), self.assertRaises(DelegationError):
                    self.receipt(name, payload)

    def test_zero_exit_and_read_file_receipts_are_evidence(self):
        self.assertEqual(self.receipt('run_command', {'running': False, 'exit_code': 0})[0]['name'], 'run_command')
        self.assertEqual(self.receipt('read_file', {'content': 'actual source'})[0]['name'], 'read_file')

    def test_child_result_readback_alone_is_not_parent_verification(self):
        with self.assertRaises(DelegationError):
            self.receipt('delegation_read', {'text': 'child says all tests passed'})

    def test_wrapped_command_requires_its_actual_inner_terminal_result(self):
        for payload in ({'tool': 'run_command', 'result': {'running': True}},
                        {'tool': 'run_command', 'result': {'exit_code': 1}}):
            with self.subTest(payload=payload), self.assertRaises(DelegationError):
                self.receipt('toolbox_call', payload, {'tool': 'run_command', 'arguments': {}})
        self.assertEqual(len(self.receipt('toolbox_call', {'tool': 'run_command', 'result': {'exit_code': 0}},
                            {'tool': 'run_command', 'arguments': {}})), 1)


if __name__ == '__main__':
    unittest.main()
