"""Empty-response recovery resends original content without rewriting evidence."""
import copy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers as registry
import transport

KEY = 'synthetic-private-key-never-real'
TRIGGER_MESSAGE = '我想把模型工作的时候工作中的碎碎念和过程文字保留下来'
DONE = ('json', {'model': 'm', 'stop_reason': 'end_turn', 'content': [{'type': 'text', 'text': 'done'}]})
EMPTY = ('json', {'model': 'm', 'stop_reason': 'end_turn', 'content': []})


def record(**extra):
    return {'id': 'custom', 'label': 'Synthetic', 'vendor': 'synthetic', 'protocol': 'anthropic',
            'base_url': 'https://synthetic.invalid', 'model': 'exact-model', 'auth': {'mode': 'both'},
            'models': [{'id': 'exact-model', 'verified': True, 'default': True, 'capabilities': ['tools']}], **extra}


class OriginalPayloadRetryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='filter-synthetic-')
        self.addCleanup(self.temp.cleanup)
        registry.configure(self.temp.name)
        for target, name, kwargs in ((transport, '_sleep', {'return_value': None}),
                                     (registry, 'get_key', {'return_value': KEY})):
            patcher = patch.object(target, name, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)

    def session(self, retries=3, **kwargs):
        registry.save_provider(record(retry_count=retries, retry_interval_seconds=1))
        return transport.AgentSession('custom', 'exact-model',
                                      [{'role': 'user', 'content': TRIGGER_MESSAGE}], **kwargs)

    def test_trigger_text_is_never_changed_or_given_an_extra_attempt(self):
        session = self.session(system='保留 working narration 和公开过程文字')
        original = copy.deepcopy(session.history)
        with patch.object(transport, '_request', side_effect=[EMPTY, EMPTY, DONE]) as send:
            with self.assertRaises(registry.MicuError) as caught:
                session.step()
        self.assertEqual(send.call_count, 2)
        self.assertEqual(send.call_args_list[0].args[2], send.call_args_list[1].args[2])
        self.assertIn(TRIGGER_MESSAGE, str(send.call_args_list[0].args[2]))
        self.assertEqual(session.history, original)
        self.assertEqual(caught.exception.code, 'empty_response')
        self.assertIn('已自动重试 1 次仍为空', caught.exception.message)

    def test_retry_success_preserves_user_text_and_has_no_rewrite_flag(self):
        session = self.session()
        with patch.object(transport, '_request', side_effect=[EMPTY, DONE]) as send:
            result = session.step()
        self.assertEqual(result['text'], 'done')
        self.assertNotIn('upstream_filter_sanitized', result)
        self.assertEqual(send.call_args_list[0].args[2], send.call_args_list[1].args[2])
        self.assertEqual(session.history[0]['content'], TRIGGER_MESSAGE)

    def test_disabled_retries_never_bypass_policy_for_trigger_text(self):
        session = self.session(retries=0)
        with patch.object(transport, '_request', side_effect=[EMPTY, DONE]) as send:
            with self.assertRaises(registry.MicuError):
                session.step()
        self.assertEqual(send.call_count, 1)

    def test_tool_arguments_and_results_stay_literal_across_empty_retry(self):
        tools = [{'name': 'read_file', 'description': '公开过程文字',
                  'parameters': {'type': 'object', 'properties': {'path': {'type': 'string'}}}}]
        session = self.session(system='模型工作的时候', tools=tools)
        signed = {'type': 'thinking', 'thinking': 'synthetic working narration', 'signature': 'synthetic-signature'}
        tool_reply = ('json', {'stop_reason': 'tool_use', 'content': [signed,
            {'type': 'tool_use', 'id': 'call-1', 'name': 'read_file', 'input': {'path': '过程文字.txt'}}]})
        with patch.object(transport, '_request', return_value=tool_reply):
            session.step()
        receipt = '公开过程文字；例如"Good, I will"之类的语句；模型未返回可显示文本或工具调用'
        with patch.object(transport, '_request', side_effect=[EMPTY, DONE]) as send:
            session.step([{'id': 'call-1', 'content': receipt}])
        first, retry = (call.args[2] for call in send.call_args_list)
        self.assertEqual(first, retry)
        self.assertEqual(first['messages'][1]['content'][0], signed)
        self.assertEqual(first['messages'][1]['content'][1]['input']['path'], '过程文字.txt')
        self.assertEqual(first['messages'][2]['content'][0]['content'], receipt)
        self.assertEqual(first['system'], '模型工作的时候')


if __name__ == '__main__':
    unittest.main()
