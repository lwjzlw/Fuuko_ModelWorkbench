"""Regressions for safe temporary-file collection; all inputs are synthetic."""
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import plugin_session


class TempCollectionRegressionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='mw-history-session-regression-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / 'project'
        self.project.mkdir()
        self.native = SimpleNamespace(workspace=self.project, created_files=[], store=None, chat_id='synthetic')
        title = patch.object(plugin_session, '_chat_row', return_value={'title': 'Synthetic collection'})
        title.start()
        self.addCleanup(title.stop)

    def collect(self, paths, *, apply=True):
        return plugin_session.collect(self.native, {'task': 'review', 'paths': paths, 'apply': apply})

    def test_manifest_filename_preserves_artifact_bytes_and_hash(self):
        original = b'ORIGINAL_AUDIT_MANIFEST\n'
        (self.project / 'MANIFEST.md').write_bytes(original)
        result = self.collect(['MANIFEST.md'])
        moved = Path(result['items'][0]['target'])
        digest = hashlib.sha256(original).hexdigest()
        self.assertNotEqual(moved, Path(result['manifest']))
        self.assertEqual(moved.read_bytes(), original)
        self.assertEqual(result['items'][0]['sha256_before'], digest)
        self.assertEqual(result['items'][0]['sha256_after'], digest)
        self.assertIn(digest, Path(result['manifest']).read_text(encoding='utf-8'))
        self.assertEqual(result['counts']['moved'], 1)

    def test_unowned_ledger_names_are_preserved_and_receipts_get_other_paths(self):
        batch = Path(self.collect([], apply=False)['batch_dir'])
        batch.mkdir(parents=True)
        artifacts = {
            batch / 'MANIFEST.md': b'pre-existing ordinary manifest\n',
            self.project / 'work' / 'TEMP_INDEX.md': b'pre-existing ordinary index\n',
        }
        for path, content in artifacts.items():
            path.write_bytes(content)
        (self.project / 'run.log').write_text('synthetic', encoding='utf-8')
        result = self.collect(['run.log', *[str(path) for path in artifacts]])
        for path, content in artifacts.items():
            self.assertEqual(path.read_bytes(), content)
        self.assertNotIn(Path(result['manifest']), artifacts)
        self.assertNotIn(Path(result['index']), artifacts)
        self.assertEqual(result['counts']['in_place'], 2)

    @unittest.skipUnless(shutil.which('git'), 'git is needed for synthetic repository coverage')
    def test_tracked_file_is_skipped_in_subdirectory_and_worktree(self):
        repository = self.project
        hooks = self.root / 'empty-hooks'
        hooks.mkdir()

        def git(*arguments):
            return subprocess.run(['git', '-c', 'core.hooksPath=' + str(hooks), '-c', 'commit.gpgsign=false',
                                   '-c', 'user.name=Synthetic', '-c', 'user.email=synthetic@example.invalid',
                                   '-C', str(repository), *arguments],
                                  check=True, capture_output=True, timeout=20)

        git('init', '-q')
        subdirectory = repository / 'subproject'
        subdirectory.mkdir()
        filename = 'tracked[1].py'
        (subdirectory / filename).write_text('tracked synthetic source', encoding='utf-8')
        git('add', '--', 'subproject/' + filename)
        git('commit', '-q', '-m', 'synthetic fixture')
        worktree = self.root / 'worktree'
        git('worktree', 'add', '-q', '--detach', str(worktree), 'HEAD')
        self.assertTrue((worktree / '.git').is_file())
        for workspace in (subdirectory, worktree / 'subproject', worktree):
            with self.subTest(workspace=workspace.name):
                self.native.workspace = workspace
                relative = 'subproject/' + filename if workspace == worktree else filename
                result = self.collect([relative])
                self.assertEqual(result['items'][0]['status'], 'skipped')
                self.assertEqual(result['counts']['moved'], 0)
                self.assertEqual((workspace / relative).read_text(encoding='utf-8'), 'tracked synthetic source')

    def test_git_errors_do_not_turn_into_untracked_files(self):
        (self.project / '.git').mkdir()
        source = self.project / 'keep.py'
        source.write_bytes(b'synthetic source')
        located = subprocess.CompletedProcess([], 0, stdout=b'true\n', stderr=b'')
        failed = subprocess.CompletedProcess([], 128, stdout=b'', stderr=b'synthetic failure')
        attempts = (
            {'side_effect': subprocess.TimeoutExpired('git', 20)},
            {'side_effect': [located, failed]},
        )
        for options in attempts:
            with self.subTest(options=str(options)), patch.object(plugin_session.shutil, 'which', return_value='git'), \
                 patch.object(plugin_session.subprocess, 'run', **options):
                with self.assertRaisesRegex(ValueError, '未移动文件'):
                    self.collect(['keep.py'])
                self.assertEqual(source.read_bytes(), b'synthetic source')
        with patch.object(plugin_session.shutil, 'which', return_value=None):
            with self.assertRaisesRegex(ValueError, '未移动文件'):
                self.collect(['keep.py'])
        self.assertFalse((self.project / 'work').exists())

    def test_post_move_hash_mismatch_is_reported_and_target_retained(self):
        source = self.project / 'run.log'
        source.write_bytes(b'synthetic source')
        real_move = shutil.move

        def changed_during_move(source_path, target_path):
            result = real_move(source_path, target_path)
            Path(target_path).write_bytes(b'synthetic concurrent edit')
            return result

        with patch.object(plugin_session.shutil, 'move', side_effect=changed_during_move):
            result = self.collect(['run.log'])
        self.assertEqual(result['counts']['failed'], 1)
        self.assertEqual(result['counts']['moved'], 0)
        self.assertNotEqual(result['items'][0]['sha256_before'], result['items'][0]['sha256_after'])
        self.assertTrue(Path(result['items'][0]['target']).is_file())
        self.assertFalse(source.exists())


if __name__ == '__main__':
    unittest.main()
