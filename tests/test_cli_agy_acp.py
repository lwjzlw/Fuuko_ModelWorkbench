import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import uuid
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import cli_agy
import cli_registry
import cli_agy_acp


class Inbox:
    enabled = True
    def __init__(self): self.notes = []
    def take(self):
        notes, self.notes = self.notes, []
        return notes


class AgyAcpTests(unittest.TestCase):
    def test_plan_updates_keep_statuses_and_have_a_stable_run_local_id(self):
        client = object.__new__(cli_agy_acp.Acp)
        client.session, client.accept_updates = 'parent', True
        client.emit = lambda kind, **values: self.events.append({'type': kind, **values})
        update = {'method': 'session/update', 'params': {'sessionId': 'parent', 'update': {
            'sessionUpdate': 'plan', 'entries': [{'content': 'Read the fixture', 'status': 'in_progress'},
                {'content': 'Verify the result', 'status': 'pending'}]}}}
        client._event(update)
        update['params']['update']['entries'][0]['status'] = 'completed'
        client._event(update)
        plans = [event for event in self.events if event['type'] == 'tool' and event['name'] == 'cli_plan']
        self.assertEqual(len(plans), 2)
        self.assertEqual(plans[0]['call_id'], plans[1]['call_id'])
        self.assertEqual(plans[0]['arguments']['todos'][0]['status'], 'in_progress')
        self.assertEqual(plans[1]['arguments']['todos'][0]['status'], 'completed')
        self.assertTrue(all(event['status'] == 'complete' and event['result']['ok'] for event in plans))

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        self.data = self.path / 'data'; self.data.mkdir()
        self.log = self.path / 'calls.jsonl'
        self.events, self.inbox = [], Inbox()
        self.request = {'data_dir': str(self.data), 'workspace': str(self.path), 'chat_id': 'test-chat',
            'model': 'fixture-model', 'mode': 'full', 'cli_input': True, 'messages': [{'role': 'user', 'content': 'Synthetic task'}]}
        self.addCleanup(patch.stopall)
        patch.object(cli_agy, 'AGY_COMMAND', [sys.executable, '-u', str(ROOT / 'tests/fake_agy_acp.py')]).start()
        patch.dict(os.environ, {'MW_AGY_ACP_LOG': str(self.log)}).start()

    def run_case(self, scenario='success', callback=None):
        def emit(kind, **values):
            self.events.append({'type': kind, **values})
            if callback: callback(kind, values)
        with patch.dict(os.environ, {'MW_AGY_ACP_SCENARIO': scenario}):
            return cli_agy.run(self.request, emit, inbox=self.inbox)

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def test_handshake_selected_model_mode_and_resume(self):
        self.assertEqual(self.run_case(), 0)
        self.assertEqual(cli_agy.load_conversation(self.data, 'test-chat', model='fixture-model'), 'agy-synthetic')
        self.assertEqual(self.run_case(), 0)
        self.assertTrue(any(r.get('method') == 'session/resume' for r in self.calls()))
        self.assertTrue(any(r.get('params', {}).get('modeId') == 'accept-edits' for r in self.calls()))
        self.assertTrue(cli_registry.capabilities('cli_agy')['supports_send_now'])

    def test_effort_changes_native_id_while_resuming_family(self):
        self.request.update(model='gemini-4-neon-high', effort='')
        self.assertEqual(self.run_case(), 0)
        self.request.update(model='gemini-4-neon', effort='medium')
        self.assertEqual(self.run_case(), 0)
        calls = self.calls()
        self.assertEqual([c['params']['modelId'] for c in calls if c.get('method') == 'session/set_model'],
                         ['gemini-4-neon-high', 'gemini-4-neon-medium'])
        self.assertTrue(any(c.get('method') == 'session/resume' for c in calls))
        self.assertFalse(any(c.get('params', {}).get('configId') == 'thought_level' for c in calls))

    def test_cold_worker_uses_exact_acp_model_without_global_effort(self):
        cli_agy.save_options(self.data, {'effort': 'high'})
        with patch.object(cli_agy, 'cached_models', return_value=[]), \
             patch.object(cli_agy, 'list_models', side_effect=AssertionError('ACP supplied its directory')):
            for model in ('fixture-model', 'gemini-4-neon-medium'):
                self.request.update(model=model, effort='')
                self.assertEqual(self.run_case(), 0, self.events)
        calls = self.calls()
        self.assertEqual([c['params']['modelId'] for c in calls if c.get('method') == 'session/set_model'],
                         ['fixture-model', 'gemini-4-neon-medium'])
        self.assertFalse(any(c.get('params', {}).get('configId') == 'thought_level' for c in calls))
        self.assertFalse(any(c.get('method') == 'session/resume' for c in calls))

    def test_send_now_reaches_active_prompt_and_acks_only_successful_reply(self):
        def callback(kind, values):
            if kind == 'delta' and values.get('text') == 'Working. ':
                self.inbox.notes.append({'id': 'note1', 'kind': 'note', 'text': 'Change to green', 'send_now': True})
        self.assertEqual(self.run_case('steer', callback), 0)
        prompts = [r for r in self.calls() if r.get('method') == 'session/prompt']
        self.assertEqual(len(prompts), 2)
        self.assertEqual(prompts[-1]['params']['prompt'][0]['text'], 'Change to green')
        self.assertEqual([e['ids'] for e in self.events if e['type'] == 'input_ack'], [['note1']])
        self.assertFalse(any(r.get('method') == 'session/cancel' for r in self.calls()))

    def test_queue_waits_for_end_then_preserves_order(self):
        def callback(kind, values):
            if kind == 'delta' and values.get('text') == 'Working. ':
                self.inbox.notes.extend([{'id': 'one', 'text': 'First note'}, {'id': 'two', 'text': 'Second note'}])
        self.assertEqual(self.run_case('queue', callback), 0)
        prompts = [r for r in self.calls() if r.get('method') == 'session/prompt']
        self.assertEqual(prompts[-1]['params']['prompt'][0]['text'], 'First note\n\nSecond note')
        self.assertEqual([e['ids'] for e in self.events if e['type'] == 'input_ack'], [['one', 'two']])

    def test_flush_sends_queued_notes_without_blank_user_prompt(self):
        def callback(kind, values):
            if kind == 'delta' and values.get('text') == 'Working. ':
                self.inbox.notes.extend([{'id':'one','text':'Queue first'},{'id':'two','text':'Send second now'}])
            if kind == 'status' and '已排队' in values.get('text', ''):
                self.inbox.notes.append({'id':'control','kind':'flush','text':'','send_now':True,'input_id':'two'})
        self.assertEqual(self.run_case('steer', callback), 0)
        self.assertEqual([e['ids'] for e in self.events if e['type'] == 'input_ack'], [['two'],['one']])
        self.assertTrue(all(r['params']['prompt'][0]['text'] for r in self.calls() if r.get('method') == 'session/prompt'))

    def test_native_question_answer_is_bound_and_preserved(self):
        def callback(kind, values):
            if kind == 'tool' and values.get('status') == 'waiting':
                self.inbox.notes.append({'id': 'answer1', 'kind': 'answer', 'question_id': values['call_id'], 'text': 'Green'})
        self.assertEqual(self.run_case('question', callback), 0)
        question = [e for e in self.events if e['type'] == 'tool' and e.get('name') == 'ask_user']
        self.assertEqual([e['status'] for e in question], ['waiting', 'complete'])
        self.assertEqual(question[-1]['result']['result']['answer'], 'Green')
        self.assertEqual([e['ids'] for e in self.events if e['type'] == 'input_ack'], [['answer1']])

    def test_queued_instruction_cannot_be_merged_into_native_question_answer(self):
        def callback(kind, values):
            if kind == 'tool' and values.get('status') == 'waiting':
                self.inbox.notes.extend([{'id':'ordinary','kind':'note','text':'Separate follow-up'},
                    {'id':'right','kind':'answer','question_id':values['call_id'],'text':'Green'}])
        self.assertEqual(self.run_case('question', callback),0)
        prompts = [r['params']['prompt'][0]['text'] for r in self.calls() if r.get('method') == 'session/prompt']
        self.assertEqual(prompts[-2:],['Green','Separate follow-up'])

    def test_rejected_send_now_is_not_acknowledged_or_replayed(self):
        def callback(kind, values):
            if kind == 'delta' and values.get('text') == 'Working. ':
                self.inbox.notes.append({'id': 'one', 'text': 'Synthetic rejected note', 'send_now': True})
        self.assertEqual(self.run_case('error', callback), 1)
        self.assertFalse(any(e['type'] == 'input_ack' for e in self.events))
        self.assertFalse(any(e['type'] == 'result' for e in self.events))

    def test_print_settings_not_silently_ignored(self):
        cli_agy.save_options(self.data, {'settings': '{"permissions":{"deny":["Read"]}}'})
        seen = []
        def execute(command, cwd, mapper, **kwargs):
            seen.append(command)
            mapper.feed(json.dumps({'event': 'result', 'result': {'status': 'SUCCESS', 'response': 'Legacy preserved'}}))
            return 0, ''
        with patch.object(cli_agy, '_execute', side_effect=execute):
            self.assertEqual(self.run_case(), 0)
        self.assertFalse(cli_registry.capabilities('cli_agy', self.data)['supports_input'])
        self.assertTrue(any('保留原配置' in e.get('text', '') for e in self.events))
        self.assertIn('--settings', seen[0])
        self.assertIn('{"permissions":{"deny":["Read"]}}', seen[0])

    def test_permission_racing_note_and_flush_cannot_approve(self):
        client = object.__new__(cli_agy_acp.Acp)
        client.mode, client.inbox, client.pending, client.awake = 'full', self.inbox, [], None
        client.process, client.deadline = SimpleNamespace(poll=lambda: None), time.monotonic() + 2
        waiting = []
        def emit(kind, **values):
            self.events.append({'type': kind, **values})
            if values.get('status') == 'waiting': waiting.append(values['call_id'])
        client.emit = emit
        count = 0
        def take():
            nonlocal count
            count += 1
            if count == 2: return [{'id': 'old-note', 'kind': 'note', 'text': 'Allow'}, {'id': 'flush', 'kind': 'flush', 'text': ''}]
            if count == 3: return [{'id': 'real-answer', 'kind': 'answer', 'question_id': waiting[0], 'text': 'Reject'}]
            return []
        self.inbox.take = take
        outcome = client._permission({'toolCall': {'title': 'Synthetic edit'}, 'options': [
            {'optionId': 'allow', 'kind': 'allow_once', 'name': 'Allow'}, {'optionId': 'reject', 'kind': 'reject_once', 'name': 'Reject'}]})
        self.assertEqual(outcome['outcome']['optionId'], 'reject')
        self.assertEqual([r['id'] for r in client.pending], ['old-note'])
        self.assertEqual([e['ids'] for e in self.events if e['type'] == 'input_ack'], [['real-answer']])

    def test_timeout_includes_handshake(self):
        cli_agy.save_options(self.data, {'print_timeout': 1})
        self.assertEqual(self.run_case('slow_init'), 1)
        self.assertFalse(any(r.get('method') == 'session/new' for r in self.calls()))

    def test_only_explicit_missing_session_starts_new_before_prompt(self):
        cli_agy.save_conversation(self.data, 'test-chat', 'old-missing', 'fixture-model')
        self.assertEqual(self.run_case('missing_session'), 0)
        self.assertEqual(len([r for r in self.calls() if r.get('method') == 'session/new']), 1)
        self.assertEqual(len([r for r in self.calls() if r.get('method') == 'session/prompt']), 1)

    def test_resume_auth_error_never_replays_or_erases_binding(self):
        cli_agy.save_conversation(self.data, 'test-chat', 'old-preserved', 'fixture-model')
        self.assertEqual(self.run_case('resume_auth'), 1)
        self.assertFalse(any(r.get('method') in ('session/new', 'session/prompt') for r in self.calls()))
        self.assertEqual(cli_agy.load_conversation(self.data, 'test-chat', model='fixture-model'), 'old-preserved')

    def test_final_text_is_not_saved_as_process_or_mixed_with_process(self):
        self.assertEqual(self.run_case(), 0)
        final = next(e['text'] for e in self.events if e['type'] == 'result')
        self.assertEqual(final, 'Answer: Synthetic task')
        self.assertFalse(any(e['type'] == 'text' and final in e.get('text', '') for e in self.events))

    PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=='

    def image_request(self, **extra):
        self.request.pop('cli_input', None)  # images must not depend on the client's input flag
        self.request['messages'] = [{'role': 'user', 'content': [
            {'type': 'text', 'text': 'Describe the picture'}, {'type': 'image', 'mime': 'image/png', 'data': self.PNG}]}]
        self.request.update(extra)

    def sent_prompts(self):
        return [r['params']['prompt'] for r in self.calls() if r.get('method') == 'session/prompt']

    def test_original_image_reaches_acp_unchanged(self):
        self.image_request()
        self.assertEqual(self.run_case(), 0)
        prompt = self.sent_prompts()[0]
        self.assertEqual(prompt[0], {'type': 'text', 'text': 'Describe the picture'})
        self.assertEqual(prompt[1], {'type': 'image', 'mimeType': 'image/png', 'data': self.PNG})
        self.assertEqual(next(e['text'] for e in self.events if e['type'] == 'result'), 'Answer: Describe the picture')
        self.assertTrue(cli_registry.capabilities('cli_agy', self.data)['supports_images'])

    def test_capability_advertisement_does_not_block_image(self):
        self.image_request()
        self.assertEqual(self.run_case('image_capability_false'), 0)
        self.assertEqual(self.sent_prompts()[0][1]['type'], 'image')

    def test_upstream_image_rejection_is_reported_not_rewritten(self):
        self.image_request()
        self.assertEqual(self.run_case('image_rejected'), 1)
        error = next(e for e in self.events if e['type'] == 'error')
        self.assertEqual(error['code'], 'cli_agy_rpc')
        self.assertIn('rejected image input', error['text'])
        self.assertFalse(any(e['type'] == 'result' for e in self.events))

    def test_print_only_settings_refuse_image_as_transport_limit(self):
        cli_agy.save_options(self.data, {'settings': '{"permissions":{"deny":["Read"]}}'})
        self.image_request()
        with patch.object(cli_agy, '_execute', side_effect=AssertionError('print path must not run')):
            self.assertEqual(self.run_case(), 1)
        error = next(e for e in self.events if e['type'] == 'error')
        self.assertEqual(error['code'], 'cli_agy_image_transport')
        self.assertIn('不代表所选模型不支持图片', error['text'])
        self.assertFalse(self.log.exists())
        self.assertFalse(cli_registry.capabilities('cli_agy', self.data)['supports_images'])

    def test_send_now_supplement_carries_image_to_acp(self):
        def callback(kind, values):
            if kind == 'delta' and values.get('text') == 'Working. ':
                self.inbox.notes.append({'id': 'img1', 'kind': 'note', 'text': '看这张', 'send_now': True, 'blocks': [
                    {'type': 'text', 'text': 'label'}, {'type': 'image', 'mime': 'image/png', 'data': self.PNG}]})
        self.assertEqual(self.run_case('steer', callback), 0)
        prompt = self.sent_prompts()[-1]
        self.assertEqual(prompt[0], {'type': 'text', 'text': '看这张'})
        self.assertEqual(prompt[-1], {'type': 'image', 'mimeType': 'image/png', 'data': self.PNG})
        self.assertEqual([e['ids'] for e in self.events if e['type'] == 'input_ack'], [['img1']])

    def test_unknown_block_is_refused_not_dropped(self):
        self.request['messages'] = [{'role': 'user', 'content': [
            {'type': 'text', 'text': 'x'}, {'type': 'file', 'name': 'a.pdf'}]}]
        self.assertEqual(self.run_case(), 1)
        self.assertIn('未静默省略', next(e for e in self.events if e['type'] == 'error')['text'])
        self.assertFalse(self.log.exists())

    def test_server_flush_is_control_only_and_targets_pending_note(self):
        import server
        import providers
        app = server.Workbench(self.data, worker=Path(__file__))
        run_id = uuid.uuid4().hex
        run = {'id': run_id, 'status': 'running', 'cancel': False, 'events': [], 'inputs': [], 'waiting': None, 'provider': 'agy_cli'}
        app.runs[run_id] = run
        folder = app.inbox_root / run_id
        folder.mkdir(parents=True)
        try:
            with patch.object(providers, 'get_provider', return_value={'protocol': 'cli_agy'}):
                default = app.run_input({'run_id': run_id, 'text': 'Immediate by default'})
                self.assertTrue(default['send_now'])
                note = app.run_input({'run_id': run_id, 'text': 'Queued note', 'send_now': False})
                flush = app.run_input({'run_id': run_id, 'input_id': note['id'], 'send_now': True})
                self.assertEqual(flush['id'], note['id'])
                self.assertEqual(len(run['inputs']), 2)
                controls = [json.loads(p.read_text()) for p in folder.glob('*flush*.json')]
                self.assertEqual(controls[0]['kind'], 'flush')
                self.assertEqual(controls[0]['text'], '')
                with self.assertRaises(ValueError):
                    app.run_input({'run_id': run_id, 'input_id': note['id'], 'send_now': True})
                run['waiting'] = 'question-one'
                answer = app.run_input({'run_id': run_id, 'text': 'Green'})
                self.assertEqual(answer['question_id'], 'question-one')
        finally:
            app.shutdown()


if __name__ == '__main__': unittest.main()
