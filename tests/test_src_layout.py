"""Source layout since 0.6.46: entry scripts at the root, every other module under src/<group>/ (see mw_paths.py)."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402

ENTRY = {'server', 'worker', 'mw', 'start', 'cli_session', 'status_tool', 'status_archive', 'mw_paths',
         'mw_toolbox_mcp'}  # stdio MCP launched by path (2026-12-09)
try:
    import local_plugins
    ENTRY |= set(getattr(local_plugins, 'ENTRY_SCRIPTS', ()))
except ImportError:
    pass


class SourceLayoutTests(unittest.TestCase):
    def test_root_holds_only_entry_scripts(self):
        for path in ROOT.glob('*.py'):
            if path.stem in ENTRY:
                continue
            # Transition shims are forwarding files; the backend removes them after its first start.
            self.assertTrue(mw_paths.is_shim(path), path.name + ' belongs under src/<group>/')
            self.assertIsNotNone(mw_paths.module_file(path.stem), path.name + ' forwards to a missing module')

    def test_module_names_are_unique_and_parse(self):
        seen = {}
        for folder in mw_paths.folders():
            self.assertTrue(folder.is_dir(), folder)
            for path in folder.glob('*.py'):
                self.assertNotIn(path.stem, seen, f'{path} and {seen.get(path.stem)} share a module name')
                self.assertNotIn(path.stem, ENTRY)
                seen[path.stem] = path
                compile(path.read_bytes().decode('utf-8-sig'), str(path), 'exec')
        self.assertGreater(len(seen), 100)
        self.assertEqual(mw_paths.module_file('store'), ROOT / 'src' / 'app' / 'store.py')
        self.assertEqual(mw_paths.module_file('server'), ROOT / 'server.py')

    def test_shim_cleanup_removes_only_marked_forwarders(self):
        with tempfile.TemporaryDirectory(prefix='src-layout-') as temp:
            root = Path(temp)
            shutil.copy2(ROOT / 'mw_paths.py', root / 'mw_paths.py')
            (root / 'src' / 'app').mkdir(parents=True)
            (root / 'src' / 'app' / 'moved.py').write_text('VALUE = 1\n', encoding='utf-8')
            (root / 'moved.py').write_text(mw_paths.SHIM_MARK + '\n"""forwarder"""\n', encoding='utf-8')
            (root / 'orphan.py').write_text(mw_paths.SHIM_MARK + '\n', encoding='utf-8')  # no module behind it: kept
            (root / 'entry.py').write_text('print(1)\n', encoding='utf-8')
            result = subprocess.run([sys.executable, '-B', '-c', 'import mw_paths, json; print(json.dumps(mw_paths.remove_transition_shims()))'],
                                    cwd=root, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), '["moved.py"]')
            self.assertEqual(sorted(p.name for p in root.glob('*.py')), ['entry.py', 'mw_paths.py', 'orphan.py'])

    def test_worker_guard_reads_real_modules_not_shims(self):
        import worker_guard
        modules, broken = worker_guard.local_modules(ROOT)
        self.assertEqual(broken, [])
        self.assertIn('transport.py', modules)
        self.assertIn('native_tools.py', modules)
        self.assertFalse(modules['transport.py'].startswith(b'# mw-transition-shim'))
        self.assertEqual(worker_guard.module_path(ROOT, 'transport.py'), ROOT / 'src' / 'app' / 'transport.py')

    def test_backend_staleness_covers_src(self):
        import server
        self.assertIn('store.py', server.STARTUP_CODE)
        self.assertIn('server.py', server.STARTUP_CODE)
        import store  # noqa: F401  (loaded from src/app)
        with patch.dict(server.STARTUP_CODE, {'store.py': -1}):
            self.assertTrue(server.backend_stale())


if __name__ == '__main__':
    unittest.main()
