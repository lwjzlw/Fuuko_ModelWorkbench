"""Real loopback HTTP -> shared profile -> real file tool -> second model turn.

Only synthetic provider selection is mocked. No external service or production
configuration is used; the two actual HTTP requests and file read are checked.
"""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers
import transport
from ai_platform.contracts.inference import MicuError
from ai_platform.contracts.tools import FILE_SCHEMAS, ToolError
from ai_platform.tools.files import FileTools

AUTH = 'SYNTHETIC_AUTH_TOKEN'
OPAQUE = 'SYNTHETIC_NATIVE_OPAQUE'
FINAL = 'SYNTHETIC_FINAL'


def sse(events):
    return ('\n\n'.join('data: ' + (event if isinstance(event, str) else json.dumps(event))
                        for event in events) + '\n\n').encode('utf-8')


def reply(protocol, first):
    if protocol == 'anthropic':
        blocks = ([{'type': 'thinking', 'thinking': 'SYNTHETIC_INTERNAL', 'signature': OPAQUE},
                   {'type': 'tool_use', 'id': 'call-1', 'name': 'read_file', 'input': {'path': 'fixture.txt'}}]
                  if first else [{'type': 'text', 'text': FINAL}])
        return sse([{'type': 'message_start', 'message': {'id': 'msg-fixture', 'model': 'fixture-model',
                    'role': 'assistant', 'content': [], 'usage': {'input_tokens': 3}}},
                    *[{'type': 'content_block_start', 'index': index, 'content_block': block}
                      for index, block in enumerate(blocks)],
                    {'type': 'message_delta', 'delta': {'stop_reason': 'tool_use' if first else 'end_turn'},
                     'usage': {'output_tokens': 2}}, {'type': 'message_stop'}])
    if protocol == 'responses':
        output = ([{'type': 'reasoning', 'id': 'r-1', 'summary': [], 'encrypted_content': OPAQUE},
                   {'type': 'function_call', 'id': 'fc-1', 'call_id': 'call-1', 'name': 'read_file',
                    'arguments': '{"path":"fixture.txt"}', 'status': 'completed'}]
                  if first else [{'type': 'message', 'id': 'm-2', 'role': 'assistant',
                                  'content': [{'type': 'output_text', 'text': FINAL, 'annotations': []}]}])
        return sse([{'type': 'response.completed', 'response': {'id': 'response-fixture',
                     'status': 'completed', 'model': 'fixture-model', 'output': output,
                     'usage': {'input_tokens': 3, 'output_tokens': 2}}}])
    delta = ({'role': 'assistant', 'content': '', 'reasoning_content': OPAQUE,
              'tool_calls': [{'index': 0, 'id': 'call-1', 'type': 'function',
                             'extra_content': {'google': {'thought_signature': 'SYNTHETIC_GOOGLE_SIGNATURE'}},
                             'function': {'name': 'read_file', 'arguments': '{"path":"fixture.txt"}'}}]}
             if first else {'role': 'assistant', 'content': FINAL})
    return sse([{'model': 'fixture-model', 'choices': [{'delta': delta,
                 'finish_reason': 'tool_calls' if first else 'stop'}]},
                {'choices': [], 'usage': {'prompt_tokens': 3, 'completion_tokens': 2}}, '[DONE]'])


class SharedProviderRoundtripTests(unittest.TestCase):
    def exercise(self, protocol):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers['Content-Length']))
                requests.append({'path': self.path, 'headers': dict(self.headers), 'payload': json.loads(raw)})
                body = reply(protocol, len(requests) == 1)
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory(prefix='shared-provider-roundtrip-') as temporary:
                root = Path(temporary)
                (root / 'fixture.txt').write_text('SYNTHETIC_FILE_EVIDENCE', encoding='utf-8')
                file_reads = []

                def resolve(value, *, write=False):
                    selected = (root / value).resolve()
                    if write or not selected.is_relative_to(root):
                        raise ToolError('scope', 'fixture read-only path policy')
                    file_reads.append(str(selected))
                    return selected

                files = FileTools(resolve, lambda *args, **kwargs: iter(()), root / 'backups', 'loopback')
                item = providers.normalize({
                    'id': 'fixture', 'label': 'Synthetic', 'vendor': 'synthetic', 'protocol': protocol,
                    'base_url': 'http://127.0.0.1:' + str(server.server_port), 'model': 'fixture-model',
                    'auth': {'mode': 'both' if protocol == 'anthropic' else 'bearer'},
                    'models': ['fixture-model'], 'retry_count': 0, 'timeout_seconds': 3,
                    'capabilities': ['tools'],
                })
                with patch.object(providers, 'get_provider', return_value=item), \
                        patch.object(providers, 'get_key', return_value=AUTH):
                    session = transport.AgentSession('fixture', 'fixture-model',
                        [{'role': 'user', 'content': 'Read the synthetic fixture.'}],
                        tools=[row for row in FILE_SCHEMAS if row['name'] == 'read_file'])
                    first = session.step()
                    self.assertEqual(first['calls'], [{'id': 'call-1', 'name': 'read_file',
                                                      'arguments': {'path': 'fixture.txt'}}])
                    result = files.read_file(**first['calls'][0]['arguments'])
                    final = session.step([{'id': 'call-1', 'content': json.dumps({'ok': True, 'result': result})}])
                    native = session.export_native_state()
                self.assertEqual(final['text'], FINAL)
                self.assertEqual(final['calls'], [])
                self.assertEqual(len(file_reads), 1)
                self.assertEqual(len(requests), 2)
                self.assertIn(OPAQUE, json.dumps(native))
                expected_path = {'anthropic': '/v1/messages', 'responses': '/v1/responses',
                                 'chat_completions': '/v1/chat/completions'}[protocol]
                for request in requests:
                    self.assertEqual(request['path'], expected_path)
                    headers = {name.lower(): value for name, value in request['headers'].items()}
                    self.assertEqual(headers['authorization'], 'Bearer ' + AUTH)
                    if protocol == 'anthropic':
                        self.assertEqual(headers['x-api-key'], AUTH)
                payload = requests[1]['payload']
                self.assertIn(OPAQUE, json.dumps(payload))
                if protocol == 'anthropic':
                    rows = [block for message in payload['messages']
                            for block in (message['content'] if isinstance(message['content'], list) else [])
                            if block.get('type') == 'tool_result']
                    self.assertEqual([row['tool_use_id'] for row in rows], ['call-1'])
                elif protocol == 'responses':
                    rows = [row for row in payload['input'] if row.get('type') == 'function_call_output']
                    self.assertEqual([row['call_id'] for row in rows], ['call-1'])
                else:
                    rows = [row for row in payload['messages'] if row['role'] == 'tool']
                    self.assertEqual([row['tool_call_id'] for row in rows], ['call-1'])
                    assistant = next(row for row in payload['messages'] if row.get('tool_calls'))
                    self.assertEqual(assistant['tool_calls'][0]['extra_content'],
                                     {'google': {'thought_signature': 'SYNTHETIC_GOOGLE_SIGNATURE'}})
                    self.assertIn('SYNTHETIC_GOOGLE_SIGNATURE', json.dumps(native))
                self.assertIn('SYNTHETIC_FILE_EVIDENCE', json.dumps(rows))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)

    def test_chat_completions_loopback_native_tool_roundtrip(self):
        self.exercise('chat_completions')

    def test_anthropic_loopback_native_tool_roundtrip(self):
        self.exercise('anthropic')

    def test_responses_loopback_native_tool_roundtrip(self):
        self.exercise('responses')

    def test_error_class_identity_is_retained(self):
        self.assertIs(providers.MicuError, MicuError)
        self.assertIs(transport.MicuError, MicuError)


if __name__ == '__main__':
    unittest.main()
