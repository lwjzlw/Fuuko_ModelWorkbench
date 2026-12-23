"""Writer conflict handling is strictly pre-submit and preserves the native history."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: F401
import cli_codex as cli


class WriterRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.params = dict(threadId='old', model='fixture', cwd=str(Path.cwd()),
                           approvalPolicy='on-request', sandbox='workspace-write',
                           developerInstructions='project instructions')
        self.error = cli.RPCError('thread/resume', {
            'code': -32600, 'message': 'thread old already has an active writer'})
        self.owner = dict(id='old', source='vscode', originator='model_workbench',
                          modelProvider='openai', model='fixture', cwd=self.params['cwd'],
                          status={'type': 'notLoaded'})
        self.branch = dict(self.owner, id='new', forkedFromId='old', status={'type': 'idle'})
        self.tip = dict(id='t1', status='completed', completedAt=123)
        self.tips = [self.tip] * 3
        self.queues = [[], [], []]
        self.rpc = Mock()
        self.rpc.call.side_effect = self.call

    def call(self, method, params):
        if method == 'thread/resume':
            raise self.error
        if method == 'thread/read':
            return {'thread': self.owner}
        if method == 'thread/fork':
            return {'thread': self.branch}
        if method == 'thread/turns/list':
            self.assertEqual(params['sortDirection'], 'desc')
            self.assertEqual(params['itemsView'], 'notLoaded')
            return {'data': [self.tips.pop(0)]}
        if method == 'thread/queue/list':
            return {'data': self.queues.pop(0)}
        self.fail('unexpected RPC ' + method)

    def resume(self, allowed=True):
        return cli._resume_or_branch(self.rpc, self.params, allow_branch=allowed)

    def test_success_preserves_settings_pins_history_and_rechecks_both_tips(self):
        self.assertEqual(self.resume()['thread']['id'], 'new')
        calls = [c.args for c in self.rpc.call.call_args_list]
        self.assertEqual([p for method, p in calls if method == 'thread/fork'],
                         [dict(self.params, lastTurnId='t1', deferGoalContinuation=True, excludeTurns=True)])
        for method in ('thread/queue/list', 'thread/turns/list'):
            self.assertEqual([p['threadId'] for m,p in calls if m == method], ['old','new','old'])

    def test_normal_resume_must_return_same_thread(self):
        self.rpc.call.side_effect = None
        self.rpc.call.return_value = {'thread': self.owner}
        self.assertIs(self.resume()['thread'], self.owner)
        self.rpc.call.return_value = {'thread': self.branch}
        with self.assertRaisesRegex(RuntimeError, '标识'):
            self.resume()
        self.assertEqual(self.rpc.call.call_count, 2)

    def test_unrelated_errors_and_maintenance_do_not_branch(self):
        with self.assertRaises(cli.WriterBusy):
            self.resume(False)
        for code, detail in [(-32600,'thread elsewhere already has an active writer'),
                             (-32600,'bad request'), (-32603,self.error.detail)]:
            self.error = cli.RPCError('thread/resume', dict(code=code, message=detail))
            with self.assertRaises(cli.RPCError) as caught:
                self.resume()
            self.assertIs(caught.exception, self.error)
        self.assertTrue(all(c.args[0]=='thread/resume' for c in self.rpc.call.call_args_list))

    def test_wrong_source_workspace_or_non_root_fails_closed(self):
        for key, value in [('source','cli'),('originator','Codex Desktop'),('model','other'),
                           ('cwd', str(Path.cwd().parent)), ('modelProvider','other'),
                           ('parentThreadId','parent'), ('attachedToThreadId','parent'),
                           ('archived',True),('status',{'type':'active'}),('id','another')]:
            with self.subTest(key=key):
                old = self.owner.copy()
                self.owner[key] = value
                with self.assertRaises(cli.WriterBusy):
                    self.resume()
                self.owner = old
        self.assertNotIn('thread/fork', [c.args[0] for c in self.rpc.call.call_args_list])

    def test_busy_empty_and_unknown_do_not_branch(self):
        for override in [dict(status='inProgress'),dict(status='interrupted'),
                         dict(status='failed'),dict(completedAt=None),dict(id=None)]:
            self.queues = [[]]
            self.tips = [dict(self.tip, **override)]
            with self.assertRaises(cli.WriterBusy):
                self.resume()
        self.queues = [[{'id':'queued'}]]
        with self.assertRaises(cli.WriterBusy):
            self.resume()
        self.rpc.call.side_effect = [self.error, {'thread':self.owner}, {'data':[]}, {'data':[]}]
        with self.assertRaises(cli.WriterBusy):
            self.resume()
        self.assertNotIn('thread/fork', [c.args[0] for c in self.rpc.call.call_args_list])

    def test_branch_provenance_and_races(self):
        for index in (1,2):
            self.setUp()
            self.tips[index] = dict(self.tip, id='different')
            with self.assertRaises(cli.WriterBusy):
                self.resume()
            self.setUp()
            self.queues[index] = [{'id':'queued'}]
            with self.assertRaises(cli.WriterBusy):
                self.resume()
        for change in [dict(id='old'),dict(forkedFromId='other'),dict(originator='Codex Desktop')]:
            self.setUp()
            self.branch.update(change)
            with self.assertRaises(cli.WriterBusy):
                self.resume()

    def test_unsupported_rpc_fails_without_starting_a_new_thread(self):
        self.rpc.call.side_effect = [self.error, cli.RPCError('thread/read', {'message':'unsupported'})]
        with self.assertRaises(cli.WriterBusy):
            self.resume()
        self.assertEqual(self.rpc.call.call_count, 2)
