"""Lease expiry must close only the SSH session that owns the remote command."""
import io
import os
import subprocess
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from mobile_remote import supervisor


class LeaseTests(unittest.TestCase):
    def run_lease(self, *, parents=(91, 91, 91), owners=(1000, 1000),
                  names=('sshd', 'sshd'), starts=('123', '123'), reads=(False,)):
        proc = Mock()
        proc.stat.side_effect = [SimpleNamespace(st_uid=value) for value in owners]
        comm, stat = Mock(), Mock()
        comm.read_text.side_effect = names
        stat.read_text.side_effect = ['91 (sshd) ' + ' '.join(['0'] * 19 + [value]) for value in starts]
        proc.__truediv__ = Mock(side_effect=lambda name: comm if name == 'comm' else stat)
        root = Mock()
        root.__truediv__ = Mock(return_value=proc)
        with patch('pathlib.Path', return_value=root), \
             patch('os.getppid', side_effect=parents), \
             patch('os.getuid', return_value=1000, create=True), \
             patch('os.kill') as kill, \
             patch('os.read', return_value=b'.'), \
             patch('select.select', side_effect=[([0] if value else [], [], []) for value in reads]), \
             patch('sys.argv', ['lease', '75']):
            try:
                exec(supervisor.REMOTE_LEASE, {})
            except SystemExit:
                pass
            return kill.call_args_list

    def test_lease_expiry_terminates_own_verified_session(self):
        calls = self.run_lease()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].args[0], 91)

    def test_heartbeats_renew_until_expiry(self):
        self.assertEqual(len(self.run_lease(reads=(True, True, False))), 1)

    def test_reparented_command_cannot_terminate_old_or_new_parent(self):
        self.assertEqual(self.run_lease(parents=(91, 91, 1)), [])

    def test_changed_owner_command_or_start_time_cannot_be_terminated(self):
        self.assertEqual(self.run_lease(owners=(1000, 0)), [])
        self.assertEqual(self.run_lease(names=('sshd', 'python')), [])
        self.assertEqual(self.run_lease(starts=('123', '124')), [])

    def test_unknown_initial_parent_is_rejected(self):
        self.assertEqual(self.run_lease(names=('bash',)), [])

    def test_disappearing_parent_cannot_be_signalled(self):
        self.assertEqual(self.run_lease(names=('sshd', OSError('gone'))), [])

    def test_local_renewal_and_broken_pipe(self):
        proc = Mock()
        proc.poll.return_value = None
        proc.stdin = io.BytesIO()
        writer = supervisor.TunnelLeaseWriter()
        try:
            self.assertTrue(writer.renew(proc))
            self.assertTrue(writer.done.wait(1))
            self.assertEqual(proc.stdin.getvalue(), b'.')
            proc.stdin.close()
            self.assertTrue(writer.renew(proc))
            self.assertTrue(writer.done.wait(1))
            proc.terminate.side_effect = lambda: setattr(proc.poll, 'return_value', 1)
            self.assertFalse(writer.renew(proc))
            proc.terminate.assert_called_once_with()
        finally:
            writer.close()

    def test_real_full_pipe_does_not_block_supervision_or_accumulate_writers(self):
        proc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],
                                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, bufsize=0,
                                creationflags=supervisor.NO_WINDOW)
        tick = [0.0]
        writer = supervisor.TunnelLeaseWriter(clock=lambda: tick[0])
        try:
            capacity = 4096
            if os.name != 'nt':
                import fcntl
                capacity = fcntl.fcntl(proc.stdin.fileno(), fcntl.F_GETPIPE_SZ)
            self.assertEqual(proc.stdin.write(b'x' * capacity), capacity)
            self.assertTrue(writer.renew(proc))
            self.assertFalse(writer.done.wait(.1))
            worker = writer.thread
            for _ in range(20):
                started = time.monotonic()
                self.assertTrue(writer.renew(proc))
                self.assertLess(time.monotonic() - started, .1)
                self.assertIs(writer.thread, worker)
            tick[0] = supervisor.WRITE_TIMEOUT + .1
            started = time.monotonic()
            self.assertFalse(writer.renew(proc))
            self.assertLess(time.monotonic() - started, 3)
            self.assertIsNotNone(proc.poll())
            self.assertTrue(writer.done.wait(1))
        finally:
            writer.close()
            supervisor.stop_child(proc)
        self.assertFalse(worker.is_alive())

    def test_shutdown_ends_child_before_closing_its_pipe(self):
        operations = []
        proc = Mock()
        proc.poll.return_value = None
        proc.terminate.side_effect = lambda: operations.append('terminate')
        proc.wait.side_effect = lambda **kwargs: operations.append('wait')
        proc.stdin.close.side_effect = lambda: operations.append('close')
        supervisor.stop_child(proc)
        self.assertEqual(operations, ['terminate', 'wait', 'close'])

    def test_tunnel_uses_remote_session_without_shared_server_configuration(self):
        command = supervisor.tunnel_command()
        self.assertNotIn('-N', command)
        self.assertIn('127.0.0.1:18767:127.0.0.1:18767', command)
        self.assertTrue(command[-1].startswith('exec python3 -u -c '))
        self.assertTrue(command[-1].endswith(' 75'))


if __name__ == '__main__':
    unittest.main()
