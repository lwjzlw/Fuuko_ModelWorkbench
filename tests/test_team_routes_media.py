"""Team capability discovery preserves actual image transport validation."""
import base64
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import mw_paths
import plugin_preview
import plugin_vision
import transport


def image_messages(raw=b'\x89PNG\r\n\x1a\nsynthetic', mime='image/png'):
    return [{'role': 'user', 'content': [{'type': 'image', 'mime': mime,
             'data': base64.b64encode(raw).decode('ascii')}]}]


class TeamMediaTests(unittest.TestCase):
    def tearDown(self):
        transport.set_capability_observation_mode(False)

    def test_team_tries_text_only_metadata_and_ordinary_mode_retains_guard(self):
        metadata = {'id': 'custom', 'capabilities': ['text_only']}
        with self.assertRaises(transport.MicuError) as caught:
            transport.validate_media_input(image_messages(), 'custom', metadata)
        self.assertEqual(caught.exception.code, 'media_unsupported')
        self.assertIsNone(transport.validate_media_input(image_messages(), 'custom', metadata, allow_unverified=True))

    def test_family_inference_does_not_prevent_team_protocol_attempt(self):
        messages = image_messages(b'GIF89asynthetic', 'image/gif')
        for model in ('grok-4.7', 'gemini-4-carbon'):
            with self.assertRaises(transport.MicuError):
                transport.validate_media_input(messages, model)
            self.assertIsNone(transport.validate_media_input(messages, model, allow_unverified=True))

    def test_team_preserves_mime_format_and_role_validation(self):
        invalid = [image_messages(b'not-a-png'),
                   [{'role': 'user', 'content': [{'type': 'image', 'mime': 'image/png', 'data': '%%%'}]}],
                   [{**image_messages()[0], 'role': 'assistant'}]]
        for messages in invalid:
            with self.assertRaises(transport.MicuError):
                transport.validate_media_input(messages, 'custom', allow_unverified=True)
        messages = image_messages()
        messages[0]['content'] *= 9
        transport.validate_media_input(messages, 'custom', allow_unverified=True)

    def test_thread_scope_and_per_session_capture_avoid_cross_chat_leak(self):
        transport.set_capability_observation_mode(True)
        team = transport._WorkbenchSessionServices()
        other_thread = []
        thread = threading.Thread(target=lambda: other_thread.append(transport.capability_observation_mode()))
        thread.start()
        thread.join()
        self.assertEqual(other_thread, [False])
        transport.set_capability_observation_mode(False)
        metadata = {'id': 'custom', 'capabilities': ['text_only']}
        self.assertEqual(team.prepare_messages(image_messages(), 'responses', metadata)[0]['content'][0]['type'], 'input_image')
        with self.assertRaises(transport.MicuError):
            transport._WorkbenchSessionServices().prepare_messages(image_messages(), 'responses', metadata)

    def test_plugins_expose_team_tools_without_claiming_image_support(self):
        native = SimpleNamespace(model='custom', request={}, queue_image=lambda *args: None)
        with patch.object(plugin_preview, 'image_capable', return_value=False), patch.object(plugin_preview, 'find_browser', return_value='browser'):
            self.assertFalse(plugin_preview.available(native))
            self.assertFalse(plugin_vision.available(native))
            for request in ({'team_context': {'run_id': 'r'}}, {'team_bridge': {'run_id': 'r'}}):
                native.request = request
                self.assertTrue(plugin_preview.available(native))
                self.assertTrue(plugin_vision.available(native))
            del native.queue_image
            self.assertFalse(plugin_preview.available(native))
            self.assertFalse(plugin_vision.available(native))

    def test_team_preview_still_requires_browser(self):
        native = SimpleNamespace(model='custom', request={'team_context': True}, queue_image=lambda *args: None)
        with patch.object(plugin_preview, 'find_browser', return_value=None):
            self.assertFalse(plugin_preview.available(native))


if __name__ == '__main__':
    unittest.main()
