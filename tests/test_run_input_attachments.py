"""Mid-run supplements: immediate by default and able to carry attachments. Synthetic data; no model calls."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
import uuid

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import mw_paths  # noqa: E402,F401  (module folders under src/)
sys.path.insert(0, str(APP / 'vendor'))
import attachments
import cli_agy_acp
import cli_claude
import cli_codex
import cli_kimi
import providers
import server
import worker

PNG = bytes.fromhex('89504e470d0a1a0a0000000d4948445200000001000000010806000000'
                    '1f15c4890000000d49444154789c63f8cfc0f01f0005000201a5f1cd8a0000000049454e44ae426082')


class ServerSupplementTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name); (root / 'p').mkdir(); (root / 'q').mkdir()
        self.app = server.Workbench(root / 'data', worker=Path(__file__)); self.addCleanup(self.app.shutdown)
        self.project = self.app.store.add_project('P', root / 'p')
        self.other = self.app.store.add_project('Q', root / 'q')
        self.chat = self.app.store.create_chat(self.project['id'], 'agy_cli', 'fixture-model')
        self.run_id = uuid.uuid4().hex
        self.run = {'id': self.run_id, 'chat_id': self.chat['id'], 'provider': 'agy_cli', 'model': 'fixture-model',
                    'status': 'running', 'cancel': False, 'events': [], 'inputs': [], 'waiting': None, 'tools': []}
        self.app.runs[self.run_id] = self.run
        (self.app.inbox_root / self.run_id).mkdir(parents=True)
        self.caps = {'supports_input': True, 'supports_images': True, 'supports_send_now': True}
        for target, value in ((server.Workbench, '_is_cli_source'), (server.Workbench, '_accepts_cli_input')):
            patcher = mock.patch.object(target, value, return_value=True); patcher.start(); self.addCleanup(patcher.stop)
        patcher = mock.patch('cli_registry.capabilities', side_effect=lambda *a, **k: dict(self.caps)); patcher.start(); self.addCleanup(patcher.stop)
        patcher = mock.patch.object(providers, 'get_provider', return_value={'protocol': 'cli_agy'}); patcher.start(); self.addCleanup(patcher.stop)

    def inbox(self):
        return [json.loads(p.read_text(encoding='utf-8')) for p in sorted((self.app.inbox_root / self.run_id).glob('*.json'))]

    def test_supplement_is_immediate_by_default_where_supported(self):
        data = self.app.run_input({'run_id': self.run_id, 'text': '换成绿色'})
        self.assertTrue(data['send_now']); self.assertEqual(data['delivery'], 'immediate')
        self.caps['supports_send_now'] = False
        data = self.app.run_input({'run_id': self.run_id, 'text': '再补一句'})
        self.assertFalse(data['send_now'])
        with self.assertRaises(ValueError):
            self.app.run_input({'run_id': self.run_id, 'text': 'x', 'send_now': True})

    def test_image_supplement_writes_validated_blocks_and_metadata(self):
        image = attachments.create(self.app.store, self.project['id'], 'shot.png', PNG)
        data = self.app.run_input({'run_id': self.run_id, 'text': '', 'attachment_ids': [image['id']]})
        self.assertEqual(data['attachments'][0]['id'], image['id'])
        saved = self.inbox()[0]
        self.assertEqual(saved['text'], '')
        self.assertEqual([b['type'] for b in saved['blocks']], ['text', 'image'])
        self.assertEqual(saved['blocks'][1]['mime'], 'image/png')
        self.assertEqual(self.run['events'][-1]['attachments'][0]['name'], 'shot.png')
        self.assertNotIn('path', json.dumps(self.run['events']))

    def test_rejections(self):
        image = attachments.create(self.app.store, self.project['id'], 'a.png', PNG)
        foreign = attachments.create(self.app.store, self.other['id'], 'b.png', PNG)
        with self.assertRaises(ValueError):
            self.app.run_input({'run_id': self.run_id, 'text': '', 'attachment_ids': [foreign['id']]})
        self.caps['supports_images'] = False
        with self.assertRaisesRegex(ValueError, '不代表模型不支持'):
            self.app.run_input({'run_id': self.run_id, 'text': 'x', 'attachment_ids': [image['id']]})
        self.caps['supports_images'] = True
        self.run['waiting'] = 'q1'
        with self.assertRaisesRegex(ValueError, '回答提问时不能带附件'):
            self.app.run_input({'run_id': self.run_id, 'text': '选 B', 'attachment_ids': [image['id']]})
        self.run['waiting'] = None
        with self.assertRaises(ValueError):
            self.app.run_input({'run_id': self.run_id, 'text': '  '})
        self.assertEqual(self.inbox(), [])

    def test_native_api_supplement_attachments_are_refused_not_dropped(self):
        image = attachments.create(self.app.store, self.project['id'], 'a.png', PNG)
        with mock.patch.object(server.Workbench, '_is_cli_source', return_value=False):
            with self.assertRaisesRegex(ValueError, 'API 来源'):
                self.app.run_input({'run_id': self.run_id, 'text': 'x', 'attachment_ids': [image['id']]})
            self.assertFalse(self.app.run_input({'run_id': self.run_id, 'text': '纯文字仍可'})['send_now'])


class WorkerAndAdapterTests(unittest.TestCase):
    BLOCKS = [{'type': 'text', 'text': '用户提供的附件 "a.png"。'}, {'type': 'image', 'mime': 'image/png', 'data': 'QUJD'}]

    def test_inbox_keeps_image_only_note_and_rejects_bad_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_id = uuid.uuid4().hex; folder = Path(tmp) / 'run-inbox' / run_id; folder.mkdir(parents=True)
            (folder / '000001.json').write_text(json.dumps({'id': 'n1', 'kind': 'note', 'text': '', 'blocks': self.BLOCKS}))
            (folder / '000002.json').write_text(json.dumps({'id': 'n2', 'kind': 'note', 'text': '',
                'blocks': [{'type': 'image', 'mime': 'image/svg+xml', 'data': 'x'}]}))
            notes = worker.Inbox({'data_dir': tmp, 'run_id': run_id, 'interactive': True}).take()
        self.assertEqual([n['id'] for n in notes], ['n1'])
        self.assertEqual(notes[0]['blocks'], self.BLOCKS)

    def test_claude_supplement_becomes_image_content(self):
        content = cli_claude.note_message({'text': '看这个', 'blocks': self.BLOCKS})
        self.assertEqual(content[0]['text'], cli_claude.SUPPLEMENT_PREFIX + '看这个')
        self.assertEqual(content[-1], {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': 'QUJD'}})
        self.assertEqual(cli_claude.note_message({'text': '纯文字'}), cli_claude.SUPPLEMENT_PREFIX + '纯文字')

    def test_codex_steer_input_carries_data_url(self):
        items = cli_codex.steer_input([{'text': '看这个', 'blocks': self.BLOCKS}, {'text': '第二条'}])
        self.assertEqual(items[0], {'type': 'text', 'text': '看这个'})
        self.assertIn({'type': 'image', 'url': 'data:image/png;base64,QUJD'}, items)
        self.assertEqual(items[-1], {'type': 'text', 'text': '第二条'})

    def test_kimi_note_blocks_respect_declared_image_support(self):
        events = []
        blocks = cli_kimi.note_blocks([{'text': '看这个', 'blocks': self.BLOCKS}], True, lambda *a, **k: events.append(k))
        self.assertIn({'type': 'image', 'mimeType': 'image/png', 'data': 'QUJD'}, blocks)
        blocks = cli_kimi.note_blocks([{'text': '看这个', 'blocks': self.BLOCKS}], False, lambda *a, **k: events.append(k))
        self.assertFalse(any(b['type'] == 'image' for b in blocks))
        self.assertTrue(any('未送达' in e.get('text', '') for e in events))

    def test_agy_note_prompt(self):
        self.assertEqual(cli_agy_acp.note_prompt([{'text': 'a'}, {'text': 'b'}]), 'a\n\nb')
        blocks = cli_agy_acp.note_prompt([{'text': '看这个', 'blocks': self.BLOCKS}])
        self.assertEqual(blocks[-1], {'type': 'image', 'mimeType': 'image/png', 'data': 'QUJD'})


if __name__ == '__main__':
    unittest.main()
