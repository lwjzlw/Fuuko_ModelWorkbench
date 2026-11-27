"""Offline harness profile and retrieval-quality contracts; synthetic data only."""
import copy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers
from long_memory import LongMemory
from store import Store


def source(protocol='anthropic', **fields):
    return {'id': 'synthetic', 'protocol': protocol, 'base_url': 'https://synthetic.invalid',
            'auth': {'mode': 'none'}, 'model': 'exact-model', **fields}


class ModelProfileTests(unittest.TestCase):
    def test_legacy_sources_keep_unknown_window_and_existing_budgets(self):
        for protocol in providers.PROTOCOLS:
            item = providers.normalize(source(protocol))
            effective = providers.effective_provider(item, 'unlisted-model')
            self.assertEqual(effective, item)
            self.assertEqual(effective['context_window_tokens'], 0)
            self.assertEqual(effective['model_overrides'], {})
            self.assertEqual(providers.context_budget(effective), 150000)
            self.assertEqual(providers.output_budget(effective), 32000)

    def test_anthropic_effort_accepts_documented_values_only(self):
        for effort in ('low', 'medium', 'high', 'xhigh', 'max'):
            item = providers.normalize(source(options={'output_config': {'effort': effort}}))
            self.assertEqual(item['options'], {'output_config': {'effort': effort}})
        for config in ({}, {'effort': True}, {'effort': 'ultra'}, {'effort': None},
                       {'effort': 'high', 'arbitrary': 1}, 'high', []):
            with self.subTest(config=config), self.assertRaises(ValueError):
                providers.normalize(source(options={'output_config': config}))

    def test_protocol_fields_are_not_translated_or_widened(self):
        for protocol in ('chat_completions', 'responses'):
            with self.assertRaises(ValueError):
                providers.normalize(source(protocol, options={'output_config': {'effort': 'high'}}))
            item = providers.normalize(source(protocol, options={'reasoning_effort': 'high'}))
            self.assertEqual(providers.effective_provider(item, 'exact-model')['options'], {'reasoning_effort': 'high'})
        for field in ('base_url', 'api_key', 'tools', 'max_tokens', 'unknown'):
            with self.subTest(field=field), self.assertRaises(ValueError):
                providers.normalize(source(options={field: 'value'}))

    def test_exact_profile_merges_options_preserves_binding_and_source(self):
        item = providers.normalize(source(options={'temperature': 0.2, 'thinking': {'type': 'enabled', 'budget_tokens': 4096}},
            max_output_tokens=64000, context_chars=180000, model_overrides={
                'exact-model': {'max_output_tokens': 8192, 'context_chars': 30000, 'context_window_tokens': 65536,
                    'options': {'thinking': {'type': 'adaptive'}, 'output_config': {'effort': 'medium'}}}}))
        item['binding'] = {'opaque': 'synthetic-binding'}
        before = copy.deepcopy(item)
        result = providers.effective_provider(item, 'exact-model')
        self.assertEqual((result['max_output_tokens'], result['context_chars'], result['context_window_tokens']), (8192, 30000, 65536))
        self.assertEqual(result['options'], {'temperature': 0.2, 'thinking': {'type': 'adaptive'}, 'output_config': {'effort': 'medium'}})
        for field in ('id', 'base_url', 'auth', 'protocol', 'binding'):
            self.assertEqual(result[field], item[field])
        result['options']['thinking']['type'] = 'mutated'
        result['binding']['opaque'] = 'mutated'
        self.assertEqual(item, before)
        self.assertEqual(providers.effective_provider(item, 'Exact-model'), item)

    def test_override_rejects_credentials_endpoints_wildcards_and_invalid_budgets(self):
        for field in ('auth', 'base_url', 'id', 'protocol', 'binding', 'api_key', 'timeout_seconds'):
            with self.subTest(field=field), self.assertRaises(ValueError):
                providers.normalize(source(model_overrides={'exact-model': {field: 'forbidden'}}))
        for model in ('*', 'model-*', ' exact-model', 'exact-model\n', ''):
            with self.subTest(model=model), self.assertRaises(ValueError):
                providers.normalize(source(model_overrides={model: {}}))
        for field in ('context_window_tokens', 'context_chars', 'max_output_tokens'):
            for amount in (-1, True, 1, 3.5, '4096', None, 10000001):
                with self.subTest(field=field, amount=amount), self.assertRaises(ValueError):
                    providers.normalize(source(model_overrides={'exact-model': {field: amount}}))
        with self.assertRaises(ValueError):
            providers.normalize(source('responses', model_overrides={'exact-model': {'options': {'output_config': {'effort': 'high'}}}}))

    def test_zero_override_resets_to_legacy_automatic_without_inventing_window(self):
        item = providers.normalize(source(context_window_tokens=65536, context_chars=50000, max_output_tokens=8192,
            model_overrides={'exact-model': {'context_window_tokens': 0, 'context_chars': 0, 'max_output_tokens': 0}}))
        effective = providers.effective_provider(item, 'exact-model')
        self.assertEqual(effective['context_window_tokens'], 0)
        self.assertEqual(providers.context_budget(effective), providers.DEFAULT_CONTEXT_CHARS)
        self.assertEqual(providers.output_budget(effective), providers.DEFAULT_MAX_OUTPUT_TOKENS)
        self.assertEqual(providers.normalize(item), item)


class RetrievalQualityTests(unittest.TestCase):
    def setUp(self):
        work = ROOT / 'work' / 'harness-v1-20261019' / 'profiles'
        work.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='recall-', dir=work)
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.store = Store(root / 'data')
        project = root / 'project'
        project.mkdir()
        self.project = self.store.add_project('Synthetic', str(project))['id']
        self.provider, self.model = 'synthetic', 'exact-model'
        self.chat = self.store.create_chat(self.project, self.provider, self.model)['id']
        self.memory = LongMemory(self.store)
        self.settings = patch('memory_settings.read', return_value={'semantic_enabled': False})
        self.settings.start()
        self.addCleanup(self.settings.stop)

    def note(self, content, **fields):
        return self.memory.save_note(fields.pop('project', self.project), fields.pop('provider', self.provider),
            fields.pop('model', self.model), fields.pop('scope', 'model'), fields.pop('title', 'Synthetic'),
            content, 'Synthetic fixture', **fields)

    def archive(self, content):
        message = self.store.add_message(self.chat, 'assistant', content, self.provider, self.model, 'complete')
        self.memory.sync(self.chat)
        return message

    def search(self, query, **fields):
        return self.memory.search(self.project, self.provider, self.model, query, limit=6, **fields)

    def test_rare_entity_recall_at_six_with_generic_note_distractors(self):
        targets = [self.archive(f'project {entity} verified result') for entity in
                   ('ExactRelevantNeedle', 'CopperRunQ921', 'ReviewCommitA731')]
        for index in range(60):
            self.note(f'project general notes project routine {index}')
        hits = 0
        for entity, target in zip(('ExactRelevantNeedle', 'CopperRunQ921', 'ReviewCommitA731'), targets):
            rows = self.search('project ' + entity)['items']
            hits += any(row['message_id'] == target['id'] for row in rows)
            self.assertEqual(rows[0]['message_id'], target['id'])
            self.assertLessEqual(len(rows), 6)
        self.assertEqual(hits / len(targets), 1.0, 'synthetic Recall@6 must be 3/3')

    def test_short_entities_survive_terms_and_match_without_substring_noise(self):
        self.assertEqual(LongMemory._terms('UI IO C++ C# R'), ['ui', 'io', 'c++', 'c#', 'r'])
        targets = {term: self.archive(f'{term} exact entity setting') for term in ('UI', 'IO', 'C++', 'C#', 'R')}
        for index in range(16):
            self.note(f'build error radio compiler ordinary noise {index}')
        for term, target in targets.items():
            with self.subTest(term=term):
                rows = self.search(term)['items']
                self.assertEqual({row['message_id'] for row in rows}, {target['id']})

    def test_short_and_long_terms_are_both_retrieved_before_limit(self):
        target = self.archive('UI project actual evidence')
        for index in range(70):
            self.note(f'project project broad distraction {index}')
        rows = self.search('project UI')['items']
        self.assertEqual(rows[0]['message_id'], target['id'])

    def test_multiple_two_character_chinese_terms_are_not_silently_dropped(self):
        first = self.note('氦氖的记录')
        second = self.note('铜板的记录')
        ids = {row['id'] for row in self.search('氦氖 铜板')['items']}
        self.assertEqual(ids, {first['id'], second['id']})

    def test_hybrid_rechecks_foreign_and_archived_hits_before_fusion(self):
        own = self.note('ExactRelevantNeedle own')
        foreign_model = self.note('ExactRelevantNeedle foreign', model='other-model')
        foreign_provider = self.note('ExactRelevantNeedle foreign', provider='other-source')
        other_path = Path(self.temp.name) / 'other-project'
        other_path.mkdir()
        other_project = self.store.add_project('Other synthetic', str(other_path))['id']
        foreign_project = self.note('ExactRelevantNeedle foreign', project=other_project)
        archived = self.note('ExactRelevantNeedle archived')
        self.memory.archive(self.project, self.provider, self.model, archived['id'], True)
        hits = [{'id': item['id'], 'score': 0.99, 'offset': 0} for item in
                (foreign_model, foreign_provider, foreign_project, archived, own)]
        with patch('memory_settings.read', return_value={'semantic_enabled': True}), patch(
                'semantic_memory.SemanticMemory.search', return_value={'available': True, 'items': hits}):
            result = self.search('ExactRelevantNeedle')
        self.assertEqual(result['retrieval'], 'hybrid')
        self.assertEqual({row['id'] for row in result['items']}, {own['id']})

    def test_semantic_failure_keeps_relevant_lexical_archive(self):
        target = self.archive('project ExactRelevantNeedle result')
        for index in range(10): self.note(f'project general {index}')
        with patch('memory_settings.read', return_value={'semantic_enabled': True}), patch(
                'semantic_memory.SemanticMemory.search', side_effect=RuntimeError('synthetic failure')):
            result = self.search('project ExactRelevantNeedle')
        self.assertEqual(result['retrieval'], 'keyword')
        self.assertTrue(result['semantic_note'])
        self.assertEqual(result['items'][0]['message_id'], target['id'])


if __name__ == '__main__':
    unittest.main()
