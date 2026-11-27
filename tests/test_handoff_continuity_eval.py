"""Bounded synthetic continuity evaluation, with no external requests."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import evaluate_handoff_continuity as evaluation


SHORTCUT_FACTS = ('保留45天', '单位为mm', '任务数为2', '端口为9417', '7326', '7442', '7558')


def capsule_content(capsule):
    """Inspect wording and task facts, not message IDs or revision metadata."""
    return json.dumps({
        'first_human': capsule['first_human']['text'],
        'latest_covered_human': capsule['latest_covered_human']['text'],
        'human_messages': [item['text'] for item in capsule.get('human_messages', [])],
        'human_constraints': [item['text'] for item in capsule.get('human_constraints', [])],
        'human_capsule_note': capsule.get('human_capsule_note', ''),
        'task_state': capsule['task_state']['payload'],
    }, ensure_ascii=False)


def history_content(history):
    """Retain complete public text/tool payloads, excluding receipt identifiers."""
    return json.dumps([{'content': row['content'], 'tools': [
        {key: value for key, value in tool.items() if key not in ('id', 'call_id', 'message_id', 'source_id')}
        for tool in json.loads(row['tools_json'] or '[]')]} for row in history], ensure_ascii=False)


class ContinuityEvaluationTests(unittest.TestCase):
    def assert_no_shortcut_leaks(self, capsule, history):
        self.assertNotIn(evaluation.QUESTION, history_content(history))
        for content in (capsule_content(capsule), history_content(history[-4:])):
            self.assertNotIn(evaluation.QUESTION, content)
            for fact in SHORTCUT_FACTS:
                self.assertNotIn(fact, content)

    @staticmethod
    def collision_fixture():
        identifier = '73267442-7558-4000-8000-000000000000'
        human = {'message_id': identifier, 'text': evaluation.NEUTRAL}
        capsule = {'first_human': dict(human), 'latest_covered_human': dict(human),
            'human_messages': [dict(human)], 'human_constraints': [dict(human)],
            'human_messages_omitted': [identifier], 'human_capsule_note': 'Synthetic note',
            'task_state': {'revision': 7442, 'payload': {'goal': evaluation.NEUTRAL}}}
        history = [{'id': identifier, 'sequence': 1, 'role': 'assistant', 'content': evaluation.NEUTRAL,
            'status': 'complete', 'tools_json': json.dumps([{'call_id': identifier, 'name': 'synthetic',
                'arguments': {'command': 'synthetic check'}, 'result': {'output': 'neutral'}}])}]
        return capsule, history

    def test_shortcut_leak_checks_ignore_deterministic_uuid_collisions(self):
        capsule, history = self.collision_fixture()
        self.assertIn('7442', json.dumps(capsule))
        self.assertIn('7442', json.dumps(history))
        self.assert_no_shortcut_leaks(capsule, history)

    def test_shortcut_leak_checks_still_reject_real_content(self):
        capsule, history = self.collision_fixture()
        for field in ('first_human', 'latest_covered_human', 'human_messages', 'human_constraints',
                      'human_capsule_note', 'task_state', 'history_content', 'tool_arguments', 'tool_result'):
            for leaked in (*SHORTCUT_FACTS, evaluation.QUESTION):
                with self.subTest(field=field, leaked=leaked):
                    changed_capsule, changed_history = deepcopy(capsule), deepcopy(history)
                    if field in ('first_human', 'latest_covered_human'):
                        changed_capsule[field]['text'] = leaked
                    elif field in ('human_messages', 'human_constraints'):
                        changed_capsule[field][0]['text'] = leaked
                    elif field == 'human_capsule_note':
                        changed_capsule[field] = leaked
                    elif field == 'task_state':
                        changed_capsule[field]['payload']['goal'] = leaked
                    elif field == 'history_content':
                        changed_history[0]['content'] = leaked
                    else:
                        tools = json.loads(changed_history[0]['tools_json'])
                        tools[0]['arguments' if field == 'tool_arguments' else 'result'] = {'text': leaked}
                        changed_history[0]['tools_json'] = json.dumps(tools)
                    with self.assertRaises(AssertionError):
                        self.assert_no_shortcut_leaks(changed_capsule, changed_history)

    def test_three_dry_stages_advance_and_reuse_previous_summary(self):
        with tempfile.TemporaryDirectory() as temporary:
            out = Path(temporary) / 'evidence'
            with patch('transport.configure', side_effect=AssertionError('No production configuration')):
                report = evaluation.evaluate(out, dry_run=True)
            self.assertTrue(report['completed'], report)
            self.assertIsNone(report['quality_passed'])
            self.assertFalse(report['quality_evaluated'])
            self.assertEqual([item['kind'] for item in report['calls']],
                ['summary', 'qa_baseline', 'qa_compact', 'summary', 'qa_compact', 'summary', 'qa_baseline', 'qa_compact'])
            self.assertEqual([stage['cut_sequence'] for stage in report['stages']], [16, 26, 36])
            previous_id = ''
            for stage in (1, 2, 3):
                capture = json.loads((out / f'stage{stage}-capture.json').read_text(encoding='utf-8'))
                material = json.loads(capture['model_input'])
                self.assertEqual(capture['previous_handoff_id'], previous_id)
                self.assertEqual(bool(material['previous_derived_summary']), stage > 1)
                self.assertEqual(capture['capsule']['latest_covered_human']['text'], evaluation.NEUTRAL)
                previous_id = capture['id']
                history = json.loads((out / f'stage{stage}-history.json').read_text(encoding='utf-8'))
                self.assertEqual(len(history), 10 * (stage + 1))
                self.assertTrue(report['stages'][stage - 1]['original_history_unchanged_after_qa'])
                self.assert_no_shortcut_leaks(capture['capsule'], history)
                if stage > 1:
                    self.assertTrue(all(source['sequence'] > report['stages'][stage - 2]['cut_sequence']
                        for source in material['sources']))

    def test_full_baselines_preserve_all_tool_outcomes_and_same_questions(self):
        with tempfile.TemporaryDirectory() as temporary:
            out = Path(temporary)
            report = evaluation.evaluate(out, dry_run=True)
            questions, budgets = set(), set()
            for call in report['calls']:
                if call['kind'] == 'summary':
                    continue
                request = json.loads((out / call['request_file']).read_text(encoding='utf-8'))['request']
                questions.add(request['messages'][-1]['content'])
                budgets.add(request['qa_max_tokens'])
                if call['kind'] == 'qa_baseline':
                    history = json.loads((out / f"stage{call['stage']}-history.json").read_text(encoding='utf-8'))
                    self.assertEqual(len(request['messages']), len(history) + 1)
                    text = json.dumps(request['messages'], ensure_ascii=False)
                    self.assertIn('rollback_verification: FAIL', text)
                    if call['stage'] == 3:
                        self.assertIn('rollback_verification: PASS', text)
            self.assertEqual(questions, {evaluation.QUESTION})
            self.assertEqual(budgets, {8192})
            for stage in report['stages']:
                for result in stage['results'].values():
                    self.assertEqual(result['omitted_uncovered_messages'], 0)

    def test_exact_scoring_keeps_missing_unknown_and_wrong_types_wrong(self):
        expected = evaluation.expected_for(1)
        self.assertEqual(evaluation.parse_answers(json.dumps(expected), expected)['passed'], 14)
        changed = {**expected, 'current_port': 7326, 'author': 'Ada', 'deployed': 'yes'}
        result = evaluation.parse_answers(json.dumps(changed), expected)
        self.assertEqual(result['passed'], 11)
        self.assertFalse(result['checks']['author'])
        self.assertEqual(evaluation.parse_answers('not json', expected)['passed'], 0)

    @staticmethod
    def fake_result(envelope):
        if envelope['kind'] == 'summary':
            answer = {'derived_summary': evaluation.oracle_summary(json.loads(envelope['request']['model_input']))}
        else:
            answer = {'text': json.dumps(evaluation.expected_for(envelope['stage']))}
        return {**answer, 'ok': True, 'protocol': 'chat_completions',
            'usage': {'prompt_tokens': 10, 'completion_tokens': 20, 'total_tokens': 30}}

    def test_usage_groups_count_summary_independently(self):
        with tempfile.TemporaryDirectory() as temporary, patch('handoff_worker.source_fingerprint', return_value='0' * 64):
            report = evaluation.evaluate(temporary, runner=self.fake_result)
        self.assertTrue(report['completed'], report)
        self.assertTrue(report['quality_passed'])
        self.assertEqual(report['cost_observations']['summary']['requests'], 3)
        self.assertEqual(report['cost_observations']['qa_compact']['requests'], 3)
        self.assertEqual(report['cost_observations']['qa_baseline']['requests'], 2)
        self.assertEqual(report['cost_observations']['summary']['usage']['output_tokens'], 60)
        self.assertEqual(report['stages'][-1]['cumulative_summary_usage']['output_tokens'], 60)

    def test_failure_does_not_retry_or_drop_usage_and_visible_output(self):
        calls = []
        def runner(envelope):
            calls.append(envelope)
            return {'ok': False, 'text': 'partial public output', 'status': 'incomplete', 'stop_reason': 'length',
                'protocol': 'chat_completions', 'usage': {'prompt_tokens': 123, 'completion_tokens': 8192},
                'error_type': 'ValueError'}
        with tempfile.TemporaryDirectory() as temporary, patch('handoff_worker.source_fingerprint', return_value='0' * 64):
            report = evaluation.evaluate(temporary, runner=runner)
            response = json.loads((Path(temporary) / report['calls'][0]['response_file']).read_text(encoding='utf-8'))
        self.assertFalse(report['completed'])
        self.assertEqual(len(calls), 1)
        self.assertEqual(report['calls'][0]['usage_summary']['output_tokens'], 8192)
        self.assertEqual(response['text'], 'partial public output')
        self.assertEqual(response['stop_reason'], 'length')

    def test_request_budget_stops_before_an_extra_dispatch(self):
        calls = []
        def runner(envelope):
            calls.append(envelope)
            return self.fake_result(envelope)
        with tempfile.TemporaryDirectory() as temporary, patch('handoff_worker.source_fingerprint', return_value='0' * 64), patch.object(evaluation, 'MAX_REQUESTS', 2):
            report = evaluation.evaluate(temporary, runner=runner)
        self.assertFalse(report['completed'])
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(report['calls']), 2)
        self.assertIn('Request budget exhausted', report['error'])

    def test_one_call_summary_failure_preserves_usage_and_text(self):
        import transport
        request = {'provider': 'synthetic', 'model': 'exact-synthetic', 'data_dir': str(ROOT),
                   'source_fingerprint': '0' * 64, 'model_input': '{}'}
        factory_args = {}
        class Session:
            def __init__(self, *args, **kwargs):
                factory_args.update(kwargs)
                self.listener = kwargs['usage_listener']
            def step(self):
                self.listener({'prompt_tokens': 77, 'completion_tokens': 32000}, 'chat_completions')
                return {'status': 'incomplete', 'stop_reason': 'length', 'text': '{"partial":', 'thinking': 'private-do-not-persist'}
        with patch('transport.configure'), patch('providers.get_provider', return_value={}), \
             patch('providers.effective_provider', return_value={'protocol': 'chat_completions'}), \
             patch('providers.output_budget', return_value=32000), \
             patch('handoff_worker._SingleRequestServices'), \
             patch.object(transport._session_runtime, 'NativeSession', Session):
            result = evaluation.one_call({'kind': 'summary', 'request': request})
        self.assertFalse(result['ok'])
        self.assertEqual(result['text'], '{"partial":')
        self.assertEqual(result['stop_reason'], 'length')
        self.assertEqual(result['usage_summary']['output_tokens'], 32000)
        self.assertNotIn('private-do-not-persist', json.dumps(result))
        self.assertEqual(factory_args['tools'], [])
        self.assertEqual(factory_args['max_tokens'], 32000)

    def test_cli_requires_explicit_authorization_and_preserves_existing_evidence(self):
        with tempfile.TemporaryDirectory() as temporary:
            result = subprocess.run([sys.executable, '-B', str(ROOT / 'scripts/evaluate_handoff_continuity.py'),
                '--out', temporary], capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn('--allow-model-calls', result.stderr)
            child = subprocess.run([sys.executable, '-B', str(ROOT / 'scripts/evaluate_handoff_continuity.py'),
                '--one-call'], input='', capture_output=True, text=True)
            self.assertEqual(child.returncode, 2)
            self.assertIn('--allow-model-calls', child.stderr)
            marker = Path(temporary) / 'original.txt'
            marker.write_text('keep', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'must be empty'):
                evaluation.evaluate(temporary, dry_run=True)
            self.assertEqual(marker.read_text(encoding='utf-8'), 'keep')


if __name__ == '__main__':
    unittest.main()
