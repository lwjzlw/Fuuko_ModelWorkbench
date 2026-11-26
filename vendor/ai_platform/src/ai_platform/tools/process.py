"""Shared bounded process ownership; explicit launches only, no application state."""
from __future__ import annotations
import io, os, re, subprocess, threading, time
from ai_platform.contracts.tools import ToolError
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0

def kill_tree(pid):
    """Kill only the named child and its descendants, never a global image name."""
    if os.name == 'nt':
        subprocess.run(['taskkill.exe', '/PID', str(int(pid)), '/T', '/F'],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=15, creationflags=NO_WINDOW)
    else:
        # Test portability only; production uses native Windows process trees.
        import signal
        try:
            os.kill(int(pid), signal.SIGKILL)
        except ProcessLookupError:
            pass


def _windows_job(process):
    """A lifetime boundary: closing the job kills this command's descendants."""
    if os.name != 'nt':
        return None
    import ctypes
    from ctypes import wintypes
    class Basic(ctypes.Structure):
        _fields_ = [('process_time',ctypes.c_int64),('job_time',ctypes.c_int64),
            ('flags',wintypes.DWORD),('min_ws',ctypes.c_size_t),('max_ws',ctypes.c_size_t),
            ('active',wintypes.DWORD),('affinity',ctypes.c_size_t),('priority',wintypes.DWORD),('scheduling',wintypes.DWORD)]
    class Counters(ctypes.Structure):
        _fields_ = [(name,ctypes.c_uint64) for name in ('read_ops','write_ops','other_ops','read_bytes','write_bytes','other_bytes')]
    class Extended(ctypes.Structure):
        _fields_ = [('basic',Basic),('io',Counters),('process_memory',ctypes.c_size_t),('job_memory',ctypes.c_size_t),
                   ('peak_process_memory',ctypes.c_size_t),('peak_job_memory',ctypes.c_size_t)]
    api = ctypes.WinDLL('kernel32',use_last_error=True)
    api.CreateJobObjectW.argtypes = (ctypes.c_void_p,wintypes.LPCWSTR)
    api.CreateJobObjectW.restype = wintypes.HANDLE
    api.SetInformationJobObject.argtypes = (wintypes.HANDLE,ctypes.c_int,ctypes.c_void_p,wintypes.DWORD)
    api.AssignProcessToJobObject.argtypes = (wintypes.HANDLE,wintypes.HANDLE)
    api.CloseHandle.argtypes = (wintypes.HANDLE,)
    job = api.CreateJobObjectW(None,None)
    limits = Extended()
    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not job or not api.SetInformationJobObject(job,9,ctypes.byref(limits),ctypes.sizeof(limits)) or not api.AssignProcessToJobObject(job,int(process._handle)):
        if job:
            api.CloseHandle(job)
        raise ToolError('process_boundary','无法建立本次命令的 Windows 进程生命周期边界，命令未执行。')
    return lambda: api.CloseHandle(job)


class ManagedProcess:
    """One PowerShell child inside its own Windows job (R03).

    Output is drained on background threads that belong to this worker; the
    job object kills every descendant when closed, so nothing outlives the task.
    run_process waits for it in one call; command sessions poll it in steps.
    """
    def __init__(self, command, *, cwd, script=None, output_limit=65536, capture_limit=0):
        if type(capture_limit) is not int or not 0 <= capture_limit <= 4 * 1024 * 1024:
            raise ValueError('命令输出捕获上限无效。')
        env = os.environ.copy()
        for name in list(env):
            if re.search(r'(?i)(?:api_?key|token|password|secret)', name):
                env.pop(name, None)
        self.process = subprocess.Popen(command, cwd=str(cwd), stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, creationflags=NO_WINDOW)
        try:
            self._close_job = _windows_job(self.process)
        except BaseException:
            kill_tree(self.process.pid)
            raise
        self.started = time.monotonic()
        self.output_limit, self.capture_limit = output_limit, capture_limit
        self.output = {'stdout': bytearray(), 'stderr': bytearray()}
        self.tails = {'stdout': bytearray(), 'stderr': bytearray()}
        self.sizes = {'stdout': 0, 'stderr': 0}
        self.captured = {name: bytearray() for name in self.sizes}
        self.cursor = {name: 0 for name in self.sizes}
        self.eof = {name: False for name in self.sizes}
        self.read_errors = {name: False for name in self.sizes}
        self.lock = threading.Lock()
        self.closed = False
        head_limit = output_limit // 2
        tail_limit = output_limit - head_limit
        def drain(name, stream):
            # Keep the beginning and the end: errors and summaries are usually last.
            try:
                while True:
                    # read1 on real pipes: return what is available now. read(4096)
                    # blocks until 4096 bytes or EOF, hiding progress from polls.
                    part = (stream.read1 if isinstance(stream, io.BufferedReader) else stream.read)(4096)
                    if not part:
                        with self.lock:
                            self.eof[name] = True
                        break
                    with self.lock:
                        self.sizes[name] += len(part)
                        if capture_limit:
                            self.captured[name].extend(part[:max(0, capture_limit - len(self.captured[name]))])
                        room = max(0, head_limit - len(self.output[name]))
                        self.output[name].extend(part[:room])
                        if len(part) > room:
                            self.tails[name].extend(part[room:])
                            if len(self.tails[name]) > tail_limit:
                                del self.tails[name][:len(self.tails[name]) - tail_limit]
            except OSError:
                with self.lock:
                    self.read_errors[name] = True
            finally:
                stream.close()
        self.threads = [threading.Thread(target=drain, args=(name, getattr(self.process, name)), daemon=True)
                        for name in ('stdout', 'stderr')]
        for thread in self.threads:
            thread.start()
        try:
            self.process.stdin.write((script or '').encode('utf-8'))
            self.process.stdin.close()
        except BaseException:
            self.kill()
            self.close()
            raise

    def wait(self, seconds):
        """True once the process has exited; never raises on timeout."""
        try:
            self.process.wait(timeout=max(0, seconds))
            return True
        except subprocess.TimeoutExpired:
            return False

    def kill(self):
        kill_tree(self.process.pid)
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass

    def close(self):
        if self.closed:
            return
        self.closed = True
        if self._close_job:
            self._close_job()
        for thread in self.threads:
            thread.join(timeout=2)

    def read_new(self, limit=16000):
        """Captured output since the previous read; keeps the newest ``limit`` bytes."""
        view = {}
        with self.lock:
            for name in self.captured:
                fresh = bytes(self.captured[name][self.cursor[name]:])
                self.cursor[name] = len(self.captured[name])
                skipped = max(0, len(fresh) - limit)
                view[name] = fresh[skipped:].decode('utf-8', errors='replace')
                if skipped:
                    view[name + '_skipped_bytes'] = skipped
                if self.capture_limit and self.sizes[name] > self.capture_limit:
                    view[name + '_capture_limit_reached'] = True
        return view

    def result(self, timed_out):
        # A descendant holding a pipe can outlive a drain join. Freeze under the
        # same lock and report EOF separately instead of claiming complete output.
        with self.lock:
            heads = {name: bytes(value) for name, value in self.output.items()}
            ends = {name: bytes(value) for name, value in self.tails.items()}
            capture = {name: bytes(value) for name, value in self.captured.items()}
            counts, finished, errors = dict(self.sizes), dict(self.eof), dict(self.read_errors)
        def joined(name):
            dropped = counts[name] - len(heads[name]) - len(ends[name])
            marker = ('\n…[中间省略 '+str(dropped)+' 字节]…\n').encode('utf-8') if dropped > 0 else b''
            return (heads[name] + marker + ends[name]).decode('utf-8', errors='replace')
        result = {'exit_code': self.process.returncode, 'timed_out': timed_out,
                  **{name: joined(name) for name in heads},
                  'truncated': any(size > self.output_limit for size in counts.values())}
        if self.capture_limit:
            result['_captured_output'] = {name: value.decode('utf-8', errors='replace') for name, value in capture.items()}
            result['_capture_info'] = {
                name: {'total_bytes': counts[name], 'captured_bytes': len(capture[name]),
                       'eof': finished[name], 'read_error': errors[name],
                       'limit_reached': counts[name] > self.capture_limit}
                for name in counts}
        return result


def run_process(command, *, cwd, script=None, timeout=120, output_limit=65536, capture_limit=0):
    managed = ManagedProcess(command, cwd=cwd, script=script, output_limit=output_limit,
                             capture_limit=capture_limit)
    timed_out = False
    try:
        if not managed.wait(timeout):
            timed_out = True
            managed.kill()
    except BaseException:
        kill_tree(managed.process.pid)
        raise
    finally:
        managed.close()
    return managed.result(timed_out)


COMMAND_PREFIX = ("$ProgressPreference = 'SilentlyContinue'\n"
                  "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()\n"
                  "$global:LASTEXITCODE = 0\n")

COMMAND_TRAILER = ("$__mwbOk = $?\n"
                   "if ($__mwbOk) { exit 0 }\n"
                   "if ($global:LASTEXITCODE) { exit $global:LASTEXITCODE }\n"
                   "if ($Error.Count -and \"$($Error[0].FullyQualifiedErrorId)\" -like 'NativeCommandError*') { exit 0 }\n"
                   "exit 1\n")

