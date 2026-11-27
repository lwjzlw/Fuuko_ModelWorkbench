"""Host send/cancel integration with real local worker processes, no network."""
import json
import sys
import tempfile
import time
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import auto_handoff
import memory_settings
import providers
import server
from handoff_store import HandoffError

MAIN_WORKER = '''import json,sys
from pathlib import Path
r=json.load(sys.stdin)
Path(r['data_dir'],'sent.json').write_text(json.dumps(r),encoding='utf-8')
for kind,number,tokens in [('usage',1,10),('compaction_usage',1,20),('usage',2,30),('compaction_usage',1,20)]:
 e={'type':kind,'raw':{'prompt_tokens':tokens,'completion_tokens':1},'protocol':'chat_completions'}
 e['sequence' if kind=='compaction_usage' else 'step']=number
 print(json.dumps(e),flush=True)
print(json.dumps({'type':'result','text':'Synthetic business answer.'}),flush=True)
'''
SUMMARY_WORKER = '''import json,sys,time
from pathlib import Path
r=json.load(sys.stdin);root=Path(r['data_dir'])
(root/'summary-entered').write_text('entered',encoding='utf-8')
mode=(root/'summary-mode').read_text() if (root/'summary-mode').exists() else ''
if mode=='hold': time.sleep(30)
source=json.loads(r['model_input'])['sources'][0]
summary={'schema_version':1,'items':[{'section':s,'text':'Synthetic summary '+s,'verification':'reported','sources':[{'source_id':source['source_id'],'quote':source['text'][:40]}]} for s in ('objective','unfinished','next_action')]}
print(json.dumps({'ok':mode!='fail','derived_summary':summary,'usage':{'prompt_tokens':100,'completion_tokens':50},'protocol':'chat_completions'}),flush=True)
'''


class AutomaticHostTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-auto-host-')
        root = Path(self.temp.name)
        self.data = root / 'data'
        self.project = root / 'project'
        self.project.mkdir()
        main = root / 'main.py'; main.write_text(MAIN_WORKER, encoding='utf-8')
        summary = root / 'summary.py'; summary.write_text(SUMMARY_WORKER, encoding='utf-8')
        memory_settings.update(self.data, {'auto_enabled': False, 'semantic_enabled': False})
        self.app = server.Workbench(self.data, worker=main)
        self.app.handoffs.worker = summary
        providers.save_provider({'id': 'fixture', 'label': 'Fixture', 'protocol': 'chat_completions',
            'base_url': 'http://127.0.0.1:9', 'model': 'exact', 'models': ['exact'],
            'auth': {'mode': 'none'}, 'retry_count': 0, 'context_chars': 40000, 'max_output_tokens': 1024})
        project = self.app.store.add_project('Synthetic', self.project)
        self.chat = self.app.store.create_chat(project['id'], 'fixture', 'exact')
        self.binding = {'chat_id': self.chat['id'], 'provider': 'fixture', 'model': 'exact'}
        self.originals = []
        for i in range(6):
            self.originals.append(self.app.store.add_message(self.chat['id'], 'user',
                f'Constraint {i}: preserve originals; local checks only, no deployment.', 'fixture', 'exact'))
            self.originals.append(self.app.store.add_message(self.chat['id'], 'assistant',
                f'OLD_{i} ' + 'Public bounded evidence. ' * 420, 'fixture', 'exact'))

    def tearDown(self):
        for run in list(self.app.runs.values()):
            if run['status'] == 'running': self.app.cancel(run['id'])
        self.app.handoffs.stop()
        self.app.auto_memory.stop()
        until = time.monotonic() + 5
        while any(r['status'] == 'running' for r in self.app.runs.values()) and time.monotonic() < until:
            time.sleep(.02)
        self.temp.cleanup()

    def send(self):
        result = self.app.send({**self.binding, 'text': 'LATEST: retain all original files and finish local verification.', 'mode': 'chat'})
        return self.app.runs[result['run_id']]

    def wait(self, predicate):
        until = time.monotonic() + 10
        while not predicate() and time.monotonic() < until: time.sleep(.02)
        self.assertTrue(predicate())

    def finished(self, run):
        self.wait(lambda: run['status'] != 'running')
        return json.loads((self.data / 'sent.json').read_text(encoding='utf-8')) if (self.data / 'sent.json').exists() else None

    def test_automatic_summary_installs_then_sends_once_with_latest_and_recent_originals(self):
        run = self.send(); sent = self.finished(run)
        self.assertEqual(run['status'], 'complete', run['events'])
        jobs = self.app.handoffs.list(self.binding)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]['trigger'], 'automatic')
        self.assertEqual(jobs[0]['owner_run_id'], run['id'])
        self.assertIn('derived_history_handoff', sent['messages'][1]['content'])
        text = json.dumps(sent['messages'])
        self.assertNotIn('OLD_0', text)
        self.assertIn('OLD_4', text); self.assertIn('OLD_5', text)
        self.assertTrue(sent['messages'][-1]['content'].startswith('LATEST:'))
        saved = self.app.store.get_chat(self.chat['id'])['messages']
        self.assertEqual([m['content'] for m in saved[:12]], [m['content'] for m in self.originals])

    def test_disabled_setting_preserves_existing_send_and_skips_summary(self):
        auto_handoff.update_settings(self.data, {'auto_enabled': False})
        run = self.send(); sent = self.finished(run)
        self.assertEqual(run['status'], 'complete')
        self.assertFalse(sent['auto_handoff_enabled'])
        self.assertEqual(self.app.handoffs.list(self.binding), [])

    def test_pressure_failure_does_not_strand_reserved_turn(self):
        with patch.object(self.app, '_handoff_pressure', side_effect=ValueError('synthetic unavailable estimate')):
            run = self.send()
        self.assertIsNotNone(self.finished(run))
        self.assertEqual(run['status'], 'complete')
        self.assertEqual(self.app.handoffs.list(self.binding), [])

    def test_long_backlog_advances_multiple_segments_before_actual_application(self):
        # Enough space for the installed source index and last two original
        # turns, while the backlog still requires more than three summaries.
        source = providers.get_provider('fixture')
        source['context_chars'] = 70000
        providers.save_provider(source)
        for i in range(6, 48):
            self.app.store.add_message(self.chat['id'], 'user',
                f'Original instruction {i}: preserve all evidence and verify changes.', 'fixture', 'exact')
            self.app.store.add_message(self.chat['id'], 'assistant',
                f'OLD_{i} ' + 'Public bounded evidence. ' * 420, 'fixture', 'exact')
        run = self.send(); sent = self.finished(run)
        self.assertEqual(run['status'], 'complete', run['events'])
        jobs = self.app.handoffs.list(self.binding)
        self.assertGreater(len(jobs), 3)
        self.assertIn('derived_history_handoff', sent['messages'][1]['content'])
        applied = [e for e in run['events'] if e.get('auto_handoff', {}).get('state') == 'installed']
        self.assertEqual(len(applied), 1)
        self.assertEqual(applied[0]['auto_handoff']['segments'], len(jobs))
        self.assertIn('OLD_47', json.dumps(sent['messages']))

    def test_small_chat_does_not_count_maximum_possible_workspace_rules_as_used(self):
        request = {**self.binding, 'system': 'A short system prompt.', 'workspace': str(self.project),
            'mode': 'chat', 'delegation_enabled': False, 'max_tokens': 32768,
            'data_dir': str(self.data), 'project_id': self.chat['project_id'],
            'run_id': 'a' * 32, 'interactive': True}
        source = providers.get_provider('fixture')
        source.update(context_window_tokens=65536, max_output_tokens=32768)
        providers.save_provider(source)
        context = {'messages': [{'role': 'user', 'content': 'Hello.'}],
            'system': request['system'], 'omitted_messages': 0}
        pressure = self.app._handoff_pressure(context, request)
        self.assertFalse(auto_handoff.decide(**pressure)['needed'], pressure)

    def test_cancel_during_summary_never_starts_business_worker(self):
        (self.data / 'summary-mode').write_text('hold')
        run = self.send()
        self.wait(lambda: (self.data / 'summary-entered').exists())
        self.assertEqual(self.app.handoffs.active_count(), 0)  # Parent owns the one slot.
        self.app.cancel(run['id'])
        self.assertIsNone(self.finished(run))
        self.assertEqual(run['status'], 'cancelled')
        self.assertFalse(any(x['state'] == 'installed' for x in self.app.handoff_store.list(**self.binding)))

    def test_failed_summary_falls_back_without_retry_or_duplicate_business_send(self):
        (self.data / 'summary-mode').write_text('fail')
        run = self.send(); sent = self.finished(run)
        self.assertEqual(run['status'], 'complete')
        self.assertEqual(len(self.app.handoffs.list(self.binding)), 1)
        self.assertNotIn('derived_history_handoff', json.dumps(sent['messages']))
        self.assertTrue(sent['messages'][-1]['content'].startswith('LATEST:'))

    def test_source_change_while_summarizing_never_dispatches_business_request(self):
        (self.data / 'summary-mode').write_text('hold')
        run = self.send()
        self.wait(lambda: (self.data / 'summary-entered').exists())
        source = providers.get_provider('fixture')
        source['base_url'] = 'http://127.0.0.1:10'
        providers.save_provider(source)
        # End only the synthetic summary process; source CAS must reject resume.
        job = self.app.handoffs.list(self.binding)[0]
        self.app.handoffs._kill(self.app.handoffs.owned[job['id']]['process'])
        self.assertIsNone(self.finished(run))
        self.assertEqual(run['status'], 'error')

    def test_auxiliary_usage_does_not_shift_normal_request_usage_sequence(self):
        auto_handoff.update_settings(self.data, {'auto_enabled': False})
        run = self.send(); self.finished(run)
        with self.app.store._connection() as db:
            rows = json.loads(db.execute('SELECT payload FROM message_usage WHERE message_id=?', (run['message_id'],)).fetchone()['payload'])
        self.assertEqual([r['input_tokens'] for r in rows], [10, 30, 20])
        self.assertEqual(rows[-1]['purpose'], 'runtime_compaction')
        self.assertEqual(run['usage']['input_tokens'], 60)

    def test_pending_capture_only_excludes_exact_empty_tail(self):
        user = self.app.store.add_message(self.chat['id'], 'user', 'New pending instruction', 'fixture', 'exact')
        assistant = self.app.store.add_message(self.chat['id'], 'assistant', '', 'fixture', 'exact', status='pending')
        fp = self.app._source_fingerprint('fixture', 'exact')
        pending = {'source_message_id': user['id'], 'assistant_message_id': assistant['id']}
        with self.assertRaises(HandoffError):
            self.app.handoff_store.capture(**self.binding, source_fingerprint=fp)
        with self.assertRaises(HandoffError):
            self.app.handoff_store.capture(**self.binding, source_fingerprint=fp,
                pending_turn={**pending, 'source_message_id': self.originals[-2]['id']})
        record = self.app.handoff_store.capture(**self.binding, source_fingerprint=fp, pending_turn=pending)
        self.assertNotIn(user['id'], record['covered_message_ids'])
        self.assertEqual(len(record['retained_message_ids']), 4)
        self.app.handoff_store.reject(record['id'], 'synthetic_test')
        self.app.store.update_message(assistant['id'], content='Already executing')
        with self.assertRaises(HandoffError):
            self.app.handoff_store.capture(**self.binding, source_fingerprint=fp, pending_turn=pending)


if __name__ == '__main__': unittest.main()
