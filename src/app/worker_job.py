"""Windows worker lifetime across cancellation and backend replacement.

The worker waits for its stdin request before doing work. Assign it before
writing that request. No kill-on-close: the successor opens the same job.
"""
import ctypes as ct
from ctypes import wintypes as w
import re
import threading
import time
import uuid


class _Limits(ct.Structure):
    _fields_ = [('process_time', ct.c_int64), ('job_time', ct.c_int64), ('flags', w.DWORD),
                ('min_working_set', ct.c_size_t), ('max_working_set', ct.c_size_t),
                ('processes', w.DWORD), ('affinity', ct.c_size_t), ('priority', w.DWORD),
                ('scheduling', w.DWORD)]


class _ExtendedLimits(ct.Structure):
    _fields_ = [('basic', _Limits), ('io', ct.c_uint64 * 6), ('memory', ct.c_size_t * 4)]


class _Accounting(ct.Structure):
    _fields_ = [('times', ct.c_int64 * 4), ('faults', w.DWORD), ('total', w.DWORD),
                ('active', w.DWORD), ('terminated', w.DWORD)]


def _api():
    api = ct.WinDLL('kernel32', use_last_error=True)
    api.CreateJobObjectW.restype = api.OpenJobObjectW.restype = w.HANDLE
    api.GetCurrentProcess.restype = w.HANDLE
    return api


def _check(ok):
    if not ok:
        raise ct.WinError(ct.get_last_error())


class WorkerJob:
    def __init__(self, run_id, identity=None):
        self.lock = threading.Lock()
        self.identity = identity or uuid.uuid4().hex
        if not re.fullmatch('[a-f0-9]{32}', self.identity) or not re.fullmatch('[a-zA-Z0-9_-]{1,80}', run_id):
            raise ValueError('Invalid worker job')
        self.name = 'Local\\MW-worker-' + run_id + '-' + self.identity
        api = self.api = _api()
        if identity:
            # JOB_OBJECT_QUERY | JOB_OBJECT_TERMINATE
            self.handle = w.HANDLE(api.OpenJobObjectW(0x000C, False, self.name))
            _check(self.handle)
            return
        self.handle = w.HANDLE(api.CreateJobObjectW(None, self.name))
        _check(self.handle)
        if ct.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            self.close()
            raise FileExistsError('Worker job already exists')
        # Explicit breakaway only, for Launch.pyw starting a replacement backend.
        limits = _ExtendedLimits(basic=_Limits(flags=0x800))
        try:
            _check(api.SetInformationJobObject(self.handle, 9, ct.byref(limits), ct.sizeof(limits)))
        except OSError:
            self.close()
            raise

    def assign(self, process):
        worker = w.HANDLE(int(process._handle))
        _check(self.api.AssignProcessToJobObject(self.handle, worker))
        # Windows removes the name on the last handle close, even while the
        # processes remain associated. Pin it across the gap between hosts.
        # The worker owns this non-inheritable query-only handle until exit.
        remote = w.HANDLE()
        _check(self.api.DuplicateHandle(w.HANDLE(self.api.GetCurrentProcess()), self.handle,
                                        worker, ct.byref(remote), 0x0004, False, 0))

    def contains(self, handle):
        member = w.BOOL()
        _check(self.api.IsProcessInJob(w.HANDLE(int(handle)), self.handle, ct.byref(member)))
        return bool(member.value)

    @classmethod
    def adopt(cls, run_id, identity, process):
        job = cls(run_id, identity)
        try:
            if job.contains(job.api.GetCurrentProcess()) or not job.contains(process._handle):
                raise OSError('Worker job membership mismatch')
        except Exception:
            job.close()
            raise
        return job

    def terminate(self):
        # The wait thread and HTTP handler can observe worker exit together.
        with self.lock:
            if not self.handle:
                return
            info = _Accounting()
            end = time.monotonic() + 3
            requested = False
            while True:
                _check(self.api.QueryInformationJobObject(self.handle, 1, ct.byref(info), ct.sizeof(info), None))
                if not info.active:
                    return
                if not requested:
                    _check(self.api.TerminateJobObject(self.handle, 1))
                    requested = True
                if time.monotonic() >= end:
                    raise TimeoutError('Worker job still active')
                time.sleep(.02)

    def close(self):
        with self.lock:
            if self.handle:
                self.api.CloseHandle(self.handle)
                self.handle = None

    def __del__(self):
        if getattr(self, 'handle', None):
            self.close()
