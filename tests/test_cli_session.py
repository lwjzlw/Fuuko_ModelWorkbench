"""Actual loopback/subprocess metadata bridge, synthetic storage and no model."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

import cli_session
from store import Store


class CliSessionTests(unittest.TestCase):
    def setUp(self):
        # Hermetic when the suite itself runs inside an MW CLI task (live bridge variables).
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for name in (cli_session.ENV_URL, cli_session.ENV_TOKEN, 'MW_TOOL_CONTEXT'):
            os.environ.pop(name, None)
        self.tmp = tempfile.TemporaryDirectory(prefix='mw-cli-session-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'data')
        project = self.store.add_project('Synthetic', self.root)
        chat = self.store.create_chat(project['id'], 'fixture', 'model')
        self.store.add_message(chat['id'], 'user', 'Implement a concise task title', accept_lifecycle=True)
        message = self.store.add_message(chat['id'], 'assistant', '', 'fixture', 'model', 'pending')
        self.request = dict(mode='full', workspace=str(self.root), data_dir=str(self.root / 'data'),
                            project_id=project['id'], chat_id=chat['id'], assistant_message_id=message['id'],
                            provider='fixture', model='model', run_id='fixture-run')
        self.events = []

    def emit(self, event, **data):
        self.events.append(dict(type=event, **data))

    def cli(self, command, arguments=None):
        args = [sys.executable, '-X', 'utf8', str(Path(cli_session.__file__)), command]
        if arguments is not None:
            target = self.root / 'arguments.json'
            target.write_text(json.dumps(arguments, ensure_ascii=False), encoding='utf-8')
            args += ['--input', str(target)]
        done = subprocess.run(args, capture_output=True, encoding='utf-8', timeout=15,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        return done.returncode, json.loads(done.stdout)

    def test_subprocess_title_formal_item_and_closeout_roundtrip(self):
        with cli_session.session(self.request, self.emit) as instructions:
            self.assertIn('title_revision', instructions)
            self.assertNotIn(os.environ[cli_session.ENV_TOKEN], instructions)
            code, value = self.cli('organize')
            self.assertEqual(code, 0, value)
            first = value['result']
            code, value = self.cli('organize', {'title':'Concise goal', 'title_revision':first['title_revision'],
                'formal_action':'update', 'item_id':first['formal_item']['id'],
                'revision':first['formal_item']['revision'], 'fields':{'state':'active','title':'Bound work item'}})
            self.assertEqual(code, 0, value)
            self.assertEqual(value['result']['title'], 'Concise goal')
            code, value = self.cli('closeout', {'action':'record','category':'code','summary':'Synthetic implementation',
                                               'checks':[{'status':'passed','summary':'Declared only'}]})
            self.assertEqual(code, 0, value)
            self.assertTrue(value['result']['recorded'])
            code, value = self.cli('closeout', {'action':'list'})
            self.assertEqual(value['result']['recent'][0]['checks'][0]['verification'], 'declared_unverified')
        names = {e['name'] for e in self.events if e['status'] == 'complete'}
        self.assertEqual(names, {'session_organize', 'session_closeout'})
        self.assertNotIn(cli_session.ENV_TOKEN, os.environ)

    def test_cas_manual_title_can_be_refined_and_finished_run_rejected(self):
        with cli_session.session(self.request, self.emit):
            _, first = self.cli('organize')
            revision = first['result']['title_revision']
            self.assertEqual(self.cli('organize', {'title':'One', 'title_revision':revision})[0], 0)
            self.assertEqual(self.cli('organize', {'title':'Stale', 'title_revision':revision})[0], 1)
            self.store.update_chat(self.request['chat_id'], title='User title')
            revision = self.store.get_chat(self.request['chat_id'])['title_revision']
            self.assertEqual(self.cli('organize', {'title':'Stale', 'title_revision':revision - 1})[0], 1)
            self.assertEqual(self.cli('organize', {'title':'Refined title', 'title_revision':revision})[0], 0)
            self.assertEqual(self.store.get_chat(self.request['chat_id'])['title'], 'Refined title')
            with self.store._connection() as db:
                db.execute("UPDATE messages SET status='complete' WHERE id=?", (self.request['assistant_message_id'],))
            self.assertEqual(self.cli('organize')[0], 1)

    def test_formal_aliases_preserve_cas_and_do_not_block_title_refinement(self):
        with cli_session.session(self.request, self.emit):
            for alias in ('formal_revision', 'formal_item_revision'):
                _, value = self.cli('organize')
                first = value['result']
                code, value = self.cli('organize', {
                    'title': 'Refined with ' + alias, 'title_revision': first['title_revision'],
                    'formal_action': 'update', 'formal_item_id': first['formal_item']['id'],
                    alias: first['formal_item']['revision'], 'fields': {'state': 'active'}})
                self.assertEqual(code, 0, value)
                self.assertEqual(value['result']['argument_aliases'],
                                 {'formal_item_id': 'item_id', alias: 'revision'})
                self.assertEqual(value['result']['changed'], ['title', 'formal_item'])
            _, value = self.cli('organize')
            first = value['result']
            for extra in ({'revision': first['formal_item']['revision'] + 1},
                          {'formal_item_revision': first['formal_item']['revision'] + 1}):
                code, value = self.cli('organize', {
                    'title': 'Must not commit', 'title_revision': first['title_revision'],
                    'formal_action': 'update', 'formal_item_id': first['formal_item']['id'],
                    'formal_revision': first['formal_item']['revision'],
                    'fields': {'state': 'active'}, **extra})
                self.assertEqual(code, 1)
                self.assertIn('冲突', value['error'])
                self.assertEqual(self.store.get_chat(self.request['chat_id'])['title'], first['title'])
            code, value = self.cli('organize', {
                'title': 'Must not commit', 'title_revision': first['title_revision'],
                'formal_action': 'update', 'formal_item_id': first['formal_item']['id'],
                'formal_revision': first['formal_item']['revision'] - 1, 'fields': {'state': 'active'}})
            self.assertEqual(code, 1)
            self.assertEqual(self.store.get_chat(self.request['chat_id'])['title'], first['title'])

    def test_invalid_plan_rolls_back_title_formal_item_and_path_before_retry(self):
        # RB-026: a combined CLI request must not leave a partial revision behind.
        with cli_session.session(self.request, self.emit):
            _, snapshot = self.cli('organize')
            first = snapshot['result']
            item = first['formal_item']
            payload = {'title': 'Combined revision', 'title_revision': first['title_revision'],
                       'formal_action': 'update', 'item_id': item['id'], 'revision': item['revision'],
                       'fields': {'state': 'active'}, 'work_path': '研究/审阅',
                       'plan': [{'title': '核对', 'status': 'completed'}]}
            code, error = self.cli('organize', payload)
            self.assertEqual(code, 1, error)
            self.assertIn('pending', str(error))
            _, after = self.cli('organize')
            for field in ('title', 'title_revision', 'formal_item', 'work_node', 'work_paths'):
                self.assertEqual(after['result'][field], first[field], field)
            payload['plan'][0]['status'] = 'done'
            code, result = self.cli('organize', payload)
            self.assertEqual(code, 0, result)
            self.assertEqual(result['result']['title_revision'], first['title_revision'] + 1)
            self.assertEqual(result['result']['formal_item']['revision'], item['revision'] + 1)
            self.assertIn('研究/审阅', result['result']['work_paths'])

    def test_unknown_organize_fields_explain_canonical_names(self):
        with cli_session.session(self.request, self.emit):
            code, value = self.cli('organize', {'id': 'not-a-chat-override'})
            self.assertEqual(code, 1)
            self.assertIn('item_id=formal_item.id', value['error'])
            self.assertIn('revision=formal_item.revision', value['error'])

    def test_http_boundary_cross_chat_and_general_tool_rejected(self):
        with cli_session.session(self.request, self.emit):
            url, token = os.environ[cli_session.ENV_URL], os.environ[cli_session.ENV_TOKEN]
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            for payload, extra, secret in [({'tool':'organize','arguments':{}}, {}, 'bad'),
                ({'tool':'organize','arguments':{}}, {'Origin':'https://untrusted.invalid'}, token),
                ({'tool':'run_command','arguments':{}}, {}, token),
                ({'tool':'organize','arguments':{'chat_id':'another'}}, {}, token)]:
                req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                    headers={'Content-Type':'application/json','Authorization':'Bearer '+secret, **extra})
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    opener.open(req, timeout=5)
                self.assertIn(caught.exception.code, (400, 403))
                caught.exception.close()

    def test_read_chat_delegated_missing_context_have_no_bridge(self):
        with cli_session.session(self.request, self.emit):
            original = os.environ[cli_session.ENV_TOKEN]
            for extra in ({'mode':'read'}, {'mode':'chat'}, {'delegation_depth':1}, {'assistant_message_id':''}):
                with cli_session.session({**self.request, **extra}, self.emit) as text:
                    self.assertEqual(text, '')
                    self.assertNotIn(cli_session.ENV_TOKEN, os.environ)
                    self.assertNotIn(cli_session.ENV_URL, os.environ)
                    self.assertEqual(self.cli('organize')[0], 1)
                self.assertEqual(os.environ[cli_session.ENV_TOKEN], original)
            self.assertEqual(self.cli('organize')[0], 0)

    def test_completion_between_admission_and_write_cannot_mutate_title(self):
        initial = self.store.get_chat(self.request['chat_id'])
        def finish_on_admission(event, **data):
            self.emit(event, **data)
            if data.get('status') == 'running':
                with self.store._connection() as db:
                    db.execute("UPDATE messages SET status='complete' WHERE id=?", (self.request['assistant_message_id'],))
        with cli_session.session(self.request, finish_on_admission):
            code, result = self.cli('organize', {'title':'Too late', 'title_revision':initial['title_revision']})
            self.assertEqual(code, 1, result)
            self.assertEqual(self.store.get_chat(self.request['chat_id'])['title'], initial['title'])

    def test_worker_cli_branch_binds_bridge_and_cleans_up_on_error(self):
        import worker
        from types import SimpleNamespace
        def adapter(request, emit, source, **kwargs):
            self.assertIn('cli_session.py', kwargs['rules'])
            self.assertEqual(self.cli('organize')[0], 0)
            raise RuntimeError('synthetic adapter failure')
        with patch.object(worker, 'cli_source', return_value={'protocol':'cli_claude'}), \
             patch.object(worker, 'cli_linked', return_value=[]), \
             patch.object(worker, 'global_rules', return_value='Synthetic rules'), \
             patch.object(worker, 'emit', self.emit), \
             patch('cli_registry.module', return_value=SimpleNamespace(run=adapter, load_options=lambda _: {})):
            with self.assertRaisesRegex(RuntimeError, 'synthetic adapter'):
                worker.run(self.request)
        self.assertNotIn(cli_session.ENV_TOKEN, os.environ)


if __name__ == '__main__':
    unittest.main()
