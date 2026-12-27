"""Offline coverage for model discovery when only the agy print client fails."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401
import cli_agy  # noqa: E402
import cli_agy_acp  # noqa: E402
import quota  # noqa: E402


COMMAND = ['fixture-python', 'fixture-agy.py']
LOCATION = (b'Error: Eligibility check failed: Your current account is not eligible for Antigravity, '
            b'because it is not currently available in your location.\r\n')
PRIMARY = b'fixture-primary\tPrimary\n'


class AgyCatalogRecoveryTests(unittest.TestCase):
    def setUp(self):
        def replace(target, key, *args, **kwargs):
            patcher = mock.patch.object(target, key, *args, **kwargs)
            self.addCleanup(patcher.stop)
            return patcher.start()

        replace(cli_agy, 'AGY_COMMAND', list(COMMAND))
        replace(cli_agy, '_MODELS_CACHE', {'at': 0.0, 'ttl': 0, 'models': None})
        self.run_cli = replace(subprocess, 'run')
        self.acp = replace(cli_agy_acp, 'Acp')
        self.client = self.acp.return_value
        self.client.close.return_value = 0
        self.primary(1, stderr=LOCATION)

    def primary(self, status, stdout=b'', stderr=b''):
        self.run_cli.return_value = subprocess.CompletedProcess(COMMAND + ['models'], status, stdout, stderr)

    def catalog(self, rows):
        self.client.request.side_effect = [
            {'protocolVersion': 1},
            {'sessionId': 'fixture-session', 'models': {'availableModels': rows}},
        ]

    def assert_discovery_only(self):
        self.acp.assert_called_once()
        argv, cwd = self.acp.call_args.args[:2]
        folder = Path(cwd).resolve()
        self.assertEqual(folder.parent, Path(tempfile.gettempdir()).resolve())
        self.assertEqual(argv, [*COMMAND, 'acp', '--gemini-dir', str(Path(cwd) / 'gemini'),
                                '--disable-telemetry', '--include-default-customizations=false'])
        self.assertFalse(folder.exists(), 'ACP discovery left a temporary workspace behind')
        self.assertEqual([c.args[0] for c in self.client.request.call_args_list], ['initialize', 'session/new'])
        self.client.prompts.assert_not_called()
        self.client.notify.assert_not_called()
        self.client.close.assert_called_once()

    def test_successful_primary_does_not_start_acp(self):
        self.primary(0, PRIMARY, stderr=LOCATION)
        self.assertEqual(cli_agy.list_models(refresh=True), [{'id': 'fixture-primary', 'label': 'Primary'}])
        self.acp.assert_not_called()

    def test_login_failure_does_not_start_acp(self):
        self.primary(1, stderr=b'Error: You are not logged into Antigravity.\n')
        with self.assertRaises(ValueError):
            cli_agy.list_models(refresh=True)
        self.acp.assert_not_called()
        self.assertEqual(cli_agy.cached_models(), [])

    def test_other_eligibility_errors_do_not_start_acp(self):
        self.primary(1, stderr=b'Error: Eligibility check failed: Account disabled by administrator.\n')
        with self.assertRaises(ValueError):
            cli_agy.list_models(refresh=True)
        self.acp.assert_not_called()

    def test_quota_location_error_is_specific_without_exposing_stderr(self):
        self.primary(1, stderr=LOCATION + b'account=probe@example.invalid state=private-fixture-value\n')
        with self.assertRaisesRegex(quota.ProbeError, '地区') as caught:
            quota._agy({'id': 'agy_cli'}, 5, {})
        self.assertNotIn('probe@example.invalid', str(caught.exception))
        self.assertNotIn('private-fixture-value', str(caught.exception))
        self.acp.assert_not_called()

    def test_location_error_recovers_and_caches_without_inference(self):
        self.catalog([{'modelId': 'fixture-acp', 'name': 'ACP model'}])
        rows = cli_agy.list_models(refresh=True)
        self.assertEqual([row['id'] for row in rows], ['fixture-acp'])
        self.assertTrue(rows[0]['label'])
        self.assertEqual(cli_agy.list_models(), rows)
        self.assertEqual(cli_agy.cached_models(), rows)
        self.run_cli.assert_called_once()
        self.assertEqual(self.run_cli.call_args.args[0], COMMAND + ['models'])
        self.assert_discovery_only()

    def test_failed_acp_refresh_preserves_previous_catalog(self):
        self.primary(0, PRIMARY)
        previous = cli_agy.list_models(refresh=True)
        self.primary(1, stderr=LOCATION)
        self.client.request.side_effect = [{'protocolVersion': 1}, OSError('offline')]
        with self.assertRaises(ValueError):
            cli_agy.list_models(refresh=True)
        self.assertEqual(cli_agy.cached_models(), previous)
        self.assertEqual(cli_agy.list_models(), previous)
        self.assert_discovery_only()

    def test_settings_lists_only_checked_acp_models(self):
        self.catalog([{'modelId': 'fixture-acp', 'name': 'ACP\nmodel'},
                      {'modelId': 'fixture-acp', 'name': 'duplicate'},
                      {'modelId': 'bad id'}])
        self.assertEqual(cli_agy.info('models'), {'ok': True, 'text': 'fixture-acp\tACP model'})
        self.assert_discovery_only()

    def test_failed_shutdown_does_not_report_a_successful_probe(self):
        self.catalog([{'modelId': 'fixture-acp', 'name': 'Model'}])
        self.client.close.return_value = 1
        self.assertFalse(cli_agy.probe('fixture-acp')['ok'])
        self.assertEqual(cli_agy.cached_models(), [])
        self.assert_discovery_only()

    def test_malformed_model_ids_cannot_fill_empty_cache(self):
        self.catalog([None, {}, {'modelId': 123}, {'modelId': 'bad id'}, {'modelId': '--flag'}])
        with self.assertRaises(ValueError):
            cli_agy.list_models(refresh=True)
        self.assertEqual(cli_agy.cached_models(), [])
        self.assert_discovery_only()


if __name__ == '__main__':
    unittest.main()
