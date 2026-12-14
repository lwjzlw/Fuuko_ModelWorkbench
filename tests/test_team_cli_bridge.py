"""Real mw CLI subprocess -> loopback team bridge -> host journal -> durable state."""
from __future__ import annotations

import copy
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import unittest
from urllib.parse import urlsplit

from tests import test_team_runtime_integration as integration
from tests import test_team_host_safety as safety
import mw_toolbox
import team_client


class TeamCliBridgeTests(unittest.TestCase):
    setUp = integration.TeamRuntimeIntegrationTests.setUp
    tearDown = integration.TeamRuntimeIntegrationTests.tearDown
    wait = integration.TeamRuntimeIntegrationTests.wait

    def owner(self):
        user = self.app.store.add_message(self.chat['id'], 'user', 'CLI bridge original project goal',
            'team_a', 'fixture-model')
        run, request, context = safety.TeamHostSafetyTests.team_owner(self)
        request.update(workspace=str(self.workspace), workspace_mode='shared', source_message_id=user['id'])
        team = self.app.teams.get(context['team_id'])
        self.app.teams.ensure(self.chat['id'], self.project['id'], settings={**team['settings'],
            'source_message_id': user['id'], 'coordinator_source_fingerprint': request['source_fingerprint']})
        events, receipts, lock = [], {}, threading.Lock()

        def emit(kind, **fields):
            event = {'type': kind, **fields}
            with lock:
                events.append(event)
                if kind == 'tool':
                    receipt = receipts.setdefault(fields['call_id'], {})
                    receipt.update({k: fields[k] for k in ('name', 'arguments', 'call_id', 'status', 'result') if k in fields})
                    if fields.get('status') in ('complete', 'error'):
                        self.app.store.save_tools(run['message_id'], list(receipts.values()))
            if kind == 'team_request':
                self.app.handle_team_event(run, request, event)

        return run, request, context, emit, events

    def invoke(self, arguments, *, context_value=None, standalone=False, success=True):
        env = dict(os.environ, MW_DATA_DIR=str(self.data), PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        if standalone:
            env.pop(mw_toolbox.ENV, None)
        elif context_value is not None:
            env[mw_toolbox.ENV] = context_value
        # mw.py is the same command entry used by the bundled mw/mw.cmd launcher.
        process = subprocess.run([sys.executable, '-B', '-X', 'utf8', str(integration.APP / 'mw.py'),
            'tool', 'call', 'project_team', '--input', '-', '--json', '--no-start'],
            cwd=self.workspace, env=env, input=json.dumps(arguments, ensure_ascii=False).encode('utf-8'),
            capture_output=True, timeout=20, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        stdout = process.stdout.decode('utf-8')
        stderr = process.stderr.decode('utf-8', 'replace')
        if success:
            self.assertEqual(process.returncode, 0, stdout + stderr)
        else:
            self.assertNotEqual(process.returncode, 0, stdout + stderr)
        return json.loads(stdout)

    def test_real_cli_roundtrip_keeps_host_identity_and_source_binding(self):
        run, request, context, emit, events = self.owner()
        before_env, before_path = os.environ.get(mw_toolbox.ENV), os.environ.get('PATH')
        with team_client.session(request, emit) as instructions:
            self.assertIn('mw tool call project_team', instructions)
            self.assertIn(run['message_id'], instructions)
            with mw_toolbox.task_environment(request):
                scope = json.loads(os.environ[mw_toolbox.ENV])
                self.assertEqual(scope['team_context'], context)
                self.assertEqual(scope['workspace'], str(self.workspace))
                self.assertIn(str(integration.APP), os.environ['PATH'])
                overview = self.invoke({'action': 'overview', 'args': {'section': 'routes'}})
                self.assertEqual((overview['pack'], overview['tool']), ('project_team', 'project_team'))
                view = overview['result']
                self.assertEqual(view['id'], context['team_id'])
                self.assertEqual(view['self']['run_id'], run['id'])
                self.assertEqual(view['self']['chat_id'], self.chat['id'])
                self.assertEqual(view['self']['evidence_message_id'], run['message_id'])
                self.assertEqual(view['original_request']['message_id'], request['source_message_id'])
                self.assertEqual({route['provider'] for route in view['routes']}, {'team_a', 'team_b'})
                self.invoke({'action': 'message', 'args': {'text': 'CLI 成员桥接已读取实际项目状态。'}})
                # The CLI process constructs its own local-cli/toolbox NativeTools instance.
                # Its env cannot replace the session's already bound host identity.
                forged = copy.deepcopy(scope)
                forged['team_context'].update(run_id='forged-run', role='member', task_id='forged-task')
                still_bound = self.invoke({'action': 'overview'}, context_value=json.dumps(forged))['result']
                self.assertEqual(still_bound['self']['run_id'], run['id'])
                self.assertEqual(still_bound['self']['role'], 'coordinator')
                self.assertEqual(still_bound['self']['task_id'], '')
        self.assertNotIn('team_bridge', request)
        self.assertEqual(os.environ.get(mw_toolbox.ENV), before_env)
        self.assertEqual(os.environ.get('PATH'), before_path)
        messages = self.app.teams.get(context['team_id'])['messages']
        self.assertEqual([m['text'] for m in messages], ['CLI 成员桥接已读取实际项目状态。'])
        self.assertEqual(messages[0]['from_task_id'], '')
        emitted = [event for event in events if event['type'] == 'team_request']
        self.assertEqual(len(emitted), 3)
        for event in emitted:
            expected = team_client.fingerprint(request, event['call_id'], event['arguments'])
            self.assertEqual(event['request_sha256'], expected)
            altered = {**request, 'provider': 'team_b'}
            self.assertNotEqual(expected, team_client.fingerprint(altered, event['call_id'], event['arguments']))
            receipt = json.loads(team_client.reply_path(request, event['call_id']).read_text(encoding='utf-8'))
            self.assertEqual(receipt['request_sha256'], expected)
            self.assertNotIn('error', receipt)
        self.assertEqual(len([e for e in events if e['type'] == 'tool' and e.get('status') == 'complete']), 3)

    def test_wrong_token_and_browser_origin_are_rejected_without_dispatch(self):
        _, request, context, emit, events = self.owner()
        with team_client.session(request, emit):
            bridge = request['team_bridge']
            parsed = urlsplit(bridge['url'])
            for token, origin in [('incorrect-token', None), (bridge['token'], 'http://untrusted.invalid')]:
                with self.subTest(has_origin=origin is not None):
                    connection = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
                    headers = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}
                    if origin:
                        headers['Origin'] = origin
                    try:
                        connection.request('POST', parsed.path,
                            json.dumps({'action': 'message', 'args': {'text': 'must never be accepted'}}), headers)
                        response = connection.getresponse()
                        response.read()
                        self.assertEqual(response.status, 403)
                    finally:
                        connection.close()
        self.assertEqual(events, [])
        self.assertEqual(self.app.teams.get(context['team_id'])['messages'], [])
        self.assertEqual(self.app.teams.get(context['team_id'])['tasks'], [])

    def test_no_session_and_read_only_harness_cannot_use_team_tool(self):
        _, request, _, emit, events = self.owner()
        result = self.invoke({'action': 'overview'}, standalone=True, success=False)
        self.assertEqual(result['code'], 'toolbox_unknown')
        with team_client.session(request, emit):
            with mw_toolbox.task_environment(request, {'sandbox': 'read-only'}):
                result = self.invoke({'action': 'overview'}, success=False)
                self.assertEqual(result['code'], 'toolbox_unknown')
        self.assertEqual(events, [])

    def test_closed_session_cannot_be_reused_by_a_later_cli_process(self):
        _, request, context, emit, events = self.owner()
        with team_client.session(request, emit):
            with mw_toolbox.task_environment(request):
                captured = os.environ[mw_toolbox.ENV]
                self.invoke({'action': 'message', 'args': {'text': 'only the live session can send'}})
        result = self.invoke({'action': 'message', 'args': {'text': 'closed session retry'}},
                             context_value=captured, success=False)
        self.assertEqual(result['code'], 'team_bridge')
        self.assertEqual([m['text'] for m in self.app.teams.get(context['team_id'])['messages']],
                         ['only the live session can send'])
        self.assertEqual(len([e for e in events if e['type'] == 'team_request']), 1)


if __name__ == '__main__':
    unittest.main()
