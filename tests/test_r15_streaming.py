"""R15: local chat_completions replies stream visible text as preview deltas."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import transport  # noqa: E402
import worker  # noqa: E402


def sse(*events):
    return b''.join(b'data: ' + json.dumps(e).encode() + b'\n\n' for e in events) + b'data: [DONE]\n\n'


class FakeResponse:
    def __init__(self, body, chunk=7):
        self.headers = {'Content-Type': 'text/event-stream'}
        self.body, self.chunk, self.pos = body, chunk, 0
    def read(self, size):
        piece = self.body[self.pos:self.pos + min(size, self.chunk)]
        self.pos += len(piece)
        return piece
    def __enter__(self): return self
    def __exit__(self, *args): return False


class StreamingTests(unittest.TestCase):
    def tearDown(self):
        transport.set_delta_listener(None)

    def test_stream_only_for_loopback_chat_completions(self):
        local = {'protocol': 'chat_completions', 'base_url': 'http://127.0.0.1:8080/v1', 'options': {}}
        self.assertTrue(transport.stream_enabled(local))
        self.assertFalse(transport.stream_enabled({**local, 'base_url': 'https://api.example.com/v1'}))
        self.assertFalse(transport.stream_enabled({**local, 'protocol': 'anthropic'}))
        self.assertFalse(transport.stream_enabled({**local, 'options': {'stream': False}}))

    def test_content_deltas_forwarded_reasoning_and_tools_not(self):
        seen = []
        transport.set_delta_listener(seen.append)
        body = sse({'choices': [{'delta': {'reasoning_content': 'SECRET_THINK'}}]},
                   {'choices': [{'delta': {'content': '你好'}}]},
                   {'choices': [{'delta': {'tool_calls': [{'index': 0, 'function': {'name': 'x', 'arguments': '{}'}}]}}]},
                   {'choices': [{'delta': {'content': '，世界'}, 'finish_reason': 'stop'}]},
                   {'choices': [], 'usage': {'prompt_tokens': 3}})
        raw, _ = transport._read_response(FakeResponse(body), 'chat_completions', {'response_bytes': 0})
        self.assertEqual(seen, [None, '你好', '，世界'])
        parsed = transport._parsed('chat_completions', 'sse', raw.decode('utf-8'))
        self.assertEqual(parsed['choices'][0]['message']['content'], '你好，世界')
        self.assertNotIn('SECRET_THINK', ''.join(x for x in seen if x))

    def test_listener_errors_never_break_the_read(self):
        def broken(_): raise RuntimeError('ui gone')
        transport.set_delta_listener(broken)
        body = sse({'choices': [{'delta': {'content': 'ok'}, 'finish_reason': 'stop'}]})
        raw, _ = transport._read_response(FakeResponse(body), 'chat_completions', {'response_bytes': 0})
        self.assertIn(b'ok', raw)

    def test_credential_redacted_before_listener_for_every_chunk_boundary(self):
        key = 'synthetic-private-key-never-real'
        for split in range(1, len(key)):
            with self.subTest(split=split):
                seen = []
                transport.set_delta_listener(seen.append)
                body = sse({'choices': [{'delta': {'content': 'before ' + key[:split]}}]},
                           {'choices': [{'delta': {'content': key[split:] + ' after'}, 'finish_reason': 'stop'}]})
                transport._read_response(FakeResponse(body, chunk=1), 'chat_completions',
                                         {'response_bytes': 0}, key=key)
                visible = ''.join(piece for piece in seen if piece)
                self.assertEqual(visible, 'before [REDACTED] after')
                self.assertNotIn(key, visible)

    def test_failed_attempt_discards_partial_credential_and_resets_preview(self):
        key = 'synthetic-private-key'
        seen = []
        transport.set_delta_listener(seen.append)
        class Interrupted(FakeResponse):
            def read(self, size):
                if self.pos >= len(self.body):
                    raise ConnectionResetError('synthetic interruption')
                return super().read(size)
        body = b'data: ' + json.dumps({'choices': [{'delta': {'content': 'safe synthetic-'}}]}).encode() + b'\n\n'
        with self.assertRaises(ConnectionResetError):
            transport._read_response(Interrupted(body), 'chat_completions', {'response_bytes': 0}, key=key)
        self.assertEqual(seen, [None, 'safe ', None])
        transport._read_response(FakeResponse(sse({'choices': [{'delta': {'content': 'new reply'}}]})),
                                 'chat_completions', {'response_bytes': 0}, key=key)
        self.assertEqual(seen[-2:], [None, 'new reply'])

    def test_http_request_passes_credential_to_stream_preview_guard(self):
        key = 'synthetic-private-key'
        seen = []
        transport.set_delta_listener(seen.append)
        body = sse({'choices': [{'delta': {'content': key}, 'finish_reason': 'stop'}]})
        item = {'id': 'fixture', 'auth': {'mode': 'bearer'}, 'protocol': 'chat_completions',
                'base_url': 'http://127.0.0.1:8080/v1', 'user_agent': 'Synthetic', 'timeout_seconds': 0}
        with patch.object(transport.urllib.request, 'build_opener') as opener:
            opener.return_value.open.return_value = FakeResponse(body)
            transport._request(item, '/v1/chat/completions', {'model': 'm'}, key=key)
        self.assertEqual(''.join(piece for piece in seen if piece), '[REDACTED]')
        self.assertIsNone(opener.return_value.open.call_args.kwargs['timeout'])

    def test_payload_requests_stream_for_local_source_only(self):
        session = transport.AgentSession.__new__(transport.AgentSession)
        session.model, session.system, session.tools, session.max_tokens = 'm', 's', [], 16
        session.protocol = 'chat_completions'
        session.item = {'protocol': 'chat_completions', 'base_url': 'http://127.0.0.1:8080/v1', 'options': {}}
        _, payload = session._payload([{'role': 'user', 'content': 'q'}])
        self.assertIs(payload['stream'], True)
        self.assertEqual(payload['stream_options'], {'include_usage': True})
        session.item = {**session.item, 'base_url': 'https://api.example.com/v1'}
        _, payload = session._payload([{'role': 'user', 'content': 'q'}])
        self.assertIs(payload['stream'], False)
        self.assertNotIn('stream_options', payload)

    def test_delta_buffer_batches_and_resets(self):
        events, now = [], [0.0]
        buffer = worker.DeltaBuffer(lambda kind, **v: events.append(v), clock=lambda: now[0])
        buffer.feed(None)                     # attempt start, nothing sent yet: silent
        buffer.feed('a')                      # t=0, interval not yet elapsed: buffered
        buffer.feed('b'); buffer.feed('c')    # same instant: buffered
        now[0] = 1.0; buffer.feed('d')        # interval elapsed -> flush 'abcd'
        buffer.feed(None)                     # retry: reset event because something was shown
        buffer.feed('x' * 500)                # size threshold -> flush
        self.assertEqual(events, [{'text': 'abcd'}, {'reset': True}, {'text': 'x' * 500}])
        buffer.end(); buffer.feed(None)
        self.assertEqual(len(events), 3)      # ended step: nothing pending, no extra reset


if __name__ == '__main__':
    unittest.main()
