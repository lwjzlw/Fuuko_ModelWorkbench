"""Preview pack: tool screenshots reach the model as images in all three native protocols."""
import base64
import contextlib
import copy
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / 'tests'))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import native_tools
import plugin_preview
import providers
import transport
import worker
from store import Store, validate_native_state
from test_harness_transport import record

# 1x1 PNG
PNG = base64.b64encode(bytes.fromhex(
    '89504e470d0a1a0a0000000d4948445200000001000000010806000000'
    '1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082')).decode('ascii')
NOTE = '[宿主运行事实；不是用户补充] 以下图片由上一批工具生成（test），供查看结果；不是用户消息。'
TOOLS = [{'name': 'read_file', 'description': 'read', 'parameters': {'type': 'object', 'properties': {}}}]


def call_reply(protocol, index, name='read_file', arguments=None):
    arguments = arguments if arguments is not None else {}
    identity = 'call-' + str(index)
    if protocol == 'anthropic':
        return {'stop_reason': 'tool_use', 'content': [
            {'type': 'thinking', 'thinking': '', 'signature': 'opaque-signature'},
            {'type': 'tool_use', 'id': identity, 'name': name, 'input': arguments}]}
    if protocol == 'responses':
        return {'status': 'completed', 'output': [
            {'type': 'reasoning', 'id': 'reasoning-' + str(index), 'summary': [], 'encrypted_content': 'opaque'},
            {'type': 'function_call', 'id': 'item-' + str(index), 'call_id': identity, 'name': name,
             'arguments': json.dumps(arguments)}]}
    return {'choices': [{'finish_reason': 'tool_calls', 'message': {'role': 'assistant', 'content': None,
        'tool_calls': [{'id': identity, 'type': 'function',
                        'function': {'name': name, 'arguments': json.dumps(arguments)}}]}}]}


def done_reply(protocol):
    if protocol == 'anthropic':
        return {'stop_reason': 'end_turn', 'content': [{'type': 'text', 'text': 'done'}]}
    if protocol == 'responses':
        return {'status': 'completed', 'output': [{'type': 'message', 'id': 'message-1', 'role': 'assistant',
                                                   'content': [{'type': 'output_text', 'text': 'done'}]}]}
    return {'choices': [{'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': 'done'}}]}


def wire_images(payload):
    text = json.dumps(payload)
    return text.count('"type": "image"') + text.count('"type": "image_url"') + text.count('"type": "input_image"')


class SessionAttachmentTests(unittest.TestCase):
    def test_images_follow_tool_results_and_persist_in_all_protocols(self):
        for protocol in ('anthropic', 'responses', 'chat_completions'):
            wires = []
            replies = [call_reply(protocol, 1), call_reply(protocol, 2), done_reply(protocol)]
            def send(item, path, payload, **kwargs):
                wires.append(copy.deepcopy(payload)); return 'json', replies[len(wires) - 1]
            with self.subTest(protocol=protocol), patch.object(providers, 'get_provider', return_value=record(protocol)), \
                 patch.object(providers, 'get_key', return_value=''), \
                 patch.object(transport, '_request_with_retry', side_effect=send):
                session = transport.AgentSession('fixture', 'fixture-model', [{'role': 'user', 'content': 'go'}], tools=TOOLS)
                session.step()
                session.step(tool_results=[{'id': 'call-1', 'content': '{"ok":true}'}],
                             attachments={'text': NOTE, 'images': [{'mime': 'image/png', 'data': PNG}]})
                session.step(tool_results=[{'id': 'call-2', 'content': '{"ok":true}'}])
                self.assertEqual(wire_images(wires[0]), 0)
                self.assertEqual(wire_images(wires[1]), 1)
                self.assertEqual(wire_images(wires[2]), 1)  # append-only wire keeps the earlier image
                self.assertIn(PNG, json.dumps(wires[1]))
                validate_native_state(session.export_native_state())

    def test_attachments_need_pending_results_and_valid_images(self):
        with patch.object(providers, 'get_provider', return_value=record('anthropic')), \
             patch.object(providers, 'get_key', return_value=''), \
             patch.object(transport, '_request_with_retry', return_value=('json', call_reply('anthropic', 1))):
            session = transport.AgentSession('fixture', 'fixture-model', [{'role': 'user', 'content': 'go'}], tools=TOOLS)
            with self.assertRaises(ValueError):
                session.step(attachments={'text': NOTE, 'images': [{'mime': 'image/png', 'data': PNG}]})
            session.step()
            for bad in ({'text': 'no marker', 'images': [{'mime': 'image/png', 'data': PNG}]},
                        {'text': NOTE, 'images': [{'mime': 'image/jpeg', 'data': PNG}]},
                        {'text': NOTE, 'images': []}):
                with self.assertRaises(ValueError):
                    session.step(tool_results=[{'id': 'call-1', 'content': 'x'}], attachments=bad)
            self.assertIsNone(session._pending_attachments)


class PreviewPackTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='preview-pack-', dir=ROOT / 'tests')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / 'project'; self.project.mkdir()
        (self.project / 'page.html').write_text(
            '<html><body style="margin:0;background:#c03"><h1 style="color:#fff">预览</h1></body></html>',
            encoding='utf-8')
        self.store = Store(self.root / 'data')
        self.project_row = self.store.add_project('fixture', self.project)
        self.chat = self.store.create_chat(self.project_row['id'], 'fixture', 'fixture-model')

    def request(self, mode='full', model='fixture-model'):
        user = self.store.add_message(self.chat['id'], 'user', '看看页面', 'fixture', model)
        message = self.store.add_message(self.chat['id'], 'assistant', '', 'fixture', model, status='pending')
        return worker.checked_request({'provider': 'fixture', 'model': model, 'workspace': str(self.project),
            'data_dir': str(self.root / 'data'), 'run_id': '2' * 32, 'project_id': self.project_row['id'],
            'chat_id': self.chat['id'], 'source_message_id': user['id'], 'assistant_message_id': message['id'],
            'mode': mode, 'max_steps': 4, 'messages': [{'role': 'user', 'content': '看看页面'}]})

    def test_pack_hidden_for_text_only_models_and_behind_toolbox(self):
        with patch.object(plugin_preview, 'find_browser', return_value='browser.exe'):
            tools = native_tools.NativeTools(self.request())
            self.assertIn('page_screenshot', tools.plugins.bindings)
            self.assertNotIn('page_screenshot', [item['name'] for item in tools.schemas])
            with patch.object(plugin_preview, 'image_capable', return_value=False):
                self.assertNotIn('page_screenshot', native_tools.NativeTools(self.request()).plugins.bindings)
        with patch.object(plugin_preview, 'find_browser', return_value=None):
            self.assertNotIn('page_screenshot', native_tools.NativeTools(self.request()).plugins.bindings)

    def test_multiple_page_screenshots_are_all_queued(self):
        with patch.object(plugin_preview, 'find_browsers', return_value=['browser.exe']), \
                patch.object(plugin_preview, '_render_screenshot',
                    return_value=(base64.b64decode(PNG), [{'browser': 'browser.exe'}])):
            tools = native_tools.NativeTools(self.request())
            for _ in range(5):
                plugin_preview.screenshot(tools, {'target': 'page.html'})
        self.assertEqual(len(tools.take_images()), 5)

    def test_read_mode_rejects_urls_and_arguments_are_bounded(self):
        with patch.object(plugin_preview, 'find_browser', return_value='browser.exe'):
            tools = native_tools.NativeTools(self.request(mode='read'))
        for arguments in ({'target': 'https://example.com'}, {'target': 'page.html', 'width': 10},
                          {'target': 'missing.html'}, {'target': 'javascript:alert(1)'}):
            with self.assertRaises(native_tools.ToolError):
                plugin_preview.call(tools, 'page_screenshot', arguments)
        self.assertEqual(tools.take_images(), [])

    @unittest.skipUnless(plugin_preview.find_browser(), 'no local Edge/Chrome')
    def test_real_screenshot_reaches_next_model_request(self):
        for protocol in ('anthropic', 'chat_completions'):
            wires = []
            replies = [call_reply(protocol, 1, 'toolbox_call', {'tool': 'page_screenshot',
                       'arguments': {'target': 'page.html', 'width': 400, 'height': 300, 'save_to': 'shot.png'}}),
                       done_reply(protocol)]
            def send(item, path, payload, **kwargs):
                wires.append(copy.deepcopy(payload)); return 'json', replies[len(wires) - 1]
            def factory(**kwargs):
                return transport.AgentSession(**kwargs)
            with self.subTest(protocol=protocol), patch.object(worker, 'global_rules', return_value=''), \
                 patch.object(providers, 'get_provider', return_value=record(protocol)), \
                 patch.object(providers, 'get_key', return_value=''), \
                 patch.object(transport, '_request_with_retry', side_effect=send), \
                 contextlib.redirect_stdout(io.StringIO()) as output:
                worker.run(self.request(), session_factory=factory)
            self.assertEqual(len(wires), 2, output.getvalue()[-2000:])
            self.assertEqual(wire_images(wires[1]), 1)
            saved = (self.project / 'shot.png').read_bytes()
            self.assertTrue(saved.startswith(b'\x89PNG'))
            self.assertIn(base64.b64encode(saved).decode('ascii'), json.dumps(wires[1]))
            (self.project / 'shot.png').unlink()


if __name__ == '__main__':
    unittest.main()
