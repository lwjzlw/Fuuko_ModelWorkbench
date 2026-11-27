"""Real local bridge calls and host boundaries; no network or model requests."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import plugin_dsh
from native_tools import ToolError


class DshPackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mw-dsh-pack-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.data = self.root / 'data'
        self.data.mkdir()
        self.native = SimpleNamespace(mode='full', data=self.data, run_id='synthetic')
        self.entry = self.root / 'entry.ts'
        self.entry.write_bytes((ROOT / 'dsh_bridge/fixtures/pure-text-tools/src/index.ts').read_bytes())
        self.row = {'id': 'fixture', 'entry': str(self.entry),
                    'sha256': hashlib.sha256(self.entry.read_bytes()).hexdigest(),
                    'reviewed_by': 'synthetic test', 'enabled': True}

    def register(self, row=None):
        (self.data / 'dsh_plugins.json').write_text(json.dumps(
            {'version': 1, 'plugins': [row or self.row]}), encoding='utf-8')

    def call(self, tool='word_count', arguments=None, **kw):
        return plugin_dsh.call(self.native, 'dsh_call', {
            'plugin': 'fixture', 'tool': tool,
            'arguments': arguments if arguments is not None else {'text': 'one two two', 'unique': True}, **kw})

    def test_empty_catalog_does_not_load_code(self):
        with patch('dsh_compat.BridgeClient') as bridge:
            result = plugin_dsh.call(self.native, 'dsh_catalog', {})
            self.assertEqual(result['plugins'], [])
            self.assertFalse(result['runtime_verified'])
            self.assertEqual(result['integrity_scope'], 'entry_only')
            self.assertFalse(result['dependency_integrity_verified'])
            bridge.assert_not_called()

    def test_unknown_disabled_changed_and_read_mode_fail_before_spawn(self):
        with patch('dsh_compat.BridgeClient') as bridge:
            with self.assertRaises(ToolError): self.call()
            self.row['enabled'] = False
            self.register()
            with self.assertRaises(ToolError): self.call()
            self.row['enabled'] = True
            self.register()
            self.entry.write_text('// changed', encoding='utf-8')
            with self.assertRaises(ToolError) as caught: self.call()
            self.assertEqual(caught.exception.code, 'dsh_changed')
            self.native.mode = 'read'
            with self.assertRaises(ToolError): plugin_dsh.call(self.native, 'dsh_catalog', {})
            bridge.assert_not_called()

    def test_invalid_registry_and_bounds(self):
        self.register()
        for key, value in [('entry', '../escape.ts'), ('sha256', 'bad'), ('enabled', 1), ('reviewed_by', '')]:
            with self.subTest(key=key):
                self.register(dict(self.row, **{key: value}))
                with self.assertRaises(ToolError): self.call()
        self.register()
        for seconds in (0, 121, True):
            with self.subTest(seconds=seconds), self.assertRaises(ToolError): self.call(timeout_seconds=seconds)

    @unittest.skipUnless(sys.platform == 'win32', 'Windows junction test')
    def test_ancestor_junction_refused(self):
        actual = self.root / 'actual'; actual.mkdir()
        entry = actual / 'entry.ts'; entry.write_bytes(self.entry.read_bytes())
        link = self.root / 'junction'
        subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(actual)],
                       check=True, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        self.addCleanup(lambda: link.rmdir() if link.exists() else None)
        self.row['entry'] = str(link / 'entry.ts'); self.register()
        with patch('dsh_compat.BridgeClient') as bridge, self.assertRaises(ToolError): self.call()
        bridge.assert_not_called()

    def test_precancelled_does_not_spawn(self):
        self.register()
        inbox = self.data / 'run-inbox/synthetic'; inbox.mkdir(parents=True)
        (inbox / 'cancel').touch()
        with patch('dsh_compat.BridgeClient') as bridge, self.assertRaises(ToolError) as caught: self.call()
        self.assertEqual(caught.exception.code, 'cancelled')
        bridge.assert_not_called()

    def test_cancel_during_bridge_start_does_not_import_plugin(self):
        self.register()
        bridge = MagicMock()
        bridge.__enter__.return_value = bridge
        def create(**_):
            inbox = self.data / 'run-inbox/synthetic'; inbox.mkdir(parents=True)
            (inbox / 'cancel').touch()
            return bridge
        with patch('dsh_compat.BridgeClient', side_effect=create), self.assertRaises(ToolError) as caught:
            self.call()
        self.assertEqual(caught.exception.code, 'cancelled')
        bridge.load.assert_not_called()
        bridge.__exit__.assert_called_once()

    def test_load_warnings_retained_and_unconfirmed_exit_not_success(self):
        self.register()
        bridge = MagicMock()
        bridge.__enter__.return_value = bridge
        bridge.proc.poll.return_value = 0
        bridge.load.return_value = {'warnings': ['unsupported settings; DEFAULT_CONFIG used'], 'net_mode': 'live'}
        bridge.call.return_value = {'value': 3}
        with patch('dsh_compat.BridgeClient', return_value=bridge):
            result = self.call()
            self.assertEqual(result['load'], bridge.load.return_value)
            self.assertEqual(result['integrity_scope'], 'entry_only')
            bridge.proc.poll.return_value = None
            with self.assertRaises(ToolError) as caught: self.call()
            self.assertEqual(caught.exception.code, 'dsh_stop_unconfirmed')

    def test_registry_read_race_and_unknown_error_code_are_redacted(self):
        import dsh_compat
        self.register()
        with patch.object(Path, 'read_bytes', side_effect=OSError('PRIVATE_SENTINEL')):
            with self.assertRaises(ToolError) as caught: self.call()
        self.assertNotIn('PRIVATE_SENTINEL', str(caught.exception))
        with patch('dsh_compat.BridgeClient', side_effect=dsh_compat.BridgeError('private_sentinel', 'PRIVATE_SENTINEL')):
            with self.assertRaises(ToolError) as caught: self.call()
        self.assertEqual(caught.exception.code, 'dsh_bridge_error')
        self.assertNotIn('sentinel', str(caught.exception).lower())

    def assert_child_stopped(self, pid):
        if os.name == 'nt':
            import ctypes
            from ctypes import wintypes
            kernel = ctypes.WinDLL('kernel32', use_last_error=True)
            kernel.OpenProcess.restype = wintypes.HANDLE
            handle = kernel.OpenProcess(0x1000 | 0x0001, False, pid)
            if not handle:
                return
            try:
                code = wintypes.DWORD()
                self.assertTrue(kernel.GetExitCodeProcess(wintypes.HANDLE(handle), ctypes.byref(code)))
                running = code.value == 259
                if running:  # Bound cleanup to this synthetic plugin's own child.
                    kernel.TerminateProcess(wintypes.HANDLE(handle), 137)
                self.assertFalse(running, 'plugin child survived adapter cleanup')
            finally:
                kernel.CloseHandle(wintypes.HANDLE(handle))
        else:
            try: os.kill(pid, 0)
            except ProcessLookupError: return
            os.kill(pid, 9)
            self.fail('plugin child survived adapter cleanup')

    @unittest.skipUnless(shutil.which('node'), 'Node required')
    def test_real_child_tree_cleanup_after_success_and_run_inbox_cancel(self):
        self.entry = self.root / 'child.mjs'
        self.entry.write_text('''
import { spawn } from 'node:child_process';
import { writeFileSync } from 'node:fs';
import { defineTool } from '@deepseek-ai/dsh-tools';
export const inject = ['tools'];
export function apply(ctx) {
  ctx.tools.register(defineTool({ name: 'child', parameters: {
    pidfile: { type: 'string', required: true }, wait: { type: 'boolean', required: true }
  }, output: { schema: { type: 'integer' } }, async execute(args) {
    const child = spawn(process.execPath, ['-e', 'setInterval(()=>{},1000)'], {stdio:'ignore', windowsHide:true});
    writeFileSync(args.pidfile, String(child.pid));
    if (args.wait) await new Promise(()=>{});
    return child.pid;
  }}));
}
''', encoding='utf-8')
        self.row.update(entry=str(self.entry), sha256=hashlib.sha256(self.entry.read_bytes()).hexdigest())
        self.register()
        marker = self.root / 'child.pid'
        result = self.call('child', {'pidfile': str(marker), 'wait': False})
        self.assert_child_stopped(result['result']['value'])
        marker.unlink()
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.call, 'child', {'pidfile': str(marker), 'wait': True}, timeout_seconds=10)
            deadline = time.monotonic() + 8
            while not marker.exists() and time.monotonic() < deadline: time.sleep(.02)
            self.assertTrue(marker.exists(), 'plugin did not reach execute')
            pid = int(marker.read_text())
            inbox = self.data / 'run-inbox/synthetic'; inbox.mkdir(parents=True)
            (inbox / 'cancel').touch()
            try:
                with self.assertRaises(ToolError) as caught: future.result(timeout=15)
                self.assertEqual(caught.exception.code, 'cancelled')
            finally:
                self.assert_child_stopped(pid)

    @unittest.skipUnless(shutil.which('node'), 'Node required')
    def test_real_describe_call_validation_error_and_error_redaction(self):
        self.register()
        result = plugin_dsh.call(self.native, 'dsh_describe', {'plugin': 'fixture'})
        self.assertIn('word_count', str(result['result']))
        result = self.call()
        self.assertIn('"words": 2', json.dumps(result))
        with self.assertRaises(ToolError) as caught: self.call(arguments={'text': 3})
        self.assertEqual(caught.exception.code, 'dsh_invalid_arguments')
        with self.assertRaises(ToolError) as caught: self.call('fail', {'message': 'PRIVATE_SENTINEL'})
        self.assertNotIn('PRIVATE_SENTINEL', str(caught.exception))

    @unittest.skipUnless(shutil.which('node'), 'Node required')
    def test_real_call_cancel_and_timeout_cleanup(self):
        import dsh_compat
        self.register(); made = []
        original = dsh_compat.BridgeClient
        def create(*args, **kwargs):
            bridge = original(*args, **kwargs); made.append(bridge); return bridge
        with patch('dsh_compat.BridgeClient', side_effect=create):
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(self.call, 'sleep_ms', {'ms': 30000})
                deadline = time.monotonic() + 10
                while not made and time.monotonic() < deadline: time.sleep(.02)
                self.assertTrue(made)
                inbox = self.data / 'run-inbox/synthetic'; inbox.mkdir(parents=True)
                (inbox / 'cancel').touch()
                with self.assertRaises(ToolError) as caught: future.result(timeout=15)
                self.assertEqual(caught.exception.code, 'cancelled')
                self.assertIsNotNone(made[-1].proc.poll())
                (inbox / 'cancel').unlink()
            with self.assertRaises(ToolError) as caught: self.call('sleep_ms', {'ms': 30000}, timeout_seconds=1)
            self.assertEqual(caught.exception.code, 'dsh_timeout')
            self.assertIsNotNone(made[-1].proc.poll())


if __name__ == '__main__': unittest.main()
