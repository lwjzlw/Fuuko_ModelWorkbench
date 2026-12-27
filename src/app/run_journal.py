"""Per-run worker journals, so a model run can outlive the backend process.

The backend starts each worker with its event stream (JSON Lines on stdout) redirected to
``<data>/run-journal/<run_id>.jsonl`` instead of a pipe, and tails that file. A small manifest
next to it records which turn the worker belongs to and how to recognise the worker process.

When the backend is restarted for a code update ("handover"), it leaves handover-safe workers
running and writes how far it had read into the manifest. The next backend adopts every journal
whose turn is still pending: it verifies the worker by PID and process creation time, replays
the journal to rebuild the run, keeps tailing while the worker lives and settles the turn as
usual. A worker that finished while no backend was running is settled from its journal too.

Standard library only. Process identity checks are implemented for Windows; elsewhere a
journal can still be settled after the worker exited, but a live worker is not adopted.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess

RUN_ID = re.compile(r'[A-Za-z0-9_-]{1,80}')  # backend run ids are 32 hex digits; tests use readable ones
# Request fields that are large or only meaningful to the process that launched the worker.
# The rest (ids, provider/model, mode, workspace, budgets, delegation settings) is what the
# backend needs to keep handling the worker's events after a restart.
BULKY_KEYS = frozenset({'messages', 'system', 'native_turns', 'turn_context', 'plugin_broker',
                        'auto_handoff_pressure'})


def root(data_dir):
    return Path(data_dir) / 'run-journal'


def paths(data_dir, run_id):
    if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
        raise ValueError('run id 无效。')
    base = root(data_dir)
    return base / (run_id + '.json'), base / (run_id + '.jsonl')


def request_stub(request):
    stub = {}
    for key, value in request.items():
        if key in BULKY_KEYS:
            continue
        try:
            json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            continue
        stub[key] = value
    return stub


def next_input_path(inbox, *, suffix=''):
    """Never reuse an inbox filename: a surviving worker remembers names it has seen."""
    inbox = Path(inbox)
    sequence = max((int(p.name.split('-', 1)[0].split('.', 1)[0])
                    for p in inbox.glob('*.json')
                    if p.name.split('-', 1)[0].split('.', 1)[0].isdigit()), default=0) + 1
    return inbox / (f'{sequence:06d}' + suffix + '.json')


def restore_inputs(inbox, journal, saved=()):
    """Rebuild the host ledger from durable input files, flush controls and worker acknowledgements."""
    inputs = {}
    for item in saved if isinstance(saved, list) else ():
        if isinstance(item, dict) and isinstance(item.get('id'), str):
            inputs[item['id']] = dict(item)
    controls = []
    for path in sorted(Path(inbox).glob('*.json')):
        try:
            item = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if not isinstance(item, dict) or not isinstance(item.get('id'), str):
            continue
        if item.get('kind') == 'flush':
            controls.append(item)
            continue
        if item.get('kind') not in ('note', 'answer') or not isinstance(item.get('text'), str):
            continue
        previous = inputs.get(item['id'], {})
        # Existing handover metadata includes attachments written by older workers' hosts.
        inputs[item['id']] = {**previous, **{key: item[key] for key in
            ('id', 'kind', 'text', 'send_now', 'delivery', 'question_id', 'attachments', 'selections', 'custom', 'skipped', 'edit_id') if key in item},
            'consumed': previous.get('consumed') is True,
            'state': previous.get('state', 'received')}
    for control in controls:
        if control.get('send_now') is True and control.get('input_id') in inputs:
            inputs[control['input_id']].update(send_now=True, delivery='immediate')
    # Read only complete lines: an acknowledgement may be in flight as the new host starts.
    if Path(journal).is_file():
        with open(journal, 'rb') as stream:
            for raw in stream:
                if not raw.endswith(b'\n'):
                    break
                try:
                    event = json.loads(raw)
                except (ValueError, UnicodeError):
                    continue
                if isinstance(event, dict) and event.get('type') == 'input_delivery':
                    for identity in event.get('ids') or ():
                        if isinstance(identity, str) and identity in inputs and not inputs[identity]['consumed']:
                            inputs[identity].update(state=event.get('state') if event.get('state') in ('request_pending', 'delivered') else 'delivered',
                                                    request_seq=event.get('request_seq'))
                if isinstance(event, dict) and event.get('type') == 'input_ack':
                    for identity in event.get('ids') or ():
                        if isinstance(identity, str) and identity in inputs:
                            inputs[identity]['consumed'] = True
                            inputs[identity]['state'] = 'acknowledged'
    return list(inputs.values())


def write_manifest(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.' + os.urandom(4).hex() + '.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    os.replace(temporary, path)


def read_manifest(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get('run_id'), str) or not RUN_ID.fullmatch(data['run_id']):
        return None
    if not all(isinstance(data.get(key), str) and data[key] for key in ('chat_id', 'message_id')):
        return None
    if not isinstance(data.get('request'), dict):
        return None
    return data


def manifests(data_dir):
    """(manifest_path, manifest) for every readable manifest, oldest first."""
    folder = root(data_dir)
    if not folder.is_dir():
        return []
    found = []
    for path in folder.glob('*.json'):
        data = read_manifest(path)
        if data is not None and path.stem == data['run_id']:
            found.append((path, data))
    found.sort(key=lambda item: item[1].get('created_at') or 0)
    return found


def discard(data_dir, run_id):
    """Remove a settled run's journal and manifest; leftovers are retried at the next startup."""
    for path in paths(data_dir, run_id):
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass


def sweep(data_dir, keep=()):
    """Delete stray journal files (no manifest, or temporary files) not listed in ``keep``."""
    folder = root(data_dir)
    if not folder.is_dir():
        return
    keep = set(keep)
    for path in folder.iterdir():
        if not path.is_file():
            continue
        stem = path.name.split('.', 1)[0]
        if path.suffix == '.tmp' or (stem not in keep and RUN_ID.fullmatch(stem)):
            try:
                path.unlink()
            except OSError:
                pass


# ---------------------------------------------------------------- process identity

def process_started(pid):
    """Creation time of a live process (an opaque integer), or None when it cannot be read."""
    if not isinstance(pid, int) or pid <= 0:
        return None
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            return _creation_time(kernel32, handle)
        finally:
            kernel32.CloseHandle(handle)
    try:
        fields = Path('/proc/' + str(pid) + '/stat').read_text().rsplit(')', 1)[1].split()
        return int(fields[19])
    except (OSError, IndexError, ValueError):
        return None


def _creation_time(kernel32, handle):
    import ctypes
    from ctypes import wintypes
    created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
    if not kernel32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                    ctypes.byref(kernel), ctypes.byref(user)):
        return None
    return (created.dwHighDateTime << 32) | created.dwLowDateTime


class ExitedProcess:
    """Stand-in for a worker that is gone: poll() reports it finished; nothing is ever killed."""

    stdin = stdout = None

    def __init__(self, pid=0):
        self.pid = pid
        self.returncode = 0

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        pass

    def close(self):
        pass


class AdoptedProcess:
    """A worker started by an earlier backend, identified by PID plus creation time.

    Offers the subset of subprocess.Popen the backend uses (pid, poll, wait, kill). The open
    handle pins the process object, so the PID cannot be reused while this object exists.
    """

    stdin = stdout = None

    def __init__(self, pid, started):
        if os.name != 'nt' or not isinstance(pid, int) or pid <= 0 or not isinstance(started, int):
            raise ProcessLookupError(pid)
        import ctypes
        from ctypes import wintypes
        self._kernel32 = kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        # SYNCHRONIZE | PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION
        handle = kernel32.OpenProcess(0x00100000 | 0x0001 | 0x1000, False, pid)
        if not handle:
            raise ProcessLookupError(pid)
        if _creation_time(kernel32, handle) != started:
            kernel32.CloseHandle(handle)
            raise ProcessLookupError(pid)
        self._handle = handle
        self.pid = pid
        self.returncode = None

    def poll(self):
        if self.returncode is None and self._handle:
            if self._kernel32.WaitForSingleObject(self._handle, 0) == 0:
                self._collect()
        return self.returncode

    def _collect(self):
        import ctypes
        from ctypes import wintypes
        code = wintypes.DWORD()
        if self._kernel32.GetExitCodeProcess(self._handle, ctypes.byref(code)):
            self.returncode = int(code.value)
        else:
            self.returncode = 1

    def wait(self, timeout=None):
        if self.returncode is not None or not self._handle:
            return self.returncode
        milliseconds = 0xFFFFFFFF if timeout is None else max(0, int(timeout * 1000))
        if self._kernel32.WaitForSingleObject(self._handle, milliseconds) != 0:
            raise subprocess.TimeoutExpired('worker', timeout)
        self._collect()
        return self.returncode

    def kill(self):
        if self.poll() is None:
            self._kernel32.TerminateProcess(self._handle, 1)

    def close(self):
        if self._handle:
            self._kernel32.CloseHandle(self._handle)
            self._handle = None

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


def attach(manifest):
    """The live worker of a manifest, or an ExitedProcess when it is gone or cannot be verified."""
    try:
        return AdoptedProcess(manifest.get('pid'), manifest.get('started'))
    except (ProcessLookupError, OSError):
        return ExitedProcess(manifest.get('pid') if isinstance(manifest.get('pid'), int) else 0)


# ---------------------------------------------------------------- reading

class Tail:
    """Incremental reader of complete lines; ``offset`` counts bytes of lines already returned."""

    def __init__(self, path, start=0):
        self.handle = open(path, 'rb')
        self.handle.seek(start)
        self.offset = start
        self.buffer = bytearray()

    def read(self, final=False):
        """Read a batch of complete lines and their end offsets; at final EOF also return the last fragment."""
        rows = []
        # The hint batches many small records. An individual line can be any size.
        for line in self.handle.readlines(1 << 20):
            if not line.endswith(b'\n'):
                self.buffer.extend(line)
                continue
            if self.buffer:
                self.buffer.extend(line)
                line = bytes(self.buffer)
                self.buffer.clear()
            self.offset += len(line)
            rows.append((line, self.offset))
        if final and self.buffer:
            line = bytes(self.buffer)
            self.buffer.clear()
            self.offset += len(line)
            rows.append((line, self.offset))
        return rows

    def close(self):
        try:
            self.handle.close()
        except OSError:
            pass


def size(path):
    try:
        return Path(path).stat().st_size
    except OSError:
        return 0
