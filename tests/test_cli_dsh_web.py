"""DSH Web profile, trusted startup URL and process ownership."""
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import cli_dsh
import cli_dsh_web as web


class DshWebTests(unittest.TestCase):
    def test_url_is_only_a_native_token_handoff_on_loopback(self):
        valid = 'http://127.0.0.1:52836/?token=' + 'A' * 43
        self.assertEqual(web.startup_url(('dsh web: ' + valid + '\r\n').encode()), valid)
        for line in ['native: ' + valid, 'dsh web: ' + valid + '&secret=other',
                     'dsh web: ' + valid + '#redirect', 'dsh web: ' + valid.replace('/?', '/api?'),
                     'dsh web: ' + valid.replace('127.0.0.1', 'host.test'),
                     'dsh web: ' + valid.replace('127.0.0.1', 'user@127.0.0.1')]:
            self.assertIsNone(web.startup_url(line.encode()), line)

    def test_web_home_and_native_providers_are_bound_to_the_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            opts = cli_dsh.default_options()
            opts['skill_dirs'] = [tmp]
            item = {'id':'local-source','cli_api_protocol':'chat_completions'}
            rows = web.web_patch_config(item,'fixture','http://127.0.0.1:34567',opts,tmp,'low')
            by_id = {row['id']:row for row in rows if 'id' in row}
            self.assertEqual(by_id['agent-default-model']['config']['reasoningEffort'],'low')
            self.assertNotIn('approval',by_id)
            self.assertNotIn('tool-web',by_id)
            self.assertFalse(by_id['skill-filesystem']['config']['includeDefaultRoots'])
            self.assertEqual(rows[-1]['insert'][0]['config']['workspace'],str(Path(tmp).resolve()))
            self.assertNotEqual(web.project_home(tmp,item,tmp), web.project_home(tmp,item,Path(tmp)/'other'))
            self.assertNotEqual(web.project_home(tmp,item,tmp), web.project_home(tmp,{'id':'different'},tmp))
            self.assertNotEqual(web.project_home(tmp,item,tmp,'model-a'), web.project_home(tmp,item,tmp,'model-b'))

    @unittest.skipUnless(os.name == 'nt', 'requires a Windows Job')
    def test_owned_process_publishes_private_url_without_terminal_scrollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            url = 'http://127.0.0.1:54321/?token=' + 'a' * 40
            script = 'import time; print(' + repr('dsh web: ' + url) + ', flush=True); time.sleep(30)'
            term = web.WebSession()
            try:
                term.start([sys.executable, '-u', '-c', script], os.environ.copy(),tmp,{})
                self.assertEqual(term.web_url,url)
                self.assertFalse(term.chunks)
                with self.assertRaises(ValueError):
                    term.write({'text':'unused'})
            finally:
                term.release()
                if term.process:
                    term.process.wait(timeout=4)
