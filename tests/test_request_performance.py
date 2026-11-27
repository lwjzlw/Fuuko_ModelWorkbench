"""Numeric timing and usage attempt association without real network or provider."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers
import request_performance
import request_budget
import transport
from test_harness_transport import record, reply, TOOLS


class Response:
    def __init__(self, now, payload):
        self.now, self.parts = now, [json.dumps(payload).encode(), b'']
        self.headers = {'Content-Type':'application/json', 'Server-Timing':
            'route;dur=20, selection;dur=10, prepare;dur=40, upstream_headers;dur=200',
            'X-LocalLLM-Request-Id':'a'*32}
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def read(self, size):
        self.now[0] += .125
        return self.parts.pop(0)


class PerformanceTests(unittest.TestCase):
    def test_missing_first_context_measurement_never_shifts_request_association(self):
        contexts, events, count = [], [], [0]
        original_breakdown = request_budget.breakdown
        def breakdown(*args, **kwargs):
            count[0] += 1
            if count[0] == 1: raise RuntimeError('synthetic optional measurement failure')
            return original_breakdown(*args, **kwargs)
        with patch.object(providers, 'get_provider', return_value=record('anthropic')), \
                patch.object(providers, 'get_key', return_value=''):
            session = transport.AgentSession('fixture', 'fixture-model', [{'role':'user','content':'task'}],
                tools=TOOLS, context_listener=contexts.append, request_listener=events.append)
            with patch.object(request_budget, 'breakdown', side_effect=breakdown), \
                    patch.object(transport, '_request', side_effect=[('json',reply('anthropic', True)),
                                                                  ('json',reply('anthropic'))]):
                session.step()
                session.step([{'id':'call-1','content':'synthetic tool result'}])
        self.assertEqual([value['request_seq'] for value in contexts], [2])
        self.assertEqual([value['request_seq'] for value in events if value['stage'] == 'complete'], [1,2])
        self.assertEqual([value['performance']['usage_seq'] for value in events if value['stage'] == 'complete'], [1,2])

    def test_attempt_first_body_headers_http_and_gateway_are_separate(self):
        now, events = [10.0], []
        response = Response(now, reply('anthropic'))
        def opened(*args, **kwargs):
            now[0] += .25
            return response
        lifecycle = transport._RequestLifecycle(1, events.append)
        with patch.object(transport.time, 'monotonic', side_effect=lambda: now[0]), \
                patch.object(transport.urllib.request, 'build_opener') as opener:
            opener.return_value.open.side_effect = opened
            transport._request_with_retry(record('anthropic'), '/v1/messages', {'messages':[]},
                key='', request_lifecycle=lifecycle)
            lifecycle.finish()
        measured = events[-1]['performance']
        self.assertEqual(measured['headers_ms'], 250)
        self.assertEqual(measured['first_byte_ms'], 375)
        self.assertNotIn('first_body_ms', measured)
        self.assertEqual(measured['http_ms'], 500)
        self.assertEqual(measured['gateway_route_ms'], 20)
        self.assertEqual(measured['gateway_selection_ms'], 10)
        self.assertEqual(events[-1]['diagnostics']['gateway_request_id'], 'a'*32)
        self.assertGreater(measured['response_bytes'], 0)

    def test_comment_thinking_and_credential_buffer_do_not_count_as_public_body(self):
        def event(value): return b'data: ' + json.dumps(value).encode() + b'\n\n'
        now, seen = [10.0], []
        class Stream:
            headers = {'Content-Type':'text/event-stream'}
            def __init__(self, chunks): self.chunks = chunks
            def read(self, size):
                now[0] += .1
                return self.chunks.pop(0) if self.chunks else b''
        transport.set_delta_listener(seen.append)
        self.addCleanup(transport.set_delta_listener, None)
        chunks = [b': keepalive\n\n', event({'choices':[{'delta':{'reasoning_content':'PRIVATE_THINKING'}}]}),
                  event({'choices':[{'delta':{'content':'synthetic-'}}]}),
                  event({'choices':[{'delta':{'content':'secret visible'}}]}), b'data: [DONE]\n\n']
        diagnostics = {'response_bytes':0, '_started':10.0}
        with patch.object(transport.time, 'monotonic', side_effect=lambda:now[0]):
            transport._read_response(Stream(chunks), 'chat_completions', diagnostics, key='synthetic-secret')
        self.assertEqual(diagnostics['first_byte_ms'], 100)
        self.assertEqual(diagnostics['first_body_ms'], 400)
        self.assertEqual(''.join(x for x in seen if x), '[REDACTED] visible')
        now[0] = 10.0
        diagnostics = {'response_bytes':0, '_started':10.0}
        with patch.object(transport.time, 'monotonic', side_effect=lambda:now[0]):
            transport._read_response(Stream([b': comment\n\n',
                event({'choices':[{'delta':{'reasoning_content':'PRIVATE_THINKING'}}]}),
                b'data: [DONE]\n\n']), 'chat_completions', diagnostics)
        self.assertNotIn('first_body_ms', diagnostics)

    def test_usage_sequence_includes_empty_and_excludes_http_failure(self):
        events, usage = [], []
        empty = {'stop_reason':'end_turn','content':[], 'usage':{'input_tokens':1,'output_tokens':0}}
        done = reply('anthropic')
        done['usage'] = {'input_tokens':2,'output_tokens':3}
        with patch.object(providers, 'get_provider', return_value={**record('anthropic'),'retry_count':1}), \
                patch.object(providers, 'get_key', return_value=''), patch.object(transport, '_sleep'):
            session = transport.AgentSession('fixture', 'fixture-model', [{'role':'user','content':'private'}],
                request_listener=events.append, usage_listener=lambda value, protocol: usage.append(value))
            with patch.object(transport, '_request', side_effect=[('json',empty),
                    providers.MicuError('http_error','private',524), ('json',done)]): session.step()
        terminal = [e for e in events if e['stage'] in ('complete','error')]
        self.assertEqual([e.get('performance',{}).get('usage_seq') for e in terminal], [1,None,2])
        self.assertEqual(len(usage), 2)
        self.assertEqual(terminal[-1]['performance']['usage']['output_tokens'], 3)
        self.assertIn('response_text_available_ms', terminal[-1]['performance'])
        self.assertNotIn('first_body_ms', terminal[-1]['performance'])
        self.assertNotIn('private', json.dumps(events))

    def test_cleaners_drop_unknown_invalid_and_content(self):
        self.assertEqual(request_performance.clean_checkpoint_details({'reason':'raw text','count':True,'body':'private'}), {})
        self.assertEqual(request_performance.clean_checkpoint_details({'trigger':'private explanation'}), {})
        self.assertEqual(request_performance.clean_checkpoint_details({'trigger':'provider_overflow','body':'private'}),
                         {'trigger':'provider_overflow'})
        self.assertEqual(request_performance.clean_performance({'http_ms':-1,'usage':{'output_tokens':2,'raw':'private'}}),
                         {'usage':{'output_tokens':2}})
        self.assertEqual(request_performance.gateway_timing({'Server-Timing':'private;dur=3, prepare;dur=nan'}), {})


if __name__ == '__main__': unittest.main()
