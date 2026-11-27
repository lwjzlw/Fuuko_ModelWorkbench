"""Shared dependency ownership, integrity and standalone-release checks. No model API."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import ai_platform_bridge as bridge
import worker_guard


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PlatformLoadingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='platform-loading-')
        self.addCleanup(self.temp.cleanup)
        self.app = Path(self.temp.name) / 'app'
        self.vendor = self.app / 'vendor' / 'ai_platform'
        self.app.mkdir()
        source = bridge.platform_root(APP)
        for filename in bridge.platform_snapshot(APP):
            path = Path(filename)
            target = self.vendor / path.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(path.read_bytes())
        (self.app / 'src' / 'app').mkdir(parents=True)
        shutil.copy2(mw_paths.module_file('ai_platform_bridge'), self.app / 'src' / 'app' / 'ai_platform_bridge.py')
        self.manifest = self.vendor / 'manifest.json'
        self.contract = self.vendor / 'src/ai_platform/contracts/tools.py'

    def rewrite_manifest(self, **changes):
        value = json.loads(self.manifest.read_text())
        value.update(changes)
        self.manifest.write_text(json.dumps(value), encoding='utf-8')

    def hash_current(self, path):
        value = json.loads(self.manifest.read_text())
        value['files'][path.relative_to(self.vendor).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
        self.rewrite_manifest(files=value['files'])

    def subprocess_check(self, code):
        return subprocess.run([sys.executable, '-I', '-B', '-c', code, str(self.app)],
                              capture_output=True, text=True, encoding='utf-8', timeout=30)

    def test_vendor_is_complete_and_hash_verified(self):
        sources = bridge.platform_snapshot(self.app)
        self.assertEqual(len(sources), len(bridge.APPROVED_MODULES) + 1 + len(json.loads(self.manifest.read_text())['assets']))
        self.assertIn('ai_platform.providers.native_transport', dict(bridge.APPROVED_MODULES))
        self.assertIn('ai_platform.providers.interactive', dict(bridge.APPROVED_MODULES))
        self.assertTrue(all(Path(p).is_relative_to(self.vendor) for p in sources))

    def test_missing_shared_file_never_falls_back(self):
        self.contract.unlink()
        with self.assertRaises(bridge.PlatformDependencyError):
            bridge.platform_snapshot(self.app)

    def test_corrupt_hash_and_incompatible_version_fail(self):
        self.contract.write_bytes(self.contract.read_bytes() + b'\n# changed\n')
        with self.assertRaises(bridge.PlatformDependencyError):
            bridge.platform_snapshot(self.app)
        self.hash_current(self.contract)
        self.rewrite_manifest(version='99.0.0')
        with self.assertRaises(bridge.PlatformDependencyError):
            bridge.platform_snapshot(self.app)

    def test_syntax_failure_is_detected_even_with_matching_hash(self):
        self.contract.write_text('def broken(:\n', encoding='utf-8')
        self.hash_current(self.contract)
        with self.assertRaises(bridge.PlatformDependencyError):
            bridge.platform_snapshot(self.app)

    def test_unlisted_python_source_is_rejected(self):
        (self.contract.parent / 'unlisted.py').write_text('X = 1\n')
        with self.assertRaises(bridge.PlatformDependencyError):
            bridge.platform_snapshot(self.app)

    def test_package_init_is_part_of_dependency_contract(self):
        (self.contract.parent / '__init__.py').unlink()
        with self.assertRaises(bridge.PlatformDependencyError):
            bridge.platform_snapshot(self.app)

    def test_clean_subprocess_uses_vendor_without_app_imports_or_path_mutation(self):
        result = self.subprocess_check('''
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1] + '/src/app')
import ai_platform_bridge
before = list(sys.path)
p = ai_platform_bridge.load_platform()
from ai_platform.tools.files import FileTools
assert sys.path == before
assert Path(p.__file__).is_relative_to(Path(sys.argv[1]) / 'vendor')
assert not ({'native_tools', 'store', 'server', 'providers', 'llm_core'} & set(sys.modules))
assert ai_platform_bridge.load_platform() is p
print('VENDOR_OK')
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('VENDOR_OK', result.stdout)

    def test_preloaded_unknown_package_is_rejected(self):
        result = self.subprocess_check('''
import sys, types
sys.path.insert(0, sys.argv[1] + '/src/app')
import ai_platform_bridge
sys.modules['ai_platform'] = types.ModuleType('ai_platform')
try:
    ai_platform_bridge.load_platform()
except ai_platform_bridge.PlatformDependencyError:
    print('REJECTED')
else:
    raise AssertionError('foreign module accepted')
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('REJECTED', result.stdout)

    def test_matching_timestamp_pyc_cannot_override_verified_source(self):
        result = self.subprocess_check('''
import sys, os, py_compile
from pathlib import Path
sys.path.insert(0, sys.argv[1] + '/src/app')
import ai_platform_bridge as b
source = Path(sys.argv[1]) / 'vendor/ai_platform/src/ai_platform/tools/files.py'
original = source.read_bytes()
info = source.stat()
poison = original.replace(b'MAX_FILE = 1024 * 1024', b'MAX_FILE = 9999 * 9999', 1)
assert poison != original and len(poison) == len(original)
source.write_bytes(poison)
os.utime(source, ns=(info.st_atime_ns, info.st_mtime_ns))
py_compile.compile(str(source), doraise=True)
source.write_bytes(original)
os.utime(source, ns=(info.st_atime_ns, info.st_mtime_ns))
b.load_platform()
from ai_platform.tools.files import MAX_FILE
assert MAX_FILE == 1048576, MAX_FILE
print('VERIFIED_BYTES_OK')
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('VERIFIED_BYTES_OK', result.stdout)

    def test_execution_uses_captured_bytes_not_later_disk_edits(self):
        result = self.subprocess_check('''
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1] + '/src/app')
import ai_platform_bridge as b
original = b._checked_sources
def replaced(*args, **kwargs):
    checked = original(*args, **kwargs)
    source = Path(sys.argv[1]) / 'vendor/ai_platform/src/ai_platform/tools/files.py'
    source.write_bytes(source.read_bytes().replace(b'MAX_FILE = 1024 * 1024', b'MAX_FILE = 9999 * 9999', 1))
    return checked
b._checked_sources = replaced
b.load_platform()
from ai_platform.tools.files import MAX_FILE
assert MAX_FILE == 1048576, MAX_FILE
print('CAPTURED_BYTES_OK')
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('CAPTURED_BYTES_OK', result.stdout)

    def test_shared_failure_never_restores_or_snapshots_shared_sources(self):
        (self.app / 'worker.py').write_text('from ai_platform_bridge import load_platform\n')
        data = Path(self.temp.name) / 'data'
        guard = worker_guard.WorkerGuard(self.app, data)
        modules, notes = guard.check()
        self.assertEqual(set(modules), {'worker.py', 'ai_platform_bridge.py'})
        guard.remember(modules)
        # Even a legacy-looking snapshot cannot authorize shared-library restore.
        kept = data / 'worker-last-good' / 'files.py'
        kept.write_text('SHOULD_NOT_BE_USED = True\n')
        self.contract.write_text('def broken(:\n', encoding='utf-8')
        self.hash_current(self.contract)
        before = self.contract.read_bytes()
        with self.assertRaises(worker_guard.WorkerGuardError):
            guard.check()
        self.assertEqual(self.contract.read_bytes(), before)
        self.assertFalse((data / 'backups/worker-broken').exists())

    def test_stale_detects_same_size_same_mtime_shared_change_and_deletion(self):
        import server
        initial = bridge.platform_snapshot(self.app)
        info = self.contract.stat()
        raw = self.contract.read_bytes()
        changed = raw.replace(b'File-tool', b'File-Tool', 1)
        self.assertNotEqual(raw, changed)
        self.assertEqual(len(raw), len(changed))
        with patch.object(server, 'ROOT', self.app), patch.object(server, 'STARTUP_PLATFORM', initial):
            self.assertFalse(server.backend_stale())
            self.contract.write_bytes(changed)
            os.utime(self.contract, ns=(info.st_atime_ns, info.st_mtime_ns))
            self.assertTrue(server.backend_stale())
            self.contract.unlink()
            self.assertTrue(server.backend_stale())

    @unittest.skipUnless((APP / 'release/make_release.py').is_file(), 'release tooling is not part of a release')
    def test_release_stages_only_verified_dependency_and_is_independent(self):
        release = load_module('_b1_release_test', APP / 'release/make_release.py')
        target = Path(self.temp.name) / 'release'
        release.stage_platform(target)
        (target / 'src' / 'app').mkdir(parents=True)
        shutil.copy2(mw_paths.module_file('ai_platform_bridge'), target / 'src' / 'app' / 'ai_platform_bridge.py')
        self.assertEqual(len(bridge.platform_snapshot(target)), len(bridge.APPROVED_MODULES) + 1 + len(json.loads(self.manifest.read_text())['assets']))
        self.assertEqual(release.scan(target), [])
        result = subprocess.run([sys.executable, '-I', '-B', '-c',
            'import sys; sys.path.insert(0,sys.argv[1]+"/src/app"); import ai_platform_bridge as b; b.load_platform(); '
            'from ai_platform.tools.files import FileTools; print("RELEASE_OK")', str(target)],
            capture_output=True, text=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('RELEASE_OK', result.stdout)

    @unittest.skipUnless((APP / 'release/make_release.py').is_file(), 'release tooling is not part of a release')
    def test_release_bad_manifest_fails_before_copy(self):
        release = load_module('_b1_release_invalid', APP / 'release/make_release.py')
        self.rewrite_manifest(api_version=2)
        target = Path(self.temp.name) / 'bad-release'
        with patch.object(release, 'ROOT', self.app), self.assertRaises(ValueError):
            release.stage_platform(target)
        self.assertFalse(target.exists())


if __name__ == '__main__':
    unittest.main()
