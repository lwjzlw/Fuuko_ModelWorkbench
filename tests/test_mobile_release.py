"""Release/verifier follow the actual metadata, without network or real APKs."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from mobile_remote.publish_release import build_release, validate_release
from mobile_remote.verify_live import verify_release


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mw-release-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.dist = self.root / 'android/dist'
        self.web = self.root / 'web'
        self.dist.mkdir(parents=True)
        self.web.mkdir()
        self.apk = self.dist / 'mw-remote-9.8.7.apk'
        self.raw = b'synthetic APK bytes'
        self.apk.write_bytes(self.raw)
        self.build = {'apk': self.apk.name, 'version':'9.8.7', 'version_code':123,
                      'sha256':hashlib.sha256(self.raw).hexdigest(), 'bytes':len(self.raw)}
        self.build_path = self.dist / 'build.json'
        self.build_path.write_text(json.dumps(self.build), encoding='utf-8')
        self.app = self.web / 'app.js'
        self.app.write_text("const WEB_VERSION = '8.2.1';", encoding='utf-8')
        self.notes = self.root / 'release-notes.json'
        self.notes.write_text(json.dumps({'web_version':'8.2.1','apk_version':'9.8.7','notes':['Synthetic change']}), encoding='utf-8')
        self.release = build_release(self.build_path, self.app, self.notes)
        (self.web / 'release.json').write_text(json.dumps(self.release), encoding='utf-8')

    def test_build_reads_versions_and_notes_from_actual_inputs(self):
        self.assertEqual(self.release['version'], '9.8.7')
        self.assertEqual(self.release['web_version'], '8.2.1')
        self.assertEqual(self.release['notes'], ['Synthetic change'])

    def test_bad_build_bytes_and_stale_release_notes_are_rejected(self):
        self.apk.write_bytes(b'tampered')
        with self.assertRaisesRegex(ValueError, 'changed'):
            build_release(self.build_path, self.app, self.notes)
        self.apk.write_bytes(self.raw)
        self.app.write_text("const WEB_VERSION = '8.2.2';", encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'current web'):
            build_release(self.build_path, self.app, self.notes)

    def test_invalid_paths_external_hosts_integrity_fields_rejected(self):
        for patch in ({'apk':'../other.apk'}, {'browser_apk':'https://evil.invalid/malware.apk'},
                      {'size':True}, {'size':0}, {'sha256':'bad'}, {'version':'../9'}, {'version_code':False}):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                validate_release({**self.release, **patch})

    def test_verifier_checks_both_current_apks_instead_of_old_version(self):
        paths = []
        def get(path):
            paths.append(path)
            return 200, json.dumps(self.release).encode() if path == 'release.json' else self.raw, {}
        result = verify_release(get, self.root)
        self.assertEqual(result['version'], '9.8.7')
        self.assertEqual(paths, ['release.json', self.release['apk'], self.release['browser_apk']])

    def test_server_stale_manifest_and_corrupt_download_fail(self):
        stale = {**self.release, 'web_version':'8.1.0'}
        with self.assertRaisesRegex(AssertionError, 'local manifest'):
            verify_release(lambda path: (200, json.dumps(stale).encode(), {}), self.root)
        with self.assertRaisesRegex(AssertionError, 'Published APK differs'):
            verify_release(lambda path: (200, json.dumps(self.release).encode() if path == 'release.json' else b'old APK', {}), self.root)


if __name__ == '__main__':
    unittest.main()
