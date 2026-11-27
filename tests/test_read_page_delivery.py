"""Contiguous read_file pages survive persistence and model delivery in full."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import local_settings
import native_tools
from store import Store
from worker import render_tool_payload


class ReadPageDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-read-pages-')
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.workspace = root / 'project'; self.workspace.mkdir()
        store = Store(root / 'data')
        project = store.add_project('Read pages', self.workspace)
        chat = store.create_chat(project['id'], 'fixture', 'model')
        message = store.add_message(chat['id'], 'assistant', '', 'fixture', 'model', 'pending')
        with patch.object(local_settings, 'tool_services_dir', return_value=root / 'services'):
            self.tools = native_tools.NativeTools({'workspace': str(self.workspace),
                'data_dir': str(root / 'data'), 'project_id': project['id'], 'chat_id': chat['id'],
                'assistant_message_id': message['id'], 'provider': 'fixture', 'model': 'model',
                'run_id': 'read-pages', 'mode': 'full', 'messages': []})
        self.addCleanup(self.tools.close)

    def read_pages(self, raw, encoding='utf-8-sig'):
        (self.workspace / 'large.txt').write_bytes(raw)
        offset, chunks, count = 0, [], 0
        with patch.object(self.tools.store, 'save_command_output',
                          side_effect=AssertionError('File pages must not be previewed')):
            while True:
                count += 1
                args = {'path': 'large.txt', 'offset': offset, 'encoding': encoding}
                result = self.tools.call_readonly('read_file', args)
                self.assertLessEqual(len(json.dumps({'ok': True, 'result': result}, ensure_ascii=False)),
                                     native_tools.READ_PAGE_CHARS)
                self.assertEqual(result['offset'], offset)
                self.assertEqual(result['file_sha256'], hashlib.sha256(raw).hexdigest())
                self.assertEqual(result['replacement_characters'], 0)
                payload = {'ok': True, 'result': result,
                           'evidence': {'message_id': self.tools.assistant_message_id, 'call_id': str(count)}}
                before = copy.deepcopy(payload)
                self.tools.record_tool_receipt('read_file', args, payload, str(count))
                wire = json.loads(render_tool_payload(payload))
                self.assertEqual(wire, before)
                self.assertEqual(self.tools.tool_ledger[-1]['result'], before)
                chunks.append(wire['result']['content'])
                if not result['truncated']:
                    self.assertIsNone(result['next_offset'])
                    self.assertEqual(offset + result['bytes_read'], len(raw))
                    break
                self.assertEqual(result['next_offset'], offset + result['bytes_read'])
                self.assertGreater(result['next_offset'], offset)
                self.assertTrue(result['page_limited'])
                offset = result['next_offset']
                self.assertLess(count, 100)
        self.assertEqual(len(self.tools.tool_ledger), count)
        self.assertEqual(''.join(chunks), raw.decode(encoding))
        return count

    def test_mid_sized_file_is_delivered_whole_despite_old_20k_preview_limit(self):
        self.assertEqual(self.read_pages(b'a' * 26000), 1)

    def test_large_ascii_file_has_real_offsets_and_exact_reassembly(self):
        self.assertGreater(self.read_pages(b'line with source data\n' * 6000), 3)

    def test_utf8_bom_chinese_astral_and_json_escapes_have_no_gaps(self):
        text = ('中文😀"\\\n\x01\t末尾\r\n' * 8000).encode('utf-8-sig')
        self.assertGreater(self.read_pages(text), 3)

    def test_other_multibyte_encoding_keeps_decoder_byte_boundaries(self):
        text = ('中文😀"\\\nnext\n' * 6500).encode('utf-16-le')
        self.assertGreater(self.read_pages(text, 'utf-16-le'), 3)

    def test_utf16_le_bom_selects_byte_order_on_later_pages(self):
        raw = b'\xff\xfe' + ('中文😀"\\\nnext\n' * 6500).encode('utf-16-le')
        self.assertGreater(self.read_pages(raw, 'utf-16'), 3)

    def test_utf16_be_bom_selects_byte_order_on_later_pages(self):
        raw = b'\xfe\xff' + ('中文😀"\\\nnext\n' * 6500).encode('utf-16-be')
        self.assertGreater(self.read_pages(raw, 'utf-16'), 3)

    def test_utf32_le_bom_selects_byte_order_on_later_pages(self):
        raw = b'\xff\xfe\x00\x00' + ('中文😀"\\\nnext\n' * 6500).encode('utf-32-le')
        self.assertGreater(self.read_pages(raw, 'utf-32'), 3)

    def test_utf32_be_bom_selects_byte_order_on_later_pages(self):
        raw = b'\x00\x00\xfe\xff' + ('中文😀"\\\nnext\n' * 6500).encode('utf-32-be')
        self.assertGreater(self.read_pages(raw, 'utf-32'), 3)

    def test_utf8_sig_strips_only_file_bom_not_embedded_page_boundary_bom(self):
        raw = b'\xef\xbb\xbfabcd\xef\xbb\xbfend'
        (self.workspace / 'bom.txt').write_bytes(raw)
        first = self.tools.read_file('bom.txt', max_bytes=7)
        second = self.tools.read_file('bom.txt', offset=first['next_offset'])
        self.assertEqual(first['content'], 'abcd')
        self.assertEqual(second['content'], '\ufeffend')
        self.assertEqual(first['content'] + second['content'], raw.decode('utf-8-sig'))
        self.assertEqual(second['file_sha256'], hashlib.sha256(raw).hexdigest())

    def test_directory_and_search_still_archive_oversized_non_paged_results(self):
        for name in ('list_directory', 'search_text'):
            with self.subTest(name=name):
                payload = {'ok': True, 'result': {'items': ['long path ' * 4000]}}
                self.tools.record_tool_receipt(name, {}, payload, name)
                self.assertIn('full_result_evidence', payload)
                self.assertTrue(payload['truncated'])


if __name__ == '__main__':
    unittest.main()
