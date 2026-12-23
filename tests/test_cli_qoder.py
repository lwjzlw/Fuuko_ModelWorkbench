"""Qoder ACP adapter: a synthetic ACP server stands in for the real CLI."""
import json
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import cli_qoder  # noqa: E402

FAKE = textwrap.dedent('''
    import json, sys

    session = 'fake-session-1'
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            event = json.loads(raw)
        except ValueError:
            continue
        identity, method, params = event.get('id'), event.get('method'), event.get('params') or {}
        def send(body):
            sys.stdout.write(json.dumps(body) + '\\n'); sys.stdout.flush()
        if method == 'initialize':
            send({'jsonrpc': '2.0', 'id': identity, 'result': {
                'protocolVersion': 1,
                'agentCapabilities': {'sessionCapabilities': {'resume': {}, 'close': {}},
                                      'promptCapabilities': {'image': True}}}})
        elif method == 'session/new':
            send({'jsonrpc': '2.0', 'id': identity, 'result': {
                'sessionId': session,
                'modes': {'availableModes': [{'id': 'default'}, {'id': 'acceptEdits'}], 'currentModeId': 'default'},
                'models': {'availableModels': [
                    {'modelId': 'auto', 'name': 'Auto (default)'},
                    {'modelId': 'qmodel_latest', 'name': 'Qwen4-Max'}]}}})
        elif method in ('session/resume', 'session/load'):
            send({'jsonrpc': '2.0', 'id': identity, 'result': {
                'sessionId': session,
                'models': {'availableModels': [{'modelId': 'auto', 'name': 'Auto (default)'}]}}})
        elif method == 'session/set_model':
            levels = ['high', 'none'] if params['modelId'] == 'qmodel_latest' else []
            configs = [{'id': 'reasoning_effort', 'currentValue': 'high', 'options': [{'value': l} for l in levels]}] if levels else []
            send({'jsonrpc': '2.0', 'method': 'session/update', 'params': {'sessionId': session,
                  'update': {'sessionUpdate': 'config_option_update', 'configOptions': configs}}})
            send({'jsonrpc': '2.0', 'id': identity, 'result': {}})
        elif method in ('session/set_mode', 'session/close', 'session/delete'):
            send({'jsonrpc': '2.0', 'id': identity, 'result': {}})
        elif method == 'session/prompt':
            if params['prompt'][-1].get('text') == 'progress-plan-fixture':
                send({'jsonrpc': '2.0', 'method': 'session/update', 'params': {'sessionId': session,
                      'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'Public progress.'}}}})
                send({'jsonrpc': '2.0', 'method': 'session/update', 'params': {'sessionId': session,
                      'update': {'sessionUpdate': 'plan', 'entries': [{'content': 'Read fixture', 'status': 'in_progress'}]}}})
                send({'jsonrpc': '2.0', 'method': 'session/update', 'params': {'sessionId': session,
                      'update': {'sessionUpdate': 'tool_call', 'toolCallId': 'read-1', 'name': 'Read', 'status': 'in_progress'}}})
                send({'jsonrpc': '2.0', 'method': 'session/update', 'params': {'sessionId': session,
                      'update': {'sessionUpdate': 'tool_call_update', 'toolCallId': 'read-1', 'status': 'completed',
                      'content': [{'type': 'content', 'content': {'type': 'text', 'text': 'first'}},
                                  {'type': 'content', 'content': {'type': 'text', 'text': 'second'}}]}}})
            for chunk in ('O', 'K'):
                send({'jsonrpc': '2.0', 'method': 'session/update', 'params': {
                    'sessionId': session,
                    'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': chunk}}}})
            send({'jsonrpc': '2.0', 'id': identity, 'result': {
                'stopReason': 'end_turn', '_meta': {'quota': {'total_credits': 0.25}}}})
        else:
            send({'jsonrpc': '2.0', 'id': identity, 'result': {}})
''')


class QoderAcpTests(unittest.TestCase):
    def test_plan_and_public_progress_are_preserved_separately_from_final(self):
        events = []
        request = {'workspace': self.folder.name, 'model': 'Auto', 'data_dir': self.folder.name,
                   'chat_id': 'progress-chat', 'mode': 'read',
                   'messages': [{'role': 'user', 'content': 'progress-plan-fixture'}]}
        self.assertEqual(cli_qoder.run(request, lambda kind, **values: events.append({'type': kind, **values}),
                                     self.item()), 0)
        self.assertEqual(events[-1]['text'], 'OK')
        progress = [event for event in events if event['type'] == 'text']
        self.assertEqual([event['text'] for event in progress], ['Public progress.'])
        plans = [event for event in events if event['type'] == 'tool' and event['name'] == 'cli_plan']
        self.assertEqual(plans[0]['arguments']['todos'], [{'content': 'Read fixture', 'status': 'in_progress'}])
        read = [event for event in events if event['type'] == 'tool' and event['call_id'] == 'read-1']
        self.assertEqual(read[-1]['result']['result']['output'], 'first\nsecond')

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.fake = Path(self.folder.name) / 'fake_qoder.py'
        self.fake.write_text(FAKE, encoding='utf-8')
        self.cache = Path(self.folder.name) / 'qoder-models.json'
        cache = patch.object(cli_qoder, '_cache_path', return_value=self.cache)
        cache.start()
        self.addCleanup(cache.stop)
        self.old = cli_qoder.QODER_COMMAND
        cli_qoder.QODER_COMMAND = [sys.executable, str(self.fake)]
        cli_qoder._MODEL_CACHE.update(at=0, models=[])
        self.addCleanup(self._restore)

    def _restore(self):
        cli_qoder.QODER_COMMAND = self.old
        cli_qoder._MODEL_CACHE.update(at=0, models=[])

    def item(self):
        return {'id': 'qoder_cli', 'label': 'Qoder', 'protocol': 'cli_qoder',
                'auth': {'mode': 'cli'}, 'base_url': '', 'builtin': True}

    def test_lists_models_from_the_acp_session(self):
        rows = cli_qoder.list_models(refresh=True)
        self.assertEqual([row['id'] for row in rows], ['auto', 'qmodel_latest'])
        self.assertEqual(rows[1]['supported_reasoning_efforts'], ['none', 'high'])
        self.assertEqual(rows[1]['default_reasoning_effort'], 'high')
        self.assertEqual(rows[0]['supported_reasoning_efforts'], [])
        self.assertEqual(rows[1]['label'], 'Qwen4-Max')
        self.assertTrue(rows[0]['default'])

    def test_version_one_catalog_upgrades_on_first_selection_and_is_reused_offline(self):
        import reasoning_effort
        old = [{'id': 'qmodel_latest', 'label': 'Qwen4-Max'}]
        self.cache.write_text(json.dumps({'version': 1, 'models': old}), encoding='utf-8')
        original = self.cache.read_bytes()
        with patch.object(cli_qoder, '_Acp', side_effect=AssertionError('bootstrap started Qoder')):
            self.assertEqual(cli_qoder.cached_models(), old)
            self.assertFalse(cli_qoder.models_cached())
        with patch.object(cli_qoder, 'find_qoder', return_value=None):
            self.assertEqual(cli_qoder.list_models(), old)
            self.assertEqual(self.cache.read_bytes(), original)
        rows = cli_qoder.list_models()
        self.assertEqual(json.loads(self.cache.read_bytes())['version'], 2)
        self.assertEqual(cli_qoder.models_cached(), True)
        # Fresh companion subprocess, no CLI call required for the lower control.
        cli_qoder._MODEL_CACHE.update(at=0, models=[])
        with patch.object(cli_qoder, '_Acp', side_effect=AssertionError('warm cache restarted Qoder')):
            self.assertEqual(cli_qoder.list_models(), rows)
            cap = reasoning_effort.capability(self.item(), 'qmodel_latest', models=cli_qoder.cached_models())
            self.assertEqual((cap['default'], [o['value'] for o in cap['options']]), ('high', ['none','high']))

    def test_selected_model_effort_is_sent_before_prompt_and_unavailable_levels_are_rejected(self):
        calls, real = [], cli_qoder._Acp.request
        def capture(client, method, params, *args, **kwargs):
            calls.append((method, params))
            return real(client, method, params, *args, **kwargs)
        req = {'workspace': self.folder.name, 'data_dir': self.folder.name, 'model': 'qmodel_latest',
               'mode': 'full', 'effort': 'none', 'messages': [{'role': 'user', 'content': 'hi'}]}
        with patch.object(cli_qoder._Acp, 'request', capture):
            self.assertEqual(cli_qoder.run(req, lambda *a, **kw: None, self.item()), 0)
            self.assertEqual(next(p['value'] for m, p in calls if m == 'session/set_config_option'), 'none')
            calls.clear()
            self.assertNotEqual(cli_qoder.run({**req, 'effort': 'medium'}, lambda *a, **kw: None, self.item()), 0)
            self.assertNotIn('session/prompt', [m for m, _ in calls])

    def test_run_maps_chunks_and_reports_credits(self):
        events = []
        request = {'workspace': self.folder.name, 'model': 'Auto', 'data_dir': self.folder.name,
                   'chat_id': 'chat-1', 'mode': 'read',
                   'messages': [{'role': 'user', 'content': 'hi'}]}
        code = cli_qoder.run(request, lambda kind, **values: events.append({'type': kind, **values}),
                             self.item())
        self.assertEqual(code, 0)
        result = next(event for event in events if event['type'] == 'result')
        self.assertEqual(result['text'], 'OK')
        self.assertEqual(result['steps'], 1)
        self.assertTrue(any('0.2500 Credits' in event.get('text', '') for event in events
                            if event['type'] == 'status'))
        self.assertEqual(cli_qoder.load_conversation(self.folder.name, 'chat-1'), 'fake-session-1')

    def test_supplements_keep_file_and_image_blocks_before_ack(self):
        from unittest.mock import Mock
        inbox = Mock(enabled=True)
        notes = [{'kind': 'note', 'id': 'one', 'text': 'see file',
                  'blocks': [{'type': 'text', 'text': 'file data'}]},
                 {'kind': 'note', 'id': 'two', 'text': '',
                  'blocks': [{'type': 'image', 'mime': 'image/png', 'data': 'YWJj'}]}]
        inbox.take.side_effect = lambda: [notes.pop(0)] if notes else []
        events, prompts = [], []
        real = cli_qoder._Acp.send

        def send(client, body):
            if body.get('method') == 'session/prompt':
                prompts.append(body['params']['prompt'])
            real(client, body)

        request = {'workspace': self.folder.name, 'model': 'auto', 'data_dir': self.folder.name,
                   'chat_id': 'notes', 'mode': 'read', 'cli_input': True,
                   'messages': [{'role': 'user', 'content': 'start'}]}
        with patch.object(cli_qoder._Acp, 'send', send):
            code = cli_qoder.run(request, lambda kind, **v: events.append((kind, v)), self.item(), inbox)
        self.assertEqual(code, 0, events)
        self.assertIn('see file', ''.join(b.get('text', '') for b in prompts[1]))
        self.assertEqual(prompts[1][-2:], [{'type': 'text', 'text': 'file data'},
                                           {'type': 'image', 'mimeType': 'image/png', 'data': 'YWJj'}])
        self.assertEqual([v['ids'] for kind, v in events if kind == 'input_ack'], [['one', 'two']])

    def test_plain_supplements_stay_separated_and_unsupported_formats_are_rejected(self):
        blocks = cli_qoder._followup_blocks([{'text': 'first'}, {'text': 'second', 'blocks': []}])
        self.assertEqual(blocks, [{'type': 'text', 'text': '[执行中收到的用户补充]\nfirst\n\nsecond'}])
        with self.assertRaises(cli_qoder.QoderError):
            cli_qoder._followup_blocks([{'blocks': [{'type': 'audio'}]}])

    def test_connection_probe_preserves_missing_executable_diagnostic(self):
        import model_probe
        with patch('providers.configure'), patch('providers.get_provider', return_value=self.item()), \
                patch.object(cli_qoder, 'find_qoder', return_value=None):
            result = model_probe.probe({'provider': 'qoder_cli', 'model': 'auto', 'data_dir': self.folder.name})
        self.assertFalse(result['ok'])
        self.assertEqual(result['error_type'], 'QoderProbe')
        self.assertIn('未找到 Qoder CLI', result['error'])

    def test_plan_command_does_not_save_unsupported_mode(self):
        from types import SimpleNamespace
        from contextlib import nullcontext
        import cli_registry
        app = SimpleNamespace(data_dir=self.folder.name, lock=nullcontext())
        with patch('providers.get_provider', return_value=self.item()), patch.object(cli_qoder, 'save_options') as save:
            result = cli_registry.execute_host(app, {'provider': 'qoder_cli', 'command': '/plan'})
        save.assert_not_called()
        self.assertIn('没有可映射', result['text'])

    def test_mode_is_read_only_outside_full(self):
        self.assertEqual(cli_qoder.mode_for('read', {}), 'dontAsk')
        self.assertEqual(cli_qoder.mode_for('chat', {}), 'dontAsk')
        self.assertEqual(cli_qoder.mode_for('full', {'full_mode': 'default'}), 'default')
        self.assertEqual(cli_qoder.mode_for('full', {'full_mode': 'bogus'}), 'acceptEdits')

    def test_builtin_source_is_a_cli_shell(self):
        import providers
        providers.configure(self.folder.name)
        item = providers._builtin_cli('qoder_cli')
        self.assertEqual(item['protocol'], 'cli_qoder')
        self.assertTrue(item['builtin'])
        self.assertEqual(providers.source_kind(item), 'cli')

    def test_permission_allow_needs_full_mode_and_a_listed_option(self):
        client = cli_qoder._Acp.__new__(cli_qoder._Acp)
        client.mode, client.options, client.inbox = 'read', {'approval': 'ask'}, None
        options = [{'optionId': 'allow-1', 'name': 'Allow', 'kind': 'allow_once'},
                   {'optionId': 'deny-1', 'name': 'Deny', 'kind': 'reject_once'}]
        self.assertEqual(client._permission({'options': options}),
                         {'outcome': {'outcome': 'selected', 'optionId': 'deny-1'}})
        client.mode = 'full'
        client.options = {'approval': 'allow'}
        self.assertEqual(client._permission({'options': options}),
                         {'outcome': {'outcome': 'selected', 'optionId': 'allow-1'}})
        client.options = {'approval': 'deny'}
        self.assertEqual(client._permission({'options': options}),
                         {'outcome': {'outcome': 'selected', 'optionId': 'deny-1'}})


if __name__ == '__main__':
    unittest.main()
