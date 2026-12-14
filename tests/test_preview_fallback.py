"""Bounded browser retries, asynchronous PNG completion and private process ownership."""
from contextlib import contextmanager
from pathlib import Path
import os
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import plugin_preview as preview


def png_bytes():
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(b'\0\0\0\0')) + chunk(b'IEND', b''))


class PreviewFallbackTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='mw-preview-fallback-test-')
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.png = png_bytes()
        self.clock = 0.0

    def sleep(self, seconds):
        self.clock += seconds

    def render(self, runner, *, sleep=None, browsers=('edge.exe', 'chrome.exe'), boundary=(), seconds=1):
        with patch.object(preview, '_browser_process', runner), \
             patch.object(preview.time, 'monotonic', lambda: self.clock), \
             patch.object(preview.time, 'sleep', sleep or self.sleep):
            return preview._render_screenshot(list(browsers), self.base,
                'https://user:password@example.invalid/private?token=SECRET', list(boundary),
                640, 480, 1000, self.clock + seconds)

    def test_discovery_keeps_configured_order_and_deduplicates(self):
        with patch.object(preview, 'BROWSERS', ('edge.exe', 'missing.exe', 'chrome.exe', 'edge.exe')), \
             patch.object(preview.os.path, 'isfile', lambda value: value != 'missing.exe'):
            self.assertEqual(preview.find_browsers(), ['edge.exe', 'chrome.exe'])
            self.assertEqual(preview.find_browser(), 'edge.exe')

    def test_launcher_exit_waits_for_complete_png_before_cleanup(self):
        calls, closed, files = [], [], []
        @contextmanager
        def runner(command, timeout):
            calls.append(command)
            output = Path(next(value.split('=', 1)[1] for value in command if value.startswith('--screenshot=')))
            files.append(output)
            output.write_bytes(self.png[:33])  # A real PNG header is insufficient.
            try:
                yield subprocess.CompletedProcess(command, 0, b'', b'')
            finally:
                closed.append(self.clock)
        def advance(seconds):
            self.sleep(seconds)
            if self.clock >= .15:
                files[0].write_bytes(self.png)
        raw, attempts = self.render(runner, sleep=advance)
        self.assertEqual(raw, self.png)
        self.assertEqual(len(calls), 1)
        self.assertGreaterEqual(closed[0], .15)
        self.assertEqual(attempts[0]['status'], 'ok')

    def test_missing_output_retries_with_fresh_profile_and_same_read_boundary(self):
        commands, closed = [], []
        boundary = ['--proxy-server=http://127.0.0.1:1234', '--proxy-bypass-list=<-loopback>',
                    '--host-resolver-rules=EXCLUDE 127.0.0.1, MAP * ~NOTFOUND', '--disable-quic']
        @contextmanager
        def runner(command, timeout):
            commands.append(command)
            if command[0] == 'chrome.exe':
                Path(next(value.split('=', 1)[1] for value in command if value.startswith('--screenshot='))).write_bytes(self.png)
            try:
                yield subprocess.CompletedProcess(command, 0, b'', b'')
            finally:
                closed.append(command[0])
        raw, attempts = self.render(runner, boundary=boundary)
        self.assertEqual(raw, self.png)
        self.assertEqual([row['status'] for row in attempts], ['missing_output', 'ok'])
        self.assertEqual(closed, ['edge.exe', 'chrome.exe'])
        self.assertNotEqual(next(value for value in commands[0] if value.startswith('--user-data-dir=')),
                            next(value for value in commands[1] if value.startswith('--user-data-dir=')))
        for command in commands:
            self.assertTrue(all(value in command for value in boundary))

    def test_timeout_shares_one_total_budget_and_still_tries_next_browser(self):
        timeouts = []
        @contextmanager
        def runner(command, timeout):
            timeouts.append(timeout)
            self.clock += timeout
            raise subprocess.TimeoutExpired(command, timeout, output=b'SECRET', stderr=b'https://private/?token=SECRET')
            yield
        with self.assertRaisesRegex(ValueError, 'timeout') as caught:
            self.render(runner, seconds=1)
        self.assertEqual(len(timeouts), 2)
        self.assertAlmostEqual(sum(timeouts), 1)
        self.assertAlmostEqual(self.clock, 1)
        self.assertNotIn('SECRET', str(caught.exception))
        self.assertNotIn('https:', str(caught.exception))

    def test_launch_failure_and_nonzero_exit_are_diagnostic_without_stderr_secrets(self):
        @contextmanager
        def runner(command, timeout):
            if command[0] == 'edge.exe':
                raise OSError(5, 'private path and SECRET')
            yield subprocess.CompletedProcess(command, 7, b'private output', b'https://user:pass@host/?token=SECRET')
        with self.assertRaises(ValueError) as caught:
            self.render(runner)
        message = str(caught.exception)
        self.assertIn('edge.exe:launch_error', message)
        self.assertIn('chrome.exe:exit_nonzero(rc=7', message)
        self.assertIn('stderr_sha256=', message)
        self.assertNotIn('SECRET', message)
        self.assertNotIn('user:pass', message)

    def test_corrupt_png_is_not_attached_and_falls_back(self):
        @contextmanager
        def runner(command, timeout):
            output = Path(next(value.split('=', 1)[1] for value in command if value.startswith('--screenshot=')))
            damaged = self.png[:-1] + bytes([self.png[-1] ^ 1])
            output.write_bytes(damaged if command[0] == 'edge.exe' else self.png)
            yield subprocess.CompletedProcess(command, 0, b'', b'')
        raw, attempts = self.render(runner)
        self.assertEqual(raw, self.png)
        self.assertEqual(attempts[0]['status'], 'incomplete_or_invalid_png')
        self.assertEqual(attempts[1]['status'], 'ok')

    def test_complete_png_above_five_mib_is_returned(self):
        text = b'Comment\x00' + b'x' * (5 * 1024 * 1024)
        chunk = struct.pack('>I', len(text)) + b'tEXt' + text + struct.pack('>I', zlib.crc32(b'tEXt' + text))
        large = self.png[:-12] + chunk + self.png[-12:]
        @contextmanager
        def runner(command, timeout):
            output = Path(next(value.split('=', 1)[1] for value in command if value.startswith('--screenshot=')))
            output.write_bytes(large)
            yield subprocess.CompletedProcess(command, 0, b'', b'')
        raw, attempts = self.render(runner)
        self.assertEqual(raw, large)
        self.assertEqual(len(attempts), 1)
        self.assertEqual(attempts[0]['status'], 'ok')


@unittest.skipUnless(os.name == 'nt', 'Windows private Job ownership')
class PreviewProcessOwnershipTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='mw-preview-process-test-')
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)

    def test_job_configuration_failure_never_starts_browser(self):
        with patch.object(preview, '_BrowserJob', side_effect=OSError(5, 'synthetic job failure')), \
             patch.object(preview.subprocess, 'Popen') as launch:
            with self.assertRaises(OSError):
                with preview._browser_process([sys.executable, '-c', 'pass'], 1):
                    self.fail('must not launch')
        launch.assert_not_called()

    def test_assignment_and_resume_failure_kill_only_suspended_child(self):
        for function, result in [('AssignProcessToJobObject', False), ('ResumeThread', 0xffffffff)]:
            with self.subTest(function=function):
                marker = self.base / function
                job = preview._BrowserJob()
                launched = []
                original = subprocess.Popen
                def launch(*args, **kwargs):
                    process = original(*args, **kwargs)
                    launched.append(process)
                    return process
                with patch.object(preview, '_BrowserJob', return_value=job), \
                     patch.object(job.api, function, return_value=result), \
                     patch.object(preview.subprocess, 'Popen', side_effect=launch):
                    with self.assertRaises(OSError):
                        with preview._browser_process([sys.executable, '-c',
                                'from pathlib import Path;Path(' + repr(str(marker)) + ').write_text("executed")'], 1):
                            self.fail('must not execute suspended child')
                self.assertEqual(len(launched), 1)
                self.assertIsNotNone(launched[0].poll())
                self.assertFalse(marker.exists())

    def test_launcher_exit_retains_job_until_context_closes_and_kills_descendant(self):
        marker = self.base / 'child.pid'
        child = ('import os,time;from pathlib import Path;Path(' + repr(str(marker))
                 + ').write_text(str(os.getpid()));time.sleep(30)')
        parent = ('import subprocess,sys;subprocess.Popen([sys.executable,"-c",' + repr(child)
                  + '],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)')
        unrelated = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(30)'],
            creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            with preview._browser_process([sys.executable, '-c', parent], 5) as completed:
                self.assertEqual(completed.returncode, 0)
                deadline = time.monotonic() + 5
                while not marker.exists() and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertTrue(marker.exists())
                import ctypes
                from ctypes import wintypes
                api = ctypes.WinDLL('kernel32', use_last_error=True)
                api.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
                api.OpenProcess.restype = wintypes.HANDLE
                api.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
                api.WaitForSingleObject.restype = wintypes.DWORD
                api.CloseHandle.argtypes = [wintypes.HANDLE]
                handle = api.OpenProcess(0x00100000, False, int(marker.read_text()))
                self.assertTrue(handle)
                self.assertEqual(api.WaitForSingleObject(handle, 0), 258)
            try:
                self.assertEqual(api.WaitForSingleObject(handle, 2000), 0)
            finally:
                api.CloseHandle(handle)
            self.assertIsNone(unrelated.poll())
        finally:
            unrelated.kill()
            unrelated.wait(timeout=3)

    def test_timeout_terminates_own_process_before_returning(self):
        launched = []
        original = subprocess.Popen
        def launch(*args, **kwargs):
            process = original(*args, **kwargs)
            launched.append(process)
            return process
        with patch.object(preview.subprocess, 'Popen', side_effect=launch):
            with self.assertRaises(subprocess.TimeoutExpired):
                with preview._browser_process([sys.executable, '-c', 'import time;time.sleep(30)'], .15):
                    self.fail('must time out')
        self.assertEqual(len(launched), 1)
        self.assertIsNotNone(launched[0].poll())


if __name__ == '__main__':
    unittest.main()
