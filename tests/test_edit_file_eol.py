"""Logical newline matching preserves untouched bytes and each local EOL."""
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from native_tools import NativeTools, ToolError


class EditFileEolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='edit-eol-')
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        (root / 'project').mkdir()
        self.tools = NativeTools({'provider': 'fixture', 'model': 'm', 'mode': 'full',
            'workspace': str(root / 'project'), 'data_dir': str(root / 'data'),
            'run_id': 'eol', 'project_id': 'p', 'messages': [{'role': 'user', 'content': 'q'}]})
        self.addCleanup(self.tools.close)
        self.path = root / 'project' / 'sample.txt'

    def test_lf_argument_edits_crlf_without_rewriting_other_bytes(self):
        original = b'\xef\xbb\xbfhead\r\nalpha\r\nbeta\r\ntail\r\n'
        self.path.write_bytes(original)
        result = self.tools.edit_file(str(self.path), 'alpha\nbeta', 'ALPHA\nBETA\nEXTRA',
            expected_sha256=hashlib.sha256(original).hexdigest())
        self.assertEqual(self.path.read_bytes(), b'\xef\xbb\xbfhead\r\nALPHA\r\nBETA\r\nEXTRA\r\ntail\r\n')
        self.assertEqual(Path(result['backup']).read_bytes(), original)

    def test_mixed_file_preserves_matched_and_unmatched_line_endings(self):
        original = b'head\r\na\r\nb\nc\rtail\n'
        self.path.write_bytes(original)
        self.tools.edit_file(str(self.path), 'a\nb\nc', 'A\nB\nC')
        self.assertEqual(self.path.read_bytes(), b'head\r\nA\r\nB\nC\rtail\n')

    def test_repeated_occurrences_use_their_own_local_line_endings(self):
        self.path.write_bytes(b'a\r\nb\r\na\nb\n')
        self.tools.edit_file(str(self.path), 'a\nb', 'A\nB', expected_count=2)
        self.assertEqual(self.path.read_bytes(), b'A\r\nB\r\nA\nB\n')

    def test_logical_ambiguity_rejects_without_mutation(self):
        original = b'a\r\nb\na\nb\n'
        self.path.write_bytes(original)
        with self.assertRaises(ToolError):
            self.tools.edit_file(str(self.path), 'a\nb', 'A\nB')
        self.assertEqual(self.path.read_bytes(), original)


if __name__ == '__main__':
    unittest.main()
