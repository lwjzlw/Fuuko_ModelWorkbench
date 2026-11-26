"""Keep only our gateway and outbound SSH tunnel alive; never poll MW conversations."""
from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import shlex
import signal
import subprocess
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import remote_paths  # noqa: E402
STATE = remote_paths.state_dir()
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
LEASE_SECONDS = 75
WRITE_TIMEOUT = 10

# ServerAlive only detects a dead server at the client. A network change can
# leave the old server-side forwarding socket alive, blocking every reconnect.
# Run this lease inside ONLY this SSH session; no server files/config are changed.
# Merely exiting the command is insufficient when the client cannot acknowledge
# channel closure. Verify our own same-user sshd parent before closing it.
REMOTE_LEASE = '''import os, select, signal, sys
from pathlib import Path
parent = os.getppid()
proc = Path('/proc') / str(parent)
uid = os.getuid()
def identity():
    if os.getppid() != parent or proc.stat().st_uid != uid:
        return None
    if (proc / 'comm').read_text().strip() != 'sshd':
        return None
    return (proc / 'stat').read_text().split(') ', 1)[1].split()[19]
initial = identity()
if initial is None:
    raise SystemExit(1)
try:
    while select.select([sys.stdin], [], [], float(sys.argv[1]))[0]:
        if not os.read(0, 64):
            break
finally:
    try:
        if identity() == initial:
            os.kill(parent, signal.SIGTERM)
    except (OSError, ValueError, IndexError):
        pass
'''


def tunnel_command(port=18767, lease_seconds=LEASE_SECONDS):
    return [str(Path(os.environ.get('WINDIR', 'C:/Windows')) / 'System32/OpenSSH/ssh.exe'),
            '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
            '-o', 'ConnectTimeout=15', '-o', 'ServerAliveInterval=20',
            '-o', 'ServerAliveCountMax=3', '-o', 'ExitOnForwardFailure=yes',
            '-R', f'127.0.0.1:{port}:127.0.0.1:18767', remote_paths.ssh_host(),
            'exec python3 -u -c ' + shlex.quote(REMOTE_LEASE) + ' ' + str(lease_seconds)]


def stop_child(proc):
    """End our child before closing its unbuffered pipe, unblocking any writer."""
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
    if proc.stdin is not None:
        try:
            proc.stdin.close()
        except OSError:
            pass


class TunnelLeaseWriter:
    """One writer for the supervisor lifetime; the control loop never writes."""
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.pending = None
        self.failed = False
        self.done = threading.Event()
        self.requests = queue.Queue(maxsize=1)
        self.thread = threading.Thread(target=self._write, name='mw-tunnel-lease', daemon=True)
        self.thread.start()

    def _write(self):
        while True:
            proc = self.requests.get()
            if proc is None:
                return
            try:
                if proc.poll() is not None or proc.stdin.write(b'.') != 1:
                    raise OSError('Tunnel lease write failed')
            except (OSError, ValueError):
                self.failed = True
            finally:
                self.done.set()

    def renew(self, proc):
        if self.pending is not None:
            previous, started = self.pending
            if self.done.is_set():
                self.pending = None
                if self.failed:
                    stop_child(previous)
            elif self.clock() - started >= WRITE_TIMEOUT:
                stop_child(previous)
                # Do not queue another write until the old one actually exits.
                # Even an unexpected stream failure cannot accumulate workers.
                return False
            else:
                return True
        if proc.poll() is not None:
            return False
        self.pending = (proc, self.clock())
        self.failed = False
        self.done.clear()
        self.requests.put_nowait(proc)
        return True

    def close(self):
        if self.pending is not None:
            stop_child(self.pending[0])
            self.done.wait(timeout=1)
        try:
            self.requests.put_nowait(None)
        except queue.Full:
            pass
        self.thread.join(timeout=1)


def main():
    STATE.mkdir(parents=True, exist_ok=True)
    lock = (STATE / 'supervisor.lock').open('a+b')
    if os.name == 'nt':
        import msvcrt
        lock.seek(0)
        if not lock.read(1):
            lock.write(b'0')
            lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return
    children = {}
    lease_writer = TunnelLeaseWriter()
    commands = {
        'gateway': [sys.executable, str(HERE / 'gateway.py'), '--state-dir', str(STATE)],
        'tunnel': tunnel_command(),
    }
    (STATE / 'stop.request').unlink(missing_ok=True)
    try:
        while not (STATE / 'stop.request').exists():
            for name, command in commands.items():
                if name not in children or children[name].poll() is not None:
                    old = children.get(name)
                    if old is not None:
                        stop_child(old)
                    # Discard SSH diagnostics: never collect unrelated host/account information.
                    children[name] = subprocess.Popen(command, cwd=HERE.parent,
                                                      stdin=subprocess.PIPE if name == 'tunnel' else subprocess.DEVNULL,
                                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                                      creationflags=NO_WINDOW, bufsize=0)
            lease_writer.renew(children['tunnel'])
            status = {'supervisor_pid': os.getpid(), 'updated': time.time(),
                      'children': {name: {'pid': proc.pid, 'running': proc.poll() is None}
                                   for name, proc in children.items()}}
            temporary = STATE / 'supervisor-status.tmp'
            temporary.write_text(json.dumps(status), encoding='utf-8')
            os.replace(temporary, STATE / 'supervisor-status.json')
            time.sleep(5)
    finally:
        lease_writer.close()
        for proc in children.values():
            stop_child(proc)
        (STATE / 'supervisor-status.json').write_text(json.dumps({
            'supervisor_pid': os.getpid(), 'updated': time.time(), 'stopped': True,
            'children': {name: {'pid': proc.pid, 'running': False} for name, proc in children.items()}
        }), encoding='utf-8')
        lock.close()


if __name__ == '__main__':
    main()
