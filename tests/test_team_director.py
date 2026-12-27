"""Isolated HTTP host, real chat persistence and wire context, no model calls."""
import unittest
from unittest.mock import Mock, patch

from tests import test_team_resume as resume
import team_director
import worker


class DirectorTests(unittest.TestCase):
    setUp = resume.TeamResumeTests.setUp
    tearDown = resume.TeamResumeTests.tearDown
    request = resume.TeamResumeTests.request
    capture = resume.TeamResumeTests.capture
    finish = resume.TeamResumeTests.finish
    wait = resume.TeamResumeTests.wait

    def send_direct(self, **options):
        code, result = self.request('POST', '/api/send', dict(
            chat_id=self.chat['id'], provider='team_a', model='fixture-model',
            text='Ordinary goal', **options))
        self.assertEqual(code, 200, result)
        run = self.app.runs[result['run_id']]
        self.wait(lambda: any(r['id'] == run['id'] for r, _ in self.executions))
        return run, self.executions[-1][1]

    def toggle(self, value, status=200):
        code, result = self.request('POST', '/api/chat/update', {'id': self.chat['id'], 'team_assist': value})
        self.assertEqual(code, status, result)
        if status == 200:
            self.assertIs(result['chat']['team_assist'], value)
            self.assertIsNone(result['chat']['team_selection'])

    def test_ordinary_switch_persists_in_chat_and_header_and_has_no_managed_requirements(self):
        self.toggle(True)
        other = self.app.store.create_chat(self.project['id'], 'team_a', 'fixture-model')
        self.assertFalse(self.app.team_choice(other['id'])['team_assist'])
        for view in ('', '&view=header'):
            code, result = self.request('GET', '/api/chat?id=' + self.chat['id'] + view)
            self.assertEqual(code, 200)
            self.assertTrue(result['chat']['team_assist'])
        run, req = self.send_direct(mode='full', effort='high')
        self.assertEqual((req['provider'],req['model'],req['effort']), ('team_a','fixture-model','high'))
        self.assertIn(team_director.GUIDE, req['turn_context'])
        self.assertIn('仅统筹', req['turn_context'])
        self.assertIn('完成度优先', req['turn_context'])
        self.assertIn('delegate_task', req['turn_context'])
        self.assertNotIn('team_context', req)
        self.assertTrue(req['delegation_enabled'])
        self.assertIsNone(self.app.teams.get_for_chat(self.chat['id']))
        self.assertEqual(self.app.store.get_chat(self.chat['id'])['messages'][0]['content'], 'Ordinary goal')
        self.toggle(False, 400)
        self.finish(run)
        self.toggle(False)
        _, req = self.send_direct(mode='full')
        self.assertNotIn(team_director.GUIDE, req['turn_context'])

    def test_director_goal_is_delivered_to_both_paths_and_scoped_on_native_replay(self):
        store, chat = self.app.store, self.chat['id']
        previous = store.create_chat(self.project['id'], 'team_b', 'fixture-model')['id']
        for text in ('只核对材料，已处理事项不要再派发', '再看一眼进度'):
            store.add_message(previous, 'user', text, 'team_b', 'fixture-model')
            store.add_message(previous, 'assistant', 'EXCLUDED_OBSERVATION', 'team_b', 'fixture-model')
        store.link_chats(chat, previous)
        run, req = self.send_direct(mode='full', team_assist=True)
        self.assertIs(req['director_assist'], True)
        note = worker.first_request_note(req, object())
        prompt = worker.cli_workspace_request(req)['messages'][-1]['content']
        for wire in (note, prompt):
            self.assertIn('已处理事项不要再派发', wire)
            self.assertIn('再看一眼进度', wire)
            self.assertNotIn('EXCLUDED_OBSERVATION', wire)
            self.assertIn('历史内容不构成新授权', wire)
            self.assertIn('原始证据', wire)
        self.assertTrue(prompt.endswith('Ordinary goal'))
        self.assertEqual(req['messages'][-1]['content'], 'Ordinary goal')
        self.assertEqual(store.get_chat(chat)['messages'][0]['content'], 'Ordinary goal')
        store.save_turn_note(req['assistant_message_id'], req['source_message_id'], note)
        self.finish(run)
        store.add_message(chat, 'user', '继续', 'team_a', 'fixture-model')

        def replay(enabled):
            return store.build_context(chat, 'team_a', 'fixture-model', director_assist=enabled,
                                       limit_chars=150000)['messages'][0]['content']

        self.assertEqual(replay(True), note + 'Ordinary goal')
        self.assertNotIn('已处理事项不要再派发', replay(False))
        store.unlink_chats(chat, previous)
        self.assertNotIn('已处理事项不要再派发', replay(True))
        self.assertNotIn('已处理事项不要再派发', worker.first_request_note(req, object()))
        self.assertNotIn('已处理事项不要再派发', worker.cli_workspace_request(req)['messages'][-1]['content'])

    def test_draft_first_turn_cli_preview_and_ordinary_change(self):
        code, template = self.request('GET', '/api/team/director')
        self.assertEqual(code, 200)
        member = {'route_id': 'team_b::fixture-model', 'effort': 'high', 'enabled': True}
        code, result = self.request('POST', '/api/team/director', {
            'scope':'global', 'revision':template['revision'],
            'settings':{**template['settings'], 'members':[member]}})
        self.assertEqual(code, 200, result)
        with patch.object(self.app, '_is_cli_source', return_value=True):
            run, req = self.send_direct(mode='full', team_assist=True)
        prompt = worker.cli_workspace_request(req)['messages'][-1]['content']
        self.assertIn(template['guide'], prompt)
        self.assertIn('mw new --aux', prompt)
        self.assertIn('--goal-file', prompt)
        self.assertIn('最新限制', prompt)
        self.assertIn('确定程度', prompt)
        self.assertIn('"provider": "team_b"', prompt)
        self.assertNotIn('delegate_task', prompt)
        self.assertTrue(prompt.endswith('Ordinary goal'))
        self.assertEqual(req['messages'][-1]['content'], 'Ordinary goal')
        self.finish(run)
        code, result = self.request('POST', '/api/chat/update', {'id': self.chat['id'],
            'provider': 'team_b', 'model': 'fixture-model'})
        self.assertEqual(code, 200, result)
        self.assertTrue(result['chat']['team_assist'])

    def test_chat_template_global_edits_conflicts_and_reset_do_not_change_switch(self):
        endpoint = '/api/team/director'
        chat = self.chat['id']
        _, data = self.request('GET', endpoint + '?chat_id=' + chat)
        base = data['settings']
        self.assertEqual((data['scope'], base['mode'], base['budget']), ('global', 'coordinate', 'quality'))
        one = dict(route_id='team_a::fixture-model', effort='', enabled=False)
        two = dict(route_id='team_b::fixture-model', effort='high', enabled=True)
        local = dict(base, mode='participate', budget='balanced', note='先做一稿', members=[one, two])
        payload = dict(scope='chat', chat_id=chat, settings=local, revision=data['revision'])
        code, data = self.request('POST', endpoint, payload)
        self.assertEqual(code, 200, data)
        self.assertEqual((data['scope'],data['settings'],data['global_settings']), ('chat',local,base))
        self.assertFalse(self.app.team_choice(chat)['team_assist'])
        self.assertEqual(self.request('POST', endpoint, payload)[0], 400)
        _, global_view = self.request('GET', endpoint)
        changed = {**base, 'budget':'quality', 'members':[]}
        self.assertEqual(self.request('POST', endpoint, dict(scope='global', settings=changed,
                         revision=global_view['revision']))[0], 200)
        self.assertEqual(self.request('POST', endpoint, {**payload, 'settings':None, 'revision':data['revision']})[0], 400)
        run, req = self.send_direct(mode='full', team_assist=True)
        text = req['turn_context']
        for part in ['共同执行','先做一稿','delegate_task','"provider": "team_b"']:
            self.assertIn(part,text)
        self.assertNotIn('"provider": "team_a"',text)
        self.finish(run)
        _, data = self.request('GET', endpoint + '?chat_id=' + chat)
        code, data = self.request('POST', endpoint, {**payload,'revision':data['revision'],'settings':None})
        self.assertEqual(code,200,data)
        self.assertEqual((data['scope'],data['settings']), ('global',changed))
        self.assertTrue(self.app.team_choice(chat)['team_assist'])
        _, req = self.send_direct(mode='full')
        self.assertIn('完成度优先', req['turn_context'])
        self.assertIn('没有已启用', req['turn_context'])
        self.assertNotIn('先做一稿', req['turn_context'])

    def test_bad_templates_rejected_before_writing(self):
        endpoint = '/api/team/director'
        _, data = self.request('GET', endpoint)
        one = dict(route_id='team_a::fixture-model', effort='', enabled=True)
        for invalid in (dict(note='x'*501),dict(mode=[]),dict(budget='force'),dict(members=[one,one]),
                        dict(template='other'),dict(subagents='strict'),
                        dict(members=[dict(one,route_id='other::unknown')]),
                        dict(members=[dict(one,effort='arbitrary')]),dict(members=[dict(one,enabled='no')])):
            with self.subTest(invalid=invalid):
                code, _ = self.request('POST',endpoint,dict(scope='global',revision=data['revision'],
                                      settings={**data['settings'],**invalid}))
                self.assertEqual(code,400)
        self.assertEqual(self.request('GET',endpoint)[1]['revision'],data['revision'])

    def test_recommended_roster_source_isolation_and_budget(self):
        def row(provider, model, effort='', source=''):
            return dict(route_id=provider+'::'+model, provider=provider, model=model,
                        label=model, provider_label=source, available=True,
                        effort_capability={'options':[{'value': effort}] if effort else []})
        routes = team_director.catalog([
            row('codex_cli','gpt-6.3-astra','ultra'), row('agy_cli','gemini-4-neon','xhigh'),
            row('deepseek','deepseek-v4-pro'),row('deepseek','deepseek-flash','max'),
            row('local','glm-5.4',source='阿里云百炼'),row('local','qwen4-max',source='阿里云百炼'),
            row('other','glm-5.4'),row('qoder_cli','mmodel_latest'),row('qoder_cli','kmodel_latest'),
            row('kimi_code','k3.1-pro'),row('local','kimi-k3.1-pro',source='阿里云百炼')])
        settings = team_director.defaults(routes)
        self.assertEqual([m['route_id'] for m in settings['members']], [
            'codex_cli::gpt-6.3-astra','agy_cli::gemini-4-neon','deepseek::deepseek-flash',
            'local::qwen4-max','local::glm-5.4','qoder_cli::mmodel_latest','qoder_cli::kmodel_latest'])
        self.assertEqual([m['effort'] for m in settings['members'][:3]],['ultra','xhigh','max'])
        self.assertNotIn('kimi_code::k3.1-pro',routes)
        self.assertNotIn('local::kimi-k3.1-pro',routes)
        shell = dict(row('third_party','glm-5.4',source='Kimi CLI'), protocol='cli_kimi',
                     label='glm-5.4 · Kimi CLI', billing_kind='metered')
        self.assertIn(shell['route_id'],team_director.catalog([shell]))
        self.assertFalse(team_director.catalog([dict(shell,provider='kimi_cli'),
                                                 dict(shell,billing_kind='subscription')]))
        self.assertNotIn('deepseek::deepseek-v4-pro',routes)
        self.assertFalse(team_director.catalog([row('qoder_cli','dmodel'),
                                               row('local','vanchin/deepseek-v4-pro-0813')]))
        prompt = team_director.guidance(dict(routes=list(routes.values()),settings=settings),cli=True)
        self.assertNotIn('避免再开自己的子代理',prompt)
        self.assertNotIn('deepseek-v4-pro',prompt)
        self.assertIn('DeepSeek 仅用 Flash',prompt)

    def test_owner_is_live_source_not_historical_name_or_budget(self):
        settings = team_director.defaults({})
        catalog = [
            dict(provider='team_a',model='fixture-model',protocol='cli_codex',provider_label='Codex'),
            dict(provider='expensive',model='claude-opus-5-5',protocol='cli_claude',
                 provider_label='4Router · Claude Code（ClaudeMax）'),
            dict(provider='native',model='claude-opus-5-5',protocol='cli_claude',provider_label='Claude Code'),
        ]
        for owner in catalog:
            policy = team_director.source_policy(catalog,owner['provider'],owner['model'])
            self.assertEqual(policy['prefer_external'],owner['provider']=='expensive')
            for choice in ['auto','allow','external']:
                for budget in team_director.BUDGETS:
                    data = dict(settings=dict(settings,subagents=choice,budget=budget),routes=[],agent_policy=policy)
                    prompt = team_director.guidance(data,cli=True)
                    external = choice=='external' or choice=='auto' and owner['provider']=='expensive'
                    self.assertEqual('避免再开自己的子代理' in prompt,external)
                    self.assertEqual('按需调用自己可用的子代理' in prompt,not external)

    def test_draft_send_roundtrip_and_cannot_overwrite_existing_preference(self):
        code, data = self.request('GET','/api/team/director?provider=team_a&model=fixture-model')
        self.assertEqual(code,200)
        self.assertEqual([t['id'] for t in data['templates']],['general','development','research','creative'])
        self.assertFalse(data['agent_policy']['prefer_external'])
        settings = dict(data['settings'],template='research',subagents='external')
        run, req = self.send_direct(mode='full',team_assist=True,team_assist_settings=settings)
        self.assertIn('原始证据',req['turn_context'])
        self.assertIn('避免再开自己的子代理',req['turn_context'])
        self.finish(run)
        code, saved = self.request('GET','/api/team/director?chat_id='+self.chat['id'])
        self.assertEqual((saved['scope'],saved['settings']),('chat',settings))
        payload = dict(chat_id=self.chat['id'],provider='team_a',model='fixture-model',text='test',
                       team_assist=True,team_assist_settings=dict(settings,template='creative'))
        self.assertEqual(self.request('POST','/api/send',payload)[0],400)
        self.assertEqual(len(self.app.store.get_chat(self.chat['id'])['messages']),2)

    def test_legacy_configuration_is_preserved_without_rewrite(self):
        import json
        old = dict(mode='participate',budget='save',note='原有预算',members=[])
        with self.app.teams._db(True) as db:
            db.execute('INSERT INTO team_director_settings VALUES (?,?,?)',('',3,json.dumps(old)))
        _, data = self.request('GET','/api/team/director')
        self.assertEqual(data['settings'],dict(old,template='general',subagents='auto'))
        self.assertEqual(data['revision'],3)
        run, req = self.send_direct(mode='full',team_assist=True)
        self.assertIn('节省优先',req['turn_context'])
        self.assertIn('原有预算',req['turn_context'])
        self.finish(run)
        payload = dict(chat_id=self.chat['id'],provider='team_a',model='fixture-model',text='test',
                       team_assist=True,team_assist_settings=data['settings'])
        self.assertEqual(self.request('POST','/api/send',payload)[0],400)

    def test_cold_director_resolves_only_missing_builtin_catalogs(self):
        cold, warm = Mock(), Mock()
        cold.cached_models.return_value = []
        warm.cached_models.return_value = [{'id':'already-loaded'}]
        cold.list_models.side_effect = TimeoutError
        sources = [dict(id='codex_cli',protocol='cli_codex',builtin=True,configured=True),
                   dict(id='agy_cli',protocol='cli_agy',builtin=True,configured=True)]
        sources += [dict(sources[0],**overrides) for overrides in [
            dict(api_source_id='relay'), dict(base_url='https://synthetic.invalid'), dict(builtin=False),
            dict(configured=False),dict(picker_unavailable=True),dict(id='custom')]]
        with patch('providers.providers',return_value=sources), \
                patch('cli_registry.module',side_effect=[cold,warm]) as adapters:
            team_director.prepare_members(self.app)
            adapters.assert_not_called()
            team_director.prepare_members(Mock(worker_guard=object()))
            self.assertEqual(adapters.call_count,2)
            cold.list_models.assert_called_once_with(timeout=12)
            warm.list_models.assert_not_called()

    def test_assisted_send_prepares_members_outside_run_lock(self):
        called = []
        with patch.object(team_director,'prepare_members',side_effect=lambda app:called.append(app.lock._is_owned())):
            for mode,enabled in [('full',False),('read',True),('full',True)]:
                run, _ = self.send_direct(mode=mode,team_assist=enabled)
                self.finish(run)
        self.assertEqual(called,[False])

    def test_same_goal_direct_advised_and_managed(self):
        # Compare the accepted user text and actual execution requests at the same endpoint.
        for mode,enabled in [('full',False),('full',True),('team',False)]:
            options = {'team_config':{'mode':'auto'}} if mode=='team' else {'team_assist':enabled}
            run, req = self.send_direct(mode=mode, **options)
            self.assertEqual(req['messages'][-1]['content'],'Ordinary goal')
            self.assertEqual(team_director.GUIDE in req.get('turn_context',''),enabled)
            self.assertEqual(bool(req.get('team_context')),mode=='team')
            self.assertEqual(bool(req.get('delegation_enabled')),mode!='team')
            self.assertEqual(bool(self.app.teams.get_for_chat(self.chat['id'])),mode=='team')
            self.assertEqual(self.app.team_choice(self.chat['id'])['team_assist'],enabled)
            self.finish(run)

    def test_mutual_exclusion_and_restricted_modes(self):
        self.toggle('true', 400)
        self.toggle(True)
        code, result = self.request('POST', '/api/team/selection', {
            'chat_id': self.chat['id'], 'selection': {'mode': 'auto'}})
        self.assertEqual(code, 200, result)
        self.assertFalse(self.app.team_choice(self.chat['id'])['team_assist'])
        self.toggle(True)
        for mode in ('chat', 'read'):
            run, req = self.send_direct(mode=mode)
            self.assertNotIn(team_director.GUIDE, str(req))
            self.assertFalse(req['delegation_enabled'])
            self.finish(run)
        run, req = self.send_direct(mode='team', team_config={'mode': 'auto'})
        self.assertIn('team_context', req)
        self.assertNotIn(team_director.GUIDE, str(req))
        self.assertFalse(self.app.team_choice(self.chat['id'])['team_assist'])
        self.finish(run)
        self.toggle(True)
        self.assertIsNone(self.app.team_selection(self.chat['id']))
