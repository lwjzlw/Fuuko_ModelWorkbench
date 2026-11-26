"""Advisory cross-process operation leases for cooperating local consumers.

The host supplies the lock path. No machine paths, engine policy or stale-PID
recovery lives here. OS file locks disappear on process exit; lock files remain.
The lease spans the complete operation, including its cleanup/restore phase.
"""
from __future__ import annotations

from contextlib import contextmanager
import errno
import os
from pathlib import Path
import threading
import time


class ResourceBusy(RuntimeError):
    pass


class ResourceCancelled(RuntimeError):
    pass


def _try_lock(handle):
    handle.seek(0)
    try:
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK) or getattr(exc, 'winerror', None) in (32, 33):
            return False
        raise


def _unlock(handle):
    handle.seek(0)
    if os.name == 'nt':
        import msvcrt
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class OperationLock:
    """Non-reentrant threading.Lock-shaped object with OS-backed exclusion.

Release may run in another thread, as it does for a controller's queued job.
The path callback is resolved once per acquisition; release uses that handle.
Construction/status on an absent path do not create directories or files.
"""
    def __init__(self, path):
        self._path = path
        self._local = threading.Lock()
        self._state = threading.Lock()
        self._handle = None

    def _resolve(self):
        return Path(self._path() if callable(self._path) else self._path)

    def acquire(self, blocking=True, timeout=-1):
        if timeout < 0 and timeout != -1:
            raise ValueError('timeout must be non-negative or -1')
        if not blocking and timeout != -1:
            raise ValueError('timeout is not allowed for non-blocking acquisition')
        started = time.monotonic()
        acquired = self._local.acquire(blocking, timeout) if blocking else self._local.acquire(False)
        if not acquired:
            return False
        handle = None
        succeeded = False
        try:
            path = self._resolve()
            path.parent.mkdir(parents=True, exist_ok=True)
            handle = path.open('a+b')
            if os.fstat(handle.fileno()).st_size == 0:
                handle.write(b'0')
                handle.flush()
            while not _try_lock(handle):
                remaining = None if timeout == -1 else timeout - (time.monotonic() - started)
                if not blocking or (remaining is not None and remaining <= 0):
                    return False
                time.sleep(0.05 if remaining is None else min(0.05, remaining))
            with self._state:
                self._handle = handle
            handle = None
            succeeded = True
            return True
        finally:
            if handle is not None:
                handle.close()
            if not succeeded:
                self._local.release()

    def release(self):
        with self._state:
            handle = self._handle
            if handle is None:
                raise RuntimeError('release unlocked operation lock')
            self._handle = None
            try:
                _unlock(handle)
            finally:
                handle.close()
                self._local.release()

    def locked(self):
        if self._local.locked():
            return True
        try:
            with self._resolve().open('r+b') as handle:
                if not _try_lock(handle):
                    return True
                _unlock(handle)
                return False
        except FileNotFoundError:
            return False
        except OSError:
            # An unreadable lock cannot safely be advertised as idle.
            return True

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *_args):
        self.release()


@contextmanager
def resource_lease(lock, *, cancel_event=None, timeout=None):
    """Wait cancellably for a host's resource; always release after cleanup."""
    started = time.monotonic()
    acquired = False
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise ResourceCancelled('任务已取消。')
            acquired = lock.acquire(blocking=False)
            if acquired:
                break
            if timeout is not None and time.monotonic() - started >= timeout:
                raise ResourceBusy('本地 AI 资源正在使用，请稍后重试。')
            if cancel_event is None:
                time.sleep(0.05)
            else:
                cancel_event.wait(0.05)
        if cancel_event is not None and cancel_event.is_set():
            raise ResourceCancelled('任务已取消。')
        yield
    finally:
        if acquired:
            lock.release()
