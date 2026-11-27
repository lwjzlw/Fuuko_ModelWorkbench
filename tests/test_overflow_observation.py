"""Changed overflow payloads keep distinct transport and Store observations."""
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
import transport
from store import Store
from test_harness_checkpoint import envelope
from test_harness_transport import TOOLS, record, reply


class OverflowObservationTests(unittest.TestCase):
    def test_three_protocols_preserve_rejection_and_replacement_in_store(self):
        for protocol in ('chat_completions', 'anthropic', 'responses'):
            with self.subTest(protocol=protocol), tempfile.TemporaryDirectory() as folder:
                store = Store(Path(folder))
                project = store.add_project('fixture', folder)
                chat = store.create_chat(project['id'], 'fixture', 'fixture-model')['id']
                store.add_message(chat, 'user', 'synthetic task', provider='fixture', model='fixture-model')
                message = store.add_message(chat, 'assistant', '', provider='fixture', model='fixture-model', status='pending')['id']
                source = {**record(protocol), 'retry_count': 0, 'context_window_tokens': 200000}
                sent, save_results, checkpoints = [], [], []
                event_sequence, current_step = [0], [1]

                def save_context(metrics):
                    save_results.append(store.save_context_metrics(message, metrics['request_seq'], metrics)['saved'])

                def save_request(event):
                    # The worker supplies these event/step indices before Store.
                    event_sequence[0] += 1
                    store.save_request_event(message, dict(event, seq=event_sequence[0], step=current_step[0]))

                def send(item, path, payload, **options):
                    sent.append(copy.deepcopy(payload))
                    if len(sent) == 2:
                        raise transport._http_error(400, {}, '', json.dumps({'error': {
                            'code': 'context_length_exceeded', 'message': 'prompt is too long'}}).encode())
                    return 'json', reply(protocol, len(sent) == 1)

                with patch.object(providers, 'get_provider', return_value=source), \
                        patch.object(providers, 'get_key', return_value=''), \
                        patch.object(transport, '_request', side_effect=send):
                    session = transport.AgentSession('fixture', 'fixture-model',
                        [{'role': 'user', 'content': 'synthetic task'}], tools=TOOLS, max_tokens=1000,
                        checkpoint_context=lambda: 'persisted synthetic task state',
                        checkpoint_listener=checkpoints.append,
                        context_listener=save_context,
                        request_listener=save_request)
                    session.step()
                    current_step[0] = 2
                    self.assertEqual(session.step([{'id': 'call-1', 'content': envelope('call-1', result='R' * 30000)}])['text'], 'done')

                contexts = store.get_context_metrics(message)
                self.assertEqual(save_results, [True, True, True])
                self.assertEqual([row['request_seq'] for row in contexts], [1, 2, 3])
                self.assertEqual([row['checkpoint'] for row in contexts], [False, False, True])
                self.assertEqual(contexts[-1]['checkpoint_details']['trigger'], 'provider_overflow')
                for metrics, payload in zip(contexts, sent):
                    self.assertEqual(metrics['request_chars'], request_budget.measure(payload)['request_chars'])
                self.assertLess(contexts[-1]['request_chars'], contexts[-2]['request_chars'])
                events = store.get_request_events(message)
                self.assertEqual([row['request_seq'] for row in events if row['stage'] == 'start'], [1, 2, 3])
                self.assertEqual([row['request_seq'] for row in events if row['stage'] == 'error'], [2])
                self.assertEqual([row['request_seq'] for row in events if row['stage'] == 'complete'], [1, 3])
                self.assertEqual([row['performance']['usage_seq'] for row in events if row['stage'] == 'complete'], [1, 2])
                summary = store.get_chat(chat)['messages'][-1]['context']
                self.assertEqual(summary['requests'], 3)
                self.assertEqual(summary['checkpoints'], 1)
                self.assertEqual(len(checkpoints), 1)
                self.assertNotIn('RRRR', json.dumps(contexts))


if __name__ == '__main__':
    unittest.main()
