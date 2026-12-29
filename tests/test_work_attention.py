"""Synthetic work-tree checks for node, inbox and conversation projections."""
from pathlib import Path
import sys
import json
from unittest.mock import patch
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401
import session_closeout
import work_review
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

    def review(self, chat, kind):
        node = self.current(chat)
        with self.graph.org.connection() as db:
            dates = [tuple(row) for row in work_review.linked(db, node['id'])]
        entry = {'kind':kind, 'note':'Later retry succeeded'}
        path = self.store.data_dir.parent / 'review.json'
        path.write_text(json.dumps({'schema':1,'nodes':{work_review.key(node, dates):entry},'unfiled':{}}))
        return patch.object(work_review, 'REVIEW_FILE', path)

    def test_review_preserves_the_evidence_and_a_new_message_retires_it(self):
        chat = self.new_chat()
        self.record(chat, work_path='Report', checks=[{'status':'failed','summary':'First attempt'}],
                    pending=['Old task'])
        original = self.current(chat)
        self.check_attention(chat,'failed')
        with self.review(chat, 'record'):
            self.check_attention(chat, None)
            scoped = self.graph.graph(self.project['id'])['nodes'][0]
            self.assertEqual(scoped['assessment']['previous'],'failed')
            self.assertEqual(scoped['assessment']['previous_wait'],'legacy')
            self.assertEqual(scoped['check_counts']['failed'],1)
            self.assertEqual(scoped['waiting_on'],'Old task')
            self.assertEqual(self.current(chat)['state'],'waiting')
            self.assertEqual(self.current(chat)['revision'],original['revision'])
            self.assertEqual(self.current(chat)['latest'],original['latest'])
            self.store.add_message(chat,'user','Revisit')
            self.check_attention(chat,'failed')
            self.assertNotIn('assessment',self.current(chat))

    def test_review_inbox_and_manual_override(self):
        chat=self.new_chat()
        self.record(chat,work_path='Sample',pending=['Legacy'])
        with self.review(chat, 'trial'):
            self.check_attention(chat,'verify')
            entry = self.graph.graph()['inbox'][0]
            self.assertEqual(entry['assessment']['label'],'待实测')
            self.assertIsNone(entry['wait_origin'])
            self.change(chat, state='blocked',waiting_on='Needs hardware')
            self.check_attention(chat,'blocked')
            self.assertNotIn('assessment',self.current(chat))
        with self.review(chat,'record'):
            self.check_attention(chat,'blocked')

    def test_review_invalid_input_and_replaced_record_do_not_hide_failures(self):
        chat=self.new_chat()
        self.record(chat,work_path='Sample',pending=['Legacy'])
        with self.review(chat, 'unknown'):
            self.check_attention(chat,'you')
            work_review.REVIEW_FILE.write_bytes(b'{')
            self.check_attention(chat,'you')
        with self.review(chat,'stopped'):
            self.check_attention(chat,None)
            self.record(chat, checks=[{'status':'failed','summary':'new failure'}])
            self.check_attention(chat,'failed')

    def test_review_matches_every_link_and_is_not_an_acceptance(self):
        chat=self.new_chat()
        self.record(chat,work_path='A',changes=['artifact'])
        with self.review(chat,'quality'):
            self.check_attention(chat,'failed')
            second=self.new_chat()
            self.graph.focus_chat(self.project['id'],second,work_node=self.current(chat)['id'])
            self.assertNotIn('assessment',self.current(chat))
            self.check_attention(chat,'review')
        with self.review(chat,'stage'):
            self.check_attention(chat,None)
            self.change(chat, 'accept')
            self.assertEqual(self.current(chat)['state'],'done')
            self.assertNotIn('assessment',self.current(chat))

    def test_explicit_end_is_inclusive_and_never_marks_accepted(self):
        chat=self.new_chat()
        with patch.object(work_review,'today',return_value=work_review.date(2026,12,17)) as clock:
            self.record(chat,work_path='Slides',pending=['Present'], waiting_for='user',valid_through='2026-12-17')
            self.check_attention(chat,'user')
            clock.return_value=work_review.date(2026,12,18)
            self.check_attention(chat,None)
            n=self.current(chat)
            self.assertEqual(n['assessment']['kind'],'expired')
            self.assertEqual(n['state'],'waiting')
            self.assertIn('Present',n['waiting_on'])
            view=SimpleNamespace(chat_id=chat,project_id=self.project['id'])
            note=self.graph.turn_context(view)
            self.assertIn('已过期',note)
            self.assertNotIn('Present',note)
            self.change(chat,state='waiting',waiting_on='New manual reminder')
            self.check_attention(chat,'you')
            self.change(chat,state='active',waiting_on='')
            self.record(chat,pending=['New date'],waiting_for='external',valid_through='2027-06-01')
            self.check_attention(chat,'external')

    def test_expiry_rejects_invalid_dates_and_ignores_dates_in_text(self):
        chat=self.new_chat()
        for invalid in ['2026-02-29','2025-1-1','20260101','yesterday',1,None]:
            with self.assertRaisesRegex(ValueError,'valid_through'):
                self.record(chat,work_path='File',pending=['Wait'],valid_through=invalid)
        self.record(chat,work_path='File',pending=['Check report_2001-01-01.pdf'])
        self.check_attention(chat,'you')

    def test_yearly_inactivity_preserves_evidence_and_recent_progress(self):
        day=work_review.date
        self.assertIsNone(work_review.horizon({},['2025-03-01'],as_of=day(2026,2,28)))
        self.assertEqual(work_review.horizon({},['2024-02-29'],as_of=day(2025,2,28))[0],'idle')
        self.assertIsNone(work_review.horizon({},['bad'],as_of=day(2026,12,29)))
        self.assertIsNone(work_review.horizon({'valid_through':'2030-01-01'},['2020-01-01'],as_of=day(2026,12,29)))
        chat=self.new_chat()
        self.record(chat,work_path='Monitoring',pending=['old signal'])
        with self.store._connection() as db:
            for table in ('chats','work_nodes'):
                db.execute("UPDATE "+table+" SET updated_at='2025-01-01'")
            for table in ('task_closeouts','work_links'):
                db.execute("UPDATE "+table+" SET created_at='2025-01-01'")
        with patch.object(work_review,'today',return_value=day(2026,1,1)):
            self.check_attention(chat,None)
            self.assertEqual(self.current(chat)['assessment']['kind'],'idle')
            self.assertEqual(self.current(chat)['latest']['pending'],['old signal'])
            with self.store._connection() as db:
                db.execute("UPDATE chats SET updated_at='2025-12-10'")
            self.check_attention(chat,'you')
        with patch.object(work_review,'today',return_value=day(2026,12,29)):
            self.assertFalse(work_review.current_unfiled({'created_at':'2025-12-29'}))
            self.assertFalse(work_review.current_unfiled({'created_at':'2026-12-25','valid_through':'2026-12-27'}))
            self.assertTrue(work_review.current_unfiled({'created_at':'2026-12-26','valid_through':'2026-12-29'}))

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
