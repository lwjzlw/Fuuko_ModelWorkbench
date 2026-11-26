"""Execute Android's real platform-independent update guards with the local JVM.

These checks do not emulate the Android package installer or lifecycle.
"""
import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
import sys  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'mobile_remote'))
import remote_paths  # noqa: E402
JDK = (remote_paths.android_jdk() or Path('jdk-not-configured')) / 'bin'
POLICY = ROOT / 'mobile_remote/android/src/com/example/mwremote/UpdatePolicy.java'
HARNESS = r'''
import java.io.File;
import java.util.HashSet;
import java.util.Arrays;
import com.example.mwremote.UpdatePolicy;

public class UpdatePolicyHarness {
    public static void main(String[] args) throws Exception {
        try {
            if (args[0].equals("url")) {
                System.out.print(UpdatePolicy.isDownloadUrl(args[1]));
                return;
            }
            UpdatePolicy p = new UpdatePolicy(args[1], Long.parseLong(args[2]), args[3], args[4], Long.parseLong(args[5]));
            if (args[0].equals("content-uri")) { System.out.print(p.contentUri()); return; }
            if (args[0].equals("accept-uri")) { System.out.print(p.matchesContentUri(args[6])); return; }
            if (args[0].equals("candidate-name")) { System.out.print(p.candidateName()); return; }
            if (args[0].equals("display-name")) { System.out.print(p.displayName()); return; }
            if (args[0].equals("file")) p.verifyFile(new File(args[6]));
            if (args[0].equals("identity")) {
                p.verifyIdentity(args[6], Long.parseLong(args[7]), args[8], Long.parseLong(args[9]),
                    new HashSet<String>(Arrays.asList(args[10].split(","))),
                    new HashSet<String>(Arrays.asList(args[11].split(","))));
            }
            if (args[0].equals("newer")) System.out.print(p.isNewerThan(Long.parseLong(args[6])));
            else System.out.print("accepted");
        } catch (Exception error) {
            System.out.print("rejected:" + error.getClass().getSimpleName());
            System.exit(2);
        }
    }
}
'''


@unittest.skipUnless((JDK / 'javac.exe').exists(), 'local JDK unavailable')
class AndroidUpdatePolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='mw-android-update-')
        cls.work = Path(cls.temp.name)
        harness = cls.work / 'UpdatePolicyHarness.java'
        harness.write_text(HARNESS, encoding='utf-8')
        subprocess.run([str(JDK / 'javac.exe'), '--release', '8', '-encoding', 'UTF-8', '-d', str(cls.work),
                        str(POLICY), str(harness)], check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def call(self, *args):
        return subprocess.run([str(JDK / 'java.exe'), '-cp', str(self.work), 'UpdatePolicyHarness', *map(str, args)],
                              capture_output=True, text=True, encoding='utf-8', check=False, timeout=10)

    @staticmethod
    def valid():
        return ['1.1.0', '2', 'download/mw-remote-1.1.0.apk', 'a' * 64, '20000']

    def test_only_exact_same_origin_download_links(self):
        for url in ['https://remote.example.invalid/mw/download/mw-remote-1.1.0.apk',
                    'https://remote.example.invalid:443/mw/download/mw-remote-1.1.0.apk']:
            with self.subTest(url=url):
                self.assertEqual(self.call('url', url).stdout, 'true')
        for url in [
            'http://remote.example.invalid/mw/download/mw-remote-1.1.0.apk',
            'https://remote.example.invalid.evil/mw/download/mw-remote-1.1.0.apk',
            'https://user@remote.example.invalid/mw/download/mw-remote-1.1.0.apk',
            'https://remote.example.invalid:444/mw/download/mw-remote-1.1.0.apk',
            'https://remote.example.invalid/mw/download/../download/mw-remote-1.1.0.apk',
            'https://remote.example.invalid/mw/download/mw-remote-1.1.0.apk?token=x',
            'https://remote.example.invalid/mw/download/mw-remote-1.1.0.apk#install',
            'https://remote.example.invalid/mw/download/mw-remote-1%2e1%2e0.apk',
            'https://remote.example.invalid/other/download/mw-remote-1.1.0.apk',
            'intent://install', 'file:///data/private.apk',
        ]:
            with self.subTest(url=url):
                self.assertEqual(self.call('url', url).stdout, 'false')

    def test_manifest_paths_hash_and_size_are_restricted(self):
        self.assertEqual(self.call('policy', *self.valid()).returncode, 0)
        for index, replacement in [
            (0, '../../bad'), (1, '0'), (1, '2147483648'),
            (2, 'https://evil/a.apk'), (2, '../download/mw-remote-1.1.0.apk'),
            (2, 'download/mw-remote-1.2.0.apk'), (2, 'download/mw-remote-1.1.0.apk?x'),
            (3, 'z' * 64), (3, 'a' * 63), (4, '0'), (4, str(64 * 1024 * 1024 + 1)),
        ]:
            values = self.valid()
            values[index] = replacement
            with self.subTest(index=index, replacement=replacement):
                self.assertEqual(self.call('policy', *values).returncode, 2)

    def test_version_upgrade_only(self):
        for installed, expected in [(1, 'true'), (2, 'false'), (3, 'false')]:
            self.assertEqual(self.call('newer', *self.valid(), installed).stdout, expected)

    def test_install_uri_and_private_file_are_bound_to_version_code_and_hash(self):
        original = self.valid()
        uri = self.call('content-uri', *original).stdout
        name = self.call('candidate-name', *original).stdout
        self.assertEqual(self.call('display-name', *original).stdout, 'mw-remote-1.1.0.apk')
        self.assertEqual(self.call('accept-uri', *original, uri).stdout, 'true')
        for replacements in ({0:'1.1.1', 2:'download/mw-remote-1.1.1.apk'}, {1:'3'}, {3:'b'*64}):
            changed = original.copy()
            for index, value in replacements.items():
                changed[index] = value
            with self.subTest(replacements=replacements):
                self.assertNotEqual(self.call('content-uri', *changed).stdout, uri)
                self.assertNotEqual(self.call('candidate-name', *changed).stdout, name)
                self.assertEqual(self.call('accept-uri', *changed, uri).stdout, 'false')
        for invalid in ('content://com.example.mwremote.updates/update.apk', uri+'?v=1', uri+'#x',
                        uri.replace('updates/', 'updates/../'), uri.replace('content:', 'file:'),
                        uri.replace('mwremote.updates', 'other.updates')):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.call('accept-uri', *original, invalid).stdout, 'false')

    def test_byte_hash_and_length_match(self):
        file = self.work / 'candidate.apk'
        content = b'controlled synthetic APK bytes'
        file.write_bytes(content)
        values = self.valid()
        values[3], values[4] = hashlib.sha256(content).hexdigest(), str(len(content))
        self.assertEqual(self.call('file', *values, file).returncode, 0)
        file.write_bytes(b'X' + content[1:])
        self.assertEqual(self.call('file', *values, file).returncode, 2)
        file.write_bytes(content[:-1])
        self.assertEqual(self.call('file', *values, file).returncode, 2)

    def test_identity_and_signer_set_must_match(self):
        args = ['com.example.mwremote', '2', '1.1.0', '1', 'certA,certB', 'certB,certA']
        self.assertEqual(self.call('identity', *self.valid(), *args).returncode, 0)
        for index, replacement in [(0, 'com.localchat.mobile'), (1, '3'), (2, '1.1.1'),
                                   (3, '2'), (5, 'certA'), (5, 'certA,evil')]:
            changed = list(args)
            changed[index] = replacement
            with self.subTest(index=index, replacement=replacement):
                self.assertEqual(self.call('identity', *self.valid(), *changed).returncode, 2)


if __name__ == '__main__':
    unittest.main()
