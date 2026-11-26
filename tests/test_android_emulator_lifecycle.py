import subprocess
import unittest
from unittest.mock import patch

from mobile_remote.android import emulator


class DedicatedEmulatorTests(unittest.TestCase):
    def test_stop_refuses_other_avd_without_killing_it(self):
        results = [subprocess.CompletedProcess([], 0, 'device\n', ''),
                   subprocess.CompletedProcess([], 0, 'someone_elses_avd\nOK\n', '')]
        with patch.object(emulator, 'adb', side_effect=results) as adb:
            with self.assertRaisesRegex(RuntimeError, 'refusing'):
                emulator.stop()
        self.assertEqual([call.args for call in adb.call_args_list],
                         [('get-state',), ('emu', 'avd', 'name')])

    def test_unresponsive_occupied_port_is_not_reported_stopped(self):
        with patch.object(emulator, 'target_identity', return_value=None), \
                patch.object(emulator, 'occupied_ports', return_value=[5582]), \
                patch.object(emulator, 'adb') as adb:
            self.assertIsNone(emulator.status()['running'])
            with self.assertRaisesRegex(RuntimeError, 'occupied'):
                emulator.stop()
            adb.assert_not_called()

    def test_adb_disappearing_mid_query_is_unknown_not_an_identity(self):
        results = [subprocess.CompletedProcess([], 0, 'device\n', ''),
                   subprocess.CompletedProcess([], 0, '', '')]
        with patch.object(emulator, 'adb', side_effect=results):
            self.assertIsNone(emulator.target_identity())

    def test_start_refuses_wrong_api_on_existing_avd(self):
        with patch.object(emulator, 'target_identity', return_value=emulator.AVD), \
                patch.object(emulator, 'status', return_value={'api': '26', 'boot_completed': True}), \
                patch.object(emulator.subprocess, 'Popen') as launch:
            with self.assertRaisesRegex(RuntimeError, 'Expected API 36'):
                emulator.start()
            launch.assert_not_called()

    def test_stop_waits_for_port_to_close(self):
        with patch.object(emulator, 'target_identity', side_effect=[emulator.AVD, None, None]), \
                patch.object(emulator, 'occupied_ports', side_effect=[[5582], []]), \
                patch.object(emulator, 'adb') as adb, \
                patch.object(emulator.time, 'sleep') as sleep:
            self.assertTrue(emulator.stop()['stopped'])
            adb.assert_called_once_with('emu', 'kill')
            sleep.assert_called_once_with(1)


if __name__ == '__main__':
    unittest.main()
