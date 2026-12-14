"""Missed cost settlement recovery; temporary state, no workers or model calls."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401
from project_team import ProjectTeam
from team_budget import TeamBudget
from team_presets import TeamPresets
from team_runtime import TeamRuntimeMixin
import run_journal


class StatusStore:
    """There is deliberately no content column: recovery may read only state."""
    def __init__(self, path):
        self.path = path
        with self._connection() as db:
            db.execute('CREATE TABLE IF NOT EXISTS messages (id TEXT PRIMARY KEY,chat_id TEXT,role TEXT,status TEXT)')

    @contextmanager
    def _connection(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def save(self, identity, chat_id, status, role='assistant'):
        with self._connection() as db:
            db.execute('INSERT OR REPLACE INTO messages VALUES(?,?,?,?)', (identity, chat_id, role, status))


class RecoveryHost(TeamRuntimeMixin):
    route = {'route_id': 'fixture/M', 'provider': 'fixture', 'model': 'M',
             'source_kind': 'cli', 'billing_kind': 'subscription', 'allowed': True}

    def __init__(self, root):
        self.data_dir = root
        self.lock = threading.RLock()
        self.runs = {}
        self.store = StatusStore(root / 'status.sqlite3')
        self.team_budget = TeamBudget(root)
        self.teams = ProjectTeam(root, start_task=self.start_member, route_catalog=lambda team: [self.route])
        with self.teams._db(True) as db:
            db.execute('CREATE TABLE IF NOT EXISTS team_runtime_cursor (team_id TEXT PRIMARY KEY,event_id INTEGER NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS team_chat_selection (chat_id TEXT PRIMARY KEY,selection TEXT NOT NULL)')
        self.team_routes = SimpleNamespace(settings=lambda project_id: {})
        self.team_presets = TeamPresets(root, self.team_routes)

    def start_member(self, team, task, route, package):
        handle = {'run_id': 'run-' + task['attempt_id'], 'chat_id': 'chat-' + task['id'],
                  'message_id': 'message-' + task['attempt_id']}
        self.teams.bind_attempt(team['id'], task['id'], task['attempt_id'], handle)
        self.store.save(handle['message_id'], handle['chat_id'], 'pending')
        self.runs[handle['run_id']] = {**handle, 'id': handle['run_id'], 'status': 'running', 'process': None}
        self.team_budget.start(team['id'], handle['run_id'], route)
        return handle

    def _team_current_route(self, request): return self.route
    def _watch_team_budget(self, team_id): pass
    def emit(self, run, event): pass


class TeamCostRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-team-cost-recovery-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.host = RecoveryHost(self.root)
        self.coordinator = {'run_id': 'root-run', 'chat_id': 'root-chat', 'message_id': 'root-message',
                            'provider': 'fixture', 'model': 'M'}
        self.team = self.host.teams.ensure('root-chat', 'project', 'Synthetic project', {}, self.coordinator)
        self.team_id = self.team['id']
        self.host.store.save('root-message', 'root-chat', 'pending')
        self.host.team_budget.start(self.team_id, 'root-run', self.host.route, role='coordinator')

    def cost(self):
        return self.host._team_with_cost(self.host.teams.get(self.team_id))['cost']

    def budget_row(self, run_id='root-run'):
        with self.host.team_budget.connection() as db:
            return dict(db.execute('SELECT * FROM budget_runs WHERE team_id=? AND run_id=?',
                                   (self.team_id, run_id)).fetchone())

    def test_reopen_recovers_terminal_coordinator_without_inventing_steps_or_usage(self):
        self.host.store.save('root-message', 'root-chat', 'cancelled')
        self.host = RecoveryHost(self.root)
        # Constructor/adoption boundary does not settle any run.
        self.assertEqual(self.host.team_budget.snapshot(self.team_id)['active_runs'], 1)
        cost = self.cost()
        self.assertEqual(cost['active_runs'], 0)
        self.assertEqual(cost['runs'][0]['status'], 'cancelled')
        self.assertIsNone(cost['steps'])
        self.assertEqual(cost['runs_without_usage'], 1)
        self.assertIsNone(self.budget_row()['steps'])
        self.assertIsNotNone(self.budget_row()['settled_at'])

    def test_all_known_member_handles_are_reconciled_from_terminal_messages(self):
        context = self.host.teams.context_for_chat('root-chat')
        self.host.teams.call(context, 'plan', {'expected_revision': self.host.teams.get(self.team_id)['revision'],
            'tasks': [{'id': name, 'title': name, 'write_scope': [name],
                       'criteria': [{'id': 'done', 'description': 'check result'}]} for name in ('a', 'b', 'c')]})
        dispatched = self.host.teams.call(context, 'dispatch')
        for item, status in zip(dispatched['started'], ('complete', 'error', 'cancelled')):
            handle = item['handle']
            self.host.store.save(handle['message_id'], handle['chat_id'], status)
            self.host.runs.pop(handle['run_id'])
        self.host.store.save('root-message', 'root-chat', 'complete')
        cost = self.cost()
        self.assertEqual(cost['active_runs'], 0)
        self.assertEqual(cost['run_count'], 4)
        self.assertEqual(sorted(row['status'] for row in cost['runs']), ['cancelled', 'complete', 'complete', 'error'])
        self.assertEqual(cost['runs_without_usage'], 4)
        self.assertIsNone(cost['steps'])

    def test_live_process_wins_over_terminal_message_until_exit_confirmed(self):
        self.host.store.save('root-message', 'root-chat', 'cancelled')
        process = Mock()
        process.poll.return_value = None
        self.host.runs['root-run'] = {'status': 'cancelled', 'process': process}
        self.assertEqual(self.cost()['active_runs'], 1)
        process.poll.return_value = 0
        self.assertEqual(self.cost()['active_runs'], 0)

    def test_unknown_process_and_reserved_launch_are_not_settled(self):
        self.host.store.save('root-message', 'root-chat', 'complete')
        process = Mock()
        process.poll.side_effect = OSError('process identity unavailable')
        self.host.runs['root-run'] = {'status': 'complete', 'process': process}
        self.assertEqual(self.cost()['active_runs'], 1)
        self.host.runs['root-run'] = {'status': 'running', 'process': None}
        self.assertEqual(self.cost()['active_runs'], 1)

    def test_unadopted_journal_prevents_premature_settlement(self):
        self.host.store.save('root-message', 'root-chat', 'complete')
        manifest, _ = run_journal.paths(self.root, 'root-run')
        manifest.parent.mkdir()
        manifest.write_text('{}', encoding='utf-8')
        self.assertEqual(self.cost()['active_runs'], 1)
        manifest.unlink()  # Synthetic adoption has confirmed exit and removed its manifest.
        self.assertEqual(self.cost()['active_runs'], 0)

    def test_pending_missing_or_wrong_owner_message_stays_unknown(self):
        for status in ('pending', 'streaming'):
            self.host.store.save('root-message', 'root-chat', status)
            self.assertEqual(self.cost()['active_runs'], 1)
        self.host.store.save('root-message', 'wrong-chat', 'complete')
        self.assertEqual(self.cost()['active_runs'], 1)
        self.host.store.save('root-message', 'root-chat', 'complete', role='user')
        self.assertEqual(self.cost()['active_runs'], 1)
        with self.host.store._connection() as db:
            db.execute('DELETE FROM messages')
        self.assertEqual(self.cost()['active_runs'], 1)

    def test_repeated_recovery_preserves_existing_usage_steps_and_settlement(self):
        self.host.team_budget.observe(self.team_id, 'root-run', steps=7, usage={
            'event_id': 'actual-receipt', 'protocol': 'responses',
            'raw': {'input_tokens': 12, 'output_tokens': 3}})
        before = self.host.team_budget.snapshot(self.team_id)['runs'][0]['usage']
        self.host.store.save('root-message', 'root-chat', 'error')
        first = self.cost()
        row = self.budget_row()
        self.host.store.save('root-message', 'root-chat', 'cancelled')
        second = self.cost()
        self.assertEqual(first['runs'][0]['usage'], before)
        self.assertEqual(second['runs'][0]['usage'], before)
        self.assertEqual(second['steps'], 7)
        self.assertEqual(self.budget_row(), row)
        self.assertEqual(second['runs'][0]['status'], 'error')

    def test_new_human_binding_settles_old_coordinator_before_replacing_handle(self):
        self.host.store.save('root-message', 'root-chat', 'cancelled')
        self.host.store.save('new-user', 'root-chat', 'complete', role='user')
        self.host.store.save('new-message', 'root-chat', 'pending')
        run = {'id': 'new-run', 'chat_id': 'root-chat', 'message_id': 'new-message', 'status': 'running', 'process': None}
        self.host.runs['new-run'] = run
        request = {'project_id': 'project', 'workspace': str(self.root), 'source_message_id': 'new-user',
                   'provider': 'fixture', 'model': 'M', 'source_fingerprint': 'same-source'}
        self.host.bind_team_request(run, request, 'Continue')
        state = self.host.teams.get(self.team_id)
        self.assertEqual(state['coordinator']['run_id'], 'new-run')
        self.assertEqual(self.budget_row('root-run')['status'], 'cancelled')
        self.assertIsNone(self.budget_row('root-run')['steps'])
        cost = self.host.team_budget.snapshot(self.team_id)
        self.assertEqual(cost['active_runs'], 1)
        self.assertEqual(cost['run_count'], 2)
        self.assertEqual(self.budget_row('new-run')['status'], 'running')


if __name__ == '__main__':
    unittest.main()
