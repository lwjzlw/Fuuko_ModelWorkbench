"""Tests for first-run bootstrap (start.py); never touches user registry or real data dirs."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import start  # noqa: E402


class _FakeWinReg:
    HKEY_CURRENT_USER = object()
    KEY_READ = 1
    KEY_WRITE = 2
    REG_EXPAND_SZ = 2
    REG_SZ = 1

    def __init__(self, initial=None, value_type=2):
        self.value = initial
        self.value_type = value_type
        self.writes = []

    class _KeyCtx:
        def __init__(self, store):
            self.store = store

        def __enter__(self):
            return self.store

        def __exit__(self, *args):
            return False

    def OpenKey(self, hive, subkey, reserved, access):
        return self._KeyCtx(self)

    def QueryValueEx(self, key, name):
        if self.value is None:
            raise FileNotFoundError(name)
        return self.value, self.value_type

    def SetValueEx(self, key, name, reserved, vtype, value):
        self.value = value
        self.value_type = vtype
        self.writes.append((name, vtype, value))


class StartTests(unittest.TestCase):
    def test_check_environment_on_real_root(self):
        with tempfile.TemporaryDirectory(prefix='mwb-start-check-') as tmp:
            info = start.check_environment(ROOT, data_dir=Path(tmp))
        self.assertTrue(info['ok'])
        self.assertTrue(info['python']['ok'])
        self.assertTrue(info['platform']['ok'])
        self.assertIn('desktop', info)
        self.assertIn('deps', info)
        self.assertIn('cli', info)
        self.assertIn('backend', info)
        self.assertFalse(info['backend']['running'])
        json.dumps(info, ensure_ascii=False)

    def test_resolve_data_dir_reads_local_settings_json(self):
        with tempfile.TemporaryDirectory(prefix='mwb-resolve-data-') as tmp:
            root = Path(tmp)
            (root / 'local_settings.json').write_text(
                json.dumps({'data_dir': str(root / 'custom-data')}),
                encoding='utf-8-sig',
            )
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop('MW_DATA_DIR', None)
                resolved = start._resolve_data_dir(root, None)
            self.assertEqual(resolved, root / 'custom-data')

    def test_check_environment_detects_missing_desktop_and_deps(self):
        with tempfile.TemporaryDirectory(prefix='mwb-start-empty-') as tmp:
            root = Path(tmp) / 'mw'
            root.mkdir()
            (root / 'local_settings.py').write_text((mw_paths.module_file('local_settings')).read_text(encoding='utf-8'), encoding='utf-8')
            (root / 'ai_platform_bridge.py').write_text((mw_paths.module_file('ai_platform_bridge')).read_text(encoding='utf-8'), encoding='utf-8')
            (root / 'mw.py').write_text((ROOT / 'mw.py').read_text(encoding='utf-8'), encoding='utf-8')
            # Copy verified ai_platform snapshot so platform check succeeds in isolated root.
            import ai_platform_bridge
            src_root = ai_platform_bridge.platform_root(ROOT)
            for fname in ai_platform_bridge.platform_snapshot(ROOT):
                p = Path(fname)
                dst = root / 'vendor' / 'ai_platform' / p.relative_to(src_root)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, dst)
            with patch.object(start.importlib.util, 'find_spec', return_value=None), \
                 patch.object(start, '_find_mw_on_path', return_value=None):
                info = start.check_environment(root, data_dir=Path(tmp) / 'data')
            self.assertTrue(info['ok'])
            self.assertTrue(info['platform']['ok'])
            self.assertFalse(info['desktop']['built'])
            self.assertEqual(set(info['desktop']['missing']), set(start.REQUIRED_DESKTOP))
            self.assertFalse(info['deps']['office'])
            self.assertFalse(info['deps']['terminal'])
            self.assertFalse(info['deps']['semantic'])
            self.assertFalse(info['cli']['mw_on_path'])

    def test_build_desktop_skips_when_complete_and_runs_when_missing(self):
        with tempfile.TemporaryDirectory(prefix='mwb-build-') as tmp:
            root = Path(tmp)
            bin_dir = root / 'desktop' / 'bin'
            bin_dir.mkdir(parents=True)
            for name in start.REQUIRED_DESKTOP:
                (bin_dir / name).write_bytes(b'ok')
            with patch.object(start.subprocess, 'run') as run:
                res = start.build_desktop(root)
            run.assert_not_called()
            self.assertTrue(res['skipped'])

            (bin_dir / 'ModelWorkbench.exe').unlink()
            for script in start.DESKTOP_BUILD_SCRIPTS:
                (root / 'desktop' / script).write_text('# stub', encoding='utf-8')

            def fake_run(cmd, **kwargs):
                (bin_dir / 'ModelWorkbench.exe').write_bytes(b'rebuilt')
                return MagicMock(returncode=0, stdout='', stderr='')

            fake_csc = root / 'csc.exe'
            fake_csc.write_bytes(b'csc')
            with patch.object(start, '_csc_path', return_value=fake_csc), \
                 patch.object(start.subprocess, 'run', side_effect=fake_run) as run:
                res = start.build_desktop(root)
            self.assertFalse(res['skipped'])
            self.assertEqual(res['ran_scripts'], list(start.DESKTOP_BUILD_SCRIPTS))
            self.assertEqual(run.call_count, 3)

    def test_install_deps_passes_isolated_pip_flags_and_skips_when_installed(self):
        with tempfile.TemporaryDirectory(prefix='mwb-deps-') as tmp:
            root = Path(tmp)
            (root / 'office_ops.py').write_text('# stub', encoding='utf-8')
            calls = []

            def fake_run(cmd, **kwargs):
                calls.append(cmd)
                target = Path(cmd[cmd.index('--target') + 1])
                if target.name == 'office':
                    for sub in ('docx', 'pptx', 'lxml', 'PIL'):
                        (target / sub).mkdir(parents=True, exist_ok=True)
                elif target.name == 'terminal':
                    (target / 'winpty').mkdir(parents=True, exist_ok=True)
                return MagicMock(returncode=0, stdout='', stderr='')

            with patch.object(start.importlib.util, 'find_spec', return_value=None), \
                 patch.object(start.subprocess, 'run', side_effect=fake_run):
                first = start.install_deps(root)
                second = start.install_deps(root)
            self.assertEqual(first, {'office': 'installed', 'terminal': 'installed'})
            self.assertEqual(second, {'office': 'skipped', 'terminal': 'skipped'})
            self.assertEqual(len(calls), 2)
            for cmd in calls:
                self.assertIn('--no-deps', cmd)
                self.assertIn('--only-binary=:all:', cmd)
                self.assertIn('--no-compile', cmd)
                self.assertIn('--target', cmd)

    @unittest.skipUnless(os.name == 'nt', 'Windows registry path registration')
    def test_install_cli_path_is_idempotent_and_case_insensitive(self):
        with tempfile.TemporaryDirectory(prefix='mwb-path-') as tmp:
            target = Path(tmp) / 'ModelWorkbench'
            target.mkdir()
            fake_reg = _FakeWinReg('C:\\Tools\\bin;D:\\Other\\')
            with patch.object(start, 'winreg', fake_reg), \
                 patch.object(start.ctypes.windll.user32, 'SendMessageTimeoutW', return_value=1):
                added = start.install_cli_path(target)
                self.assertTrue(added['added'])
                self.assertIn(str(target.resolve()), fake_reg.value)
                # Repeating with trailing backslash or different casing must not duplicate.
                fake_reg.value = fake_reg.value.lower() + '\\'
                again = start.install_cli_path(target)
                self.assertFalse(again['added'])
                self.assertTrue(again['already_present'])
                self.assertEqual(len(fake_reg.writes), 1)

    def test_main_serve_json_returns_zero_without_launching_gui(self):
        fake_client = MagicMock()
        fake_client.connect.return_value = {'ok': True, 'version': '0.6.45', 'stale': False, 'busy': False}
        fake_client._probe.return_value = (None, fake_client.connect.return_value)
        with tempfile.TemporaryDirectory(prefix='mwb-serve-') as tmp, \
             patch('mw.Client', return_value=fake_client), \
             patch.object(start, 'launch_gui') as launch:
            from io import StringIO
            buf = StringIO()
            with patch('sys.stdout', buf):
                code = start.main(['--serve', '--data-dir', tmp, '--json'])
        self.assertEqual(code, 0)
        launch.assert_not_called()
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload['ok'])
        self.assertTrue(payload['actions']['backend']['running'])

    def test_find_mw_on_path_ignores_cwd_when_not_in_path(self):
        with tempfile.TemporaryDirectory(prefix='mwb-cwd-mw-') as tmp:
            cwd_dir = Path(tmp)
            (cwd_dir / 'mw.cmd').write_text('@echo off\r\n', encoding='utf-8')
            old_cwd = os.getcwd()
            try:
                os.chdir(cwd_dir)
                with patch.dict(os.environ, {'PATH': str(cwd_dir.parent)}, clear=False):
                    self.assertIsNone(start._find_mw_on_path())
            finally:
                os.chdir(old_cwd)


if __name__ == '__main__':
    unittest.main()
