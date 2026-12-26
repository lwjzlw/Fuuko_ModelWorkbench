import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)

import cli_claude
import cli_codex
import providers


class NativeSourceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.addCleanup(providers.configure, providers._DATA)
        providers.configure(self.root)
        self.native = {'id':'claude_cli', 'protocol':'cli_claude', 'auth':{'mode':'cli'}, 'builtin':True}

    def test_native_and_api_profiles_do_not_cross(self):
        with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR':'wrong', 'ANTHROPIC_AUTH_TOKEN':'old', 'ANTHROPIC_BASE_URL':'https://wrong.invalid'}):
            native = cli_claude.child_env(self.root, native=True)
            isolated = cli_claude.child_env(self.root)
        self.assertNotIn('CLAUDE_CONFIG_DIR', native)
        self.assertNotIn('ANTHROPIC_AUTH_TOKEN', native)
        self.assertNotIn('ANTHROPIC_BASE_URL', native)
        self.assertEqual(Path(isolated['CLAUDE_CONFIG_DIR']), cli_claude.config_dir(self.root))
        with patch.object(cli_claude, '_source_key', side_effect=AssertionError('unexpected MW key')), \
                patch.object(cli_claude, 'Gateway', side_effect=AssertionError('unexpected gateway')), \
                patch.object(cli_claude, 'find_claude', return_value=['claude']), \
                patch.object(cli_claude, '_execute', return_value=(0, '')) as execute:
            cli_claude.probe(self.native, 'claude-model', self.root)
        self.assertNotIn('CLAUDE_CONFIG_DIR', execute.call_args.args[2])

    def test_project_handshake_gets_saved_config_and_never_exposes_account_fields(self):
        cli_claude.save_options(self.root, {'agents':'{"tester":{"description":"fixture","prompt":"read"}}'})
        inventory = {'commands':[{'name':'test-skill'}], 'agents':[{'name':'tester'}], 'account':{'identity':'sensitive'},
                     'mcpServers':[{'name':'test-mcp','status':'connected','config':{'env':{'token':'secret'}}}]}
        with patch.object(cli_claude, 'find_claude', return_value=['claude']), \
                patch.object(cli_claude, '_initialize', return_value=inventory) as init:
            for key, expected in [('skills', 'test-skill'), ('agents','tester'), ('mcp','test-mcp · connected')]:
                result = cli_claude.info(key, data_dir=self.root, item=self.native, workspace=self.root)
                self.assertEqual(result, {'ok':True, 'text':expected})
        _, opts, cwd, env, _ = init.call_args.args
        self.assertEqual(cwd, str(self.root))
        self.assertNotIn('CLAUDE_CONFIG_DIR', env)
        self.assertIn('--agents', cli_claude.option_flags(opts, 'full'))
        self.assertEqual(init.call_args.kwargs, {'request':'mcp_status'})

    def test_catalog_deduplicates_aliases_and_refresh_preserves_last_good_list(self):
        models = [{'value':'default','resolvedModel':'claude-exact','supportedEffortLevels':['high','max']},
                  {'value':'opus','resolvedModel':'claude-exact'}]
        with patch.object(cli_claude, '_MODEL_CACHE', {'at':0,'models':[]}), \
                patch.object(cli_claude, 'find_claude', return_value=['claude']), \
                patch.object(cli_claude, '_initialize', side_effect=[{'models':models},{}]):
            rows = cli_claude.list_models()
            self.assertEqual(rows, [{'id':'claude-exact','label':'claude-exact','default':True,
                                     'supported_reasoning_efforts':['high','max']}])
            with self.assertRaises(ValueError):
                cli_claude.list_models(refresh=True)
            self.assertEqual(cli_claude.cached_models(), rows)

    def test_previous_user_owned_claude_cli_id_keeps_its_source(self):
        row = {'id':'claude_cli', 'label':'Existing API', 'protocol':'anthropic','base_url':'https://example.invalid',
               'auth':{'mode':'none'}, 'model':'fixture'}
        with self.assertRaises(ValueError):
            providers.save_provider(row)
        (self.root/'providers.json').write_text(json.dumps({'schema_version':1,'providers':[row]}),encoding='utf-8')
        self.assertEqual(providers.get_provider('claude_cli')['protocol'], 'anthropic')
        self.assertEqual(providers.save_provider(dict(row,label='Edited'))['label'], 'Edited')
        self.assertEqual([r['kind'] for r in providers.providers() if r['id']=='claude_cli'], ['api'])

    @unittest.skipUnless(os.name == 'nt', 'Windows MSIX discovery')
    @patch.object(cli_codex.local_settings, 'codex_cli_path', return_value='')
    def test_codex_desktop_fallback_only_when_path_missing_and_caches(self, _path):
        with patch.object(cli_codex, '_DESKTOP_CACHE', {'at':0,'command':None}), \
                patch.object(cli_codex, 'CODEX_COMMAND', None), \
                patch.dict(os.environ, {'MODELWORKBENCH_CODEX_CLI':'1'}), \
                patch.object(cli_codex.shutil, 'which', return_value=None), \
                patch.object(cli_codex, '_desktop_command', return_value=['desktop/codex.exe']) as discover:
            self.assertEqual(cli_codex.find_codex(), ['desktop/codex.exe'])
            self.assertEqual(cli_codex.find_codex(), ['desktop/codex.exe'])
            discover.assert_called_once()
        wrapper = self.root/'codex.cmd'
        script = self.root/'node_modules'/'@openai'/'codex'/'bin'/'codex.js'
        script.parent.mkdir(parents=True)
        script.touch()
        with patch.object(cli_codex, 'CODEX_COMMAND', None), patch.dict(os.environ, {'MODELWORKBENCH_CODEX_CLI':'1'}), \
                patch.object(cli_codex.shutil, 'which', side_effect=[None,str(wrapper),'node.exe']):
            self.assertEqual(cli_codex.find_codex(), ['node.exe', str(script)])
