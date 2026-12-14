"""Real stdio coverage for the JSON-lines transport shared by CLI adapters."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401
from cli_adapter_common import JsonProcess, isolated_environment


class JsonProcessTests(unittest.TestCase):
    def test_large_utf8_record_and_following_frames(self):
        child = r'''
import sys
output = sys.stdout.buffer
output.write(sys.stdin.buffer.readline())
output.write(b'invalid\n[]\n{"done":true}')
'''
        process = JsonProcess([sys.executable, '-c', child], ROOT, isolated_environment())
        self.addCleanup(process.close)
        message = '猫🙂' * 700_000
        process.send({'text': message})
        received = process.receive(timeout=10)
        self.assertTrue(received.get('text') == message, 'large UTF-8 frame did not round-trip')
        self.assertEqual(process.receive(timeout=10), {'_invalid': 'not_json'})
        self.assertEqual(process.receive(timeout=10), {'_invalid': 'not_object'})
        self.assertEqual(process.receive(timeout=10), {'done': True})
        self.assertIsNone(process.receive(timeout=10))
