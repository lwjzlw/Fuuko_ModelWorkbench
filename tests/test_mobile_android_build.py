"""Release identities must come from the manifest and preserve existing APKs."""
from pathlib import Path
import tempfile
import unittest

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


if __name__ == '__main__':
    unittest.main()
