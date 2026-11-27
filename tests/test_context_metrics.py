"""R04: per-request context breakdown. Synthetic only; no model, network or real data."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers
import request_budget
from harness_eval import SyntheticTokenWindow
import transport
from store import Store
from test_harness_transport import TOOLS, record, reply

SENTINEL = 'PRIVATE_CONTENT_SENTINEL_47'
NOTE = '[执行中用户补充]用户在本轮执行中发送了以下补充'
CHECKPOINT = json.dumps({'kind': 'visible_tool_receipt_checkpoint', 'notice': SENTINEL}, ensure_ascii=False)


def payload_for(protocol):
    image = {'anthropic': {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': 'A' * 50000}},
             'responses': {'type': 'input_image', 'image_url': 'data:image/png;base64,' + 'A' * 50000},
             'chat_completions': {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,' + 'A' * 50000}}}[protocol]
    text = {'anthropic': 'text', 'responses': 'input_text', 'chat_completions': 'text'}[protocol]
    if protocol == 'anthropic':
        return {'model': 'm', 'system': 'SYSTEM ' + SENTINEL, 'tools': TOOLS, 'messages': [
            {'role': 'user', 'content': [{'type': text, 'text': 'ask ' + SENTINEL}, image]},
            {'role': 'assistant', 'content': [{'type': 'thinking', 'thinking': SENTINEL, 'signature': 'sig'},
                                              {'type': 'text', 'text': 'visible'},
                                              {'type': 'tool_use', 'id': 'c1', 'name': 'read_file', 'input': {'path': 'x'}}]},
            {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'c1', 'content': 'R' * 3000},
                                         {'type': 'text', 'text': NOTE}]},
            {'role': 'user', 'content': [{'type': 'text', 'text': CHECKPOINT}]}]}
    if protocol == 'responses':
        return {'model': 'm', 'instructions': 'SYSTEM ' + SENTINEL, 'tools': TOOLS, 'input': [
            {'role': 'user', 'content': [{'type': text, 'text': 'ask ' + SENTINEL}, image]},
            {'type': 'reasoning', 'id': 'r', 'summary': [], 'encrypted_content': SENTINEL},
            {'type': 'function_call', 'id': 'f', 'call_id': 'c1', 'name': 'read_file', 'arguments': '{}'},
            {'type': 'function_call_output', 'call_id': 'c1', 'output': 'R' * 3000},
            {'role': 'user', 'content': [{'type': text, 'text': NOTE}]},
            {'role': 'user', 'content': [{'type': text, 'text': CHECKPOINT}]}]}
    return {'model': 'm', 'tools': TOOLS, 'messages': [
        {'role': 'system', 'content': 'SYSTEM ' + SENTINEL},
        {'role': 'user', 'content': [{'type': text, 'text': 'ask ' + SENTINEL}, image]},
        {'role': 'assistant', 'content': 'visible', 'reasoning_content': SENTINEL,
         'tool_calls': [{'id': 'c1', 'type': 'function', 'function': {'name': 'read_file', 'arguments': '{}'}}]},
        {'role': 'tool', 'tool_call_id': 'c1', 'content': 'R' * 3000},
        {'role': 'user', 'content': NOTE},
        {'role': 'user', 'content': CHECKPOINT}]}


class BreakdownTests(unittest.TestCase):
    def test_three_protocols_split_add_up_and_hold_no_content(self):
        for protocol in ('anthropic', 'responses', 'chat_completions'):
            with self.subTest(protocol=protocol):
                payload = payload_for(protocol)
                before = copy.deepcopy(payload)
                result = request_budget.breakdown(payload, protocol)
                self.assertEqual(payload, before)
                parts = result['categories']
                self.assertEqual(sum(parts.values()), result['request_chars'])
                self.assertEqual(result['request_chars'], request_budget.measure(payload)['request_chars'])
                for key in ('system', 'tool_schemas', 'user_text', 'user_notes', 'checkpoint', 'reasoning', 'tool_calls'):
                    self.assertGreater(parts[key], 0, key)
                self.assertGreater(parts['tool_results'], 3000)
                self.assertEqual(parts['media'], request_budget.IMAGE_CONTEXT_CHARS)
                self.assertEqual(result['counts']['tool_results'], 1)
                self.assertEqual(result['counts']['images'], 1)
                rendered = json.dumps(result, ensure_ascii=False)
                self.assertNotIn(SENTINEL, rendered)
                self.assertNotIn('RRRR', rendered)
                self.assertTrue(all(type(v) is int for v in parts.values()))

    def test_odd_shapes_do_not_raise(self):
        for payload in ({}, {'messages': 'x'}, {'messages': [None, 3, {'role': 'user'}]}, {'input': [{'type': 'unknown'}]}):
            result = request_budget.breakdown(payload, None)
            self.assertEqual(sum(result['categories'].values()), result['request_chars'])
            self.assertEqual(result['protocol'], 'unknown')


class SessionListenerTests(unittest.TestCase):
    def session(self, protocol, **kwargs):
        return transport.AgentSession('fixture', 'fixture-model', [{'role': 'user', 'content': 'task'}], tools=TOOLS, **kwargs)

    def test_one_breakdown_per_sent_request_matching_the_payload(self):
        for protocol in ('anthropic', 'responses', 'chat_completions'):
            with self.subTest(protocol=protocol), patch.object(providers, 'get_provider', return_value=record(protocol)), \
                 patch.object(providers, 'get_key', return_value=''):
                seen, sent = [], []
                session = self.session(protocol, context_listener=seen.append)
                def send(item, path, payload, **kwargs):
                    sent.append(copy.deepcopy(payload))
                    return 'json', reply(protocol, len(sent) == 1)
                with patch.object(transport, '_request_with_retry', side_effect=send):
                    session.step()
                    session.step([{'id': 'call-1', 'content': 'RESULT'}])
                self.assertEqual(len(seen), len(sent), 2)
                for metrics, payload in zip(seen, sent):
                    self.assertEqual(metrics['request_chars'], request_budget.measure(payload)['request_chars'])
                    self.assertFalse(metrics['checkpoint'])
                    self.assertEqual(metrics['reserved_output_tokens'], 8192)
                self.assertEqual(seen[1]['counts']['tool_results'], 1)

    def test_listener_failure_never_blocks_the_request(self):
        with patch.object(providers, 'get_provider', return_value=record('anthropic')), patch.object(providers, 'get_key', return_value=''):
            session = self.session('anthropic', context_listener=lambda m: 1 / 0)
            with patch.object(transport, '_request_with_retry', return_value=('json', reply('anthropic'))) as send:
                self.assertEqual(session.step()['text'], 'done')
            self.assertEqual(send.call_count, 1)
            with self.assertRaises(ValueError):
                self.session('anthropic', context_listener='not callable')

    def test_checkpoint_request_is_flagged(self):
        with patch.object(providers, 'get_provider', return_value=record('anthropic')), patch.object(providers, 'get_key', return_value=''), \
             SyntheticTokenWindow(3333):
            seen = []
            session = self.session('anthropic', context_listener=seen.append, checkpoint_context=lambda: '')
            big = [{'id': 'call-1', 'content': json.dumps({'ok': True, 'result': 'X' * 16000,
                    'evidence': {'message_id': 'a' * 32, 'call_id': 'call-1'}})}]
            with patch.object(transport, '_request_with_retry', side_effect=[('json', reply('anthropic', True)), ('json', reply('anthropic'))]):
                session.step(); session.step(big)
            self.assertEqual([m['checkpoint'] for m in seen], [False, True])
            self.assertGreater(seen[1]['categories']['checkpoint'], 0)
            self.assertEqual(seen[1]['categories']['tool_results'], 0)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name))
        project = self.store.add_project('fixture', self.temp.name)
        self.chat = self.store.create_chat(project['id'], 'fixture', 'model')['id']
        self.store.add_message(self.chat, 'user', 'q', provider='fixture', model='model')
        self.reply = self.store.add_message(self.chat, 'assistant', '', provider='fixture', model='model', status='pending')['id']

    def tearDown(self):
        self.temp.cleanup()

    def metrics(self, chars=100, checkpoint=False):
        value = request_budget.breakdown({'messages': [{'role': 'user', 'content': 'x' * chars}]}, 'chat_completions')
        value.update(checkpoint=checkpoint, request=1, extra='ignored ' + SENTINEL)
        value['categories']['bogus'] = 5
        return value

    def test_save_is_idempotent_filtered_and_summarized(self):
        self.assertTrue(self.store.save_context_metrics(self.reply, 1, self.metrics())['saved'])
        self.assertFalse(self.store.save_context_metrics(self.reply, 1, self.metrics(900))['saved'])
        self.store.save_context_metrics(self.reply, 2, self.metrics(500, True))
        rows = self.store.get_context_metrics(self.reply)
        self.assertEqual(len(rows), 2)
        self.assertNotIn(SENTINEL, json.dumps(rows, ensure_ascii=False))
        self.assertNotIn('bogus', rows[0]['categories'])
        message = self.store.get_chat(self.chat)['messages'][-1]
        self.assertEqual(message['context']['requests'], 2)
        self.assertEqual(message['context']['checkpoints'], 1)
        self.assertEqual(message['context']['last'], rows[1])
        self.assertEqual(message['context']['peak_request_chars'], rows[1]['request_chars'])
        self.assertNotIn('context', self.store.get_chat(self.chat)['messages'][0])

    def test_invalid_or_finished_rejected(self):
        for bad in (None, {}, {'categories': {}}, {'categories': {}, 'request_chars': -1}):
            with self.assertRaises(ValueError):
                self.store.save_context_metrics(self.reply, 1, bad)
        with self.assertRaises(ValueError):
            self.store.save_context_metrics(self.reply, 0, self.metrics())
        self.store.update_message(self.reply, content='done', status='complete')
        with self.assertRaises(ValueError):
            self.store.save_context_metrics(self.reply, 1, self.metrics())


class WorkerTests(unittest.TestCase):
    def test_persist_failure_warns_once_and_task_finishes(self):
        import harness_eval
        from contextlib import ExitStack
        with tempfile.TemporaryDirectory() as temp:
            h = harness_eval.Harness(Path(temp))
            try:
                with ExitStack() as stack:
                    harness_eval.isolate(stack)
                    stack.enter_context(patch.object(Store, 'save_context_metrics', side_effect=ValueError('disk')))
                    h.run_real(lambda harness, payload, n: harness_eval._chat_call('r', 'list_directory', {'path': '.'})
                               if n == 1 else harness_eval._chat_final(), stack)
            finally:
                h.tools.close()
            self.assertIsNone(h.error)
            self.assertEqual(h.exit_code, 0)
            warnings = [e for e in h.events if e['type'] == 'status' and '上下文计量' in (e.get('text') or '')]
            self.assertEqual(len(warnings), 1)
            self.assertEqual([e['metrics']['request'] for e in h.events if e['type'] == 'context'], [1, 2])

    def test_alternate_session_without_keyword_gets_no_listener(self):
        import worker
        class Fixed:
            def __init__(self, provider, model, messages, system='', tools=None, max_tokens=8192, cache_prefix=None, usage_listener=None):
                pass
        self.assertFalse(worker.accepts_keyword(Fixed, 'context_listener'))
        self.assertTrue(worker.accepts_keyword(transport.AgentSession, 'context_listener'))
        self.assertTrue(worker.accepts_keyword(lambda **kwargs: None, 'context_listener'))


if __name__ == '__main__':
    unittest.main()
