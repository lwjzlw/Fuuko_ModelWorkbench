"""A backend restart for a code update must not interrupt running turns.

The synthetic worker below talks like the real one (JSON Lines on stdout) and waits for a
"go" file before it answers, so a test can restart the backend while the turn is running.
"""
import json
import os
from pathlib import Path
import sys
import time


def synthetic_worker():
    request = json.load(sys.stdin)
    text = request["messages"][-1]["content"]
    gate = Path(request["data_dir"]) / ("go-" + request["run_id"])
    print(json.dumps({"type": "status", "text": "synthetic worker started"}), flush=True)
    print(json.dumps({"type": "text", "text": "process note", "segment": {"final": False}}), flush=True)
    print(json.dumps({"type": "tool", "name": "run_command", "call_id": "c1", "status": "running",
                      "arguments": {"command": "echo"}}), flush=True)
    deadline = time.monotonic() + 20
    while not gate.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    print(json.dumps({"type": "tool", "name": "run_command", "call_id": "c1", "status": "complete",
                      "result": {"ok": True}}), flush=True)
    print(json.dumps({"type": "result", "text": "answer to " + text}), flush=True)


if os.environ.get("WORKBENCH_HANDOVER_WORKER") == "1" and __name__ == "__main__":
    synthetic_worker()
    raise SystemExit(0)

from contextlib import closing
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import run_journal
import server
import transport


class HandoverTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="handover-synthetic-", dir=HERE)
        self.root = Path(self.temporary.name)
        self.data = self.root / "data"
        (self.root / "project").mkdir()
        patcher = patch.object(transport, "providers", return_value=[{"id": "claude"}])
        patcher.start()
        self.addCleanup(patcher.stop)
        env = patch.dict(os.environ, {"WORKBENCH_HANDOVER_WORKER": "1"})
        env.start()
        self.addCleanup(env.stop)
        self.apps = []
        self.app = self.backend()
        self.project = self.app.store.add_project("synthetic", self.root / "project")
        self.chat = self.app.store.create_chat(self.project["id"], "claude", "exact-test")

    def tearDown(self):
        for app in self.apps:
            for run in list(app.runs.values()):
                process = run.get("process")
                try:
                    if process is not None and process.poll() is None:
                        process.kill()
                        process.wait(timeout=5)
                except Exception:
                    pass
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and any(r["status"] == "running" and not r.get("handed_over")
                                                  for app in self.apps for r in app.runs.values()):
            time.sleep(0.02)
        time.sleep(0.2)
        self.temporary.cleanup()

    def backend(self):
        app = server.Workbench(self.data, worker=Path(__file__))
        self.apps.append(app)
        return app

    def start(self, text="hello"):
        data = self.app.send({"chat_id": self.chat["id"], "provider": "claude", "model": "exact-test",
                              "mode": "chat", "text": text})
        run = self.app.runs[data["run_id"]]
        self.wait(lambda: any(e.get("type") == "tool" for e in run["events"]), "worker never spoke")
        return run

    def wait(self, condition, message, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if condition():
                return
            time.sleep(0.02)
        self.fail(message)

    def message(self, app, message_id):
        with app.store._connection() as db:
            return dict(db.execute("SELECT status, content FROM messages WHERE id=?", (message_id,)).fetchone())

    def release(self, run_id):
        (self.data / ("go-" + run_id)).write_text("go", encoding="utf-8")

    def test_handover_keeps_worker_and_next_backend_settles_it(self):
        run = self.start()
        pid = run["process"].pid
        self.app.shutdown(handover=True)
        self.assertTrue(run.get("handed_over"))
        manifest = run_journal.read_manifest(run["manifest"])
        self.assertIsInstance(manifest.get("handover_offset"), int)
        self.assertGreater(manifest["handover_offset"], 0)
        self.assertIsNone(run["process"].poll(), "a handed-over worker must keep running")
        self.assertEqual(self.message(self.app, run["message_id"])["status"], "pending")

        second = self.backend()
        adopted = second.adopt_runs()
        self.assertEqual(adopted, [run["message_id"]])
        second.store.recover_interrupted(exclude=adopted)
        self.assertEqual(self.message(second, run["message_id"])["status"], "pending")
        taken = second.runs[run["id"]]
        self.assertEqual(taken["process"].pid, pid)
        self.assertEqual(taken["status"], "running")
        # Replay rebuilt the run: the open tool call is known and the new backend says it took over.
        self.wait(lambda: any(t.get("call_id") == "c1" for t in taken["tools"]), "replay did not rebuild tools")
        self.assertTrue(any("接管" in str(e.get("text", "")) for e in taken["events"] if e.get("type") == "status"))

        self.release(run["id"])
        self.wait(lambda: taken["status"] != "running", "adopted run never settled")
        self.assertEqual(taken["status"], "complete")
        saved = self.message(second, run["message_id"])
        self.assertEqual(saved["status"], "complete")
        self.assertEqual(saved["content"], "answer to hello")
        self.wait(lambda: not any(run_journal.root(self.data).glob(run["id"] + ".*")), "journal not removed")

    def test_worker_that_finished_during_the_restart_is_saved(self):
        run = self.start("gap")
        self.app.shutdown(handover=True)
        process = run["process"]
        self.release(run["id"])
        process.wait(timeout=10)
        second = self.backend()
        adopted = second.adopt_runs()
        second.store.recover_interrupted(exclude=adopted)
        taken = second.runs[run["id"]]
        self.wait(lambda: taken["status"] != "running", "finished worker was not settled")
        saved = self.message(second, run["message_id"])
        self.assertEqual((saved["status"], saved["content"]), ("complete", "answer to gap"))

    def test_plain_shutdown_still_stops_running_turns(self):
        run = self.start()
        self.app.shutdown()
        self.assertFalse(run.get("handed_over"))
        self.wait(lambda: run["process"].poll() is not None, "worker kept running after a plain shutdown")
        self.wait(lambda: run["status"] != "running", "cancelled run never settled")
        self.assertEqual(run["status"], "cancelled")

    def test_runs_that_cannot_move_are_listed_and_stopped(self):
        run = self.start()
        run["dev_copy_plan"] = {"source": "x"}  # a development-copy run merges back in this process only
        blockers = self.app.handover_blockers()
        self.assertEqual(len(blockers), 1)
        self.assertIn("开发副本", blockers[0])
        self.app.shutdown(handover=True)
        self.assertFalse(run.get("handed_over"))
        self.wait(lambda: run["status"] != "running", "blocked run must be stopped")
        self.assertEqual(run["status"], "cancelled")

    def test_settled_or_foreign_journals_are_not_adopted(self):
        run = self.start("done")
        self.release(run["id"])
        self.wait(lambda: run["status"] != "running", "run never finished")
        # A stale manifest for a finished turn is discarded instead of being replayed.
        run_journal.write_manifest(run_journal.paths(self.data, run["id"])[0],
                                   {"run_id": run["id"], "chat_id": self.chat["id"], "message_id": run["message_id"],
                                    "pid": 1, "started": 1, "request": {}})
        second = self.backend()
        self.assertEqual(second.adopt_runs(), [])
        self.assertFalse(run_journal.paths(self.data, run["id"])[0].exists())

    def test_wrong_process_identity_is_never_attached(self):
        process = run_journal.attach({"pid": os.getpid(), "started": 12345})
        self.assertIsInstance(process, run_journal.ExitedProcess)
        process.kill()  # must be a no-op for an unverified PID
        live = run_journal.attach({"pid": os.getpid(), "started": run_journal.process_started(os.getpid())})
        if os.name == "nt":
            self.assertIsNone(live.poll())
            live.close()

    def test_tail_returns_only_complete_lines(self):
        path = self.root / "journal.jsonl"
        path.write_bytes(b'{"a":1}\n{"b"')
        tail = run_journal.Tail(path)
        try:
            self.assertEqual(tail.read(), [(b'{"a":1}\n', 8)])
            with path.open("ab") as sink:
                sink.write(b':2}\n')
            self.assertEqual(tail.read(), [(b'{"b":2}\n', 16)])
            self.assertEqual(tail.read(final=True), [])
        finally:
            tail.close()

    def journal_event(self, run, event):
        with open(run['journal'], 'ab') as out:
            out.write((json.dumps(event) + '\n').encode('utf-8'))

    def test_tail_preserves_large_partial_line_and_final_unterminated_record(self):
        path = self.root / "partial.jsonl"
        first = b'{"id":1}\n'
        path.write_bytes(first)
        with closing(run_journal.Tail(path)) as tail:
            self.assertEqual(tail.read(), [(first, len(first))])
            payload = b'x' * (13 * 1024 * 1024)
            start = b'{"text":"'
            with path.open("ab") as sink:
                sink.write(start + payload)
                sink.flush()
                self.assertEqual(tail.read(), [])
                self.assertEqual(tail.offset, len(first))
                self.assertEqual(tail.read(), [])
                ending = '末尾"}\r\n'.encode('utf-8')
                sink.write(ending + b'{"id":2}')
            rows = tail.read()
            self.assertEqual(len(rows), 1)
            line, end = rows[0]
            self.assertTrue(line == start + payload + ending)
            self.assertEqual(end, len(first) + len(line))
            self.assertEqual(tail.read(final=True), [(b'{"id":2}', path.stat().st_size)])
            self.assertEqual(tail.read(final=True), [])

    def test_handover_preserves_inputs_acknowledgements_and_new_delivery(self):
        import worker
        run = self.start()
        first = self.app.run_input({'run_id': run['id'], 'text': 'already delivered'})
        inbox = worker.Inbox({'data_dir': str(self.data), 'run_id': run['id'], 'interactive': True})
        self.assertEqual([x['id'] for x in inbox.take()], [first['id']])
        self.journal_event(run, {'type': 'input_ack', 'ids': [first['id']]})
        self.wait(lambda: run['inputs'][0]['consumed'], 'acknowledgement not read')
        queued = self.app.run_input({'run_id': run['id'], 'text': 'still queued'})
        self.app.shutdown(handover=True)
        second = self.backend()
        second.adopt_runs()
        taken = second.runs[run['id']]
        self.wait(lambda: any(t.get('call_id') == 'c1' for t in taken['tools']), 'replay incomplete')
        self.assertEqual([(i['id'], i['consumed']) for i in taken['inputs']],
                         [(first['id'], True), (queued['id'], False)])
        added = second.run_input({'run_id': run['id'], 'text': 'after restart'})
        self.assertEqual([x['id'] for x in inbox.take()], [queued['id'], added['id']])
        self.release(run['id'])
        self.wait(lambda: taken['status'] != 'running', 'not settled')
        returned = [e for e in taken['events'] if e.get('returned_inputs')]
        self.assertEqual(returned[-1]['returned_inputs'], ['still queued', 'after restart'])

    def test_crash_preserves_attachment_metadata_and_send_now_controls(self):
        run = self.start()
        metadata = [{'id': 'synthetic-file', 'name': 'note.txt', 'kind': 'text', 'size': 4}]
        with patch.object(self.app, '_is_cli_source', return_value=True), \
                patch.object(self.app, '_accepts_cli_input', return_value=True), \
                patch('cli_registry.capabilities', return_value={'supports_send_now': True}), \
                patch('providers.get_provider', return_value={}), \
                patch.object(self.app, '_run_input_blocks', return_value=([{'type': 'text', 'text': 'data'}], metadata)):
            note = self.app.run_input({'run_id': run['id'], 'text': '', 'attachment_ids': ['synthetic-file'], 'send_now': False})
            self.app.run_input({'run_id': run['id'], 'input_id': note['id'], 'send_now': True})
        self.app.shutdown(handover=True)
        manifest = run_journal.read_manifest(run['manifest'])
        for key in ('handover_offset', 'inputs'):
            manifest.pop(key, None)
        run_journal.write_manifest(run['manifest'], manifest)
        second = self.backend()
        second.adopt_runs()
        taken = second.runs[run['id']]
        self.wait(lambda: any(t.get('call_id') == 'c1' for t in taken['tools']), 'replay incomplete')
        self.assertEqual(len(taken['inputs']), 1)
        self.assertEqual(taken['inputs'][0]['attachments'], metadata)
        self.assertTrue(taken['inputs'][0]['send_now'])
        self.assertEqual(taken['inputs'][0]['delivery'], 'immediate')
        self.release(run['id'])
        self.wait(lambda: taken['status'] != 'running', 'not settled')
        returned = [e for e in taken['events'] if e.get('returned_attachments')]
        self.assertEqual(returned[-1]['returned_attachments'], metadata)

    def test_crash_unanswered_delegation_fails_explicitly_without_redispatch(self):
        from delegation_client import call, reply_path, reply_fingerprint
        run = self.start()
        self.app.shutdown(handover=True)
        manifest = run_journal.read_manifest(run['manifest'])
        manifest.pop('handover_offset', None)
        manifest['request'].update(mode='full', delegation_enabled=True, delegation_protocol_version=2)
        run_journal.write_manifest(run['manifest'], manifest)
        event = {'type': 'delegation_request', 'action': 'run', 'call_id': 'crash-call', 'step': 2,
                 'arguments': {'task': 'never execute this twice'}}
        self.journal_event(run, event)
        second = self.backend()
        with patch.object(second, '_handle_delegation') as handler:
            second.adopt_runs()
            taken = second.runs[run['id']]
            end = run_journal.size(run['journal'])
            self.wait(lambda: taken.get('journal_offset', 0) >= end, 'replay incomplete')
            handler.assert_not_called()
            target = reply_path(manifest['request'], event['call_id'], event['action'])
            self.assertTrue(target.is_file(), 'an unanswered request must not wait forever')
            reply = json.loads(target.read_text(encoding='utf-8'))
            self.assertTrue(reply['parent_must_stop'])
            self.assertEqual(reply['request_sha256'], reply_fingerprint(manifest['request'], event['call_id'],
                                                                       event['action'], event['arguments']))
            with self.assertRaisesRegex(RuntimeError, '未可靠结算'):
                call(manifest['request'], lambda *a, **k: self.fail('must not redispatch'),
                     'delegate_task', event['arguments'], event['call_id'], 2)
        self.release(run['id'])
        self.wait(lambda: taken['status'] != 'running', 'not settled')

    def test_handover_keeps_question_answer_binding(self):
        run = self.start()
        self.journal_event(run, {'type': 'tool', 'name': 'ask_user', 'call_id': 'question-1',
                                 'status': 'waiting', 'arguments': {'question': 'Choose?'}})
        self.wait(lambda: run['waiting'] == 'question-1', 'question not shown')
        answer = self.app.run_input({'run_id': run['id'], 'text': 'yes', 'expected_waiting': 'question-1'})
        self.app.shutdown(handover=True)
        second = self.backend()
        second.adopt_runs()
        taken = second.runs[run['id']]
        self.wait(lambda: taken['waiting'] == 'question-1', 'question not restored')
        self.assertEqual(taken['inputs'][0]['id'], answer['id'])
        self.assertEqual(taken['inputs'][0]['question_id'], 'question-1')
        with self.assertRaisesRegex(ValueError, '已提交回答'):
            second.run_input({'run_id': run['id'], 'text': 'duplicate', 'expected_waiting': 'question-1'})
        self.release(run['id'])
        self.wait(lambda: taken['status'] != 'running', 'not settled')

    def test_replay_preserves_existing_bound_delegation_reply(self):
        from delegation_client import reply_path, reply_fingerprint
        run = self.start()
        self.app.shutdown(handover=True)
        manifest = run_journal.read_manifest(run['manifest'])
        manifest.pop('handover_offset', None)
        run_journal.write_manifest(run['manifest'], manifest)
        event = {'type': 'delegation_request', 'action': 'review', 'call_id': 'finished-call', 'step': 2,
                 'arguments': {'verdict': 'accepted'}}
        self.journal_event(run, event)
        target = reply_path(manifest['request'], event['call_id'], event['action'])
        target.parent.mkdir(parents=True, exist_ok=True)
        content = json.dumps({'call_id': event['call_id'], 'action': event['action'], 'result': {'ok': True},
                              'request_sha256': reply_fingerprint(manifest['request'], event['call_id'],
                                                                 event['action'], event['arguments'])})
        target.write_text(content, encoding='utf-8')
        second = self.backend()
        with patch.object(second, '_handle_delegation') as handler:
            second.adopt_runs()
            taken = second.runs[run['id']]
            end = run_journal.size(run['journal'])
            self.wait(lambda: taken.get('journal_offset', 0) >= end, 'replay incomplete')
            handler.assert_not_called()
            self.assertEqual(target.read_text(encoding='utf-8'), content)
        self.release(run['id'])
        self.wait(lambda: taken['status'] != 'running', 'not settled')

    def test_second_crash_does_not_reuse_first_hosts_handover_offset(self):
        from delegation_client import reply_path
        run = self.start()
        self.app.shutdown(handover=True)
        second = self.backend()
        with patch.object(second, '_handle_delegation') as first_handler:
            second.adopt_runs()
            taken = second.runs[run['id']]
            self.wait(lambda: any(t.get('call_id') == 'c1' for t in taken['tools']), 'first replay incomplete')
            event = {'type': 'delegation_request', 'action': 'review', 'call_id': 'second-host-call',
                     'step': 3, 'arguments': {'verdict': 'accepted'}}
            self.journal_event(taken, event)
            self.wait(lambda: first_handler.call_count == 1, 'second host did not process fresh call')
            # Simulate a crash after the side effect but before writing a reply: stop the
            # old pump without creating another graceful handover record.
            with taken['pump_lock']:
                taken['handed_over'] = True
        third = self.backend()
        with patch.object(third, '_handle_delegation') as repeated_handler:
            third.adopt_runs()
            resumed = third.runs[run['id']]
            end = run_journal.size(run['journal'])
            self.wait(lambda: resumed.get('journal_offset', 0) >= end, 'second replay incomplete')
            repeated_handler.assert_not_called()
            manifest = run_journal.read_manifest(run['manifest'])
            target = reply_path(manifest['request'], event['call_id'], event['action'])
            self.assertTrue(json.loads(target.read_text(encoding='utf-8'))['parent_must_stop'])
        self.release(run['id'])
        self.wait(lambda: resumed['status'] != 'running', 'not settled')


if __name__ == "__main__":
    unittest.main()
