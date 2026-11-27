"""Synthetic-only search navigation regression."""
import copy
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import native_tools as nt
from ai_platform.tools.files import FileTools

def fixture(root):
    tools = object.__new__(nt.NativeTools)
    tools.path = lambda value, write=False: (root / value).resolve()
    tools._walk = lambda selected, scan_state=None: selected.rglob('*.txt')
    tools.data = root / 'data'
    return tools

class NavigationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.tools = fixture(self.root)
    def search(self, raw):
        (self.root / 'case.txt').write_bytes(raw)
        with patch('ai_platform.tools.files.shutil.which', return_value=None):
            return self.tools.search_text('case.txt', 'TARGET')
    def test_utf8_bom_multibyte_crlf(self):
        raw = '\ufeff前文😀\r\nTARGET 中文\r\nlast\n'.encode()
        match = self.search(raw)['matches'][0]
        self.assertEqual(match['byte_offset'], raw.index(b'TARGET'))
        page = self.tools.read_file(**match['read_arguments'])
        self.assertTrue(page['content'].startswith('TARGET 中文\r\n'))
        self.assertEqual(page['file_sha256'], hashlib.sha256(raw).hexdigest())
        self.assertEqual(page['replacement_characters'], 0)
    def test_bom_and_embedded_bom(self):
        for match in self.search(b'\xef\xbb\xbfTARGET\n\xef\xbb\xbfTARGET\n')['matches']:
            self.assertTrue(self.tools.read_file(**match['read_arguments'])['content'].startswith(match['text']))
    def test_lossy_decoding_declines(self):
        result = self.search(b'bad\xff\nTARGET\n')
        self.assertEqual(result['engine'], 'python')
        self.assertNotIn('read_arguments', result['matches'][0])
    def test_changed_denied_binary_oversize_preserve_original(self):
        expected = {'matches': [{'path': 'case.txt', 'line': 1, 'text': 'TARGET'}], 'engine': 'rg'}
        for raw in (b'changed\n', b'TARGET\x00', b'TARGET' + b'x' * nt.MAX_FILE):
            (self.root / 'case.txt').write_bytes(raw)
            with patch.object(FileTools, 'search_text', return_value=copy.deepcopy(expected)):
                self.assertEqual(self.tools.search_text('.', 'TARGET'), expected)
        def denied(*args, **kwargs): raise nt.ToolError('credential_path', 'denied')
        self.tools.path = denied
        with patch.object(FileTools, 'search_text', return_value=copy.deepcopy(expected)):
            self.assertEqual(self.tools.search_text('.', 'TARGET'), expected)
    def test_limits_unchanged(self):
        (self.root / 'case.txt').write_text('TARGET\nTARGET\n')
        with patch('ai_platform.tools.files.shutil.which', return_value=None):
            result = self.tools.search_text('case.txt', 'TARGET', max_results=1)
            self.assertEqual(len(result['matches']), 1)
            self.assertEqual(result['truncation_reason'], 'result_limit')
            with self.assertRaises(nt.ToolError): self.tools.search_text('case.txt', '')
    def test_current_version_and_write_conflict(self):
        args = self.search(b'TARGET old\n')['matches'][0]['read_arguments']
        old = self.tools.read_file(**args)
        (self.root / 'case.txt').write_bytes(b'TARGET new\n')
        self.assertNotEqual(old['file_sha256'], self.tools.read_file(**args)['file_sha256'])
        with self.assertRaises(nt.ToolError) as caught:
            self.tools._file_tools().write_file('case.txt', 'replacement', expected_sha256=old['file_sha256'])
        self.assertEqual(caught.exception.code, 'conflict')
    def test_rg_receipt(self):
        (self.root / 'case.txt').write_bytes(b'head\nTARGET one\nTARGET two\n')
        original = {'engine': 'rg', 'matches': [
            {'path': 'case.txt', 'line': 2, 'text': 'TARGET one'},
            {'path': 'case.txt', 'line': 3, 'text': 'TARGET two'}]}
        with patch.object(FileTools, 'search_text', return_value=copy.deepcopy(original)):
            result = self.tools.search_text('.', 'TARGET')
        for match in result['matches']:
            self.assertTrue(self.tools.read_file(**match['read_arguments'])['content'].startswith(match['text']))
    def test_grouped_file_is_read_once_and_deadline_skips(self):
        target = self.root / 'case.txt'
        target.write_bytes(b'TARGET one\nTARGET two\n')
        original = {'matches': [{'path': 'case.txt', 'line': n, 'text': 'TARGET '+word}
                                for n, word in ((1, 'one'), (2, 'two'))]}
        opened = []
        real_open = Path.open
        def track(path, *args, **kwargs):
            opened.append(path)
            return real_open(path, *args, **kwargs)
        with patch.object(FileTools, 'search_text', return_value=copy.deepcopy(original)), patch.object(Path, 'open', track):
            result = self.tools.search_text('.', 'TARGET')
        self.assertEqual(len(opened), 1)
        self.assertTrue(all('read_arguments' in m for m in result['matches']))
        with patch.object(FileTools, 'search_text', return_value=copy.deepcopy(original)), patch.object(nt.time, 'monotonic', side_effect=[0, 2]):
            self.assertEqual(self.tools.search_text('.', 'TARGET'), original)

    def test_aggregate_budget(self):
        matches = []
        for n in range(5):
            name = str(n)+'.txt'
            (self.root / name).write_bytes(b'TARGET\n' + b'x' * (nt.MAX_FILE-7))
            matches.append({'path': name, 'line': 1, 'text': 'TARGET'})
        with patch.object(FileTools, 'search_text', return_value={'matches': matches}), patch.object(nt.time, 'monotonic', return_value=0):
            result = self.tools.search_text('.', 'TARGET')
        self.assertEqual(sum('read_arguments' in m for m in result['matches']), 4)

    def test_real_rg_if_present(self):
        import shutil
        if not shutil.which('rg'): self.skipTest('rg not on PATH')
        (self.root / 'case.txt').write_bytes('前文😀\nTARGET body\n'.encode())
        match = self.tools.search_text('case.txt', 'TARGET')['matches'][0]
        self.assertTrue(self.tools.read_file(**match['read_arguments'])['content'].startswith('TARGET body'))

if __name__ == '__main__': unittest.main()
