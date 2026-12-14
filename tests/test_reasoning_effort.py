"""Per-turn reasoning effort: capability per executor/model, protocol mapping, catalog, store and send."""
import contextlib
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import cli_dsh
import reasoning_effort as effort
import server
import transport
from store import Store

HERE = Path(__file__).resolve().parent
AGY_MODELS = ['gemini-4-neon-low', 'gemini-4-neon-medium', 'gemini-4-neon-high', 'gemini-4-neon-xhigh',
              'claude-opus-5-5-low', 'claude-opus-5-5-high', 'gpt-oss-120b-medium', 'gemini-pro-orchestrator-neon']


def values(cap):
    return [option['value'] for option in cap['options']]


class CapabilityTests(unittest.TestCase):
    def test_native_declarations_are_model_specific_and_rejections_take_priority(self):
        source = {'id': 'local', 'protocol': 'cli_codex', 'auth': {'mode': 'cli'}}
        models = [{'id': 'm', 'supported_reasoning_efforts': ['low', 'max', 'ultra']}]
        catalog = {'local': {'m': {'low': {'ok': True}, 'max': {'ok': False}}}}
        cap = effort.capability(source, 'm', models=models, catalog=catalog)
        self.assertEqual([(r['value'], r['status']) for r in cap['options']], [('low', 'verified'), ('ultra', 'declared')])
        self.assertEqual(effort.probe_levels(source, 'm', models), ['low', 'max', 'ultra'])
        # When conditions change (base_url added = remote relay, or model name mismatch),
        # native_declared_levels doesn't apply, so we fall back to standard logic.
        # For unverified sources, we now show all candidate levels so users can try higher tiers.
        cap_with_relay = effort.capability(dict(source, base_url='https://relay.invalid'), 'm', models=models)
        self.assertEqual(set(values(cap_with_relay)), set(effort.CANDIDATES['codex']))
        cap_other_model = effort.capability(source, 'other', models=models)
        self.assertEqual(set(values(cap_other_model)), set(effort.CANDIDATES['codex']))

    def test_unverified_sources_offer_all_candidate_levels(self):
        # When unverified (no probe history), show all candidate levels so users can try higher tiers
        for protocol, label, expected_levels in (
                ('anthropic', 'Anthropic 接口', ('low', 'medium', 'high', 'xhigh', 'max')),
                ('responses', 'OpenAI Responses 接口', ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra')),
                ('chat_completions', 'Chat Completions 接口', ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max')),
                ('cli_claude', 'Claude Code', ('low', 'medium', 'high', 'xhigh', 'max')),
                ('cli_codex', 'Codex', ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra')),
                ('cli_kimi', 'Kimi Code', ('none', 'low', 'medium', 'high', 'max')),
                ('cli_dsh', 'DSH', ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'))):
            cap = effort.capability({'id': 's', 'protocol': protocol}, 'claude-opus-5-5')
            self.assertEqual(cap['mode'], 'level', protocol)
            self.assertEqual(values(cap), list(expected_levels), protocol)
            self.assertEqual({o['status'] for o in cap['options']}, {'unverified'})
            self.assertEqual(cap['executor_label'], label)

    def test_models_without_adjustable_reasoning_offer_nothing(self):
        for model in ('gpt-4o-2024-11-20', 'gpt-image-2', 'tts-1-hd', 'claude-haiku-4-5-20251001',
                      'gemini-embedding-001', 'omni-moderation-latest'):
            cap = effort.capability({'id': 's', 'protocol': 'responses'}, model)
            self.assertEqual(cap['mode'], 'none', model)
            self.assertEqual(cap['options'], [])
        self.assertEqual(effort.capability({'id': 's', 'protocol': 'unknown'}, 'm')['mode'], 'none')

    def test_probe_records_verify_and_hide_levels(self):
        catalog = {'s': {'gpt-6.1-sol': {
            'low': {'ok': True}, 'xhigh': {'ok': True}, 'none': {'ok': True},
            'minimal': {'ok': False, 'error': 'HTTP 400 unsupported'}, 'medium': {'ok': False}}}}
        cap = effort.capability({'id': 's', 'protocol': 'responses'}, 'gpt-6.1-sol', catalog=catalog)
        # Rejected levels are hidden; untested candidates stay selectable as unverified.
        self.assertEqual([(o['value'], o['status']) for o in cap['options']],
                         [('none', 'verified'), ('low', 'verified'), ('high', 'unverified'),
                          ('xhigh', 'verified'), ('max', 'unverified'), ('ultra', 'unverified')])
        self.assertIn('已实测', cap['note'])
        self.assertIn('未实测', cap['note'])
        full = {'s': {'m': {level: {'ok': level != 'ultra'} for level in effort.CANDIDATES['responses']}}}
        complete = effort.capability({'id': 's', 'protocol': 'responses'}, 'm', catalog=full)
        self.assertEqual({o['status'] for o in complete['options']}, {'verified'})
        self.assertNotIn('ultra', values(complete))
        self.assertNotIn('未实测', complete['note'])
        # A probe that accepted nothing leaves no selectable level.
        rejected = {'s': {'m': {level: {'ok': False} for level in effort.CANDIDATES['anthropic']}}}
        self.assertEqual(effort.capability({'id': 's', 'protocol': 'anthropic'}, 'm', catalog=rejected)['mode'], 'none')
        # Core levels rejected while odd ones pass: the passes are flagged, not trusted.
        relay = {'s': {'m': {'low': {'ok': False}, 'medium': {'ok': False}, 'high': {'ok': False},
                             'none': {'ok': True}, 'xhigh': {'ok': True}}}}
        odd = effort.capability({'id': 's', 'protocol': 'chat_completions'}, 'm', catalog=relay)
        self.assertEqual([(o['value'], o['status']) for o in odd['options']],
                         [('none', 'doubtful'), ('minimal', 'unverified'), ('xhigh', 'doubtful'), ('max', 'unverified')])
        self.assertIn('可能被上游忽略', odd['note'])
        # A verified record overrides the family rule (explicit evidence wins).
        verified_haiku = {'s': {'claude-haiku-4-5-20251001': {'low': {'ok': True}}}}
        self.assertEqual(values(effort.capability({'id': 's', 'protocol': 'anthropic'}, 'claude-haiku-4-5-20251001',
                                                  catalog=verified_haiku)), ['low'])

    def test_one_real_turn_does_not_hide_untested_levels(self):
        # Regression: a single actual-use "high" record collapsed the menu to "high" only, so max vanished.
        used = {'s': {'claude-opus-5-5': {'high': {'ok': True, 'origin': 'actual_use'}}}}
        for protocol in ('cli_claude', 'anthropic'):
            cap = effort.capability({'id': 's', 'protocol': protocol}, 'claude-opus-5-5', catalog=used)
            self.assertEqual([(o['value'], o['status']) for o in cap['options']],
                             [('low', 'unverified'), ('medium', 'unverified'), ('high', 'verified'),
                              ('xhigh', 'unverified'), ('max', 'unverified')], protocol)
            self.assertEqual(effort.check(cap, 'max'), 'max')
        kimi = {'s': {'k3': {'high': {'ok': True}, 'none': {'ok': False}, 'medium': {'ok': False}}}}
        self.assertEqual(values(effort.capability({'id': 's', 'protocol': 'cli_kimi'}, 'k3', catalog=kimi)),
                         ['low', 'high', 'max'])

    def test_agy_switches_sibling_variants_only(self):
        cap = effort.capability({'id': 'agy_cli', 'protocol': 'cli_agy'}, 'gemini-4-neon-high', models=AGY_MODELS)
        self.assertEqual((cap['mode'], cap['default']), ('level', 'high'))
        self.assertEqual(values(cap), ['low', 'medium', 'high', 'xhigh'])
        self.assertEqual(values(effort.capability({'id': 'a', 'protocol': 'cli_agy'}, 'claude-opus-5-5-low', models=AGY_MODELS)),
                         ['low', 'high'])
        for fixed in ('gpt-oss-120b-medium', 'gemini-pro-orchestrator-neon'):
            self.assertEqual(effort.capability({'id': 'a', 'protocol': 'cli_agy'}, fixed, models=AGY_MODELS)['mode'], 'none')
        self.assertEqual(effort.check(cap, 'low'), 'low')
        source = {'protocol': 'cli_agy', 'model': 'gemini-4-neon-xhigh'}
        rows = [{'id': m, 'label': 'Gemini 4 Neon (XHigh)' if m == source['model'] else m} for m in AGY_MODELS]
        projected = effort.fold_model_variants(source, rows)
        self.assertEqual([r['id'] for r in projected],
                         ['gemini-4-neon', 'claude-opus-5-5', 'gpt-oss-120b-medium', 'gemini-pro-orchestrator-neon'])
        self.assertEqual(projected[0]['label'], 'Gemini 4 Neon')
        self.assertEqual(projected[0]['effort_variants']['medium'], 'gemini-4-neon-medium')
        self.assertEqual(effort.capability(source, 'gemini-4-neon', models=projected)['default'], 'xhigh')
        self.assertEqual(effort.fold_model_variants(source, projected), projected)
        self.assertIs(effort.fold_model_variants({'protocol':'cli_kimi'}, rows), rows)

    def test_check_accepts_only_offered_levels(self):
        cap = effort.capability({'id': 's', 'protocol': 'anthropic'}, 'claude-opus-5-5')
        self.assertEqual(effort.check(cap, ''), '')
        self.assertEqual(effort.check(cap, 'high'), 'high')
        self.assertEqual(effort.check(cap, 'max'), 'max')  # 'max' is now offered for unverified anthropic
        for bad in ('ultra', None, 3):  # 'ultra' is not in CANDIDATES['anthropic']
            with self.assertRaises(ValueError):
                effort.check(cap, bad)

    def test_rejection_classifier_ignores_transient_failures(self):
        self.assertTrue(effort.looks_rejected({'ok': False, 'error': 'HTTP 400: reasoning_effort is invalid'}))
        self.assertTrue(effort.looks_rejected({'ok': False, 'error': '模型不支持该参数'}))
        # Workbench's own wording for an upstream 400 (no English keyword).
        self.assertTrue(effort.looks_rejected({'ok': False, 'error': 'HTTP 400：请求参数或模型协议不匹配；未自动重试。 API阶段：HTTP错误响应；请求 244 字节，已收到 201 字节。'}))
        self.assertFalse(effort.looks_rejected({'ok': False, 'error': 'HTTP 503：来源返回 HTTP 错误；原因类别：unsupported_model。'}))
        self.assertFalse(effort.looks_rejected({'ok': False, 'error': '连接被拒绝；未自动重试。'}))
        self.assertTrue(effort.looks_rejected({'ok': False, 'error_type': 'KimiEffort', 'error': 'x'}))
        for transient in ({'ok': False, 'error': 'HTTP 429 rate limit'}, {'ok': False, 'error': 'HTTP 502 bad gateway'},
                          {'ok': False, 'error_type': 'Timeout', 'error': '400'}, {'ok': True}):
            self.assertFalse(effort.looks_rejected(transient), transient)


class MappingTests(unittest.TestCase):
    def test_api_protocol_fields_without_mutating_source(self):
        source = {'protocol': 'anthropic', 'options': {'thinking': {'type': 'adaptive'}, 'output_config': {'effort': 'high'}}}
        self.assertEqual(effort.apply_api(source, 'low')['options'],
                         {'thinking': {'type': 'adaptive'}, 'output_config': {'effort': 'low'}})
        self.assertEqual(source['options']['output_config'], {'effort': 'high'})
        self.assertIs(effort.apply_api(source, ''), source)
        with self.assertRaises(ValueError):
            effort.apply_api(source, 'minimal')
        responses = effort.apply_api({'protocol': 'responses', 'options': {'reasoning': {'summary': 'auto'}}}, 'xhigh')
        self.assertEqual(responses['options']['reasoning'], {'summary': 'auto', 'effort': 'xhigh'})
        chat = effort.apply_api({'protocol': 'chat_completions', 'options': {'thinking': {'type': 'enabled'}}}, 'medium')
        self.assertEqual(chat['options'], {'thinking': {'type': 'enabled'}, 'reasoning_effort': 'medium'})
        off = effort.apply_api({'protocol': 'chat_completions', 'options': {'thinking': {'type': 'enabled'}}}, 'none')
        self.assertEqual(off['options'], {'thinking': {'type': 'disabled'}, 'reasoning_effort': 'none'})
        with self.assertRaises(ValueError):
            effort.apply_api({'protocol': 'cli_claude'}, 'high')

    def test_source_default_follows_exact_model_override(self):
        item = {'id': 'd', 'protocol': 'chat_completions', 'options': {'thinking': {'type': 'enabled'}},
                'model_overrides': {'deepseek-flash': {'options': {'reasoning_effort': 'high'}}}}
        self.assertEqual(effort.source_default(item, 'deepseek-flash'), 'high')
        self.assertEqual(effort.source_default(item, 'deepseek-v4-pro'), '')

    def test_cli_option_override_is_one_turn(self):
        saved = {'effort': 'high', 'resume': True}
        self.assertEqual(effort.cli_options(saved, 'low', 'codex'), {'effort': 'low', 'resume': True})
        self.assertEqual(effort.cli_options(saved, 'none', 'kimi')['effort'], 'off')
        self.assertIs(effort.cli_options(saved, '', 'claude'), saved)
        for executor in ('agy', 'claude', 'codex', 'kimi', 'qoder'):
            self.assertEqual(effort.cli_options(saved, 'model', executor), {'effort': '', 'resume': True})
        self.assertEqual(saved['effort'], 'high')

    def test_agent_session_applies_level_to_resolved_copy(self):
        item = {'id': 'fx', 'protocol': 'responses', 'base_url': 'http://127.0.0.1:9', 'options': {}, 'models': []}
        with patch.object(transport.registry, 'get_provider', return_value=item), \
                patch.object(transport.registry, 'effective_provider', side_effect=lambda value, model: dict(value)):
            session = transport.AgentSession('fx', 'gpt-6.1-sol', [{'role': 'user', 'content': 'hi'}], effort='high')
            plain = transport.AgentSession('fx', 'gpt-6.1-sol', [{'role': 'user', 'content': 'hi'}])
        self.assertEqual(session.item['options'], {'reasoning': {'effort': 'high'}})
        self.assertEqual(session._payload([])[1]['reasoning'], {'effort': 'high'})
        self.assertNotIn('reasoning', plain.item['options'])
        self.assertEqual(item['options'], {})

    def test_dsh_override_wins_over_source_setting(self):
        with tempfile.TemporaryDirectory(dir=HERE) as root:
            source = {'cli_api_protocol': 'chat_completions', 'options': {'thinking': {'type': 'enabled'}, 'reasoning_effort': 'high'}}
            base = cli_dsh.patch_config(source, 'deepseek-flash', 'http://127.0.0.1:1', cli_dsh.default_options(), 'full', root)
            self.assertEqual(base[0]['config']['reasoningEffort'], 'high')
            low = cli_dsh.patch_config(source, 'deepseek-flash', 'http://127.0.0.1:1', cli_dsh.default_options(), 'full', root, 'low')
            self.assertEqual(low[0]['config']['reasoningEffort'], 'low')
            self.assertEqual(low[-1]['config']['providers']['mw-api']['reasoning'], 'low')
            off = cli_dsh.patch_config(source, 'deepseek-flash', 'http://127.0.0.1:1', cli_dsh.default_options(), 'full', root, 'none')
            self.assertIs(off[-1]['config']['providers']['mw-api']['models'][0]['reasoningEfforts'], False)


class CatalogAndStoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='effort-', dir=HERE)
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def test_record_roundtrip_and_validation(self):
        effort.record(self.root, 's', 'm', 'high', {'ok': True, 'usage': {'output_tokens': 40,
                                                                           'output_tokens_details': {'reasoning_tokens': 32}}})
        effort.record(self.root, 's', 'm', 'max', {'ok': False, 'error': 'HTTP 400 ' + 'x' * 500})
        rows = effort.entry(effort.load_catalog(self.root), 's', 'm')
        self.assertEqual(rows['high']['reasoning_tokens'], 32)
        self.assertFalse(rows['max']['ok'])
        self.assertLessEqual(len(rows['max']['error']), 300)
        self.assertEqual(json.loads((self.root / effort.CATALOG_NAME).read_text(encoding='utf-8'))['version'], 1)
        with self.assertRaises(ValueError):
            effort.record(self.root, 's', 'm', 'invalid', {'ok': True})
        self.assertEqual(effort.load_catalog(self.root / 'missing'), {})

    def test_chat_effort_column_and_validation(self):
        store = Store(self.root / 'data')
        project_dir = self.root / 'p'; project_dir.mkdir()
        project = store.add_project('P', project_dir)
        chat = store.create_chat(project['id'], 'fixture', 'model-a')
        self.assertEqual(chat['effort'], '')
        self.assertEqual(store.update_chat(chat['id'], effort='high')['effort'], 'high')
        self.assertEqual(store.get_chat(chat['id'])['effort'], 'high')
        self.assertEqual(store.update_chat(chat['id'], effort='ultra')['effort'], 'ultra')
        for bad in ('invalid', 7):
            with self.assertRaises(ValueError):
                store.update_chat(chat['id'], effort=bad)


class SendTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='effort-send-', dir=HERE)
        self.root = Path(self.temporary.name)
        project_dir = self.root / 'project'; project_dir.mkdir()
        self.app = server.Workbench(self.root / 'data', worker=Path(__file__))
        project = self.app.store.add_project('P', project_dir)
        self.chat = self.app.store.create_chat(project['id'], 'fx', 'claude-opus-5-5')
        source = {'id': 'fx', 'protocol': 'anthropic', 'options': {}}
        self.patches = [patch.object(transport, 'providers', return_value=[source])]
        self.started = []
        self.patches.append(patch.object(server.Workbench, 'execute', lambda app, run, request: self.started.append(request)))
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in self.patches:
            item.stop()
        self.temporary.cleanup()

    def send(self, **extra):
        body = {'chat_id': self.chat['id'], 'provider': 'fx', 'model': 'claude-opus-5-5', 'text': 'hi', 'mode': 'chat', **extra}
        result = self.app.send(body)
        for thread in threading.enumerate():
            if thread is not threading.current_thread() and thread.daemon and thread.name.startswith('Thread'):
                thread.join(2)
        self.app.runs.clear()
        return result

    def test_explicit_level_is_validated_stored_and_forwarded(self):
        self.send(effort='high')
        self.assertEqual(self.started[-1]['effort'], 'high')
        self.assertEqual(self.app.store.get_chat(self.chat['id'])['effort'], 'high')
        # Now unverified sources offer all candidate levels, so 'max' is valid
        self.send(effort='max')
        self.assertEqual(self.started[-1]['effort'], 'max')
        # 'ultra' is never valid for anthropic protocol
        with self.assertRaises(ValueError):
            self.send(effort='ultra')

    def test_default_and_legacy_clients(self):
        self.send(effort='')
        self.assertNotIn('effort', self.started[-1])
        self.app.store.update_chat(self.chat['id'], effort='low')
        self.send()  # older clients omit the field: the chat's valid level applies
        self.assertEqual(self.started[-1]['effort'], 'low')
        self.app.store.update_chat(self.chat['id'], effort='max')
        self.send()  # 'max' is now always offered for unverified anthropic, so it gets sent
        self.assertEqual(self.started[-1]['effort'], 'max')

    def test_agy_variants_load_catalog_when_cache_is_cold(self):
        import cli_agy, providers
        rows = [{'id': m} for m in AGY_MODELS]
        with patch.object(transport, 'providers', return_value=[{'id': 'agy_cli', 'protocol': 'cli_agy'}]),                 patch.object(cli_agy, 'cached_models', return_value=[]),                 patch.object(providers, 'models', return_value=rows) as listing:
            cap = self.app.effort_capability('agy_cli', 'gemini-4-neon-medium')
        listing.assert_called_once_with('agy_cli')
        self.assertEqual((cap['mode'], cap['default']), ('level', 'medium'))
        self.assertEqual([o['value'] for o in cap['options']], ['low', 'medium', 'high', 'xhigh'])

    def test_agy_send_keeps_base_id_and_persists_only_explicit_effort(self):
        source = {'id': 'agy_cli', 'protocol': 'cli_agy', 'model': 'gemini-4-neon-medium'}
        source['models'] = effort.fold_model_variants(source, [{'id': n} for n in AGY_MODELS])
        with patch.object(transport, 'providers', return_value=[source]):
            for level, dispatched in (('high','high'), ('','medium')):
                self.send(provider='agy_cli', model='gemini-4-neon', effort=level)
                saved = self.app.store.get_chat(self.chat['id'])
                self.assertEqual((saved['model'], saved['effort']), ('gemini-4-neon', level))
                self.assertEqual((self.started[-1]['model'], self.started[-1]['effort']), ('gemini-4-neon', dispatched))

    def test_capability_reports_source_default(self):
        with patch.object(transport, 'providers', return_value=[
                {'id': 'fx', 'protocol': 'anthropic', 'options': {'output_config': {'effort': 'medium'}}}]):
            cap = self.app.effort_capability('fx', 'claude-opus-5-5')
        self.assertEqual((cap['default'], cap['default_label'], cap['mode']), ('medium', '中', 'level'))


class ActualUseTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='effort-actual-', dir=HERE)
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def test_actual_level_uses_only_explicit_or_known_defaults(self):
        self.assertEqual(effort.actual_level({'effort': 'xhigh'}, {}, None), 'xhigh')
        api = {'protocol': 'responses', 'options': {'reasoning': {'effort': 'medium'}}}
        self.assertEqual(effort.actual_level({'model': 'gpt'}, api), 'medium')
        self.assertEqual(effort.actual_level({'model': 'gpt'}, {'protocol': 'cli_codex'}, {'effort': 'high'}), 'high')
        self.assertEqual(effort.actual_level({'model': 'k3'}, {'protocol': 'cli_kimi'}, {'effort': 'off'}), 'none')
        self.assertEqual(effort.actual_level({'model': 'gpt'}, {'protocol': 'responses'}), '')
        self.assertEqual(effort.actual_level({'model': 'm'}, {'protocol': 'cli_agy'}, {'effort': 'high'}), '')

    def test_actual_use_origin_roundtrip_and_validation(self):
        effort.record(self.root, 's', 'm', 'high', {'ok': True}, origin='actual_use')
        row = effort.entry(effort.load_catalog(self.root), 's', 'm')['high']
        self.assertEqual(row['origin'], 'actual_use')
        with self.assertRaises(ValueError):
            effort.record(self.root, 's', 'm', 'high', {'ok': True}, origin='inferred')

    def test_record_success_boundaries_and_warning(self):
        import worker
        request = {'provider': 'cli', 'model': 'gpt', 'data_dir': str(self.root), 'effort': 'high'}
        source = {'protocol': 'cli_codex'}
        with patch.object(effort, 'record') as recording:
            self.assertTrue(worker.record_effort_success(request, source, {'effort': 'high'},
                                                         {'ok': True, 'usage': {'output_tokens': 1}}))
            recording.assert_called_once_with(str(self.root), 'cli', 'gpt', 'high',
                                              {'ok': True, 'usage': {'output_tokens': 1}}, origin='actual_use')
            self.assertFalse(worker.record_effort_success({**request, 'cli_command': 'compact'}, source,
                                                          {'effort': 'high'}, {'ok': True}))
            self.assertFalse(worker.record_effort_success(request, source, {'effort': 'high'}, {'ok': False}))
            self.assertEqual(recording.call_count, 1)
        events = []
        with patch.object(effort, 'record', side_effect=OSError('read only')):
            self.assertFalse(worker.record_effort_success(request, source, {'effort': 'high'}, {'ok': True},
                                                          sink=lambda kind, **values: events.append((kind, values))))
        self.assertIn('未能更新', events[0][1]['text'])

    def test_api_worker_records_real_response(self):
        import worker
        from store import Store
        store = Store(self.root / 'data')
        project_dir = self.root / 'project'; project_dir.mkdir()
        project = store.add_project('P', project_dir)
        chat = store.create_chat(project['id'], 'fixture', 'gpt')
        user = store.add_message(chat['id'], 'user', 'go')
        request = worker.checked_request({'provider': 'fixture', 'model': 'gpt', 'workspace': str(project_dir),
            'data_dir': str(self.root / 'data'), 'run_id': 'a' * 32, 'project_id': project['id'], 'chat_id': chat['id'],
            'source_message_id': user['id'], 'messages': [{'role': 'user', 'content': 'go'}],
            'mode': 'full', 'effort': 'high'})

        class Session:
            item = {'protocol': 'responses', 'options': {}}
            protocol = 'responses'
            def __init__(self, **kwargs):
                self.steps = 0
            def step(self, **kwargs):
                self.steps += 1
                return {'text': 'done', 'calls': [], 'status': 'complete', 'usage': {'output_tokens': 2}}

        with patch.object(worker.transport, 'configure'), patch.object(effort, 'record') as recording, \
                contextlib.redirect_stdout(io.StringIO()):
            code = worker.run(request, session_factory=Session)
        self.assertEqual(code, 0)
        recording.assert_called_once_with(str(self.root / 'data'), 'fixture', 'gpt', 'high',
                                          {'ok': True, 'usage': {'output_tokens': 2}}, origin='actual_use')

    def test_cli_worker_records_real_turn_not_process_return_only(self):
        import worker
        source = {'id': 'cli', 'protocol': 'cli_codex'}
        request = {'provider': 'cli', 'model': 'gpt', 'data_dir': str(self.root), 'run_id': 'b' * 32,
                   'mode': 'chat', 'effort': ''}

        class Adapter:
            def load_options(self, data_dir):
                return {'effort': 'high'}
            def run(self, request, emit, source, **kwargs):
                emit('result', text='OK', usage={'output_tokens': 1})
                return 0

        with patch.object(worker, 'cli_source', return_value=source), \
                patch('cli_registry.module', return_value=Adapter()), \
                patch('mw_toolbox.task_environment', return_value=contextlib.nullcontext()), \
                patch('cli_session.session', return_value=contextlib.nullcontext('')), \
                patch.object(worker, 'cli_linked', return_value=[]), \
                patch.object(effort, 'record') as recording, contextlib.redirect_stdout(io.StringIO()):
            code = worker.run(request)
        self.assertEqual(code, 0)
        recording.assert_called_once_with(str(self.root), 'cli', 'gpt', 'high',
                                          {'ok': True, 'usage': {'output_tokens': 1}}, origin='actual_use')

    def test_catalog_merges_concurrent_worker_processes(self):
        import subprocess
        import sys
        script = ("import sys; sys.path.insert(0, sys.argv[2]); import mw_paths; import reasoning_effort as e; "
                  "levels=sys.argv[3].split(','); "
                  "[e.record(sys.argv[1], 'shared', 'm', level, {'ok': True}, origin='actual_use') "
                  "for _ in range(6) for level in levels]")
        processes = [subprocess.Popen([sys.executable, '-c', script, str(self.root), str(HERE.parent), levels],
                                      cwd=str(HERE.parent), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      text=True, encoding='utf-8')
                     for levels in ('low,medium', 'high,xhigh')]
        for process in processes:
            stdout, stderr = process.communicate(timeout=90)
            self.assertEqual(process.returncode, 0, stdout + stderr)
        rows = effort.entry(effort.load_catalog(self.root), 'shared', 'm')
        self.assertEqual(set(rows), {'low', 'medium', 'high', 'xhigh'})
        self.assertFalse(list(self.root.glob(effort.CATALOG_NAME + '.*.tmp')))


if __name__ == '__main__':
    unittest.main()
