"""Run the production native document-capability guard on the local JVM."""
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
import sys  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'mobile_remote'))
import remote_paths  # noqa: E402
JDK = (remote_paths.android_jdk() or Path('jdk-not-configured')) / 'bin'
SOURCE = ROOT / 'mobile_remote/android/src/com/example/mwremote'
HARNESS = '''
import com.example.mwremote.NativeBridgeGuard;
public class NativeGuardHarness {
 public static void main(String[] args) {
  if(args[0].equals("document")){System.out.print(NativeBridgeGuard.isAppDocument(args[1]));return;}
  if(args[0].equals("wrapper")){System.out.print(NativeBridgeGuard.wrapper("b".repeat(64)));return;}
  NativeBridgeGuard guard=new NativeBridgeGuard();
  if(guard.allows(null)||guard.allows(""))throw new AssertionError("inactive accepted");
  String first=guard.activate("https://remote.example.invalid/mw/");
  if(first==null||!guard.allows(first)||guard.allows("wrong"))throw new AssertionError("valid capability");
  String second=guard.activate("https://remote.example.invalid/mw/index.html");
  if(first.equals(second)||guard.allows(first)||!guard.allows(second))throw new AssertionError("rotation");
  guard.invalidate();if(guard.allows(second))throw new AssertionError("revocation");
  if(guard.activate("https://remote.example.invalid/mw/api/file/view/ticket/report.html")!=null)throw new AssertionError("file privileged");
  if(guard.allows(second))throw new AssertionError("untrusted navigation");
  System.out.print("passed");
 }
}
'''.replace('"b".repeat(64)', '"' + 'b'*64 + '"')


@unittest.skipUnless((JDK/'javac.exe').is_file(), 'local JDK unavailable')
class NativeGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory(prefix='mw-native-guard-')
        cls.work=Path(cls.temp.name)
        source=cls.work/'NativeGuardHarness.java'
        source.write_text(HARNESS,encoding='utf-8')
        subprocess.run([str(JDK/'javac.exe'),'--release','8','-encoding','UTF-8','-d',str(cls.work),
                        str(source),str(SOURCE/'NativeBridgeGuard.java'),str(SOURCE/'UpdatePolicy.java')],
                       check=True,capture_output=True)

    @classmethod
    def tearDownClass(cls): cls.temp.cleanup()

    def call(self,*args):
        return subprocess.check_output([str(JDK/'java.exe'),'-cp',str(self.work),'NativeGuardHarness',*args],encoding='utf-8',timeout=10)

    def test_only_app_main_documents_are_privileged(self):
        for url in ['https://remote.example.invalid/mw/','https://remote.example.invalid:443/mw/index.html','https://remote.example.invalid/mw/?x=1#settings']:
            self.assertEqual(self.call('document',url),'true')
        for url in ['https://remote.example.invalid/mw/api/file/view/t/report.html','https://evil/mw/',
                    'https://remote.example.invalid.evil/mw/','http://remote.example.invalid/mw/',
                    'https://user@remote.example.invalid/mw/','https://remote.example.invalid/mw/%69ndex.html',
                    'https://remote.example.invalid:444/mw/','https://remote.example.invalid/mw/report.html','about:blank']:
            with self.subTest(url=url):self.assertEqual(self.call('document',url),'false')

    def test_capability_is_rotated_and_revoked(self):
        self.assertEqual(self.call('lifecycle'),'passed')

    def test_export_exact_production_wrapper_for_browser_verification(self):
        script=self.call('wrapper')
        self.assertIn("mw-native-ready",script)
        destination=ROOT/'work/runtime-repair-20261116/android'
        destination.mkdir(parents=True,exist_ok=True)
        (destination/'native-wrapper-fixture.js').write_text(script,encoding='utf-8')


if __name__=='__main__':unittest.main()
