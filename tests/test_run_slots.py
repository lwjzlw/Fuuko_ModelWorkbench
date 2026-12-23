"""Deterministic queue-deadline boundaries; no threads, workers or model IO."""
from pathlib import Path
import sys
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from run_slots import RunSlots, SlotTimeout, SlotCancelled


class RunSlotsDeadlineTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.executing = 3
        self.committed = []
        self.polls = []
        self.queued = []
        self.after_poll = lambda: None
        self.slots = RunSlots(threading.RLock(), lambda: self.executing, exec_limit=3,
                              clock=lambda: self.now, sleep=self.sleep)

    def sleep(self, seconds):
        self.polls.append(seconds)
        self.after_poll()

    def commit(self):
        self.committed.append(self.now)
        self.executing += 1
        return 'acquired'

    def release_at(self, instant):
        self.now = instant
        self.executing = 0

    def test_no_implicit_limit_and_may_release_a_waiting_ticket(self):
        slots = RunSlots(threading.RLock(), lambda: 50)
        self.assertTrue(slots.can_send())
        self.assertEqual(slots.acquire(self.commit, deadline=0), 'acquired')
        self.after_poll = lambda: setattr(self.slots, 'exec_limit', None)
        self.assertEqual(self.slots.acquire(self.commit, on_queue=self.queued.append), 'acquired')
        self.assertEqual(self.queued, [1])

    def test_immediate_free_slot_succeeds_even_after_deadline(self):
        self.release_at(5)
        result = self.slots.acquire(self.commit, deadline=4, on_queue=self.queued.append)
        self.assertEqual(result, 'acquired')
        self.assertEqual(self.committed, [5])
        self.assertEqual(self.polls, [])
        self.assertEqual(self.queued, [])
        self.assertEqual(self.slots.waiting(), 0)

    def test_unavailable_slot_with_expired_deadline_never_starts(self):
        self.now = 5
        with self.assertRaises(SlotTimeout):
            self.slots.acquire(self.commit, deadline=4, on_queue=self.queued.append)
        self.assertEqual(self.committed, [])
        self.assertEqual(self.polls, [])
        self.assertEqual(self.slots.waiting(), 0)

    def test_slot_freed_after_wait_deadline_never_starts(self):
        self.after_poll = lambda: self.release_at(5)
        with self.assertRaises(SlotTimeout):
            self.slots.acquire(self.commit, deadline=4, on_queue=self.queued.append)
        self.assertEqual(self.committed, [])
        self.assertEqual(self.queued, [1])
        self.assertEqual(len(self.polls), 1)
        self.assertEqual(self.slots.waiting(), 0)
        # Removing the expired ticket must let a later caller proceed.
        self.assertEqual(self.slots.acquire(self.commit), 'acquired')

    def test_slot_freed_exactly_at_deadline_is_expired(self):
        self.after_poll = lambda: self.release_at(4)
        with self.assertRaises(SlotTimeout):
            self.slots.acquire(self.commit, deadline=4)
        self.assertEqual(self.committed, [])
        self.assertEqual(self.slots.waiting(), 0)

    def test_slot_freed_before_deadline_starts_once(self):
        self.after_poll = lambda: self.release_at(3.999)
        self.assertEqual(self.slots.acquire(self.commit, deadline=4, on_queue=self.queued.append), 'acquired')
        self.assertEqual(self.committed, [3.999])
        self.assertEqual(self.queued, [1])
        self.assertEqual(self.slots.waiting(), 0)

    def test_fifo_wait_also_obeys_deadline_with_unused_capacity(self):
        self.executing = 0
        self.slots._tickets.append(-1)
        def release_front():
            self.now = 5
            self.slots._tickets.popleft()
        self.after_poll = release_front
        with self.assertRaises(SlotTimeout):
            self.slots.acquire(self.commit, deadline=4, on_queue=self.queued.append)
        self.assertEqual(self.committed, [])
        self.assertEqual(self.queued, [2])
        self.assertEqual(self.slots.waiting(), 0)

    def test_cancellation_wins_over_deadline_and_new_capacity(self):
        self.after_poll = lambda: self.release_at(5)
        with self.assertRaises(SlotCancelled):
            self.slots.acquire(self.commit, deadline=4, cancelled=lambda: self.now >= 5)
        self.assertEqual(self.committed, [])
        self.assertEqual(self.slots.waiting(), 0)

    def test_no_deadline_can_resume_after_arbitrary_wait(self):
        self.after_poll = lambda: self.release_at(9999)
        self.assertEqual(self.slots.acquire(self.commit), 'acquired')
        self.assertEqual(self.committed, [9999])
        self.assertEqual(self.slots.waiting(), 0)


if __name__ == '__main__':
    unittest.main()
