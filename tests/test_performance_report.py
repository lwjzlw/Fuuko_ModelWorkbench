import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
sys.path.insert(0, str(ROOT/'scripts'))
import performance_report
from store import Store


class PerformanceReportTests(unittest.TestCase):
    def test_legacy_missing_request_metadata_is_unknown(self):
        result = performance_report.summarize_turn({'id':'legacy'}, [], {}, [])
        self.assertIsNone(result['attempts'])
        self.assertIsNone(result['failed_attempts'])
        self.assertFalse(result['request_telemetry_observed'])

    def test_attempt_correlation_and_failed_denominator_no_content(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder)/'data')
            project = store.add_project('fixture', folder)
            chat = store.create_chat(project['id'], 'fixture', 'model')
            message = store.add_message(chat['id'], 'assistant', 'PRIVATE_BODY', status='pending')
            base = {'step':1, 'request_seq':1, 'attempt':1, 'timestamp':'2026-10-24T00:00:00Z', 'elapsed_ms':0}
            events = [dict(base,seq=1,stage='start'),
                      dict(base,seq=2,stage='error',http_status=524,elapsed_ms=1000),
                      dict(base,seq=3,stage='start',attempt=2),
                      dict(base,seq=4,stage='complete',attempt=2,elapsed_ms=50,
                           performance={'prepare_ms':10, 'usage_seq':1, 'usage':{'input_tokens':40}})]
            for event in events: store.save_request_event(message['id'],event)
            store.save_context_metrics(message['id'],1,{'request_seq':1, 'request_chars':100, 'input_token_estimate':200, 'categories':{}})
            store.update_message(message['id'],status='error',content='PRIVATE_BODY')
            report = performance_report.collect(store.db_path)
            self.assertEqual(report['summary']['attempts'],2)
            self.assertEqual(report['summary']['failed_attempts'],1)
            self.assertEqual(report['summary']['statuses'],{'error':1})
            self.assertEqual(report['calibration_by_model'][0]['reported_to_estimate']['median'],0.2)
            self.assertEqual(report['turns'][0]['performance_ms']['first_body_ms']['reported'],0)
            self.assertNotIn('PRIVATE_BODY',json.dumps(report))

    def test_unbound_legacy_context_never_guessed_for_calibration(self):
        event = {'stage':'complete','request_seq':1,'attempt':1,'elapsed_ms':1,
                 'performance':{'usage':{'input_tokens':40}}}
        result = performance_report.summarize_turn({}, [event], {1:{'request_chars':100,'input_token_estimate':200}}, [])
        self.assertEqual(result['calibration'], [])


if __name__ == '__main__': unittest.main()
