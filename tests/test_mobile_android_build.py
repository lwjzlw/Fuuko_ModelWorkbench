"""Offline release checks. No Android SDK, signing material or device required."""
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from mobile_remote.android import build
from mobile_remote.android.build import manifest_version, require_new_apk


class AndroidBuildVersionTests(unittest.TestCase):
    def test_manifest_supplies_both_version_fields(self):
        with tempfile.TemporaryDirectory() as root:
            manifest = Path(root) / 'AndroidManifest.xml'
            manifest.write_text('<manifest xmlns:android="http://schemas.android.com/apk/res/android" '
                                'package="com.example.mwremote" android:versionName="9.8.7" '
                                'android:versionCode="123"/>', encoding='utf-8')
            self.assertEqual(manifest_version(manifest), ('9.8.7', 123))
            for name, code in [('9.8', '123'), ('9.8.7', '0'), ('9.8.7', '2147483648')]:
                manifest.write_text('<manifest xmlns:android="http://schemas.android.com/apk/res/android" '
                                    f'package="com.example.mwremote" android:versionName="{name}" '
                                    f'android:versionCode="{code}"/>', encoding='utf-8')
                with self.subTest(name=name, code=code), self.assertRaises(ValueError):
                    manifest_version(manifest)

    def test_same_named_release_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as root:
            apk = Path(root) / 'mw-remote-9.8.7.apk'
            require_new_apk(apk)
            apk.write_bytes(b'existing signed release')
            with self.assertRaisesRegex(FileExistsError, 'increment versionName and versionCode'):
                require_new_apk(apk)
            self.assertEqual(apk.read_bytes(), b'existing signed release')

    def test_candidate_cannot_replace_the_release_receipt(self):
        work = build.PROJECT / 'work' / 'android-candidate'
        dist = build.HERE / 'dist'
        self.assertEqual(build.output_paths('1.4.0', work, False),
                         (dist / 'mw-remote-1.4.0.apk', dist / 'build.json'))
        self.assertEqual(build.output_paths('1.4.0', work, True),
                         (work / 'mw-remote-candidate.apk', work / 'mw-remote-candidate.json'))
        with self.assertRaises(ValueError):
            build.output_paths('1.4.0', dist / 'candidate', True)

    def test_missing_signing_pair_fails_without_generating_a_key(self):
        with tempfile.TemporaryDirectory() as base, patch.object(build, 'run') as run:
            key_dir = Path(base) / 'missing'
            with self.assertRaises(RuntimeError):
                build.signing_key(key_dir)
            self.assertFalse(key_dir.exists())
            key_dir.mkdir()
            (key_dir / 'mw-remote.p12').write_bytes(b'fixture')
            with self.assertRaises(RuntimeError):
                build.signing_key(key_dir)
            self.assertFalse((key_dir / 'password.txt').exists())
            run.assert_not_called()

    @patch.object(build, 'SIGNER_SHA256', '1' * 64)
    def test_exactly_one_original_signer_required(self):
        line = 'Signer #1 certificate SHA-256 digest: ' + build.SIGNER_SHA256
        build.check_certificate('Verified\n' + line + '\n')
        for report in ('', line.replace(build.SIGNER_SHA256, '0' * 64), line + '\n' + line.replace('#1', '#2')):
            with self.assertRaises(RuntimeError):
                build.check_certificate(report)

    def test_one_launcher_private_phone_components_and_network_policy(self):
        a = '{http://schemas.android.com/apk/res/android}'
        manifest = ET.parse(build.HERE / 'AndroidManifest.xml')
        app = manifest.find('application')
        self.assertEqual(app.get(a + 'usesCleartextTraffic'), 'false')
        self.assertEqual(app.get(a + 'networkSecurityConfig'), '@xml/network_security_config')
        policy = ET.parse(build.HERE / 'res/xml/network_security_config.xml')
        self.assertEqual(policy.find('base-config').get('cleartextTrafficPermitted'), 'false')
        self.assertFalse(policy.findall('.//*[@cleartextTrafficPermitted="true"]'))
        self.assertEqual(manifest.find('queries/package').get(a + 'name'), 'com.termux')
        self.assertEqual({p.get(a + 'name') for p in manifest.findall('uses-permission')}, build.PERMISSIONS)
        self.assertIn('com.termux.permission.RUN_COMMAND', build.PERMISSIONS)
        components = {x.get(a + 'name'): x for x in app}
        self.assertEqual([name for name, c in components.items() if c.get(a + 'exported') == 'true'],
                         ['.MainActivity'])
        phone = components['com.example.mwremote.PhoneActivity']
        self.assertEqual(phone.get(a + 'exported'), 'false')
        self.assertEqual(phone.get(a + 'launchMode'), 'singleTop')
        self.assertEqual(components['com.example.mwlocal.Termux$ResultReceiver'].get(a + 'exported'), 'false')
        strings = ET.parse(build.HERE / 'res/values/strings.xml')
        self.assertEqual(strings.find('string[@name="app_name"]').text, 'MW 工作台')

    def test_cross_workspace_sources_and_packaged_assets(self):
        sources, assets, hashes = build.build_inputs()
        for folder in (build.HERE, build.LOCAL):
            self.assertTrue(any(p.is_relative_to(folder / 'src') for p in sources))
            self.assertIn(folder / 'build.py', hashes)
        self.assertTrue(set(sources) <= hashes.keys())
        self.assertTrue({'handoff/desktop.js', 'handoff/phone.js', 'mobile_cli.py', 'phone_worker.py',
                         'setup.sh', 'index.html', 'markdown.js', 'vendor/katex/LICENSE'} <= assets.keys())
        self.assertFalse(any('__pycache__' in n or n.endswith(('.pyc', '.pyo')) for n in assets))
        for path in assets.values():
            self.assertEqual(hashes[path], hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertTrue(all(path.is_relative_to(build.PROJECT) for path in hashes))

    def test_caches_excluded_and_duplicate_handoff_rejected(self):
        assets = build.web_assets()
        assets['__pycache__/ignored.pyc'] = build.LOCAL / 'assets/__pycache__/ignored.pyc'
        with patch.object(build, 'web_assets', return_value=assets):
            self.assertNotIn('__pycache__/ignored.pyc', build.build_inputs()[1])
            assets['handoff/desktop.js'] = build.HERE / 'handoff/desktop.js'
            with self.assertRaisesRegex(ValueError, 'Duplicate'):
                build.build_inputs()


if __name__ == '__main__':
    unittest.main()
