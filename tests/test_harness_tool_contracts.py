"""Offline contract tests for bounded, resumable tool results. No real network or model."""
import io
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)

import native_tools as nt
import plugin_web as web
import work_plugins as wp
import worker


class MemoryPath:
    def __init__(self, raw, name='synthetic.txt'):
        self.raw, self.name = raw, name

    def __str__(self):
        return self.name

    def open(self, mode):
        assert mode == 'rb'
        return io.BytesIO(self.raw)

    def stat(self):
        return SimpleNamespace(st_size=len(self.raw))

    def read_text(self, **kwargs):
        return self.raw.decode(kwargs.get('encoding', 'utf-8'), errors=kwargs.get('errors', 'strict'))

    def is_file(self):
        return True


def native_for(raw):
    value = object.__new__(nt.NativeTools)
    value.path = lambda *args, **kwargs: MemoryPath(raw)
    return value


class FilePageContracts(unittest.TestCase):
    def assert_pages(self, text, max_bytes=262144, encoding='utf-8', raw=None):
        raw = text.encode(encoding) if raw is None else raw
        native = native_for(raw)
        offset, pieces, limited = 0, [], False
        for _ in range(2000):
            result = native.read_file('synthetic.txt', encoding=encoding, offset=offset, max_bytes=max_bytes)
            serialized = json.dumps({'ok': True, 'result': result}, ensure_ascii=False)
            self.assertLess(len(serialized), 150000)
            self.assertLessEqual(len(serialized), nt.MAX_READ_RESULT_CHARS)
            self.assertEqual(result['replacement_characters'], 0)
            self.assertEqual(result['offset'], offset)
            self.assertLessEqual(result['bytes_read'], max_bytes)
            self.assertEqual(result['requested_max_bytes'], max_bytes)
            pieces.append(result['content'])
            limited |= result['page_limited']
            if not result['truncated']:
                self.assertIsNone(result['next_offset'])
                self.assertEqual(offset + result['bytes_read'], len(raw))
                break
            self.assertEqual(result['next_offset'], offset + result['bytes_read'])
            self.assertGreater(result['next_offset'], offset)
            offset = result['next_offset']
        else:
            self.fail('File pagination did not terminate')
        self.assertEqual(''.join(pieces), text)
        return limited

    def test_default_ascii_and_explicit_max_pages_keep_all_bytes(self):
        for maximum in (262144, nt.MAX_FILE):
            with self.subTest(max_bytes=maximum):
                self.assertTrue(self.assert_pages('A' * 1100000, maximum))

    def test_json_escaping_cannot_drop_cursor_or_content(self):
        text = ('"\\\n\r\t\x01中文😀' * 30000)
        for maximum in (262144, nt.MAX_FILE):
            with self.subTest(max_bytes=maximum):
                self.assertTrue(self.assert_pages(text, maximum))

    def test_utf8_boundaries_bom_and_small_page(self):
        self.assert_pages('中文😀abcdef' * 100, 7)
        self.assert_pages('中文😀abcdef' * 100, 7, encoding='utf-8-sig')
        native = native_for('中文😀'.encode('utf-8'))
        result = native.read_file('synthetic.txt', offset=1, max_bytes=7)
        self.assertEqual(result['offset'], 3)
        self.assertEqual(result['content'], '文')
        self.assertEqual(result['next_offset'], 6)
        with self.assertRaises(nt.ToolError) as caught:
            native.read_file('synthetic.txt', max_bytes=1)
        self.assertEqual(caught.exception.code, 'range')

    def test_explicit_single_byte_encoding_preserves_byte_offsets(self):
        self.assertTrue(self.assert_pages('é' * 300000, encoding='latin-1'))

    def test_multibyte_encodings_keep_boundary_when_budget_shrinks(self):
        text = ('中文😀"\\\n\x01' * 30000)
        for encoding in ('utf-16-le', 'gb18030'):
            with self.subTest(encoding=encoding):
                self.assertTrue(self.assert_pages(text, nt.MAX_FILE, encoding=encoding))

    def test_empty_and_end_of_file_remain_complete(self):
        for raw, offset in ((b'', 0), (b'abc', 3), (b'abc', 8)):
            result = native_for(raw).read_file('synthetic.txt', offset=offset)
            self.assertEqual(result['content'], '')
            self.assertFalse(result['truncated'])
            self.assertIsNone(result['next_offset'])

    def test_real_worker_preserves_structured_page_and_cursor(self):
        page = native_for(b'A' * 300000).read_file('synthetic.txt')
        received = []

        class FakeTools:
            schemas = []
            def __init__(self, *args, **kwargs): pass
            def call(self, *args, **kwargs): return page

        class FakeSession:
            def __init__(self, *args, **kwargs): self.n = 0
            def step(self, tool_results=None, **kwargs):
                self.n += 1
                if self.n == 1:
                    return {'calls': [{'id': 'c1', 'name': 'read_file', 'arguments': {'path': 'synthetic.txt'}}]}
                received.append(json.loads(tool_results[0]['content']))
                return {'text': 'done', 'calls': []}

        request = {'data_dir': 'unused', 'provider': 'synthetic', 'model': 'synthetic',
                   'messages': [{'role': 'user', 'content': 'synthetic'}],
                   'max_tokens': 10, 'max_steps': 2, 'timeout': 0, 'mode': 'full'}
        with (patch.object(worker.transport, 'configure'),
              patch.object(worker, 'Inbox', return_value=SimpleNamespace(enabled=False, take=lambda: [],
                                                                   check_cancelled=lambda: None,
                                                                   final_notes=lambda has_budget: [])),
              patch.object(worker, 'system_prompt_parts', return_value=('', '')),
              patch.object(worker, 'emit')):
            worker._run(request, session_factory=FakeSession, tools_factory=FakeTools)
        self.assertEqual(received, [{'ok': True, 'result': page}])
        self.assertGreater(received[0]['result']['next_offset'], 0)


class SearchCoverageContracts(unittest.TestCase):
    def native(self):
        value = object.__new__(nt.NativeTools)
        value.elevated = False
        root = SimpleNamespace(is_file=lambda: False)
        value.path = lambda path: root if path == 'synthetic-root' else MemoryPath(b'needle\n', str(path))
        return value

    def search(self, names, **kwargs):
        with (patch.object(nt.os, 'walk', return_value=iter([('synthetic-root', [], names)])),
              patch.object(nt.shutil, 'which', return_value=None)):
            return self.native().search_text('synthetic-root', 'needle', glob='*.py', **kwargs)

    def test_hidden_walk_cap_is_explicit(self):
        result = self.search([f'f{i}.txt' for i in range(10000)] + ['target.py'])
        self.assertEqual(result['matches'], [])
        self.assertTrue(result['truncated'])
        self.assertEqual(result['truncation_reason'], 'walk_limit')

    def test_exhausted_inventory_is_complete_and_target_is_found(self):
        empty = self.search([f'f{i}.txt' for i in range(10000)])
        self.assertFalse(empty['truncated'])
        self.assertIsNone(empty['truncation_reason'])
        found = self.search(['one.txt', 'target.py'])
        self.assertEqual(found['matches'][0]['text'], 'needle')
        self.assertFalse(found['truncated'])

    def test_result_limit_and_walk_error_remain_explicit(self):
        result = self.search(['one.py', 'two.py'], max_results=1)
        self.assertTrue(result['truncated'])
        self.assertEqual(result['truncation_reason'], 'result_limit')
        def failed_walk(*args, **kwargs):
            kwargs['onerror'](PermissionError('synthetic'))
            return iter([])
        with patch.object(nt.os, 'walk', side_effect=failed_walk):
            result = self.native().search_text('synthetic-root', 'needle')
        self.assertTrue(result['truncated'])
        self.assertEqual(result['truncation_reason'], 'walk_error')


class WebPageContracts(unittest.TestCase):
    def call(self, raw, arguments, kind='text/plain'):
        runtime = object.__new__(wp.PluginRuntime)
        runtime.native = SimpleNamespace(data=Path('unused'))
        runtime.bindings = {'web_read': ('web', web, web.SPECS['web'][0])}
        with (patch.object(wp, '_settings', return_value={}),
              patch.object(web, '_fetch', return_value=(raw, kind, 'utf-8', 'https://example.invalid'))):
            result = runtime.call('web_read', {'url': 'https://example.invalid', **arguments})
        self.assertLess(len(json.dumps(result, ensure_ascii=False)), wp.MAX_PLUGIN_RESULT_CHARS)
        return result

    def test_advertised_max_returns_all_text_through_pages(self):
        for text in ('A' * 100000, '"\\\n\r\t\x01中文😀' * 20000):
            with self.subTest(kind=text[:12]):
                offset, pieces, limited = 0, [], False
                for _ in range(100):
                    result = self.call(text.encode(), {'max_chars': 100000, 'offset': offset})
                    self.assertEqual(result['offset'], offset)
                    self.assertEqual(result['total_chars'], len(text))
                    pieces.append(result['text'])
                    limited |= result['page_limited']
                    if not result['truncated']:
                        self.assertIsNone(result['next_offset'])
                        break
                    self.assertEqual(result['next_offset'], offset + len(result['text']))
                    self.assertGreater(result['next_offset'], offset)
                    offset = result['next_offset']
                else:
                    self.fail('Web pagination did not terminate')
                self.assertTrue(limited)
                self.assertEqual(''.join(pieces), text)

    def test_large_links_metadata_and_body_fit_runtime_budget(self):
        links = ''.join(f'<a href="/{i}/' + 'x' * 3500 + '">' + '&quot;' * 500 + '</a>' for i in range(80))
        html = ('<title>' + '&quot;' * 1000 + '</title><main>' + '正文' * 30000 + links + '</main>').encode()
        result = self.call(html, {'max_chars': 100000}, kind='text/html')
        self.assertTrue(result['links_truncated'])
        self.assertTrue(result['truncated'])
        self.assertGreater(result['next_offset'], 0)
        for link in result['links']:
            self.assertTrue(link['url'].startswith('https://example.invalid/'))
            self.assertTrue(link['url'].endswith('x' * 3500))

    def test_existing_default_small_page_and_invalid_offsets(self):
        result = self.call(b'A' * 1500, {'max_chars': 1000})
        self.assertEqual(result['text'], 'A' * 1000)
        self.assertEqual(result['next_offset'], 1000)
        self.assertFalse(result['page_limited'])
        result = self.call(b'abc', {'offset': 3})
        self.assertEqual(result['text'], '')
        self.assertFalse(result['truncated'])
        for value in (-1, True, 1.5, '1'):
            with self.subTest(offset=value), self.assertRaises(nt.ToolError):
                self.call(b'abc', {'offset': value})


if __name__ == '__main__':
    unittest.main()
