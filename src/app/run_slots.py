"""Optional execution limit shared by ordinary sends, children and manual handoffs.

A waiting parent releases its slot. With a user limit, children and resumes
wait FIFO and new sends cannot jump the queue. No limit counts sleeping
workers, and project-team members have their own scheduling policy.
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
    def __init__(self, lock, exec_count, *, exec_limit=None,
                 clock=time.monotonic, sleep=time.sleep, poll=0.05):
        self.lock = lock
        self.exec_count, self.exec_limit = exec_count, exec_limit
        self.clock, self.sleep, self.poll = clock, sleep, poll
        self._tickets = deque()
        self._numbers = itertools.count(1)

    def waiting(self):
        with self.lock:
            return len(self._tickets)

    def can_send(self):
        """Caller holds self.lock. A new top-level run needs a free slot and an empty queue."""
        return self.exec_limit is None or (not self._tickets and self.exec_count() < self.exec_limit)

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
                    if self._tickets[0] == ticket and (self.exec_limit is None or self.exec_count() < self.exec_limit):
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
