"""Phase timing privacy, failure preservation and idempotent reload contracts."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import activity_metrics
from store import Store
import test_process_segments as process_fixture


class ActivityTests(unittest.TestCase):
    def test_failure_keeps_original_exception_and_times_once(self):
        events = []
        clock = iter([10.0, 12.5]).__next__
        recorder = activity_metrics.Recorder(events.append, clock)
        with self.assertRaisesRegex(RuntimeError, 'original'):
            with recorder.measure('tool_batch', 1, tool_count=2):
                raise RuntimeError('original')
        self.assertEqual(events[0]['elapsed_ms'], 2500)
        self.assertEqual(events[0]['status'], 'error')
        self.assertEqual(events[0]['tool_count'], 2)
        broken = activity_metrics.Recorder(lambda event: 1/0)
        with self.assertRaisesRegex(RuntimeError, 'original'):
            with broken.measure('model_step', 1):
                raise RuntimeError('original')

    def test_store_filters_content_reloads_and_deduplicates(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder)/'data')
            project = store.add_project('fixture', folder)
            chat = store.create_chat(project['id'], 'fixture', 'model')
            message = store.add_message(chat['id'], 'assistant', '', status='pending')
            event = {'seq': 1, 'step': 1, 'kind': 'user_wait', 'elapsed_ms': 2500,
                     'status': 'complete', 'timestamp': '2026-10-24T00:00:00Z',
                     'body': 'SECRET_SENTINEL', 'readback_calls': 2, 'readback_chars': 320}
            store.save_activity_event(message['id'], event)
            store.save_activity_event(message['id'], {**event, 'elapsed_ms': 9000})
            result = store.get_chat(chat['id'])['messages'][-1]['activity']
            self.assertEqual(result['events'], 1)
            self.assertEqual(result['elapsed_ms']['user_wait'], 2500)
            self.assertEqual(result['readback_chars'], 320)
            self.assertNotIn('SECRET_SENTINEL', str(result))
            store.update_message(message['id'], status='complete', content='done')
            with self.assertRaises(ValueError):
                store.save_activity_event(message['id'], {**event, 'seq': 2})


class WorkerActivityTests(process_fixture.ProcessSegmentWorkerTests):
    def test_real_worker_records_disjoint_model_and_tool_phases(self):
        seen = self.run_script([
            {'text': '读取', 'calls': [{'id': 'r1', 'name': 'read_file', 'arguments': {'path': 'source.txt'}}]},
            {'text': '完成', 'calls': []},
        ])
        events = [e['event'] for e in seen['events'] if e['type'] == 'activity']
        self.assertEqual([e['kind'] for e in events], ['model_step', 'tool_batch', 'model_step'])
        self.assertEqual(events[1]['tool_count'], 1)
        message = self.store.get_chat(self.chat)['messages'][-1]
        self.assertEqual(message['activity']['events'], 3)


if __name__ == '__main__':
    unittest.main()
