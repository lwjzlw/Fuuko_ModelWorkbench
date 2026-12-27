"""Ordinary director advice reaches the intended parties without changing user text."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch
import uuid

from tests import test_team_director as base
import auxiliary_chats as aux
import mw
import team_director
import worker


class DirectorFeedbackTests(unittest.TestCase):
    tearDown = base.DirectorTests.tearDown
    request = base.DirectorTests.request
    capture = base.DirectorTests.capture
    finish = base.DirectorTests.finish
    wait = base.DirectorTests.wait
    send_direct = base.DirectorTests.send_direct

    def setUp(self):
        base.DirectorTests.setUp(self)
        (self.data / 'session.json').write_text(json.dumps(dict(
            port=self.httpd.server_port, token=self.app.token, pid=os.getpid())), encoding='utf8')
        self.client = mw.Client(self.data, autostart=False)
        self.client.reconnect_seconds = 0
        self.aux_project = self.app.store.auxiliary_project(self.project['id'], 'draft')
        self.child = self.new_chat(self.aux_project)

    def new_chat(self, project):
        return self.app.store.create_chat(project['id'], 'team_b', 'fixture-model')['id']

    def start(self, enabled=True):
        run, req = self.send_direct(mode='full', team_assist=enabled)
        self.assertEqual(team_director.GUIDE in req['turn_context'], enabled)
        env = {}
        aux.worker_environment(env, self.app.token, run)
        return run, env

    def assign(self, env, *, chat=None, mode='full', text='先写第一版'):
        with patch.dict(os.environ, env):
            result = self.client.post('/api/send', dict(chat_id=chat or self.child,
                provider='team_b', model='fixture-model', mode=mode, text=text))
        self.wait(lambda: any(r['id'] == result['run_id'] for r, _ in self.executions))
        return next((r, q) for r, q in self.executions if r['id'] == result['run_id'])

    def cli(self, env, *words):
        result = subprocess.run([sys.executable, '-B', str(Path(mw.__file__)), '--no-start',
            '--data-dir', str(self.data), *words], env={**os.environ, **env}, timeout=20,
            encoding='utf8', capture_output=True, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        return result

    def test_parent_evaluates_and_member_improves_in_both_prompt_paths(self):
        parent, env = self.start()
        self.assertTrue(parent['director_assist'])
        prompt = self.executions[0][1]['turn_context']
        for marker in ('第一版', '独立评价', '不等用户挑错', '原作者', '复验', '达标即可结束'):
            self.assertIn(marker, prompt)
        self.assertNotIn('合并反馈一次返工', prompt)
        for cli in (False, True):
            with self.subTest(cli=cli), patch.object(self.app, '_is_cli_source', return_value=cli):
                run, req = self.assign(env)
                native = worker.first_request_note(req, object())
                wire = worker.cli_workspace_request(req)['messages'][-1]['content']
                for note in (native, wire):
                    self.assertEqual(note.count(team_director.MEMBER_REVIEW), 1)
                    self.assertNotIn(team_director.GUIDE, note)
                    self.assertNotIn('Ordinary goal', note)
                self.assertEqual(req['messages'][-1]['content'], '先写第一版')
                self.assertNotIn('director_assist', req)
                self.assertEqual(self.app.store.get_chat(self.child)['messages'][-2]['content'], '先写第一版')
                self.finish(run)

    def test_wait_and_watch_review_only_the_returned_version(self):
        parent, env = self.start()
        first, _ = self.assign(env)
        self.finish(first)
        self.app.store.update_message(first['message_id'], content='版本一，待核配方')
        second, _ = self.assign(env, text='把实测改成计算值，核实说明')
        self.finish(second)
        self.app.store.update_message(second['message_id'], content='版本二，已核配方')
        done = self.cli(env, 'wait-any', first['id'], second['id'], '--json')
        self.assertEqual(done.stderr, '')
        rows = json.loads(done.stdout)['ready']
        self.assertEqual([r['message_id'] for r in rows], [first['message_id'], second['message_id']])
        self.assertTrue(all(r['review_hint'] == team_director.REVIEW_HINT for r in rows))
        result = self.cli(env, 'watch', first['id'], '--chat', self.child, '--json')
        final = json.loads(result.stdout.splitlines()[-1])
        self.assertEqual(final['review_hint'], team_director.REVIEW_HINT)
        self.assertEqual(final['message_id'], first['message_id'])
        self.assertEqual(final['content'], '版本一，待核配方')
        human = self.cli(env, 'wait-any', first['id'], second['id'])
        self.assertIn(first['id'], human.stdout)
        self.assertIn(first['id'], human.stderr)
        self.assertIn(second['id'], human.stderr)
        resumed = self.cli(env, 'watch', first['id'], '--after', '100', '--json')
        self.assertEqual(json.loads(resumed.stdout.splitlines()[-1])['content'], '版本一，待核配方')
        self.assertEqual(human.stderr.count(team_director.REVIEW_HINT), 1)
        self.assertNotIn(team_director.REVIEW_HINT, human.stdout)
        self.assertEqual(len(self.executions), 3)  # no implicit reviewer or extra turn
        self.assertNotIn('review_hint', self.client.get('/api/run', {'id': first['id']}))
        self.finish(parent)
        with patch.dict(os.environ, env):
            self.assertNotIn('review_hint', self.client.get('/api/run', {'id': first['id']}))

    def test_cli_first_draft_feedback_and_recheck_in_same_chat(self):
        _, env = self.start()
        def settle(run, request):
            self.capture(run, request)
            self.finish(run)
        with patch.object(self.app, 'execute', side_effect=settle):
            for text in ('请出初稿', '把实测改为计算值，重核源表和译文'):
                result = self.cli(env, 'send', '-c', self.child, '--mode', 'full',
                                  '--timeout', '10', '--json', text)
                final = json.loads(result.stdout.splitlines()[-1])
                run, request = self.executions[-1]
                self.assertIn(team_director.MEMBER_REVIEW, request['workspace_context'])
                self.assertEqual(final['review_hint'], team_director.REVIEW_HINT)
                self.assertEqual(final['message_id'], run['message_id'])
                self.assertEqual(final['chat_id'], self.child)
                self.assertEqual(final['content'], 'Synthetic settled run')
                self.assertEqual(request['messages'][-1]['content'], text)
        self.assertEqual(len(self.executions), 3)
        self.assertNotEqual(self.executions[1][0]['id'], self.executions[2][0]['id'])

    def test_unrelated_or_failed_work_does_not_trigger_return_advice(self):
        parent, env = self.start()
        normal = self.new_chat(self.project)
        bad = {aux.ENV: parent['id'] + '.' + '0'*64}
        for chat, marker, mode in ((normal, env, 'full'), (self.child, bad, 'full'),
                                  (self.child, env, 'chat'), (self.child, env, 'read')):
            run, req = self.assign(marker, chat=chat, mode=mode)
            self.assertNotIn('director_owner', run)
            self.assertNotIn(team_director.MEMBER_REVIEW, str(req))
            self.finish(run)
        def signal(child):
            with patch.dict(os.environ, env):
                return self.client.get('/api/runs/signals', {'ids':child['id']})['runs'][0]
        for status in ('error', 'cancelled'):
            run, req = self.assign(env)
            self.assertNotIn('review_hint', signal(run))
            run['waiting'] = 'question'
            self.assertEqual(signal(run)['status'], 'waiting')
            self.assertNotIn('review_hint', signal(run))
            run['waiting'] = None
            self.finish(run, status)
            self.assertNotIn('review_hint', signal(run))
        self.finish(parent)
        _, env = self.start(False)
        run, req = self.assign(env)
        self.assertNotIn('director_owner', run)
        self.assertNotIn(team_director.MEMBER_REVIEW, req['turn_context'])

    def test_native_delegation_receives_member_advice_only_under_a_director(self):
        for enabled in (False, True):
            parent, _ = self.start(enabled)
            request = self.executions[-1][1]
            record = dict(id=uuid.uuid4().hex, child_run_id=uuid.uuid4().hex,
                endpoint_fingerprint=request['source_fingerprint'],
                request=dict(mode='full', task='核验说明', max_steps=8, timeout_seconds=60, scope=[]))
            self.app._commit_child(parent, request, record, '仅检查现稿')
            self.wait(lambda: self.executions[-1][0]['id'] == record['child_run_id'])
            run, child = self.executions[-1]
            self.assertEqual(team_director.MEMBER_REVIEW in worker.first_request_note(child, object()), enabled)
            self.assertEqual(child['messages'][-1]['content'], '仅检查现稿')
            self.assertFalse(child['delegation_enabled'])
            self.finish(run)
            self.finish(parent)


if __name__ == '__main__':
    unittest.main()
