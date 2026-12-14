"""Synthetic work-tree checks for node, inbox and conversation projections."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401
import session_closeout
from store import Store


class WorkAttentionTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix='work-attention-')
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        self.store = Store(root / 'data')
        self.graph = self.store.work_graph
        self.project = self.store.add_project('Synthetic', root)

    def new_chat(self):
        chat = self.store.create_chat(self.project['id'], 'fixture', 'model')
        self.store.add_message(chat['id'], 'user', 'Synthetic request')
        return chat['id']

    def record(self, chat, **fields):
        message = self.store.add_message(chat, 'assistant', '', 'fixture', 'model', 'pending')
        native = SimpleNamespace(store=self.store, project_id=self.project['id'], chat_id=chat,
                                 assistant_message_id=message['id'], provider='fixture', model='model',
                                 run_id='run', mode='full', delegated=False, request={}, workspace=self.project['path'])
        return session_closeout.call(native, {'category': 'code', 'summary': 'Synthetic result', **fields})

    def current(self, chat):
        return self.graph.for_chat(chat)['node']

    def change(self, chat, operation='update', **fields):
        n = self.current(chat)
        return getattr(self.graph, operation)({'id': n['id'], 'revision': n['revision'], **fields})

    def check_attention(self, chat, expected):
        chip = self.current(chat)
        data = self.graph.graph()
        card = next(n for n in data['nodes'] if n['id'] == chip['id'])
        reminders = [r['attention'] for r in data['inbox'] if r['id'] == chip['id']]
        self.assertEqual((chip['attention'], card['attention']), (expected, expected))
        self.assertEqual(reminders, [expected] if expected else [])

    def test_clearing_a_followup_does_not_resurface_the_historical_pending_list(self):
        chat = self.new_chat()
        self.record(chat, work_path='Followup', pending=['Run more tests'], changes=['code'])
        self.check_attention(chat, 'you')
        self.change(chat, state='active', waiting_on='')
        self.check_attention(chat, None)
        self.assertEqual(self.current(chat)['latest']['pending'], ['Run more tests'])
        self.change(chat, 'accept')
        self.change(chat, 'reopen')
        self.check_attention(chat, None)
        self.record(chat, pending=['A different task'])
        self.check_attention(chat, 'you')

    def test_manual_block_and_wait_survive_assistant_progress(self):
        chat = self.new_chat()
        self.record(chat, work_path='Blocked', pending=['Carried'])
        self.change(chat, state='blocked', waiting_on='Manual block')
        self.record(chat, changes=['work'], checks=[{'status': 'failed', 'summary': 'Failed'}])
        self.assertEqual(self.current(chat)['waiting_on'], 'Manual block')
        self.check_attention(chat, 'blocked')
        self.change(chat, state='waiting', waiting_on='Manual wait')
        self.record(chat, changes=['work'])
        self.assertEqual(self.current(chat)['waiting_on'], 'Manual wait')
        self.check_attention(chat, 'you')
        self.change(chat, 'accept')
        self.check_attention(chat, None)

    def test_blocked_and_incomplete_steps_override_review_but_not_acceptance(self):
        chat = self.new_chat()
        self.graph.set_plan_for_chat(self.project['id'], chat, [{'title': 'Step', 'status': 'blocked'}],
                                     work_path='Plan')
        self.check_attention(chat, 'blocked')
        self.record(chat, changes=['real file'])
        self.check_attention(chat, 'blocked')
        for status in ('pending', 'active', 'done'):
            self.change(chat, 'plan', steps=[{'title': 'Step', 'status': status}])
            self.check_attention(chat, 'review' if status == 'done' else None)
        self.change(chat, 'plan', steps=[{'title': 'Step', 'status': 'blocked'}])
        self.change(chat, 'accept')
        self.check_attention(chat, None)
        self.assertEqual(self.current(chat)['progress'], {'done': 0, 'total': 1})

    def test_check_precedence_and_self_reports_do_not_accept_work(self):
        chat = self.new_chat()
        self.graph.set_plan_for_chat(self.project['id'], chat, [{'title': 'Step', 'status': 'done'}],
                                     work_path='Checks')
        self.check_attention(chat, None)
        for statuses, expected in [(['passed'], 'review'), (['not_run', 'passed'], 'verify'),
                                   (['not_run', 'failed'], 'failed')]:
            self.record(chat, checks=[{'status': s, 'summary': 'Trial'} for s in statuses])
            self.check_attention(chat, expected)
            self.assertNotEqual(self.current(chat)['state'], 'done')
        self.change(chat, 'accept')
        self.check_attention(chat, None)

    def test_reminders_keep_older_reviews_and_prioritize_actionable_problems(self):
        reviewed = self.new_chat()
        self.record(reviewed, work_path='Original', changes=['sample'])
        with self.store.organization.connection(True) as db:
            for table in ('work_links', 'task_closeouts'):
                db.execute(f"UPDATE {table} SET created_at='2020-01-01T00:00:00+00:00'")
            db.execute("UPDATE work_nodes SET updated_at='2020-01-01T00:00:00+00:00'")
        self.check_attention(reviewed, 'review')
        self.record(self.new_chat(), pending=['Unfiled'])
        self.record(self.new_chat(), work_path='Followup', pending=['For later'])
        for status in ('not_run', 'failed'):
            self.record(self.new_chat(), work_path=status, checks=[{'status': status, 'summary': 'Trial'}])
        self.graph.set_plan_for_chat(self.project['id'], self.new_chat(), [{'title': 'Step', 'status': 'blocked'}],
                                     work_path='Blocked')
        self.assertEqual([r['attention'] for r in self.graph.graph()['inbox']],
                         ['blocked', 'failed', 'verify', 'you', 'review', 'file'])

    def test_refiling_does_not_revive_a_retired_next_step(self):
        chat = self.new_chat()
        self.record(chat, work_path='Original', next_action='Already done')
        self.record(chat, changes=['finished'])
        moved = self.record(chat, next_action='Move this')
        self.graph.refile({'closeout_id': moved['id'], 'path': 'Other'})
        original = next(n for n in self.graph.graph()['nodes'] if n['title'] == 'Original')
        self.assertEqual(original['next_action'], '')


if __name__ == '__main__':
    unittest.main()
