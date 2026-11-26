"""Bounded execution slots for runs, with a FIFO queue for children/resumes.

Three counts are kept apart (see PARALLEL_EXECUTION.md 5.1):
- execution slots: runs able to call a model or run tools; a parent blocked
  on its children does not hold one;
- resident runs: every live worker process, waiting parents included;
- queued tickets: children waiting to start and parents waiting to resume.

Only top-level sends check the resident limit, and they never queue: they fail
fast when slots are full or anyone is queued, so queued work is not starved.
Queued children/resumes need only an execution slot. That keeps the queue
deadlock-free (waiting parents can never block their own children) while the
process count stays bounded: resident_limit-1 parents plus at most exec_limit
running children.
"""
from __future__ import annotations

from collections import deque
import itertools
import time


class SlotTimeout(ValueError):
    pass


class SlotCancelled(ValueError):
    pass


class RunSlots:
    def __init__(self, lock, exec_count, resident_count, *, exec_limit=3, resident_limit=6,
                 clock=time.monotonic, sleep=time.sleep, poll=0.05):
        self.lock = lock
        self.exec_count, self.resident_count = exec_count, resident_count
        self.exec_limit, self.resident_limit = exec_limit, resident_limit
        self.clock, self.sleep, self.poll = clock, sleep, poll
        self._tickets = deque()
        self._numbers = itertools.count(1)

    def waiting(self):
        with self.lock:
            return len(self._tickets)

    def can_send(self):
        """Caller holds self.lock. A new top-level run needs a free slot and an empty queue."""
        return (not self._tickets and self.exec_count() < self.exec_limit
                and self.resident_count() < self.resident_limit)

    def acquire(self, commit, *, cancelled=lambda: False, deadline=None, on_queue=None):
        """Wait FIFO for an execution slot, then return ``commit()`` run under the lock.

        ``commit`` must make the reservation visible to exec_count before the
        lock is released (insert a running child, or clear a waiting flag).
        A free slot at the first capacity check is an immediate acquisition,
        even with an expired deadline. After any unavailable/FIFO-blocked
        check, deadline expiry wins over subsequently available capacity.
        """
        ticket = next(self._numbers)
        announced = False
        waited = False
        with self.lock:
            self._tickets.append(ticket)
        try:
            while True:
                with self.lock:
                    if cancelled():
                        raise SlotCancelled('父任务已停止，排队中的任务未启动。')
                    if waited and deadline is not None and self.clock() >= deadline:
                        raise SlotTimeout('等待工作台执行名额超时，任务未启动。')
                    if self._tickets[0] == ticket and self.exec_count() < self.exec_limit:
                        self._tickets.popleft()
                        ticket = None
                        return commit()
                    waited = True
                    position = list(self._tickets).index(ticket) + 1
                if deadline is not None and self.clock() >= deadline:
                    raise SlotTimeout('等待工作台执行名额超时，任务未启动。')
                if not announced and on_queue is not None:
                    announced = True
                    on_queue(position)
                self.sleep(self.poll)
        finally:
            if ticket is not None:
                with self.lock:
                    try:
                        self._tickets.remove(ticket)
                    except ValueError:
                        pass
