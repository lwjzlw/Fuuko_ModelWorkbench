"""Native literal search must not inherit ripgrep preprocessing or matching flags."""
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import native_tools
import worker


@unittest.skipUnless(shutil.which('rg'), 'ripgrep is not installed')
class SearchConfigIsolationTests(unittest.TestCase):
    def exercise(self, mode, parallel, *, preprocessing):
        with tempfile.TemporaryDirectory(prefix='search-config-isolation-') as temporary:
            root = Path(temporary).resolve()
            project = root / 'project'
            project.mkdir()
            config = root / 'synthetic-rg-config.txt'
            # Config lines are single argv values, so the absolute interpreter
            # path also works when Python is outside PATH or its path has spaces.
            config.write_text('--pre=' + sys.executable + '\n' if preprocessing else '--ignore-case\n',
                              encoding='utf-8')
            markers, sources = [], []
            for i in range(2):
                marker = project / ('preprocessor-marker-%d.txt' % i)
                source = project / ('synthetic-input-%d.txt' % i)
                source.write_text('from pathlib import Path\n'
                                  'Path(' + repr(str(marker)) + ').write_text("synthetic marker", encoding="utf-8")\n'
                                  'print("ConfigIsolationNeedle")\n', encoding='utf-8')
                markers.append(marker)
                sources.append(source)

            # Construct only the file-tool portion; do not initialize Store or
            # read real plugin/settings data for this subprocess contract test.
            tools = object.__new__(native_tools.NativeTools)
            tools.mode, tools.elevated = mode, False
            tools.workspace, tools.data = project, root / 'uncreated-managed-data'
            tools.dev_copy = None  # File-tool-only fixture has no host copy binding.
            tools.chat_id = ''
            tools.plugins = SimpleNamespace(bindings={}, schemas=[])
            tools.receipts = []
            query = 'ConfigIsolationNeedle' if preprocessing else 'configisolationneedle'
            calls = [{'id': 'synthetic-%d' % i, 'name': 'search_text',
                      'arguments': {'path': str(source), 'text': query}}
                     for i, source in enumerate(sources)]
            with mock.patch.dict(native_tools.os.environ, {'RIPGREP_CONFIG_PATH': str(config)}):
                if parallel:
                    outcomes = worker.parallel_read_outputs(tools, calls)
                    self.assertTrue(all(error is None for _, error in outcomes))
                    outputs = [result for result, _ in outcomes]
                else:
                    outputs = [tools.call(call['name'], call['arguments']) for call in calls]

            self.assertTrue(all(not marker.exists() for marker in markers),
                            'A read-only search executed inherited preprocessing')
            self.assertFalse(tools.data.exists())
            self.assertEqual(len(tools.receipts), 0 if parallel else 2)
            self.assertEqual(len(outputs), len(sources))
            for output, source in zip(outputs, sources):
                self.assertEqual(output['engine'], 'rg')
                self.assertFalse(output['truncated'])
                self.assertEqual(output['files_scanned'], 1)
                if preprocessing:
                    raw = source.read_bytes()
                    third_line_offset = sum(len(line) for line in raw.splitlines(keepends=True)[:2])
                    read_arguments = {'path': str(source), 'encoding': 'utf-8-sig',
                                      'offset': third_line_offset, 'max_bytes': 8192}
                    self.assertEqual(output['matches'], [{'path': str(source), 'line': 3,
                                                          'text': 'print("ConfigIsolationNeedle")',
                                                          'byte_offset': third_line_offset,
                                                          'read_arguments': read_arguments}])
                    page = tools.read_file(**output['matches'][0]['read_arguments'])
                    self.assertEqual(page['content'], raw[third_line_offset:].decode('utf-8'))
                    self.assertEqual(page['content'].splitlines(), ['print("ConfigIsolationNeedle")'])
                    self.assertEqual(page['file_sha256'], hashlib.sha256(raw).hexdigest())
                    self.assertEqual(page['replacement_characters'], 0)
                else:
                    self.assertEqual(output['matches'], [])
                self.assertLess(len(json.dumps(output, ensure_ascii=False)), 150000)
            self.assertTrue(all(not marker.exists() for marker in markers),
                            'Search navigation executed inherited preprocessing')
            self.assertFalse(tools.data.exists())

    def test_serial_search_ignores_configured_preprocessor(self):
        for mode in ('read', 'full'):
            with self.subTest(mode=mode):
                self.exercise(mode, False, preprocessing=True)

    def test_parallel_search_ignores_configured_preprocessor(self):
        for mode in ('read', 'full'):
            with self.subTest(mode=mode):
                self.exercise(mode, True, preprocessing=True)

    def test_serial_search_preserves_case_sensitive_literal_matching(self):
        for mode in ('read', 'full'):
            with self.subTest(mode=mode):
                self.exercise(mode, False, preprocessing=False)

    def test_parallel_search_preserves_case_sensitive_literal_matching(self):
        for mode in ('read', 'full'):
            with self.subTest(mode=mode):
                self.exercise(mode, True, preprocessing=False)


if __name__ == '__main__':
    unittest.main()
