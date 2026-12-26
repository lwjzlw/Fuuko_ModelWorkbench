"""Reversible source policy with a synthetic registry, no CLI logins or requests."""
from contextlib import ExitStack
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import mw_paths  # noqa: F401
import cli_registry
import providers
import quota
from auto_memory import AutoMemory
from store import Store
from team_routes import TeamRoutes


class MutedSourcesTests(unittest.TestCase):
    def setUp(self):
        mocks = ExitStack()
        self.addCleanup(mocks.close)
        self.root = Path(mocks.enter_context(tempfile.TemporaryDirectory()))
        mocks.enter_context(patch.object(providers, '_DATA', self.root))
        mocks.enter_context(patch.object(cli_registry, 'available', return_value=True))
        mocks.enter_context(patch.object(cli_registry, 'capabilities', return_value={}))
        self.login = mocks.enter_context(patch('kimi_auth.is_available', return_value=True))
        self.builtin = mocks.enter_context(patch.object(providers, '_builtin_cli', return_value=None))
        self.keys = mocks.enter_context(patch.object(providers, '_get_key_from_snapshot',
                                                      side_effect=AssertionError('credential read')))
        api = dict(protocol='chat_completions', base_url='https://synthetic.invalid/v1',
                   model='glm-5.4', auth={'mode': 'none'})
        shell = dict(api, protocol='cli_kimi', label='Kimi CLI')
        self.rows = [
            dict(api, id='bridge'),
            dict(api, id='member', base_url=providers.KIMI_CLI_BASE_URL, auth={'mode': 'kimi_cli'}),
            dict(shell, id='bridge_link', api_source_id='bridge'),
            dict(shell, id='member_link', api_source_id='member'),
            dict(api, id='other', model='kimi-k3.1-pro'),
            dict(shell, id='shell_link', api_source_id='other'),
            dict(shell, id='standalone'),
        ]
        self.registry = self.root / 'providers.json'
        self.registry.write_text(json.dumps(dict(schema_version=1, providers=self.rows)), encoding='utf-8')
        self.policy = self.root / 'muted-sources.json'
        self.policy.write_text('["bridge", "member", "kimi_cli"]', encoding='utf-8-sig')

    def test_lists_routes_and_exact_requests_skip_muted_sources_before_login(self):
        visible = {'other', 'shell_link', 'standalone'}
        self.assertEqual({p['id'] for p in providers.providers()}, visible)
        self.assertEqual(providers.get_provider('other')['model'], 'kimi-k3.1-pro')
        self.assertEqual(providers.get_provider('shell_link')['api_source_snapshot']['id'], 'other')
        self.assertEqual(providers.get_provider('standalone')['protocol'], 'cli_kimi')
        catalog = cli_registry.catalog()
        self.assertIn('kimi', {entry['id'] for entry in catalog['types']})
        self.assertEqual([p['id'] for p in catalog['api_sources']], ['other'])
        routes = TeamRoutes(self.root)
        self.assertEqual({row['provider'] for row in routes.catalog()}, visible)
        for source in ('bridge', 'member', 'bridge_link', 'member_link', 'kimi_cli'):
            self.assertFalse(routes.catalog(only_route_id=source+'::glm-5.4'))
            for action in (providers.get_provider, providers.get_key, providers.models):
                with self.subTest(source=source, action=action.__name__), self.assertRaisesRegex(ValueError, '已静默'):
                    action(source)
        self.keys.assert_not_called()
        self.login.assert_not_called()
        self.assertNotIn('kimi_cli', [call.args[0] for call in self.builtin.call_args_list])

    def test_manual_and_periodic_quota_requests_skip_hidden_owners(self):
        def probe(item, *args):
            return quota._base_result(item, quota.adapter_for(item))
        with patch.multiple(quota, _DATA=self.root, _CACHE={}, _CACHE_AT=0, _REVISION=0, _INFLIGHT=set()), \
                patch.object(quota, '_local_codex_discovery', return_value={'logged_in':False}), \
                patch.object(quota.laozhang_usage, 'revision', return_value=None), \
                patch.object(quota, '_save_cache'), patch.object(quota, 'check', side_effect=probe) as check:
            quota.refresh(ids=['bridge', 'member', 'member_link', 'kimi_cli'])
            check.assert_not_called()
            quota.refresh()
            self.assertEqual({call.args[0]['id'] for call in check.call_args_list}, {'other', 'standalone'})
            self.login.assert_not_called()

    def test_editing_while_muted_preserves_entries_and_restores_without_restart(self):
        for row in self.rows:
            saved = providers.save_provider(dict(row, label='edited-' + row['id']))
            self.assertEqual(bool(saved.get('muted')), row['id'] in ('bridge', 'member', 'bridge_link', 'member_link'))
        self.login.assert_not_called()
        self.assertEqual(len(json.loads(self.registry.read_text(encoding='utf-8'))['providers']), len(self.rows))
        self.policy.unlink()
        self.assertEqual({row['label'] for row in providers.providers()}, {'edited-' + p['id'] for p in self.rows})
        self.assertEqual(providers.get_provider('member_link')['api_source_id'], 'member')
        self.login.assert_called()

    def test_auto_memory_preserves_old_pending_turns(self):
        store = Store(self.root)
        project = self.root / 'project'
        project.mkdir()
        project_id = store.add_project('Synthetic', project)['id']
        chat = store.create_chat(project_id, 'bridge', 'glm-5.4')['id']
        for role in ('user', 'assistant'):
            store.add_message(chat, role, 'synthetic text', 'bridge', 'glm-5.4')
        auto = AutoMemory(store, runner=lambda _: self.fail('unexpected invocation'))
        self.addCleanup(auto.stop)
        self.assertIsNone(auto._batch(force=True))
        self.policy.write_text('[]', encoding='utf-8')
        self.assertEqual(auto._batch(force=True)['chat_id'], chat)

    def test_mute_while_saving_cannot_turn_a_committed_edit_into_a_failure(self):
        write = providers._atomic

        def commit(path, raw):
            write(path, raw)
            self.policy.write_text('["bridge","member","kimi_cli","other"]', encoding='utf-8')

        with patch.object(providers, '_atomic', side_effect=commit):
            saved = providers.save_provider(dict(self.rows[5], label='renamed'))
        self.assertTrue(saved['muted'])
        self.assertNotIn('shell_link', {p['id'] for p in providers.providers()})
        self.policy.unlink()
        self.assertEqual(providers.get_provider('shell_link')['label'], 'renamed')

    def test_pinned_media_use_their_own_data_directory(self):
        root = self.root / 'independent'
        root.mkdir()
        (root / 'muted-sources.json').write_text('["pinned"]', encoding='utf-8')
        for action in (providers.openai_image_key, providers.bailian_video_key):
            with self.assertRaisesRegex(ValueError, '已静默'):
                action(root, 'pinned', check_only=True)
        self.keys.assert_not_called()

    def test_invalid_policy_does_not_reactivate_sources_or_rewrite_registry(self):
        before = self.registry.read_bytes()
        for invalid in ('[', '{}', '["bridge", 42]'):
            self.policy.write_text(invalid, encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'muted-sources'):
                providers.get_provider('bridge')
            with self.assertRaisesRegex(ValueError, 'muted-sources'):
                providers.save_provider(self.rows[0])
        self.assertEqual(self.registry.read_bytes(), before)
