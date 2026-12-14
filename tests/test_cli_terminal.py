"""Exercise the real Windows console, process lifetime, and source-bound terminal launch."""
from contextlib import ExitStack
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import cli_terminal as terminal


def fixture():
    if '--model' not in sys.argv:
        print('synthetic-model')
        return
    print('MW_TERMINAL_READY', flush=True)
    for line in sys.stdin:
        print('RECEIVED_' + line.strip(), flush=True)
        if line.strip() == 'quit':
            break


def _has_winpty():
    if (ROOT / 'vendor' / 'terminal' / 'winpty').is_dir():
        return True
    try:
        import winpty  # noqa: F401
        return True
    except ImportError:
        return False


@unittest.skipUnless(os.name == 'nt', 'Windows ConPTY')
class ConsoleTests(unittest.TestCase):
    def test_agy_terminal_resolves_base_and_effort(self):
        import cli_agy
        from unittest.mock import patch
        native = {'id':'agy_cli', 'protocol':'cli_agy', 'auth':{'mode':'none'}}
        rows = [{'id': 'claude-opus-5-5-low'}, {'id': 'claude-opus-5-5-high'}]
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            with patch.object(cli_agy, 'find_agy', return_value=[sys.executable]), patch.object(cli_agy, 'list_models', return_value=rows):
                argv, _ = terminal.launch_spec(stack, native, 'claude-opus-5-5', folder, folder, 'terminal1', effort='low')
        self.assertEqual(argv[argv.index('--model') + 1], 'claude-opus-5-5-low')
        self.assertNotIn('--effort', argv)

    @unittest.skipUnless(_has_winpty(), 'pywinpty 未安装')
    def test_echo_resize_and_natural_exit(self):
        with tempfile.TemporaryDirectory() as folder:
            term = terminal.Terminal()
            self.addCleanup(term.release)
            term.start([sys.executable, __file__, 'fixture', '--model', 'synthetic-model'], os.environ.copy(), folder,
                       {'cols': 92, 'rows': 28})
            term.write({'cols': 88, 'rows': 25})
            term.write({'text': 'ok\rquit\r'})
            after, output, deadline = 0, '', time.monotonic() + 12
            while time.monotonic() < deadline:
                event = term.poll(after)
                after = event['next']
                output += event['text']
                if event['done']:
                    break
            self.assertTrue(event['done'], output)
            self.assertEqual(event['exit'], 0, event)
            self.assertIn('RECEIVED_ok', output)
            self.assertIn('RECEIVED_quit', output)

    def test_api_source_keeps_key_in_gateway(self):
        from unittest.mock import patch
        item = {'id': 'my-source', 'protocol': 'cli_codex', 'base_url': 'https://unused.invalid',
                'auth': {'mode': 'bearer'}}
        with tempfile.TemporaryDirectory() as data, ExitStack() as stack:
            with patch('cli_codex.find_codex', return_value=[sys.executable]), patch.object(
                    terminal.common, 'source_key', return_value='only-at-upstream'):
                command, env = terminal.launch_spec(stack, item, 'my-model', data, data, 'owned')
            self.assertNotIn('only-at-upstream', command)
            self.assertNotIn('only-at-upstream', env.values())
            self.assertTrue(env['MW_CODEX_API_KEY'].startswith('mwb-'))
            self.assertIn('CODEX_HOME', env)
            self.assertNotIn('app-server', command)
            self.assertIn('my-model', command)

    def test_kimi_launch_spec_permission_flags(self):
        from unittest.mock import patch
        import cli_kimi
        item = {'id': 'my-kimi', 'protocol': 'cli_kimi', 'base_url': 'https://unused.invalid',
                'auth': {'mode': 'bearer'}, 'cli_api_protocol': 'chat_completions'}
        for full_mode, expected_flag in (('default', None), ('plan', '--plan'), ('yolo', '--yolo'), ('auto', '--auto')):
            with self.subTest(full_mode=full_mode), tempfile.TemporaryDirectory() as data, ExitStack() as stack:
                cli_kimi.save_options(data, {'full_mode': full_mode, 'approval': 'allow'})
                with patch('cli_kimi.find_kimi', return_value=[sys.executable]), patch.object(
                        terminal.common, 'source_key', return_value='only-at-upstream'):
                    command, env = terminal.launch_spec(stack, item, 'my-model', data, data, 'owned')
                for flag in ('--plan', '--yolo', '--auto'):
                    if flag == expected_flag:
                        self.assertIn(flag, command)
                    else:
                        self.assertNotIn(flag, command)
                config_text = (Path(env['KIMI_CODE_HOME']) / 'config.toml').read_text(encoding='utf-8')
                self.assertIn('default_permission_mode = "manual"', config_text)
        with tempfile.TemporaryDirectory() as data, ExitStack() as stack:
            cli_kimi.save_options(data, {'full_mode': 'yolo', 'approval': 'deny'})
            with patch('cli_kimi.find_kimi', return_value=[sys.executable]), patch.object(
                    terminal.common, 'source_key', return_value='only-at-upstream'):
                with self.assertRaises(ValueError):
                    terminal.launch_spec(stack, item, 'my-model', data, data, 'owned')


if __name__ == '__main__':
    if sys.argv[1:2] == ['fixture']:
        fixture()
    elif sys.argv[1:2] == ['server']:
        import cli_agy
        import server
        del sys.argv[1]
        cli_agy.AGY_COMMAND = [sys.executable, __file__, 'fixture']
        raise SystemExit(server.main())
    else:
        unittest.main()
