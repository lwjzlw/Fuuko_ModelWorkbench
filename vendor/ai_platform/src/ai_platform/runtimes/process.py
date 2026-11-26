"""Bounded pipe draining and lifecycle for one explicitly launched child.

The caller owns the executable, arguments, environment, resource lease and all
message policy. Termination covers the direct child only, not independently
spawned descendants. This module never discovers, retries or kills other jobs.
"""
from __future__ import annotations

import math
import os
import subprocess
import time


class ProcessCancelled(RuntimeError):
    pass


class ProcessTimeout(RuntimeError):
    pass


def _stop(process):
    if process.poll() is not None:
        process.wait()
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def run(command, *, cwd=None, env=None, cancel_event=None, timeout=1800,
        on_stdout=None, on_stderr=None, merge_stderr=False, popen=None,
        clock=None, creationflags=None):
    """Drain both pipes through EOF, enforce a wall deadline and reap the child.

    Callbacks receive bounded chunks on the calling thread. Nonblocking reads
    also bound cleanup when a descendant inherits a pipe after the direct child
    exits. Exceptions cancel only the direct child and propagate after cleanup.
    Requires Python 3.12+ for nonblocking Windows pipes. No shell or replay.
    """
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError('timeout must be a finite positive number')
    if cancel_event is not None and cancel_event.is_set():
        raise ProcessCancelled('任务已取消')
    popen = subprocess.Popen if popen is None else popen
    clock = time.monotonic if clock is None else clock
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if creationflags is None else creationflags
    process = popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT if merge_stderr else subprocess.PIPE,
                    bufsize=0, creationflags=flags)
    streams = [('stdout', process.stdout)]
    if not merge_stderr:
        streams.append(('stderr', process.stderr))
    deadline = clock() + timeout
    try:
        descriptors = [(name, stream.fileno()) for name, stream in streams]
        for _name, descriptor in descriptors:
            # No thread can retain a blocking read while finally closes a pipe.
            os.set_blocking(descriptor, False)
        completed = set()
        while len(completed) < len(streams) or process.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                raise ProcessCancelled('任务已取消')
            if clock() >= deadline:
                raise ProcessTimeout('子进程执行超时')
            progressed = False
            for name, descriptor in descriptors:
                if name in completed:
                    continue
                try:
                    value = os.read(descriptor, 4096)
                except BlockingIOError:
                    continue
                except OSError as exc:
                    raise RuntimeError('子进程输出读取失败') from exc
                progressed = True
                if not value:
                    completed.add(name)
                    continue
                callback = on_stdout if name == 'stdout' else on_stderr
                if callback is not None:
                    callback(value)
            if not progressed:
                if cancel_event is not None:
                    cancel_event.wait(.01)
                else:
                    time.sleep(.01)
        return process.wait()
    finally:
        try:
            _stop(process)
        finally:
            for _name, stream in streams:
                if stream is not None:
                    stream.close()
