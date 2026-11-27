"""Real isolated server/worker failure path; no provider calls or formal data."""
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)


def fixture_worker():
    from store import Store
    request = json.load(sys.stdin)
    last = request['messages'][-1]['content']
    store = Store(request['data_dir'])
    for seq in (1, 2):
        text = '公开过程' + str(seq)
        store.save_process_segment(request['assistant_message_id'], seq, seq, text)
        print(json.dumps({'type': 'text', 'text': text, 'segment': {'seq': seq, 'step': seq, 'final': False, 'saved': True}}), flush=True)
    event = {'seq': 1, 'step': 2, 'kind': 'user_wait', 'elapsed_ms': 2500,
             'status': 'complete', 'timestamp': '2026-10-24T00:00:00Z'}
    store.save_activity_event(request['assistant_message_id'], event)
    print(json.dumps({'type': 'activity', 'event': event}), flush=True)
    if os.environ.get('MWB_UI_PHASE_PAUSE') == '1':
        import time
        time.sleep(1.5)
    if last == 'FINAL_THEN_ERROR':
        print(json.dumps({'type': 'text', 'text': '已显示的最终答复', 'segment': {'seq': 3, 'step': 3, 'final': True}}), flush=True)
    elif last == 'LEGACY_THEN_ERROR':
        print(json.dumps({'type': 'text', 'text': '旧执行器可见部分'}), flush=True)
    print(json.dumps({'type': 'error', 'text': 'HTTP 400：合成错误。'}), flush=True)


if os.environ.get('WORKBENCH_SYNTHETIC_WORKER_TEST') == '1' and __name__ == '__main__':
    fixture_worker()
    raise SystemExit(1)

import unittest
import test_server as server_fixture
from store import _recovery_context


class IncrementalServerTests(unittest.TestCase):
    # Reuse setup/helpers without inheriting and rerunning unrelated server tests.
    tearDown = server_fixture.ServerTests.tearDown
    request = server_fixture.ServerTests.request
    send = server_fixture.ServerTests.send
    wait_done = server_fixture.ServerTests.wait_done

    def setUp(self):
        server_fixture.ServerTests.setUp(self)
        self.app.worker = Path(__file__)

    def result(self, text):
        run = self.send(text)
        self.assertEqual(self.wait_done(run), 'error')
        return self.app.store.get_chat(self.chat['id'])['messages'][-1], run

    def test_failed_body_only_error_process_preserved_and_not_recovered_as_answer(self):
        message, run = self.result('PROCESS_THEN_ERROR')
        self.assertEqual(message['content'], 'HTTP 400：合成错误。')
        self.assertEqual([p['text'] for p in message['process']], ['公开过程1', '公开过程2'])
        self.assertNotIn('公开过程', _recovery_context({**message, 'tools_payload': None}))
        self.assertEqual(message['activity']['elapsed_ms']['user_wait'], 2500)
        self.assertTrue(any(e['type'] == 'activity' for e in run['events']))

    def test_final_visible_text_retained_if_later_failure(self):
        message, _ = self.result('FINAL_THEN_ERROR')
        self.assertIn('已显示的最终答复', message['content'])
        self.assertNotIn('公开过程', message['content'])

    def test_legacy_partial_text_retained(self):
        message, _ = self.result('LEGACY_THEN_ERROR')
        self.assertIn('旧执行器可见部分', message['content'])


if __name__ == '__main__':
    unittest.main()
